"""BRIDGE-CHRONO-V1 (proposed 2026-11-18, OFF unless a config carries `price_chronology`): forward-only chronology guard.

Astra's 18-Nov audit: all 75 UPSTOX_BRIDGE exits were stamped with the earlier Chartink capture time although the bridge
price they used was traded/received/fetched later. With the policy:
  * the capture/signal time is preserved as provenance (exit_capture_observed, exit_alert.triggered/first_captured);
  * the booking stamp (exit_signal_time, exit_alert.booked_at) is the price's actual availability = max(capture, ltt, recv, fetch);
  * a bridge trade outside the dated continuous session (09:15-15:30 IST, same session date) is refused -> stays pending;
  * a Chartink-row price captured at/after the close has no phase proof -> stays pending (no invented fill);
  * the price itself is unchanged (no repricing); legacy configs and already-frozen records are untouched.
No real quotes, browser, account or app is contacted: in-memory fake bridge + temp SQLite only.
"""
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import alert_first_strategy as af
import paper_bridge as pb

ROOT = Path(__file__).resolve().parent
C0 = json.loads((ROOT / "rules_staging" / "rules_c0_price_coverage.json").read_text())
C2 = json.loads((ROOT / "rules_staging" / "rules_c2_trend_exit_credit_merge.json").read_text())
POLICY = {"name": "BRIDGE-CHRONO-V1", "effective_from_session": "2026-10-01", "phase_source": "qtn/session.py+session_eligibility"}
ELIG = "NSE_EQ|ELIG"          # auction-eligible (stock future underlying) in the fixture snapshots
PLAIN = "NSE_EQ|X"            # listed, not eligible
_TMP = Path(tempfile.mkdtemp())
for _d in ("2026-10-22", "2026-11-18", "2026-12-07"):
    (_TMP / "session_eligibility").mkdir(exist_ok=True)
    (_TMP / "session_eligibility" / (_d + ".json")).write_text(json.dumps({"as_of": _d, "keys": [ELIG], "sha256": "fixture-master-" + _d,
                                                                         "source": "fixture/instruments_NSE.json"}))


def phase_source(data_dir=_TMP):
    import session_phase
    return session_phase.PhaseSource(data_dir=data_dir)


def setUpModule():
    import session_phase
    session_phase.set_source(phase_source())


def tearDownModule():
    import session_phase
    session_phase.set_source(None)


def ep(q, observed, fetched, age=60):
    import session_phase
    return pb.eligible_price(q, observed, fetched, age, session=session_phase.source())


def with_policy(cfg, **over):
    c = copy.deepcopy(cfg)
    c["price_chronology"] = dict(POLICY, **over)
    return c


def quote(ltp=2255.0, ltt="2026-10-22T11:16:25+05:30", recv="2026-10-22T11:16:26.400000+05:30", key=PLAIN):
    return {"status": "OK", "ltp": ltp, "ltt": ltt, "recv": recv, "tbq": 500, "tsq": 500, "instrument_key": key}


def pending_cover(day="2026-10-22"):
    return dict(symbol="MANKIND", side="short", entry_ltp=2237.2, entry_time=day + "T05:15:42+00:00", initial_stop=2261.488,
                trailing_stop=2261.488, trailing_history=[], exit_families=["SHORT EXIT (COVER EXIT)"], return_frozen=False,
                last_observed_capture=day + "T05:15:42+00:00", mfe_pct=0, mae_pct=0, target1=2200, target2=2150,
                exit_alert=dict(family="SHORT EXIT (COVER EXIT)", triggered=day + "T05:45:00+00:00",
                                first_captured=day + "T05:45:43+00:00", processed_at=day + "T05:45:45+00:00"),
                lifecycle_status="EXIT PENDING QUOTE — EXIT ALERT SHORT EXIT (COVER EXIT)")


class Harness:
    def __init__(self, cfg, call, day="2026-10-22"):
        self.cfg, self.day = cfg, day
        self.db = sqlite3.connect(Path(tempfile.mkdtemp()) / "t.db")
        self.digest = __import__("hashlib").sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()
        self.db.execute("CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol))")
        self.db.execute("INSERT INTO architecture_calls VALUES(?,?,?,?,?)", (day, self.digest, call["side"], call["symbol"], json.dumps(call)))

    def step(self, observed, bridge_quote=None, fetched=None, widgets=None):
        pb._cache.update(key=None)
        feed = {} if bridge_quote is None else {"MANKIND": bridge_quote, "__fetched_utc": fetched}
        with patch.object(af, "alerts", return_value={}), patch.object(af, "captured_news", return_value=[]), \
                patch.object(af, "session_valid", return_value=True), patch.object(pb, "fetch", return_value=feed):
            calls, _d, _g, _w = af.run(self.db, widgets or {}, observed, "", self.cfg)
        return next(c for c in calls if c["symbol"] == "MANKIND")

    def events(self):
        return self.db.execute("SELECT observed,kind FROM architecture_events WHERE kind='EXIT'").fetchall()


OBS = "2026-10-22T05:46:20+00:00"          # 11:16:20 IST capture
FETCH = "2026-10-22T05:46:30+00:00"        # bridge fetched 10 s later


class BookingChronology(unittest.TestCase):
    def test_booking_stamp_is_actual_price_availability_not_capture(self):
        c = Harness(with_policy(C0), pending_cover()).step(OBS, quote(), FETCH)
        self.assertTrue(c["return_frozen"])
        self.assertEqual(c["exit_signal_time"], FETCH)                       # max(capture, ltt 05:46:25Z, recv 05:46:26.4Z, fetch)
        self.assertEqual(c["exit_alert"]["booked_at"], FETCH)
        self.assertEqual(c["exit_price_available_at"], FETCH)
        self.assertEqual(c["price_chronology"], "BRIDGE-CHRONO-V1")

    def test_capture_and_signal_provenance_preserved(self):
        c = Harness(with_policy(C0), pending_cover()).step(OBS, quote(), FETCH)
        self.assertEqual(c["exit_capture_observed"], OBS)
        self.assertEqual(c["exit_alert"]["booked_capture"], OBS)
        self.assertEqual(c["exit_alert"]["triggered"], "2026-10-22T05:45:00+00:00")
        self.assertEqual(c["exit_alert"]["first_captured"], "2026-10-22T05:45:43+00:00")

    def test_subsequent_in_session_quote_still_books_at_unchanged_price(self):
        # Must NOT reject every post-capture quote: that would disable the bridge's designed subsequent-price path.
        c = Harness(with_policy(C0), pending_cover()).step(OBS, quote(), FETCH)
        self.assertEqual(c["exit_signal_ltp"], 2255.0)
        self.assertEqual(c["price_source"], "UPSTOX_BRIDGE")

    def test_late_recv_after_fetch_stamp_uses_latest_availability(self):
        late = "2026-10-22T11:16:40+05:30"                                   # recv later than the batch fetch stamp
        c = Harness(with_policy(C0), pending_cover()).step(OBS, quote(recv=late), FETCH)
        self.assertEqual(c["exit_signal_time"], "2026-10-22T05:46:40+00:00")

    def test_postclose_bridge_trade_refused_and_stays_pending(self):
        day = "2026-11-18"
        h = Harness(with_policy(C2), pending_cover(day), day)
        c = h.step("2026-11-18T10:23:58+00:00", quote(ltp=932.75, ltt="2026-11-18T15:54:01.227000+05:30",
                   recv="2026-11-18T15:54:01.967391+05:30"), "2026-11-18T10:24:11.624783+00:00")
        self.assertFalse(c["return_frozen"])
        self.assertIn("PENDING", c["lifecycle_status"])
        self.assertIn("OUTSIDE CONTINUOUS SESSION", c["bridge_rejection"])
        self.assertEqual(h.events(), [])

    def test_wrong_session_date_trade_refused(self):
        r = ep(quote(ltt="2026-10-21T15:20:00+05:30", recv="2026-10-21T15:20:01+05:30"),
               "2026-10-22T03:50:00+00:00", "2026-10-22T03:50:05+00:00", 10 ** 6)
        self.assertIsNone(r[0])
        self.assertIn("OUTSIDE CONTINUOUS SESSION", r[1])

    def test_unknown_trade_time_stays_unknown(self):
        bad = quote(ltt="not-a-time")
        r = ep(bad, OBS, FETCH)
        self.assertIsNone(r[0])
        self.assertIn("UNKNOWN", r[1])

    def test_eligible_price_session_guard_boundaries(self):
        ok = ep(quote(ltt="2026-11-18T15:29:59+05:30", recv="2026-11-18T15:30:00.5+05:30"),
                "2026-11-18T09:59:00+00:00", "2026-11-18T10:00:01+00:00")          # non-eligible stock: continuous to 15:30
        self.assertEqual(ok[0], 2255.0)
        at_close = ep(quote(ltt="2026-11-18T15:30:00+05:30"), "2026-11-18T09:59:00+00:00", "2026-11-18T10:00:01+00:00")
        self.assertIsNone(at_close[0])


class RowPhase(unittest.TestCase):
    def active(self, day="2026-11-18"):
        call = pending_cover(day)
        call.pop("exit_alert")
        call.update(lifecycle_status="ACTIVE")
        return call

    W_EXIT = {"SOMETHING": {"MANKIND": {"ltp": "2230", "15m vwap": "2240", "15m avg true range": "5"}}}
    W_STOP = {"SOMETHING": {"MANKIND": {"ltp": "2270", "15m vwap": "2240", "15m avg true range": "5"}}}   # short stop 2261.49

    def test_row_price_captured_after_close_stays_pending(self):
        c = Harness(with_policy(C2), self.active(), "2026-11-18").step("2026-11-18T10:00:39+00:00", None, None, self.W_EXIT)
        self.assertFalse(c["return_frozen"])
        self.assertIn("CONTINUOUS SESSION", c.get("price_rejection", ""))

    def test_row_price_in_session_unchanged_by_policy(self):
        obs = "2026-11-18T09:40:00+00:00"                                   # 15:10 IST: continuous for every stock
        on = Harness(with_policy(C2), self.active(), "2026-11-18").step(obs, None, None, self.W_STOP)
        off = Harness(C2, self.active(), "2026-11-18").step(obs, None, None, self.W_STOP)
        self.assertTrue(off["return_frozen"])
        strip = lambda c: {k: v for k, v in c.items() if k not in ("price_chronology", "price_phase")}
        self.assertEqual(strip(on), strip(off))
        self.assertEqual(on["price_phase"]["phase"], "CONTINUOUS")

    def test_row_in_auction_window_for_eligible_stock_stays_pending(self):
        # row at 15:16 IST; the bridge quote supplies the instrument key (eligible) but no newer trade
        h = Harness(with_policy(C2), self.active(), "2026-11-18")
        c = h.step("2026-11-18T09:46:00+00:00", quote(ltt="2026-11-18T15:15:30+05:30", recv="2026-11-18T15:15:31+05:30", key=ELIG),
                   "2026-11-18T09:46:05+00:00", self.W_STOP)
        self.assertFalse(c["return_frozen"])
        self.assertIn("CAS_TRANSITION", c["price_rejection"])

    def test_row_with_unknown_key_is_conservative_and_visible(self):
        c = Harness(with_policy(C2), self.active(), "2026-11-18").step("2026-11-18T09:46:00+00:00", None, None, self.W_STOP)
        self.assertFalse(c["return_frozen"])
        self.assertIn("eligibility UNKNOWN", c["price_rejection"])


class DatedInstrumentPhase(unittest.TestCase):
    """R1: the repository's dated CAS schedule (qtn/session.py) + dated eligibility snapshot, not fixed hours."""
    OBS_1118 = "2026-11-18T09:40:00+00:00"

    def at(self, hms, key, day="2026-11-18"):
        t = day + "T" + hms + "+05:30"
        return ep(quote(ltt=t, recv=t, key=key), day + "T09:40:00+00:00", t, 10 ** 6)

    def test_reviewer_case_eligible_stock_in_order_collection_refused(self):
        price, why = self.at("15:20:01", ELIG)
        self.assertIsNone(price)
        self.assertIn("CAS_ORDER_COLLECTION", why)

    def test_eligible_stock_boundaries_from_dated_schedule(self):
        self.assertEqual(self.at("15:14:59", ELIG)[0], 2255.0)
        self.assertIn("CAS_TRANSITION", self.at("15:15:00", ELIG)[1])

    def test_ineligible_stock_continuous_to_1530(self):
        self.assertEqual(self.at("15:20:01", PLAIN)[0], 2255.0)
        self.assertEqual(self.at("15:29:59", PLAIN)[0], 2255.0)
        self.assertIn("POST_CLOSE", self.at("15:30:00", PLAIN)[1])

    def test_unknown_eligibility_is_conservative_and_reported(self):
        import session_phase
        empty = Path(tempfile.mkdtemp())
        session_phase.set_source(phase_source(empty))
        try:
            price, why = self.at("15:20:01", PLAIN)
            self.assertIsNone(price)
            self.assertIn("eligibility UNKNOWN treated as auction-eligible", why)
            ok, prov = self.at("15:10:30", PLAIN)             # after the 15:10:00 capture
            self.assertEqual(ok, 2255.0)
            self.assertEqual(prov["phase_identity"]["eligibility"], "UNKNOWN")
        finally:
            session_phase.set_source(phase_source())

    def test_schedule_transition_2026_12_07(self):
        day = "2026-12-07"
        self.assertEqual(self.at("15:20:01", ELIG, day)[0], 2255.0)          # continuous to 15:30 from 7 Dec
        self.assertEqual(self.at("15:29:59", ELIG, day)[0], 2255.0)
        self.assertIn("CAS_UNVERIFIED_SUBPHASE", self.at("15:30:00", ELIG, day)[1])
        self.assertIn("CAS_ORDER_COLLECTION", self.at("15:20:01", ELIG, "2026-11-18")[1])   # before it: 15:15 CAS

    def test_weekend_refused(self):
        price, why = ep(quote(ltt="2026-11-21T11:00:00+05:30", recv="2026-11-21T11:00:01+05:30"),
                        "2026-11-21T05:29:00+00:00", "2026-11-21T05:30:02+00:00")
        self.assertIsNone(price)
        self.assertIn("NON_SESSION", why)

    def test_accepted_price_records_schedule_and_eligibility_identity(self):
        price, prov = self.at("15:14:59", ELIG)
        ident = prov["phase_identity"]
        self.assertEqual(prov["phase"], "CONTINUOUS")
        self.assertEqual(ident["eligibility"], True)
        self.assertEqual(ident["eligibility_master_sha256"], "fixture-master-2026-11-18")
        self.assertEqual(len(ident["schedule_sha256"]), 64)
        self.assertTrue(ident["eligibility_file_sha256"])

    def test_schedule_unavailable_refuses_visibly(self):
        import session_phase
        broken = session_phase.PhaseSource(native_root=Path(tempfile.mkdtemp()), data_dir=_TMP)
        session_phase.set_source(broken)
        try:
            price, why = self.at("11:00:00", PLAIN)
            self.assertIsNone(price)
            self.assertIn("PHASE SOURCE UNAVAILABLE", why)
        finally:
            session_phase.set_source(phase_source())

    def test_booking_field_not_event_key_is_the_exit_clock(self):
        # Review note 1: architecture_events.observed stays the capture-time key; consumers read the payload clock.
        h = Harness(with_policy(C0), pending_cover())
        c = h.step(OBS, quote(), FETCH)
        (ev_obs, kind), = h.events()
        payload = json.loads(h.db.execute("SELECT payload FROM architecture_events WHERE kind='EXIT'").fetchone()[0])
        self.assertEqual(ev_obs, OBS)
        self.assertEqual(payload["exit_signal_time"], FETCH)
        self.assertEqual(payload["exit_price_available_at"], FETCH)
        self.assertGreater(payload["exit_signal_time"], ev_obs)


class IdentityAndIdempotence(unittest.TestCase):
    def test_policy_absent_is_byte_identical_legacy(self):
        c = Harness(C0, pending_cover()).step(OBS, quote(), FETCH)
        self.assertEqual(c["exit_signal_time"], OBS)                         # legacy (audited) behaviour preserved
        for k in ("exit_capture_observed", "exit_price_available_at", "price_chronology", "bridge_rejection"):
            self.assertNotIn(k, c)
        self.assertNotIn("booked_capture", c["exit_alert"])

    def test_policy_not_yet_effective_is_legacy(self):
        c = Harness(with_policy(C0, effective_from_session="2026-11-19"), pending_cover()).step(OBS, quote(), FETCH)
        self.assertEqual(c["exit_signal_time"], OBS)
        self.assertNotIn("price_chronology", c)

    def test_rerun_same_capture_is_idempotent(self):
        h = Harness(with_policy(C0), pending_cover())
        first = h.step(OBS, quote(), FETCH)
        second = h.step(OBS, quote(), "2026-10-22T05:47:30+00:00")          # re-render later with a newer fetch
        stable = ("return_frozen", "exit_signal_time", "exit_signal_ltp", "exit_alert", "exit_capture_observed",
                  "exit_price_available_at", "price_source", "bridge_quote", "gain_since_entry_pct", "lifecycle_status")
        self.assertEqual({k: first.get(k) for k in stable}, {k: second.get(k) for k in stable})
        self.assertEqual(second["price_source"], "UPSTOX_BRIDGE")           # a frozen exit's provenance is never overwritten
        self.assertEqual(len(h.events()), 1)

    def test_legacy_frozen_price_source_overwrite_is_documented(self):
        # Pre-existing (policy absent) behaviour, kept for frozen history: a later render with no eligible bridge price
        # relabels price_source on an already-frozen exit. The audit artifact must read bridge_quote, not price_source alone.
        h = Harness(C0, pending_cover())
        h.step(OBS, quote(), FETCH)
        later = h.step(OBS, quote(), "2026-10-22T05:47:30+00:00")
        self.assertTrue(later["return_frozen"])
        self.assertEqual(later["price_source"], "NONE")
        self.assertIn("bridge_quote", later)

    def test_already_frozen_legacy_exit_never_restamped(self):
        frozen = pending_cover()
        frozen.update(return_frozen=True, exit_signal_time=OBS, exit_signal_ltp=2255.0, lifecycle_status="EXITED — EXIT ALERT X",
                      price_source="UPSTOX_BRIDGE")
        c = Harness(with_policy(C0), frozen).step("2026-10-22T05:50:00+00:00", quote(ltt="2026-10-22T11:19:59+05:30",
                                                  recv="2026-10-22T11:20:00+05:30"), "2026-10-22T05:50:05+00:00")
        self.assertEqual(c["exit_signal_time"], OBS)
        self.assertNotIn("exit_price_available_at", c)

    def test_per_version_fetch_times_each_stamp_their_own_availability(self):
        a = Harness(with_policy(C0), pending_cover()).step(OBS, quote(), FETCH)
        b = Harness(with_policy(C2), pending_cover()).step(OBS, quote(), "2026-10-22T05:46:44+00:00")
        self.assertEqual(a["exit_signal_time"], FETCH)
        self.assertEqual(b["exit_signal_time"], "2026-10-22T05:46:44+00:00")
        self.assertEqual(a["exit_signal_ltp"], b["exit_signal_ltp"])


class SnapshotValidation(unittest.TestCase):
    """Astra round-2 C1: a malformed/unreadable eligibility snapshot is UNKNOWN (conservative, visible), never a
    confirmed non-eligibility, and never an exception into the strategy loop. Read-only: nothing is regenerated."""
    T = "2026-11-18T15:20:01+05:30"

    def resolve(self, content=None, raw=None):
        from datetime import datetime
        import session_phase
        d = Path(tempfile.mkdtemp())
        (d / "session_eligibility").mkdir()
        f = d / "session_eligibility" / "2026-11-18.json"
        f.write_bytes(raw if raw is not None else json.dumps(content).encode())
        src = session_phase.PhaseSource(data_dir=d)
        ph, ident = src.phase(ELIG, datetime.fromisoformat(self.T))
        self.assertEqual(f.read_bytes(), raw if raw is not None else json.dumps(content).encode())   # never rewritten
        return ph, ident

    def assert_unknown(self, ph, ident, why):
        self.assertEqual(ident["eligibility"], "UNKNOWN")
        self.assertNotEqual(ph, "CONTINUOUS")                     # eligible-unknown at 15:20:01 -> auction phase
        self.assertIn(why, ident["eligibility_error"])

    def good(self, **over):
        d = {"as_of": "2026-11-18", "keys": [ELIG], "sha256": "m", "source": "fixture"}
        d.update(over)
        return d

    def test_valid_snapshot_still_resolves(self):
        ph, ident = self.resolve(self.good())
        self.assertIs(ident["eligibility"], True)
        self.assertEqual(ph, "CAS_ORDER_COLLECTION")
        self.assertNotIn("eligibility_error", ident)

    def test_reviewer_case_string_keys(self):
        self.assert_unknown(*self.resolve(self.good(keys="NSE_EQ|ELIG")), "keys")

    def test_dict_and_null_keys(self):
        self.assert_unknown(*self.resolve(self.good(keys={"NSE_EQ|ELIG": True})), "keys")
        self.assert_unknown(*self.resolve(self.good(keys=None)), "keys")

    def test_non_string_or_empty_key_elements(self):
        self.assert_unknown(*self.resolve(self.good(keys=[ELIG, 5])), "keys")
        self.assert_unknown(*self.resolve(self.good(keys=[ELIG, ""])), "keys")
        self.assert_unknown(*self.resolve(self.good(keys=[])), "keys")

    def test_invalid_top_level_and_json(self):
        self.assert_unknown(*self.resolve([ELIG]), "top-level")
        self.assert_unknown(*self.resolve(raw=b"{not json"), "unreadable")

    def test_malformed_provenance(self):
        self.assert_unknown(*self.resolve(self.good(sha256=None)), "sha256")
        self.assert_unknown(*self.resolve(self.good(sha256="")), "sha256")
        self.assert_unknown(*self.resolve({k: v for k, v in self.good().items() if k != "source"}), "source")

    def test_date_mismatch(self):
        self.assert_unknown(*self.resolve(self.good(as_of="2026-11-17")), "as_of")
        self.assert_unknown(*self.resolve(self.good(as_of=20261118)), "as_of")

    def test_read_failure(self):
        from datetime import datetime
        from unittest.mock import patch
        import session_phase
        d = Path(tempfile.mkdtemp())
        (d / "session_eligibility").mkdir()
        (d / "session_eligibility" / "2026-11-18.json").write_text(json.dumps(self.good()))
        src = session_phase.PhaseSource(data_dir=d)                # schedule loads first; then the snapshot read fails
        real = Path.read_bytes

        def failing(self_):
            if self_.name == "2026-11-18.json":
                raise OSError("fixture read failure")
            return real(self_)
        with patch.object(Path, "read_bytes", failing):
            ph, ident = src.phase(ELIG, datetime.fromisoformat(self.T))
        self.assert_unknown(ph, ident, "unreadable")

    def test_missing_snapshot_is_unknown_and_says_so(self):
        from datetime import datetime
        import session_phase
        src = session_phase.PhaseSource(data_dir=Path(tempfile.mkdtemp()))
        ph, ident = src.phase(ELIG, datetime.fromisoformat(self.T))
        self.assert_unknown(ph, ident, "no snapshot")

    def test_invalid_snapshot_refuses_bridge_price_without_raising(self):
        import session_phase
        bad = Path(tempfile.mkdtemp())
        (bad / "session_eligibility").mkdir()
        (bad / "session_eligibility" / "2026-11-18.json").write_text(json.dumps(self.good(keys="NSE_EQ|ELIG")))
        session_phase.set_source(phase_source(bad))
        try:
            price, why = ep(quote(ltt=self.T, recv=self.T, key=ELIG), "2026-11-18T09:40:00+00:00", self.T, 10 ** 6)
            self.assertIsNone(price)
            self.assertIn("eligibility UNKNOWN", why)
        finally:
            session_phase.set_source(phase_source())


if __name__ == "__main__":
    unittest.main()
