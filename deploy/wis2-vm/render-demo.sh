#!/usr/bin/env bash
# Capture the actual DIANA Qt interface. This requires the small --screenshot-dir
# addition in this branch. bdiana output is saved separately and labelled export.
set -euo pipefail
exec "${DIANA_PYTHON:-python3}" - "$@" <<'PY'
import argparse
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

parser = argparse.ArgumentParser(description="Capture real DIANA Qt widgets and optional bdiana exports")
parser.add_argument("--manifest", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--diana", default=os.environ.get("DIANA_BIN", "diana"))
parser.add_argument("--bdiana", default=os.environ.get("BDIANA_BIN", "bdiana"))
parser.add_argument("--delay-ms", type=int, default=7000)
parser.add_argument("--no-exports", action="store_true")
parser.add_argument("--products", help="comma separated product ids, default all available")
args = parser.parse_args()
manifest = json.loads(args.manifest.read_text())
output = args.output.resolve()
output.mkdir(parents=True, exist_ok=True)
environment = os.environ.copy()
environment.setdefault("QT_QPA_PLATFORM", "offscreen")
environment.setdefault("QT_QPA_OFFSCREEN_NO_GLX", "1")
environment["USE_PAINTGL"] = "1"
environment["LC_NUMERIC"] = "C"
environment.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
environment.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")
if not environment.get("XDG_RUNTIME_DIR"):
    runtime = output / "qt-runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    environment["XDG_RUNTIME_DIR"] = str(runtime)


def png_info(path):
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) < 33:
        raise ValueError("not a PNG file")
    width, height = struct.unpack(">II", data[16:24])
    if width < 300 or height < 200:
        raise ValueError("capture is too small to be a DIANA working window")
    return {"path": str(path), "bytes": len(data), "width": width, "height": height,
            "sha256": hashlib.sha256(data).hexdigest()}


def run(command, logfile, timeout=65):
    with logfile.open("w") as log:
        log.write("COMMAND " + json.dumps(command) + "\n")
        log.flush()
        try:
            result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=environment, timeout=timeout, cwd=output)
            return result.returncode
        except (subprocess.TimeoutExpired, OSError) as exc:
            log.write("\nCAPTURE ERROR " + str(exc) + "\n")
            return -1


results = []
selected = set(args.products.split(",")) if args.products else None
for product in manifest.get("products", []):
    pid = product["id"]
    if selected is not None and pid not in selected:
        continue
    destination = output / pid / dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination.mkdir(parents=True, exist_ok=True)
    log = destination / "diana.log"
    command = [args.diana, "--setup", product["setup"], "--lang", "en", "--instancename", "capture_" + pid,
               "--quickmenu", product["menu"], product["item"], "--screenshot-dir", str(destination),
               "--screenshot-delay-ms", str(args.delay_ms)]
    returncode = run(command, log, timeout=max(45, args.delay_ms // 1000 + 35))
    result = {"id": pid, "title": product["title"], "source_mode": product["source_mode"],
              "valid_time": product["valid_time"], "gui_returncode": returncode, "log": str(log),
              "capture_type": "Qt GUI widget capture", "platform": environment["QT_QPA_PLATFORM"],
              "screenshots": [], "exports": [], "needs_visual_review": True}
    capture_manifest = destination / "captures.json"
    if capture_manifest.exists():
        capture = json.loads(capture_manifest.read_text())
        result["qt_capture_manifest"] = str(capture_manifest)
        for window in capture.get("windows", []):
            file = Path(window.get("file", ""))
            path = file if file.is_absolute() else destination / file
            if window.get("saved") and path.is_file():
                try:
                    info = png_info(path)
                    info.update(window_title=window.get("title"), window_class=window.get("class"))
                    result["screenshots"].append(info)
                except Exception as exc:
                    result.setdefault("errors", []).append(str(exc))
    result["status"] = "captured_needs_visual_review" if returncode == 0 and result["screenshots"] else "capture_failed"
    if not args.no_exports:
        exporter = shutil.which(args.bdiana) or (args.bdiana if Path(args.bdiana).is_file() else None)
        if exporter:
            export_log = destination / "bdiana.log"
            exported = destination / (pid + "_bdiana_export.png")
            batch = destination / "bdiana.input"
            batch.write_text("\n".join("filename=" + str(exported) if line.startswith("filename=") else line for line in Path(product["batch"]).read_text().splitlines()) + "\n")
            export_rc = run([exporter, "--setup", product["setup"], "--input", str(batch)], export_log, timeout=45)
            result["bdiana_returncode"], result["bdiana_log"] = export_rc, str(export_log)
            if export_rc == 0 and exported.is_file():
                info = png_info(exported)
                info["capture_type"] = "bdiana plot export, not GUI screenshot"
                result["exports"].append(info)
    results.append(result)
    print(json.dumps({"id": pid, "status": result["status"], "screenshots": len(result["screenshots"]), "exports": len(result["exports"])}), flush=True)
    (output / "capture-results.json").write_text(json.dumps({"created_at": dt.datetime.now(dt.timezone.utc).isoformat(), "data_manifest": str(args.manifest.resolve()), "results": results}, indent=2))

parts = ['<!doctype html><html lang="ru"><meta charset="utf-8"><title>DIANA — реальные снимки интерфейса</title>',
         '<style>body{font:16px system-ui,sans-serif;max-width:1500px;margin:30px auto;padding:0 20px;color:#17212b;background:#f3f5f7}section{background:white;padding:20px;margin:24px 0;border:1px solid #ccd4dc}img{display:block;max-width:100%;height:auto;margin:15px 0}code{overflow-wrap:anywhere}small{color:#445}h1{font-size:28px}</style>',
         '<h1>DIANA — реальные снимки интерфейса</h1><p>Полные окна Qt от работающего приложения, платформа offscreen. Физический рабочий стол виртуальной машины не используется. Дополнительные графики bdiana помечены отдельно.</p>',
         '<p>Источник <code>wis2</code> означает загрузку по принятому MQTT-уведомлению; <code>direct_cache</code> — прямой доступ к WIS2 Global Cache; <code>direct</code> — отдельный открытый источник. <code>archive</code> означает исторический набор.</p>']
for result in results:
    product = next(p for p in manifest["products"] if p["id"] == result["id"])
    parts.append('<section><h2>' + html.escape(result["title"]) + '</h2>')
    parts.append('<p><b>' + html.escape(result["source_mode"]) + '</b> · Срок ' + html.escape(result["valid_time"]) + ' · ' + html.escape(result["status"]) + '</p>')
    parts.append('<p>' + html.escape(product.get("transformation", "")) + '</p>')
    for shot in result["screenshots"]:
        relative = Path(shot["path"]).relative_to(output).as_posix()
        parts.append('<p>Снимок GUI: ' + html.escape(str(shot.get("window_title", "DIANA"))) + '</p><img src="' + html.escape(relative, quote=True) + '">')
    for exported in result["exports"]:
        relative = Path(exported["path"]).relative_to(output).as_posix()
        parts.append('<details><summary>Экспорт графика bdiana — отдельный материал</summary><img src="' + html.escape(relative, quote=True) + '"></details>')
    if not result["screenshots"]:
        parts.append('<p>Снимок не получен. Подробности в журнале запуска.</p>')
    parts.append('</section>')
parts.append('</html>')
(output / "index.html").write_text("\n".join(parts))
sys.exit(0 if results and all(r["status"] == "captured_needs_visual_review" for r in results) else 2)
PY
