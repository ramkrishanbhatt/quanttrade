"""Partial-exit leg ledger for experiment C (NOT ACTIVATED; research module, deliberately outside qtn/ and not
imported by the engine).

Contract: entry price, original quantity, initial stop and R are frozen at construction. Each exit leg is immutable,
keyed by an event id (duplicates and restart replays return the existing leg), sized by deterministic floor
rounding of the ORIGINAL quantity and capped at the remaining quantity; zero-size legs are recorded and disclosed.
Only closed legs are booked; the runner stays live until the remainder is closed, after which later prices cannot
change booked results. Entry fees are allocated pro rata by leg quantity (the closing leg takes the remainder so the
total is exact); exit fees are per leg. Stops only move in the risk-reducing direction and a moved stop is never
tested against bars that began before the move. Gaps through the stop fill at the bar open; a bar touching stop and
target is AMBIGUOUS and resolved stop-first. Breakeven is not riskless: slippage and fees can still produce a loss.
Lifecycle: status is OPEN / PARTIAL / PENDING_EXIT / CLOSED; the parent closes only at zero remaining quantity, a
zero-size leg never closes it, and an exit attempt without a quote stays an explicit pending exit (also across a
restart) until a quote books it. Re-entry after a full close is a new LegBook with its own id, linked by
previous_position_id and lifecycle_seq; the closed parent is never reopened.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from types import MappingProxyType


def _t(s):
    return datetime.fromisoformat(s)


class LegBook:
    __slots__ = ("_frozen", "_legs", "_events", "stop", "stop_since")

    def __init__(self, position_id, side, entry_price, quantity, initial_stop, entry_time, fee_rate=0.0,
                 previous_position_id=None, lifecycle_seq=1):
        if side not in ("long", "short"):
            raise ValueError("side must be long or short")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise ValueError("quantity must be a positive integer")
        s = 1 if side == "long" else -1
        if not s * (entry_price - initial_stop) > 0:
            raise ValueError("initial stop must be on the risk side of entry")
        object.__setattr__(self, "_frozen", MappingProxyType({
            "position_id": position_id, "side": side, "entry_price": float(entry_price), "quantity": quantity,
            "initial_stop": float(initial_stop), "entry_time": entry_time, "fee_rate": float(fee_rate),
            "r_per_share": abs(float(entry_price) - float(initial_stop)),
            "previous_position_id": previous_position_id, "lifecycle_seq": lifecycle_seq}))
        object.__setattr__(self, "_legs", [])
        object.__setattr__(self, "_events", {})
        object.__setattr__(self, "stop", float(initial_stop))
        object.__setattr__(self, "stop_since", entry_time)

    def __getattr__(self, k):
        try:
            return self._frozen[k]
        except KeyError:
            raise AttributeError(k)

    def __setattr__(self, k, v):
        raise AttributeError("LegBook fields are frozen; use book_leg/move_stop")

    @property
    def sign(self):
        return 1 if self.side == "long" else -1

    @property
    def legs(self):
        return tuple(self._legs)

    @property
    def remaining(self):
        return self.quantity - sum(l["quantity"] for l in self._legs if l["status"] == "BOOKED")

    @property
    def closed(self):
        return self.remaining == 0

    @property
    def pending_exits(self):
        """Exit attempts without a quote whose event has not been booked since."""
        return tuple(l for l in self._legs if l["status"] == "PENDING_QUOTE" and l["event_id"] not in self._events)

    @property
    def status(self):
        if self.closed:
            return "CLOSED"
        if self.pending_exits:
            return "PENDING_EXIT"
        return "PARTIAL" if self.remaining < self.quantity else "OPEN"

    def reenter(self, position_id, entry_price, quantity, initial_stop, entry_time):
        """New linked lifecycle after a full close; this book is left untouched."""
        if not self.closed:
            raise ValueError("re-entry needs the parent fully closed (status %s)" % self.status)
        if position_id == self.position_id:
            raise ValueError("re-entry needs its own position id")
        if _t(entry_time) <= _t(self._last_time()):
            raise ValueError("re-entry %s not after the last exit %s" % (entry_time, self._last_time()))
        return LegBook(position_id, self.side, entry_price, quantity, initial_stop, entry_time, self.fee_rate,
                       previous_position_id=self.position_id, lifecycle_seq=self.lifecycle_seq + 1)

    def _last_time(self):
        times = [l["time"] for l in self._legs if l["status"] != "PENDING_QUOTE"]
        return max(times, key=_t) if times else self.entry_time

    def book_leg(self, event_id, kind, fraction, price, time):
        """fraction of the ORIGINAL quantity, or None to close the remainder. price None = no exit quote."""
        if event_id in self._events:
            return self._legs[self._events[event_id]]
        if self.closed:
            raise ValueError("position already fully closed")
        if _t(time) < _t(self._last_time()):
            raise ValueError("non-causal leg time %s before %s" % (time, self._last_time()))
        if price is None:
            leg = MappingProxyType({"event_id": event_id, "kind": kind, "status": "PENDING_QUOTE", "quantity": 0,
                                    "price": None, "time": time, "entry_fee": 0.0, "exit_fee": 0.0, "pnl": 0.0})
            self._legs.append(leg)          # disclosed attempt; event id stays open so a later quote can book it
            return leg
        rem = self.remaining
        q = rem if fraction is None else min(rem, math.floor(self.quantity * fraction))
        closing = q == rem
        entry_total = self.entry_price * self.quantity * self.fee_rate
        allocated = sum(l["entry_fee"] for l in self._legs)
        entry_fee = entry_total - allocated if closing else entry_total * q / self.quantity
        exit_fee = price * q * self.fee_rate
        leg = MappingProxyType({
            "event_id": event_id, "kind": kind, "status": "BOOKED" if q else "ZERO_SIZE", "quantity": q,
            "price": float(price), "time": time, "entry_fee": entry_fee, "exit_fee": exit_fee,
            "pnl": self.sign * (price - self.entry_price) * q - entry_fee - exit_fee})
        self._events[event_id] = len(self._legs)
        self._legs.append(leg)
        return leg

    def booked_pnl(self):
        return sum(l["pnl"] for l in self._legs)

    def booked_return_pct(self):
        return 100 * self.booked_pnl() / (self.entry_price * self.quantity)

    def unrealised_pnl(self, ltp):
        return 0.0 if self.closed else self.sign * (ltp - self.entry_price) * self.remaining

    def move_stop(self, new_stop, time):
        if self.sign * (new_stop - self.stop) < 0:
            raise ValueError("stops only move in the risk-reducing direction")
        if _t(time) < _t(self.stop_since):
            raise ValueError("non-causal stop move")
        object.__setattr__(self, "stop", float(new_stop))
        object.__setattr__(self, "stop_since", time)

    def stop_hit(self, bar_start, low, high, open_, target=None):
        """Observed stop touch on a bar that STARTED at/after the current stop took effect, else None."""
        if _t(bar_start) < _t(self.stop_since):
            return None
        s, stop = self.sign, self.stop
        if s * (open_ - stop) <= 0:
            return {"price": float(open_), "basis": "GAP THROUGH STOP - OPEN", "ambiguous": False, "time": bar_start}
        touched = low <= stop if s == 1 else high >= stop
        if not touched:
            return None
        amb = target is not None and (high >= target if s == 1 else low <= target)
        return {"price": stop, "basis": "TOUCH AT STOP - NOT A FILL", "ambiguous": amb, "time": bar_start}

    def to_json(self):
        return json.dumps({"frozen": dict(self._frozen), "legs": [dict(l) for l in self._legs],
                           "stop": self.stop, "stop_since": self.stop_since}, sort_keys=True)

    @classmethod
    def from_json(cls, s):
        d = json.loads(s)
        f = d["frozen"]
        b = cls(f["position_id"], f["side"], f["entry_price"], f["quantity"], f["initial_stop"], f["entry_time"],
                f["fee_rate"], f.get("previous_position_id"), f.get("lifecycle_seq", 1))
        for leg in d["legs"]:
            if leg["status"] != "PENDING_QUOTE":   # a pending exit stays open after a restart, as in book_leg
                b._events[leg["event_id"]] = len(b._legs)
            b._legs.append(MappingProxyType(leg))
        object.__setattr__(b, "stop", d["stop"])
        object.__setattr__(b, "stop_since", d["stop_since"])
        return b
