"""HTTP server (stdlib) on 127.0.0.1:8788. Serves the reused desk UI and the native API. No order endpoints."""
from __future__ import annotations

import json
import logging
import mimetypes
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import hosted_access

from .app import Runtime
from .config import APP_ROOT, LIVE_BROKER_EXECUTION
from .eod import build_eod
from .registry import registry_json
from .report import build_report, columns_for, simulations
from .timeutil import IST, UTC
from .upstox import AuthRequired, UpstoxError

WEB = APP_ROOT / "web"
# The Chartink dashboard (8787) reads chart candles from this app; nothing else gets a cross-origin grant.
CHART_ORIGINS = {"http://127.0.0.1:8787", "http://localhost:8787"}
log = logging.getLogger("qtn.server")


def make_handler(rt: Runtime):
    access = hosted_access.from_config(getattr(rt, "cfg", None))   # None = OFF (local Mac); ValueError on weak codes

    class H(BaseHTTPRequestHandler):
        server_version = "QuantTradeNext/0.1"
        role = None

        # -- PASSCODE_V1 gate (HOSTED-NATIVE-V1). A no-op when the gate is OFF. ---------------------------------
        def _secure(self):
            return (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"

        def _gate(self, method, p):
            """True when a response was already sent (request refused or answered by the gate)."""
            if access is None:
                self.role = "owner"
                return False
            if hosted_access.is_internal(self.client_address[0], self.headers):
                self.role = "internal"
                return False
            self.role = access.role_of(self.headers.get("Cookie"))
            if p in hosted_access.PUBLIC:
                return False
            if self.role is None:
                if p == "/api/health":
                    h = self._health_doc()
                    self._json({k: h[k] for k in ("ok", "engine", "feed_state")}, 200 if h["ok"] else 503)
                elif p.startswith("/api/") or method != "GET":
                    self._json({"error": "login required"}, 401)
                else:
                    self._redirect("/login")
                return True
            if p.startswith(hosted_access.OWNER_ONLY_PREFIXES) and self.role != "owner":
                self._json({"error": "owner only"}, 403)
                return True
            if method != "GET":
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != (self.headers.get("Host") or ""):
                    self._json({"error": "cross-origin request refused"}, 403)
                    return True
            return False

        def _login_page(self, msg="", code=200):
            self._send(code, "text/html; charset=utf-8", (hosted_access.LOGIN_PAGE % msg).encode())

        def _login_post(self, body):
            if access is None:
                return self._redirect("/")
            code = (parse_qs(body.decode("utf-8", "replace")).get("passcode") or [""])[0]
            client = hosted_access.client_of(self.client_address[0], self.headers)
            if access.locked(client):
                return self._login_page("Too many attempts. Try again in 15 minutes.", 429)
            role = access.login(code, client)
            if role is None:
                log.warning("passcode login failed from %s", client)
                return self._login_page("Wrong passcode.", 401)
            log.info("passcode login ok (%s) from %s", role, client)
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", access.set_cookie(role, self._secure()))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _logout(self):
            self.send_response(302)
            self.send_header("Location", "/login" if access is not None else "/")
            self.send_header("Set-Cookie", hosted_access.Access.clear_cookie(self._secure()))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _ui_config(self):
            c = rt.cfg
            return {"access": c.access_mode, "role": self.role, "core_focus": c.ui_focus == "CORE_FOCUS_V1",
                    "daily_learn": c.daily_learn, "data_retention": c.data_retention,
                    "label": "CORE \u2014 PAPER / UNDER EVALUATION", "paper_only": True,
                    "live_broker_execution": LIVE_BROKER_EXECUTION}

        def _health_doc(self):
            d = rt.desk
            st = d.status()
            hb = getattr(d, "heartbeat", None)
            age = (datetime.now(IST) - hb).total_seconds() if hb else None
            engine = "STALLED" if (age is not None and age > 30) else ("RUNNING" if hb else "NOT STARTED")
            ok = st["feed_state"] in ("LIVE", "WAITING FOR FIRST BUCKET", "WARMING UP", "PRE-OPEN", "SESSION CLOSED", "FIXTURE") \
                and engine != "STALLED"
            fh = st.get("feed_health") or {}
            return {"ok": ok, "feed_state": st["feed_state"], "engine": engine,
                    "engine_heartbeat_age_s": round(age, 1) if age is not None else None,
                    "provider": d.provider, "auth": rt.client.auth_status(),
                    "last_eval_utc": st["last_eval_utc"], "last_eval_ms": st["last_eval_ms"],
                    "last_boundary": st["last_boundary"], "live_since": st["live_since"],
                    "last_error": st.get("last_error"),
                    "feed": {k: fh.get(k) for k in ("state", "connected", "last_message_utc", "messages",
                                                    "reconnects", "next_retry_s", "subscribed", "acknowledged",
                                                    "decode_errors", "duplicates", "market_status")},
                    "universe_size": st["universe_size"], "quotes": st["quotes"],
                    "bootstrap": {k: rt.bootstrap_state.get(k) for k in ("stage", "done", "total", "started_ist",
                                                                        "finished_ist", "duration_s", "subscribed_keys")},
                    "bootstrap_errors": len(rt.bootstrap_state.get("errors", [])),
                    "latency": d.latency() if d else None,
                    "rest_budget": (rt.client.limiter.status() if getattr(rt, "client", None)
                                    and hasattr(rt.client.limiter, "status") else None),
                    "news": rt.news.state if rt.news else {"status": "NOT STARTED"},
                    "eod_written": rt.eod_done,
                    "live_broker_execution": LIVE_BROKER_EXECUTION}

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, code, ctype, body, headers=None):
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # the client stopped waiting (page reload, restart warm-up): nothing to answer, not a server error
                self.close_connection = True
                log.debug("client disconnected before the response to %s", self.path)

        def _json(self, obj, code=200):
            self._send(code, "application/json", json.dumps(obj, default=str).encode())

        def _file(self, path: Path):
            if not path.is_file():
                return self._json({"error": "not found"}, 404)
            self._send(200, mimetypes.guess_type(str(path))[0] or "application/octet-stream", path.read_bytes())

        def _redirect(self, url):
            self.send_response(302)
            self.send_header("Location", url)
            self.end_headers()

        def do_GET(self):
            u = urlsplit(self.path)
            p, qs = u.path, parse_qs(u.query)
            d = rt.desk
            if p == "/logout":
                return self._logout()
            if self._gate("GET", p):
                return
            if p == "/login":
                return self._login_page() if access is not None else self._redirect("/")
            try:
                if p == "/api/ui-config":
                    return self._json(self._ui_config())
                if p == "/api/learn/index":
                    from .daily_learn import read_index
                    return self._json({"index": read_index(rt.cfg.learn_dir)})
                if p == "/api/learn/export.zip":
                    from .daily_learn import export_zip
                    return self._send(200, "application/zip", export_zip(rt.cfg.learn_dir),
                                      {"Content-Disposition": 'attachment; filename="quanttrade_learn_%s.zip"'
                                                              % datetime.now(IST).strftime("%Y%m%d_%H%M")})
                if p in ("/", "/index.html"):
                    return self._file(WEB / "live_dashboard.html")
                if p in ("/api/index-options", "/index_options.html"):   # INDEX_OPTIONS_PAPER_V1, read-only
                    arm = getattr(rt, "index_options", None)
                    if arm is None:
                        return self._json({"error": "not found"}, 404)
                    if p == "/index_options.html":
                        return self._file(WEB / "index_options.html")
                    return self._send(200, "application/json", json.dumps(arm.snapshot(), default=str).encode())
                if p == "/api/report":
                    rep = build_report(d)
                    try:   # display-only: Main calls get the same scanner-group chips as Core, from Main's OWN ruleset
                        from .gems import evidence_groups
                        main = next((r for r in d.runners if r.role == "MAIN" and not r.monitor_only), None) if d else None
                        if main is not None:   # all-or-nothing: compute every row first, then attach
                            todo = [c for c in rep.get("long_lifecycle", []) + rep.get("short_lifecycle", []) if "groups" not in c]
                            computed = [evidence_groups(c.get("families"), main.rs) for c in todo]
                            for c, g in zip(todo, computed):
                                c["groups"] = g
                    except Exception as exc:
                        rep["groups_error"] = type(exc).__name__
                    return self._json(rep)
                if p == "/api/quotes":                    # bounded local quote service (Chartink paper bridge)
                    syms = [x for x in (qs.get("symbols", [""])[0]).split(",") if x][:200]
                    return self._json(d.quote_snapshot(syms) if d else {"quotes": {}, "status": "NO DESK"})
                if p == "/api/regime":                    # as-of market direction (Chartink C4 regime gate, 2026-10-23)
                    from datetime import datetime as _dt, timezone as _tz
                    return self._json(d.regime(_dt.now(_tz.utc)) if d else {"status": "NO DESK"})
                if p == "/api/candles":                   # card chart, display only (2026-11-03)
                    from .chart_data import candles
                    origin = self.headers.get("Origin", "")
                    cors = {"Access-Control-Allow-Origin": origin} if origin in CHART_ORIGINS else {}
                    try:
                        body = candles(rt.cfg, d.by_symbol if d else {}, (qs.get("symbol") or [""])[0], (qs.get("tf") or ["15m"])[0])
                    except ValueError as e:
                        return self._send(400, "application/json", json.dumps({"error": str(e)}).encode(), cors)
                    return self._send(200, "application/json", json.dumps(body).encode(), cors)
                if p == "/api/gems/fresh":
                    # Read-only, display-only: every eligible fresh Core candidate (the view keeps 5 per side).
                    # Coherent paging: no `snapshot` -> a new immutable snapshot; with `snapshot` -> a page of it, or
                    # 409 when it expired (the client restarts from offset 0). Pages are bounded (<= 100 rows).
                    core = getattr(rt, "core", None)
                    if core is None:
                        return self._json({"connected": False, "reason": getattr(rt, "core_error", None)
                                           or "Core paper disabled or not initialized"})
                    from .core_fresh import snapshot, cached, page, admission_preview
                    side = (qs.get("side") or ["long"])[0]
                    if side not in ("long", "short"):
                        return self._send(400, "application/json", json.dumps({"error": "side must be long or short"}).encode())
                    sid = (qs.get("snapshot") or [""])[0]
                    payload = cached(sid) if sid else snapshot(core)
                    if payload is None:
                        return self._send(409, "application/json", json.dumps(
                            {"error": "snapshot expired; restart from offset 0", "code": "SNAPSHOT_EXPIRED"}).encode())
                    try:
                        body = page(payload, side, (qs.get("offset") or ["0"])[0], (qs.get("limit") or ["5"])[0])
                    except ValueError:
                        return self._send(400, "application/json", json.dumps({"error": "offset/limit must be integers"}).encode())
                    body["rows"] = admission_preview(core, [dict(r) for r in body["rows"]], payload["as_of"])
                    return self._send(200, "application/json", json.dumps(body, default=str).encode())
                if p in ("/api/gems", "/api/core/research"):
                    from .gems import not_connected_payload
                    origin = self.headers.get("Origin", "")
                    cors = {"Access-Control-Allow-Origin": origin} if origin in CHART_ORIGINS else {}
                    core = getattr(rt, "core", None)
                    if core is None:
                        v = not_connected_payload(datetime.now(IST))
                        v["reason"] = getattr(rt, "core_error", None) or "Core paper disabled or not initialized"
                    elif p == "/api/core/research":
                        v = core.book.research(datetime.now(IST))
                    else:
                        # One consistent state: the worker cannot write between the positions read and the view.
                        # Positions are read first under the same (re-entrant) book lock, then the view.
                        with core.book.lock:
                            snap_positions = core.book.positions()
                            v = core.view()
                        try:   # display-only modelled capacity (qtn/core_capacity.py); never alters Core records
                            from .core_capacity import annotate
                            annotate(v, getattr(d, "daily", {}) if d else {})
                        except Exception:
                            pass
                        try:   # read-only admission-guard labels (qtn/core_fresh.py); never changes admission
                            from .core_fresh import admission_preview
                            for _side in ("long", "short"):
                                admission_preview(core, v["fresh"][_side], v.get("as_of"))
                        except Exception as exc:
                            v["admission_preview_error"] = type(exc).__name__
                        v["params"]["max_open_per_account"] = core.book.policy.get("max_open_per_account")
                        v["params"]["max_entries_per_account_day"] = core.book.policy.get("max_entries_per_account_day")
                        asof = v.get("as_of")   # same clock as the view's own valuation
                        try:
                            asof = asof if isinstance(asof, datetime) else datetime.fromisoformat(str(asof)) if asof else datetime.now(IST)
                        except (TypeError, ValueError):
                            asof = datetime.now(IST)
                        eod = {}
                        try:   # EOD_MARK_V1 (qtn/eod_mark.py): post-session auction / last-trade marks; read-only overlay
                            from .eod_mark import annotate_gems
                            eod = annotate_gems(v, snap_positions, now=asof, data_dir=rt.cfg.data_dir,
                                                ledger_path=getattr(rt.ledger, "path", ""))
                        except Exception as exc:
                            v["eod_marks_error"] = type(exc).__name__
                        try:   # per-account return on entry notional (qtn/core_accounting.py); read-only
                            from .core_accounting import account_returns
                            v["account_returns"] = account_returns(snap_positions, asof,
                                                                   core.book.policy["quote_max_age_s"], eod_marks=eod)
                        except Exception as exc:
                            v["account_returns_error"] = type(exc).__name__
                    return self._send(200, "application/json", json.dumps(v, default=str).encode(), cors)
                if p == "/api/capacity":                  # display-only liquidity ceiling for BOTH apps (18 Nov)
                    from .liquidity_capacity import snapshot as cap_snapshot, MAX_SYMBOLS
                    origin = self.headers.get("Origin", "")
                    cors = {"Access-Control-Allow-Origin": origin} if origin in CHART_ORIGINS else {}
                    syms = [x for x in (qs.get("symbols", [""])[0]).split(",") if x]
                    if len(syms) > MAX_SYMBOLS:
                        return self._send(400, "application/json", json.dumps(
                            {"error": "at most %d symbols per request" % MAX_SYMBOLS}).encode(), cors)
                    if d is None:
                        return self._send(200, "application/json", json.dumps({"rows": {}, "status": "NO DESK"}).encode(), cors)
                    body = cap_snapshot(d, syms, datetime.now(IST), getattr(rt.cfg, "data_dir", None), getattr(rt, "core", None))
                    return self._send(200, "application/json", json.dumps(body, default=str).encode(), cors)
                if p == "/api/latency":
                    return self._json(d.latency() if d else {})
                if p == "/api/status":
                    st = d.status()
                    if getattr(d,'paper_quantity_policy',None):st['paper_quantity_policy']=d.paper_quantity_policy
                    st["bootstrap"] = rt.bootstrap_state
                    st["auth"] = rt.client.auth_status()
                    # the legacy UI treats last_error as CAPTURE ERROR; native distinct states travel in feed_state
                    return self._json(st)
                if p == "/api/health":
                    h = self._health_doc()
                    return self._json(h, 200 if h["ok"] else 503)
                if p == "/api/history":
                    hist = [c for c in rt.ledger.calls() if c["session_date"] != str(d.session) and c.get("strategy") == d.runners[0].name]
                    return self._json({"history": hist[-300:]})
                if p == "/api/columns":
                    return self._json(columns_for(d, (qs.get("symbol") or [""])[0]))
                if p == "/api/registry":
                    return self._json(registry_json())
                if p == "/api/context/flags":
                    from .native_context import context_flags
                    syms = [s.strip().upper() for s in (qs.get("symbols") or [""])[0].split(",") if s.strip()]
                    return self._json(context_flags(rt, syms))
                if p == "/api/context":
                    from .native_context import context_view
                    try:
                        return self._json(context_view(rt, (qs.get("symbol") or [""])[0],
                                                       (qs.get("entry_time") or [None])[0]))
                    except (ValueError, TypeError):
                        return self._json({"error": "invalid symbol or timezone-aware entry time"}, 400)
                if p == "/api/rules":
                    return self._json({"rulesets": rt.rulesets})
                if p == "/api/refresh":
                    return self._json({"ok": True, "note": "native feed is continuous; nothing to refresh"})
                rep_dir = rt.cfg.data_dir / ("reports" if d.provider == "upstox" else "reports_fixture")
                if p == "/api/eod":
                    hp, jp = build_eod(d, rep_dir)
                    return self._json({"url": "/reports/" + hp.name, "json": "/reports/" + jp.name})
                if p.startswith("/reports/"):
                    return self._file(rep_dir / Path(p).name)
                if p == "/output/continuous_patterns.json":
                    from .lab import patterns_across_sessions
                    return self._json(patterns_across_sessions(rt.ledger))
                if p == "/rule_lab_report.json":
                    from .lab import rule_lab_report
                    rep = rule_lab_report(rt.ledger, APP_ROOT / "rules" / "proposals")
                    rep["rulesets"] = [{"id": r["ruleset_id"], "role": r["role"], "version": r["version"],
                                        "changes": r.get("changes_from_parent")} for r in rt.rulesets]
                    return self._json(rep)
                if p == "/health":
                    return self._file(WEB / "health.html")
                if p == "/auth/login":
                    return self._redirect(rt.client.authorize_url())
                if p == "/auth/callback":
                    code = (qs.get("code") or [None])[0]
                    if not code:
                        return self._json({"error": "missing code"}, 400)
                    res = rt.client.exchange_code(code, (qs.get("state") or [None])[0])
                    body = ("<!doctype html><meta charset=utf-8><title>Upstox connected</title><body style='font:14px system-ui;background:#0b0f17;color:#dfe6f3'>"
                            "<p>Upstox token saved locally (%s). The feed starts automatically; LIVE appears only after a verified stream.</p>"
                            "<p><a style='color:#00c8bc' href='/'>Open desk</a></p>" % res["saved_to"]).encode()
                    return self._send(200, "text/html; charset=utf-8", body)
                safe = (WEB / p.lstrip("/")).resolve()
                if WEB.resolve() in safe.parents:
                    return self._file(safe)
                return self._json({"error": "not found"}, 404)
            except AuthRequired as e:
                return self._json({"error": "AUTH REQUIRED: %s" % e}, 401)
            except UpstoxError as e:
                return self._json({"error": str(e)}, 502)
            except Exception as e:  # never leak secrets; message only
                log.exception("GET %s", p)
                return self._json({"error": "%s: %s" % (type(e).__name__, e)}, 500)

        def do_POST(self):
            p = urlsplit(self.path).path
            n = min(int(self.headers.get("Content-Length") or 0), 1 << 20)
            body = self.rfile.read(n) if n else b"{}"
            if self._gate("POST", p):
                return
            if p == "/login":
                return self._login_post(body)
            try:
                payload = json.loads(body or b"{}")
            except ValueError:
                payload = {}
            d = rt.desk
            if p == "/api/positions/sync":
                return self._json({"positions": [], "simulations": simulations(d),
                                   "summaries": [r.summary(datetime.now(IST).isoformat(timespec="seconds")) for r in d.runners]})
            if p == "/api/positions/import":
                return self._json({"ignored": True, "note": "browser-declared legacy positions are not imported into the native ledger"})
            if p == "/api/positions":
                key = json.dumps([payload.get("session_date"), payload.get("rules_version"), payload.get("side"),
                                  payload.get("symbol")], separators=(",", ":"))
                for r in d.runners:
                    if key in r.positions:
                        return self._json({"position": dict(r.positions[key], duplicate_prevented=True)})
                return self._json({"error": "Manual entries are disabled in the native app: paper positions open automatically "
                                            "only for confirmed Diamonds. No broker order is ever placed."}, 403)
            return self._json({"error": "not found"}, 404)

    return H


def desk_server(addr, handler):
    """HOSTED-NATIVE-V1: the stdlib default listen backlog (5) resets connections when a browser loads the desk's ~20
    scripts at once (seen 21 Nov on a busy fixture desk). A deeper backlog only queues them. The subclass is built at
    call time from the module's ThreadingHTTPServer, so tests that substitute that class keep working."""
    cls = type("DeskServer", (ThreadingHTTPServer,), {"request_queue_size": 128, "daemon_threads": True})
    return cls(addr, handler)


def serve(rt: Runtime):
    from .ops import InstanceLock
    lock = InstanceLock(rt.cfg.data_dir).acquire()   # refuses a second instance (no double trading)
    rt.start()
    httpd = desk_server((rt.cfg.host, rt.cfg.port), make_handler(rt))
    log.info("QuantTrade Next on http://%s:%d (provider=%s, PAPER ONLY)", rt.cfg.host, rt.cfg.port, rt.cfg.provider)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        rt.stop.set()
        if rt.feed:
            rt.feed.stop()
        if getattr(rt, "core", None) is not None:
            rt.core.close()
        desk = getattr(rt, "desk", None)
        if desk is not None and getattr(desk, "trace", None) is not None:
            desk.trace.close()        # TIMING-TRACE-V1: flush queue + final counters (no-op when disabled)
        httpd.server_close()
        lock.release()
        log.info("stopped cleanly; positions/calls are in SQLite and reload on restart")
