"""Read-only audit for BRIDGE-CHRONO-V1 (2026-11-18). Flags legacy Chartink EXIT records; never reprices or edits them.

For each EXIT event of a session it records, from the payload frozen at the freeze transition (architecture_events):
  * the capture stamp used as booking time, the price source and, for UPSTOX_BRIDGE, the trade/recv/fetch times;
  * event_before_price_availability: booking stamp earlier than max(trade, recv, fetch) of the bridge price used;
  * bridge_trade_outside_continuous: bridge trade not in 09:15-15:30 IST on the session date;
  * row_capture_outside_continuous: CHARTINK_ROW exit captured at/after 15:30 IST (no trade/phase proof);
  * current_price_source / relabelled_after_freeze: the call's CURRENT payload (architecture_calls) shows a different
    price_source than the frozen event (pre-existing re-render relabel; provenance must be read from the event).
Database opened with mode=ro. Output: CSV + JSON summary. Usage: python3 audit_bridge_chronology.py DB SESSION OUT_PREFIX
"""
import csv
import json
import sqlite3
import sys
from datetime import datetime, time as dtime
from urllib.parse import quote
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
OPEN, CLOSE = dtime(9, 15), dtime(15, 30)


def ts(v):
    try:
        return datetime.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def in_session(t, day):
    t = t.astimezone(IST)
    return t.date().isoformat() == day and t.weekday() < 5 and OPEN <= t.time() < CLOSE


def audit(db_path, session):
    db = sqlite3.connect(f"file:{quote(db_path)}?mode=ro", uri=True)
    versions = {h: json.loads(c).get("version", "") for h, c in db.execute("SELECT hash,config_json FROM architecture_configs")}
    current = {(h, sd, sy): json.loads(p) for h, sd, sy, p in
               db.execute("SELECT hash,side,symbol,payload FROM architecture_calls WHERE session=?", (session,))}
    rows = []
    for h, sd, sy, obs, p in db.execute("SELECT hash,side,symbol,observed,payload FROM architecture_events WHERE session=? AND kind='EXIT' ORDER BY observed", (session,)):
        c = json.loads(p)
        src = c.get("price_source") or ""
        stamp = ts(c.get("exit_signal_time")) or ts(obs)
        bq = c.get("bridge_quote") or {} if src == "UPSTOX_BRIDGE" else {}
        ltt, recv, fetched = ts(bq.get("ltt")), ts(bq.get("recv")), ts(bq.get("fetched_utc"))
        avail = max([x for x in (ltt, recv, fetched) if x], default=None)
        cur = current.get((h, sd, sy), {}).get("price_source") or ""
        rows.append(dict(
            hash=h, version=versions.get(h, ""), symbol=sy, side=sd, event_observed=obs, exit_signal_time=c.get("exit_signal_time"),
            exit_reason=c.get("lifecycle_status"), price=c.get("exit_signal_ltp"), price_source=src or "UNSPECIFIED",
            bridge_ltt=bq.get("ltt"), bridge_recv=bq.get("recv"), bridge_fetched_utc=bq.get("fetched_utc"),
            price_available_at=avail.isoformat() if avail else "",
            event_before_price_availability=bool(avail and stamp and stamp < avail),
            availability_gap_s=round((avail - stamp).total_seconds(), 3) if avail and stamp else "",
            bridge_trade_outside_continuous=bool(ltt and not in_session(ltt, session)),
            row_capture_outside_continuous=bool(src == "CHARTINK_ROW" and stamp and not in_session(stamp, session)),
            current_price_source=cur or "UNSPECIFIED",
            relabelled_after_freeze=bool(src and cur and cur != src),
            audit_note="flag only; original frozen price/time retained; no repricing"))
    return rows


def main(db_path, session, out_prefix):
    rows = audit(db_path, session)
    with open(out_prefix + ".csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["empty"])
        w.writeheader()
        w.writerows(rows)
    count = lambda k: sum(1 for r in rows if r[k])
    by_src = {}
    for r in rows:
        by_src[r["price_source"]] = by_src.get(r["price_source"], 0) + 1
    late_by_version = {}
    for r in rows:
        if r["event_before_price_availability"]:
            late_by_version[r["version"]] = late_by_version.get(r["version"], 0) + 1
    summary = dict(session=session, exit_events=len(rows), by_price_source=by_src,
                   event_before_price_availability=count("event_before_price_availability"),
                   event_before_price_availability_by_version=late_by_version,
                   bridge_trade_outside_continuous=count("bridge_trade_outside_continuous"),
                   row_capture_outside_continuous=count("row_capture_outside_continuous"),
                   relabelled_after_freeze=count("relabelled_after_freeze"),
                   policy="BRIDGE-CHRONO-V1 audit (read-only, mode=ro); flags only, no repricing")
    with open(out_prefix + "_summary.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main(*sys.argv[1:4])
