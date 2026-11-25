"""Regression tests for the 9 Nov 2026 MAST runner timing defect (RUNNER_POLICY mast-runner-2).

Reconstruction of 9 Nov: the runner child started 09:08:56 and refreshed ~1,279 weekly series inside the cycle; the
900-requests/30-min limiter made that take ~32 min. No quote was evaluated meanwhile, and the cycle's 09:08:56
timestamp made current 09:4x quotes look FUTURE_QUOTE, so entries and exits happened at 09:43.

The scenario tests drive run_cycle with an injected clock that advances 30 s per cycle and a fake weekly refresh
that "takes" a fixed amount of wall time. On the pre-fix code the refresh runs inline on the runner thread (the
fake advances the clock itself), which reproduces the defect. Every scenario test here fails on dev 131ee2d and
passes with the fix. No network, no real ledger, no operational folder: everything lives in a temp directory.
"""
import gzip
import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from qtn import mast_core as mc
from qtn import mast_weekly as mw

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "rules" / "staging_mast_weekly" / "mast_weekly_only_v1.json").read_text())
B, N, U = mc.BULL, mc.NEUTRAL, mc.BEAR
WEEKS = ["2026-09-21", "2026-09-28", "2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26", "2026-11-02"]
# Per-symbol completed-week states. PEX: long since the 19 Oct cross, NEUTRAL in week 2 Nov -> exit on Mon 9 Nov.
# NEW: fresh BULL cross in week 2 Nov -> pending long for Mon 9 Nov (only known once the refresh publishes it).
STATES = {"PEX": [U, U, N, N, B, B, N], "NEW": [U, U, N, N, N, N, B], "OTH": [U, U, U, U, U, U, U]}
MARK = {"PEX": 101.0, "NEW": 202.0, "OTH": 303.0}            # bar close identifies the symbol to the fake states


def ist(s):
    return datetime.fromisoformat(s).replace(tzinfo=mc.IST)


class FakeClock:
    def __init__(self, t):
        self.t, self.lock = t, threading.Lock()

    def __call__(self):
        with self.lock:
            return self.t

    def advance(self, s):
        with self.lock:
            self.t += timedelta(seconds=s)


def bars(sym, through):
    return [{"week_start": w, "open": MARK[sym], "high": MARK[sym] + 1, "low": MARK[sym] - 1, "close": MARK[sym],
             "volume": 1000} for w in WEEKS if w <= through]


def fake_weekly_states(bars_, cfg):
    sym = [s for s, m in MARK.items() if bars_ and bars_[-1]["close"] == m][0]
    out = []
    for b_ in bars_:
        st = STATES[sym][WEEKS.index(str(b_["week_start"])[:10])]
        out.append({"week_start": str(b_["week_start"])[:10], "state": st, "close": MARK[sym], "ma": 1.0, "st": 1.0,
                    "direction": -1, "reason": None, "flags": []})
    return out


def publish(d, now, through):
    """Write the cache and state file the way refresh_states does (temp file + rename)."""
    raw = {s: bars(s, w) for s, w in through.items()}
    tmp = d / "weekly_bars_latest.json.tmp"
    with gzip.open(tmp, "wt") as f:
        json.dump({"as_of": now.isoformat(), "bars": raw, "fetch": {}}, f)
    tmp.replace(d / "weekly_bars_latest.json.gz")
    meta = {"strategy": CFG["id"], "config_hash": mc.config_hash(CFG), "as_of": now.isoformat(), "holidays": [],
            "states": {s: {"state": STATES[s][WEEKS.index(w)]} for s, w in through.items()},
            "fetch": {s: {"status": "OK", "fetched_for_week": w} for s, w in through.items()},
            "stale_symbols": sorted(s for s, w in through.items() if w < "2026-11-02")}
    tmp = d / "states_latest.tmp"
    tmp.write_text(json.dumps(meta))
    tmp.replace(d / "states_latest.json")


class SlowRefresh:
    """Stands in for refresh_states. Each symbol "takes" per_symbol_s of wall time. Inline on the runner thread
    (pre-fix behaviour) it advances the clock itself; in a worker thread it waits for the runner's clock."""

    def __init__(self, clock, d, through, per_symbol_s=16 * 60, fail_after=None):
        self.clock, self.d, self.through, self.per = clock, d, dict(through), per_symbol_s
        self.calls, self.fail_after, self.published = [], fail_after, []

    def __call__(self, cfg, now=None, symbols=None, ledger=False, **kw):
        syms = sorted(symbols) if symbols is not None else sorted(STATES)
        self.calls.append(list(syms))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise OSError("network down (simulated)")
        start, wait_s = self.clock(), self.per * len(syms)
        if threading.current_thread() is threading.main_thread():
            self.clock.advance(wait_s)
        else:
            deadline = time.monotonic() + 20
            while self.clock() < start + timedelta(seconds=wait_s) and time.monotonic() < deadline:
                time.sleep(0.001)
        for s in syms:
            self.through[s] = "2026-11-02"
        publish(self.d, self.clock(), self.through)
        self.published.append((self.clock(), list(syms)))
        return {"states": {s: {} for s in syms}, "stale_symbols": [], "fetch_errors": {}, "holidays": []}


def quotes_at(clock, price=None):
    """Bridge quotes stamped at the current clock during the session; yesterday's close before 09:15."""
    def fetch(symbols, base=None):
        t = clock()
        ltt = t if t.time() >= mc.SESSION_OPEN else ist("2026-11-06T15:29:59")
        return {s: {"status": "OK", "ltp": price or MARK[s], "ltt": ltt.isoformat()} for s in symbols}
    return fetch


class ScenarioBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.p = [mock.patch.object(mc, "weekly_states", side_effect=fake_weekly_states),
                  mock.patch.object(mw, "write_view", return_value=None),
                  mock.patch.object(mw, "state_dir", return_value=self.d)]
        for x in self.p:
            x.start()
        # Ledger history: PEX entered 26 Oct; over the weekend its 2 Nov week (already cached) failed -> EXIT_PENDING.
        publish(self.d, ist("2026-10-26T08:00:00"), {"PEX": "2026-11-02", "NEW": "2026-10-26"})
        self.book = mw.open_book(CFG, [], self.d)
        mw.ingest_pending(CFG, self.book, ist("2026-10-26T08:00:00"), self.d)
        self.book.on_quote("PEX", {"ltp": 100.0, "ltt": "2026-10-26T09:15:05+05:30"}, ist("2026-10-26T09:15:10"))
        mw.ingest_pending(CFG, self.book, ist("2026-11-09T07:00:00"), self.d)
        assert [p["state"] for p in self.book.positions()] == ["EXIT_PENDING"]
        self.clock = FakeClock(ist("2026-11-09T09:08:56"))
        self.refresh = SlowRefresh(self.clock, self.d, {"PEX": "2026-11-02", "NEW": "2026-10-26"})

    def tearDown(self):
        for x in reversed(self.p):
            x.stop()
        try:
            self.book.db.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def drive(self, until, ctx, fetch=None):
        hs = []
        with mock.patch.object(mw, "refresh_states", self.refresh), \
                mock.patch.object(mw, "fetch_quotes", fetch or quotes_at(self.clock)):
            while self.clock() < until:
                self.book, h = mw.run_cycle(CFG, self.book, self.clock(), ctx)
                hs.append(h)
                self.clock.advance(30)
                time.sleep(0.002)
            w = ctx.get("worker")
            if w is not None and getattr(w, "thread", None) is not None:
                w.thread.join(5)
        return hs

    def ctx(self, **kw):
        return dict({"d": self.d, "clock": self.clock, "retry_s": 1800, "client_factory": lambda: object()}, **kw)

    def pos(self, sym):
        return [p for p in self.book.positions() if p["symbol"] == sym][0]


class Scenario(ScenarioBase):
    # refresh spanning the market open + pending-exit priority: monitoring is not blocked by the refresh
    def test_pending_exit_fills_at_open_while_refresh_runs(self):
        self.drive(ist("2026-11-09T09:50:00"), self.ctx())
        p = self.pos("PEX")
        self.assertEqual(p["state"], "EXITED")
        self.assertLessEqual(mc._as_ist(p["exit_quote_time"]), ist("2026-11-09T09:16:00"))   # pre-fix: 09:41:26
        self.assertGreaterEqual(mc._as_ist(p["exit_quote_time"]), ist("2026-11-09T09:15:00"))

    # stale clock: an entry's observation time can never precede the publication it came from
    def test_signal_observed_no_earlier_than_publication(self):
        self.drive(ist("2026-11-09T09:50:00"), self.ctx())
        published_at = self.refresh.published[-1][0]
        sig = [s for s in self.book.signals() if s["symbol"] == "NEW"][0]
        self.assertGreaterEqual(mc._as_ist(sig["first_observed"]), published_at)            # pre-fix: 09:08:56
        p = self.pos("NEW")
        self.assertGreaterEqual(mc._as_ist(p["entry_quote_time"]), mc._as_ist(sig["first_observed"]))
        self.assertGreaterEqual(mc._as_ist(p["decision_time"]), mc._as_ist(p["entry_quote_time"]))

    # current quotes are never misread as future quotes after a slow step
    def test_no_future_quote_rejections(self):
        hs = self.drive(ist("2026-11-09T09:50:00"), self.ctx())
        future = [h["at"] for h in hs if "FUTURE_QUOTE" in json.dumps(h.get("result") or {})]
        self.assertEqual(future, [])                                                     # pre-fix: the 09:08:56 cycle
        self.assertTrue(all(h.get("quotes_decided_at") for h in hs if h.get("quotes")))

    # held symbols are refreshed (and published) before everything else
    def test_held_symbols_published_first(self):
        self.refresh.through["PEX"] = "2026-10-26"                                       # PEX also needs the new week
        publish(self.d, ist("2026-11-09T07:00:00"), self.refresh.through)
        self.drive(ist("2026-11-09T10:30:00"), self.ctx(chunk=1))
        self.assertEqual(self.refresh.calls[:2], [["PEX"], ["NEW"]])

    # incomplete refresh + network failure: the published chunk stays, the error is reported, quotes continue
    def test_failed_refresh_degrades_but_quotes_continue(self):
        self.refresh.through["PEX"] = "2026-10-26"
        publish(self.d, ist("2026-11-09T07:00:00"), self.refresh.through)
        self.refresh.fail_after = 1                                                      # 2nd chunk: network down
        hs = self.drive(ist("2026-11-09T09:50:00"), self.ctx(chunk=1))
        self.assertEqual([s for _, s in self.refresh.published], [["PEX"]])
        self.assertTrue(any("network down" in json.dumps(h["errors"]) for h in hs))
        self.assertEqual(mw.refresh_targets(self.clock(), self.d), ["NEW"])               # only the remainder
        self.assertTrue(any(h.get("quotes") for h in hs[-3:]))                           # quote stage still running

    # a quote fetch failure while the worker runs does not stop the refresh; the exit happens next cycle
    def test_quote_failure_is_isolated(self):
        n = {"i": 0}
        good = quotes_at(self.clock)

        def flaky(symbols, base=None):
            n["i"] += 1
            if self.clock() < ist("2026-11-09T09:16:00"):
                raise OSError("bridge unreachable")
            return good(symbols)
        hs = self.drive(ist("2026-11-09T09:50:00"), self.ctx(), fetch=flaky)
        self.assertTrue(any("quotes" in h["errors"] for h in hs))
        self.assertEqual(self.pos("PEX")["state"], "EXITED")
        self.assertEqual(self.pos("NEW")["state"], "OPEN")

    # restart recovery + duplicate prevention: a new runner process resumes, never duplicates signals/positions
    def test_restart_resumes_without_duplicates(self):
        self.drive(ist("2026-11-09T09:50:00"), self.ctx())
        self.book.db.close()
        self.book = mw.open_book(CFG, [], self.d)                                        # "restarted" runner
        self.drive(ist("2026-11-09T10:10:00"), self.ctx())                               # fresh ctx: re-ingests cache
        self.assertEqual(len([s for s in self.book.signals() if s["symbol"] == "NEW"]), 1)
        self.assertEqual(len([p for p in self.book.positions() if p["symbol"] == "NEW"]), 1)
        self.assertEqual(len(self.refresh.calls), 1)                                     # nothing left to refetch


class SnapshotConsistency(ScenarioBase):
    """Astra review of 9ecc810: the observation clock was read before the cache was opened, so a publication landing
    in between could be ingested with an earlier observation time; and cache/state files carried no shared id."""

    def test_observation_not_backdated_by_concurrent_publication(self):
        self.clock = FakeClock(ist("2026-11-09T09:15:00"))
        real, fired = mw._load_json_gz, []

        def publish_during_read(path):
            if not fired:                                    # a refresh lands while the runner opens the cache
                fired.append(1)
                self.clock.advance(10)                       # publication at 09:15:10
                publish(self.d, self.clock(), {"PEX": "2026-11-02", "NEW": "2026-11-02"})
            return real(path)
        ctx = self.ctx(ingested_files=("stale", "stale"))
        with mock.patch.object(mw, "_load_json_gz", publish_during_read), \
                mock.patch.object(mw, "refresh_targets", return_value=[]), \
                mock.patch.object(mw, "fetch_quotes", return_value={}):
            self.book, h = mw.run_cycle(CFG, self.book, self.clock(), ctx)
        sig = [s for s in self.book.signals() if s["symbol"] == "NEW"][0]
        self.assertGreaterEqual(mc._as_ist(sig["first_observed"]), ist("2026-11-09T09:15:10"))   # 9ecc810: 09:15:00

    def test_mismatched_publication_is_not_ingested(self):
        publish(self.d, ist("2026-11-09T09:10:00"), {"PEX": "2026-11-02", "NEW": "2026-11-02"})
        cache = mw._load_json_gz(self.d / "weekly_bars_latest.json.gz")
        with gzip.open(self.d / "weekly_bars_latest.json.gz", "wt") as f:
            json.dump(dict(cache, publication_id="A"), f)
        meta = json.loads((self.d / "states_latest.json").read_text())
        (self.d / "states_latest.json").write_text(json.dumps(dict(meta, publication_id="B")))
        ctx = self.ctx(sleep=lambda s: None)
        with mock.patch.object(mw, "refresh_targets", return_value=[]), \
                mock.patch.object(mw, "fetch_quotes", return_value={}):
            self.book, h = mw.run_cycle(CFG, self.book, self.clock(), ctx)
            self.assertIn("different refreshes", h["errors"].get("ledger", ""))
            self.assertEqual([s for s in self.book.signals() if s["symbol"] == "NEW"], [])
            (self.d / "states_latest.json").write_text(json.dumps(dict(meta, publication_id="A")))   # writer done
            self.clock.advance(30)
            self.book, h = mw.run_cycle(CFG, self.book, self.clock(), ctx)
        self.assertEqual(h.get("ingested_publication"), "A")
        self.assertEqual(len([s for s in self.book.signals() if s["symbol"] == "NEW"]), 1)


class WorkerUnit(unittest.TestCase):
    def test_refresh_writes_one_publication_id_to_both_files(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_mast_weekly import FakeClient
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            doc = mw.refresh_states(CFG, now=ist("2026-11-09T08:00:00"), ledger=False, client=FakeClient(), d=d,
                                    keys={"AAA": "NSE_EQ|A"})
            snap = mw.read_snapshot(d)
            self.assertIsNotNone(snap)
            self.assertEqual(snap[0], doc["publication_id"])
            self.assertEqual(mw._load_json_gz(d / "weekly_bars_latest.json.gz")["publication_id"], doc["publication_id"])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_client_shared_by_all_chunks_and_held_first(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_mast_weekly import FakeClient
        made, client = [], FakeClient(fail={"NSE_EQ|D"})
        keys = {"AAA": "NSE_EQ|A", "BBB": "NSE_EQ|B", "CCC": "NSE_EQ|C", "DDD": "NSE_EQ|D"}
        w = mw.RefreshWorker(CFG, clock=lambda: ist("2026-11-09T08:00:00"), d=self.d, chunk=2, threaded=False,
                             refresh_kwargs={"keys": keys}, client_factory=lambda: made.append(1) or client)
        self.assertTrue(w.start(["CCC", "AAA", "BBB", "DDD"], n_held=1))
        self.assertEqual(len(made), 1)                                                   # one rate limiter
        self.assertEqual(client.calls[0], "NSE_EQ|C")                                   # held first
        st = w.status()
        self.assertEqual((st["chunks_published"], st["running"], st["last_error"]), (3, False, None))
        doc = json.loads((self.d / "states_latest.json").read_text())
        self.assertEqual(doc["stale_symbols"], ["DDD"])

    def test_start_while_running_is_refused(self):
        gate = threading.Event()
        w = mw.RefreshWorker(CFG, clock=lambda: ist("2026-11-09T08:00:00"), d=self.d, threaded=True,
                             client_factory=lambda: object())
        with mock.patch.object(mw, "refresh_states", side_effect=lambda *a, **k: gate.wait(5) and {}):
            self.assertTrue(w.start(["AAA"]))
            self.assertFalse(w.start(["AAA"]))                                           # no duplicate fetcher
            gate.set()
            w.thread.join(5)
        self.assertFalse(w.busy())

    def test_retry_waits_from_completion_not_start(self):
        clock = FakeClock(ist("2026-11-09T08:00:00"))
        calls = []

        def slow(cfg, now=None, symbols=None, **k):
            calls.append(now)
            clock.advance(40 * 60)                                                       # longer than retry_s
            return {"states": {}, "stale_symbols": ["AAA"], "fetch_errors": {}}
        w = mw.RefreshWorker(CFG, clock=clock, d=self.d, threaded=False, client_factory=lambda: object())
        book = mw.open_book(CFG, [], self.d)
        ctx = {"d": self.d, "clock": clock, "retry_s": 1800, "worker": w}
        with mock.patch.object(mw, "refresh_states", slow), \
                mock.patch.object(mw, "refresh_targets", return_value=["AAA"]), \
                mock.patch.object(mw, "run_once", return_value={"symbols": 0}), \
                mock.patch.object(mw, "write_view", return_value=None):
            mw.run_cycle(CFG, book, clock(), ctx)
            clock.advance(60)
            mw.run_cycle(CFG, book, clock(), ctx)                                        # 1 min after it finished
        self.assertEqual(len(calls), 1)
        book.db.close()

    def test_genuine_future_and_stale_quotes_still_rejected(self):
        book = mw.open_book(CFG, [], self.d)
        t = ist("2026-11-09T11:00:00")
        with mock.patch.object(mc, "weekly_states", side_effect=fake_weekly_states):
            book.ingest_completed("NEW", fake_weekly_states(bars("NEW", "2026-11-02"), CFG), ist("2026-11-09T07:00:00"))
        for ltt, why in ((t + timedelta(seconds=10), "FUTURE_QUOTE"), (t - timedelta(hours=1), "STALE_QUOTE")):
            with mock.patch.object(mw, "fetch_quotes", return_value={"NEW": {"status": "OK", "ltp": 1.0,
                                                                              "ltt": ltt.isoformat()}}):
                res = mw.run_once(CFG, book, clock=lambda: t)
            self.assertEqual(res["NEW"], why)
        self.assertEqual(book.positions(), [])
        book.db.close()


class ChartinkIntegration(unittest.TestCase):
    """The Chartink adapter reads the native refresh's published files. Run against an isolated COPY of the adapter
    (and its byte-identical mast_core) with QTN_APP_ROOT pointed at a temp tree; the operational folder is only read."""

    def test_chartink_reads_each_chunk_publication(self):
        src = ROOT.parent.parent / "chrome_capture_test"
        if not (src / "mast_weekly_chartink.py").exists():
            self.skipTest("Chartink adapter not present")
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "ck").mkdir()
            shutil.copy(src / "mast_weekly_chartink.py", t / "ck")
            shutil.copy(src / "mast_core.py", t / "ck")
            shared = t / "native" / "data" / "mast_weekly"
            shared.mkdir(parents=True)
            sys.path.insert(0, str(t / "ck"))
            try:
                with mock.patch.dict("os.environ", {"QTN_APP_ROOT": str(t / "native")}):
                    spec = importlib.util.spec_from_file_location("ck_adapter_copy", t / "ck" / "mast_weekly_chartink.py")
                    ck = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(ck)
                sys.path.insert(0, str(ROOT / "tests"))
                from test_mast_weekly import FakeClient
                keys = {"AAA": "NSE_EQ|A", "BBB": "NSE_EQ|B", "CCC": "NSE_EQ|C"}
                w = mw.RefreshWorker(CFG, clock=lambda: ist("2026-11-09T08:00:00"), d=shared, chunk=1, threaded=False,
                                     refresh_kwargs={"keys": keys}, client_factory=lambda: FakeClient())
                seen = []
                real = mw.refresh_states

                def spy(*a, **k):
                    doc = real(*a, **k)
                    states, meta = ck.load_shared(CFG, shared_dir=shared)   # Chartink view after each chunk
                    seen.append((sorted(states), meta["completed_through_week"]))
                    return doc
                with mock.patch.object(mw, "refresh_states", spy):
                    w.start(["AAA", "BBB", "CCC"])
                self.assertEqual(len(seen), 3)
                self.assertEqual(seen[-1], (["AAA", "BBB", "CCC"], "2026-11-02"))
                self.assertEqual(mc.config_hash(CFG), json.loads((shared / "states_latest.json").read_text())["config_hash"])
            finally:
                sys.path.remove(str(t / "ck"))


if __name__ == "__main__":
    unittest.main()
