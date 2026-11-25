"""Regression for the 2026-10-26 evening restart (written before the fix).

The native app was restarted at 21:37 IST. Once the feed reported STREAMING, the new process found every boundary of
the bound session due and evaluated 09:16-15:30 as LIVE (live_since = 09:16) without as-of quotes. Live funnel rows are
INSERT OR REPLACE, so every genuine row was overwritten (Main: CONFIRMATION_NOT_MET 1172 -> 0, ELIGIBLE_RANKING
114 -> 0, REQUIRED_UNKNOWN 167 -> 3010; SJVN 09:30 DIAMOND/STRUCTURE PASS became WATCHLIST/STRUCTURE NOT AVAILABLE),
and every call record and daily summary was rewritten at 22:38:56. Positions survived only because STRUCTURE happened
to be UNKNOWN. A process that was never live and starts after the close replays history only: never live, no entries,
and it never rewrites the evidence, calls or completion status persisted by the process that was live."""
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import fixture  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST, session_bounds  # noqa: E402
from tests.test_engine import MAIN  # noqa: E402

D = datetime(2026, 10, 16).date()
TICK = 30


def at(h, m, s=0):
    return datetime(D.year, D.month, D.day, h, m, s, tzinfo=IST)


def new_desk(L):
    rs = [MAIN, json.loads((ROOT / "rules" / "native_v1_shadow.json").read_text())]
    return Desk(Config({"HOME": "/tmp"}), L, fixture.fixture_members(), rs, D, "fixture", known_fields())


def warm(desk):
    """Same history a restarted process loads (daily + prior sessions); returns the fixture quote stream."""
    daily = {}
    for m in desk.members:
        daily[m["instrument_key"]] = fixture.daily_history(m["symbol"], D)
        desk.set_daily(m["instrument_key"], daily[m["instrument_key"]])
        desk.ingest_backfill(m["instrument_key"], fixture.intraday_history(m["symbol"], D, daily[m["instrument_key"]]))
    return fixture.FixtureSession(desk.members, D, daily, 7, TICK)


def evidence(L):
    funnel = sorted(tuple(r.values()) for r in L.q("SELECT * FROM funnel"))
    calls = sorted((r["id"], r["payload_json"]) for r in L.q("SELECT id, payload_json FROM calls"))
    summ = sorted((r["strategy"], r["payload_json"]) for r in L.q("SELECT strategy, payload_json FROM daily_summary"))
    pos = sorted((r["id"], r["payload_json"]) for r in L.q("SELECT id, payload_json FROM positions"))
    return funnel, calls, summ, pos


class PostCloseRestart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.L = Ledger(":memory:")
        fixture.run_fixture_day(new_desk(cls.L), D, until=at(15, 30, 40), tick_s=TICK)   # the live process, through 15:30
        cls.before = evidence(cls.L)
        # evening restart over the same ledger: today's bars rebuilt from the stored stream, then a fresh after-close
        # quote snapshot (recv now, last trade before the close) arrives and the feed reports STREAMING
        cls.desk = d = new_desk(cls.L)
        fs = warm(d)
        open_, close = session_bounds(D)
        t = open_
        while t <= close:
            for q in fs.quotes_at(t):
                d.on_quote(q)
            t += timedelta(seconds=TICK)
        now = at(21, 40)
        for m in d.members:
            q = d.quotes.get(m["instrument_key"])
            if q:
                d.on_quote(dict(q, recv=now - timedelta(seconds=1), ltt=close - timedelta(seconds=1)))
        d.feed_state = "STREAMING"
        d.clock = lambda: now
        d.step(now)
        cls.after = evidence(cls.L)

    def test_live_process_recorded_evidence(self):
        funnel, calls, summ, _ = self.before
        self.assertTrue(funnel and calls and summ)
        self.assertTrue(any(r[9] == 1 for r in funnel))
        self.assertTrue(all(json.loads(p)["session_complete"] for _, p in summ))

    def test_restart_after_close_is_never_live(self):
        self.assertIsNone(self.desk.live_since)
        self.assertEqual(self.desk.last_boundary, session_bounds(D)[1])   # history consumed, nothing left due

    def test_restart_after_close_keeps_live_funnel_rows(self):
        self.assertEqual(self.after[0], self.before[0])

    def test_restart_after_close_keeps_calls_and_completion_status(self):
        self.assertEqual(self.after[1], self.before[1])
        self.assertEqual(self.after[2], self.before[2])

    def test_restart_after_close_opens_no_position(self):
        self.assertEqual([i for i, _ in self.after[3]], [i for i, _ in self.before[3]])


if __name__ == "__main__":
    unittest.main()
