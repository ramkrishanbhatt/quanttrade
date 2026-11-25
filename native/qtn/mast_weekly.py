"""MAST_WEEKLY_ONLY_V1 - Upstox adapter (paper, research). Never places orders.

  python3 -m qtn.mast_weekly refresh-states [--config PATH] [--limit N]   read-only Upstox weekly candles -> states
  python3 -m qtn.mast_weekly run [--once] [--interval 30]                  quotes from the local /api/quotes bridge;
                                                                           re-fetches weekly states itself once a new week completes
  python3 -m qtn.mast_weekly replay [--out DIR]                            historical replay on cached weekly bars
  python3 -m qtn.mast_weekly status
  python3 -m qtn.mast_weekly coverage                                      read-only: which MAST symbols the desk can quote

The config is read from rules/staging_mast_weekly/ (never auto-loaded; rules/staging/ holds engine-schema rulesets). `run` is the activation step and needs explicit approval.
State files: data/mast_weekly/ (weekly bar cache, states_latest.json - also read by the Chartink adapter - and the
ledger mast_weekly_only_v1_<hash>.sqlite3).
"""
import argparse
import gzip
import json
import sys
import uuid
import time as _time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urlencode

from . import mast_core as mc
from .config import APP_ROOT, Config

DEFAULT_CONFIG = APP_ROOT / "rules" / "staging_mast_weekly" / "mast_weekly_only_v1.json"
SOURCE_LABEL = "UPSTOX_WEEKLY_CANDLES"


def load_config(path=None):
    return json.loads(Path(path or DEFAULT_CONFIG).read_text())


def state_dir(cfg_obj=None):
    d = (cfg_obj or Config()).data_dir / "mast_weekly"
    d.mkdir(parents=True, exist_ok=True)
    return d


def universe(data_dir):
    """Native universe: Nifty Total Market list mapped through the instrument master, plus request-file extras."""
    import csv
    inst = {r["trading_symbol"]: r["instrument_key"] for r in json.loads((data_dir / "instruments_NSE.json").read_text())
            if r.get("instrument_type") == "EQ"}
    syms = []
    with open(data_dir / "ind_niftytotalmarket_list.csv") as f:
        for row in csv.DictReader(f):
            s = (row.get("Symbol") or "").strip()
            if s:
                syms.append(s)
    req = data_dir / "mast_weekly" / "extra_symbols_requested.json"
    if req.exists():
        syms += [s for s in json.loads(req.read_text()).get("symbols", []) if s not in syms]
    return {s: inst[s] for s in syms if s in inst}, [s for s in syms if s not in inst]


def candles_to_bars(rows):
    return [{"week_start": r[0][:10], "open": r[1], "high": r[2], "low": r[3], "close": r[4], "volume": r[5]}
            for r in sorted(rows, key=lambda r: r[0])]


def nse_holidays(client):
    out = []
    try:
        for h in client.holidays():
            closed = h.get("closed_exchanges") or []
            if "NSE" in closed and h.get("date"):
                out.append(h["date"][:10])
        return out, "UPSTOX_HOLIDAYS"
    except Exception as e:                                   # pragma: no cover - network
        return [], "CALENDAR_ASSUMED (holiday fetch failed: %s)" % type(e).__name__


def latest_completed_week(now):
    return (mc.iso_monday(now.date()) - timedelta(days=7)).isoformat()


def _load_json_gz(path):
    with gzip.open(path, "rt") as f:
        return json.load(f)


def refresh_states(cfg, limit=None, now=None, ledger=True, from_cache=False, symbols=None, client=None, d=None,
                   keys=None):
    """Fetch weekly candles and recompute states. `symbols` limits the fetch to a subset (targeted retry); every
    other symbol keeps its cached bars. A failed fetch keeps the previous bars and is marked FAILED_STALE, so it is
    retried and never silently dropped. from_cache: recompute from the cache only (no network).
    `client`, `d` and `keys` are injectable for tests."""
    c = None if (d is not None and keys is not None) else Config()
    d = d or state_dir(c)
    now = now or datetime.now(mc.IST)
    cache_f = d / "weekly_bars_latest.json.gz"
    cache = _load_json_gz(cache_f) if cache_f.exists() else {"bars": {}, "fetch": {}}
    prev = json.loads((d / "states_latest.json").read_text()) if (d / "states_latest.json").exists() else {}
    if from_cache:
        now = datetime.fromisoformat(cache["as_of"])
    elif client is None:
        from .upstox import UpstoxClient
        client = UpstoxClient(c)
    if keys is None:
        keys, unmapped = universe(c.data_dir)
    else:
        unmapped = []
    items = sorted(keys.items())[:limit] if limit else sorted(keys.items())
    want = latest_completed_week(now)
    to_d = now.date().isoformat()
    from_d = (now.date() - timedelta(days=3650)).isoformat()
    raw, fetch = dict(cache.get("bars", {})), dict(cache.get("fetch", {}))
    prev_forming = (prev.get("forming_provisional") or {}).get("states", {})
    states, errors, forming, refreshed = {}, {}, {}, []
    for sym, key in items:
        allb = None
        if not from_cache and (symbols is None or sym in symbols):
            try:
                allb = mc.valid_bars(candles_to_bars(client.historical_candles(key, "weeks", 1, to_d, from_d)))
                raw[sym] = mc.completed_weeks(allb, now)
                # Freshness is the data itself, not HTTP success: the latest completed candle must be the wanted week.
                have = raw[sym][-1]["week_start"] if raw[sym] else None
                fetch[sym] = {"status": "OK" if (have or "") >= want else "DATA_BEHIND", "fetched_for_week": have,
                              "wanted_week": want, "fetched_at": now.isoformat()}
                if fetch[sym]["status"] == "DATA_BEHIND":
                    errors[sym] = "latest completed candle %s, expected %s" % (have, want)
                refreshed.append(sym)
            except Exception as e:
                errors[sym] = str(e)[:200]
                fetch[sym] = dict(fetch.get(sym, {}), status="FAILED_STALE", last_error=errors[sym],
                                  failed_at=now.isoformat())
        if sym not in raw:
            states[sym] = {"state": mc.UNKNOWN, "reason": "FETCH_ERROR" if sym in errors else "NO_BARS",
                           "fetch_status": fetch.get(sym, {}).get("status", "NEVER_FETCHED")}
            continue
        bars = mc.completed_weeks(raw[sym], now)
        if allb is not None and len(allb) > len(bars):       # forming week: provisional display/audit only
            fs = mc.weekly_states(allb, cfg)[-1]
            forming[sym] = {k: fs[k] for k in ("week_start", "close", "ma", "st", "direction", "state")}
        elif sym in prev_forming and allb is None:
            forming[sym] = prev_forming[sym]
        ws = mc.weekly_states(bars, cfg) if bars else []
        if not ws:
            states[sym] = {"state": mc.UNKNOWN, "reason": "NO_BARS", "fetch_status": fetch.get(sym, {}).get("status")}
            continue
        last = dict(ws[-1])
        last["fresh"] = mc.fresh_signal(ws, len(ws) - 1)
        last["prev_state"] = ws[-2]["state"] if len(ws) > 1 else mc.UNKNOWN
        last["bars"] = len(ws)
        last["instrument_key"] = key
        last["fetch_status"] = fetch.get(sym, {}).get("status", "CACHED")
        last["fetched_for_week"] = fetch.get(sym, {}).get("fetched_for_week")
        states[sym] = last
    pub_id = "%s|%s" % (now.isoformat(), uuid.uuid4().hex[:12])   # same id in cache and state file
    if from_cache:
        holidays, cal = prev.get("holidays", []), prev.get("calendar", "CALENDAR_ASSUMED")
        if cache_f.exists():                                 # re-stamp the cache so both files share the id
            tmp = cache_f.with_suffix(".tmp")
            with gzip.open(tmp, "wt") as f:
                json.dump(dict(cache, publication_id=pub_id), f)
            tmp.replace(cache_f)
    else:
        holidays, cal = nse_holidays(client) if hasattr(client, "holidays") else ([], "CALENDAR_ASSUMED")
        if not holidays and prev.get("holidays"):
            holidays, cal = prev["holidays"], prev.get("calendar", cal)
        tmp = cache_f.with_suffix(".tmp")
        with gzip.open(tmp, "wt") as f:
            json.dump({"as_of": now.isoformat(), "bars": raw, "fetch": fetch, "publication_id": pub_id}, f)
        tmp.replace(cache_f)
    stale = sorted(s for s in states if (fetch.get(s, {}).get("fetched_for_week") or "") < want)
    current = [fetch[s]["fetched_for_week"] for s in states if fetch.get(s, {}).get("fetched_for_week")]
    doc = {"strategy": cfg["id"], "config_hash": mc.config_hash(cfg), "source": SOURCE_LABEL, "as_of": now.isoformat(),
           "publication_id": pub_id,
           # the week EVERY symbol is current through (min), not the newest any symbol reached
           "completed_through_week": (want if not stale else (min(current) if current else None)),
           "wanted_week": want, "stale_symbols": stale, "fetch": {s: fetch[s] for s in states if s in fetch},
           "rule": "completed ISO weeks only; forming week dropped", "holidays": holidays, "calendar": cal,
           "unmapped_symbols": unmapped, "fetch_errors": errors, "states": states,
           "forming_provisional": {"note": "forming week, broker candle through the previous session; NEVER acted on",
                                   "states": forming}}
    tmp = d / "states_latest.tmp"
    tmp.write_text(json.dumps(doc, indent=1, default=str))
    tmp.replace(d / "states_latest.json")
    if ledger:
        book = open_book(cfg, holidays, d)
        ingest_pending(cfg, book, now, d)
    return doc


def read_snapshot(d, tries=5, pause=0.2, sleep=None):
    """One consistent publication: (publication_id, cache_doc, state_doc), or None if the cache and state file still
    describe different refreshes after `tries` reads (a writer is between its two renames; retry next cycle).
    Files written before mast-runner-2 carry no id on either side and are accepted as one legacy snapshot."""
    sleep = sleep or _time.sleep
    cache_f, meta_f = d / "weekly_bars_latest.json.gz", d / "states_latest.json"
    for i in range(tries):
        if not cache_f.exists():
            return None
        cache = _load_json_gz(cache_f)
        meta = json.loads(meta_f.read_text()) if meta_f.exists() else {}
        a, b = cache.get("publication_id"), meta.get("publication_id")
        if a == b:
            return (a or "legacy|%s" % cache.get("as_of"), cache, meta)
        if i + 1 < tries:
            sleep(pause)
    return None


def ingest_pending(cfg, book, now, d=None, symbols=None, snapshot=None):
    """Ledger stage, separate from fetch completion: ingest every cached symbol whose latest completed week is newer
    than the last week the ledger processed for it. Uses cached bars only (no download), so a ledger failure after a
    successful fetch is retried on the next cycle. Returns the symbols ingested.
    snapshot: a read_snapshot() result. The runner passes the snapshot it read BEFORE taking `now`, so the data
    ingested is exactly the data that existed at the observation time (never a later publication)."""
    d = d or state_dir()
    if snapshot is not None:
        _, cache_doc, meta_doc = snapshot
        raw = cache_doc.get("bars", {})
        forming = (meta_doc.get("forming_provisional") or {}).get("states", {})
    else:
        raw = _load_json_gz(d / "weekly_bars_latest.json.gz").get("bars", {})
        meta_f = d / "states_latest.json"
        forming = ((json.loads(meta_f.read_text()).get("forming_provisional") or {}).get("states", {})
                   if meta_f.exists() else {})
    done = []
    for sym in sorted(symbols if symbols is not None else raw):
        bars = mc.completed_weeks(raw.get(sym) or [], now)
        if not bars:
            continue
        last = book._last_ingested_week(sym)
        if last is not None and last >= bars[-1]["week_start"]:
            continue
        book.ingest_completed(sym, mc.weekly_states(bars, cfg), now)
        if sym in forming:
            book.record_provisional(sym, forming[sym], now)
        done.append(sym)
    book.expire_due(now)
    return done


def open_book(cfg, holidays=(), d=None):
    d = d or state_dir()
    return mc.MastWeeklyBook(d / ("mast_weekly_only_v1_%s.sqlite3" % mc.config_hash(cfg)), cfg, SOURCE_LABEL, holidays)


def fetch_quotes(symbols, base="http://127.0.0.1:8788"):
    out = {}
    syms = sorted(set(symbols))
    for i in range(0, len(syms), 200):
        with urlopen("%s/api/quotes?%s" % (base, urlencode({"symbols": ",".join(syms[i:i + 200])})), timeout=10) as r:
            out.update(json.loads(r.read().decode()).get("quotes", {}))
    return out


def refresh_targets(now, d=None, held=()):
    """Symbols whose last successful fetch is older than the latest completed ISO week (failed ones included),
    held symbols first. None = no usable state file, do a full refresh."""
    f = (d or state_dir()) / "states_latest.json"
    if not f.exists():
        return None
    doc = json.loads(f.read_text())
    want = latest_completed_week(now)
    if "fetch" not in doc:                                   # pre-review state file: all or nothing
        return None if (doc.get("completed_through_week") or "") < want else []
    fetch = doc["fetch"]
    stale = [s for s in doc.get("states", {}) if (fetch.get(s, {}).get("fetched_for_week") or "") < want]
    held = set(held)
    return sorted(stale, key=lambda s: (s not in held, s))


def needs_refresh(now, d=None):
    """True when any symbol still lacks the latest completed ISO week."""
    t = refresh_targets(now, d)
    return t is None or bool(t)


def run_once(cfg, book, now=None, clock=None):
    """Quote stage. `clock` (preferred) is read AFTER the quote fetch returns, so every quote is judged against the
    time the decision is actually made - never against a timestamp taken before a slow operation."""
    clock = clock or (lambda: now or datetime.now(mc.IST))
    book.expire_due(clock())
    syms = {s["symbol"] for s in book.signals("PENDING")} | {p["symbol"] for p in book.positions(("OPEN", "EXIT_PENDING", "EXITED"))}
    if not syms:
        return {"symbols": 0}
    from . import paper_quantity as pq
    policy = pq.load_policy(clock())
    if policy:                                               # PAPER_LIQUIDITY_MAX_V1: exits first, sized later fills
        from . import mast_sized
        ident = pq.identity(policy, pq.native_files(Path(__file__).parent) + [Path(__file__).parent / 'mast_sized.py'])
        res, quotes, info = mast_sized.run_sized(book, syms, fetch_quotes, clock,
                                                 lambda s, t: pq.remote_for(s, t), ident)
        res["_coverage"] = quote_coverage(syms, quotes)
        res["_paper_quantity"] = info
        return res
    quotes = fetch_quotes(syms)
    decided = clock()                                        # fresh decision clock, taken after the fetch
    res = {}
    for s in sorted(syms):
        q = quotes.get(s) or {}
        res[s] = book.on_quote(s, q if q.get("status") == "OK" else None, decided) or "APPLIED"
    res["_coverage"] = quote_coverage(syms, quotes)
    res["_decided_at"] = decided.isoformat()
    return res


def quote_coverage(symbols, quotes):
    """Which requested symbols the desk could not quote (UNMAPPED = outside the native desk universe)."""
    miss = {}
    for s in sorted(set(symbols)):
        st = (quotes.get(s) or {}).get("status") or "MISSING"
        if st != "OK":
            miss[s] = st
    n = len(set(symbols))
    return {"requested": n, "ok": n - len(miss), "not_ok": miss,
            "coverage_pct": round(100.0 * (n - len(miss)) / n, 1) if n else None}


HEALTH_FILE = "runner_health.json"

# Runner-behaviour identity (engineering only; trading rules, mast_core and the config hash are unchanged).
RUNNER_POLICY = ("mast-runner-2-2026-11-09 (weekly refresh off the quote path, held symbols first, chunked atomic "
                 "publication, one shared API client; fresh decision clocks after every blocking step)")


def _wall_clock():
    return datetime.now(mc.IST)


class RefreshWorker:
    """Weekly-candle refresh that never blocks quote handling or open-position monitoring (2026-11-09 fix).

    On 9 Nov 2026 a full refresh of ~1,279 symbols ran inside the cycle, throttled by the 900-requests/30-min
    limiter (~32 min). No quote was evaluated meanwhile, and the stale cycle timestamp made genuinely current
    quotes look FUTURE_QUOTE. Here the refresh runs in one background thread:
      * held symbols (open / exit-pending positions) are fetched and published first, then the rest in chunks;
      * every chunk is published by refresh_states (cache and state file each written to a temp file and renamed),
        so readers - this runner's ledger stage and the Chartink adapter - only ever see whole files;
      * one API client (one rate limiter) is shared by all chunks, so chunking never multiplies the request budget;
      * the worker never touches the paper ledger; ingestion stays on the runner thread.
    `threaded=False` runs inline (tests and the one-shot CLI)."""

    def __init__(self, cfg, clock=None, d=None, chunk=300, threaded=True, refresh_kwargs=None, client_factory=None):
        import threading
        self.cfg, self.clock, self.d, self.chunk, self.threaded = cfg, clock or _wall_clock, d, int(chunk), threaded
        self.kw = dict(refresh_kwargs or {})
        self.client_factory = client_factory
        self._lock = threading.Lock()
        self._threading = threading
        self.thread = None
        self.state = {"running": False, "runs": 0, "started_at": None, "finished_at": None, "chunks_published": 0,
                      "symbols_total": None, "symbols_done": 0, "stale": None, "fetch_errors": None,
                      "last_error": None, "policy": RUNNER_POLICY}

    def busy(self):
        with self._lock:
            return self.state["running"]

    def status(self):
        with self._lock:
            return dict(self.state)

    def finished_at(self):
        with self._lock:
            v = self.state["finished_at"]
        return datetime.fromisoformat(v) if v else None

    def start(self, targets, n_held=0):
        """targets: refresh_targets() output (held symbols first) or None for a full refresh. Returns False, and
        starts nothing, if a refresh is already running (no duplicate fetchers)."""
        with self._lock:
            if self.state["running"]:
                return False
            self.state.update(running=True, runs=self.state["runs"] + 1, started_at=self.clock().isoformat(),
                              finished_at=None, chunks_published=0, symbols_done=0, last_error=None,
                              symbols_total=None if targets is None else len(targets), stale=None, fetch_errors=None)
        args = (None if targets is None else list(targets), int(n_held))
        if self.threaded:
            self.thread = self._threading.Thread(target=self._run, args=args, name="mast-weekly-refresh", daemon=True)
            self.thread.start()
        else:
            self._run(*args)
        return True

    def batches(self, targets, n_held=0):
        if targets is None:
            return [None]
        held, rest = targets[:n_held], targets[n_held:]
        out = [held] if held else []
        return out + [rest[i:i + self.chunk] for i in range(0, len(rest), self.chunk)]

    def _run(self, targets, n_held):
        try:
            kw = dict(self.kw)
            if self.d is not None:
                kw.setdefault("d", self.d)
            if "client" not in kw:                           # one client = one rate limiter for every chunk
                if self.client_factory is not None:
                    kw["client"] = self.client_factory()
                else:
                    from .upstox import UpstoxClient
                    kw["client"] = UpstoxClient(Config())
            for b in self.batches(targets, n_held):
                doc = refresh_states(self.cfg, now=self.clock(), symbols=None if b is None else set(b), ledger=False,
                                     **kw)
                with self._lock:
                    self.state.update(chunks_published=self.state["chunks_published"] + 1,
                                      symbols_done=self.state["symbols_done"] + (len(doc.get("states", {})) if b is None else len(b)),
                                      stale=len(doc.get("stale_symbols", [])), fetch_errors=len(doc.get("fetch_errors", {})))
        except BaseException as e:                           # recorded, never raised into the runner
            with self._lock:
                self.state["last_error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
        finally:
            with self._lock:
                self.state.update(running=False, finished_at=self.clock().isoformat())


def _cache_stamp(cache_f):
    try:
        st = cache_f.stat()
    except FileNotFoundError:
        return None
    return (st.st_mtime_ns, st.st_size)


def run_cycle(cfg, book, now, ctx):
    """One runner cycle; never blocks on the weekly refresh. Stages, each isolated (an exception is recorded as
    DEGRADED and the loop keeps going):
      1. refresh scheduling - starts the background RefreshWorker when symbols lack the latest completed week;
      2. ledger stage - ingests whatever the worker has published, observed at a fresh clock (never earlier than
         the publication it reads);
      3. quote stage - exits first, then pending entries, then marks, judged at a clock read after the fetch.
    ctx carries the worker and the last ingested cache stamp across cycles. ctx["clock"] may inject a clock;
    otherwise the clock is anchored at `now` and advances with the monotonic clock."""
    d = ctx.get("d") or state_dir()
    if ctx.get("clock") is not None:
        clock = ctx["clock"]
    else:
        m0 = _time.monotonic()
        clock = lambda: now + timedelta(seconds=_time.monotonic() - m0)      # noqa: E731
    health = {"at": now.isoformat(), "status": "OK", "errors": {}, "policy": RUNNER_POLICY}
    worker = ctx.get("worker")
    if worker is None:
        worker = ctx["worker"] = RefreshWorker(cfg, clock=ctx.get("clock") or _wall_clock, d=ctx.get("d"),
                                               chunk=ctx.get("chunk", 300), threaded=ctx.get("threaded", True),
                                               refresh_kwargs=ctx.get("refresh_kwargs"),
                                               client_factory=ctx.get("client_factory"))
    retry_s = ctx.get("retry_s", 1800)
    try:
        held = [p["symbol"] for p in book.positions(("OPEN", "EXIT_PENDING"))]
        if not worker.busy():
            targets = refresh_targets(now, d, held)
            done = worker.finished_at()
            if (targets is None or targets) and (done is None or (clock() - done).total_seconds() > retry_s):
                hs = set(held)
                worker.start(targets, n_held=0 if targets is None else sum(1 for s in targets if s in hs))
        st = worker.status()
        health["refresh"] = {k: st[k] for k in ("running", "runs", "started_at", "finished_at", "chunks_published",
                                                "symbols_total", "symbols_done", "stale", "fetch_errors", "last_error")}
        if st["last_error"]:
            health["status"] = "DEGRADED"
            health["errors"]["refresh"] = st["last_error"]
        elif not st["running"] and st["stale"]:
            health["status"] = "DEGRADED"
            health["errors"]["refresh"] = "%d symbols still stale; retry %ds after the last refresh finished" % (
                st["stale"], retry_s)
    except Exception as e:
        health["status"] = "DEGRADED"
        health["errors"]["refresh"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    try:                                                     # ledger stage: retried from cache until it succeeds
        files = (_cache_stamp(d / "weekly_bars_latest.json.gz"), _cache_stamp(d / "states_latest.json"))
        if files[0] is not None and ctx.get("ingested_files") != files:
            snap = read_snapshot(d, sleep=ctx.get("sleep"))  # 1. read one consistent publication ...
            if snap is None:
                health["status"] = "DEGRADED"
                health["errors"]["ledger"] = "cache and state file describe different refreshes; retry next cycle"
            elif ctx.get("ingested_publication") == snap[0]:
                ctx["ingested_files"] = files
            else:
                hol = snap[2].get("holidays")                # holidays travel with the published state file
                if hol:
                    book.holidays = list(hol)
                observed = clock()                           # 2. ... then take the observation time ...
                n = ingest_pending(cfg, book, observed, d, snapshot=snap)   # 3. ... and ingest exactly that data
                ctx["ingested_publication"], ctx["ingested_files"] = snap[0], files
                health["ingested"] = len(n)
                health["ingested_at"] = observed.isoformat()
                health["ingested_publication"] = snap[0]
    except Exception as e:
        health["status"] = "DEGRADED"
        health["errors"]["ledger"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    try:
        res = run_once(cfg, book, now, clock=clock)
        health["quotes"] = res.get("_coverage") if isinstance(res, dict) else None
        if isinstance(res, dict) and res.get("_decided_at"):
            health["quotes_decided_at"] = res["_decided_at"]
        health["result"] = ({k: v for k, v in res.items() if k not in ("_coverage", "_decided_at")}
                            if isinstance(res, dict) else res)
    except Exception as e:
        health["status"] = "DEGRADED"
        health["errors"]["quotes"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    try:
        tag = "RUNNING" if health["status"] == "OK" else "DEGRADED (%s)" % ", ".join(sorted(health["errors"]))
        write_view(cfg, now=now, runner="%s · last cycle %s" % (tag, now.strftime("%d %b %H:%M:%S")))
    except Exception as e:
        health["status"] = "DEGRADED"
        health["errors"]["view"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    try:                                                     # saved last, after every stage has finished
        (d / HEALTH_FILE).write_text(json.dumps(health, default=str))
    except Exception:
        pass
    return book, health


def replay_all(cfg, out_dir):
    d = state_dir()
    src = d / "weekly_bars_latest.json.gz"
    with gzip.open(src, "rt") as f:
        doc = json.load(f)
    trades = []
    coverage = {"symbols": 0, "bars": 0, "first_week": None, "last_week": None}
    for sym, bars in sorted(doc["bars"].items()):
        if not bars:
            continue
        coverage["symbols"] += 1
        coverage["bars"] += len(bars)
        fw, lw = bars[0]["week_start"], bars[-1]["week_start"]
        coverage["first_week"] = min(coverage["first_week"] or fw, fw)
        coverage["last_week"] = max(coverage["last_week"] or lw, lw)
        trades += mc.replay_symbol(sym, bars, cfg)
    summ = mc.summarize(trades)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "replay_summary.json").write_text(json.dumps({"config_hash": mc.config_hash(cfg), "bars_as_of": doc["as_of"],
                                                         "coverage": coverage, "summary": summ}, indent=1))
    with gzip.open(out / "replay_trades.json.gz", "wt") as f:
        json.dump(trades, f, default=str)
    return coverage, summ


EVIDENCE_DB = APP_ROOT.parent / "chrome_capture_test" / "quanttrade_evidence.sqlite3"
VIEW_FILE = APP_ROOT / "web" / "mast_weekly_view.json"


def write_view(cfg, now=None, runner=None):
    """Page data for web/mast_weekly.html (static file; no server change or restart). Read-only on every source;
    opens the paper ledger only if the runner already created it. Chartink listing/support columns are shown for
    comparison and context only - native entries never depend on them."""
    d = state_dir()
    now = now or datetime.now(mc.IST)
    meta = json.loads((d / "states_latest.json").read_text())
    with gzip.open(d / "weekly_bars_latest.json.gz", "rt") as f:
        bars = json.load(f)["bars"]
    states = {s: mc.weekly_states(mc.valid_bars(b), cfg) for s, b in bars.items() if mc.valid_bars(b)}
    ledger = d / ("mast_weekly_only_v1_%s.sqlite3" % mc.config_hash(cfg))
    book = mc.MastWeeklyBook(ledger, cfg, SOURCE_LABEL, meta.get("holidays", [])) if ledger.exists() else None
    disc, sup = {}, {}
    if EVIDENCE_DB.exists():
        disc = mc.chartink_discoveries(EVIDENCE_DB, (now.date() - timedelta(days=14)).isoformat())
        fresh = [s for s, st in states.items() if st and mc.fresh_signal(st, len(st) - 1) in ("long", "short")]
        sup = mc.chartink_supporting(EVIDENCE_DB, fresh, (now - timedelta(days=5)).astimezone(timezone.utc).isoformat())
    v = mc.build_view("Upstox · QuantTrade Next", cfg, states, meta, now, disc, sup, book, runner, meta.get("holidays", []))
    hf = d / HEALTH_FILE
    health = json.loads(hf.read_text()) if hf.exists() else None
    v["runner_health"] = health
    v["stale_symbols"] = meta.get("stale_symbols", [])
    unq = ((health or {}).get("quotes") or {}).get("not_ok", {})
    for side in ("long", "short"):
        for e in v["entries"].get(side, []):
            if e.get("symbol") in unq:
                e["quote_status"] = unq[e["symbol"]]
    try:   # EOD_MARK_V1 (qtn/eod_mark.py): post-session auction / last-trade mark provenance; view copy only
        from . import eod_mark
        c = Config()
        skeys = {s: (st or {}).get("instrument_key") for s, st in (meta.get("states") or {}).items()}
        elig = {}

        def eligibility(key, day):
            f = elig.setdefault(day, eod_mark.frozen_eligibility(c.data_dir, day))
            return f(key, day) if f else None
        eod_mark.overlay_mast_view(v, now=now, key_of=skeys.get, eligibility=eligibility,
                                   bars_for=lambda keys, day: eod_mark.read_bars(c.db_path, keys, day))
    except Exception as exc:
        v["eod_marks_error"] = type(exc).__name__
    v["notes"] = ["Weekly state computed natively from Upstox weekly candles (completed weeks only).",
                  "Chartink column = whether Chartink Group A/B listed the same cross; comparison only, not required here.",
                  "Support columns come from the latest Chartink capture; context only."]
    tmp = VIEW_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, default=str))
    tmp.replace(VIEW_FILE)
    return v


def main(argv=None):
    ap = argparse.ArgumentParser(prog="qtn.mast_weekly")
    ap.add_argument("cmd", choices=["refresh-states", "run", "replay", "status", "view", "coverage"])
    ap.add_argument("--config")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--no-ledger", action="store_true", help="refresh states/bars only; do not touch the paper ledger")
    ap.add_argument("--from-cache", action="store_true", help="recompute states from the cached weekly bars (no network)")
    ap.add_argument("--interval", type=int, default=30)
    ap.add_argument("--out", default=str(APP_ROOT / "data" / "mast_weekly" / "replay"))
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    if cfg["execution"].get("broker_orders"):
        sys.exit("refusing: broker_orders must be false for this experiment")
    if a.cmd == "refresh-states":
        doc = refresh_states(cfg, a.limit, ledger=not a.no_ledger, from_cache=a.from_cache)
        fresh = sorted((s, v["fresh"]) for s, v in doc["states"].items() if v.get("fresh") in ("long", "short"))
        print(json.dumps({"as_of": doc["as_of"], "symbols": len(doc["states"]), "fresh": fresh,
                          "errors": len(doc["fetch_errors"]), "calendar": doc["calendar"]}, indent=1))
    elif a.cmd == "replay":
        cov, s = replay_all(cfg, a.out)
        print(json.dumps({"coverage": cov, "all": s["all"], "long": s["long"], "short": s["short"]}, indent=1))
    elif a.cmd == "view":
        v = write_view(cfg)
        print(json.dumps({"written": str(VIEW_FILE), "completed_week": v["completed_week"],
                          "long": len(v["entries"]["long"]), "short": len(v["entries"]["short"]), "runner": v["runner"]}))
    elif a.cmd == "coverage":                                # read-only: can the desk quote every MAST symbol?
        meta = json.loads((state_dir() / "states_latest.json").read_text())
        cov = quote_coverage(meta["states"], fetch_quotes(meta["states"]))
        by = {}
        for st in cov["not_ok"].values():
            by[st] = by.get(st, 0) + 1
        print(json.dumps({"requested": cov["requested"], "ok": cov["ok"], "coverage_pct": cov["coverage_pct"],
                          "not_ok_by_status": by, "not_ok": sorted(cov["not_ok"])}, indent=1))
    elif a.cmd == "status":
        print(json.dumps(open_book(cfg).summary(), indent=1, default=str))
    else:
        meta_f = state_dir() / "states_latest.json"
        book = open_book(cfg, json.loads(meta_f.read_text()).get("holidays", []) if meta_f.exists() else [])
        ctx = {"threaded": not a.once}                       # --once: refresh inline, then one quote pass
        print(json.dumps({"at": datetime.now(mc.IST).isoformat(), "runner_policy": RUNNER_POLICY}), flush=True)
        while True:
            try:
                book, health = run_cycle(cfg, book, datetime.now(mc.IST), ctx)
                print(json.dumps(health, default=str), flush=True)
            except Exception as e:                           # last resort: never let one cycle end the runner
                print(json.dumps({"at": datetime.now(mc.IST).isoformat(), "cycle_error": repr(e)[:300]}), flush=True)
            if a.once:
                break
            _time.sleep(a.interval)


if __name__ == "__main__":
    main()
