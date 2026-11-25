"""Timestamped evidence adapter for setup-failure exits (CORE_DIAMOND_V1, paper research only).

The adapter turns timestamped 1m bars and quotes into the evidence object that `qtn.live.exit_policies.evaluate`
expects. These tests pin the no-look-ahead contract: a bar or quote that this process did not have by `now` must
never be used, and missing/ambiguous data must end as UNKNOWN (data alarm), never INVALID. Offline, no network.
"""
import random
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qtn import indicators as ind  # noqa: E402
from qtn.live import evidence_adapter as EA  # noqa: E402
from qtn.live import exit_policies as XP  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

D = datetime(2026, 11, 13, tzinfo=IST)
SYM = "TESTSYM"


def T(hh, mm, ss=0):
    return D.replace(hour=hh, minute=mm, second=ss)


def minute_bars(start, prices, vol=1000, lag_s=2):
    """One 1m bar per price, flat OHLC=price, available `lag_s` after its end."""
    out = []
    for i, p in enumerate(prices):
        s = start + timedelta(minutes=i)
        out.append({"symbol": SYM, "final": True, "start": s, "open": p, "high": p + 0.1, "low": p - 0.1, "close": p, "volume": vol,
                    "available_at": s + timedelta(minutes=1, seconds=lag_s)})
    return out


def quote(ltp, atp, ltt, recv):
    return {"symbol": SYM, "ltp": ltp, "atp": atp, "ltt": ltt, "recv": recv}


# 09:15-09:44 rising 100 -> ~101.45, 09:45-09:59 falling to ~98.6 (15m close well below session VWAP)
UP = [100 + 0.05 * i for i in range(30)]
DOWN = [100.5 - 0.13 * i for i in range(15)]
BARS = minute_bars(T(9, 15), UP + DOWN)
ENTRY = T(9, 31)
NOW = T(10, 0, 5)
FAIL_Q = [quote(98.9, 100.2, T(10, 0, 3), T(10, 0, 4))]
OK_Q = [quote(100.9, 100.2, T(10, 0, 3), T(10, 0, 4))]


def run(policy, side, bars, quotes, now=NOW, entry=ENTRY, **kw):
    ev = EA.build_evidence(policy, SYM, entry, now, bars, quotes, **kw)
    return ev, XP.evaluate(policy, side, ev, max_quote_age_s=60)


class FifteenMinute(unittest.TestCase):
    P = "SF_STRUCTURE_15M_V1"

    def test_failure_confirmed_end_to_end(self):
        ev, r = run(self.P, "long", BARS, FAIL_Q)
        self.assertEqual(r["status"], "INVALID", r)
        self.assertEqual([b["end"] for b in ev["bars"]][-1], T(10, 0))

    def test_reclaimed_vwap_is_healthy(self):
        _, r = run(self.P, "long", BARS, OK_Q)
        self.assertEqual(r["status"], "HEALTHY", r)

    def test_session_vwap_matches_indicator_on_completed_15m_bars(self):
        ev, _ = run(self.P, "long", BARS, FAIL_Q)
        groups = [BARS[i:i + 15] for i in (0, 15, 30)]
        h = [max(b["high"] for b in g) for g in groups]
        lo = [min(b["low"] for b in g) for g in groups]
        c = [g[-1]["close"] for g in groups]
        v = [sum(b["volume"] for b in g) for g in groups]
        self.assertAlmostEqual(ev["bars"][-1]["vwap"], ind.session_vwap(h, lo, c, v)[-1], places=9)

    def test_last_minute_not_yet_available_means_unknown_not_invalid(self):
        late = [dict(b) for b in BARS]
        late[-1]["available_at"] = T(10, 0, 30)            # final 09:59 bar arrived AFTER now=10:00:05
        ev, r = run(self.P, "long", late, FAIL_Q)
        self.assertEqual(r["status"], "UNKNOWN", r)
        self.assertIn("T10:00:00", " ".join(ev["adapter"]["excluded"]))

    def test_missing_minute_is_unknown_unless_resolved_no_trade(self):
        gap = [b for b in BARS if b["start"] != T(9, 50)]
        _, r = run(self.P, "long", gap, FAIL_Q)
        self.assertEqual(r["status"], "UNKNOWN", r)
        _, r2 = run(self.P, "long", gap, FAIL_Q, no_trade=[{"symbol": SYM, "minute": T(9, 50), "available_at": T(9, 51, 2),
                                                              "source": "exchange_candle_batch"}])
        self.assertEqual(r2["status"], "INVALID", r2)

    def test_gap_in_earlier_bar_makes_session_vwap_unavailable(self):
        gap = [b for b in BARS if b["start"] != T(9, 20)]
        ev, r = run(self.P, "long", gap, FAIL_Q)
        self.assertEqual(r["status"], "UNKNOWN", r)
        self.assertIsNone(ev["bars"][-1]["vwap"])

    def test_duplicate_minute_is_a_data_alarm(self):
        dup = BARS + [dict(BARS[40], close=BARS[40]["low"])]   # valid OHLC, differs, no revisions
        ev, r = run(self.P, "long", dup, FAIL_Q)
        self.assertEqual(r["status"], "UNKNOWN", r)
        self.assertTrue(any("conflicting" in a for a in ev["adapter"]["alarms"]))

    def test_quote_received_after_now_is_ignored(self):
        future = [quote(98.9, 100.2, T(10, 0, 3), T(10, 0, 9))]  # recv after now
        ev, r = run(self.P, "long", BARS, future)
        self.assertIsNone(ev["quote"])
        self.assertEqual(r["status"], "UNKNOWN", r)

    def test_latest_available_quote_is_used(self):
        qs = [quote(98.9, 100.2, T(10, 0, 1), T(10, 0, 2)), quote(100.9, 100.2, T(10, 0, 3), T(10, 0, 4)),
              quote(97.0, 100.2, T(10, 0, 6), T(10, 0, 7))]         # last one arrives after now
        ev, r = run(self.P, "long", BARS, qs)
        self.assertEqual(ev["quote"]["ltp"], 100.9)
        self.assertEqual(r["status"], "HEALTHY", r)

    def test_prior_session_bars_do_not_enter_session_vwap(self):
        prev = minute_bars(T(9, 15) - timedelta(days=1), [500.0] * 375)
        ev, _ = run(self.P, "long", prev + BARS, FAIL_Q)
        ev0, _ = run(self.P, "long", BARS, FAIL_Q)
        self.assertEqual(ev["bars"], ev0["bars"])

    def test_short_side_mirrors(self):
        inv = [dict(b, open=200 - b["open"], high=200 - b["low"], low=200 - b["high"], close=200 - b["close"])
               for b in BARS]
        q = [quote(200 - 98.9, 200 - 100.2, T(10, 0, 3), T(10, 0, 4))]
        _, r = run(self.P, "short", inv, q)
        self.assertEqual(r["status"], "INVALID", r)

    def test_input_order_does_not_matter(self):
        shuffled = list(BARS)
        random.Random(7).shuffle(shuffled)
        self.assertEqual(run(self.P, "long", shuffled, FAIL_Q)[0], run(self.P, "long", BARS, FAIL_Q)[0])

    def test_naive_timestamps_refused(self):
        with self.assertRaises(ValueError):
            EA.build_evidence(self.P, SYM, ENTRY.replace(tzinfo=None), NOW, BARS, FAIL_Q)
        bad = [dict(BARS[0], available_at=BARS[0]["available_at"].replace(tzinfo=None))] + BARS[1:]
        ev, r = run(self.P, "long", bad, FAIL_Q)              # malformed RECORD: alarm + UNKNOWN, never raise
        self.assertEqual(r["status"], "UNKNOWN", r)
        self.assertTrue(ev["adapter"]["alarms"])

    def test_bar_without_available_at_is_never_used(self):
        noarr = [dict(b) for b in BARS]
        del noarr[44]["available_at"]
        _, r = run(self.P, "long", noarr, FAIL_Q)
        self.assertEqual(r["status"], "UNKNOWN", r)


class FiveMinuteTwoBar(unittest.TestCase):
    P = "SF_STRUCTURE_5M_2BAR_V1"
    ENTRY5 = T(9, 40, 10)
    NOW5 = T(9, 55, 5)

    def quotes(self, atp_recv_lag=1):
        # exchange ATP (d_vwap) snapshots: last trade just before each 5m bar end
        qs = []
        for end in (T(9, 45), T(9, 50), T(9, 55)):
            qs.append(quote(99.0, 100.3, end - timedelta(seconds=2), end + timedelta(seconds=atp_recv_lag)))
        qs.append(quote(98.9, 100.3, T(9, 55, 3), T(9, 55, 4)))   # confirming trade AFTER the last bar end
        return qs

    def test_two_closes_below_bar_end_d_vwap_and_fresh_quote_invalid(self):
        ev, r = run(self.P, "long", BARS[:40], self.quotes(), now=self.NOW5, entry=self.ENTRY5)
        self.assertEqual([b["end"] for b in ev["bars"]][-2:], [T(9, 50), T(9, 55)])
        self.assertTrue(all(b["vwap"] == 100.3 for b in ev["bars"][-2:]))
        self.assertEqual(r["status"], "INVALID", r)

    def test_bar_end_vwap_never_falls_back_to_an_older_bar_atp(self):
        qs = self.quotes(atp_recv_lag=30)                 # 09:55 ATP snapshot arrives at 09:55:30 > now
        ev, r = run(self.P, "long", BARS[:40], qs, now=self.NOW5, entry=self.ENTRY5)
        # contract v2 (REVIEW_E2DC7C8): the 09:50 snapshot is outside the 09:50-09:55 bar -> no silent fallback
        self.assertIsNone(ev["bars"][-1]["vwap"])
        self.assertEqual(r["status"], "UNKNOWN", r)

    def test_no_atp_by_bar_end_is_unknown(self):
        qs = [quote(99.0, 100.3, T(9, 54), T(9, 54, 1))]   # nothing traded by 09:50
        _, r = run(self.P, "long", BARS[:40], qs, now=self.NOW5, entry=self.ENTRY5)
        self.assertEqual(r["status"], "UNKNOWN", r)


class Provenance(unittest.TestCase):
    def test_records_availability_and_version(self):
        ev, _ = run("SF_STRUCTURE_15M_V1", "long", BARS, FAIL_Q)
        last = ev["bars"][-1]
        self.assertEqual(last["available_at"], T(10, 0, 2))
        self.assertLessEqual(last["available_at"], NOW)
        self.assertEqual(ev["adapter"]["version"], EA.VERSION)
        self.assertEqual(ev["quote"]["received_at"], T(10, 0, 4))

    def test_unknown_policy_raises(self):
        with self.assertRaises(ValueError):
            EA.build_evidence("NONE_SUCH", SYM, ENTRY, NOW, BARS, FAIL_Q)


NT = lambda m, av, **k: dict({"symbol": SYM, "minute": m, "available_at": av, "source": "exchange_candle_batch"}, **k)


class TrustedBoundary(unittest.TestCase):
    """Cases from REVIEW_E2DC7C8 item 3/4: versions, finality, validation, provenance, symbol binding."""
    P = "SF_STRUCTURE_15M_V1"

    def status(self, bars=BARS, quotes=FAIL_Q, **kw):
        return run(self.P, "long", bars, quotes, **kw)

    def test_identical_known_duplicate_collapses(self):
        self.assertEqual(self.status(BARS + [dict(BARS[40])])[1]["status"], "INVALID")

    def test_known_revision_resolves_to_highest_revision(self):
        b = [dict(x, revision=0) for x in BARS]
        rev = dict(b[44], revision=1, close=b[44]["low"], available_at=T(10, 0, 3))
        ev, r = self.status(b + [rev])
        self.assertEqual(ev["bars"][-1]["close"], rev["close"])
        self.assertEqual(ev["bars"][-1]["available_at"], T(10, 0, 3))

    def test_future_revision_never_changes_the_decision(self):
        b = [dict(x, revision=0) for x in BARS]
        future = dict(b[44], revision=1, close=200.0, high=200.0, available_at=T(10, 1))
        self.assertEqual(self.status(b + [future])[0], self.status(b)[0])

    def test_future_records_of_every_kind_do_not_change_evidence(self):
        base = self.status()[0]
        noise = [dict(BARS[10], close=BARS[10]["low"], available_at=T(10, 5)),
                 dict(BARS[44], high=1, low=1000, available_at=T(10, 5))]
        q = FAIL_Q + [quote(150.0, 150.0, T(10, 0, 4), T(10, 0, 30))]
        ev = self.status(BARS + noise, q, no_trade=[NT(T(9, 40), T(10, 2))])[0]
        self.assertEqual(ev, base)

    def test_not_final_or_misaligned_bar_is_rejected(self):
        for mod in ({"final": False}, {"start": BARS[44]["start"] + timedelta(seconds=5)},
                    {"available_at": T(9, 59, 10)}):                    # "available" before 09:59 bar ended
            b = [dict(x) for x in BARS]
            b[44] = dict(b[44], **mod)
            self.assertEqual(self.status(b)[1]["status"], "UNKNOWN", mod)

    def test_impossible_ohlc_alone_never_confirms_failure(self):
        lo = BARS[44]["low"]
        for mod in ({"high": lo - 0.5}, {"open": BARS[44]["high"] + 1}, {"close": lo - 0.2},
                    {"high": lo, "low": BARS[44]["high"]}):
            b = [dict(x) for x in BARS]
            b[44] = dict(b[44], **mod)
            ev, r = self.status(b)
            self.assertEqual(r["status"], "UNKNOWN", mod)
            self.assertTrue(any("impossible OHLC" in a for a in ev["adapter"]["alarms"]), mod)

    def test_malformed_values_never_confirm_failure(self):
        cases = [{"close": float("nan")}, {"open": float("inf")}, {"low": -1.0}, {"close": True},
                 {"volume": -5}, {"volume": float("nan")}, {"high": 0.0}, {"revision": "2"}]
        for mod in cases:
            b = [dict(x) for x in BARS]
            b[44] = dict(b[44], **mod)
            ev, r = self.status(b)
            self.assertEqual(r["status"], "UNKNOWN", mod)
            self.assertTrue(ev["adapter"]["alarms"], mod)

    def test_other_symbol_records_are_never_combined(self):
        b = [dict(x) for x in BARS]
        b[44] = dict(b[44], symbol="OTHER")
        self.assertEqual(self.status(b)[1]["status"], "UNKNOWN")
        q = [dict(FAIL_Q[0], symbol="OTHER")]
        ev, r = self.status(BARS, q)
        self.assertIsNone(ev["quote"])
        self.assertEqual(r["status"], "UNKNOWN")
        gap = [x for x in BARS if x["start"] != T(9, 50)]
        self.assertEqual(self.status(gap, no_trade=[NT(T(9, 50), T(9, 51, 2), symbol="OTHER")])[1]["status"],
                         "UNKNOWN")

    def test_no_trade_resolution_needs_time_source_and_session(self):
        gap = [x for x in BARS if x["start"] != T(9, 50)]
        bad = [NT(T(9, 50), T(10, 1)),                                   # known only after now
               NT(T(9, 50), T(9, 50, 30)),                               # before the minute ended
               NT(T(9, 50), T(9, 51, 2), source="caller_guess"),         # unapproved source
               NT(T(9, 50) - timedelta(days=1), T(9, 51, 2) - timedelta(days=1))]   # other session
        for rec in bad:
            self.assertEqual(self.status(gap, no_trade=[rec])[1]["status"], "UNKNOWN", rec)
        ev, r = self.status(gap, no_trade=[NT(T(9, 50), T(9, 51, 2))])
        self.assertEqual(r["status"], "INVALID")

    def test_bar_and_no_trade_for_same_minute_conflict(self):
        ev, r = self.status(no_trade=[NT(T(9, 50), T(9, 51, 2))])
        self.assertEqual(r["status"], "UNKNOWN")
        self.assertTrue(any("both a bar and a no-trade" in a for a in ev["adapter"]["alarms"]))

    def test_aggregate_availability_includes_late_resolution(self):
        gap = [x for x in BARS if x["start"] != T(9, 50)]
        ev, _ = self.status(gap, no_trade=[NT(T(9, 50), T(10, 0, 4))])
        self.assertEqual(ev["bars"][-1]["available_at"], T(10, 0, 4))

    def test_quote_received_before_it_traded_is_unusable(self):
        ev, r = self.status(BARS, [quote(98.9, 100.2, T(10, 0, 3), T(10, 0, 1))])
        self.assertIsNone(ev["quote"])
        self.assertEqual(r["status"], "UNKNOWN")


class FiveMinuteReferences(unittest.TestCase):
    P = "SF_STRUCTURE_5M_2BAR_V1"

    def test_previous_session_atp_never_prices_today(self):
        y = timedelta(days=1)
        qs = [quote(99, 500, T(15, 29) - y, T(15, 29, 1) - y), quote(98.9, 100.3, T(9, 55, 3), T(9, 55, 4))]
        ev, r = run(self.P, "long", BARS[:40], qs, now=T(9, 55, 5), entry=T(9, 40, 10))
        self.assertTrue(all(b["vwap"] is None for b in ev["bars"][-2:]))
        self.assertEqual(r["status"], "UNKNOWN")

    def test_aggregate_availability_includes_delayed_reference_quote(self):
        qs = [quote(99.0, 100.3, T(9, 49, 58), T(9, 50, 1)), quote(99.0, 100.3, T(9, 54, 58), T(9, 55, 4)),
              quote(98.9, 100.3, T(9, 55, 3), T(9, 55, 4))]
        ev, r = run(self.P, "long", BARS[:40], qs, now=T(9, 55, 5), entry=T(9, 40, 10))
        self.assertEqual(ev["bars"][-1]["available_at"], T(9, 55, 4))
        self.assertEqual(r["status"], "INVALID")


class CumulativeVwapAvailability(unittest.TestCase):
    """REVIEW_C81FE6A: a 15m session-VWAP bar depends on EVERY earlier 15m group today, so its available_at must
    be at least the latest availability of any input that fed the cumulative VWAP."""
    P = "SF_STRUCTURE_15M_V1"

    def test_delayed_earlier_bar_propagates(self):
        b = [dict(x) for x in BARS]
        b[0]["available_at"] = T(10, 0, 4)                      # 09:15 minute arrived late
        ev, r = run(self.P, "long", b, FAIL_Q)
        self.assertEqual([x["available_at"] for x in ev["bars"]], [T(10, 0, 4)] * 3)
        self.assertEqual(r["status"], "INVALID")                # still known by now=10:00:05

    def test_delayed_earlier_no_trade_resolution_propagates(self):
        gap = [x for x in BARS if x["start"] != T(9, 20)]
        ev, _ = run(self.P, "long", gap, FAIL_Q, no_trade=[NT(T(9, 20), T(10, 0, 3))])
        self.assertEqual(ev["bars"][-1]["available_at"], T(10, 0, 3))

    def test_five_minute_bars_do_not_inherit_unrelated_history(self):
        b = [dict(x) for x in BARS[:40]]
        b[0]["available_at"] = T(9, 55, 3)                      # 09:15 is not an input of the 09:50-09:55 bar
        qs = [quote(99.0, 100.3, T(9, 49, 58), T(9, 50, 1)), quote(99.0, 100.3, T(9, 54, 58), T(9, 54, 59)),
              quote(98.9, 100.3, T(9, 55, 3), T(9, 55, 4))]
        ev, _ = run("SF_STRUCTURE_5M_2BAR_V1", "long", b, qs, now=T(9, 55, 5), entry=T(9, 40, 10))
        self.assertEqual(ev["bars"][-1]["available_at"], T(9, 55, 2))


if __name__ == "__main__":
    unittest.main()
