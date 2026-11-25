"""Broker interface and an offline simulator with failure injection. The simulator never touches a network.

A real adapter implements `Broker`. Contract the order manager relies on:
* `place` returns the broker order id, raises `BrokerReject` when the broker refused the order, `BrokerAuthError`
  when the session is invalid (order not accepted), and `BrokerTimeout` when the outcome is UNKNOWN (the order may
  or may not exist; the caller must reconcile before any retry).
* `orders()` / `trades()` are the broker's books for today; trade ids are unique and are the only source of
  executed quantity and price.
* Market orders are not used: NSE does not permit algo orders of type market (NSE/MSD/67753, 8.1.1.12).
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field


class BrokerTimeout(Exception):
    """Outcome unknown: the request may have reached the broker."""


class BrokerAuthError(Exception):
    """Session missing or expired; the request was not accepted."""


class BrokerReject(Exception):
    """The broker or exchange refused the order."""


@dataclass
class OrderStatus:
    broker_order_id: str
    client_ref: str
    symbol: str
    side: str
    qty: int
    limit_price: float
    status: str               # OPEN | PARTIAL | FILLED | CANCELLED | REJECTED
    filled_qty: int = 0
    seq: int = 0              # broker update sequence; older updates are ignored
    reason: str = ""


@dataclass
class Trade:
    trade_id: str
    broker_order_id: str
    client_ref: str
    symbol: str
    side: str
    qty: int
    price: float
    fees: float = 0.0
    ts: str = ""


class Broker:
    def place(self, client_ref, symbol, side, qty, limit_price, product):
        raise NotImplementedError

    def cancel(self, broker_order_id):
        raise NotImplementedError

    def orders(self):
        raise NotImplementedError

    def trades(self):
        raise NotImplementedError

    def positions(self):
        """{symbol: net quantity} including holdings, as the broker reports them."""
        raise NotImplementedError

    def auth_ok(self):
        raise NotImplementedError


@dataclass
class SimBroker(Broker):
    """Deterministic simulator. Failure modes are queued with `fail_next(mode)`:
    'timeout_after_accept' (order exists, caller sees a timeout), 'timeout_before_accept' (no order, timeout),
    'reject', 'auth'. Fills happen only when the test calls `fill()`; `cancel` can race with a later fill."""
    holdings: dict = field(default_factory=dict)
    fee_per_fill: float = 0.0
    calls: list = field(default_factory=list)
    _orders: dict = field(default_factory=dict)
    _trades: list = field(default_factory=list)
    _fail: list = field(default_factory=list)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1001))
    _tids: itertools.count = field(default_factory=lambda: itertools.count(1))
    authenticated: bool = True
    reachable: bool = True

    def fail_next(self, mode):
        self._fail.append(mode)

    def _net(self):
        if not self.reachable:
            raise BrokerTimeout("simulated network loss")

    def place(self, client_ref, symbol, side, qty, limit_price, product):
        self.calls.append(("place", client_ref, symbol, side, qty, limit_price, product))
        mode = self._fail.pop(0) if self._fail else None
        self._net()
        if mode == "auth" or not self.authenticated:
            raise BrokerAuthError("session expired")
        if not isinstance(qty, int) or qty < 1:
            raise BrokerReject("quantity must be a positive whole number")
        if mode == "timeout_before_accept":
            raise BrokerTimeout("timed out before the broker received the order")
        oid = str(next(self._ids))
        if mode == "reject":
            self._orders[oid] = OrderStatus(oid, client_ref, symbol, side, qty, limit_price, "REJECTED", seq=1,
                                            reason="RMS: rejected")
            raise BrokerReject("RMS: rejected")
        self._orders[oid] = OrderStatus(oid, client_ref, symbol, side, qty, limit_price, "OPEN", seq=1)
        if mode == "timeout_after_accept":
            raise BrokerTimeout("timed out after the broker accepted the order")
        return oid

    def fill(self, oid, qty, price=None, late=False):
        """Exchange fill. `late=True` fills even a CANCELLED order (cancel/fill race)."""
        o = self._orders[oid]
        if o.status in ("REJECTED", "FILLED") or (o.status == "CANCELLED" and not late):
            raise AssertionError("cannot fill %s order" % o.status)
        qty = min(qty, o.qty - o.filled_qty)
        o.filled_qty += qty
        o.seq += 1
        if o.status != "CANCELLED":
            o.status = "FILLED" if o.filled_qty == o.qty else "PARTIAL"
        sign = 1 if o.side == "BUY" else -1
        self.holdings[o.symbol] = self.holdings.get(o.symbol, 0) + sign * qty
        t = Trade("T%d" % next(self._tids), oid, o.client_ref, o.symbol, o.side, qty,
                  o.limit_price if price is None else price, self.fee_per_fill)
        self._trades.append(t)
        return t

    def cancel(self, oid):
        self.calls.append(("cancel", oid))
        self._net()
        o = self._orders[oid]
        if o.status in ("FILLED", "REJECTED", "CANCELLED"):
            raise BrokerReject("order already %s" % o.status)
        o.status, o.seq = "CANCELLED", o.seq + 1
        return o

    def orders(self):
        self._net()
        return [OrderStatus(**vars(o)) for o in self._orders.values()]

    def trades(self):
        self._net()
        return list(self._trades)

    def positions(self):
        self._net()
        return {k: v for k, v in self.holdings.items() if v}

    def auth_ok(self):
        return self.authenticated and self.reachable
