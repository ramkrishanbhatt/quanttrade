import base64
import copy
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import rules as R  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.engine import StrategyRunner  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

from tests.test_engine import MAIN, inject, long_snap  # noqa: E402
from tests.test_review_p1 import FAMS, at, open_long, q  # noqa: E402

D = date(2026, 10, 16)
PARITY = json.loads((ROOT / "rules" / "chartink_parity_v19_3.json").read_text())


class TestAtLeast(unittest.TestCase):
    def test_semantics(self):
        t = {"left": "a", "op": ">", "right": 0}
        f = {"left": "a", "op": "<", "right": 0}
        u = {"left": "u", "op": ">", "right": 0}
        s = {"a": 1.0, "u": None}
        self.assertEqual(R.evaluate({"atleast": 2, "of": [t, t, f]}, s), R.TRUE)
        self.assertEqual(R.evaluate({"atleast": 2, "of": [t, u, f]}, s), R.UNKNOWN)
        self.assertEqual(R.evaluate({"atleast": 2, "of": [t, f, f]}, s), R.FALSE)
        with self.assertRaises(R.RuleSchemaError):
            R.validate_node({"atleast": 3, "of": [t, t]})


class TestParityMode(unittest.TestCase):
    def test_flow_unavailable_is_watchlist_never_pass(self):
        L = Ledger(":memory:")
        r = StrategyRunner(PARITY, L, D, 100, known_fields())
        self.assertEqual(r.role, "RESEARCH")
        self.assertTrue(r.shadow)
        B = at(10, 0)
        inject(r, "AAA", B, ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR"))
        s = long_snap(m15_supertrend_7_3=103.0, m5_buy_sell_qty_ratio=None, d_vol_ratio=2.5, minutes_since_open=45.0)
        for k in ("m1_buy_qty", "m1_sell_qty", "m1_buy_orders_qty", "m1_sell_orders_qty"):
            s.put(k, None, "UNAVAILABLE")
        rows = r.evaluate_bucket("AAA", "NSE_EQ|A", B, s, q(105.0, at(10, 0, 3)), True, at(10, 0, 4))
        self.assertEqual(r.finalize_boundary(B, "x"), [])
        call = r.calls[r.call_key("long", "AAA")]
        a = call["current_assessment"]
        self.assertEqual(a["groups"]["FLOW"], "NOT AVAILABLE")
        self.assertEqual(a["groups"]["STRUCTURE"], "PASS")
        self.assertEqual(a["groups"]["IMPULSE"], "PASS")          # 2 of 3 true even though executed qty unknown
        self.assertEqual(a["groups"]["PARTICIPATION"], "PASS")
        self.assertEqual(a["classification"], "WATCHLIST — REQUIRED FLOW UNAVAILABLE")
        self.assertIn("REQUIRED_UNKNOWN:FLOW", rows[0][6])

    def test_parity_counts_families_literally(self):
        fams = {f["name"]: f["credit_group"] for f in PARITY["families"]}
        self.assertNotEqual(fams["BREAKOUT DETECTOR"], fams["VOLUME BLAST DETECTOR"])
        self.assertNotIn("TOP GAINER DETECTOR", PARITY["confluence"]["long_primary"])


class TestSelectionCaps(unittest.TestCase):
    def test_day_and_open_caps(self):
        rs = copy.deepcopy(MAIN)
        rs["selection"]["max_new_entries_per_day"] = 1
        L = Ledger(":memory:")
        r = StrategyRunner(rs, L, D, 100, known_fields())
        _, opened = open_long(r)
        self.assertEqual(len(opened), 1)
        B = at(10, 5)
        inject(r, "BBB", B, FAMS)
        rows = r.evaluate_bucket("BBB", "NSE_EQ|B", B, long_snap(), q(105.0, at(10, 5, 3)), True, at(10, 5, 4))
        self.assertEqual(r.finalize_boundary(B, "x"), [])
        self.assertIn("SELECTION_LIMIT_PER_DAY", r.calls[r.call_key("long", "BBB")]["last_funnel"]["reasons"])

    def test_declared_limits_present(self):
        for f in ("native_v1_main.json", "native_v1_shadow.json", "chartink_parity_v19_3.json"):
            sel = json.loads((ROOT / "rules" / f).read_text())["selection"]
            for k in ("max_new_entries_per_bucket", "max_new_entries_per_day", "max_open_positions"):
                self.assertIn(k, sel)


def jwt(exp):
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return b({"alg": "HS256"}) + "." + b({"exp": exp, "sub": "X"}) + ".sig"


class TestAnalyticsAuth(unittest.TestCase):
    def test_analytics_token_used_without_daily_expiry(self):
        from qtn.upstox import UpstoxClient
        exp = int((datetime.now(timezone.utc) + timedelta(days=300)).timestamp())
        with tempfile.TemporaryDirectory() as d:
            cfg = Config({"HOME": d, "QTN_AUTH_MODE": "analytics", "UPSTOX_ANALYTICS_TOKEN": jwt(exp), "QTN_DATA_DIR": d})
            c = UpstoxClient(cfg)
            self.assertEqual(c.access_token(), jwt(exp))
            st = c.auth_status()
            self.assertEqual(st["mode"], "analytics")
            self.assertFalse(st["daily_login_required"])
            self.assertEqual(c.analytics_expiry().timestamp(), exp)

    def test_missing_or_rejected_token_is_auth_required_and_file_kept(self):
        from qtn.upstox import AuthRequired, UpstoxClient
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "atok"
            f.write_text("opaque-token")
            cfg = Config({"HOME": d, "QTN_AUTH_MODE": "analytics", "UPSTOX_ANALYTICS_TOKEN": "", "QTN_ANALYTICS_TOKEN_FILE": str(f)})
            c = UpstoxClient(cfg)
            self.assertEqual(c.access_token(), "opaque-token")
            c._analytics_rejected = True
            with self.assertRaises(AuthRequired):
                c.access_token()
            self.assertTrue(f.exists())   # never deletes the user's token
            cfg2 = Config({"HOME": d, "QTN_AUTH_MODE": "analytics", "UPSTOX_ANALYTICS_TOKEN": "", "QTN_ANALYTICS_TOKEN_FILE": d + "/none"})
            with self.assertRaises(AuthRequired):
                UpstoxClient(cfg2).access_token()

    def test_no_silent_mode_switch(self):
        from qtn.config import ConfigError
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ConfigError):     # rejected at startup, never silently mapped to another mode
                Config({"HOME": d, "QTN_AUTH_MODE": "magic"})


class TestPortfolio(unittest.TestCase):
    def test_mapping_and_unmapped(self):
        from qtn.portfolio import UNMAPPED, map_holdings
        ins = [{"segment": "NSE_EQ", "isin": "INE1", "trading_symbol": "GSPL", "instrument_key": "NSE_EQ|INE1"},
               {"segment": "NSE_EQ", "isin": "INE2", "trading_symbol": "KPIL", "instrument_key": "NSE_EQ|INE2"},
               {"segment": "NSE_EQ", "isin": "INE3", "trading_symbol": "TCS", "instrument_key": "NSE_EQ|INE3"}]
        rows = [{"symbol": "TCS", "quantity": "5", "average_price": "3000"},
                {"symbol": "GSPLTRA", "quantity": "10", "average_price": "300"},        # no evidence -> unmapped
                {"symbol": "KALPATARI", "quantity": "2", "average_price": "1000"},      # verified alias
                {"symbol": "XYZ", "quantity": "1", "average_price": "10", "isin": "INE2"}]  # ISIN wins
        aliases = {"KALPATARI": {"broker_symbol": "KALPATARI", "nse_symbol": "KPIL", "isin": "INE2",
                                 "source": "broker contract note", "effective_date": "2026-10-16"}}
        out = {r["broker_symbol"] if "broker_symbol" in r else r["symbol"]: r for r in map_holdings(rows, ins, aliases)}
        self.assertEqual(out["TCS"]["instrument_key"], "NSE_EQ|INE3")
        self.assertEqual(out["GSPLTRA"]["action"], UNMAPPED)
        self.assertIn("verified alias", out["KALPATARI"]["mapping"])
        self.assertEqual(out["XYZ"]["instrument_key"], "NSE_EQ|INE2")

    def test_alias_without_evidence_is_ignored(self):
        from qtn.portfolio import load_aliases
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "aliases.json").write_text(json.dumps([{"broker_symbol": "GSPLTRA", "nse_symbol": "GSPL"}]))
            ok, rejected = load_aliases(Path(d))
            self.assertEqual(ok, {})
            self.assertTrue(rejected)


class TestOps(unittest.TestCase):
    def test_preflight_reports_blockers_without_secrets(self):
        from qtn.ops import preflight
        with tempfile.TemporaryDirectory() as d:
            cfg = Config({"HOME": d, "QTN_DATA_DIR": d + "/data", "QTN_AUTH_MODE": "analytics",
                          "UPSTOX_ANALYTICS_TOKEN": "", "QTN_ANALYTICS_TOKEN_FILE": d + "/none", "QTN_PORT": "8797"})
            r = preflight(cfg, ping_running=False)
            self.assertEqual(r["verdict"], "BLOCKED")
            self.assertTrue(any("Analytics Token" in b for b in r["blockers"]))
            text = json.dumps(r)
            self.assertNotIn("UPSTOX_API_SECRET=", text)

    def test_backup_and_integrity(self):
        from qtn.ops import backup_db
        with tempfile.TemporaryDirectory() as d:
            cfg = Config({"HOME": d, "QTN_DATA_DIR": d, "QTN_DB": d + "/x.sqlite3"})
            L = Ledger(cfg.db_path)
            L.save_ruleset("h", {"ruleset_id": "a", "version": "v", "role": "MAIN"})
            r = backup_db(cfg)
            self.assertTrue(r["ok"])
            self.assertTrue(Path(r["backup"]).exists())
            self.assertEqual(r["removed"], [])

    def test_single_instance_lock(self):
        from qtn.ops import InstanceLock
        with tempfile.TemporaryDirectory() as d:
            a = InstanceLock(Path(d)).acquire()
            with self.assertRaises(RuntimeError):
                InstanceLock(Path(d)).acquire()
            a.release()
            InstanceLock(Path(d)).acquire().release()


class TestAutoEod(unittest.TestCase):
    def test_written_once_after_close(self):
        from qtn import fixture
        from qtn.app import Runtime
        with tempfile.TemporaryDirectory() as d:
            cfg = Config({"HOME": d, "QTN_DATA_DIR": d, "QTN_PROVIDER": "fixture"})
            rt = Runtime(cfg, session_date=D)
            rt.build_desk(fixture.fixture_members(), "fixture")
            fixture.run_fixture_day(rt.desk, D, until=at(10, 0), tick_s=20)
            rt.maybe_auto_eod(at(15, 31))
            self.assertFalse(rt.eod_done)                      # not before close + 5 min
            rt.maybe_auto_eod(at(15, 36))
            self.assertTrue(rt.eod_done)
            self.assertTrue((Path(d) / "reports_fixture" / ("eod_%s.html" % D)).exists())
            self.assertFalse((Path(d) / "reports").exists())   # fixture never writes market reports
            j = json.loads((Path(d) / "reports_fixture" / ("eod_%s.json" % D)).read_text())
            self.assertIn("data_coverage", j)
            self.assertTrue(any("FIXTURE" in w for w in j["data_coverage"]["warnings"]))


if __name__ == "__main__":
    unittest.main()
