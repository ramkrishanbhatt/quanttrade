"""Upstox adapter against a fake Upstox HTTP layer (no network): request shape, error mapping, status mapping,
positions formula, sandbox limits, the order manager end to end, and console broker selection."""
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qtn.live.broker import BrokerAuthError, BrokerReject, BrokerTimeout  # noqa: E402
from qtn.live.console import Console  # noqa: E402
from qtn.live.ledger import LiveLedger  # noqa: E402
from qtn.live.oms import DataHealth, Market, OrderManager  # noqa: E402
from qtn.live.policy import LiveAuthorization, LivePolicy  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

INST = {"ITC": {"instrument_key": "NSE_EQ|INE154A01025", "tick": 0.05}}
NOW = datetime(2026, 11, 5, 10, 0, tzinfo=IST)


class FakeUpstox:
    """Minimal stateful stand-in for the documented endpoints."""
    def __init__(self):
        self.orders, self.trades, self.holdings, self.positions, self.calls = {}, [], [], [], []
        self.next = None          # (http_code, json) forced for the next call
        self.lost_after_accept = False
        self.n = 0

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url, body, headers))
        if self.next:
            r, self.next = self.next, None
            return r
        u = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/v3/order/place":
            self.n += 1
            oid = "26110500000%d" % self.n
            self.orders[oid] = {"order_id": oid, "tag": body["tag"], "status": "open", "filled_quantity": 0,
                                "quantity": body["quantity"], "price": body["price"],
                                "transaction_type": body["transaction_type"],
                                "instrument_token": body["instrument_token"]}
            if self.lost_after_accept:
                self.lost_after_accept = False
                from qtn.live.broker import BrokerTimeout as T
                raise T("network: timed out")
            return 200, {"status": "success", "data": {"order_ids": [oid]}}
        if u.path == "/v3/order/cancel":
            o = self.orders[q["order_id"]]
            if o["status"] in ("complete", "cancelled", "rejected"):
                return 400, {"status": "error", "errors": [{"errorCode": "UDAPI100040", "message": "not allowed"}]}
            o["status"] = "cancelled"
            return 200, {"status": "success", "data": {"order_id": q["order_id"]}}
        if u.path == "/v2/order/retrieve-all":
            return 200, {"status": "success", "data": list(self.orders.values())}
        if u.path == "/v2/order/history":
            return 200, {"status": "success", "data": [o for o in self.orders.values() if o["tag"] == q.get("tag")]}
        if u.path == "/v2/order/trades/get-trades-for-day":
            return 200, {"status": "success", "data": self.trades}
        if u.path == "/v2/portfolio/long-term-holdings":
            return 200, {"status": "success", "data": self.holdings}
        if u.path == "/v2/portfolio/short-term-positions":
            return 200, {"status": "success", "data": self.positions}
        if u.path == "/v2/user/profile":
            return 200, {"status": "success", "data": {"user_id": "X"}}
        return 404, {"status": "error", "errors": [{"errorCode": "404"}]}

    def fill(self, oid, qty, price):
        o = self.orders[oid]
        o["filled_quantity"] += qty
        o["status"] = "complete" if o["filled_quantity"] == o["quantity"] else "open"
        self.trades.append({"trade_id": "X%d" % len(self.trades), "order_id": oid, "quantity": qty,
                            "average_price": price, "transaction_type": o["transaction_type"],
                            "instrument_token": o["instrument_token"]})
        sign = 1 if o["transaction_type"] == "BUY" else -1
        p = next((p for p in self.positions if p["instrument_token"] == o["instrument_token"]), None)
        if p is None:
            p = {"instrument_token": o["instrument_token"], "product": "D", "quantity": 0}
            self.positions.append(p)
        p["quantity"] += sign * qty


def broker(fake, **kw):
    from qtn.live.upstox_broker import UpstoxBroker
    return UpstoxBroker(lambda: "tok", INST, transport=fake, **kw)


class TestAdapter(unittest.TestCase):
    def test_orders_disabled_by_default(self):
        f = FakeUpstox()
        self.assertRaises(BrokerReject, broker(f).place, "QTabc", "ITC", "BUY", 1, 400.0, "DELIVERY")
        self.assertRaises(BrokerReject, broker(f).cancel, "1")
        self.assertEqual(f.calls, [])

    def test_place_request_matches_documented_fields(self):
        f = FakeUpstox()
        oid = broker(f, allow_orders=True).place("QTabc123", "ITC", "BUY", 1, 400.05, "DELIVERY")
        m, url, body, h = f.calls[0]
        self.assertEqual((m, url), ("POST", "https://api-hft.upstox.com/v3/order/place"))
        self.assertEqual({k: body[k] for k in ("product", "order_type", "validity", "tag", "instrument_token", "quantity")},
                         {"product": "D", "order_type": "LIMIT", "validity": "DAY", "tag": "QTabc123",
                          "instrument_token": "NSE_EQ|INE154A01025", "quantity": 1})
        self.assertEqual(h["Authorization"], "Bearer tok")
        self.assertTrue(oid)

    def test_order_input_guards(self):
        b = broker(FakeUpstox(), allow_orders=True)
        for args in (("QTa", "ITC", "BUY", 1.5, 400.0, "DELIVERY"), ("QTa", "ITC", "BUY", 1, 400.0, "INTRADAY"),
                     ("QT-a", "ITC", "BUY", 1, 400.0, "DELIVERY"), ("Q" * 41, "ITC", "BUY", 1, 400.0, "DELIVERY"),
                     ("QTa", "INFY", "BUY", 1, 400.0, "DELIVERY"), ("QTa", "ITC", "BUY", 1, None, "DELIVERY")):
            self.assertRaises(BrokerReject, b.place, *args)

    def test_error_mapping(self):
        f = FakeUpstox()
        b = broker(f, allow_orders=True)
        f.next = (400, {"status": "error", "errors": [{"errorCode": "UDAPI1154", "message": "non-whitelisted IP"}]})
        with self.assertRaises(BrokerReject) as e:
            b.place("QTa", "ITC", "BUY", 1, 400.0, "DELIVERY")
        self.assertIn("UDAPI1154", str(e.exception))
        f.next = (401, {})
        self.assertRaises(BrokerAuthError, b.place, "QTa", "ITC", "BUY", 1, 400.0, "DELIVERY")
        for code in (429, 500, 503):                    # may have been processed: outcome unknown, never a rejection
            f.next = (code, {})
            self.assertRaises(BrokerTimeout, b.place, "QTa", "ITC", "BUY", 1, 400.0, "DELIVERY")
        f.next = (500, {})
        self.assertRaises(BrokerTimeout, b.orders)
        from qtn.live.upstox_broker import UpstoxBroker
        self.assertRaises(BrokerAuthError, UpstoxBroker(lambda: None, INST, transport=f).orders)

    def test_status_mapping_and_sequence(self):
        f = FakeUpstox()
        b = broker(f, allow_orders=True)
        oid = b.place("QTa", "ITC", "BUY", 5, 400.0, "DELIVERY")
        s0 = b.orders()[0]
        f.fill(oid, 2, 400.0)
        s1 = b.orders()[0]
        f.fill(oid, 3, 400.0)
        s2 = b.orders()[0]
        self.assertEqual([s.status for s in (s0, s1, s2)], ["OPEN", "PARTIAL", "FILLED"])
        self.assertTrue(s0.seq < s1.seq < s2.seq)
        self.assertEqual(s2.symbol, "ITC")
        f.orders[oid]["status"] = "some new status"
        self.assertRaises(BrokerTimeout, b.orders)       # unknown status: books not trusted

    def test_positions_formula_and_sandbox_limits(self):
        f = FakeUpstox()
        f.holdings = [{"instrument_token": "NSE_EQ|INE154A01025", "quantity": 10, "t1_quantity": 2}]
        f.positions = [{"instrument_token": "NSE_EQ|INE154A01025", "product": "D", "quantity": 1},
                       {"instrument_token": "NSE_EQ|INE154A01025", "product": "I", "quantity": 7}]
        self.assertEqual(broker(f).positions(), {"ITC": 13})            # intraday product ignored
        sb = broker(f, sandbox=True, allow_orders=True)
        for fn in (sb.orders, sb.trades, sb.positions):
            self.assertRaises(BrokerTimeout, fn)
        self.assertTrue(sb.auth_ok())

    def test_orders_by_tag_keeps_latest_stage(self):
        f = FakeUpstox()
        b = broker(f, allow_orders=True)
        oid = b.place("QTtag1", "ITC", "BUY", 2, 400.0, "DELIVERY")
        f.fill(oid, 2, 400.0)
        self.assertEqual([(o.broker_order_id, o.status) for o in b.orders_by_tag("QTtag1")], [(oid, "FILLED")])


class TestWithOrderManager(unittest.TestCase):
    def setUp(self):
        self.p = LivePolicy(stage=2, total_budget_inr=2000, max_deployed_inr=1000, max_order_notional_inr=1000,
                            max_symbol_notional_inr=1000, max_open_positions=1, max_entries_per_day=1,
                            daily_loss_stop_inr=200, cumulative_loss_stop_inr=200, max_spread_pct=0.3,
                            max_slippage_pct=0.3, max_quote_age_s=3, loss_stop_action="REQUEST_EXITS",
                            allowed_symbols=("ITC",))
        self.a = LiveAuthorization(self.p.hash(), 2, "t", "2026-11-05T09:00:00+05:30", "2026-11-05T15:30:00+05:30")
        self.f = FakeUpstox()
        self.m = OrderManager(LiveLedger(":memory:"), broker(self.f, allow_orders=True), self.p, self.a,
                              lambda: NOW, date(2026, 11, 5))
        self.m.set_baseline()
        self.assertEqual(self.m.reconcile(), [])
        self.q = Market(400.0, 400.2, 1.0, 0.05)

    def test_one_share_round_trip_from_broker_trades(self):
        i = self.m.open_long("ITC", 1, 400.2, self.q, DataHealth(True, True))
        self.f.fill(i["broker_order_id"], 1, 400.15)
        self.assertEqual(self.m.reconcile(), [])
        x = self.m.exit_long(i["lifecycle_id"], 400.0, self.q, "test")
        self.f.fill(x["broker_order_id"], 1, 400.05)
        self.assertEqual(self.m.reconcile(), [])
        self.assertAlmostEqual(self.m.position(i["lifecycle_id"])["realised_net"], -0.10)

    def test_timeout_after_accept_found_by_tag_not_resent(self):
        self.f.lost_after_accept = True
        i = self.m.open_long("ITC", 1, 400.2, self.q, DataHealth(True, True))
        self.assertEqual(i["state"], "UNKNOWN")
        self.assertEqual(self.m.reconcile(), [])
        self.assertEqual(len([c for c in self.f.calls if c[1].endswith("/v3/order/place")]), 1)


class TestConsoleBrokers(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.fake = FakeUpstox()
        self.c = Console(self.d, clock=lambda: NOW,
                         factories={"UPSTOX_LIVE": lambda: broker(self.fake)})

    def test_sandbox_needs_token_file_and_has_no_books(self):
        self.c.select_broker("UPSTOX_SANDBOX")
        st = self.c.connect()
        self.assertEqual(st["state"], "DISCONNECTED")
        self.assertIn("sandbox token", st["error"])
        (self.d / "live").mkdir(exist_ok=True)
        self.c.sandbox_token_path.write_text("sandbox-token")
        self.assertEqual(self.c.connect()["state"], "CONNECTED")
        self.assertFalse(self.c.conn.broker.allow_orders)

    def test_upstox_live_is_read_only_and_live_stays_refused(self):
        self.assertTrue(self.c.select_broker("UPSTOX_LIVE")["ok"])
        self.assertEqual(self.c.connect()["state"], "CONNECTED")
        self.assertFalse(self.c.conn.broker.allow_orders)
        s = self.c.state()
        self.assertTrue(any("read-only" in b for b in s["live_blockers"]))
        self.assertEqual((s["broker"], s["live_trading"]), ("UPSTOX_LIVE", False))
        self.assertFalse(self.c.select_broker("SIMULATOR")["ok"])      # must disconnect first
        self.c.disconnect()
        self.assertTrue(self.c.select_broker("SIMULATOR")["ok"])

    def test_upstox_live_refuses_analytics_token(self):
        from types import SimpleNamespace
        from qtn.live.console import _upstox_live_token
        with self.assertRaisesRegex(RuntimeError, "OAuth login"):
            _upstox_live_token(SimpleNamespace(auth_mode="analytics"))

    def test_axis_unavailable(self):
        self.c.select_broker("AXIS")
        self.assertIn("not issued", self.c.connect()["error"])


if __name__ == "__main__":
    unittest.main()
