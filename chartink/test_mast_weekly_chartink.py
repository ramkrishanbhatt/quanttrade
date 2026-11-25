"""MAST_WEEKLY_ONLY_V1 Chartink adapter: discovery-only alerts, shared completed-week source, quantity capture."""
import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import mast_core as mc
import mast_weekly_chartink as mwc

HERE = Path(__file__).resolve().parent


def cfg():
    return json.loads(mwc.CONFIG.read_text())


def ist(s):
    return datetime.fromisoformat(s).replace(tzinfo=mc.IST)


def bars_for(states_seq, start="2025-01-06"):
    """Weekly bars whose MAST state follows a simple trend: long flat warm-up, then the requested regime."""
    d0 = datetime.fromisoformat(start).date()
    closes = [100.0] * 70 + states_seq
    out, prev = [], 100.0
    for i, c in enumerate(closes):
        out.append({"week_start": (d0 + timedelta(weeks=i)).isoformat(), "open": prev, "high": max(prev, c) * 1.005,
                    "low": min(prev, c) * 0.995, "close": c})
        prev = c
    return out


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.ev = t / "ev.sqlite3"
        con = sqlite3.connect(self.ev)
        con.execute("CREATE TABLE captured_alert_rows(session TEXT, family TEXT, triggered TEXT, first_captured TEXT, "
                    "declared_count INT, enumerated_count INT, symbols_json TEXT, PRIMARY KEY(session,family,triggered))")
        con.execute("CREATE TABLE dashboard_row_history(id INTEGER PRIMARY KEY, snapshot_id INT, captured_at_utc TEXT, "
                    "completed_bucket_text TEXT, scanner_family TEXT, table_number INT, symbol TEXT, headers_json TEXT, "
                    "row_json TEXT, columns_json TEXT)")
        self.con = con
        self.shared = t / "shared"
        self.shared.mkdir()
        self.c = cfg()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def alert(self, session, family, trig, syms, declared=None):
        self.con.execute("INSERT INTO captured_alert_rows VALUES(?,?,?,?,?,?,?)",
                         (session, family, trig, trig, declared or len(syms), len(syms), json.dumps(syms)))
        self.con.commit()

    def write_shared(self, bars_by_sym, as_of):
        with gzip.open(self.shared / "weekly_bars_latest.json.gz", "wt") as f:
            json.dump({"as_of": as_of, "bars": bars_by_sym}, f)
        (self.shared / "states_latest.json").write_text(json.dumps(
            {"config_hash": mc.config_hash(self.c), "as_of": as_of, "holidays": [], "states": {}}))


class Discovery(Fixture):
    def test_repeated_alerts_dedup_per_symbol_side_week_and_truncation_flag(self):
        A, B = "SCANNER GROUP A — FRESH WEEKLY BULL CROSS", "SCANNER GROUP B — FRESH WEEKLY BEAR CROSS"
        self.alert("2026-10-28", A, "2026-10-28T03:50:00+00:00", ["TCS", "WIPRO"])
        self.alert("2026-10-28", A, "2026-10-28T04:50:00+00:00", ["TCS"])
        self.alert("2026-10-29", A, "2026-10-29T04:50:00+00:00", ["TCS"])
        self.alert("2026-10-28", B, "2026-10-28T03:50:00+00:00", ["CONCOR"], declared=383)
        d = mwc.discoveries(self.ev)
        self.assertEqual(d[("TCS", "long", "2026-10-26")]["alerts"], 3)
        self.assertEqual(d[("TCS", "long", "2026-10-26")]["first_triggered"], "2026-10-28T03:50:00+00:00")
        self.assertTrue(d[("CONCOR", "short", "2026-10-26")]["list_truncated"])
        self.assertEqual(len(d), 3)

    def test_captured_quantity_reads_daily_buy_avg_qty(self):
        heads = ["Symbol\nSort table", "Ltp\nSort", "Daily buy avg qty\nSort table by Daily buy avg qty"]
        self.con.execute("INSERT INTO dashboard_row_history(captured_at_utc, symbol, headers_json, row_json, columns_json) "
                         "VALUES(?,?,?,?,?)", ("2026-11-02T03:40:00+00:00", "TCS", json.dumps(heads),
                                               json.dumps(["TCS", "3000", "146.28"]), "[]"))
        self.con.commit()
        self.assertEqual(mwc.captured_quantity("TCS", "2026-11-02T03:50:00+00:00", self.ev)[0], 146.28)
        self.assertEqual(mwc.captured_quantity("TCS", "2026-11-02T03:30:00+00:00", self.ev), (None, None))
        self.assertEqual(mwc.captured_quantity("INFY", "2026-11-02T03:50:00+00:00", self.ev), (None, None))


class ReviewRegressions(Fixture):
    """2026-10-29 GPT Astra Sol review: back-filled weeks keep their own listing; a failing stage never ends the loop."""

    def test_held_symbol_backfills_missed_failure_week(self):
        up = bars_for([97, 95, 93, 92, 112])
        self.write_shared({"TCS": up}, "x")
        states, meta = mwc.load_shared(self.c, self.shared)
        sat = mc.iso_monday(mc._to_date(up[-1]["week_start"])) + timedelta(days=5)
        mon = mc.next_session(sat)
        nxt = mc.iso_monday(mon).isoformat()
        b = mc.MastWeeklyBook(Path(self.tmp.name) / "book.sqlite3", self.c, mwc.SOURCE_LABEL)
        disc = {("TCS", "long", nxt): {"symbol": "TCS", "first_captured": mon.isoformat() + "T03:50:00+00:00"}}
        mwc.sync(self.c, b, ist(mon.isoformat() + "T09:21:00"), states, meta, disc)
        b.on_quote("TCS", {"ltp": 113.0, "ltt": mon.isoformat() + "T09:21:01+05:30"}, ist(mon.isoformat() + "T09:21:05"))
        self.assertEqual(b.positions()[0]["state"], "OPEN")
        # runner down for three weeks: a bear week sits between two bull weeks
        later = bars_for([97, 95, 93, 92, 112, 114, 90, 115])
        self.write_shared({"TCS": later}, "y")
        states, meta = mwc.load_shared(self.c, self.shared)
        mwc.sync(self.c, b, ist((mon + timedelta(days=26)).isoformat() + "T10:00:00"), states, meta, disc)
        p = b.positions()[0]
        self.assertEqual(p["state"], "EXIT_PENDING")
        self.assertTrue(p["exit_detected_late"])
        b.db.close()

    def test_run_cycle_survives_stage_failures(self):
        from unittest import mock
        b = mc.MastWeeklyBook(Path(self.tmp.name) / "book.sqlite3", self.c, mwc.SOURCE_LABEL)
        views = []
        with mock.patch.object(mwc, "load_shared", side_effect=ValueError("shared states were computed with config x")), \
                mock.patch.object(mwc, "run_quotes", side_effect=OSError("connection refused")), \
                mock.patch.object(mwc, "write_view", side_effect=lambda cfg, now=None, runner=None: views.append(runner)):
            res = mwc.run_cycle(self.c, b, ist("2026-11-02T09:20:00"), "run")
        self.assertEqual(res["status"], "DEGRADED")
        self.assertEqual(sorted(res["errors"]), ["quotes", "sync"])
        self.assertTrue(views[0].startswith("DEGRADED"))
        b.db.close()


class SyncRules(Fixture):
    def book(self):
        return mc.MastWeeklyBook(Path(self.tmp.name) / "book.sqlite3", self.c, mwc.SOURCE_LABEL)

    def test_enters_only_confirmed_fresh_with_same_week_discovery(self):
        up = bars_for([97, 95, 93, 92, 112])        # bear regime then a completed-week bull cross
        last_week = up[-1]["week_start"]
        self.write_shared({"TCS": up, "WIPRO": up}, "2026-xx")
        states, meta = mwc.load_shared(self.c, self.shared)
        self.assertEqual(mc.fresh_signal(states["TCS"], len(states["TCS"]) - 1), "long")
        sat = mc.iso_monday(mc._to_date(last_week)) + timedelta(days=5)
        mon = mc.next_session(sat)
        nxt = mc.iso_monday(mon).isoformat()
        b = self.book()
        # Saturday: confirmed, but Chartink has not listed it yet -> wait, nothing recorded
        mwc.sync(self.c, b, ist(sat.isoformat() + "T10:00:00"), states, meta, {})
        self.assertEqual(b.signals(), [])
        disc = {("TCS", "long", nxt): {"symbol": "TCS", "family": "A", "first_captured": mon.isoformat() + "T03:50:35+00:00"}}
        res = mwc.sync(self.c, b, ist(mon.isoformat() + "T09:21:00"), states, meta, disc)
        by = {s["symbol"]: s["state"] for s in b.signals()}
        self.assertEqual(by, {"TCS": "PENDING"})       # WIPRO had no discovery and is not even considered
        self.assertEqual(res["unknown_not_in_shared_source"], [])
        # a quote before the Chartink capture time cannot fill; the first one after it does
        b.on_quote("TCS", {"ltp": 112.0, "ltt": mon.isoformat() + "T09:16:00+05:30"}, ist(mon.isoformat() + "T09:16:05"))
        self.assertEqual(b.positions(), [])
        b.on_quote("TCS", {"ltp": 113.0, "ltt": mon.isoformat() + "T09:21:01+05:30"}, ist(mon.isoformat() + "T09:21:05"))
        self.assertEqual(b.positions()[0]["entry_price"], 113.0)
        b.db.close()

    def test_listing_after_eligible_session_is_not_discovered(self):
        up = bars_for([97, 95, 93, 92, 112])
        self.write_shared({"TCS": up}, "x")
        states, meta = mwc.load_shared(self.c, self.shared)
        sat = mc.iso_monday(mc._to_date(up[-1]["week_start"])) + timedelta(days=5)
        wed = mc.next_session(sat) + timedelta(days=2)
        nxt = mc.iso_monday(wed).isoformat()
        b = self.book()
        mwc.sync(self.c, b, ist(wed.isoformat() + "T09:30:00"), states, meta,
                 {("TCS", "long", nxt): {"symbol": "TCS", "first_captured": wed.isoformat() + "T03:50:00+00:00"}})
        self.assertEqual(b.signals()[0]["state"], "MISSED")
        mwc.sync(self.c, b, ist(wed.isoformat() + "T09:30:00"), states, {"as_of": "y"}, {})
        self.assertEqual(len(b.signals()), 1)
        b.db.close()

    def test_discovery_without_completed_confirmation_does_not_enter(self):
        flat = bars_for([97, 95, 93, 92, 91])          # still bear: Chartink forming-week alert was provisional
        self.write_shared({"TCS": flat}, "x")
        states, meta = mwc.load_shared(self.c, self.shared)
        wk = flat[-1]["week_start"]
        b = self.book()
        mwc.sync(self.c, b, ist("2026-11-01T10:00:00"), states, meta, {("TCS", "long", wk): {"symbol": "TCS"}})
        self.assertEqual(b.signals(), [])
        b.db.close()

    def test_absent_from_alert_is_never_an_exit_and_unknown_symbol_requested(self):
        up = bars_for([97, 95, 93, 92, 112])
        self.write_shared({"TCS": up}, "x")
        states, meta = mwc.load_shared(self.c, self.shared)
        wk = up[-1]["week_start"]
        b = self.book()
        sat = mc.iso_monday(mc._to_date(wk)) + timedelta(days=5)
        mon = mc.next_session(sat)
        mwc.sync(self.c, b, ist(sat.isoformat() + "T10:00:00"), states, meta,
                 {("TCS", "long", mc.iso_monday(mon).isoformat()): {"symbol": "TCS", "first_captured": sat.isoformat() + "T05:00:00+00:00"}})
        b.on_quote("TCS", {"ltp": 113.0, "ltt": mon.isoformat() + "T09:15:03+05:30"}, ist(mon.isoformat() + "T09:15:10"))
        self.assertEqual(b.positions()[0]["state"], "OPEN")
        up2 = up + [dict(up[-1], week_start=(mc._to_date(wk) + timedelta(weeks=1)).isoformat(), open=113, close=114,
                         high=115, low=112)]
        self.write_shared({"TCS": up2}, "y")
        states, meta = mwc.load_shared(self.c, self.shared)
        orig = mwc.request_symbols
        mwc.request_symbols = lambda syms, shared_dir=self.shared: orig(syms, shared_dir)
        try:
            mwc.sync(self.c, b, ist((sat + timedelta(weeks=1)).isoformat() + "T10:00:00"), states, meta,
                     {("NEWCO", "long", (mc._to_date(up2[-1]["week_start"]) + timedelta(days=7)).isoformat()):
                      {"symbol": "NEWCO", "first_captured": "2026-01-01T00:00:00+00:00"}})   # TCS absent from alerts
        finally:
            mwc.request_symbols = orig
        self.assertEqual(b.positions()[0]["state"], "OPEN")
        self.assertEqual(json.loads((self.shared / "extra_symbols_requested.json").read_text())["symbols"], ["NEWCO"])
        b.db.close()

    def test_shared_source_must_match_config_hash(self):
        self.write_shared({"TCS": bars_for([100])}, "x")
        other = dict(self.c, id="OTHER")
        with self.assertRaises(ValueError):
            mwc.load_shared(other, self.shared)


class Identity(unittest.TestCase):
    def test_core_identical_to_native_copy(self):
        native = mwc.NATIVE / "qtn" / "mast_core.py"
        if not native.exists():
            self.skipTest("quanttrade_next not beside chrome_capture_test")
        h = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        self.assertEqual(h(HERE / "mast_core.py"), h(native))

    def test_source_label_declares_shared_upstox(self):
        self.assertIn("SHARED_UPSTOX_WEEKLY_SOURCE", mwc.SOURCE_LABEL)
        self.assertEqual(mwc.family_side("SCANNER GROUP A — FRESH WEEKLY BULL CROSS"), "long")
        self.assertEqual(mwc.family_side("SCANNER GROUP B — FRESH WEEKLY BEAR CROSS"), "short")
        self.assertIsNone(mwc.family_side("TOP GAINER DETECTOR"))


if __name__ == "__main__":
    unittest.main()
