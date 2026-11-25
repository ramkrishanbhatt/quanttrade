"""Symmetric-short challengers of 2026-10-23 (user request): U6 native_v1_0_1_sym = A1 + native TOP LOSER and BREAKDOWN
short families; U5 native_v1_0_1_sym_align = U6 + ALIGN market gate. Main/A1 are untouched."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import rules as R  # noqa: E402
from qtn.engine import ruleset_hash  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN, inject, long_snap  # noqa: E402
from tests.test_entry_candidates import A1, DOWN, UP, runner, long_entry  # noqa: E402
from tests.test_review_p1 import at, q, short_snap  # noqa: E402

ST = ROOT / "rules" / "staging"
U6 = json.loads((ST / "native_v1_0_1_sym.json").read_text())
U5 = json.loads((ST / "native_v1_0_1_sym_align.json").read_text())
TL, BD = "TOP LOSER DETECTOR (native)", "BREAKDOWN DETECTOR (native)"
EXH, VB, RO = "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR", "RISK-OFF / LONG EXIT STATE"


def short_entry(r, fams):
    B = at(11, 0)
    inject(r, "BBB", B, fams)
    rows = r.evaluate_bucket("BBB", "NSE_EQ|B", B, short_snap(), q(95.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
    why = next((x[6] for x in rows if x[3] == "short"), "[]")
    return why, r.finalize_boundary(B, "x")


class Identity(unittest.TestCase):
    def test_hashes_and_single_factor_diffs(self):
        self.assertEqual(ruleset_hash(MAIN), "f00e3ab75c00c6ab")
        self.assertEqual(ruleset_hash(A1), "238b1cb1d6a7e449")
        self.assertEqual((ruleset_hash(U6), ruleset_hash(U5)), ("c24b3a778e56d6bf", "f89dfc6ba9887fa2"))
        ident = {"ruleset_id", "version", "description", "parent", "changes_from_parent"}
        self.assertEqual({k for k in set(A1) | set(U6) if A1.get(k) != U6.get(k)}, ident | {"families", "confluence"})
        self.assertEqual({k for k in set(U6) | set(U5) if U6.get(k) != U5.get(k)}, (ident - {"parent"}) | {"regime_gate"})   # both children of A1
        self.assertEqual([f for f in U6["families"] if f["name"] not in (TL, BD)], A1["families"])
        self.assertEqual(U6["confluence"]["long_primary"], A1["confluence"]["long_primary"])   # longs unchanged
        self.assertEqual(U6["risk"], A1["risk"])                                                   # Main exits/stops unchanged
        for rs in (U6, U5):
            R.validate_ruleset(rs, known_fields())
        self.assertFalse(any("TOP GAINER" in f["name"] for f in U6["families"]))                 # Top Gainer stays a label


class Families(unittest.TestCase):
    def test_top_loser_matches_chartink_definition(self):
        fam = runner(U6).fam_by_name[TL]
        ok = long_snap(ltp=95.0, prev_day_low=96.0, d_vol=120000, d_vol_sma10=100000)
        self.assertEqual(R.evaluate(fam["condition"], ok, []), R.TRUE)
        self.assertEqual(R.evaluate(fam["condition"], dict(ok, d_vol=105000), []), R.FALSE)    # volume only 1.05x
        self.assertEqual(R.evaluate(fam["condition"], dict(ok, ltp=97.0), []), R.FALSE)        # above previous low
        self.assertEqual(R.evaluate(fam["condition"], dict(ok, ltp=15.0, prev_day_low=16.0), []), R.FALSE)  # price <= 20
        self.assertEqual(R.evaluate(fam["condition"], dict(ok, d_vol_sma10=None), []), R.UNKNOWN)          # missing never passes

    def test_breakdown_is_exact_mirror_of_breakout(self):
        r = runner(U6)
        bo, bd = r.fam_by_name["BREAKOUT DETECTOR"]["condition"]["all"], r.fam_by_name[BD]["condition"]["all"]
        flip = {">": "<", "<": ">"}
        swap = {"m5_high_1": "m5_low_1"}
        self.assertEqual([dict(c, op=flip[c["op"]], right=swap.get(c["right"], c["right"])) for c in bo[:2]], bd[:2])
        self.assertEqual(bo[2], bd[2])                                                              # same volume test
        snap = long_snap(m5_close=95.0, m5_low_1=95.5, m5_open=96.0, m5_vol=3000, m5_vol_sma20=1000)
        self.assertEqual(R.evaluate(r.fam_by_name[BD]["condition"], snap, []), R.TRUE)


class Entries(unittest.TestCase):
    def test_breakdown_plus_exhaustion_opens_short_only_in_u6(self):
        _w, a1 = short_entry(runner(A1), (BD, EXH, VB))                    # A1 has no BREAKDOWN family: one credit only
        self.assertEqual(a1, [])
        why, u6 = short_entry(runner(U6), (BD, EXH, VB))
        self.assertEqual(len(u6), 1, why)
        self.assertEqual((u6[0]["side"], u6[0]["quantity"]), ("short", 100))

    def test_top_loser_plus_exhaustion_opens_short(self):
        why, u6 = short_entry(runner(U6), (TL, EXH, VB))
        self.assertEqual(len(u6), 1, why)
        _w, a1 = short_entry(runner(A1), (TL, EXH, VB))
        self.assertEqual(a1, [])

    def test_existing_short_path_identical_to_a1(self):
        _w, a = short_entry(runner(A1), (RO, EXH, VB))
        _w, b = short_entry(runner(U6), (RO, EXH, VB))
        self.assertEqual((a[0]["entry_price"], a[0]["initial_stop"]), (b[0]["entry_price"], b[0]["initial_stop"]))

    def test_longs_identical_to_a1(self):
        _w, a = long_entry(runner(A1))
        _w, b = long_entry(runner(U6))
        self.assertEqual((a[0]["entry_price"], a[0]["initial_stop"]), (b[0]["entry_price"], b[0]["initial_stop"]))


class MarketTilt(unittest.TestCase):
    def test_u5_shorts_only_in_down_market_and_longs_only_in_up(self):
        self.assertEqual(len(short_entry(runner(U5, DOWN), (BD, EXH, VB))[1]), 1)
        why, opened = short_entry(runner(U5, UP), (BD, EXH, VB))
        self.assertEqual(opened, [])
        self.assertIn("REGIME_NOT_ALIGNED_SHORT", why)
        why, opened = long_entry(runner(U5, DOWN))
        self.assertEqual(opened, [])
        self.assertIn("REGIME_NOT_ALIGNED_LONG", why)
        self.assertEqual(len(long_entry(runner(U5, UP))[1]), 1)
        why, opened = short_entry(runner(U5, None), (BD, EXH, VB))
        self.assertIn("REGIME_UNKNOWN", why)                                # unknown market never opens a trade
        self.assertEqual(len(short_entry(runner(U6, UP), (BD, EXH, VB))[1]), 1)   # U6 ignores the market


if __name__ == "__main__":
    unittest.main()


class Feature(unittest.TestCase):
    def test_d_vol_sma10_uses_prior_completed_sessions_only(self):
        from datetime import date as _date
        from qtn.bars import InstrumentBars
        from qtn.features import build_snapshot
        hist = [{"date": _date(2026, 9, 1) + timedelta(days=i), "open": 100, "high": 101, "low": 99, "close": 100,
                 "volume": 1000 * (i + 1)} for i in range(15)]
        s = build_snapshot(InstrumentBars("K"), at(11, 0), hist, {"ltp": 100.0})
        self.assertAlmostEqual(s["d_vol_sma10"], sum(1000 * (i + 1) for i in range(5, 15)) / 10)
        self.assertAlmostEqual(s["d_vol_sma20"] or 0, 0)   # 15 sessions < 20: insufficient
