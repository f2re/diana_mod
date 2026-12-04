# DIANA with WIS2 data and GUI screenshots

This directory contains the receiver, data adapters, and capture scripts used to
run this fork of DIANA 3.59.3 in a Linux workspace without a physical display.
The application is built from this checkout. The scripts do not create a cloud
VM or start GitHub Actions.

## Build and run

See [build-notes.md](build-notes.md) for the package requirements, pinned MET
Norway dependencies, installation prefixes, and the relocatable Debian package
prefix used in a workspace without system installation privileges.

After a successful build, load its generated environment:

```bash
source /absolute/path/to/build/diana-env.sh
```

Python adapters require `numpy`, `scipy`, `netCDF4`, `eccodes`, `h5py`, `pyproj`,
`requests`, `paho-mqtt>=2`, and `PySocks` when the environment uses an HTTP proxy.
Install them in a virtual environment and set `DIANA_PYTHON` to that interpreter.

```bash
"$DIANA_PYTHON" deploy/wis2-vm/collect-wis2.py \
  --output /absolute/path/to/data --seconds 360 --cache-fallback

"$DIANA_PYTHON" deploy/wis2-vm/prepare-data.py \
  --repo "$PWD" --data-dir /absolute/path/to/data \
  --output /absolute/path/to/prepared --allow-direct

bash deploy/wis2-vm/render-demo.sh \
  --manifest /absolute/path/to/prepared/products.json \
  --output /absolute/path/to/screenshots \
  --diana "$DIANA_BIN" --bdiana "$BDIANA_BIN"
```

The supplementary receiver `collect-europe-extra.py` collects a bounded set of
German, Belgian, and Polish observations. `prepare-data.py` accepts its output
using `--additional-data-dir`. Run each command with `--help` for the current
limits and options. A collector exits when its configured time limit expires;
these commands are not a continuously supervised service.

## What is received and displayed

| Product | Input and preparation | DIANA view |
| --- | --- | --- |
| Surface observations | SYNOP BUFR decoded with ecCodes; valid observations deduplicated by station and time | Synoptic station models |
| Observed sounding | TEMP BUFR pressure, temperature, dew point and wind; CF NetCDF profile | Aerological diagram with wind barbs |
| Radar | Actual ODIM HDF5 sweep; ray/gate geometry, gain/offset and missing values retained during sampling to a geographical grid | Radial velocity or reflectivity, according to the file's quantity |
| Forecast | Actual GRIB fields converted to a small CF NetCDF area | Temperature, sea-level pressure and wind |

DIANA does not subscribe to MQTT itself. The receiver connects to the public
WIS2 Global Broker, retains the original notification, downloads its HTTPS data
link, and records hashes and provenance. The adapters prepare formats accepted
by DIANA. In the verified run, live notifications delivered Belgian radar and
German SYNOP data. TEMP and additional SYNOP came directly from the WIS2 Global
Cache; GFS forecasts came directly from NOAA. Those paths remain distinct in
the manifests.

`wis2` denotes a file obtained from an actually received MQTT notification.
`direct_cache` denotes direct access to the public WIS2 Global Cache, and
`direct` denotes another documented open source. Archive fallback is disabled
unless explicitly requested. A connection alone is not counted as data receipt.

The examined Belgian radar files contained radial velocity. They must not be
labelled as precipitation, reflectivity, a CAPPI, or dealiased wind. Observation
and forecast times are taken from the data, not from the download date.

## Capturing the real interface

This branch adds `--screenshot-dir` and `--screenshot-delay-ms` to the GUI.
With `USE_PAINTGL=1`, DIANA uses its existing software painter. Qt's `offscreen`
platform creates the actual application widgets without an X server. Each PNG
is a `QWidget::grab()` of a visible DIANA window, including its controls.
`captures.json` records the window class, title, dimensions and capture time.

```bash
QT_QPA_PLATFORM=offscreen QT_QPA_OFFSCREEN_NO_GLX=1 USE_PAINTGL=1 \
  "$DIANA_BIN" --setup /absolute/path/to/prepared/forecast.setup \
  --quickmenu "WIS2 Europe" forecast \
  --screenshot-dir /absolute/path/to/new-capture --screenshot-delay-ms 7000
```

The renderer creates a fresh directory per attempt and applies an external
timeout. It requires successful exit, a capture manifest and valid PNG files.
Visual inspection is still required to confirm that the intended data loaded.
Separate `bdiana` images are labelled plot exports and are not GUI screenshots.

## Verification from the local deployment

DIANA's 10 CTest entries passed, covering 248 GTest cases and seven batch scripts.
All 11 tests for this fork's navigation changes passed. Six selected Fimex tests
using bundled fixtures also passed. The optional external upstream test archive
was not downloaded. GUI rendering and real WIS2 receipt were checked separately.

The deployment also exposed and fixed an empty-clipboard startup crash and a
missing include path in the navigation test target. System directories and
`HOME` are not changed by the build script.
