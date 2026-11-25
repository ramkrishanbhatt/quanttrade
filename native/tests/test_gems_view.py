"""Gems — Core Experimental view model (CORE_DIAMOND_V1 paper research). Pure ordering/lifecycle logic only:
no engine, no ledger, no broker, no network."""
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qtn import gems as G  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

NOW = datetime(2026, 11, 13, 10, 30, tzinfo=IST)
CFG = json.loads((ROOT / "rules/native_v1_main.json").read_text())
P = {"freshness_s": 900, "quote_max_age_s": 60}


def cand(sym, score, age_s, side="long", lid=None, quote_age_s=5, **kw):
    q = NOW - timedelta(seconds=age_s)
    c = {"lifecycle_id": lid or "%s-%s-1" % (sym, side), "symbol": sym, "side": side, "strategy": "core_diamond_v1",
         "version": "core-diamond-v1-demo", "horizon": "INTRADAY" if side == "short" else "INTRADAY_TO_MULTIDAY",
         "score": score, "first_qualified_at": q, "last_alert_at": q, "alert_count": 1, "eligible": True,
         "blockers": [], "families": ["EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR"],
         "quote": {"ltp": 100.0, "as_of": NOW - timedelta(seconds=quote_age_s)}}
    c.update(kw)
    return c


def view(cands=(), positions=()):
    return G.build_view(list(cands), list(positions), NOW, CFG, P)


def ids(rows):
    return [r["lifecycle_id"] for r in rows]


class Ranking(unittest.TestCase):
    def test_best_score_first_then_younger_then_first_qualified_then_symbol(self):
        v = view([cand("AAA", 70, 300), cand("BBB", 90, 600), cand("CCC", 90, 120), cand("DDD", 90, 120)])
        self.assertEqual(ids(v["fresh"]["long"]), ["CCC-long-1", "DDD-long-1", "BBB-long-1", "AAA-long-1"])
        self.assertEqual([r["rank"] for r in v["fresh"]["long"]], [1, 2, 3, 4])

    def test_long_and_short_ranked_separately(self):
        v = view([cand("AAA", 50, 60), cand("SSS", 99, 60, side="short")])
        self.assertEqual(ids(v["fresh"]["long"]), ["AAA-long-1"])
        self.assertEqual(ids(v["fresh"]["short"]), ["SSS-short-1"])
        self.assertEqual(v["fresh"]["short"][0]["rank"], 1)

    def test_stale_expired_blocked_unknown_never_in_fresh(self):
        v = view([cand("OLD", 99, 901), cand("BLK", 99, 60, eligible=False, blockers=["STOP_DISTANCE"]),
                  cand("STQ", 99, 60, quote_age_s=61), cand("NOS", None, 60), cand("OK", 10, 60)])
        self.assertEqual(ids(v["fresh"]["long"]), ["OK-long-1"])
        states = {r["symbol"]: r["state"] for r in v["history"] + v["unknown"]}
        self.assertEqual(states, {"OLD": "EXPIRED", "BLK": "REJECTED", "STQ": "UNKNOWN", "NOS": "UNKNOWN"})
        self.assertIn("quote", " ".join(next(r for r in v["unknown"] if r["symbol"] == "STQ")["warnings"]))

    def test_score_change_reorders_but_keeps_identity(self):
        a, b = cand("AAA", 80, 60), cand("BBB", 70, 60)
        first = view([a, b])["fresh"]["long"]
        b2 = dict(b, score=95)
        second = view([a, b2])["fresh"]["long"]
        self.assertEqual(ids(second), ["BBB-long-1", "AAA-long-1"])
        self.assertEqual(set(ids(first)), set(ids(second)))

    def test_scores_are_labelled_uncalibrated(self):
        r = view([cand("AAA", 80, 60)])["fresh"]["long"][0]
        self.assertEqual(r["score_label"], "uncalibrated ranking score")


class Alerts(unittest.TestCase):
    def test_repeat_alert_never_resets_setup_age(self):
        c = cand("AAA", 80, 800)
        c2 = G.merge_alert(c, {"at": NOW - timedelta(seconds=10), "families": ["BREAKOUT DETECTOR"]})
        self.assertEqual(c2["first_qualified_at"], c["first_qualified_at"])
        self.assertEqual(c2["alert_count"], 2)
        self.assertEqual(c2["last_alert_at"], NOW - timedelta(seconds=10))
        later = G.merge_alert(c2, {"at": NOW, "families": []})  # noqa
        self.assertEqual(view([dict(later, first_qualified_at=c["first_qualified_at"])])["fresh"]["long"][0]
                         ["setup_age_s"], 800)

    def test_repeat_alert_cannot_revive_expired_setup(self):
        c = G.merge_alert(cand("AAA", 80, 1200), {"at": NOW, "families": []})
        v = view([c])
        self.assertEqual(v["fresh"]["long"], [])
        self.assertEqual(v["history"][0]["state"], "EXPIRED")

    def test_out_of_order_alert_does_not_move_clocks_backwards(self):
        c = cand("AAA", 80, 300)
        c2 = G.merge_alert(c, {"at": NOW - timedelta(seconds=900), "families": []})
        self.assertEqual(c2["last_alert_at"], c["last_alert_at"])
        self.assertEqual(c2["first_qualified_at"], c["first_qualified_at"])


class EvidenceGroups(unittest.TestCase):
    def test_bd_and_vb_share_one_credit(self):
        gs = G.evidence_groups(["BREAKOUT DETECTOR", "VOLUME BLAST DETECTOR", "EARLY MOMENTUM DISCOVERY"], CFG)
        self.assertEqual(len(gs), 2)
        bv = next(g for g in gs if g["credit_group"] == "m5_volume_breakout")
        self.assertEqual(sorted(bv["families"]), ["BREAKOUT DETECTOR", "VOLUME BLAST DETECTOR"])
        self.assertEqual(sum(g["credits"] for g in gs), 2)

    def test_labels_come_from_config_mapping_and_unknown_is_flagged(self):
        gs = G.evidence_groups(["SWING ACCUMULATION BUILDER", "MADE UP SCANNER"], CFG)
        labels = {g["credit_group"]: g["label"] for g in gs}
        self.assertEqual(labels["daily_accumulation"], "G3 Daily trend/accumulation")
        unk = next(g for g in gs if g["credit_group"] is None)
        self.assertEqual(unk["credits"], 0)
        self.assertIn("not in config", unk["label"])

    def test_repeat_alert_families_do_not_add_duplicate_credit(self):
        c = G.merge_alert(cand("AAA", 80, 60), {"at": NOW, "families": ["VOLUME BLAST DETECTOR"]})
        r = view([c])["fresh"]["long"][0]
        self.assertEqual(r["distinct_credits"], 2)


def pos(sym, state, lid, pl=None, **kw):
    p = {"lifecycle_id": lid, "symbol": sym, "side": "long", "strategy": "core_diamond_v1", "state": state,
         "entry_time": NOW - timedelta(minutes=40), "entry_price": 100.0, "quantity": 50,
         "stop": 98.5, "booked_pl": pl, "unrealised_pl": None, "quote": {"ltp": 101.0, "as_of": NOW}}
    p.update(kw)
    return p


class Positions(unittest.TestCase):
    def test_sections_and_tones(self):
        v = view([cand("NEW", 80, 60)],
                 [pos("ACT", "ACTIVE", "ACT-1", unrealised_pl=50.0), pos("PEN", "EXIT_PENDING", "PEN-1"),
                  pos("PRO", "PROTECTION", "PRO-1"), pos("DEG", "DEGRADED", "DEG-1"),
                  pos("EXT", "EXITED", "EXT-1", pl=-120.0, exit_time=NOW - timedelta(minutes=5))])
        self.assertEqual(ids(v["active"]), ["ACT-1"])
        self.assertEqual(sorted(ids(v["protection"])), ["DEG-1", "PEN-1", "PRO-1"])
        self.assertEqual(ids(v["history"]), ["EXT-1"])
        tone = {r["lifecycle_id"]: r["tone"] for r in v["active"] + v["protection"] + v["history"] + v["fresh"]["long"]}
        self.assertEqual(tone, {"ACT-1": "green", "PEN-1": "amber", "PRO-1": "amber", "DEG-1": "amber",
                                "EXT-1": "red", "NEW-long-1": "diamond"})

    def test_profitable_active_position_is_never_fresh(self):
        v = view([cand("ACT", 99, 60, lid="ACT-cand")], [pos("ACT", "ACTIVE", "ACT-1", unrealised_pl=900.0)])
        self.assertEqual(ids(v["fresh"]["long"]), [])
        r = next(x for x in v["history"] if x["lifecycle_id"] == "ACT-cand")
        self.assertEqual(r["state"], "REJECTED")
        self.assertIn("already held", " ".join(r["warnings"]))

    def test_exited_pl_is_frozen_and_post_exit_move_is_separate(self):
        p = pos("EXT", "EXITED", "EXT-1", pl=-120.0, exit_price=97.6, exit_time=NOW - timedelta(minutes=5),
                quote={"ltp": 104.0, "as_of": NOW})
        r = view([], [p])["history"][0]
        self.assertEqual(r["pl"], -120.0)
        self.assertEqual(r["pl_kind"], "BOOKED (frozen)")
        self.assertAlmostEqual(r["post_exit_move_pct"], (104.0 / 97.6 - 1) * 100)

    def test_exited_positions_survive_newest_50_history_truncation(self):
        # 17 Nov live bug: Core keeps history[-50:]; 60 expired candidates pushed the exited trades out of the view.
        p = pos("EXT", "EXITED", "EXT-1", pl=-120.0, exit_time=NOW - timedelta(minutes=5))
        old = [cand("C%02d" % i, 50, 2000, lid="C%02d" % i) for i in range(60)]
        kept = view(old, [p])["history"][-50:]
        self.assertIn("EXT-1", ids(kept))
        self.assertEqual(kept[-1]["state"], "EXITED")

    def test_reentry_is_a_new_lifecycle_linked_to_the_old_one(self):
        v = view([], [pos("RE", "EXITED", "RE-1", pl=40.0, exit_time=NOW - timedelta(minutes=30)),
                      pos("RE", "ACTIVE", "RE-2", reentry_of="RE-1")])
        self.assertEqual(ids(v["active"]), ["RE-2"])
        self.assertEqual(v["active"][0]["reentry_of"], "RE-1")
        self.assertEqual(v["history"][0]["pl"], 40.0)

    def test_same_stock_in_two_strategies_stays_separate(self):
        v = view([], [pos("XYZ", "ACTIVE", "core-XYZ-1"),
                      pos("XYZ", "ACTIVE", "main-XYZ-1", strategy="native_v1")])
        self.assertEqual(sorted(ids(v["active"])), ["core-XYZ-1", "main-XYZ-1"])

    def test_exit_pending_shows_still_exposed(self):
        r = view([], [pos("PEN", "EXIT_PENDING", "PEN-1")])["protection"][0]
        self.assertIn("still exposed", r["state_text"])

    def test_missing_values_never_crash_and_are_marked(self):
        v = view([{"lifecycle_id": "X-1", "symbol": "X", "side": "long"}],
                 [{"lifecycle_id": "Y-1", "symbol": "Y", "state": None}])
        self.assertEqual(v["unknown"][0]["state"], "UNKNOWN")
        self.assertEqual(v["unknown"][1]["tone"], "grey")


class Isolation(unittest.TestCase):
    def test_preview_imports_no_broker_auth_or_ledger(self):
        code = ("import sys; sys.path.insert(0, %r); import tools.gems_preview as m; "
                "bad=[k for k in sys.modules if k.split('.')[0]=='qtn' and k not in "
                "('qtn','qtn.gems','qtn.gems_demo','qtn.timeutil')]; print(bad)") % str(ROOT)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "[]")

    def test_preview_binds_loopback_only(self):
        import importlib
        m = importlib.import_module("tools.gems_preview")
        self.assertEqual(m.HOST, "127.0.0.1")


class Validation(unittest.TestCase):
    """REVIEW item 9: invalid values are UNKNOWN (never ranked, never zero)."""

    def state(self, c):
        v = view([c])
        rows = v["fresh"]["long"] + v["fresh"]["short"] + v["history"] + v["unknown"]
        return rows[0]["state"]

    def test_nonfinite_or_boolean_scores_are_unknown(self):
        for s in (float("nan"), float("inf"), -float("inf"), True):
            self.assertEqual(self.state(cand("AAA", s, 60)), "UNKNOWN", s)

    def test_future_qualification_or_quote_is_unknown(self):
        self.assertEqual(self.state(cand("AAA", 80, -30)), "UNKNOWN")
        self.assertEqual(self.state(cand("AAA", 80, 60, quote_age_s=-10)), "UNKNOWN")

    def test_missing_nonfinite_or_nonpositive_price_is_unknown(self):
        for q in ({"ltp": None, "as_of": NOW}, {"ltp": 0.0, "as_of": NOW}, {"ltp": -3.0, "as_of": NOW},
                  {"ltp": float("nan"), "as_of": NOW}, {"as_of": NOW}, None):
            self.assertEqual(self.state(cand("AAA", 80, 60, quote=q)), "UNKNOWN", q)

    def test_bad_parameters_are_refused(self):
        for p in ({"freshness_s": 0, "quote_max_age_s": 60}, {"freshness_s": 900, "quote_max_age_s": -1},
                  {"freshness_s": float("nan"), "quote_max_age_s": 60}, {"quote_max_age_s": 60}):
            with self.assertRaises(ValueError):
                G.build_view([], [], NOW, CFG, p)

    def test_quote_for_another_symbol_is_unknown(self):
        self.assertEqual(self.state(cand("AAA", 80, 60, quote={"symbol": "BBB", "ltp": 10.0, "as_of": NOW})),
                         "UNKNOWN")

    def test_missing_pl_is_none_not_zero(self):
        r = view([], [pos("P", "ACTIVE", "P-1")])["active"][0]
        self.assertIsNone(r["pl"])


class CurrentVsSeenEvidence(unittest.TestCase):
    def test_repeat_alert_families_are_recorded_as_seen_not_current(self):
        c = G.merge_alert(cand("AAA", 80, 60), {"at": NOW, "families": ["SWING ACCUMULATION BUILDER"]})
        self.assertNotIn("SWING ACCUMULATION BUILDER", c["families"])
        self.assertIn("SWING ACCUMULATION BUILDER", c["families_seen"])
        r = view([c])["fresh"]["long"][0]
        self.assertEqual(r["distinct_credits"], 2)
        self.assertIn("SWING ACCUMULATION BUILDER", r["families_seen"])


class NotConnected(unittest.TestCase):
    def test_normal_server_payload_has_no_records_and_says_not_connected(self):
        v = G.not_connected_payload(NOW)
        self.assertFalse(v["connected"])
        self.assertEqual(v["fresh"], {"long": [], "short": []})
        for k in ("active", "protection", "history", "unknown"):
            self.assertEqual(v[k], [])
        self.assertIn("not connected", v["reason"].lower())

    def test_normal_server_never_imports_demo_data(self):
        src = (ROOT / "qtn/server.py").read_text()
        self.assertIn('"/api/gems"', src)
        self.assertNotIn("gems_demo", src)


if __name__ == "__main__":
    unittest.main()


class CoreCardFieldsSurvive(unittest.TestCase):
    """Main/Core parity: supplied plan, qualification and exit fields survive the view and the API JSON unchanged."""

    def test_position_and_candidate_fields_carried(self):
        from qtn import gems_demo as D
        n, c, p = D.scenario(0)
        v = G.build_view(c, p, n, CFG, D.PARAMS)
        pos = {r["lifecycle_id"]: r for k in ("active", "protection", "history") for r in v[k]}
        src = {x["lifecycle_id"]: x for x in p}
        for lid in ("core-THETABNK-1", "core-PSIMETAL-1", "core-IOTASTL-1", "core-RHOMED-1", "core-LAMBDIT-1"):
            r, s = pos[lid], src[lid]
            for k in G.CARRY:
                if s.get(k) is not None:
                    self.assertEqual(r[k], s[k], "%s %s lost" % (lid, k))
            self.assertEqual(r["score"], s["score"])
            self.assertTrue(r["groups"], "qualification evidence kept on the position")
            self.assertEqual(r["day_change_pct"], s["quote"]["day_change_pct"])
        self.assertEqual(pos["core-RHOMED-1"]["entry_session"], "2026-11-12")
        self.assertEqual(pos["core-IOTASTL-1"]["exit_pending_reason"], src["core-IOTASTL-1"]["exit_pending_reason"])
        self.assertEqual(pos["core-LAMBDIT-1"]["exit_reason"], "TRAIL STOP")
        self.assertIn("target2", pos["core-THETABNK-1"]["not_used"])
        self.assertNotIn("target2", pos["core-THETABNK-1"])           # not invented
        self.assertEqual(pos["core-PSIMETAL-1"]["side"], "short")
        fresh = v["fresh"]["long"][0]
        for k in ("initial_stop", "target1", "entry_range_low", "first_discovered_at", "reference_price"):
            self.assertIn(k, fresh)

    def test_absent_fields_stay_absent(self):
        now = datetime(2026, 11, 13, 10, 30, tzinfo=IST)
        p = {"lifecycle_id": "x", "symbol": "X", "side": "long", "strategy": "s", "state": "ACTIVE",
             "quote": {"ltp": 10.0, "as_of": now}}
        r = G.build_view([], [p], now, CFG, {"freshness_s": 900, "quote_max_age_s": 60})["active"][0]
        for k in ("target1", "target2", "initial_stop", "mfe_pct", "exit_reason"):
            self.assertNotIn(k, r)
