"""Automatic EOD checker: fixtures only (temporary SQLite files), no operational data."""
import json, os, sqlite3, tempfile, unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from qtn import eod_check as C
from qtn.timeutil import IST

DAY = "2026-11-16"
LATER = datetime(2026, 11, 16, 18, 0, tzinfo=IST)


def native_db(path, positions, run_day=DAY):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE positions(id TEXT PRIMARY KEY, strategy TEXT, session_date TEXT, symbol TEXT, side TEXT,"
               " rules_version TEXT, state TEXT, payload_json TEXT, updated_utc TEXT)")
    db.execute("CREATE TABLE runs(run_id TEXT PRIMARY KEY, started_utc TEXT)")
    if run_day:
        db.execute("INSERT INTO runs VALUES('r', ?)", (run_day + "T02:30:10+00:00",))
    for i, p in enumerate(positions):
        db.execute("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?,?)",
                   (str(i), p.get("strategy", "native_v1"), p.get("session_date", DAY), p["symbol"], p.get("side", "long"),
                    "v", p.get("paper_state", "EXITED"), json.dumps(p), ""))
    db.commit(); db.close()


def mast_db(path, positions, marks):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE positions(id TEXT PRIMARY KEY, symbol TEXT, side TEXT, state TEXT, payload_json TEXT, updated_at TEXT)")
    db.execute("CREATE TABLE marks(position_id TEXT, session_date TEXT, ltp REAL, ltt TEXT, post_exit INT,"
               " PRIMARY KEY(position_id, session_date, post_exit))")
    for p in positions:
        db.execute("INSERT INTO positions VALUES(?,?,?,?,?,?)", (p["id"], p["symbol"], p["side"], p["state"], json.dumps(p), ""))
    for m in marks:
        db.execute("INSERT INTO marks VALUES(?,?,?,?,?)", m)
    db.commit(); db.close()


def closed(symbol, pnl, cost=10.0, exit_time="2026-11-16T10:00:00+05:30", **kw):
    p = dict(symbol=symbol, side="long", paper_state="EXITED", entry_price=100.0, quantity=10, booked_pnl=pnl,
             entry_time="2026-11-16T09:20:00+05:30", modeled_costs={"total": cost}, exit_time=exit_time,
             exit_reason="TRAIL STOP", exit_audit={"exit_time": exit_time, "signal_or_cutoff_time": None})
    p.update(kw); return p


def deadline(symbol, cutoff, exit_time, trade_time=None):
    return closed(symbol, 5.0, exit_time=exit_time, exit_reason="SHORT EXIT 14:57", session_eligibility="NO_AUCTION",
                  exit_audit={"exit_time": exit_time, "signal_or_cutoff_time": cutoff, "exit_trade_time": trade_time})


def mast_pos(sym, state="OPEN", side="long", price=100.0, qty=10):
    return dict(id="M|" + sym, symbol=sym, side=side, state=state, entry_price=price, quantity=qty, holding="MULTI_DAY_WEEKLY")


def eod_report(path, day=DAY, **fh):
    feed = dict(decode_errors=0, longest_gap_s=10, max_dispatch_ms=1000, reconnects=1); feed.update(fh)
    path.write_text(json.dumps({"session": day, "generated_ist": day + "T16:10:45+05:30",
                                "report_state": {"last_completed_boundary": day + "T15:30:00+05:30"},
                                "status": {"session_date": day, "feed_health": feed},
                                "data_coverage": {"members": 748, "unknown_instrument_minutes": 0}}))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.d = Path(self.tmp.name)
        self.native = self.d / "native.sqlite3"; self.mast = self.d / "mast.sqlite3"; self.eod = self.d / "eod.json"
    def tearDown(self): self.tmp.cleanup()
    def run_check(self, **kw):
        kw.setdefault("now", LATER)
        return C.build(DAY, native_db=self.native, mast_dbs=[self.mast] if self.mast.exists() else [],
                       eod_report=self.eod if self.eod.exists() else None, **kw)
    def check(self, r, cid):
        return next(c for c in r["checks"] if c["id"] == cid)


class Performance(Base):
    def test_gross_costs_net_winners_and_drawdown_per_strategy(self):
        native_db(self.native, [closed("A", 100, exit_time="2026-11-16T10:00:00+05:30"),
                                closed("B", -300, exit_time="2026-11-16T11:00:00+05:30"),
                                closed("C", 50, exit_time="2026-11-16T12:00:00+05:30")])
        s = self.run_check()["performance"]["intraday"]["native_v1"]
        self.assertEqual((s["n"], s["gross"], s["costs"], s["net"], s["net_winners"]), (3, -150.0, 30.0, -180.0, 2))
        self.assertEqual(s["max_drawdown_exit_sequence"], 310.0)   # 90 -> -220 (realised exit sequence)
        self.assertEqual(s["net_pct_of_entry_notional"], round(100 * -180 / 3000, 4))
        self.assertTrue(s["complete"])

    def test_tied_exit_times_order_deterministically(self):
        t = "2026-11-16T10:00:00+05:30"
        a = [closed("B", -300, exit_time=t), closed("A", 100, exit_time=t)]
        native_db(self.native, a)
        d1 = self.run_check()["performance"]["intraday"]["native_v1"]["max_drawdown_exit_sequence"]
        native_db(self.d / "n2.sqlite3", list(reversed(a)))
        d2 = C.build(DAY, native_db=self.d / "n2.sqlite3", mast_dbs=[], eod_report=None, now=LATER)
        self.assertEqual(d1, d2["performance"]["intraday"]["native_v1"]["max_drawdown_exit_sequence"])

    def test_missing_costs_is_unknown_not_zero(self):
        native_db(self.native, [closed("A", 100, modeled_costs=None)])
        r = self.run_check()
        self.assertIsNone(r["performance"]["intraday"]["native_v1"]["net"])
        self.assertEqual(self.check(r, "INTRADAY_COSTS")["status"], "UNKNOWN")

    def test_invalid_records_never_become_zero_losses(self):
        for bad in (dict(booked_pnl=None), dict(booked_pnl=float("nan")), dict(entry_price=-1.0),
                    dict(exit_time="2026-11-16T10:00:00"), dict(exit_time="2026-11-16T09:00:00+05:30"),
                    dict(modeled_costs={"total": -5.0})):
            with self.subTest(bad=bad):
                p = self.d / ("n%d.sqlite3" % len(os.listdir(self.d)))
                native_db(p, [closed("A", 100, **bad)])
                r = C.build(DAY, native_db=p, mast_dbs=[], eod_report=None, now=LATER)
                self.assertEqual(self.check(r, "INTRADAY_RECORD_VALIDITY")["status"], "FAIL")
                self.assertIsNone(r["performance"]["intraday"]["native_v1"]["net"])


class IntradayChecks(Base):
    def test_open_or_pending_intraday_position_at_eod_fails(self):
        native_db(self.native, [closed("A", 1), dict(symbol="B", side="long", paper_state="EXIT PENDING QUOTE",
                                                     entry_price=100.0, quantity=5)])
        r = self.run_check()
        self.assertEqual(self.check(r, "INTRADAY_ALL_CLOSED")["status"], "FAIL")
        self.assertEqual(r["performance"]["intraday"]["native_v1"]["unresolved_notional"], 500.0)
        self.assertEqual(r["data_status"], "FAIL")

    def test_deadline_lag_watch_fail_and_both_times_reported(self):
        native_db(self.native, [deadline("A", "2026-11-16T14:57:00+05:30", "2026-11-16T14:57:05+05:30", "2026-11-16T14:57:04+05:30"),
                                deadline("B", "2026-11-16T14:57:00+05:30", "2026-11-16T14:57:40+05:30", "2026-11-16T14:57:30+05:30")])
        c = self.check(self.run_check(), "INTRADAY_DEADLINE_LAG")
        self.assertEqual(c["status"], "WATCH")
        self.assertEqual((c["value"]["max_completion_lag_s"], c["value"]["max_price_lag_s"]), (40.0, 30.0))
        self.assertEqual(len(c["value"]["positive_lateness"]), 2)    # small positive lateness still listed
        native_db(self.d / "n2.sqlite3", [deadline("C", "2026-11-16T14:57:00+05:30", "2026-11-16T14:58:02.264+05:30")])
        r = C.build(DAY, native_db=self.d / "n2.sqlite3", mast_dbs=[], eod_report=None, now=LATER)
        self.assertEqual(self.check(r, "INTRADAY_DEADLINE_LAG")["status"], "FAIL")

    def test_impossible_deadline_chronology_fails(self):
        native_db(self.native, [deadline("A", "2026-11-16T14:57:00+05:30", "2026-11-16T14:56:50+05:30")])
        c = self.check(self.run_check(), "INTRADAY_DEADLINE_LAG")
        self.assertEqual((c["status"], len(c["value"]["invalid"])), ("FAIL", 1))

    def test_decision_exits_grouped_by_stock_event_cause_unknown(self):
        a = {"exit_time": "2026-11-16T15:27:01+05:30", "signal_or_cutoff_time": "2026-11-16T15:15:15+05:30",
             "exit_trade_time": "2026-11-16T15:27:00+05:30"}
        native_db(self.native, [closed("SYRMA", 1, strategy=s, exit_reason="BOOK REVERSAL · bid 67% > 60%",
                                       exit_time=a["exit_time"], exit_audit=a, session_eligibility="NO_AUCTION")
                                for s in ("tr60_a", "tr60_b", "tr60_c")])
        r = self.run_check()
        self.assertEqual(self.check(r, "INTRADAY_DEADLINE_LAG")["value"]["deadline_exits"], 0)
        c = self.check(r, "INTRADAY_DECISION_TO_PRICE")
        self.assertEqual((c["status"], c["value"]["underlying_events"], len(c["value"]["slow_events"])), ("WATCH", 1, 1))
        self.assertEqual(c["value"]["slow_events"][0]["decision_to_price_s"], 705.0)
        self.assertNotIn("thin trading,", c["detail"].split("cause UNKNOWN")[0])

    def test_unknown_eligibility_late_price_is_visible(self):
        x = "2026-11-16T15:20:30+05:30"
        native_db(self.native, [closed("A", 1, exit_time=x, exit_audit={"exit_time": x, "exit_trade_time": "2026-11-16T15:20:20+05:30"})])
        c = self.check(self.run_check(), "INTRADAY_EXIT_IN_SESSION")
        self.assertEqual((c["status"], len(c["value"]["eligibility_unknown_price_in_auction_window"])), ("WATCH", 1))

    def test_bar_based_exit_uses_bar_time_and_missing_price_time_is_unknown(self):
        x = "2026-11-16T10:00:00+05:30"
        native_db(self.native, [closed("A", 1, exit_basis="SIMULATED 1m BAR TOUCH — NOT A FILL"), closed("B", 1)])
        c = self.check(self.run_check(), "INTRADAY_EXIT_IN_SESSION")
        self.assertEqual((c["status"], c["value"]["price_time_unknown"]), ("UNKNOWN", ["B native_v1"]))

    def test_zero_trades_valid_only_when_session_observed(self):
        native_db(self.native, [])
        r = self.run_check()
        self.assertEqual(self.check(r, "INTRADAY_LEDGER")["status"], "OK")
        self.assertEqual(r["performance"]["intraday"], {})
        native_db(self.d / "n2.sqlite3", [], run_day="2026-11-13")
        r2 = C.build(DAY, native_db=self.d / "n2.sqlite3", mast_dbs=[], eod_report=None, now=LATER)
        self.assertEqual(self.check(r2, "INTRADAY_LEDGER")["status"], "UNKNOWN")

    def test_other_sessions_ignored(self):
        native_db(self.native, [closed("A", 1, session_date="2026-11-13", paper_state="OPEN")])
        self.assertEqual(self.check(self.run_check(), "INTRADAY_ALL_CLOSED")["status"], "OK")

    def test_pre_eod_invocation_is_unknown(self):
        native_db(self.native, [])
        r = self.run_check(now=datetime(2026, 11, 16, 14, 0, tzinfo=IST))
        self.assertEqual(self.check(r, "RUN_TIMING")["status"], "UNKNOWN")


class MultiDayChecks(Base):
    def test_unpriced_holdings_by_id_with_partial_unrealised(self):
        native_db(self.native, [])
        mast_db(self.mast, [mast_pos("A"), mast_pos("B"), mast_pos("X", state="EXITED")],
                [("M|A", DAY, 110.0, "2026-11-16T15:29:00+05:30", 0), ("M|B", "2026-11-13", 90.0, "2026-11-13T15:28:00+05:30", 0)])
        r = self.run_check()
        c = self.check(r, "MULTIDAY_PRICED_TODAY:mast")
        self.assertEqual(c["status"], "FAIL")
        self.assertEqual([u["id"] for u in c["value"]["unpriced"]], ["M|B"])
        self.assertEqual(c["value"]["unpriced"][0]["last_mark_session"], "2026-11-13")
        p = r["performance"]["multi_day"]["mast"]
        self.assertEqual((p["exposed"], p["open_notional"], p["unpriced_notional"]), (2, 2000.0, 1000.0))
        self.assertEqual(p["unrealised_priced_today"], 100.0)
        self.assertFalse(p["complete"]); self.assertIn("PARTIAL", p["unrealised_note"])

    def test_one_large_unpriced_holding_fails_by_notional(self):
        native_db(self.native, [])
        ps = [mast_pos("S%02d" % i) for i in range(20)] + [mast_pos("BIG", price=10000.0)]
        mast_db(self.mast, ps, [("M|S%02d" % i, DAY, 101.0, "2026-11-16T15:29:00+05:30", 0) for i in range(20)])
        self.assertEqual(self.check(self.run_check(), "MULTIDAY_PRICED_TODAY:mast")["status"], "FAIL")   # 1/21 count, 83% notional

    def test_morning_mark_is_not_closing_valuation(self):
        native_db(self.native, [])
        mast_db(self.mast, [mast_pos("A")], [("M|A", DAY, 101.0, "2026-11-16T11:00:00+05:30", 0)])
        self.assertEqual(self.check(self.run_check(), "MULTIDAY_CLOSING_MARK:mast")["status"], "WATCH")

    def test_historical_reconstruction_is_refused(self):
        native_db(self.native, [])
        mast_db(self.mast, [mast_pos("A")], [("M|A", "2026-11-17", 101.0, "2026-11-17T15:29:00+05:30", 0)])
        r = self.run_check()
        self.assertEqual(self.check(r, "MULTIDAY_LEDGER:mast")["status"], "UNKNOWN")
        self.assertNotIn("mast", r["performance"]["multi_day"])


class FeedAndUnknown(Base):
    def test_missing_inputs_are_unknown_and_visible(self):
        r = C.build(DAY, native_db=self.d / "absent.sqlite3", mast_dbs=[], eod_report=None, now=LATER)
        self.assertEqual(self.check(r, "INTRADAY_LEDGER")["status"], "UNKNOWN")
        self.assertEqual(self.check(r, "FEED_HEALTH")["status"], "UNKNOWN")
        self.assertEqual(r["data_status"], "WATCH")
        self.assertIn("UNKNOWN", C.summary_md(r))

    def test_feed_thresholds_from_report(self):
        native_db(self.native, [])
        eod_report(self.eod, longest_gap_s=92.8, max_dispatch_ms=68170.49, reconnects=97)
        r = self.run_check()
        self.assertEqual(self.check(r, "FEED_HEALTH")["status"], "FAIL")

    def test_known_failure_stays_visible_when_another_metric_missing(self):
        native_db(self.native, [])
        eod_report(self.eod, max_dispatch_ms=68170.49, reconnects=None)
        c = self.check(self.run_check(), "FEED_HEALTH")
        self.assertEqual((c["status"], c["value"]["missing"]), ("FAIL", ["reconnects"]))

    def test_report_before_close_is_unknown(self):
        native_db(self.native, [])
        eod_report(self.eod)
        d = json.loads(self.eod.read_text()); d["generated_ist"] = DAY + "T14:00:00+05:30"; self.eod.write_text(json.dumps(d))
        self.assertEqual(self.check(self.run_check(), "FEED_HEALTH")["status"], "UNKNOWN")

    def test_ok_never_claims_profitability(self):
        native_db(self.native, [closed("A", -1000)])
        md = C.summary_md(self.run_check())
        self.assertIn("not profitability", md); self.assertIn("not readiness for real money", md); self.assertIn("Not covered", md)


class Reproducibility(Base):
    def test_full_thresholds_archived(self):
        native_db(self.native, [])
        r = self.run_check()
        self.assertEqual(r["thresholds"]["values"], C.THRESHOLDS)
        self.assertEqual(r["thresholds"]["sha256_12"], C.thresholds_hash(C.THRESHOLDS))

    def test_rerun_same_content_hash_and_inputs_untouched(self):
        native_db(self.native, [closed("A", 5)])
        before = (self.native.read_bytes(), os.stat(self.native).st_mtime_ns)
        self.assertEqual(self.run_check()["content_sha256"], self.run_check()["content_sha256"])
        self.assertEqual(before, (self.native.read_bytes(), os.stat(self.native).st_mtime_ns))

    def test_wal_rows_change_logical_hash_even_if_main_file_does_not(self):
        native_db(self.native, [closed("A", 5)])
        w = sqlite3.connect(self.native); w.execute("PRAGMA journal_mode=WAL"); w.execute("PRAGMA wal_autocheckpoint=0")
        w.commit()
        a = self.run_check()
        w.execute("INSERT INTO positions VALUES('9','native_v1',?,'B','long','v','EXITED',?,'')", (DAY, json.dumps(closed("B", 7))))
        w.commit()
        b = self.run_check()
        w.close()
        self.assertNotEqual(a["inputs"]["native_logical_sha256"], b["inputs"]["native_logical_sha256"])
        self.assertEqual(b["performance"]["intraday"]["native_v1"]["n"], 2)

    def test_cleanly_closed_wal_ledger_is_read_without_writing_it(self):
        native_db(self.native, [closed("A", 5)])
        w = sqlite3.connect(self.native); w.execute("PRAGMA journal_mode=WAL"); w.commit(); w.close()
        before = (self.native.read_bytes(), sorted(os.listdir(self.d)))
        r = self.run_check()
        self.assertEqual(self.check(r, "INTRADAY_LEDGER")["status"], "OK")
        self.assertEqual(before, (self.native.read_bytes(), sorted(os.listdir(self.d))))

    def test_copy_fallback_refused_while_ledger_has_wal(self):
        native_db(self.native, [closed("A", 5)])
        w = sqlite3.connect(self.native); w.execute("PRAGMA journal_mode=WAL"); w.execute("PRAGMA wal_autocheckpoint=0")
        w.execute("INSERT INTO runs VALUES('r2','2026-11-16T03:00:00+00:00')"); w.commit()
        try:
            real = C._read_all
            def ro_fails(target, *a, **k):
                if str(target).startswith("file:"):
                    raise sqlite3.OperationalError("forced")
                return real(target, *a, **k)
            with mock.patch.object(C, "_read_all", side_effect=ro_fails):
                r = self.run_check()
            self.assertEqual(self.check(r, "INTRADAY_LEDGER")["status"], "UNKNOWN")
        finally:
            w.close()

    def test_pair_published_together_via_pointer(self):
        native_db(self.native, [closed("A", 5)])
        out = self.d / "out"; r = self.run_check()
        paths = C.write(r, out)
        cur = C.read_current(out, DAY)
        self.assertEqual((cur["json"], cur["md"]), (paths["json"], paths["md"]))
        self.assertIn(r["content_sha256"][:12], Path(paths["md"]).read_text())
        with mock.patch.object(C.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError): C.write(dict(r, data_status="FAIL"), out)
        self.assertEqual(C.read_current(out, DAY), cur)
        self.assertEqual(len(list((out / ("eod_check_" + DAY)).iterdir())), 1)   # failed generation removed

    def test_cli_exit_codes(self):
        from tools import eod_check as cli
        native_db(self.native, [closed("A", 5, exit_time="2026-11-16T15:45:00+05:30")])
        code = cli.main(["--session", DAY, "--native-db", str(self.native), "--out", str(self.d / "o"), "--no-mast", "--no-eod"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
