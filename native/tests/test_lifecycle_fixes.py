"""Corrected-release candidate native_v1.0.1 (docs/research/2026-10-22/CHANGESET_AND_TESTS.md).

The frozen native_v1 trail compares the UNROUNDED proposal with the ROUNDED stored stop, so a fractional proposal that
rounds to the stored value is written again every minute and moves stop_since / evidence_until. These tests reproduce
that on the frozen config (it must stay reproducible: Main is not changed) and show the fix only under
`lifecycle_fixes`, which only the staged candidate carries.
"""
import copy
import importlib.util
import json
import random
import sys
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import rules as R  # noqa: E402
from qtn.bars import Bar  # noqa: E402
from qtn.engine import StrategyRunner, ruleset_hash  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN, long_snap  # noqa: E402
from tests.test_review_p1 import D, at, open_long  # noqa: E402

STAGING = ROOT / "rules" / "staging"
FIXED = json.loads((STAGING / "native_v1_0_1.json").read_text())
SEL1 = json.loads((STAGING / "native_v1_0_1_sel1.json").read_text())
LATE = MAIN["entry"]["anchors"]["late"]
K = MAIN["risk"]["zone_atr_multiple"] + MAIN["risk"]["stop_atr_multiple"]


def runner(rs):
    return StrategyRunner(rs, Ledger(":memory:"), D, 100, known_fields())


def snap_for(prop, side=1, atr=0.5):
    """Late-window snapshot whose trail proposal is exactly `prop` (vwap -/+ K x ATR)."""
    return long_snap(**{LATE["vwap"]: prop + side * K * atr, LATE["atr"]: atr})


def trail_rows(p):
    return [h for h in p["trailing_history"] if h["reason"] == "trail"]


class Identity(unittest.TestCase):
    def test_main_hash_and_semantics_frozen(self):
        self.assertEqual(ruleset_hash(MAIN), "f00e3ab75c00c6ab")
        self.assertNotIn("lifecycle_fixes", MAIN)
        r = runner(MAIN)
        self.assertFalse(r.retest_revised)
        self.assertEqual(r.fixes, {})

    def test_staged_candidates_identities(self):
        self.assertEqual(ruleset_hash(FIXED), "238b1cb1d6a7e449")
        self.assertEqual(ruleset_hash(SEL1), "50c5542ccc1d07b2")
        self.assertEqual(FIXED["role"], "SHADOW")
        # the candidate differs from Main ONLY by identity text and lifecycle_fixes
        diff = {k for k in set(MAIN) | set(FIXED) if MAIN.get(k) != FIXED.get(k)}
        self.assertEqual(diff, {"ruleset_id", "role", "version", "description", "parent", "changes_from_parent",
                                "lifecycle_fixes"})
        sd = {k for k in set(FIXED["selection"]) | set(SEL1["selection"]) if FIXED["selection"].get(k) != SEL1["selection"].get(k)}
        self.assertEqual(sd, {"max_new_entries_per_bucket", "limits_note"})       # single selection variable

    def test_nothing_is_auto_loaded(self):
        for f in (ROOT / "rules" / "challengers").glob("*.json"):   # owner activation folder: staged copies only
            self.assertTrue((ROOT / "rules" / "staging" / f.name).exists(), f.name)

    def test_unknown_fix_value_rejected(self):
        bad = copy.deepcopy(FIXED)
        bad["lifecycle_fixes"]["trail_compare"] = "ROUND_2DP"
        with self.assertRaises(R.RuleSchemaError):
            R.validate_ruleset(bad, known_fields())


class TrailPrecision(unittest.TestCase):
    def _two_minutes(self, rs, prop):
        r = runner(rs)
        _, (p,) = open_long(r)
        r.trail("AAA", at(10, 5), snap_for(prop), "x")
        first_since = p["stop_since"]
        r.trail("AAA", at(10, 6), snap_for(prop), "x")             # identical proposal one minute later
        return p, first_since

    def test_frozen_main_repeats_an_unchanged_fractional_stop(self):
        # 103.12341 is stored as 103.1234; next minute max(103.1234, 103.12341) != 103.1234 -> rewritten
        p, first_since = self._two_minutes(MAIN, 103.12341)
        rows = trail_rows(p)
        self.assertEqual([h["stop"] for h in rows], [103.1234, 103.1234])     # DEFECT (frozen, documented)
        self.assertEqual(p["stop_since"], at(10, 6).isoformat())
        self.assertNotEqual(first_since, p["stop_since"])

    def test_fixed_records_once_and_keeps_stop_since(self):
        p, first_since = self._two_minutes(FIXED, 103.12341)
        self.assertEqual([h["stop"] for h in trail_rows(p)], [103.1234])
        self.assertEqual(p["stop_since"], first_since)
        self.assertEqual(p["stop_since"], at(10, 5).isoformat())

    def test_fixed_short_mirror(self):
        r = runner(FIXED)
        _, (p,) = open_long(r)
        p.update(side="short", trailing_stop=106.8766, ltp=105.0, stop_since=at(10, 0).isoformat())
        # short proposal 106.87659 rounds UP to the stored 106.8766: not a change
        r.trail("AAA", at(10, 5), snap_for(106.87659, side=-1), "x")
        self.assertEqual(trail_rows(p), [])
        self.assertEqual(p["stop_since"], at(10, 0).isoformat())
        r.trail("AAA", at(10, 6), snap_for(106.8, side=-1), "x")             # real tightening is recorded
        self.assertEqual([h["stop"] for h in trail_rows(p)], [106.8])
        r.trail("AAA", at(10, 7), snap_for(107.5, side=-1), "x")             # looser: ignored
        self.assertEqual(p["trailing_stop"], 106.8)

    def test_rounding_never_loosens(self):
        r = runner(FIXED)
        _, (p,) = open_long(r)
        p["trailing_stop"] = 103.12341                       # e.g. an unrounded initial stop
        r.trail("AAA", at(10, 5), snap_for(103.123412), "x")   # tighter by 2e-6 but rounds to 103.1234 < stored
        self.assertEqual(p["trailing_stop"], 103.12341)
        self.assertEqual(trail_rows(p), [])
        r.trail("AAA", at(10, 6), snap_for(103.1236), "x")     # genuinely tighter at stored precision
        self.assertEqual(p["trailing_stop"], 103.1236)
        self.assertEqual(p["stop_since"], at(10, 6).isoformat())


class RevisedBars(unittest.TestCase):
    def test_fixed_candidate_retests_revised_bar(self):
        r = runner(FIXED)
        _, (p,) = open_long(r)
        p.update(trailing_stop=104.5, stop_since=at(10, 1).isoformat())
        r.on_bars("AAA", [Bar(at(10, 2), 1, 105.0, 105.1, 104.6, 104.8, 100)], at(10, 3), "x")
        self.assertFalse(p["return_frozen"])
        r.on_revised_bar("AAA", Bar(at(10, 2), 1, 105.0, 105.1, 104.4, 104.8, 100, "feed_i1"), "x")
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["exit_reason"], "TRAIL STOP")

    def test_frozen_trail_defeats_revised_bar_retest(self):
        """Why both fixes ship together: with the frozen comparison an unchanged stop moves stop_since every minute,
        so a revised bar for an already-consumed minute is never in the retest window."""
        retest_only = copy.deepcopy(MAIN)
        retest_only.update(role="SHADOW", lifecycle_fixes={"retest_revised_bars": True})
        outcomes = {}
        for name, rs in (("retest_only", retest_only), ("both", FIXED)):
            r = runner(rs)
            _, (p,) = open_long(r)
            r.trail("AAA", at(10, 1), snap_for(103.12341), "x")
            r.on_bars("AAA", [Bar(at(10, 1), 1, 105.0, 105.1, 104.9, 105.0, 100)], at(10, 2), "x")
            r.trail("AAA", at(10, 2), snap_for(103.12341), "x")         # unchanged stop
            r.on_revised_bar("AAA", Bar(at(10, 1), 1, 105.0, 105.1, 103.0, 105.0, 100, "feed_i1"), "x")
            outcomes[name] = p["return_frozen"]
        self.assertEqual(outcomes, {"retest_only": False, "both": True})


class FrozenMainByteIdentical(unittest.TestCase):
    """Random trail sequences: the edited engine and the pre-edit engine produce identical Main histories."""

    def test_against_pre_edit_engine(self):
        src = ROOT / "rollback_2026-10-22" / "engine.py.before_lifecycle_fixes"
        if not src.exists():
            self.skipTest("rollback copy not present")
        loader = SourceFileLoader("qtn._engine_before_fixes", str(src))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        old = importlib.util.module_from_spec(spec)
        loader.exec_module(old)
        rnd = random.Random(20261022)
        for trial in range(20):
            a = runner(MAIN)
            b = old.StrategyRunner(MAIN, Ledger(":memory:"), D, 100, known_fields())
            _, (pa,) = open_long(a)
            _, (pb,) = open_long(b)
            for i in range(30):
                s = snap_for(103.1 + rnd.random() * 1.5 + rnd.choice((0, 1e-5, 4e-5, 6e-5)), atr=0.3 + rnd.random())
                for r, p in ((a, pa), (b, pb)):
                    p["profit_protection_reached"] = i > 15
                    r.trail("AAA", at(10, 5 + i), s, "x")
            self.assertEqual(pa["trailing_history"], pb["trailing_history"])
            self.assertEqual((pa["trailing_stop"], pa["stop_since"], pa["evidence_until"]),
                             (pb["trailing_stop"], pb["stop_since"], pb["evidence_until"]))


if __name__ == "__main__":
    unittest.main()
