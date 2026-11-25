import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.server import make_handler  # noqa: E402


class _GonePipe:
    def write(self, _b):
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")


class ClientDisconnectTest(unittest.TestCase):
    """2026-10-21 log: a browser that stopped waiting (e.g. during a restart warm-up) made _json raise BrokenPipeError,
    the generic handler then tried to write a 500 to the same dead socket and logged two tracebacks. A vanished client
    is not a server error: the response is dropped quietly."""

    def _handler(self):
        H = make_handler(rt=None)
        h = H.__new__(H)                      # no socket: exercise the response path only
        h.request_version, h.requestline, h.command, h.path = "HTTP/1.1", "GET /api/report HTTP/1.1", "GET", "/api/report"
        h.client_address = ("127.0.0.1", 1)
        h.wfile = _GonePipe()
        h.close_connection = False
        return h

    def test_json_to_closed_client_does_not_raise(self):
        h = self._handler()
        with self.assertLogs("qtn.server", level="DEBUG") as cm:
            h._json({"ok": True})
        self.assertTrue(h.close_connection)
        self.assertFalse([r for r in cm.records if r.levelname in ("ERROR", "WARNING")])

    def test_connection_reset_is_also_quiet(self):
        h = self._handler()

        class Reset(_GonePipe):
            def write(self, _b):
                raise ConnectionResetError(54, "Connection reset by peer")
        h.wfile = Reset()
        h._json({"ok": True})                 # must not raise


if __name__ == "__main__":
    unittest.main()
