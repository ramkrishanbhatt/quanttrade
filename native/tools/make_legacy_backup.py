#!/usr/bin/env python3
"""Legacy (Chartink/Playwright) recovery package: consistent DB backups, manifest, archive, isolated restore + smoke.

Run ON THE MAC (stdlib only, Python 3.9+). It never deletes, moves or modifies anything in the legacy folder and
never stops the running legacy app. SQLite files are copied with the online backup API (consistent snapshot even
while the collector writes; WAL content is included by the API). Unknown `.fuse_hidden*`, journals and WAL/SHM
files are inventoried, not copied, not deleted.

usage:
  python3 tools/make_legacy_backup.py --legacy "<path>/chrome_capture_test" --out ~/QuantTrade_Legacy_Recovery
  python3 tools/make_legacy_backup.py --legacy ... --out ... --skip-db quanttrade_evidence.sqlite3   # if disk is short
Outputs (in --out/<timestamp>/):
  legacy_recovery_<ts>.tar.gz, MANIFEST.json, RESTORE_RESULT.json, LEGACY_RESTORE_COMMANDS.md
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import py_compile
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

EXCLUDE_DIRS = {"node_modules", "__pycache__", ".git", ".venv", "venv"}
EXCLUDE_SUFFIX = ("-wal", "-shm", "-journal")
SECRET_HINTS = (".env", "token", "cookie", "credential", "secret", ".pem", ".key")
EXPECTED_HISTORY = ["quanttrade_evidence.pre_v20.sqlite3", "archive", "snapshots", "evidence",
                    "archive/quanttrade_archive_2026-10-15.sqlite3"]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def legacy_process(port=8787):
    """Identify (do not touch) the process listening on the legacy port."""
    try:
        out = subprocess.run(["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN"], capture_output=True, text=True, timeout=10).stdout
    except Exception as e:
        return {"error": str(e)}
    rows = [l.split() for l in out.splitlines()[1:] if l.strip()]
    procs = []
    for r in rows:
        pid = r[1]
        try:
            cmd = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            cmd = None
        procs.append({"pid": int(pid), "command": cmd})
    return {"port": port, "listening": procs}


def db_info(path: Path):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        counts = {}
        for t in tables:
            try:
                counts[t] = con.execute('SELECT COUNT(*) FROM "%s"' % t.replace('"', '""')).fetchone()[0]
            except sqlite3.Error as e:
                counts[t] = "ERROR %s" % e
        schema = [r[0] for r in con.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")]
        check = con.execute("PRAGMA integrity_check").fetchone()[0]
        return {"tables": counts, "schema_sha256": hashlib.sha256("\n".join(schema).encode()).hexdigest(), "integrity_check": check}
    finally:
        con.close()


def backup_db(src: Path, dst: Path):
    s = sqlite3.connect("file:%s?mode=ro" % src, uri=True, timeout=60)
    d = sqlite3.connect(str(dst))
    t0 = time.time()
    s.backup(d, pages=4096, sleep=0.01)
    d.close()
    s.close()
    return round(time.time() - t0, 1)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--skip-db", action="append", default=[])
    ap.add_argument("--no-smoke", action="store_true")
    a = ap.parse_args()
    legacy = Path(a.legacy).expanduser().resolve()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(a.out).expanduser().resolve() / ts
    if out == legacy or legacy in out.parents:
        sys.exit("--out must be outside the legacy folder")
    stage = out / "stage" / "chrome_capture_test"
    stage.mkdir(parents=True)
    manifest = {"created": datetime.now().astimezone().isoformat(), "legacy_path": str(legacy), "host": socket.gethostname(),
                "python": sys.version.split()[0], "legacy_process": legacy_process(), "files": [], "databases": {},
                "excluded": [], "inventoried_not_copied": [], "missing_history": [], "free_disk_bytes": shutil.disk_usage(out).free}
    for name in EXPECTED_HISTORY:
        if not (legacy / name).exists():
            manifest["missing_history"].append({"path": name, "status": "ABSENT at backup time - NOT recovered; no surviving copy verified by this script"})
    for p in sorted(legacy.rglob("*")):
        rel = p.relative_to(legacy)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if p.is_dir():
            continue
        low = p.name.lower()
        if p.name.startswith(".fuse_hidden") or low.endswith(EXCLUDE_SUFFIX):
            manifest["inventoried_not_copied"].append({"path": str(rel), "bytes": p.stat().st_size,
                                                       "reason": "WAL/SHM/journal or unknown .fuse_hidden: content captured via backup API or unknown; left untouched"})
            continue
        if any(h in low for h in SECRET_HINTS) and not low.endswith((".py", ".md", ".js", ".json")):
            manifest["excluded"].append({"path": str(rel), "reason": "possible secret/credential; excluded from distributable archive"})
            continue
        dst = stage / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if low.endswith((".sqlite3", ".sqlite", ".db")):
            if p.name in a.skip_db:
                manifest["excluded"].append({"path": str(rel), "bytes": p.stat().st_size, "reason": "skipped by --skip-db (operator choice)"})
                continue
            secs = backup_db(p, dst)
            info = db_info(dst)
            info.update(source_bytes=p.stat().st_size, backup_bytes=dst.stat().st_size, backup_seconds=secs, sha256=sha256(dst))
            manifest["databases"][str(rel)] = info
        else:
            shutil.copy2(p, dst)
        manifest["files"].append({"path": str(rel), "bytes": dst.stat().st_size, "sha256": sha256(dst)})
    (stage / "LEGACY_MANIFEST.json").write_text(json.dumps(manifest, indent=1))
    arc = out / ("legacy_recovery_%s.tar.gz" % ts)
    with tarfile.open(arc, "w:gz", compresslevel=6) as tf:
        tf.add(stage, arcname="chrome_capture_test")
    manifest["archive"] = {"path": str(arc), "bytes": arc.stat().st_size, "sha256": sha256(arc)}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1))
    shutil.rmtree(out / "stage")

    # ---- isolated restore + verification ----
    result = {"archive_sha256_ok": sha256(arc) == manifest["archive"]["sha256"], "file_mismatches": [], "db_checks": {}}
    rdir = Path(tempfile.mkdtemp(prefix="qt_legacy_restore_"))
    with tarfile.open(arc) as tf:
        # 3.12+: explicit tar filter ("data" is the 3.14 default); our own regular-file archive extracts identically
        tf.extractall(rdir, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    root = rdir / "chrome_capture_test"
    for f in manifest["files"]:
        q = root / f["path"]
        if not q.exists() or sha256(q) != f["sha256"]:
            result["file_mismatches"].append(f["path"])
    for rel in manifest["databases"]:
        result["db_checks"][rel] = db_info(root / rel)["integrity_check"]
    comp = []
    for py in root.glob("*.py"):
        try:
            py_compile.compile(str(py), doraise=True, cfile=str(rdir / "pyc" / (py.name + "c")))
        except py_compile.PyCompileError as e:
            comp.append({"file": py.name, "error": str(e)[:200]})
    result["py_compile_errors"] = comp
    if not a.no_smoke and (root / "live_dashboard.py").exists():
        port = free_port()
        env = dict(os.environ, QUANTTRADE_RULES=str(root / "rules.json"), QUANTTRADE_SCREENSHOTS="0")
        proc = subprocess.Popen([sys.executable, "-B", "live_dashboard.py", "--interval", "3600", "--port", str(port)],
                                cwd=str(root), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        smoke = {"port": port, "pid": proc.pid}
        try:
            for _ in range(30):
                time.sleep(0.5)
                try:
                    with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % port, timeout=3) as r:
                        smoke["status_http"] = r.status
                        break
                except Exception as e:
                    smoke["last_error"] = str(e)[:120]
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=3) as r:
                    smoke["index_http"] = r.status
            except Exception as e:
                smoke["index_error"] = str(e)[:120]
        finally:
            proc.terminate()  # only the smoke process this script started
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            if smoke.get("status_http") != 200:
                smoke["stderr_tail"] = (proc.stderr.read() or b"").decode("utf-8", "replace")[-600:]
        result["smoke"] = smoke
    result["restore_dir"] = str(rdir)
    result["ok"] = result["archive_sha256_ok"] and not result["file_mismatches"] and all(v == "ok" for v in result["db_checks"].values()) \
        and not comp and (a.no_smoke or result.get("smoke", {}).get("status_http") == 200)
    (out / "RESTORE_RESULT.json").write_text(json.dumps(result, indent=1))
    cmds = """# Legacy restore / start / stop (generated %(ts)s)
Archive: %(arc)s  (sha256 %(sha)s)

## Restore to a fresh folder (never over the original)
    mkdir -p ~/QuantTrade_Legacy_Restored && tar -xzf "%(arc)s" -C ~/QuantTrade_Legacy_Restored
    cd ~/QuantTrade_Legacy_Restored/chrome_capture_test
    shasum -a 256 -c <(python3 -c "import json;[print(f['sha256']+'  '+f['path']) for f in json.load(open('LEGACY_MANIFEST.json'))['files']]")

## Browser prerequisite (legacy only): Chrome with remote debugging + your logged-in Chartink/Axis/Moneycontrol tabs
    open -na "Google Chrome" --args --remote-debugging-port=9222 --user-data-dir="$HOME/QuantTradeChromeProfile"
    python3 quanttrade_playwright.py probe

## Start (port 8787; screenshots off by default)
    QUANTTRADE_RULES="$PWD/rules.json" QUANTTRADE_SCREENSHOTS=0 python3 -B live_dashboard.py --interval 60 --port 8787

## Stop: Ctrl+C in that terminal. If it was started elsewhere, identify the exact PID first (no broad pkill):
    lsof -nP -iTCP:8787 -sTCP:LISTEN
    kill <PID shown above>
""" % {"ts": ts, "arc": arc, "sha": manifest["archive"]["sha256"]}
    (out / "LEGACY_RESTORE_COMMANDS.md").write_text(cmds)
    print(json.dumps({"out": str(out), "archive": manifest["archive"], "ok": result["ok"], "missing_history": manifest["missing_history"],
                      "db_integrity": result["db_checks"], "smoke": result.get("smoke")}, indent=1))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
