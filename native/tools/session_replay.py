#!/usr/bin/env python3
"""Offline full-opportunity session replay (RESEARCH ONLY; never LIVE, never touches the production ledger).

Drives the production Desk/StrategyRunner code minute by minute from stored exchange 1-minute candles, so every
ruleset given sees the SAME timestamped opportunity stream and makes its own selections, including candidates that
replace ones another variant filtered (selection changes need this; deleting recorded trades does not).

Inputs (read-only):
  * today's candles: production DB `candles_1m` (per minute: rest > feed_i1 > ticks) or, for earlier sessions, the
    `intraday_prior_*.json.gz` warm-up caches (REST candles);
  * prior intraday sessions and daily history from the same caches (only rows dated before the session);
  * members from data/universe_current.json (2026-10-21 NIFTY 500; survivorship/membership drift not modelled).

Synthetic quote stream per minute S (documented approximation, identical for every variant):
  S+1s open (carries the previous minute's exchange bar as `i1`, as the live full feed does), S+20s / S+40s the two
  extremes (low first on an up bar, high first on a down bar), S+59s close. Cumulative volume/ATP/day OHLC are derived
  from the candles. No standing-book (tbq/tsq) or index quotes: FAST_REVERSAL and the regime gate cannot be evaluated.
  Entries price at the first post-qualification tick (next minute's open). Everything else is production code.

Output: <out>/replay_<session>.sqlite3 (a scratch ledger) and <out>/replay_<session>.json (positions per ruleset plus
every ranked candidate per boundary, for rank calibration).
"""
from __future__ import annotations

import argparse
import gc
import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.bars import daily_bars_from_candles  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.engine import iso, ruleset_hash  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST, parse_ts, session_bounds  # noqa: E402

SRC_RANK = {"rest": 0, "feed_i1": 1, "ticks": 2}


def load_caches(data_dir: Path, session: date = None, prior_sessions: int = None):
    """Daily (all rows: the live app loads ~2y and features may use them) and intraday 1m rows. With `session`, intraday
    rows are bounded while loading to dates <= session, then to the last `prior_sessions` dates before it + the session
    itself (the only rows the replay ingests), so the other cached days are not held for the whole run."""
    daily, intra = {}, {}
    day = session.isoformat() if session else None
    for f in sorted((data_dir / "cache").glob("daily_*.json.gz")):
        for k, rows in json.loads(gzip.decompress(f.read_bytes())).items():
            m = {r[0][:10]: r for r in daily.get(k, [])}
            m.update({r[0][:10]: r for r in rows})
            daily[k] = sorted(m.values(), key=lambda r: r[0], reverse=True)       # newest first, as Upstox returns
    for f in sorted((data_dir / "cache").glob("intraday_prior_*.json.gz")):
        blob = json.loads(gzip.decompress(f.read_bytes()))
        for k, rows in blob.items():
            m = {r[0]: r for r in intra.get(k, [])}
            m.update({r[0]: r for r in rows if day is None or r[0][:10] <= day})
            intra[k] = list(m.values())
        del blob
    if day and prior_sessions:
        dates = sorted({r[0][:10] for rows in intra.values() for r in rows if r[0][:10] < day})[-prior_sessions:]
        keep = set(dates) | {day}
        intra = {k: [r for r in rows if r[0][:10] in keep] for k, rows in intra.items()}
    return daily, intra


def rss_mb(pid=None):
    """Current resident set size (MB) via ps (macOS/Linux); None if unavailable."""
    try:
        return round(int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid or os.getpid())]).strip()) / 1024, 1)
    except Exception:
        return None


class ResourceLog:
    """Samples this worker every `every_s`: wall, CPU (user+sys), RSS, replay progress. JSONL, append-only."""

    def __init__(self, path: Path, every_s=15.0):
        self.path, self.every_s, self.t0, self.c0 = path, every_s, time.time(), sum(os.times()[:2])
        self.stage, self.market_minute, self.stop = "start", None, threading.Event()
        self.peak_rss = 0.0
        self.th = threading.Thread(target=self._loop, daemon=True)
        self.th.start()

    def sample(self, event=None):
        r = rss_mb()
        self.peak_rss = max(self.peak_rss, r or 0)
        rec = {"t_wall_s": round(time.time() - self.t0, 1), "cpu_s": round(sum(os.times()[:2]) - self.c0, 1),
               "rss_mb": r, "stage": self.stage, "market_minute": self.market_minute, "pid": os.getpid()}
        if event:
            rec["event"] = event
        with open(self.path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        return rec

    def _loop(self):
        while not self.stop.wait(self.every_s):
            self.sample()

    def close(self):
        self.stop.set()
        return self.sample("end")


def identity(rule_paths, prior_sessions, until):
    """What a finished output must match to be reused on resume (code, rules, window)."""
    h = hashlib.sha256()
    for p in sorted((ROOT / "qtn").glob("*.py")) + [Path(__file__)]:
        h.update(p.read_bytes())
    return {"code_sha": h.hexdigest()[:16], "rules": [ruleset_hash(json.loads(Path(p).read_text())) for p in rule_paths],
            "prior_sessions": prior_sessions, "until": until}


def session_candles(db: Path, intra, session: date, keys):
    """{key: {start_dt: (o,h,l,c,v)}} for the session; DB preferred (rest > feed_i1 > ticks), else REST cache."""
    out = {k: {} for k in keys}
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    con.execute("PRAGMA query_only=1")
    rows = con.execute("SELECT instrument_key, start_ist, o, h, l, c, v, source FROM candles_1m WHERE start_ist LIKE ?",
                       (session.isoformat() + "%",)).fetchall()
    con.close()
    best = {}
    for k, s, o, h, l_, c, v, src in rows:
        if k not in out:
            continue
        r = SRC_RANK.get(src, 9)
        if (k, s) not in best or r < best[(k, s)][0]:
            best[(k, s)] = (r, (o, h, l_, c, v))
    n_db = len(best)
    for k in keys:                                   # cached REST candles rank with DB REST rows (complete days)
        for row in intra.get(k, []):
            if row[0][:10] == session.isoformat():
                s = parse_ts(row[0]).isoformat()
                if (k, s) not in best or best[(k, s)][0] > 0:
                    best[(k, s)] = (0, (row[1], row[2], row[3], row[4], row[5]))
    for (k, s), (_r, bar) in best.items():
        out[k][parse_ts(s)] = bar
    return out, "db %d rows + rest cache -> %d minutes" % (n_db, len(best))


def ticks_for(bar):
    o, h, l_, c, _v = bar
    first, second = (l_, h) if c >= o else (h, l_)
    return [(1, o), (20, first), (40, second), (59, c)]


def run(session: date, rule_paths, out_dir: Path, data_dir: Path, prior_sessions=5, until=None, sample_s=15.0,
        persist_candles=True, resume=True):
    """`until` "HH:MM" stops after that boundary (benchmark windows; output marked partial). `persist_candles=False`
    skips writing today's candles into the scratch ledger only (no effect on runners; verified by test)."""
    t_start = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    ident = identity(rule_paths, prior_sessions, until)
    jp = out_dir / ("replay_%s%s.json" % (session, "_until%s" % until.replace(":", "") if until else ""))
    if resume and jp.exists():
        try:
            if json.loads(jp.read_text()).get("identity") == ident:
                print("skip-completed: %s already finished for this code/rules/window (not checkpoint recovery)" % jp.name)
                return jp
        except ValueError:
            pass
    res = ResourceLog(out_dir / ("resources_%s.jsonl" % session), sample_s)
    res.stage = "load"
    members = [dict(m, core=True) for m in json.loads((data_dir / "universe_current.json").read_text())["members"]]
    keys = [m["instrument_key"] for m in members]
    daily, intra = load_caches(data_dir, session, prior_sessions)
    today, source = session_candles(data_dir / "quanttrade_next.sqlite3", intra, session, keys)
    res.sample("loaded")
    n_bars = sum(len(v) for v in today.values())
    if n_bars < 1000:
        raise SystemExit("session %s: only %d candles available; not replayable" % (session, n_bars))
    rulesets = [json.loads(Path(p).read_text()) for p in rule_paths]   # identities unchanged; scratch ledger only
    dbp = out_dir / ("replay_%s.sqlite3" % session)
    for suffix in ("", "-wal", "-shm"):
        Path(str(dbp) + suffix).unlink(missing_ok=True)
    ledger = Ledger(dbp)
    cfg = SimpleNamespace(paper_fallback_qty=100, stale_after_s=90.0)
    desk = Desk(cfg, ledger, members, rulesets, session, provider_label="replay", known_fields=known_fields())
    desk.feed_state = "REPLAY"
    if not persist_candles:
        desk._persist_candles = lambda B: None
    ranked = []
    for r in desk.runners:
        orig = r.finalize_boundary

        def wrapped(B, now_utc, _r=r, _orig=orig):
            cands = [{"ruleset_hash": _r.hash, "B": iso(B), "symbol": c["call"]["symbol"], "side": c["call"]["side"],
                      "rank": list(c["rank"]), "first": c["first"], "entry_ltp": c["quote"]["ltp"]} for c in _r.candidates]
            opened = _orig(B, now_utc)
            ids = {p["symbol"] + "|" + p["side"] for p in opened}
            order = sorted(cands, key=lambda c: (-c["rank"][0], -c["rank"][1], c["first"], c["symbol"]))
            for i, c in enumerate(order):
                c.update(rank_pos=i + 1, n_candidates=len(order), opened=(c["symbol"] + "|" + c["side"]) in ids)
            ranked.extend(order)
            return opened
        r.finalize_boundary = wrapped
    # warm-up history (only rows dated strictly before the session)
    prior_dates = sorted({r[0][:10] for rows in intra.values() for r in rows if r[0][:10] < session.isoformat()})[-prior_sessions:]
    for m in members:
        k = m["instrument_key"]
        desk.set_daily(k, [r for r in daily_bars_from_candles(daily.get(k, [])) if r["date"] < session])
        desk.ingest_backfill(k, [r for r in intra.get(k, []) if r[0][:10] in prior_dates], covered_until=None)
    prev_close = {}
    for m in members:
        d = desk.daily.get(m["instrument_key"]) or []
        prev_close[m["instrument_key"]] = d[-1]["close"] if d else None
    del daily, intra                                  # warm-up copied into the desk; release the raw cache rows
    gc.collect()
    res.stage = "replay"
    res.sample("warmed")
    open_, close = session_bounds(session)
    stop_at = None
    if until:
        hh, mm = (int(x) for x in until.split(":"))
        stop_at = open_.replace(hour=hh, minute=mm)
    progress = out_dir / ("progress_%s.json" % session)
    state = {k: {"vtt": 0, "pv": 0.0, "o": None, "h": None, "l": None} for k in keys}
    now = {"t": open_}
    desk.clock = lambda: now["t"]
    S = open_
    while S < close + timedelta(minutes=1):
        if stop_at is not None and S > stop_at:
            break
        res.market_minute = S.strftime("%H:%M")
        if S.minute % 15 == 0:   # progress record for observability only: a killed worker restarts the session at 09:15
            tmp = progress.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(res.sample("checkpoint"), session=session.isoformat())))
            tmp.replace(progress)
        prev = S - timedelta(minutes=1)
        for sec, idx in ((1, 0), (20, 1), (40, 2), (59, 3)):
            t = S + timedelta(seconds=sec)
            if S < close:
                for k in keys:
                    bar = today[k].get(S)
                    if bar is None:
                        continue
                    st = state[k]
                    price = ticks_for(bar)[idx][1]
                    vol = int(bar[4] or 0)
                    add = vol // 4 + (vol % 4 if idx == 3 else 0)
                    st["vtt"] += add
                    st["pv"] += add * (bar[1] + bar[2] + bar[3]) / 3.0
                    st["o"] = st["o"] if st["o"] is not None else bar[0]
                    st["h"] = price if st["h"] is None else max(st["h"], price)
                    st["l"] = price if st["l"] is None else min(st["l"], price)
                    q = {"key": k, "ltp": float(price), "ltt": t, "recv": t + timedelta(milliseconds=500),
                         "vtt": st["vtt"], "atp": round(st["pv"] / st["vtt"], 4) if st["vtt"] else None,
                         "cp": prev_close[k], "day_open": st["o"], "day_high": st["h"], "day_low": st["l"],
                         "i1": [], "source": "replay"}
                    if idx == 0 and prev in today[k]:
                        o, h, l_, c, v = today[k][prev]
                        q["i1"] = [{"start": prev, "open": o, "high": h, "low": l_, "close": c, "vol": v}]
                    now["t"] = q["recv"]
                    desk.on_quote(q)
            now["t"] = t + timedelta(seconds=2)
            desk.step(now["t"])
        S += timedelta(minutes=1)
    if stop_at is None:
        desk.step(close + timedelta(seconds=10))
    end = res.close()
    out = {"session": session.isoformat(), "candle_source": source, "candles": n_bars, "members": len(members),
           "prior_sessions": prior_dates, "elapsed_s": round(time.time() - t_start, 1), "identity": ident,
           "partial_until": until, "resources": {"cpu_s": end["cpu_s"], "wall_s": end["t_wall_s"],
                                                  "peak_rss_mb_sampled": res.peak_rss, "persist_candles": persist_candles},
           "basis": "OFFLINE REPLAY of stored exchange 1m candles with a synthetic 4-tick path; research only",
           "rulesets": [], "candidates": ranked}
    for r in desk.runners:
        out["rulesets"].append({"ruleset_id": r.name, "hash": r.hash, "positions": list(r.positions.values())})
    tmp = jp.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, default=str))
    tmp.replace(jp)
    return jp


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--session", required=True)
    ap.add_argument("--rules", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--until", help="HH:MM: stop after this boundary (benchmark window; output marked partial)")
    ap.add_argument("--sample-s", type=float, default=15.0)
    ap.add_argument("--no-persist-candles", action="store_true", help="skip scratch-ledger candle writes (runners unaffected)")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--profile", help="write cProfile cumulative top-40 to this file")
    a = ap.parse_args(argv)
    for p in a.rules:
        print(p, ruleset_hash(json.loads(Path(p).read_text())))
    call = lambda: run(date.fromisoformat(a.session), a.rules, Path(a.out), Path(a.data_dir), until=a.until,  # noqa: E731
                       sample_s=a.sample_s, persist_candles=not a.no_persist_candles, resume=not a.no_resume)
    if a.profile:
        import cProfile
        import io
        import pstats
        pr = cProfile.Profile()
        jp = pr.runcall(call)
        buf = io.StringIO()
        pstats.Stats(pr, stream=buf).sort_stats("cumulative").print_stats(40)
        pstats.Stats(pr, stream=buf).sort_stats("tottime").print_stats(25)
        Path(a.profile).write_text(buf.getvalue())
        print(jp)
    else:
        print(call())


if __name__ == "__main__":
    main()
