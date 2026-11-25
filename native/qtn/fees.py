"""Itemised NSE cash-equity charge ESTIMATES for the pilot console and paper research. Not a contract note.

Primary model: the published standard Upstox schedule, read from https://upstox.com/brokerage-charges/ on
2026-11-12 (cross-check: https://upstox.com/calculator/brokerage-calculator/). The account's actual plan is NOT
verified (Upstox Plus lists "up to Rs 30/order"); a conflict must be confirmed before any promotion.

Percentages are stored as PERCENT values (0.1 means 0.1 % = 0.001). Brokerage is charged per EXECUTED ORDER, so the
fills of one order count once. DP charges are per scrip per day on delivery SELLS only, so callers pass the number of
distinct (scrip, sell-day) pairs. Income / capital-gains tax is not a transaction fee and is never included.
"""
from __future__ import annotations

import math

TARIFF_ID = "UPSTOX_STANDARD_2026-11-12"
TARIFF = {
    "id": TARIFF_ID,
    "source": "https://upstox.com/brokerage-charges/",
    "read_on": "2026-11-12",
    "plan": "standard (account plan unverified)",
    "products": {
        # brokerage: flat per executed order, or min(flat, pct of order value)
        "DELIVERY": {"brokerage_flat_inr": 20.0, "brokerage_pct": None,
                     "stt_buy_pct": 0.1, "stt_sell_pct": 0.1, "stamp_buy_pct": 0.015,
                     "dp_per_scrip_day_inr": 20.0},
        "INTRADAY": {"brokerage_flat_inr": 20.0, "brokerage_pct": 0.1,
                     "stt_buy_pct": 0.0, "stt_sell_pct": 0.025, "stamp_buy_pct": 0.003,
                     "dp_per_scrip_day_inr": 0.0},
    },
    "nse_txn_pct": 0.00307,          # from 1 Mar 2026, buy and sell
    "sebi_pct": 0.0001,              # Rs 10 per crore
    "gst_pct": 18.0,                 # on brokerage + transaction + DP (+ IPFT)
    "notes": [
        "IPFT: page says it is now combined with transaction charges, but also lists Rs 0.01/crore and Rs 0.10/lakh. "
        "Treated as included in nse_txn_pct; UNRESOLVED.",
        "Same-day buy and sell under the DELIVERY product: charge treatment not verified; both products are "
        "reported and the difference is shown.",
        "The Rs 10/order API rate on the page was valid only until 31 Dec 2025; not used.",
    ],
}

BASES = ("PER_SIDE", "ROUND_TRIP")
# Custom basis, ONE definition used everywhere: PER_SIDE = pct of each executed order's value on every leg;
# ROUND_TRIP = pct/2 of each executed order's value on every leg (so equal legs pay pct of one side in total).
# min/cap apply per executed order. Unresolved tariff items block promotion (see proposal.validate).
UNRESOLVED = ("IPFT treatment", "same-day DELIVERY charge treatment", "account plan (standard vs Plus)")


def _f(x, positive=True):
    ok = isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    return ok and (x > 0 if positive else x >= 0)
OWNER_REPORTED = {"brokerage_pct": 0.06, "basis": None, "status": "OWNER_REPORTED_UNVERIFIED",
                  "note": "reported as 0.06 %; per-side vs round-trip, broker and product not stated"}


def custom_brokerage_problems(c):
    """A custom brokerage entry. Returns errors; an unset basis is an error, never a guess."""
    if not isinstance(c, dict):
        return ["custom brokerage must be an object"]
    e = []
    pct = c.get("brokerage_pct")
    if not _f(pct) or pct > 2:
        e.append("custom brokerage_pct must be a percent in (0, 2] (0.06 means 0.06 %)")
    if c.get("basis") not in BASES:
        e.append("custom brokerage basis must be PER_SIDE or ROUND_TRIP (unset: estimate unavailable)")
    for k in ("min_inr", "cap_inr"):
        v = c.get(k)
        if v is not None and not _f(v, positive=False):
            e.append("custom %s must be a non-negative number or empty" % k)
    if not e and c.get("min_inr") is not None and c.get("cap_inr") is not None and c["min_inr"] > c["cap_inr"]:
        e.append("custom min_inr cannot exceed cap_inr")
    return e


def _brokerage(order_value, prod, custom):
    if custom is None:
        if prod["brokerage_pct"] is None:
            return prod["brokerage_flat_inr"]
        return min(prod["brokerage_flat_inr"], order_value * prod["brokerage_pct"] / 100)
    pct = custom["brokerage_pct"] * (0.5 if custom["basis"] == "ROUND_TRIP" else 1.0)
    b = order_value * pct / 100
    if custom.get("min_inr") is not None:
        b = max(b, custom["min_inr"])
    if custom.get("cap_inr") is not None:
        b = min(b, custom["cap_inr"])
    return b


def entry_cost(product, qty, price, custom=None, tariff=TARIFF):
    """Cash consumed by the BUY leg's charges alone (one executed order). ROUND_TRIP custom rates are halved."""
    p = tariff["products"][product]
    v = qty * price
    brk = _brokerage(v, p, custom)
    txn = v * tariff["nse_txn_pct"] / 100
    return round(brk + v * p["stt_buy_pct"] / 100 + txn + v * tariff["sebi_pct"] / 100
                 + v * p["stamp_buy_pct"] / 100 + (brk + txn) * tariff["gst_pct"] / 100, 2)


def estimate(product, qty, buy_price, sell_price, buy_orders=1, sell_orders=1, dp_scrip_days=None, custom=None,
             tariff=TARIFF):
    """Round-trip estimate for `qty` whole shares. Returns an itemised dict (INR) or {'error': ...}.
    custom: None = official schedule; otherwise a validated custom brokerage dict (sensitivity only)."""
    if product not in tariff["products"]:
        return {"error": "unknown product %s" % product}
    if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
        return {"error": "quantity must be a whole number >= 1"}
    if not (_f(buy_price) and _f(sell_price)):
        return {"error": "prices must be finite positive numbers"}
    for k, v in (("buy_orders", buy_orders), ("sell_orders", sell_orders)):
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= qty:
            return {"error": "%s must be a whole number in [1, qty]" % k}
    if dp_scrip_days is not None and (isinstance(dp_scrip_days, bool) or not isinstance(dp_scrip_days, int)
                                      or dp_scrip_days < 0):
        return {"error": "dp_scrip_days must be a whole number >= 0"}
    if custom is not None and custom_brokerage_problems(custom):
        return {"error": "; ".join(custom_brokerage_problems(custom))}
    p = tariff["products"][product]
    bv, sv = qty * buy_price, qty * sell_price
    # per executed order (orders of one leg assumed equal-sized); custom basis as defined above
    tot = bv + sv
    brokerage = (sum(_brokerage(bv / buy_orders, p, custom) for _ in range(buy_orders)) +
                 sum(_brokerage(sv / sell_orders, p, custom) for _ in range(sell_orders)))
    stt = bv * p["stt_buy_pct"] / 100 + sv * p["stt_sell_pct"] / 100
    txn = tot * tariff["nse_txn_pct"] / 100
    sebi = tot * tariff["sebi_pct"] / 100
    stamp = bv * p["stamp_buy_pct"] / 100
    dp_n = (1 if product == "DELIVERY" else 0) if dp_scrip_days is None else dp_scrip_days
    dp = dp_n * p["dp_per_scrip_day_inr"]
    gst = (brokerage + txn + dp) * tariff["gst_pct"] / 100
    total = brokerage + stt + txn + sebi + stamp + dp + gst
    r = lambda v: round(v, 2)
    return {"tariff": tariff["id"], "product": product, "qty": qty, "buy_value": r(bv), "sell_value": r(sv),
            "brokerage": r(brokerage), "stt": r(stt), "exchange_txn": r(txn), "sebi": round(sebi, 4),
            "stamp": r(stamp), "dp": r(dp), "gst": r(gst), "total": r(total),
            "total_pct_of_buy": round(100 * total / bv, 4),
            "brokerage_source": "OFFICIAL_SCHEDULE" if custom is None else "CUSTOM_SENSITIVITY",
            "estimate_only": True}
