#!/usr/bin/env python3
"""Collect a small, auditable sample of real WIS2 data for the DIANA demo.

This is a bounded demonstration receiver, not an operational WIS2 service.
Requirements: paho-mqtt >= 2, requests. Public broker credentials are intentional.

Live receipt, direct Global Cache retrieval and explicit direct URLs are recorded
separately. A catalogue entry or a successful MQTT connection is never counted as
a received data file. No synthetic meteorological data is produced.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import socket
import ssl
import sys
import threading
import time
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit
from urllib.request import getproxies, proxy_bypass
import xml.etree.ElementTree as ET


MIB = 1024 * 1024
CATALOGUE = "https://wis2-gdc.weather.gc.ca/collections/wis2-discovery-metadata/items/"
S3 = "https://wis2globalcache.s3.us-east-1.amazonaws.com/"
S3_REFERENCE = "https://registry.opendata.aws/wis2-global-cache/"
SOURCES = {
    "synop": {
        "topic": "cache/a/wis2/it-meteoam/data/core/weather/surface-based-observations/synop",
        "metadata_id": "urn:wmo:md:it-meteoam:observations.surface.synop-bufr",
        "max_files": 16, "max_bytes": 2 * MIB, "formats": ["bufr"],
    },
    "temp": {
        "topic": "cache/a/wis2/it-meteoam/data/core/weather/surface-based-observations/temp",
        "metadata_id": "urn:wmo:md:it-meteoam:observations.surface.temp-bufr",
        "max_files": 8, "max_bytes": 8 * MIB, "formats": ["bufr"],
    },
    "radar": {
        "topic": "cache/a/wis2/be-rmib/data/core/weather/experimental/bel-radar",
        "metadata_id": "urn:wmo:md:be-rmib:be-radar",
        "max_files": 2, "max_bytes": 32 * MIB, "formats": ["hdf5", "gzip"],
    },
    "forecast": {
        "topic": "cache/a/wis2/int-ecmwf/data/core/weather/prediction/forecast/medium-range/deterministic/global",
        "metadata_id": "urn:wmo:md:int-ecmwf:ifs:oper:short-forecast",
        "max_files": 1, "max_bytes": 48 * MIB, "formats": ["grib"],
    },
}
BROKERS = [
    ("globalbroker.meteo.fr", 443, "websockets"),
    ("globalbroker.meteo.fr", 8883, "tcp"),
    ("globalbroker.inmet.gov.br", 443, "websockets"),
]
OFFICIAL_DOMAINS = (
    "meteo.be", "meteoam.it", "ecmwf.int", "dwd.de", "wis.cma.cn",
    "metoffice.gov.uk", "nws.noaa.gov", "jma.go.jp", "kma.go.kr",
    "ncm.gov.sa", "weather.gc.ca", "met.no",
)
OFFICIAL_CACHE_HOSTS = {
    "wis2globalcache.s3.us-east-1.amazonaws.com", "wis2globalcache.s3.amazonaws.com",
}


def utcnow():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def payload_format(head: bytes):
    # Some WMO bulletins include a short transmission header before BUFR/GRIB.
    if b"BUFR" in head[:1024]:
        return "bufr"
    if b"GRIB" in head[:1024]:
        return "grib"
    if head.startswith(b"\x89HDF\r\n\x1a\n"):
        return "hdf5"
    if head.startswith((b"CDF\x01", b"CDF\x02", b"CDF\x05")):
        return "netcdf"
    if head.startswith(b"\x1f\x8b"):
        return "gzip"
    if head.startswith(b"BZh"):
        return "bzip2"
    return "unknown"


def validate_url(url: str):
    """Reject credentialed, local and non-HTTPS URLs before every redirect hop."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Only absolute HTTPS data URLs are accepted")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Credentialed URLs and URL fragments are not accepted")
    if parsed.port not in (None, 443):
        raise ValueError("Only HTTPS port 443 is accepted")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("Local hostnames are not accepted")
    # In managed environments DNS may intentionally be resolved by the configured
    # HTTPS proxy. Permit that standard route only for these official providers.
    # Do not invent a proxy or disable any network controls.
    official = host in OFFICIAL_CACHE_HOSTS or any(host == d or host.endswith("." + d) for d in OFFICIAL_DOMAINS)
    if official and getproxies().get("https") and not proxy_bypass(host):
        return url
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("Target must resolve exclusively to public IP addresses")
    return url


class Receiver:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.output).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "raw").mkdir(exist_ok=True)
        (self.root / "listings").mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.pending = queue.Queue(maxsize=200)
        self.seen = {}
        self.received_count = {kind: 0 for kind in SOURCES}
        self.live_counts = {kind: 0 for kind in SOURCES}
        self.total_bytes = 0
        self.http_bytes = 0
        self.notification_bytes = 0
        self.notification_count = 0
        self.http_session = None
        self.notification_log = (self.root / "raw_notifications.jsonl").open("w", encoding="utf-8")
        self.start = time.monotonic()
        self.live_deadline = self.start + args.seconds
        self.deadline = self.live_deadline + (args.fallback_seconds if args.cache_fallback or args.direct else 0)
        self.manifest = {
            "schema_version": 1,
            "started_at": utcnow(), "finished_at": None,
            "mode": "bounded_real_data_demonstration",
            "collection_status": "running",
            "sources": {
                k: dict(v, catalogue_url=CATALOGUE + quote(v["metadata_id"], safe="") + "?f=html")
                for k, v in SOURCES.items()
            },
            "limits": {
                "mqtt_seconds": args.seconds, "fallback_seconds": args.fallback_seconds,
                "total_download_bytes": args.max_total_mib * MIB,
                "single_download_seconds": 45,
                "notification_count": 1500, "notification_bytes": 8 * MIB,
                "cache_listing_pages_per_prefix": 2, "cache_listing_keys_per_page": 250,
            },
            "broker_attempts": [], "files": [], "events": [], "status": {},
            "notes": [
                "source_mode=wis2 means a real MQTT WNM was received and its data URL downloaded.",
                "source_mode=direct_cache means direct HTTPS retrieval from a public WIS2 cache; it does not prove live MQTT reception.",
                "source_mode=direct means an explicitly requested direct source, without a WIS2 receipt claim.",
                "Payload format is detected from bytes; successful parsing/rendering is checked separately by the DIANA adapter.",
                "data_datetime remains null unless supplied by a real WNM; adapters must decode observation/forecast valid time.",
            ],
        }
        self.checkpoint()

    def event(self, code, **detail):
        item = dict(at=utcnow(), code=code, **detail)
        with self.lock:
            if len(self.manifest["events"]) < 1800:
                self.manifest["events"].append(item)
        if code not in ("duplicate", "quota_reached", "metadata_mismatch"):
            print(json.dumps(item, ensure_ascii=False), flush=True)

    def checkpoint(self):
        with self.lock:
            counts = {k: {"wis2": 0, "direct_cache": 0, "direct": 0} for k in SOURCES}
            for entry in self.manifest["files"]:
                if entry["status"] != "downloaded":
                    continue
                counts[entry["kind"]][entry["source_mode"]] += 1
            self.manifest["status"] = {
                k: {
                    "notifications_received": self.received_count[k],
                    "files": counts[k],
                    "live_receipt_verified": counts[k]["wis2"] > 0,
                    "state": "downloaded" if sum(counts[k].values()) else "no_file_received",
                }
                for k in SOURCES
            }
            self.manifest["downloaded_payload_bytes"] = self.total_bytes
            self.manifest["http_body_bytes_read"] = self.http_bytes
            self.manifest["mqtt_notification_count"] = self.notification_count
            path = self.root / "provenance.json"
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)

    def on_message(self, client, userdata, message):
        kind = next((k for k, v in SOURCES.items() if v["topic"] == message.topic), None)
        if kind is None:
            return
        with self.lock:
            self.received_count[kind] += 1
            raw = bytes(message.payload)
            if len(raw) > 256 * 1024 or self.notification_count >= 1500 or self.notification_bytes + len(raw) > 8 * MIB:
                self.event("notification_limit", kind=kind, bytes=len(raw))
                return
            self.notification_count += 1
            self.notification_bytes += len(raw)
            try:
                notification = json.loads(raw)
            except (UnicodeError, ValueError):
                self.event("invalid_notification_json", kind=kind)
                notification = None
            envelope = {
                "received_at": utcnow(), "topic": message.topic, "kind": kind,
                "qos": message.qos, "retain": bool(message.retain),
                "raw_payload_base64": base64.b64encode(raw).decode("ascii"),
                "notification": notification,
            }
            self.notification_log.write(json.dumps(envelope, ensure_ascii=False) + "\n")
            self.notification_log.flush()
        if isinstance(notification, dict):
            try:
                self.pending.put_nowait((kind, envelope))
            except queue.Full:
                self.event("notification_queue_full", kind=kind)

    def open_http(self, url, timeout=10):
        import requests
        if self.http_session is None:
            self.http_session = requests.Session()
        for _ in range(5):
            validate_url(url)
            response = self.http_session.get(
                url, stream=True, allow_redirects=False, timeout=(timeout, timeout),
                headers={"User-Agent": "DIANA-WIS2-bounded-demo/1.0", "Accept-Encoding": "identity"},
            )
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise ValueError("Redirect without Location")
                url = urljoin(url, location)
                continue
            try:
                response.raise_for_status()
            except Exception:
                response.close()
                raise
            return response, url
        raise ValueError("Too many redirects")

    def read_http(self, url, cap, deadline, destination=None):
        """Bound bytes even when Content-Length is absent or incorrect."""
        if time.monotonic() >= deadline:
            raise TimeoutError("Collection deadline reached")
        response, final_url = self.open_http(url, timeout=min(10, max(1, deadline - time.monotonic())))
        received = 0
        body = bytearray() if destination is None else None
        stream = None
        try:
            length = response.headers.get("Content-Length")
            if length and int(length) > cap:
                raise ValueError(f"Content-Length {length} exceeds cap {cap}")
            if destination is not None:
                stream = destination.open("wb")
            for chunk in response.iter_content(chunk_size=65536):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Download time cap reached")
                received += len(chunk)
                self.http_bytes += len(chunk)
                if received > cap or self.http_bytes > self.args.max_total_mib * MIB:
                    raise ValueError("Download byte budget exceeded")
                if stream is not None:
                    stream.write(chunk)
                else:
                    body.extend(chunk)
            return (bytes(body) if body is not None else None), final_url, dict(response.headers), received
        finally:
            response.close()
            if stream is not None:
                stream.close()

    def download(self, kind, url, source_mode, provenance, declared_size=None):
        count = sum(e["kind"] == kind and e["status"] == "downloaded" for e in self.manifest["files"])
        if count >= SOURCES[kind]["max_files"]:
            return False
        remaining = self.args.max_total_mib * MIB - self.http_bytes
        cap = min(SOURCES[kind]["max_bytes"], remaining)
        if cap <= 0:
            self.event("total_byte_budget_reached")
            return False
        try:
            too_large = declared_size is not None and int(declared_size) > cap
        except (ValueError, TypeError):
            self.event("invalid_declared_size", kind=kind)
            return False
        if too_large:
            self.event("declared_size_exceeds_cap", kind=kind, bytes=declared_size, cap=cap, url=url)
            return False
        directory = self.root / "raw" / kind
        directory.mkdir(exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", unquote(urlsplit(url).path.rsplit("/", 1)[-1]))[:160] or "payload"
        prefix = hashlib.sha256(url.encode()).hexdigest()[:12]
        partial = directory / f"{prefix}-{name}.part"
        deadline = min(self.live_deadline if source_mode == "wis2" else self.deadline, time.monotonic() + 45)
        try:
            _, final_url, headers, size = self.read_http(url, cap, deadline, partial)
            with partial.open("rb") as stream:
                head = stream.read(4096)
            detected = payload_format(head)
            if not size or detected not in SOURCES[kind]["formats"]:
                raise ValueError(f"Unexpected payload format {detected} ({headers.get('Content-Type')}) for {kind}")
            content = partial.read_bytes()  # bounded by the per-kind maximum above
            digest = hashlib.sha256(content).hexdigest()
            integrity = provenance.get("integrity")
            integrity_checked = False
            if isinstance(integrity, dict) and integrity.get("method", "").lower() in ("sha256", "sha512", "sha384"):
                method = integrity["method"].lower()
                actual = hashlib.new(method, content).digest()
                expected = str(integrity.get("value", ""))
                if expected not in (actual.hex(), base64.b64encode(actual).decode("ascii")):
                    raise ValueError("WNM checksum mismatch")
                integrity_checked = True
            if any(e["kind"] == kind and e["sha256"] == digest for e in self.manifest["files"]):
                self.event("duplicate", kind=kind, sha256=digest)
                return False
            extension = {"bufr": ".bufr", "grib": ".grib2", "hdf5": ".h5", "gzip": ".gz"}[detected]
            filename = f"{prefix}-{name}"
            if not filename.lower().endswith((extension, ".bufr4" if detected == "bufr" else extension)):
                filename += extension
            path = directory / filename
            os.replace(partial, path)
            entry = dict(
                kind=kind, path=str(path), relative_path=str(path.relative_to(self.root)),
                source_mode=source_mode, status="downloaded", url=url, final_url=final_url,
                downloaded_at=utcnow(), bytes=size, sha256=digest,
                media_type=headers.get("Content-Type", "").split(";", 1)[0],
                detected_format=detected, integrity_checked=integrity_checked,
                topic=None, metadata_id=None, data_id=None, pubtime=None, data_datetime=None,
            )
            entry.update(provenance)
            if entry.get("data_id"):
                for previous in self.manifest["files"]:
                    if previous.get("data_id") == entry["data_id"] and previous["status"] == "downloaded":
                        previous["status"] = "superseded"
            self.manifest["files"].append(entry)
            self.total_bytes += size
            if source_mode == "wis2":
                self.live_counts[kind] += 1
            self.event("file_downloaded", kind=kind, source_mode=source_mode, bytes=size, format=detected, path=str(path))
            self.checkpoint()
            return True
        except Exception as exc:
            self.event("download_failed", kind=kind, source_mode=source_mode, url=url, error=f"{type(exc).__name__}: {exc}")
            return False
        finally:
            partial.unlink(missing_ok=True)

    def consume(self, kind, envelope):
        notification = envelope["notification"]
        props = notification.get("properties", {})
        if not isinstance(props, dict):
            self.event("invalid_notification_properties", kind=kind)
            return
        metadata_id = props.get("metadata_id")
        # The ECMWF topic is shared by several products. Require the intended dataset.
        # Missing metadata is tolerated only on the other exact, single-product topics.
        if metadata_id and metadata_id != SOURCES[kind]["metadata_id"] or kind == "forecast" and metadata_id != SOURCES[kind]["metadata_id"]:
            self.event("metadata_mismatch", kind=kind, metadata_id=metadata_id)
            return
        data_id, pubtime = props.get("data_id"), props.get("pubtime")
        if not isinstance(data_id, str) or not isinstance(pubtime, str):
            self.event("missing_notification_identity", kind=kind)
            return
        try:
            timestamp = datetime.fromisoformat(pubtime.replace("Z", "+00:00")).timestamp()
        except ValueError:
            self.event("invalid_pubtime", kind=kind, pubtime=pubtime)
            return
        if self.seen.get(data_id, float("-inf")) >= timestamp:
            self.event("duplicate", kind=kind, data_id=data_id)
            return
        links = notification.get("links", [])
        if not isinstance(links, list):
            return
        if any(isinstance(link, dict) and link.get("rel") == "deletion" for link in links):
            self.seen[data_id] = timestamp
            for file in self.manifest["files"]:
                if file.get("data_id") == data_id:
                    file["status"] = "withdrawn_by_provider"
            self.event("provider_deletion", kind=kind, data_id=data_id)
            return
        selected = [link for link in links if isinstance(link, dict) and link.get("rel") in ("canonical", "update")]
        if len(selected) != 1 or not isinstance(selected[0].get("href"), str):
            self.event("missing_unique_download_link", kind=kind, data_id=data_id)
            return
        link = selected[0]
        provenance = {
            "topic": envelope["topic"], "metadata_id": metadata_id,
            "expected_metadata_id": SOURCES[kind]["metadata_id"],
            "data_id": data_id, "pubtime": pubtime,
            "data_datetime": props.get("datetime"),
            "start_datetime": props.get("start_datetime"), "end_datetime": props.get("end_datetime"),
            "received_at": envelope["received_at"], "notification_id": notification.get("id"),
            "geometry": notification.get("geometry"), "integrity": props.get("integrity"),
            "declared_media_type": link.get("type"), "link_relation": link.get("rel"),
            "wigos_station_identifier": props.get("wigos-station-identifier"),
        }
        if self.download(kind, link["href"], "wis2", provenance, link.get("length")):
            self.seen[data_id] = timestamp

    def live(self):
        if self.args.seconds == 0:
            self.event("mqtt_not_attempted", reason="--seconds=0")
            return
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:
            self.event("mqtt_unavailable", error=str(exc))
            return
        client = None
        for host, port, transport in BROKERS:
            if time.monotonic() >= self.live_deadline:
                break
            connected = threading.Event()
            attempt = dict(host=host, port=port, transport=transport, started_at=utcnow(), connected=False)
            self.manifest["broker_attempts"].append(attempt)
            try:
                client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"diana-demo-{os.getpid()}-{int(time.time())}", transport=transport)
                client.username_pw_set("everyone", "everyone")
                client.tls_set_context(ssl.create_default_context())
                if transport == "websockets":
                    client.ws_set_options(path="/mqtt")
                client.connect_timeout = 8
                client.on_message = self.on_message
                configured_proxy = getproxies().get("https") if not proxy_bypass(host) else None
                if configured_proxy:
                    import socks
                    proxy = urlsplit(configured_proxy)
                    if proxy.scheme not in ("http", "socks5", "socks5h") or not proxy.hostname:
                        raise ValueError("The configured HTTPS proxy scheme is not supported by paho/PySocks")
                    if transport != "websockets":
                        attempt["error"] = "Skipped non-443 MQTT while using the configured HTTPS proxy"
                        self.event("mqtt_connection_skipped", **attempt)
                        client = None
                        continue
                    client.proxy_set(
                        proxy_type=socks.HTTP if proxy.scheme == "http" else socks.SOCKS5,
                        proxy_addr=proxy.hostname, proxy_port=proxy.port or 80,
                        proxy_rdns=True,
                        proxy_username=unquote(proxy.username) if proxy.username else None,
                        proxy_password=unquote(proxy.password) if proxy.password else None,
                    )
                    attempt["used_environment_proxy"] = True

                def on_connect(c, userdata, flags, reason, properties):
                    attempt["connack"] = str(reason)
                    if reason.is_failure:
                        return
                    attempt["connected"] = True
                    attempt["connected_at"] = utcnow()
                    c.subscribe([(v["topic"], 1) for v in SOURCES.values()])
                    connected.set()

                client.on_connect = on_connect

                def on_subscribe(c, userdata, mid, reason_codes, properties):
                    attempt["subscription_ack"] = [str(code) for code in reason_codes]
                    self.event("mqtt_subscribed", host=host, reasons=attempt["subscription_ack"])

                def on_disconnect(c, userdata, flags, reason, properties):
                    self.event("mqtt_disconnected", host=host, reason=str(reason))

                client.on_subscribe = on_subscribe
                client.on_disconnect = on_disconnect
                client.connect(host, port, keepalive=30)
                client.loop_start()
                connected.wait(timeout=min(12, max(0, self.live_deadline - time.monotonic())))
                if connected.is_set():
                    self.event("mqtt_connected", host=host, port=port, transport=transport)
                    break
                attempt["error"] = "No successful CONNACK within 12 seconds; DNS/network/TLS/auth may be unavailable"
            except Exception as exc:
                attempt["error"] = f"{type(exc).__name__}: {exc}"
            if client is not None:
                client.disconnect()
                client.loop_stop()
                client = None
            self.event("mqtt_connection_failed", **attempt)
            if "403" in attempt.get("error", ""):
                self.event("mqtt_stopped_after_access_denial", reason="Network/server returned 403; no alternate route attempted")
                break
        if client is None:
            self.event("mqtt_no_connection")
            self.checkpoint()
            return
        try:
            while time.monotonic() < self.live_deadline:
                try:
                    kind, envelope = self.pending.get(timeout=min(1, max(0.01, self.live_deadline - time.monotonic())))
                except queue.Empty:
                    continue
                self.consume(kind, envelope)
                if all(self.live_counts[k] >= SOURCES[k]["max_files"] for k in SOURCES):
                    self.event("all_live_quotas_reached")
                    break
        finally:
            client.disconnect()
            client.loop_stop()
            self.event("mqtt_window_finished", notifications=self.notification_count, files=self.live_counts)
            self.checkpoint()

    def cache_fallback(self):
        """Narrow public S3 listing, never represented as a live WIS2 receipt.

        No forecast backfill by default: the ECMWF topic can contain large/shared
        products. The data adapter obtains a separately labelled CF subset when
        a useful complete GRIB file did not arrive live.
        """
        for kind in ("synop", "temp", "radar"):
            if any(e["kind"] == kind for e in self.manifest["files"]):
                continue
            if time.monotonic() >= self.deadline:
                self.event("fallback_deadline_reached")
                return
            tail = SOURCES[kind]["topic"].removeprefix("cache/a/wis2/") + "/"
            candidates = []
            for prefix in ("data/" + tail, tail):
                token = None
                for page in range(2):
                    params = {"list-type": "2", "prefix": prefix, "max-keys": "250"}
                    if token:
                        params["continuation-token"] = token
                    url = S3 + "?" + urlencode(params)
                    try:
                        body, _, _, _ = self.read_http(url, MIB, min(self.deadline, time.monotonic() + 15))
                        listing_path = self.root / "listings" / f"{kind}-{hashlib.sha256(prefix.encode()).hexdigest()[:8]}-{page}.xml"
                        listing_path.write_bytes(body)
                        root = ET.fromstring(body)
                        ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
                        for item in root.findall("s3:Contents", ns):
                            key = item.findtext("s3:Key", default="", namespaces=ns)
                            size = int(item.findtext("s3:Size", default="0", namespaces=ns))
                            modified = item.findtext("s3:LastModified", default="", namespaces=ns)
                            if key.startswith(prefix) and 0 < size <= SOURCES[kind]["max_bytes"]:
                                candidates.append((modified, key, size, str(listing_path)))
                        token = root.findtext("s3:NextContinuationToken", namespaces=ns)
                        self.event("cache_listing", kind=kind, prefix=prefix, page=page, candidates=len(candidates), listing_url=url)
                        if not token:
                            break
                    except Exception as exc:
                        self.event("cache_listing_failed", kind=kind, url=url, error=f"{type(exc).__name__}: {exc}")
                        if "403" in str(exc):
                            self.event("cache_stopped_after_access_denial", reason="HTTP 403; no alternate cache route attempted")
                            return
                        break
                if candidates:
                    break
            downloaded = 0
            for modified, key, size, listing_path in sorted(candidates, reverse=True)[:24]:
                if time.monotonic() >= self.deadline:
                    return
                provenance = {
                    "topic": None, "metadata_id": None, "data_id": None,
                    "pubtime": None, "data_datetime": None,
                    "expected_metadata_id": SOURCES[kind]["metadata_id"],
                    "expected_topic": SOURCES[kind]["topic"],
                    "cache_object_key": key, "cache_last_modified": modified,
                    "listing_path": listing_path, "source_reference": S3_REFERENCE,
                    "fallback_reason": "No live WIS2 file for this type in the bounded MQTT attempt",
                }
                if self.download(kind, S3 + quote(key, safe="/"), "direct_cache", provenance, size):
                    downloaded += 1
                if downloaded >= min(SOURCES[kind]["max_files"], 8 if kind == "synop" else 2):
                    break
            if not downloaded:
                self.event("cache_fallback_no_file", kind=kind)

    def run(self):
        try:
            self.live()
            self.deadline = min(self.deadline, time.monotonic() + self.args.fallback_seconds)
            if self.args.cache_fallback:
                self.cache_fallback()
            for specification in self.args.direct:
                kind, url = specification.split("=", 1)
                if kind not in SOURCES:
                    self.event("invalid_direct_kind", kind=kind)
                    continue
                if time.monotonic() >= self.deadline:
                    break
                self.download(kind, url, "direct", {
                    "source_reference": url,
                    "fallback_reason": "Explicit direct source requested on the command line; not a WIS2 notification",
                })
            self.manifest["collection_status"] = "completed" if self.manifest["files"] else "completed_without_data"
        except KeyboardInterrupt:
            self.manifest["collection_status"] = "interrupted"
        except Exception as exc:
            self.manifest["collection_status"] = "failed"
            self.event("collector_failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            self.manifest["finished_at"] = utcnow()
            self.notification_log.close()
            self.checkpoint()
        print(str(self.root / "provenance.json"), flush=True)
        return 0 if self.manifest["collection_status"] != "failed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="Fresh output directory for this bounded collection run")
    parser.add_argument("--seconds", type=int, default=360, help="Maximum MQTT window, 0..900 seconds (default 360)")
    parser.add_argument("--max-total-mib", type=int, default=128, help="HTTP body transfer cap, including failed attempts and listings")
    parser.add_argument("--cache-fallback", action="store_true", help="If a type has no live file, try bounded public Global Cache listing/download; labelled direct_cache")
    parser.add_argument("--fallback-seconds", type=int, default=120, help="Additional maximum fallback window (default 120 seconds)")
    parser.add_argument("--direct", action="append", default=[], metavar="KIND=HTTPS_URL", help="Optional explicitly labelled direct download (repeatable)")
    args = parser.parse_args()
    if not 0 <= args.seconds <= 900 or not 0 <= args.fallback_seconds <= 300 or not 1 <= args.max_total_mib <= 256:
        parser.error("Limits: --seconds 0..900, --fallback-seconds 0..300, --max-total-mib 1..256")
    if any("=" not in value for value in args.direct):
        parser.error("--direct must have the form KIND=HTTPS_URL")
    if (Path(args.output) / "provenance.json").exists():
        parser.error("Output already contains provenance.json; use a fresh directory to preserve earlier evidence")
    return Receiver(args).run()


if __name__ == "__main__":
    sys.exit(main())
