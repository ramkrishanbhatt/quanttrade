"""Read-only session diagnostics for paper ledgers (2026-10-27 independent review).

Notional-weighted (fixed-quantity exposure) and equal-notional results are reported side by side so exposure design
is not mistaken for signal quality. Unresolved positions are never realised. Uncertainty is clustered by session:
one session gives no standard error.

Usage: python3 tools/research/session_diagnostics.py [--db PATH] --session 2026-10-27 [--session ...] [--strategy S]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics as st
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


def _exited(p):
    return bool(p.get("return_frozen")) and p.get("booked_pct") is not None


def _minutes(p):
    try:
        return (datetime.fromisoformat(p["exit_time"]) - datetime.fromisoformat(p["entry_time"])).total_seconds() / 60
    except (KeyError, TypeError, ValueError):
        return None


def summarize(positions):
    X = [p for p in positions if _exited(p)]
    U = [p for p in positions if not _exited(p)]
    out = {"n": len(positions), "exited": len(X), "unresolved": len(U),
           "unresolved_symbols": sorted(p["symbol"] for p in U)}
    if not X:
        return dict(out, gross_weighted_pct=None, net_weighted_pct=None, equal_notional_mean_pct=None,
                    payoff_ratio=None, worst=[])
    notional = [p["entry_price"] * p["quantity"] for p in X]
    pnl = [p.get("booked_pnl") if p.get("booked_pnl") is not None
           else p["entry_price"] * p["quantity"] * p["booked_pct"] / 100 for p in X]
    cost = [(p.get("modeled_costs") or {}).get("total") or 0.0 for p in X]
    N, G = sum(notional), sum(pnl)
    wins = [p["booked_pct"] for p in X if p["booked_pct"] > 0]
    losses = [p["booked_pct"] for p in X if p["booked_pct"] < 0]
    # drawdown on cumulative booked P/L ordered by exit time (realised path only)
    eq = peak = dd = 0.0
    for t, v in sorted(zip([p.get("exit_time") or "" for p in X], pnl)):
        eq += v
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    holds = [m for m in map(_minutes, X) if m is not None]
    give = [p["mfe_pct"] - p["booked_pct"] for p in X if p.get("mfe_pct") is not None]
    order = sorted(range(len(X)), key=lambda i: pnl[i])
    out.update(
        gross_weighted_pct=100 * G / N, net_weighted_pct=100 * (G - sum(cost)) / N,
        equal_notional_mean_pct=st.mean(p["booked_pct"] for p in X),
        positive=len(wins), negative=len(losses), zero=len(X) - len(wins) - len(losses),
        avg_winner_pct=st.mean(wins) if wins else None, avg_loser_pct=st.mean(losses) if losses else None,
        payoff_ratio=(st.mean(wins) / -st.mean(losses)) if wins and losses else None,
        gross_pnl_inr=G, modeled_costs_inr=sum(cost), turnover_inr=N, max_drawdown_inr=dd,
        pnl_ex_worst_inr=G - pnl[order[0]],
        top1_notional_share_pct=100 * max(notional) / N,
        top5_notional_share_pct=100 * sum(sorted(notional)[-5:]) / N,
        median_hold_min=st.median(holds) if holds else None, exits_under_1min=sum(1 for m in holds if m < 1),
        median_mfe_giveback_pp=st.median(give) if give else None,
        worst=[{"symbol": X[i]["symbol"], "side": X[i].get("side"), "notional_inr": notional[i], "pnl_inr": pnl[i],
                "booked_pct": X[i]["booked_pct"], "exit_reason": X[i].get("exit_reason")} for i in order[:3]])
    return out


def clustered(by_session, key="gross_weighted_pct"):
    v = [s[key] for s in by_session.values() if s.get(key) is not None]
    if len(v) < 2:
        return {"sessions": len(v), "mean_pp": v[0] if v else None, "se_pp": None, "verdict": "INSUFFICIENT SESSIONS"}
    return {"sessions": len(v), "mean_pp": st.mean(v), "se_pp": st.stdev(v) / len(v) ** 0.5,
            "verdict": "DESCRIPTIVE ONLY (no promotion before 10 comparable sessions)"}


def load(db, session, strategy=None):
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    c.execute("PRAGMA query_only=1")
    sql, args = "SELECT payload_json FROM positions WHERE session_date=?", [session]
    if strategy:
        sql, args = sql + " AND strategy=?", args + [strategy]
    rows = [json.loads(r[0]) for r in c.execute(sql, args)]
    c.close()
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "data" / "quanttrade_next.sqlite3"))
    ap.add_argument("--session", action="append", required=True)
    ap.add_argument("--strategy", action="append")
    a = ap.parse_args(argv)
    report = {}
    for s in a.session:
        rows = load(a.db, s)
        for strat in a.strategy or sorted({p["strategy"] for p in rows}):
            report.setdefault(strat, {})[s] = summarize([p for p in rows if p["strategy"] == strat])
    out = {k: {"sessions": v, "clustered_gross": clustered(v), "clustered_equal_notional":
               clustered(v, "equal_notional_mean_pct")} for k, v in report.items()}
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
