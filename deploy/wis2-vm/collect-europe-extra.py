#!/usr/bin/env python3
"""Bounded supplementary Europe collection using the same evidence format.

Public cache listings are saved verbatim. Direct cache reads are explicitly
distinct from live MQTT receipt. No earlier collection directory is changed.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
import xml.etree.ElementTree as ET

spec = importlib.util.spec_from_file_location("wis2_receiver", Path(__file__).with_name("collect-wis2.py"))
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)

EU_SOURCES = {
    "de-dwd": "urn:wmo:md:de-dwd:weather.observations",
    "be-rmib": "urn:wmo:md:be-rmib:hourly-synop",
    "pl-imgw": "urn:wmo:md:pl-imgw:surface-based-observations.synop",
}


class ExtraReceiver(base.Receiver):
    def consume(self, kind, envelope):
        if kind == "radar":
            links = envelope["notification"].get("links", [])
            if any("vrad" in str(link.get("href", "")).lower() for link in links if isinstance(link, dict)):
                self.event("radar_velocity_skipped", reason="Supplementary run requests reflectivity, not another velocity volume")
                return
        return super().consume(kind, envelope)

    def listing(self, prefix, label, max_keys=500):
        url = base.S3 + "?" + urlencode({"list-type": "2", "prefix": prefix, "max-keys": max_keys})
        body, _, _, _ = self.read_http(url, 2 * base.MIB, min(self.deadline, time.monotonic() + 20))
        path = self.root / "listings" / f"{label}.xml"
        path.write_bytes(body)
        root = ET.fromstring(body)
        ns = {"s": "http://s3.amazonaws.com/doc/2006-03-01/"}
        items = []
        for item in root.findall("s:Contents", ns):
            key = item.findtext("s:Key", default="", namespaces=ns)
            size = int(item.findtext("s:Size", default="0", namespaces=ns))
            modified = item.findtext("s:LastModified", default="", namespaces=ns)
            if key.startswith(prefix) and size > 0:
                items.append({"key": key, "size": size, "last_modified": modified, "listing_path": str(path)})
        self.event("supplementary_listing", prefix=prefix, objects=len(items),
                   truncated=root.findtext("s:IsTruncated", namespaces=ns), listing_url=url)
        return sorted(items, key=lambda entry: entry["last_modified"], reverse=True)

    def cache_download(self, kind, item, centre, metadata_id, topic):
        return self.download(kind, base.S3 + quote(item["key"], safe="/"), "direct_cache", {
            "expected_metadata_id": metadata_id, "expected_topic": topic,
            "source_centre": centre, "cache_object_key": item["key"],
            "cache_last_modified": item["last_modified"], "listing_path": item["listing_path"],
            "source_reference": base.S3_REFERENCE,
            "catalogue_url": base.CATALOGUE + quote(metadata_id, safe="") + "?f=html",
            "fallback_reason": "Supplementary direct Global Cache sample for Europe; no MQTT receipt claimed",
        }, item["size"])

    def extra_cache(self):
        radar_topic = base.SOURCES["radar"]["topic"]
        prefix = "data/" + radar_topic.removeprefix("cache/a/wis2/") + "/"
        try:
            radar = self.listing(prefix, "belgium-radar", 1000)
            candidates = [entry for entry in radar if "vrad" not in entry["key"].lower()]
            self.event("reflectivity_candidates", inspected=len(radar), candidates=len(candidates),
                       note="Filename filtering is only selection; ODIM quantity must confirm reflectivity")
            for item in candidates[:4]:
                if self.cache_download("radar", item, "be-rmib", base.SOURCES["radar"]["metadata_id"], radar_topic):
                    entry = self.manifest["files"][-1]
                    try:
                        import h5py
                        quantities = []
                        with h5py.File(entry["path"], "r") as handle:
                            def visit(name, obj):
                                if "quantity" in obj.attrs:
                                    value = obj.attrs["quantity"]
                                    quantities.append(value.decode() if isinstance(value, bytes) else str(value))
                            handle.visititems(visit)
                        entry["odim_quantities"] = sorted(set(quantities))
                        entry["reflectivity_present"] = bool(set(quantities) & {"DBZH", "TH", "DBZV", "TV"})
                    except Exception as exc:
                        entry["quantity_check_error"] = str(exc)
                    self.checkpoint()
                if sum(entry["kind"] == "radar" for entry in self.manifest["files"]) >= 2:
                    break
        except Exception as exc:
            self.event("supplementary_radar_failed", error=str(exc))

        for centre, metadata_id in EU_SOURCES.items():
            if time.monotonic() >= self.deadline:
                break
            topic = f"cache/a/wis2/{centre}/data/core/weather/surface-based-observations/synop"
            prefix = "data/" + topic.removeprefix("cache/a/wis2/") + "/"
            if centre == "de-dwd":
                prefix += "Z__C_EDZW_" + datetime.now(timezone.utc).strftime("%Y%m%d")
            try:
                items = self.listing(prefix, f"synop-{centre}", 500)
                if centre == "de-dwd":
                    # Prefer a full-hour German bulletin: it contains many stations
                    # in one small BUFR file, unlike individual station granules.
                    hourly = [item for item in items if re.search(r"_\d{10}0000_", item["key"])]
                    selected = (hourly or items)[:1]
                else:
                    selected, seen_stations = [], set()
                    for item in items:
                        match = re.search(r"WIGOS_([^_]+)_", item["key"])
                        station = match.group(1) if match else item["key"]
                        if station in seen_stations:
                            continue
                        seen_stations.add(station)
                        selected.append(item)
                        if len(selected) >= 6:
                            break
                for item in selected:
                    if time.monotonic() >= self.deadline:
                        break
                    self.cache_download("synop", item, centre, metadata_id, topic)
            except Exception as exc:
                self.event("supplementary_synop_failed", centre=centre, error=str(exc))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--seconds", type=int, default=180, help="Maximum direct-cache window")
    parser.add_argument("--live-seconds", type=int, default=0, help="Optional additional WSS window; maximum 600 seconds")
    parser.add_argument("--max-total-mib", type=int, default=20)
    args = parser.parse_args()
    if not 0 <= args.seconds <= 180 or not 0 <= args.live_seconds <= 600 or not 1 <= args.max_total_mib <= 20:
        parser.error("Limits: direct 0..180s, live 0..600s, transfer 1..20MiB")
    if (Path(args.output) / "provenance.json").exists():
        parser.error("Use a fresh output directory")
    direct_seconds, live_seconds = args.seconds, args.live_seconds
    # This separate run targets Germany plus Belgian reflectivity, while leaving
    # the original collector's default Italy configuration unchanged on disk.
    base.SOURCES.pop("temp")
    base.SOURCES.pop("forecast")
    base.SOURCES["synop"].update(
        topic="cache/a/wis2/de-dwd/data/core/weather/surface-based-observations/synop",
        metadata_id=EU_SOURCES["de-dwd"], max_files=16,
    )
    args.seconds = 0
    args.fallback_seconds = direct_seconds
    args.cache_fallback = True
    args.direct = []
    receiver = ExtraReceiver(args)
    receiver.manifest["additional_sources"] = {
        centre: {"kind": "synop", "metadata_id": metadata_id,
                 "catalogue_url": base.CATALOGUE + quote(metadata_id, safe="") + "?f=html"}
        for centre, metadata_id in EU_SOURCES.items()
    }
    receiver.manifest["limits"]["mqtt_seconds"] = live_seconds
    receiver.manifest["limits"]["cache_listing_keys_per_page"] = "1000 radar / 500 per SYNOP centre; one page each"
    try:
        if direct_seconds:
            receiver.extra_cache()
        if live_seconds:
            receiver.args.seconds = live_seconds
            receiver.live_deadline = time.monotonic() + live_seconds
            receiver.deadline = receiver.live_deadline
            receiver.live()
        receiver.manifest["collection_status"] = "completed" if receiver.manifest["files"] else "completed_without_data"
    except KeyboardInterrupt:
        receiver.manifest["collection_status"] = "interrupted"
    except Exception as exc:
        receiver.event("supplementary_collection_failed", error=str(exc))
        receiver.manifest["collection_status"] = "failed"
    finally:
        receiver.manifest["finished_at"] = base.utcnow()
        receiver.notification_log.close()
        receiver.checkpoint()
    print(json.dumps(receiver.manifest["status"], indent=2))
    return 1 if receiver.manifest["collection_status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
