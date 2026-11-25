"""Runtime wiring: config -> ledger -> universe/bootstrap -> desk -> feed -> engine loop.

Provider selection is explicit (QTN_PROVIDER):
  upstox  - real Upstox data; AUTH REQUIRED until a token exists; never shows LIVE without a verified stream.
  fixture - deterministic synthetic session for checks/demo; separate DB file; labelled FIXTURE everywhere.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from . import fixture, universe
from .config import APP_ROOT, Config
from .desk import BENCHMARKS, SECTOR_INDICES, Desk, subscription_index_keys
from .feed import FeedClient
from .ledger import Ledger
from .registry import known_fields
from .timeutil import IST, UTC, now_ist, session_bounds
from .upstox import AuthRequired, UpstoxClient, UpstoxError

# Warm-up exit protection data requirements (QTN_PROTECT_DURING_WARMUP). Engineering settings, not trading rules.
PROTECT_ROUNDS = 2              # protection download rounds per member (each call also has _fetch's own retries)
PROTECT_RETRY_WAIT_S = 5.0
PROTECT_MIN_DAILY = 15          # daily bars needed for ATR-based trail inputs
PROTECT_TODAY_LAG_MIN = 5       # today's last completed candle may end at most this long before now
PROTECT_GAP_WARN_MIN = 5        # an internal stretch without candles this long is reported (warning, not a gate)


def runtime_modes(cfg, trace):
    """Engineering modes persisted in the run manifest (18 Nov 2026): the same code hash can run with different
    diagnostic/ordering flags, so evidence must record which were on."""
    from .timing_trace import IDENTITY
    modes={"timing_trace": trace.describe() if trace is not None else {"identity": IDENTITY, "enabled": False},
           "deadline_prepass": bool(getattr(cfg, "deadline_prepass", False))}
    if getattr(cfg,'data_dir',None) is not None:
        from .paper_quantity import load_policy
        qp=load_policy(datetime.now(IST),cfg.data_dir)
        if qp:
            modes['paper_quantity_policy']=qp
            from .paper_quantity import identity, native_files
            from pathlib import Path as _P
            here=_P(__file__).parent
            modes['paper_quantity_identity']=identity(qp,native_files(here)+[here/'core_sized.py',here/'mast_sized.py'])
    return modes


def _valid_candles(rows):
    """Non-empty list of [ts, o, h, l, c, v, ...] with positive prices and low <= open/close <= high."""
    if not isinstance(rows, list) or not rows:
        return False
    try:
        for r in rows:
            datetime.fromisoformat(r[0])
            o, h, l, c = (float(x) for x in r[1:5])
            if min(o, h, l, c) <= 0 or not (l <= min(o, c) and max(o, c) <= h):
                return False
    except (TypeError, ValueError, IndexError):
        return False
    return True

log = logging.getLogger("qtn.app")


def superseded_hashes():
    """Config hashes that must never be loaded again (rules/SUPERSEDED.json: {hash: reason})."""
    f = APP_ROOT / "rules" / "SUPERSEDED.json"
    return json.loads(f.read_text()) if f.exists() else {}


def code_hash():
    h = hashlib.sha256()
    for p in sorted((APP_ROOT / "qtn").glob("*.py")):
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


class Runtime:
    def __init__(self, cfg: Config = None, session_date: date = None):
        self.cfg = cfg or Config()
        self.session = session_date or now_ist().date()
        if self.cfg.provider == "fixture":
            self.cfg.db_path = self.cfg.db_path.with_name("quanttrade_next_FIXTURE.sqlite3")
        self.ledger = Ledger(self.cfg.db_path)
        self.client = UpstoxClient(self.cfg)
        self.rulesets = [json.loads(self.cfg.rules_main.read_text()), json.loads(self.cfg.rules_shadow.read_text())]
        if self.cfg.rules_research and self.cfg.rules_research.exists():
            self.rulesets.append(json.loads(self.cfg.rules_research.read_text()))
        ch = getattr(self.cfg, "rules_challengers", None)
        if ch and ch.is_dir():
            for f in sorted(ch.glob("*.json")):
                rs = json.loads(f.read_text())
                if rs.get("role") == "MAIN":
                    raise RuntimeError("challenger %s must not be role=MAIN" % f.name)
                from .engine import ruleset_hash
                sup = superseded_hashes()
                if ruleset_hash(rs) in sup:
                    raise RuntimeError("challenger %s is SUPERSEDED (%s): %s. Remove it from %s"
                                       % (f.name, ruleset_hash(rs), sup[ruleset_hash(rs)], ch))
                self.rulesets.append(rs)
        if self.rulesets[0].get("role") != "MAIN":
            raise RuntimeError("QTN_RULES_MAIN must point to a role=MAIN ruleset (active mode is an explicit choice)")
        self.desk = None
        self.feed = None
        self.bootstrap_state = {"stage": "not started", "done": 0, "total": 0, "errors": []}
        self.universe = None
        self.stop = threading.Event()
        self.eod_done = False
        self.news = None
        self.context = None
        self.core = None
        self.core_error = None
        self.index_options = None          # INDEX_OPTIONS_PAPER_V1 arm; stays None while the flag is OFF

    # ---------- setup ----------
    def build_desk(self, members, provider_label):
        self.desk = Desk(self.cfg, self.ledger, members, self.rulesets, self.session, provider_label, known_fields())
        if provider_label == "upstox" and any(r.cas for r in self.desk.runners):
            from .session import SessionCalendar, load_dated_eligibility
            self.desk.set_session_calendar(SessionCalendar(load_dated_eligibility(self.cfg.data_dir, self.session)))
        if provider_label == "upstox" and any(getattr(r, "book_rule", None) for r in self.desk.runners):
            from .bookcap import BookCapture                  # bounded research evidence for book-rule rulesets only
            self.desk.bookcap = BookCapture(self.cfg.data_dir / "book")
        core_suffix = "" if provider_label == "upstox" else "_" + provider_label.upper()
        core_path = self.cfg.data_dir / "core" / ("core_paper%s.sqlite3" % core_suffix)
        if getattr(self.cfg, "core_paper_enabled", False) or core_path.exists():
            try:
                from .core_runtime import CoreRuntime
                suffix = "" if provider_label == "upstox" else "_" + provider_label.upper()
                core_args = (self.desk, self.cfg.data_dir / "core" / ("core_paper%s.sqlite3" % suffix), self.stop)
                core_kw = dict(start=provider_label == "upstox", entries_enabled=getattr(self.cfg, "core_paper_enabled", False))
                self.core = None
                if getattr(self.desk, "paper_quantity_policy", None):
                    # PAPER_LIQUIDITY_MAX_V1: a separate Core version (own hash). If it cannot start, plain V1.1 still
                    # monitors existing exposure but takes NO new entries (never silently reverts to source quantity).
                    try:
                        from .core_sized import SizedCoreRuntime
                        self.core = SizedCoreRuntime(*core_args, sizing_policy=self.desk.paper_quantity_policy,
                                                     sizer=self.desk.paper_quantity_sizer, **core_kw)
                    except Exception:
                        log.exception("sized Core unavailable; Core V1.1 monitors existing positions, new entries off")
                        core_kw["entries_enabled"] = False
                if self.core is None:
                    self.core = CoreRuntime(*core_args, **core_kw)
                self.desk.core_paper = self.core
                from .native_context import context_flags
                news_hours = self.core.book.policy.get("news_window_hours", 24)
                # Local caches only (Upstox news in the ledger, plus the context store when enabled). Tie-break only.
                self.core.news_lookup = lambda syms, now, _h=news_hours: context_flags(self, syms, now=now, hours=_h)
                for runner in self.desk.runners:
                    runner.core_observer_enabled = True
            except Exception as exc:
                self.core_error = "Core paper unavailable: " + type(exc).__name__ + ": " + str(exc)[:160]
                log.exception("Core paper unavailable; baseline runners unchanged")
        self.ledger.record_run({"run_id": uuid.uuid4().hex, "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
                                "provider": provider_label, "code_hash": code_hash(),
                                "main_ruleset": self.rulesets[0]["version"], "main_hash": self.desk.runners[0].hash,
                                "shadow_ruleset": self.rulesets[1]["version"], "shadow_hash": self.desk.runners[1].hash,
                                "universe_sha": (self.universe or {}).get("version", {}).get("constituents_sha256"),
                                "note": "PAPER ONLY; live broker execution disabled | runtime manifest " + json.dumps(
                                    {"runners": [{"id": r.name, "version": r.version, "hash": r.hash, "role": r.role,
                                                  "monitor_only": r.monitor_only, "lifecycle_fixes": r.fixes,
                                                  "session_calendar": self.desk.session_cal.describe()
                                                  if r.cas and self.desk.session_cal else None,
                                                  "costs_status": (r.rs.get("costs") or {}).get("status")}
                                                 for r in self.desk.runners],
                                     "challengers_dir": str(getattr(self.cfg, "rules_challengers", None) or ""),
                                     "warmup_protection": {k: v for k, v in self.desk.protection_status().items()
                                                           if k in ("enabled", "identity", "activated_ist")},
                                     "engineering_modes": runtime_modes(self.cfg, self.desk.trace)},
                                    sort_keys=True)})
        return self.desk

    def universe_cache_valid(self, cur):
        """Reuse today's universe only if it was built for the SAME index (not e.g. a mis-parsed setting)."""
        v = cur.get("version", {})
        return v.get("built_at_ist", "")[:10] == str(self.session) and v.get("index") == self.cfg.universe

    def load_universe(self):
        d = self.cfg.data_dir
        cur = universe.load_current(d)
        if cur and self.universe_cache_valid(cur):
            self.universe = cur
            return cur
        self.bootstrap_state["stage"] = "universe: downloading instruments + constituents"
        inst_path = d / "instruments_NSE.json"
        self.client.download_instruments(inst_path)
        instruments = json.loads(inst_path.read_text())
        local_csv = d / ("ind_nifty500list.csv" if self.cfg.universe == "NIFTY500" else "ind_niftytotalmarket_list.csv")
        url = self.cfg.nifty500_csv_url if self.cfg.universe == "NIFTY500" else self.cfg.niftytotal_csv_url
        try:
            raw = universe.fetch_constituents(url)
        except Exception as e:  # NSE archive may block scripted access; a user-downloaded copy is accepted
            if not local_csv.exists():
                raise RuntimeError("constituent download failed (%s); save the official CSV to %s" % (e, local_csv))
            raw = local_csv.read_bytes()
        u = universe.build_universe(raw, instruments, self.cfg.universe)
        universe.save_universe(u, d)
        self.ledger.record_universe(u)
        self.universe = u
        return u

    def _cache(self, name):
        p = self.cfg.data_dir / "cache" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _fetch(self, fn, *args, tries=3):
        """One Upstox call with retries for network errors only (2 s, 4 s); other errors are raised at once."""
        for n in range(tries):
            try:
                return fn(*args)
            except UpstoxError as e:
                if e.status != "network" or n == tries - 1 or self.stop.wait(2.0 * 2 ** n):
                    raise

    def bootstrap_history(self, members, st=None, on_member=None):
        """Daily (2y) + prior 1m sessions for warm-up. Cached per session date. Rate limited (~1000 calls first run).
        `st`: progress dict (default the main bootstrap state); `on_member(key)` after each instrument is loaded."""
        to_d = (self.session - timedelta(days=1)).isoformat()
        st = self.bootstrap_state if st is None else st
        t0 = now_ist()
        st.update(stage="history", total=len(members), done=0, started_ist=t0.isoformat(timespec="seconds"))
        dcache = self._cache("daily_%s.json.gz" % self.session)
        icache = self._cache("intraday_prior_%s.json.gz" % self.session)
        daily = json.loads(gzip.decompress(dcache.read_bytes())) if dcache.exists() else {}
        intra = json.loads(gzip.decompress(icache.read_bytes())) if icache.exists() else {}
        for i, m in enumerate(members):
            if self.stop.is_set():
                return
            k = m["instrument_key"]
            try:
                if k not in daily:
                    daily[k] = self._fetch(self.client.historical_candles, k, "days", 1, to_d,
                                           (self.session - timedelta(days=730)).isoformat())
                if k not in intra:
                    intra[k] = self._fetch(self.client.historical_candles, k, "minutes", 1, to_d,
                                           (self.session - timedelta(days=8)).isoformat())
            except AuthRequired:
                raise
            except UpstoxError as e:
                st["errors"].append({"symbol": m["symbol"], "error": str(e)[:160]})
            from .bars import daily_bars_from_candles
            if k in daily:
                self.desk.set_daily(k, [r for r in daily_bars_from_candles(daily[k]) if r["date"] < self.session])
            if k in intra:
                self.desk.ingest_backfill(k, intra[k], covered_until=None)  # complete past sessions
            if on_member:
                on_member(k)
            st["done"] = i + 1
            if (i + 1) % 50 == 0:
                dcache.write_bytes(gzip.compress(json.dumps(daily).encode()))
                icache.write_bytes(gzip.compress(json.dumps(intra).encode()))
        dcache.write_bytes(gzip.compress(json.dumps(daily).encode()))
        icache.write_bytes(gzip.compress(json.dumps(intra).encode()))
        st["stage"] = "history complete"
        st["finished_ist"] = now_ist().isoformat(timespec="seconds")
        st["duration_s"] = int((now_ist() - t0).total_seconds())   # MEASURED warm-up time (shown in /health)
        st["coverage"] = {"daily": sum(1 for m in members if m["instrument_key"] in daily),
                          "intraday_prior": sum(1 for m in members if m["instrument_key"] in intra), "members": len(members)}

    def prioritise_open_positions(self, core, in_session, now=None):
        """Required data for members with an open position, before the whole universe. A member becomes
        `protected_ready` (completed-bar evidence and trail during warm-up) only when every required download succeeded
        and validated; otherwise it is retried, then reported unready. Tick stops, targets and time exits never wait
        for this. Per-member results are in bootstrap_state["protected_positions"]["members"]."""
        keys = {p["instrument_key"] for r in self.desk.runners for p in r.open_positions()}
        if getattr(self, "core", None) is not None:
            keys |= self.core.book.held_keys()
        pending = [m for m in core if m["instrument_key"] in keys]
        st = self.bootstrap_state.setdefault("protected_positions", {"errors": []})
        st.setdefault("members", {})
        st["capabilities"] = self.desk.protection_status()
        for rnd in range(1, PROTECT_ROUNDS + 1):
            if not pending:
                return
            if rnd > 1 and self.stop.wait(PROTECT_RETRY_WAIT_S):
                return
            still = []
            for m in pending:
                if self.stop.is_set():
                    return
                cov = {}
                missing = self._load_protection_data(m, in_session, now or now_ist(), st, cov)
                st["members"][m["symbol"]] = {"ready": not missing, "missing": missing, "attempts": rnd,
                                              "warnings": cov.pop("warnings", []), "coverage": cov}
                if missing:
                    still.append(m)
                else:
                    self.desk.mark_protected_ready(m["instrument_key"])
            pending = still

    def _load_protection_data(self, m, in_session, now, st, cov=None):
        """Fetch + validate one member's daily history, prior 1m sessions and (in session) today's completed 1m bars.
        Returns the list of missing/invalid inputs (empty = ready). Data is ingested only when it validates.
        `cov` receives today's coverage facts and warnings. Readiness checks FRESHNESS of the latest candle only: an
        internal gap (no candle for several minutes) may be a no-trade stretch or missing data and cannot be told
        apart from the candles alone, so it is reported as a warning, never claimed as complete coverage."""
        from .bars import daily_bars_from_candles
        k, missing = m["instrument_key"], []
        to_d = (self.session - timedelta(days=1)).isoformat()

        def get(name, fn, *args):
            try:
                rows = self._fetch(fn, *args)
            except UpstoxError as e:
                st["errors"].append({"symbol": m["symbol"], "input": name, "error": str(e)[:160]})
                return None
            if not _valid_candles(rows):
                st["errors"].append({"symbol": m["symbol"], "input": name, "error": "empty or invalid candles"})
                return None
            return rows
        daily = get("daily_history", self.client.historical_candles, k, "days", 1, to_d,
                    (self.session - timedelta(days=730)).isoformat())
        rows = [r for r in daily_bars_from_candles(daily) if r["date"] < self.session] if daily else []
        if len(rows) >= PROTECT_MIN_DAILY:
            self.desk.set_daily(k, rows)
        else:
            missing.append("daily_history")
        intra = get("prior_intraday", self.client.historical_candles, k, "minutes", 1, to_d,
                    (self.session - timedelta(days=8)).isoformat())
        if intra:
            self.desk.ingest_backfill(k, intra, covered_until=None)
        else:
            missing.append("prior_intraday")
        if in_session:
            cut = now.replace(second=0, microsecond=0)
            today = get("today_intraday", self.client.intraday_candles, k, "minutes", 1)
            if not today:
                missing.append("today_intraday")
            else:
                self.desk.ingest_backfill(k, today, covered_until=cut)
                starts = sorted(datetime.fromisoformat(r[0]) for r in today)
                last = starts[-1] + timedelta(minutes=1)
                if last < cut - timedelta(minutes=PROTECT_TODAY_LAG_MIN):
                    missing.append("today_coverage")
                gap = max([int((b - a).total_seconds() // 60) - 1 for a, b in zip(starts, starts[1:])] or [0])
                if cov is not None:
                    cov.update(today_candles=len(starts), today_first=starts[0].isoformat(),
                               today_last_end=last.isoformat(), largest_internal_gap_min=gap,
                               note="freshness of the latest candle only; not proof of complete intraday coverage",
                               warnings=["INTERNAL_GAP_UNVERIFIED"] if gap >= PROTECT_GAP_WARN_MIN else [])
        return missing

    def backfill_today(self, members, st=None, on_member=None):
        """On (re)start during the session: today's completed 1m candles. Never emits events as live."""
        st = self.bootstrap_state if st is None else st
        st.update(stage="today backfill", done=0, total=len(members))
        for i, m in enumerate(members):
            if self.stop.is_set():
                return
            try:
                cut = now_ist().replace(second=0, microsecond=0)   # only COMPLETED minutes count as covered
                self.desk.ingest_backfill(m["instrument_key"], self._fetch(self.client.intraday_candles, m["instrument_key"], "minutes", 1),
                                          covered_until=cut)
            except UpstoxError as e:
                st["errors"].append({"symbol": m["symbol"], "error": str(e)[:160]})
            if on_member:
                on_member(m["instrument_key"])
            st["done"] = i + 1
        st["stage"] = "today backfill complete"

    # ---------- liquidity extension + circuit limits (SHADOW_REGIME_AND_WIDE_CONTRACT.md) ----------
    def extension_needed(self):
        """The liquidity extension is subscribed/warmed only if a loaded ruleset evaluates it."""
        return any(rs.get("universe_scope") == "EXTENDED" for rs in self.rulesets)

    def load_extension(self, core_members):
        """Extra (core=False) members from previous sessions' NSE bhavcopies. Any failure leaves the core untouched."""
        cfg, d = self.cfg, self.cfg.data_dir
        if not getattr(cfg, "extended_universe", None):
            return []
        st = self.bootstrap_state.setdefault("extension", {"errors": []})
        params = {"min_median_turnover_cr": cfg.ext_min_turnover_cr, "min_price": cfg.ext_min_price}
        cur_p = d / "universe_extended_current.json"
        try:
            cur = json.loads(cur_p.read_text()) if cur_p.exists() else None
            v = (cur or {}).get("version", {})
            if cur and v.get("built_at_ist", "")[:10] == str(self.session) and \
                    all(v.get(k) == x for k, x in params.items()):
                ext = cur
            else:
                st["stage"] = "extension: bhavcopies"
                inst_path = d / "instruments_NSE.json"
                if not inst_path.exists():
                    self.client.download_instruments(inst_path)
                bhavs = universe.fetch_bhavcopies(self.session, d / "cache" / "bhav", cfg.ext_sessions)
                ext = universe.build_liquid_extension(bhavs, json.loads(inst_path.read_text()),
                                                      {m["isin"] for m in core_members}, cfg.ext_min_turnover_cr,
                                                      cfg.ext_min_price)
                if ext["members"]:
                    cur_p.write_text(json.dumps(ext, indent=1))
            st.update(version=ext["version"], members=len(ext["members"]), stage="extension loaded")
            return ext["members"]
        except Exception as e:
            log.exception("liquidity extension")
            st["errors"].append({"extension": str(e)[:200]})
            st["stage"] = "extension UNAVAILABLE (core universe only)"
            return []

    def warm_extension(self, extra):
        """After the core is ready: history (+ today's candles in session) per extra member, then mark it warm."""
        st = self.bootstrap_state.setdefault("extension", {"errors": []})
        open_, close = session_bounds(self.session)
        in_session = open_ < now_ist() < close
        warm = (lambda k: self.desk.warm.add(k))
        self.bootstrap_history(extra, st=st, on_member=None if in_session else warm)
        if in_session and not self.stop.is_set():
            self.backfill_today(extra, st=st, on_member=warm)
        st["stage"] = "extension ready (%d warm)" % len(self.desk.warm)

    def fetch_circuits(self, members):
        """Upper/lower circuit limits for the day from the full-quote API (<= 500 keys per call)."""
        keys = [m["instrument_key"] for m in members]
        got = 0
        for i in range(0, len(keys), 500):
            try:
                data = (self.client.get("/v2/market-quote/quotes", {"instrument_key": ",".join(keys[i:i + 500])}) or {}).get("data") or {}
            except UpstoxError as e:
                self.bootstrap_state["errors"].append({"circuits": str(e)[:160]})
                continue
            for v in data.values():
                k = v.get("instrument_token")
                if k and v.get("lower_circuit_limit") and v.get("upper_circuit_limit"):
                    self.desk.circuits[k] = (v["lower_circuit_limit"], v["upper_circuit_limit"])
                    got += 1
        self.bootstrap_state["circuits"] = {"known": got, "requested": len(keys), "fetched_ist": now_ist().isoformat(timespec="seconds")}

    # ---------- providers ----------
    def start_upstox(self):
        def run():
            try:
                self.desk.feed_state = "AUTH REQUIRED"
                while True:
                    try:
                        self.client.access_token()
                        break
                    except AuthRequired as e:
                        self.desk.last_error = str(e)
                        if self.stop.wait(5):
                            return
                self.desk.last_error = None
                self.desk.feed_state = "CONNECTING"
                members = self.desk.members
                try:
                    hol = self.client.holidays()
                    today = [h for h in hol if h.get("date") == str(self.session) and "NSE" in [
                        (x.get("exchange") if isinstance(x, dict) else x) for x in (h.get("closed_exchanges") or [])]]
                    self.bootstrap_state["holiday"] = today[0] if today else None
                    self.desk.holiday = today[0] if today else None
                except UpstoxError as e:
                    self.bootstrap_state["errors"].append({"holidays": str(e)[:160]})
                open_, close = session_bounds(self.session)
                now = now_ist()
                keys = [m["instrument_key"] for m in members] + subscription_index_keys(self.cfg)
                try:   # holdings (review only) and every open paper position are subscribed too
                    from .portfolio import latest_snapshot, map_holdings, read_snapshot, load_aliases
                    from .report import instruments as _ins
                    snap = latest_snapshot(self.cfg.data_dir / "portfolio")
                    if snap:
                        al, _w = load_aliases(self.cfg.data_dir / "portfolio")
                        keys += [r["instrument_key"] for r in map_holdings(read_snapshot(snap), _ins(self.desk), al) if r.get("instrument_key")]
                except Exception as e:
                    self.bootstrap_state["errors"].append({"holdings": str(e)[:160]})
                keys += [p["instrument_key"] for r in self.desk.runners for p in r.positions.values()]
                if self.core is not None:
                    keys += list(self.core.book.held_keys())
                keys = list(dict.fromkeys(keys))
                on_quote = self.desk.on_quote
                if getattr(self.cfg, "index_options_paper", "OFF") != "OFF":   # paper index options arm (owner flag)
                    from .index_options_paper import attach
                    arm, keys = attach(self, keys)
                    if arm is not None:
                        on_quote = arm.wrap(self.desk.on_quote)
                self.bootstrap_state["subscribed_keys"] = len(keys)
                self.feed = FeedClient(self.client, keys, on_quote, self.cfg.feed_mode, self._on_feed_state)
                self.feed.trace = self.desk.trace                    # TIMING-TRACE-V1: inert unless enabled
                self.feed.trace_keys = lambda: self.desk.trace_keys
                self.feed.start()
                if self.index_options is not None:
                    self.index_options.start(self.stop, self.feed.update_keys)
                if self.core is not None:
                    # Keep monitoring a carried Core holding even if it leaves today's discovery universe.
                    # No member is added to Main's universe or breadth denominator.
                    from .bars import daily_bars_from_candles
                    for held_key in self.core.book.held_keys() - set(self.desk.by_key):
                        try:
                            rows = self._fetch(self.client.historical_candles, held_key, "days", 1,
                                               (self.session - timedelta(days=1)).isoformat(),
                                               (self.session - timedelta(days=730)).isoformat())
                            self.core.external_daily[held_key] = daily_bars_from_candles(rows)
                        except Exception as exc:
                            self.core.data_errors[held_key] = type(exc).__name__
                from .news import NewsCollector
                self.news = NewsCollector(self.client, self.ledger, self.desk)
                if getattr(self.cfg, "native_context_enabled", False):
                    from .native_context import ContextService, ContextStore
                    # Optional context has its own cache/worker, never waits in the trading loop.
                    # Company aliases come from the already-downloaded instrument master, not Chrome.
                    context_members = [dict(m) for m in members]
                    try:
                        from .report import instruments
                        names = {r.get("instrument_key"): r.get("name") for r in instruments(self.desk)}
                        for m in context_members:
                            m["name"] = names.get(m["instrument_key"]) or m.get("name")
                        self.context = ContextService(ContextStore(self.cfg.data_dir / "context" / "native_context.sqlite3"),
                                                      context_members, news=self.news)
                        self.context.start(self.stop)
                    except Exception:
                        log.exception("optional Native context unavailable; trading controls unchanged")
                        self.context = None
                # Live feed is already streaming (and building today's bars) while history warms up (~30 min first run).
                core = [m for m in members if m.get("core", True)]
                extra = [m for m in members if not m.get("core", True)]
                self.fetch_circuits(members)
                if self.desk.protect:              # open positions' own data first (warm-up exit protection)
                    self.prioritise_open_positions(core, open_ < now < close)
                self.bootstrap_history(core)
                if open_ < now < close:
                    self.backfill_today(core)
                    # boundaries before now were backfilled: evaluate them as NOT live (history only)
                    self.desk.step(now_ist(), live_override=False)
                self.bootstrap_state["stage"] = "ready"
                self.desk.end_warmup()
                if extra:                      # the extension never delays the core (Main/Shadow) start
                    self.warm_extension(extra)
            except AuthRequired as e:
                self.desk.feed_state = "AUTH REQUIRED"
                self.desk.last_error = str(e)
            except Exception as e:
                log.exception("bootstrap failed")
                self.desk.feed_state = "FEED ERROR"
                self.desk.last_error = "bootstrap: %s" % e
                self.bootstrap_state["stage"] = "failed"
                self.desk.bootstrap_failed = str(e)[:160]   # shown as BOOTSTRAP FAILED, never hidden by a streaming feed
        threading.Thread(target=run, daemon=True, name="bootstrap").start()

    def _on_feed_state(self, s):
        self.desk.feed_state = s
        self.desk.feed_health = self.feed.health if self.feed else {}

    def engine_loop(self):
        def run():
            while not self.stop.wait(1.0):
                try:
                    self.desk.heartbeat = now_ist()          # /api/health reports ENGINE STALLED if this stops moving
                    if self.feed:
                        self.desk.feed_health = self.feed.health
                        fs = self.feed.health.get("state")
                        if fs == "STREAMING":
                            self.desk.feed_state = "STREAMING"
                        elif fs in ("AUTH REQUIRED", "FEED ERROR", "CONNECTING"):
                            self.desk.feed_state = fs
                    if self.bootstrap_state.get("stage") in ("ready",) or self.cfg.provider != "upstox":
                        self.desk.step(now_ist())
                    elif self.desk is not None and self.desk.protect:
                        self.desk.protective_step(now_ist())     # open positions only; entries wait for "ready"
                    self.maybe_auto_eod(now_ist())
                    if self.news and self.context is None:
                        self.news.maybe_poll(now_ist())
                except Exception as e:
                    log.exception("engine step failed")
                    self.desk.last_error = "engine: %s" % e
        threading.Thread(target=run, daemon=True, name="engine").start()

    def maybe_auto_eod(self, now):
        """Once per session, after close + EOD_DELAY, write data/reports/eod_<date>.{html,json} automatically."""
        from .eod import build_eod
        open_, close = session_bounds(self.session)
        if self.eod_done or now.date() != self.session or now < close + timedelta(minutes=5) or self.desk is None:
            return
        if not any(r.positions or r.calls for r in self.desk.runners) and self.desk.last_boundary is None:
            return  # nothing observed this session (holiday / never connected): no empty report
        out = self.cfg.data_dir / ("reports" if self.cfg.provider == "upstox" else "reports_fixture")
        if self.desk.live_since is None and (out / ("eod_%s.json" % self.session)).exists():
            self.eod_done = True  # a restart that never went live keeps the live process's EOD (2026-10-26 21:37 restart)
            log.info("automatic EOD kept: this process was never live and %s exists", out / ("eod_%s.json" % self.session))
            return
        hp, jp = build_eod(self.desk, out)
        self.eod_done = True
        log.info("automatic EOD written: %s", hp)
        if getattr(self.cfg, "daily_learn", "OFF") != "OFF":     # DAILY_LEARN_V1 (+ DATA_RETENTION_V1): learn, then prune; never VACUUM here
            from .nightly import after_eod
            threading.Thread(target=after_eod, args=(self.cfg, str(self.session)), daemon=True,
                             name="daily-learn").start()

    def start(self):
        if self.cfg.provider == "fixture":
            self.build_desk(fixture.fixture_members(), "fixture")
            threading.Thread(target=lambda: fixture.run_fixture_day(self.desk, self.session), daemon=True,
                             name="fixture").start()
            return
        try:
            u = self.load_universe()
            members = u["members"]
        except Exception as e:
            log.exception("universe")
            self.build_desk([], "upstox")
            self.desk.feed_state = "FEED ERROR"
            self.desk.last_error = "universe: %s" % e
            return
        if self.extension_needed():
            members = members + self.load_extension(members)
        else:   # no EXTENDED ruleset loaded: no extra subscriptions or history calls (resource fix 2026-10-22)
            self.bootstrap_state.setdefault("extension", {"errors": []}).update(stage="not loaded (no EXTENDED ruleset)")
        self.build_desk(members, "upstox")
        self.start_upstox()
        self.engine_loop()
