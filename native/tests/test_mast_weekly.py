"""MAST_WEEKLY_ONLY_V1 - indicator parity, state machine, causality and accounting tests (2026-10-29)."""
import copy
import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from qtn import mast_core as mc
from qtn import indicators

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "rules" / "staging_mast_weekly" / "mast_weekly_only_v1.json").read_text())
FIX = json.loads((Path(__file__).parent / "fixtures" / "raymond_weekly_upstox_2026-10-28.json").read_text())


def raymond_bars():
    return [{"week_start": r[0][:10], "open": r[1], "high": r[2], "low": r[3], "close": r[4]} for r in reversed(FIX["rows"])]


def cfg(**dq):
    c = copy.deepcopy(CFG)
    c["data_quality"].update(dq)
    return c


def ist(s):
    return datetime.fromisoformat(s).replace(tzinfo=mc.IST)


def st_rows(states, start="2026-09-07"):
    """Hand-built completed-week state rows (weekly_states() shape) starting at ISO Monday `start`."""
    d0 = datetime.fromisoformat(start).date()
    return [{"week_start": (d0 + timedelta(weeks=i)).isoformat(), "state": s, "close": 100.0, "ma": 99.0, "st": 95.0,
             "direction": -1, "reason": None, "flags": []} for i, s in enumerate(states)]


def quote(ltp, ltt):
    return {"ltp": ltp, "ltt": ltt}


class IndicatorParity(unittest.TestCase):
    def test_raymond_matches_tradingview_screenshot(self):
        # TradingView RAYMOND 1W (screenshot 28 Oct): MAST SMA 1,018.6, Supertrend 891.11, lime (bull).
        # Forming week rebuilt with TradingView's own daily bar for 28 Oct (H 1160.5, C 1060.1).
        bars = raymond_bars()
        bars[-1] = dict(bars[-1], high=1160.5, close=1060.1)
        s = mc.weekly_states(bars, CFG)[-1]
        self.assertAlmostEqual(s["ma"], 1018.6, delta=0.05)
        self.assertAlmostEqual(s["st"], 891.11, delta=891.11 * 0.0005)    # 0.03% residual: TV ADJ/pre-2016 history
        self.assertEqual(s["direction"], -1)
        self.assertEqual(s["colour"], "lime")
        self.assertEqual(s["state"], mc.BULL)

    def test_pine_rma_seed_and_recursion(self):
        x = [1, 2, 3, 4, 5, 6]
        r = mc.pine_rma(x, 3)
        self.assertEqual(r[:2], [None, None])
        self.assertAlmostEqual(r[2], 2.0)
        self.assertAlmostEqual(r[3], (4 + 2 * 2.0) / 3)

    def test_true_range_first_bar_is_high_minus_low(self):
        self.assertEqual(mc.pine_tr([10, 12], [8, 9], [9, 11]), [2, 3])

    def test_independent_reference_agrees_after_warmup(self):
        # Independent formulation: existing native qtn.indicators.supertrend (different initialisation, +1 = bull).
        # After the seed transient the two must agree on every bar's direction and (to rounding) the line.
        b = raymond_bars()[:-1]
        h, l, c = [x["high"] for x in b], [x["low"] for x in b], [x["close"] for x in b]
        line, dirn, _, _ = mc.pine_supertrend(h, l, c, 3.0, 10)
        ref_line, ref_dir = indicators.supertrend(h, l, c, 10, 3.0)
        for i in range(80, len(c)):
            self.assertEqual(dirn[i] == -1, ref_dir[i] == 1, "direction differs at %d" % i)
            self.assertAlmostEqual(line[i], ref_line[i], places=6)


class StateRules(unittest.TestCase):
    def test_equality_is_neutral_and_missing_is_unknown(self):
        self.assertEqual(mc.mast_state(100, 100, 90), mc.NEUTRAL)
        self.assertEqual(mc.mast_state(100, 90, 100), mc.NEUTRAL)
        self.assertEqual(mc.mast_state(100, 90, 95), mc.BULL)
        self.assertEqual(mc.mast_state(80, 90, 95), mc.BEAR)
        self.assertEqual(mc.mast_state(85, 90, 80), mc.NEUTRAL)
        self.assertEqual(mc.mast_state(100, None, 95), mc.UNKNOWN)

    def test_warmup_is_unknown(self):
        s = mc.weekly_states(raymond_bars()[:70], CFG)
        self.assertTrue(all(x["state"] == mc.UNKNOWN for x in s[:9 + 52]))
        self.assertEqual(s[60]["reason"], "WARMUP")
        self.assertNotEqual(s[61]["state"], mc.UNKNOWN)

    def test_fresh_requires_known_previous_state(self):
        s = st_rows([mc.UNKNOWN, mc.BULL, mc.BULL, mc.NEUTRAL, mc.BULL, mc.BEAR, mc.BEAR])
        self.assertEqual(mc.fresh_signal(s, 1), mc.UNKNOWN)       # UNKNOWN -> BULL is not a cross
        self.assertIsNone(mc.fresh_signal(s, 2))                  # trend continuation
        self.assertEqual(mc.fresh_signal(s, 4), "long")           # NEUTRAL -> BULL
        self.assertEqual(mc.fresh_signal(s, 5), "short")          # BULL -> BEAR
        self.assertIsNone(mc.fresh_signal(s, 6))

    def test_forming_week_excluded(self):
        bars = raymond_bars()
        self.assertEqual(bars[-1]["week_start"], "2026-10-26")
        comp = mc.completed_weeks(bars, ist("2026-10-30T15:29:59"))   # Friday intraday: week still forming
        self.assertEqual(comp[-1]["week_start"], "2026-10-19")
        comp2 = mc.completed_weeks(bars, ist("2026-11-02T00:00:01"))
        self.assertEqual(comp2[-1]["week_start"], "2026-10-26")

    def test_corporate_action_gap_marks_unknown(self):
        bars = raymond_bars()[:-1]
        bars = bars[:200] + [dict(b, open=b["open"] * 0.4, high=b["high"] * 0.4, low=b["low"] * 0.4,
                                  close=b["close"] * 0.4) for b in bars[200:]]
        s = mc.weekly_states(bars, CFG)
        self.assertIn("PRICE_BREAK_UNVERIFIED", s[200]["flags"])
        self.assertTrue(all(x["state"] == mc.UNKNOWN for x in s[200:200 + 9 + 52]))
        self.assertEqual(s[230]["reason"], "WARMUP_AFTER_CA_BREAK")
        self.assertNotEqual(s[200 + 9 + 52]["state"], mc.UNKNOWN)

    def test_placeholder_price_jump_is_a_break(self):
        bars = raymond_bars()[:-1][:150]
        bars = [dict(b, open=0.15, high=0.15, low=0.15, close=0.15) for b in bars[:100]] + bars[100:]
        self.assertEqual(mc.ca_breaks(bars, CFG["data_quality"]), [100])
        trades = mc.replay_symbol("X", bars, CFG)
        self.assertTrue(all(t["entry_price"] > 1 for t in trades))

    def test_signal_times_are_separate_and_next_session(self):
        close_t, avail, sess = mc.week_signal_times("2026-10-26", holidays=["2026-11-02"])
        self.assertEqual(close_t.isoformat(), "2026-10-30T15:30:00+05:30")
        self.assertEqual(avail.isoformat(), "2026-11-02T00:00:00+05:30")
        self.assertEqual(sess.isoformat(), "2026-11-03")           # Monday holiday -> Tuesday


class Book(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "b.sqlite3")
        self.book = mc.MastWeeklyBook(self.db, CFG, "TEST")
        # weeks: 07 Sep .. ; BULL fresh at week of 05 Oct (index 4), available Mon 12 Oct
        self.s = st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL])

    def tearDown(self):
        self.book.db.close()
        self.tmp.cleanup()

    def enter(self):
        self.book.ingest_completed("ABC", self.s, ist("2026-10-10T10:00:00"))
        return self.book.on_quote("ABC", quote(101.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))

    def test_entry_at_first_fresh_quote_of_next_session_never_weekly_close(self):
        self.book.ingest_completed("ABC", self.s, ist("2026-10-10T10:00:00"))
        sig = self.book.signals("PENDING")[0]
        self.assertEqual(sig["eligible_session"], "2026-10-12")
        self.assertEqual(sig["bar_close_time"], "2026-10-09T15:30:00+05:30")
        # a quote stamped at the weekly close is not an entry
        self.assertEqual(self.book.on_quote("ABC", quote(100.0, "2026-10-09T15:29:00+05:30"), ist("2026-10-09T15:29:30")), None)
        self.assertEqual(self.book.positions(), [])
        self.book.on_quote("ABC", quote(101.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))
        p = self.book.positions()[0]
        self.assertEqual(p["entry_price"], 101.0)
        for k in ("weekly_bar_close_time", "signal_available_time", "first_observed_time", "decision_time", "entry_quote_time"):
            self.assertIn(k, p)
        self.assertEqual(p["entry_quote_time"], "2026-10-12T09:15:05+05:30")

    def test_stale_quote_rejected(self):
        self.book.ingest_completed("ABC", self.s, ist("2026-10-10T10:00:00"))
        why = self.book.on_quote("ABC", quote(101.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:20:00"))
        self.assertEqual(why, "STALE_QUOTE")
        self.assertEqual(self.book.positions(), [])

    def test_pending_expires_after_eligible_session(self):
        self.book.ingest_completed("ABC", self.s, ist("2026-10-10T10:00:00"))
        self.book.expire_due(ist("2026-10-12T15:31:00"))
        self.assertEqual(self.book.signals()[0]["state"], "EXPIRED")
        self.book.on_quote("ABC", quote(101.0, "2026-10-13T09:15:05+05:30"), ist("2026-10-13T09:15:20"))
        self.assertEqual(self.book.positions(), [])

    def test_startup_never_backdates(self):
        # first observed Tuesday after the only eligible session -> MISSED, not entered
        self.book.ingest_completed("ABC", self.s, ist("2026-10-13T11:00:00"))
        self.assertEqual(self.book.signals()[0]["state"], "MISSED")
        # an existing trend (no fresh transition) is observation only
        self.book.ingest_completed("XYZ", st_rows([mc.BULL] * 5), ist("2026-10-10T10:00:00"))
        self.assertEqual([s["symbol"] for s in self.book.signals()], ["ABC"])

    def test_exit_pending_then_next_valid_quote_and_frozen_booked(self):
        self.enter()
        s2 = self.s + st_rows([mc.BULL, mc.NEUTRAL], start="2026-10-12")
        self.book.ingest_completed("ABC", s2[:6], ist("2026-10-17T10:00:00"))
        self.assertEqual(self.book.positions()[0]["state"], "OPEN")
        self.book.ingest_completed("ABC", s2, ist("2026-10-24T10:00:00"))
        p = self.book.positions()[0]
        self.assertEqual(p["state"], "EXIT_PENDING")
        self.assertEqual(p["exit_reason"], "MAST_STATE_FAILED:NEUTRAL")
        # no quote / stale quote: still pending; EXIT_PENDING never expires
        self.book.on_quote("ABC", None, ist("2026-10-26T09:20:00"))
        self.book.expire_due(ist("2026-10-27T16:00:00"))
        self.assertEqual(self.book.positions()[0]["state"], "EXIT_PENDING")
        self.book.on_quote("ABC", quote(110.0, "2026-10-27T10:00:00+05:30"), ist("2026-10-27T10:00:10"))
        p = self.book.positions()[0]
        self.assertEqual(p["state"], "EXITED")
        self.assertAlmostEqual(p["booked_pct"], 100 * (110 / 101 - 1), places=3)
        booked = p["booked_pnl"]
        self.book.on_quote("ABC", quote(120.0, "2026-10-28T10:00:00+05:30"), ist("2026-10-28T10:00:10"))
        p = self.book.positions()[0]
        self.assertEqual(p["booked_pnl"], booked)                  # frozen
        self.assertAlmostEqual(p["post_exit_pct"], 100 * (120 / 110 - 1), places=3)

    def test_unknown_while_holding_alarms_not_exits(self):
        self.enter()
        s2 = self.s + st_rows([mc.UNKNOWN], start="2026-10-12")
        self.book.ingest_completed("ABC", s2, ist("2026-10-17T10:00:00"))
        self.assertEqual(self.book.positions()[0]["state"], "OPEN")
        kinds = [r[0] for r in self.book.db.execute("SELECT kind FROM events")]
        self.assertIn("HOLD_STATE_UNKNOWN", kinds)

    def test_no_intraday_exits_without_weekly_failure(self):
        self.enter()
        # a 20% intraday collapse and a 15:20 quote do nothing: no stop, trail, target, VWAP or time exit
        self.book.on_quote("ABC", quote(80.0, "2026-10-12T15:20:00+05:30"), ist("2026-10-12T15:20:05"))
        self.book.on_quote("ABC", quote(130.0, "2026-10-13T11:00:00+05:30"), ist("2026-10-13T11:00:05"))
        p = self.book.positions()[0]
        self.assertEqual(p["state"], "OPEN")
        self.assertEqual(p["mae_pct"], round(100 * (80 / 101 - 1), 4))

    def test_repeated_alerts_no_duplicate_and_reentry_gets_new_lifecycle(self):
        self.enter()
        for _ in range(3):
            self.book.ingest_completed("ABC", self.s, ist("2026-10-12T10:00:00"))
        self.assertEqual(len(self.book.positions()), 1)
        self.assertEqual(len(self.book.signals()), 1)
        s2 = self.s + st_rows([mc.NEUTRAL], start="2026-10-12")
        self.book.ingest_completed("ABC", s2, ist("2026-10-17T10:00:00"))
        self.book.on_quote("ABC", quote(99.0, "2026-10-19T09:15:05+05:30"), ist("2026-10-19T09:15:10"))
        s3 = s2 + st_rows([mc.BULL], start="2026-10-19")
        self.book.ingest_completed("ABC", s3, ist("2026-10-24T10:00:00"))
        self.book.on_quote("ABC", quote(104.0, "2026-10-26T09:15:05+05:30"), ist("2026-10-26T09:15:10"))
        ids = sorted(p["id"] for p in self.book.positions())
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])
        self.assertTrue(all(CFG["id"] in i and mc.config_hash(CFG) in i for i in ids))

    def test_quantity_frozen_captured_or_labelled_fallback(self):
        self.book.ingest_completed("ABC", self.s, ist("2026-10-10T10:00:00"))
        self.book.on_quote("ABC", quote(101.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))
        p = self.book.positions()[0]
        self.assertEqual(p["quantity"], 100)
        self.assertIn("fallback", p["quantity_source"])
        b2 = mc.MastWeeklyBook(os.path.join(self.tmp.name, "c.sqlite3"), CFG, "TEST")
        b2.ingest_completed("ABC", self.s, ist("2026-10-10T10:00:00"))
        b2.on_quote("ABC", quote(101.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"), 146.28, "captured")
        b2.on_quote("ABC", quote(105.0, "2026-10-12T10:15:05+05:30"), ist("2026-10-12T10:15:20"), 999, "later")
        self.assertEqual(b2.positions()[0]["quantity"], 146.28)
        b2.db.close()

    def test_accounting_separates_realised_unrealised_and_daily_mtm(self):
        self.enter()
        self.book.on_quote("ABC", quote(103.0, "2026-10-12T15:29:00+05:30"), ist("2026-10-12T15:29:05"))
        self.book.on_quote("ABC", quote(104.03, "2026-10-13T15:29:00+05:30"), ist("2026-10-13T15:29:05"))
        r = self.book.summary()
        row = r["positions"][0]
        self.assertIsNone(row["realised_pnl"])
        self.assertAlmostEqual(row["since_entry_pct"], 100 * (104.03 / 101 - 1), places=3)
        self.assertAlmostEqual(row["daily_mtm_pct"], 1.0, places=3)
        self.assertEqual(r["entry_notional_total"], 101.0 * 100)
        self.assertEqual(r["realised_pnl"], 0)

    def short_entry(self):
        s = st_rows([mc.BULL, mc.BULL, mc.NEUTRAL, mc.NEUTRAL, mc.BEAR])
        self.book.ingest_completed("ABC", s, ist("2026-10-10T10:00:00"))
        self.book.on_quote("ABC", quote(99.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))
        return s

    def test_short_is_same_session_and_squared_off_at_1520(self):
        self.short_entry()
        p = self.book.positions()[0]
        self.assertEqual((p["side"], p["holding"]), ("short", "INTRADAY_SAME_SESSION"))
        self.assertEqual(p["square_off_at"], "2026-10-12T15:20:00+05:30")
        self.book.on_quote("ABC", quote(97.0, "2026-10-12T15:19:00+05:30"), ist("2026-10-12T15:19:05"))
        self.assertEqual(self.book.positions()[0]["state"], "OPEN")
        self.book.on_quote("ABC", quote(96.0, "2026-10-12T15:20:01+05:30"), ist("2026-10-12T15:20:05"))
        p = self.book.positions()[0]
        self.assertEqual(p["state"], "EXITED")
        self.assertEqual(p["exit_reason"], "SAME_SESSION_SQUARE_OFF_15:20")
        self.assertAlmostEqual(p["booked_pct"], 100 * (1 - 96 / 99), places=3)      # short sign: price fell = gain
        self.assertEqual(p["costs"]["status"], CFG["costs_intraday"]["status"])

    def test_short_never_held_overnight_and_weekly_state_ignored(self):
        s = self.short_entry()
        # a later weekly state does not touch the same-session short
        self.book.ingest_completed("ABC", s + st_rows([mc.BULL], start="2026-10-12"), ist("2026-10-12T12:00:00"))
        self.assertEqual(self.book.positions()[0]["state"], "OPEN")
        self.book.expire_due(ist("2026-10-12T15:31:00"))                          # no quote after 15:20
        p = self.book.positions()[0]
        self.assertEqual(p["state"], "EXIT_PENDING")
        self.assertTrue(p["overnight_breach"])
        self.book.on_quote("ABC", quote(100.0, "2026-10-13T09:15:02+05:30"), ist("2026-10-13T09:15:05"))
        self.assertEqual(self.book.positions()[0]["state"], "EXITED")

    def test_short_not_opened_after_square_off_time(self):
        s = st_rows([mc.BULL, mc.BULL, mc.NEUTRAL, mc.NEUTRAL, mc.BEAR])
        self.book.ingest_completed("ABC", s, ist("2026-10-10T10:00:00"))
        self.book.on_quote("ABC", quote(99.0, "2026-10-12T15:21:00+05:30"), ist("2026-10-12T15:21:05"))
        self.assertEqual(self.book.positions(), [])
        self.book.expire_due(ist("2026-10-12T15:31:00"))
        self.assertEqual(self.book.signals()[0]["state"], "EXPIRED")

    def test_ledger_bound_to_config_hash(self):
        other = copy.deepcopy(CFG)
        other["mast"]["factor"] = 2.0
        with self.assertRaises(ValueError):
            mc.MastWeeklyBook(self.db, other, "TEST")


class ConfigIsolation(unittest.TestCase):
    def test_staged_outside_autoloaded_challengers(self):
        self.assertFalse((ROOT / "rules" / "challengers" / "mast_weekly_only_v1.json").exists())
        self.assertFalse((ROOT / "rules" / "staging" / "mast_weekly_only_v1.json").exists())   # engine-schema dir
        self.assertEqual(CFG["status"], "STAGED_NOT_ACTIVE")
        self.assertFalse(CFG["execution"]["broker_orders"])

    def test_no_inherited_filters_or_exits_in_config(self):
        flat = json.dumps(CFG).lower()
        self.assertEqual(CFG["execution"]["short_mode"], "INTRADAY_SAME_SESSION")   # the only time exit, shorts only
        flat = json.dumps({k: v for k, v in CFG.items() if k != "execution"}).lower()
        for banned in ("veto", "vwap_exit", "trail", "target", "15:20", "score_bonus", "confluence_required"):
            self.assertNotIn('"%s"' % banned, flat)

    def test_core_is_byte_identical_in_both_apps(self):
        other = ROOT.parent / "chrome_capture_test" / "mast_core.py"
        if not other.exists():
            self.skipTest("chrome_capture_test not present beside quanttrade_next")
        h = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        self.assertEqual(h(ROOT / "qtn" / "mast_core.py"), h(other))


class Replay(unittest.TestCase):
    def test_replay_entries_use_next_bar_open_and_flag_open_positions(self):
        bars = mc.completed_weeks(raymond_bars(), ist("2026-10-28T12:00:00"))
        trades = mc.replay_symbol("RAYMOND", bars, CFG)
        idx = {b["week_start"]: i for i, b in enumerate(bars)}
        for t in trades:
            self.assertEqual(idx[t["entry_week"]], idx[t["signal_week"]] + 1)
            self.assertEqual(t["entry_price"], bars[idx[t["entry_week"]]]["open"])
            if not t["open_at_end"]:
                self.assertEqual(t["exit_price"], bars[idx[t["exit_week"]]]["open"])
        self.assertTrue(trades[-1]["open_at_end"])
        s = mc.summarize(trades)
        self.assertEqual(s["open_at_end"], 1)
        self.assertEqual(s["all"]["trades"], s["long"]["trades"] + s["short"]["trades"])

    def test_costs_are_labelled_assumptions(self):
        c = mc.delivery_costs("long", 100, 100.0, 110.0, CFG["costs"])
        self.assertTrue(c["status"].startswith("ASSUMPTION"))
        self.assertGreater(c["stt"], 0)


class View(unittest.TestCase):
    def setUp(self):
        self.states = {"ABC": st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL]),
                       "XYZ": st_rows([mc.BULL] * 5)}

    def test_entry_status_follows_session_clock(self):
        v = mc.build_view("t", CFG, self.states, {}, ist("2026-10-10T10:00:00"))
        self.assertEqual(v["eligible_session"], "2026-10-12")
        self.assertEqual([r["symbol"] for r in v["entries"]["long"]], ["ABC"])     # existing trend XYZ is not an entry
        self.assertEqual(v["entries"]["long"][0]["entry_status"], "AWAITING_SESSION")
        v = mc.build_view("t", CFG, self.states, {}, ist("2026-10-12T10:00:00"))
        self.assertEqual(v["entries"]["long"][0]["entry_status"], "ENTRY_WINDOW_OPEN")
        v = mc.build_view("t", CFG, self.states, {}, ist("2026-10-13T10:00:00"))
        self.assertEqual(v["entries"]["long"][0]["entry_status"], "MISSED")

    def test_chartink_gate_and_unconfirmed_listing(self):
        disc = {("ABC", "long", "2026-10-12"): {"first_captured": "x", "alerts": 1, "list_truncated": False},
                ("XYZ", "long", "2026-10-12"): {"first_captured": "x", "alerts": 2, "list_truncated": False}}
        v = mc.build_view("t", CFG, self.states, {}, ist("2026-10-10T10:00:00"), {}, require_discovery=True)
        self.assertEqual(v["entries"]["long"][0]["entry_status"], "AWAITING_CHARTINK_LISTING")
        v = mc.build_view("t", CFG, self.states, {}, ist("2026-10-13T10:00:00"), {}, require_discovery=True)
        self.assertEqual(v["entries"]["long"][0]["entry_status"], "NOT_DISCOVERED")
        v = mc.build_view("t", CFG, self.states, {}, ist("2026-10-12T10:00:00"), disc, require_discovery=True)
        self.assertEqual(v["entries"]["long"][0]["entry_status"], "ENTRY_WINDOW_OPEN")
        self.assertEqual([(u["symbol"], u["mast_state"]) for u in v["chartink_unconfirmed"]], [("XYZ", mc.BULL)])


class AutoRefresh(unittest.TestCase):
    def test_needs_refresh_only_when_a_newer_week_completed(self):
        from qtn.mast_weekly import needs_refresh
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self.assertTrue(needs_refresh(ist("2026-10-31T10:00:00"), d))
            (d / "states_latest.json").write_text(json.dumps({"completed_through_week": "2026-10-19"}))
            self.assertFalse(needs_refresh(ist("2026-10-31T10:00:00"), d))     # week of 26 Oct still forming
            self.assertTrue(needs_refresh(ist("2026-11-01T10:00:00"), d) is False)
            self.assertTrue(needs_refresh(ist("2026-11-02T00:05:00"), d))      # week of 26 Oct now complete



def synth_rows(n=120, end="2026-10-26", base=100.0):
    """Upstox-shaped weekly candles [ts, o, h, l, c, v] for n weeks ending at ISO Monday `end`, newest first."""
    d0 = datetime.fromisoformat(end).date() - timedelta(weeks=n - 1)
    rows = []
    for i in range(n):
        c = base + 10 * ((i // 8) % 2) + i * 0.1
        rows.append([(d0 + timedelta(weeks=i)).isoformat() + "T00:00:00+05:30", c - 0.5, c + 1, c - 1, c, 1000])
    return list(reversed(rows))


class ReviewRegressions(unittest.TestCase):
    """One test per finding of the 2026-10-29 GPT Astra Sol review; each failed on commit e7e7ae0."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.book = mc.MastWeeklyBook(os.path.join(self.tmp.name, "b.sqlite3"), CFG, "TEST")
        self.s = st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL])

    def tearDown(self):
        self.book.db.close()
        self.tmp.cleanup()

    def enter(self):
        self.book.ingest_completed("ABC", self.s, ist("2026-10-10T10:00:00"))
        self.book.on_quote("ABC", quote(101.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))
        self.assertEqual(self.book.positions()[0]["state"], "OPEN")

    # HIGH 1 - a quote stamped before the runner first observed the signal must not fill it
    def test_no_fill_before_first_observation(self):
        self.book.ingest_completed("ABC", self.s, ist("2026-10-12T10:00:00"))
        self.book.on_quote("ABC", quote(101.0, "2026-10-12T09:59:50+05:30"), ist("2026-10-12T10:00:10"))
        self.assertEqual(self.book.positions(), [])
        self.book.on_quote("ABC", quote(102.0, "2026-10-12T10:00:20+05:30"), ist("2026-10-12T10:00:25"))
        p = self.book.positions()[0]
        self.assertEqual(p["entry_price"], 102.0)
        self.assertGreaterEqual(p["entry_quote_time"], p["first_observed_time"])

    # HIGH 3 - a failing week missed while the runner was down still exits (no backdated availability)
    def test_missed_intervening_failure_week_still_exits(self):
        self.enter()
        later = self.s + st_rows([mc.BULL, mc.NEUTRAL, mc.BULL], start="2026-10-12")
        self.book.ingest_completed("ABC", later, ist("2026-11-07T10:00:00"))
        p = self.book.positions()[0]
        self.assertEqual(p["state"], "EXIT_PENDING")
        self.assertEqual(p["exit_reason"], "MAST_STATE_FAILED:NEUTRAL")
        self.assertTrue(p["exit_detected_late"])
        self.assertEqual(p["exit_available_time"], "2026-11-07T10:00:00+05:30")
        # re-ingesting the same weeks is idempotent (no duplicate observations)
        n = self.book.db.execute("SELECT count(*) FROM observations").fetchone()[0]
        self.book.ingest_completed("ABC", later, ist("2026-11-07T10:30:00"))
        self.assertEqual(self.book.db.execute("SELECT count(*) FROM observations").fetchone()[0], n)

    # HIGH 6 - a genuine crash that trips the break detector exits (flagged) instead of holding UNKNOWN forever
    def test_unverified_price_break_exits_and_is_excluded_from_realised(self):
        self.enter()
        brk = st_rows([mc.UNKNOWN], start="2026-10-12")
        brk[0].update(reason="WARMUP_AFTER_CA_BREAK", flags=["PRICE_BREAK_UNVERIFIED"])
        self.book.ingest_completed("ABC", self.s + brk, ist("2026-10-17T10:00:00"))
        p = self.book.positions()[0]
        self.assertEqual((p["state"], p["exit_reason"]), ("EXIT_PENDING", "UNVERIFIED_PRICE_BREAK"))
        self.book.on_quote("ABC", quote(40.0, "2026-10-19T09:15:05+05:30"), ist("2026-10-19T09:15:10"))
        summ = self.book.summary(ist("2026-10-19T10:00:00"))
        self.assertEqual(summ["positions"][0]["state"], "EXITED")
        self.assertTrue(summ["positions"][0]["price_break_unverified"])
        self.assertEqual(summ["realised_pnl"], 0)
        self.assertEqual(summ["realised_unverified_excluded"]["lifecycles"], 1)
        self.assertLess(summ["realised_unverified_excluded"]["pnl"], 0)

    def test_crash_week_itself_reports_break_warmup(self):
        bars = raymond_bars()[:-1]
        bars = bars[:200] + [dict(b, open=b["open"] * 0.4, high=b["high"] * 0.4, low=b["low"] * 0.4,
                                  close=b["close"] * 0.4) for b in bars[200:]]
        s = mc.weekly_states(bars, CFG)
        self.assertEqual(s[200]["reason"], "WARMUP_AFTER_CA_BREAK")

    # HIGH 5 - stale marks must make the summary INCOMPLETE, never COMPLETE
    def test_stale_valuation_is_incomplete(self):
        self.enter()
        v = self.book.summary(ist("2026-10-12T09:20:00"))["valuation"]
        self.assertEqual((v["status"], v["fresh"]), ("COMPLETE", 1))
        v = self.book.summary(ist("2026-10-12T14:00:00"))["valuation"]
        self.assertEqual((v["status"], v["stale"], v["coverage_pct"]), ("INCOMPLETE", 1, 0.0))
        self.assertEqual(v["oldest_stale_mark_time"], "2026-10-12T09:15:05+05:30")

    # MEDIUM - overnight short detected by on_quote alone (expire_due never ran)
    def test_overnight_short_flagged_without_expire_due(self):
        s = st_rows([mc.BULL, mc.BULL, mc.NEUTRAL, mc.NEUTRAL, mc.BEAR])
        self.book.ingest_completed("ABC", s, ist("2026-10-10T10:00:00"))
        self.book.on_quote("ABC", quote(99.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))
        self.book.on_quote("ABC", quote(100.0, "2026-10-13T09:15:02+05:30"), ist("2026-10-13T09:15:05"))
        p = self.book.positions()[0]
        self.assertEqual(p["state"], "EXITED")
        self.assertTrue(p["overnight_breach"])

    # LOW - non-finite and inconsistent OHLC are rejected; NaN is UNKNOWN, not NEUTRAL
    def test_non_finite_and_inconsistent_bars_rejected(self):
        good = {"week_start": "2026-10-05", "open": 10, "high": 11, "low": 9, "close": 10.5}
        bad = [dict(good, week_start="2026-09-07", close=float("inf")),
               dict(good, week_start="2026-09-14", high=float("nan")),
               dict(good, week_start="2026-09-21", high=10.2),                   # high < close
               dict(good, week_start="2026-09-28", low=10.4)]                    # low > open
        self.assertEqual(mc.valid_bars(bad + [good]), [good])
        self.assertEqual(mc.mast_state(float("nan"), 1.0, 1.0), mc.UNKNOWN)
        self.assertEqual(mc.mast_state(float("inf"), 1.0, 1.0), mc.UNKNOWN)

    # MEDIUM - replay excursions stop at the exit fill; an exit pending on the last bar is kept
    def test_replay_excursion_excludes_exit_bar(self):
        bars = [{"week_start": "2026-01-05", "open": 100, "high": 110, "low": 95, "close": 105},
                {"week_start": "2026-01-12", "open": 105, "high": 108, "low": 101, "close": 104},
                {"week_start": "2026-01-19", "open": 104, "high": 500, "low": 1, "close": 300}]
        pos = {"symbol": "X", "side": "long", "entry_idx": 0, "entry_price": 100.0, "signal_close": 99.0,
               "exit_idx": 2, "exit_price": 104.0}
        t = mc._close_trade(pos, bars, CFG)
        self.assertAlmostEqual(t["mfe_pct"], 10.0)
        self.assertAlmostEqual(t["mae_pct"], -5.0)

    def test_replay_keeps_exit_pending_on_last_bar(self):
        from unittest import mock
        rows = st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.BULL, mc.BULL, mc.NEUTRAL])
        bars = [{"week_start": r["week_start"], "open": 100, "high": 101, "low": 99, "close": 100} for r in rows]
        with mock.patch.object(mc, "weekly_states", return_value=rows):
            trades = mc.replay_symbol("X", bars, CFG)
        self.assertEqual(len(trades), 1)
        self.assertTrue(trades[0]["open_at_end"] and trades[0]["exit_pending"])
        self.assertEqual(mc.summarize(trades)["open_at_end_exit_pending"], 1)


class FakeClient:
    """Returns candles through the forming week of `to_d` (like Upstox), or through `behind[key]` if given."""

    def __init__(self, fail=(), behind=None):
        self.fail, self.behind, self.calls = set(fail), dict(behind or {}), []

    def historical_candles(self, key, unit, n, to_d, from_d):
        self.calls.append(key)
        if key in self.fail:
            raise OSError("HTTP 429 for %s" % key)
        end = self.behind.get(key) or mc.iso_monday(datetime.fromisoformat(to_d).date()).isoformat()
        return synth_rows(end=end)


class RunnerRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.keys = {"AAA": "NSE_EQ|A", "BBB": "NSE_EQ|B"}

    def tearDown(self):
        self.tmp.cleanup()

    # HIGH 2 - a partial refresh keeps the failed symbol's bars, marks it stale and retries only it
    def test_partial_refresh_failure_is_retried_not_dropped(self):
        from qtn import mast_weekly as mw
        now = ist("2026-11-02T08:00:00")
        mw.refresh_states(CFG, now=now, ledger=False, client=FakeClient(), d=self.d, keys=self.keys)
        now2 = ist("2026-11-09T08:00:00")
        doc = mw.refresh_states(CFG, now=now2, ledger=False, client=FakeClient(fail={"NSE_EQ|B"}), d=self.d,
                                keys=self.keys)
        self.assertEqual(doc["states"]["BBB"]["fetch_status"], "FAILED_STALE")
        self.assertEqual(doc["states"]["BBB"]["week_start"], "2026-10-26")       # previous bars kept, not dropped
        self.assertEqual(doc["states"]["AAA"]["week_start"], "2026-11-02")
        self.assertIn("BBB", mw._load_json_gz(self.d / "weekly_bars_latest.json.gz")["bars"])
        self.assertEqual(doc["stale_symbols"], ["BBB"])
        self.assertEqual(doc["completed_through_week"], "2026-10-26")               # min, not max
        self.assertEqual(mw.refresh_targets(now2, self.d, held=["BBB"]), ["BBB"])
        self.assertTrue(mw.needs_refresh(now2, self.d))
        c = FakeClient()
        doc = mw.refresh_states(CFG, now=now2, ledger=False, client=c, d=self.d, keys=self.keys, symbols={"BBB"})
        self.assertEqual(c.calls, ["NSE_EQ|B"])
        self.assertEqual(doc["stale_symbols"], [])
        self.assertEqual(mw.refresh_targets(now2, self.d), [])

    # HIGH 4 - a transient exception in one stage degrades the cycle; it does not end the runner
    def test_runner_cycle_survives_exceptions(self):
        from unittest import mock
        from qtn import mast_weekly as mw
        book = mc.MastWeeklyBook(self.d / "b.sqlite3", CFG, "TEST")
        views = []
        with mock.patch.object(mw, "refresh_targets", side_effect=ValueError("bad json")), \
                mock.patch.object(mw, "run_once", side_effect=OSError("connection refused")), \
                mock.patch.object(mw, "write_view", side_effect=lambda cfg, now=None, runner=None: views.append(runner)):
            book2, health = mw.run_cycle(CFG, book, ist("2026-11-02T09:20:00"), {"d": self.d})
        self.assertIs(book2, book)
        self.assertEqual(health["status"], "DEGRADED")
        self.assertEqual(sorted(health["errors"]), ["quotes", "refresh"])
        self.assertTrue(views and views[0].startswith("DEGRADED"))
        self.assertTrue((self.d / mw.HEALTH_FILE).exists())
        book.db.close()

    def test_quote_coverage_reports_unmapped(self):
        from qtn import mast_weekly as mw
        cov = mw.quote_coverage(["AAA", "BBB", "CCC"], {"AAA": {"status": "OK"}, "BBB": {"status": "UNMAPPED"}})
        self.assertEqual(cov["not_ok"], {"BBB": "UNMAPPED", "CCC": "MISSING"})
        self.assertEqual(cov["ok"], 1)


class SecondReviewRegressions(unittest.TestCase):
    """2026-10-29 second GPT Astra Sol pass: each failed on commit 40a1692."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.keys = {"AAA": "NSE_EQ|A", "BBB": "NSE_EQ|B"}

    def tearDown(self):
        self.tmp.cleanup()

    # HIGH - HTTP success with candles ending 19 Oct, requested 2 Nov, is not current
    def test_old_candles_are_not_marked_current(self):
        from qtn import mast_weekly as mw
        now = ist("2026-11-02T08:00:00")
        doc = mw.refresh_states(CFG, now=now, ledger=False, client=FakeClient(behind={"NSE_EQ|B": "2026-10-19"}),
                                d=self.d, keys=self.keys)
        self.assertEqual(doc["states"]["AAA"]["fetch_status"], "OK")
        self.assertEqual(doc["states"]["BBB"]["fetch_status"], "DATA_BEHIND")
        self.assertEqual(doc["fetch"]["BBB"]["fetched_for_week"], "2026-10-19")
        self.assertEqual(doc["stale_symbols"], ["BBB"])
        self.assertEqual(doc["completed_through_week"], "2026-10-19")
        self.assertEqual(mw.refresh_targets(now, self.d), ["BBB"])

    # HIGH - a ledger failure after a successful fetch is retried from cache, without another download
    def test_ledger_failure_is_retried_from_cache(self):
        from unittest import mock
        from qtn import mast_weekly as mw
        now = ist("2026-11-02T08:00:00")
        mw.refresh_states(CFG, now=now, ledger=False, client=FakeClient(), d=self.d, keys=self.keys)
        book = mc.MastWeeklyBook(self.d / "b.sqlite3", CFG, "TEST")
        ctx = {"d": self.d}
        quiet = dict(run_once=mock.DEFAULT, write_view=mock.DEFAULT)
        with mock.patch.multiple(mw, **quiet) as m, \
                mock.patch.object(book, "ingest_completed", side_effect=sqlite3_error()):
            m["run_once"].return_value = {"symbols": 0}
            _, h = mw.run_cycle(CFG, book, now, ctx)
        self.assertEqual(h["status"], "DEGRADED")
        self.assertIn("ledger", h["errors"])
        self.assertIsNone(book._last_ingested_week("AAA"))
        self.assertEqual(mw.refresh_targets(now, self.d), [])                    # fetch is complete ...
        with mock.patch.multiple(mw, **quiet) as m, mock.patch.object(mw, "refresh_states") as rs:
            m["run_once"].return_value = {"symbols": 0}
            _, h = mw.run_cycle(CFG, book, now + timedelta(seconds=30), ctx)
        rs.assert_not_called()                                                   # ... no re-download
        self.assertEqual(h["status"], "OK")
        self.assertEqual(book._last_ingested_week("AAA"), "2026-10-26")          # ledger caught up from cache
        book.db.close()

    # MEDIUM - saved health reflects every stage, including a failing view export
    def test_saved_health_includes_view_failure(self):
        from unittest import mock
        from qtn import mast_weekly as mw
        book = mc.MastWeeklyBook(self.d / "b.sqlite3", CFG, "TEST")
        with mock.patch.object(mw, "refresh_targets", return_value=[]), \
                mock.patch.object(mw, "run_once", return_value={"symbols": 0}), \
                mock.patch.object(mw, "write_view", side_effect=OSError("disk full")):
            _, h = mw.run_cycle(CFG, book, ist("2026-11-02T09:20:00"), {"d": self.d})
        saved = json.loads((self.d / mw.HEALTH_FILE).read_text())
        self.assertEqual((h["status"], saved["status"]), ("DEGRADED", "DEGRADED"))
        self.assertIn("view", saved["errors"])
        book.db.close()

    # HIGH - unverified exits: one basis for numerator and denominator; performance PROVISIONAL; policy recorded
    def test_unverified_exit_makes_performance_provisional(self):
        book = mc.MastWeeklyBook(self.d / "b.sqlite3", CFG, "TEST")
        s = st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL])
        book.ingest_completed("ABC", s, ist("2026-10-10T10:00:00"))
        book.on_quote("ABC", quote(101.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))
        self.assertEqual(book.positions()[0]["execution_policy"], mc.EXECUTION_POLICY)
        brk = st_rows([mc.UNKNOWN], start="2026-10-12")
        brk[0].update(reason="WARMUP_AFTER_CA_BREAK", flags=["PRICE_BREAK_UNVERIFIED"])
        book.ingest_completed("ABC", s + brk, ist("2026-10-17T10:00:00"))
        book.on_quote("ABC", quote(40.0, "2026-10-19T09:15:05+05:30"), ist("2026-10-19T09:15:10"))
        summ = book.summary(ist("2026-10-19T10:00:00"))
        self.assertEqual(summ["valuation"]["status"], "COMPLETE")                # no open positions ...
        self.assertEqual(summ["performance"]["status"], "PROVISIONAL_UNVERIFIED_EXITS")   # ... but not complete
        self.assertEqual(summ["performance"]["entry_notional_verified"], 0)
        self.assertGreater(summ["performance"]["entry_notional_unverified_excluded"], 0)
        book.db.close()

    # HIGH (third pass) - an unverified position still EXIT_PENDING is handled like an unverified exit
    def test_unverified_exit_pending_is_unresolved_exposure_not_performance(self):
        book = mc.MastWeeklyBook(self.d / "b.sqlite3", CFG, "TEST")
        s = st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL])
        for sym in ("VER", "UNV"):
            book.ingest_completed(sym, s, ist("2026-10-10T10:00:00"))
            book.on_quote(sym, quote(100.0, "2026-10-12T09:15:05+05:30"), ist("2026-10-12T09:15:20"))
        book.on_quote("UNV", quote(50.0, "2026-10-16T15:00:00+05:30"), ist("2026-10-16T15:00:05"))   # -50 while open
        brk = st_rows([mc.UNKNOWN], start="2026-10-12")
        brk[0].update(reason="WARMUP_AFTER_CA_BREAK", flags=["PRICE_BREAK_UNVERIFIED"])
        book.ingest_completed("UNV", s + brk, ist("2026-10-17T10:00:00"))
        book.on_quote("UNV", None, ist("2026-10-19T09:20:00"))                   # no valid quote: exit still pending
        book.on_quote("VER", quote(100.0, "2026-10-19T09:20:00+05:30"), ist("2026-10-19T09:20:05"))
        summ = book.summary(ist("2026-10-19T09:21:00"))
        unv = [r for r in summ["positions"] if r["symbol"] == "UNV"][0]
        self.assertEqual(unv["state"], "EXIT_PENDING")
        self.assertEqual(summ["performance"]["status"], "PROVISIONAL_UNVERIFIED_EXITS")
        self.assertEqual(summ["performance"]["unresolved_exposure"]["positions"], 1)
        self.assertEqual(summ["performance"]["entry_notional_unverified_excluded"], unv["entry_notional"])
        self.assertLess(summ["performance"]["unresolved_exposure"]["unrealised_pnl"], 0)
        self.assertEqual(summ["unrealised_pnl"], 0)                               # verified only


def sqlite3_error():
    import sqlite3
    return sqlite3.OperationalError("database is locked")


if __name__ == "__main__":
    unittest.main()
