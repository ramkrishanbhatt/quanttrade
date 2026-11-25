import json
import sqlite3
import unittest
from datetime import datetime, timezone

from qtn import rule_lab_native as lab

LONG = {"id": "t_long", "name": "Test Long", "side": "long", "stop_field": "15m vwap",
        "entry": {"all": [{"field": "ltp", "op": ">", "other": "vwap"}, {"field": "risk_pct", "op": "<=", "value": 2}]}}


def row(ltp, vwap=100.0, vwap15=99.0):
    return {"ltp": ltp, "vwap": vwap, "15m vwap": vwap15}


def at(hhmm):
    return datetime(2026, 10, 26, *hhmm, tzinfo=lab.IST).astimezone(timezone.utc)


class Evaluate(unittest.TestCase):
    def test_missing_is_unknown_not_pass(self):
        self.assertIsNone(lab.evaluate({"field": "a", "op": ">", "value": 1}, {"a": "UNAVAILABLE (not provided by Upstox)"}))
        self.assertFalse(lab.evaluate({"all": [{"field": "a", "op": ">", "value": 1}, {"field": "b", "op": ">", "value": 1}]},
                                      {"a": 0, "b": None}))
        self.assertTrue(lab.evaluate({"any": [{"field": "a", "op": ">", "value": 1}, {"field": "b", "op": ">", "value": 1}]},
                                     {"a": None, "b": 2}))

    def test_prepare_lowercases_and_turnover(self):
        r = lab.prepare({"X": {"Ltp": 10, "Daily volume": 5}})["X"]
        self.assertEqual(r["ltp"], 10)
        self.assertEqual(r["turnover_proxy"], 50)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        lab.setup(self.db)

    def step(self, hhmm, ltp, vwap15=99.0):
        t = at(hhmm)
        return lab.process(self.db, t.isoformat(), [LONG], {"S": row(ltp, vwap15=vwap15)}, now=t)

    def trial(self):
        return json.loads(self.db.execute("SELECT payload FROM lab_trials").fetchone()[0])

    def test_entry_trail_protect_and_exit(self):
        self.step((9, 40), 100.5)                 # ltp > vwap, risk (100.5-99)/100.5 = 1.49% -> entry
        t = self.trial()
        self.assertEqual((t["state"], t["entry"], t["stop"]), ("OPEN", 100.5, 99.0))
        self.step((9, 41), 101.6, vwap15=100.0)   # +1.09%: protection reached; stop tightens to 100.0, then breakeven 100.5
        t = self.trial()
        self.assertTrue(t["profit_protection_reached"])
        self.assertEqual(t["stop"], 100.5)
        self.step((9, 42), 101.0, vwap15=99.5)    # looser VWAP never loosens the stop
        self.assertEqual(self.trial()["stop"], 100.5)
        self.step((9, 43), 100.4)                 # crosses breakeven stop -> TRAIL HIT at observed price
        t = self.trial()
        self.assertEqual(t["state"], "TRAIL HIT")
        self.assertAlmostEqual(t["result_pct"], (100.4 / 100.5 - 1) * 100)

    def test_one_trial_per_symbol_and_session_end(self):
        self.step((9, 40), 100.5)
        self.step((9, 41), 100.6)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM lab_trials").fetchone()[0], 1)
        self.step((15, 30), 100.7)
        self.assertEqual(self.trial()["state"], "SESSION END")

    def test_stale_or_out_of_session_columns_do_nothing(self):
        t = at((9, 40))
        valid, _ = lab.process(self.db, t.isoformat(), [LONG], {"S": row(100.5)}, now=at((9, 50)))
        self.assertFalse(valid)
        valid, _ = lab.process(self.db, at((9, 10)).isoformat(), [LONG], {"S": row(100.5)}, now=at((9, 10)))
        self.assertFalse(valid)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM lab_trials").fetchone()[0], 0)

    def test_short_mirror(self):
        short = dict(LONG, id="t_short", side="short",
                     entry={"all": [{"field": "ltp", "op": "<", "other": "vwap"}, {"field": "risk_pct", "op": "<=", "value": 2}]})
        t = at((10, 0))
        lab.process(self.db, t.isoformat(), [short], {"S": row(98.5, vwap=100.0, vwap15=99.5)}, now=t)
        tr = self.trial()
        self.assertEqual((tr["side"], tr["stop"]), ("short", 99.5))


class Configs(unittest.TestCase):
    def test_native_configs_mirror_chartink_without_flow(self):
        configs = lab.load_configs()
        self.assertEqual({c["id"] for c in configs}, {"long_break", "long_break_before1400", "long_trend", "long_trend_before1400",
                                                       "short_break", "short_break_volume", "short_trend"})
        for c in configs:
            text = json.dumps(c["entry"])
            self.assertNotIn("qty", text, c["id"])
            self.assertNotIn("prev 15m", text, c["id"])
            self.assertIn(c["side"], ("long", "short"))


if __name__ == "__main__":
    unittest.main()
