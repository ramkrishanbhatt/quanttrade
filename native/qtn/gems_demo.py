"""SIMULATED scenario for the Gems preview. Fictional symbols, fictional prices. Nothing here is market data,
nothing is read from or written to any ledger, and no engine/broker is touched.

The demo clock starts at 10:30 IST on a fixed demo date and advances with real elapsed time, so ages grow and one
setup visibly expires while you watch. Prices move deterministically (smooth sine paths) so refresh stability can
be checked without randomness.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from .timeutil import IST

DEMO_START = datetime(2026, 11, 13, 10, 30, tzinfo=IST)
PARAMS = {"freshness_s": 900, "quote_max_age_s": 60}
FAM = {"EM": "EARLY MOMENTUM DISCOVERY", "BD": "BREAKOUT DETECTOR", "VB": "VOLUME BLAST DETECTOR",
       "SA": "SWING ACCUMULATION BUILDER", "RO": "RISK-OFF / LONG EXIT STATE", "EX": "EXHAUSTION STRUCTURE (native)"}


def _px(sym, base, t):
    k = sum(map(ord, sym)) % 7 + 3
    return round(base * (1 + 0.004 * math.sin(t / (11.0 * k))), 2)


def scenario(elapsed_s):
    now = DEMO_START + timedelta(seconds=elapsed_s)
    t = elapsed_s
    M = lambda m: DEMO_START - timedelta(minutes=m)          # demo-session clock times (all >= 09:15 IST)

    def q(sym, base, age=3, chg=None):
        k = sum(map(ord, sym)) % 9
        return {"ltp": _px(sym, base, t), "as_of": now - timedelta(seconds=age),
                "trade_time": now - timedelta(seconds=age + 1),
                "day_change_pct": chg if chg is not None else round(0.4 + 0.35 * k, 2)}

    def plan(side, ref, stop_pct=1.2, t1_pct=2.0, t2=None):
        s = 1 if side == "long" else -1
        d = {"reference_price": ref, "entry_range_low": round(ref * 0.998, 2), "entry_range_high": round(ref * 1.002, 2),
             "initial_stop": round(ref * (1 - s * stop_pct / 100), 2), "target1": round(ref * (1 + s * t1_pct / 100), 2),
             "invalidation": "close back below 15m VWAP" if side == "long" else "close back above 15m VWAP"}
        if t2 is None:
            d["not_used"] = ["target2"]                     # this demo policy trails after T1; no fixed T2
        else:
            d["target2"] = round(ref * (1 + s * t2 / 100), 2)
        return d

    def c(sym, side, score, age_s, fams, base, **kw):
        first = DEMO_START - timedelta(seconds=age_s)      # FIXED in demo time: age grows with the clock (never reset)
        d = {"lifecycle_id": "core-%s-%s-1" % (sym, side), "symbol": sym, "side": side,
             "strategy": "core_diamond_v1", "version": "core-diamond-v1-DEMO", "config_hash": "demo-unfrozen",
             "horizon": "SAME-SESSION SHORT (research)" if side == "short" else "INTRADAY to MULTI-DAY (delivery)",
             "score": score, "first_discovered_at": first - timedelta(minutes=6), "first_qualified_at": first,
             "last_alert_at": first, "alert_count": 1, "eligible": True, "blockers": [],
             "families": [FAM[f] for f in fams], "quote": q(sym, base), **plan(side, base)}
        d.update(kw)
        return d

    cands = [
        c("ALPHAIND", "long", 86, 240, ["EM", "BD", "VB", "SA"], 412.0),
        c("BETACHEM", "long", 86, 480, ["EM", "VB"], 1290.0),            # same score, older -> ranks below
        c("GAMMAPOW", "long", 74, 120, ["EM", "SA"], 233.5),
        # repeated alerts: first qualified 11 min ago, alerted 3x since; age is NOT reset (expires in ~4 min)
        c("DELTAFIN", "long", 91, 660, ["EM", "BD", "SA"], 978.0, alert_count=3,
          last_alert_at=now - timedelta(seconds=20), families_seen=[FAM[f] for f in ("EM", "BD", "SA", "VB")]),
        c("ZETAMET", "short", 68, 300, ["RO", "EX"], 156.2, quote=q("ZETAMET", 156.2, chg=-2.1)),
        c("EPSTEX", "long", 95, 1500, ["EM", "BD", "VB"], 88.4),           # expired: high score, old setup
        c("OMEGARX", "long", 82, 200, ["EM", "VB"], 640.0, eligible=False, blockers=["STOP_DISTANCE>2%"]),
        c("SIGMAGAS", "long", 79, 150, ["EM", "SA"], 301.0,
          quote={"ltp": 301.0, "as_of": now - timedelta(seconds=140), "day_change_pct": 1.1}),  # stale -> UNKNOWN
    ]

    def pos(lid, sym, side, state, entry_m, entry, qty, base, fams=("EM", "VB"), score=80, stop=None, **kw):
        et = M(entry_m)
        d = {"lifecycle_id": lid, "symbol": sym, "side": side, "strategy": "core_diamond_v1",
             "version": "core-diamond-v1-DEMO", "config_hash": "demo-unfrozen", "state": state,
             "entry_session": et.date().isoformat(), "entry_time": et, "entry_price": entry, "quantity": qty,
             "quantity_basis": "DEMO simulated quantity", "score": score, "families": [FAM[f] for f in fams],
             "first_discovered_at": et - timedelta(minutes=9), "first_qualified_at": et - timedelta(minutes=2),
             "last_alert_at": et - timedelta(minutes=2), "alert_count": 1,
             "stop": stop if stop is not None else round(entry * (0.986 if side == "long" else 1.014), 2),
             "mfe_pct": 1.4, "mae_pct": -0.6, "fees": {"estimated_inr": 18.0, "basis": "DEMO flat estimate"},
             "quote": q(sym, base), **plan(side, entry)}
        d.update(kw)
        return d

    positions = [
        pos("core-ETAAUTO-1", "ETAAUTO", "long", "ACTIVE", 55, 501.0, 9, 507.0, stop=494.2),
        pos("core-THETABNK-1", "THETABNK", "long", "ACTIVE", 25, 742.0, 6, 738.0, ("EM", "BD", "SA"), 84,
            stop=731.5, mfe_pct=0.5, mae_pct=-0.9),
        pos("core-PSIMETAL-1", "PSIMETAL", "short", "ACTIVE", 28, 214.0, 23, 211.4, ("RO", "EX"), 71,
            horizon="SAME-SESSION SHORT (research)", quote=q("PSIMETAL", 211.4, chg=-1.8)),
        pos("core-IOTASTL-1", "IOTASTL", "long", "EXIT_PENDING", 70, 140.0, 35, 138.3, stop=138.1,
            exit_pending_reason="TRAIL STOP touched; waiting for a fresh post-decision quote",
            exit_pending_since=now - timedelta(minutes=2)),
        pos("core-KAPPAPH-1", "KAPPAPH", "long", "DEGRADED", 40, 1810.0, 2, 1815.0, stop=1786.0,
            quote={"ltp": 1815.0, "as_of": now - timedelta(seconds=95), "day_change_pct": 0.6}),
        # carried from the previous session (multi-day delivery long): entry date must survive refresh
        pos("core-RHOMED-1", "RHOMED", "long", "PROTECTION", 0, 612.0, 8, 641.0, ("EM", "SA"), 88,
            entry_time=datetime(2026, 11, 12, 14, 10, tzinfo=IST), entry_session="2026-11-12",
            first_qualified_at=datetime(2026, 11, 12, 14, 8, tzinfo=IST),
            first_discovered_at=datetime(2026, 11, 12, 14, 1, tzinfo=IST), stop=628.0,
            profit_protection_reached=True, mfe_pct=5.1, mae_pct=-0.4, horizon="MULTI-DAY (delivery)"),
        # closed then re-entered: booked P/L frozen on lifecycle 1; lifecycle 2 is new and linked
        pos("core-LAMBDIT-1", "LAMBDIT", "long", "EXITED", 74, 355.0, 14, 360.0, exit_price=351.0,
            exit_time=M(45), exit_reason="TRAIL STOP", booked_pl=-56.0 - 14.2, booked_net_pl=-56.0 - 14.2 - 18.0),
        pos("core-LAMBDIT-2", "LAMBDIT", "long", "ACTIVE", 12, 357.5, 13, 360.0, stop=352.9,
            reentry_of="core-LAMBDIT-1", episode=2),
        pos("core-MUFOODS-1", "MUFOODS", "long", "EXITED", 65, 92.0, 54, 93.0, exit_price=94.1, exit_time=M(30),
            exit_reason="TARGET 1", booked_pl=113.4, booked_net_pl=113.4 - 18.0),
    ]
    for p in positions:
        p.setdefault("horizon", "INTRADAY to MULTI-DAY (delivery)")
        if p["state"] != "EXITED":
            sgn = 1 if p["side"] == "long" else -1
            p["unrealised_pl"] = round(sgn * (p["quote"]["ltp"] - p["entry_price"]) * p["quantity"], 2)
    return now, cands, positions
