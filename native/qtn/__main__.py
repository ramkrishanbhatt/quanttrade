"""CLI:  python3 -m qtn serve | preflight | bootstrap | backup | fixture-day | eod | registry | doctor"""
from __future__ import annotations

import argparse
import json
import logging
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="qtn", description="QuantTrade Next (Upstox-native, PAPER ONLY)")
    ap.add_argument("cmd", choices=["serve", "preflight", "bootstrap", "backup", "fixture-day", "eod", "registry", "doctor"])
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--keep", type=int, default=None, help="backup: keep only the newest N backups (default keep all)")
    a = ap.parse_args(argv)
    from .app import Runtime
    from .config import Config, ConfigError
    try:
        Config()
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        print("Fix the line in .env (put comments on their own line) and run again.")
        return 2
    from .ops import setup_logging
    setup_logging(Config(), a.verbose)
    if a.cmd == "preflight":
        from .ops import preflight
        r = preflight(Config())
        for c in r["checks"]:
            print("%-8s %-28s %s" % (c["status"], c["check"], c["detail"]))
        print("\nVERDICT:", r["verdict"])
        for b in r["blockers"]:
            print("  BLOCKER:", b)
        return 0 if r["verdict"] == "READY" else 2
    if a.cmd == "backup":
        from .ops import backup_db
        r = backup_db(Config(), keep=a.keep)
        print(json.dumps(r, indent=1))
        return 0 if r.get("ok") else 2
    if a.cmd == "registry":
        from .registry import registry_json
        print(json.dumps(registry_json(), indent=1, ensure_ascii=False))
        return 0
    cfg = Config()
    if a.cmd == "doctor":
        out = {"config": cfg.redacted(), "python": sys.version.split()[0]}
        from .upstox import UpstoxClient
        out["auth"] = UpstoxClient(cfg).auth_status()
        print(json.dumps(out, indent=1))
        return 0
    if a.cmd == "fixture-day":
        cfg.provider = "fixture"
        rt = Runtime(cfg)
        rt.build_desk(__import__("qtn.fixture", fromlist=["x"]).fixture_members(), "fixture")
        from .fixture import run_fixture_day
        from .eod import build_eod
        run_fixture_day(rt.desk, rt.session)
        hp, jp = build_eod(rt.desk, cfg.data_dir / "reports_fixture")
        print(json.dumps([r.summary() for r in rt.desk.runners], indent=1, default=str))
        print("EOD:", hp)
        return 0
    rt = Runtime(cfg)
    if a.cmd == "bootstrap":
        u = rt.load_universe()
        print("universe:", json.dumps(u["version"]))
        rt.build_desk(u["members"], "upstox")
        rt.bootstrap_history(u["members"])
        print(json.dumps(rt.bootstrap_state, indent=1, default=str)[:4000])
        return 0
    if a.cmd == "eod":
        print("Run EOD from the desk (Analysis button) or GET /api/eod while the server is running.")
        return 0
    from .server import serve
    serve(rt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
