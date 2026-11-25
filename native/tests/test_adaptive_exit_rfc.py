"""Regression tests for the adaptive-exit RFC research script (docs/research/2026-11-04/adaptive_exit_rfc/rfc_replay.py).
Synthetic data only; no database."""
import importlib.util
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location(
    "rfc_replay", ROOT / "docs/research/2026-11-04/adaptive_exit_rfc/rfc_replay.py")
R = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R)

from qtn import indicators as ind  # noqa: E402


def daily(n_before, path, start=date(2025, 1, 1), base=100.0):
    """n_before flat-ish warm-up days around `base`, then (o, h, l, c) tuples from `path`."""
    rows, d = [], start
    for i in range(n_before):
        c = base + (1 if i % 2 else -1)
        rows.append((d.isoformat(), base, base + 2, base - 2, c))
        d += timedelta(days=1)
    for o, h, l, c in path:
        rows.append((d.isoformat(), o, h, l, c))
        d += timedelta(days=1)
    return rows


def trade(entry_day, exit_day=None, entry=100.0, gross=0.0, open_at_end=False):
    return dict(symbol="TEST", side="long", variant="BASELINE", entry_week=entry_day, exit_week=exit_day or "",
                entry_price=entry, gross_pct=gross, cost_pct=0.2, hold_weeks=1, open_at_end=open_at_end,
                exit_pending=False)


class WeeklyCohort(unittest.TestCase):
    def test_baseline_open_trade_is_included_and_an_alternative_can_close_it(self):
        # entry day 20 at 100; price then falls to 90 and stays: the baseline never exits (open at cutoff)
        S = daily(20, [(100, 101, 99, 100), (99, 99, 93, 94), (94, 94, 89, 90), (90, 91, 89, 90), (90, 91, 89, 90)])
        t = trade(S[20][0], open_at_end=True)
        rows = R.simulate_weekly_trade(t, S, cutoff=S[-1][0])
        base = next(r for r in rows if r["variant"] == "BASELINE")
        self.assertEqual(base["status"], "UNRESOLVED_MTM")
        self.assertAlmostEqual(base["pct"], -10.0, places=6)            # marked at the cutoff close
        cat5 = next(r for r in rows if r["variant"] == "WCAT_5")
        self.assertEqual(cat5["status"], "REALISED")                     # close 94 (-6%) -> exit next open 94
        self.assertAlmostEqual(cat5["pct"], -6.0, places=6)
        self.assertTrue(cat5["closed_baseline_open"])

    def test_large_gap_is_retained_and_flagged_not_dropped(self):
        S = daily(20, [(100, 101, 99, 100), (70, 71, 68, 69), (69, 70, 68, 69), (69, 70, 68, 69)])
        t = trade(S[20][0], exit_day=S[23][0], gross=-31.0)
        rows = R.simulate_weekly_trade(t, S, cutoff=S[-1][0])
        self.assertTrue(rows, "a large-gap trade must not be skipped")
        self.assertTrue(all(r["ca_suspect"] for r in rows))
        self.assertEqual(rows[0]["ca_suspect_detail"][0][0], S[21][0])
        cat5 = next(r for r in rows if r["variant"] == "WCAT_5")
        self.assertLess(cat5["pct"], -25.0)                               # the gap is not capped at 5%
        summ = R.summarise_weekly(rows)
        views = {(s["filter"], s["variant"]) for s in summ}
        self.assertIn(("INCLUSIVE", "BASELINE"), views)
        self.assertNotIn(("QUARANTINED", "BASELINE"), views)              # its only trade is quarantined

    def test_daily_atr_is_wilder_like_the_indicator_module(self):
        S = daily(30, [(100, 101, 99, 100)])
        h = [x[2] for x in S[:30]]
        l = [x[3] for x in S[:30]]
        c = [x[4] for x in S[:30]]
        self.assertAlmostEqual(R.atr_before(S, 30), ind.last(ind.atr(h, l, c, 14)), places=9)


class IntradayAuction(unittest.TestCase):
    def test_closing_auction_minutes_are_not_tradable(self):
        d = datetime(2026, 11, 4, 15, 0)
        bars = {}
        for m in range(15):                                      # 15:00-15:14 continuous, price falls to 98.5
            px = 100 - 0.1 * m
            bars[d + timedelta(minutes=m)] = (px, px, px - 0.05, px)
        for m in range(19, 29):                                   # flat placeholders at the last price
            bars[d + timedelta(minutes=m)] = (98.6, 98.6, 98.6, 98.6)
        bars[d + timedelta(minutes=29)] = (98.6, 98.6, 97.0, 97.2)   # auction print
        tr = dict(side="long", entry=100.0, entry_t=d - timedelta(minutes=1), exit_t=d + timedelta(minutes=20, seconds=8),
                  booked=-1.4, initial_stop=None, cost_pct=0.1)
        out = R.run_intraday(tr, bars, {"emergency": 1.6}, None, "NEXT_OPEN", cas=True)
        # -1.6% (98.4) is never reached during continuous trading; flat placeholders must not create a fill
        self.assertEqual(out["how"], "BASE")
        self.assertTrue(R.is_cas_session_bars(bars))

    def test_single_last_continuous_bar_is_not_auction_evidence(self):
        # an outage after 15:14 looks like "no 15:15-15:18 bars" too; it must not be read as the auction pattern
        self.assertFalse(R.is_cas_session_bars({datetime(2026, 11, 4, 15, 14): (98.6, 98.6, 98.6, 98.6)}))

    def test_auction_minute_can_be_15_28(self):
        # order entry closes at a random time 15:28-15:30; the match candle was 15:28 on 22 and 28 Oct
        d = datetime(2026, 10, 28, 15, 0)
        bars = {d + timedelta(minutes=14): (99.0, 99.2, 98.9, 99.0)}
        for m in range(19, 28):
            bars[d + timedelta(minutes=m)] = (99.0, 99.0, 99.0, 99.0)
        bars[d + timedelta(minutes=28)] = (98.7, 98.7, 98.7, 98.7)
        self.assertEqual(R.auction_minute(bars, d.replace(hour=0)), d + timedelta(minutes=28))
        self.assertTrue(R.is_cas_session_bars(bars))

    def test_auction_candle_open_is_not_a_fill(self):
        d = datetime(2026, 11, 4, 15, 0)
        bars = {d + timedelta(minutes=m): (100 - 0.1 * m, 100 - 0.1 * m, 100 - 0.1 * m - 0.05, 100 - 0.1 * m)
                for m in range(15)}                                   # 15:14 close 98.6, low 98.55
        for m in range(19, 29):
            bars[d + timedelta(minutes=m)] = (98.6, 98.6, 98.6, 98.6)
        bars[d + timedelta(minutes=29)] = (98.6, 98.6, 97.0, 97.2)   # vendor auction candle: O != C
        tr = dict(side="long", entry=100.0, entry_t=d - timedelta(minutes=1), exit_t=d + timedelta(minutes=20, seconds=8),
                  booked=-1.4, initial_stop=None, cost_pct=0.1)
        out = R.run_intraday(tr, bars, {"emergency": 1.4}, None, "NEXT_OPEN", cas=True)
        # triggered on the last continuous bar; no continuous bar follows, so the exit is pending, not filled at 98.6
        self.assertEqual(out["how"], "CAS_PENDING")
        self.assertIsNone(out["exit_t"])
        self.assertEqual(out["cas_pending"], 1)

    def test_closing_auction_schedule_is_effective_dated(self):
        self.assertIsNone(R.cas_schedule(date(2026, 8, 2)))
        self.assertEqual(R.cas_schedule(date(2026, 8, 3)), ("15:15", "15:35"))
        self.assertEqual(R.cas_schedule(date(2026, 12, 6)), ("15:15", "15:35"))
        self.assertEqual(R.cas_schedule(date(2026, 12, 7)), ("15:30", "15:40"))
        self.assertFalse(R.in_cas_window(datetime(2026, 7, 1, 15, 16)))
        self.assertTrue(R.in_cas_window(datetime(2026, 11, 4, 15, 16)))
        self.assertFalse(R.in_cas_window(datetime(2026, 12, 8, 15, 16)))

    def test_eligibility_comes_from_the_instrument_list_not_from_bars(self):
        eligible = {"NSE_EQ|FO"}
        self.assertTrue(R.cas_applies("NSE_EQ|FO", "2026-11-04", eligible))
        self.assertFalse(R.cas_applies("NSE_EQ|CASH_ONLY", "2026-11-04", eligible))
        self.assertFalse(R.cas_applies("NSE_EQ|FO", "2026-07-01", eligible))   # before CAS existed


if __name__ == "__main__":
    unittest.main()
