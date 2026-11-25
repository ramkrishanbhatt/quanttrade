"""Regressions for the 2026-10-16 22:20 Mac finding (inline .env comments) and an end-to-end OAuth check
against a local fake Upstox server (no real credentials or network)."""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import config as C  # noqa: E402
from qtn import upstox as U  # noqa: E402


class TestDotenv(unittest.TestCase):
    def test_inline_comments_are_not_part_of_values(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("QTN_UNIVERSE=NIFTY500        # NIFTY500 | NIFTY_TOTAL_MARKET (later expansion)\n"
                         "QTN_PROVIDER=upstox          # upstox | fixture\n"
                         "QTN_FEED_MODE=full\t# needed for atp\n"
                         "UPSTOX_API_SECRET=\"ab#cd\"   # quoted values keep '#'\n"
                         "UPSTOX_API_KEY=k1#k2\n"            # '#' without preceding space stays (keys can contain it)
                         "# full-line comment\n"
                         "EMPTY=\n")
            v = C._load_dotenv(p)
            self.assertEqual(v["QTN_UNIVERSE"], "NIFTY500")
            self.assertEqual(v["QTN_PROVIDER"], "upstox")
            self.assertEqual(v["QTN_FEED_MODE"], "full")
            self.assertEqual(v["UPSTOX_API_SECRET"], "ab#cd")
            self.assertEqual(v["UPSTOX_API_KEY"], "k1#k2")
            self.assertEqual(v["EMPTY"], "")

    def test_shipped_env_example_parses_clean(self):
        v = C._load_dotenv(ROOT / ".env.example")
        for k in ("QTN_UNIVERSE", "QTN_PROVIDER", "QTN_FEED_MODE", "QTN_AUTH_MODE", "QTN_PORT"):
            if k in v:
                self.assertNotIn("#", v[k], k)
                self.assertEqual(v[k], v[k].strip(), k)

    def test_invalid_enumerated_settings_fail_loudly(self):
        for k, bad in (("QTN_UNIVERSE", "NIFTY750"), ("QTN_PROVIDER", "live"), ("QTN_FEED_MODE", "fast"),
                       ("QTN_AUTH_MODE", "auto")):
            with self.assertRaises(C.ConfigError, msg=k):
                C.Config({"HOME": "/tmp", k: bad})

    def test_universe_cache_must_match_index(self):
        from qtn.app import Runtime
        with tempfile.TemporaryDirectory() as d:
            cfg = C.Config({"HOME": d, "QTN_DATA_DIR": d})
            rt = Runtime(cfg)
            (Path(d) / "universe_current.json").write_text(json.dumps({"version": {
                "index": "NIFTY500        # NIFTY500 | NIFTY_TOTAL_MARKET", "built_at_ist": str(rt.session) + "T09:00:00+05:30"},
                "members": [], "exceptions": []}))
            self.assertFalse(rt.universe_cache_valid(json.loads((Path(d) / "universe_current.json").read_text())))


class FakeUpstox(BaseHTTPRequestHandler):
    seen = {}

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(n).decode())
        FakeUpstox.seen["token_form"] = {k: v[0] for k, v in form.items()}
        FakeUpstox.seen["content_type"] = self.headers.get("Content-Type")
        FakeUpstox.seen["post_ua"] = self.headers.get("User-Agent")
        if form.get("code", [""])[0] == "code-401":         # how Upstox refuses a login (shape from the official SDK tests)
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "error", "errors": [{
                "errorCode": "UDAPI100016", "message": "Invalid Credentials", "propertyPath": "client_secret",
                "invalidValue": form.get("client_secret", [""])[0]}]}).encode())
            return
        if self.path != "/v2/login/authorization/token" or form.get("code", [""])[0] != "good-code":
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"status":"error"}')
            return
        body = json.dumps({"access_token": "TOKEN-XYZ", "user_id": "AB1234", "email": "x"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        FakeUpstox.seen["auth_header"] = self.headers.get("Authorization")
        FakeUpstox.seen["get_ua"] = self.headers.get("User-Agent")
        if self.headers.get("User-Agent", "").startswith("Python-urllib") or self.path.startswith("/cf1010"):
            # what Upstox's Cloudflare edge does to the default urllib signature
            self.send_response(403)
            self.send_header("Content-Type", "application/problem+json")
            self.end_headers()
            self.wfile.write(b'{"type":"https://developers.cloudflare.com/support/troubleshooting/cloudflare-errors/'
                             b'troubleshooting-cloudflare-1xxx-errors/#error-1010","title":"Error 1010: Access denied",'
                             b'"status":403,"detail":"The site owner has blocked access based on your browser\'s signature."}')
            return
        if self.headers.get("Authorization") != "Bearer TOKEN-XYZ":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"status":"error"}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status":"success","data":[]}')


class TestOAuthEndToEnd(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstox)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.old = U.API
        U.API = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        U.API = self.old
        self.srv.shutdown()

    def test_login_callback_token_and_use(self):
        cfg = C.Config({"HOME": self.tmp, "UPSTOX_API_KEY": "my-key", "UPSTOX_API_SECRET": "my-secret",
                        "UPSTOX_REDIRECT_URI": "http://127.0.0.1:8788/auth/callback", "QTN_AUTH_MODE": "oauth"})
        cl = U.UpstoxClient(cfg)
        with self.assertRaises(U.AuthRequired):
            cl.access_token()
        url = urlsplit(cl.authorize_url())
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.assertEqual(url.path, "/v2/login/authorization/dialog")
        self.assertEqual((q["response_type"], q["client_id"], q["redirect_uri"]),
                         ("code", "my-key", "http://127.0.0.1:8788/auth/callback"))
        with self.assertRaises(U.AuthRequired):          # wrong state (CSRF) is refused
            cl.exchange_code("good-code", "forged")
        cl.authorize_url()
        res = cl.exchange_code("good-code", cl._state)
        f = FakeUpstox.seen["token_form"]
        self.assertEqual((f["code"], f["client_id"], f["client_secret"], f["grant_type"], f["redirect_uri"]),
                         ("good-code", "my-key", "my-secret", "authorization_code", "http://127.0.0.1:8788/auth/callback"))
        self.assertEqual(FakeUpstox.seen["content_type"], "application/x-www-form-urlencoded")
        p = Path(res["saved_to"])
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertNotIn("TOKEN-XYZ", json.dumps(res))     # token never returned to the browser
        self.assertEqual(cl.access_token(), "TOKEN-XYZ")
        self.assertEqual(cl.holidays(), [])
        self.assertEqual(FakeUpstox.seen["auth_header"], "Bearer TOKEN-XYZ")
        self.assertTrue(cl.auth_status()["authenticated"])
        for k in ("post_ua", "get_ua"):                    # never the default 'Python-urllib/x' (Cloudflare 1010)
            self.assertTrue(FakeUpstox.seen[k] and not FakeUpstox.seen[k].startswith("Python-urllib"), k)

    def test_cloudflare_1010_is_reported_clearly_and_token_kept(self):
        cfg = C.Config({"HOME": self.tmp, "UPSTOX_API_KEY": "k", "UPSTOX_API_SECRET": "s", "QTN_AUTH_MODE": "oauth"})
        cl = U.UpstoxClient(cfg)
        cl.tokens.save({"access_token": "TOKEN-XYZ", "user_id": "u"})
        with self.assertRaises(U.UpstoxError) as ctx:
            cl.get("/cf1010/probe")
        msg = str(ctx.exception)
        self.assertIn("Cloudflare", msg)
        self.assertIn("NOT a key/token problem", msg)
        self.assertNotIn("Analytics Token", msg)
        self.assertNotIn("TOKEN-XYZ", msg)
        self.assertEqual(cl.access_token(), "TOKEN-XYZ")    # a 403 never deletes the saved token

    def test_login_refusal_shows_upstox_reason_not_expired_token(self):
        cfg = C.Config({"HOME": self.tmp, "UPSTOX_API_KEY": "k", "UPSTOX_API_SECRET": "my-secret", "QTN_AUTH_MODE": "oauth"})
        cl = U.UpstoxClient(cfg)
        cl.tokens.save({"access_token": "OLD-TOKEN", "user_id": "u"})
        cl.authorize_url()
        with self.assertRaises(U.AuthRequired) as ctx:
            cl.exchange_code("code-401", cl._state)
        msg = str(ctx.exception)
        self.assertIn("refused the login code exchange (HTTP 401)", msg)
        self.assertIn("UDAPI100016: Invalid Credentials (field: client_secret)", msg)
        self.assertIn("Redirect URL", msg)
        self.assertNotIn("expired/revoked", msg)
        self.assertNotIn("my-secret", msg)                 # echoed invalidValue is never shown
        self.assertNotIn("code-401", msg)
        self.assertEqual(cl.tokens.load()["access_token"], "OLD-TOKEN")   # a refused login deletes nothing

    def test_reason_parser_is_defensive(self):
        self.assertEqual(U.upstox_reason("<html>oops</html>"), "no Upstox error code in response")
        self.assertEqual(U.upstox_reason('{"errors":"x"}'), "no Upstox error code in response")

    def test_user_agent_override(self):
        cfg = C.Config({"HOME": self.tmp, "QTN_HTTP_USER_AGENT": "MyAgent/1"})
        self.assertEqual(U.UpstoxClient(cfg).base_headers()["User-Agent"], "MyAgent/1")
        self.assertFalse(C.Config({"HOME": self.tmp}).http_user_agent.startswith("Python-urllib"))

    def test_revoked_token_returns_to_auth_required(self):
        cfg = C.Config({"HOME": self.tmp, "UPSTOX_API_KEY": "k", "UPSTOX_API_SECRET": "s", "QTN_AUTH_MODE": "oauth"})
        cl = U.UpstoxClient(cfg)
        cl.tokens.save({"access_token": "REVOKED", "user_id": "u"})
        with self.assertRaises(U.AuthRequired):
            cl.holidays()
        self.assertIsNone(cl.tokens.load())

    def test_server_callback_route(self):
        """The real /auth/login + /auth/callback routes of the app, wired to the fake Upstox."""
        from qtn import fixture
        from qtn.app import Runtime
        from qtn.server import make_handler
        cfg = C.Config({"HOME": self.tmp, "QTN_DATA_DIR": self.tmp + "/data", "UPSTOX_API_KEY": "my-key",
                        "UPSTOX_API_SECRET": "my-secret", "QTN_AUTH_MODE": "oauth"})
        rt = Runtime(cfg)
        rt.build_desk(fixture.fixture_members(), "upstox")
        app = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(rt))
        threading.Thread(target=app.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % app.server_address[1]
        try:
            import urllib.request

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            op = urllib.request.build_opener(NoRedirect)
            try:
                op.open(base + "/auth/login")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 302)
                loc = e.headers["Location"]
            state = parse_qs(urlsplit(loc).query)["state"][0]
            with urlopen(base + "/auth/callback?code=good-code&state=" + state, timeout=5) as r:
                page = r.read().decode()
            self.assertIn("token saved locally", page)
            self.assertNotIn("TOKEN-XYZ", page)
            self.assertTrue(rt.client.auth_status()["authenticated"])
        finally:
            app.shutdown()


if __name__ == "__main__":
    unittest.main()
