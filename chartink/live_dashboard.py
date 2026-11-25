#!/usr/bin/env python3
"""Local-only QuantTrade live dashboard.

Read-only: attaches to the user's local Chrome debugging profile via the
existing collector, writes local evidence, and serves a dashboard at localhost.
No order endpoints exist in this program.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import sqlite3
import snapshot_store
import re
import threading
import time
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from datetime import datetime


ROOT = Path(__file__).resolve().parent
REPORT_JSON = ROOT / "latest_quanttrade_report.json"
status = {"running": False, "last_run": None, "last_error": None}
lock = threading.Lock()
latest_delta: dict = {"mode": "none", "note": "No cycle yet"}
_delta_tracker = None


def update_delta() -> None:
    """Diff the new report against the previous cycle so only changes go to the LLM layer."""
    global _delta_tracker, latest_delta
    try:
        from delta_update import DeltaTracker
        rules = json.loads((ROOT / "rules.json").read_text(encoding="utf-8"))
        if _delta_tracker is None:
            _delta_tracker = DeltaTracker(rules.get("delta_update"))
        latest_delta = _delta_tracker.update(json.loads(REPORT_JSON.read_text(encoding="utf-8")))
        output = ROOT / "output" / "llm_delta_latest.json"
        output.parent.mkdir(exist_ok=True)
        temporary = output.with_suffix(".tmp")
        temporary.write_text(json.dumps(latest_delta), encoding="utf-8")
        temporary.replace(output)
    except Exception as error:  # never let the optional delta feed break capture
        latest_delta = {"mode": "error", "error": str(error)}


PROGRAM_TIMEOUTS=(150,180)  # capture, engine (seconds); measured cycle times are exposed in /api/status

def run_program(cmd,limit):
    """Run a child in its own process group and kill the whole group on timeout.
    subprocess.run(timeout=...) kills only the direct child; a Playwright/Node grandchild can keep the
    pipes open and hang the capture loop forever (the 12:19 IST stall on 2026-10-16)."""
    import os,signal
    proc=subprocess.Popen(cmd,cwd=ROOT,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    try:
        out,err=proc.communicate(timeout=limit);return proc.returncode,out,err
    except subprocess.TimeoutExpired:
        try:os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        try:proc.communicate(timeout=10)
        except Exception:pass
        return 'TIMEOUT','',''

def capture_and_evaluate() -> None:
    if not lock.acquire(blocking=False):
        return
    try:
        status.update(running=True, last_error=None)
        timings={}
        for program,limit in (("quanttrade_playwright.py",PROGRAM_TIMEOUTS[0]),("quanttrade_engine.py",PROGRAM_TIMEOUTS[1])):
            started=time.monotonic()
            code,out,err=run_program([sys.executable, str(ROOT / program), "capture"] if program == "quanttrade_playwright.py" else [sys.executable, str(ROOT / program)],limit)
            timings[program]=round(time.monotonic()-started,1)
            status["timings_s"]=timings
            if code=='TIMEOUT':
                raise RuntimeError(f"{program} exceeded {limit}s and was stopped (whole process group). Previous evidence kept; next cycle retries.")
            if code:
                raise RuntimeError(f"{program}: "+((err or '').strip() or (out or '').strip() or 'failed')[-600:])
        status["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S");status["last_success_utc"]=__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="seconds")
        from position_store import sync
        sync(ROOT)
        from position_store import simulations
        simulations(ROOT)
        from pattern_learning import learn
        learned=learn(ROOT)
        output=ROOT/'output'/'continuous_patterns.json';output.parent.mkdir(exist_ok=True)
        temporary=output.with_suffix('.tmp');temporary.write_text(json.dumps(learned));temporary.replace(output)
        update_delta()
    except Exception as error:  # report failure in the local UI
        status["last_error"] = str(error);status["last_error_utc"]=__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="seconds")
    finally:
        status["running"] = False
        lock.release()


def scheduler(interval_seconds: int) -> None:
    while True:
        capture_and_evaluate()
        time.sleep(interval_seconds)



_HORIZON_CACHE = {}
_CLOCK = __import__("re").compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def horizon_policy(root):
    """Display-only map {rules_version: {time_exit_ist, source}} from the rule files the engine loads
    (rules*.json in the app root and rules_active_shadows/*.json). A version whose files record exactly one
    time_exit_ist gets it; several distinct values -> time_exit_ist None plus the list (the UI then shows HORIZON ?).
    Read-only; cached by file mtimes; never used by admission, ranking, exits or ledgers."""
    root = Path(root)
    files = sorted(root.glob("rules*.json")) + sorted((root / "rules_active_shadows").glob("*.json"))
    key = tuple((str(f), f.stat().st_mtime_ns) for f in files)
    if _HORIZON_CACHE.get("key") == key:
        return _HORIZON_CACHE["value"]

    def walk(o, out):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "time_exit_ist" and isinstance(v, str):
                    out.add(v)
                else:
                    walk(v, out)
        elif isinstance(o, list):
            for v in o:
                walk(v, out)
        return out

    found = {}
    for f in files:
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        v = r.get("version") if isinstance(r, dict) else None
        if not isinstance(v, str):
            continue
        found.setdefault(v, {"times": set(), "sources": []})
        found[v]["times"] |= walk(r, set())
        found[v]["sources"].append(f.relative_to(root).as_posix())
    value = {}
    for v, d in found.items():
        t = sorted(d["times"])
        valid = len(t) == 1 and _CLOCK.match(t[0]) is not None
        value[v] = {"time_exit_ist": t[0] if valid else None, "source": ", ".join(d["sources"])}
        if len(t) > 1:
            value[v]["time_exit_values"] = t
            value[v]["reason"] = "conflicting time_exit_ist values"
        elif len(t) == 1 and not valid:
            value[v]["time_exit_values"] = t
            value[v]["reason"] = "invalid time_exit_ist (not a 00:00-23:59 clock time)"
        elif not t:
            value[v]["reason"] = "no time_exit_ist recorded"
    _HORIZON_CACHE.update(key=key, value=value)
    return value

class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self) -> None:  # noqa: N802
        if self.path=='/api/positions':
            from position_store import sync
            self._json(HTTPStatus.OK,{'positions':sync(ROOT)});return
        if self.path=='/api/evidence_status':
            import evidence_budget
            from zoneinfo import ZoneInfo
            self._json(HTTPStatus.OK,evidence_budget.status_for_path(ROOT/"quanttrade_evidence.sqlite3",datetime.now(ZoneInfo('Asia/Kolkata')).date().isoformat()));return
        if self.path == '/api/history':
            records=[]
            if not (ROOT/"quanttrade_evidence.sqlite3").exists():  # fresh install: never create the live DB from a read
                self._json(HTTPStatus.OK,{'history':[],'evidence_status':'WAITING FOR FIRST CAPTURE'});return
            with snapshot_store.connect(ROOT/"quanttrade_evidence.sqlite3",readonly=True) as db:
                db.row_factory=sqlite3.Row
                has_legacy=db.execute("SELECT 1 FROM sqlite_master WHERE name='opportunity_ledger'").fetchone()
                for r in (db.execute('SELECT * FROM opportunity_ledger ORDER BY session_date DESC,last_seen_utc DESC LIMIT 1000') if has_legacy else []):
                    p=json.loads(r['last_payload_json'])
                    original=db.execute('SELECT rules_version,payload_json FROM research_call_events WHERE session_date=? AND side=? AND symbol=? LIMIT 1',(r['session_date'],r['side'],r['symbol'])).fetchone()
                    exit_record=db.execute('SELECT observed_at,ltp FROM research_exit_events WHERE session_date=? AND side=? AND symbol=? LIMIT 1',(r['session_date'],r['side'],r['symbol'])).fetchone()
                    from research_policy import number
                    quote=number(p.get('ltp'));entry=r['entry_ltp'];sign=1 if r['side']=='long' else -1
                    initial=json.loads(original['payload_json']) if original else {}
                    p['initial_stop']=initial.get('initial_stop')
                    p.update(symbol=r['symbol'],side=r['side'],session_date=r['session_date'],rules_version=original['rules_version'] if original else 'legacy',grade=initial.get('grade'),families=initial.get('families',[]),rank_score=initial.get('rank_score'),entry_time=r['entry_ready_utc'],entry_ltp=entry,entry_range_low=r['entry_range_low'],entry_range_high=r['entry_range_high'],trailing_stop=r['trailing_stop'],lifecycle_status=r['lifecycle_status'],quote_stale=True,legacy=True,return_frozen=bool(exit_record),gain_since_entry_pct=sign*((exit_record['ltp'] if exit_record else quote)/entry-1)*100 if entry and (exit_record or quote) else None)
                    if exit_record:p.update(exit_signal_time=exit_record['observed_at'],exit_signal_ltp=exit_record['ltp'],after_exit_pct=sign*(quote/exit_record['ltp']-1)*100 if quote else None)
                    records.append(p)
                exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='architecture_calls'").fetchone()
                if exists:
                    records.extend(json.loads(r[0]) for r in db.execute('SELECT payload FROM architecture_calls ORDER BY session DESC LIMIT 1000'))
            self._json(HTTPStatus.OK,{'history':records});return
        if urlparse(self.path).path in ('/api/chart','/api/columns'):
            params=parse_qs(urlparse(self.path).query)
            symbol=params.get('symbol',[''])[0];day=params.get('session',[''])[0]
            try:
                if not (day=='latest' and urlparse(self.path).path=='/api/columns'):datetime.strptime(day,'%Y-%m-%d')
                if not re.fullmatch(r'[A-Z0-9&_.-]{1,40}',symbol):raise ValueError()
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST,{'error':'Invalid symbol or session'});return
            from rule_lab import numeric
            if day=='latest':
                with snapshot_store.connect(ROOT/"quanttrade_evidence.sqlite3",readonly=True) as db:
                    t=db.execute('SELECT MAX(captured_at_utc) FROM dashboard_row_history WHERE symbol=?',(symbol,)).fetchone()[0]
                    rows=[{k.lower():v for k,v in json.loads(raw).items()} for raw, in db.execute('SELECT columns_json FROM dashboard_row_history WHERE symbol=? AND captured_at_utc=?',(symbol,t))] if t else []
                prices={numeric(r.get('ltp')) for r in rows}-{None}
                row=max(rows,key=lambda r:len(r)) if rows and len(prices)==1 else {}
                self._json(HTTPStatus.OK,dict(symbol=symbol,columns=row,columns_time=t,quote_conflict=len(prices)>1));return
            grouped={}
            with snapshot_store.connect(ROOT/"quanttrade_evidence.sqlite3",readonly=True) as db:
                for t,raw in db.execute('SELECT captured_at_utc,columns_json FROM dashboard_row_history WHERE symbol=? AND captured_at_utc>=? AND captured_at_utc<? ORDER BY captured_at_utc',(symbol,day+'T03:45:00',day+'T10:00:00')):
                    row={k.lower():v for k,v in json.loads(raw).items()};q=numeric(row.get('ltp'))
                    if q is not None:grouped.setdefault(t,[]).append(row)
            points=[];last_columns={};columns_time=None
            for t,rows in grouped.items():
                prices={numeric(r.get('ltp')) for r in rows}
                if len(prices)!=1:
                    points.append(dict(time=t,ltp=None,conflict=True));continue
                row=max(rows,key=lambda r:sum(numeric(v) is not None for v in r.values()))
                last_columns=row;columns_time=t
                points.append(dict(time=t,ltp=next(iter(prices)),vwap=numeric(row.get('15m vwap')),ema=numeric(row.get('15m ema'))))
            result=dict(symbol=symbol,session=day,columns=last_columns,columns_time=columns_time)
            if urlparse(self.path).path=='/api/chart':result.update(kind='OBSERVED_LTP_NOT_OHLC_BARS',points=points)
            self._json(HTTPStatus.OK,result);return
        if self.path == "/api/report":
            if not REPORT_JSON.exists():
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Waiting for first capture"})
                return
            rep = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
            try:   # display-only: horizon chips/tiles read each ledger's recorded same-day time exit (never trading input)
                rep["horizon_policy"] = horizon_policy(ROOT)
            except Exception as exc:
                rep["horizon_policy_error"] = type(exc).__name__
            self._json(HTTPStatus.OK, rep)
            return
        if self.path == "/api/delta":
            self._json(HTTPStatus.OK, latest_delta)
            return
        if self.path == "/api/status":
            self._json(HTTPStatus.OK, status)
            return
        if self.path == "/api/refresh":
            threading.Thread(target=capture_and_evaluate, daemon=True).start()
            self._json(HTTPStatus.ACCEPTED, {"status": "refresh requested"})
            return
        if self.path.startswith("/api/eod_patterns"):
            try:
                from eod_pattern_report import generate_eod_pattern_report
                report = generate_eod_pattern_report()
                self._json(HTTPStatus.OK, {k: v for k, v in report.items() if k != "calls_detail"})
            except Exception as error:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)})
            return
        if self.path.startswith("/api/eod"):
            result = subprocess.run([sys.executable, str(ROOT / "eod_analysis_web.py")], cwd=ROOT, text=True, capture_output=True, timeout=120)
            if result.returncode:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": result.stderr.strip() or "EOD report failed"})
                return
            filename = Path(result.stdout.strip()).name if result.stdout.strip() else "eod_latest.html"
            self._json(HTTPStatus.OK, {"status": "complete", "url": "/output/" + filename})
            return
        if urlparse(self.path).path == "/":
            self.path = "/live_dashboard.html"
        super().do_GET()

    def _json(self, code: HTTPStatus, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass  # browser closed the request (tab reload/timeout) before the reply; the server-side work already finished

    def do_POST(self):
        # Only requests from the dashboard origin may write local position records.
        origin=self.headers.get('Origin')
        if origin and origin!='http://'+self.headers.get('Host',''):
            self._json(HTTPStatus.FORBIDDEN,{'error':'Dashboard origin required'});return
        try:
            size=int(self.headers.get('Content-Length',0))
            if size<0 or size>16384:raise ValueError('Invalid request size')
            data=json.loads(self.rfile.read(size) or '{}')
            from position_store import create,sync,import_declared
            if self.path=='/api/positions/import':
                self._json(HTTPStatus.OK,{'position':import_declared(ROOT,data)});return
            if self.path=='/api/positions':
                p=create(ROOT,data,json.loads(REPORT_JSON.read_text()))
                self._json(HTTPStatus.OK,{'position':p});return
            if self.path=='/api/positions/sync':
                from position_store import simulations
                sims=simulations(ROOT);from position_store import strategy_summaries;from datetime import datetime as _d;from zoneinfo import ZoneInfo as _Z;self._json(HTTPStatus.OK,{'positions':sync(ROOT),'simulations':sims,'summaries':strategy_summaries(sims,_d.now(_Z('Asia/Kolkata')).date().isoformat())});return
            self._json(HTTPStatus.NOT_FOUND,{'error':'Unknown endpoint'})
        except (ValueError,TypeError,KeyError) as e:
            self._json(HTTPStatus.BAD_REQUEST,{'error':str(e)})

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="Local read-only QuantTrade dashboard")
    parser.add_argument("--interval", type=int, default=60, help="Capture interval in seconds")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    threading.Thread(target=scheduler, args=(args.interval,), daemon=True).start()
    print(f"QuantTrade dashboard: http://127.0.0.1:{args.port}")
    print("Read-only collector started. Press Ctrl+C to stop.")
    ThreadingHTTPServer(("127.0.0.1", args.port), DashboardHandler).serve_forever()


if __name__ == "__main__":
    main()
