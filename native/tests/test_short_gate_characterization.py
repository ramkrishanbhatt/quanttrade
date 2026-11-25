"""Characterisation of the frozen short gates behind the 26 Oct missed losers (CUB, SHRIRAMFIN, AUBANK, FIVESTAR).

These pin CURRENT policy; they are not a proposal to change it. Short PARTICIPATION is `bucket_volume_blast == 1`, i.e.
VOLUME BLAST DETECTOR (a long-primary family) in the same bucket, while two bullish credit groups in the same bucket
are a short conflict. Main/A1 keep native TOP LOSER out of short confluence; the approved symmetric-short challenger
native_v1_0_1_sym (user-approved freeze exception 2026-10-23, commit 4accfe6) counts it as credit group d_top_loser."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.engine import ruleset_hash  # noqa: E402
from tests.test_engine import MAIN  # noqa: E402
from tests.test_entry_candidates import runner  # noqa: E402
from tests.test_symmetric_short import EXH, RO, TL, VB, short_entry  # noqa: E402

SYM = json.loads((ROOT / "rules" / "staging" / "native_v1_0_1_sym.json").read_text())   # tracked copy of the deployed file
EM = "EARLY MOMENTUM DISCOVERY"


class ShortGates(unittest.TestCase):
    def test_same_bucket_confluence_without_volume_blast_fails_participation(self):
        for rs in (MAIN, SYM):
            why, opened = short_entry(runner(rs), (RO, EXH))
            self.assertEqual(opened, [])
            self.assertIn("REQUIRED_FAIL:PARTICIPATION", why)
            self.assertNotIn("CONFLUENCE_BELOW", why)

    def test_valid_bearish_confirmation_blocked_by_bullish_conflict(self):
        for rs in (MAIN, SYM):
            why, opened = short_entry(runner(rs), (RO, EXH, VB, EM))       # VB + EM = two bullish credit groups
            self.assertEqual(opened, [])
            self.assertIn("DIRECTION_CONFLICT_IN_BUCKET", why)
            self.assertNotIn("REQUIRED_FAIL", why)                        # confirmation itself passed
            self.assertNotIn("REQUIRED_UNKNOWN", why)

    def test_top_loser_is_label_only_in_main_and_credit_in_approved_proxy(self):
        self.assertEqual(ruleset_hash(SYM), "c24b3a778e56d6bf")                 # deployed identity, not edited
        why, main = short_entry(runner(MAIN), (TL, EXH, VB))
        self.assertEqual(main, [])
        self.assertIn("CONFLUENCE_BELOW_2_CREDIT_GROUPS", why)
        self.assertNotIn(TL, MAIN["confluence"]["short_primary"])
        why, sym = short_entry(runner(SYM), (TL, EXH, VB))
        self.assertEqual(len(sym), 1, why)
        self.assertIn(TL, SYM["confluence"]["short_primary"])
        self.assertFalse(any("TOP GAINER" in f["name"] for f in SYM["families"]))   # Top Gainer stays a label


if __name__ == "__main__":
    unittest.main()
