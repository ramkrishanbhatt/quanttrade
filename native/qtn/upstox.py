"""Upstox OAuth2 + REST client (stdlib). READ-ONLY market data; no order endpoints are implemented.

Verified against Upstox developer docs (2026-10-16):
  authorize : GET  https://api.upstox.com/v2/login/authorization/dialog?response_type=code&client_id&redirect_uri&state
  token     : POST https://api.upstox.com/v2/login/authorization/token (form: code, client_id, client_secret,
              redirect_uri, grant_type=authorization_code). Token expires ~03:30 IST next day.
  intraday  : GET  /v3/historical-candle/intraday/{key}/{unit}/{interval}
  historical: GET  /v3/historical-candle/{key}/{unit}/{interval}/{to_date}/{from_date}
  ltp       : GET  /v2/market-quote/ltp?instrument_key=a,b,...   (v3 page could not be fetched; v2 used)
  holidays  : GET  /v2/market/holidays
  feed auth : GET  /v3/feed/market-data-feed/authorize -> data.authorized_redirect_uri (wss)
Rate limits (standard APIs, per user): 25/s, 250/min, 1000/30min. The limiter stays under these.
"""
from __future__ import annotations

import gzip
import json
import os
import secrets
import ssl
import threading
import time
from collections import deque
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

API = "https://api.upstox.com"


def tls_context():
    """Verified TLS. Honours SSL_CERT_FILE; on macOS system Python falls back to /etc/ssl/cert.pem if present."""
    cafile = os.environ.get("SSL_CERT_FILE")
    if not cafile and os.path.exists("/etc/ssl/cert.pem"):
        ctx = ssl.create_default_context()
        if not ctx.get_ca_certs():
            cafile = "/etc/ssl/cert.pem"
    return ssl.create_default_context(cafile=cafile)


def upstox_reason(body: str) -> str:
    """Upstox's own error code + message, e.g. 'UDAPI100016: Invalid Credentials (field: client_secret)'.
    Only errorCode/message/propertyPath are kept; echoed request values (invalidValue etc.) are dropped so a
    secret or auth code can never end up in a log line or browser page."""
    try:
        d = json.loads(body or "")
    except (ValueError, TypeError):
        return "no Upstox error code in response"
    errs = d.get("errors") if isinstance(d, dict) else None
    out = []
    for e in (errs if isinstance(errs, list) else [])[:3]:
        if not isinstance(e, dict):
            continue
        code = e.get("errorCode") or e.get("error_code") or "?"
        msg = str(e.get("message") or "")[:160]
        field = e.get("propertyPath") or e.get("property_path")
        out.append("%s: %s%s" % (code, msg, (" (field: %s)" % str(field)[:60]) if field else ""))
    return "; ".join(out) or "no Upstox error code in response"


TOKEN_EXCHANGE_HINT = ("Check, in your Upstox app settings, that the API key and secret in .env are that app's, and that "
                       "its Redirect URL is exactly the UPSTOX_REDIRECT_URI in .env. A login code works only once and "
                       "expires quickly, so restart from /auth/login instead of reloading the callback page. If the app "
                       "is still 'under review' on Upstox, it may be refused until Upstox approves it.")


def classify_403(body: str, auth_mode: str) -> str:
    """Turn an Upstox 403 into an accurate operator message (never includes credentials)."""
    b = body or ""
    if "1010" in b and ("cloudflare" in b.lower() or "Access denied" in b):
        return ("blocked by Upstox's Cloudflare edge (Error 1010: client signature rejected). This is NOT a key/token "
                "problem. Check QTN_HTTP_USER_AGENT is set to a normal value and retry; if it persists, the request is "
                "being blocked upstream (network/VPN) - contact Upstox support with the time of the attempt.")
    if "1020" in b or "error code: 10" in b.lower():
        return "blocked by Upstox's Cloudflare edge (%s). Not a key/token problem; retry later or contact Upstox support." % b[:120]
    hint = " (API not covered by the Analytics Token)" if auth_mode == "analytics" else \
        " (app not yet approved/active, or account lacks API access)"
    return "forbidden by Upstox%s: %s" % (hint, b[:200])


class AuthRequired(RuntimeError):
    """No valid access token. UI shows AUTH REQUIRED; nothing is fabricated."""


class UpstoxError(RuntimeError):
    def __init__(self, status, body):
        super().__init__("Upstox HTTP %s: %s" % (status, str(body)[:300]))
        self.status = status
        self.body = body


class RateLimiter:
    def __init__(self, limits=((20, 1.0), (200, 60.0), (900, 1800.0))):
        self.limits = limits
        self.hits = deque()
        self.lock = threading.Lock()
        self.waiting = None          # {"since_epoch", "window_s", "limit", "resume_in_s"} while a caller is held back
        self.total_wait_s = 0.0

    def wait(self):
        t_wait = None
        while True:
            with self.lock:
                now = time.monotonic()
                horizon = max(w for _, w in self.limits)
                while self.hits and now - self.hits[0] > horizon:
                    self.hits.popleft()
                delay, binding = 0.0, None
                for n, window in self.limits:
                    recent = [h for h in self.hits if now - h <= window]
                    if len(recent) >= n:
                        d = window - (now - recent[0]) + 0.01
                        if d > delay:
                            delay, binding = d, (n, window)
                if delay <= 0:
                    self.hits.append(now)
                    if t_wait is not None:
                        self.total_wait_s += now - t_wait
                    self.waiting = None
                    return
                if t_wait is None:
                    t_wait = now
                self.waiting = {"since_epoch": round(time.time() - (now - t_wait), 1), "limit": binding[0],
                                "window_s": binding[1], "resume_in_s": round(delay, 1)}
            time.sleep(min(delay, 5.0))

    def status(self):
        """Local REST budget (self-imposed, below Upstox's published limits). Read-only snapshot for /health."""
        with self.lock:
            now = time.monotonic()
            used = {"%d/%ds" % (n, w): sum(1 for h in self.hits if now - h <= w) for n, w in self.limits}
            w = dict(self.waiting) if self.waiting else None
        return {"state": "WAITING FOR REST BUDGET" if w else "OK", "used": used, "waiting": w,
                "total_wait_s": round(self.total_wait_s, 1),
                "note": "self-imposed limiter; a wait here is throttling, not an error or a hang"}


class TokenStore:
    """Access token on local disk, outside the repo, mode 0600. Never printed."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def save(self, payload: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        data = {"access_token": payload.get("access_token"), "user_id": payload.get("user_id"),
                "issued_at_epoch": int(time.time()), "expires_hint": "03:30 IST next day (Upstox policy)"}
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)

    def load(self):
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        if not data.get("access_token"):
            return None
        if self.is_probably_expired(data.get("issued_at_epoch", 0)):
            return None
        return data

    @staticmethod
    def is_probably_expired(issued_epoch: int, now_epoch: float = None) -> bool:
        """Upstox tokens expire at 03:30 IST following issue. Compute that cutoff from the issue time."""
        from datetime import datetime, timedelta
        from .timeutil import IST
        issued = datetime.fromtimestamp(issued_epoch, IST)
        cutoff = issued.replace(hour=3, minute=30, second=0, microsecond=0)
        if issued >= cutoff:
            cutoff += timedelta(days=1)
        now = datetime.fromtimestamp(now_epoch if now_epoch is not None else time.time(), IST)
        return now >= cutoff

    def clear(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class UpstoxClient:
    def __init__(self, cfg, limiter: RateLimiter = None):
        self.cfg = cfg
        self.tokens = TokenStore(cfg.token_file)
        self.limiter = limiter or RateLimiter()
        self._state = None
        self.ctx = tls_context()

    # ---- OAuth ----
    def authorize_url(self) -> str:
        if not self.cfg.api_key:
            raise AuthRequired("UPSTOX_API_KEY missing in .env")
        self._state = secrets.token_urlsafe(16)
        q = urlencode({"response_type": "code", "client_id": self.cfg.api_key,
                       "redirect_uri": self.cfg.redirect_uri, "state": self._state})
        return API + "/v2/login/authorization/dialog?" + q

    def exchange_code(self, code: str, state: str = None) -> dict:
        if self._state is not None and state != self._state:
            raise AuthRequired("OAuth state mismatch; restart login")
        body = urlencode({"code": code, "client_id": self.cfg.api_key, "client_secret": self.cfg.api_secret,
                          "redirect_uri": self.cfg.redirect_uri, "grant_type": "authorization_code"}).encode()
        req = Request(API + "/v2/login/authorization/token", data=body, method="POST",
                      headers=self.base_headers({"Content-Type": "application/x-www-form-urlencoded"}))
        payload = self._send(req, token_exchange=True)
        if not payload.get("access_token"):
            raise AuthRequired("token exchange returned no access_token")
        self.tokens.save(payload)
        self._state = None
        return {"user_id": payload.get("user_id"), "saved_to": str(self.tokens.path)}

    def analytics_token(self):
        tok = (self.cfg.analytics_token or "").strip()
        if not tok and self.cfg.analytics_token_file.exists():
            tok = self.cfg.analytics_token_file.read_text().strip()
        return tok or None

    def analytics_expiry(self):
        """Expiry from the token's own JWT `exp` claim (decoded locally, signature not needed, value never logged),
        else generation date + 365 days if UPSTOX_ANALYTICS_TOKEN_GENERATED is set, else None (unknown)."""
        import base64
        from datetime import date, datetime, timedelta, timezone
        tok = self.analytics_token()
        if not tok:
            return None
        parts = tok.split(".")
        if len(parts) == 3:
            try:
                pad = parts[1] + "=" * (-len(parts[1]) % 4)
                exp = json.loads(base64.urlsafe_b64decode(pad)).get("exp")
                if exp:
                    return datetime.fromtimestamp(int(exp), timezone.utc)
            except (ValueError, json.JSONDecodeError):
                pass
        if self.cfg.analytics_generated:
            try:
                d = date.fromisoformat(self.cfg.analytics_generated)
                return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(days=365)
            except ValueError:
                return None
        return None

    def access_token(self) -> str:
        if self.cfg.auth_mode == "analytics":
            tok = self.analytics_token()
            if not tok:
                raise AuthRequired("QTN_AUTH_MODE=analytics but no Analytics Token configured (see OPERATOR_CHECKLIST.md)")
            if getattr(self, "_analytics_rejected", False):
                raise AuthRequired("Analytics Token was rejected by Upstox (expired/revoked); generate a new one")
            return tok
        if self.cfg.auth_mode != "oauth":
            raise AuthRequired("QTN_AUTH_MODE must be 'analytics' or 'oauth', got %r" % self.cfg.auth_mode)
        data = self.tokens.load()
        if not data:
            raise AuthRequired("no valid Upstox access token (login at /auth/login)")
        return data["access_token"]

    def auth_status(self) -> dict:
        if self.cfg.auth_mode == "analytics":
            exp = self.analytics_expiry()
            return {"mode": "analytics", "authenticated": bool(self.analytics_token()) and not getattr(self, "_analytics_rejected", False),
                    "token_type": "Upstox Analytics Token (read-only, GET market data)", "expires_utc": exp.isoformat() if exp else "UNKNOWN",
                    "daily_login_required": False}
        data = self.tokens.load()
        return {"mode": "oauth", "authenticated": bool(data), "user_id": (data or {}).get("user_id"),
                "app_credentials": self.cfg.has_app_credentials, "daily_login_required": True}

    # ---- transport ----
    def base_headers(self, extra: dict = None) -> dict:
        """Every Upstox request identifies the client explicitly. Without this, urllib sends
        'Python-urllib/3.x', which Upstox's Cloudflare edge rejects with Error 1010 (browser signature banned)."""
        h = {"User-Agent": self.cfg.http_user_agent, "Accept": "application/json"}
        h.update(extra or {})
        return h

    def _send(self, req: Request, timeout: float = 20.0, token_exchange: bool = False):
        self.limiter.wait()
        try:
            with urlopen(req, timeout=timeout, context=self.ctx) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode())
        except HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if token_exchange and e.code in (400, 401, 403):
                # No bearer token is involved here: this is Upstox refusing the login itself. Keep any saved token.
                if e.code == 403 and "1010" in body:
                    raise UpstoxError(403, classify_403(body, self.cfg.auth_mode))
                raise AuthRequired("Upstox refused the login code exchange (HTTP %s): %s. %s"
                                   % (e.code, upstox_reason(body), TOKEN_EXCHANGE_HINT))
            if e.code == 401:
                if self.cfg.auth_mode == "analytics":
                    self._analytics_rejected = True   # never delete the user's analytics token; just stop using it
                    raise AuthRequired("Upstox rejected the Analytics Token (401): %s" % upstox_reason(body))
                self.tokens.clear()
                raise AuthRequired("Upstox returned 401 for the saved token (%s); log in again at /auth/login"
                                   % upstox_reason(body))
            if e.code == 403:
                raise UpstoxError(403, classify_403(body, self.cfg.auth_mode))
            raise UpstoxError(e.code, body)
        except URLError as e:
            raise UpstoxError("network", str(e.reason))
        except OSError as e:
            # socket-level failures mid-response (timeout, reset, Errno 49 after a network change) are network errors too
            raise UpstoxError("network", "%s: %s" % (type(e).__name__, e))

    def get(self, path: str, params: dict = None):
        url = API + path + (("?" + urlencode(params, safe="|,")) if params else "")
        req = Request(url, headers=self.base_headers({"Authorization": "Bearer " + self.access_token()}))
        return self._send(req)

    # ---- market data ----
    def intraday_candles(self, key: str, unit="minutes", interval=1):
        p = "/v3/historical-candle/intraday/%s/%s/%s" % (quote(key, safe=""), unit, interval)
        return self.get(p).get("data", {}).get("candles", [])

    def historical_candles(self, key: str, unit: str, interval: int, to_date: str, from_date: str = None):
        p = "/v3/historical-candle/%s/%s/%s/%s" % (quote(key, safe=""), unit, interval, to_date)
        if from_date:
            p += "/" + from_date
        return self.get(p).get("data", {}).get("candles", [])

    def ltp(self, keys):
        out = {}
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            data = self.get("/v2/market-quote/ltp", {"instrument_key": ",".join(chunk)}).get("data", {})
            for _sym, row in data.items():
                k = row.get("instrument_token") or _sym
                out[k] = row
        return out

    def holidays(self):
        return self.get("/v2/market/holidays").get("data", [])

    def feed_authorized_url(self) -> str:
        data = self.get("/v3/feed/market-data-feed/authorize").get("data", {})
        url = data.get("authorized_redirect_uri") or data.get("authorizedRedirectUri")
        if not url:
            raise UpstoxError("feed", "authorize returned no redirect uri")
        return url

    # ---- reference data (public) ----
    def download_instruments(self, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = Request(self.cfg.instruments_url, headers={"User-Agent": self.cfg.http_user_agent})
        with urlopen(req, timeout=60, context=self.ctx) as resp:
            raw = resp.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        rows = json.loads(raw.decode())
        if not isinstance(rows, list) or not rows or "instrument_key" not in rows[0]:
            raise UpstoxError("instruments", "unexpected instrument file format from %s" % self.cfg.instruments_url)
        dest.write_text(json.dumps(rows))
        return dest
