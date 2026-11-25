"""Owner addendum (CLAUDE_EXIT_ONLY_DEFAULT_BEHAVIOUR_ADDENDUM.md): no new configuration is needed to keep paper
calls running; the proposal form is exit-only, never activates, and never switches anything to real orders.
Offline: temporary directories only."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qtn.live import proposal as PR  # noqa: E402
from qtn.live.console import Console  # noqa: E402
from tests.test_live_pilot_console import GOOD, Clock  # noqa: E402

PROP = {"capital": {"allocation_inr": None, "per_trade_risk_inr": None, "fee_reserve_inr": None,
                    "cash_source": "BROKER_EQUITY_CASH_V3", "cash_max_age_s": 300},
        "exit": {"setup_failure_policy": "NONE"}, "reentry": {"mode": "OFF"},
        "fees": {"brokerage_mode": "OFFICIAL", "slippage_pct": 0.05}}
IMPORT = re.compile(r"^\s*(from\s+(qtn\.live|\.live|\.\.live)\b|import\s+qtn\.live\b)", re.M)


class TestPaperFlowUntouched(unittest.TestCase):
    def test_paper_code_never_imports_pilot_package(self):
        """Paper engines, apps and scripts cannot be affected by the form: none of them imports qtn.live."""
        offenders = []
        for p in ROOT.rglob("*.py"):
            rel = p.relative_to(ROOT).as_posix()
            if rel.startswith(("qtn/live/", "tests/", "docs/")) or "/." in "/" + rel:
                continue
            if IMPORT.search(p.read_text(errors="ignore")):
                offenders.append(rel)
        self.assertEqual(offenders, [])
        for sh in ROOT.glob("*.sh"):
            self.assertNotIn("qtn.live", sh.read_text(errors="ignore"), sh.name)

    def test_new_exit_modules_have_no_side_effects_on_import(self):
        import qtn.live.exit_policies as XP
        import qtn.live.failure_exit  # noqa: F401
        import qtn.live.fees  # noqa: F401
        self.assertTrue(all(p["status"] != "ACTIVE" for p in XP.POLICIES.values()))


class TestNoConfigurationRequired(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.c = Console(self.d, clock=Clock())

    def test_no_proposal_file(self):
        st = self.c.state()
        self.assertIsNone(st["proposal"])
        self.assertEqual((st["proposal_errors"], st["live_trading"], st["proposal_active"]), ([], False, False))
        self.assertTrue(self.c.save(GOOD)["ok"])                       # existing settings path works unchanged

    def test_blank_owner_values_have_no_effect_on_active_settings(self):
        self.c.save(GOOD)
        before = self.c.state()
        self.assertTrue(self.c.save_proposal(PROP)["ok"])
        after = self.c.state()
        for k in ("policy_hash", "settings", "live_blockers", "mode", "live_trading", "locked"):
            self.assertEqual(before[k], after[k], k)

    def test_policy_none_keeps_existing_exit_protections(self):
        p, e, _ = PR.validate(PROP)
        self.assertEqual(e, [])
        for k in ("emergency_stop", "account_loss_controls", "session_exits"):
            self.assertIn(k, p["exit"])                                 # locked, always on; NONE adds nothing
        self.c.save_proposal(PROP)
        self.assertEqual(Console(self.d, clock=Clock()).state()["proposal"]["exit"], p["exit"])   # reload

    def test_malformed_proposal_is_visible_and_harmless(self):
        self.c.save(GOOD)
        h = self.c.state()["policy_hash"]
        (self.d / "live" / "pilot_proposal.json").write_text("{not json")
        st = self.c.state()
        self.assertTrue(st["proposal_errors"])
        self.assertEqual((st["policy_hash"], st["live_trading"]), (h, False))
        self.assertTrue(self.c.save(dict(GOOD, max_entries_per_day=3))["ok"])   # existing settings still save

    def test_form_is_exit_only_and_cannot_reach_real_orders(self):
        for extra in ("mode", "broker", "entries", "scanner", "quantity", "allowlist", "live"):
            self.assertTrue(any("unknown section" in x for x in PR.validate(dict(PROP, **{extra: {}}))[1]), extra)
        self.c.save_proposal(PROP)
        self.assertFalse(self.c.save(dict(GOOD, mode="LIVE"))["ok"])
        self.assertFalse((self.d / "live" / "AUTHORIZATION.json").exists())
        saved = json.loads((self.d / "live" / "pilot_proposal.json").read_text())
        self.assertEqual(saved["status"], "PROPOSED_NOT_ACTIVE")


if __name__ == "__main__":
    unittest.main()
