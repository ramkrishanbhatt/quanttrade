"""Live pilot limits and the user's authorization. No defaults: every limit is an explicit, user-chosen number.

`LivePolicy` holds the limits; its hash binds a `LiveAuthorization` (written by the user, never by code) to exactly
those limits. Changing any limit changes the hash and voids the authorization.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

LOSS_ACTIONS = {"BLOCK_ENTRIES": 1, "CANCEL_PENDING_ENTRIES": 2, "REQUEST_EXITS": 3}   # kill-switch level applied


@dataclass(frozen=True)
class LivePolicy:
    stage: int                        # 2 = one-share connectivity test, 3 = limited strategy pilot
    total_budget_inr: float           # cash funded for the pilot; never exceeded by deployed notional
    max_deployed_inr: float           # sum of open entry notional (confirmed fills + working entry orders)
    max_order_notional_inr: float
    max_symbol_notional_inr: float
    max_open_positions: int
    max_entries_per_day: int
    daily_loss_stop_inr: float        # realised + marked loss today at which entries stop for the day
    cumulative_loss_stop_inr: float   # pilot loss at which entries stop until the user resets the pilot
    max_spread_pct: float             # (ask - bid) / mid * 100
    max_slippage_pct: float           # limit price collar vs touch (entry above ask / exit below bid)
    max_quote_age_s: float
    loss_stop_action: str             # what reaching a loss stop does beyond blocking entries (LOSS_ACTIONS)
    allowed_symbols: tuple = field(default_factory=tuple)   # empty = any NSE cash equity the strategy selects
    product: str = "DELIVERY"         # cash delivery only: no leverage, no intraday product, no shorts
    long_only: bool = True

    def problems(self):
        p = []
        money = (self.total_budget_inr, self.max_deployed_inr, self.max_order_notional_inr, self.max_symbol_notional_inr,
                 self.daily_loss_stop_inr, self.cumulative_loss_stop_inr)
        if any(not isinstance(v, (int, float)) or v <= 0 for v in money):
            p.append("every money limit must be a positive number")
        elif not (self.max_order_notional_inr <= self.max_symbol_notional_inr <= self.max_deployed_inr
                  <= self.total_budget_inr):
            p.append("need order <= symbol <= deployed <= budget")
        elif self.cumulative_loss_stop_inr > self.total_budget_inr or self.daily_loss_stop_inr > self.cumulative_loss_stop_inr:
            p.append("need daily loss stop <= cumulative loss stop <= budget")
        if self.stage not in (2, 3):
            p.append("stage must be 2 or 3 (stage 4 unattended operation needs a separate design and approval)")
        if self.stage == 2 and (self.max_open_positions != 1 or self.max_entries_per_day != 1 or len(self.allowed_symbols) != 1):
            p.append("stage 2 allows exactly one symbol, one open position and one entry per day")
        if self.max_open_positions < 1 or self.max_entries_per_day < 1:
            p.append("position and entry counts must be >= 1")
        if not (0 < self.max_spread_pct <= 2 and 0 < self.max_slippage_pct <= 2 and 0 < self.max_quote_age_s <= 30):
            p.append("spread/slippage must be in (0, 2] % and quote age in (0, 30] s")
        if self.loss_stop_action not in LOSS_ACTIONS:
            p.append("loss_stop_action must be one of %s" % ", ".join(LOSS_ACTIONS))
        if self.product != "DELIVERY" or not self.long_only:
            p.append("only long cash DELIVERY is allowed in this pilot")
        return p

    def hash(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class LiveAuthorization:
    """Written by the user (JSON file). `expires_ist` bounds new entries; exits of existing live positions stay
    allowed after expiry while the record exists (reducing exposure is the safe direction). Deleting the file revokes
    everything: then no order of any kind is sent and open positions are handled manually at the broker."""
    policy_hash: str
    stage: int
    approved_by: str
    approved_ist: str
    expires_ist: str

    @classmethod
    def load(cls, path):
        p = Path(path)
        if not p.exists():
            return None
        d = json.loads(p.read_text())
        return cls(**{k: d[k] for k in ("policy_hash", "stage", "approved_by", "approved_ist", "expires_ist")})

    def matches(self, policy):
        return self.policy_hash == policy.hash() and self.stage == policy.stage

    def entries_allowed(self, policy, now):
        return self.matches(policy) and now < datetime.fromisoformat(self.expires_ist)


def whole_shares(price, cap_inr):
    """Integer shares within a notional cap. 0 when one share costs more than the cap (skip, never round up)."""
    if not price or price <= 0 or cap_inr <= 0:
        return 0
    return int(math.floor(cap_inr / price + 1e-9))


def tick_floor(px, tick):
    """No default tick: each instrument's tick comes from the broker's instrument master (it varies, e.g. 0.01)."""
    return round(math.floor(px / tick + 1e-9) * tick, 4)


def tick_ceil(px, tick):
    return round(math.ceil(px / tick - 1e-9) * tick, 4)


def on_tick(px, tick):
    return abs(round(px / tick) * tick - px) < 1e-6
