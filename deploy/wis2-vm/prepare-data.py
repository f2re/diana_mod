#!/usr/bin/env python3
"""Prepare verifiable, real meteorological data for DIANA 3.59.

No example weather is generated. Missing/unsupported products remain missing.
Input is collect-wis2.py's provenance.json. Direct NOAA/Natural Earth downloads
and historical MET Norway extracts require their respective explicit flags.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import zipfile

import numpy as np

UTC = dt.timezone.utc
EUROPE = (-15.0, 45.0, 33.0, 72.0)
MAP_URL = "https://naturalearth.s3.amazonaws.com/50m_cultural/ne_50m_admin_0_countries.zip"


def now():
    return dt.datetime.now(UTC).isoformat()


def iso(value):
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_bytes(data)
    temp.replace(path)


def write_json(path, value):
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def text_value(value):
    return value.decode(errors="replace") if isinstance(value, bytes) else str(value)


def safe_label(value):
    return re.sub(r'["\r\n<>]', "", str(value))


def fetch(url, destination, limit=64 * 1024 * 1024):
    import requests
    with requests.get(url, stream=True, timeout=(20, 80), headers={"User-Agent": "DIANA-real-data-demo/1.0"}) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(128 * 1024):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError(f"download exceeds {limit} bytes: {url}")
    atomic_bytes(destination, data)
    return {"path": str(Path(destination).resolve()), "url": url, "sha256": sha(destination),
            "bytes": len(data), "downloaded_at": now(), "source_mode": "direct"}


def nc_grid(path, longitude, latitude, fields, valid, source, reference=None):
    """Write actual samples on a regular longitude/latitude CF grid."""
    from netCDF4 import Dataset
    path = Path(path)
    temp = path.with_suffix(".part.nc")
    with Dataset(temp, "w", format="NETCDF3_64BIT_OFFSET") as n:
        n.Conventions = "CF-1.8"
        n.title = source
        n.history = f"{now()}: real source values converted for DIANA; no synthetic observations"
        n.createDimension("time", 1)
        n.createDimension("latitude", len(latitude))
        n.createDimension("longitude", len(longitude))
        t = n.createVariable("time", "f8", ("time",))
        t.standard_name, t.units, t.axis = "time", "seconds since 1970-01-01 00:00:00 +00:00", "T"
        t[:] = [valid.timestamp()]
        if reference is not None:
            r = n.createVariable("forecast_reference_time", "f8")
            r.standard_name, r.units = "forecast_reference_time", t.units
            r.assignValue(reference.timestamp())
        for name, values, unit, axis in [("longitude", longitude, "degrees_east", "X"), ("latitude", latitude, "degrees_north", "Y")]:
            v = n.createVariable(name, "f8", (name,))
            v.standard_name, v.units, v.axis = name, unit, axis
            v[:] = values
        for name, (array, units, standard_name) in fields.items():
            a = np.asarray(array, dtype=np.float32)
            if a.shape != (len(latitude), len(longitude)):
                raise ValueError(f"grid shape mismatch for {name}: {a.shape}")
            v = n.createVariable(name, "f4", ("time", "latitude", "longitude"), fill_value=np.float32(1e20))
            v.units, v.coordinates = units, "longitude latitude"
            if standard_name:
                v.standard_name = standard_name
            v[0] = np.ma.masked_invalid(a)
    temp.replace(path)


def profile_nc(path, pressure, temperature, dewpoint, u, v, lat, lon, station, valid, source):
    from netCDF4 import Dataset
    path = Path(path)
    temp = path.with_suffix(".part.nc")
    with Dataset(temp, "w", format="NETCDF3_64BIT_OFFSET") as n:
        n.Conventions, n.title, n.source = "CF-1.8", source, "observed radiosonde BUFR"
        n.history = f"{now()}: decoded BUFR pressure levels, sorted; duplicate pressures removed; no interpolation"
        for key, size in {"time": 1, "pressure": len(pressure), "y": 1, "x": 1, "two": 2, "nvcross": 1, "nvcross_strlen": 80}.items():
            n.createDimension(key, size)
        t = n.createVariable("time", "f8", ("time",))
        t.standard_name, t.units = "time", "seconds since 1970-01-01 00:00:00 +00:00"
        t[:] = [valid.timestamp()]
        p = n.createVariable("pressure", "f4", ("pressure",))
        p.standard_name, p.units, p.positive, p.axis = "air_pressure", "hPa", "down", "Z"
        p[:] = pressure
        for axis in ["x", "y"]:
            a = n.createVariable(axis, "f4", (axis,))
            a.standard_name, a.units, a.axis = f"projection_{axis}_coordinate", "1", axis.upper()
            a[:] = [0]
        for name, value, unit in [("longitude", lon, "degrees_east"), ("latitude", lat, "degrees_north")]:
            a = n.createVariable(name, "f8", ("y", "x"))
            a.standard_name, a.units = name, unit
            a[:] = [[value]]
        vn = n.createVariable("vcross_name", "S1", ("nvcross", "nvcross_strlen"))
        vn.bounds = "vcross_bnds"
        vn[:] = np.frombuffer(station.encode("ascii", "replace")[:80].ljust(80, b"\0"), dtype="S1").reshape(1, 80)
        n.createVariable("vcross_bnds", "i4", ("nvcross", "two"))[:] = [[0, 0]]
        for name, values, unit, standard in [
            ("air_temperature_pl", temperature, "K", "air_temperature"),
            ("dew_point_temperature_pl", dewpoint, "K", "dew_point_temperature"),
            ("x_wind_pl", u, "m/s", "eastward_wind"),
            ("y_wind_pl", v, "m/s", "northward_wind"),
        ]:
            if values is None:
                continue
            a = n.createVariable(name, "f4", ("time", "pressure", "y", "x"), fill_value=np.float32(1e20))
            a.standard_name, a.units, a.coordinates = standard, unit, "longitude latitude"
            a[:] = np.ma.masked_invalid(np.asarray(values).reshape(1, -1, 1, 1))
    temp.replace(path)


def codes_array(e, handle, key):
    try:
        a = np.asarray(e.codes_get_array(handle, key), dtype=float)
        a[(np.abs(a) > 1e10) | (a == 2147483647) | ~np.isfinite(a)] = np.nan
        return a
    except Exception:
        return np.array([], dtype=float)


def codes_scalar(e, handle, key, default=None):
    try:
        return e.codes_get(handle, key)
    except Exception:
        return default


def first_value(e, handle, keys, default=np.nan):
    for key in keys:
        a = codes_array(e, handle, key)
        if len(a) and np.isfinite(a).any():
            return float(a[np.isfinite(a)][0])
    return default


def bufr_time(e, handle):
    values = []
    for key, default in [("year", None), ("month", None), ("day", None), ("hour", 0), ("minute", 0)]:
        value = first_value(e, handle, [key], default=np.nan)
        if not np.isfinite(value):
            value = codes_scalar(e, handle, "typical" + key.title(), default)
        if value is None:
            raise ValueError(f"BUFR has no usable observation {key}")
        values.append(int(value))
    return dt.datetime(*values, tzinfo=UTC)


def bufr_profile_levels(e, handle):
    """Associate level values by descriptor order, not by unequal array ranks.

    High resolution TEMP templates can contain extra pressure descriptors outside
    the repeated sounding sequence. Appending/truncating arrays would misalign
    measurements. Single-subset ranked descriptors retain their original order.
    """
    keys = {"pressure", "airTemperature", "dewpointTemperature", "windDirection", "windSpeed"}
    levels, current = [], None
    iterator = e.codes_bufr_keys_iterator_new(handle)
    try:
        while e.codes_bufr_keys_iterator_next(iterator):
            ranked = e.codes_bufr_keys_iterator_get_name(iterator)
            key = ranked.rsplit("#", 1)[-1]
            if key not in keys:
                continue
            value = float(e.codes_get(handle, ranked))
            if not np.isfinite(value) or abs(value) > 1e10 or value == 2147483647:
                value = np.nan
            if key == "pressure":
                if current:
                    levels.append(current)
                current = {key: value}
            elif current is not None:
                if key in current:
                    raise ValueError("ambiguous repeated temperature/wind descriptor within one pressure interval")
                current[key] = value
        if current:
            levels.append(current)
    finally:
        e.codes_bufr_keys_iterator_delete(iterator)
    return {k: np.array([level.get(k, np.nan) for level in levels]) for k in keys}


def bufr_subsets(e, file):
    """Yield independently decoded subsets, retaining original source files.

    Uses ECMWF's documented extractSubset/doExtractSubsets/codes_clone sequence:
    https://confluence.ecmwf.int/spaces/UDOC/pages/140393053/
    """
    while True:
        handle = e.codes_bufr_new_from_file(file)
        if handle is None:
            return
        count = int(e.codes_get(handle, "numberOfSubsets"))
        if count == 1:
            yield handle  # the consumer releases this handle
        else:
            try:
                e.codes_set(handle, "unpack", 1)
                for subset in range(1, count + 1):
                    e.codes_set(handle, "extractSubset", subset)
                    e.codes_set(handle, "doExtractSubsets", 1)
                    yield e.codes_clone(handle)
            finally:
                e.codes_release(handle)


def process_bufr(records, processed, errors):
    import eccodes as e
    aggregate, rows, sounding, row_sources, located_stations = {}, {}, [], {}, {}
    seen = set()
    source_records = {"synop": [], "temp": []}
    for record in records:
        kind = record.get("kind")
        if kind not in source_records:
            continue
        path = Path(record["path"])
        try:
            with path.open("rb") as f:
                for handle in bufr_subsets(e, f):
                    try:
                        raw = e.codes_get_message(handle)
                        digest = hashlib.sha256(raw).hexdigest()
                        if digest in seen:
                            continue
                        seen.add(digest)
                        e.codes_set(handle, "unpack", 1)
                        valid = bufr_time(e, handle)
                        lat = first_value(e, handle, ["latitude"])
                        lon = first_value(e, handle, ["longitude"])
                        # Do not turn displacement-only metadata into a station position.
                        if not np.isfinite(lat + lon) or not (-90 <= lat <= 90 and -180 <= lon <= 360):
                            continue  # empty/dummy subsets contain no plottable station
                        lon = (lon + 180) % 360 - 180
                        block = first_value(e, handle, ["blockNumber"])
                        number = first_value(e, handle, ["stationNumber"])
                        if np.isfinite(block + number):
                            station = f"{int(block):02d}{int(number):03d}"
                        else:
                            station = text_value(codes_scalar(e, handle, "wigosLocalIdentifierCharacter", digest[:10])).strip()
                        hour = valid.replace(minute=0, second=0, microsecond=0)
                        group = aggregate.setdefault((kind, hour), {})
                        count = int(codes_scalar(e, handle, "numberOfSubsets", 1))
                        # Retransmissions replace the same single station/same time.
                        key = (station, iso(valid)) if count == 1 else (digest,)
                        group[key] = raw
                        source_records[kind].append(record)
                        if not (EUROPE[0] <= lon <= EUROPE[1] and EUROPE[2] <= lat <= EUROPE[3]):
                            continue
                        if kind == "synop" and count == 1:
                            located_stations.setdefault(hour, set()).add(station)
                            t = first_value(e, handle, ["airTemperature", "airTemperatureAt2M"])
                            td = first_value(e, handle, ["dewpointTemperature", "dewPointTemperatureAt2M"])
                            p = first_value(e, handle, ["pressureReducedToMeanSeaLevel"])
                            dd = first_value(e, handle, ["windDirection"])
                            ff = first_value(e, handle, ["windSpeed"])
                            if not any(np.isfinite(value) for value in [t, td, p, dd, ff]):
                                continue
                            existing = rows.setdefault(hour, {}).get(station)
                            if existing is None or valid >= existing[0]:
                                new = [valid, lon, lat, station, t - 273.15, td - 273.15, p / 100, dd, ff]
                                sources = [record]
                                # Some bulletins split variables across messages for the
                                # same station and exact observation time. Preserve their
                                # available values without mixing different times.
                                if existing and valid == existing[0] and abs(lon-existing[1]) < 0.01 and abs(lat-existing[2]) < 0.01:
                                    filled = False
                                    for index in range(4, 9):
                                        if not np.isfinite(new[index]) and np.isfinite(existing[index]):
                                            new[index] = existing[index]
                                            filled = True
                                    if filled:
                                        sources += row_sources[(hour, station)]
                                rows[hour][station] = new
                                row_sources[(hour, station)] = sources
                        if kind == "temp" and count == 1:
                            levels = bufr_profile_levels(e, handle)
                            p = levels["pressure"]
                            t = levels["airTemperature"]
                            if len(p) != len(t) or len(p) < 8:
                                continue
                            good = np.isfinite(p) & np.isfinite(t) & (p > 3000) & (p < 110000) & (t > 140) & (t < 340)
                            indices = np.where(good)[0]
                            indices = indices[np.argsort(-p[indices], kind="stable")]
                            _, first = np.unique(p[indices], return_index=True)
                            indices = indices[np.sort(first)]
                            if len(indices) < 8:
                                continue
                            def aligned(key):
                                a = levels[key]
                                return a[indices] if len(a) == len(p) else None
                            td = aligned("dewpointTemperature")
                            dd, ff = aligned("windDirection"), aligned("windSpeed")
                            u = -ff * np.sin(np.deg2rad(dd)) if dd is not None and ff is not None else None
                            v = -ff * np.cos(np.deg2rad(dd)) if dd is not None and ff is not None else None
                            sounding.append({"valid": valid, "station": station, "lat": lat, "lon": lon,
                                             "pressure": p[indices] / 100, "temperature": t[indices], "dewpoint": td,
                                             "u": u, "v": v, "record": record})
                    except Exception as exc:
                        errors.append({"stage": "bufr_subset", "path": str(path), "error": str(exc)})
                    finally:
                        e.codes_release(handle)
        except Exception as exc:
            errors.append({"stage": "bufr", "path": str(path), "error": str(exc)})
    products = []
    source_records = {kind: list({r["path"]: r for r in sources}.values()) for kind, sources in source_records.items()}
    for (kind, hour), messages in aggregate.items():
        path = processed / f"{kind}_{hour:%Y%m%d%H}.bufr"
        atomic_bytes(path, b"".join(messages.values()))
    if rows:
        hour = max(rows)
        chosen = list(rows[hour].values())
        valid_time = max(row[0] for row in chosen)
        path = processed / f"synop_{valid_time:%Y%m%d%H%M}.txt"
        def fmt(x):
            return f"{x:.3f}" if np.isfinite(x) else "NaN"
        lines = ["[UNDEFINED NaN]", "[COLUMNS Date:d Time:t Lon:lon Lat:lat Id:s TTT:r TdTdTd:r PPPP:r dd:dd ff:ff]", "[DATA]"]
        for valid, lon, lat, station, *measurements in chosen:
            lines.append(f'{valid:%Y-%m-%d %H:%M:%S} {lon:.5f} {lat:.5f} "{safe_label(station)}" ' + " ".join(fmt(v) for v in measurements))
        atomic_bytes(path, ("\n".join(lines) + "\n").encode())
        sources = list({r["path"]: r for station in rows[hour] for r in row_sources[(hour, station)]}.values())
        modes = sorted({r.get("source_mode", "unknown") for r in sources})
        products.append({"id": "synop", "kind": "synop", "path": str(path), "valid_time": iso(valid_time), "stations": len(chosen),
                         "stations_with_location": len(located_stations.get(hour, [])),
                         "bounds": [min(row[1] for row in chosen)-1, max(row[1] for row in chosen)+1, min(row[2] for row in chosen)-1, max(row[2] for row in chosen)+1],
                         "observation_time_start": iso(min(row[0] for row in chosen)), "observation_time_end": iso(valid_time),
                         "title": "Surface observations / BUFR decoded by ecCodes", "source_mode": "+".join(modes),
                         "sources": sources, "transformation": "BUFR subsets decoded to DIANA ASCII; Kelvin to Celsius, Pa to hPa; latest usable observation per station within the latest available hour. Complementary parameters are merged only for the same station, coordinates and exact time. Original observation times retained. Stations without any selected parameter omitted; DIANA applies visual collision thinning."})
    if sounding:
        s = max(sounding, key=lambda a: (a["valid"], len(a["pressure"])))
        path = processed / "temp_profile.nc"
        profile_nc(path, s["pressure"], s["temperature"], s["dewpoint"], s["u"], s["v"], s["lat"], s["lon"], s["station"], s["valid"], "Observed TEMP / " + s["station"])
        products.append({"id": "sounding", "kind": "profile", "path": str(path), "station": s["station"], "valid_time": iso(s["valid"]),
                         "title": "Observed TEMP sounding / station " + s["station"], "levels": len(s["pressure"]),
                         "source_mode": s["record"].get("source_mode", "unknown"), "sources": [s["record"]],
                         "transformation": "BUFR to CF NetCDF; pressure sorted, repeated pressures removed; no interpolation"})
    return products


GRIB_NAMES = {
    "2t": ("air_temperature_2m", "K", "air_temperature"),
    "t2m": ("air_temperature_2m", "K", "air_temperature"),
    "msl": ("air_pressure_at_sea_level", "Pa", "air_pressure_at_mean_sea_level"),
    "prmsl": ("air_pressure_at_sea_level", "Pa", "air_pressure_at_mean_sea_level"),
    "10u": ("x_wind_10m", "m/s", "eastward_wind"),
    "10v": ("y_wind_10m", "m/s", "northward_wind"),
    "u10": ("x_wind_10m", "m/s", "eastward_wind"),
    "v10": ("y_wind_10m", "m/s", "northward_wind"),
}


def grid_samples(lon, lat, values, bounds=EUROPE, step=0.25):
    """Nearest actual grid samples, not a synthetic meteorological field."""
    from scipy.spatial import cKDTree
    west, east, south, north = bounds
    x = np.arange(west, east + step / 2, step)
    y = np.arange(south, north + step / 2, step)
    lon = (np.asarray(lon) + 180) % 360 - 180
    lat, values = np.asarray(lat), np.asarray(values)
    keep = (lon >= west - 2) & (lon <= east + 2) & (lat >= south - 2) & (lat <= north + 2) & np.isfinite(values)
    if not keep.any():
        raise ValueError("no source grid points in requested region")
    factor = math.cos(math.radians((south + north) / 2))
    tree = cKDTree(np.column_stack((lon[keep] * factor, lat[keep])))
    xx, yy = np.meshgrid(x, y)
    distance, indices = tree.query(np.column_stack((xx.ravel() * factor, yy.ravel())))
    result = values[keep][indices].reshape(xx.shape)
    result[distance.reshape(xx.shape) > 0.8] = np.nan
    return x, y, result


def process_grib(records, processed, errors):
    import eccodes as e
    groups = {}
    for record in records:
        if record.get("kind") != "forecast":
            continue
        try:
            with Path(record["path"]).open("rb") as f:
                while True:
                    h = e.codes_grib_new_from_file(f)
                    if h is None:
                        break
                    try:
                        name = str(codes_scalar(e, h, "shortName", ""))
                        if name not in GRIB_NAMES:
                            continue
                        valid = dt.datetime.strptime(f'{e.codes_get(h, "validityDate")}{int(e.codes_get(h, "validityTime")):04}', "%Y%m%d%H%M").replace(tzinfo=UTC)
                        reference = dt.datetime.strptime(f'{e.codes_get(h, "dataDate")}{int(e.codes_get(h, "dataTime")):04}', "%Y%m%d%H%M").replace(tzinfo=UTC)
                        lon = e.codes_get_array(h, "longitudes")
                        lat = e.codes_get_array(h, "latitudes")
                        values = np.asarray(e.codes_get_values(h), dtype=float)
                        missing = codes_scalar(e, h, "missingValue", 9999)
                        values[values == missing] = np.nan
                        x, y, array = grid_samples(lon, lat, values)
                        group = groups.setdefault((reference, valid), {"fields": {}, "sources": [], "x": x, "y": y})
                        field, units, standard = GRIB_NAMES[name]
                        group["fields"][field] = (array, units, standard)
                        group["sources"].append(record)
                    finally:
                        e.codes_release(h)
        except Exception as exc:
            errors.append({"stage": "grib", "path": record["path"], "error": str(exc)})
    if not groups:
        return []
    key = max(groups, key=lambda k: (len(groups[k]["fields"]), k))
    reference, valid = key
    group = groups[key]
    if "x_wind_10m" in group["fields"] and "y_wind_10m" in group["fields"]:
        u, v = group["fields"]["x_wind_10m"][0], group["fields"]["y_wind_10m"][0]
        group["fields"]["wind_speed_10m"] = (np.hypot(u, v), "m/s", "wind_speed")
    path = processed / "forecast.nc"
    nc_grid(path, group["x"], group["y"], group["fields"], valid, "NWP forecast, decoded from actual GRIB", reference)
    sources = list({r["path"]: r for r in group["sources"]}.values())
    model_label = "GFS_0.25_NOAA" if any(r.get("provider") == "NOAA GFS" for r in sources) else "NWP_WIS2_GRIB"
    product = {"id": "forecast", "kind": "forecast", "path": str(path), "fields": list(group["fields"]), "model_label": model_label, "map_view": "temperature",
             "valid_time": iso(valid), "reference_time": iso(reference), "title": "GFS forecast / 2m temperature (C) and MSLP (hPa)" if model_label == "GFS_0.25_NOAA" else "NWP forecast / 2m temperature (C) and MSLP (hPa)",
             "source_mode": "+".join(sorted({r.get("source_mode", "unknown") for r in sources})), "sources": sources,
             "transformation": "Actual GRIB samples on 0.25 degree Europe grid, nearest neighbour; gaps over 0.8 degree remain missing. Wind speed is the vector magnitude of the actual u/v components."}
    products = [product]
    if "wind_speed_10m" in group["fields"]:
        wind = dict(product)
        wind.update(id="forecast_wind", map_view="wind", title="10m wind speed (m/s), direction and MSLP (hPa)")
        products.append(wind)
    return products


def direct_gfs(raw, errors):
    """Discover a real published NOAA cycle; never assume wall clock availability."""
    import requests
    root = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/"
    page = requests.get(root, timeout=40)
    page.raise_for_status()
    dates = sorted(set(re.findall(r'gfs\.(\d{8})/', page.text)), reverse=True)[:2]
    for day in dates:
        listing = requests.get(root + f"gfs.{day}/", timeout=40)
        cycles = sorted(set(re.findall(r'href="(00|06|12|18)/"', listing.text)), reverse=True)
        for cycle in cycles:
            params = {"file": f"gfs.t{cycle}z.pgrb2.0p25.f006", "dir": f"/gfs.{day}/{cycle}/atmos",
                      "lev_2_m_above_ground": "on", "lev_10_m_above_ground": "on", "lev_mean_sea_level": "on",
                      "var_TMP": "on", "var_PRMSL": "on", "var_UGRD": "on", "var_VGRD": "on",
                      "subregion": "", "leftlon": "-15", "rightlon": "45", "toplat": "72", "bottomlat": "33"}
            url = requests.Request("GET", "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl", params=params).prepare().url
            destination = raw / f"gfs_{day}_{cycle}_f006.grib2"
            try:
                record = fetch(url, destination, 32 * 1024 * 1024)
                if b"GRIB" not in destination.read_bytes()[:256]:
                    raise ValueError("NOAA filter returned no GRIB message")
                record.update(kind="forecast", provider="NOAA GFS", data_datetime=None)
                write_json(destination.with_suffix(".provenance.json"), record)
                return [record]
            except Exception as exc:
                errors.append({"stage": "direct_gfs", "url": url, "error": str(exc)})
    return []


def process_radar(records, processed, errors):
    import h5py
    from pyproj import CRS, Transformer, Geod
    products, seen_fields = [], set()
    # Preserve evidence of live MQTT delivery when a cache download of the same
    # quantity is also available. All displayed times remain the file's times.
    for record in sorted(records, key=lambda r: r.get("source_mode") == "wis2", reverse=True):
        if record.get("kind") != "radar":
            continue
        try:
            with h5py.File(record["path"], "r") as h:
                candidates = []
                for key in h:
                    if not key.startswith("dataset"):
                        continue
                    dataset = h[key]
                    for name in dataset:
                        if not name.startswith("data") or "what" not in dataset[name] or "data" not in dataset[name]:
                            continue
                        what = dataset[name]["what"].attrs
                        quantity = text_value(what.get("quantity", ""))
                        if quantity in {"DBZH", "TH", "DBZV", "TV", "VRADH", "VRAD", "VRADV"}:
                            elevation = float(dataset["where"].attrs.get("elangle", 0)) if "where" in dataset else 0
                            candidates.append((elevation, quantity != "DBZH", dataset, dataset[name], quantity))
                if not candidates:
                    raise ValueError("no supported ODIM reflectivity or radial velocity dataset")
                elevation, _, dataset, data_group, quantity = min(candidates, key=lambda a: (a[0], a[1]))
                field = "radial_velocity" if quantity.startswith("VRAD") else "reflectivity"
                if field in seen_fields:
                    continue
                values = np.asarray(data_group["data"], dtype=float)
                attrs = data_group["what"].attrs
                missing = (values == attrs.get("nodata", -99999)) | (values == attrs.get("undetect", -99998))
                values = values * float(attrs.get("gain", 1)) + float(attrs.get("offset", 0))
                values[missing] = np.nan
                where = dataset["where"].attrs if "where" in dataset else h["where"].attrs
                if "nrays" not in where or "nbins" not in where:
                    raise ValueError("Cartesian ODIM requires a separate verified projection adapter; not interpreted as polar")
                root_where = h["where"].attrs
                lat0, lon0 = float(root_where["lat"]), float(root_where["lon"])
                nrays, nbins = int(where["nrays"]), int(where["nbins"])
                if values.shape != (nrays, nbins):
                    raise ValueError("ODIM array does not match nrays/nbins")
                rstart, rscale = float(where.get("rstart", 0)) * 1000, float(where["rscale"])
                radius = rstart + rscale * nbins
                geod = Geod(ellps="WGS84")
                lons, lats, _ = geod.fwd(np.full(72, lon0), np.full(72, lat0), np.arange(0, 360, 5), np.full(72, radius))
                x = np.arange(max(EUROPE[0], min(lons)), min(EUROPE[1], max(lons)), 0.015)
                y = np.arange(max(EUROPE[2], min(lats)), min(EUROPE[3], max(lats)), 0.010)
                if len(x) == 0 or len(y) == 0:
                    raise ValueError("radar coverage is outside Europe")
                transform = Transformer.from_crs(CRS.from_epsg(4326), CRS.from_proj4(f"+proj=aeqd +lat_0={lat0} +lon_0={lon0} +datum=WGS84 +units=m"), always_xy=True)
                xx, yy = transform.transform(*np.meshgrid(x, y))
                ground = np.hypot(xx, yy)
                effective_earth = 6371000 * 4 / 3
                angle = math.radians(elevation)
                slant = effective_earth * np.sin(ground / effective_earth) / np.cos(angle + ground / effective_earth)
                az = np.degrees(np.arctan2(xx, yy)) % 360
                if "how" in dataset and "startazA" in dataset["how"].attrs and "stopazA" in dataset["how"].attrs:
                    a0 = np.asarray(dataset["how"].attrs["startazA"])
                    a1 = np.asarray(dataset["how"].attrs["stopazA"])
                    angles = (a0 + ((a1 - a0 + 180) % 360 - 180) / 2) % 360
                    geometry = "ODIM startazA/stopazA ray centres"
                else:
                    angles = (np.arange(nrays) + 0.5) * 360 / nrays
                    geometry = "regular full-circle ODIM ray centres; no per-ray angles supplied"
                order = np.argsort(angles)
                sorted_angles = angles[order]
                extended = np.r_[sorted_angles[-1] - 360, sorted_angles, sorted_angles[0] + 360]
                indices = np.searchsorted(extended, az)
                left = np.clip(indices - 1, 0, len(extended) - 1)
                right = np.clip(indices, 0, len(extended) - 1)
                nearest = np.where(abs(extended[left] - az) <= abs(extended[right] - az), left, right)
                ray = order[(nearest - 1) % nrays]
                gate = np.floor((slant - rstart) / rscale).astype(int)
                in_range = (gate >= 0) & (gate < nbins)
                result = values[ray, np.clip(gate, 0, nbins - 1)]
                result[~in_range] = np.nan
                w = dataset["what"].attrs if "what" in dataset else h["what"].attrs
                date = text_value(w.get("startdate", h["what"].attrs["date"]))
                time = text_value(w.get("starttime", h["what"].attrs["time"]))
                valid = dt.datetime.strptime(date + time, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
                if not np.isfinite(result).any():
                    raise ValueError("all radar samples are nodata or below detection threshold")
                velocity = quantity.startswith("VRAD")
                field, units = ("radial_velocity", "m/s") if velocity else ("reflectivity", "dBZ")
                pid = "radar_velocity" if velocity else "radar_reflectivity"
                path = processed / (pid + ".nc")
                nyquist = float(dataset["how"].attrs["NI"]) if velocity and "how" in dataset and "NI" in dataset["how"].attrs else None
                site_match = re.search(r"PLC:([^,]+)", text_value(h["what"].attrs.get("source", "")))
                site = site_match.group(1) if site_match else "Radar"
                model_label = re.sub(r"[^A-Za-z0-9_]", "_", ("WIS2_" if record.get("source_mode") == "wis2" else "CACHE_") + site)
                nc_grid(path, x, y, {field: (result, units, "")}, valid, f"ODIM {quantity}, lowest available sweep {elevation:g} degrees")
                products.append({"id": pid, "kind": "radar", "path": str(path), "valid_time": iso(valid), "quantity": quantity,
                         "field": field, "units": units, "nyquist_velocity_ms": nyquist, "model_label": model_label, "radar_site": site,
                         "elevation_deg": elevation, "title": f"Radar {quantity} / sweep {elevation:g} deg / {units}",
                         "source_mode": record.get("source_mode", "unknown"), "sources": [record], "bounds": [float(x[0]), float(x[-1]), float(y[0]), float(y[-1])],
                         "transformation": f"Polar sweep sampled onto lon/lat grid; nearest ray/gate; 4/3 Earth beam model; {geometry}. Nodata/undetect masked. This is a sweep, not CAPPI or rain rate. Radial velocity, where supplied, is retained without dealiasing."})
                seen_fields.add(field)
        except Exception as exc:
            errors.append({"stage": "radar", "path": record["path"], "error": str(exc)})
    return products


def archive_products(repo, processed, existing):
    """Operational MET Norway model extracts shipped by upstream for regression."""
    from netCDF4 import Dataset, num2date
    products = []
    for filename, kind in [("arome.nc", "forecast"), ("arome_vprof.nc", "profile")]:
        if kind in existing:
            continue
        source = repo / "test" / filename
        destination = processed / ("archive_" + filename)
        with Dataset(source) as n:
            institution = str(getattr(n, "institution", ""))
            if "Norwegian Meteorological Institute" not in institution:
                raise ValueError("archive extract has no expected MET Norway provenance")
            t = n.variables["time"]
            valid_cf = num2date(t[-1], t.units)
            valid = dt.datetime(valid_cf.year, valid_cf.month, valid_cf.day, valid_cf.hour, valid_cf.minute, tzinfo=UTC)
            with Dataset(destination, "w", format="NETCDF3_64BIT_OFFSET") as out:
                out.setncatts({k: n.getncattr(k) for k in n.ncattrs()})
                for name, d in n.dimensions.items():
                    out.createDimension(name, 1 if name == "time" else len(d))
                for name, v in n.variables.items():
                    attributes = {k: v.getncattr(k) for k in v.ncattrs() if k != "_FillValue"}
                    fill = {"fill_value": v.getncattr("_FillValue")} if "_FillValue" in v.ncattrs() else {}
                    a = out.createVariable(name, v.datatype, v.dimensions, **fill)
                    a.setncatts(attributes)
                    selection = tuple(slice(len(n.dimensions[d]) - 1, None) if d == "time" else slice(None) for d in v.dimensions)
                    a[...] = v[selection] if selection else v[...]
            bounds = [float(np.min(n["longitude"][:])) - 0.3, float(np.max(n["longitude"][:])) + 0.3, float(np.min(n["latitude"][:])) - 0.3, float(np.max(n["latitude"][:])) + 0.3]
            station = "".join(x.decode() for x in n["vcross_name"][0]).strip(" \x00") if kind == "profile" else None
        product = {"id": "archive_sounding" if kind == "profile" else "archive_forecast", "kind": kind, "path": str(destination),
                   "valid_time": iso(valid), "title": f"ARCHIVE {valid:%Y-%m-%d} / MET Norway {filename}", "source_mode": "archive", "bounds": bounds,
                   "sources": [{"path": str(source), "sha256": sha(source), "url": f"https://github.com/metno/diana/blob/8c820f312045d0b64f8426b3ee0a149329f6d36d/test/{filename}", "source_mode": "archive"}],
                   "transformation": "Unmodified meteorological values from upstream operational model extract; only one existing time selected; explicitly historical"}
        if station:
            product["station"] = station
        else:
            product["fields"] = ["air_temperature_pl"]
        products.append(product)
    return products


def replace_section(text, name, content):
    block = f"<{name}>\n{content}\n</{name}>"
    pattern = rf"^<{re.escape(name)}>[ \t]*$.*?^</{re.escape(name)}>[ \t]*$"
    return re.sub(pattern, lambda _: block, text, flags=re.S | re.M) if re.search(pattern, text, flags=re.S | re.M) else text + "\n" + block + "\n"


def configure(repo, output, products, map_path):
    base = (repo / "etc/diana/diana.setup.in").read_text()
    # Avoid installation-specific template paths and the hard-coded BUFR_TABLES override.
    base = re.sub(r"^prefix\s*=.*?^THREDDS_MET_NO_DODSC.*?\n", f"share_diana_dir = {repo}/share/diana\nOPDATA = {output}/processed\n", base, flags=re.S | re.M)
    state = output / "state"
    for name in ["", "work", "cache", "docs"]:
        (state / name).mkdir(parents=True, exist_ok=True)
    (state / "diana.news").write_text("yy\n")
    base = replace_section(base, "BASIC", f"fontpath={repo}/share/diana/fonts\nobsPlotFilePath={repo}/share/diana\nimagepath={repo}/share/diana/images/\ndocpath={state}/docs\nhomedir={state}\nworkdir={state}/work\ncachedir={state}/cache\nlanguage=en")
    colours = re.search(r"^<COLOURS>(.*?)^</COLOURS>", base, flags=re.S | re.M).group(1)
    base = replace_section(base, "COLOURS", colours + "\ndemo_land=245,247,240\ndemo_coast=65,80,90\ndemo_grid=190,200,210\n")
    for section in ["FIELD_FILES", "OBSERVATION_FILES", "IMAGE", "VERTICAL_PROFILE_FILES", "VERTICAL_CROSSECTION_FILES", "SPECTRUM_FILES", "OBJECTS", "EDIT"]:
        base = replace_section(base, section, "")
    base = replace_section(base, "MAP_TYPE", f"map=NaturalEarth type=shape file={map_path}\ncontour=on cont.colour=demo_coast cont.linewidth=1 land=on land.colour=demo_land" if map_path else "")
    base = replace_section(base, "PALETTES", "temperature=49:54:149,69:117:180,116:173:209,171:217:233,224:243:248,255:255:191,254:224:144,253:174:97,244:109:67,215:48:39,165:0:38\nradar=200:230:255,100:190:255,0:120:230,0:180:90,100:220:40,255:235:0,255:165:0,240:70:20,200:0:30,160:0:150\nvelocity=31:59:137,45:92:170,67:128:194,99:159:210,137:188:224,174:211:235,210:231:244,239:246:250,250:244:239,244:219:205,235:184:161,222:142:118,204:97:78,181:58:47,153:25:29,120:5:24")
    menus = ['"WIS2 Europe"']
    batch_dir = output / "batch"
    batch_dir.mkdir(exist_ok=True)
    for product in products:
        pid = product["id"]
        setup = base
        bounds = product.get("bounds", EUROPE)
        west, east, south, north = bounds
        area = f'name=Demo proj4string="+proj=longlat +datum=WGS84 +no_defs" rect={west}:{east}:{south}:{north}'
        setup = replace_section(setup, "MAP_AREA", area)
        commands = ["AREA name=Demo"]
        if map_path:
            commands.append("MAP map=NaturalEarth backcolour=white contour=on cont.colour=demo_coast cont.linewidth=1 cont.zorder=2 land=on land.colour=demo_land land.zorder=0")
        commands.append("MAP lon=on lon.colour=demo_grid lon.density=10 lon.zorder=1 lat=on lat.colour=demo_grid lat.density=10 lat.zorder=1 frame=on")
        kind = product["kind"]
        if kind == "synop":
            pattern = Path(product["path"]).parent / "synop_[yyyymmddHHMM].txt"
            setup = replace_section(setup, "OBSERVATION_FILES", f"PROD=synop:WIS2Synop\nPROD=list:WIS2Synop\nascii={pattern}\ntimerange=-60,60")
            commands.append("OBS plot=Synop data=WIS2Synop parameter=Wind,TTT,TdTdTd,PPPP,Id colour=black density=1.5 scale=0.8 timediff=60 tempprecision=true")
        elif kind in {"forecast", "radar"}:
            model = product.get("model_label", "Radar" if kind == "radar" else "NWP")
            setup = replace_section(setup, "FIELD_FILES", f"filegroup=Demo\nm={model} t=netcdf f={product['path']}")
            if kind == "radar":
                if product.get("field") == "radial_velocity":
                    commands.append(f"FIELD model={model} parameter=radial_velocity plottype=fill_cell palettecolours=velocity line.values=-8,-7,-6,-5,-4,-3,-2,-1,0,1,2,3,4,5,6,7,8 table=1 alpha=220 undef.masking=0")
                else:
                    commands.append(f"FIELD model={model} parameter=reflectivity plottype=fill_cell palettecolours=radar line.values=-10,0,5,10,15,20,25,30,35,40,45,50,55,60 table=1 alpha=220 undef.masking=0")
            else:
                fields = product.get("fields", [])
                wind_view = product.get("map_view") == "wind"
                if wind_view:
                    commands.append(f"FIELD model={model} parameter=wind_speed_10m plottype=fill_cell palettecolours=radar line.values=0,2,4,6,8,10,12,14,16,20,24,28 table=1 undef.masking=0")
                elif "air_temperature_2m" in fields:
                    commands.append(f"FIELD model={model} parameter=air_temperature_2m units=celsius plottype=fill_cell palettecolours=temperature line.values=-30,-25,-20,-15,-10,-5,0,5,10,15,20,25,30 table=1 undef.masking=0")
                elif "air_temperature_pl" in fields:
                    commands.append(f"FIELD model={model} parameter=air_temperature_pl vcoord=pressure vlevel=850hPa units=celsius plottype=fill_cell palettecolours=temperature line.interval=2 table=1 undef.masking=0")
                if "air_pressure_at_sea_level" in fields:
                    commands.append(f"FIELD model={model} plot=MSLP colour=black line.interval=5 value.label=1 linewidth=1")
                if wind_view and "x_wind_10m" in fields and "y_wind_10m" in fields:
                    commands.append(f"FIELD model={model} plot=WIND.10M colour=black density=8 linewidth=1")
        elif kind == "profile":
            model = "ARCHIVE_AROME_PROFILE" if product["source_mode"] == "archive" else "Observed_TEMP_BUFR"
            setup = replace_section(setup, "VERTICAL_PROFILE_FILES", f"m={model} t=netcdf f={product['path']}")
            original = re.search(r"<VERTICAL_PROFILE_COMPUTATIONS>(.*?)</VERTICAL_PROFILE_COMPUTATIONS>", setup, flags=re.S).group(1)
            setup = replace_section(setup, "VERTICAL_PROFILE_COMPUTATIONS", original + "\nvp_dew_point_temperature_celsius=convert_unit(dew_point_temperature_pl,celsius)\n")
            commands = ["VPROF", "MODELS=" + model, "STATION=" + product["station"], "tttt=on tdtd=on wind=on kindex=on text=on geotext=on diagramtype=3 tangle=45 pminDiagram=100 pmaxDiagram=1050 tminDiagram=-40 tmaxDiagram=40 dataColour=red dataLinewidth=3 backgroundColour=white"]
        if kind != "profile":
            title = safe_label(product["title"] + " | " + product["source_mode"] + " | " + product["valid_time"])
            commands.extend(['LABEL data font=BITMAPFONT fontsize=10', f'LABEL text="{title}" tcolour=black fcolour=white:220 polystyle=fill halign=left valign=top font=BITMAPFONT fontsize=12'])
            if kind in {"forecast", "radar"}:
                commands.append('LABEL anno=<table> tcolour=black fcolour=white:235 polystyle=fill halign=right valign=bottom font=BITMAPFONT fontsize=10')
        item = pid
        menus.extend([">" + item] + commands)
        product["menu"], product["item"] = "WIS2 Europe", item
        setup_path = output / f"{pid}.setup"
        setup = replace_section(setup, "QUICKMENUS", f"file={output}/demo.quick")
        setup_path.write_text(setup)
        product["setup"] = str(setup_path)
        product["commands"] = commands
        plot = "VPROF.PLOT" if kind == "profile" else "PLOT"
        endplot = "ENDPLOT"
        batch = ["buffersize=1400x1000", "output=PNG", "failonmissingdata=yes", f"filename={output}/exports/{pid}_bdiana_export.png", "settime=" + product["valid_time"].replace("T", " ").removesuffix("Z"), plot]
        batch.extend(commands[1:] if kind == "profile" else commands)
        batch.append(endplot)
        batch_path = batch_dir / (pid + ".input")
        batch_path.write_text("\n".join(batch) + "\n")
        product["batch"] = str(batch_path)
        product["sha256"] = sha(product["path"]) if product.get("path") else None
    (output / "demo.quick").write_text("\n".join(menus) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--additional-data-dir", type=Path, action="append", default=[], help="additional collector output, repeatable; original provenance is not modified")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-direct", action="store_true", help="allow Natural Earth map and actual NOAA GFS HTTPS fallback")
    parser.add_argument("--allow-archive", action="store_true", help="allow explicitly labelled historical MET Norway model extracts")
    args = parser.parse_args()
    repo, data, output = args.repo.resolve(), args.data_dir.resolve(), args.output.resolve()
    for p in [output, output / "processed", output / "raw-direct", output / "exports", output / "maps"]:
        p.mkdir(parents=True, exist_ok=True)
    processed = output / "processed"
    provenance_file = data / "provenance.json"
    provenance = json.loads(provenance_file.read_text()) if provenance_file.exists() else {"files": []}
    records = provenance.get("files", []) if isinstance(provenance, dict) else provenance
    records = [dict(r) for r in records if r.get("path")]
    for r in records:
        path = Path(r["path"])
        r["path"] = str(path if path.is_absolute() else data / path)
    for additional in args.additional_data_dir:
        provenance_path = additional.resolve() / "provenance.json"
        additional_records = json.loads(provenance_path.read_text()).get("files", [])
        for original in additional_records:
            if original.get("path"):
                record = dict(original)
                path = Path(record["path"])
                record["path"] = str(path if path.is_absolute() else additional.resolve() / path)
                records.append(record)
    if (output / "products.json").exists():
        previous = json.loads((output / "products.json").read_text())
        for product in previous.get("products", []):
            for record in product.get("sources", []):
                path = Path(record.get("path", ""))
                if record.get("source_mode") == "direct" and path.is_file() and output / "raw-direct" in path.parents:
                    records.append(record)
    records = list({r["path"]: r for r in records}.values())
    errors, products, maps = [], [], []
    if (output / "maps" / "provenance.json").exists():
        maps = json.loads((output / "maps" / "provenance.json").read_text())
    if not maps and (output / "maps" / "naturalearth.zip").exists():
        archive = output / "maps" / "naturalearth.zip"
        maps = [{"path": str(archive), "url": MAP_URL, "sha256": sha(archive), "bytes": archive.stat().st_size, "source_mode": "direct", "downloaded_at": None}]
        write_json(output / "maps" / "provenance.json", maps)
    map_path = next((output / "maps").glob("*.shp"), None)
    if args.allow_direct and not map_path:
        try:
            archive = output / "maps" / "naturalearth.zip"
            meta = fetch(MAP_URL, archive, 16 * 1024 * 1024)
            with zipfile.ZipFile(archive) as z:
                for item in z.infolist():
                    name = Path(item.filename).name
                    if name.endswith((".shp", ".shx", ".dbf", ".prj", ".cpg")):
                        atomic_bytes(output / "maps" / name, z.read(item))
            map_path = next((output / "maps").glob("*.shp"))
            maps.append(meta)
            write_json(output / "maps" / "provenance.json", maps)
        except Exception as exc:
            errors.append({"stage": "naturalearth", "error": str(exc)})
    for name, function in [("bufr", process_bufr), ("radar", process_radar), ("grib", process_grib)]:
        try:
            products.extend(function(records, processed, errors))
        except Exception as exc:
            errors.append({"stage": name, "error": str(exc)})
    if args.allow_direct and not any(p["kind"] == "forecast" for p in products):
        try:
            direct = direct_gfs(output / "raw-direct", errors)
            records.extend(direct)
            products.extend(process_grib(direct, processed, errors))
        except Exception as exc:
            errors.append({"stage": "direct_gfs", "error": str(exc)})
    if args.allow_archive:
        try:
            products.extend(archive_products(repo, processed, {p["kind"] for p in products}))
        except Exception as exc:
            errors.append({"stage": "archive", "error": str(exc)})
    configure(repo, output, products, map_path)
    manifest = {"created_at": now(), "repository": str(repo), "data_provenance": str(provenance_file),
                "additional_data_provenance": [str(p.resolve() / "provenance.json") for p in args.additional_data_dir], "map_sources": maps,
                "products": products, "missing_products": [k for k in ["synop", "radar", "profile", "forecast"] if not any(p["kind"] == k for p in products)],
                "errors": errors, "capture_status": "not_rendered", "notes": ["No synthetic meteorological data.", "direct/direct_cache are not evidence of live MQTT delivery.", "Archive products are historical, not current observations or forecasts."]}
    write_json(output / "products.json", manifest)
    print(json.dumps({"manifest": str(output / "products.json"), "products": [p["id"] for p in products], "missing": manifest["missing_products"], "errors": errors}, ensure_ascii=False, indent=2))
    return 0 if products else 2


if __name__ == "__main__":
    sys.exit(main())
