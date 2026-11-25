"""Staged entry challengers of 2026-10-22: native_v1_0_1_ibt (original technical IB required) and native_v1_0_1_align
(trade only with the market). Each differs from native_v1.0.1 (A1) by one declared factor."""
import copy
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import rules as R  # noqa: E402
from qtn.engine import StrategyRunner, ruleset_hash  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN, inject, long_snap  # noqa: E402
from tests.test_review_p1 import FAMS, D, at, q, short_snap  # noqa: E402

ST = ROOT / "rules" / "staging"
A1 = json.loads((ST / "native_v1_0_1.json").read_text())
IBT_RS = json.loads((ST / "native_v1_0_1_ibt.json").read_text())
ALIGN = json.loads((ST / "native_v1_0_1_align.json").read_text())
IBT = "INSTITUTIONAL BUYING (ORIGINAL TECH 2026-08-21)"
SHORT_FAMS = ("RISK-OFF / LONG EXIT STATE", "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR")
UP = {"index_pct": 0.4, "adv_share": 0.62, "n": 497}
FLAT_UP = {"index_pct": 0.1, "adv_share": 0.50, "n": 497}       # index up but breadth not >= 55%
DOWN = {"index_pct": -0.5, "adv_share": 0.30, "n": 497}


def runner(rs, regime=None):
    r = StrategyRunner(rs, Ledger(":memory:"), D, 100, known_fields())
    r.market = {"regime": regime} if regime is not None else {}
    return r


def long_entry(r, fams=FAMS):
    B = at(10, 0)
    inject(r, "AAA", B, fams)
    rows = r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), q(105.0, B + timedelta(seconds=3)), True, B + timedelta(seconds=4))
    return rows[0][6], r.finalize_boundary(B, "x")


def short_entry(r):
    B = at(11, 0)
    inject(r, "BBB", B, SHORT_FAMS)
    rows = r.evaluate_bucket("BBB", "NSE_EQ|B", B, short_snap(), q(95.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
    return next(x for x in rows if x[3] == "short")[6], r.finalize_boundary(B, "x")


class Identity(unittest.TestCase):
    def test_single_factor_differences(self):
        self.assertEqual(ruleset_hash(MAIN), "f00e3ab75c00c6ab")
        self.assertEqual(ruleset_hash(IBT_RS), "9c868602b9578950")
        self.assertEqual(ruleset_hash(ALIGN), "562afe6b77cdc4ee")
        ident = {"ruleset_id", "version", "description", "parent", "changes_from_parent"}
        self.assertEqual({k for k in set(A1) | set(IBT_RS) if A1.get(k) != IBT_RS.get(k)}, ident | {"families", "confluence"})
        self.assertEqual({k for k in set(A1) | set(ALIGN) if A1.get(k) != ALIGN.get(k)}, ident | {"regime_gate"})
        self.assertEqual(IBT_RS["families"][:-1], A1["families"])          # only one family appended

    def test_validation_rejects_unknown_required_family_and_bad_thresholds(self):
        bad = copy.deepcopy(IBT_RS)
        bad["confluence"]["required_any_primary"] = {"long": ["NO SUCH FAMILY"]}
        with self.assertRaises(R.RuleSchemaError):
            R.validate_ruleset(bad, known_fields())
        bad = copy.deepcopy(ALIGN)
        bad["regime_gate"]["long_align_min_adv_share"] = 1.5
        with self.assertRaises(R.RuleSchemaError):
            R.validate_ruleset(bad, known_fields())


class OriginalIB(unittest.TestCase):
    def test_family_fires_on_its_technical_conditions_only(self):
        r = runner(IBT_RS)
        fam = r.fam_by_name[IBT]
        ok = long_snap(m15_close=104.0, m15_ema20=102.0, m15_ema50=101.0, m15_vol=3000, m15_vol_sma20=1000,
                       d_vol=150000, d_vol_sma20=100000, d_accdist=10.0, d_accdist_1=9.0)
        self.assertEqual(R.evaluate(fam["condition"], ok, []), R.TRUE)
        weak = long_snap(m15_close=104.0, m15_ema20=102.0, m15_ema50=101.0, m15_vol=1200, m15_vol_sma20=1000,
                         d_vol=150000, d_vol_sma20=100000, d_accdist=10.0, d_accdist_1=9.0)
        self.assertEqual(R.evaluate(fam["condition"], weak, []), R.FALSE)    # 15m volume only 1.2 x

    def test_ib_is_required_in_the_long_confluence(self):
        why, opened = long_entry(runner(IBT_RS))                      # BO + EM + VB, no IB
        self.assertEqual(opened, [])
        self.assertTrue(any(w.startswith("CONFLUENCE_BELOW") for w in json.loads(why)))
        _why, opened = long_entry(runner(A1))                          # parent enters on the same bucket
        self.assertEqual(len(opened), 1)
        why, opened = long_entry(runner(IBT_RS), ("VOLUME BLAST DETECTOR", IBT))   # IB + another; parent needs Volume Blast (PARTICIPATION)
        self.assertEqual(len(opened), 1, why)
        self.assertEqual(opened[0]["quantity"], 100)

    def test_shorts_unchanged(self):
        _w, a = short_entry(runner(A1))
        _w, b = short_entry(runner(IBT_RS))
        self.assertEqual((len(a), a[0]["entry_price"], a[0]["initial_stop"]), (len(b), b[0]["entry_price"], b[0]["initial_stop"]))


class Align(unittest.TestCase):
    def test_long_only_with_the_market(self):
        self.assertEqual(len(long_entry(runner(ALIGN, UP))[1]), 1)
        why, opened = long_entry(runner(ALIGN, FLAT_UP))
        self.assertEqual(opened, [])
        self.assertIn("REGIME_NOT_ALIGNED_LONG", why)
        self.assertEqual(long_entry(runner(ALIGN, DOWN))[1], [])
        self.assertEqual(len(long_entry(runner(A1, DOWN))[1]), 1)    # parent ignores the market

    def test_short_only_with_the_market_and_unknown_blocks(self):
        self.assertEqual(len(short_entry(runner(ALIGN, DOWN))[1]), 1)
        why, opened = short_entry(runner(ALIGN, UP))
        self.assertEqual(opened, [])
        self.assertIn("REGIME_NOT_ALIGNED_SHORT", why)
        why, opened = long_entry(runner(ALIGN, None))
        self.assertIn("REGIME_UNKNOWN", why)



B21 = json.loads((ST / "tr60_exit_v2_1.json").read_text())
U3 = json.loads((ST / "tr60_exit_v2_1_ibt.json").read_text())
U4 = json.loads((ST / "tr60_exit_v2_1_align.json").read_text())


class FrozenCohortU3U4(unittest.TestCase):
    def test_b_derived_single_factor_diffs(self):
        self.assertEqual((ruleset_hash(B21), ruleset_hash(U3), ruleset_hash(U4)),
                         ("d0b3c3fd980d9973", "54fee8fdf414daba", "6ae3241cc5d48ec3"))
        ident = {"ruleset_id", "version", "description", "parent", "changes_from_parent"}
        self.assertEqual({k for k in set(B21) | set(U3) if B21.get(k) != U3.get(k)}, ident | {"families", "confluence"})
        self.assertEqual({k for k in set(B21) | set(U4) if B21.get(k) != U4.get(k)}, ident | {"regime_gate"})
        self.assertEqual(U3["exit_policy"], B21["exit_policy"])                    # TR60 2.1 exits, no T2
        self.assertFalse(U3["exit_policy"]["liquidate_at_t2"])

    def test_ib_event_not_before_0930_and_needs_fresh_15m(self):
        r = runner(U3)
        snap = long_snap(m15_close=104.0, m15_ema20=102.0, m15_ema50=101.0, m15_vol=3000, m15_vol_sma20=1000,
                         d_vol=150000, d_vol_sma20=100000, d_accdist=10.0, d_accdist_1=9.0)
        fresh = {"m1": True, "m5": True, "m15": True}
        _rows, det = r.eval_families("AAA", at(9, 25), snap, {"m1", "m5"}, True, fresh)
        self.assertEqual(det[IBT], R.UNKNOWN)                                    # 09:25: its own 15m evidence is not there
        _rows, det = r.eval_families("AAA", at(9, 45), snap, {"m1", "m5", "m15"}, True, dict(fresh, m15=False))
        self.assertEqual(det[IBT], R.UNKNOWN)                                    # incomplete 15m window
        _rows, det = r.eval_families("AAA", at(9, 45), snap, {"m1", "m5", "m15"}, True, fresh)
        self.assertEqual(det[IBT], R.TRUE)

    def test_u3_needs_ib_and_u4_needs_alignment(self):
        self.assertEqual(long_entry(runner(U3))[1], [])                          # BO+EM+VB without IB
        self.assertEqual(len(long_entry(runner(U3), ("VOLUME BLAST DETECTOR", IBT))[1]), 1)
        self.assertEqual(long_entry(runner(U4, DOWN))[1], [])
        self.assertEqual(len(long_entry(runner(U4, UP))[1]), 1)
        self.assertEqual(len(long_entry(runner(B21, DOWN))[1]), 1)               # parent ignores the market


if __name__ == "__main__":
    unittest.main()
