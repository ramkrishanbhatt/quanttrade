import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import fixture  # noqa: E402
from qtn.app import Runtime  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.server import make_handler  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

TMP = tempfile.mkdtemp()


class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = Config({"HOME": TMP, "QTN_DATA_DIR": TMP + "/data", "QTN_PROVIDER": "fixture", "UPSTOX_API_KEY": "", "UPSTOX_API_SECRET": "",
                      "QTN_RULES_CHALLENGERS": ""})   # independent of the owner's activation folder
        cls.rt = Runtime(cfg)
        cls.rt.build_desk(fixture.fixture_members(), "fixture")
        d = cls.rt.session
        fixture.run_fixture_day(cls.rt.desk, d, until=datetime(d.year, d.month, d.day, 10, 30, tzinfo=IST), tick_s=15)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.rt))
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def get(self, p):
        with urlopen(self.base + p, timeout=10) as r:
            return json.loads(r.read())

    def post(self, p, body=None):
        req = Request(self.base + p, data=json.dumps(body or {}).encode(), method="POST",
                      headers={"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def test_contract(self):
        rep = self.get("/api/report")
        for k in ("session_date", "rules_version", "captured_at_utc", "long_lifecycle", "short_lifecycle", "indices",
                  "external_context", "shadow_calls"):
            self.assertIn(k, rep)
        self.assertEqual(rep["feed_state"], "FIXTURE")
        self.assertFalse(rep["session_valid"])  # fixture is never LIVE
        self.assertFalse(rep["live_broker_execution"])
        st = self.get("/api/status")
        self.assertEqual(st["feed_state"], "FIXTURE")
        code, sync = self.post("/api/positions/sync")
        self.assertEqual(code, 200)
        # rules/challengers/ (auto-loaded) is empty: candidates are staged in rules/staging/ until the owner activates them
        self.assertEqual(sorted(x["role"] for x in sync["summaries"]), ["MAIN", "RESEARCH", "SHADOW"])
        self.assertEqual([x["strategy"] for x in sync["summaries"] if x["role"] == "SHADOW"], ["native_v1_shadow"])
        self.assertTrue(any(s["shadow"] for s in sync["summaries"]))
        sym = fixture.FIXTURE_SYMBOLS[0]
        cols = self.get("/api/columns?symbol=" + sym)["columns"]
        self.assertEqual(cols["Daily buy avg qty"], "UNAVAILABLE (not provided by Upstox)")
        self.assertIsInstance(cols["Ltp"], float)
        reg = self.get("/api/registry")
        self.assertTrue(any(f["status"] == "UNAVAILABLE" for f in reg["fields"]))

    def test_manual_orders_refused(self):
        code, body = self.post("/api/positions", {"symbol": "X", "side": "long"})
        self.assertEqual(code, 403)
        self.assertIn("No broker order", body["error"])

    def test_eod_and_static(self):
        e = self.get("/api/eod")
        with urlopen(self.base + e["url"], timeout=10) as r:
            self.assertIn(b"PAPER simulation only", r.read())
        with urlopen(self.base + "/", timeout=10) as r:
            self.assertIn(b"QuantTrade Next", r.read())
        with self.assertRaises(HTTPError):
            urlopen(self.base + "/../qtn/config.py", timeout=10)

    def test_auth_login_requires_key(self):
        with self.assertRaises(HTTPError) as cm:
            urlopen(self.base + "/auth/login", timeout=10)
        self.assertEqual(cm.exception.code, 401)


if __name__ == "__main__":
    unittest.main()


class RunManifest(unittest.TestCase):
    def test_every_loaded_ruleset_is_recorded_at_start(self):
        cfg = Config({"HOME": TMP, "QTN_DATA_DIR": TMP + "/data_manifest", "QTN_PROVIDER": "fixture",
                      "UPSTOX_API_KEY": "", "UPSTOX_API_SECRET": "", "QTN_RULES_CHALLENGERS": str(ROOT / "rules" / "staging")})
        rt = Runtime(cfg)
        rt.build_desk(fixture.fixture_members(), "fixture")
        note = rt.ledger.db.execute("SELECT note FROM runs ORDER BY started_utc DESC LIMIT 1").fetchone()[0]
        man = json.loads(note.split("runtime manifest ", 1)[1])
        self.assertEqual({r["hash"] for r in man["runners"]}, {r.hash for r in rt.desk.runners})
        fixed = [r for r in man["runners"] if r["hash"] == "238b1cb1d6a7e449"]
        self.assertEqual(fixed[0]["lifecycle_fixes"], {"trail_compare": "STORED_PRECISION", "retest_revised_bars": True})
        offline = {"d756430bbf931f54", "5921943696bfea93", "42ee8d166c85bdd5"}   # rules/staging/offline_only/*
        self.assertFalse(offline & {r["hash"] for r in man["runners"]})           # subfolders are never loaded
