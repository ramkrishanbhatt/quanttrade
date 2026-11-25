import json
import os
import stat
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import bars, indicators as ind, proto, rules as R, timeutil as T, universe  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

D = date(2026, 10, 16)


def at(h, m, s=0):
    return datetime(D.year, D.month, D.day, h, m, s, tzinfo=IST)


class TestProto(unittest.TestCase):
    def test_roundtrip(self):
        b = proto.encode_full_feed_response("NSE_EQ|INE1", 101.5, 1760600000000, 5000, 100.9, 99.0, (99, 102, 98.5, 101.5), 1760600000500)
        d = proto.decode_feed_response(b)
        f = d["feeds"]["NSE_EQ|INE1"]
        self.assertEqual(d["type"], "live_feed")
        self.assertEqual(f["kind"], "market_full")
        self.assertAlmostEqual(f["ltpc"]["ltp"], 101.5)
        self.assertEqual(f["vtt"], 5000)
        self.assertAlmostEqual(f["atp"], 100.9)
        self.assertEqual(f["ohlc"][0]["interval"], "1d")

    def test_truncated_raises(self):
        b = proto.encode_full_feed_response("K", 1.0, 1, 1, 1.0, 1.0)
        with self.assertRaises(proto.DecodeError):
            proto.decode_feed_response(b[:-3])

    def test_official_schema_if_available(self):
        p = Path("/tmp/upstox-python/upstox_client/feeder/proto")
        if not p.exists():
            self.skipTest("official SDK proto not present")
        sys.path.insert(0, str(p))
        try:
            import MarketDataFeedV3_pb2 as pb
        except Exception as e:  # protobuf runtime missing
            self.skipTest(str(e))
        r = pb.FeedResponse()
        r.type = 1
        mf = r.feeds["NSE_EQ|X"].fullFeed.marketFF
        mf.ltpc.ltp = 10.5
        mf.ltpc.ltt = 1760600000000
        mf.atp = 10.2
        mf.vtt = 77
        mf.tbq = 5.0
        q = mf.marketLevel.bidAskQuote.add()
        q.bidP = 10.45
        q.askP = 10.5
        d = proto.decode_feed_response(r.SerializeToString())
        x = d["feeds"]["NSE_EQ|X"]
        self.assertEqual((x["ltpc"]["ltp"], x["atp"], x["vtt"], x["tbq"], x["depth"][0]["askP"]), (10.5, 10.2, 77, 5.0, 10.5))


class TestTimeAndBars(unittest.TestCase):
    def test_session_alignment(self):
        self.assertEqual(T.bar_start(at(9, 19, 59), 5), at(9, 15))
        self.assertEqual(T.bar_start(at(9, 20), 5), at(9, 20))
        self.assertEqual(T.bar_start(at(9, 44), 15), at(9, 30))
        self.assertIsNone(T.last_completed_bucket_end(at(9, 19), 5))
        self.assertEqual(T.last_completed_bucket_end(at(9, 20, 1), 5), at(9, 20))

    def test_ticks_volume_and_quality(self):
        ib = bars.InstrumentBars("K")
        self.assertTrue(ib.on_tick(at(9, 15, 5), 100.0, 1000))
        self.assertFalse(ib.on_tick(at(9, 15, 5), 100.0, 1000))  # duplicate
        ib.on_tick(at(9, 15, 30), 101.0, 1500)
        self.assertFalse(ib.on_tick(at(9, 15, 10), 99.0, 1600))  # out of order
        ib.on_tick(at(9, 16, 1), 102.0, 1900)
        b0 = ib.m1[at(9, 15)]
        self.assertEqual((b0.open, b0.high, b0.close, b0.volume, b0.volume_partial), (100.0, 101.0, 101.0, 500, True))
        self.assertEqual(ib.m1[at(9, 16)].volume, 400)
        self.assertEqual((ib.duplicates, ib.out_of_order), (1, 1))

    def test_aggregation_completed_vs_forming(self):
        ib = bars.InstrumentBars("K")
        for m in range(0, 17):
            t = at(9, 15) + timedelta(minutes=m)
            ib.ingest_candle([t.isoformat(), 100 + m, 101 + m, 99 + m, 100.5 + m, 10, 0])
        done5, forming5 = ib.aggregate(5, at(9, 31, 30))
        self.assertEqual([b.start for b in done5], [at(9, 15), at(9, 20), at(9, 25)])
        self.assertEqual(forming5.start, at(9, 30))
        self.assertEqual(done5[0].volume, 50)
        self.assertEqual(done5[0].high, 105)
        done15, f15 = ib.aggregate(15, at(9, 29, 59))
        self.assertEqual(done15, [])  # first 15m bar not complete before 09:30
        done15, _ = ib.aggregate(15, at(9, 30))
        self.assertEqual(len(done15), 1)
        # a bar is never used before it completes: 1m bar [9:31,9:32) excluded at 9:31:30
        self.assertEqual(ib.minute_bars(at(9, 31, 30))[-1].start, at(9, 30))


class TestIndicators(unittest.TestCase):
    def test_sma_ema(self):
        xs = [1, 2, 3, 4, 5, 6]
        self.assertEqual(ind.sma(xs, 3)[-1], 5)
        e = ind.ema(xs, 3)
        self.assertEqual(e[2], 2)
        self.assertAlmostEqual(e[3], 3.0)

    def test_rsi_wilder_reference(self):
        # Wilder's classic 14-period example (values widely reproduced): first RSI ~70.53
        c = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28]
        self.assertAlmostEqual(ind.rsi(c, 14)[-1], 70.53, delta=0.1)

    def test_atr_supertrend_accdist(self):
        h, l, c = [10, 11, 12, 13], [9, 10, 11, 12], [9.5, 10.5, 11.5, 12.5]
        self.assertEqual(ind.true_range(h, l, c), [1, 1.5, 1.5, 1.5])
        line, d = ind.supertrend([10 + i for i in range(30)], [9 + i for i in range(30)], [9.8 + i for i in range(30)], 10, 3)
        self.assertEqual(d[-1], 1)
        self.assertLess(line[-1], 38.8)
        self.assertEqual(ind.accdist([2], [1], [2], [100]), [100.0])


class TestRules(unittest.TestCase):
    def test_tristate(self):
        snap = {"a": 2.0, "b": 1.0, "u": None}
        t = {"left": "a", "op": ">", "right": "b"}
        f = {"left": "b", "op": ">", "right": "a"}
        u = {"left": "u", "op": ">", "right": 0}
        self.assertEqual(R.evaluate({"all": [t, u]}, snap), R.UNKNOWN)
        self.assertEqual(R.evaluate({"all": [f, u]}, snap), R.FALSE)
        self.assertEqual(R.evaluate({"any": [t, u]}, snap), R.TRUE)
        self.assertEqual(R.evaluate({"any": [f, u]}, snap), R.UNKNOWN)
        self.assertEqual(R.evaluate({"not": u}, snap), R.UNKNOWN)
        self.assertEqual(R.evaluate({"left": "a", "op": ">=", "right": "b", "mult": 2}, snap), R.TRUE)

    def test_schema_rejects_code(self):
        for bad in ({"left": "a", "op": "exec", "right": 1}, {"left": "a", "op": ">", "right": 1, "code": "x"},
                    {"all": []}, {"left": "__import__('os')", "op": ">", "right": 1}):
            with self.assertRaises(R.RuleSchemaError):
                R.validate_node(bad, known_fields={"a"})

    def test_rulesets_valid_and_early_has_no_15m(self):
        from qtn.registry import known_fields
        for f in ("native_v1_main.json", "native_v1_shadow.json"):
            rs = json.loads((ROOT / "rules" / f).read_text())
            self.assertTrue(R.validate_ruleset(rs, known_fields()))
            self.assertFalse(rs["governance"]["broker_execution"])
        rs = json.loads((ROOT / "rules" / "native_v1_main.json").read_text())
        rs["confirmation"]["long"]["required"][0]["condition_early"] = {"left": "m15_close", "op": ">", "right": 1}
        with self.assertRaises(R.RuleSchemaError):
            R.validate_ruleset(rs)


class TestUniverse(unittest.TestCase):
    def test_join_and_exceptions(self):
        csv = ("Company Name,Industry,Symbol,Series,ISIN Code\nAlpha Ltd,IT,ALPHA,EQ,INE000A01011\n"
               "Beta Ltd,Bank,BETA,EQ,INE000B01011\nGamma,Auto,GAMMA,EQ,INE000C01011\n").encode()
        inst = [{"segment": "NSE_EQ", "isin": "INE000A01011", "instrument_type": "EQ", "instrument_key": "NSE_EQ|INE000A01011", "trading_symbol": "ALPHA"},
                {"segment": "NSE_EQ", "isin": "INE000B01011", "instrument_type": "EQ", "instrument_key": "NSE_EQ|INE000B01011", "trading_symbol": "BETANEW"},
                {"segment": "NSE_EQ", "isin": "INE000C01011", "instrument_type": "ETF", "instrument_key": "NSE_EQ|X", "trading_symbol": "GAMMA"},
                {"segment": "NSE_FO", "isin": "INE000A01011", "instrument_type": "FUT", "instrument_key": "NSE_FO|1", "trading_symbol": "ALPHA FUT"}]
        u = universe.build_universe(csv, inst)
        self.assertEqual([m["symbol"] for m in u["members"]], ["ALPHA", "BETANEW"])
        reasons = {e["symbol"]: e["reason"] for e in u["exceptions"]}
        self.assertIn("symbol differs", reasons["BETA"])
        self.assertIn("no NSE_EQ ordinary", reasons["GAMMA"])
        self.assertEqual(u["version"]["mapped_count"], 2)


class TestTokens(unittest.TestCase):
    def test_expiry_and_mode(self):
        from qtn.upstox import TokenStore
        issued = int(at(10, 0).timestamp())
        self.assertFalse(TokenStore.is_probably_expired(issued, (at(10, 0) + timedelta(hours=17)).timestamp()))
        self.assertTrue(TokenStore.is_probably_expired(issued, (at(10, 0) + timedelta(hours=17, minutes=31)).timestamp()))
        with tempfile.TemporaryDirectory() as d:
            ts = TokenStore(Path(d) / "t" / "tok.json")
            ts.save({"access_token": "abc", "user_id": "U"})
            self.assertEqual(stat.S_IMODE(os.stat(ts.path).st_mode), 0o600)
            self.assertEqual(ts.load()["access_token"], "abc")


if __name__ == "__main__":
    unittest.main()


class TestProtoGolden(unittest.TestCase):
    """Bytes serialized by the OFFICIAL Upstox MarketDataFeedV3_pb2 (generated with upstox-python 2.30.0)."""

    def test_official_golden_bytes(self):
        raw = bytes.fromhex((ROOT / "tests" / "golden_feed_v3.hex").read_text().strip())
        d = proto.decode_feed_response(raw)
        self.assertEqual(d["type"], "live_feed")
        self.assertEqual(d["current_ts"], 1760600000123)
        self.assertEqual(d["market_info"], {"NSE_EQ": "NORMAL_OPEN"})
        x = d["feeds"]["NSE_EQ|INE002A01018"]
        self.assertEqual((x["ltpc"]["ltp"], x["ltpc"]["ltt"], x["ltpc"]["cp"]), (1412.35, 1760600000000, 1400.0))
        self.assertEqual((x["atp"], x["vtt"], x["tbq"], x["tsq"]), (1409.87, 123456, 55555.0, 44444.0))
        self.assertEqual(x["depth"][0], {"bidQ": 10, "bidP": 1412.3, "askQ": 12, "askP": 1412.4})
        self.assertEqual([o["interval"] for o in x["ohlc"]], ["1d", "I1"])
        self.assertEqual(d["feeds"]["NSE_INDEX|Nifty 50"]["kind"], "index_full")
        from qtn.feed import normalize
        from qtn.timeutil import IST as _IST
        n = normalize("NSE_EQ|INE002A01018", x, datetime(2025, 10, 16, 13, 3, 21, tzinfo=_IST))
        self.assertEqual((n["day_high"], n["atp"], len(n["i1"])), (1420.0, 1409.87, 1))
        self.assertEqual(n["ltt"].tzinfo, n["recv"].tzinfo)

    def test_absent_type_field_is_initial_feed(self):
        """proto3 omits enum value 0, so the initial snapshot frame carries no type field at all."""
        raw = bytes.fromhex((ROOT / "tests" / "golden_feed_v3.hex").read_text().strip())
        self.assertEqual(raw[:2], b"\x08\x01")           # field 1 (type) = 1 (live_feed)
        d = proto.decode_feed_response(raw[2:])
        self.assertEqual(d["type"], "initial_feed")
        self.assertIn("NSE_EQ|INE002A01018", d["feeds"])
