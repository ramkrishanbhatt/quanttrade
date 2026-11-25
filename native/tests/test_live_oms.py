"""Offline tests of the live-pilot order manager against the failure-injecting simulator. No network, no broker."""
import re
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qtn import config as C  # noqa: E402
from qtn.live.broker import SimBroker  # noqa: E402
from qtn.live.ledger import LiveLedger  # noqa: E402
from qtn.live.oms import Blocked, DataHealth, Market, OrderManager  # noqa: E402
from qtn.live.policy import LiveAuthorization, LivePolicy, whole_shares  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

D = date(2026, 11, 4)
NOW = datetime(2026, 11, 4, 10, 0, tzinfo=IST)
Q = Market(bid=999.0, ask=1000.0, age_s=1.0, tick=0.05)
OK = DataHealth(feed_ok=True, history_ready=True)


def policy(**kw):
    p = dict(stage=3, total_budget_inr=50000, max_deployed_inr=30000, max_order_notional_inr=10000,
             max_symbol_notional_inr=10000, max_open_positions=3, max_entries_per_day=3, daily_loss_stop_inr=1000,
             cumulative_loss_stop_inr=3000, max_spread_pct=0.3, max_slippage_pct=0.2, max_quote_age_s=5,
             loss_stop_action="BLOCK_ENTRIES")
    p.update(kw)
    return LivePolicy(**p)


def auth_for(p, expires="2026-11-04T15:30:00+05:30"):
    return LiveAuthorization(p.hash(), p.stage, "test", "2026-11-04T09:00:00+05:30", expires)


def make(p=None, auth="valid", holdings=None, path=":memory:", fee=0.0):
    p = p or policy()
    L = LiveLedger(path)
    B = SimBroker(holdings=dict(holdings if holdings is not None else {"HDFCBANK": 10}), fee_per_fill=fee)
    a = {"valid": auth_for(p), "none": None, "expired": auth_for(p, "2026-11-04T09:30:00+05:30")}[auth]
    m = OrderManager(L, B, p, a, lambda: NOW, D)
    m.set_baseline()
    m.reconcile()
    return m, B, L


def places(B):
    return [c for c in B.calls if c[0] == "place"]


class TestAuthorizationAndPolicy(unittest.TestCase):
    def test_no_order_without_authorization(self):
        m, B, _ = make(auth="none")
        with self.assertRaises(Blocked) as e:
            m.open_long("INFY", 5, 1000.0, Q, OK)
        self.assertIn("authorization", str(e.exception))
        self.assertEqual(places(B), [])

    def test_expired_or_mismatched_authorization_blocks_entries(self):
        m, B, _ = make(auth="expired")
        self.assertRaises(Blocked, m.open_long, "INFY", 5, 1000.0, Q, OK)
        p = policy()
        m2 = OrderManager(LiveLedger(":memory:"), SimBroker(), policy(max_open_positions=2), auth_for(p), lambda: NOW, D)
        m2.set_baseline()
        m2.reconcile()
        self.assertRaises(Blocked, m2.open_long, "INFY", 5, 1000.0, Q, OK)
        self.assertEqual(places(B), [])

    def test_policy_requires_explicit_consistent_limits(self):
        self.assertRaises(TypeError, LivePolicy)                       # no defaults: nothing enabled silently
        self.assertTrue(policy(max_order_notional_inr=60000).problems())
        self.assertTrue(policy(stage=2).problems())                    # stage 2: one symbol, one position, one entry
        self.assertFalse(policy(stage=2, max_open_positions=1, max_entries_per_day=1, allowed_symbols=("ITC",)).problems())
        self.assertTrue(policy(long_only=False).problems())
        self.assertTrue(policy(product="INTRADAY").problems())
        self.assertTrue(policy(stage=4).problems())
        with self.assertRaises(ValueError):
            OrderManager(LiveLedger(":memory:"), SimBroker(), policy(daily_loss_stop_inr=0), None, lambda: NOW, D)


class TestSizing(unittest.TestCase):
    def test_whole_shares_and_caps(self):
        self.assertEqual(whole_shares(1000.0, 999.0), 0)               # one share above the cap: skip
        self.assertEqual(whole_shares(333.3, 1000.0), 3)
        m, B, _ = make()
        with self.assertRaises(Blocked) as e:
            m.open_long("INFY", 2.5, 1000.0, Q, OK)                     # captured fractional paper quantity
        self.assertIn("whole number", str(e.exception))
        with self.assertRaises(Blocked) as e:
            m.open_long("INFY", 11, 1000.0, Q, OK)                      # 11,000 > 10,000 per-order cap
        self.assertIn("per-order cap", str(e.exception))
        self.assertEqual(places(B), [])

    def test_market_order_and_collar_and_spread(self):
        m, B, _ = make()
        self.assertIn("limit price required", str(_blocked(m.open_long, "INFY", 5, None, Q, OK)))
        self.assertIn("collar", str(_blocked(m.open_long, "INFY", 5, 1010.0, Q, OK)))
        self.assertIn("spread", str(_blocked(m.open_long, "INFY", 5, 1000.0, Market(990.0, 1000.0, 1.0, 0.05), OK)))
        self.assertEqual(m.entry_limit(Q), 1002.0)
        self.assertEqual(places(B), [])

    def test_stage2_one_symbol_one_share(self):
        p = policy(stage=2, max_open_positions=1, max_entries_per_day=1, allowed_symbols=("ITC",),
                   max_order_notional_inr=1000, max_symbol_notional_inr=1000, max_deployed_inr=1000,
                   total_budget_inr=2000, daily_loss_stop_inr=200, cumulative_loss_stop_inr=200)
        m, B, _ = make(p)
        q = Market(400.0, 400.4, 1.0, 0.05)
        self.assertIn("approved symbol", str(_blocked(m.open_long, "INFY", 1, 400.4, q, OK)))
        m.open_long("ITC", 1, 400.4, q, OK)
        self.assertIn("max entries per day", str(_blocked(m.open_long, "ITC", 1, 400.4, q, OK)))


class TestSubmissionOutcomes(unittest.TestCase):
    def test_duplicate_entry_and_replayed_trade(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        self.assertIn("already has", str(_blocked(m.open_long, "INFY", 5, 1000.0, Q, OK)))
        t = B.fill(i["broker_order_id"], 5)
        m.on_trade(t)
        m.on_trade(t)                                                    # replayed update
        m.reconcile()                                                    # and the same trade from the trade book
        self.assertEqual(m.position(i["lifecycle_id"])["open_qty"], 5)
        self.assertEqual(len(places(B)), 1)

    def test_timeout_after_accept_is_reconciled_not_retried(self):
        m, B, L = make()
        B.fail_next("timeout_after_accept")
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        self.assertEqual(i["state"], "UNKNOWN")
        self.assertIn("UNKNOWN", str(_blocked(m.open_long, "TCS", 2, 1000.0, Q, OK)))
        self.assertIn("UNKNOWN", str(_blocked(m.exit_long, i["lifecycle_id"], 999.0, Q, "test")))
        self.assertEqual(m.reconcile(), [])
        self.assertEqual(L.intent(i["intent_id"])["state"], "OPEN")
        self.assertEqual(len(places(B)), 1)                               # never resent

    def test_timeout_before_accept_needs_two_absent_checks(self):
        m, B, L = make()
        B.fail_next("timeout_before_accept")
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        self.assertTrue(m.reconcile())                                    # first: still unresolved
        self.assertEqual(L.intent(i["intent_id"])["state"], "UNKNOWN")
        self.assertEqual(m.reconcile(), [])                               # second: confirmed absent
        self.assertEqual(L.intent(i["intent_id"])["state"], "NOT_PLACED")
        self.assertEqual(L.lifecycles("lifecycle_id=?", (i["lifecycle_id"],))[0]["state"], "VOID")
        m.open_long("TCS", 2, 1000.0, Q, OK)                              # entries resume only after that

    def test_out_of_order_status_ignored(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 5)
        m.reconcile()
        old = B.orders()[0]
        old.status, old.seq = "OPEN", 1
        self.assertFalse(m.on_status(old))
        self.assertEqual(L.intent(i["intent_id"])["state"], "FILLED")


class TestFailures(unittest.TestCase):
    def test_partial_fill_then_disconnect(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 2)
        B.reachable = False
        self.assertTrue(m.reconcile())
        self.assertIn("reconciliation", str(_blocked(m.open_long, "TCS", 2, 1000.0, Q, OK)))
        B.reachable = True
        self.assertEqual(m.reconcile(), [])
        self.assertEqual(L.intent(i["intent_id"])["state"], "PARTIAL")
        self.assertEqual(m.position(i["lifecycle_id"])["open_qty"], 2)    # broker trades, not the order request

    def test_restart_with_open_order_and_position(self):
        path = str(Path(tempfile.mkdtemp()) / "pilot_live.sqlite3")
        m, B, L = make(path=path)
        a = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(a["broker_order_id"], 5)
        b = m.open_long("TCS", 3, 1000.0, Q, OK)
        B.fill(b["broker_order_id"], 1)                                   # fills while the app is down
        L.db.close()
        L2 = LiveLedger(path)
        m2 = OrderManager(L2, B, policy(), auth_for(policy()), lambda: NOW, D)
        self.assertEqual(m2.reconcile(), [])
        self.assertEqual(m2.position(a["lifecycle_id"])["open_qty"], 5)
        self.assertEqual(m2.position(b["lifecycle_id"])["open_qty"], 1)
        self.assertEqual(L2.intent(b["intent_id"])["state"], "PARTIAL")

    def test_exit_allowed_during_history_warmup(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 5)
        m.reconcile()
        warming = DataHealth(feed_ok=True, history_ready=False)
        self.assertIn("warm-up", str(_blocked(m.open_long, "TCS", 2, 1000.0, Q, warming)))
        x = m.exit_long(i["lifecycle_id"], 999.0, Q, "stop")
        self.assertEqual((x["state"], x["qty"]), ("OPEN", 5))

    def test_expired_broker_session_while_holding(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 5)
        m.reconcile()
        B.authenticated = False
        self.assertIn("not authenticated", str(_blocked(m.open_long, "TCS", 2, 1000.0, Q, OK)))
        self.assertIn("manually", str(_blocked(m.exit_long, i["lifecycle_id"], 999.0, Q, "stop")))
        self.assertEqual(L.get("manual_attention")["lifecycle_id"], i["lifecycle_id"])
        self.assertEqual(len(places(B)), 1)

    def test_stale_or_missing_quote(self):
        m, B, L = make()
        self.assertIn("old", str(_blocked(m.open_long, "INFY", 5, 1000.0, Market(999.0, 1000.0, 30.0, 0.05), OK)))
        self.assertIn("two-sided", str(_blocked(m.open_long, "INFY", 5, 1000.0, Market(None, None, None), OK)))
        self.assertIn("feed", str(_blocked(m.open_long, "INFY", 5, 1000.0, Q, DataHealth(False, True))))
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 5)
        m.reconcile()
        _blocked(m.exit_long, i["lifecycle_id"], 999.0, Market(999.0, 1000.0, 30.0, 0.05), "stop")
        self.assertIsNotNone(L.get("manual_attention"))

    def test_protective_exit_rejected(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 5)
        m.reconcile()
        B.fail_next("reject")
        x = m.exit_long(i["lifecycle_id"], 999.0, Q, "stop")
        self.assertEqual(x["state"], "REJECTED")
        self.assertIn("exit rejected", L.get("manual_attention")["reasons"][0])
        self.assertEqual(L.lifecycles("lifecycle_id=?", (i["lifecycle_id"],))[0]["state"], "OPEN")

    def test_late_fill_after_cancel(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        self.assertEqual(m.cancel(i["intent_id"])["state"], "CANCELLED")
        self.assertEqual(L.lifecycles("lifecycle_id=?", (i["lifecycle_id"],))[0]["state"], "VOID")
        B.fill(i["broker_order_id"], 3, late=True)
        self.assertEqual(m.reconcile(), [])
        self.assertEqual(m.position(i["lifecycle_id"])["open_qty"], 3)
        self.assertEqual(L.lifecycles("lifecycle_id=?", (i["lifecycle_id"],))[0]["state"], "OPEN")

    def test_exit_never_sells_more_than_broker_holds_above_baseline(self):
        m, B, L = make()
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 5)
        m.reconcile()
        B.holdings["INFY"] = 3                                            # user sold 2 manually at the broker
        self.assertEqual(m.exit_long(i["lifecycle_id"], 999.0, Q, "stop")["qty"], 3)

    def test_orphan_pilot_order_blocks_entries(self):
        m, B, L = make()
        B.place("QTdeadbeef0001", "SBIN", "BUY", 1, 800.0, "DELIVERY")
        self.assertTrue(any("missing from the live ledger" in s for s in m.reconcile()))
        self.assertIn("reconciliation", str(_blocked(m.open_long, "INFY", 5, 1000.0, Q, OK)))


class TestPnlAndLimits(unittest.TestCase):
    def test_booked_pnl_uses_confirmed_fills_and_fees(self):
        m, B, L = make(fee=20.0)
        i = m.open_long("INFY", 5, 1001.0, Market(1000.0, 1001.0, 1.0, 0.05), OK)
        m.on_trade(B.fill(i["broker_order_id"], 2, 1000.0))
        m.on_trade(B.fill(i["broker_order_id"], 3, 1001.0))
        x = m.exit_long(i["lifecycle_id"], 1009.0, Market(1010.0, 1011.0, 1.0, 0.05), "target")
        self.assertEqual(m.position(i["lifecycle_id"])["realised_net"], -40.0)   # exit signal is not a fill
        m.on_trade(B.fill(x["broker_order_id"], 5, 1010.0))
        expect = 5 * 1010.0 - (2 * 1000.0 + 3 * 1001.0) - 3 * 20.0
        self.assertAlmostEqual(m.position(i["lifecycle_id"])["realised_net"], expect)
        self.assertEqual(L.lifecycles("lifecycle_id=?", (i["lifecycle_id"],))[0]["state"], "CLOSED")

    def test_reentry_gets_new_lifecycle(self):
        m, B, L = make()
        a = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(a["broker_order_id"], 5)
        m.reconcile()
        x = m.exit_long(a["lifecycle_id"], 999.0, Q, "exit")
        B.fill(x["broker_order_id"], 5)
        m.reconcile()
        b = m.open_long("INFY", 5, 1000.0, Q, OK)
        self.assertNotEqual(a["lifecycle_id"], b["lifecycle_id"])

    def test_daily_and_cumulative_loss_stops(self):
        m, B, L = make(policy(cumulative_loss_stop_inr=1200))
        i = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(i["broker_order_id"], 5)
        m.reconcile()
        self.assertIn("daily loss", str(_blocked(m.open_long, "TCS", 2, 1000.0, Q, OK, {"INFY": 700.0})))
        x = m.exit_long(i["lifecycle_id"], 699.0, Market(700.0, 700.5, 1.0, 0.05), "stop")   # exits ignore loss limits
        B.fill(x["broker_order_id"], 5, 700.0)
        m.reconcile()
        self.assertIn("cumulative", str(_blocked(m.open_long, "TCS", 2, 1000.0, Q, OK)))
        self.assertTrue(L.get("cumulative_stop_hit"))                       # sticky until the user resets

    def test_kill_switch_levels(self):
        m, B, L = make()
        held = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(held["broker_order_id"], 5)
        m.reconcile()
        self.assertIn("no current price", str(_blocked(m.open_long, "TCS", 2, 1000.0, Q, OK)))
        self.assertFalse(L.get("cumulative_stop_hit"))                       # a data gap never trips the sticky stop
        working = m.open_long("TCS", 2, 1000.0, Q, OK, {"INFY": 1000.0})
        m.set_kill(1)
        self.assertIn("kill switch", str(_blocked(m.open_long, "SBIN", 2, 1000.0, Q, OK)))
        out = m.set_kill(3, {"INFY": Q})
        self.assertEqual(out["cancelled"], [working["intent_id"]])
        self.assertEqual(L.intent(working["intent_id"])["state"], "CANCELLED")
        self.assertEqual(len(out["exits"]), 1)
        self.assertEqual(L.intent(out["exits"][0])["side"], "SELL")
        m2, B2, _ = make()
        h2 = m2.open_long("INFY", 5, 1000.0, Q, OK)
        B2.fill(h2["broker_order_id"], 5)
        m2.reconcile()
        self.assertEqual(m2.set_kill(3, {})["manual"][0]["symbol"], "INFY")  # no quote: manual exit at broker


class TestTickAndLossActions(unittest.TestCase):
    def test_tick_comes_from_the_instrument(self):
        m, B, _ = make()
        self.assertIn("tick size unknown", str(_blocked(m.open_long, "INFY", 5, 1000.0, Market(999.0, 1000.0, 1.0), OK)))
        self.assertIn("multiple of the tick", str(_blocked(m.open_long, "INFY", 5, 1000.03, Q, OK)))
        fine = Market(999.99, 1000.0, 1.0, 0.01)                       # a 0.01-tick instrument
        self.assertEqual(m.entry_limit(Market(999.9, 999.97, 1.0, 0.01)), 1001.96)
        self.assertEqual(m.entry_limit(Market(999.9, 999.97, 1.0, 0.05)), 1001.95)
        m.open_long("INFY", 5, 1000.01, fine, OK)
        self.assertEqual(len(places(B)), 1)

    def _losing(self, action):
        m, B, L = make(policy(loss_stop_action=action))
        a = m.open_long("INFY", 5, 1000.0, Q, OK)
        B.fill(a["broker_order_id"], 5)
        m.reconcile()
        w = m.open_long("TCS", 2, 1000.0, Q, OK, {"INFY": 1000.0})
        return m, L, w, m.enforce_loss_stops({"INFY": 700.0, "TCS": 1000.0}, {"INFY": Market(700.0, 700.5, 1.0, 0.05)})

    def test_loss_stop_actions(self):
        m, L, w, out = self._losing("BLOCK_ENTRIES")
        self.assertEqual((out["level"], m.kill_level(), L.intent(w["intent_id"])["state"]), (1, 1, "OPEN"))
        m, L, w, out = self._losing("CANCEL_PENDING_ENTRIES")
        self.assertEqual((m.kill_level(), L.intent(w["intent_id"])["state"], out["exits"]), (2, "CANCELLED", []))
        m, L, w, out = self._losing("REQUEST_EXITS")
        self.assertEqual((m.kill_level(), len(out["exits"])), (3, 1))
        self.assertEqual(L.intent(out["exits"][0])["side"], "SELL")
        self.assertFalse(m.enforce_loss_stops({"INFY": 700.0, "TCS": 1000.0})["applied"])   # idempotent

    def test_no_stop_no_action(self):
        m, B, L = make()
        self.assertIsNone(m.enforce_loss_stops({}))
        self.assertEqual(m.kill_level(), 0)


class TestIsolation(unittest.TestCase):
    def test_live_ledger_never_opens_a_paper_database(self):
        for bad in ("data/quanttrade_next.sqlite3", "data/mast_weekly/mast_weekly_only_v1_ab.sqlite3",
                    "quanttrade_evidence.sqlite3", "data/x.sqlite3", "paper_live.sqlite3"):
            self.assertRaises(ValueError, LiveLedger, bad)
        LiveLedger(str(Path(tempfile.mkdtemp()) / "axis_pilot_live.sqlite3"))

    def test_paper_app_cannot_reach_the_live_package(self):
        root = Path(__file__).resolve().parents[1] / "qtn"
        for f in list(root.glob("*.py")) + list((root / "backtest").glob("*.py")):
            self.assertIsNone(re.search(r"(from|import)\s+(qtn)?\.?live\b", f.read_text()), f.name)
        self.assertIs(C.LIVE_BROKER_EXECUTION, False)


def _blocked(fn, *a):
    try:
        fn(*a)
    except Blocked as e:
        return e
    raise AssertionError("expected Blocked")


if __name__ == "__main__":
    unittest.main()
