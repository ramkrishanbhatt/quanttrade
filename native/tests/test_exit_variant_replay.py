import gzip
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.ledger import Ledger  # noqa: E402
from qtn.timeutil import IST  # noqa: E402
from tools import exit_variant_replay as X  # noqa: E402

BY = {X.SHORT[n]: n for n in X.VARIANTS}
A, C, E, G = BY["A"], BY["C"], BY["E"], BY["G"]
DAY = "2026-10-19"


def at(h, m):
    return datetime(2026, 10, 19, h, m, tzinfo=IST)


def bars_from(points, start=at(9, 15), end=at(15, 30), vol=1000):
    """1m bars whose close follows a piecewise-linear path through (datetime, price) points; tiny wicks."""
    out, prev = [], points[0][1]
    t = start
    while t < end:
        for (t0, p0), (t1, p1) in zip(points, points[1:]):
            if t0 <= t <= t1:
                px = p0 + (p1 - p0) * (t - t0).total_seconds() / max(1, (t1 - t0).total_seconds())
                break
        else:
            px = points[-1][1] if t > points[-1][0] else points[0][1]
        out.append(X.Bar1(t, prev, max(prev, px), min(prev, px), px, vol))
        prev, t = px, t + timedelta(minutes=1)
    return out


def pos(entry=100.0, t0=at(10, 0), stop=98.5, t1=None, t2=None, side="long"):
    return {"side": side, "entry_price": entry, "entry_time": t0, "initial_stop": stop, "target1": t1, "target2": t2}


class WalkTest(unittest.TestCase):
    def test_stop_assumed_first_when_stop_and_t2_share_a_bar(self):
        bars = [X.Bar1(at(10, 1), 100, 106, 98, 100, 1)]
        r = X.walk(pos(t2=105), bars, X.VARIANTS[A])
        self.assertTrue(r["reason"].startswith("STOP"))
        self.assertIn("AMBIGUOUS", r["reason"])
        self.assertLess(r["ret"], 0)

    def test_gap_through_stop_fills_at_open_with_slippage(self):
        bars = [X.Bar1(at(10, 1), 97, 97.5, 96.5, 97, 1)]
        r = X.walk(pos(), bars, X.VARIANTS[A])
        self.assertAlmostEqual(r["ret"], (97 * (1 - 0.0005) / 100 - 1) * 100, places=6)

    def test_t2_exit(self):
        bars = [X.Bar1(at(10, 1), 100, 100.5, 99.9, 100.4, 1), X.Bar1(at(10, 2), 100.4, 105.2, 100.3, 105, 1)]
        r = X.walk(pos(t2=105.1), bars, X.VARIANTS[A])
        self.assertEqual(r["reason"], "T2")
        self.assertAlmostEqual(r["ret"], 5.1, places=6)

    def test_bars_at_or_before_entry_are_ignored(self):
        bars = [X.Bar1(at(10, 0), 100, 100, 90, 95, 1), X.Bar1(at(10, 1), 100, 100.2, 99.8, 100.1, 1)]
        r = X.walk(pos(t0=at(10, 0)), bars, X.VARIANTS[A])
        self.assertEqual(r["reason"], "UNRESOLVED")
        self.assertFalse(r["closed"])
        self.assertAlmostEqual(r["ret"], 0.1, places=6)

    def test_no_bars_after_entry_returns_none(self):
        self.assertIsNone(X.walk(pos(t0=at(15, 29)), [X.Bar1(at(15, 29), 1, 1, 1, 1, 1)], {}))

    def test_time_exit_at_first_bar_open_from_1520(self):
        bars = bars_from([(at(9, 15), 100), (at(15, 30), 100.5)])
        r = X.walk(pos(t0=at(10, 0), stop=95), bars, X.VARIANTS[A])
        self.assertEqual(r["reason"], "TIME")
        self.assertEqual(r["exit_time"], "15:20")
        self.assertTrue(r["closed"])

    def test_spike_then_fade_variants_book_more_of_the_peak(self):
        # +9% by 11:00, then a slow fade to +2% into the close: the user's example.
        bars = bars_from([(at(9, 15), 100), (at(10, 0), 100), (at(11, 0), 109), (at(15, 30), 102)])
        res = {n: X.walk(pos(t0=at(10, 0), stop=98.5), bars, v) for n, v in X.VARIANTS.items()}
        for r in res.values():
            self.assertGreaterEqual(r["peak"], 8.9)
        self.assertGreaterEqual(res[C]["ret"], 0.85 * 8.9 - 0.2)       # ladder locks 85% of a >=8% peak
        self.assertGreaterEqual(res[G]["ret"], 8.3)                    # peak - 0.5% trail
        self.assertGreaterEqual(res[E]["ret"], 1.5)                    # half booked at +3%
        self.assertLessEqual(res[A]["ret"], min(res[C]["ret"], res[G]["ret"]))

    def test_short_side_is_mirrored(self):
        bars = bars_from([(at(9, 15), 100), (at(10, 0), 100), (at(11, 0), 91), (at(15, 30), 98)])
        r = X.walk(pos(stop=101.5, side="short"), bars, X.VARIANTS[G])
        self.assertGreaterEqual(r["peak"], 8.9)
        self.assertGreaterEqual(r["ret"], 8.3)


class StatsTest(unittest.TestCase):
    def test_giveback_and_big_peaks(self):
        res = [{"ret": 2.0, "peak": 9.0, "closed": True, "reason": "TIME"},
               {"ret": 1.0, "peak": 3.0, "closed": True, "reason": "STOP"},
               {"ret": -1.0, "peak": 0.5, "closed": False, "reason": "UNRESOLVED"}]
        for i, r in enumerate(res):
            r.update(mae=-0.5, horizon_peak=max(r["peak"], 9.5 if i == 0 else r["peak"]),
                     exit_dt=datetime(2026, 10, 19, 10 + i, 0, tzinfo=IST))
        s = X.stats(res)
        self.assertEqual((s["n"], s["closed"], s["open"], s["closed_win_pct"]), (3, 2, 1, 100.0))
        self.assertEqual((s["booked_mean_pct"], s["marked_mean_pct"]), (1.5, 0.67))
        self.assertEqual(s["open_positive_pct"], 0.0)
        self.assertEqual((s["peak3_n"], s["peak3_mean_giveback_pct"]), (2, 4.5))   # closed trades only
        self.assertEqual(s["horizon_capture_n"], 2)
        self.assertEqual((s["peak8_booked_or_marked"], s["peak8_peak"]), ([2.0], [9.0]))


class ReplayDbTest(unittest.TestCase):
    FADE = [(at(9, 15), 100), (at(10, 0), 100), (at(11, 0), 109), (at(15, 30), 102)]

    @staticmethod
    def prior_day():
        """A complete flat prior session (2026-10-16) so ATR14 is warm at the open, as in production."""
        d = timedelta(days=3)
        return [X.Bar1(b.start - d, 100.0, 100.4, 99.6, 100.0, b.volume) for b in bars_from([(at(9, 15), 100), (at(15, 30), 100)])]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "l.sqlite3")
        led = Ledger(self.path)
        led.db.execute("INSERT INTO rulesets VALUES('h1','native_v1','v','MAIN',?, 'x')",
                       (json.dumps({"risk": X.DEFAULT_RISK}),))
        rows = [("NSE_EQ|X", b.start.isoformat(), b.open, b.high, b.low, b.close, b.volume, "feed_i1")
                for b in self.prior_day() + bars_from(self.FADE)]
        led.db.executemany("INSERT INTO candles_1m VALUES(?,?,?,?,?,?,?,?)", rows)
        # previous session close comes from the app's daily cache (same format as data/cache/daily_<date>.json.gz)
        self.cache = Path(self.tmp.name) / "cache"
        self.cache.mkdir()
        (self.cache / "daily_2026-10-19.json.gz").write_bytes(gzip.compress(json.dumps(
            {"NSE_EQ|X": [["2026-10-16T00:00:00+05:30", 99, 101, 98, 100.0, 1, 0]]}).encode()))
        self.led = led

    def tearDown(self):
        self.led.db.close()
        self.tmp.cleanup()

    def test_no_positions_keeps_current_exit(self):
        rep = X.build_report(self.path, self.cache, top_n=0)
        self.assertEqual(rep["positions"]["count"], 0)
        self.assertIn("KEEP MAIN", rep["decision"])
        self.assertIn("No recorded positions yet", X.markdown(rep))

    def test_positions_grouped_by_ruleset_and_db_is_read_only(self):
        p = {"id": "p1", "strategy": "native_v1", "session_date": DAY, "symbol": "X", "side": "long",
             "rules_version": "v", "paper_state": "OPEN", "ruleset_hash": "h1", "instrument_key": "NSE_EQ|X",
             "entry_price": 100.0, "entry_time": at(10, 0).isoformat(), "initial_stop": 98.5, "target1": None,
             "target2": None}
        self.led.upsert_position(p, "now")
        rep = X.build_report(self.path, self.cache, [DAY], top_n=0)
        grp = rep["positions"]["by_ruleset"]["native_v1 (h1)"]
        self.assertEqual(set(grp), set(X.VARIANTS))
        self.assertEqual(grp[C]["peak8_n"], 1)
        db = X.open_ro(self.path)
        with self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM positions")

    def test_movers_found_from_own_candles_without_external_lists(self):
        rep = X.build_report(self.path, self.cache, [DAY], top_n=5, names={"NSE_EQ|X": "XSTOCK"}, stop_policy="clamp")
        pick = rep["movers"]["picks"][DAY]["EXCURSION"]["gainers"][0]
        self.assertEqual((pick["symbol"], pick["high_pct"]), ("XSTOCK", 9.0))
        self.assertIsNotNone(pick["entry"])                       # first close >= +2% from the 100.0 prev close
        self.assertEqual(set(pick["variants"]), set(X.SHORT.values()))
        self.assertEqual(rep["movers"]["by_definition"]["EXCURSION · long (gainers)"][A]["n"], 1)
        self.assertIn("CLOSE", rep["movers"]["picks"][DAY])
        self.assertIn("XSTOCK", X.markdown(rep))

    def test_hypothetical_entry_rejects_excess_stop_like_production_by_default(self):
        bars = self.prior_day() + bars_from(self.FADE)
        e, why = X.hypothetical_entry([b for b in bars if b.start.day == 19], 100.0, "long", X.Levels(bars), {"maximum_stop_distance_pct": 0.01},
                                      X.DEFAULT_ANCHORS)
        self.assertIsNone(e)
        self.assertIn("production rejects", why)

    def test_hypothetical_entry_caps_risk_at_max_stop_distance(self):
        bars = self.prior_day() + bars_from(self.FADE)
        e, why = X.hypothetical_entry([b for b in bars if b.start.day == 19], 100.0, "long", X.Levels(bars), None, X.DEFAULT_ANCHORS, "clamp")
        self.assertEqual(why, "ENTERED")
        self.assertGreaterEqual(e["entry_price"], 102.0)
        self.assertGreaterEqual(e["initial_stop"], e["entry_price"] * 0.98 - 1e-9)
        self.assertLess(e["initial_stop"], e["entry_price"])


if __name__ == "__main__":
    unittest.main()
