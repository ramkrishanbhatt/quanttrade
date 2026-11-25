"""Chartink EOD liquidity section: same contract as Native, injected opener (never the network), never summed."""
import hashlib, io, json, unittest
import liquidity_eod as m

EOD_TABLE_SHA = "db6bf9aa455f83bb2f3e30223426d5f2028afe1cdd3c1428c89944167ec544f1"   # sha256 of eod_table source; identical constant pinned in quanttrade_next tests


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


class LiquidityEod(unittest.TestCase):
    def test_eod_table_source_identical_to_native(self):
        src = open(m.__file__).read()
        self.assertEqual(hashlib.sha256(src[src.index("def eod_table(payload, cards):"):].encode()).hexdigest(), EOD_TABLE_SHA)

    def test_rows_from_shared_service_one_per_instrument(self):
        seen = []
        def opener(url, timeout):
            seen.append(url)
            syms = url.split("symbols=")[1].split("%2C")
            rows = {s: {"as_of": "2026-11-18T15:25:00+05:30", "stale": False,
                        "horizons": {"intraday": {"liquidity_ceiling": 812}, "delivery": {"liquidity_ceiling": 4872}}}
                    for s in syms if s != "OUTSIDE"}
            return FakeResp(json.dumps({"rows": rows, "not_available": {"OUTSIDE": "not in the Native universe"}}).encode())
        cards = {"DELTAMAGNT": 3, "OUTSIDE": 1}
        rows, html = m.section(cards, opener=opener)
        self.assertEqual([(r["symbol"], r["cards"], r["intraday"], r["delivery"]) for r in rows],
                         [("DELTAMAGNT", 3, 812, 4872), ("OUTSIDE", 1, None, None)])
        self.assertEqual(rows[1]["status"], "UNKNOWN: not in the Native universe")
        self.assertTrue(seen[0].startswith("http://127.0.0.1:8788/api/capacity?symbols="))
        self.assertIn("never added up", html)
        self.assertNotIn("2436", html)              # 812 x 3 never shown

    def test_batches_of_200_and_unavailable_is_unknown(self):
        calls = []
        def opener(url, timeout):
            calls.append(url); return FakeResp(json.dumps({"rows": {}}).encode())
        m.fetch(["S%d" % i for i in range(450)], opener=opener)
        self.assertEqual(len(calls), 3)
        def down(url, timeout): raise OSError("refused")
        rows, _ = m.section({"X": 1}, opener=down)
        self.assertEqual(rows[0]["status"], "UNKNOWN: capacity service unavailable")


if __name__ == "__main__":
    unittest.main()
