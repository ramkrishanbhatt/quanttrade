"""HOSTED-NATIVE-V1 / PASSCODE_V1: shared viewer passcode + owner passcode in front of every page and API.

OFF by default (local Mac unchanged). When ON:
  - no page or API (except /login and a reduced liveness /api/health) without a valid signed cookie;
  - Upstox OAuth (/auth/*) and the learn export are owner-only;
  - loopback calls with no proxy headers (MAST worker, watchdog inside the container) are never blocked;
  - repeated wrong passcodes lock the client out; passcodes never appear in any response.
"""
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import fixture  # noqa: E402
from qtn.app import Runtime  # noqa: E402
from qtn.config import Config, ConfigError  # noqa: E402
from qtn.hosted_access import Access  # noqa: E402
from qtn.server import make_handler  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

VIEW, OWNER = "viewer-pass-123", "owner-pass-4567"
PROXY = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"}   # what Caddy adds for a real visitor


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = build_opener(NoRedirect)


def env(tmp, **extra):
    e = {"HOME": tmp, "QTN_DATA_DIR": tmp + "/data", "QTN_PROVIDER": "fixture", "UPSTOX_API_KEY": "",
         "UPSTOX_API_SECRET": "", "QTN_RULES_CHALLENGERS": ""}
    e.update(extra)
    return e


class TestAccessUnit(unittest.TestCase):
    def mk(self, now=[1_000_000.0]):
        return Access(VIEW, OWNER, "secret", clock=lambda: now[0])

    def test_rejects_weak_or_equal_passcodes(self):
        for v, o in (("short", OWNER), (VIEW, "short"), (VIEW, VIEW), ("", OWNER)):
            with self.assertRaises(ValueError):
                Access(v, o, "s")

    def test_roles_and_tamper(self):
        a = self.mk()
        self.assertEqual(a.check_passcode(VIEW), "viewer")
        self.assertEqual(a.check_passcode(OWNER), "owner")
        self.assertIsNone(a.check_passcode("nope-nope-nope"))
        c = a.issue("viewer")
        self.assertEqual(a.role_of("qtn_s=" + c), "viewer")
        self.assertIsNone(a.role_of("qtn_s=" + c.replace("viewer", "owner")))   # role is signed
        self.assertIsNone(a.role_of("qtn_s=garbage"))
        self.assertIsNone(a.role_of(None))

    def test_cookie_expires_and_passcode_rotation_invalidates(self):
        now = [1_000_000.0]
        a = Access(VIEW, OWNER, "secret", clock=lambda: now[0], max_age_s=60)
        c = a.issue("owner")
        now[0] += 61
        self.assertIsNone(a.role_of("qtn_s=" + c))
        b = Access(VIEW + "x", OWNER, "secret", clock=lambda: now[0])
        self.assertIsNone(b.role_of("qtn_s=" + Access(VIEW, OWNER, "secret", clock=lambda: now[0]).issue("viewer")))

    def test_lockout_after_repeated_failures(self):
        now = [1_000_000.0]
        a = Access(VIEW, OWNER, "s", clock=lambda: now[0])
        for _ in range(5):
            self.assertIsNone(a.login("wrong-wrong", "1.2.3.4"))
        self.assertTrue(a.locked("1.2.3.4"))
        self.assertIsNone(a.login(VIEW, "1.2.3.4"))          # even the right passcode, while locked
        self.assertEqual(a.login(VIEW, "5.6.7.8"), "viewer")  # other clients unaffected
        now[0] += 16 * 60
        self.assertEqual(a.login(VIEW, "1.2.3.4"), "viewer")

    def test_config_flag_off_by_default_and_validated(self):
        tmp = tempfile.mkdtemp()
        self.assertEqual(Config(env(tmp)).access_mode, "OFF")
        with self.assertRaises(ConfigError):
            Config(env(tmp, QTN_ACCESS="ON"))


class TestServerGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.mkdtemp()
        cfg = Config(env(tmp, QTN_ACCESS="PASSCODE_V1", QTN_ACCESS_PASSCODE=VIEW, QTN_OWNER_PASSCODE=OWNER,
                         QTN_SESSION_SECRET="test-secret", QTN_UI_FOCUS="CORE_FOCUS_V1"))
        cls.rt = Runtime(cfg)
        cls.rt.build_desk(fixture.fixture_members(), "fixture")
        d = cls.rt.session
        fixture.run_fixture_day(cls.rt.desk, d, until=datetime(d.year, d.month, d.day, 9, 40, tzinfo=IST), tick_s=30)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.rt))
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def req(self, path, headers=None, data=None, method=None):
        h = dict(PROXY)
        h.update(headers or {})
        r = Request(self.base + path, headers=h, data=data, method=method)
        try:
            with OPENER.open(r, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def login(self, code):
        st, hd, body = self.req("/login", {"Content-Type": "application/x-www-form-urlencoded"},
                                urlencode({"passcode": code}).encode(), "POST")
        ck = hd.get("Set-Cookie", "")
        return st, ck.split(";")[0] if ck else "", body

    def test_unauthenticated_pages_redirect_and_apis_401(self):
        st, hd, _ = self.req("/")
        self.assertEqual(st, 302)
        self.assertEqual(hd["Location"], "/login")
        for p in ("/api/report", "/api/gems", "/api/status", "/api/candles?symbol=X", "/dashboard_v4.js", "/reports/x"):
            self.assertEqual(self.req(p)[0], 401 if p.startswith("/api/") else 302, p)
        self.assertEqual(self.req("/api/positions", {"Content-Type": "application/json"}, b"{}", "POST")[0], 401)

    def test_login_page_and_reduced_health_are_public(self):
        st, _, body = self.req("/login")
        self.assertEqual(st, 200)
        self.assertIn(b"passcode", body)
        st, _, body = self.req("/api/health")
        h = json.loads(body)
        self.assertEqual(set(h), {"ok", "engine", "feed_state"})        # no user id, auth or internals

    def test_viewer_sees_desk_but_not_owner_routes(self):
        st, ck, body = self.login(VIEW)
        self.assertEqual(st, 302)
        self.assertNotIn(VIEW.encode(), body)
        self.assertIn("qtn_s=", ck)
        self.assertEqual(self.req("/", {"Cookie": ck})[0], 200)
        self.assertEqual(self.req("/api/gems", {"Cookie": ck})[0], 200)
        cfg = json.loads(self.req("/api/ui-config", {"Cookie": ck})[2])
        self.assertEqual(cfg["role"], "viewer")
        self.assertTrue(cfg["core_focus"])
        self.assertEqual(self.req("/auth/login", {"Cookie": ck})[0], 403)
        self.assertEqual(self.req("/api/learn/export.zip", {"Cookie": ck})[0], 403)

    def test_owner_reaches_owner_routes(self):
        st, ck, _ = self.login(OWNER)
        self.assertEqual(json.loads(self.req("/api/ui-config", {"Cookie": ck})[2])["role"], "owner")
        st, hd, body = self.req("/api/learn/export.zip", {"Cookie": ck})
        self.assertEqual(st, 200)
        self.assertEqual(hd["Content-Type"], "application/zip")

    def test_cookie_flags(self):
        _, ck, _ = self.login(VIEW)
        st, hd, _ = self.req("/login", {"Content-Type": "application/x-www-form-urlencoded"},
                             urlencode({"passcode": VIEW}).encode(), "POST")
        flags = hd["Set-Cookie"]
        for f in ("HttpOnly", "SameSite=Strict", "Secure", "Path=/"):
            self.assertIn(f, flags)

    def test_wrong_passcode_is_401_and_never_echoed(self):
        st, ck, body = self.login("not-the-code")
        self.assertEqual(st, 401)
        self.assertEqual(ck, "")
        self.assertNotIn(b"not-the-code", body)

    def test_cross_origin_post_refused_even_with_cookie(self):
        _, ck, _ = self.login(VIEW)
        st = self.req("/api/positions", {"Cookie": ck, "Origin": "https://evil.example", "Host": "q.example",
                                         "Content-Type": "application/json"}, b"{}", "POST")[0]
        self.assertEqual(st, 403)

    def test_loopback_without_proxy_headers_is_internal(self):
        # the MAST worker and the watchdog call 127.0.0.1:8788 inside the container, with no proxy headers
        r = Request(self.base + "/api/quotes?symbols=X")
        with OPENER.open(r, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
        with OPENER.open(Request(self.base + "/api/health"), timeout=10) as resp:
            self.assertIn("bootstrap", json.loads(resp.read()))

    def test_logout_clears_cookie(self):
        _, ck, _ = self.login(VIEW)
        st, hd, _ = self.req("/logout", {"Cookie": ck})
        self.assertEqual(st, 302)
        self.assertIn("Max-Age=0", hd["Set-Cookie"])


class TestGateOff(unittest.TestCase):
    def test_off_leaves_local_app_open(self):
        tmp = tempfile.mkdtemp()
        rt = Runtime(Config(env(tmp)))
        rt.build_desk(fixture.fixture_members(), "fixture")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(rt))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % httpd.server_address[1]
            r = Request(base + "/api/ui-config", headers=PROXY)
            with OPENER.open(r, timeout=10) as resp:
                c = json.loads(resp.read())
            self.assertEqual(c["access"], "OFF")
            self.assertFalse(c["core_focus"])
            with OPENER.open(Request(base + "/", headers=PROXY), timeout=10) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
