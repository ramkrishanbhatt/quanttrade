"""Pilot console: settings re-validated on save and load, locked fields, LIVE refused, connecting never enables live
trading, POSTs only from the console's own origin. Offline simulator only."""
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qtn.live.console import Console, make_server  # noqa: E402
from qtn.live.settings import SettingsStore, to_policy, validate  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

GOOD = {"mode": "PAPER_SIM", "stage": 3, "total_budget_inr": 25000, "max_deployed_inr": 20000,
        "max_order_notional_inr": 5000, "max_symbol_notional_inr": 5000, "max_open_positions": 4,
        "max_entries_per_day": 2, "daily_loss_stop_inr": 500, "cumulative_loss_stop_inr": 2500,
        "max_spread_pct": 0.15, "max_slippage_pct": 0.3, "max_quote_age_s": 3,
        "loss_stop_action": "CANCEL_PENDING_ENTRIES", "order_type": "LIMIT", "validity": "DAY", "allowed_symbols": []}


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 5, 10, 0, tzinfo=IST)

    def __call__(self):
        return self.t


class TestSettings(unittest.TestCase):
    def test_no_defaults_every_limit_required(self):
        s, e = validate({})
        self.assertIsNone(s)
        self.assertTrue(any("total_budget_inr is required" in x for x in e))
        self.assertTrue(any("loss_stop_action is required" in x for x in e))

    def test_locked_fields_and_unverified_options_refused(self):
        for k, v in (("product", "INTRADAY"), ("margin", True), ("short_selling", True), ("exchange", "BSE"),
                     ("segment", "FO")):
            self.assertTrue(any("locked" in x for x in validate(dict(GOOD, **{k: v}))[1]), k)
        self.assertTrue(any("not verified" in x for x in validate(dict(GOOD, order_type="SL"))[1]))
        self.assertTrue(any("not verified" in x for x in validate(dict(GOOD, validity="IOC"))[1]))
        self.assertTrue(any("unknown setting" in x for x in validate(dict(GOOD, leverage=5))[1]))
        self.assertTrue(any("whole number" in x for x in validate(dict(GOOD, max_open_positions=2.5))[1]))

    def test_live_mode_refused_while_blockers_remain(self):
        e = validate(dict(GOOD, mode="LIVE"), live_blockers=["static IP not registered"])[1]
        self.assertTrue(any("LIVE cannot be selected" in x for x in e))

    def test_policy_rules_apply_through_settings(self):
        self.assertTrue(validate(dict(GOOD, max_order_notional_inr=30000))[1])          # order > budget chain
        self.assertTrue(validate(dict(GOOD, stage=2))[1])                                # stage 2 needs one symbol
        s, e = validate(GOOD)
        self.assertEqual(e, [])
        self.assertEqual(to_policy(s).product, "DELIVERY")

    def test_tampered_file_is_rejected_on_load(self):
        d = Path(tempfile.mkdtemp())
        st = SettingsStore(d / "live" / "pilot_settings.json")
        s, e = st.save(GOOD)
        self.assertEqual(e, [])
        raw = json.loads(st.path.read_text())
        raw["margin"] = True
        st.path.write_text(json.dumps(raw))
        s, e = st.load()
        self.assertIsNone(s)
        self.assertTrue(any("locked" in x for x in e))
        self.assertEqual(len(st.history.read_text().splitlines()), 1)                   # audit of saves


class TestConsole(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.clock = Clock()
        self.c = Console(self.d, clock=self.clock)

    def test_connect_never_enables_live(self):
        self.c.save(GOOD)
        st = self.c.connect()
        self.assertEqual(st["state"], "CONNECTED")
        s = self.c.state()
        self.assertEqual((s["mode"], s["live_trading"], s["connection"]["live_trading"]), ("PAPER_SIM", False, False))
        self.assertFalse((self.d / "live" / "AUTHORIZATION.json").exists())
        self.assertIn("no live authorization file (only you write it)", s["live_blockers"])
        self.assertFalse(self.c.save(dict(GOOD, mode="LIVE"))["ok"])

    def test_session_expiry_and_reconcile(self):
        self.assertFalse(self.c.reconcile()["ok"])                                       # not connected
        self.c.connect()
        self.assertEqual(self.c.reconcile()["errors"], ["save valid pilot settings first"])
        self.c.save(GOOD)
        r = self.c.reconcile()
        self.assertTrue(r["ok"] and r["clean"])
        self.clock.t += timedelta(minutes=16)
        self.assertEqual(self.c.state()["connection"]["state"], "EXPIRED")
        self.assertFalse(self.c.reconcile()["ok"])
        self.assertEqual(self.c.disconnect()["state"], "DISCONNECTED")

    def test_failed_connect_is_visible(self):
        def boom():
            raise RuntimeError("network down")
        c = Console(self.d, clock=self.clock, broker_factory=boom)
        st = c.connect()
        self.assertEqual((st["state"], st["error"]), ("DISCONNECTED", "network down"))

    def test_authorization_must_match_saved_settings(self):
        self.c.save(GOOD)
        h = self.c.state()["policy_hash"]
        a = {"policy_hash": h, "stage": 3, "approved_by": "t", "approved_ist": "2026-11-05T09:00:00+05:30",
             "expires_ist": "2026-11-05T15:30:00+05:30"}
        (self.d / "live" / "AUTHORIZATION.json").write_text(json.dumps(a))
        self.assertTrue(self.c.state()["authorization"]["valid"])
        self.c.save(dict(GOOD, max_entries_per_day=3))                                   # any change voids it
        self.assertFalse(self.c.state()["authorization"]["valid"])


class TestHttp(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.httpd = make_server(Console(self.d, clock=Clock()), 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def post(self, path, body, origin=None):
        req = Request(self.base + path, json.dumps(body).encode(), method="POST",
                      headers={"Content-Type": "application/json", "Origin": origin or self.base})
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def test_page_state_and_origin_guard(self):
        with urlopen(self.base + "/", timeout=5) as r:
            self.assertIn(b"Live Pilot Console", r.read())
        with urlopen(self.base + "/api/pilot/state", timeout=5) as r:
            self.assertEqual(json.loads(r.read())["live_trading"], False)
        self.assertEqual(self.post("/api/pilot/settings", GOOD, origin="http://evil.example")[0], 403)
        self.assertEqual(self.post("/api/pilot/connect", {}, origin="http://127.0.0.1:8788")[0], 403)
        code, r = self.post("/api/pilot/settings", GOOD)
        self.assertEqual((code, r["ok"]), (200, True))
        self.assertEqual(self.post("/api/pilot/connect", {})[1]["state"], "CONNECTED")
        self.assertTrue(self.post("/api/pilot/reconcile", {})[1]["clean"])
        self.assertFalse(self.post("/api/pilot/settings", dict(GOOD, product="INTRADAY"))[1]["ok"])


if __name__ == "__main__":
    unittest.main()
