"""NATIVE_EXIT_LAB_V1 + CORE_CARRY_DAILY_V1: shadow exit sprint by deterministic REPLAY (research only, PAPER).

Spec: docs/research/2026-11-22/SHADOW_EXIT_SPRINT_V1_CLAUDE_REVIEW.md; decisions: docs/research/2026-11-22/EXIT_SPRINT_V1_RFC.md.
Frozen parameters: rules/lab/exit_sprint_v1.json (config hash = sha256 of its canonical JSON, first 16 hex).

Every arm replays the parent's RECORDED entries (identical symbol/side/time/price/initial stop), so differences come
from the exit alone and are paired per trade. "Shadow" = this replay run after each close on the live ledger, read-only:
no engine change, no new process, restart-safe and idempotent (same ledger + same config = same output).

Arms (one change each): C0 parent exit | E1 no trail | E2 delayed trail from 1R | E3 two-strike degradation exit instead
of RISK-OFF | E4 = E2+E3 | W1 C0 exits on 11:00-13:59 entries only (IN_SAMPLE_RESEARCH).
Two-strike groups are re-computed per completed 5m boundary with the ENGINE's own snapshot builder and the parent's
confirmation conditions; exchange ATP is not stored, so d_vwap uses the 1m session VWAP (labelled APPROXIMATION).
`--validate` checks that evaluator against TR60's live one-bar TECHNICAL INVALIDATION exits.

Usage:
  python3 -B tools/exit_sprint.py --all                      # every stored session (the 22-session study)
  python3 -B tools/exit_sprint.py --session 2026-11-24       # one session (EOD shadow run); repeatable
  options: --strategy native_v1_0_1_sym  --arms C0,E1,E3  --validate  --no-carry  --out-dir DIR
Outputs (atomic writes): <out-dir>/<tag>/summary.json, summary.md, trades.csv  (default out-dir data/reports/exit_sprint)
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import hashlib
import io
import json
import os
import statistics
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import rules as R  # noqa: E402
from qtn.bars import InstrumentBars, daily_bars_from_candles  # noqa: E402
from qtn.features import build_snapshot  # noqa: E402
from qtn.timeutil import IST  # noqa: E402
from tools import exit_variant_replay as X  # noqa: E402

CONFIG = ROOT / "rules" / "lab" / "exit_sprint_v1.json"
CODE = (Path(__file__), ROOT / "tools" / "exit_variant_replay.py")


# ---------------------------------------------------------------- config

def config_hash(cfg):
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def code_hash():
    h = hashlib.sha256()
    for f in CODE:
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def load_config(path=CONFIG):
    cfg = json.loads(Path(path).read_text())
    return cfg, config_hash(cfg)


def arm_variant(cfg, arm):
    v = dict(cfg["arms"][arm]["variant"])
    if v.get("delayed_trail"):
        v["delayed_trail"] = dict(cfg["delayed_trail"])
    return v


def in_window(t, window):
    hm = t.astimezone(IST).strftime("%H:%M")
    return window[0] <= hm <= window[1]


# ---------------------------------------------------------------- two-strike degradation exit (pure)

def classify(groups, structure="STRUCTURE", ongoing=("MOMENTUM", "RANGE_LOCATION", "TREND"), min_pass=2):
    """FAIL / UNKNOWN / PASS for one boundary, with the engine's health_check semantics. None = no evaluation."""
    if not groups:
        return "UNKNOWN"
    vals = [groups.get(n, "NOT AVAILABLE") for n in ongoing]
    n_pass, n_unk = vals.count("PASS"), vals.count("NOT AVAILABLE")
    if groups.get(structure) == "FAIL" or n_pass + n_unk < min_pass:
        return "FAIL"
    if groups.get(structure) != "PASS" or n_pass < min_pass:
        return "UNKNOWN"
    return "PASS"


def failing_fp(groups, traces):
    """Evidence fingerprint of the FAILING groups only: an unchanged 15m input cannot make a second strike."""
    bad = sorted(n for n, v in (groups or {}).items() if v == "FAIL")
    return hashlib.sha256(json.dumps({n: (traces or {}).get(n) for n in bad}, sort_keys=True, default=str)
                          .encode()).hexdigest()[:16]


def two_strike(evals, strikes=2, **kw):
    """evals: [(boundary, groups|None, failing_fingerprint)] in time order, all strictly after entry.
    Returns (exit boundary or None, log). UNKNOWN freezes the counter; a PASS resets it; a FAIL whose fingerprint equals
    the last counted strike's is aliased (not a new observation)."""
    k, last_fp, log = 0, None, []
    for B, groups, fp in evals:
        status = classify(groups, **kw)
        aliased = False
        if status == "PASS":
            k, last_fp = 0, None
        elif status == "FAIL":
            if last_fp is not None and fp == last_fp:
                aliased = True
            else:
                k, last_fp = k + 1, fp
        log.append({"t": B.astimezone(IST).strftime("%H:%M"), "status": status, "k": k, "aliased": aliased})
        if k >= strikes:
            return B, log
    return None, log


# ---------------------------------------------------------------- engine-faithful group evaluation (read-only)

class Groups:
    """Confirmation groups of a ruleset at a completed 5m boundary, from stored 1m candles + completed daily history,
    via qtn.features.build_snapshot and qtn.rules.evaluate (the engine's own code)."""

    def __init__(self, store, daily):
        self.store, self.daily, self._ib, self._cache = store, daily, {}, {}

    def ib(self, key):
        if key not in self._ib:
            ib = InstrumentBars(key)
            covered = self.store.covered_days(key)
            by_day = collections.defaultdict(list)
            for b in self.store.bars(key):
                by_day[b.start.date()].append([b.start.isoformat(), b.open, b.high, b.low, b.close, b.volume, 0])
            for d, rows in sorted(by_day.items()):
                if d in covered:
                    ib.ingest_candles(rows)
                else:
                    for r in rows:
                        ib.ingest_candle(r, "ticks")
            self._ib[key] = ib
        return self._ib[key]

    def at(self, key, B, side, rs, rs_hash):
        ck = (key, B, side, rs_hash)
        if ck in self._cache:
            return self._cache[ck]
        out = None
        ib = self.ib(key)
        today = [b for b in ib.minute_bars(B) if b.start.date() == B.date()]
        hist = [r for r in self.daily.get(key, []) if str(r["date"])[:10] < B.date().isoformat()]
        if today and hist:
            vv = sum(b.volume for b in today)
            atp = sum((b.high + b.low + b.close) / 3 * b.volume for b in today) / vv if vv else None
            snap = build_snapshot(ib, B, hist, quote={"ltp": today[-1].close, "atp": atp, "cp": hist[-1]["close"]})
            early = B.astimezone(IST).strftime("%H:%M") < rs["entry"]["early_until_ist"]
            spec = rs["confirmation"][side]
            groups, traces = {}, {}
            for g in spec["required"] + spec["optional"]:
                if g["name"] == "PARTICIPATION":
                    continue                                  # entry-only event, never re-checked
                cond = g.get("condition_early") if (early and "condition_early" in g) else g["condition"]
                tr = []
                groups[g["name"]] = {"TRUE": "PASS", "FALSE": "FAIL", "UNKNOWN": "NOT AVAILABLE"}[R.evaluate(cond, snap, tr)]
                traces[g["name"]] = tr
            out = (groups, failing_fp(groups, traces))
        self._cache[ck] = out
        if len(self._cache) > 200000:                         # bounded memory
            self._cache.clear()
        return out


def boundaries(entry_time, until_hhmm="15:20"):
    """Completed 5m boundaries strictly after entry on the entry day, before the time exit."""
    t = entry_time.astimezone(IST)
    B = t.replace(second=0, microsecond=0) + timedelta(minutes=5 - (t.minute % 5))
    while B.strftime("%H:%M") < until_hhmm:
        if B > t:
            yield B
        B += timedelta(minutes=5)


def two_strike_exit(pos, G, rs, rs_hash, cfg):
    """Lazily evaluates boundaries (stops at the exit): the same pure two_strike() rule on engine-built groups."""
    ts = cfg["two_strike"]

    def evals():
        for B in boundaries(pos["entry_time"], cfg["time_exit_ist"]):
            r = G.at(pos["instrument_key"], B, pos["side"], rs, rs_hash)
            yield B, (r[0] if r else None), (r[1] if r else None)
    return two_strike(evals(), strikes=ts["strikes"], structure=ts["structure_group"],
                      ongoing=tuple(ts["ongoing_groups"]), min_pass=ts["min_ongoing_pass"])


# ---------------------------------------------------------------- CORE_CARRY_DAILY_V1 (pure parts)

def carry_decision(ltp, daily, stop, side="long"):
    """14:55 carry gate, PROVISIONAL: today's LTP against the PREVIOUS completed daily bar's SMA10 and ST(10,3)."""
    d = daily or {}
    ok = (side == "long" and ltp is not None and d.get("status") == "BULL" and d.get("sma10") and d.get("st")
          and ltp > d["sma10"] and ltp > d["st"] and stop is not None and ltp > stop)
    return {"carry": bool(ok), "evidence": "PROVISIONAL", "daily_session": d.get("session"), "ltp": ltp,
            "sma10": d.get("sma10"), "st": d.get("st"), "stop": stop}


def next_session_fill(bars_next, stop, side="long"):
    """A carried stop that the next session OPENS through fills at that first trade (the open), never at the stop."""
    if not bars_next:
        return None
    b = bars_next[0]
    s = 1 if side == "long" else -1
    if s * (b.open - stop) < 0:
        return b.open, "GAP_THROUGH_STOP", b.start
    return None


def daily_bull(rows_upto):
    """BULL on completed daily rows (oldest first): close > SMA10 and close > Supertrend(10,3) (pine, as Core)."""
    from qtn.core_paper import pine_sma, pine_supertrend   # read-only helpers; Core files are not modified
    if len(rows_upto) < 30:
        return None
    c = [r["close"] for r in rows_upto]
    sma = pine_sma(c, 10)[-1]
    st = pine_supertrend([r["high"] for r in rows_upto], [r["low"] for r in rows_upto], c, 3.0, 10)[0][-1]
    if not sma or not st:
        return None
    return c[-1] > sma and c[-1] > st


def replay_carry(core_db, mast_db, store, daily, cfg):
    """Core delivery_long diamonds under CORE_CARRY_DAILY_V1 vs their recorded V1.1 (or +LIQ) outcome."""
    rows = []
    for (js,) in core_db.execute("SELECT payload FROM core_positions"):
        p = json.loads(js)
        if p.get("arm") != "delivery_long":
            continue
        key, entry = p["instrument_key"], p["entry_price"]
        t0 = datetime.fromisoformat(p["entry_time"]).astimezone(IST)
        bars = [b for b in store.bars(key) if b.start >= t0.replace(second=0, microsecond=0) + timedelta(minutes=1)]
        last = bars[-1] if bars else None
        rec_closed = p.get("state") == "EXITED" and p.get("exit_price")
        rec_ret = 100 * ((p["exit_price"] if rec_closed else (last.close if last else entry)) / entry - 1)
        base = {"symbol": p["symbol"], "version": p.get("version"), "method": p.get("method"), "session": p["entry_session"],
                "entry_price": entry, "recorded_reason": p.get("exit_reason") or p.get("state"),
                "recorded_ret": round(rec_ret, 4), "recorded_closed": bool(rec_closed)}
        out = carry_one(p, t0, bars, daily.get(key, []), mast_db, cfg)
        rows.append({**base, **out, "delta": round(out["ret"] - rec_ret, 4)})
    return rows


def carry_one(p, t0, bars, drows, mast_db, cfg):
    entry, stop, day0 = p["entry_price"], p.get("initial_stop") or p.get("stop"), t0.date()
    g = lambda px: 100 * (px / entry - 1)
    dec_t = cfg["carry"]["decision_ist"]
    rec_t = datetime.fromisoformat(p["exit_time"]).astimezone(IST) if p.get("exit_time") else None
    if rec_t and rec_t.date() == day0 and rec_t.strftime("%H:%M") < dec_t and p.get("exit_reason") != "CARRY_NOT_APPROVED":
        return {"ret": g(p["exit_price"]), "closed": True, "reason": "PRE_CARRY_AS_RECORDED:" + p["exit_reason"],
                "carry": None, "nights": 0}
    if not bars:
        return {"ret": 0.0, "closed": False, "reason": "NO_BARS", "carry": None, "nights": 0}
    before = [b for b in bars if b.start.date() == day0 and b.end.strftime("%H:%M") <= dec_t]
    after_dec = [b for b in bars if b.start.date() == day0 and b.start.strftime("%H:%M") >= dec_t]
    dec = carry_decision(before[-1].close if before else None, (p.get("qualification") or {}).get("daily"), stop)
    if not dec["carry"]:
        if not after_dec:
            return {"ret": g(bars[-1].close), "closed": False, "reason": "UNRESOLVED", "carry": dec, "nights": 0}
        return {"ret": g(after_dec[0].open), "closed": True, "reason": "CARRY_DECLINED", "carry": dec, "nights": 0,
                "exit_time": after_dec[0].start.isoformat()}
    days = sorted({b.start.date() for b in bars})
    nights, pending = 0, None
    for i, d in enumerate(days):
        dbars = [b for b in bars if b.start.date() == d and (d != day0 or b.start.strftime("%H:%M") >= dec_t)]
        if not dbars:
            continue
        if d != day0:
            nights += 1
            gap = next_session_fill(dbars, stop)
            if gap:
                return {"ret": g(gap[0]), "closed": True, "reason": gap[1], "carry": dec, "nights": nights,
                        "exit_time": gap[2].isoformat()}
            if pending:
                return {"ret": g(dbars[0].open), "closed": True, "reason": pending, "carry": dec, "nights": nights,
                        "exit_time": dbars[0].start.isoformat()}
        for b in dbars:
            if b.low <= stop:
                fill = min(stop, b.open) * (1 - 0.0005)
                return {"ret": g(fill), "closed": True, "reason": "PROTECTIVE_STOP", "carry": dec, "nights": nights,
                        "exit_time": b.start.isoformat()}
        pending = None
        upto = [r for r in drows if str(r["date"])[:10] <= d.isoformat()]
        if upto and str(upto[-1]["date"])[:10] == d.isoformat() and daily_bull(upto) is False:
            pending = "DAILY_NOT_BULL"
        if mast_db is not None and pending is None and d.weekday() == 4:
            row = mast_db.execute("SELECT state FROM observations WHERE symbol=? AND provisional=0 AND week_start<=? "
                                  "ORDER BY week_start DESC LIMIT 1", (p["symbol"], d.isoformat())).fetchone()
            if row and row[0] == "BEAR":
                pending = "MAST_WEEKLY_BEAR"
    return {"ret": g(bars[-1].close), "closed": False, "reason": "UNRESOLVED (marked)", "carry": dec, "nights": nights}


# ---------------------------------------------------------------- intraday replay

def load_daily(cache_dir):
    """Newest daily cache (completed Upstox daily candles) -> {instrument_key: oldest-first dict rows}."""
    files = sorted(Path(cache_dir).glob("daily_*.json.gz"))
    if not files:
        return {}
    raw = json.loads(gzip.decompress(files[-1].read_bytes()))
    out = {}
    for k, rows in raw.items():
        out[k] = daily_bars_from_candles(rows)     # oldest first; "date" is a datetime.date (engine contract)
    return out


def replay_intraday(db, store, G, cfg, strategy, sessions=None, arms=None):
    rulesets = X.load_rulesets(db)
    arms = arms or list(cfg["arms"])
    rows, rs_cache = [], {}
    for p in X.load_positions(db, sessions):
        if p.get("strategy") != strategy:
            continue
        meta = rulesets.get(p.get("ruleset_hash"), {})
        if p.get("ruleset_hash") not in rs_cache:
            rs_cache[p.get("ruleset_hash")] = json.loads(db.execute(
                "SELECT ruleset_json FROM rulesets WHERE config_hash=?", (p.get("ruleset_hash"),)).fetchone()[0])
        rs = rs_cache[p.get("ruleset_hash")]
        key = p["instrument_key"]
        bars = store.bars(key)
        lv = X.Levels(bars, store.covered_days(key))
        fams = (meta.get("exit_families") or {}).get(p["side"], [])
        evs = X.load_exit_events(db, meta.get("sid", ""), p["session_date"], p["symbol"], fams)
        xs = None
        if any(cfg["arms"][a]["variant"].get("two_strike") for a in arms):
            xb, xlog = two_strike_exit(p, G, rs, p["ruleset_hash"], cfg)
            xs = [(xb, "TWO-STRIKE DEGRADATION")] if xb else []
        for a in arms:
            spec = cfg["arms"][a]
            if spec.get("entry_window_ist") and not in_window(p["entry_time"], spec["entry_window_ist"]):
                continue
            v = arm_variant(cfg, a)
            r = X.walk(p, bars, v, meta.get("risk"), meta.get("anchors"), lv, evs,
                       extra_exits=xs if v.get("two_strike") else None)
            if r is None:
                continue
            rec = X.reconcile(p, r) if a == "C0" else None
            rows.append({"arm": a, "symbol": p["symbol"], "session": p["session_date"], "side": p["side"],
                         "entry_time": p["entry_time"].strftime("%H:%M"), "ret": r["ret"], "peak": r["peak"],
                         "mae": r["mae"], "closed": r["closed"], "reason": r["reason"], "exit_time": r["exit_time"],
                         "recorded_reason": p.get("exit_reason"), "recorded_ret": p.get("booked_pct"),
                         "match": rec["match"] if rec else None, "match_grade": (rec or {}).get("match_grade")})
    return rows


def validate_one_strike(db, store, G, cfg, strategy="tr60_exit_v2_1", sessions=None, limit=None):
    """Evaluator check: TR60 exits LIVE on the first INVALID boundary. Recompute that boundary offline (1 strike) and
    compare with the recorded TECHNICAL INVALIDATION signal time."""
    out = collections.Counter()
    ts = cfg["two_strike"]
    kw = dict(structure=ts["structure_group"], ongoing=tuple(ts["ongoing_groups"]), min_pass=ts["min_ongoing_pass"])
    n = 0
    for p in X.load_positions(db, sessions):
        if p.get("strategy") != strategy or not p.get("return_frozen"):
            continue
        rs = json.loads(db.execute("SELECT ruleset_json FROM rulesets WHERE config_hash=?",
                                   (p.get("ruleset_hash"),)).fetchone()[0])
        rec_ti = str(p.get("exit_reason", "")).startswith("TECHNICAL INVALIDATION")
        rec_t = datetime.fromisoformat(p.get("exit_signal_time") or p["exit_time"]).astimezone(IST)
        first = None
        for B in boundaries(p["entry_time"], cfg["time_exit_ist"]):
            if B > rec_t:
                break
            r = G.at(p["instrument_key"], B, p["side"], rs, p["ruleset_hash"])
            if classify(r[0] if r else None, **kw) == "FAIL":
                first = B
                break
        if rec_ti:
            if first is None:
                out["TI recorded, replay found no FAIL before it"] += 1
            elif first == rec_t:
                out["TI recorded, same boundary"] += 1
            else:
                out["TI recorded, replay FAIL %s" % ("earlier" if first < rec_t else "later")] += 1
        else:
            out["other exit, replay FAIL before it (false alarm)" if first and first < rec_t
                else "other exit, no FAIL before it"] += 1
        n += 1
        if limit and n >= limit:
            break
    ti = sum(v for k, v in out.items() if k.startswith("TI"))
    oth = sum(v for k, v in out.items() if k.startswith("other"))
    return {"strategy": strategy, "positions": n, "counts": dict(out),
            "ti_same_boundary_pct": round(100 * out["TI recorded, same boundary"] / ti, 1) if ti else None,
            "false_alarm_pct": round(100 * out["other exit, replay FAIL before it (false alarm)"] / oth, 1) if oth else None,
            "note": "replay d_vwap = 1m session VWAP (exchange ATP not stored); live used the exchange ATP and live quotes"}


# ---------------------------------------------------------------- summary

def _m(xs):
    return round(statistics.mean(xs), 4) if xs else None


def summarise(rows, cost_pct, unpaired=("W1",)):
    """Per-arm metrics; exit arms are paired with C0 on identical entries. `unpaired` arms (W1: C0 exits on an entry
    subset) report the subset against all C0 trades instead: a paired delta would be 0 by construction."""
    by = collections.defaultdict(list)
    for r in rows:
        by[r["arm"]].append(r)
    c0 = {(r["symbol"], r["session"], r.get("side")): r for r in by.get("C0", [])}
    out = {}
    for arm, rs in by.items():
        closed = [r for r in rs if r["closed"]]
        ret = [r["ret"] for r in rs]
        smfe = sum(max(0.0, r["peak"]) for r in rs)
        maes = sorted(r["mae"] for r in rs)
        o = {"n": len(rs), "closed": len(closed), "open_marked": len(rs) - len(closed),
             "win_pct": round(100 * sum(x > 0 for x in ret) / len(ret), 1) if ret else None,
             "gross_mean_pct": _m(ret), "median_pct": round(statistics.median(ret), 4) if ret else None,
             "net_mean_pct": round(statistics.mean(ret) - cost_pct, 4) if ret else None,
             "capture_ratio": round(sum(ret) / smfe, 4) if smfe else None,
             "mean_mfe_pct": _m([r["peak"] for r in rs]), "mean_mae_pct": _m(maes),
             "mae_worst5pct": round(maes[max(0, int(0.05 * len(maes)) - 1)], 4) if maes else None,
             "exits": dict(collections.Counter(str(r["reason"]).split(" (")[0] for r in rs).most_common())}
        if arm in unpaired and by.get("C0"):
            o["c0_all_gross_mean_pct"] = _m([r["ret"] for r in by["C0"]])
            o["subset_minus_c0_all"] = round(o["gross_mean_pct"] - o["c0_all_gross_mean_pct"], 4)
        elif arm != "C0":
            pairs = [(r["ret"] - c0[(r["symbol"], r["session"], r.get("side"))]["ret"], r["session"]) for r in rs
                     if (r["symbol"], r["session"], r.get("side")) in c0]
            if pairs:
                d = [x for x, _ in pairs]
                per = collections.defaultdict(list)
                for x, s in pairs:
                    per[s].append(x)
                o.update(paired_n=len(d), paired_delta_mean=round(statistics.mean(d), 4),
                         paired_ci90=X.bootstrap_ci(d, [s for _, s in pairs]),
                         days=len(per), days_won=sum(statistics.mean(v) > 0 for v in per.values()),
                         per_day_delta={k: round(statistics.mean(v), 4) for k, v in sorted(per.items())})
        out[arm] = o
    return out


def markdown(rep):
    L = ["# Exit sprint replay — %s" % rep["tag"], "",
         "Variant `%s` · config `%s` · code `%s` · parent `%s` · generated %s IST · PAPER research, no edge claim." % (
             rep["id"], rep["config_hash"], rep["code_hash"], rep["strategy"], rep["generated_ist"][:16]), "",
         "Sessions: %s (%d)." % (", ".join(rep["sessions"][:3]) + (" … " + rep["sessions"][-1] if len(rep["sessions"]) > 3 else ""),
                                 len(rep["sessions"])), "",
         "## Intraday arms (identical recorded entries; net = gross − %.2f %%)" % rep["costs_pct"]["intraday"], "",
         "| arm | n | win % | gross mean % | net mean % | median % | capture | MFE % | MAE % | paired Δ vs C0 | CI90 (session-clustered) | days won |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for a, o in rep["intraday"].items():
        ci = o.get("paired_ci90") or {}
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            a, o["n"], o["win_pct"], o["gross_mean_pct"], o["net_mean_pct"], o["median_pct"], o["capture_ratio"],
            o["mean_mfe_pct"], o["mean_mae_pct"], o.get("paired_delta_mean", "—"),
            ("%s … %s" % (ci.get("lo"), ci.get("hi"))) if ci else "—",
            ("%s/%s" % (o["days_won"], o["days"])) if "days" in o else
            ("subset − C0 all: %s" % o["subset_minus_c0_all"]) if "subset_minus_c0_all" in o else "—"))
    L += ["", "### Exit reasons", ""]
    for a, o in rep["intraday"].items():
        L.append("- **%s**: " % a + ", ".join("%s %d" % kv for kv in o["exits"].items()))
    rc = rep.get("reconciliation")
    if rc:
        L += ["", "C0 vs recorded parent exits: " + ", ".join("%s %d" % kv for kv in rc.items())]
    if rep.get("validation"):
        v = rep["validation"]
        L += ["", "## Evaluator check vs TR60 live one-bar exits", "",
              "Same boundary on %s %% of recorded TECHNICAL INVALIDATION exits; false alarms on %s %% of other exits (%d positions). %s" % (
                  v["ti_same_boundary_pct"], v["false_alarm_pct"], v["positions"], v["note"]), "",
              "\n".join("- %s: %d" % kv for kv in v["counts"].items())]
    if rep.get("carry"):
        c = rep["carry"]
        L += ["", "## CORE_CARRY_DAILY_V1 vs recorded Core delivery (net = gross − %.2f %%)" % rep["costs_pct"]["delivery"], "",
              "| n | carried | closed | mean % new | mean % recorded | paired Δ | net mean % new |", "|---|---|---|---|---|---|---|",
              "| %s | %s | %s | %s | %s | %s | %s |" % (c["n"], c["carried"], c["closed"], c["mean_new"], c["mean_recorded"],
                                                    c["paired_delta_mean"], c["net_mean_new"]), "",
              "Exit reasons (new): " + ", ".join("%s %d" % kv for kv in c["exits"].items()), "",
              "Carry evidence is PROVISIONAL (today's LTP vs the previous completed daily bar). Open rows are marked to the "
              "last stored close (UNRESOLVED)."]
    L += ["", "Engineering and edge are separate: this replay is deterministic and reconciled; any edge is UNPROVEN."]
    return "\n".join(L) + "\n"


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=str(ROOT / "data" / "quanttrade_next.sqlite3"))
    ap.add_argument("--core-db", default=str(ROOT / "data" / "core" / "core_paper.sqlite3"))
    ap.add_argument("--mast-db", default=str(ROOT / "data" / "mast_weekly" / "mast_weekly_only_v1_45f00fff0b6f3bed.sqlite3"))
    ap.add_argument("--cache-dir", default=str(ROOT / "data" / "cache"))
    ap.add_argument("--out-dir", default=str(ROOT / "data" / "reports" / "exit_sprint"))
    ap.add_argument("--session", action="append")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--strategy", default=None)
    ap.add_argument("--arms", default=None, help="comma list, default all six")
    ap.add_argument("--validate", action="store_true", help="also check the group evaluator against TR60 live exits")
    ap.add_argument("--no-carry", action="store_true")
    a = ap.parse_args(argv)
    if not a.all and not a.session:
        ap.error("give --all or --session YYYY-MM-DD")
    cfg, h = load_config()
    strategy = a.strategy or cfg["parent_ruleset"]
    arms = a.arms.split(",") if a.arms else list(cfg["arms"])
    if arms[0] != "C0":
        arms = ["C0"] + [x for x in arms if x != "C0"]
    db = X.open_ro(a.db)
    store = X.CandleStore(db, a.cache_dir)
    daily = load_daily(a.cache_dir)
    G = Groups(store, daily)
    sessions = None if a.all else a.session
    rows = replay_intraday(db, store, G, cfg, strategy, sessions, arms)
    rep = {"id": cfg["id"], "config_hash": h, "code_hash": code_hash(), "strategy": strategy,
           "generated_ist": datetime.now(IST).isoformat(), "costs_pct": cfg["costs_pct"],
           "sessions": sorted({r["session"] for r in rows}),
           "tag": "all_sessions" if a.all else "_".join(sorted(a.session)),
           "intraday": summarise(rows, cfg["costs_pct"]["intraday"]),
           "reconciliation": dict(collections.Counter(r["match_grade"] or r["match"] for r in rows if r["arm"] == "C0"))}
    if a.validate:
        rep["validation"] = validate_one_strike(db, store, G, cfg, sessions=sessions)
    carry_rows = []
    if not a.no_carry and Path(a.core_db).exists():
        core = X.open_ro(a.core_db)
        mast = X.open_ro(a.mast_db) if Path(a.mast_db).exists() else None
        carry_rows = [r for r in replay_carry(core, mast, store, daily, cfg) if a.all or r["session"] in a.session]
        if carry_rows:
            rep["carry"] = {"n": len(carry_rows), "carried": sum(1 for r in carry_rows if (r.get("carry") or {}).get("carry")),
                            "closed": sum(1 for r in carry_rows if r["closed"]),
                            "mean_new": _m([r["ret"] for r in carry_rows]),
                            "mean_recorded": _m([r["recorded_ret"] for r in carry_rows]),
                            "paired_delta_mean": _m([r["delta"] for r in carry_rows]),
                            "net_mean_new": round(statistics.mean(r["ret"] for r in carry_rows) - cfg["costs_pct"]["delivery"], 4),
                            "exits": dict(collections.Counter(r["reason"].split(":")[0] for r in carry_rows).most_common()),
                            "rows": carry_rows}
    out = Path(a.out_dir) / rep["tag"]
    write_atomic(out / "summary.json", json.dumps(rep, indent=1, default=str))
    write_atomic(out / "summary.md", markdown(rep))
    buf = io.StringIO()
    cols = ["arm", "session", "symbol", "side", "entry_time", "ret", "peak", "mae", "closed", "reason", "exit_time",
            "recorded_reason", "recorded_ret", "match", "match_grade"]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: (round(r[k], 4) if isinstance(r.get(k), float) else r.get(k)) for k in cols})
    write_atomic(out / "trades.csv", buf.getvalue())
    print(markdown(rep))
    print("written:", out)


if __name__ == "__main__":
    main()
