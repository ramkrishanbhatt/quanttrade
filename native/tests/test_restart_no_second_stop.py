"""Release v2026.11.1 reconcile check: after a restart (Mac restart, or the server container recreated / moved between
machines with a copied ledger) a position that its stop already closed never gets a second stop or a second booking.

Covered on each paper book that both run profiles use:
  * main runner (qtn/engine.py) on a file ledger, including the Desk warm-up protection path
    (QTN_PROTECT_DURING_WARMUP=1 on BOTH the Mac and the server) with a stop-breaching bar and quote after restart;
  * Core paper (qtn/core_paper.py CoreBook) stop exit then reopen;
  * MAST weekly (qtn/mast_core.py) exit then reopen and re-ingest of the same completed weeks.
Synthetic fixtures only; no live data folder is read.
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import fixture  # noqa: E402
from qtn import mast_core as mc  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.core_paper import CoreBook  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests import test_core_paper as CP  # noqa: E402
from tests import test_mast_weekly as MW  # noqa: E402
from tests.test_engine import MAIN  # noqa: E402
from tests.test_tr60 import bk, runner  # noqa: E402
from tests.test_review_p1 import at, open_long  # noqa: E402
from tests.test_warmup_protection import SHADOW, Clock, D, bar, desk_with_position  # noqa: E402

BOOKED = ("paper_state", "exit_price", "exit_time", "exit_reason", "booked_pnl", "booked_pct", "return_frozen",
          "quantity", "entry_price")


def counts(path, tables):
    con = sqlite3.connect(path)
    try:
        return {t: con.execute("SELECT count(*) FROM %s" % t).fetchone()[0] for t in tables}
    finally:
        con.close()


class MainRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "ledger.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_stopped_position_gets_no_second_stop_after_restart(self):
        r = runner(MAIN, Ledger(self.path))
        _, (p,) = open_long(r)
        r.on_quote("AAA", bk(p["initial_stop"] - 0.5, at(10, 3), 500, 500), [], "x", 90)
        self.assertEqual((p["paper_state"], p["exit_reason"]), ("EXITED", "STOP"))
        booked = {k: p[k] for k in BOOKED}
        rows = counts(self.path, ("positions", "exit_events", "trail_history"))
        r2 = runner(MAIN, Ledger(self.path))                       # restart: fresh process, same ledger file
        self.assertEqual(list(r2.positions), [p["id"]])
        p2 = r2.positions[p["id"]]
        self.assertEqual({k: p2[k] for k in BOOKED}, booked)
        self.assertEqual(r2.open_positions(), [])
        for i, px in enumerate((p["initial_stop"] - 2, p["initial_stop"] - 3)):   # deeper breaches after restart
            r2.on_quote("AAA", bk(px, at(10, 5 + i), 500, 500), [], "x", 90)
        self.assertEqual({k: p2[k] for k in BOOKED}, booked)
        self.assertEqual(counts(self.path, ("positions", "exit_events", "trail_history")), rows)

    def test_warmup_protection_after_restart_ignores_a_closed_position(self):
        with mock.patch("qtn.paper_quantity.load_policy", return_value=None):
            L = Ledger(self.path)
            d, r, m, clock = desk_with_position(started=at(10, 30), L=L)
            (p,) = r.positions.values()
            k = m["instrument_key"]
            d.on_quote({"key": k, "ltp": p["trailing_stop"] - 0.5, "recv": at(10, 31), "ltt": at(10, 31), "vtt": 1200})
            if not p["return_frozen"]:                              # stop requested; next fresh trade books it
                d.on_quote({"key": k, "ltp": p["trailing_stop"] - 0.6, "recv": at(10, 31, 30), "ltt": at(10, 31, 30),
                            "vtt": 1300})
            self.assertTrue(p["return_frozen"])
            booked = {kk: p[kk] for kk in BOOKED}
            rows = counts(self.path, ("positions", "exit_events", "trail_history"))
            # restart at 11:00 with warm-up protection ON (both profiles set QTN_PROTECT_DURING_WARMUP=1)
            clock2 = Clock(at(11, 0))
            cfg = Config({"HOME": "/tmp", "QTN_PROTECT_DURING_WARMUP": "1"})
            d2 = Desk(cfg, Ledger(self.path), fixture.fixture_members(), [MAIN, SHADOW], D, "fixture", known_fields(),
                      clock=clock2)
            r2 = d2.runners[0]
            p2 = r2.positions[p["id"]]
            self.assertEqual({kk: p2[kk] for kk in BOOKED}, booked)
            d2.bars[k].m1[at(10, 45)] = bar(10, 45, 104.0, 104.1, p["trailing_stop"] - 2, 103.0)   # breach in the gap
            d2.mark_protected_ready(k)
            for mnt in (1, 2, 3):
                clock2.t = at(11, mnt)
                d2.protective_step(clock2.t)
                d2.on_quote({"key": k, "ltp": p["trailing_stop"] - 3, "recv": at(11, mnt, 10), "ltt": at(11, mnt, 10),
                             "vtt": 2000 + mnt})
            self.assertEqual({kk: p2[kk] for kk in BOOKED}, booked)
            self.assertEqual(counts(self.path, ("positions", "exit_events", "trail_history")), rows)


class CorePaper(CP.CoreFixture):
    def test_core_stop_exit_is_not_repeated_after_reopen(self):
        self.admit()
        later = CP.T + timedelta(seconds=3)
        self.b.observe_quote(CP.q(price=98, t=later), later)                     # stop requested
        self.b.observe_quote(CP.q(price=97, t=later + timedelta(seconds=1)), later + timedelta(seconds=1))   # booked
        closed = self.b.positions(method="score")
        self.assertTrue(closed and all(p["state"] == "EXITED" for p in closed))
        before = {p["id"]: p for p in self.b.positions()}
        self.b.close()
        self.b = CoreBook(self.path)                                             # restart
        self.assertEqual({p["id"]: p for p in self.b.positions()}, before)
        t2 = later + timedelta(seconds=5)
        for i, px in enumerate((95, 90)):
            self.b.observe_quote(CP.q(price=px, t=t2 + timedelta(seconds=i)), t2 + timedelta(seconds=i))
            self.b.tick(t2 + timedelta(seconds=i))
        for p in self.b.positions():
            self.b.holding(p["id"], "INVALID", t2 + timedelta(seconds=3), reason="restart probe")
        after = {p["id"]: p for p in self.b.positions()}
        self.assertEqual(set(after), set(before))
        for pid, p in before.items():
            if p["state"] == "EXITED":
                for k in ("state", "exit_price", "exit_time", "booked_pl", "booked_net_pl", "exit_reason"):
                    self.assertEqual(after[pid].get(k), p.get(k), (pid, k))


class MastWeekly(unittest.TestCase):
    setUp, tearDown, enter = MW.Book.setUp, MW.Book.tearDown, MW.Book.enter      # reuse the fixture, not its tests

    def test_mast_exit_is_not_repeated_after_reopen_and_reingest(self):
        self.enter()
        s2 = self.s + MW.st_rows([mc.BULL, mc.NEUTRAL], start="2026-10-12")
        self.book.ingest_completed("ABC", s2, MW.ist("2026-10-24T10:00:00"))
        self.book.on_quote("ABC", MW.quote(110.0, "2026-10-27T10:00:00+05:30"), MW.ist("2026-10-27T10:00:10"))
        (p,) = self.book.positions()
        self.assertEqual(p["state"], "EXITED")
        booked = {k: p.get(k) for k in ("state", "exit_price", "exit_quote_time", "booked_pnl", "booked_pct")}
        n_exits = self.book.db.execute("SELECT count(*) FROM events WHERE kind='EXITED'").fetchone()[0]
        self.book.db.close()
        self.book = mc.MastWeeklyBook(self.db, MW.CFG, "TEST")                   # restart
        self.book.ingest_completed("ABC", s2, MW.ist("2026-10-28T10:00:00"))    # same completed weeks seen again
        self.book.on_quote("ABC", MW.quote(90.0, "2026-10-28T10:00:00+05:30"), MW.ist("2026-10-28T10:00:10"))
        self.book.expire_due(MW.ist("2026-10-28T16:00:00"))
        (p2,) = self.book.positions()
        self.assertEqual({k: p2.get(k) for k in booked}, booked)
        self.assertEqual(self.book.db.execute("SELECT count(*) FROM events WHERE kind='EXITED'").fetchone()[0], n_exits)


if __name__ == "__main__":
    unittest.main()
