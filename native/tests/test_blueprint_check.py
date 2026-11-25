"""Blueprint capability check (2026-10-27): an external research JSON is mapped field-by-field to the native field
registry before anyone may load it. UNAVAILABLE fails, unregistered fields are UNKNOWN, and UNKNOWN never becomes
PASS. Unsupported top-level keys and operators are reported as required schema changes; nothing is written."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.research import blueprint_check as B  # noqa: E402

TEMPLATE = json.loads((ROOT / "rules" / "native_v1_main.json").read_text())


def bp(cond, **top):
    d = {k: TEMPLATE[k] for k in TEMPLATE}
    d["confluence"] = {"long": {"condition": cond}}
    d.update(top)
    return d


class Fields(unittest.TestCase):
    def test_available_fields_pass(self):
        r = B.check(bp({"all": [{"left": "ltp", "op": ">", "right": "d_vwap"}]}), TEMPLATE)
        self.assertEqual(r["fields"]["ltp"], "EXACT SOURCE")
        self.assertNotIn("FAIL", [f["verdict"] for f in r["conditions"]])

    def test_executed_flow_is_unavailable_and_fails(self):
        r = B.check(bp({"all": [{"left": "m5_buy_sell_qty_ratio", "op": ">", "right": 1.2}]}), TEMPLATE)
        self.assertEqual(r["fields"]["m5_buy_sell_qty_ratio"], "UNAVAILABLE")
        self.assertEqual(r["verdict"], "FAIL")

    def test_unregistered_field_is_unknown_never_pass(self):
        r = B.check(bp({"all": [{"left": "sector_rank", "op": "<", "right": 3},
                                {"left": "ltp", "op": ">", "right": "d_vwap"}]}), TEMPLATE)
        self.assertEqual(r["fields"]["sector_rank"], "UNKNOWN")
        self.assertEqual(r["verdict"], "UNKNOWN")

    def test_standing_book_is_labelled_not_flow(self):
        r = B.check(bp({"all": [{"left": "tbq", "op": ">", "right": "tsq"}]}), TEMPLATE)
        self.assertIn("STANDING", r["notes"]["tbq"])


class Schema(unittest.TestCase):
    def test_unsupported_keys_and_ops_reported(self):
        d = bp({"all": [{"left": "ltp", "op": "crosses_above", "right": "d_vwap"}]},
               partial_exits={"t1_fraction": 0.5}, daily_trade_quota=15)
        r = B.check(d, TEMPLATE)
        self.assertEqual(sorted(r["unsupported_top_level_keys"]), ["daily_trade_quota", "partial_exits"])
        self.assertEqual(r["verdict"], "FAIL")
        self.assertTrue(any("crosses_above" in e for e in r["schema_errors"]))

    def test_missing_required_sections(self):
        d = bp({"all": [{"left": "ltp", "op": ">", "right": "d_vwap"}]})
        del d["risk"]
        r = B.check(d, TEMPLATE)
        self.assertIn("risk", r["missing_top_level_keys"])
        self.assertEqual(r["verdict"], "FAIL")

    def test_check_does_not_mutate_input(self):
        d = bp({"all": [{"left": "ltp", "op": ">", "right": "d_vwap"}]})
        before = json.dumps(d, sort_keys=True)
        B.check(d, TEMPLATE)
        self.assertEqual(json.dumps(d, sort_keys=True), before)


if __name__ == "__main__":
    unittest.main()
