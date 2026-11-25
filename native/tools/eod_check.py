#!/usr/bin/env python3
"""Automatic EOD evidence check for one session (read-only; PAPER research).

  python3 -B tools/eod_check.py                       # today (IST); writes data/reports/eod_check_<date>/<gen>/report.* + .current.json pointer
  python3 -B tools/eod_check.py --session 2026-11-16 --print

Exit 0 = data OK, 1 = WATCH (incl. UNKNOWN), 2 = FAIL, 3 = checker error. Data status is evidence quality only:
not profitability and not readiness for real money. Not scheduled or wired into qt.sh (needs approval).
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qtn import eod_check as C  # noqa: E402
from qtn.timeutil import now_ist  # noqa: E402

# operational data lives in the main checkout; a worktree falls back to it
DATA = next((d / "data" for d in (ROOT, ROOT.parent.parent / "quanttrade_next") if (d / "data" / "quanttrade_next.sqlite3").exists()),
            ROOT / "data")


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("--session", default=now_ist().date().isoformat(), help="default: today in IST")
    a.add_argument("--native-db", default=str(DATA / "quanttrade_next.sqlite3"))
    a.add_argument("--mast-db", action="append", help="repeatable; default data/mast_weekly/mast_weekly_only_v1_*.sqlite3")
    a.add_argument("--eod-report", help="default data/reports/eod_<session>.json")
    a.add_argument("--no-mast", action="store_true"); a.add_argument("--no-eod", action="store_true")
    a.add_argument("--out", default=str(DATA / "reports"))
    a.add_argument("--print", action="store_true", help="print the owner summary")
    o = a.parse_args(argv)
    try:
        mast = [] if o.no_mast else (o.mast_db or sorted(str(p) for p in (DATA / "mast_weekly").glob("mast_weekly_only_v1_*.sqlite3")))
        eod = None if o.no_eod else (o.eod_report or str(DATA / "reports" / ("eod_%s.json" % o.session)))
        r = C.build(o.session, native_db=o.native_db, mast_dbs=mast, eod_report=eod)
        paths = C.write(r, o.out)
    except Exception as e:  # report, never half-claim
        print("EOD CHECK ERROR: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 3
    if o.print:
        print(C.summary_md(r))
    print("data %s (UNKNOWN %d) -> %s" % (r["data_status"], r["unknown_count"], paths["md"]))
    return {"OK": 0, "WATCH": 1, "FAIL": 2}[r["data_status"]]


if __name__ == "__main__":
    sys.exit(main())
