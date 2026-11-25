"""Consistent SQLite backup + restore check (NATIVE-CONTAINER-V1 r2, Astra R2). Never deletes or prunes anything.

  python -B deploy/backup.py --dest /backup/quanttrade                 # inside the container (/backup is a mount)
  python -B deploy/backup.py --verify /backup/quanttrade/<stamp>       # restore check of one backup set

Inventory (relative to the data dir):
  REQUIRED  quanttrade_next.sqlite3, core/core_paper.sqlite3, >=1 mast_weekly/mast_weekly_only_v1_*.sqlite3
  OPTIONAL  context/native_context.sqlite3, rule_lab_native.sqlite3 (absence recorded)
  AUX       ops/controller_state.json (daily budget, holds, close state), nse_holidays.json, paper_sizing_policy.json,
            mast_weekly/*.json and *.json.gz (MAST runner state); streamed copy + SHA-256. Lock files excluded.
  EXCLUDED  backups/, archive*/, *_FIXTURE.sqlite3 and any other nested database (never re-copied)
A missing source dir, a missing required ledger or zero copies is a FAILURE, never all_ok.
Each database: SQLite online backup in page steps (safe with WAL + a live writer), switched to a rollback journal,
PRAGMA integrity_check on the copy, per-table row counts, and a SHA-256 streamed in 1 MiB chunks (memory bounded
regardless of database size). Copies are individually consistent; there is no single cross-ledger instant.
Release identity: QTN_RELEASE_TAG (forwarded by Compose; required there), SHA-256 of EVERY rules/**/*.json in the
image (main, Core, MAST, challengers, lab, ...) plus one rules_digest over them, and the sizing policy.
--verify re-checks, per set: the full required inventory against the manifest, the copy's PRAGMA integrity_check,
SHA-256 and per-table row counts of every database, and SHA-256 of every aux file.

Restoring operations state: restore ops/controller_state.json together with the ledgers from the SAME set (a fresh
or older file would erase today's restart budget and holds); if in doubt keep the controller stopped for that day.
"""
import argparse
import fnmatch
import glob
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
CHUNK = 1 << 20
REQUIRED = ("quanttrade_next.sqlite3", "core/core_paper.sqlite3")
REQUIRED_GLOBS = ("mast_weekly/mast_weekly_only_v1_*.sqlite3",)
OPTIONAL = ("context/native_context.sqlite3", "rule_lab_native.sqlite3")
AUX = ("ops/controller_state.json", "nse_holidays.json", "paper_sizing_policy.json")
AUX_GLOBS = ("mast_weekly/*.json", "mast_weekly/*.json.gz")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def integrity(path):
    """'ok' or the first problem; a file SQLite cannot even open is a failure, never an exception."""
    try:
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        try:
            return c.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error as e:
        return "%s: %s" % (type(e).__name__, e)


def table_counts(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: c.execute('SELECT COUNT(*) FROM "%s"' % n.replace('"', '""')).fetchone()[0] for n in sorted(names)}
    finally:
        c.close()


def backup_one(src, dst):
    s = sqlite3.connect("file:%s?mode=ro" % src, uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d, pages=4096)
        d.execute("PRAGMA journal_mode=DELETE")       # self-contained copy: no -wal/-shm needed to read or restore it
    finally:
        s.close()
        d.close()
    ok = integrity(dst) == "ok"
    return {"source": str(src), "copy": str(dst), "integrity": "ok" if ok else "FAILED",
            "sha256": sha256_file(dst), "bytes": os.path.getsize(dst), "tables": table_counts(dst)}


def inventory(data_dir):
    """-> (required [rel], optional_present [rel], missing_required [str], optional_absent [rel])."""
    data_dir = Path(data_dir)
    if not data_dir.is_dir():
        raise FileNotFoundError("data directory not found: %s" % data_dir)
    req, missing = [], []
    for rel in REQUIRED:
        (req if (data_dir / rel).is_file() else missing).append(rel)
    for pat in REQUIRED_GLOBS:
        hits = sorted(str(Path(p).relative_to(data_dir)) for p in glob.glob(str(data_dir / pat)))
        req += hits
        if not hits:
            missing.append(pat)
    opt = [rel for rel in OPTIONAL if (data_dir / rel).is_file()]
    absent = [rel for rel in OPTIONAL if rel not in opt]
    return req, opt, missing, absent


def aux_inventory(data_dir):
    data_dir = Path(data_dir)
    rels = [rel for rel in AUX if (data_dir / rel).is_file()]
    for pat in AUX_GLOBS:
        rels += sorted(str(Path(q).relative_to(data_dir)) for q in glob.glob(str(data_dir / pat)))
    return rels


def identity(app_root, data_dir):
    out = {"release_tag": os.environ.get("QTN_RELEASE_TAG"), "files": {}}
    root = Path(app_root)
    rules = sorted(str(q.relative_to(root)) for q in (root / "rules").rglob("*.json")) if (root / "rules").is_dir() else []
    for rel in rules:
        out["files"][rel] = sha256_file(root / rel)
    out["rules_digest"] = hashlib.sha256("".join("%s:%s\n" % (r, out["files"][r]) for r in rules).encode()).hexdigest()
    pol = Path(data_dir) / "paper_sizing_policy.json"
    out["files"]["data/paper_sizing_policy.json"] = sha256_file(pol) if pol.is_file() else None
    return out


def run(data_dir, dest, now=None, app_root=None):
    now = now or datetime.now(IST)
    req, opt, missing, absent = inventory(data_dir)          # raises on a missing source directory
    out = Path(dest) / now.strftime("%Y-%m-%dT%H%M%S")
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    for rel in req + opt:
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        rows.append(dict(backup_one(Path(data_dir) / rel, dst), relpath=rel, required=rel in req))
    aux = []
    for rel in aux_inventory(data_dir):
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(Path(data_dir) / rel), str(dst))
        aux.append({"relpath": rel, "sha256": sha256_file(dst), "bytes": os.path.getsize(dst)})
    doc = {"at": now.isoformat(), "data_dir": str(data_dir), "files": rows, "aux": aux, "missing_required": missing,
           "optional_absent": absent, "identity": identity(app_root or os.environ.get("QTN_APP_ROOT", "/app"), data_dir),
           "consistency": "each database individually consistent; no cross-ledger instant"}
    doc["all_ok"] = bool(rows) and not missing and all(r["integrity"] == "ok" for r in rows)
    (out / "MANIFEST.json").write_text(json.dumps(doc, indent=1))
    return doc


def verify(backup_dir):
    """Restore check: every required copy present, integrity ok, checksum and per-table row counts match the manifest."""
    b = Path(backup_dir)
    m = json.loads((b / "MANIFEST.json").read_text())
    problems = list("missing required at backup: " + x for x in m.get("missing_required", []))
    rels = [r["relpath"] for r in m.get("files", [])]
    for rel in REQUIRED:
        if rel not in rels:
            problems.append("required ledger not in manifest: " + rel)
    for pat in REQUIRED_GLOBS:
        if not any(fnmatch.fnmatch(r, pat) for r in rels):
            problems.append("required ledger not in manifest: " + pat)
    for r in m.get("files", []):
        p = b / r["relpath"]
        if not p.is_file():
            problems.append("copy missing: " + r["relpath"])
            continue
        if sha256_file(p) != r["sha256"]:
            problems.append("checksum mismatch: " + r["relpath"])
        integ = integrity(p)
        if integ != "ok":
            problems.append("integrity FAILED: %s (%s)" % (r["relpath"], str(integ)[:120]))
            continue
        if table_counts(p) != r["tables"]:
            problems.append("row counts differ: " + r["relpath"])
    for a in m.get("aux", []):
        p = b / a["relpath"]
        if not p.is_file():
            problems.append("aux copy missing: " + a["relpath"])
        elif sha256_file(p) != a["sha256"]:
            problems.append("aux checksum mismatch: " + a["relpath"])
    return {"backup": str(b), "ok": not problems, "problems": problems}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("QTN_DATA_DIR", "/app/data"))
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dest")
    g.add_argument("--verify")
    a = ap.parse_args(argv)
    if a.verify:
        r = verify(a.verify)
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    if Path(a.dest).resolve().is_relative_to(Path(a.data).resolve()):
        sys.exit("refusing: backup destination is inside the data directory")
    try:
        doc = run(a.data, a.dest)
    except FileNotFoundError as e:
        print(json.dumps({"all_ok": False, "error": str(e)}))
        return 1
    print(json.dumps({"files": len(doc["files"]), "missing_required": doc["missing_required"], "all_ok": doc["all_ok"]}))
    return 0 if doc["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
