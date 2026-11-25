"""Regressions for the 2026-10-21 handover audit (findings 3, 4, 6, 7, 8, 10, 11). Written before the fixes."""
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import eod, lab  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST  # noqa: E402
from tests.test_engine import MAIN  # noqa: E402
from tools import exit_variant_replay as X  # noqa: E402

D = datetime(2026, 10, 16).date()
MEMBERS = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]


def at(h, m, s=0):
    return datetime(D.year, D.month, D.day, h, m, s, tzinfo=IST)


def desk_at(t):
    return Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), MEMBERS, [MAIN], D, "upstox", known_fields(),
                clock=lambda: t)


class F3WarmUpState(unittest.TestCase):
    def test_streaming_before_any_live_boundary_is_warming_up_not_live(self):
        d = desk_at(at(10, 30))
        d.feed_state = "STREAMING"
        d.quotes["NSE_EQ|A"] = {"recv": at(10, 29, 58), "ltp": 1.0}
        self.assertIsNone(d.live_since)
        self.assertEqual(d.status()["feed_state"], "WARMING UP")

    def test_live_after_first_live_boundary(self):
        d = desk_at(at(10, 30))
        d.feed_state = "STREAMING"
        d.quotes["NSE_EQ|A"] = {"recv": at(10, 29, 58), "ltp": 1.0}
        d.live_since = d.last_boundary = at(10, 30)
        self.assertEqual(d.status()["feed_state"], "LIVE")


class F4EodReportState(unittest.TestCase):
    def test_coverage_unknown_without_boundary_is_a_warning(self):
        cov = eod.data_coverage(desk_at(at(10, 30)))
        self.assertTrue(any("UNKNOWN" in w for w in cov["warnings"]), cov["warnings"])

    def test_intraday_report_is_provisional(self):
        d = desk_at(at(10, 29, 19))
        st = eod.report_state(d, at(10, 29, 19), {"warnings": []})
        self.assertEqual(st["state"], "INTRADAY PROVISIONAL")
        self.assertEqual(st["generated_ist"], at(10, 29, 19).isoformat(timespec="seconds"))

    def test_after_close_with_warnings_is_data_incomplete_and_clean_is_final(self):
        d = desk_at(at(15, 40))
        d.last_boundary = at(15, 30)
        self.assertEqual(eod.report_state(d, at(15, 40), {"warnings": ["x"]})["state"], "DATA INCOMPLETE")
        self.assertEqual(eod.report_state(d, at(15, 40), {"warnings": []})["state"], "FINAL")
        d.last_boundary = at(14, 0)
        self.assertEqual(eod.report_state(d, at(15, 40), {"warnings": []})["state"], "DATA INCOMPLETE")


class F7ReplayStats(unittest.TestCase):
    def test_unresolved_marks_are_not_wins_or_booked(self):
        s = X.stats([{"ret": 1.0, "peak": 1.0, "closed": False, "reason": "UNRESOLVED"}])
        self.assertEqual(s["closed"], 0)
        self.assertIsNone(s["closed_win_pct"])
        self.assertIsNone(s["booked_mean_pct"])
        self.assertEqual(s["open_positive_pct"], 100.0)
        self.assertEqual(s["marked_mean_pct"], 1.0)


class F8Coverage(unittest.TestCase):
    def test_single_minute_is_not_a_15m_bar_on_uncovered_days(self):
        bars = [X.Bar1(at(9, 15) + timedelta(minutes=15 * k), 100, 101, 99, 100, 10) for k in range(20)]
        lv = X.Levels(bars)                      # ledger-only: missing minutes are UNKNOWN
        vwap, atr = lv.at(at(14, 15), "m15_session_vwap", "m15_atr14")
        self.assertIsNone(atr)
        self.assertIsNone(vwap)

    def test_covered_day_missing_minutes_are_no_trade(self):
        bars = [X.Bar1(at(9, 15) + timedelta(minutes=15 * k), 100, 101, 99, 100, 10) for k in range(20)]
        lv = X.Levels(bars, covered_days={D})
        vwap, atr = lv.at(at(14, 15), "m15_session_vwap", "m15_atr14")
        self.assertIsNotNone(atr)

    def test_full_session_needs_375_minutes_or_a_covered_batch(self):
        bars = [X.Bar1(at(9, 15) + timedelta(minutes=k), 1, 1, 1, 1, 1) for k in range(300)]
        self.assertFalse(X.full_session(bars, covered=False))
        self.assertTrue(X.full_session(bars, covered=True))


class F6ExitFamilyReplay(unittest.TestCase):
    def test_exit_family_event_exits_at_next_bar_open(self):
        bars = [X.Bar1(at(10, 0) + timedelta(minutes=k), 100 + k * 0.1, 100.2 + k * 0.1, 99.9 + k * 0.1, 100 + k * 0.1, 10)
                for k in range(1, 30)]
        p = {"side": "long", "entry_price": 100.0, "entry_time": at(10, 0, 30), "initial_stop": 98.0,
             "target1": None, "target2": None}
        r = X.walk(p, bars, {}, exit_events=[at(10, 10)])
        self.assertEqual(r["reason"], "EXIT FAMILY")
        self.assertEqual(r["exit_time"], "10:10")
        self.assertAlmostEqual(r["ret"], 1.0, places=6)       # open of the 10:10 bar = 101.0

    def test_events_before_entry_are_ignored(self):
        bars = [X.Bar1(at(10, 0) + timedelta(minutes=k), 100, 100.1, 99.9, 100, 10) for k in range(1, 5)]
        p = {"side": "long", "entry_price": 100.0, "entry_time": at(10, 0, 30), "initial_stop": 98.0,
             "target1": None, "target2": None}
        self.assertEqual(X.walk(p, bars, {}, exit_events=[at(10, 0)])["reason"], "UNRESOLVED")


class RestartAuditTrail(unittest.TestCase):
    """2026-10-21: restarts at 10:28 and 10:54 re-evaluated the morning as backfill (live=0, no as-of quotes) and
    INSERT OR REPLACE overwrote every live funnel row up to 10:50 (e.g. LTTS DIAMOND/INVALID_OR_EXCESSIVE_STOP_DISTANCE
    became WATCHLIST/REQUIRED_UNKNOWN). A backfill row may fill a gap but never replaces a live row."""

    def test_backfill_funnel_row_never_overwrites_live_row(self):
        L = Ledger(":memory:")
        key = ("main@h", "2026-10-21", "LTTS", "long", "2026-10-21T09:20:00+05:30")
        L.add_funnel([key + ("DIAMOND", '["INVALID_OR_EXCESSIVE_STOP_DISTANCE"]', "{}", "[]", 1)])
        L.add_funnel([key + ("WATCHLIST", '["REQUIRED_UNKNOWN:STRUCTURE"]', "{}", "[]", 0)])
        row = L.q("SELECT classification, live FROM funnel")[0]
        self.assertEqual((row["classification"], row["live"]), ("DIAMOND", 1))
        L.add_funnel([key[:4] + ("2026-10-21T09:25:00+05:30", "WATCHLIST", "[]", "{}", "[]", 0)])   # gap: kept
        self.assertEqual(len(L.q("SELECT 1 FROM funnel")), 2)


class F11Governance(unittest.TestCase):
    def test_flat_band_disclosed_with_exact_signs(self):
        L = Ledger(":memory:")
        for i, b in enumerate((-0.1, 0.0, 0.3)):
            L.upsert_position({"id": "p%d" % i, "strategy": "s", "session_date": "2026-10-16", "symbol": "X%d" % i,
                               "side": "long", "rules_version": "v", "paper_state": "EXITED", "ruleset_hash": "h",
                               "return_frozen": True, "booked_pct": b, "entry_time": "2026-10-16T10:00:00+05:30",
                               "families": []}, "now")
        out = eod.learn(L, "2026-10-16")
        self.assertEqual(out["flat_band_pct"], 0.25)
        g = out["groups"][0]
        self.assertEqual((g["booked_negative"], g["booked_zero"], g["booked_positive"]), (1, 1, 1))
        self.assertEqual(g["FLAT"], 2)

    def test_rule_lab_counts_only_completed_sessions_as_comparable(self):
        L = Ledger(":memory:")
        base = {"config_hash": "h", "rules_version": "v", "shadow": False, "total_entry_value": 1, "booked_pnl": 0,
                "positions": 1, "overall_day_pct": 0, "coverage_pct": 100, "status": "COMPLETE"}
        for sid, role in (("main@h", "MAIN"), ("sh@k", "SHADOW")):
            # 16th: summaries written at 15:30 IST (10:00 UTC) -> completed; 19th: last write 10:29 IST -> intraday only
            L.save_summary(sid, "2026-10-16", dict(base, role=role, shadow=role != "MAIN"), "2026-10-16T10:00:05+00:00")
            L.save_summary(sid, "2026-10-19", dict(base, role=role, shadow=role != "MAIN"), "2026-10-19T04:59:19+00:00")
        rep = lab.rule_lab_report(L, ROOT / "rules" / "proposals")
        pair = rep["main_vs_shadow"][0]
        self.assertEqual(pair["comparable_sessions"], 1)
        self.assertEqual(pair["sessions"], ["2026-10-16"])
        self.assertEqual(pair["excluded_sessions"], {"2026-10-19": "not completed (last summary before 15:30 IST)"})


if __name__ == "__main__":
    unittest.main()
