"""Cash-equity session awareness (lifecycle_fixes.session_phases = NSE_CASH_CAS_V1).

NSE cash stocks with derivatives stop continuous trading at 15:15 and settle in a closing auction (NSE press release,
3 Aug 2026; revised to 15:30-15:40 from 7 Dec 2026). A feed quote stamped inside the auction (on 4 Nov every
auction-stock time exit used a quote with ltt 15:20:00 carrying the stale 15:14 price) is not a continuous trade
and must never price a paper exit or entry. Rulesets without the fix keep their frozen behaviour.
"""
import copy
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import rules as R  # noqa: E402
from qtn import session as S  # noqa: E402
from qtn.bars import Bar  # noqa: E402
from qtn.engine import StrategyRunner  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST  # noqa: E402
from tests.test_engine import MAIN, inject  # noqa: E402
from tests.test_lifecycle_fixes import FIXED  # noqa: E402
from tests.test_review_p1 import D, at, open_long, q, short_snap  # noqa: E402


# Test isolation (20 Nov): these fixture desks simulate past sessions but load the sizing policy against the real
# clock from the checkout's live data/ folder. From the policy's effective date that turned every fixture entry into
# a sizing reservation. Keep these legacy-quantity fixtures independent of the operator's live policy file.
from unittest.mock import patch as _patch_policy  # noqa: E402
_NO_LIVE_SIZING_POLICY = _patch_policy('qtn.paper_quantity.load_policy', return_value=None)


def setUpModule():
    _NO_LIVE_SIZING_POLICY.start()


def tearDownModule():
    _NO_LIVE_SIZING_POLICY.stop()

CAS_FIX = {"session_phases": "NSE_CASH_CAS_V1", "auction_eligible_exit_ist": "15:00", "short_exit_ist": "14:57"}


def t(y, mo, d, h, m, s=0):
    return datetime(y, mo, d, h, m, s, tzinfo=IST)


def with_fix(rs=FIXED, **over):
    out = copy.deepcopy(rs)
    out.setdefault("lifecycle_fixes", {}).update(dict(CAS_FIX, **over))
    return out


def runner(rs, eligible=("NSE_EQ|A", "NSE_EQ|B")):
    r = StrategyRunner(rs, Ledger(":memory:"), D, 100, known_fields())
    r.session_cal = S.SessionCalendar(S.Eligibility(D, set(eligible), "test", "0" * 64))
    return r


def open_short(r, B=None):
    B = B or at(11, 0)
    inject(r, "BBB", B, ("RISK-OFF / LONG EXIT STATE", "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR"))
    r.evaluate_bucket("BBB", "NSE_EQ|B", B, short_snap(), q(95.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
    (p,) = r.finalize_boundary(B, "x")
    return p


class Phases(unittest.TestCase):
    def test_auction_stock_phases_from_3_aug_2026(self):
        ph = lambda h, m: S.phase(t(2026, 11, 4, h, m), True)
        self.assertEqual(ph(9, 10), S.PRE_OPEN)
        self.assertEqual(ph(15, 14), S.CONTINUOUS)
        self.assertEqual(ph(15, 15), S.CAS_TRANSITION)
        self.assertEqual(ph(15, 22), S.CAS_ORDER_COLLECTION)
        self.assertEqual(ph(15, 29), S.CAS_RANDOM_CLOSURE)
        self.assertEqual(ph(15, 32), S.CAS_MATCHING)
        self.assertEqual(ph(15, 36), S.POST_CLOSE)

    def test_cash_only_stock_trades_continuously_to_15_30(self):
        self.assertEqual(S.phase(t(2026, 11, 4, 15, 22), False), S.CONTINUOUS)
        self.assertEqual(S.phase(t(2026, 11, 4, 15, 30), False), S.POST_CLOSE)

    def test_schedule_is_effective_dated(self):
        self.assertEqual(S.phase(t(2026, 8, 2, 15, 22), True), S.CONTINUOUS)        # before CAS existed
        self.assertEqual(S.phase(t(2026, 12, 7, 15, 20), True), S.CONTINUOUS)       # revised: continuous to 15:30
        self.assertEqual(S.phase(t(2026, 12, 7, 15, 35), True), S.CAS_UNVERIFIED_SUBPHASE)
        self.assertEqual(S.phase(t(2026, 12, 7, 15, 41), True), S.POST_CLOSE)

    def test_unknown_eligibility_is_treated_as_auction_and_flagged(self):
        self.assertEqual(S.phase(t(2026, 11, 4, 15, 16), None), S.CAS_TRANSITION)
        cal = S.SessionCalendar(S.Eligibility(date(2026, 11, 4), {"K"}, "test", "0" * 64))
        self.assertEqual(cal.eligibility("K", date(2026, 11, 4)), True)
        self.assertEqual(cal.eligibility("X", date(2026, 11, 4)), False)
        self.assertIsNone(cal.eligibility("K", date(2026, 11, 5)))                  # a snapshot is valid for its date only
        self.assertIsNone(S.SessionCalendar(None).eligibility("K", date(2026, 11, 4)))

    def test_eligibility_from_instrument_master_records(self):
        recs = [{"segment": "NSE_FO", "instrument_type": "FUT", "underlying_key": "NSE_EQ|X"},
                {"segment": "NSE_FO", "instrument_type": "CE", "underlying_key": "NSE_EQ|Y"},
                {"segment": "NSE_EQ", "instrument_type": "EQ", "instrument_key": "NSE_EQ|Z"}]
        e = S.Eligibility.from_instrument_master(recs, date(2026, 11, 4), "file", "f" * 64)
        self.assertEqual(e.keys, {"NSE_EQ|X"})
        self.assertEqual(e.sha256, "f" * 64)


class Validation(unittest.TestCase):
    def test_fix_values_validated(self):
        R.validate_ruleset(with_fix(), known_fields())
        for k, v in (("session_phases", "ANY"), ("auction_eligible_exit_ist", "15:14"), ("short_exit_ist", "15:20")):
            with self.assertRaises(R.RuleSchemaError):
                R.validate_ruleset(with_fix(**{k: v}), known_fields())


class EngineWithFix(unittest.TestCase):
    def test_pre_auction_deadline_exits_on_a_continuous_trade(self):
        r = runner(with_fix())
        open_long(r)
        (p,) = r.positions.values()
        r.time_exit(at(14, 59), {}, at(14, 59, 2), "x")
        self.assertEqual(p["paper_state"], "OPEN")
        B = at(15, 0)
        r.time_exit(B, {"NSE_EQ|A": q(106.0, B + timedelta(seconds=2))}, B + timedelta(seconds=3), "x")
        self.assertEqual(p["paper_state"], "EXITED")
        self.assertEqual(p["exit_reason"], "TIME EXIT 15:00 (PRE-AUCTION)")
        self.assertEqual(p["exit_price"], 106.0)

    def test_auction_placeholder_quote_never_prices_an_exit(self):
        r = runner(with_fix())
        open_long(r)
        (p,) = r.positions.values()
        B = at(15, 0)
        r.time_exit(B, {}, B + timedelta(seconds=3), "x")              # no trade at/after the deadline yet
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        stale = q(105.5, at(15, 20, 1), ltt=at(15, 20, 0))             # the 4 Nov pattern: ltt 15:20:00, stale price
        r.on_quote("AAA", stale, [], "x", 90)
        r.time_exit(at(15, 20), {"NSE_EQ|A": stale}, at(15, 20, 2), "x")
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")       # pending, never a fabricated fill
        self.assertFalse(p["return_frozen"])
        self.assertEqual(p["session_exception"], "NO_CONTINUOUS_TRADING:CAS_ORDER_COLLECTION")

    def test_auction_quote_does_not_trigger_a_stop(self):
        r = runner(with_fix(auction_eligible_exit_ist="15:10"))
        open_long(r)
        (p,) = r.positions.values()
        below = p["trailing_stop"] - 1.0
        r.on_quote("AAA", q(below, at(15, 16, 5), ltt=at(15, 16, 0)), [], "x", 90)
        self.assertEqual(p["paper_state"], "OPEN")

    def test_auction_bars_are_not_stop_evidence(self):
        r = runner(with_fix(auction_eligible_exit_ist="15:10"))
        open_long(r)
        (p,) = r.positions.values()
        lo = p["trailing_stop"] - 1.0
        auction = Bar(at(15, 29), 1, 105.0, 105.0, lo, lo, 1000000)   # vendor auction candle
        r.on_bars("AAA", [auction], at(15, 30), "x")
        self.assertEqual(p["paper_state"], "OPEN")

    def test_cash_only_stock_keeps_the_strategy_time_exit(self):
        r = runner(with_fix(), eligible=())                            # AAA is not auction-eligible today
        open_long(r)
        (p,) = r.positions.values()
        r.time_exit(at(15, 0), {"NSE_EQ|A": q(106.0, at(15, 0, 2))}, at(15, 0, 3), "x")
        self.assertEqual(p["paper_state"], "OPEN")
        B = at(15, 20)
        r.time_exit(B, {"NSE_EQ|A": q(106.5, B + timedelta(seconds=2))}, B + timedelta(seconds=3), "x")
        self.assertEqual(p["exit_reason"], "TIME EXIT 15:20")

    def test_unknown_eligibility_uses_the_pre_auction_deadline(self):
        r = runner(with_fix())
        r.session_cal = S.SessionCalendar(None)
        open_long(r)
        (p,) = r.positions.values()
        B = at(15, 0)
        r.time_exit(B, {"NSE_EQ|A": q(106.0, B + timedelta(seconds=2))}, B + timedelta(seconds=3), "x")
        self.assertEqual(p["exit_reason"], "TIME EXIT 15:00 (PRE-AUCTION)")
        self.assertEqual(p["session_eligibility"], "UNKNOWN")

    def test_short_deadline_14_57_only_for_shorts(self):
        r = runner(with_fix())
        open_long(r)
        p = open_short(r)
        long_p = next(x for x in r.positions.values() if x["side"] == "long")
        B = at(14, 57)
        quotes = {"NSE_EQ|B": q(94.0, B + timedelta(seconds=1)), "NSE_EQ|A": q(106.0, B + timedelta(seconds=1))}
        r.time_exit(B, quotes, B + timedelta(seconds=2), "x")
        self.assertEqual(p["exit_reason"], "SHORT EXIT 14:57")
        self.assertEqual(long_p["paper_state"], "OPEN")

    def test_no_entry_priced_by_an_auction_quote(self):
        r = runner(with_fix())
        B = at(15, 15)
        rs_entry = r.rs["entry"]
        r.rs["entry"] = dict(rs_entry, last_new_entry_ist="15:25")
        inject(r, "AAA", B, ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR"))
        from tests.test_engine import long_snap
        rows = r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), q(105.0, B + timedelta(seconds=3)), True,
                                 B + timedelta(seconds=4))
        self.assertEqual(r.finalize_boundary(B, "x"), [])
        self.assertTrue(any("NO_CONTINUOUS_TRADING" in str(row) for row in rows), rows)


class EligibilityValidation(unittest.TestCase):
    def _master(self, tmp, records):
        import json
        import os
        p = Path(tmp) / "instruments_NSE.json"
        p.write_text(json.dumps(records))
        ts = datetime(D.year, D.month, D.day, 8, 0, tzinfo=IST).timestamp()
        os.utime(p, (ts, ts))

    def test_invalid_schema_or_thin_derivatives_universe_is_unknown_not_no_auction(self):
        import tempfile
        cases = [{"not": "a list"},
                 [{"segment": "NSE_FO", "instrument_type": "FUT", "underlying_key": "NSE_EQ|%d" % i} for i in range(10)],
                 [{"segment": "NSE_EQ", "instrument_key": "NSE_EQ|%d" % i} for i in range(500)]]
        for recs in cases:
            with tempfile.TemporaryDirectory() as tmp:
                self._master(tmp, recs)
                self.assertIsNone(S.load_dated_eligibility(tmp, D))          # UNKNOWN -> conservative deadline
                self.assertFalse((Path(tmp) / "session_eligibility").exists())   # nothing frozen

    def test_frozen_file_records_provenance(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self._master(tmp, [{"segment": "NSE_FO", "instrument_type": "FUT", "underlying_key": "NSE_EQ|%d" % i}
                               for i in range(S.MIN_FUT_UNDERLYINGS)])
            e = S.load_dated_eligibility(tmp, D)
            self.assertEqual(len(e.keys), S.MIN_FUT_UNDERLYINGS)
            f = json.loads((Path(tmp) / "session_eligibility" / ("%s.json" % D)).read_text())
            self.assertIn("file mtime", f["provenance"])
            self.assertEqual(f["n_underlyings"], S.MIN_FUT_UNDERLYINGS)


class DatedEligibilityFile(unittest.TestCase):
    def _master(self, d, mtime_day):
        import json, os, time
        f = Path(d) / "instruments_NSE.json"
        f.write_text(json.dumps([{"segment": "NSE_FO", "instrument_type": "FUT", "underlying_key": "NSE_EQ|X%03d" % i}
                                 for i in range(S.MIN_FUT_UNDERLYINGS)]))
        ts = time.mktime(datetime(mtime_day.year, mtime_day.month, mtime_day.day, 8, 0).timetuple())
        os.utime(f, (ts, ts))
        return f

    def test_same_day_master_is_frozen_with_checksum_and_reused(self):
        import json, tempfile
        with tempfile.TemporaryDirectory() as d:
            self._master(d, date(2026, 11, 5))
            e = S.load_dated_eligibility(Path(d), date(2026, 11, 5))
            names = {"NSE_EQ|X%03d" % i for i in range(S.MIN_FUT_UNDERLYINGS)}
            self.assertEqual(e.keys, names)
            frozen = Path(d) / "session_eligibility" / "2026-11-05.json"
            self.assertTrue(frozen.exists())
            self.assertEqual(json.loads(frozen.read_text())["sha256"], e.sha256)
            (Path(d) / "instruments_NSE.json").write_text("[]")      # a later, replaced master is NOT substituted
            self.assertEqual(S.load_dated_eligibility(Path(d), date(2026, 11, 5)).keys, names)

    def test_master_from_another_day_gives_unknown(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self._master(d, date(2026, 11, 4))
            self.assertIsNone(S.load_dated_eligibility(Path(d), date(2026, 11, 5)))


class FrozenWithoutFix(unittest.TestCase):
    def test_main_still_books_the_15_20_placeholder_quote(self):
        # characterisation of the frozen semantics (Main is not changed by this fix)
        r = runner(MAIN)
        open_long(r)
        (p,) = r.positions.values()
        stale = q(105.5, at(15, 20, 1), ltt=at(15, 20, 0))
        r.time_exit(at(15, 20), {"NSE_EQ|A": stale}, at(15, 20, 2), "x")
        self.assertEqual(p["exit_reason"], "TIME EXIT 15:20")
        self.assertEqual(p["exit_price"], 105.5)
        self.assertNotIn("session_exception", p)


if __name__ == "__main__":
    unittest.main()


class StagedCandidate(unittest.TestCase):
    def test_staged_copy_differs_only_by_identity_and_the_fix(self):
        import json
        parent = json.loads((ROOT / "rules/staging/native_v1_0_1_sym.json").read_text())
        cand = json.loads((ROOT / "rules/staging/native_v1_0_1_sym_cas.json").read_text())
        R.validate_ruleset(cand, known_fields())
        diff = {k for k in set(parent) | set(cand) if parent.get(k) != cand.get(k)}
        self.assertEqual(diff, {"ruleset_id", "version", "description", "parent", "changes_from_parent",
                                "lifecycle_fixes"})
        extra = {k: v for k, v in cand["lifecycle_fixes"].items() if parent["lifecycle_fixes"].get(k) != v}
        self.assertEqual(extra, CAS_FIX)

    def test_activation_state_of_the_repository_is_valid(self):
        # staged-only today; after an approved activation the challengers copy must be byte-identical to staging
        self.assertIn(activation_state(ROOT / "rules", "native_v1_0_1_sym_cas.json"), ("STAGED", "ACTIVE"))

    def test_activation_states(self):
        import tempfile
        src = (ROOT / "rules/staging/native_v1_0_1_sym_cas.json").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            rules = Path(tmp)
            (rules / "staging").mkdir()
            (rules / "challengers").mkdir()
            (rules / "staging" / "x.json").write_bytes(src)
            self.assertEqual(activation_state(rules, "x.json"), "STAGED")
            (rules / "challengers" / "x.json").write_bytes(src)
            self.assertEqual(activation_state(rules, "x.json"), "ACTIVE")
            (rules / "challengers" / "x.json").write_bytes(src.replace(b'"15:00"', b'"15:10"'))
            self.assertEqual(activation_state(rules, "x.json"), "INVALID: active copy differs from staging")
            (rules / "staging" / "x.json").unlink()
            self.assertEqual(activation_state(rules, "x.json"), "INVALID: active without a staged original")


def activation_state(rules_dir, name):
    """STAGED (not loaded) / ACTIVE (owner copied it unchanged into the auto-loaded folder) / INVALID: ..."""
    staged, active = rules_dir / "staging" / name, rules_dir / "challengers" / name
    if not active.exists():
        return "STAGED" if staged.exists() else "INVALID: missing"
    if not staged.exists():
        return "INVALID: active without a staged original"
    return "ACTIVE" if active.read_bytes() == staged.read_bytes() else "INVALID: active copy differs from staging"


class RollbackDrill(unittest.TestCase):
    """Deactivating the challenger (moving its file back to staging) with an OPEN and an EXIT PENDING position: the
    positions are recovered by a monitor-only runner from the stored ruleset snapshot and keep session protection."""
    def test_open_and_pending_positions_keep_session_protection_after_deactivation(self):
        from qtn import fixture
        from qtn.config import Config
        from qtn.desk import Desk
        from tests.test_engine import long_snap
        import json
        FAMS = ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR")
        SHADOW = json.loads((ROOT / "rules" / "native_v1_shadow.json").read_text())
        cas = with_fix()
        L = Ledger(":memory:")
        members = fixture.fixture_members()
        m0, m1 = members[0], members[1]
        cal = S.SessionCalendar(S.Eligibility(D, {m0["instrument_key"]}, "test", "0" * 64))   # m1: no auction
        d0 = Desk(Config({"HOME": "/tmp"}), L, members, [MAIN, SHADOW, cas], D, "fixture", known_fields())
        d0.set_session_calendar(cal)
        r = d0.runners[2]
        B = at(10, 0)
        for m in (m0, m1):
            inject(r, m["symbol"], B, FAMS)
            r.evaluate_bucket(m["symbol"], m["instrument_key"], B, long_snap(),
                              q(105.0, B + timedelta(seconds=3)), True, B + timedelta(seconds=4))
        opened = r.finalize_boundary(B, "x")
        self.assertEqual(len(opened), 2)
        r.time_exit(at(15, 0), {}, at(15, 0, 3), "x")                 # m0 pre-auction deadline, no trade yet
        by = {p["symbol"]: p for p in r.positions.values()}
        self.assertEqual(by[m0["symbol"]]["paper_state"], "EXIT PENDING QUOTE")
        self.assertEqual(by[m1["symbol"]]["paper_state"], "OPEN")
        # deactivation: the next app session loads Main + Shadow only
        d1 = Desk(Config({"HOME": "/tmp"}), L, members, [MAIN, SHADOW], D, "fixture", known_fields())
        (mon,) = [x for x in d1.runners if x.monitor_only]
        self.assertEqual(mon.hash, r.hash)
        self.assertTrue(mon.cas)                                      # app.build_desk installs the calendar for it
        d1.set_session_calendar(cal)
        by = {p["symbol"]: p for p in mon.positions.values()}
        self.assertEqual(by[m0["symbol"]]["paper_state"], "EXIT PENDING QUOTE")
        stale = q(105.5, at(15, 20, 1), ltt=at(15, 20, 0))               # auction placeholder
        mon.on_quote(m0["symbol"], stale, [], "x", 90)
        self.assertFalse(by[m0["symbol"]]["return_frozen"])            # still never an auction-placeholder fill
        self.assertEqual(by[m0["symbol"]]["session_exception"], "NO_CONTINUOUS_TRADING:CAS_ORDER_COLLECTION")
        B = at(15, 20)
        mon.time_exit(B, {m1["instrument_key"]: q(106.0, B + timedelta(seconds=2))}, B + timedelta(seconds=3), "x")
        self.assertEqual(by[m1["symbol"]]["exit_reason"], "TIME EXIT 15:20")   # non-auction stock: continuous to 15:30
        self.assertEqual(by[m1["symbol"]]["exit_price"], 106.0)
