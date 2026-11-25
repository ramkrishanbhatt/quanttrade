"""Nightly housekeeping (HOSTED-NATIVE-V1; order fixed in release v2026.11.1):
sprint replay -> learn -> backup -> verify -> prune -> VACUUM -> rotate backups.

  python -m qtn.nightly                        # learn every session not yet learned (+ today); prune if enabled
  python -m qtn.nightly --sprint --learn-v1 --backup-dest /backup/quanttrade --keep-backups 7 --vacuum
                                               # what the container runs (deploy/nightly_loop.py)
  python -m qtn.nightly --dry-run              # show what would be pruned; deletes nothing

Order and guards:
  1. sprint (only with --sprint): tools/exit_sprint.py --session <today>, read-only replay of the frozen exit arms
     (NATIVE_EXIT_LAB_V1). It needs the raw rows, so it runs before any prune; a failure blocks step 5.
  2. learn: one DAILY_LEARN_V1 file per session missing from the index, plus today (append-only); then, with
     --learn-v1, tools/learn.py (LEARN_V1 read-only report). A LEARN_V1 failure is reported; it does not block
     the prune (LEARN_V1 reads positions, which are never pruned).
  3. backup (optional, deploy/backup.py, then its restore check). It now also carries the step 1-2 outputs.
     A failed backup or check stops steps 5-7.
  4. (verify happens inside the prune: each day is deleted only after its learn file verifies.)
  5. prune: only when QTN_DATA_RETENTION=DATA_RETENTION_V1 (or --prune).
  6. VACUUM: only with --vacuum, and only while the app is stopped.
  7. rotate backups: keep the newest N verified sets.
A report is written to data/learn/nightly/<timestamp>.json (it travels with the learn export).
Inside the app (after the automatic EOD) only step 2 (DAILY_LEARN_V1) runs: never sprint, backup, prune or VACUUM;
the server's nightly job owns the prune so that it always follows the sprint replay and a verified backup.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import daily_learn as dl
from . import retention as rn
from .config import APP_ROOT, Config
from .timeutil import IST

log = logging.getLogger("qtn.nightly")


def core_db(cfg):
    return cfg.data_dir / "core" / "core_paper.sqlite3"


def learn_missing(cfg, today=None):
    have = {r.get("session") for r in dl.read_index(cfg.learn_dir)}
    days = [d for d in dl.sessions_in(cfg.db_path) if d not in have]
    if today and today not in days and today in dl.sessions_in(cfg.db_path):
        days.append(today)
    return dl.learn_all(cfg.db_path, core_db(cfg), cfg.learn_dir, days=sorted(days))


def _backup_module():
    p = APP_ROOT / "deploy" / "backup.py"
    s = importlib.util.spec_from_file_location("qtn_deploy_backup", p)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def _tool(runner, name, args, timeout):
    """Run tools/<name> with this interpreter from the app root. Returns a short, secret-free step record."""
    cmd = [sys.executable, "-B", str(APP_ROOT / "tools" / name)] + [str(a) for a in args]
    try:
        r = runner(cmd, cwd=str(APP_ROOT), capture_output=True, text=True, timeout=timeout)
        return {"exit": r.returncode, "ok": r.returncode == 0, "tail": (r.stdout or "")[-600:],
                "err": (r.stderr or "")[-600:]}
    except Exception as e:
        return {"exit": None, "ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def sprint_args(cfg, today):
    """exit_sprint.py arguments for one session, every path from the configured data dir (container: /app/data)."""
    d = cfg.data_dir
    return ["--session", today, "--db", cfg.db_path, "--core-db", core_db(cfg),
            "--mast-db", d / "mast_weekly" / ("mast_weekly_only_v1_%s.sqlite3" % _mast_hash()),
            "--cache-dir", d / "cache", "--out-dir", d / "reports" / "exit_sprint"]


def _mast_hash():
    from . import mast_core, mast_weekly
    return mast_core.config_hash(mast_weekly.load_config())


def run(cfg, *, today=None, backup_dest=None, keep_backups=7, prune=None, vacuum=False, dry_run=False,
        sprint=False, learn_v1=False, runner=subprocess.run):
    today = today or datetime.now(IST).date().isoformat()
    rep = {"at": datetime.now(IST).isoformat(timespec="seconds"), "today": today, "ok": True, "steps": {}}
    gate_ok = True
    # 1. exit-sprint replay (read-only), before anything is pruned
    if sprint:
        rep["steps"]["sprint"] = _tool(runner, "exit_sprint.py", sprint_args(cfg, today), 2 * 3600)
        gate_ok = gate_ok and rep["steps"]["sprint"]["ok"]
    # 2. learn: DAILY_LEARN_V1 files, then the LEARN_V1 report
    learned = learn_missing(cfg, today)
    errors = {d: v for d, v in learned.items() if v.startswith("ERROR")}
    rep["steps"]["learn"] = {"written_or_kept": learned, "errors": errors}
    learn_v1_ok = True
    if learn_v1:
        rep["steps"]["learn_v1"] = _tool(runner, "learn.py", ["--data-dir", cfg.data_dir], 3600)
        learn_v1_ok = rep["steps"]["learn_v1"]["ok"]
    # 3. backup + restore check (now also holds the sprint/learn outputs)
    if backup_dest:
        try:
            b = _backup_module()
            doc = b.run(str(cfg.data_dir), backup_dest)
            out = Path(backup_dest) / sorted(p.name for p in Path(backup_dest).iterdir() if p.is_dir())[-1]
            chk = b.verify(str(out))
            rep["steps"]["backup"] = {"all_ok": doc["all_ok"], "verify_ok": chk["ok"], "set": out.name,
                                      "problems": chk["problems"][:10]}
            gate_ok = gate_ok and doc["all_ok"] and chk["ok"]
        except Exception as e:
            rep["steps"]["backup"] = {"error": "%s: %s" % (type(e).__name__, e)}
            gate_ok = False
    # 5. prune (each day only after its learn file verifies)
    do_prune = (cfg.data_retention == rn.RETENTION_ID) if prune is None else prune
    if do_prune and gate_ok:
        rep["steps"]["prune"] = rn.prune(cfg.db_path, cfg.learn_dir, cfg.retention_sessions,
                                         cfg.retention_candle_sessions, dry_run=dry_run)
    elif do_prune:
        rep["steps"]["prune"] = {"skipped": "sprint replay or backup failed/unverified; nothing deleted"}
    if vacuum and do_prune and gate_ok and not dry_run:
        rep["steps"]["vacuum"] = rn.vacuum(cfg.db_path, cfg.data_dir)
    if backup_dest and gate_ok and not dry_run:
        rep["steps"]["rotate_backups"] = {"removed": rn.rotate_backups(backup_dest, keep_backups)}
    rep["ok"] = gate_ok and not errors and learn_v1_ok
    out = cfg.learn_dir / "nightly"
    out.mkdir(parents=True, exist_ok=True)
    (out / ("%s.json" % datetime.now(IST).strftime("%Y-%m-%dT%H%M%S"))).write_text(json.dumps(rep, indent=1, default=str))
    return rep


def after_eod(cfg, today):
    """In-app hook after the automatic EOD: DAILY_LEARN_V1 only. Never sprint, backup, prune or VACUUM (release
    v2026.11.1: the prune belongs to the nightly job, after the sprint replay and a verified backup).
    Errors are logged, never raised."""
    if cfg.daily_learn != dl.LEARN_ID:
        return None
    try:
        rep = run(cfg, today=today, prune=False)
        log.info("daily learn done: ok=%s learned=%d pruned=%s", rep["ok"], len(rep["steps"]["learn"]["written_or_kept"]),
                 (rep["steps"].get("prune") or {}).get("pruned_sessions"))
        return rep
    except Exception:
        log.exception("daily learn failed (nothing pruned)")
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--backup-dest")
    ap.add_argument("--keep-backups", type=int, default=7)
    ap.add_argument("--prune", action="store_true", help="prune even if QTN_DATA_RETENTION is OFF")
    ap.add_argument("--vacuum", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sprint", action="store_true", help="run the exit-sprint replay for today first")
    ap.add_argument("--learn-v1", action="store_true", help="also write the LEARN_V1 report (tools/learn.py)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config()
    rep = run(cfg, backup_dest=a.backup_dest, keep_backups=a.keep_backups, prune=True if a.prune else None,
              vacuum=a.vacuum, dry_run=a.dry_run, sprint=a.sprint, learn_v1=a.learn_v1)
    s = rep["steps"]
    print(json.dumps({"ok": rep["ok"], "sprint": (s.get("sprint") or {}).get("ok"),
                      "learn_v1": (s.get("learn_v1") or {}).get("ok"), "backup": s.get("backup"), "learned": len(s["learn"]["written_or_kept"]),
                      "learn_errors": s["learn"]["errors"],
                      "pruned_sessions": (s.get("prune") or {}).get("pruned_sessions"),
                      "rows_deleted": (s.get("prune") or {}).get("rows_deleted"), "vacuum": s.get("vacuum"),
                      "rotated": s.get("rotate_backups")}, default=str))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
