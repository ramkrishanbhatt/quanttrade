"""Review harness: the ACTUAL Native three-column dashboard (web/live_dashboard.html + its JS) fed with SIMULATED data.

    python3 tools/dashboard_demo.py [--port 8798] [--app native|chartink]

--app chartink serves the STAGED 8787 files (staging/chartink_8787) with the unchanged 8787 files read-only from
chrome_capture_test as fallback, so the 8787 port can be reviewed without touching or restarting that app.

Purpose: show the Gems / lifecycle-colour integration without starting the trading app or touching its records.
* Serves the real files in web/ unchanged; only the HTML response gets a "DEMO — SIMULATED DATA" banner injected.
* Every API answer is synthetic (fictional symbols, generated candles). No app/engine/ledger/broker/auth import.
* 127.0.0.1 only; POST /api/positions is refused; nothing is written; runs from a fresh temporary directory.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qtn import gems as G  # noqa: E402
from qtn import gems_demo as D  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

HOST = "127.0.0.1"
WEB = (ROOT / "web").resolve()
CHARTINK = (ROOT.parents[1] / "chrome_capture_test").resolve()
WEB_DIRS = [WEB]
STATIC = {".js": "application/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png",
          ".woff2": "font/woff2", ".html": "text/html; charset=utf-8"}
CFG = json.loads((ROOT / "rules/native_v1_main.json").read_text())
STARTED = time.monotonic()
SESSION = D.DEMO_START.date().isoformat()
RV = "native-v1.0.0-2026-10-16"
BANNER = ('<div role="status" style="position:sticky;top:0;z-index:99999;background:repeating-linear-gradient(45deg,'
          '#3a2a00,#3a2a00 12px,#2e2200 12px,#2e2200 24px);color:#ffd27a;font:700 12px ui-monospace,Menlo,monospace;'
          'letter-spacing:.08em;text-align:center;padding:5px">DEMO — SIMULATED DATA · fictional symbols · real dashboard '
          'code · no ledger · no orders · not the trading app</div>'
          '<script>window.CARD_CHART_BASE="";window.GEMS_BASE="";/* DEMO: candles + gems from this harness, never the 8788 app */</script>')
BASE = {"ALPHAIND": 412.0, "BETACHEM": 1290.0, "GAMMAPOW": 233.5, "DELTAFIN": 978.0, "ZETAMET": 156.2,
        "EPSTEX": 88.4, "OMEGARX": 640.0, "SIGMAGAS": 301.0, "ETAAUTO": 507.0, "THETABNK": 738.0, "IOTASTL": 138.3,
        "KAPPAPH": 1815.0, "LAMBDIT": 360.0, "MUFOODS": 93.0, "NUPAPER": 211.0, "XIPHARMA": 1544.0, "OMICRON": 72.4,
        "PICABLE": 488.0, "RHOSUGAR": 55.6, "TAUWIND": 129.0, "PSIMETAL": 212.0, "RHOMED": 640.0}
FAM = D.FAM


def now():
    return D.DEMO_START + timedelta(seconds=time.monotonic() - STARTED)


def iso(t):
    return t.astimezone(timezone.utc).isoformat()


def px(sym):
    b = BASE.get(sym, 100.0)
    k = sum(map(ord, sym)) % 7 + 3
    return round(b * (1 + 0.004 * math.sin((time.monotonic() - STARTED) / (11.0 * k))), 2)


def call(sym, side, status, tier="DIAMOND", score=80, fams=("EM", "VB"), **kw):
    t = now()
    c = {"symbol": sym, "side": side, "session_date": SESSION, "rules_version": RV, "tier": tier,
         "candidate_kind": "CALL", "lifecycle_status": status, "ltp": px(sym), "ltp_time": iso(t),
         "percent_change": round(((px(sym) / BASE.get(sym, 100)) - 1) * 100 + 1.2, 2), "score": score,
         "families": [FAM[f] for f in fams], "first_discovery": iso(t - timedelta(minutes=14)),
         "latest_confluence": iso(t - timedelta(minutes=3)), "entry_ltp": BASE.get(sym, 100.0),
         "entry_time": iso(t - timedelta(minutes=12)), "trailing_stop": round(BASE.get(sym, 100) * (0.985 if side == "long" else 1.015), 2),
         "target1": round(BASE.get(sym, 100) * (1.02 if side == "long" else 0.98), 2), "quote_stale": False}
    c.update(kw)
    return c


def report():
    return {"session_date": SESSION, "rules_version": RV, "captured_at_utc": datetime.now(timezone.utc).isoformat(),
            "session_valid": True, "live_broker_execution": False, "source_label": "DEMO simulated data",
            "bucket": "demo", "market_regime": "DEMO REGIME", "indices": [], "history": [], "watchlist": [],
            "external_context": {}, "portfolio": [], "portfolio_summary": {}, "grouped_scoring": {},
            "long_lifecycle": [call("NUPAPER", "long", "ENTRY READY", score=88, fams=("EM", "BD", "VB", "SA")),
                               call("XIPHARMA", "long", "ACTIVE", score=76),
                               call("PICABLE", "long", "EXIT ALERT", score=71, return_frozen=True),
                               call("RHOSUGAR", "long", "WATCH", tier="EMERALD", score=52)],
            "short_lifecycle": [call("OMICRON", "short", "ENTRY READY", score=69, fams=("RO", "EX")),
                                call("TAUWIND", "short", "ACTIVE", score=64, fams=("RO", "EX"))]}


def rec(sid, sym, strategy, rh, rv, **kw):
    t = now()
    r = {"id": sid, "symbol": sym, "side": "long", "strategy": strategy, "ruleset_hash": rh, "rules_version": rv,
         "session_date": SESSION, "quantity": 10, "entry_price": BASE.get(sym, 100.0), "entry_time": iso(t - timedelta(minutes=50)),
         "ltp": px(sym), "paper_state": "OPEN", "return_frozen": False, "trailing_stop": round(BASE.get(sym, 100) * 0.985, 2),
         "target1": round(BASE.get(sym, 100) * 1.02, 2), "target2": round(BASE.get(sym, 100) * 1.04, 2),
         "quantity_basis": "DEMO simulated quantity", "valuation_time": iso(t), "quote_stale": False}
    r.update(kw)
    if not r["return_frozen"] and r.get("open_pnl") is None:
        s = 1 if r["side"] == "long" else -1
        r["open_pnl"] = round(s * (r["ltp"] - r["entry_price"]) * r["quantity"], 2)
        r["return_pct"] = r["since_call_pct"] = round(s * (r["ltp"] / r["entry_price"] - 1) * 100, 2)
    return r


def sims():
    M, MH = "native_v1", "f00e3ab75c00c6ab"
    T, TH, TRV = "tr60_exit_reentry_v2_1", "demo-c", "tr60-exit-reentry-2.1.0 · SHADOW"
    records = [
        rec("m1", "XIPHARMA", M, MH, RV, entry_price=1560.0),                                   # active, losing
        rec("m2", "TAUWIND", M, MH, RV, side="short", entry_price=131.5),                      # active SHORT
        rec("m3", "IOTASTL", M, MH, RV, paper_state="EXIT PENDING QUOTE", exit_pending_reason="trail stop touched",
            exit_pending_since=iso(now() - timedelta(minutes=2))),
        rec("m4", "PICABLE", M, MH, RV, return_frozen=True, paper_state="EXITED", exit_reason="TARGET 1",
            exit_price=497.8, exit_time=iso(now() - timedelta(minutes=20)), booked_pct=2.0, booked_pnl=98.0, post_exit_pct=-1.1),
        rec("m5", "KAPPAPH", M, MH, RV, quote_stale=True),                                      # stale -> degraded
        rec("c1", "LAMBDIT", T, TH, TRV, shadow=True, episode=1, return_frozen=True, paper_state="EXITED",
            exit_reason="TRAIL STOP", entry_price=355.0, exit_price=351.0, booked_pct=-1.13, booked_pnl=-40.0,
            exit_time=iso(now() - timedelta(minutes=45))),
        rec("c1#2", "LAMBDIT", T, TH, TRV, shadow=True, episode=2, prior_position_id="c1", entry_price=357.5)]
    def summ(strategy, h, rv, rs, **kw):
        op = [r for r in rs if not r["return_frozen"]]
        ex = [r for r in rs if r["return_frozen"]]
        tv = sum(r["quantity"] * r["entry_price"] for r in rs) or None
        bp, opn = sum(r.get("booked_pnl") or 0 for r in ex), sum(r.get("open_pnl") or 0 for r in op if r["paper_state"] == "OPEN")
        s = {"session": SESSION, "strategy": strategy, "config_hash": h, "rules_version": rv, "total_entry_value": tv,
             "deployed_value": sum(r["quantity"] * r["entry_price"] for r in op), "missing_valuations": 0,
             "stale_valuations": sum(1 for r in op if r.get("quote_stale")), "booked_pnl": bp, "open_pnl": opn,
             "overall_day_pct": round(100 * (bp + opn) / tv, 2) if tv else None,
             "booked_contribution_pct": round(100 * bp / tv, 2) if tv else None,
             "open_contribution_pct": round(100 * opn / tv, 2) if tv else None, "open": len(op), "exited": len(ex),
             "pending": sum(1 for r in op if r["paper_state"] == "EXIT PENDING QUOTE"), "closed_positive_rate": None,
             "status": "INCOMPLETE" if any(r.get("quote_stale") for r in op) else "COMPLETE", "coverage_pct": 100,
             "latest_valuation_time": iso(now()), "method": "DEMO simulated", "first_entry": None, "last_entry": None}
        s.update(kw)
        return s
    summaries = [summ(M, MH, RV, [r for r in records if r["strategy"] == M]),
                 summ(T, TH, TRV, [r for r in records if r["strategy"] == T], shadow=True)]
    return {"positions": [], "simulations": records, "summaries": summaries}


def mast():
    t = now()
    return {"strategy": "MAST_WEEKLY_ONLY_V1", "config_hash": "demo-mast", "runner": "DEMO", "completed_week": "2026-11-07",
            "eligible_session": SESSION, "entries": {"long": [], "short": []},
            "ledger": {"valuation": {"status": "COMPLETE", "stale": 0, "missing": 0, "coverage_pct": 100,
                                     "latest_mark_time": iso(t), "oldest_stale_mark_time": None},
                       "positions": [{"id": "w1", "symbol": "MUFOODS", "side": "long", "quantity": 54, "entry_price": 88.0,
                                      "entry_time": "2026-11-10T09:16:00+05:30", "state": "OPEN", "since_entry_pct": 5.7,
                                      "unrealised_pnl": 270.0, "ltp": px("MUFOODS"), "quantity_source": "DEMO",
                                      "signal_week": "2026-11-07", "holding": "MULTI_DAY"}]}}


def gems():
    n, cands, positions = D.scenario(time.monotonic() - STARTED)
    v = G.build_view(cands, positions, n, CFG, D.PARAMS)
    v["demo"] = True
    return v


DEMO_FLAGS = {"PSIMETAL": ("PSIMETAL board approves a DEMO preferential issue of shares and warrants", "RESULTS / EARNINGS", 12),
              "RHOMED": ("RHOMED — DEMO order win announced to the exchange", "COMPANY HEADLINE", 140),
              "PICABLE": ("PICABLE — DEMO credit rating reaffirmed", "COMPANY HEADLINE", 300)}


def context_flags(symbols):
    """Synthetic card-star flags for the review harness only (fictional DEMO items). Stamped with the REAL clock:
    the dashboard expires stars 24 h after publication by the browser clock, and the simulated session date may be older."""
    t = datetime.now(timezone.utc)
    flags = {s: {"headline": h, "source": "DEMO fixture", "url": "https://www.nseindia.com/", "spark_note": note,
                 "published_at": iso(t - timedelta(minutes=age)), "received_at": iso(t - timedelta(minutes=age - 2)),
                 "count": 1, "sentiment": "UNKNOWN — not classified; a star means an update, not good news"}
             for s, (h, note, age) in DEMO_FLAGS.items() if s in [x.strip().upper() for x in symbols]}
    return {"flags": flags, "window_hours": 24, "rule_effect": "NONE — DEMO", "demo": True}


def context(symbol):
    """Synthetic context only, served by this review harness, never the trading server."""
    t = now()
    return {"symbol": symbol, "context_only": True, "company": [{
        "headline": symbol + " — DEMO quarterly results filing", "source": "DEMO NSE fixture",
        "url": "https://www.nseindia.com/", "published_at": iso(t - timedelta(minutes=30)),
        "received_at": iso(t - timedelta(minutes=20)), "spark_note": "RESULTS / EARNINGS",
        "timing": "DEMO CURRENT CONTEXT ONLY", "expired": False, "mapping": "DEMO fictional symbol"}],
        "macro": [{"headline": "DEMO: crude oil and geopolitical developments", "source": "DEMO macro fixture",
                   "url": "https://www.bbc.com/news", "published_at": iso(t - timedelta(hours=1)),
                   "received_at": iso(t - timedelta(minutes=45)), "spark_note": "ENERGY / GEOPOLITICAL",
                   "timing": "DEMO GENERAL CONTEXT ONLY", "expired": False}],
        "fundamentals": {"status": "FILING_NOTIFICATIONS_ONLY", "facts": [],
                         "note": "DEMO: numeric EPS/ROCE/debt remain UNKNOWN"},
        "coverage_note": "DEMO simulated context; not real news or a trading signal",
        "sources": {"demo": {"source": "DEMO feed", "status": "OK", "last_success": iso(t),
                              "latest_publication": iso(t - timedelta(minutes=30))}},
        "upstox_status": {"status": "DEMO — no API contacted"}}


def candles(sym, tf):
    step = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400, "1w": 604800}.get(tf, 900)
    base, seed = BASE.get(sym, 100.0), sum(map(ord, sym))
    end = int(D.DEMO_START.replace(tzinfo=None).replace(tzinfo=timezone.utc).timestamp())
    end -= end % step if step < 86400 else 0
    bars, p = [], base * 0.97
    for i in range(300, 0, -1):
        t = end - i * step
        if step < 86400:
            m = (t % 86400) // 60
            if not (9 * 60 + 15 <= m < 15 * 60 + 30) or datetime.fromtimestamp(t, timezone.utc).weekday() >= 5:
                continue
        drift = math.sin((i + seed) / 17.0) * 0.004 + math.sin((i * 7 + seed) / 5.0) * 0.002
        o, c = p, p * (1 + drift)
        bars.append({"t": t, "o": round(o, 2), "h": round(max(o, c) * 1.002, 2), "l": round(min(o, c) * 0.998, 2),
                     "c": round(c, 2), "v": 1000 + (seed * i) % 5000})
        p = c
    return {"symbol": sym, "tf": tf, "instrument_key": None, "source": "DEMO simulated candles (not market data)",
            "bars": bars, "note": "DEMO: generated candles"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, "application/json", json.dumps(obj, default=str).encode())

    def do_GET(self):
        u = urlsplit(self.path)
        p, qs = u.path, parse_qs(u.query)
        if p in ("/", "/index.html"):
            html = (WEB_DIRS[0] / "live_dashboard.html").read_text()
            i = html.index("<body") + html[html.index("<body"):].index(">") + 1
            return self._send(200, "text/html; charset=utf-8", (html[:i] + BANNER + html[i:]).encode())
        routes = {"/api/report": report, "/api/status": lambda: {"feed_state": "FIXTURE", "last_error": None},
                  "/api/history": lambda: {"history": []}, "/api/gems": gems, "/mast_weekly_view.json": mast,
                  "/api/refresh": lambda: {"ok": True, "note": "DEMO: nothing to refresh"}}
        if p in routes:
            return self._json(routes[p]())
        if p == "/api/context/flags":
            return self._json(context_flags((qs.get("symbols") or [""])[0].split(",")))
        if p == "/api/context":
            return self._json(context((qs.get("symbol") or [""])[0]))
        if p == "/api/columns":
            s = (qs.get("symbol") or [""])[0]
            return self._json({"columns": {"Symbol": s, "ltp": px(s), "vwap": round(BASE.get(s, 100) * 0.995, 2),
                                           "15m vwap": round(BASE.get(s, 100) * 0.993, 2), "rsi": 58.2},
                               "columns_time": iso(now()), "basis": "DEMO simulated columns"})
        if p == "/api/candles":
            return self._json(candles((qs.get("symbol") or [""])[0].upper(), (qs.get("tf") or ["15m"])[0]))
        if p.startswith("/api/") or p.startswith("/auth"):
            return self._json({"error": "DEMO: not available"}, 404)
        # static web files only (never databases, rules, tokens or other app data), from the first directory that has them
        for d in WEB_DIRS:
            f = (d / p.lstrip("/")).resolve()
            if d in f.parents and f.is_file() and f.suffix in STATIC:
                return self._send(200, STATIC[f.suffix], f.read_bytes())
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlsplit(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        if p == "/api/positions/sync":
            return self._json(sims())
        if p == "/api/positions/import":
            return self._json({"ignored": True})
        return self._json({"error": "DEMO: no positions or orders can be created"}, 403)

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8798)
    ap.add_argument("--app", choices=("native", "chartink"), default="native")
    a = ap.parse_args()
    if a.app == "chartink":
        WEB_DIRS[:] = [(ROOT / "staging" / "chartink_8787").resolve(), CHARTINK]
    os.chdir(tempfile.mkdtemp(prefix="dashboard_demo_"))
    srv = ThreadingHTTPServer((HOST, a.port), Handler)
    print("%s dashboard DEMO (simulated data) on http://%s:%d" % (a.app, HOST, a.port), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
