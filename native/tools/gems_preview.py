"""Gems — Core Experimental: standalone DEMO preview server (SIMULATED DATA ONLY).

    python3 tools/gems_preview.py [--port 8799]

Isolation (tested in tests/test_gems_view.py):
* imports only qtn.gems, qtn.gems_demo and qtn.timeutil: no app, engine, ledger, broker, Upstox client or auth;
* binds 127.0.0.1 only; GET of three fixed paths only; no write routes, no order routes;
* runs from a fresh temporary directory and writes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qtn import gems as G  # noqa: E402
from qtn import gems_demo as D  # noqa: E402

HOST = "127.0.0.1"
WEB = ROOT / "web"
CFG = json.loads((ROOT / "rules/native_v1_main.json").read_text())
STARTED = time.monotonic()
FILES = {"/": ("gems_preview.html", "text/html; charset=utf-8"),
         "/gems_tab.js": ("gems_tab.js", "application/javascript; charset=utf-8")}


def payload():
    now, cands, positions = D.scenario(time.monotonic() - STARTED)
    v = G.build_view(cands, positions, now, CFG, D.PARAMS)
    v["demo"] = {"label": "DEMO — SIMULATED DATA", "symbols": "fictional", "ledger": "none", "orders": "none"}
    return v


def _enc(o):
    if isinstance(o, datetime):
        return o.isoformat()
    raise TypeError(type(o).__name__)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/gems":
            body, ctype = json.dumps(payload(), default=_enc).encode(), "application/json"
        elif path in FILES:
            name, ctype = FILES[path]
            body = (WEB / name).read_bytes()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.send_error(405)

    do_PUT = do_DELETE = do_PATCH = do_POST

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8799)
    a = ap.parse_args()
    os.chdir(tempfile.mkdtemp(prefix="gems_preview_"))
    srv = ThreadingHTTPServer((HOST, a.port), Handler)
    print("Gems DEMO preview (simulated data) on http://%s:%d  cwd=%s" % (HOST, a.port, os.getcwd()), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
