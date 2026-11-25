"""Pilot settings saved from the console. Validated on every save AND every load (a hand-edited file gets the same
checks); the order manager only ever sees a `LivePolicy` built from validated settings.

Locked: NSE, cash segment, DELIVERY, margin off, shorts off. Order types and validity are limited to what the
broker's documentation verifies. Mode LIVE is refused while any live blocker remains; saving settings never
creates the live authorization (only the user writes that file).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .ledger import utc
from .policy import LOSS_ACTIONS, LivePolicy

LOCKED = {"exchange": "NSE", "segment": "CASH", "product": "DELIVERY", "margin": False, "short_selling": False,
          "entry_approval": "MANUAL"}
# the subset both brokers document (checked 4 Nov 2026): Axis orderType RL / Upstox LIMIT, validity DAY.
# Upstox also documents SL and IOC; they stay off until a broker-side stop is designed and tested.
VERIFIED_ORDER_TYPES = {"LIMIT": "Axis RL / Upstox LIMIT (documented)"}
VERIFIED_VALIDITY = {"DAY": "Axis / Upstox DAY (documented)"}
MODES = ("PAPER_SIM", "LIVE")
MONEY = ("total_budget_inr", "max_deployed_inr", "max_order_notional_inr", "max_symbol_notional_inr",
         "daily_loss_stop_inr", "cumulative_loss_stop_inr", "max_spread_pct", "max_slippage_pct", "max_quote_age_s")
COUNTS = ("stage", "max_open_positions", "max_entries_per_day")
FIELDS = set(MONEY) | set(COUNTS) | set(LOCKED) | {"mode", "loss_stop_action", "allowed_symbols", "order_type",
                                                    "validity"}

# Per-broker blockers until the work in docs/live_pilot/ is done. Live is refused while any applies.
LIVE_BLOCKERS = {
    "SIMULATOR": ("the selected broker is the offline simulator",),
    "UPSTOX_SANDBOX": ("the Upstox sandbox only accepts test orders; it cannot trade live",),
    "UPSTOX_LIVE": ("this console connects to Upstox read-only: order placement is disabled in code",
                    "static IP not registered with Upstox (order APIs reject unregistered IPs)",
                    "Upstox adapter not yet verified (sandbox order checks and Stage 0 position formula)"),
    "AXIS": ("Axis RAPID API keys not issued; adapter not built", "static IP not registered with Axis",
             "Axis has not confirmed stop-loss order types, order statuses or orderRefId lookup"),
}


def validate(raw, live_blockers=()):
    """Returns (settings, errors). Settings are normalised; nothing is filled in silently."""
    e, s = [], {}
    if not isinstance(raw, dict):
        return None, ["settings must be a JSON object"]
    for k in sorted(set(raw) - FIELDS):
        e.append("unknown setting %s" % k)
    for k, v in LOCKED.items():
        if k in raw and raw[k] != v:
            e.append("%s is locked to %s in this pilot" % (k, v))
        s[k] = v
    mode = raw.get("mode", "PAPER_SIM")
    if mode not in MODES:
        e.append("mode must be PAPER_SIM or LIVE")
    elif mode == "LIVE" and live_blockers:
        e.append("LIVE cannot be selected: " + "; ".join(live_blockers))
    s["mode"] = mode
    for k in MONEY:
        v = raw.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            e.append("%s is required (a number)" % k)
        else:
            s[k] = float(v)
    for k in COUNTS:
        v = raw.get(k)
        if isinstance(v, bool) or not isinstance(v, int):
            e.append("%s is required (a whole number)" % k)
        else:
            s[k] = v
    if raw.get("loss_stop_action") not in LOSS_ACTIONS:
        e.append("loss_stop_action is required: one of %s" % ", ".join(LOSS_ACTIONS))
    s["loss_stop_action"] = raw.get("loss_stop_action")
    if raw.get("order_type", "LIMIT") not in VERIFIED_ORDER_TYPES:
        e.append("order type not verified with the broker; allowed: %s" % ", ".join(VERIFIED_ORDER_TYPES))
    if raw.get("validity", "DAY") not in VERIFIED_VALIDITY:
        e.append("validity not verified with the broker; allowed: %s" % ", ".join(VERIFIED_VALIDITY))
    s["order_type"], s["validity"] = raw.get("order_type", "LIMIT"), raw.get("validity", "DAY")
    syms = raw.get("allowed_symbols", [])
    if not isinstance(syms, list) or not all(isinstance(x, str) and x.strip() for x in syms):
        e.append("allowed_symbols must be a list of NSE symbols")
        syms = []
    s["allowed_symbols"] = sorted({x.strip().upper() for x in syms})
    if not e:
        e += to_policy(s).problems()
    return (None if e else s), e


def to_policy(s):
    return LivePolicy(stage=s["stage"], total_budget_inr=s["total_budget_inr"], max_deployed_inr=s["max_deployed_inr"],
                      max_order_notional_inr=s["max_order_notional_inr"],
                      max_symbol_notional_inr=s["max_symbol_notional_inr"], max_open_positions=s["max_open_positions"],
                      max_entries_per_day=s["max_entries_per_day"], daily_loss_stop_inr=s["daily_loss_stop_inr"],
                      cumulative_loss_stop_inr=s["cumulative_loss_stop_inr"], max_spread_pct=s["max_spread_pct"],
                      max_slippage_pct=s["max_slippage_pct"], max_quote_age_s=s["max_quote_age_s"],
                      loss_stop_action=s["loss_stop_action"], allowed_symbols=tuple(s["allowed_symbols"]),
                      product=LOCKED["product"], long_only=True)


class SettingsStore:
    def __init__(self, path):
        self.path = Path(path)
        self.history = self.path.with_name(self.path.stem + "_history.jsonl")

    def load(self, live_blockers=()):
        """(settings, errors); (None, []) when nothing was saved yet."""
        if not self.path.exists():
            return None, []
        try:
            raw = json.loads(self.path.read_text())
        except ValueError as ex:
            return None, ["saved settings unreadable: %s" % ex]
        return validate(raw, live_blockers)

    def save(self, raw, live_blockers=()):
        s, errors = validate(raw, live_blockers)
        if errors:
            return None, errors
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=1, sort_keys=True))
        os.replace(tmp, self.path)
        with self.history.open("a") as f:
            f.write(json.dumps({"saved_utc": utc(), "policy_hash": to_policy(s).hash(), "settings": s}) + "\n")
        return s, []
