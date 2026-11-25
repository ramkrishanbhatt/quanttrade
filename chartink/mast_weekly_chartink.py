"""MAST_WEEKLY_ONLY_V1 - Chartink adapter (paper, research). Never places orders; never edits the scanners.

Evidence roles (kept explicit in every record):
  * Chartink "SCANNER GROUP A - FRESH WEEKLY BULL CROSS" / "GROUP B - FRESH WEEKLY BEAR CROSS" alert captures are
    DISCOVERY ONLY. The 2026-10-28 audit shows they list the fresh cross of the last COMPLETED week (24/26 long and
    252/255 short alerted equities match it, none match a forming-week cross), but membership still churns during
    the session and Group B is truncated at 199 enumerated rows, so presence is provisional and ABSENCE IS NEVER
    AN EXIT.
  * Completed-week MAST state comes from the SHARED_UPSTOX_WEEKLY_SOURCE (quanttrade_next/data/mast_weekly), recomputed
    here with the byte-identical mast_core.py. Chartink exports carry no weekly columns, so no independent
    Chartink weekly value exists.
  * Prices come from the shared local quote bridge (Upstox feed, labelled); quantity is the captured Chartink
    "Daily buy avg qty" frozen at entry when available, else the labelled 100-share fallback.

  python3 mast_weekly_chartink.py sync    [--now ISO]     discoveries + shared states -> ledger (no quotes)
  python3 mast_weekly_chartink.py run     [--once]        sync + quotes from http://127.0.0.1:8788/api/quotes
  python3 mast_weekly_chartink.py audit   --session DATE  forming-vs-completed membership audit (read-only)
  python3 mast_weekly_chartink.py status
"""
import argparse
import gzip
import json
import os
import sqlite3
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import mast_core as mc

HERE = Path(__file__).resolve().parent
NATIVE = Path(os.environ.get("QTN_APP_ROOT", str(HERE.parent / "quanttrade_next")))
SHARED_DIR = NATIVE / "data" / "mast_weekly"
CONFIG = NATIVE / "rules" / "staging_mast_weekly" / "mast_weekly_only_v1.json"
EVIDENCE_DB = HERE / "quanttrade_evidence.sqlite3"
SOURCE_LABEL = "SHARED_UPSTOX_WEEKLY_SOURCE+CHARTINK_DISCOVERY"


family_side = mc.chartink_family_side


def _ro(path):
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True)


def discoveries(evidence_db=EVIDENCE_DB, since=None):
    """{(symbol, side, iso_week_start): first discovery record}. Deduplicates repeated alerts across the week."""
    return mc.chartink_discoveries(evidence_db, since)


def captured_quantity(symbol, before_utc, evidence_db=EVIDENCE_DB):
    """Latest captured 'Daily buy avg qty' for symbol at/before `before_utc` (any scanner table), else None."""
    con = _ro(evidence_db)
    row = con.execute("SELECT captured_at_utc, headers_json, row_json FROM dashboard_row_history WHERE symbol=? "
                      "AND captured_at_utc<=? AND lower(headers_json) LIKE '%daily buy avg qty%' "
                      "ORDER BY captured_at_utc DESC LIMIT 1", (symbol, before_utc)).fetchone()
    con.close()
    if not row:
        return None, None
    heads = [h.split("\n")[0].strip().lower() for h in json.loads(row[1])]
    vals = json.loads(row[2])
    try:
        v = float(vals[heads.index("daily buy avg qty")])
    except (ValueError, IndexError):
        return None, None
    return (v, row[0]) if v == v and v > 0 else (None, None)


def load_shared(cfg, shared_dir=SHARED_DIR):
    """Completed weekly bars from the shared Upstox fetch, recomputed here. Returns (states_by_symbol, meta)."""
    with gzip.open(Path(shared_dir) / "weekly_bars_latest.json.gz", "rt") as f:
        doc = json.load(f)
    meta = json.loads((Path(shared_dir) / "states_latest.json").read_text())
    if meta.get("config_hash") != mc.config_hash(cfg):
        raise ValueError("shared states were computed with config %s, not %s" % (meta.get("config_hash"), mc.config_hash(cfg)))
    return {s: mc.weekly_states(mc.valid_bars(b), cfg) for s, b in doc["bars"].items() if mc.valid_bars(b)}, meta


def request_symbols(symbols, shared_dir=SHARED_DIR):
    """Ask the native refresh to include discovered symbols it does not cover yet (no fetch happens here)."""
    p = Path(shared_dir) / "extra_symbols_requested.json"
    cur = json.loads(p.read_text()).get("symbols", []) if p.exists() else []
    new = sorted(set(cur) | set(symbols))
    if new != cur:
        p.write_text(json.dumps({"requested_by": "chrome_capture_test/mast_weekly_chartink.py", "symbols": new}, indent=1))
    return new


def open_book(cfg, holidays=(), path=None):
    return mc.MastWeeklyBook(path or HERE / ("mast_weekly_chartink_%s.sqlite3" % mc.config_hash(cfg)), cfg, SOURCE_LABEL, holidays)


def sync(cfg, book, now, states, meta, disc):
    """Ingest the latest completed week for every discovered or held symbol. A confirmed fresh transition enters
    only if Chartink listed the same side for that symbol in the following week (the week the completed-week cross is
    listed), and never before that capture time; if Chartink has not listed it yet the decision waits until the
    eligible session ends."""
    held = {p["symbol"] for p in book.positions(("OPEN", "EXIT_PENDING"))}
    by_sym = {}
    for (s, side, wk), d in disc.items():
        by_sym.setdefault(s, {}).setdefault(wk, {})[side] = d
    unknown = []
    for s in sorted(set(by_sym) | held):
        st = states.get(s)
        if not st:
            unknown.append(s)
            continue
        # Audit 2026-10-28: Group A/B list the COMPLETED-week fresh cross (week t) during week t+1's sessions,
        # so the matching discovery for completed week t is the one captured in the following ISO week. Keyed by
        # completed week, so a week back-filled after downtime is matched against its own listing.
        disc = {}
        for wk, sides in by_sym.get(s, {}).items():
            done = (mc._to_date(wk) - timedelta(days=7)).isoformat()
            disc[done] = {side: dict(d, available_at=d.get("first_captured")) for side, d in sides.items()}
        book.ingest_completed(s, st, now, discovery=disc, require_discovery=True)
    book.expire_due(now)
    if unknown:
        request_symbols(unknown)
    return {"symbols_considered": len(set(by_sym) | held), "unknown_not_in_shared_source": unknown,
            "shared_as_of": meta.get("as_of"), "completed_through_week": meta.get("completed_through_week")}


def run_cycle(cfg, book, now, cmd="run"):
    """One cycle; sync, quotes and view are isolated so a failure in one is reported DEGRADED, never fatal."""
    res, errors = {}, {}
    try:
        states, meta = load_shared(cfg)
        res["sync"] = sync(cfg, book, now, states, meta, discoveries())
        stale = meta.get("stale_symbols") or []
        if stale:
            errors["shared_source"] = "%d symbols stale in the shared weekly source" % len(stale)
    except Exception as e:
        errors["sync"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    if cmd == "run":
        try:
            res["quotes"] = run_quotes(cfg, book, now)
        except Exception as e:
            errors["quotes"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    res["status"] = "DEGRADED" if errors else "OK"
    res["errors"] = errors
    try:
        tag = "RUNNING" if not errors else "DEGRADED (%s)" % ", ".join(sorted(errors))
        write_view(cfg, now, runner="%s (%s) · last cycle %s" % (tag, cmd, now.strftime("%d %b %H:%M:%S")))
    except Exception as e:
        res["status"] = "DEGRADED"
        errors["view"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    return res


def _fetch_quotes(syms, base):
    quotes = {}
    syms = sorted(syms)
    for i in range(0, len(syms), 200):
        with urlopen("%s/api/quotes?%s" % (base, urlencode({"symbols": ",".join(syms[i:i + 200])})), timeout=10) as r:
            quotes.update(json.loads(r.read().decode()).get("quotes", {}))
    return quotes


def run_quotes(cfg, book, now, base="http://127.0.0.1:8788", clock=None):
    syms = sorted({s["symbol"] for s in book.signals("PENDING")} |
                  {p["symbol"] for p in book.positions(("OPEN", "EXIT_PENDING", "EXITED"))})
    if not syms:
        return {}
    import paper_quantity as pq
    policy = pq.load_policy(now)
    if policy:   # PAPER_LIQUIDITY_MAX_V1: exits first, then capacity, then later-trade fills; never captured averages
        import mast_sized
        here = Path(__file__).parent
        ident = pq.identity(policy, [here / "paper_quantity.py", here / "mast_sized.py"])
        clock = clock or (lambda: max(now, datetime.now(mc.IST)))
        out, quotes, info = mast_sized.run_sized(book, set(syms), lambda s: _fetch_quotes(s, base), clock,
                                                 lambda s, t: pq.RemoteSizer(s, t, policy, base), ident)
        miss = {s: (quotes.get(s) or {}).get("status") or "MISSING" for s in syms if (quotes.get(s) or {}).get("status") != "OK"}
        out["_coverage"] = {"requested": len(syms), "ok": len(syms) - len(miss), "not_ok": miss}
        out["_paper_quantity"] = info
        return out
    quotes = {}
    for i in range(0, len(syms), 200):
        with urlopen("%s/api/quotes?%s" % (base, urlencode({"symbols": ",".join(syms[i:i + 200])})), timeout=10) as r:
            quotes.update(json.loads(r.read().decode()).get("quotes", {}))
    out = {}
    pending = {s["symbol"] for s in book.signals("PENDING")}
    for s in syms:
        q = quotes.get(s) or {}
        qty, qsrc = (None, None)
        if s in pending:
            qty, at = captured_quantity(s, now.astimezone(timezone.utc).isoformat())
            qsrc = "captured Chartink daily buy avg qty @%s" % at if qty else None
        out[s] = book.on_quote(s, q if q.get("status") == "OK" else None, now, qty, qsrc) or "APPLIED"
    miss = {s: (quotes.get(s) or {}).get("status") or "MISSING" for s in syms if (quotes.get(s) or {}).get("status") != "OK"}
    out["_coverage"] = {"requested": len(syms), "ok": len(syms) - len(miss), "not_ok": miss}
    return out


def audit(session, cfg, evidence_db=EVIDENCE_DB, shared_dir=SHARED_DIR):
    """Does Group A/B membership on `session` match the completed-week fresh flag (week before session's week)
    or the forming-week provisional flag? Read-only; uses shared bars and the forming snapshot if present."""
    disc = {k: v for k, v in discoveries(evidence_db, session).items() if v["session"] == session}
    states, meta = load_shared(cfg, shared_dir)
    forming = (meta.get("forming_provisional") or {}).get("states", {})
    rows = {"long": {}, "short": {}}
    for (s, side, wk), d in disc.items():
        st = states.get(s)
        if not st:
            rows[side][s] = "NOT_IN_SHARED_SOURCE"
            continue
        done = mc.fresh_signal(st, len(st) - 1)
        f = forming.get(s)
        fresh_forming = None
        if f:
            fresh_forming = ("long" if f["state"] == mc.BULL and st[-1]["state"] != mc.BULL else
                             "short" if f["state"] == mc.BEAR and st[-1]["state"] != mc.BEAR else None)
        rows[side][s] = {"completed_fresh": done, "forming_fresh": fresh_forming,
                         "completed_state": st[-1]["state"], "forming_state": f["state"] if f else None}
    summ = {}
    for side, r in rows.items():
        known = {k: v for k, v in r.items() if isinstance(v, dict)}
        summ[side] = {"discovered": len(r), "in_shared_source": len(known),
                      "match_completed_fresh": sum(v["completed_fresh"] == side for v in known.values()),
                      "match_forming_fresh": sum(v["forming_fresh"] == side for v in known.values())}
    return {"session": session, "completed_through_week": meta.get("completed_through_week"), "summary": summ, "rows": rows}


VIEW_FILE = HERE / "mast_weekly_view.json"


def write_view(cfg, now=None, runner=None):
    """Page data for mast_weekly.html (static file served by the dashboard; no restart needed). Read-only on the
    evidence and shared source; opens this adapter's ledger only if the runner already created it."""
    now = now or datetime.now(mc.IST)
    states, meta = load_shared(cfg)
    ledger = HERE / ("mast_weekly_chartink_%s.sqlite3" % mc.config_hash(cfg))
    book = open_book(cfg, meta.get("holidays", []), ledger) if ledger.exists() else None
    disc = discoveries(EVIDENCE_DB, (now.date() - timedelta(days=14)).isoformat())
    fresh = [s for s, st in states.items() if st and mc.fresh_signal(st, len(st) - 1) in ("long", "short")]
    sup = mc.chartink_supporting(EVIDENCE_DB, set(fresh) | {k[0] for k in disc},
                                 (now - timedelta(days=5)).astimezone(timezone.utc).isoformat())
    v = mc.build_view("Chartink · QuantTrade AI", cfg, states, meta, now, disc, sup, book, runner, meta.get("holidays", []),
                      require_discovery=True)
    v["source"] = SOURCE_LABEL
    v["notes"] = ["Entry requires BOTH: confirmed completed-week MAST cross (shared Upstox weekly source, labelled) AND "
                  "the same side listed by Chartink Group A (long) / Group B (short) in the following week.",
                  "Group B shows at most 199 rows, so a missing listing is not evidence; leaving a list is never an exit.",
                  "Support columns come from the latest Chartink capture; context only."]
    tmp = VIEW_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, default=str))
    tmp.replace(VIEW_FILE)
    return v


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mast_weekly_chartink")
    ap.add_argument("cmd", choices=["sync", "run", "audit", "status", "view"])
    ap.add_argument("--now")
    ap.add_argument("--session")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=30)
    a = ap.parse_args(argv)
    cfg = json.loads(CONFIG.read_text())
    if cfg["execution"].get("broker_orders"):
        raise SystemExit("refusing: broker_orders must be false for this experiment")
    if a.cmd == "view":
        v = write_view(cfg, mc._as_ist(a.now) if a.now else None)
        print(json.dumps({"written": str(VIEW_FILE), "completed_week": v["completed_week"],
                          "long": len(v["entries"]["long"]), "short": len(v["entries"]["short"]), "runner": v["runner"]}))
        return
    if a.cmd == "audit":
        print(json.dumps(audit(a.session, cfg), indent=1, default=str))
        return
    meta_hol = json.loads((SHARED_DIR / "states_latest.json").read_text()).get("holidays", []) \
        if (SHARED_DIR / "states_latest.json").exists() else []
    book = open_book(cfg, meta_hol)
    if a.cmd == "status":
        print(json.dumps(book.summary(), indent=1, default=str))
        return
    while True:
        now = mc._as_ist(a.now) if a.now else datetime.now(mc.IST)
        try:
            print(json.dumps(run_cycle(cfg, book, now, a.cmd), default=str), flush=True)
        except Exception as e:                               # last resort: never let one cycle end the runner
            print(json.dumps({"at": now.isoformat(), "cycle_error": repr(e)[:300]}), flush=True)
        if a.cmd == "sync" or a.once:
            break
        _time.sleep(a.interval)


if __name__ == "__main__":
    main()
