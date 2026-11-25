"""C4 (2026-10-23): C1 + market tilt via the Upstox as-of regime. Run from this staging folder (its modules shadow the live ones)."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
LIVE = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(LIVE))
import alert_first_strategy as af  # noqa: E402  (staging copy)
import paper_bridge as pb  # noqa: E402  (staging copy)
from test_alert_first_strategy import AlertFirstTests  # noqa: E402

assert Path(af.__file__).parent == HERE and Path(pb.__file__).parent == HERE
C1 = json.loads((LIVE / "rules_active_shadows" / "rules_c1_trend_exit.json").read_text())
C4 = json.loads((HERE / "rules_c4_trend_exit_market_align.json").read_text())
G = C4["regime_gate"]
OBS = "2026-10-14T07:00:00+00:00"
UP = {"as_of": "2026-10-14T07:00:20+00:00", "index_pct": 0.4, "adv_share": 0.62, "n": 497}
DOWN = dict(UP, index_pct=-0.6, adv_share=0.30)
FLAT = dict(UP, index_pct=0.1, adv_share=0.50)


class Identity(unittest.TestCase):
    def test_single_factor_over_c1(self):
        diff = {k for k in set(C1) | set(C4) if C1.get(k) != C4.get(k)}
        self.assertEqual(diff, {"regime_gate", "version", "purpose"})
        self.assertNotIn("regime_gate", C1)


class Gate(unittest.TestCase):
    def test_align_thresholds(self):
        self.assertIsNone(pb.regime_block(UP, G, "long", OBS))
        self.assertEqual(pb.regime_block(UP, G, "short", OBS), "REGIME_NOT_ALIGNED_SHORT")
        self.assertIsNone(pb.regime_block(DOWN, G, "short", OBS))
        self.assertEqual(pb.regime_block(DOWN, G, "long", OBS), "REGIME_NOT_ALIGNED_LONG")
        self.assertEqual(pb.regime_block(FLAT, G, "long", OBS), "REGIME_NOT_ALIGNED_LONG")    # breadth 50% < 55%
        self.assertEqual(pb.regime_block(FLAT, G, "short", OBS), "REGIME_NOT_ALIGNED_SHORT")

    def test_unknown_stale_or_thin_blocks(self):
        self.assertEqual(pb.regime_block({}, G, "long", OBS), "REGIME_UNKNOWN")
        self.assertEqual(pb.regime_block(dict(UP, index_pct=None), G, "long", OBS), "REGIME_UNKNOWN")
        self.assertEqual(pb.regime_block(dict(UP, n=120), G, "long", OBS), "REGIME_UNKNOWN")
        self.assertEqual(pb.regime_block(dict(UP, as_of="2026-10-14T07:05:00+00:00"), G, "long", OBS), "REGIME_UNKNOWN")  # 5 min skew

    def test_fetch_failure_is_empty(self):
        pb._regime_cache.update(data=None)
        with patch.object(pb.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertEqual(pb.regime(), {})
        pb._regime_cache.update(data=None)


class EndToEnd(AlertFirstTests):
    """Same fixture as the live Chartink admission test (long Breakout + Early Momentum, 12:25 bucket)."""

    def cfg(self, gate):
        c = self.config()
        if gate:
            c["regime_gate"] = dict(G)
        return c

    def run_with(self, reg, gate=True):
        r = self.row(); r["5m low"] = 99.5
        widgets = {"BREAKOUT DETECTOR": {"TEST": dict(r, symbol="TEST")}}
        from datetime import datetime
        pb._regime_cache.update(data=None)
        with patch.object(pb, "regime", return_value=reg):
            return af.run(self.run_db("TEST", "Wed, Oct 14, 2026 12:25 PM"), widgets, OBS, "14th Oct, 12:28pm", self.cfg(gate),
                          datetime.fromisoformat(OBS))

    def test_long_admitted_only_in_up_market(self):
        calls, diag, _, _ = self.run_with(UP)
        self.assertEqual([c["symbol"] for c in calls], ["TEST"])
        calls, diag, _, _ = self.run_with(DOWN)
        self.assertEqual(calls, [])
        self.assertIn("REGIME_NOT_ALIGNED_LONG", diag[0]["blockers"])
        calls, diag, _, _ = self.run_with({})
        self.assertEqual(calls, [])
        self.assertIn("REGIME_UNKNOWN", diag[0]["blockers"])

    def test_without_gate_regime_is_ignored(self):
        calls, _, _, _ = self.run_with(DOWN, gate=False)
        self.assertEqual([c["symbol"] for c in calls], ["TEST"])


class CrossLedger(AlertFirstTests):
    """2026-10-23 bug: ledger B's pass re-advanced ledger A's open calls with Chartink-only prices (stale), overwriting
    A's bridged valuation. With active_hashes, an active ledger is advanced only by its own pass."""

    def two_passes(self, active):
        import hashlib
        from datetime import datetime
        a = self.config(); b = self.config(); b["version"] = "other-ledger"
        ha, hb = (hashlib.sha256(json.dumps(c, sort_keys=True).encode()).hexdigest() for c in (a, b))
        r = self.row(); r["5m low"] = 99.5
        db = self.run_db("TEST", "Wed, Oct 14, 2026 12:25 PM")
        af.run(db, {"BREAKOUT DETECTOR": {"TEST": dict(r, symbol="TEST")}}, OBS, "14th Oct, 12:28pm", a, datetime.fromisoformat(OBS))
        before = db.execute("SELECT payload FROM architecture_calls WHERE hash=?", (ha,)).fetchone()[0]
        later = "2026-10-14T07:05:00+00:00"   # next cycle: TEST no longer on any scanner row
        af.run(db, {}, later, "14th Oct, 12:33pm", b, datetime.fromisoformat(later), active_hashes={ha, hb} if active else None)
        after = db.execute("SELECT payload FROM architecture_calls WHERE hash=?", (ha,)).fetchone()[0]
        return json.loads(before), json.loads(after)

    def test_active_ledger_untouched_by_other_pass(self):
        before, after = self.two_passes(active=True)
        self.assertEqual(before, after)
        self.assertFalse(after["quote_stale"])

    def test_old_behaviour_overwrote_as_stale(self):
        before, after = self.two_passes(active=False)
        self.assertTrue(after["quote_stale"])
        self.assertEqual(after["lifecycle_status"], "DATA STALE — REVIEW")


del AlertFirstTests   # EndToEnd inherits and re-runs every live admission test against this staging copy

if __name__ == "__main__":
    unittest.main()
