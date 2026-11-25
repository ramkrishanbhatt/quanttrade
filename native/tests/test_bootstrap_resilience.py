"""Warm-up survives socket-level network errors (4 Nov: Errno 49 stopped bootstrap at 400/747 while /health said
'No action needed'), and a stopped warm-up is shown as BOOTSTRAP FAILED rather than WARMING UP."""
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qtn import upstox as U  # noqa: E402
from qtn.app import Runtime  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.timeutil import IST  # noqa: E402
from datetime import date, datetime  # noqa: E402


class TestNetworkErrors(unittest.TestCase):
    def test_socket_oserror_becomes_network_upstox_error(self):
        cl = U.UpstoxClient(Config({"HOME": "/tmp", "QTN_AUTH_MODE": "oauth"}))
        cl.limiter = SimpleNamespace(wait=lambda: None)
        with mock.patch.object(U, "urlopen", side_effect=OSError(49, "Can't assign requested address")):
            with self.assertRaises(U.UpstoxError) as e:
                cl._send(U.Request("https://example.invalid/x"))
        self.assertEqual(e.exception.status, "network")

    def _rt(self):
        rt = Runtime.__new__(Runtime)
        rt.stop = SimpleNamespace(wait=lambda s: False)
        return rt

    def test_fetch_retries_network_then_succeeds(self):
        calls = []

        def f(x):
            calls.append(x)
            if len(calls) < 3:
                raise U.UpstoxError("network", "Errno 49")
            return [x]
        self.assertEqual(self._rt()._fetch(f, "k"), ["k"])
        self.assertEqual(len(calls), 3)

    def test_fetch_gives_up_after_tries_and_never_retries_http_errors(self):
        n = []

        def net():
            n.append(1)
            raise U.UpstoxError("network", "down")
        with self.assertRaises(U.UpstoxError):
            self._rt()._fetch(net)
        self.assertEqual(len(n), 3)
        h = []

        def http():
            h.append(1)
            raise U.UpstoxError(400, "bad")
        with self.assertRaises(U.UpstoxError):
            self._rt()._fetch(http)
        self.assertEqual(len(h), 1)

    def test_fetch_stops_waiting_on_shutdown(self):
        rt = Runtime.__new__(Runtime)
        rt.stop = threading.Event()
        rt.stop.set()
        n = []

        def net():
            n.append(1)
            raise U.UpstoxError("network", "down")
        with self.assertRaises(U.UpstoxError):
            rt._fetch(net)
        self.assertEqual(len(n), 1)


class TestBootstrapFailedState(unittest.TestCase):
    def test_streaming_feed_does_not_hide_failed_bootstrap(self):
        D = date(2026, 11, 4)
        desk = Desk(SimpleNamespace(paper_fallback_qty=100, stale_after_s=90.0), Ledger(":memory:"), [], [], D, "upstox")
        desk.clock = lambda: datetime(2026, 11, 4, 9, 40, tzinfo=IST)
        desk.feed_state = "STREAMING"
        self.assertNotEqual(desk.status()["feed_state"], "BOOTSTRAP FAILED")
        desk.bootstrap_failed = "[Errno 49] Can't assign requested address"
        self.assertEqual(desk.status()["feed_state"], "BOOTSTRAP FAILED")


if __name__ == "__main__":
    unittest.main()
