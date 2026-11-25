"""Read-only EOD evidence helpers (2026-10-26 independent review): one-to-one original-entry matching with re-entries
kept apart, unresolved records never counted as realised, timestamp continuity reported apart from truncated stock
membership, and no cross-source fabricated entry."""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.timeutil import IST  # noqa: E402
from tools.research import eod_evidence as E  # noqa: E402


def pos(sym, t, px, booked, episode=1, frozen=True, side="long", qty=100, day="2026-10-26"):
    return {"session_date": day, "symbol": sym, "side": side, "entry_time": t, "entry_price": px, "quantity": qty,
            "episode": episode, "return_frozen": frozen, "booked_pct": booked if frozen else None}


def at(h, m):
    return datetime(2026, 10, 26, h, m, tzinfo=IST)


class OriginalEntryMatching(unittest.TestCase):
    def setUp(self):
        self.main = [pos("AAA", "09:30:08", 47.87, 6.42), pos("BBB", "11:55:05", 381.7, -0.49),
                     pos("CCC", "13:40:06", 4591.5, -0.01), pos("DDD", "11:20:06", 822.0, None, frozen=False)]
        self.ch = [pos("AAA", "09:30:08", 47.87, 1.10), pos("AAA", "10:40:00", 49.10, 0.80, episode=2),
                   pos("BBB", "12:00:01", 382.9, 0.20), pos("DDD", "11:20:06", 822.0, -0.20)]

    def test_one_to_one_and_reentries_separate(self):
        r = E.match_original_entries(self.main, self.ch)
        self.assertEqual(r["n"], 1)                                   # only AAA's original entry is identical
        self.assertAlmostEqual(r["mean_diff_pp"], 1.10 - 6.42)
        self.assertEqual([c["symbol"] for c in r["reentry_episodes"]], ["AAA"])
        self.assertEqual([c["symbol"] for c in r["unmatched_challenger"]], ["BBB"])   # later entry = other cohort
        self.assertEqual(sorted(m["symbol"] for m in r["unmatched_main"]), ["BBB", "CCC"])
        self.assertEqual(len(r["unresolved_pairs"]), 1)                # DDD: Main exit unresolved, not paired

    def test_duplicate_identity_pairs_once(self):
        r = E.match_original_entries([self.main[0]], [self.ch[0], dict(self.ch[0])])
        self.assertEqual(r["n"], 1)
        self.assertEqual(len(r["unmatched_challenger"]), 1)


class RealisedStats(unittest.TestCase):
    def test_unresolved_exits_excluded_from_success(self):
        s = E.realised_stats([pos("A", "t", 1, 2.0), pos("B", "t", 1, -1.0), pos("C", "t", 1, None, frozen=False)])
        self.assertEqual((s["closed"], s["unresolved"], s["wins"], s["losses"]), (2, 1, 1, 1))
        self.assertAlmostEqual(s["booked_mean_pct"], 0.5)


class MembershipCoverage(unittest.TestCase):
    def test_complete_timestamps_with_truncated_lists_is_incomplete_membership(self):
        alerts = [{"name": "TL", "at": at(9, 15) + timedelta(minutes=5 * i), "count": 2000, "listed": 199}
                  for i in range(76)]
        c = E.membership_coverage(alerts, at(9, 15), at(15, 30))
        self.assertTrue(c["process_continuity_complete"])
        self.assertFalse(c["membership_complete"])
        self.assertEqual(c["truncated"], 76)

    def test_gap_breaks_continuity_even_with_full_lists(self):
        alerts = [{"name": "EX", "at": at(9, 20), "count": 10, "listed": 10},
                  {"name": "EX", "at": at(10, 0), "count": 10, "listed": 10}]
        c = E.membership_coverage(alerts, at(9, 15), at(10, 5))
        self.assertFalse(c["process_continuity_complete"])
        self.assertTrue(c["membership_complete"])


class SourceSpecificEntry(unittest.TestCase):
    def test_other_source_sighting_never_backdates_entry(self):
        p = {"source": "native_v1_shadow", "entry_time": "10:00:03", "entry_price": 1378.7}
        r = E.source_entry(p, [{"source": "chartink", "time": "09:50"}], same_source_price_at=1300.0)
        self.assertEqual((r["entry_time"], r["entry_price"]), ("10:00:03", 1378.7))
        self.assertEqual(r["first_sighting"]["source"], "chartink")
        self.assertEqual(r["discovery_to_entry_pct"], "UNKNOWN")      # chartink time + native price never combined

    def test_same_source_discovery_price_is_used(self):
        p = {"source": "native_v1_shadow", "entry_time": "10:00:03", "entry_price": 110.0}
        r = E.source_entry(p, [{"source": "native_v1_shadow", "time": "09:55"}], same_source_price_at=100.0)
        self.assertAlmostEqual(r["discovery_to_entry_pct"], 10.0)


if __name__ == "__main__":
    unittest.main()
