"""Exit protection during warm-up (QTN_PROTECT_DURING_WARMUP=1; default off).

Before this change the engine loop evaluates no minute boundary until the whole universe's history is loaded: open
positions get only tick-level stops, with no completed-bar stop evidence, no time exit and no staleness marking. A
restart also lets the first live-built bar move a position's evidence cursor past the downtime gap, so stop breaches
in bars backfilled later are never tested. With the flag:
* protective_step evaluates OPEN positions only (no families, no entries, no evidence rows, entry cursor untouched);
* completed-bar evidence is used only for members whose required downloads SUCCEEDED and validated (protected_ready);
  a failed, empty, invalid or partial download leaves the member unready (retried, reported), while tick stops,
  targets and time exits never wait for it;
* bars completed before the member's data became available (restart gap or delayed download) are OFFLINE evidence:
  a breach there becomes an exit request at detection, priced by the first fresh trade after that decision, never a
  fill backdated to the stop; bars observed in time keep the ordinary bar-touch simulation;
* exit families, health/structure checks and standing-book signals are DEFERRED until the universe is ready and are
  reported as such (protection_status);
* exit latency is measured (receipt -> decision, boundary -> decision), not bounded.
"""
import json
import sys
import unittest
from unittest import mock
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import fixture  # noqa: E402
from qtn.bars import Bar  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST  # noqa: E402
from tests.test_engine import MAIN, inject, long_snap  # noqa: E402


# Test isolation (20 Nov): these fixture desks simulate past sessions but load the sizing policy against the real
# clock from the checkout's live data/ folder. From the policy's effective date that turned every fixture entry into
# a sizing reservation. Keep these legacy-quantity fixtures independent of the operator's live policy file.
from unittest.mock import patch as _patch_policy  # noqa: E402
_NO_LIVE_SIZING_POLICY = _patch_policy('qtn.paper_quantity.load_policy', return_value=None)


def setUpModule():
    _NO_LIVE_SIZING_POLICY.start()


def tearDownModule():
    _NO_LIVE_SIZING_POLICY.stop()

D = datetime(2026, 10, 16).date()
FAMS = ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR")
SHADOW = json.loads((ROOT / "rules" / "native_v1_shadow.json").read_text())


def at(h, m, s=0):
    return datetime(D.year, D.month, D.day, h, m, s, tzinfo=IST)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def desk_with_position(protect=True, started=None, L=None):
    """A position opened by an earlier process (persisted), then a new process started at `started`."""
    L = L or Ledger(":memory:")
    d0 = Desk(Config({"HOME": "/tmp"}), L, fixture.fixture_members(), [MAIN, SHADOW], D, "fixture", known_fields())
    r = d0.runners[0]
    m = d0.members[0]
    B = at(10, 0)
    inject(r, m["symbol"], B, FAMS)
    r.evaluate_bucket(m["symbol"], m["instrument_key"], B, long_snap(),
                      {"ltp": 105.0, "recv": B + timedelta(seconds=3), "ltt": B + timedelta(seconds=3)}, True,
                      B + timedelta(seconds=4))
    (p,) = r.finalize_boundary(B, "x")
    clock = Clock(started or at(11, 30))
    cfg = Config({"HOME": "/tmp", "QTN_PROTECT_DURING_WARMUP": "1" if protect else "0"})
    d = Desk(cfg, L, fixture.fixture_members(), [MAIN, SHADOW], D, "fixture", known_fields(), clock=clock)
    return d, d.runners[0], m, clock


def pos(r):
    (p,) = r.positions.values()
    return p


def bar(h, m, o, hi, lo, c):
    return Bar(at(h, m), 1, o, hi, lo, c, 1000, "rest")


class ConfigFlag(unittest.TestCase):
    def test_default_off(self):
        # Isolated from the operator's real .env (which enables the flag once B is activated).
        with mock.patch("qtn.config._load_dotenv", return_value={}):
            self.assertFalse(Config({"HOME": "/tmp"}).protect_during_warmup)
        self.assertTrue(Config({"HOME": "/tmp", "QTN_PROTECT_DURING_WARMUP": "1"}).protect_during_warmup)


class ProtectiveStep(unittest.TestCase):
    def test_time_exit_runs_during_warmup_without_touching_the_entry_cursor(self):
        d, r, m, clock = desk_with_position(started=at(15, 18))
        clock.t = at(15, 21)
        d.quotes[m["instrument_key"]] = {"ltp": 106.0, "recv": at(15, 20, 30), "ltt": at(15, 20, 30)}
        d.protective_step(clock.t)
        self.assertEqual(pos(r)["exit_reason"], "TIME EXIT 15:20")
        self.assertIsNone(d.last_boundary)
        self.assertIsNone(d.live_since)
        self.assertEqual(len(r.positions), 1)                     # no entry evaluated

    def test_delayed_bar_breach_is_a_request_at_detection_not_a_retrospective_booking(self):
        # Astra 4 Nov: start 11:00, breach in the 11:05 REST bar, member ready only at 11:07, step at 11:08, no quotes.
        d, r, m, clock = desk_with_position(started=at(11, 0))
        p = pos(r)
        k = m["instrument_key"]
        d.bars[k].m1[at(11, 5)] = bar(11, 5, 105.0, 105.1, p["trailing_stop"] - 0.5, 104.0)
        clock.t = at(11, 7)
        d.protective_step(clock.t)
        self.assertEqual(p["paper_state"], "OPEN")                 # member data not complete: no bar evidence
        d.mark_protected_ready(k)                                  # data available from 11:07
        clock.t = at(11, 8)
        d.protective_step(clock.t)
        self.assertFalse(p["return_frozen"])                       # never booked at 11:06 at the stop
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        self.assertEqual(p["exit_pending_reason"], "STOP BREACHED WHILE OFFLINE")
        self.assertEqual(datetime.fromisoformat(p["exit_pending_since"]), at(11, 8))   # detection time
        # a trade printed before the decision does not price it; the first fresh one after it does
        d.on_quote({"key": k, "ltp": 104.5, "recv": at(11, 8, 20), "ltt": at(11, 7, 50), "vtt": 1200})
        self.assertFalse(p["return_frozen"])
        d.on_quote({"key": k, "ltp": 104.4, "recv": at(11, 8, 31), "ltt": at(11, 8, 30), "vtt": 1300})
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["exit_price"], 104.4)

    def test_timely_bar_after_readiness_keeps_ordinary_bar_simulation(self):
        d, r, m, clock = desk_with_position(started=at(11, 0))
        p = pos(r)
        k = m["instrument_key"]
        clock.t = at(11, 1)
        d.mark_protected_ready(k)                                  # data available from 11:01
        d.bars[k].m1[at(11, 5)] = bar(11, 5, 105.0, 105.1, p["trailing_stop"] - 0.5, 104.0)
        clock.t = at(11, 6, 3)
        d.protective_step(clock.t)
        self.assertTrue(p["return_frozen"])                        # observed in time: unchanged bar-touch policy
        self.assertIn("STOP", p["exit_reason"])

    def test_disabled_flag_does_nothing(self):
        d, r, m, clock = desk_with_position(protect=False, started=at(15, 18))
        clock.t = at(15, 21)
        d.quotes[m["instrument_key"]] = {"ltp": 106.0, "recv": at(15, 20, 30), "ltt": at(15, 20, 30)}
        d.protective_step(clock.t)
        self.assertEqual(pos(r)["paper_state"], "OPEN")

    def test_duplicate_steps_are_idempotent(self):
        d, r, m, clock = desk_with_position(started=at(15, 18))
        clock.t = at(15, 21)
        d.quotes[m["instrument_key"]] = {"ltp": 106.0, "recv": at(15, 20, 30), "ltt": at(15, 20, 30)}
        d.protective_step(clock.t)
        first = dict(pos(r))
        d.protective_step(clock.t)
        d.protective_step(clock.t)
        self.assertEqual(pos(r)["exit_time"], first["exit_time"])
        self.assertEqual(pos(r)["exit_price"], first["exit_price"])


class StaleQuotes(unittest.TestCase):
    def test_stale_quote_leaves_time_exit_pending_until_a_fresh_trade(self):
        d, r, m, clock = desk_with_position(started=at(15, 18))
        k = m["instrument_key"]
        d.quotes[k] = {"ltp": 106.0, "recv": at(15, 10, 0), "ltt": at(15, 10, 0)}    # old trade, no new print
        clock.t = at(15, 21)
        d.protective_step(clock.t)
        p = pos(r)
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        self.assertFalse(p["return_frozen"])
        d.on_quote({"key": k, "ltp": 106.2, "recv": at(15, 21, 10), "ltt": at(15, 21, 9), "vtt": 2000})
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["exit_price"], 106.2)


def daily_rows(n):
    """Upstox daily candles, newest first, all before the session."""
    return [[(datetime(2026, 10, 15, tzinfo=IST) - timedelta(days=i)).isoformat(), 100, 102, 99, 101, 1000, 0]
            for i in range(n)]


def minute_rows(start, n):
    return [[(start + timedelta(minutes=i)).isoformat(), 105, 105.5, 104.8, 105.2, 100, 0] for i in range(n)]


class NoWait:
    """Stop event that is never set and never sleeps (so _fetch retries run instantly)."""
    def is_set(self):
        return False

    def wait(self, t):
        return False


class FakeRuntime:
    """Runtime stand-in: the real prioritise_open_positions/_load_protection_data/_fetch, scripted client."""
    def __init__(self, d, daily=None, intra=None, today=None, fail=()):
        from qtn import app as A
        self.desk, self.session, self.bootstrap_state, self.stop = d, D, {"errors": []}, NoWait()
        resp = {"days": daily, "minutes_prior": intra, "today": today}
        fail = set(fail)

        class Client:
            def historical_candles(_, key, unit, n, to_d, from_d):
                kind = "days" if unit == "days" else "minutes_prior"
                if kind in fail:
                    raise A.UpstoxError("network", "timeout")
                return resp[kind]

            def intraday_candles(_, key, unit, n):
                if "today" in fail:
                    raise A.UpstoxError("network", "timeout")
                return resp["today"]
        self.client = Client()
        for name in ("_fetch", "prioritise_open_positions", "_load_protection_data"):
            setattr(self, name, getattr(A.Runtime, name).__get__(self))


def healthy(d, **kw):
    args = dict(daily=daily_rows(40), intra=minute_rows(datetime(2026, 10, 15, 9, 15, tzinfo=IST), 30),
                today=minute_rows(at(9, 15), 100))                 # 09:15-10:54, now 10:56
    args.update(kw)
    return FakeRuntime(d, **args)


class AppWiring(unittest.TestCase):
    def setUp(self):
        self.d, self.r, self.m, self.clock = desk_with_position(started=at(11, 0))
        self.clock.t = at(10, 56)
        self.k = self.m["instrument_key"]

    def test_open_position_members_are_loaded_first_and_marked_ready(self):
        rt = healthy(self.d)
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        self.assertEqual(self.d.protected_ready, {self.k})
        st = rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]
        self.assertTrue(st["ready"])
        self.assertEqual(st["missing"], [])

    def test_failed_today_download_is_not_ready(self):
        # Astra 4 Nov: a network error still produced a readiness callback
        rt = healthy(self.d, fail={"today"})
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        self.assertNotIn(self.k, self.d.protected_ready)
        st = rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]
        self.assertFalse(st["ready"])
        self.assertIn("today_intraday", st["missing"])
        self.assertTrue(rt.bootstrap_state["protected_positions"]["errors"])

    def test_exhausted_retries_report_attempts_and_stay_unready(self):
        rt = healthy(self.d, fail={"days"})
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        st = rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]
        self.assertFalse(st["ready"])
        self.assertEqual(st["attempts"], 2)                         # protection rounds; each _fetch has its own retries
        self.assertIn("daily_history", st["missing"])

    def test_retry_succeeds_on_a_later_round(self):
        rt = healthy(self.d)
        real = rt.client.intraday_candles
        n = {"c": 0}

        def flaky(*a):
            n["c"] += 1
            if n["c"] == 1:
                from qtn.upstox import UpstoxError
                raise UpstoxError(503, "unavailable")           # not retried inside _fetch: fails round 1
            return real(*a)
        rt.client.intraday_candles = flaky
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        self.assertIn(self.k, self.d.protected_ready)
        self.assertEqual(rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]["attempts"], 2)

    def test_partial_daily_history_is_not_ready(self):
        rt = healthy(self.d, daily=daily_rows(5))
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        self.assertNotIn(self.k, self.d.protected_ready)
        self.assertIn("daily_history", rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]["missing"])

    def test_empty_or_invalid_today_candles_are_not_ready(self):
        bad = [[at(9, 15).isoformat(), 105, 104, 106, 105, 100, 0]]          # high < low
        for rows in ([], bad):
            d, r, m, clock = desk_with_position(started=at(11, 0))
            rt = healthy(d, today=rows)
            rt.prioritise_open_positions(d.members, True, now=at(10, 56))
            self.assertNotIn(m["instrument_key"], d.protected_ready, rows)

    def test_today_data_ending_well_before_now_is_not_ready(self):
        rt = healthy(self.d, today=minute_rows(at(9, 15), 30))                      # 09:15-09:44 only, now 10:56
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        self.assertNotIn(self.k, self.d.protected_ready)
        self.assertIn("today_coverage", rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]["missing"])

    def test_internal_gap_is_a_visible_warning_not_claimed_coverage(self):
        rows = minute_rows(at(9, 15), 30) + minute_rows(at(10, 5), 50)          # 09:45-10:04 missing, ends 10:54
        rt = healthy(self.d, today=rows)
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        st = rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]
        self.assertTrue(st["ready"])                                     # freshness passes ...
        self.assertEqual(st["coverage"]["largest_internal_gap_min"], 20)
        self.assertIn("INTERNAL_GAP_UNVERIFIED", st["warnings"])         # ... but the gap is reported, not hidden
        self.assertIn("not proof of complete", st["coverage"]["note"])

    def test_contiguous_today_data_has_no_gap_warning(self):
        rt = healthy(self.d)
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        st = rt.bootstrap_state["protected_positions"]["members"][self.m["symbol"]]
        self.assertEqual(st["warnings"], [])
        self.assertEqual(st["coverage"]["today_candles"], 100)

    def test_unready_member_keeps_tick_and_time_protection(self):
        rt = healthy(self.d, fail={"today"})
        rt.prioritise_open_positions(self.d.members, True, now=at(10, 56))
        stop = pos(self.r)["trailing_stop"]
        self.d.on_quote({"key": self.k, "ltp": stop - 0.2, "recv": at(10, 57, 1), "ltt": at(10, 57, 0), "vtt": 9000})
        self.assertTrue(pos(self.r)["return_frozen"])                     # the trade itself is still tested

    def test_failure_does_not_mark_ready_out_of_session(self):
        rt = healthy(self.d, fail={"days"})
        rt.prioritise_open_positions(self.d.members, False, now=at(8, 50))
        self.assertNotIn(self.k, self.d.protected_ready)


class CapabilityReport(unittest.TestCase):
    def test_status_lists_available_and_deferred_protections(self):
        d, r, m, clock = desk_with_position(started=at(11, 0))
        st = d.protection_status()
        self.assertEqual(st["identity"], "WARMUP_EXIT_PROTECTION_V2")
        self.assertEqual(st["activated_ist"], at(11, 0).isoformat())
        self.assertIn("exit_families", st["deferred_until_ready"])
        self.assertIn("health_structure_check", st["deferred_until_ready"])
        self.assertIn("tick_stop_and_target", st["always"])
        self.assertIn("time_exit", st["always"])
        self.assertIn("completed_bar_stop", st["per_member_when_ready"])
        self.assertFalse(desk_with_position(protect=False)[0].protection_status()["enabled"])


class RestartGap(unittest.TestCase):
    def _gap_desk(self, protect):
        d, r, m, clock = desk_with_position(protect=protect, started=at(11, 30))
        p = pos(r)
        k = m["instrument_key"]
        stop = p["trailing_stop"]
        # the process restarted at 11:30; the first live tick builds the 11:30 bar, well above the stop
        d.on_quote({"key": k, "ltp": stop + 2.0, "recv": at(11, 30, 5), "ltt": at(11, 30, 4), "vtt": 1000})
        d.on_quote({"key": k, "ltp": stop + 2.1, "recv": at(11, 31, 5), "ltt": at(11, 31, 4), "vtt": 1100})
        return d, r, m, clock, p, k, stop

    def test_live_bar_does_not_skip_the_downtime_gap(self):
        d, r, m, clock, p, k, stop = self._gap_desk(True)
        self.assertLess(datetime.fromisoformat(p["evidence_until"]), at(11, 0))
        # today's backfill arrives later: the stop was breached at 11:00 while the process was down
        d.ingest_backfill(k, [[at(11, 0).isoformat(), stop + 0.2, stop + 0.3, stop - 0.8, stop - 0.5, 5000, 0]],
                          covered_until=at(11, 30))
        d.mark_protected_ready(k)
        clock.t = at(11, 32)
        d.protective_step(clock.t)
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        self.assertEqual(p["exit_pending_reason"], "STOP BREACHED WHILE OFFLINE")
        self.assertFalse(p["return_frozen"])                     # never booked at the stop of a bar nobody watched
        d.on_quote({"key": k, "ltp": stop + 1.5, "recv": at(11, 32, 10), "ltt": at(11, 32, 9), "vtt": 1300})
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["exit_price"], stop + 1.5)             # first fresh trade after recovery
        self.assertEqual(p["exit_reason"], "STOP BREACHED WHILE OFFLINE")

    def test_legacy_characterisation_gap_is_skipped(self):
        d, r, m, clock, p, k, stop = self._gap_desk(False)
        self.assertGreaterEqual(datetime.fromisoformat(p["evidence_until"]), at(11, 30))


class OfflineCatchUp(unittest.TestCase):
    def test_member_ready_after_the_cursor_passed_still_treats_gap_bars_as_offline(self):
        d, r, m, clock = desk_with_position(started=at(11, 30))
        p, k = pos(r), m["instrument_key"]
        clock.t = at(11, 40)
        d.protective_step(clock.t)                                 # cursor at 11:40, member not ready yet
        d.ingest_backfill(k, [[at(11, 0).isoformat(), 105.0, 105.0, p["trailing_stop"] - 1, 104.0, 100, 0]],
                          covered_until=at(11, 30))
        d.mark_protected_ready(k)
        clock.t = at(11, 41)
        d.protective_step(clock.t)
        self.assertEqual(p["exit_pending_reason"], "STOP BREACHED WHILE OFFLINE")
        self.assertFalse(p["return_frozen"])


class Latency(unittest.TestCase):
    def test_quote_and_boundary_exit_latency_is_measured(self):
        d, r, m, clock = desk_with_position(started=at(11, 0))
        k = m["instrument_key"]
        stop = pos(r)["trailing_stop"]
        d.mark_protected_ready(k)
        d.on_quote({"key": k, "ltp": stop - 0.2, "recv": at(11, 2, 1), "ltt": at(11, 2, 0), "vtt": 1000})
        self.assertTrue(pos(r)["return_frozen"])
        self.assertEqual(len(d.lat["exit_decision_ms"]), 1)
        self.assertIn("exit_decision_ms", d.latency())


if __name__ == "__main__":
    unittest.main()
