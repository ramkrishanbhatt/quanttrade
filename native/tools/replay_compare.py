#!/usr/bin/env python3
"""Compare rulesets across tools/session_replay.py outputs (RESEARCH ONLY; development sessions, not forward evidence).

Per ruleset and session: entries, closed +/-/0 (exact booked sign), unresolved, gross and modeled-net P/L, notional-
weighted day % (sum P/L / sum entry notional, the EOD definition), realised max drawdown, peak simultaneous positions,
peak deployed notional and peak open initial risk (sum qty x |entry - initial stop|). Paired per-session differences
against a reference ruleset, rank calibration of the reference's ranked candidates, and the replacement entries a
variant took that the reference did not.
Usage: replay_compare.py --ref <hash> --label <hash>=<name> ... <replay_*.json> ...
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def metrics(positions):
    n = len(positions)
    closed = [p for p in positions if p.get("return_frozen")]
    pos = sum(1 for p in closed if (p.get("booked_pct") or 0) > 0)
    neg = sum(1 for p in closed if (p.get("booked_pct") or 0) < 0)
    notional = sum(p["entry_price"] * p["quantity"] for p in positions)
    gross = sum((p.get("booked_pnl") if p.get("return_frozen") else p.get("open_pnl")) or 0 for p in positions)
    costs = sum((p.get("modeled_costs") or {}).get("total", 0) for p in closed)
    ev = []
    for p in positions:
        t0 = datetime.fromisoformat(p["entry_time"])
        t1 = datetime.fromisoformat(p["exit_time"]) if p.get("exit_time") else datetime.max.replace(tzinfo=t0.tzinfo)
        risk = p["quantity"] * abs(p["entry_price"] - p["initial_stop"])
        ev += [(t0, 1, p["entry_price"] * p["quantity"], risk), (t1, -1, -p["entry_price"] * p["quantity"], -risk)]
    peak_n = peak_val = peak_risk = cur_n = cur_val = cur_risk = 0
    for _t, dn, dv, dr in sorted(ev, key=lambda e: (e[0], e[1])):
        cur_n, cur_val, cur_risk = cur_n + dn, cur_val + dv, cur_risk + dr
        peak_n, peak_val, peak_risk = max(peak_n, cur_n), max(peak_val, cur_val), max(peak_risk, cur_risk)
    cum = peak = mdd = 0.0
    for p in sorted(closed, key=lambda p: p["exit_time"]):
        cum += p.get("booked_pnl") or 0
        peak = max(peak, cum)
        mdd = min(mdd, cum - peak)
    return {"entries": n, "closed": len(closed), "pos": pos, "neg": neg, "zero": len(closed) - pos - neg,
            "unresolved": n - len(closed), "gross_pnl": round(gross, 2), "net_pnl": round(gross - costs, 2),
            "notional": round(notional, 2), "day_pct_gross": round(100 * gross / notional, 3) if notional else None,
            "day_pct_net": round(100 * (gross - costs) / notional, 3) if notional else None,
            "realised_max_drawdown": round(mdd, 2), "peak_positions": peak_n, "peak_deployed": round(peak_val, 2),
            "peak_open_risk": round(peak_risk, 2)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True)
    ap.add_argument("--label", action="append", default=[])
    ap.add_argument("--out")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    labels = dict(x.split("=", 1) for x in a.label)
    per = defaultdict(dict)          # hash -> session -> metrics
    keyset = defaultdict(dict)       # hash -> session -> {(sym, side): position}
    ranked = []
    meta = []
    for f in a.files:
        d = json.loads(Path(f).read_text())
        meta.append({k: d[k] for k in ("session", "candle_source", "candles", "prior_sessions", "elapsed_s")})
        for rs in d["rulesets"]:
            per[rs["hash"]][d["session"]] = metrics(rs["positions"])
            keyset[rs["hash"]][d["session"]] = {(p["symbol"], p["side"]): p for p in rs["positions"]}
        ranked += [dict(c, session=d["session"]) for c in d["candidates"] if c["ruleset_hash"] == a.ref]
    sessions = sorted({s for h in per for s in per[h]})
    out = {"sessions": meta, "rulesets": {}, "paired_vs_ref": {}, "rank_calibration": {}, "replacements": {}}
    for h, by in per.items():
        tot = defaultdict(float)
        for m in by.values():
            for k in ("entries", "closed", "pos", "neg", "zero", "unresolved", "gross_pnl", "net_pnl", "notional"):
                tot[k] += m[k]
        tot["day_pct_gross"] = round(100 * tot["gross_pnl"] / tot["notional"], 3) if tot["notional"] else None
        tot["day_pct_net"] = round(100 * tot["net_pnl"] / tot["notional"], 3) if tot["notional"] else None
        tot["worst_session_drawdown"] = min(m["realised_max_drawdown"] for m in by.values())
        tot["max_peak_positions"] = max(m["peak_positions"] for m in by.values())
        tot["max_peak_deployed"] = max(m["peak_deployed"] for m in by.values())
        out["rulesets"][h] = {"label": labels.get(h, h), "per_session": by, "total": dict(tot)}
        if h != a.ref:
            diffs = {s: round(by[s]["net_pnl"] - per[a.ref][s]["net_pnl"], 2) for s in sessions if s in by and s in per[a.ref]}
            out["paired_vs_ref"][h] = {"net_pnl_diff_by_session": diffs, "sessions_better": sum(v > 0 for v in diffs.values()),
                                       "sessions_worse": sum(v < 0 for v in diffs.values()),
                                       "mean_diff": round(statistics.mean(diffs.values()), 2) if diffs else None}
            rep = []
            for s in sessions:
                ref_keys = keyset[a.ref].get(s, {})
                for k, p in keyset[h].get(s, {}).items():
                    if k not in ref_keys:
                        rep.append({"session": s, "symbol": k[0], "side": k[1], "entry_time": p["entry_time"],
                                    "booked_pct": p.get("booked_pct"), "closed": bool(p.get("return_frozen")),
                                    "pnl": p.get("booked_pnl") if p.get("return_frozen") else p.get("open_pnl")})
            out["replacements"][h] = {"n": len(rep), "pnl": round(sum(r["pnl"] or 0 for r in rep), 2), "items": rep}
    # rank calibration on the reference: outcome of each opened candidate by within-bucket rank and by score
    pos_by = keyset[a.ref]
    by_pos, by_score = defaultdict(list), defaultdict(list)
    for c in ranked:
        p = pos_by.get(c["session"], {}).get((c["symbol"], c["side"]))
        if not c.get("opened") or p is None:
            continue
        pnl = p.get("booked_pnl") if p.get("return_frozen") else p.get("open_pnl")
        pct = 100 * (pnl or 0) / (p["entry_price"] * p["quantity"])
        by_pos["rank1" if c["rank_pos"] == 1 else ("rank2-5" if c["rank_pos"] <= 5 else "rank6+")].append(pct)
        by_score["score=%d" % c["rank"][0]].append(pct)
    out["rank_calibration"] = {
        "basis": "reference ruleset, opened candidates only, % return (booked or marked)",
        "buckets_with_ties_at_top": sum(1 for c in ranked if c["rank_pos"] == 2 and any(
            o["session"] == c["session"] and o["B"] == c["B"] and o["rank_pos"] == 1 and o["rank"] == c["rank"] for o in ranked)),
        "by_within_bucket_rank": {k: {"n": len(v), "mean_pct": round(statistics.mean(v), 3), "pos": sum(x > 0 for x in v)}
                                  for k, v in sorted(by_pos.items())},
        "by_score": {k: {"n": len(v), "mean_pct": round(statistics.mean(v), 3), "pos": sum(x > 0 for x in v)}
                     for k, v in sorted(by_score.items())}}
    txt = json.dumps(out, indent=1, default=str)
    if a.out:
        Path(a.out).write_text(txt)
    for h, r in out["rulesets"].items():
        t = r["total"]
        print("%-28s entries %3d closed %3d +%d/-%d/0:%d gross %.2f%% net %.2f%% netPnL %9.0f worstDD %8.0f peakPos %d peakDeployed %.0f" % (
            r["label"], t["entries"], t["closed"], t["pos"], t["neg"], t["zero"], t["day_pct_gross"] or 0, t["day_pct_net"] or 0,
            t["net_pnl"], t["worst_session_drawdown"], t["max_peak_positions"], t["max_peak_deployed"]))
    for h, d in out["paired_vs_ref"].items():
        print("paired vs ref", labels.get(h, h), d["sessions_better"], "better /", d["sessions_worse"], "worse", d["net_pnl_diff_by_session"])
    print(json.dumps(out["rank_calibration"], indent=1))


if __name__ == "__main__":
    main()
