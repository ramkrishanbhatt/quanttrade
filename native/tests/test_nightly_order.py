"""Release v2026.11.1 nightly order on the server: sprint replay -> learn -> backup -> retention prune.

- The exit-sprint replay and LEARN_V1 read raw rows, so they run BEFORE anything is pruned; the backup then also
  carries their reports and the learn files.
- A failed sprint replay or a failed/unverified backup blocks the prune (the rows stay until a clean night).
- With the defaults (5 / 10) the prune deletes only evaluation rows of sessions older than the newest 5 and 1m candles
  older than the newest 10; it never deletes `positions` (main ledger), `core_positions` (Core ledger) or MAST
  `positions` (MAST ledger).
- The in-app hook after the automatic EOD learns only; it never prunes (the server's nightly job owns the prune).
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import daily_learn as dl  # noqa: E402
from qtn import nightly  # noqa: E402
from qtn import retention as rn  # noqa: E402
from qtn.config import Config  # noqa: E402
from tests import test_daily_learn_retention as T  # noqa: E402

DAYS = ["2026-11-%02d" % d for d in (5, 6, 7, 10, 11, 12, 13, 14, 17, 18, 19, 20, 21)]   # 13 sessions


def count(db, table, where="", args=()):
    con = sqlite3.connect(str(db))
    try:
        return con.execute("SELECT count(*) FROM %s %s" % (table, where), args).fetchone()[0]
    finally:
        con.close()


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        (self.data / "core").mkdir(parents=True)
        (self.data / "mast_weekly").mkdir()
        self.db = self.data / "quanttrade_next.sqlite3"
        with mock.patch.object(T, "DAYS", DAYS):
            T.make_db(self.db)
            T.make_core(self.data / "core" / "core_paper.sqlite3")
        self.mast = self.data / "mast_weekly" / "mast_weekly_only_v1_45f00fff0b6f3bed.sqlite3"
        con = sqlite3.connect(str(self.mast))
        con.execute("CREATE TABLE positions(id TEXT PRIMARY KEY, symbol TEXT, side TEXT, state TEXT, payload TEXT)")
        for i, d in enumerate(DAYS):
            con.execute("INSERT INTO positions VALUES(?,?,?,?,?)", ("m%d" % i, "M%d" % i, "long", "OPEN", d))
        con.commit()
        con.close()
        self.cfg = Config({"HOME": str(self.tmp), "QTN_DATA_DIR": str(self.data), "QTN_RULES_CHALLENGERS": "",
                           "QTN_DAILY_LEARN": "DAILY_LEARN_V1", "QTN_DATA_RETENTION": "DATA_RETENTION_V1"})
        self.events = []
        self.backup_ok = True
        self.sprint_rc = 0

    def runner(self, cmd, **kw):
        name = Path(cmd[2]).name if len(cmd) > 2 else cmd[0]
        self.events.append({"exit_sprint.py": "sprint", "learn.py": "learn_v1"}.get(name, name))
        self.assertEqual(kw.get("cwd"), str(nightly.APP_ROOT))
        rc = self.sprint_rc if name == "exit_sprint.py" else 0
        return SimpleNamespace(returncode=rc, stdout="ok", stderr="")

    def fake_backup(self):
        ev, ok = self.events, self.backup_ok

        class B:
            @staticmethod
            def run(src, dest):
                ev.append("backup")
                Path(dest, "set1").mkdir(parents=True, exist_ok=True)
                return {"all_ok": ok}

            @staticmethod
            def verify(path):
                return {"ok": ok, "problems": []}
        return B

    def run_nightly(self, **kw):
        real_learn, real_prune = nightly.learn_missing, rn.prune

        def learn(cfg, today=None):
            self.events.append("learn")
            return real_learn(cfg, today)

        def prune(*a, **k):
            self.events.append("prune")
            return real_prune(*a, **k)
        with mock.patch.object(nightly, "_backup_module", self.fake_backup), \
                mock.patch.object(nightly, "learn_missing", learn), mock.patch.object(rn, "prune", prune):
            return nightly.run(self.cfg, today=DAYS[-1], backup_dest=str(self.tmp / "backup"), sprint=True,
                               learn_v1=True, runner=self.runner, **kw)


class TestOrder(Env):
    def test_order_is_sprint_learn_backup_prune(self):
        rep = self.run_nightly()
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(self.events, ["sprint", "learn", "learn_v1", "backup", "prune"])
        self.assertEqual(list(rep["steps"])[:5], ["sprint", "learn", "learn_v1", "backup", "prune"])

    def test_sprint_command_reads_the_configured_data_dir(self):
        seen = []

        def runner(cmd, **kw):
            seen.append(cmd)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        with mock.patch.object(nightly, "_backup_module", self.fake_backup):
            nightly.run(self.cfg, today=DAYS[-1], backup_dest=str(self.tmp / "b"), sprint=True, learn_v1=True,
                        runner=runner)
        sprint = next(c for c in seen if c[2].endswith("exit_sprint.py"))
        self.assertEqual(sprint[sprint.index("--session") + 1], DAYS[-1])
        self.assertEqual(sprint[sprint.index("--db") + 1], str(self.db))
        self.assertEqual(sprint[sprint.index("--core-db") + 1], str(self.data / "core" / "core_paper.sqlite3"))
        self.assertEqual(sprint[sprint.index("--mast-db") + 1], str(self.mast))
        self.assertEqual(sprint[sprint.index("--out-dir") + 1], str(self.data / "reports" / "exit_sprint"))
        learn = next(c for c in seen if c[2].endswith("learn.py"))
        self.assertEqual(learn[learn.index("--data-dir") + 1], str(self.data))

    def test_failed_sprint_blocks_prune(self):
        self.sprint_rc = 1
        rep = self.run_nightly()
        self.assertFalse(rep["ok"])
        self.assertNotIn("prune", self.events)
        self.assertIn("skipped", rep["steps"]["prune"])
        self.assertEqual(count(self.db, "funnel"), 3 * len(DAYS))

    def test_failed_backup_blocks_prune(self):
        self.backup_ok = False
        rep = self.run_nightly()
        self.assertNotIn("prune", self.events)
        self.assertEqual(count(self.db, "funnel"), 3 * len(DAYS))
        self.assertFalse(rep["ok"])


class TestPruneScope(Env):
    def test_default_windows_and_positions_never_deleted(self):
        self.assertEqual((self.cfg.retention_sessions, self.cfg.retention_candle_sessions), (5, 10))
        before = {"positions": count(self.db, "positions"),
                  "core_positions": count(self.data / "core" / "core_paper.sqlite3", "core_positions"),
                  "mast_positions": count(self.mast, "positions")}
        rep = self.run_nightly()
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["steps"]["prune"]["pruned_sessions"], DAYS[:-5])
        self.assertEqual(rep["steps"]["prune"]["pruned_candle_days"], DAYS[:-10])
        for t in ("funnel", "family_events", "calls"):
            self.assertEqual(count(self.db, t, "WHERE session_date<?", (DAYS[-5],)), 0, t)
            self.assertEqual(count(self.db, t), 3 * 5, t)
        self.assertEqual(count(self.db, "price_path"), 5)
        self.assertEqual(count(self.db, "trail_history"), 5)
        self.assertEqual(count(self.db, "candles_1m", "WHERE start_ist<?", (DAYS[-10],)), 0)
        self.assertEqual(count(self.db, "candles_1m"), 3 * 10)
        after = {"positions": count(self.db, "positions"),
                 "core_positions": count(self.data / "core" / "core_paper.sqlite3", "core_positions"),
                 "mast_positions": count(self.mast, "positions")}
        self.assertEqual(before, after)
        self.assertEqual(after["positions"], len(DAYS))
        for t in ("daily_summary", "exit_events", "runs"):
            self.assertEqual(count(self.db, t), len(DAYS), t)

    def test_prune_tables_are_only_evaluation_rows(self):
        self.assertEqual(set(rn.STAGE1) | set(rn.STAGE2),
                         {"funnel", "family_events", "calls", "price_path", "trail_history", "candles_1m"})
        self.assertNotIn("positions", rn.STAGE1 + rn.STAGE2)
        self.assertNotIn("core_positions", rn.STAGE1 + rn.STAGE2)


class TestInAppHook(Env):
    def test_after_eod_learns_but_never_prunes(self):
        with mock.patch.object(rn, "prune", side_effect=AssertionError("in-app hook must not prune")):
            rep = nightly.after_eod(self.cfg, DAYS[-1])
        self.assertIsNotNone(rep)
        self.assertNotIn("prune", rep["steps"])
        self.assertEqual(count(self.db, "funnel"), 3 * len(DAYS))
        self.assertTrue(dl.read_index(self.cfg.learn_dir))


class TestContainerCommand(unittest.TestCase):
    def test_nightly_loop_runs_the_full_order(self):
        src = (ROOT / "deploy" / "nightly_loop.py").read_text()
        cmd_line = next(line for line in src.splitlines() if line.startswith("CMD = "))
        for flag in ("--sprint", "--learn-v1", "--backup-dest", "--vacuum"):
            self.assertIn(flag, cmd_line)


if __name__ == "__main__":
    unittest.main()
