"""tools/session_replay.py and tools/replay_compare.py (offline research tools; never touch the production ledger)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import replay_compare  # noqa: E402
import session_replay  # noqa: E402


def pos(sym, side, e, x, t0, t1, pnl, stop, frozen=True, cost=10.0):
    return {"symbol": sym, "side": side, "entry_price": e, "quantity": 100, "initial_stop": stop,
            "entry_time": "2026-10-21T%s:00+05:30" % t0, "exit_time": ("2026-10-21T%s:00+05:30" % t1) if t1 else None,
            "return_frozen": frozen, "booked_pnl": pnl if frozen else None, "open_pnl": pnl,
            "booked_pct": (100 * pnl / (e * 100)) if frozen else None, "modeled_costs": {"total": cost} if frozen else None}


class Ticks(unittest.TestCase):
    def test_up_bar_visits_low_before_high_and_down_bar_the_reverse(self):
        self.assertEqual([p for _s, p in session_replay.ticks_for((100, 102, 99, 101, 10))], [100, 99, 102, 101])
        self.assertEqual([p for _s, p in session_replay.ticks_for((100, 102, 99, 99.5, 10))], [100, 102, 99, 99.5])

    def test_ticks_stay_inside_the_minute(self):
        self.assertTrue(all(0 < s < 60 for s, _p in session_replay.ticks_for((1, 1, 1, 1, 0))))


class Metrics(unittest.TestCase):
    def test_exact_signs_exposure_risk_and_drawdown(self):
        ps = [pos("A", "long", 100, 101, "09:20", "10:00", 100.0, 98),
              pos("B", "long", 200, 199, "09:25", "09:40", -100.0, 196),
              pos("C", "short", 50, 50, "09:30", "11:00", 0.0, 51),
              pos("D", "long", 10, None, "13:00", None, 5.0, 9.5, frozen=False)]
        m = replay_compare.metrics(ps)
        self.assertEqual((m["entries"], m["closed"], m["pos"], m["neg"], m["zero"], m["unresolved"]), (4, 3, 1, 1, 1, 1))
        self.assertEqual(m["gross_pnl"], 5.0)
        self.assertEqual(m["net_pnl"], 5.0 - 30.0)
        self.assertEqual(m["peak_positions"], 3)
        self.assertEqual(m["peak_deployed"], 100 * (100 + 200 + 50))
        self.assertEqual(m["peak_open_risk"], 100 * (2 + 4 + 1))
        self.assertEqual(m["realised_max_drawdown"], -100.0)     # B (-100) closes at 09:40 before A (+100) at 10:00
        self.assertAlmostEqual(m["day_pct_gross"], round(100 * 5.0 / (100 * 360), 3))


class ResourceControls(unittest.TestCase):
    def test_intraday_cache_bounded_to_prior_sessions_and_session(self):
        import gzip
        import json
        import tempfile
        from datetime import date
        d = Path(tempfile.mkdtemp())
        (d / "cache").mkdir()
        days = ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16", "2026-10-19"]
        rows = [[dd + "T09:15:00+05:30", 1, 1, 1, 1, 1, 0] for dd in days]
        (d / "cache" / "intraday_prior_x.json.gz").write_bytes(gzip.compress(json.dumps({"K": rows}).encode()))
        (d / "cache" / "daily_x.json.gz").write_bytes(gzip.compress(json.dumps({"K": [["2026-10-09T00:00:00+05:30", 1, 1, 1, 1, 1, 0]]}).encode()))
        _daily, intra = session_replay.load_caches(d, date(2026, 10, 15), 2)
        self.assertEqual(sorted(r[0][:10] for r in intra["K"]), ["2026-10-13", "2026-10-14", "2026-10-15"])
        _daily, intra = session_replay.load_caches(d)                       # unbounded call keeps everything
        self.assertEqual(len(intra["K"]), 6)

    def test_identity_changes_with_rules_and_window(self):
        r = [str(ROOT / "rules" / "native_v1_main.json")]
        a = session_replay.identity(r, 5, None)
        self.assertEqual(a, session_replay.identity(r, 5, None))
        self.assertNotEqual(a, session_replay.identity(r, 5, "10:00"))
        self.assertNotEqual(a, session_replay.identity(r + [str(ROOT / "rules" / "native_v1_shadow.json")], 5, None))

    def test_batch_refuses_more_than_two_workers_without_benchmark(self):
        import replay_batch
        with self.assertRaises(SystemExit):
            replay_batch.main(["--sessions", "2026-10-21", "--rules", "x.json", "--out", "/tmp/never", "--workers", "3"])


class Admission(unittest.TestCase):
    def test_unmeasured_memory_waits_never_passes(self):
        import replay_batch
        ok, why = replay_batch.admission({"free_mb": None, "inactive_mb": None, "swap_used_mb": None}, 1500, 2500)
        self.assertFalse(ok)
        self.assertEqual(why, "MEMORY_MEASUREMENT_UNAVAILABLE")
        ok, why = replay_batch.admission({"free_mb": 100, "inactive_mb": 2000, "swap_used_mb": None}, 1500, 2500)
        self.assertFalse(ok)

    def test_reasons(self):
        import replay_batch
        self.assertTrue(replay_batch.admission({"free_mb": 1000, "inactive_mb": 1000, "swap_used_mb": 100}, 1500, 2500)[0])
        self.assertTrue(replay_batch.admission({"free_mb": 100, "inactive_mb": 100, "swap_used_mb": 100}, 1500, 2500)[1].startswith("LOW_MEMORY"))
        self.assertTrue(replay_batch.admission({"free_mb": 4000, "inactive_mb": 0, "swap_used_mb": 3200}, 1500, 2500)[1].startswith("HIGH_SWAP"))

    def test_missing_output_is_invalid_not_complete(self):
        import tempfile
        import replay_batch
        st, _ = replay_batch.validate_output(Path(tempfile.mkdtemp()), "2026-10-21", [str(ROOT / "rules" / "native_v1_main.json")], None)
        self.assertEqual(st, "INVALID_OUTPUT")


if __name__ == "__main__":
    unittest.main()
