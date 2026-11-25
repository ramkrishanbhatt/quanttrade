"""Pilot console: a separate local web page (default http://127.0.0.1:8790) for the broker connection and the pilot
settings. Runs only against the offline simulator. It is not part of the paper apps and cannot place a real order.

    python3 -m qtn.live console [--port 8790] [--data-dir DIR]

POSTs must come from the console's own origin with a JSON body (blocks cross-site form posts from other pages).
Settings are re-validated on every save and load; the LIVE mode is refused while any live blocker remains, and
connecting never changes the mode or creates the authorization file.
"""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..timeutil import now_ist
from .broker import SimBroker
from .connection import Connection
from .ledger import LiveLedger, utc
from .oms import KILL, OrderManager
from .policy import LOSS_ACTIONS, LiveAuthorization
from .settings import LIVE_BLOCKERS, LOCKED, VERIFIED_ORDER_TYPES, VERIFIED_VALIDITY, SettingsStore, to_policy
from .upstox_broker import UpstoxBroker
from . import exit_policies as XP, fees as FEES, proposal as PR

log = logging.getLogger("qtn.live.console")
APP_ROOT = Path(__file__).resolve().parents[2]
PAGE = APP_ROOT / "web" / "live_pilot.html"


BROKERS = {"SIMULATOR": "Offline simulator", "UPSTOX_SANDBOX": "Upstox sandbox (test orders only)",
           "UPSTOX_LIVE": "Upstox live account (read-only)", "AXIS": "Axis Direct (not available yet)"}


def _upstox_live_token(cfg=None):
    """The paper app's daily Upstox OAuth token, read at connect time on this machine only (never shown or logged).
    Refused in analytics mode: the Analytics Token cannot trade and needs a whitelisted static IP even for portfolio
    and order reads, so reconciliation must use the OAuth (trading) login."""
    from ..config import Config
    from ..upstox import UpstoxClient
    cfg = cfg or Config()
    if cfg.auth_mode != "oauth":
        raise RuntimeError("Upstox live read-only needs the OAuth login (QTN_AUTH_MODE=oauth, then log in at "
                           "/auth/login); the Analytics Token is not used for reconciliation")
    return UpstoxClient(cfg).access_token()


class Console:
    def __init__(self, data_dir, clock=now_ist, broker_factory=None, factories=None):
        live = Path(data_dir) / "live"
        self.store = SettingsStore(live / "pilot_settings.json")
        self.proposals = PR.ProposalStore(live / "pilot_proposal.json")     # PROPOSED only; never activated here
        self.auth_path = live / "AUTHORIZATION.json"
        self.sandbox_token_path = live / "upstox_sandbox_token.txt"     # you create it; never displayed
        self.clock = clock
        self.factories = {"SIMULATOR": broker_factory or (lambda: SimBroker(holdings={})),
                          "UPSTOX_SANDBOX": self._upstox_sandbox, "UPSTOX_LIVE": self._upstox_live,
                          "AXIS": self._axis}
        self.factories.update(factories or {})
        self.conn = Connection(self.factories["SIMULATOR"], clock)
        self.ledger, self.reconciled = None, None
        self.lock = threading.Lock()

    # ---- broker factories (all order placement disabled: allow_orders is never True here) ----
    def _instruments(self):
        return {}            # filled from a verified Upstox instrument mapping before any order work

    def _upstox_sandbox(self):
        p = self.sandbox_token_path
        if not p.exists():
            raise RuntimeError("create %s with your 30-day sandbox token (from Upstox Developer Apps)" % p)
        return UpstoxBroker(lambda: p.read_text().strip(), self._instruments(), sandbox=True, allow_orders=False)

    def _upstox_live(self):
        return UpstoxBroker(_upstox_live_token, self._instruments(), allow_orders=False)

    def _axis(self):
        raise RuntimeError("Axis RAPID API keys not issued; adapter not built")

    def select_broker(self, kind):
        with self.lock:
            if kind not in BROKERS:
                return {"ok": False, "errors": ["unknown broker %s" % kind]}
            if self.conn.status()["state"] not in ("DISCONNECTED",):
                return {"ok": False, "errors": ["disconnect before switching broker"]}
            # Upstox OAuth tokens last the trading day; Axis's documented token lasts 15 minutes
            self.conn = Connection(self.factories[kind], self.clock, kind=kind,
                                   ttl_s=43200 if kind.startswith("UPSTOX") else 900)
            self.ledger, self.reconciled = None, None
            return {"ok": True, "broker": kind}

    def live_blockers(self):
        b = list(LIVE_BLOCKERS[self.conn.kind])
        if not self.auth_path.exists():
            b.append("no live authorization file (only you write it)")
        return b

    def _authorization(self, policy):
        try:
            a = LiveAuthorization.load(self.auth_path)
        except (ValueError, KeyError, TypeError) as e:
            return {"present": True, "valid": False, "detail": "unreadable: %s" % e}
        if a is None:
            return {"present": False, "valid": False, "detail": "absent"}
        ok = bool(policy) and a.entries_allowed(policy, self.clock())
        return {"present": True, "valid": ok, "detail": "matches current settings" if ok else
                "does not match the saved settings or has expired"}

    def state(self):
        with self.lock:
            s, errors = self.store.load(self.live_blockers())
            pol = to_policy(s) if s else None
            return {"now_ist": self.clock().isoformat(timespec="seconds"), "connection": self.conn.status(),
                    "settings": s, "settings_errors": errors, "policy_hash": pol.hash() if pol else None,
                    "mode": (s or {}).get("mode", "PAPER_SIM"), "live_blockers": self.live_blockers(),
                    "authorization": self._authorization(pol), "reconcile": self.reconciled,
                    "kill_level": KILL[self.ledger.get("kill_level", 0)] if self.ledger else KILL[0],
                    "brokers": BROKERS, "broker": self.conn.kind,
                    "locked": LOCKED, "order_types": VERIFIED_ORDER_TYPES, "validity": VERIFIED_VALIDITY,
                    "loss_actions": list(LOSS_ACTIONS), "live_trading": False, **self._proposal_state()}

    def _proposal_state(self):
        p, perr, blockers = self.proposals.load()
        return {"proposal": p, "proposal_errors": perr, "proposal_blockers": blockers,
                "proposal_hash": PR.proposal_hash(p) if p else None, "proposal_active": False,
                "catalog": {"policies": XP.POLICIES, "recommended_policy": XP.RECOMMENDED,
                            "holding_map": XP.HOLDING_MAP, "tariff": FEES.TARIFF,
                            "owner_reported_brokerage": FEES.OWNER_REPORTED,
                            "cash_sources": list(PR.CASH_SOURCES), "reentry_modes": list(PR.REENTRY_MODES)}}

    def save_proposal(self, raw):
        """Saves a PROPOSAL. Never touches the active settings, policy hash or authorization."""
        with self.lock:
            p, errors, blockers = self.proposals.save(raw)
            return {"ok": not errors, "errors": errors, "blockers": blockers, "active": False,
                    "proposal_hash": PR.proposal_hash(p) if p else None}

    def preview_proposal(self, body):
        body = body if isinstance(body, dict) else {}
        p, errors, blockers = PR.validate(body.get("proposal"))
        if errors:
            return {"ok": False, "errors": errors}
        price, stop = body.get("price"), body.get("stop")
        if not (PR._pos(price) and PR._pos(stop)) or stop >= price or price > PR.MAX_INR:
            return {"ok": False, "errors": ["example price and stop must be finite positive numbers with stop < price"]}
        try:
            return {"ok": True, "preview": PR.preview(p, float(price), float(stop)), "blockers": blockers,
                    "estimate_only": True}
        except (ArithmeticError, ValueError, TypeError) as ex:     # never a request crash
            return {"ok": False, "errors": ["preview unavailable: %s" % ex]}

    def save(self, raw):
        with self.lock:
            s, errors = self.store.save(raw, self.live_blockers())
            return {"ok": not errors, "errors": errors, "policy_hash": to_policy(s).hash() if s else None}

    def connect(self):
        with self.lock:
            st = self.conn.connect()
            self.ledger = LiveLedger(":memory:") if st["state"] == "CONNECTED" else None
            self.reconciled = None
            return st

    def disconnect(self):
        with self.lock:
            self.ledger, self.reconciled = None, None
            return self.conn.disconnect()

    def reconcile(self):
        with self.lock:
            if self.conn.status()["state"] != "CONNECTED":
                return {"ok": False, "errors": ["connect first"]}
            s, errors = self.store.load(self.live_blockers())
            if errors or not s:
                return {"ok": False, "errors": errors or ["save valid pilot settings first"]}
            m = OrderManager(self.ledger, self.conn.broker, to_policy(s), None, self.clock, self.clock().date())
            if self.ledger.get("baseline") is None:
                m.set_baseline()
            issues = m.reconcile()
            self.reconciled = {"at_utc": utc(), "clean": not issues, "issues": issues}
            return {"ok": True, **self.reconciled}


def make_handler(console, origin):
    class H(BaseHTTPRequestHandler):
        server_version = "QuantTradePilotConsole/0.1"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, code, ctype, body):
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def _json(self, obj, code=200):
            self._send(code, "application/json", json.dumps(obj, default=str).encode())

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())
            if self.path == "/api/pilot/state":
                return self._json(console.state())
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            if self.headers.get("Origin") != origin or "application/json" not in self.headers.get("Content-Type", ""):
                return self._json({"error": "refused: POST must come from %s with a JSON body" % origin}, 403)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 65536)) or b"{}") if n else {}
            except ValueError:
                return self._json({"error": "invalid JSON"}, 400)
            routes = {"/api/pilot/settings": lambda: console.save(body), "/api/pilot/connect": console.connect,
                      "/api/pilot/broker": lambda: console.select_broker(body.get("kind")),
                      "/api/pilot/disconnect": console.disconnect, "/api/pilot/reconcile": console.reconcile,
                      "/api/pilot/proposal": lambda: console.save_proposal(body),
                      "/api/pilot/proposal/preview": lambda: console.preview_proposal(body)}
            if self.path not in routes:
                return self._json({"error": "not found"}, 404)
            self._json(routes[self.path]())

    return H


def make_server(console, port=8790):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), None)
    httpd.RequestHandlerClass = make_handler(console, "http://127.0.0.1:%d" % httpd.server_address[1])
    return httpd


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m qtn.live console")
    ap.add_argument("cmd", choices=["console"])
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--data-dir", default=str(APP_ROOT / "data"))
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    httpd = make_server(Console(a.data_dir), a.port)
    log.info("pilot console on http://127.0.0.1:%d (OFFLINE SIMULATOR ONLY, no real orders)", httpd.server_address[1])
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("pilot console stopped")
