"""Broker API service: PLACEHOLDER boilerplate for Axis Direct and Upstox.

STATUS: NOT IMPLEMENTED. No provider call is made anywhere in this file.
  * Axis Direct API eligibility, cost and endpoints are unverified; Upstox rate limits, market-data
    permissions and terms are unverified. Verify the current provider documentation before wiring
    anything. Nothing below claims a real endpoint, field name or price.
  * rules.json has governance.broker_execution = false. Execution stays disabled until the
    comparable-session and walk-forward gates are met and regulatory review is done.

What IS implemented, so the real adapters can be dropped in safely later:
  * a provider-independent adapter interface (BrokerAdapter),
  * input validation, an idempotency key (a duplicate request returns the first result, never a second order),
  * a kill switch and an execution-enabled flag that both default to refusing,
  * a ``dry_run`` default, so even with execution enabled an order is only logged unless explicitly sent.

An AI model must never call these functions. Orders come from deterministic rules plus explicit
user authorization only.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("broker_api_service")

SUPPORTED_BROKERS = ("axis_direct", "upstox")
SIDES = ("BUY", "SELL")


class BrokerError(Exception):
    pass


class BrokerDisabledError(BrokerError):
    """Raised when execution is switched off or the kill switch is on."""


@dataclass
class ServiceState:
    execution_enabled: bool = False       # governance.broker_execution; must be flipped deliberately
    kill_switch: bool = False
    dry_run: bool = True                  # even when enabled, orders are only logged until this is False
    seen: dict[str, dict[str, Any]] = field(default_factory=dict)  # idempotency key -> first result


STATE = ServiceState()


class BrokerAdapter(ABC):
    """Provider-independent contract. Implement once per broker after reading its current docs."""
    name = "base"

    @abstractmethod
    async def place_order(self, symbol: str, qty: int, price: float, side: str, client_order_id: str) -> dict[str, Any]: ...

    @abstractmethod
    async def modify_stop_loss(self, order_id: str, new_price: float) -> dict[str, Any]: ...

    @abstractmethod
    async def fetch_positions(self) -> list[dict[str, Any]]: ...


class AxisDirectAdapter(BrokerAdapter):
    name = "axis_direct"

    async def place_order(self, symbol, qty, price, side, client_order_id):
        raise NotImplementedError("Axis Direct order API: verify eligibility, endpoint and auth in current provider docs.")

    async def modify_stop_loss(self, order_id, new_price):
        raise NotImplementedError("Axis Direct modify-order API: verify in current provider docs.")

    async def fetch_positions(self):
        raise NotImplementedError("Axis Direct positions API: verify in current provider docs.")


class UpstoxAdapter(BrokerAdapter):
    name = "upstox"

    async def place_order(self, symbol, qty, price, side, client_order_id):
        raise NotImplementedError("Upstox order API: verify auth/token renewal, rate limits and terms in current provider docs.")

    async def modify_stop_loss(self, order_id, new_price):
        raise NotImplementedError("Upstox modify-order API: verify in current provider docs.")

    async def fetch_positions(self):
        raise NotImplementedError("Upstox positions API: verify in current provider docs.")


_ADAPTERS: dict[str, BrokerAdapter] = {"axis_direct": AxisDirectAdapter(), "upstox": UpstoxAdapter()}


def _adapter(broker: str) -> BrokerAdapter:
    if broker not in _ADAPTERS:
        raise BrokerError(f"Unsupported broker {broker!r}; expected one of {SUPPORTED_BROKERS}")
    return _ADAPTERS[broker]


def _guard() -> None:
    if STATE.kill_switch:
        raise BrokerDisabledError("Kill switch is ON; all broker calls are refused.")
    if not STATE.execution_enabled:
        raise BrokerDisabledError("Broker execution is disabled (governance.broker_execution is false).")


def idempotency_key(broker: str, symbol: str, qty: int, price: float, side: str, signal_id: str = "") -> str:
    raw = json.dumps([broker, symbol, qty, round(float(price), 4), side, signal_id], separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


async def placeOrder(symbol: str, qty: int, price: float, side: str, broker: str = "axis_direct", *, signal_id: str = "") -> dict[str, Any]:
    """Place a limit order. Validates, de-duplicates, honours kill switch and dry-run. Never infers a fill."""
    symbol = str(symbol).strip().upper()
    side = str(side).strip().upper()
    if not symbol or side not in SIDES:
        raise BrokerError("symbol is required and side must be BUY or SELL")
    if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
        raise BrokerError("qty must be a positive whole number")
    if not isinstance(price, (int, float)) or isinstance(price, bool) or not price > 0:
        raise BrokerError("price must be a positive number")
    key = idempotency_key(broker, symbol, qty, price, side, signal_id)
    if key in STATE.seen:
        return {**STATE.seen[key], "duplicate_suppressed": True}
    _guard()
    adapter = _adapter(broker)
    if STATE.dry_run:
        result = {"status": "DRY_RUN", "broker": broker, "symbol": symbol, "qty": qty, "price": price, "side": side,
                  "client_order_id": key, "submitted": False, "note": "Logged only. No order was sent and no fill is implied."}
    else:
        result = {"status": "SUBMITTED_UNCONFIRMED", "client_order_id": key, **await adapter.place_order(symbol, qty, price, side, key)}
        # An accepted request is NOT a fill: reconcile against the broker order book before updating any position.
    STATE.seen[key] = result
    log.info("placeOrder %s", result)
    return result


async def modifyStopLoss(orderId: str, newPrice: float, broker: str = "axis_direct") -> dict[str, Any]:
    if not str(orderId).strip():
        raise BrokerError("orderId is required")
    if not isinstance(newPrice, (int, float)) or isinstance(newPrice, bool) or not newPrice > 0:
        raise BrokerError("newPrice must be a positive number")
    _guard()
    adapter = _adapter(broker)
    if STATE.dry_run:
        return {"status": "DRY_RUN", "broker": broker, "order_id": orderId, "new_stop": newPrice, "submitted": False}
    return await adapter.modify_stop_loss(str(orderId), float(newPrice))


async def fetchPositions(broker: str = "upstox") -> list[dict[str, Any]]:
    """Read-only. Still gated by the kill switch; allowed while execution is disabled only once an adapter exists."""
    if STATE.kill_switch:
        raise BrokerDisabledError("Kill switch is ON; all broker calls are refused.")
    return await _adapter(broker).fetch_positions()


# snake_case aliases for Python callers
place_order, modify_stop_loss, fetch_positions = placeOrder, modifyStopLoss, fetchPositions

if __name__ == "__main__":  # smoke test: everything refuses by default
    async def _demo():
        for call in (placeOrder("TEST", 1, 100.0, "BUY"), fetchPositions()):
            try:
                await call
            except (BrokerError, NotImplementedError) as e:
                print(type(e).__name__, "-", e)
    asyncio.run(_demo())
