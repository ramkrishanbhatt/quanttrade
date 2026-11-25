import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.config import Config  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.report import build_report  # noqa: E402
from tests.test_engine import MAIN  # noqa: E402
from tests.test_review_p1 import D  # noqa: E402


class ReportLockTest(unittest.TestCase):
    """GET /api/report runs on a server thread while the evaluator adds calls under desk.lock
    (2026-10-21 log: 'RuntimeError: dictionary changed size during iteration'). The report must read under the lock."""

    def test_build_report_waits_for_desk_lock(self):
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        desk = Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), members, [MAIN], D, "fixture", known_fields())
        done = threading.Event()
        with desk.lock:                                   # evaluator thread mid-update
            t = threading.Thread(target=lambda: (build_report(desk), done.set()), daemon=True)
            t.start()
            self.assertFalse(done.wait(0.3), "report read the desk without taking desk.lock")
        self.assertTrue(done.wait(5))


if __name__ == "__main__":
    unittest.main()
