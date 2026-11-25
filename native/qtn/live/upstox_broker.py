"""Upstox order adapter implementing `broker.Broker`. Order placement is OFF unless constructed with
`allow_orders=True`, which nothing in this repository does (the console builds it read-only).

Endpoints and fields are from Upstox's API documentation, checked 4 Nov 2026:
* place  POST https://api-hft.upstox.com/v3/order/place   (sandbox enabled; tag <= 40 chars; product D;
  order_type LIMIT; market orders are blocked for API users)
* cancel DELETE https://api-hft.upstox.com/v3/order/cancel?order_id=   (sandbox enabled)
* order book GET /v2/order/retrieve-all; history GET /v2/order/history?tag= (all orders sharing a tag)
* trades GET /v2/order/trades/get-trades-for-day (one row per partial execution, unique trade_id)
* positions GET /v2/portfolio/short-term-positions; holdings GET /v2/portfolio/long-term-holdings
Place/modify/cancel need a registered static IP (UDAPI1154 otherwise); reads do not. The sandbox supports only
place/modify/cancel, so fills and reconciliation cannot be verified there.

Upstox gives no update sequence; `seq` is derived so that more filled quantity or a later lifecycle stage is
always newer. An unrecognised order status makes the books untrusted (raised as `BrokerTimeout`, which blocks entries
through reconciliation) rather than being guessed.
"""
from __future__ import annotations

import json
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .broker import Broker, BrokerAuthError, BrokerReject, BrokerTimeout, OrderStatus, Trade

HFT = "https://api-hft.upstox.com"
API = "https://api.upstox.com"

# Upstox order status appendix -> (our status, stage rank). Rank orders the lifecycle for `seq`.
STATUS = {
    "put order req received": ("OPEN", 1), "validation pending": ("OPEN", 1), "open pending": ("OPEN", 1),
    "after market order req received": ("OPEN", 1), "trigger pending": ("OPEN", 2), "open": ("OPEN", 2),
    "modify pending": ("OPEN", 2), "modify validation pending": ("OPEN", 2), "modified": ("OPEN", 2),
    "not modified": ("OPEN", 2), "modify after market order req received": ("OPEN", 2),
    "not cancelled": ("OPEN", 2), "cancel pending": ("OPEN", 3),
    "complete": ("FILLED", 9), "rejected": ("REJECTED", 9), "cancelled": ("CANCELLED", 9),
    "cancelled after market order": ("CANCELLED", 9),
}


def urllib_transport(method, url, headers, body=None, timeout=10.0):
    """Returns (http_status, parsed_json). Network failures raise BrokerTimeout (outcome unknown)."""
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (URLError, socket.timeout, OSError) as e:
        raise BrokerTimeout("network: %s" % e)


class UpstoxBroker(Broker):
    def __init__(self, token_provider, instruments, transport=urllib_transport, allow_orders=False, sandbox=False,
                 algo_name=None):
        """`instruments`: {symbol: {"instrument_key": ..., "tick": ...}} for the pilot symbols only.
        `token_provider()` returns the bearer token (live OAuth token, or the 30-day sandbox token)."""
        self.token, self.http, self.allow_orders, self.sandbox = token_provider, transport, allow_orders, sandbox
        self.instruments = instruments
        self.by_key = {v["instrument_key"]: s for s, v in instruments.items()}
        self.algo_name = algo_name

    # ---- transport ----
    def _headers(self):
        try:
            tok = self.token()
        except Exception as e:
            raise BrokerAuthError("no access token: %s" % e)
        if not tok:
            raise BrokerAuthError("no access token")
        h = {"Content-Type": "application/json", "Accept": "application/json", "Authorization": "Bearer " + tok}
        if self.algo_name:
            h["X-Algo-Name"] = self.algo_name
        return h

    def _call(self, method, url, body=None, order_call=False):
        code, js = self.http(method, url, self._headers(), body)
        if code == 401:
            raise BrokerAuthError("Upstox 401: session expired or revoked")
        if code == 429 or code >= 500:
            # the request may or may not have been processed: never treat as a rejection
            raise BrokerTimeout("Upstox HTTP %s" % code)
        if code >= 400 or js.get("status") == "error":
            errs = js.get("errors") or [{}]
            msg = "%s %s" % (errs[0].get("errorCode") or errs[0].get("error_code") or code, errs[0].get("message", ""))
            if order_call:
                raise BrokerReject("Upstox: %s" % msg.strip())
            raise BrokerTimeout("Upstox read failed: %s" % msg.strip())
        return js.get("data")

    def _reads(self):
        if self.sandbox:
            raise BrokerTimeout("not available in the Upstox sandbox (only place/modify/cancel are supported)")

    # ---- Broker ----
    def place(self, client_ref, symbol, side, qty, limit_price, product):
        if not self.allow_orders:
            raise BrokerReject("order placement is disabled in this adapter instance")
        if product != "DELIVERY" or side not in ("BUY", "SELL"):
            raise BrokerReject("only DELIVERY buy/sell is supported in the pilot")
        if not isinstance(qty, int) or qty < 1 or not limit_price or len(client_ref) > 40 or not client_ref.isalnum():
            raise BrokerReject("invalid order: whole quantity, limit price and an alphanumeric tag <= 40 required")
        inst = self.instruments.get(symbol)
        if not inst:
            raise BrokerReject("%s has no verified instrument mapping" % symbol)
        body = {"quantity": qty, "product": "D", "validity": "DAY", "price": float(limit_price), "tag": client_ref,
                "instrument_token": inst["instrument_key"], "order_type": "LIMIT", "transaction_type": side,
                "disclosed_quantity": 0, "trigger_price": 0, "is_amo": False, "slice": False}
        data = self._call("POST", HFT + "/v3/order/place", body, order_call=True)
        ids = (data or {}).get("order_ids") or []
        if len(ids) != 1:
            raise BrokerTimeout("place returned %d order ids; reconcile by tag" % len(ids))
        return str(ids[0])

    def cancel(self, broker_order_id):
        if not self.allow_orders:
            raise BrokerReject("order cancellation is disabled in this adapter instance")
        self._call("DELETE", HFT + "/v3/order/cancel?" + urlencode({"order_id": broker_order_id}), order_call=True)

    def _status(self, o):
        st = (o.get("status") or "").strip().lower()
        if st not in STATUS:
            raise BrokerTimeout("unrecognised Upstox order status %r: books not trusted" % st)
        ours, rank = STATUS[st]
        filled = int(o.get("filled_quantity") or 0)
        if ours == "OPEN" and filled > 0:
            ours = "PARTIAL"
        sym = self.by_key.get(o.get("instrument_token"), o.get("trading_symbol") or o.get("tradingsymbol"))
        return OrderStatus(str(o.get("order_id")), o.get("tag") or "", sym, (o.get("transaction_type") or "").upper(),
                           int(o.get("quantity") or 0), float(o.get("price") or 0), ours, filled,
                           seq=filled * 10 + rank, reason=o.get("status_message") or "")

    def orders(self):
        self._reads()
        return [self._status(o) for o in (self._call("GET", API + "/v2/order/retrieve-all") or [])]

    def orders_by_tag(self, tag):
        self._reads()
        rows = self._call("GET", API + "/v2/order/history?" + urlencode({"tag": tag})) or []
        latest = {}
        for o in rows:                        # history returns every stage; keep the most advanced per order
            s = self._status(o)
            if s.broker_order_id not in latest or s.seq >= latest[s.broker_order_id].seq:
                latest[s.broker_order_id] = s
        return list(latest.values())

    def trades(self):
        self._reads()
        out = []
        for t in self._call("GET", API + "/v2/order/trades/get-trades-for-day") or []:
            sym = self.by_key.get(t.get("instrument_token"), t.get("trading_symbol") or t.get("tradingsymbol"))
            out.append(Trade(str(t.get("trade_id")), str(t.get("order_id")), t.get("tag") or "", sym,
                             (t.get("transaction_type") or "").upper(), int(t.get("quantity") or 0),
                             float(t.get("average_price") or 0), 0.0, t.get("exchange_timestamp") or ""))
        return out

    def positions(self):
        """Holdings (quantity + t1_quantity) plus today's DELIVERY positions. The split between these two endpoints
        on T and T+1 is NOT VERIFIED from the docs: Stage 0 must confirm it against the Upstox app before any
        order. A wrong formula shows up as a reconciliation mismatch, which blocks entries."""
        self._reads()
        net = {}
        for h in self._call("GET", API + "/v2/portfolio/long-term-holdings") or []:
            s = self.by_key.get(h.get("instrument_token"), h.get("trading_symbol") or h.get("tradingsymbol"))
            net[s] = net.get(s, 0) + int(h.get("quantity") or 0) + int(h.get("t1_quantity") or 0)
        for p in self._call("GET", API + "/v2/portfolio/short-term-positions") or []:
            if p.get("product") == "D":
                s = self.by_key.get(p.get("instrument_token"), p.get("trading_symbol") or p.get("tradingsymbol"))
                net[s] = net.get(s, 0) + int(p.get("quantity") or 0)
        return {k: v for k, v in net.items() if v}

    def auth_ok(self):
        if self.sandbox:
            try:
                return bool(self.token())
            except Exception:
                return False
        try:
            self._call("GET", API + "/v2/user/profile")
            return True
        except (BrokerAuthError, BrokerTimeout):
            return False
