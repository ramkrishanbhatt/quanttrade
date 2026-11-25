"""PASSCODE_V1 (HOSTED-NATIVE-V1, 21 Nov 2026): light access gate for the hosted desk. OFF unless QTN_ACCESS=PASSCODE_V1.

Two passcodes, both from environment variables and never written to disk, logs or any response:
  QTN_ACCESS_PASSCODE  shared by the owner with up to ~10 invitees -> role "viewer" (every page and read API)
  QTN_OWNER_PASSCODE   owner only                                  -> role "owner" (also Upstox OAuth, learn export)
A successful login sets a signed, expiring cookie (HMAC-SHA256; HttpOnly, SameSite=Strict, Secure behind TLS). The
signing key is derived from QTN_SESSION_SECRET plus both passcodes, so changing a passcode logs everyone out.
Repeated wrong passcodes lock that client out for 15 minutes (5 failures), and everyone out after 30 failures in
15 minutes. This is a gate against casual public discovery of the URL, not per-user accounts.
"""
from __future__ import annotations

import hashlib
import hmac
import threading
import time

ID = "PASSCODE_V1"
COOKIE = "qtn_s"
MIN_LEN = 8
MAX_AGE_S = 30 * 86400
FAIL_WINDOW_S = 15 * 60
FAIL_LIMIT_CLIENT = 5
FAIL_LIMIT_GLOBAL = 30
ROLES = ("viewer", "owner")


class Access:
    def __init__(self, viewer_code: str, owner_code: str, secret: str = "", clock=time.time, max_age_s: int = MAX_AGE_S):
        viewer_code, owner_code = (viewer_code or "").strip(), (owner_code or "").strip()
        if len(viewer_code) < MIN_LEN or len(owner_code) < MIN_LEN:
            raise ValueError("QTN_ACCESS_PASSCODE and QTN_OWNER_PASSCODE must each be at least %d characters" % MIN_LEN)
        if hmac.compare_digest(viewer_code, owner_code):
            raise ValueError("QTN_ACCESS_PASSCODE and QTN_OWNER_PASSCODE must differ")
        self._codes = {"viewer": viewer_code.encode(), "owner": owner_code.encode()}
        self._key = hashlib.sha256(b"qtn-access-v1\0" + (secret or "").encode() + b"\0" + self._codes["viewer"]
                                   + b"\0" + self._codes["owner"]).digest()
        self.clock = clock
        self.max_age_s = max_age_s
        self._fails = {}
        self._lock = threading.Lock()

    # -- passcodes ---------------------------------------------------------------------------------------------
    def check_passcode(self, code):
        b = (code or "").strip().encode()
        role = None
        for r in ROLES:                       # compare against both every time (no early exit timing difference)
            if hmac.compare_digest(b, self._codes[r]):
                role = r
        return role

    def _recent(self, now):
        cut = now - FAIL_WINDOW_S
        for k in list(self._fails):
            self._fails[k] = [t for t in self._fails[k] if t > cut]
            if not self._fails[k]:
                del self._fails[k]

    def locked(self, client):
        now = self.clock()
        with self._lock:
            self._recent(now)
            total = sum(len(v) for v in self._fails.values())
            return len(self._fails.get(client, ())) >= FAIL_LIMIT_CLIENT or total >= FAIL_LIMIT_GLOBAL

    def login(self, code, client):
        if self.locked(client):
            return None
        role = self.check_passcode(code)
        if role is None:
            with self._lock:
                self._fails.setdefault(client, []).append(self.clock())
            return None
        with self._lock:
            self._fails.pop(client, None)
        return role

    # -- cookies -----------------------------------------------------------------------------------------------
    def _sig(self, msg):
        return hmac.new(self._key, msg.encode(), hashlib.sha256).hexdigest()

    def issue(self, role):
        if role not in ROLES:
            raise ValueError(role)
        msg = "%s.%d" % (role, int(self.clock()) + self.max_age_s)
        return msg + "." + self._sig(msg)

    def role_of(self, cookie_header):
        if not cookie_header:
            return None
        val = None
        for part in cookie_header.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                val = v
        if not val or val.count(".") != 2:
            return None
        role, exp, sig = val.split(".")
        msg = role + "." + exp
        if role not in ROLES or not exp.isdigit() or not hmac.compare_digest(sig, self._sig(msg)):
            return None
        if int(exp) < self.clock():
            return None
        return role

    def set_cookie(self, role, secure):
        return "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Strict%s" % (
            COOKIE, self.issue(role), self.max_age_s, "; Secure" if secure else "")

    @staticmethod
    def clear_cookie(secure):
        return "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict%s" % (COOKIE, "; Secure" if secure else "")


def from_config(cfg):
    """None when the gate is OFF (local Mac unchanged); raises ValueError on weak or equal passcodes when ON."""
    if getattr(cfg, "access_mode", "OFF") != ID:
        return None
    return Access(cfg.access_passcode, cfg.owner_passcode, cfg.session_secret)


# Paths, as the server sees them, and who may use them when the gate is ON.
PUBLIC = {"/login", "/logout", "/favicon.ico", "/diamond.svg"}
OWNER_ONLY_PREFIXES = ("/auth/", "/api/learn/")
PROXY_HEADERS = ("X-Forwarded-For", "X-Real-IP", "Forwarded")


def is_internal(client_ip, headers):
    """A loopback caller that came through no proxy: the MAST worker and the watchdog inside the container.
    Caddy/nginx run in a separate container, so a real visitor never arrives on loopback without proxy headers."""
    return client_ip in ("127.0.0.1", "::1") and not any(headers.get(h) for h in PROXY_HEADERS)


def client_of(client_ip, headers):
    """Client identity for lockout: the right-most X-Forwarded-For entry (the one our proxy appended)."""
    xff = (headers.get("X-Forwarded-For") or "").split(",")
    last = xff[-1].strip() if xff and xff[-1].strip() else ""
    return last or client_ip


LOGIN_PAGE = """<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>QuantTrade Native</title><style>
:root{color-scheme:dark}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0f17;color:#dfe6f3;font:15px system-ui,sans-serif}
form{width:min(340px,calc(100vw - 32px));background:#111827;border:1px solid #1e2a3e;border-radius:10px;padding:24px;box-sizing:border-box}
h1{font-size:17px;margin:0 0 4px}p{color:#8593b0;font-size:12px;margin:0 0 16px}label{display:block;font-size:12px;color:#8593b0;margin-bottom:6px}
input{width:100%%;box-sizing:border-box;padding:10px;border-radius:6px;border:1px solid #2b3a55;background:#0b0f17;color:#fff;font-size:15px}
button{margin-top:14px;width:100%%;padding:10px;border:0;border-radius:6px;background:#00c8bc;color:#04201e;font-weight:700;font-size:15px;cursor:pointer}
.err{color:#f5a524;font-size:12px;margin-top:10px;min-height:1em}small{display:block;margin-top:14px;color:#5d6b86;font-size:11px;line-height:1.4}
</style></head><body><form method=post action=/login autocomplete=off>
<h1>&#9670; QuantTrade Native</h1><p>Private research desk &middot; paper only</p>
<label for=p>Enter passcode</label><input id=p name=passcode type=password required autofocus>
<button type=submit>Open desk</button><div class=err>%s</div>
<small>Paper trading research only. Not investment advice, not a recommendation to buy or sell, and no orders are placed.</small>
</form></body></html>"""
