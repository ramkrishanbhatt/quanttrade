"""Itemised NSE index-OPTIONS charge ESTIMATES for the paper index options arm (INDEX_OPTIONS_PAPER_V1).

Separate from qtn/fees.py (cash equity, part of the Core identity) on purpose: nothing here may change a Core number.
Premium-based: every percentage applies to premium turnover (price x quantity), never to notional of the underlying.
Percentages are PERCENT values (0.15 means 0.15 %). Not a contract note. Exercise/assignment STT is not modelled because
the arm squares off intraday and never holds to expiry.
"""
from __future__ import annotations

import math

TARIFF_ID = "UPSTOX_FO_OPTIONS_2026-11-26"
TARIFF = {
    "id": TARIFF_ID,
    "plan": "Upstox standard F&O (account plan UNVERIFIED)",
    "brokerage_per_order_inr": 20.0,     # flat per executed order, each leg
    "stt_sell_pct": 0.15,                # on SELL premium; 0.10 -> 0.15 from 1 Apr 2026 (NSE STT circular, 31 Mar 2026)
    "exchange_txn_pct": 0.03503,         # NSE options, on premium, both legs (2026 rate UNRESOLVED)
    "sebi_pct": 0.0001,                  # Rs 10 per crore of premium, both legs
    "stamp_buy_pct": 0.003,              # on BUY premium
    "gst_pct": 18.0,                     # on brokerage + exchange transaction + SEBI fee
}
UNRESOLVED = ("account brokerage plan", "NSE options transaction-charge rate for 2026")


def _num(x, positive=True):
    ok = isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    return ok and (x > 0 if positive else x >= 0)


def estimate(qty, buy_premium, sell_premium, buy_orders=1, sell_orders=1, tariff=TARIFF):
    """Round trip of `qty` option units (lots x lot size) bought at buy_premium and sold at sell_premium.
    Returns an itemised dict in INR, or {'error': ...}."""
    if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
        return {"error": "quantity must be a whole number >= 1"}
    if not (_num(buy_premium) and _num(sell_premium)):
        return {"error": "premiums must be finite positive numbers"}
    for v in (buy_orders, sell_orders):
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            return {"error": "order counts must be whole numbers >= 1"}
    bv, sv = qty * buy_premium, qty * sell_premium
    brokerage = tariff["brokerage_per_order_inr"] * (buy_orders + sell_orders)
    txn = (bv + sv) * tariff["exchange_txn_pct"] / 100
    sebi = (bv + sv) * tariff["sebi_pct"] / 100
    stt = sv * tariff["stt_sell_pct"] / 100
    stamp = bv * tariff["stamp_buy_pct"] / 100
    gst = (brokerage + txn + sebi) * tariff["gst_pct"] / 100
    items = {"brokerage": round(brokerage, 2), "stt": round(stt, 2), "exchange_txn": round(txn, 2),
             "sebi": round(sebi, 2), "stamp": round(stamp, 2), "gst": round(gst, 2)}
    items["total"] = round(brokerage + stt + txn + sebi + stamp + gst, 2)
    items["tariff"] = tariff["id"]
    return items
