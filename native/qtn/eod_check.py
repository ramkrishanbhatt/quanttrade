"""Automatic end-of-day evidence check (read-only, PAPER research).

Scope: the Native intraday ledger, MAST multi-day ledgers and Native's saved EOD feed report for ONE session.
NOT covered: Chartink paper/capture checks, report-to-ledger reconciliation, strategy/rules-hash changes,
weekly comparison. It does not replace the owner/Astra EOD review.

Produces data_status OK / WATCH / FAIL with every UNKNOWN listed (UNKNOWN is never OK), per-strategy performance
(gross, model costs, net, realised exit-sequence drawdown, unresolved exposure) and separate intraday and multi-day
checks. data_status is evidence quality only: NOT profitability and NOT readiness for real money.

Read-only: inputs opened `mode=ro`, each ledger read inside one read transaction (one snapshot). Logical hashes of the
extracted rows are recorded, because a main-file hash does not cover uncheckpointed WAL contents.
Thresholds are versioned; the full values are archived in every report.
"""
import hashlib
import json
import math
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

from . import session as SP
from .timeutil import IST, now_ist

THRESHOLDS = {
    "version": "EOD_CHECK_THRESHOLDS_V1_2_PROPOSED",
    "status": "PROPOSED diagnostics - not owner-approved limits, not an executable-deadline definition",
    # trading phases come from the dated policy in qtn/session.py (identity recorded in every report)
    "eod_ready_ist": "15:45",                # a run for today before this is a pre-EOD invocation
    "deadline_reason_prefixes": ["TIME EXIT", "SHORT EXIT"],
    "deadline_lag_watch_s": 15, "deadline_lag_fail_s": 60,   # processing-lag diagnostics only
    "decision_to_trade_watch_s": 120,
    "multiday_exposed_states": ["OPEN", "EXIT_PENDING"],
    "multiday_unpriced_fail_fraction": 0.10,  # by count OR by notional
    "multiday_closing_mark_ist": "15:25",     # descriptive, not an official close
    "feed_longest_gap_watch_s": 60, "feed_longest_gap_fail_s": 300,
    "feed_max_dispatch_watch_ms": 10000, "feed_max_dispatch_fail_ms": 60000,
    "feed_reconnects_watch": 20, "feed_decode_errors_fail": 1,
    "coverage_unknown_minutes_watch_fraction": 0.01, "coverage_unknown_minutes_fail_fraction": 0.05,
    "session_minutes": 375,
}
RANK = {"OK": 0, "UNKNOWN": 1, "WATCH": 1, "FAIL": 2}
SCOPE = ("Native intraday ledger + MAST multi-day ledgers + Native EOD feed report. Not covered: Chartink, "
         "report-to-ledger reconciliation, rules-hash changes, weekly comparison.")
DISCLAIMER = ("Data status describes evidence quality only: it is not profitability and not readiness for real money. "
              "Costs are model estimates, fills are paper observations.")


def thresholds_hash(t):
    return hashlib.sha256(json.dumps(t, sort_keys=True).encode()).hexdigest()[:12]


def _hm(s):
    return time.fromisoformat(s)


def _aware_ist(s):
    """Aware ISO timestamp -> IST datetime; None if missing, unparsable or naive (never guessed)."""
    if not isinstance(s, str) or not s:
        return None
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None or t.utcoffset() is None:
        return None
    return t.astimezone(IST)


def _num(x, positive=False):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and (x > 0 or not positive)


def _file_info(p):
    p = Path(p)
    if not p.is_file():
        return {"path": str(p), "exists": False}
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return {"path": str(p), "exists": True, "bytes": p.stat().st_size, "main_file_sha256_12": h.hexdigest()[:12],
            "note": "main-file hash excludes WAL; logical_sha256 identifies the rows actually read"}


def _logical(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _read_all(target, fn, **kw):
    db = sqlite3.connect(target, isolation_level=None, **kw)
    try:
        db.execute("BEGIN")
        out = fn(db)
        db.execute("COMMIT")
        return out
    finally:
        db.close()


def _snapshot(path, fn):
    """Run fn(db) inside ONE read transaction, so every row that affects the verdict comes from one snapshot.

    A quiescent ledger (no sidecar files) is read `immutable=1` with a size/mtime guard (creates no files under any
    SQLite version). Otherwise the ledger is opened `mode=ro`. If that open fails (in this environment, e.g. a WAL ledger closed cleanly
    so no -shm exists), a copy is read ONLY when the ledger is verifiably quiescent: no -wal or -shm file, and the main
    file's size and mtime identical before and after the copy. Otherwise the error propagates and the check is UNKNOWN.
    The ledger is never opened for writing.
    """
    path = Path(path).resolve()
    sidecars = lambda: any(Path(str(path) + x).exists() for x in ("-wal", "-shm", "-journal"))
    if not sidecars():
        # Quiescent ledger (no -wal/-shm/-journal). SQLite >= 3.4x would CREATE empty -wal/-shm files on a plain
        # mode=ro open of a WAL-mode file (Python 3.14 / SQLite 3.50), so read it immutable, which creates nothing,
        # and accept the result only if the file and its sidecars were unchanged across the read.
        st = path.stat()
        try:
            out = _read_all("file:%s?mode=ro&immutable=1" % path, fn, uri=True)
        except sqlite3.OperationalError:
            out = None
        st2 = path.stat()
        if out is not None and (st.st_size, st.st_mtime_ns) == (st2.st_size, st2.st_mtime_ns) and not sidecars():
            return out
    try:
        return _read_all("file:%s?mode=ro" % path, fn, uri=True)
    except sqlite3.OperationalError:
        if sidecars():
            raise
        st = path.stat()
        with tempfile.TemporaryDirectory(prefix="eod_check_ro_") as tmp:
            dst = Path(tmp) / path.name
            shutil.copy2(path, dst)
            st2 = path.stat()
            if (st.st_size, st.st_mtime_ns) != (st2.st_size, st2.st_mtime_ns) or sidecars():
                raise sqlite3.OperationalError("ledger changed during quiescent copy; refusing")
            return _read_all(str(dst), fn)


def _q(sql, *args):
    return lambda db: db.execute(sql, args).fetchall()


def policy_identity():
    return {"module": "qtn.session", "open": SP.OPEN, "cash_close": SP.CASH_CLOSE,
            "sha256_12": hashlib.sha256(json.dumps([SP.OPEN, SP.CASH_CLOSE, SP.CAS_SCHEDULE]).encode()).hexdigest()[:12]}


def _check(cid, scope, status, value=None, threshold=None, detail=""):
    return {"id": cid, "scope": scope, "status": status, "value": value, "threshold": threshold, "detail": detail}


# ---------------------------------------------------------------- intraday (Native)
def _times(p):
    """Separate evidence: entry, recorded completion, decision/cutoff and trade price time (never substituted)."""
    a = p.get("exit_audit") or {}
    return {"entry": _aware_ist(p.get("entry_time")),
            "done": _aware_ist(a.get("exit_time")) or _aware_ist(p.get("exit_time")),
            "cut": _aware_ist(a.get("signal_or_cutoff_time")),
            "trade": _aware_ist(a.get("exit_trade_time") or p.get("exit_trade_time")),
            "trade_raw": a.get("exit_trade_time") or p.get("exit_trade_time"),
            "bar_based": "BAR" in str(p.get("exit_basis", "")).upper()}


def _validate_intraday(p, day):
    """Problems that stop a record from being clean evidence (listed, never turned into zero)."""
    bad, t = [], _times(p)
    if not _num(p.get("entry_price"), True) or not isinstance(p.get("quantity"), int) or p.get("quantity", 0) <= 0:
        bad.append("entry price/quantity")
    en = t["entry"]
    if en is None:
        bad.append("entry_time missing/naive")
    elif en.date().isoformat() != day or SP.phase(en, False) != SP.CONTINUOUS:
        bad.append("entry_time %s outside the session" % en.isoformat())
    if p.get("paper_state") == "EXITED":
        if not _num(p.get("booked_pnl")):
            bad.append("booked_pnl")
        c = p.get("modeled_costs")
        if isinstance(c, dict) and c.get("total") is not None and not (_num(c["total"]) and c["total"] >= 0):
            bad.append("costs")
        ex = t["done"]
        if ex is None:
            bad.append("exit_time missing/naive")
        elif ex.date().isoformat() != day:
            bad.append("exit date %s" % ex.date())
        if en is not None and ex is not None and ex < en:
            bad.append("exit before entry")
        tr = t["trade"]
        if t["trade_raw"] and tr is None:
            bad.append("exit_trade_time naive/unparsable")
        if tr is not None:
            if tr.date().isoformat() != day:
                bad.append("price date %s" % tr.date())
            if ex is not None and tr > ex:
                bad.append("price %s after recorded completion %s" % (tr.strftime("%H:%M:%S"), ex.strftime("%H:%M:%S")))
            if en is not None and tr < en:
                bad.append("price before entry")
            if t["cut"] is not None and tr < t["cut"]:
                bad.append("price before decision/cutoff")
    return bad


def _intraday(day, path, T, checks, inputs):
    if not path or not Path(path).is_file():
        checks.append(_check("INTRADAY_LEDGER", "intraday", "UNKNOWN", detail="Native ledger not found"))
        return {}
    try:
        def read(db):
            rows = db.execute("SELECT id, strategy, payload_json FROM positions WHERE session_date=? ORDER BY id", (day,)).fetchall()
            has = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone() is not None
            runs = db.execute("SELECT started_utc FROM runs ORDER BY started_utc").fetchall() if has else []
            return rows, has, runs
        rows, has_runs, runs = _snapshot(path, read)
    except sqlite3.Error as e:
        checks.append(_check("INTRADAY_LEDGER", "intraday", "UNKNOWN", detail="unreadable: %s" % type(e).__name__))
        return {}
    inputs["native_logical_sha256"] = _logical([rows, has_runs, runs])
    observed = has_runs and any((_aware_ist(s) or datetime.min.replace(tzinfo=IST)).date().isoformat() == day for (s,) in runs)
    checks.append(_check("INTRADAY_LEDGER", "intraday", "OK" if observed else "UNKNOWN", value={"positions": len(rows)},
                         detail="session run recorded" if observed else
                         "no Native run recorded for this session: zero positions cannot be read as zero trades"))
    by = {}
    for pid, strat, pj in rows:
        p = json.loads(pj); p["_id"] = pid
        by.setdefault(strat, []).append(p)
    perf, unresolved, invalid = {}, [], []
    dl_total, dl_unknown, dl_bad, lags = 0, [], [], []
    waits, after_close, not_continuous, elig_unknown, price_unknown, no_cost = [], [], [], [], [], 0
    for strat in sorted(by):
        ps = by[strat]
        bad = {p["_id"]: _validate_intraday(p, day) for p in ps}
        invalid += ["%s %s: %s" % (p.get("symbol"), strat, ", ".join(bad[p["_id"]])) for p in ps if bad[p["_id"]]]
        done = [p for p in ps if p.get("paper_state") == "EXITED"]
        openp = [p for p in ps if p.get("paper_state") != "EXITED"]
        unresolved += ["%s %s %s" % (p.get("symbol"), strat, p.get("paper_state")) for p in openp]
        clean = not any(bad.values())
        costs_known = all(isinstance(p.get("modeled_costs"), dict) and _num(p["modeled_costs"].get("total")) for p in done)
        no_cost += 0 if costs_known else 1
        gross = round(sum(p["booked_pnl"] for p in done), 2) if clean else None
        costs = round(sum(p["modeled_costs"]["total"] for p in done), 2) if clean and costs_known else None
        net = round(gross - costs, 2) if gross is not None and costs is not None else None
        notional = sum(p["entry_price"] * p["quantity"] for p in ps) if clean else None
        dd = None
        if net is not None:
            dd, peak, run = 0.0, 0.0, 0.0
            for p in sorted(done, key=lambda p: (_aware_ist(p["exit_time"]), p.get("symbol") or "", p["_id"])):
                run += p["booked_pnl"] - p["modeled_costs"]["total"]
                peak = max(peak, run); dd = max(dd, peak - run)
            dd = round(dd, 2)
        perf[strat] = {
            "n": len(ps), "closed": len(done), "long": sum(p.get("side") == "long" for p in ps),
            "short": sum(p.get("side") == "short" for p in ps), "complete": clean and costs_known,
            "gross": gross, "costs": costs, "net": net,
            "net_winners": sum(1 for p in done if p["booked_pnl"] - p["modeled_costs"]["total"] > 0) if net is not None else None,
            "net_pct_of_entry_notional": round(100 * net / notional, 4) if net is not None and notional else None,
            "max_drawdown_exit_sequence": dd,
            "unresolved_notional": round(sum(p["entry_price"] * p["quantity"] for p in openp
                                             if _num(p.get("entry_price")) and _num(p.get("quantity"))), 2),
        }
        for p in done:
            tag = "%s %s" % (p.get("symbol"), strat)
            t = _times(p)
            done_t, cut, trade_t = t["done"], t["cut"], t["trade"]
            if done_t is not None and done_t.date().isoformat() == day and SP.phase(done_t, False) != SP.CONTINUOUS:
                after_close.append("%s %s" % (tag, done_t.strftime("%H:%M:%S")))
            # price evidence: a trade timestamp, or the bar time for an explicitly bar-based exit; never substituted
            price_t, basis = (trade_t, "trade") if trade_t else (done_t, "bar") if t["bar_based"] and done_t else (None, None)
            if price_t is None:
                price_unknown.append(tag)
            elif price_t.date().isoformat() == day:
                el = {"AUCTION": True, "NO_AUCTION": False}.get(p.get("session_eligibility"))
                if el is not None:
                    if SP.phase(price_t, el) != SP.CONTINUOUS:
                        not_continuous.append("%s %s %s %s" % (tag, basis, price_t.strftime("%H:%M:%S"), SP.phase(price_t, el)))
                elif SP.phase(price_t, False) != SP.CONTINUOUS:
                    not_continuous.append("%s %s %s %s" % (tag, basis, price_t.strftime("%H:%M:%S"), SP.phase(price_t, False)))
                elif SP.phase(price_t, True) != SP.CONTINUOUS:
                    elig_unknown.append("%s %s %s" % (tag, basis, price_t.strftime("%H:%M:%S")))
            if str(p.get("exit_reason", "")).startswith(tuple(T["deadline_reason_prefixes"])):
                dl_total += 1
                if cut is None or done_t is None:
                    dl_unknown.append(tag); continue
                lag = round((done_t - cut).total_seconds(), 1)
                if lag < 0 or (trade_t is not None and (trade_t < cut or trade_t > done_t)):
                    dl_bad.append("%s completion %.1fs" % (tag, lag)); continue
                lags.append((lag, round((trade_t - cut).total_seconds(), 1) if trade_t else None, tag))
            elif cut is not None:
                waits.append((cut, trade_t, done_t, p.get("symbol"), strat))
    checks.append(_check("INTRADAY_RECORD_VALIDITY", "intraday", "FAIL" if invalid else "OK", value={"invalid": invalid},
                         detail="invalid records make their strategy's P/L incomplete (None), never zero"))
    checks.append(_check("INTRADAY_ALL_CLOSED", "intraday", "FAIL" if unresolved else "OK",
                         value={"unresolved": unresolved}, detail="intraday positions must be closed by EOD"))
    checks.append(_check("INTRADAY_EXIT_IN_SESSION", "intraday",
                         "FAIL" if after_close or not_continuous else "WATCH" if elig_unknown else
                         "UNKNOWN" if price_unknown else "OK",
                         value={"completion_outside_session": after_close, "price_not_continuous": not_continuous,
                                "eligibility_unknown_price_in_auction_window": elig_unknown,
                                "price_time_unknown": price_unknown},
                         threshold=policy_identity(),
                         detail="completion must be in continuous hours (IST); the price (trade time, or bar time for "
                                "bar-based exits; never substituted) must be CONTINUOUS for the stock's eligibility "
                                "under the dated session policy"))
    mx = max((l for l, _, _ in lags), default=None)
    st = ("FAIL" if dl_bad or (mx is not None and mx > T["deadline_lag_fail_s"]) else
          "WATCH" if (mx is not None and mx > T["deadline_lag_watch_s"]) else "UNKNOWN" if dl_unknown else "OK")
    checks.append(_check("INTRADAY_DEADLINE_LAG", "intraday", st, threshold=[T["deadline_lag_watch_s"], T["deadline_lag_fail_s"]],
                         value={"deadline_exits": dl_total, "evaluable": len(lags), "unknown": dl_unknown, "invalid": dl_bad,
                                "max_completion_lag_s": mx,
                                "max_price_lag_s": max((pl for _, pl, _ in lags if pl is not None), default=None),
                                "price_lag_evaluable": sum(pl is not None for _, pl, _ in lags),
                                "positive_lateness": ["%s completion %.1fs price %ss" % (n, l, pl) for l, pl, n in sorted(lags, reverse=True) if l > 0]},
                         detail="processing-lag diagnostic (recorded completion and price time minus deadline); "
                                "not an executable-deadline definition"))
    events = {}
    for cut, price_t, done_t, sym, strat in waits:
        events.setdefault((sym, cut, price_t), []).append(strat)
    slow = []
    for (sym, cut, price_t), strats in sorted(events.items(), key=lambda kv: (kv[0][0] or "", kv[0][1])):
        w = (price_t - cut).total_seconds() if price_t else None
        if w is not None and w > T["decision_to_trade_watch_s"]:
            slow.append({"symbol": sym, "decision": cut.isoformat(), "decision_to_price_s": None if w is None else round(w, 1),
                         "strategies": sorted(strats)})
    checks.append(_check("INTRADAY_DECISION_TO_PRICE", "intraday", "WATCH" if slow else "OK",
                         value={"decision_exit_records": len(waits), "underlying_events": len(events), "slow_events": slow,
                                "price_time_unknown_events": sum(1 for (_, _, pt) in events if pt is None)},
                         threshold=T["decision_to_trade_watch_s"],
                         detail="decision time to the price timestamp used, grouped by stock event; cause UNKNOWN "
                                "(thin trading, feed delay, missing data or phase restriction)"))
    checks.append(_check("INTRADAY_COSTS", "intraday", "UNKNOWN" if no_cost else "OK",
                         value={"strategies_missing_costs": no_cost}, detail="model costs, not contract notes"))
    return perf


# ---------------------------------------------------------------- multi-day (MAST)
def _multiday(day, paths, T, checks, inputs):
    if not paths:
        checks.append(_check("MULTIDAY_LEDGER", "multi_day", "UNKNOWN", detail="no multi-day ledger supplied"))
        return {}
    perf, states = {}, tuple(T["multiday_exposed_states"])
    close_mark = _hm(T["multiday_closing_mark_ist"])
    for path in paths:
        name = "mast" if len(paths) == 1 else Path(path).stem
        if not Path(path).is_file():
            checks.append(_check("MULTIDAY_LEDGER:" + name, "multi_day", "UNKNOWN", detail="not found")); continue
        try:
            def read(db):
                allpos = db.execute("SELECT id, state, payload_json FROM positions ORDER BY id").fetchall()
                marks = db.execute("SELECT position_id, session_date, ltp, ltt FROM marks WHERE post_exit=0 AND session_date<=? "
                                   "ORDER BY position_id, ltt", (day,)).fetchall()
                later = db.execute("SELECT count(*) FROM marks WHERE session_date>?", (day,)).fetchone()[0]
                has_ev = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone() is not None
                ev = db.execute("SELECT at FROM events ORDER BY at").fetchall() if has_ev else []
                return allpos, marks, later, ev
            all_rows, mark_rows, later, ev_rows = _snapshot(path, read)
        except (sqlite3.Error, OSError) as e:
            checks.append(_check("MULTIDAY_LEDGER:" + name, "multi_day", "UNKNOWN", detail=type(e).__name__)); continue
        inputs.setdefault("multiday_logical_sha256", {})[name] = _logical([all_rows, mark_rows, later, ev_rows])
        # As-of guard: the ledger holds CURRENT state. A past-day view is supported only if nothing in it is dated
        # after the requested day (positions entered/exited later, later marks or later events); otherwise refuse.
        end = datetime.combine(datetime.fromisoformat(day).date(), time(23, 59, 59), IST)
        later_ev = []
        for pid, state, pj in all_rows:
            pl = json.loads(pj)
            for k, v in pl.items():
                if (k.endswith("_time") or k.endswith("_at")) and (_aware_ist(v) or end) > end:
                    later_ev.append("%s %s %s" % (pid, k, v)); break
        later_ev += ["event %s" % a for (a,) in ev_rows if (_aware_ist(a) or end) > end][:5]
        if later or later_ev:
            checks.append(_check("MULTIDAY_LEDGER:" + name, "multi_day", "UNKNOWN",
                                 value={"later_marks": later, "later_records": later_ev[:10]},
                                 detail="ledger holds evidence dated after %s: historical as-of reconstruction is not "
                                        "supported, so this day's exposure is not reported" % day))
            continue
        pos_rows = [r for r in all_rows if r[1] in states]
        pos = []
        for pid, state, pj in pos_rows:
            p = json.loads(pj); p["_id"], p["_state"] = pid, state; pos.append(p)
        last = {}
        for pid, sd, ltp, ltt in mark_rows:
            t = _aware_ist(ltt)
            if pid not in last or (t and last[pid][1] and t > last[pid][1]):
                last[pid] = (ltp, t, sd)
        invalid = [p["_id"] for p in pos if not (_num(p.get("entry_price"), True) and isinstance(p.get("quantity"), int) and p["quantity"] > 0)]
        good = [p for p in pos if p["_id"] not in invalid]
        notional = lambda p: p["entry_price"] * p["quantity"]
        priced = {p["_id"] for p in good if p["_id"] in last and last[p["_id"]][1] is not None
                  and last[p["_id"]][1].date().isoformat() == day and _num(last[p["_id"]][0], True)}
        unpriced = [p for p in good if p["_id"] not in priced]
        early = sorted(p["_id"] for p in good if p["_id"] in priced and last[p["_id"]][1].time() < close_mark)
        tot = sum(notional(p) for p in good)
        un_n = sum(notional(p) for p in unpriced)
        frac_n = (un_n / tot) if tot else 0.0
        frac_c = (len(unpriced) / len(good)) if good else 0.0
        status = ("FAIL" if invalid or frac_c > T["multiday_unpriced_fail_fraction"] or frac_n > T["multiday_unpriced_fail_fraction"]
                  else "WATCH" if unpriced else "OK")
        detail_unpriced = [{"id": p["_id"], "symbol": p.get("symbol"), "state": p["_state"], "notional": round(notional(p), 2),
                            "last_mark_session": last.get(p["_id"], (None, None, None))[2]} for p in unpriced]
        pending = [{"id": p["_id"], "symbol": p.get("symbol"), "since": p.get("exit_available_time") or p.get("exit_pending_since")}
                   for p in good if p["_state"] != "OPEN"]
        checks.append(_check("MULTIDAY_PRICED_TODAY:" + name, "multi_day", status,
                             value={"exposed": len(pos), "unpriced": detail_unpriced, "unpriced_notional": round(un_n, 2),
                                    "invalid": invalid, "pending_exit": pending},
                             threshold=T["multiday_unpriced_fail_fraction"],
                             detail="open and exit-pending holdings are legitimate exposure; each needs a price dated this "
                                    "session (FAIL above the fraction by count or by notional)"))
        checks.append(_check("MULTIDAY_CLOSING_MARK:" + name, "multi_day", "WATCH" if early else "OK",
                             value={"priced_before_threshold": early}, threshold=T["multiday_closing_mark_ist"],
                             detail="a morning price dated today is not a closing valuation"))
        sgn = lambda p: 1 if p.get("side") == "long" else -1
        part = sum(sgn(p) * (last[p["_id"]][0] - p["entry_price"]) * p["quantity"] for p in good if p["_id"] in priced)
        perf[name] = {"exposed": len(pos), "open_notional": round(tot, 2), "unpriced_notional": round(un_n, 2),
                      "states": {s: sum(p["_state"] == s for p in pos) for s in states},
                      "unrealised_priced_today": round(part, 2), "complete": not unpriced and not invalid,
                      "unrealised_note": ("gross, priced-today holdings only; PARTIAL - %.2f notional has no price this session"
                                          % un_n) if unpriced else "gross, all exposed holdings priced this session; not booked"}
    return perf


# ---------------------------------------------------------------- feed / coverage
def _feed(day, path, T, checks):
    def unknown(why):
        checks.append(_check("FEED_HEALTH", "data", "UNKNOWN", detail=why))
        checks.append(_check("FEED_COVERAGE", "data", "UNKNOWN", detail=why))
    if not path or not Path(path).is_file():
        return unknown("Native EOD report not found")
    try:
        r = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return unknown("report unreadable")
    st, rs = r.get("status") or {}, r.get("report_state") or {}
    close = datetime.combine(datetime.fromisoformat(day).date(), _hm(SP.CASH_CLOSE), IST)
    gen, last = _aware_ist(r.get("generated_ist") or rs.get("generated_ist")), _aware_ist(rs.get("last_completed_boundary") or st.get("last_boundary"))
    why = []
    if r.get("session") != day or st.get("session_date") not in (None, day):
        why.append("report session %s != %s" % (r.get("session"), day))
    if gen is None or gen < close:
        why.append("report not generated after the session close")
    if last is None or last < close:
        why.append("report's last completed boundary is not the session close")
    if why:
        return unknown("; ".join(why))
    fh = st.get("feed_health") or {}
    vals = {k: fh.get(k) for k in ("decode_errors", "longest_gap_s", "max_dispatch_ms", "reconnects")}
    known = {k: v for k, v in vals.items() if _num(v) and v >= 0}
    fail = [k for k, lim in (("decode_errors", T["feed_decode_errors_fail"] - 1e-9), ("longest_gap_s", T["feed_longest_gap_fail_s"]),
                             ("max_dispatch_ms", T["feed_max_dispatch_fail_ms"])) if k in known and known[k] > lim]
    watch = [k for k, lim in (("longest_gap_s", T["feed_longest_gap_watch_s"]), ("max_dispatch_ms", T["feed_max_dispatch_watch_ms"]),
                              ("reconnects", T["feed_reconnects_watch"])) if k in known and known[k] > lim]
    missing = sorted(set(vals) - set(known))
    checks.append(_check("FEED_HEALTH", "data", "FAIL" if fail else "WATCH" if watch else "UNKNOWN" if missing else "OK",
                         value=dict(vals, failing=fail, watching=watch, missing=missing),
                         detail="symptom thresholds; duration, held-stock impact and recovery are not assessed"))
    cov = r.get("data_coverage") or {}
    m, u = cov.get("members"), cov.get("unknown_instrument_minutes")
    if not (_num(m, True) and _num(u) and u >= 0):
        checks.append(_check("FEED_COVERAGE", "data", "UNKNOWN", value=cov, detail="coverage fields missing"))
    else:
        f = u / (m * T["session_minutes"])
        checks.append(_check("FEED_COVERAGE", "data", "FAIL" if f > T["coverage_unknown_minutes_fail_fraction"] else
                             "WATCH" if f > T["coverage_unknown_minutes_watch_fraction"] else "OK",
                             value={"unknown_minutes": u, "denominator": "%d members x %d minutes" % (m, T["session_minutes"]),
                                    "fraction": round(f, 4)},
                             detail="unknown minutes are not proven outages or no-trade minutes"))


# ---------------------------------------------------------------- build / write
def build(day, *, native_db, mast_dbs, eod_report, thresholds=None, now=None):
    T = thresholds or THRESHOLDS
    now = (now or now_ist()).astimezone(IST)
    checks, inputs = [], {}
    if now < datetime.combine(datetime.fromisoformat(day).date(), _hm(T["eod_ready_ist"]), IST):
        checks.append(_check("RUN_TIMING", "data", "UNKNOWN", value={"run_at": now.isoformat()},
                             detail="invoked before EOD for this session: open positions and feed figures are not final"))
    intraday = _intraday(day, native_db, T, checks, inputs)
    multi = _multiday(day, list(mast_dbs or []), T, checks, inputs)
    _feed(day, eod_report, T, checks)
    worst = max((RANK[c["status"]] for c in checks), default=1)
    out = {
        "session": day, "checker": "qtn.eod_check v1.1", "scope": SCOPE,
        "data_status": {0: "OK", 1: "WATCH", 2: "FAIL"}[worst],
        "unknown_count": sum(c["status"] == "UNKNOWN" for c in checks),
        "disclaimer": DISCLAIMER,
        "thresholds": {"values": T, "sha256_12": thresholds_hash(T)},
        "session_policy": policy_identity(),
        "inputs": dict(inputs, native_db=_file_info(native_db) if native_db else None,
                       mast_dbs=[_file_info(p) for p in mast_dbs or []],
                       eod_report=_file_info(eod_report) if eod_report else None),
        "checks": checks,
        "performance": {"intraday": intraday, "multi_day": multi},
    }
    out["content_sha256"] = hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()
    return out


def summary_md(r):
    L = ["# EOD check %s: data %s" % (r["session"], r["data_status"]), "", "_%s_" % r["disclaimer"], "",
         "Scope: %s" % r["scope"], ""]
    if r["unknown_count"]:
        L += ["**UNKNOWN: %d check(s) could not be evaluated** (never counted as OK)." % r["unknown_count"], ""]
    L += ["| Check | Status | Detail |", "|---|---|---|"]
    for c in r["checks"]:
        v = c["value"]
        brief = "; ".join("%s=%s" % (k, (len(x) if isinstance(x, list) else x)) for k, x in v.items()) if isinstance(v, dict) else ""
        L.append("| %s | %s | %s %s |" % (c["id"], c["status"], brief, c["detail"]))
    L += ["", "| Intraday strategy | n | Gross | Costs | Net | Net winners | Net % notional | Exit-seq DD | Unresolved | Complete |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for k, s in r["performance"]["intraday"].items():
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (k, s["n"], s["gross"], s["costs"], s["net"],
                 s["net_winners"], s["net_pct_of_entry_notional"], s["max_drawdown_exit_sequence"], s["unresolved_notional"], s["complete"]))
    for k, s in r["performance"]["multi_day"].items():
        L += ["", "Multi-day %s: %d exposed %s, notional %s, unpriced notional %s, unrealised %s (%s)." % (
            k, s["exposed"], s["states"], s["open_notional"], s["unpriced_notional"], s["unrealised_priced_today"], s["unrealised_note"])]
    L += ["", "Thresholds %s (%s); content %s" % (r["thresholds"]["values"]["version"], r["thresholds"]["sha256_12"],
                                                 r["content_sha256"][:12])]
    return "\n".join(L) + "\n"


def _atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write(r, out_dir):
    """Publish JSON + Markdown as one generation, then switch the pointer.

    Layout: <out>/eod_check_<day>/<content12>.<unique>/report.json|report.md and <out>/eod_check_<day>.current.json.
    The pointer is replaced last, so readers following it always get a matching pair. A failure before that leaves
    the previous pointer (and pair) in place; the incomplete generation is removed. Recovery: re-run the command.
    """
    out = Path(out_dir)
    day_dir = out / ("eod_check_%s" % r["session"])
    day_dir.mkdir(parents=True, exist_ok=True)
    pointer = out / ("eod_check_%s.current.json" % r["session"])
    gen = Path(tempfile.mkdtemp(dir=str(day_dir), prefix=r["content_sha256"][:12] + "."))   # never reused or overwritten
    j, m = gen / "report.json", gen / "report.md"
    try:
        _atomic(j, json.dumps(r, indent=1, sort_keys=True, default=str))
        _atomic(m, summary_md(r))
        _atomic(pointer, json.dumps({"session": r["session"], "content_sha256": r["content_sha256"],
                                     "data_status": r["data_status"], "json": str(j), "md": str(m)}, indent=1))
    except BaseException:
        shutil.rmtree(gen, ignore_errors=True)
        raise
    return {"json": str(j), "md": str(m), "pointer": str(pointer)}


def read_current(out_dir, day):
    p = json.loads((Path(out_dir) / ("eod_check_%s.current.json" % day)).read_text())
    return p
