"""native_v1_regime / native_v1_wide shadows and the liquidity extension (SHADOW_REGIME_AND_WIDE_CONTRACT.md)."""
import io
import json
import sys
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import universe  # noqa: E402
from qtn.bars import Bar  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.engine import StrategyRunner  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN, inject, long_snap  # noqa: E402
from tests.test_review_p1 import FAMS, D, at, q, short_snap  # noqa: E402

CH = ROOT / "rules" / "staging"   # staged, not auto-loaded (2026-10-22)
REGIME = json.loads((CH / "native_v1_regime.json").read_text())
WIDE = json.loads((CH / "native_v1_wide.json").read_text())
BEAR = {"index_pct": -0.6, "adv_share": 0.08, "n": 497}
BULL = {"index_pct": 0.4, "adv_share": 0.7, "n": 497}


def runner(rs, market=None):
    r = StrategyRunner(rs, Ledger(":memory:"), D, 100, known_fields())
    r.market = market if market is not None else {}
    return r


def diamond_long(r, B=None):
    B = B or at(10, 0)
    inject(r, "AAA", B, FAMS)
    rows = r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), q(105.0, B + timedelta(seconds=3)), True, B + timedelta(seconds=4))
    return rows[0][6], r.finalize_boundary(B, "x")


def diamond_short(r, B=None):
    B = B or at(11, 0)
    inject(r, "BBB", B, ("RISK-OFF / LONG EXIT STATE", "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR"))
    rows = r.evaluate_bucket("BBB", "NSE_EQ|B", B, short_snap(), q(95.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
    return next(x for x in rows if x[3] == "short")[6], r.finalize_boundary(B, "x")


class RegimeGate(unittest.TestCase):
    def test_long_blocked_in_broad_selloff_but_main_still_enters(self):
        why, opened = diamond_long(runner(REGIME, {"regime": BEAR}))
        self.assertEqual(opened, [])
        self.assertIn("REGIME_BLOCK_LONG", why)
        _why, opened = diamond_long(runner(MAIN, {"regime": BEAR}))
        self.assertEqual(len(opened), 1)                            # Main has no regime gate

    def test_long_allowed_when_market_is_not_broadly_down(self):
        why, opened = diamond_long(runner(REGIME, {"regime": BULL}))
        self.assertEqual(len(opened), 1, why)
        self.assertEqual(opened[0]["entry_assessment"]["regime"]["gate"], "PASS")
        mixed = {"index_pct": -0.2, "adv_share": 0.5, "n": 497}     # index down but breadth fine: allowed
        self.assertEqual(len(diamond_long(runner(REGIME, {"regime": mixed}))[1]), 1)

    def test_short_mirror_and_unknown_blocks(self):
        why, opened = diamond_short(runner(REGIME, {"regime": BULL}))
        self.assertEqual(opened, [])
        self.assertIn("REGIME_BLOCK_SHORT", why)
        self.assertEqual(len(diamond_short(runner(REGIME, {"regime": BEAR}))[1]), 1)
        why, opened = diamond_long(runner(REGIME, {"regime": {"index_pct": None, "adv_share": 0.5, "n": 497}}))
        self.assertIn("REGIME_UNKNOWN", why)
        why, opened = diamond_long(runner(REGIME, {"regime": dict(BULL, n=50)}))
        self.assertIn("REGIME_UNKNOWN", why)


class CircuitGate(unittest.TestCase):
    def test_unknown_or_at_circuit_blocks_otherwise_enters(self):
        self.assertIn("CIRCUIT_LIMIT_UNKNOWN", diamond_long(runner(WIDE, {"circuits": {}}))[0])
        self.assertIn("AT_UPPER_CIRCUIT", diamond_long(runner(WIDE, {"circuits": {"NSE_EQ|A": (90.0, 105.5)}}))[0])
        self.assertEqual(len(diamond_long(runner(WIDE, {"circuits": {"NSE_EQ|A": (90.0, 120.0)}}))[1]), 1)
        self.assertIn("AT_LOWER_CIRCUIT", diamond_short(runner(WIDE, {"circuits": {"NSE_EQ|B": (94.5, 110.0)}}))[0])


class DeskScope(unittest.TestCase):
    MEMBERS = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"},
               {"symbol": "XXX", "instrument_key": "NSE_EQ|X", "core": False}]

    def desk(self):
        return Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), self.MEMBERS, [MAIN, WIDE], D, "fixture", known_fields())

    def test_extension_member_only_for_extended_runner_and_only_when_warm(self):
        d = self.desk()
        seen = {r.name: set() for r in d.runners}
        for r in d.runners:
            orig = r.eval_families
            r.eval_families = (lambda sym, *a, _r=r, _o=orig: (seen[_r.name].add(sym), _o(sym, *a))[1])
        for key in ("NSE_EQ|A", "NSE_EQ|X"):
            d.bars[key].m1[at(9, 59)] = Bar(at(9, 59), 1, 100, 100, 100, 100, 10)
        d.evaluate_boundary(at(10, 0), live=False, now=at(10, 0, 3))
        self.assertEqual(seen, {"native_v1": {"AAA"}, "native_v1_wide": {"AAA"}})     # X not warm
        d.warm.add("NSE_EQ|X")
        d.evaluate_boundary(at(10, 1), live=False, now=at(10, 1, 3))
        self.assertEqual(seen, {"native_v1": {"AAA"}, "native_v1_wide": {"AAA", "XXX"}})
        self.assertIs(d.runners[0].market, d.market)

    def test_regime_uses_core_as_of_quotes_only(self):
        d = self.desk()
        d.qhist["NSE_EQ|A"] = [{"ltp": 101.0, "cp": 100.0, "ltt": at(9, 59), "recv": at(9, 59)},
                               {"ltp": 99.0, "cp": 100.0, "ltt": at(10, 0, 30), "recv": at(10, 0, 30)}]   # after B
        d.qhist["NSE_EQ|X"] = [{"ltp": 50.0, "cp": 60.0, "ltt": at(9, 59), "recv": at(9, 59)}]
        # freeze epoch 2026-10-22: the index must ALSO be as-of B (a later quote is never used) and fresh
        d.index_hist["NSE_INDEX|Nifty 50"] = [{"ltp": 99.0, "cp": 100.0, "ltt": at(9, 59, 50), "recv": at(9, 59, 51)},
                                              {"ltp": 101.0, "cp": 100.0, "ltt": at(10, 0, 1), "recv": at(10, 0, 2)}]
        reg = d.regime(at(10, 0))
        self.assertEqual((reg["n"], reg["advancing"], reg["adv_share"], reg["index_pct"]), (1, 1, 1.0, -1.0))
        self.assertEqual(reg["index_age_s"], 10.0)

    def test_regime_rejects_stale_index_and_stale_breadth(self):
        d = self.desk()
        d.qhist["NSE_EQ|A"] = [{"ltp": 101.0, "cp": 100.0, "ltt": at(9, 40), "recv": at(9, 40)}]      # 20 min old at B
        d.index_hist["NSE_INDEX|Nifty 50"] = [{"ltp": 99.0, "cp": 100.0, "ltt": at(9, 57), "recv": at(9, 57)}]  # 3 min old
        reg = d.regime(at(10, 0))
        self.assertEqual((reg["n"], reg["adv_share"], reg["index_pct"]), (0, None, None))


def bhav(rows):
    buf = io.StringIO()
    buf.write("TradDt,ISIN,TckrSymb,SctySrs,ClsPric,TtlTrfVal\n")
    for r in rows:
        buf.write(",".join(str(x) for x in (r[0], r[1], r[2], "EQ", r[3], r[4])) + "\n")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("BhavCopy.csv", buf.getvalue())
    return out.getvalue()


class LiquidityExtension(unittest.TestCase):
    INS = [{"segment": "NSE_EQ", "instrument_type": "EQ", "isin": i, "instrument_key": "NSE_EQ|" + i, "trading_symbol": s}
           for i, s in (("IN1", "LIQ"), ("IN2", "THIN"), ("IN3", "PENNY"), ("IN4", "CORE"), ("IN6", "GAPPY"))]

    def test_median_turnover_price_core_and_presence_rules(self):
        cr = 1e7
        days = [bhav([("d", "IN1", "LIQ", 100, 6 * cr), ("d", "IN2", "THIN", 100, 1 * cr), ("d", "IN3", "PENNY", 10, 50 * cr),
                      ("d", "IN4", "CORE", 100, 90 * cr), ("d", "IN5", "NOINS", 100, 90 * cr), ("d", "IN6", "GAPPY", 100, 90 * cr)]),
                bhav([("d", "IN1", "LIQ", 100, 4 * cr), ("d", "IN2", "THIN", 100, 9 * cr), ("d", "IN3", "PENNY", 10, 50 * cr),
                      ("d", "IN4", "CORE", 100, 90 * cr), ("d", "IN5", "NOINS", 100, 90 * cr)]),
                bhav([("d", "IN1", "LIQ", 100, 5.5 * cr), ("d", "IN2", "THIN", 100, 2 * cr), ("d", "IN3", "PENNY", 10, 50 * cr),
                      ("d", "IN4", "CORE", 100, 90 * cr), ("d", "IN5", "NOINS", 100, 90 * cr), ("d", "IN6", "GAPPY", 100, 90 * cr)])]
        ext = universe.build_liquid_extension([("2026102%d" % i, b) for i, b in enumerate(days)], self.INS, {"IN4"}, 5.0, 20.0)
        self.assertEqual([m["symbol"] for m in ext["members"]], ["LIQ"])          # median 5.5 cr
        self.assertFalse(ext["members"][0]["core"])
        self.assertEqual([e["symbol"] for e in ext["exceptions"]], ["NOINS"])
        self.assertEqual(ext["version"]["bhavcopy_dates"], ["20261020", "20261021", "20261022"])

    def test_fetch_skips_weekends_holidays_and_error_pages_and_caches(self):
        calls = []

        def fake(url):
            calls.append(url)
            if "20261016" in url:
                return b"<html>blocked</html>"
            if "20261014" in url:
                raise OSError("404")
            return bhav([("d", "IN1", "LIQ", 100, 1e8)])
        with tempfile.TemporaryDirectory() as t:
            got = universe.fetch_bhavcopies(date(2026, 10, 19), Path(t), sessions=2, fetch=fake)   # Monday
            self.assertEqual([y for y, _ in got], ["20261015", "20261013"])
            n = len(calls)
            universe.fetch_bhavcopies(date(2026, 10, 19), Path(t), sessions=2, fetch=fake)
            self.assertEqual(len(calls) - n, 2)       # cached days not refetched; failed days retried


if __name__ == "__main__":
    unittest.main()


class AppExtension(unittest.TestCase):
    def runtime(self, tmp, **env):
        from qtn.app import Runtime
        cfg = Config(dict({"HOME": tmp, "QTN_DATA_DIR": tmp + "/data", "QTN_PROVIDER": "fixture", "UPSTOX_API_KEY": "",
                           "UPSTOX_API_SECRET": ""}, **env))
        rt = Runtime(cfg)
        (cfg.data_dir).mkdir(parents=True, exist_ok=True)
        (cfg.data_dir / "instruments_NSE.json").write_text(json.dumps(LiquidityExtension.INS))
        return rt

    def test_extension_only_when_an_extended_ruleset_is_loaded(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertFalse(self.runtime(t, QTN_RULES_CHALLENGERS="").extension_needed())
            self.assertTrue(self.runtime(t, QTN_RULES_CHALLENGERS=str(ROOT / "rules" / "staging")).extension_needed())

    def test_load_extension_builds_caches_and_survives_failure(self):
        orig = universe.fetch_bhavcopies
        try:
            with tempfile.TemporaryDirectory() as t:
                rt = self.runtime(t)
                universe.fetch_bhavcopies = lambda *a, **k: [("20261020", bhav([("d", "IN1", "LIQ", 100, 9e7)]))]
                ext = rt.load_extension([{"isin": "IN4"}])
                self.assertEqual([m["symbol"] for m in ext], ["LIQ"])
                self.assertTrue((rt.cfg.data_dir / "universe_extended_current.json").exists())
                universe.fetch_bhavcopies = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must use today's cache"))
                self.assertEqual([m["symbol"] for m in rt.load_extension([{"isin": "IN4"}])], ["LIQ"])
            with tempfile.TemporaryDirectory() as t:
                rt = self.runtime(t)
                universe.fetch_bhavcopies = lambda *a, **k: (_ for _ in ()).throw(OSError("NSE archive down"))
                self.assertEqual(rt.load_extension([{"isin": "IN4"}]), [])              # core continues
                self.assertIn("UNAVAILABLE", rt.bootstrap_state["extension"]["stage"])
            with tempfile.TemporaryDirectory() as t:
                self.assertEqual(self.runtime(t, QTN_EXTENDED_UNIVERSE="").load_extension([]), [])   # switched off
        finally:
            universe.fetch_bhavcopies = orig
