#!/usr/bin/env python3
"""Write Native's holdings snapshot from the Axis portfolio page the Chartink app already captured.

  python3 -B tools/axis_holdings_export.py            # check + write data/portfolio/holdings_<date>.csv
  python3 -B tools/axis_holdings_export.py --dry-run  # check only

Reads the Chartink evidence database READ-ONLY. No browser, login, order or network action.
Exit 0: CREATED / UPDATED / UNCHANGED / UNCHANGED_PROVENANCE_REPAIRED.
Exit 2: REFUSED by validation (capture missing, old, incomplete or not reconciling) - nothing written.
Exit 3: WRITE FAILED - the message states which snapshot is active afterwards (the write is ordered so a failure
        leaves the previous snapshot active; re-running the same command is safe and repairs a missing audit record).
Native picks a new file up on its next dashboard refresh.
"""
import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qtn import axis_holdings as A  # noqa: E402

# sibling of quanttrade_next (also found from qtn_worktrees/<branch>)
DEFAULT_CAPTURE = next((d / "chrome_capture_test" for d in (ROOT.parent, ROOT.parent.parent)
                        if (d / "chrome_capture_test" / "snapshot_store.py").exists()), ROOT.parent / "chrome_capture_test")


def latest_capture(capture_dir: Path):
    sys.path.insert(0, str(capture_dir))
    import snapshot_store as S  # the capture app's own reader (handles file-backed payloads)
    db = S.connect(capture_dir / "quanttrade_evidence.sqlite3", readonly=True)
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT id, captured_at_utc FROM browser_snapshots WHERE source='axis_portfolio' "
                     "ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None, None
    text = S.payload(db, row["id"], root=capture_dir)["body_text"]
    return text, datetime.fromisoformat(row["captured_at_utc"].replace("Z", "+00:00"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--capture-dir", type=Path, default=DEFAULT_CAPTURE)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "portfolio")
    ap.add_argument("--max-age-hours", type=float, default=A.MAX_AGE_H)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    text, captured = latest_capture(a.capture_dir)
    if text is None:
        print("REFUSED: no Axis portfolio capture found (open invest.axisdirect.in/portfolio/stocks in the capture Chrome)")
        return 2
    h = A.parse(text)
    problems = A.validate(h, captured, max_age_h=a.max_age_hours)
    print("capture %s IST · %d holdings parsed · page count %s · page invested %s" % (
        captured.astimezone(A.IST).strftime("%Y-%m-%d %H:%M"), len(h["rows"]), h["expected"], h["invested_total"]))
    if problems:
        print("REFUSED (nothing written; previous snapshot stays in use):")
        for p in problems:
            print("  - " + p)
        return 2
    for r in sorted(h["rows"], key=lambda r: r["symbol"]):
        print("  %-12s qty %-6d avg %s" % (r["symbol"], r["quantity"], r["average_price"]))
    if a.dry_run:
        print("DRY RUN: checks passed; nothing written")
        return 0
    target = a.out / ("holdings_%s.csv" % captured.astimezone(A.IST).date().isoformat())
    before = target.read_bytes() if target.exists() else None
    try:
        out = A.write(h, captured, a.out, source="chartink capture axis_portfolio")
    except Exception as e:  # report what is ACTIVE now, never a blanket "nothing written"
        after = target.read_bytes() if target.exists() else None
        state = ("previous snapshot still active (unchanged)" if after == before else
                 "ACTIVE SNAPSHOT CHANGED - check %s and its provenance in history/" % target)
        print("WRITE FAILED: %s: %s · %s · re-run to retry" % (type(e).__name__, e, state))
        return 3
    print("%s %s (%d holdings)%s" % (out["status"], out["path"], out["rows"],
                                      " · provenance " + out["provenance"].name if out.get("provenance") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
