"""Setup-failure exit, re-entry gate, fee model and proposal form. Offline: in-memory/temporary ledgers and the
SimBroker only. No network, no broker, no active data."""
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qtn.live import exit_policies as XP  # noqa: E402
from qtn.live import fees as F  # noqa: E402
from qtn.live import proposal as PR  # noqa: E402
from qtn.live.broker import SimBroker  # noqa: E402
from qtn.live.console import Console, make_server  # noqa: E402
from qtn.live.failure_exit import FailureExitController, reentry_blockers  # noqa: E402
from qtn.live.ledger import LiveLedger  # noqa: E402
from qtn.live.oms import Market, OrderManager  # noqa: E402
from qtn.timeutil import IST  # noqa: E402
from tests.test_live_oms import D, NOW, OK, Q, auth_for, policy  # noqa: E402
from tests.test_live_pilot_console import GOOD, Clock  # noqa: E402

T0 = NOW                                                  # 10:00:00 IST decision time
LATER, EARLIER = T0 + timedelta(seconds=5), T0 - timedelta(seconds=5)
ENTRY = T0.replace(hour=9, minute=40)                     # entry fill 09:40 -> first eligible 15m bar 09:45-10:00
PROP = {"capital": {"allocation_inr": None, "per_trade_risk_inr": None, "fee_reserve_inr": None,
                    "cash_source": "BROKER_EQUITY_CASH_V3", "cash_max_age_s": 300},
        "exit": {"setup_failure_policy": "SF_STRUCTURE_15M_V1"}, "reentry": {"mode": "OFF"},
        "fees": {"brokerage_mode": "OFFICIAL", "slippage_pct": 0.05}}


class MClock:
    """Mutable OMS clock. Default: 1 s after LATER, so a quote traded at LATER is 1 s old (= Q.age_s)."""
    def __init__(self, t=None):
        self.t = t or LATER + timedelta(seconds=1)

    def __call__(self):
        return self.t


def make(clock=None, holdings=None):
    p = policy()
    L = LiveLedger(":memory:")
    B = SimBroker(holdings=dict(holdings if holdings is not None else {"HDFCBANK": 10}))
    m = OrderManager(L, B, p, auth_for(p), clock or MClock(), D)
    m.set_baseline()
    m.reconcile()
    return m, B, L


def ev15(close, svwap, ltp, dvwap, age=1.0, after=True, bars=1, now=None, entry=None, bar_end=None):
    """One timestamped evidence object. bars=0 moves the entry so that no 15m bar has completed after it."""
    now = now or T0 + timedelta(seconds=2)
    end = bar_end or T0
    entry = entry or (ENTRY if bars else T0.replace(hour=9, minute=50))
    qt = now - timedelta(seconds=age) if after else end - timedelta(seconds=1)
    return {"now": now, "entry_time": entry, "bars": [{"end": end, "close": close, "vwap": svwap}],
            "quote": {"ltp": ltp, "d_vwap": dvwap, "trade_time": qt}}


def ev5(closes, vwaps, ltp, dvwap, ends=None, age=1.0):
    now = T0 + timedelta(seconds=2)
    ends = ends or [T0 - timedelta(minutes=5 * (len(closes) - 1 - k)) for k in range(len(closes))]
    return {"now": now, "entry_time": ENTRY,
            "bars": [{"end": e, "close": c, "vwap": v} for e, c, v in zip(ends, closes, vwaps)],
            "quote": {"ltp": ltp, "d_vwap": dvwap, "trade_time": now - timedelta(seconds=age)}}


def audits(L, kind):
    return [json.loads(r["detail"]) for r in L.db.execute("SELECT detail FROM audit WHERE kind=?", (kind,))]


def held(m, B, qty=5, fill=5):
    i = m.open_long("INFY", qty, 1000.0, Q, OK)
    if fill:
        m.on_trade(B.fill(i["broker_order_id"], fill))
    return i["lifecycle_id"], i


def invalid():
    d = XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(99, 100, 99, 100), 5)
    assert d["status"] == "INVALID", d
    return d


# ------------------------------------------------------------------ exit policy evaluation
class TestPolicyEvaluation(unittest.TestCase):
    def test_confirmed_failure_exits_at_any_pnl(self):
        # P/L, R and stop are not inputs; the same structure verdict for a winner, flat and loser (entry 100)
        for ltp in (112.0, 100.0, 97.0):                    # +12 % winner, flat, -3 % loser
            d = XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(ltp + 1, ltp + 2, ltp, ltp + 0.5), 5)
            self.assertEqual(d["status"], "INVALID", ltp)
        self.assertNotIn("pnl", XP.evaluate.__code__.co_varnames)

    def test_short_is_mirrored(self):
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "short", ev15(102, 101, 101.5, 101), 5)["status"], "INVALID")
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "short", ev15(100, 101, 100.5, 101), 5)["status"], "HEALTHY")

    def test_entry_event_fading_does_not_exit(self):
        # volume blast gone, momentum flipped, range location lower: structure intact -> no exit
        e = dict(ev15(105, 103, 104.8, 103.5), bucket_volume_blast=0, momentum="FAIL", day_range_location=0.3)
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", e, 5)["status"], "HEALTHY")
        roles = {h["condition"]: h["role"] for h in XP.HOLDING_MAP}
        self.assertEqual(roles["STRUCTURE"], "CONTINUOUS")
        self.assertEqual(roles["PARTICIPATION"], "ENTRY_ONLY")
        self.assertNotEqual(roles["MOMENTUM"], "CONTINUOUS")

    def test_pullback_that_reclaims_vwap_is_not_failure(self):
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(99, 100, 100.6, 100.2), 5)["status"], "HEALTHY")

    def test_unknown_is_never_false(self):
        for e in (ev15(None, 100, 99, 100), ev15(99, None, 99, 100), ev15(99, 100, 99, 100, age=30),
                  ev15(99, 100, 99, 100, after=False), ev15(99, 100, None, 100)):
            self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", e, 5)["status"], "UNKNOWN")
        self.assertEqual(XP.evaluate("SF_STRUCTURE_5M_2BAR_V1", "long", ev5([99, None], [100, 100], 99, 100), 5)["status"],
                         "UNKNOWN")
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(float("nan"), 100, 99, 100), 5)["status"],
                         "UNKNOWN")

    def test_persistence_and_inactive_before_bars(self):
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(99, 100, 99, 100, bars=0), 5)["status"], "INACTIVE")
        e5 = ev5([101, 99], [100, 100], 99, 100)
        self.assertEqual(XP.evaluate("SF_STRUCTURE_5M_2BAR_V1", "long", e5, 5)["status"], "HEALTHY")   # one bar only
        self.assertEqual(XP.evaluate("SF_STRUCTURE_5M_2BAR_V1", "long", ev5([99.5, 99], [100, 100], 99, 100), 5)["status"],
                         "INVALID")

    def test_future_or_malformed_evidence_is_refused(self):
        for e in (ev15(99, 100, 99, 100, age=-3600), ev15(99, 100, 99, 100, age=-2)):            # future quote
            self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", e, 5)["status"], "UNKNOWN")
        for side in ("typo", None, "LONG"):
            self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", side, ev15(102, 101, 101.5, 101), 5)["status"], "UNKNOWN")
        naive = ev15(99, 100, 99, 100)
        naive["quote"]["trade_time"] = naive["quote"]["trade_time"].replace(tzinfo=None)
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", naive, 5)["status"], "UNKNOWN")
        for bad in ("x", None, {"now": T0}, dict(ev15(99, 100, 99, 100), bars="x")):
            self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", bad, 5)["status"], "UNKNOWN")
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(99, 100, 99, 100), float("inf"))["status"],
                         "UNKNOWN")

    def test_bar_timestamps_enforced(self):
        old = ev15(99, 100, 99, 100, bar_end=T0 - timedelta(minutes=15), entry=T0.replace(hour=9, minute=10))
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", old, 5)["status"], "UNKNOWN")      # not the latest bar
        gap = ev5([99, 99], [100, 100], 99, 100, ends=[T0 - timedelta(minutes=10), T0])
        self.assertEqual(XP.evaluate("SF_STRUCTURE_5M_2BAR_V1", "long", gap, 5)["status"], "UNKNOWN")  # not consecutive
        dup = ev5([99, 99], [100, 100], 99, 100, ends=[T0, T0])
        self.assertEqual(XP.evaluate("SF_STRUCTURE_5M_2BAR_V1", "long", dup, 5)["status"], "UNKNOWN")
        odd = ev15(99, 100, 99, 100, bar_end=T0 - timedelta(minutes=1))
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", odd, 5)["status"], "UNKNOWN")      # misaligned
        prev = ev15(99, 100, 99, 100, entry=T0 - timedelta(days=1))
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", prev, 5)["status"], "INACTIVE")    # other session

    def test_entry_bar_excluded_and_earliest_decision(self):
        e = ev15(99, 100, 99, 100, entry=T0.replace(minute=0) - timedelta(minutes=14))     # 09:46: inside 09:45 bar
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", e, 5)["status"], "INACTIVE")
        at = T0.replace(hour=9, minute=45)                                                    # entry exactly 09:45:00
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(99, 100, 99, 100, entry=at), 5)["status"],
                         "INVALID")                                                           # earliest: 10:00 close
        early = ev15(99, 100, 99, 100, entry=at, now=T0 - timedelta(seconds=1))
        self.assertEqual(XP.evaluate("SF_STRUCTURE_15M_V1", "long", early, 5)["status"], "INACTIVE")  # 09:59:59
        d = invalid()
        self.assertEqual(d["evidence"]["bar_ends"], [T0.isoformat()])
        self.assertIn("quote_trade_time", d["evidence"])

    def test_reference_policy_not_selectable_and_none_inactive(self):
        self.assertEqual(XP.evaluate("TR60_TECHNICAL_INVALIDATION_V2_1", "long", ev15(99, 100, 99, 100), 5)["status"], "UNKNOWN")
        self.assertEqual(XP.evaluate("NONE", "long", ev15(99, 100, 99, 100), 5)["status"], "INACTIVE")


# ------------------------------------------------------------------ exit lifecycle on the OMS
class TestFailureExitLifecycle(unittest.TestCase):
    def setUp(self):
        self.m, self.B, self.L = make()
        self.fx = FailureExitController(self.m)
        self.inv = invalid()

    def test_decision_persisted_then_exit_on_later_quote(self):
        lid, _ = held(self.m, self.B)
        rec = self.fx.on_decision(lid, self.inv, T0)
        self.assertEqual(rec["state"], "EXIT_PENDING")
        self.assertEqual(self.L.get("failure_exit:" + lid)["decision_time"], T0.isoformat())
        self.assertEqual(len(audits(self.L, "setup_failure_decision")), 1)
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "EXIT_WORKING")
        ex = self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))
        self.assertEqual((len(ex), ex[0]["qty"]), (1, 5))
        self.assertTrue(audits(self.L, "exit_requested")[0]["why"].startswith("SETUP FAILURE"))
        self.m.on_trade(self.B.fill(ex[0]["broker_order_id"], 5, price=990.0))
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "CLOSED")
        self.assertEqual(self.m.position(lid)["realised_net"], -50.0)        # booked only from the broker fill

    def test_no_earlier_or_same_time_quote_is_used(self):
        lid, _ = held(self.m, self.B)
        self.fx.on_decision(lid, self.inv, T0)
        for t in (EARLIER, T0):
            rec = self.fx.try_exit(lid, Q, t)
            self.assertEqual(rec["state"], "EXIT_PENDING")
        self.assertFalse(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,)))
        self.assertEqual(len(audits(self.L, "setup_failure_alert")), 1)       # alert de-duplicated

    def test_missing_quote_stays_pending_and_never_fabricates(self):
        lid, _ = held(self.m, self.B)
        self.fx.on_decision(lid, self.inv, T0)
        for mk, t in ((Q, None), (Market(bid=None, ask=None, age_s=None, tick=0.05), LATER),
                      (Market(bid=999.0, ask=1000.0, age_s=60.0, tick=0.05), LATER)):
            self.assertEqual(self.fx.try_exit(lid, mk, t)["state"], "EXIT_PENDING")
        self.assertFalse(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,)))
        self.assertEqual(self.m.position(lid)["open_qty"], 5)
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "EXIT_WORKING")   # retried once data returns

    def test_unknown_decision_is_alarm_only(self):
        lid, _ = held(self.m, self.B)
        unk = XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(None, 100, 99, 100), 5)
        self.assertIsNone(self.fx.on_decision(lid, unk, T0))
        self.assertIsNone(self.fx.pending(lid))
        self.assertEqual(len(audits(self.L, "setup_failure_data_alarm")), 1)

    def test_partial_entry_cancelled_remainder_and_partial_exit(self):
        lid, i = held(self.m, self.B, qty=5, fill=2)
        self.fx.on_decision(lid, self.inv, T0)
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "CANCELLED")
        self.assertEqual(self.m.position(lid)["open_qty"], 2)
        self.fx.try_exit(lid, Q, LATER)
        ex = self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))[0]
        self.assertEqual(ex["qty"], 2)                                        # only confirmed shares are sold
        self.m.on_trade(self.B.fill(ex["broker_order_id"], 1))
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "EXIT_WORKING")   # remainder still working
        self.m.cancel(ex["intent_id"])                                       # exit order dies with 1 share left
        self.assertEqual(self.m.position(lid)["open_qty"], 1)
        self.m.clock.t += timedelta(seconds=5)
        self.assertEqual(self.fx.try_exit(lid, Q, LATER + timedelta(seconds=5))["state"], "EXIT_WORKING")
        ex2 = self.L.intents("lifecycle_id=? AND purpose='EXIT' AND state='OPEN'", (lid,))[0]
        self.assertEqual(ex2["qty"], 1)

    def test_late_fill_after_cancel_stays_protected(self):
        lid, i = held(self.m, self.B, qty=5, fill=2)
        self.fx.on_decision(lid, self.inv, T0)
        self.m.on_trade(self.B.fill(i["broker_order_id"], 1, late=True))      # cancel/fill race
        self.assertEqual(self.m.position(lid)["open_qty"], 3)
        self.fx.try_exit(lid, Q, LATER)
        self.assertEqual(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))[0]["qty"], 3)

    def test_emergency_and_deadline_exits_take_precedence(self):
        lid, _ = held(self.m, self.B)
        self.m.exit_long(lid, self.m.exit_limit(Q), Q, "EMERGENCY_STOP")       # independent path, earlier
        self.fx.on_decision(lid, self.inv, T0)
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "EXIT_PENDING")  # waits, no second order
        self.assertEqual(len(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))), 1)
        ex = self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))[0]
        self.m.on_trade(self.B.fill(ex["broker_order_id"], 5))
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "CLOSED")
        # the reverse order: failure exit working, deadline exit is refused as duplicate but nothing is delayed
        lid2, _ = held(self.m, self.B)
        self.fx.on_decision(lid2, self.inv, T0)
        self.fx.try_exit(lid2, Q, LATER)
        self.assertEqual(len(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid2,))), 1)

    def test_decision_is_idempotent(self):
        lid, _ = held(self.m, self.B)
        a = self.fx.on_decision(lid, self.inv, T0)
        b = self.fx.on_decision(lid, self.inv, LATER)
        self.assertEqual(a["decision_time"], b["decision_time"])
        self.assertEqual(len(audits(self.L, "setup_failure_decision")), 1)


class TestRecoveryAndQuoteBinding(unittest.TestCase):
    def setUp(self):
        self.m, self.B, self.L = make()
        self.fx = FailureExitController(self.m)

    def _close_partial(self):
        lid, i = held(self.m, self.B, qty=5, fill=2)
        self.fx.on_decision(lid, invalid(), T0)
        self.fx.try_exit(lid, Q, LATER)
        ex = self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))[0]
        self.m.on_trade(self.B.fill(ex["broker_order_id"], 2))
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "CLOSED")
        return lid, i

    def test_late_fill_after_closed_reopens_and_exits(self):
        lid, i = self._close_partial()
        self.m.on_trade(self.B.fill(i["broker_order_id"], 1, late=True))     # cancel/fill race lands after CLOSED
        self.m.clock.t += timedelta(seconds=10)
        rec = self.fx.try_exit(lid, Q, self.m.clock.t - timedelta(seconds=1))
        self.assertEqual((rec["state"], rec["reopened"]), ("EXIT_WORKING", 1))
        ex = self.L.intents("lifecycle_id=? AND purpose='EXIT' AND state='OPEN'", (lid,))[0]
        self.assertEqual(ex["qty"], 1)
        self.m.on_trade(self.B.fill(ex["broker_order_id"], 1))
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "CLOSED")
        self.assertEqual(self.B.holdings.get("INFY", 0), 0)                   # no oversell

    def test_restart_sweep_finds_late_exposure_and_blocks_reentry(self):
        lid, i = self._close_partial()
        self.m.on_trade(self.B.fill(i["broker_order_id"], 1, late=True))
        fx2 = FailureExitController(self.m)                                   # restart: fresh controller, same ledger
        need = fx2.reconcile_all()
        self.assertEqual([r["lifecycle_id"] for r in need], [lid])
        self.assertEqual(fx2.pending(lid)["state"], "EXIT_PENDING")
        self.assertEqual(len(audits(self.L, "setup_failure_reopened")), 1)
        cfg = {"mode": "FRESH_SETUP_V1", "cooldown_minutes": 15, "max_episodes_per_symbol_day": 3}
        self.assertIn("a setup-failure exit is pending",
                      reentry_blockers(self.m, "INFY", cfg, T0 + timedelta(hours=1), T0, 1, True, True))

    def test_crash_after_persist_resumes_cancellation(self):
        lid, i = held(self.m, self.B, qty=5, fill=2)
        real = self.m.cancel

        def crash(_iid):
            raise RuntimeError("process killed")
        self.m.cancel = crash
        with self.assertRaises(RuntimeError):
            self.fx.on_decision(lid, invalid(), T0)
        self.assertEqual(self.fx.pending(lid)["entry_cancel"], "PENDING")      # decision durable, cancel unfinished
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "PARTIAL")
        self.m.cancel = real
        fx2 = FailureExitController(self.m)
        fx2.reconcile_all()
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "CANCELLED")
        self.assertEqual(fx2.pending(lid)["entry_cancel"], "DONE")
        self.assertEqual(len(audits(self.L, "setup_failure_decision")), 1)     # not re-decided

    def test_crash_between_decision_and_index_is_atomic(self):
        import qtn.live.failure_exit as FX
        lid, i = held(self.m, self.B, qty=5, fill=2)
        real_index = FX.FailureExitController._index

        def crash(_self, _lid):
            raise RuntimeError("process killed before index write")
        FX.FailureExitController._index = crash
        try:
            with self.assertRaises(RuntimeError):
                self.fx.on_decision(lid, invalid(), T0)
        finally:
            FX.FailureExitController._index = real_index
        # all-or-nothing: no half-saved decision, no audit, nothing cancelled yet
        self.assertIsNone(self.fx.pending(lid))
        self.assertEqual((self.L.get(FX.INDEX, []), audits(self.L, "setup_failure_decision")), ([], []))
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "PARTIAL")
        fx2 = FailureExitController(self.m)                                   # restart; evaluator re-decides
        self.assertEqual(fx2.reconcile_all(), [])
        fx2.on_decision(lid, invalid(), T0)
        self.assertEqual(self.L.get(FX.INDEX), [lid])
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "CANCELLED")
        self.assertEqual(len(audits(self.L, "setup_failure_decision")), 1)

    def test_orphan_record_without_index_found_by_sweep(self):
        import qtn.live.failure_exit as FX
        lid, i = held(self.m, self.B, qty=5, fill=2)
        self.m.cancel = lambda _iid: (_ for _ in ()).throw(RuntimeError("killed during cancel"))
        with self.assertRaises(RuntimeError):
            self.fx.on_decision(lid, invalid(), T0)
        del self.m.cancel
        self.L.put(FX.INDEX, [])                                               # legacy / damaged index
        need = FailureExitController(self.m).reconcile_all()
        self.assertEqual([r["lifecycle_id"] for r in need], [lid])
        self.assertEqual(self.L.get(FX.INDEX), [lid])                         # repaired
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "CANCELLED")  # cancellation resumed
        self.assertEqual(len(audits(self.L, "setup_failure_decision")), 1)

    def test_repeated_decision_repairs_orphan_index(self):
        import qtn.live.failure_exit as FX
        lid, i = held(self.m, self.B, qty=5, fill=2)
        self.fx.on_decision(lid, invalid(), T0)
        self.L.put(FX.INDEX, [])                                               # simulate an orphaned record
        self.fx.on_decision(lid, invalid(), LATER)
        self.assertEqual(self.L.get(FX.INDEX), [lid])
        self.assertEqual(len(audits(self.L, "setup_failure_decision")), 1)
        self.assertEqual(self.fx.pending(lid)["decision_time"], T0.isoformat())   # never re-decided

    def test_unconfirmed_cancel_is_retried(self):
        lid, i = held(self.m, self.B, qty=5, fill=2)
        self.B.reachable = False
        self.fx.on_decision(lid, invalid(), T0)
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "CANCEL_REQUESTED")
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["entry_cancel"], "PENDING")   # still down: retried, pending
        self.B.reachable = True
        rec = self.fx.try_exit(lid, Q, LATER)
        self.assertEqual((rec["entry_cancel"], rec["state"]), ("DONE", "EXIT_WORKING"))
        self.assertEqual(self.L.intent(i["intent_id"])["state"], "CANCELLED")
        self.assertEqual(len(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))), 1)

    def test_quote_binding(self):
        lid, _ = held(self.m, self.B)
        self.fx.on_decision(lid, invalid(), T0)
        now = self.m.clock()
        cases = [(Q, now + timedelta(seconds=30), "future"),
                 (Q, LATER.replace(tzinfo=None), "timezone"),
                 (Market(bid=999.0, ask=1000.0, age_s=0.0, tick=0.05), now - timedelta(seconds=4), "snapshot"),
                 (Market(bid=1001.0, ask=1000.0, age_s=1.0, tick=0.05), LATER, "two-sided"),
                 (Market(bid=float("nan"), ask=1000.0, age_s=1.0, tick=0.05), LATER, "two-sided"),
                 (Q, EARLIER, "after the decision")]
        for mk, qt, word in cases:
            rec = self.fx.try_exit(lid, mk, qt)
            self.assertEqual(rec["state"], "EXIT_PENDING", word)
            self.assertTrue(any(word in a for a in rec["alerts"]), (word, rec["alerts"]))
        self.assertFalse(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,)))
        self.m.clock.t = LATER + timedelta(seconds=30)                        # quote traded after decision, now 30 s old
        rec = self.fx.try_exit(lid, Market(bid=999.0, ask=1000.0, age_s=30.0, tick=0.05), LATER)
        self.assertTrue(any("stale" in a for a in rec["alerts"]))
        self.assertFalse(self.L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,)))
        self.m.clock.t = LATER + timedelta(seconds=1)
        self.assertEqual(self.fx.try_exit(lid, Q, LATER)["state"], "EXIT_WORKING")

    def test_naive_decision_time_is_refused(self):
        lid, _ = held(self.m, self.B)
        self.assertIsNone(self.fx.on_decision(lid, invalid(), T0.replace(tzinfo=None)))
        self.assertIsNone(self.fx.pending(lid))


class TestReentry(unittest.TestCase):
    CFG = {"mode": "FRESH_SETUP_V1", "cooldown_minutes": 15, "max_episodes_per_symbol_day": 2}

    def test_reentry_isolation(self):
        m, B, L = make()
        fx = FailureExitController(m)
        lid, _ = held(m, B)
        fx.on_decision(lid, XP.evaluate("SF_STRUCTURE_15M_V1", "long", ev15(99, 100, 99, 100), 5), T0)
        args = ("INFY", self.CFG, T0 + timedelta(minutes=30), T0, 1, True, True)
        self.assertIn("a setup-failure exit is pending", reentry_blockers(m, *args))
        self.assertIn("an earlier episode still holds shares", reentry_blockers(m, *args))
        fx.try_exit(lid, Q, LATER)
        ex = L.intents("lifecycle_id=? AND purpose='EXIT'", (lid,))[0]
        self.assertIn("an order of an earlier episode is working or unresolved", reentry_blockers(m, *args))
        m.on_trade(B.fill(ex["broker_order_id"], 5, price=990.0))
        fx.try_exit(lid, Q, LATER)
        booked = m.position(lid)["realised_net"]
        self.assertEqual(reentry_blockers(m, *args), [])
        self.assertEqual(reentry_blockers(m, "INFY", self.CFG, T0 + timedelta(minutes=5), T0, 1, True, True),
                         ["cooldown not elapsed"])
        self.assertEqual(reentry_blockers(m, "INFY", self.CFG, T0 + timedelta(minutes=30), T0, 2, False, False),
                         ["episode cap reached", "no fresh setup evidence", "no new completed bar since the exit"])
        self.assertEqual(reentry_blockers(m, "INFY", {"mode": "OFF"}, T0, None, 0, True, True), ["re-entry is OFF"])
        lid2, _ = held(m, B)                                                  # new lifecycle id
        self.assertNotEqual(lid, lid2)
        m.on_trade(B.fill(m.exit_long(lid2, m.exit_limit(Q), Q, "x")["broker_order_id"], 5, price=1010.0))
        self.assertEqual(m.position(lid)["realised_net"], booked)            # first episode unchanged
        self.assertEqual(m.position(lid2)["realised_net"], 50.0)


# ------------------------------------------------------------------ fees
class TestFees(unittest.TestCase):
    def test_percent_units(self):
        self.assertAlmostEqual(F.OWNER_REPORTED["brokerage_pct"] / 100, 0.0006)
        c = {"brokerage_pct": 0.06, "basis": "PER_SIDE"}
        e = F.estimate("DELIVERY", 10, 500.0, 500.0, custom=c)              # Rs 5,000 each side
        self.assertAlmostEqual(e["brokerage"], 6.0)                           # Rs 3 per charged side

    def test_basis_ambiguity(self):
        self.assertIsNone(F.OWNER_REPORTED["basis"])
        self.assertEqual(F.OWNER_REPORTED["status"], "OWNER_REPORTED_UNVERIFIED")
        self.assertIn("error", F.estimate("DELIVERY", 10, 500.0, 500.0, custom={"brokerage_pct": 0.06, "basis": None}))
        rt = F.estimate("DELIVERY", 10, 500.0, 500.0, custom={"brokerage_pct": 0.06, "basis": "ROUND_TRIP"})
        self.assertAlmostEqual(rt["brokerage"], 3.0)                          # 0.06 % of one side, split over two
        self.assertEqual(rt["brokerage_source"], "CUSTOM_SENSITIVITY")
        self.assertEqual(F.estimate("DELIVERY", 10, 500.0, 500.0)["brokerage_source"], "OFFICIAL_SCHEDULE")

    def test_official_delivery_itemised(self):
        e = F.estimate("DELIVERY", 10, 500.0, 510.0)
        bv, sv = 5000.0, 5100.0
        self.assertEqual(e["brokerage"], 40.0)                                # Rs 20 per executed order
        self.assertAlmostEqual(e["stt"], round(0.001 * (bv + sv), 2))
        self.assertAlmostEqual(e["stamp"], round(0.00015 * bv, 2))
        self.assertAlmostEqual(e["exchange_txn"], round(0.0000307 * (bv + sv), 2))
        self.assertEqual(e["dp"], 20.0)
        txn = 0.0000307 * (bv + sv)
        self.assertAlmostEqual(e["gst"], round(0.18 * (40 + txn + 20), 2))   # GST base excludes STT/stamp/SEBI
        self.assertTrue(e["estimate_only"])

    def test_intraday_quantity_dependent_brokerage(self):
        small = F.estimate("INTRADAY", 1, 500.0, 500.0)                       # 0.1 % of 500 = 0.5 < 20
        big = F.estimate("INTRADAY", 100, 500.0, 500.0)                       # 0.1 % of 50,000 = 50 -> capped 20
        self.assertAlmostEqual(small["brokerage"], 1.0)
        self.assertAlmostEqual(big["brokerage"], 40.0)
        self.assertEqual((small["dp"], small["stt"]), (0.0, round(0.00025 * 500, 2)))

    def test_dp_grouped_per_scrip_day_not_per_fill(self):
        one = F.estimate("DELIVERY", 10, 500.0, 500.0, sell_orders=1)
        three_fills = F.estimate("DELIVERY", 10, 500.0, 500.0, sell_orders=1, dp_scrip_days=1)
        self.assertEqual(one["dp"], three_fills["dp"])
        two_orders = F.estimate("DELIVERY", 10, 500.0, 500.0, sell_orders=2)
        self.assertEqual((two_orders["dp"], two_orders["brokerage"]), (20.0, 60.0))
        self.assertEqual(F.estimate("DELIVERY", 10, 500.0, 500.0, dp_scrip_days=2)["dp"], 40.0)

    def test_round_trip_one_definition(self):
        c = {"brokerage_pct": 0.06, "basis": "ROUND_TRIP"}
        e = F.estimate("INTRADAY", 10, 500.0, 520.0, custom=c)                  # unequal legs
        self.assertAlmostEqual(e["brokerage"], round(0.0003 * 5000 + 0.0003 * 5200, 2))
        txn = 5000 * 0.0000307
        entry_brk = F.entry_cost("INTRADAY", 10, 500.0, custom=c) - (txn + 5000 * 0.000001 + 5000 * 0.00003) - txn * 0.18
        self.assertAlmostEqual(entry_brk / 1.18, 0.0003 * 5000, places=1)      # same per-leg rule as estimate

    def test_custom_and_count_validation(self):
        self.assertTrue(F.custom_brokerage_problems({"brokerage_pct": 0.06, "basis": "PER_SIDE", "min_inr": 30,
                                                     "cap_inr": 20}))
        self.assertTrue(F.custom_brokerage_problems({"brokerage_pct": float("nan"), "basis": "PER_SIDE"}))
        self.assertTrue(F.custom_brokerage_problems({"brokerage_pct": 0.06, "basis": "PER_SIDE", "cap_inr": float("inf")}))
        for kw in ({"sell_orders": 0}, {"buy_orders": 11}, {"buy_orders": 1.5}, {"dp_scrip_days": -1}):
            self.assertIn("error", F.estimate("DELIVERY", 10, 500.0, 500.0, **kw), kw)
        self.assertIn("error", F.estimate("DELIVERY", 10, float("inf"), 500.0))

    def test_invalid_inputs(self):
        self.assertIn("error", F.estimate("DELIVERY", 2.5, 500.0, 500.0))
        self.assertIn("error", F.estimate("FNO", 1, 500.0, 500.0))
        self.assertIn("error", F.estimate("DELIVERY", 1, 0, 500.0))
        self.assertTrue(F.custom_brokerage_problems({"brokerage_pct": 6, "basis": "PER_SIDE"}))


# ------------------------------------------------------------------ proposal and sizing
class TestProposal(unittest.TestCase):
    def test_unset_owner_values_block_promotion_not_preview(self):
        p, e, b = PR.validate(PROP)
        self.assertEqual(e, [])
        self.assertTrue(any("per_trade_risk_inr not set" in x for x in b))
        self.assertTrue(any("never activated" in x for x in b))
        pv = PR.preview(p, 500.0, 490.0)
        self.assertEqual(pv["official_delivery"]["binding"], "NO_ALLOCATION")

    def test_sizing_cash_and_risk(self):
        p, _, _ = PR.validate(dict(PROP, capital=dict(PROP["capital"], allocation_inr=5000, fee_reserve_inr=100,
                                                      per_trade_risk_inr=200)))
        pv = PR.preview(p, 500.0, 490.0)
        d = pv["official_delivery"]
        self.assertEqual(d["binding"], "CASH")
        self.assertLessEqual(d["qty"] * 500 + F.entry_cost("DELIVERY", d["qty"], 500.0), 4900)
        p2, _, _ = PR.validate(dict(PROP, capital=dict(PROP["capital"], allocation_inr=50000, fee_reserve_inr=0,
                                                       per_trade_risk_inr=200)))
        d2 = PR.preview(p2, 500.0, 490.0)["official_delivery"]
        self.assertEqual(d2["binding"], "RISK")
        self.assertLessEqual(d2["qty"] * 10 + d2["qty"] * 490 * 0.0005 + d2["fees"]["total"], 200)
        p3, _, _ = PR.validate(dict(PROP, capital=dict(PROP["capital"], allocation_inr=50000, fee_reserve_inr=0,
                                                       per_trade_risk_inr=30)))
        self.assertEqual(PR.preview(p3, 500.0, 490.0)["official_delivery"]["binding"], "SKIP_RISK")

    def test_nonfinite_and_malformed_refused(self):
        for v in (float("inf"), float("nan"), -1, 1e12, True, "5000"):
            self.assertTrue(PR.validate(dict(PROP, capital=dict(PROP["capital"], allocation_inr=v)))[1], v)
        for raw in (dict(PROP, capital=[1]), dict(PROP, exit="x"), dict(PROP, fees={"brokerage_mode": ["CUSTOM"]}),
                    dict(PROP, fees={"brokerage_mode": "CUSTOM", "custom": "0.06"}),
                    dict(PROP, capital=dict(PROP["capital"], allocation_inr=5000, fee_reserve_inr=5000)),
                    dict(PROP, fees={"slippage_pct": float("nan")})):
            self.assertTrue(PR.validate(raw)[1], raw)
        self.assertTrue(any("unresolved" in b for b in PR.validate(PROP)[2]))

    def test_sizing_is_bounded(self):
        p, e, _ = PR.validate(dict(PROP, capital=dict(PROP["capital"], allocation_inr=1e7, fee_reserve_inr=0)))
        self.assertEqual(e, [])
        r = PR.preview(p, 0.05, 0.04)
        self.assertLessEqual(r["official_intraday"]["qty"], PR.MAX_QTY)
        self.assertEqual(PR.size(float("inf"), 1, 100, None, None, 0, None)["binding"], "INVALID_INPUT")

    def test_validation_errors(self):
        bad = [dict(PROP, extra={}), dict(PROP, exit={"setup_failure_policy": "TR60_TECHNICAL_INVALIDATION_V2_1"}),
               dict(PROP, exit={"setup_failure_policy": "ltp < vwap"}),
               dict(PROP, reentry={"mode": "FRESH_SETUP_V1", "cooldown_minutes": 2, "max_episodes_per_symbol_day": 9}),
               dict(PROP, fees={"brokerage_mode": "CUSTOM", "custom": {"brokerage_pct": 0.06}}),
               dict(PROP, capital=dict(PROP["capital"], allocation_inr=1000, per_trade_risk_inr=2000)),
               dict(PROP, capital=dict(PROP["capital"], cash_source="GUESS"))]
        for raw in bad:
            self.assertTrue(PR.validate(raw)[1], raw)

    def test_save_load_hash_and_never_active(self):
        d = Path(tempfile.mkdtemp())
        c = Console(d, clock=Clock())
        c.save(GOOD)
        st0 = c.state()
        active_hash, settings_file = st0["policy_hash"], (d / "live" / "pilot_settings.json").read_text()
        self.assertIsNone(st0["proposal"])                                    # migration: old data has no proposal
        r = c.save_proposal(PROP)
        self.assertTrue(r["ok"] and r["active"] is False)
        st = c.state()
        self.assertEqual((st["policy_hash"], st["mode"], st["live_trading"], st["proposal_active"]),
                         (active_hash, "PAPER_SIM", False, False))
        self.assertEqual((d / "live" / "pilot_settings.json").read_text(), settings_file)
        self.assertEqual(json.loads((d / "live" / "pilot_proposal.json").read_text())["status"], "PROPOSED_NOT_ACTIVE")
        h1 = st["proposal_hash"]
        c.save_proposal(dict(PROP, exit={"setup_failure_policy": "SF_STRUCTURE_5M_2BAR_V1"}))
        self.assertNotEqual(c.state()["proposal_hash"], h1)
        self.assertFalse(c.save_proposal(dict(PROP, reentry={"mode": "ALWAYS"}))["ok"])
        self.assertEqual(Console(d, clock=Clock()).state()["proposal"]["exit"]["setup_failure_policy"],
                         "SF_STRUCTURE_5M_2BAR_V1")                           # reload from disk
        (d / "live" / "pilot_proposal.json").write_text("[1, 2]")                          # malformed file
        self.assertTrue(c.state()["proposal_errors"])
        c.save_proposal(dict(PROP, exit={"setup_failure_policy": "SF_STRUCTURE_5M_2BAR_V1"}))
        raw = json.loads((d / "live" / "pilot_proposal.json").read_text())
        raw["proposal"]["exit"]["setup_failure_policy"] = "custom: close < 1"   # hand-edited file re-validated
        (d / "live" / "pilot_proposal.json").write_text(json.dumps(raw))
        self.assertTrue(c.state()["proposal_errors"])
        self.assertEqual(len((d / "live" / "pilot_proposal_history.jsonl").read_text().splitlines()), 3)
        self.assertFalse(c.save(dict(GOOD, mode="LIVE"))["ok"])               # live still refused
        self.assertFalse((d / "live" / "AUTHORIZATION.json").exists())


class TestProposalHttp(unittest.TestCase):
    def setUp(self):
        self.httpd = make_server(Console(Path(tempfile.mkdtemp()), clock=Clock()), 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def post(self, path, body, origin=None):
        req = Request(self.base + path, json.dumps(body).encode(), method="POST",
                      headers={"Content-Type": "application/json", "Origin": origin or self.base})
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def test_routes(self):
        self.assertEqual(self.post("/api/pilot/proposal", PROP, origin="http://evil.example")[0], 403)
        code, r = self.post("/api/pilot/proposal", PROP)
        self.assertEqual((code, r["ok"], r["active"]), (200, True, False))
        code, r = self.post("/api/pilot/proposal/preview", {"proposal": PROP, "price": 500, "stop": 490})
        self.assertTrue(r["ok"] and r["estimate_only"])
        self.assertFalse(self.post("/api/pilot/proposal/preview", {"proposal": PROP})[1]["ok"])
        inf = dict(PROP, capital=dict(PROP["capital"], allocation_inr=float("inf")))       # JSON "Infinity"
        for body in ({"proposal": inf, "price": 500, "stop": 490}, {"proposal": PROP, "price": float("inf"), "stop": 1},
                     {"proposal": PROP, "price": 500, "stop": 600}, {"proposal": {"capital": "x"}}, ["not", "a", "dict"]):
            code, r = self.post("/api/pilot/proposal/preview", body)
            self.assertEqual((code, r["ok"]), (200, False), body)
        self.assertFalse(self.post("/api/pilot/proposal", inf)[1]["ok"])
        with urlopen(self.base + "/api/pilot/state", timeout=5) as resp:
            s = json.loads(resp.read())
        self.assertEqual((s["live_trading"], s["proposal_active"], s["catalog"]["recommended_policy"]),
                         (False, False, "SF_STRUCTURE_15M_V1"))
        with urlopen(self.base + "/", timeout=5) as resp:
            self.assertIn(b"PROPOSED CONFIGURATION", resp.read())


if __name__ == "__main__":
    unittest.main()
