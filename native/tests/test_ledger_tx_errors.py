"""Ledger.tx must surface the original write error (2026-10-27 17:20 IST: 'database or disk is full' on COMMIT was
masked by 'cannot rollback - no transaction is active')."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.ledger import Ledger  # noqa: E402


class _Conn:
    """Wraps a real connection; COMMIT fails like SQLITE_FULL and SQLite has already ended the transaction."""

    def __init__(self, real):
        self.real = real

    def execute(self, sql, *a):
        if sql == "COMMIT":
            self.real.execute("ROLLBACK")
            raise sqlite3.OperationalError("database or disk is full")
        return self.real.execute(sql, *a)

    @property
    def in_transaction(self):
        return self.real.in_transaction

    def __getattr__(self, k):
        return getattr(self.real, k)


class TxErrors(unittest.TestCase):
    def test_commit_failure_reports_original_error(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(Path(d) / "t.sqlite3")
            led.db = _Conn(led.db)
            with self.assertRaises(sqlite3.OperationalError) as cm:
                led.tx(lambda db: db.execute("INSERT INTO meta VALUES('x','y')"))
            self.assertIn("disk is full", str(cm.exception))

    def test_body_failure_still_rolls_back(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(Path(d) / "t.sqlite3")

            def body(db):
                db.execute("INSERT INTO meta VALUES('x','y')")
                raise RuntimeError("boom")
            with self.assertRaises(RuntimeError):
                led.tx(body)
            self.assertEqual(led.q("SELECT * FROM meta WHERE k='x'"), [])


if __name__ == "__main__":
    unittest.main()
