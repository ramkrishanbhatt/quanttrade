#!/usr/bin/env python3
"""LEARN_V1_1 - read-only post-close pattern learning (`bash native.sh learn [YYYY-MM-DD|all]`).

Re-evaluates, after every closed session, whether the entry filters found in the 23 Nov 2026 pattern study
(docs/research/2026-11-23/pattern_study) still hold, using every completed paper trade through the chosen session.

Universes (completed paper trades only; OPEN rows are never read as outcomes):
  native_long   native_v1_shadow longs   (Core's widest long source)        cost 0.16 %
  native_short  native_v1_0_1_sym shorts                                    cost 0.16 %
  core_<arm>    Core intraday_long / intraday_short (0.16 %), delivery_long (0.59 %)
Costs are the modelled round trips (fees.py estimate; account plan unverified). net = gross - cost; a WIN is net > 0.

A filter is judged against its universe's baseline (all evaluable trades) in each half of that universe's sessions
(early = first floor(n/2) sessions). HOLDS_BOTH_HALVES only when the pass subset's net mean beats the baseline in BOTH
halves; LOW_SAMPLE when either half has < 30 passing trades; SPLIT_SENSITIVE when the verdict differs under the
23 Nov study's fixed cut (early < 2026-11-11 <= late). Expanding-window (cumulative) deltas and an out-of-sample
block (sessions after FREEZE, the date the filters were registered) are reported too. Nothing here is an edge claim and
nothing is promoted: a filter that holds still needs the 10-session review and 18-session walk-forward gates
(docs/research/2026-11-22/SHADOW_EXIT_SPRINT_V1_CLAUDE_REVIEW.md) plus owner approval.

LEARN_V1_1 (25 Nov 2026) adds index market signals beside (never replacing) the median-stock proxy: NIFTY 50, BANK NIFTY
and NIFTY 500 % change since the 09:15 open, as of the last completed 1m bar before entry (at most INDEX_MAX_AGE_MIN old).
Index bars come from data/index_bars/index_bars.sqlite3 (tools/index_backfill.py, exchange REST candles) or, failing
that, live-captured candles_1m rows (QTN_INDEX_BARS=1, source 'index_feed'). Where neither has the session's 09:15 bar
and a fresh bar before entry, the index filters are UNEVALUABLE for that trade, never guessed. The index filters
(INDEX_FILTERS) start their own out-of-sample clock at INDEX_FREEZE and are reported under `index_filters` /
`index_gates` / `index_signal`; the LEARN_V1 sections (`filters`, `universes`, `gates`, ...) are byte-identical to LEARN_V1
(tests/fixtures/learn_v1_golden.json). The median-stock proxy ignores NSE_INDEX rows.

Read-only: every SQLite source is opened with mode=ro; the only writes are data/reports/learn/<through>/ (reports and a
per-session market-proxy cache). No engine, ruleset, ledger, sprint config or Core V1.1 file is touched."""
from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import statistics
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.timeutil import IST  # noqa: E402

POLICY = "LEARN_V1_1"
FREEZE = "2026-11-23"           # filters registered from data through this session; later sessions are out-of-sample
INDEX_FREEZE = "2026-11-25"     # LEARN_V1_1 index filters registered on this session; their own out-of-sample clock
INDEX_MAX_AGE_MIN = 5           # index bar used at entry must start at most this many minutes before the entry minute
INDEX_SIGNALS = {"nifty": "NSE_INDEX|Nifty 50", "banknifty": "NSE_INDEX|Nifty Bank", "nifty500": "NSE_INDEX|Nifty 500"}
INDEX_DB = Path("index_bars") / "index_bars.sqlite3"
LOW_SAMPLE_N = 30
STUDY_SPLIT = "2026-11-11"      # the 23 Nov study's fixed early/late cut; a robustness check beside the session median
COSTS = {"native": 0.16, "intraday_long": 0.16, "intraday_short": 0.16, "delivery_long": 0.59}
NATIVE_SOURCES = {"native_long": ("native_v1_shadow", "long"), "native_short": ("native_v1_0_1_sym", "short")}
GATES = (("review_10", 10), ("walk_forward_18", 18))


# ------------------------------------------------------------------ pure statistics

def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.fmean(xs), 4) if xs else None


def stats(trades):
    n = len(trades)
    if not n:
        return {"n": 0, "win_pct": None, "gross": None, "net": None, "mfe": None, "mae": None}
    return {"n": n, "win_pct": round(100 * sum(t["net"] > 0 for t in trades) / n, 1),
            "gross": _mean(t["gross"] for t in trades), "net": _mean(t["net"] for t in trades),
            "mfe": _mean(t.get("mfe") for t in trades), "mae": _mean(t.get("mae") for t in trades)}


def split_sessions(sessions):
    s = sorted(set(sessions))
    k = len(s) // 2
    return s[:k], s[k:]


def _compare(passed, base):
    p, b = stats(passed), stats(base)
    delta = round(p["net"] - b["net"], 4) if p["n"] and b["n"] else None
    return {"pass": p, "base": b, "delta": delta}


def _holds(ev, early, late):
    d = [_compare([t for t, v in ev if v and t["session"] in ss], [t for t, _ in ev if t["session"] in ss])["delta"]
         for ss in (set(early), set(late))]
    return None if None in d or not early or not late else all(x > 0 for x in d), d


def evaluate_filter(f, trades, freeze=FREEZE, study_split=STUDY_SPLIT):
    """f: {id, universe, label, pred(trade) -> True/False/None}. None = not evaluable (missing input): excluded."""
    uni = [t for t in trades if t["universe"] == f["universe"]]
    ev = [(t, f["pred"](t)) for t in uni]
    unevaluable = sum(1 for _, v in ev if v is None)
    ev = [(t, bool(v)) for t, v in ev if v is not None]
    sessions = sorted({t["session"] for t, _ in ev})
    early, late = split_sessions(sessions)
    out = {"id": f["id"], "universe": f["universe"], "label": f["label"], "note": f.get("note"),
           "unevaluable": unevaluable, "sessions": len(sessions),
           "split": {"early": [early[0], early[-1]] if early else None, "late": [late[0], late[-1]] if late else None}}
    for name, ss in (("early", set(early)), ("late", set(late)), ("all", set(sessions))):
        rows = [(t, v) for t, v in ev if t["session"] in ss]
        out[name] = _compare([t for t, v in rows if v], [t for t, _ in rows])
    deltas = [out["early"]["delta"], out["late"]["delta"]]
    if None in deltas or not early or not late:
        status = "INSUFFICIENT"
    elif all(d > 0 for d in deltas):
        status = "HOLDS_BOTH_HALVES"
    elif any(d > 0 for d in deltas):
        status = "FAILS_ONE_HALF"
    else:
        status = "FAILS_BOTH_HALVES"
    flags = []
    if min(out["early"]["pass"]["n"], out["late"]["pass"]["n"]) < LOW_SAMPLE_N:
        flags.append("LOW_SAMPLE")
    if study_split:
        alt, alt_d = _holds(ev, [s for s in sessions if s < study_split], [s for s in sessions if s >= study_split])
        out["study_split"] = {"cut": study_split, "holds": alt, "early_delta": alt_d[0], "late_delta": alt_d[1]}
        if alt is not None and status != "INSUFFICIENT" and alt != (status == "HOLDS_BOTH_HALVES"):
            flags.append("SPLIT_SENSITIVE")
    out["status"], out["flags"] = status, flags
    # expanding window: cumulative pass vs baseline net through each session
    exp, acc_p, acc_b = [], [], []
    by = collections.defaultdict(list)
    for t, v in ev:
        by[t["session"]].append((t, v))
    for s in sessions:
        acc_b += [t for t, _ in by[s]]
        acc_p += [t for t, v in by[s] if v]
        c = _compare(acc_p, acc_b)
        exp.append({"session": s, "pass_n": c["pass"]["n"], "pass_net": c["pass"]["net"], "base_net": c["base"]["net"],
                    "delta": c["delta"]})
    out["expanding"] = exp
    out["expanding_delta_positive"] = [sum(1 for e in exp if e["delta"] is not None and e["delta"] > 0), len(exp)]
    fwd = [(t, v) for t, v in ev if t["session"] > freeze]
    out["forward"] = dict(_compare([t for t, v in fwd if v], [t for t, _ in fwd]),
                          sessions=len({t["session"] for t, _ in fwd}), since=freeze)
    return out


def gate_progress(sessions, freeze=FREEZE, day_close=None):
    fwd = sorted(s for s in set(sessions) if s > freeze)
    weeks = collections.defaultdict(float)
    for s in fwd:
        if day_close and day_close.get(s) is not None:
            y, w, _ = date.fromisoformat(s).isocalendar()
            weeks["%d-W%02d" % (y, w)] += day_close[s]
    weeks = {k: round(v, 4) for k, v in sorted(weeks.items())}
    g = {"freeze": freeze, "forward_sessions": len(fwd), "first": fwd[0] if fwd else None, "last": fwd[-1] if fwd else None,
         "down_week_proxy": weeks, "has_down_week_proxy": any(v < 0 for v in weeks.values()),
         "down_week_basis": "sum of daily median-stock open->close % (universe proxy, not NIFTY)"}
    for name, n in GATES:
        g[name] = {"done": min(len(fwd), n), "of": n, "remaining": max(0, n - len(fwd)), "reached": len(fwd) >= n}
    return g


def default_through(now):
    n = now.astimezone(IST)
    return (n.date() if n.strftime("%H:%M") >= "15:35" else n.date() - timedelta(days=1)).isoformat()


# ------------------------------------------------------------------ read-only loaders

def _ro(path):
    return sqlite3.connect("file:%s?mode=ro" % Path(path), uri=True, timeout=10)


def market_proxy(con, session, cache_dir, min_names=200):
    """{'HH:MM': median % change since the 09:15 open across instruments} for one completed session (cached)."""
    f = Path(cache_dir) / ("mkt_%s.json" % session)
    if f.exists():
        return json.loads(f.read_text())
    first, per = {}, collections.defaultdict(list)
    for k, t, o, c in con.execute("SELECT instrument_key, substr(start_ist,12,5), o, c FROM candles_1m WHERE "
                                  "start_ist>=? AND start_ist<? AND instrument_key NOT LIKE 'NSE_INDEX|%' "
                                  "ORDER BY start_ist",
                                  (session + "T09:15", session + "T15:30")):
        if k not in first:
            first[k] = o if (t == "09:15" and o) else None
        if first[k] and c:
            per[t].append(100 * (c / first[k] - 1))
    m = {t: round(statistics.median(v), 4) for t, v in per.items() if len(v) >= min_names}
    if m:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(m))
    return m


def _at(m, hhmm):
    ks = [t for t in m if t < hhmm]
    return m[max(ks)] if ks else None


def _mins(hhmm):
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def _at_fresh(m, hhmm, max_age=INDEX_MAX_AGE_MIN):
    """Index % at the last completed 1m bar before the entry minute; None if absent or older than max_age minutes."""
    ks = [t for t in m if t < hhmm] if m and hhmm else []
    if not ks:
        return None
    t = max(ks)
    return m[t] if _mins(hhmm) - _mins(t) <= max_age else None


def _series(rows):
    """[(HH:MM, o, c)] of one session -> {HH:MM: % change of close vs the 09:15 open}; {} without a 09:15 bar."""
    rows = sorted(rows)
    if not rows or rows[0][0] != "09:15" or not rows[0][1]:
        return {}
    o0 = rows[0][1]
    return {t: round(100 * (c / o0 - 1), 4) for t, _o, c in rows if c and "09:15" <= t < "15:30"}


def index_signals(con, sessions, data_dir):
    """{name: {session: {HH:MM: pct}}} plus coverage. Backfill DB (exchange REST) wins per session; live capture fills."""
    out = {n: {} for n in INDEX_SIGNALS}
    src = {n: {} for n in INDEX_SIGNALS}
    dbp = Path(data_dir) / INDEX_DB
    stores = []
    if dbp.exists():
        stores.append(("backfill", _ro(dbp), "index_bars_1m"))
    stores.append(("live", None, "candles_1m"))
    try:
        for label, c, table in stores:
            c = c or con
            try:
                for name, key in INDEX_SIGNALS.items():
                    for s in sessions:
                        if out[name].get(s):
                            continue
                        rows = c.execute("SELECT substr(start_ist,12,5), o, c, source FROM %s WHERE instrument_key=? AND "
                                         "start_ist>=? AND start_ist<?" % table, (key, s + "T09:15", s + "T15:30")).fetchall()
                        m = _series([(t, o, cl) for t, o, cl, _ in rows])
                        if m:
                            out[name][s] = m
                            src[name][s] = "%s %s" % (label, rows[0][3])
            except sqlite3.Error:
                continue
    finally:
        for label, c, _ in stores:
            if c is not None:
                c.close()
    coverage = {}
    for name in INDEX_SIGNALS:
        counts = collections.Counter(src[name].values())
        coverage[name] = {"key": INDEX_SIGNALS[name], "sessions": len(out[name]),
                          "missing": [s for s in sessions if s not in out[name]], "source_counts": dict(sorted(counts.items()))}
    return out, coverage


def add_index_signals(trades, idx):
    """Adds <name>_signed (trade-direction-signed index % since open at entry) to each trade; None = unevaluable."""
    for t in trades:
        hhmm, sg = t.get("entry_hhmm"), t.get("side_sign")
        for name in INDEX_SIGNALS:
            v = _at_fresh(idx.get(name, {}).get(t["session"]) or {}, hhmm) if hhmm and sg else None
            t[name + "_signed"] = None if v is None else sg * v
    return trades


def _hour(hhmm):
    return ("09:15-09:59" if hhmm < "10:00" else "10:00-10:59" if hhmm < "11:00" else "11:00-12:59" if hhmm < "13:00"
            else "13:00-14:00" if hhmm <= "14:00" else "after 14:00")


def load_native(con, through, markets):
    out = []
    for uni, (strat, side) in NATIVE_SOURCES.items():
        q = ("SELECT session_date, payload_json FROM positions WHERE state='EXITED' AND strategy=? AND side=?"
             + (" AND session_date<=?" if through else ""))
        for s, pj in con.execute(q, (strat, side, through) if through else (strat, side)):
            p = json.loads(pj)
            g = p.get("booked_pct")
            if g is None or not p.get("entry_time"):
                continue
            es, ea = p.get("entry_snapshot") or {}, p.get("entry_assessment") or {}
            sg = 1 if side == "long" else -1
            hhmm = p["entry_time"][11:16]
            mk = markets.get(s) or {}
            m0 = _at(mk, hhmm)
            ltp, vw = es.get("ltp"), es.get("d_vwap")
            out.append({"universe": uni, "session": s, "gross": g, "cost": COSTS["native"], "net": g - COSTS["native"],
                        "mfe": p.get("mfe_pct"), "mae": p.get("mae_pct"), "hour": _hour(hhmm),
                        "mkt_signed": None if m0 is None else sg * m0,
                        "day_close": mk[max(mk)] if mk else None,
                        "vwap_dist_signed": sg * (ltp / vw - 1) * 100 if ltp and vw else None,
                        "below_ema20": (es["d_close"] < es["d_ema20"]) if es.get("d_close") and es.get("d_ema20") else None,
                        "optional_passed": ea.get("optional_passed"), "score": ea.get("score"),
                        "entry_hhmm": hhmm, "side_sign": sg})
    return out


def load_core(path, through, markets):
    if not Path(path).exists():
        return []
    con = _ro(path)
    out = []
    try:
        for (pj,) in con.execute("SELECT payload FROM core_positions WHERE state='EXITED'"):
            p = json.loads(pj)
            s = p.get("entry_session")
            if not s or (through and s > through) or not p.get("entry_price") or not p.get("exit_price"):
                continue
            sg = 1 if p["side"] == "long" else -1
            g = sg * (p["exit_price"] / p["entry_price"] - 1) * 100
            cost = COSTS.get(p["arm"], 0.16)
            hhmm = str(p.get("entry_time", ""))[11:16]
            m0 = _at(markets.get(s) or {}, hhmm) if hhmm else None
            out.append({"universe": "core_" + p["arm"], "session": s, "gross": round(g, 4), "cost": cost, "net": g - cost,
                        "mfe": p.get("mfe_pct"), "mae": p.get("mae_pct"), "hour": _hour(hhmm) if hhmm else None,
                        "mkt_signed": None if m0 is None else sg * m0, "method": p.get("method"),
                        "exit_reason": p.get("exit_reason"), "entry_hhmm": hhmm or None, "side_sign": sg})
    finally:
        con.close()
    return out


# ------------------------------------------------------------------ registered filters (23 Nov study)

def _band(lo, hi):
    """Signed distance from day VWAP in the trade's favour (short: % below VWAP), lo <= d < hi."""
    return lambda t: None if t.get("vwap_dist_signed") is None else lo <= t["vwap_dist_signed"] < hi


FILTERS = [
    {"id": "SHORT_DAILY_BELOW_EMA20", "universe": "native_short", "label": "Short only when daily close < 20-day EMA",
     "pred": lambda t: t.get("below_ema20")},
    {"id": "SHORT_ALL_3_OPTIONAL", "universe": "native_short", "label": "Short only with all 3/3 optional checks",
     "pred": lambda t: None if t.get("optional_passed") is None else t["optional_passed"] >= 3},
    {"id": "SHORT_VWAP_0_75_1_5", "universe": "native_short", "label": "Short 0.75%-1.5% below day VWAP",
     "pred": _band(0.75, 1.5)},
    {"id": "SHORT_MARKET_DOWN_AT_ENTRY", "universe": "native_short",
     "label": "Short when the median stock is down > 0.5% since open at entry",
     "pred": lambda t: None if t.get("mkt_signed") is None else t["mkt_signed"] > 0.5},
    {"id": "LONG_MARKET_UP_AT_ENTRY", "universe": "native_long",
     "label": "Long when the median stock is up > 0.5% since open at entry",
     "pred": lambda t: None if t.get("mkt_signed") is None else t["mkt_signed"] > 0.5},
    {"id": "LONG_SKIP_10_00_10_59", "universe": "native_long", "label": "Long entries outside 10:00-10:59",
     "pred": lambda t: None if not t.get("hour") else t["hour"] != "10:00-10:59"},
    {"id": "LONG_EXACTLY_2_OPTIONAL", "universe": "native_long", "label": "Long with exactly 2 (not 3) optional checks",
     "pred": lambda t: None if t.get("optional_passed") is None else t["optional_passed"] == 2},
    {"id": "LONG_SCORE_95_PLUS", "universe": "native_long", "label": "Long with score >= 95",
     "note": "ranking score is uncalibrated and not a proven quality signal; tracked to test it, not to use it",
     "pred": lambda t: None if t.get("score") is None else t["score"] >= 95},
    {"id": "LONG_VWAP_ABOVE_1_5", "universe": "native_long", "label": "Long > 1.5% above day VWAP",
     "pred": lambda t: None if t.get("vwap_dist_signed") is None else t["vwap_dist_signed"] > 1.5},
    {"id": "CORE_IL_SKIP_10_00_10_59", "universe": "core_intraday_long", "label": "Core intraday long outside 10:00-10:59",
     "pred": lambda t: None if not t.get("hour") else t["hour"] != "10:00-10:59"},
    {"id": "CORE_IS_MARKET_WITH", "universe": "core_intraday_short",
     "label": "Core short when the median stock is already down > 0.15% at entry",
     "pred": lambda t: None if t.get("mkt_signed") is None else t["mkt_signed"] > 0.15},
]


# ------------------------------------------------------------------ LEARN_V1_1 index market signals (registered 25 Nov)
# Threshold 0 = direction only (index up / down since the open, in the trade's favour). Chosen before any index result
# was seen and deliberately not tuned; LONG_MEDIAN_UP_0_AT_ENTRY is the same-threshold median-stock control.

def _gt(field, thr=0.0):
    return lambda t: None if t.get(field) is None else t[field] > thr


def _agree(t):
    a, b = t.get("mkt_signed"), t.get("nifty_signed")
    return None if a is None or b is None else (a > 0 and b > 0)


INDEX_FILTERS = [
    {"id": "LONG_NIFTY_UP_AT_ENTRY", "universe": "native_long", "label": "Long when NIFTY 50 is up since the open at entry",
     "pred": _gt("nifty_signed")},
    {"id": "LONG_BANKNIFTY_UP_AT_ENTRY", "universe": "native_long", "label": "Long when BANK NIFTY is up since the open at entry",
     "pred": _gt("banknifty_signed")},
    {"id": "LONG_NIFTY500_UP_AT_ENTRY", "universe": "native_long", "label": "Long when NIFTY 500 is up since the open at entry",
     "pred": _gt("nifty500_signed")},
    {"id": "LONG_MEDIAN_UP_0_AT_ENTRY", "universe": "native_long",
     "label": "Long when the median stock is up since the open at entry (same-threshold control)",
     "note": "control for the index filters: the median-stock proxy at threshold 0", "pred": _gt("mkt_signed")},
    {"id": "LONG_NIFTY_MEDIAN_AGREE_UP", "universe": "native_long",
     "label": "Long when NIFTY 50 and the median stock are both up since the open", "pred": _agree},
    {"id": "SHORT_NIFTY_DOWN_AT_ENTRY", "universe": "native_short", "label": "Short when NIFTY 50 is down since the open at entry",
     "pred": _gt("nifty_signed")},
    {"id": "SHORT_BANKNIFTY_DOWN_AT_ENTRY", "universe": "native_short",
     "label": "Short when BANK NIFTY is down since the open at entry", "pred": _gt("banknifty_signed")},
    {"id": "SHORT_NIFTY_MEDIAN_AGREE_DOWN", "universe": "native_short",
     "label": "Short when NIFTY 50 and the median stock are both down since the open", "pred": _agree},
    {"id": "CORE_IL_NIFTY_WITH", "universe": "core_intraday_long", "label": "Core intraday long when NIFTY 50 is up at entry",
     "pred": _gt("nifty_signed")},
    {"id": "CORE_IS_NIFTY_WITH", "universe": "core_intraday_short", "label": "Core intraday short when NIFTY 50 is down at entry",
     "pred": _gt("nifty_signed")},
    {"id": "CORE_DL_NIFTY_WITH", "universe": "core_delivery_long", "label": "Core delivery long when NIFTY 50 is up at entry",
     "pred": _gt("nifty_signed")},
]
for _f_ in INDEX_FILTERS:
    _f_["freeze"] = INDEX_FREEZE


def _ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def spearman(xs, ys):
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = sum((a - mx) ** 2 for a in rx) ** 0.5
    sy = sum((b - my) ** 2 for b in ry) ** 0.5
    return round(sxy / (sx * sy), 4) if sx and sy else None


SIGNAL_FIELDS = {"median": "mkt_signed", "nifty": "nifty_signed", "banknifty": "banknifty_signed", "nifty500": "nifty500_signed"}


def explain(trades, universe):
    """Which market signal separates winners from losers, on the SAME trades (all four signals evaluable). Descriptive."""
    common = [t for t in trades if t["universe"] == universe and all(t.get(f) is not None for f in SIGNAL_FIELDS.values())]
    early, late = split_sessions([t["session"] for t in common])
    out = {"universe": universe, "common_n": len(common), "sessions": len({t["session"] for t in common}),
           "excluded_unevaluable": sum(1 for t in trades if t["universe"] == universe) - len(common), "signals": {}}
    for name, f in SIGNAL_FIELDS.items():
        up = [t for t in common if t[f] > 0]
        dn = [t for t in common if t[f] < 0]
        su, sd = stats(up), stats(dn)
        halves = {}
        for h, ss in (("early", set(early)), ("late", set(late))):
            a, b = stats([t for t in up if t["session"] in ss]), stats([t for t in dn if t["session"] in ss])
            halves[h] = None if a["win_pct"] is None or b["win_pct"] is None else round(a["win_pct"] - b["win_pct"], 1)
        out["signals"][name] = {
            "up": su, "down": sd, "flat_n": len(common) - len(up) - len(dn),
            "win_spread": None if su["win_pct"] is None or sd["win_pct"] is None else round(su["win_pct"] - sd["win_pct"], 1),
            "net_spread": None if su["net"] is None or sd["net"] is None else round(su["net"] - sd["net"], 4),
            "win_spread_halves": halves,
            "spearman_signal_net": spearman([t[f] for t in common], [t["net"] for t in common])}
    out["disagree"] = {"nifty_with_median_against": stats([t for t in common if t["nifty_signed"] > 0 and t["mkt_signed"] < 0]),
                       "nifty_against_median_with": stats([t for t in common if t["nifty_signed"] < 0 and t["mkt_signed"] > 0])}
    return out


def _halves(trades):
    early, late = split_sessions([t["session"] for t in trades])
    return {"early": stats([t for t in trades if t["session"] in set(early)]),
            "late": stats([t for t in trades if t["session"] in set(late)]),
            "all": stats(trades), "sessions": len(set(early) | set(late)),
            "split": [early[-1] if early else None, late[0] if late else None]}


def _regime(t):
    d = t.get("day_close")
    return None if d is None else "down day" if d < -0.3 else "up day" if d > 0.3 else "flat day"


# ------------------------------------------------------------------ report

def _f(x, pct=True):
    return "—" if x is None else ("%+.2f%%" % x if pct else str(x))


def _s(st):
    return "n=%d · net %s · win %s" % (st["n"], _f(st["net"]), "—" if st["win_pct"] is None else "%.0f%%" % st["win_pct"])


def markdown(doc):
    L = ["# Pattern learning %s — through %s" % (POLICY, doc["through"]), "",
         "Read-only post-close re-evaluation of the 23 Nov 2026 filters. Paper trades only; costs are modelled "
         "(0.16%% intraday, 0.59%% delivery; account plan unverified). **No edge claim; nothing is promoted.** "
         "Generated %s." % doc["generated_at"], ""]
    g = doc["gates"]
    L += ["## Gate progress (out-of-sample sessions after %s)" % g["freeze"], "",
          "- 10-session review: **%d / 10** (%d to go)" % (g["review_10"]["done"], g["review_10"]["remaining"]),
          "- 18-session walk-forward: **%d / 18** (%d to go); needs a down week: %s (%s)" % (
              g["walk_forward_18"]["done"], g["walk_forward_18"]["remaining"],
              "yes" if g["has_down_week_proxy"] else "not yet", g["down_week_basis"]),
          "- A filter that holds still needs both gates, owner approval and Astra review before it becomes a variant.", ""]
    for title, keep in (("Filters that HOLD in both halves", True), ("Filters that do NOT hold", False)):
        L += ["## " + title, "", "| Filter | Universe | Early Δ net | Late Δ net | All: pass vs base | Forward (OOS) Δ | Expanding Δ>0 | Status |",
              "|---|---|---|---|---|---|---|---|"]
        rows = [f for f in doc["filters"] if (f["status"] == "HOLDS_BOTH_HALVES") == keep]
        for f in rows:
            fw = f["forward"]
            L.append("| %s%s | %s | %s (n=%d) | %s (n=%d) | %s vs %s | %s (n=%d, %d sess) | %d/%d | %s%s |" % (
                f["label"], (" — *%s*" % f["note"]) if f.get("note") else "", f["universe"],
                _f(f["early"]["delta"]), f["early"]["pass"]["n"], _f(f["late"]["delta"]), f["late"]["pass"]["n"],
                _f(f["all"]["pass"]["net"]), _f(f["all"]["base"]["net"]), _f(fw["delta"]), fw["pass"]["n"], fw["sessions"],
                f["expanding_delta_positive"][0], f["expanding_delta_positive"][1], f["status"],
                (" · " + ", ".join(f["flags"])) if f["flags"] else ""))
        if not rows:
            L.append("| none | | | | | | | |")
        L.append("")
    L += ["Δ net = pass-subset net mean minus the universe baseline net mean in that half (percentage points). "
          "HOLDS_BOTH_HALVES needs Δ > 0 in both halves; LOW_SAMPLE = fewer than %d passing trades in a half; "
          "SPLIT_SENSITIVE = the verdict flips under the 23 Nov study's fixed cut (%s), so treat it as unconfirmed." % (
              LOW_SAMPLE_N, STUDY_SPLIT), ""]
    L += ["## Universes", "", "| Universe | Sessions | Trades | Early | Late | All (gross / MFE / MAE) |", "|---|---|---|---|---|---|"]
    for k, u in doc["universes"].items():
        a = u["all"]
        L.append("| %s | %d | %d | %s | %s | %s · gross %s · MFE %s · MAE %s |" % (
            k, u["sessions"], u["trades"], _s(u["early"]), _s(u["late"]), _s(a), _f(a["gross"]), _f(a["mfe"]), _f(a["mae"])))
    L += ["", "## Core arms", ""]
    for k, u in doc["core_arms"].items():
        a = u["all"]
        L.append("- **%s**: %s · gross %s · MFE %s · MAE %s · early %s · late %s%s" % (
            k, _s(a), _f(a["gross"]), _f(a["mfe"]), _f(a["mae"]), _s(u["early"]), _s(u["late"]),
            " · LOW_SAMPLE" if a["n"] < LOW_SAMPLE_N else ""))
    L += ["", "Ranking methods (score / first / random), descriptive only — the score is not a proven quality signal:", ""]
    for m, st in doc["core_methods"].items():
        L.append("- %s: %s" % (m, _s(st)))
    L += ["", "## Long context by market regime (hindsight; NOT usable as a live filter)", "",
          "| Regime | Early | Late | All |", "|---|---|---|---|"]
    for r, u in doc["long_context"]["regime"].items():
        L.append("| %s | %s | %s | %s |" % (r, _s(u["early"]), _s(u["late"]), _s(u["all"])))
    L += ["", "Regime = median-stock open→close move of the session (down < −0.3%, up > +0.3%). Longs are "
          "reported by regime because the 23 Nov study found long results driven by the market, not by a filter.", "",
          ] + index_markdown(doc) + [
          "## Provenance", "", "- Sources (read-only, mode=ro): `%s`, `%s`" % tuple(doc["sources"]),
          "- Core V1.1 identity: `%s` · exit-sprint config: `%s` (unchanged; reported for audit)" % (
              doc["identity"]["core_v1_1"], doc["identity"]["exit_sprint_config"]), ""]
    return "\n".join(L)


def index_markdown(doc):
    sig = doc.get("index_signal") or {}
    g = doc["index_gates"]
    L = ["## LEARN_V1_1 index market signals (NIFTY 50 / BANK NIFTY / NIFTY 500)", "",
         "Index %% change since the 09:15 open, from the last completed 1m bar before entry (<= %d min old). Registered "
         "%s; out-of-sample sessions after that date: **%d** (10-session review %d/10, 18-session walk-forward %d/18). "
         "Threshold 0 = direction only, not tuned. A trade without index data for its session is UNEVALUABLE "
         "(excluded), never guessed." % (INDEX_MAX_AGE_MIN, g["freeze"], g["forward_sessions"], g["review_10"]["done"],
                                          g["walk_forward_18"]["done"]), ""]
    L += ["Coverage: " + "; ".join("%s %d sessions (%s)%s" % (n, c["sessions"], ", ".join(
        "%s %d" % kv for kv in c["source_counts"].items()) or "no data", (" · missing " + ", ".join(c["missing"])) if c["missing"] else "")
        for n, c in (sig.get("coverage") or {}).items()), ""]
    L += ["| Filter | Universe | Early Δ net | Late Δ net | All: pass vs base | Unevaluable | Forward (OOS) Δ | Status |",
          "|---|---|---|---|---|---|---|---|"]
    for f in doc["index_filters"]:
        fw = f["forward"]
        L.append("| %s (`%s`) | %s | %s (n=%d) | %s (n=%d) | %s vs %s (win %s vs %s) | %d | %s (n=%d, %d sess) | %s%s |" % (
            f["label"], f["id"], f["universe"], _f(f["early"]["delta"]), f["early"]["pass"]["n"], _f(f["late"]["delta"]),
            f["late"]["pass"]["n"], _f(f["all"]["pass"]["net"]), _f(f["all"]["base"]["net"]),
            "—" if f["all"]["pass"]["win_pct"] is None else "%.0f%%" % f["all"]["pass"]["win_pct"],
            "—" if f["all"]["base"]["win_pct"] is None else "%.0f%%" % f["all"]["base"]["win_pct"],
            f["unevaluable"], _f(fw["delta"]), fw["pass"]["n"], fw["sessions"], f["status"],
            (" · " + ", ".join(f["flags"])) if f["flags"] else ""))
    L += ["", "### Which signal separates winning from losing trades (same trades for every signal)", ""]
    for uni, ex in (sig.get("explain") or {}).items():
        L += ["**%s** — %d trades in %d sessions with all four signals (%d excluded as unevaluable)" % (
            uni, ex["common_n"], ex["sessions"], ex["excluded_unevaluable"]), "",
              "| Signal | Up: n / win / net | Down: n / win / net | Win spread (up−down) | Early / late spread | Spearman(signal, net) |",
              "|---|---|---|---|---|---|"]
        for name, v in ex["signals"].items():
            h = v["win_spread_halves"]
            L.append("| %s | %s | %s | %s | %s / %s | %s |" % (
                name, _s(v["up"]), _s(v["down"]), "—" if v["win_spread"] is None else "%+.1f pp" % v["win_spread"],
                "—" if h["early"] is None else "%+.1f" % h["early"], "—" if h["late"] is None else "%+.1f" % h["late"],
                "—" if v["spearman_signal_net"] is None else "%+.3f" % v["spearman_signal_net"]))
        d = ex["disagree"]
        L += ["", "When they disagree (in the trade's direction): NIFTY with / median against %s; NIFTY against / median with %s." % (
            _s(d["nifty_with_median_against"]), _s(d["nifty_against_median_with"])), ""]
    L += ["Descriptive only; no edge claim. An index filter still needs both gates after %s, owner approval and Astra "
          "review before it could become a named variant." % g["freeze"], ""]
    return L


def _identity():
    out = {}
    try:
        from qtn.core_runtime import CORE_MODULES, files_hash
        out["core_v1_1"] = files_hash(CORE_MODULES)
    except Exception as exc:  # pragma: no cover - reported, never fatal
        out["core_v1_1"] = "unavailable (%s)" % type(exc).__name__
    try:
        sys.path.insert(0, str(ROOT / "tools"))
        import exit_sprint
        out["exit_sprint_config"] = exit_sprint.load_config()[1]
    except Exception as exc:  # pragma: no cover
        out["exit_sprint_config"] = "unavailable (%s)" % type(exc).__name__
    return out


def run(data_dir=None, through=None, now=None, min_market_names=200, out_root=None):
    """through: 'YYYY-MM-DD', 'all' or None (latest closed session). Returns the output directory."""
    if data_dir is None:
        from qtn.config import Config
        data_dir = Config().data_dir
    data_dir = Path(data_dir)
    now = now or datetime.now(IST)
    label = "all" if through == "all" else (through or default_through(now))
    upto = None if label == "all" else label
    out = Path(out_root or data_dir / "reports" / "learn") / label
    cache = Path(out_root or data_dir / "reports" / "learn") / "cache"
    ledger = data_dir / "quanttrade_next.sqlite3"
    con = _ro(ledger)
    try:
        q = "SELECT DISTINCT session_date FROM positions WHERE state='EXITED'" + (" AND session_date<=?" if upto else "")
        sessions = sorted(r[0] for r in con.execute(q, (upto,) if upto else ()))
        markets = {s: market_proxy(con, s, cache, min_market_names) for s in sessions}
        trades = load_native(con, upto, markets)
    finally:
        con.close()
    trades += load_core(data_dir / "core" / "core_paper.sqlite3", upto, markets)
    filters = [evaluate_filter(f, trades) for f in FILTERS]
    # LEARN_V1_1: index signals (separate sections; the LEARN_V1 sections above/below are unchanged)
    idx_sessions = sorted({t["session"] for t in trades})
    con = _ro(ledger)
    try:
        idx, idx_cov = index_signals(con, idx_sessions, data_dir)
    finally:
        con.close()
    add_index_signals(trades, idx)
    index_filters = [evaluate_filter(f, trades, freeze=f["freeze"]) for f in INDEX_FILTERS]
    nifty_close = {s: (m[max(m)] if m else None) for s, m in idx["nifty"].items()}
    unis = collections.defaultdict(list)
    for t in trades:
        unis[t["universe"]].append(t)
    universes = {k: dict(_halves(v), trades=len(v)) for k, v in sorted(unis.items())}
    core_arms = {"CORE_" + k[5:].upper(): _halves(v) for k, v in sorted(unis.items()) if k.startswith("core_")}
    methods = collections.defaultdict(list)
    for t in trades:
        if t["universe"].startswith("core_") and t.get("method"):
            methods[t["method"]].append(t)
    longs = [t for t in trades if t["universe"] == "native_long"]
    regime = collections.defaultdict(list)
    for t in longs:
        if _regime(t):
            regime[_regime(t)].append(t)
    day_close = {s: (m[max(m)] if m else None) for s, m in markets.items()}
    doc = {"policy": POLICY, "through": label, "generated_at": now.isoformat(timespec="seconds"),
           "freeze": FREEZE, "costs_pct": COSTS, "low_sample_n": LOW_SAMPLE_N,
           "sources": [str(ledger), str(data_dir / "core" / "core_paper.sqlite3")],
           "identity": _identity(), "gates": gate_progress(sessions, FREEZE, day_close),
           "universes": universes, "filters": filters, "core_arms": core_arms,
           "core_methods": {m: stats(v) for m, v in sorted(methods.items())},
           "core_methods_note": "ranking score is uncalibrated; not a proven quality signal",
           "long_context": {"regime": {r: _halves(regime[r]) for r in ("down day", "flat day", "up day") if regime.get(r)},
                            "note": "hindsight regime; context only, never a live filter"},
           "market_proxy": {"basis": "median % change since 09:15 open across universe 1m bars", "min_names": min_market_names},
           "index_filters": index_filters,
           "index_gates": dict(gate_progress(idx_sessions, INDEX_FREEZE, nifty_close),
                               down_week_basis="sum of daily NIFTY 50 open->close % (sessions with index data)"),
           "index_signal": {"policy": POLICY, "freeze": INDEX_FREEZE, "max_age_min": INDEX_MAX_AGE_MIN,
                            "keys": INDEX_SIGNALS, "coverage": idx_cov,
                            "sources": [str(data_dir / INDEX_DB), str(ledger) + " (candles_1m NSE_INDEX rows)"],
                            "explain": {u: explain(trades, u) for u in ("native_long", "core_intraday_long", "native_short")},
                            "note": "descriptive; no edge claim; threshold 0 = direction only, not tuned"}}
    out.mkdir(parents=True, exist_ok=True)
    for name, body in (("summary.json", json.dumps(doc, indent=1, default=str)), ("summary.md", markdown(doc))):
        tmp = out / (name + ".tmp")
        tmp.write_text(body)
        tmp.replace(out / name)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="learn", description=__doc__.split("\n")[0])
    ap.add_argument("through", nargs="?", default=None, help="YYYY-MM-DD, 'all', or omit for the latest closed session")
    ap.add_argument("--data-dir", default=None)
    a = ap.parse_args(argv)
    if a.through not in (None, "all"):
        date.fromisoformat(a.through)
    out = run(data_dir=a.data_dir, through=a.through)
    doc = json.loads((out / "summary.json").read_text())
    holds = [f["id"] + (" (%s)" % ", ".join(f["flags"]) if f["flags"] else "") for f in doc["filters"]
             if f["status"] == "HOLDS_BOTH_HALVES"]
    g = doc["gates"]
    print("%s through %s: %d filters hold in both halves%s" % (POLICY, doc["through"], len(holds), (": " + ", ".join(holds)) if holds else ""))
    print("  out-of-sample sessions since %s: %d/10 review, %d/18 walk-forward" % (g["freeze"], g["review_10"]["done"], g["walk_forward_18"]["done"]))
    ih = [f["id"] + (" (%s)" % ", ".join(f["flags"]) if f["flags"] else "") for f in doc["index_filters"]
          if f["status"] == "HOLDS_BOTH_HALVES"]
    print("  index filters (since %s): %d hold in both halves%s" % (doc["index_gates"]["freeze"], len(ih),
                                                                     (": " + ", ".join(ih)) if ih else ""))
    print("  report: %s/summary.md (and summary.json)" % out)


if __name__ == "__main__":
    main()
