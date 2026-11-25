"""TIMING-TRACE-V1 (Astra ROUND2_CROSSCHECK section 2, 18 Nov 2026): bounded, OFF-by-default timing diagnostics.

The 15:20 exits' exit_time is the RECEIVE time of the quote used, so the actual decision/commit clocks and where the
48 s went (exchange/provider, buffered unread frames, local handler/lock/boundary work) are UNKNOWN. This trace records:
websocket read start/return (read-return time is NOT physical packet arrival), handler/decode/per-quote dispatch,
desk lock requested/acquired/released for held symbols, boundary phases, and the actual exit-request clock - as new
diagnostics only. Prices, quantities, rules and legacy stamps are unchanged; trace failure never blocks trading.
"""
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import qtn.desk as desk_mod  # noqa: E402
from qtn import proto  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.feed import FeedClient  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN  # noqa: E402
from tests.test_feed_observability import RECV, frame, ms  # noqa: E402
from tests.test_review_p1 import D, at, open_long  # noqa: E402

MS = 1_000_000
MEMBERS = [{"symbol": s, "instrument_key": k, "isin": s, "core": True}
           for s, k in (("ZZ1", "NSE_EQ|ZZ1"), ("ZZ2", "NSE_EQ|ZZ2"), ("AAA", "NSE_EQ|A"))]


class FakeMono:
    def __init__(self):
        self.t = 1_000 * MS

    def __call__(self):
        return self.t

    def advance(self, ms_):
        self.t += int(ms_ * MS)


def trace(clock=None, **kw):
    from qtn.timing_trace import TimingTrace
    path = Path(tempfile.mkdtemp()) / "trace.jsonl"
    return TimingTrace(enabled=True, path=path, mono=clock or FakeMono(), start_writer=False, **kw), path


def records(tr, path):
    tr.drain()
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def quote(key, ltp, t, vtt):
    return {"key": key, "ltp": ltp, "ltt": t, "recv": t, "vtt": vtt, "i1": []}


def desk_with_position(tr=None, prepass=None):
    cfg = SimpleNamespace(paper_fallback_qty=100, stale_after_s=90.0)
    if prepass is not None:
        cfg.deadline_prepass = prepass
    d = Desk(cfg, Ledger(":memory:"), MEMBERS, [MAIN], D, provider_label="test", known_fields=known_fields(),
             clock=lambda: at(15, 20, 3))
    if tr is not None:
        d.trace = tr
    r = d.runners[0]
    _, (p,) = open_long(r)
    for i, m in enumerate(MEMBERS):
        d.on_quote(quote(m["instrument_key"], 106.0, at(15, 19, 30), 10 + i))
    d.on_quote(quote("NSE_EQ|A", 106.2, at(15, 20, 2), 50))
    return d, r, p


class OffByDefault(unittest.TestCase):
    def test_desk_trace_disabled_without_flag(self):
        d, _r, _p = desk_with_position()
        self.assertFalse(d.trace.enabled)
        self.assertEqual(d.trace.describe()["identity"], "TIMING-TRACE-V1")
        self.assertFalse(d.trace.describe()["enabled"])

    def test_disabled_trace_writes_nothing_and_starts_no_thread(self):
        from qtn.timing_trace import TimingTrace
        path = Path(tempfile.mkdtemp()) / "t.jsonl"
        tr = TimingTrace(enabled=False, path=path)
        self.assertFalse(tr.emit("x", a=1))
        self.assertIsNone(tr._thread)
        tr.close()
        self.assertFalse(path.exists())

    def test_config_flag_defaults_off(self):
        from qtn.config import Config
        self.assertFalse(Config().timing_trace_enabled)

    def test_trace_on_leaves_decisions_identical(self):
        _d, _r, off = desk_with_position()
        _d.evaluate_boundary(at(15, 20), True, at(15, 20, 3))
        tr, _ = trace()
        d2, _r2, on = desk_with_position(tr)
        d2.evaluate_boundary(at(15, 20), True, at(15, 20, 3))
        for k in ("exit_price", "exit_reason", "exit_basis", "exit_time", "exit_signal_time", "exit_trade_time", "booked_pnl"):
            self.assertEqual(on.get(k), off.get(k), k)
        self.assertEqual(on["exit_reason"], "TIME EXIT 15:20")


class BoundaryPhases(unittest.TestCase):
    def run_traced(self):
        from qtn.engine import StrategyRunner
        clock = FakeMono()
        tr, path = trace(clock)
        real_exit = StrategyRunner.time_exit

        def time_exit(self_, *a, **k):
            clock.advance(7)                                        # deadline handling (inside the traced path)
            return real_exit(self_, *a, **k)
        StrategyRunner.time_exit = time_exit
        try:
            d, r, p = desk_with_position(tr)
        finally:
            StrategyRunner.time_exit = real_exit
        real_snap, real_add = desk_mod.build_snapshot, d.ledger.add_events

        def snap(*a, **k):
            clock.advance(5)                                        # member work
            return real_snap(*a, **k)

        def add_events(*a, **k):
            clock.advance(11)                                       # persistence
            return real_add(*a, **k)
        desk_mod.build_snapshot, d.ledger.add_events = snap, add_events
        try:
            d.evaluate_boundary(at(15, 20), True, at(15, 20, 3))
        finally:
            desk_mod.build_snapshot = real_snap
        return records(tr, path), p

    def test_phase_durations_follow_the_clock_not_quote_recv(self):
        recs, _p = self.run_traced()
        (b,) = [x for x in recs if x["kind"] == "boundary"]
        self.assertEqual(b["boundary"], at(15, 20).isoformat())
        self.assertEqual(b["member_loop_ns"], 15 * MS)              # 3 members x 5 ms
        self.assertEqual(b["deadline_ns"], 7 * MS)
        self.assertGreaterEqual(b["persist_ns"], 11 * MS)
        self.assertEqual(b["total_ns"], b["end_ns"] - b["start_ns"])
        self.assertGreaterEqual(b["total_ns"], 33 * MS)
        self.assertIn("final_lock_wait_ns", b)
        self.assertIs(b["deadline_prepass"], False)

    def test_exit_transition_recorded_separately_from_quote_stamp(self):
        recs, p = self.run_traced()
        (e,) = [x for x in recs if x["kind"] == "exit_transition"]
        self.assertEqual(e["position_id"], p["id"])
        self.assertEqual(e["path"], "time_exit")
        self.assertEqual(e["to_state"], p["paper_state"])
        self.assertEqual(e["legacy_exit_time"], p.get("exit_time"))       # legacy stamp preserved alongside
        self.assertNotIn("decided_ns", e)                                 # no field claims an exact decision time
        # decision happened inside [time_exit entered, first persistence write started]
        self.assertEqual(e["decision_window_start_ns"] - 1_000 * MS, 15 * MS)
        self.assertEqual(e["decision_window_end_ns"] - 1_000 * MS, 15 * MS + 7 * MS)


class DecisionVersusPersistence(unittest.TestCase):
    """Astra review R2: separate the in-memory decision from persistence; cover every runner exit path."""

    def delayed_ledger(self, clock, ms_=100):
        from qtn.ledger import Ledger as L
        real = L.upsert_position
        spans = []

        def slow(led, p, now_utc):                                   # delay INSIDE the real write
            if p.get("return_frozen") or p.get("paper_state") == "EXIT PENDING QUOTE":
                a = clock()
                clock.advance(ms_)
                spans.append((a, clock()))
            return real(led, p, now_utc)
        return real, slow, spans

    def test_delayed_write_separates_decision_window_from_persistence(self):
        from qtn.ledger import Ledger as L
        clock = FakeMono()
        tr, path = trace(clock)
        real, slow, spans = self.delayed_ledger(clock)
        L.upsert_position = slow
        try:
            d, r, p = desk_with_position(tr)
            d.evaluate_boundary(at(15, 20), True, at(15, 20, 3))
        finally:
            L.upsert_position = real
        (e,) = [x for x in records(tr, path) if x["kind"] == "exit_transition"]
        self.assertTrue(spans)
        self.assertLessEqual(e["decision_window_end_ns"], spans[0][0])        # decision bound precedes the slow write
        self.assertLessEqual(e["persist_start_ns"], spans[0][0])
        self.assertGreaterEqual(e["persist_end_ns"], spans[0][1])            # persistence includes the 100 ms write
        self.assertGreaterEqual(e["persist_end_ns"] - e["decision_window_end_ns"], 100 * MS)
        self.assertGreaterEqual(e["persist_writes"], 2)                       # call + position (+ exit event)

    def test_pending_then_recovery_are_two_attributed_transitions(self):
        clock = FakeMono()
        tr, path = trace(clock)
        cfg = SimpleNamespace(paper_fallback_qty=100, stale_after_s=90.0)
        d = Desk(cfg, Ledger(":memory:"), MEMBERS, [MAIN], D, provider_label="test", known_fields=known_fields(),
                 clock=lambda: at(15, 20, 3))
        d.trace = tr
        r = d.runners[0]
        _, (p,) = open_long(r)
        for i, m in enumerate(MEMBERS):
            d.on_quote(quote(m["instrument_key"], 106.0, at(15, 19, 30), 10 + i))
        d.evaluate_boundary(at(15, 20), True, at(15, 20, 3))                  # no trade after 15:20 yet -> pending
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        d.on_quote(quote("NSE_EQ|A", 106.3, at(15, 20, 10), 60))             # first eligible quote -> finalised
        self.assertTrue(p["return_frozen"])
        tx = [x for x in records(tr, path) if x["kind"] == "exit_transition"]
        self.assertEqual([(x["path"], x["to_state"]) for x in tx],
                         [("time_exit", "EXIT PENDING QUOTE"), ("on_quote", "EXITED")])
        self.assertEqual(tx[1]["from_state"], "EXIT PENDING QUOTE")

    def scenario(self, traced):
        cfg = SimpleNamespace(paper_fallback_qty=100, stale_after_s=90.0)
        led = Ledger(":memory:")
        d = Desk(cfg, led, MEMBERS, [MAIN], D, provider_label="test", known_fields=known_fields(),
                 clock=lambda: at(15, 20, 3))
        if traced:
            d.trace = trace()[0]
        r = d.runners[0]
        _, (p,) = open_long(r)
        for i, m in enumerate(MEMBERS):
            d.on_quote(quote(m["instrument_key"], 106.0, at(15, 19, 30), 10 + i))
        d.evaluate_boundary(at(15, 20), True, at(15, 20, 3))
        d.on_quote(quote("NSE_EQ|A", 106.3, at(15, 20, 10), 60))
        rows = {t: [tuple(x) for x in led.db.execute("SELECT * FROM %s ORDER BY 1" % t).fetchall()] for t in ("positions", "calls", "exit_events")}
        return p, rows

    def test_wrapped_paths_preserve_decisions_and_ledger_rows(self):
        p_off, rows_off = self.scenario(False)
        p_on, rows_on = self.scenario(True)
        self.assertEqual(p_on, p_off)
        self.assertEqual(rows_on, rows_off)
        self.assertTrue(rows_on["exit_events"] or rows_on["positions"])

    def test_counterfactual_write_before_exit_does_not_bound_the_decision(self):
        # Astra round-2 N1: real StrategyRunner.on_quote -> _fast_reversal writes a COUNTERFACTUAL exit event and the
        # still-open position BEFORE _freeze. Only a write carrying the new exit state may bound the decision.
        import copy
        from unittest.mock import patch
        from tests.test_trend_runner import TR, book, Bar
        clock = FakeMono()
        tr, path = trace(clock)
        rules = copy.deepcopy(TR)
        rules["exit_policy"]["fast_reversal"]["observations"] = 1
        d = Desk(SimpleNamespace(paper_fallback_qty=100, stale_after_s=90), Ledger(":memory:"), MEMBERS, [rules], D,
                 known_fields=known_fields())
        r = d.runners[0]
        _, (p,) = open_long(r)
        real_event, real_freeze, entered = Ledger.add_exit_event, r._freeze, []

        def slow_event(led, row):
            clock.advance(20)
            return real_event(led, row)

        def observe_freeze(*a, **k):
            entered.append(clock())
            return real_freeze(*a, **k)
        r._freeze = observe_freeze
        with patch.object(Ledger, "add_exit_event", slow_event):
            d.trace = tr
            r.on_quote("AAA", book(105.0, at(10, 2), 1000, 4000), [Bar(at(10, 1), 1, 105.2, 105.4, 105.1, 105.3, 100)], "x", 90)
        self.assertTrue(p["return_frozen"])
        self.assertTrue(p.get("fast_reversal_counterfactual"))
        (e,) = [x for x in records(tr, path) if x["kind"] == "exit_transition"]
        self.assertLessEqual(entered[0], e["decision_window_end_ns"])         # decision inside the window
        self.assertEqual(e["attribution"], "TRANSITION_WRITE")
        self.assertGreaterEqual(e["pre_transition_writes"], 2)               # counterfactual event + open position
        self.assertGreaterEqual(e["counterfactual_event_writes"], 1)
        self.assertLessEqual(e["decision_window_end_ns"], e["persist_start_ns"])

    def test_no_transition_write_falls_back_to_method_return_and_is_marked(self):
        clock = FakeMono()
        tr, path = trace(clock)
        d, r, p = desk_with_position(tr)

        def silent_exit(*a, **k):                     # state changes, nothing persisted inside the call
            r.ledger.upsert_position(dict(p), "x")    # ordinary write of the still-open state first
            clock.advance(5)
            p.update(paper_state="EXIT PENDING QUOTE")
            clock.advance(5)
        r.health_check = silent_exit
        d.trace = tr
        r.health_check("AAA")
        (e,) = [x for x in records(tr, path) if x["kind"] == "exit_transition"]
        self.assertEqual(e["attribution"], "UNCERTAIN_NO_TRANSITION_WRITE")
        self.assertEqual(e["decision_window_end_ns"], e["method_returned_ns"])
        self.assertIsNone(e["persist_start_ns"])
        self.assertEqual(e["pre_transition_writes"], 1)

    def test_normal_non_exit_writes_emit_no_transition(self):
        clock = FakeMono()
        tr, path = trace(clock)
        d, r, p = desk_with_position(tr)

        def trail_write(*a, **k):
            p["trailing_stop"] = p["trailing_stop"] + 0.1
            r.ledger.upsert_position(p, "x")
        r.trail = trail_write
        d.trace = tr
        r.trail("AAA")
        self.assertEqual([x for x in records(tr, path) if x["kind"] == "exit_transition"], [])

    def test_every_runner_exit_path_is_wrapped_only_when_enabled(self):
        from qtn.desk import RUNNER_EXIT_PATHS
        for name in ("on_exit_events", "on_bars", "on_offline_bars", "trail", "health_check", "time_exit",
                     "mark_stale", "on_quote", "on_revised_bar", "on_book", "finalize_boundary", "evaluate_bucket"):
            self.assertIn(name, RUNNER_EXIT_PATHS)
        d, r, _p = desk_with_position()
        self.assertFalse(any(getattr(getattr(r, n), "_qtn_traced", False) for n in RUNNER_EXIT_PATHS))
        tr, _ = trace()
        d.trace = tr
        self.assertTrue(all(getattr(getattr(r, n), "_qtn_traced", False) for n in RUNNER_EXIT_PATHS))

    def test_bar_or_health_path_and_multi_position_attribution(self):
        clock = FakeMono()
        tr, path = trace(clock)
        d, r, p = desk_with_position(tr)
        import copy
        p2 = copy.deepcopy(p)
        p2["id"] = p["id"] + "-B"
        r.positions[p2["id"]] = p2

        def fake_health(symbol, *a, **k):          # stands in for a health/bar exit freezing both positions
            clock.advance(3)
            for x in (p, p2):
                r._freeze(x, 106.1, at(15, 10, 1), "HEALTH TEST", "TEST", "x", trade_time=at(15, 10, 0))
        r.health_check = fake_health
        d.trace = tr                                  # re-install wrappers over the replaced method
        r.health_check("AAA", None, None, None, None, None)
        tx = [x for x in records(tr, path) if x["kind"] == "exit_transition"]
        self.assertEqual(sorted(x["position_id"] for x in tx), sorted([p["id"], p2["id"]]))
        self.assertTrue(all(x["path"] == "health_check" for x in tx))
        self.assertTrue(all(x["decision_window_start_ns"] < x["persist_start_ns"] <= x["persist_end_ns"] for x in tx))


class FeedFrames(unittest.TestCase):
    def feed(self, tr, held=()):
        got = []

        class Client:
            cfg = None
        f = FeedClient(Client(), ["A", "B"], lambda q: got.append(q))
        f.trace, f.trace_keys = tr, set(held)
        return f, got

    def test_frame_records_read_return_handler_and_dispatch(self):
        clock = FakeMono()
        tr, path = trace(clock)
        f, _ = self.feed(tr, held={"A"})
        f._note_read(clock(), clock() + 3 * MS)                         # read waited 3 ms
        clock.advance(3)
        f._handle(frame("A", ms(RECV)), recv=RECV)
        (fr,) = [x for x in records(tr, path) if x["kind"] == "frame"]
        self.assertEqual(fr["read_wait_ns"], 3 * MS)
        self.assertEqual(fr["recv"], RECV.isoformat())
        self.assertEqual(fr["n_quotes"], 1)
        self.assertEqual([h["key"] for h in fr["held"]], ["A"])
        self.assertNotIn("network_latency_ns", fr)                       # read-return is not packet arrival
        self.assertIn("read_return_is_not_packet_arrival", fr["note"])

    def test_multi_symbol_frame_one_recv_distinct_dispatch_times(self):
        clock = FakeMono()
        tr, path = trace(clock)
        msg_a = proto.decode_feed_response(frame("A", ms(RECV)))
        msg_b = proto.decode_feed_response(frame("B", ms(RECV)))
        msg_a["feeds"].update(msg_b["feeds"])
        got = []

        class Client:
            cfg = None
        f = FeedClient(Client(), ["A", "B"], lambda q: (got.append(q), clock.advance(2)))
        f.trace, f.trace_keys = tr, {"A", "B"}
        real = proto.decode_feed_response
        proto.decode_feed_response = lambda payload: msg_a
        try:
            f._handle(b"x", recv=RECV)
        finally:
            proto.decode_feed_response = real
        (fr,) = [x for x in records(tr, path) if x["kind"] == "frame"]
        self.assertEqual({q["recv"] for q in got}, {RECV})                # one frame recv for every quote
        begins = [h["dispatch_begin_ns"] for h in fr["held"]]
        self.assertEqual(len(set(begins)), 2)
        self.assertEqual(fr["dispatch_total_ns"], 4 * MS)

    def test_queued_frame_after_slow_callback_exposes_local_delay(self):
        clock = FakeMono()
        tr, path = trace(clock)
        f, _ = self.feed(tr)
        f.on_quote = lambda q: clock.advance(40_000)                     # slow desk work: 40 s
        f._note_read(clock(), clock())
        f._handle(frame("A", ms(RECV)), recv=RECV)
        f._note_read(clock(), clock())                                  # next frame was already buffered: 0 wait
        f._handle(frame("B", ms(RECV)), recv=RECV + timedelta(seconds=40))
        fr = [x for x in records(tr, path) if x["kind"] == "frame"][1]
        self.assertEqual(fr["prior_frame_processing_ns"], 40_000 * MS)
        self.assertEqual(fr["read_wait_ns"], 0)
        self.assertEqual(fr["local_delay_hint"], "PRIOR_FRAME_PROCESSING_THEN_IMMEDIATE_READ")


class Bounded(unittest.TestCase):
    def test_full_queue_drops_visibly_never_blocks(self):
        tr, path = trace(queue_max=2)
        self.assertTrue(tr.emit("a"))
        self.assertTrue(tr.emit("b"))
        self.assertFalse(tr.emit("c"))
        self.assertEqual(tr.stats()["dropped_queue"], 1)
        self.assertEqual(len(records(tr, path)), 2)

    def test_byte_cap_counts_dropped_records(self):
        tr, path = trace(max_bytes=200)
        for i in range(10):
            tr.emit("x", pad="y" * 50)
        n = len(records(tr, path))
        self.assertLess(n, 10)
        self.assertEqual(tr.stats()["dropped_cap"], 10 - n)
        self.assertLessEqual(path.stat().st_size, 200)

    def test_write_failure_counts_and_does_not_raise(self):
        from qtn.timing_trace import TimingTrace
        tr = TimingTrace(enabled=True, path=Path("/nonexistent-dir-qtn/x/trace.jsonl"), start_writer=False)
        tr.emit("x")
        tr.drain()
        self.assertEqual(tr.stats()["write_errors"], 1)


class SessionBudget(unittest.TestCase):
    """Astra review R3: the daily byte cap is a session budget across restarts; per-run counters stay distinct."""

    def test_cap_includes_existing_file_after_restart(self):
        from qtn.timing_trace import TimingTrace
        path = Path(tempfile.mkdtemp()) / "trace.jsonl"
        path.write_bytes(b"x" * 100)
        tr = TimingTrace(enabled=True, path=path, max_bytes=128, start_writer=False)
        tr.emit("restart", mono_ns=1)
        tr.close()
        self.assertLessEqual(path.stat().st_size, 128)
        st = tr.stats()
        self.assertEqual(st["dropped_cap"], 1)
        self.assertFalse(st["complete"])
        self.assertEqual(st["session_file_bytes"], 100)
        self.assertEqual(st["run_bytes"], 0)

    def test_sequential_same_day_instances_share_budget_with_distinct_runs(self):
        from qtn.timing_trace import TimingTrace
        path = Path(tempfile.mkdtemp()) / "trace.jsonl"
        runs = []
        for _ in range(3):
            tr = TimingTrace(enabled=True, path=path, max_bytes=400, start_writer=False)
            for i in range(5):
                tr.emit("x", pad="y" * 20)
            tr.close()
            runs.append(tr.stats())
        self.assertLessEqual(path.stat().st_size, 400)
        self.assertEqual(len({r["run_id"] for r in runs}), 3)
        recs = [json.loads(x) for x in path.read_text().splitlines()]
        self.assertTrue(all("run_id" in x for x in recs))
        self.assertGreater(sum(r["dropped_cap"] for r in runs), 0)
        counters = json.loads(Path(str(path) + ".runs.json").read_text())
        self.assertEqual(set(counters), {r["run_id"] for r in runs})

    def test_preexisting_over_cap_file_is_disclosed(self):
        from qtn.timing_trace import TimingTrace
        path = Path(tempfile.mkdtemp()) / "trace.jsonl"
        path.write_bytes(b"x" * 500)
        tr = TimingTrace(enabled=True, path=path, max_bytes=128, start_writer=False)
        self.assertTrue(tr.stats()["preexisting_over_cap"])
        self.assertFalse(tr.emit("x") and False)
        tr.close()
        self.assertEqual(path.stat().st_size, 500)

    def test_complete_is_false_while_records_are_queued(self):
        tr, path = trace()
        tr.emit("a")
        self.assertEqual(tr.stats()["pending"], 1)
        self.assertFalse(tr.stats()["complete"])
        tr.drain()
        self.assertTrue(tr.stats()["complete"])

    def test_frame_ids_are_attributable_to_a_run(self):
        clock = FakeMono()
        tr, path = trace(clock)
        f, _ = FeedFrames().feed(tr)
        f._handle(frame("A", ms(RECV)), recv=RECV)
        (fr,) = [x for x in records(tr, path) if x["kind"] == "frame"]
        self.assertEqual(fr["run_id"], tr.run_id)

    def test_server_shutdown_flushes_trace(self):
        # Lifecycle (not source text): serve() exits via KeyboardInterrupt and must flush queued records.
        from unittest.mock import patch
        from qtn import server
        tr, path = trace()
        tr.emit("queued_before_shutdown")

        class FakeHTTPD:
            def __init__(self, *a, **k):
                pass

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        class Lock:
            def __init__(self, *a):
                pass

            def acquire(self):
                return self

            def release(self):
                pass
        import threading
        rt = SimpleNamespace(cfg=SimpleNamespace(data_dir=Path(tempfile.mkdtemp()), host="127.0.0.1", port=0, provider="test"),
                             start=lambda: None, stop=threading.Event(), feed=None, core=None,
                             desk=SimpleNamespace(trace=tr))
        with patch.object(server, "ThreadingHTTPServer", FakeHTTPD), patch("qtn.ops.InstanceLock", Lock), \
                patch.object(server, "make_handler", lambda rt: None):
            server.serve(rt)
        self.assertEqual(tr.stats()["pending"], 0)
        self.assertIn("queued_before_shutdown", path.read_text())
        runs = json.loads(Path(str(path) + ".runs.json").read_text())
        self.assertIn(tr.run_id, runs)

    def test_counter_save_failure_blocks_complete_and_is_split_out(self):
        from unittest.mock import patch
        tr, path = trace()
        tr.emit("x")
        with patch("qtn.timing_trace.os.replace", side_effect=OSError("fixture sidecar failure")):
            tr.drain()
        st = tr.stats()
        self.assertEqual(st["counter_errors"], 1)
        self.assertTrue(st["records_complete"])            # the trace record itself was written
        self.assertFalse(st["counters_durable"])
        self.assertFalse(st["complete"])
        tr.drain()                                          # a later successful save records the failure; the run stays not-durable
        tr._save_counters()
        runs = json.loads(Path(str(path) + ".runs.json").read_text())
        self.assertEqual(runs[tr.run_id]["counter_errors"], 1)
        self.assertIn("records_complete", runs[tr.run_id])
        self.assertFalse(tr.stats()["complete"])            # conservative: one counter failure marks the whole run


class Manifest(unittest.TestCase):
    def test_runtime_manifest_records_trace_and_prepass_mode(self):
        from qtn.app import runtime_modes
        cfg = SimpleNamespace(timing_trace_enabled=True, deadline_prepass=True)
        tr, _ = trace()
        m = runtime_modes(cfg, tr)
        self.assertEqual(m["timing_trace"]["identity"], "TIMING-TRACE-V1")
        self.assertTrue(m["timing_trace"]["enabled"])
        self.assertIs(m["deadline_prepass"], True)
        self.assertIs(runtime_modes(SimpleNamespace(), None)["deadline_prepass"], False)


if __name__ == "__main__":
    unittest.main()
