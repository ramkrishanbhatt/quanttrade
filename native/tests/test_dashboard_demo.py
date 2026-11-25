"""The review harness must stay isolated: simulated data only, no app/ledger/broker/auth imports, loopback, no writes."""
import ast
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tools" / "dashboard_demo.py"


class HarnessIsolation(unittest.TestCase):
    def test_imports_only_pure_modules(self):
        mods = set()
        for node in ast.walk(ast.parse(SRC.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module + ":" + ",".join(a.name for a in node.names))
            elif isinstance(node, ast.Import):
                mods.update(a.name for a in node.names)
        qtn = {m for m in mods if m.startswith("qtn")}
        self.assertEqual(qtn, {"qtn:gems", "qtn:gems_demo", "qtn.timeutil:IST"}, qtn)
        for bad in ("app", "ledger", "upstox", "server", "engine"):
            self.assertFalse(any(bad in m for m in qtn), bad)
        self.assertNotIn("sqlite3", mods)

    def test_loopback_and_server_never_imports_demo(self):
        self.assertIn('HOST = "127.0.0.1"', SRC.read_text())
        self.assertNotIn("gems_demo", (ROOT / "qtn" / "server.py").read_text())
        self.assertNotIn("dashboard_demo", (ROOT / "qtn" / "server.py").read_text())


class HarnessRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("dashboard_demo", SRC)
        cls.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.m)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), cls.m.Handler)
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, p, data=None):
        r = urllib.request.urlopen(urllib.request.Request(self.base + p, data=data), timeout=5)
        return r.read().decode()

    def test_html_is_real_dashboard_with_banner(self):
        html = self.get("/")
        self.assertIn("DEMO — SIMULATED DATA", html)
        self.assertIn('id="radar"', html)
        self.assertIn("gems_radar.js", html)

    def test_gems_and_candles_are_labelled_demo(self):
        self.assertTrue(json.loads(self.get("/api/gems"))["demo"])
        c = json.loads(self.get("/api/candles?symbol=ALPHAIND&tf=15m"))
        self.assertIn("DEMO", c["source"])
        self.assertTrue(c["bars"] and {"t", "o", "h", "l", "c", "v"} <= set(c["bars"][0]))

    def test_core_fields_survive_api_json(self):
        v = json.loads(self.get("/api/gems"))
        pos = {r["lifecycle_id"]: r for k in ("active", "protection", "history") for r in v[k]}
        self.assertEqual(pos["core-RHOMED-1"]["entry_session"], "2026-11-12")
        self.assertIn("2026-11-12", pos["core-RHOMED-1"]["entry_time"])
        self.assertTrue(pos["core-IOTASTL-1"]["exit_pending_reason"])
        self.assertEqual(pos["core-PSIMETAL-1"]["side"], "short")
        for k in ("initial_stop", "target1", "mfe_pct", "first_qualified_at", "groups", "day_change_pct", "quote_time"):
            self.assertIn(k, pos["core-THETABNK-1"], k)

    def test_order_and_auth_routes_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/positions", data=b"{}")
        self.assertEqual(e.exception.code, 403)
        for p in ("/auth/login", "/api/health"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.get(p)
            self.assertEqual(e.exception.code, 404)

    def test_no_path_escape_or_data_files(self):
        for p in ("/../qtn/server.py", "/../rules/native_v1_main.json", "/../tests/test_gems_view.py"):
            with self.assertRaises(urllib.error.HTTPError, msg=p):
                self.get(p)

    def test_chartink_mode_serves_staged_files_first_and_never_data(self):
        old = list(self.m.WEB_DIRS)
        try:
            self.m.WEB_DIRS[:] = [(ROOT / "staging" / "chartink_8787").resolve(), self.m.CHARTINK]
            self.assertIn("GEMS_BASE", self.get("/dashboard_v4.js"))
            for p in ("/captures.sqlite3", "/rules.json", "/symbol_map.json", "/live_dashboard.py"):
                with self.assertRaises(urllib.error.HTTPError, msg=p):
                    self.get(p)
        finally:
            self.m.WEB_DIRS[:] = old


if __name__ == "__main__":
    unittest.main()
