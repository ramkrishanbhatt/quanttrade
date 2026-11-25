"""PROPOSED pilot configuration (capital/sizing, setup-failure exit, re-entry, fees). Saved separately from the
active `pilot_settings.json`; saving a proposal NEVER activates it and never changes the active policy hash or the
authorization. Owner-only values left unset are allowed (preview works) but are listed as promotion blockers.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path

from . import exit_policies as XP
from . import fees as F
from .ledger import utc

SECTIONS = {"capital", "exit", "reentry", "fees"}
CASH_SOURCES = ("BROKER_EQUITY_CASH_V3", "MANUAL_STATEMENT")
REENTRY_MODES = ("OFF", "FRESH_SETUP_V1")
LOCKED_EXIT = {"emergency_stop": "INITIAL_STOP_ALWAYS_ON (never widened)",
               "account_loss_controls": "daily/cumulative loss stops and kill switch from active settings",
               "session_exits": "mandatory deadlines (pre-auction / time exit) always on"}
LOCKED_REENTRY = {"requires_new_completed_bar": True, "pending_exit_or_order_blocks": True,
                  "new_lifecycle_id_and_immutable_booked_pnl": True, "cash_and_risk_rechecked": True}


MAX_INR = 1e7          # form sanity ceiling (Rs 1 crore); not a trading limit
MAX_QTY = 1_000_000


def _pos(v, allow_none=False, zero=False):
    if v is None:
        return allow_none
    if not (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)):
        return False
    return v >= 0 if zero else v > 0


def validate(raw):
    """(proposal, errors, promotion_blockers). Errors stop saving; blockers only stop promotion."""
    e, b, p = [], [], {}
    if not isinstance(raw, dict):
        return None, ["proposal must be a JSON object"], []
    for k in sorted(set(raw) - SECTIONS):
        e.append("unknown section %s" % k)
    secs = []
    for k in ("capital", "exit", "reentry", "fees"):
        v = raw.get(k)
        if v is not None and not isinstance(v, dict):
            e.append("section %s must be an object" % k)
            v = None
        secs.append(v or {})
    cap, ex, re_, fe = secs
    if e:
        return None, e, []

    c = {}
    for k in ("allocation_inr", "fee_reserve_inr", "per_trade_risk_inr"):
        v = cap.get(k)
        if not _pos(v, allow_none=True, zero=(k == "fee_reserve_inr")) or (v is not None and v > MAX_INR):
            e.append("capital.%s must be a finite number in range (max %d) or empty" % (k, MAX_INR))
            v = None
        c[k] = None if v is None else float(v)
    if c["allocation_inr"] is None:
        b.append("capital.allocation_inr not set by the owner")
    if c["per_trade_risk_inr"] is None:
        b.append("capital.per_trade_risk_inr not set by the owner (no default risk is assumed)")
    if c["fee_reserve_inr"] is None:
        b.append("capital.fee_reserve_inr not set")
    if None not in (c["allocation_inr"], c["per_trade_risk_inr"]) and c["per_trade_risk_inr"] > c["allocation_inr"]:
        e.append("per_trade_risk_inr cannot exceed allocation_inr")
    if None not in (c["allocation_inr"], c["fee_reserve_inr"]) and c["fee_reserve_inr"] >= c["allocation_inr"]:
        e.append("fee_reserve_inr must be less than allocation_inr")
    src = cap.get("cash_source")
    if src not in CASH_SOURCES:
        e.append("capital.cash_source must be one of %s" % ", ".join(CASH_SOURCES))
    c["cash_source"] = src
    age = cap.get("cash_max_age_s")
    if not _pos(age) or age > 3600:
        e.append("capital.cash_max_age_s must be in (0, 3600]")
    c["cash_max_age_s"] = age
    c["whole_shares_only"] = True
    p["capital"] = c

    pol = ex.get("setup_failure_policy", "NONE")
    if not isinstance(pol, str) or pol not in XP.POLICIES or not XP.POLICIES[pol]["selectable"]:
        e.append("exit.setup_failure_policy must be a selectable predefined policy")
    elif XP.POLICIES[pol]["status"] == "CANDIDATE_UNTESTED":
        b.append("exit policy %s is an untested candidate (simulator/paper only)" % pol)
    p["exit"] = dict(LOCKED_EXIT, setup_failure_policy=pol, policies_version=XP.VERSION)

    mode = re_.get("mode", "OFF")
    r = {"mode": mode}
    if not isinstance(mode, str) or mode not in REENTRY_MODES:
        e.append("reentry.mode must be OFF or FRESH_SETUP_V1")
    elif mode == "FRESH_SETUP_V1":
        cd, ep = re_.get("cooldown_minutes"), re_.get("max_episodes_per_symbol_day")
        if not isinstance(cd, int) or isinstance(cd, bool) or not 5 <= cd <= 120:
            e.append("reentry.cooldown_minutes must be a whole number in [5, 120]")
        if not isinstance(ep, int) or isinstance(ep, bool) or not 1 <= ep <= 3:
            e.append("reentry.max_episodes_per_symbol_day must be 1..3")
        r.update(cooldown_minutes=cd, max_episodes_per_symbol_day=ep, **LOCKED_REENTRY)
        b.append("re-entry policy FRESH_SETUP_V1 is untested (evaluate the existing TR60 re-entry pair first)")
    p["reentry"] = r

    f = {"product": "DELIVERY", "tariff": F.TARIFF_ID, "tariff_source": F.TARIFF["source"],
         "tariff_read_on": F.TARIFF["read_on"], "owner_reported": F.OWNER_REPORTED}
    bm = fe.get("brokerage_mode", "OFFICIAL")
    if not isinstance(bm, str) or bm not in ("OFFICIAL", "CUSTOM"):
        e.append("fees.brokerage_mode must be OFFICIAL or CUSTOM")
    f["brokerage_mode"] = bm
    if bm == "CUSTOM":
        cu = fe.get("custom") or {}
        e += ["fees." + x for x in F.custom_brokerage_problems(cu)]
        f["custom"] = {k: cu.get(k) for k in ("brokerage_pct", "basis", "min_inr", "cap_inr")} \
            if isinstance(cu, dict) else None
        b.append("custom brokerage is a sensitivity only; it is not a trade authorization")
    sl = fe.get("slippage_pct", 0.05)
    if not _pos(sl, zero=True) or sl > 2:
        e.append("fees.slippage_pct must be a percent in [0, 2]")
    f["slippage_pct"] = sl
    b.append("tariff items unresolved: " + ", ".join(F.UNRESOLVED))
    b.append("account brokerage plan not verified against the official schedule (Upstox Plus lists up to Rs 30/order)")
    p["fees"] = f
    b.append("a proposal is never activated from this form; activation needs a separate approval")
    return (None if e else p), e, b


def proposal_hash(p):
    return hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()[:16]


def size(price, stop, cash_inr, risk_inr, fees_fn, slippage_pct, entry_fn):
    """Largest whole q with q*price + entry fees <= cash and (when risk_inr is set) q*|price-stop| + slippage +
    round-trip fees at the stop <= risk_inr. Returns {'qty', 'binding'}; qty 0 means skip."""
    if not (_pos(price) and _pos(stop) and _pos(cash_inr)) or stop >= price or cash_inr > MAX_INR \
            or (risk_inr is not None and not _pos(risk_inr)) or not _pos(slippage_pct, zero=True):
        return {"qty": 0, "binding": "INVALID_INPUT"}
    exit_px = stop * (1 - slippage_pct / 100)

    def cash_ok(q):
        return q * price + entry_fn(q, price) <= cash_inr

    def risk_ok(q):
        if risk_inr is None:
            return True
        est = fees_fn(q, price, exit_px)
        return "error" not in est and q * (price - stop) + q * stop * slippage_pct / 100 + est["total"] <= risk_inr

    def largest(ok, hi):                 # charges grow with qty, so each test is monotone: binary search
        lo = 0
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if ok(mid) else (lo, mid - 1)
        return lo

    probe = fees_fn(1, price, exit_px)
    if "error" in probe:
        return {"qty": 0, "binding": "FEES_UNAVAILABLE: " + probe["error"]}
    qc = largest(cash_ok, min(MAX_QTY, int(cash_inr // price)))
    qr = largest(risk_ok, qc) if risk_inr is not None else qc
    binding = "RISK" if qr < qc else "CASH"
    if qr < 1:
        return {"qty": 0, "binding": "SKIP_" + binding}
    return {"qty": qr, "binding": binding, "fees": fees_fn(qr, price, exit_px)}


def preview(p, price, stop):
    """Estimate fees and quantity for an example price/stop. Never trades, never saves."""
    c, f = p["capital"], p["fees"]
    custom = f.get("custom") if f["brokerage_mode"] == "CUSTOM" else None
    cash = (c["allocation_inr"] or 0) - (c["fee_reserve_inr"] or 0)
    out = {"price": price, "stop": stop, "cash_for_trade": cash}
    for name, cu in (("official", None), ("custom_sensitivity", custom)):
        if name == "custom_sensitivity" and cu is None:
            continue
        for prod in ("DELIVERY", "INTRADAY"):
            fn = lambda q, e, x, prod=prod, cu=cu: F.estimate(prod, q, e, x, custom=cu)
            en = lambda q, e, prod=prod, cu=cu: F.entry_cost(prod, q, e, custom=cu)
            out["%s_%s" % (name, prod.lower())] = size(price, stop, cash, c["per_trade_risk_inr"], fn,
                                                       f["slippage_pct"], en) if cash > 0 else {"qty": 0,
                                                                                               "binding": "NO_ALLOCATION"}
    return out


class ProposalStore:
    def __init__(self, path):
        self.path = Path(path)
        self.history = self.path.with_name(self.path.stem + "_history.jsonl")

    def load(self):
        if not self.path.exists():
            return None, [], []
        try:
            raw = json.loads(self.path.read_text())
        except ValueError as ex:
            return None, ["saved proposal unreadable: %s" % ex], []
        if not isinstance(raw, dict) or raw.get("status") != "PROPOSED_NOT_ACTIVE":
            return None, ["saved proposal malformed (expected status PROPOSED_NOT_ACTIVE)"], []
        return validate(raw.get("proposal"))

    def save(self, raw):
        p, errors, blockers = validate(raw)
        if errors:
            return None, errors, blockers
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"status": "PROPOSED_NOT_ACTIVE", "proposal": p}, indent=1, sort_keys=True))
        os.replace(tmp, self.path)
        with self.history.open("a") as fh:
            fh.write(json.dumps({"saved_utc": utc(), "proposal_hash": proposal_hash(p), "proposal": p}) + "\n")
        return p, [], blockers
