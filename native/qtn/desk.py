"""Desk: market state + Main/Shadow runners + clock. Provider-agnostic (upstox | fixture | replay).

Feed states shown to the UI (distinct, never conflated):
  AUTH REQUIRED · FEED ERROR · CONNECTING · PRE-OPEN · WAITING FOR FIRST BUCKET · LIVE · DATA STALE ·
  SESSION CLOSED · BOOTSTRAP FAILED (warm-up stopped; restart needed) · FIXTURE (deterministic test data, never LIVE) · REPLAY (historical, never LIVE)
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timedelta

from .bars import Bar, InstrumentBars
from .engine import StrategyRunner, iso
from .features import UNAVAILABLE_FIELDS, build_snapshot
from .timeutil import IST, UTC, bar_start, session_bounds, to_ist

log = logging.getLogger("qtn.desk")
BENCHMARKS = {"NSE_INDEX|Nifty 50": "NIFTY 50", "NSE_INDEX|Nifty Bank": "BANK NIFTY", "NSE_INDEX|India VIX": "INDIA VIX"}
# NATIVE-SECTOR-CONTEXT-V1 (19 Nov 2026): display-only sector % context from Upstox NSE sector indices. Never read by any
# entry/exit/regime rule; holding-to-sector exposure is not inferred. (Nifty Bank stays a benchmark, shown there.)
SECTOR_INDICES = {"NSE_INDEX|Nifty IT": "NIFTY IT", "NSE_INDEX|Nifty Auto": "NIFTY AUTO", "NSE_INDEX|Nifty Pharma": "NIFTY PHARMA",
                  "NSE_INDEX|Nifty FMCG": "NIFTY FMCG", "NSE_INDEX|Nifty Metal": "NIFTY METAL", "NSE_INDEX|Nifty Energy": "NIFTY ENERGY",
                  "NSE_INDEX|Nifty Realty": "NIFTY REALTY", "NSE_INDEX|Nifty Media": "NIFTY MEDIA", "NSE_INDEX|Nifty Infra": "NIFTY INFRA",
                  "NSE_INDEX|Nifty PSU Bank": "NIFTY PSU BANK", "NSE_INDEX|Nifty Pvt Bank": "NIFTY PVT BANK",
                  "NSE_INDEX|Nifty Fin Service": "NIFTY FIN SERVICE", "NSE_INDEX|Nifty Consumption": "NIFTY CONSUMPTION",
                  "NSE_INDEX|Nifty Chemicals": "NIFTY CHEMICALS", "NSE_INDEX|Nifty Cement": "NIFTY CEMENT"}
# INDEX_BARS_V1 (25 Nov 2026): broad-market indices subscribed ONLY when QTN_INDEX_BARS=1, for 1m bar capture (LEARN_V1_1
# research). Never shown, never in index_quotes/index_hist/regime, never read by an entry/exit rule.
CAPTURE_INDICES = {"NSE_INDEX|Nifty 500": "NIFTY 500", "NSE_INDEX|NIFTY MIDCAP 100": "NIFTY MIDCAP 100",
                   "NSE_INDEX|NIFTY SMLCAP 100": "NIFTY SMALLCAP 100"}
INDEX_BAR_SOURCE = "index_feed"


def subscription_index_keys(cfg):
    """NSE_INDEX keys to subscribe: benchmarks + sectors (unchanged), plus CAPTURE_INDICES only with QTN_INDEX_BARS=1."""
    keys = list(BENCHMARKS) + list(SECTOR_INDICES)
    if getattr(cfg, "index_bars_enabled", False):
        keys += list(CAPTURE_INDICES)
    return keys


GRACE_S = 3
PROTECT_IDENTITY = "WARMUP_EXIT_PROTECTION_V2"   # persisted in the run manifest: paper evidence stays interpretable
# What warm-up protection does and does not evaluate (reported, not implied).
PROTECT_ALWAYS = ("tick_stop_and_target", "time_exit", "pending_exit_pricing", "stale_marking")
PROTECT_PER_MEMBER = ("completed_bar_stop", "trail")
PROTECT_DEFERRED = ("exit_families", "health_structure_check", "standing_book_signals", "entries")
LATE_START_S = 60    # a never-live process first stepping this long after the close replays the session as history only


# TIMING-TRACE-V1 (Astra review R2): every runner method that can change a position's exit state. When the trace is
# enabled each is wrapped (instance attribute, outermost call only) to attribute state transitions and their
# persistence writes; disabled, nothing is wrapped.
RUNNER_EXIT_PATHS = ("on_exit_events", "on_bars", "on_offline_bars", "trail", "health_check", "time_exit",
                     "mark_stale", "on_quote", "on_revised_bar", "on_book", "finalize_boundary", "evaluate_bucket")
LEDGER_WRITES = ("upsert_position", "upsert_call", "add_exit_event")


class Desk:
    def __init__(self, cfg, ledger, members, rulesets, session_date, provider_label="upstox", known_fields=None,
                 clock=None):
        self.cfg = cfg
        self.ledger = ledger
        self.members = members
        self.by_key = {m["instrument_key"]: m for m in members}
        self.by_symbol = {m["symbol"]: m for m in members}
        self.session = session_date
        self.provider = provider_label
        self.clock = clock or (lambda: datetime.now(IST))
        from .timing_trace import TimingTrace
        self._trace = TimingTrace(enabled=False)   # replaced at the end of __init__ (after the runners exist)
        self._tlocal = threading.local()
        self.trace_keys = set()        # instrument keys with an open/pending position (trace scope only)
        self.bars = {m["instrument_key"]: InstrumentBars(m["instrument_key"]) for m in members}
        self.daily = {}
        self.quotes = {}
        self.index_quotes = {}
        self.runners = [StrategyRunner(rs, ledger, session_date, cfg.paper_fallback_qty, known_fields) for rs in rulesets]
        self.session_cal = None
        self.core_paper = None
        # Open positions created under a configuration that is no longer loaded keep their ORIGINAL policy:
        # they are monitored (exits, trail, time exit) by a monitor-only runner built from the stored ruleset snapshot.
        current = {r.hash for r in self.runners}
        for h in ledger.open_position_hashes(str(session_date)):
            if h in current:
                continue
            old = ledger.ruleset(h)
            if old is None:
                log.error("open positions for unknown config hash %s: no stored ruleset; left untouched", h)
                continue
            self.runners.append(StrategyRunner(old, ledger, session_date, cfg.paper_fallback_qty, None, monitor_only=True))
        # Members flagged core=False (liquidity extension, SHADOW_REGIME_AND_WIDE_CONTRACT.md) are evaluated only for
        # rulesets with universe_scope EXTENDED, and only once their history is loaded (`warm`). Core runners never
        # see them, so Main/Shadow behaviour on the NIFTY 500 is unchanged.
        self.warm = set()
        self.circuits = {}   # instrument_key -> (lower, upper) circuit limits from the day's quote snapshot
        self.market = {"regime": None, "circuits": self.circuits}
        for r in self.runners:
            r.market = self.market
        self.qhist = {}  # instrument_key -> recent quotes (for as-of boundary snapshots)
        self.extra_quotes = {}  # latest quotes for subscribed non-universe keys (holdings review only)
        self.last_boundary = None
        self.live_since = None          # first boundary evaluated with a healthy live stream after warm-up
        self.feed_state = "STARTING"
        self.feed_health = {}
        self.last_error = None
        self.last_eval_utc = None
        self.last_eval_ms = None
        self.snapshots = {}
        self.lock = threading.RLock()
        self.saved_through = {}
        self.index_hist = {}           # index key -> recent quotes (as-of regime evidence)
        # INDEX_BARS_V1: key -> InstrumentBars for every subscribed index (None = flag OFF: nothing built or written)
        self.index_bars = ({k: InstrumentBars(k) for k in subscription_index_keys(cfg)}
                           if getattr(cfg, "index_bars_enabled", False) else None)
        self._feed_waiting = 0         # feed threads waiting for the lock (explicit hand-off between boundary members)
        self.bookcap = None            # optional BookCapture (research evidence only)
        self.book_symbols = set()      # symbols with an OPEN/pending position in a book-rule runner
        self.lat = {"lock_wait_ms": deque(maxlen=5000), "quote_delay_ms": deque(maxlen=5000), "boundary_ms": deque(maxlen=400),
                    "member_lock_ms": deque(maxlen=400),
                    # measured exit latency (not a bound): quote receipt -> exit decision; minute boundary -> decision
                    "exit_decision_ms": deque(maxlen=2000), "boundary_exit_lag_ms": deque(maxlen=2000)}
        # Warm-up exit protection (cfg.protect_during_warmup). `warming` is cleared by the app once the universe is
        # ready (end_warmup); `protected_ready` = members whose required data loaded successfully (bar evidence
        # allowed); `evidence_from[key]` = when that member's data became available. Bars completed before then
        # were not observed in time: a breach in them is an exit request at detection, never a backdated fill.
        self.protect = bool(getattr(cfg, "protect_during_warmup", False))
        self.started_at = to_ist(self.clock())
        self.warming = self.protect
        self.protected_ready = set()
        self.evidence_from = {}
        self.warm_end = None
        self.protect_boundary = None
        from .paper_quantity import load_policy, NativeSizer
        sizing_dir = getattr(cfg, 'data_dir', None)
        self.paper_quantity_policy = load_policy(self.clock(), sizing_dir) if sizing_dir is not None else None
        self.paper_quantity_sizer = NativeSizer(self, self.paper_quantity_policy) if self.paper_quantity_policy else None
        for runner in self.runners:
            if not runner.monitor_only:
                runner.quantity_sizer = self.paper_quantity_sizer
        from .timing_trace import from_cfg as _trace_from_cfg
        self.trace = _trace_from_cfg(cfg, session_date.isoformat() if hasattr(session_date, "isoformat") else session_date)

    # ---------- TIMING-TRACE-V1 exit attribution ----------
    @property
    def trace(self):
        return self._trace

    @trace.setter
    def trace(self, tr):
        self._trace = tr
        if tr is not None and tr.enabled:
            self._install_exit_tracing()

    def _tstack(self):
        st = getattr(self._tlocal, "stack", None)
        if st is None:
            st = self._tlocal.stack = []
        return st

    def _install_exit_tracing(self):
        """Wrap runner exit paths and ledger writes (idempotent). Observation only: arguments, return values and
        call order are unchanged; a tracing error is swallowed, never raised into trading code."""
        for r in self.runners:
            for name in RUNNER_EXIT_PATHS:
                fn = getattr(r, name, None)
                if fn is not None and not getattr(fn, "_qtn_traced", False):
                    setattr(r, name, self._traced_path(r, name, fn))
        ledgers = {id(self.ledger): self.ledger}
        for r in self.runners:
            if getattr(r, "ledger", None) is not None:
                ledgers[id(r.ledger)] = r.ledger
        for led in ledgers.values():
            for m in LEDGER_WRITES:
                fn = getattr(led, m, None)
                if fn is not None and not getattr(fn, "_qtn_traced", False):
                    setattr(led, m, self._traced_write(m, fn))

    def _traced_path(self, r, name, fn):
        def wrapped(*a, **k):
            tr, st = self._trace, self._tstack()
            if st or tr is None or not tr.enabled:          # nested call: attributed to the outermost path
                return fn(*a, **k)
            frame = None
            try:
                before = {p["id"]: p["paper_state"] for p in r.open_positions()}
                frame = {"entered_ns": tr.mono(), "before": before, "writes": {},
                         "callmap": {id(r.calls[pid]): pid for pid in before if pid in getattr(r, "calls", {})}}
            except Exception:
                frame = None
            if frame is None:
                return fn(*a, **k)
            st.append(frame)
            try:
                return fn(*a, **k)
            finally:
                st.pop()
                try:
                    self._emit_transitions(tr, r, name, frame)
                except Exception:
                    log.debug("timing trace attribution failed", exc_info=True)
        wrapped._qtn_traced = True
        wrapped.__wrapped__ = fn
        return wrapped

    def _emit_transitions(self, tr, r, name, frame):
        ret = tr.mono()
        for pid, prev in frame["before"].items():
            p = r.positions.get(pid)
            if p is None or not (p["return_frozen"] or p["paper_state"] != prev):
                continue
            w = frame["writes"].get(pid, [])          # (start, end, method, reflects_transition, counterfactual)
            i = next((j for j, x in enumerate(w) if x[3]), None)    # first write carrying the new state, in call order
            first = w[i][0] if i is not None else None
            after = w[i:] if i is not None else []
            tx = [w[i]] if i is not None else []
            tr.emit("exit_transition", runner=r.name, path=name, position_id=pid, symbol=p.get("symbol"),
                    from_state=prev, to_state=p["paper_state"], frozen=bool(p["return_frozen"]),
                    decision_window_start_ns=frame["entered_ns"],
                    decision_window_end_ns=first if first is not None else ret,
                    attribution="TRANSITION_WRITE" if first is not None else "UNCERTAIN_NO_TRANSITION_WRITE",
                    transition_write=tx[0][2] if tx else None,
                    persist_start_ns=first, persist_end_ns=max(x[1] for x in after) if after else None,
                    persist_writes=len(after),
                    pre_transition_writes=i if i is not None else len(w),
                    counterfactual_event_writes=sum(1 for x in w if x[4]),
                    method_returned_ns=ret,
                    legacy_exit_time=p.get("exit_time"), exit_trade_time=p.get("exit_trade_time"),
                    exit_signal_time=p.get("exit_signal_time"),
                    note="decision occurred inside [decision_window_start_ns, decision_window_end_ns]. The end is the "
                         "first write that CARRIES the new exit state (position state differs from before, or a "
                         "frozen call); ordinary open-position and counterfactual/event writes never bound it. "
                         "Without such a write the end is method return (attribution UNCERTAIN). persist_* spans "
                         "this position's writes from that transition write on; legacy exit_time unchanged")

    def _traced_write(self, m, fn):
        def wrapped(obj, *a, **k):
            st = self._tstack()
            tr = self._trace
            if not st or tr is None or not tr.enabled:
                return fn(obj, *a, **k)
            frame = st[0]
            reflects = counterfactual = False
            try:
                if m == "upsert_position":
                    pid = obj.get("id")
                    reflects = bool(obj.get("return_frozen")) or obj.get("paper_state") != frame["before"].get(pid)
                elif m == "upsert_call":
                    pid = frame["callmap"].get(id(obj))
                    reflects = bool(obj.get("return_frozen"))
                elif m == "add_exit_event":   # event log rows never bound the decision; counterfactuals counted
                    pid = obj[0]
                    counterfactual = str(obj[-1]).startswith("COUNTERFACTUAL")
                else:
                    pid = None
            except Exception:
                pid = None
            s0 = tr.mono()
            try:
                return fn(obj, *a, **k)
            finally:
                if pid in frame["before"]:
                    frame["writes"].setdefault(pid, []).append((s0, tr.mono(), m, reflects, counterfactual))
        wrapped._qtn_traced = True
        wrapped.__wrapped__ = fn
        return wrapped

    # ---------- inputs ----------
    def set_daily(self, key, rows):
        self.daily[key] = rows

    def ingest_backfill(self, key, candles, covered_until=None):
        """Exchange candle batch. covered_until=None: complete past sessions; else today's completed-minute cutoff."""
        ib = self.bars.get(key)
        if ib is None:
            return
        with self.lock:
            ib.ingest_candles(candles, covered_until=covered_until)

    def asof_quote(self, key, B):
        """Latest quote whose last trade happened at/before B. A snapshot received after B whose ltt <= B means no
        trade occurred between ltt and receipt, so its trade-derived fields describe the state at B."""
        for q in reversed(self.qhist.get(key, ())):
            if q.get("ltt") is not None and q["ltt"] <= B:
                return q
        return None

    def set_session_calendar(self, cal):
        """Dated cash-session eligibility for runners with lifecycle_fixes.session_phases (qtn/session.py)."""
        self.session_cal = cal
        for r in self.runners:
            r.session_cal = cal

    def on_quote(self, q):
        if not self.trace.enabled or q.get("key") not in self.trace_keys:
            return self._on_quote(q)
        marks = {"requested": self.trace.mono()}      # TIMING-TRACE-V1: held symbols only
        try:
            return self._on_quote(q, marks)
        finally:
            rel = self.trace.mono()
            acq = marks.get("acquired")
            self.trace.emit("desk_quote", key=q.get("key"), recv=q.get("recv"), ltt=q.get("ltt"),
                            lock_requested_ns=marks["requested"], lock_acquired_ns=acq, released_ns=rel,
                            lock_wait_ns=(acq - marks["requested"]) if acq is not None else None,
                            hold_ns=(rel - acq) if acq is not None else None)

    def _on_quote(self, q, marks=None):
        key = q["key"]
        t_req = time.monotonic()
        self._feed_waiting += 1
        with self.lock:
            if marks is not None:
                marks["acquired"] = self.trace.mono()
            self._feed_waiting -= 1
            self.lat["lock_wait_ms"].append((time.monotonic() - t_req) * 1000)
            if q.get("recv") is not None:
                try:
                    self.lat["quote_delay_ms"].append((datetime.now(q["recv"].tzinfo) - q["recv"]).total_seconds() * 1000)
                except Exception:
                    pass
            if key in BENCHMARKS:
                self.index_quotes[key] = q
                self.index_hist.setdefault(key, deque(maxlen=600)).append(q)
                self._index_bar(key, q)
                return
            if key in SECTOR_INDICES:
                self.index_quotes[key] = q                   # latest quote only; display context, no history/regime
                self._index_bar(key, q)
                return
            if key in CAPTURE_INDICES and self.index_bars is not None:
                self._index_bar(key, q)                      # capture only: no quote is kept for display or regime
                return
            ib = self.bars.get(key)
            if ib is None:
                self.extra_quotes[key] = q
                if self.core_paper is not None:
                    held_symbol = self.core_paper.held_symbols.get(key)
                    if held_symbol:
                        self.core_paper.offer_quote(held_symbol, q)
                return
            self.quotes[key] = q
            tick = None
            if q.get("ltt") and q.get("ltp") is not None:
                tick = ib.on_tick(q["ltt"], q["ltp"], q.get("vtt"))
                if tick == "accepted":
                    self.qhist.setdefault(key, deque(maxlen=240)).append(q)
            revised = []
            for b in q.get("i1") or []:
                s = to_ist(b["start"])
                if None in (b.get("open"), b.get("high"), b.get("low"), b.get("close")):
                    continue
                # exchange 1-minute OHLC from the feed supersedes tick-built bars; REST candles supersede both
                cur = ib.m1.get(s)
                if cur is None or cur.source != "rest":
                    nb = Bar(s, 1, b["open"], b["high"], b["low"], b["close"], int(b.get("vol") or 0), "feed_i1")
                    ib.m1[s] = nb
                    if cur is not None and (nb.low < cur.low or nb.high > cur.high) and q.get("recv") and nb.end <= q["recv"]:
                        revised.append(nb)               # a completed minute got a more extreme exchange bar
            sym = self.by_key[key]["symbol"]
            if self.bookcap is not None and sym in self.book_symbols and q.get("tbq") is not None and q.get("recv"):
                self.bookcap.offer(sym, q)
            if revised:
                now_utc = datetime.now(UTC).isoformat(timespec="seconds")
                for r in self.runners:
                    if r.retest_revised and r.open_positions(sym):
                        for nb in revised:
                            r.on_revised_bar(sym, nb, now_utc)
            # depth-only update (same trade, new book): TR60 challengers read the book; its LTP is an old trade
            if tick == "duplicate" and q.get("recv") and q.get("tbq") is not None:
                now_utc = datetime.now(UTC).isoformat(timespec="seconds")
                for r in self.runners:
                    if r.book_rule and r.open_positions(sym):
                        r.on_book(sym, q, to_ist(self.clock()), now_utc)
            # positions only see accepted, in-order, in-session trades (no stale or out-of-order prices)
            if tick == "accepted" and q.get("recv"):
                if self.core_paper is not None:
                    self.core_paper.offer_quote(sym, q)
                now_utc = datetime.now(UTC).isoformat(timespec="seconds")
                for r in self.runners:
                    if any(p["symbol"] == sym for p in r.positions.values()) or (
                            r.pending_entries and any(c["call"]["symbol"] == sym for c in r.pending_entries.values())):
                        entry_bars = [b for b in ib.m1.values() if b.start.date() == q["recv"].date()
                                      and b.end <= q["recv"]]
                        if self.protect and self.warming and key not in self.protected_ready:
                            entry_bars = []     # today's bars incomplete (restart gap): the trade alone is tested
                        before = {p["id"]: p["paper_state"] for p in r.open_positions(sym)}
                        r.on_quote(sym, q, entry_bars, now_utc, self.cfg.stale_after_s)
                        if before:
                            self._note_exits(r, sym, before, "exit_decision_ms", q["recv"], path="quote")

    def _index_bar(self, key, q):
        """INDEX_BARS_V1: same bar builder as stocks (ticks, superseded by the exchange i1 bar). Research capture only;
        a failure here is logged and never reaches the quote path."""
        if self.index_bars is None:
            return
        ib = self.index_bars.get(key)
        if ib is None:
            return
        try:
            if q.get("ltt") and q.get("ltp") is not None:
                ib.on_tick(q["ltt"], q["ltp"], None)
            for b in q.get("i1") or []:
                if None in (b.get("open"), b.get("high"), b.get("low"), b.get("close")):
                    continue
                s = to_ist(b["start"])
                ib.m1[s] = Bar(s, 1, b["open"], b["high"], b["low"], b["close"], 0, "feed_i1")
        except Exception:
            log.exception("index bar capture failed for %s (ignored)", key)

    # ---------- warm-up exit protection (cfg.protect_during_warmup) ----------
    def mark_protected_ready(self, key, at=None):
        """Call only after the member's required data loaded successfully (Runtime.prioritise_open_positions)."""
        with self.lock:
            self.protected_ready.add(key)
            self.evidence_from.setdefault(key, to_ist(at or self.clock()))

    def end_warmup(self):
        with self.lock:
            self.warming = False
            self.warm_end = to_ist(self.clock())

    def _evidence_cutoff(self, key, now):
        """Bars ending at/before this instant were not observed in time by this process (restart gap or delayed
        download). Members never made protection-ready get the warm-up end (or `now` during the catch-up step)."""
        return max(self.started_at, self.evidence_from.get(key) or self.warm_end or to_ist(now))

    def protection_status(self):
        return {"enabled": self.protect, "identity": PROTECT_IDENTITY if self.protect else None,
                "activated_ist": self.started_at.isoformat() if self.protect else None, "warming": self.warming,
                "always": list(PROTECT_ALWAYS), "per_member_when_ready": list(PROTECT_PER_MEMBER),
                "deferred_until_ready": list(PROTECT_DEFERRED),
                "ready_members": len(self.protected_ready),
                "evidence_from": {k: v.isoformat() for k, v in sorted(self.evidence_from.items())}}

    def _note_exits(self, r, sym, before, lat_key, t0, path=None):
        """Record latency for positions of `sym` that froze or went EXIT PENDING since `before` (ids, states).
        (TIMING-TRACE-V1 exit attribution is done by the runner/ledger wrappers, not here.)"""
        now = to_ist(self.clock())
        for p in r.positions.values():
            if p["symbol"] == sym and p["id"] in before and (p["return_frozen"] or p["paper_state"] != before[p["id"]]):
                if lat_key:
                    self.lat[lat_key].append((now - t0).total_seconds() * 1000)

    def protective_step(self, now=None):
        """Warm-up exit protection: before the universe is ready, evaluate OPEN positions only at each due minute -
        completed-bar evidence and the trail only for members whose data loaded (bars not observed in time are offline
        evidence), the time exit and staleness for all. Exit families, health/structure checks and standing-book
        signals are DEFERRED until ready (PROTECT_DEFERRED): their inputs are the universe-wide snapshot. No entries or
        evidence rows; the entry cursor is untouched."""
        if not self.protect:
            return
        now = to_ist(now or self.clock())
        if now.date() != self.session:
            return
        open_, close = session_bounds(self.session)
        B = self.protect_boundary + timedelta(minutes=1) if self.protect_boundary else open_ + timedelta(minutes=1)
        while B <= close and B + timedelta(seconds=GRACE_S) <= now:
            self._protect(B, now)
            self.protect_boundary = B
            B += timedelta(minutes=1)

    def _protect(self, B, now):
        now_utc = datetime.now(UTC).isoformat(timespec="seconds")
        with self.lock:
            for r in self.runners:
                for sym in sorted({p["symbol"] for p in r.open_positions()}):
                    m = self.by_symbol.get(sym)
                    ib = self.bars.get(m["instrument_key"]) if m else None
                    if ib is None or m["instrument_key"] not in self.protected_ready:
                        continue
                    before = {p["id"]: p["paper_state"] for p in r.open_positions(sym)}
                    done = [b for b in ib.minute_bars(B) if b.start.date() == B.date()]
                    cut = self._evidence_cutoff(m["instrument_key"], now)
                    r.on_offline_bars(sym, done, min(B, cut), now, now_utc)
                    if B > cut:
                        r.on_bars(sym, done, B, now_utc)
                        qa = self.asof_quote(m["instrument_key"], B)
                        snap = build_snapshot(ib, B, self.daily.get(m["instrument_key"], []), dict(qa) if qa else None,
                                              quote_missing_reason="UNAVAILABLE_ASOF")
                        r.trail(sym, B, snap, now_utc)
                    self._note_exits(r, sym, before, "boundary_exit_lag_ms", B, path="protective_bars")
                before = {p["id"]: (p["symbol"], p["paper_state"]) for p in r.open_positions()}
                r.time_exit(B, self.quotes, now, now_utc)
                for sym in {v[0] for v in before.values()}:
                    self._note_exits(r, sym, {k: v[1] for k, v in before.items() if v[0] == sym},
                                     "boundary_exit_lag_ms", B, path="protective_time_exit")
                r.mark_stale(self.quotes, now, self.cfg.stale_after_s, now_utc)

    # ---------- clock ----------
    def boundaries_due(self, now):
        """Minute boundaries of the BOUND session only. A new calendar session needs a restart (new runners)."""
        now = to_ist(now)
        if now.date() != self.session:
            return []
        open_, close = session_bounds(self.session)
        last = self.last_boundary if (self.last_boundary and self.last_boundary.date() == self.session) else None
        out = []
        b = last + timedelta(minutes=1) if last else open_ + timedelta(minutes=1)
        while b <= close and b + timedelta(seconds=GRACE_S) <= now:
            out.append(b)
            b += timedelta(minutes=1)
        return out

    def healthy(self):
        return self.feed_state in ("LIVE", "STREAMING", "FIXTURE", "REPLAY")

    def step(self, now=None, live_override=None):
        now = to_ist(now or self.clock())
        _, close = session_bounds(self.session)
        for B in self.boundaries_due(now):
            live = self.healthy() if live_override is None else live_override
            # An evening restart is never live and never rewrites the evidence, calls or completion status persisted
            # by the process that was live (2026-10-26 21:37 restart overwrote every live funnel row and call).
            history_only = self.live_since is None and (now - close).total_seconds() > LATE_START_S
            if live and self.live_since is None and not history_only:
                self.live_since = B
            self.evaluate_boundary(B, live=bool(live and self.live_since and B >= self.live_since), now=now,
                                   persist_evidence=not history_only)
            self.last_boundary = B

    def fresh_flags(self, ib, B):
        """A timeframe is fresh at B only if its newest window was observed with zero UNKNOWN minutes."""
        def ok(minutes):
            obs, _res, unk = ib.coverage(B - timedelta(minutes=minutes), minutes)
            return obs > 0 and unk == 0
        return {"m1": (B - timedelta(minutes=1)) in ib.m1, "m5": ok(5), "m15": ok(15)}

    def evaluate_boundary(self, B, live, now, persist_evidence=True):
        t0 = datetime.now(UTC)
        tr = self.trace if self.trace.enabled else None   # TIMING-TRACE-V1 boundary phases (None = no work at all)
        mk = {"start": tr.mono()} if tr else None
        open_, _ = session_bounds(B.date())
        mins = int((B - open_).total_seconds() // 60)
        kinds = {"m1"} | ({"m5"} if mins % 5 == 0 else set()) | ({"m15"} if mins % 15 == 0 else set())
        now_utc = t0.isoformat(timespec="seconds")
        ev_rows, fun_rows = [], []
        # The desk lock is taken PER MEMBER (not for the whole boundary) so feed messages - stops, book observations,
        # pending-exit prices - are not queued behind a multi-second evaluation (freeze epoch 2026-10-22).
        with self.lock:
            if "m5" in kinds:
                self.market["regime"] = self.regime(B)
            if self.core_paper is not None:
                pairs = getattr(self.core_paper, "held_pairs", frozenset())
                for r in self.runners:
                    r.core_held_pairs = pairs if "m5" in kinds else frozenset()
        held_max = 0.0
        if tr:
            mk["member_loop_begin"] = tr.mono()
        for m in self.members:
            t_m = time.monotonic()
            with self.lock:
                key, sym = m["instrument_key"], m["symbol"]
                core = m.get("core", True)
                if not core and key not in self.warm:
                    continue                          # extension member still warming up: never evaluated
                ib = self.bars[key]
                if not ib.m1:
                    continue
                q = self.quotes.get(key)            # CURRENT quote: only for post-qualification pricing
                qa = self.asof_quote(key, B)          # as-of quote: the only quote allowed into the B snapshot
                snap = build_snapshot(ib, B, self.daily.get(key, []), dict(qa) if qa else None,
                                      quote_missing_reason="UNAVAILABLE_ASOF")
                snap.asof_quote_ltt = qa["ltt"] if qa else None
                self.snapshots[sym] = (B, snap)
                fresh = self.fresh_flags(ib, B)
                for r in self.runners:
                    if not core and not r.extended:
                        continue
                    rows, _detail = r.eval_families(sym, B, snap, kinds, live, fresh)
                    ev_rows.extend(rows)
                    if live:
                        r.on_exit_events(sym, B, q, now, now_utc)
                    if r.open_positions(sym):
                        done = [b for b in ib.minute_bars(B) if b.start.date() == B.date()]
                        cut = self._evidence_cutoff(key, now) if self.protect else None
                        if self.protect:                    # bars not observed in time: never backdated fills
                            r.on_offline_bars(sym, done, min(B, cut), now, now_utc)
                        if not self.protect or B > cut:
                            r.on_bars(sym, done, B, now_utc)   # consume evidence under the CURRENT stop first
                    if not self.protect or B > self._evidence_cutoff(key, now):
                        r.trail(sym, B, snap, now_utc)     # offline favourable moves arm nothing
                    if live and "m5" in kinds and r.health_cfg and r.open_positions(sym):
                        r.health_check(sym, B, snap, q, now, now_utc)
                    if "m5" in kinds:
                        fun_rows.extend(r.evaluate_bucket(sym, key, B, snap, q, live, now))
            held_max = max(held_max, time.monotonic() - t_m)
            # Python locks are not fair: hand the lock to waiting feed threads between members (bounded pause)
            deadline = time.monotonic() + 0.05
            while self._feed_waiting > 0 and time.monotonic() < deadline:
                time.sleep(0.0005)
        self.lat["member_lock_ms"].append(held_max * 1000)
        if tr:
            mk["member_loop_end"] = mk["final_lock_requested"] = tr.mono()
            mk["deadline_ns"] = 0
        with self.lock:
            if tr:
                mk["final_lock_acquired"] = tr.mono()
            if self.core_paper is not None and "m5" in kinds and persist_evidence:
                try:
                    self.core_paper.offer_boundary([(r, r.core_observations if r.core_observer_bucket == iso(B) else []) for r in self.runners], B, live)
                except Exception:
                    log.exception("Core observer failed; baseline candidate selection unchanged")
                    self.core_paper.error = "Core candidate observer error; new admissions paused"
            for r in self.runners:
                if "m5" in kinds:
                    r.finalize_boundary(B, now_utc)
                if tr:
                    d0 = tr.mono()
                r.time_exit(B, self.quotes, now, now_utc)
                if tr:
                    mk["deadline_ns"] += tr.mono() - d0
                r.mark_stale(self.quotes, now, self.cfg.stale_after_s, now_utc)
            if tr:
                mk["persist_begin"] = tr.mono()
            if persist_evidence:
                self.ledger.add_events(ev_rows)
                self.ledger.add_funnel(fun_rows)
            if "m5" in kinds and persist_evidence:
                for r in self.runners:
                    for c in r.calls.values():
                        self.ledger.upsert_call(c, now_utc)
                    summ = r.summary(iso(now))
                    # as-of facts for governance: a session counts as completed only once 15:30 was evaluated live
                    summ.update(as_of_boundary=iso(B), live_since=iso(self.live_since),
                                session_complete=bool(live and B >= session_bounds(B.date())[1]))
                    self.ledger.save_summary(r.summary_id, r.session, summ, now_utc)
            self._persist_candles(B)
            self.book_symbols = {p["symbol"] for r in self.runners if getattr(r, "book_rule", None)
                                 for p in r.open_positions()}
            if tr:
                mk["persist_end"] = tr.mono()
                self.trace_keys = {self.by_symbol[p["symbol"]]["instrument_key"] for r in self.runners
                                   for p in r.open_positions() if p["symbol"] in self.by_symbol}
        self.last_eval_utc = datetime.now(UTC).isoformat(timespec="seconds")
        self.last_eval_ms = int((datetime.now(UTC) - t0).total_seconds() * 1000)
        self.lat["boundary_ms"].append(self.last_eval_ms)
        if tr:
            end = tr.mono()
            tr.emit("boundary", boundary=B.isoformat(), kinds=sorted(kinds), live=bool(live), persist_evidence=bool(persist_evidence),
                    members=len(self.members), start_ns=mk["start"], end_ns=end, total_ns=end - mk["start"],
                    member_loop_ns=mk["member_loop_end"] - mk["member_loop_begin"], member_lock_max_ns=int(held_max * 1e9),
                    final_lock_wait_ns=mk["final_lock_acquired"] - mk["final_lock_requested"],
                    final_lock_hold_ns=end - mk["final_lock_acquired"], deadline_ns=mk["deadline_ns"],
                    persist_ns=mk["persist_end"] - mk["persist_begin"],
                    deadline_prepass=bool(getattr(self.cfg, "deadline_prepass", False)),
                    note="phases nest inside total_ns; member_loop includes feed hand-off pauses; not disjoint costs")

    def latency(self):
        """Measured (not projected) latency distributions over the recent window, in ms."""
        def pct(xs, q):
            xs = sorted(xs)
            return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None
        out = {}
        for k, v in self.lat.items():
            v = list(v)
            out[k] = {"n": len(v), "p50": pct(v, .5), "p95": pct(v, .95), "p99": pct(v, .99), "max": round(max(v), 1) if v else None}
        out["bookcap"] = dict(self.bookcap.stats) if self.bookcap else None
        if self.trace.enabled:
            out["timing_trace"] = self.trace.stats()       # visible drop counts: coverage is never silently claimed
        return out

    def quote_snapshot(self, symbols, limit=200):
        """Bounded read-only quote service for local consumers (Chartink paper bridge). No account data."""
        now = datetime.now(UTC)
        out = {}
        with self.lock:
            for sym in list(symbols)[:limit]:
                m = self.by_symbol.get(sym)
                q = self.quotes.get(m["instrument_key"]) if m else None
                if not m:
                    out[sym] = {"status": "UNMAPPED"}
                    continue
                if not q or q.get("ltp") is None or q.get("ltt") is None:
                    out[sym] = {"status": "UNKNOWN", "instrument_key": m["instrument_key"]}
                    continue
                out[sym] = {"status": "OK", "provider": "upstox_feed_v3", "instrument_key": m["instrument_key"],
                            "ltp": q["ltp"], "ltt": q["ltt"].isoformat(), "recv": q["recv"].isoformat() if q.get("recv") else None,
                            "age_s": round((now - q["ltt"]).total_seconds(), 3), "tbq": q.get("tbq"), "tsq": q.get("tsq"),
                            "book_meaning": "standing total bid/ask quantity (not executed flow)"}
        return {"as_of": now.isoformat(), "quotes": out, "limit": limit}

    REGIME_INDEX_MAX_AGE_S = 120     # index evidence older than this at B -> unknown regime (blocks new entries only)
    REGIME_STOCK_MAX_AGE_S = 900     # a core stock counts in breadth only if its as-of trade is this fresh at B

    def regime(self, B):
        """Market direction AS OF boundary B (freeze epoch 2026-10-22): NIFTY 50 % vs previous close from the latest index
        quote whose exchange time is at/before B and at most REGIME_INDEX_MAX_AGE_S old; breadth = share of CORE stocks above
        previous close using as-of quotes (trade at/before B) no older than REGIME_STOCK_MAX_AGE_S. Never a later quote.
        Index quotes carry no traded volume, so no index VWAP exists and none is invented."""
        adv = n = 0
        for m in self.members:
            if not m.get("core", True):
                continue
            q = self.asof_quote(m["instrument_key"], B)
            if not q or q.get("ltp") is None or not q.get("cp") or (B - q["ltt"]).total_seconds() > self.REGIME_STOCK_MAX_AGE_S:
                continue
            n += 1
            adv += q["ltp"] > q["cp"]
        iq = None
        for x in reversed(self.index_hist.get("NSE_INDEX|Nifty 50", ())):
            t = x.get("ltt") or x.get("recv")
            if t is not None and t <= B:
                iq = x if (B - t).total_seconds() <= self.REGIME_INDEX_MAX_AGE_S else None
                break
        ip = 100.0 * (iq["ltp"] / iq["cp"] - 1) if iq and iq.get("ltp") and iq.get("cp") else None
        it = (iq.get("ltt") or iq.get("recv")) if iq else None
        return {"as_of": iso(B), "index": "NIFTY 50", "index_pct": round(ip, 3) if ip is not None else None,
                "index_time": it.isoformat() if it else None, "index_age_s": round((B - it).total_seconds(), 1) if it else None,
                "index_quote_recv": iso(iq["recv"]) if iq and iq.get("recv") else None,
                "adv_share": round(adv / n, 4) if n else None, "advancing": adv, "n": n,
                "policy": "as-of B; index age <= %ds; stock age <= %ds" % (self.REGIME_INDEX_MAX_AGE_S, self.REGIME_STOCK_MAX_AGE_S)}

    def _persist_candles(self, B):
        """Persist completed 1m bars once (bounded writes)."""
        for key, ib in self.bars.items():
            since = self.saved_through.get(key)
            done = [b for b in ib.m1.values() if b.end <= B and b.start.date() == B.date() and (since is None or b.start > since)]
            if done:
                self.ledger.save_candles(key, done)
                self.saved_through[key] = max(b.start for b in done)
        if self.index_bars is not None:                      # INDEX_BARS_V1 (flag ON only)
            try:
                for key, ib in self.index_bars.items():
                    since = self.saved_through.get(key)
                    done = [b for b in ib.m1.values()
                            if b.end <= B and b.start.date() == B.date() and (since is None or b.start > since)]
                    if done:
                        self.ledger.save_candles(key, [Bar(b.start, 1, b.open, b.high, b.low, b.close, 0, INDEX_BAR_SOURCE)
                                                       for b in done])
                        self.saved_through[key] = max(b.start for b in done)
            except Exception:
                log.exception("index bar persistence failed (ignored; trading paths unaffected)")

    # ---------- views ----------
    def status(self):
        now = self.clock()
        open_, close = session_bounds(now.date())
        st = self.feed_state
        if now.date() != self.session:
            st = "SESSION CLOSED"
            self.last_error = "bound to session %s; restart the app for %s" % (self.session, now.date())
        elif getattr(self, "holiday", None):
            st = "SESSION CLOSED"
        elif getattr(self, "bootstrap_failed", None):
            st = "BOOTSTRAP FAILED"
        elif st in ("STREAMING", "LIVE"):
            newest = max((q["recv"] for q in self.quotes.values()), default=None)
            if now < open_ - timedelta(minutes=15) or now > close or now.weekday() >= 5:
                st = "SESSION CLOSED"
            elif now < open_:
                st = "PRE-OPEN"
            elif newest is None or (now - newest).total_seconds() > self.cfg.stale_after_s:
                st = "DATA STALE"
            elif now < open_ + timedelta(minutes=5, seconds=GRACE_S):
                st = "WAITING FOR FIRST BUCKET"
            elif self.live_since is None:
                # streaming, but no boundary has been evaluated live yet (restart backfill / warm-up): trades through
                # the existing stop still exit, while trail, exit-family and time-exit checks resume at the first
                # live boundary. Not LIVE.
                st = "WARMING UP"
            else:
                st = "LIVE"
        return {"feed_state": st, "provider": self.provider, "session_date": str(self.session),
                "last_boundary": iso(self.last_boundary), "live_since": iso(self.live_since),
                "last_eval_utc": self.last_eval_utc, "last_eval_ms": self.last_eval_ms,
                "universe_size": len(self.members), "quotes": len(self.quotes),
                "feed_health": self.feed_health, "ledger_health": getattr(self.ledger, "health", None),
                "last_error": self.last_error,
                "live_broker_execution": False, "strategies": [{"id": r.name, "version": r.version, "hash": r.hash,
                                                                 "role": r.rs["role"]} for r in self.runners]}
