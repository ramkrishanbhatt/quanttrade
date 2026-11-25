"""NATIVE_EXIT_LAB_V1 / CORE_CARRY_DAILY_V1 replay rules (research only; nothing here touches the engine or ledger)."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.timeutil import IST  # noqa: E402
from tools import exit_sprint as S  # noqa: E402
from tools import exit_variant_replay as X  # noqa: E402

CFG, CFG_HASH = S.load_config()
P, F, U = "PASS", "FAIL", "NOT AVAILABLE"


def at(h, m, d=19):
    return datetime(2026, 10, d, h, m, tzinfo=IST)


def g(structure, momentum=P, rng=P, trend=P):
    return {"STRUCTURE": structure, "MOMENTUM": momentum, "RANGE_LOCATION": rng, "TREND": trend}


def ev(h, m, groups, fp=None):
    return (at(h, m), groups, fp if fp is not None else "%02d%02d" % (h, m))


def flat_bars(prices, start=at(9, 15)):
    """One 1m bar per price; open = previous close, tiny wicks."""
    out, prev, t = [], prices[0], start
    for px in prices:
        out.append(X.Bar1(t, prev, max(prev, px) + 0.01, min(prev, px) - 0.01, px, 1000))
        prev, t = px, t + timedelta(minutes=1)
    return out


class Config(unittest.TestCase):
    def test_frozen_config_has_six_arms_and_scope_limits(self):
        self.assertEqual(list(CFG["arms"]), ["C0", "E1", "E2", "E3", "E4", "W1"])
        self.assertEqual(CFG["reentry"]["max_reentries"], 0)
        self.assertEqual(CFG["time_exit_ist"], "15:20")
        self.assertFalse(CFG["flow_fields_used"])
        self.assertEqual(CFG["arms"]["W1"]["label"], "IN_SAMPLE_RESEARCH")
        self.assertEqual(len(CFG_HASH), 16)

    def test_hash_changes_with_any_parameter(self):
        c = json.loads(json.dumps(CFG))
        c["delayed_trail"]["activate_r"] = 1.1
        self.assertNotEqual(S.config_hash(c), CFG_HASH)
        self.assertEqual(S.config_hash(json.loads(json.dumps(CFG))), CFG_HASH)


class Classify(unittest.TestCase):
    def test_structure_fail_is_fail(self):
        self.assertEqual(S.classify(g(F)), "FAIL")

    def test_optional_cannot_reach_two_is_fail(self):
        self.assertEqual(S.classify(g(P, F, F, P)), "FAIL")          # 1 pass, 0 unknown
        self.assertEqual(S.classify(g(P, F, F, U)), "FAIL")          # 0 pass + 1 unknown < 2

    def test_unknown_never_fails(self):
        self.assertEqual(S.classify(g(U)), "UNKNOWN")
        self.assertEqual(S.classify(g(P, F, U, P)), "UNKNOWN")       # 1 pass + 1 unknown could still reach 2
        self.assertEqual(S.classify(None), "UNKNOWN")                # no evaluation possible (missing bars)

    def test_pass(self):
        self.assertEqual(S.classify(g(P, P, F, P)), "PASS")


class TwoStrike(unittest.TestCase):
    def test_exit_on_second_consecutive_failure(self):
        b, log = S.two_strike([ev(10, 0, g(P)), ev(10, 5, g(F)), ev(10, 10, g(F))])
        self.assertEqual(b, at(10, 10))
        self.assertEqual([x["k"] for x in log], [0, 1, 2])

    def test_single_failure_does_not_exit_and_pass_resets(self):
        b, _ = S.two_strike([ev(10, 0, g(F)), ev(10, 5, g(P)), ev(10, 10, g(F)), ev(10, 15, g(P))])
        self.assertIsNone(b)

    def test_missing_data_freezes_counter(self):
        b, log = S.two_strike([ev(10, 0, g(F)), ev(10, 5, None), ev(10, 10, g(U)), ev(10, 15, g(F))])
        self.assertEqual(b, at(10, 15))
        self.assertEqual([x["k"] for x in log], [1, 1, 1, 2])
        self.assertEqual([x["status"] for x in log][1:3], ["UNKNOWN", "UNKNOWN"])

    def test_same_failing_evidence_counts_once(self):
        # two 5m boundaries inside one 15m bar whose failure comes only from unchanged 15m inputs (same fingerprint)
        evs = [ev(10, 35, g(P, F, F), fp="m15@10:30"), ev(10, 40, g(P, F, F), fp="m15@10:30"),
               ev(10, 45, g(P, F, F), fp="m15@10:45")]
        b, log = S.two_strike(evs)
        self.assertEqual(b, at(10, 45))
        self.assertEqual([x["k"] for x in log], [1, 1, 2])
        self.assertTrue(log[1]["aliased"])

    def test_failing_fingerprint_uses_only_failing_groups(self):
        t1 = {"STRUCTURE": ["ltp=10"], "TREND": ["m15_close=9"]}
        t2 = {"STRUCTURE": ["ltp=11"], "TREND": ["m15_close=9"]}
        groups = g(P, P, F, F)                                       # STRUCTURE passes; failure = RANGE + TREND
        self.assertEqual(S.failing_fp(groups, t1), S.failing_fp(groups, t2))
        self.assertNotEqual(S.failing_fp(g(F), t1), S.failing_fp(g(F), t2))


class DelayedTrail(unittest.TestCase):
    """Long, P=100, Stop0=98 (R=2). Activation at MFE >= 1R = 102 on completed 1m highs; update on 15m closes only."""

    def pos(self):
        return {"side": "long", "entry_price": 100.0, "entry_time": at(9, 59), "initial_stop": 98.0,
                "target1": None, "target2": None}

    class FixedLevels:
        def __init__(self, atr):
            self.atr = atr

        def at(self, B, fv, fa):
            return (None, self.atr) if fa == "m15_atr14" else (None, None)

    def replay(self, prices, atr=0.5, start=at(10, 0)):
        v = S.arm_variant(CFG, "E2")
        return X.walk(self.pos(), flat_bars(prices, start), v, levels=self.FixedLevels(atr))

    def test_no_activation_below_one_r_keeps_initial_stop(self):
        # rises to 101.9 (< 1R) then falls to 98.5: no trail, so no stop at breakeven; held to the 15:20 time exit
        prices = [100 + 0.1 * i for i in range(20)] + [98.5] * 340
        r = self.replay(prices)
        self.assertEqual(r["reason"], "TIME")

    def test_activates_at_one_r_and_trails_only_at_15m_close(self):
        # 10:00.. rises 0.2/min to 104 at 10:20, then falls. 15m closes: 10:15, 10:30 ...
        prices = [100 + 0.2 * i for i in range(21)] + [104 - 0.1 * i for i in range(60)]
        r = self.replay(prices)
        self.assertTrue(r["reason"].startswith("STOP"))
        # at 10:15 close: HH ~ 103.01, trail = max(100.16 floor, HH - 0.75) ~ 102.26; at 10:30 HH 104.01 -> 103.26
        self.assertGreater(r["exit_price"], 103.0)
        self.assertLess(r["exit_price"], 103.3)

    def test_floor_is_breakeven_plus_cost(self):
        # huge ATR makes HH - 1.5*ATR useless; the floor P*(1+0.0016)=100.16 binds once active
        prices = [100 + 0.2 * i for i in range(16)] + [103 - 0.1 * i for i in range(60)]
        r = self.replay(prices, atr=10.0)
        self.assertTrue(r["reason"].startswith("STOP"))
        self.assertAlmostEqual(r["exit_price"], 100.16 * (1 - 0.0005), places=2)

    def test_no_trail_arm_never_moves_stop(self):
        prices = [100 + 0.2 * i for i in range(21)] + [104 - 0.1 * i for i in range(55)]  # falls to ~98.6, above 98
        r = X.walk(self.pos(), flat_bars(prices, at(10, 0)), S.arm_variant(CFG, "E1"), levels=self.FixedLevels(0.5))
        self.assertEqual(r["reason"], "UNRESOLVED")                   # path ends above Stop0 before 15:20
        self.assertLess(r["ret"], 0)

    def test_parent_variant_unchanged(self):
        self.assertEqual(S.arm_variant(CFG, "C0"), {})


class ExitFamilyHandling(unittest.TestCase):
    def test_e3_and_e4_drop_risk_off_but_e1_e2_keep_it(self):
        self.assertTrue(S.arm_variant(CFG, "E3")["no_exit_family"])
        self.assertTrue(S.arm_variant(CFG, "E4")["no_exit_family"])
        self.assertFalse(S.arm_variant(CFG, "E1").get("no_exit_family", False))
        self.assertFalse(S.arm_variant(CFG, "E2").get("no_exit_family", False))

    def test_walk_uses_extra_exit_events_with_their_own_reason(self):
        pos = {"side": "long", "entry_price": 100.0, "entry_time": at(9, 59), "initial_stop": 98.0}
        bars = flat_bars([100.0] * 120, at(10, 0))
        r = X.walk(pos, bars, {"no_exit_family": True}, levels=DelayedTrail.FixedLevels(0.5),
                   exit_events=[at(10, 5)], extra_exits=[(at(10, 30), "TWO-STRIKE DEGRADATION")])
        self.assertEqual(r["reason"], "TWO-STRIKE DEGRADATION")
        self.assertEqual(r["exit_time"], "10:30")


class Window(unittest.TestCase):
    def test_w1_keeps_entries_11_to_1359_only(self):
        w = CFG["arms"]["W1"]["entry_window_ist"]
        self.assertFalse(S.in_window(at(10, 59), w))
        self.assertTrue(S.in_window(at(11, 0), w))
        self.assertTrue(S.in_window(at(13, 59), w))
        self.assertFalse(S.in_window(at(14, 0), w))


class Carry(unittest.TestCase):
    daily = {"status": "BULL", "sma10": 95.0, "st": 96.0, "session": "2026-10-16"}

    def test_carry_needs_yesterday_levels_and_stop_and_is_provisional(self):
        d = S.carry_decision(100.0, self.daily, stop=97.0)
        self.assertTrue(d["carry"])
        self.assertEqual(d["evidence"], "PROVISIONAL")
        self.assertEqual(d["daily_session"], "2026-10-16")
        self.assertFalse(S.carry_decision(95.5, self.daily, stop=90.0)["carry"])     # below yesterday's ST
        self.assertFalse(S.carry_decision(100.0, self.daily, stop=100.5)["carry"])   # at/below protective stop
        self.assertFalse(S.carry_decision(100.0, dict(self.daily, status="NOT_BULL"), stop=90.0)["carry"])
        self.assertFalse(S.carry_decision(None, self.daily, stop=90.0)["carry"])

    def test_overnight_gap_is_priced_at_next_session_first_trade(self):
        nxt = flat_bars([95.0, 94.0, 96.0], at(9, 15, d=20))
        nxt[0].open = 95.5                                           # gapped below the 97 stop
        px, why, t = S.next_session_fill(nxt, stop=97.0)
        self.assertEqual((px, why, t), (95.5, "GAP_THROUGH_STOP", at(9, 15, d=20)))

    def test_no_gap_means_no_fill(self):
        nxt = flat_bars([99.0, 99.5], at(9, 15, d=20))
        self.assertIsNone(S.next_session_fill(nxt, stop=97.0))


class CoreIdentity(unittest.TestCase):
    def test_core_v1_1_identity_files_unchanged(self):
        from qtn import core_runtime, core_sized
        self.assertEqual(core_runtime.files_hash(core_runtime.CORE_MODULES), core_sized.V1_1_IMPLEMENTATION)

    def test_sprint_tool_never_opens_a_writable_ledger(self):
        src = (ROOT / "tools" / "exit_sprint.py").read_text()
        self.assertNotIn("sqlite3.connect(", src.replace("open_ro", ""))


class Report(unittest.TestCase):
    def test_paired_metrics_days_won_and_capture(self):
        mk = lambda arm, sym, day, ret, mfe: {"arm": arm, "symbol": sym, "session": day, "ret": ret, "peak": mfe,
                                              "mae": -0.3, "closed": True, "reason": "TIME"}
        rows = [mk("C0", "A", "d1", 0.1, 1.0), mk("E1", "A", "d1", 0.3, 1.0),
                mk("C0", "B", "d2", 0.2, 1.0), mk("E1", "B", "d2", 0.1, 1.0)]
        rep = S.summarise(rows, cost_pct=0.16)
        e1 = rep["E1"]
        self.assertAlmostEqual(e1["paired_delta_mean"], 0.05)
        self.assertEqual(e1["days_won"], 1)
        self.assertEqual(e1["days"], 2)
        self.assertAlmostEqual(e1["capture_ratio"], 0.2)
        self.assertAlmostEqual(e1["net_mean_pct"], 0.2 - 0.16)

    def test_window_arm_is_compared_as_a_subset_not_paired(self):
        mk = lambda arm, sym, ret: {"arm": arm, "symbol": sym, "session": "d1", "ret": ret, "peak": 1.0, "mae": -0.1,
                                    "closed": True, "reason": "TIME"}
        rep = S.summarise([mk("C0", "A", 0.1), mk("C0", "B", 0.3), mk("W1", "B", 0.3)], cost_pct=0.16)
        self.assertNotIn("paired_delta_mean", rep["W1"])
        self.assertAlmostEqual(rep["W1"]["subset_minus_c0_all"], 0.1)


if __name__ == "__main__":
    unittest.main()
