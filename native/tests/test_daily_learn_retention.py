"""DAILY_LEARN_V1 + DATA_RETENTION_V1.

Learn: one JSON per session copied from the ledgers (booked values are copied, never recomputed), with source row
counts so the file can be verified against the database before anything is pruned. Append-only: an existing verified
file is never rewritten; a changed day gets a new version that names the one it supersedes.
Retention: only raw evaluation rows (funnel, family_events, calls, price_path/trail_history of old positions,
candles_1m) of sessions OLDER than the keep window and with a VERIFIED learn file are deleted. Positions, daily
summaries, exit events, rulesets, runs and the Core ledger are never touched.
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import daily_learn as dl  # noqa: E402
from qtn import retention as rn  # noqa: E402

DAYS = ["2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18"]

SCHEMA = """
CREATE TABLE runs(run_id TEXT, started_utc TEXT, provider TEXT, code_hash TEXT, main_ruleset TEXT, main_hash TEXT,
  shadow_ruleset TEXT, shadow_hash TEXT, universe_sha TEXT, note TEXT);
-- the live ledger's real shapes (21 Nov 2026): three of the pruned tables are WITHOUT ROWID
CREATE TABLE candles_1m(instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, c REAL, v INT,
  source TEXT, PRIMARY KEY(instrument_key, start_ist)) WITHOUT ROWID;
CREATE TABLE family_events(strategy TEXT, session_date TEXT, symbol TEXT, family TEXT, side TEXT,
  bucket_end TEXT, event_time TEXT, processed_utc TEXT, live INT, credit_group TEXT,
  PRIMARY KEY(strategy, session_date, symbol, family, bucket_end)) WITHOUT ROWID;
CREATE TABLE funnel(strategy TEXT, session_date TEXT, symbol TEXT, side TEXT, bucket_end TEXT,
  classification TEXT, reasons_json TEXT, groups_json TEXT, families_json TEXT, live INT,
  PRIMARY KEY(strategy, session_date, symbol, side, bucket_end)) WITHOUT ROWID;
CREATE TABLE calls(id TEXT PRIMARY KEY, strategy TEXT, session_date TEXT, symbol TEXT, side TEXT, rules_version TEXT,
  payload_json TEXT, updated_utc TEXT);
CREATE TABLE positions(id TEXT PRIMARY KEY, strategy TEXT, session_date TEXT, symbol TEXT, side TEXT, rules_version TEXT,
  state TEXT, payload_json TEXT, updated_utc TEXT);
CREATE TABLE trail_history(position_id TEXT, t TEXT, stop REAL, reason TEXT);
CREATE TABLE price_path(position_id TEXT, t TEXT, ltp REAL, source TEXT);
CREATE TABLE exit_events(position_id TEXT, family TEXT, signal_time TEXT, receipt_utc TEXT, processed_utc TEXT,
  quote_time TEXT, price REAL, status TEXT);
CREATE TABLE daily_summary(strategy TEXT, session_date TEXT, payload_json TEXT, updated_utc TEXT);
CREATE TABLE news_items(instrument_key TEXT, published_ms INT, heading TEXT, link TEXT, summary TEXT, received_utc TEXT,
  source TEXT);
"""


def make_db(path):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for i, d in enumerate(DAYS):
        con.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?,?)", ("r%d" % i, d + "T03:00:00+00:00", "upstox", "c%d" % i,
                                                                    "native_v1", "h", "", "", "u", ""))
        for k in range(3):
            con.execute("INSERT INTO candles_1m VALUES(?,?,?,?,?,?,?,?)", ("NSE_EQ|K%d" % k, d + "T09:15:00", 1, 2, 0.5, 1.5, 100, "feed"))
            con.execute("INSERT INTO family_events VALUES(?,?,?,?,?,?,?,?,?,?)",
                        ("native_v1", d, "S%d" % k, "FAM_A", "long", d + "T09:20", d + "T09:20", "x", 1, "g"))
            con.execute("INSERT INTO funnel VALUES(?,?,?,?,?,?,?,?,?,?)",
                        ("native_v1", d, "S%d" % k, "long", d + "T09:20", "ELIGIBLE" if k == 0 else "REJECTED",
                         json.dumps([] if k == 0 else ["LOW_SCORE"]), "[]", "[]", 1))
            con.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)",
                        ("c-%s-%d" % (d, k), "native_v1", d, "S%d" % k, "long", "v1", json.dumps({"lifecycle_status": "EXITED"}), "u"))
        pid = "p-" + d
        pay = {"symbol": "S0", "side": "long", "entry_price": 100.0, "exit_price": 101.0, "quantity": 10,
               "booked_pnl": 10.0 + i, "booked_pct": 1.0, "exit_reason": "TRAIL", "mfe_pct": 2.0, "mae_pct": -0.5,
               "return_frozen": True, "paper_state": "EXITED", "entry_time": d + "T09:21:00+05:30",
               "exit_time": d + "T10:00:00+05:30", "families": ["FAM_A"]}
        con.execute("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?,?)", (pid, "native_v1", d, "S0", "long", "v1", "EXITED",
                                                                       json.dumps(pay), "u"))
        con.execute("INSERT INTO trail_history VALUES(?,?,?,?)", (pid, d + "T09:30", 99.0, "trail"))
        con.execute("INSERT INTO price_path VALUES(?,?,?,?)", (pid, d + "T09:30", 100.5, "tick"))
        con.execute("INSERT INTO exit_events VALUES(?,?,?,?,?,?,?,?)", (pid, "FAM_X", d + "T10:00", "", "", "", 101.0, "FILLED"))
        con.execute("INSERT INTO daily_summary VALUES(?,?,?,?)", ("native_v1", d, json.dumps({"booked_pnl": 10.0 + i}), "u"))
    con.commit()
    con.close()


def make_core(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE core_positions(id TEXT, account TEXT, state TEXT, payload TEXT)")
    con.execute("CREATE TABLE core_candidates(id TEXT, version TEXT, session TEXT, symbol TEXT, side TEXT, payload TEXT)")
    con.execute("INSERT INTO core_positions VALUES('c1','paper','EXITED',?)", (json.dumps({
        "symbol": "CORE1", "side": "long", "entry_session": DAYS[-1], "entry_time": DAYS[-1] + "T09:30:00+05:30",
        "exit_time": DAYS[-1] + "T11:00:00+05:30", "entry_price": 50.0, "exit_price": 52.0, "quantity": 4,
        "booked_pl": 8.0, "booked_net_pl": 6.5, "exit_reason": "STRUCTURE_FAILED", "mfe_pct": 5, "mae_pct": -1,
        "return_frozen": True, "horizon": "INTRADAY"}),))
    con.execute("INSERT INTO core_candidates VALUES('k1','v',?,'CORE1','long',?)", (DAYS[-1], json.dumps({"eligible": True})))
    con.commit()
    con.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "q.sqlite3"
        self.core = self.tmp / "core.sqlite3"
        self.learn = self.tmp / "learn"
        make_db(self.db)
        make_core(self.core)

    def count(self, table, where="", args=()):
        con = sqlite3.connect(self.db)
        try:
            return con.execute("SELECT count(*) FROM %s %s" % (table, where), args).fetchone()[0]
        finally:
            con.close()


class TestLearn(Base):
    def test_learn_copies_booked_values_and_counts(self):
        doc = dl.build_learn(self.db, self.core, DAYS[-1])
        self.assertEqual(doc["learn_id"], "DAILY_LEARN_V1")
        self.assertEqual(doc["session"], DAYS[-1])
        st = doc["strategies"]["native_v1"]
        self.assertEqual(st["positions"], 1)
        self.assertEqual(st["booked_pnl_sum"], 10.0 + len(DAYS) - 1)          # copied, not recomputed
        self.assertEqual(st["exit_reasons"], {"TRAIL": 1})
        self.assertEqual(doc["funnel"]["native_v1"]["by_classification"], {"ELIGIBLE": 1, "REJECTED": 2})
        self.assertEqual(doc["funnel"]["native_v1"]["top_reasons"], {"LOW_SCORE": 2})
        self.assertEqual(doc["source_counts"]["funnel"], 3)
        self.assertEqual(doc["daily_summary"]["native_v1"]["booked_pnl"], 10.0 + len(DAYS) - 1)
        core = doc["core"]
        self.assertEqual(core["positions"][0]["booked_net_pl"], 6.5)
        self.assertEqual(core["candidates"], 1)
        self.assertEqual(doc["positions"][0]["exit_reason"], "TRAIL")

    def test_write_is_atomic_append_only_and_verifiable(self):
        p = dl.learn_session(self.db, self.core, self.learn, DAYS[-1])
        self.assertTrue(p.is_file())
        self.assertTrue(dl.verify(self.db, p)["ok"])
        before = p.read_bytes()
        p2 = dl.learn_session(self.db, self.core, self.learn, DAYS[-1])     # unchanged day: same file, untouched
        self.assertEqual(p2, p)
        self.assertEqual(p.read_bytes(), before)
        idx = [json.loads(x) for x in (self.learn / "index.jsonl").read_text().splitlines()]
        self.assertEqual(len(idx), 1)

    def test_changed_day_gets_new_version_that_supersedes(self):
        p = dl.learn_session(self.db, self.core, self.learn, DAYS[-1])
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO funnel VALUES('native_v1',?,'S9','long','x','REJECTED','[]','[]','[]',1)", (DAYS[-1],))
        con.commit()
        con.close()
        self.assertFalse(dl.verify(self.db, p)["ok"])
        p2 = dl.learn_session(self.db, self.core, self.learn, DAYS[-1])
        self.assertNotEqual(p, p2)
        self.assertEqual(json.loads(p2.read_text())["supersedes"], p.name)
        self.assertTrue(p.is_file())                                           # the old version is kept

    def test_tampered_file_fails_verification(self):
        p = dl.learn_session(self.db, self.core, self.learn, DAYS[-1])
        p.write_text(p.read_text().replace('"TRAIL"', '"OTHER"'))
        self.assertFalse(dl.verify(self.db, p)["ok"])


class TestRetention(Base):
    def test_never_prunes_without_verified_learn(self):
        rep = rn.prune(self.db, self.learn, keep_sessions=3, candle_sessions=4)
        self.assertEqual(rep["pruned_sessions"], [])
        self.assertEqual(sorted(rep["skipped_not_learned"]), DAYS[:-3])
        self.assertEqual(self.count("funnel"), 3 * len(DAYS))

    def test_prunes_old_learned_sessions_only_and_keeps_ledgers(self):
        for d in DAYS:
            dl.learn_session(self.db, self.core, self.learn, d)
        rep = rn.prune(self.db, self.learn, keep_sessions=3, candle_sessions=4)
        self.assertEqual(rep["pruned_sessions"], DAYS[:-3])
        for t in ("funnel", "family_events", "calls"):
            self.assertEqual(self.count(t), 3 * 3, t)
            self.assertEqual(self.count(t, "WHERE session_date<?", (DAYS[-3],)), 0, t)
        self.assertEqual(self.count("price_path"), 3)
        self.assertEqual(self.count("trail_history"), 3)
        self.assertEqual(self.count("candles_1m"), 3 * 4)                     # longer window for charts
        for t in ("positions", "daily_summary", "exit_events", "runs"):
            self.assertEqual(self.count(t), len(DAYS), t)                      # never touched
        con = sqlite3.connect(self.core)
        self.assertEqual(con.execute("SELECT count(*) FROM core_positions").fetchone()[0], 1)
        con.close()

    def test_tampered_learn_file_blocks_that_day(self):
        for d in DAYS:
            dl.learn_session(self.db, self.core, self.learn, d)
        f = sorted(self.learn.glob(DAYS[0] + "*.json"))[0]
        f.write_text(f.read_text().replace("TRAIL", "XXXXX"))
        rep = rn.prune(self.db, self.learn, keep_sessions=3, candle_sessions=4)
        self.assertNotIn(DAYS[0], rep["pruned_sessions"])
        self.assertIn(DAYS[0], rep["skipped_not_learned"])
        self.assertEqual(self.count("funnel", "WHERE session_date=?", (DAYS[0],)), 3)

    def test_small_batches_and_second_strategy_fully_pruned(self):
        con = sqlite3.connect(self.db)
        for d in DAYS:
            for k in range(4):
                con.execute("INSERT INTO funnel VALUES('tr60',?,?,'short','b','REJECTED','[]','[]','[]',1)", (d, "T%d" % k))
        con.commit()
        con.close()
        for d in DAYS:
            dl.learn_session(self.db, self.core, self.learn, d)
        rn.prune(self.db, self.learn, keep_sessions=3, candle_sessions=4, batch=2)
        self.assertEqual(self.count("funnel", "WHERE session_date<?", (DAYS[-3],)), 0)
        self.assertEqual(self.count("funnel", "WHERE strategy='tr60'"), 3 * 4)

    def test_interrupted_prune_resumes(self):
        for d in DAYS:
            dl.learn_session(self.db, self.core, self.learn, d)
        con = sqlite3.connect(self.db)                      # simulate a crash after part of one table was deleted
        con.execute("DELETE FROM funnel WHERE session_date=? AND symbol='S0'", (DAYS[0],))
        con.commit()
        con.close()
        rn._log(self.learn, day=DAYS[0], table="funnel", status="started", learn_file=DAYS[0] + ".json")
        rep = rn.prune(self.db, self.learn, keep_sessions=3, candle_sessions=4)
        self.assertIn(DAYS[0], rep["pruned_sessions"])
        self.assertEqual(self.count("funnel", "WHERE session_date=?", (DAYS[0],)), 0)

    def test_dry_run_deletes_nothing(self):
        for d in DAYS:
            dl.learn_session(self.db, self.core, self.learn, d)
        rep = rn.prune(self.db, self.learn, keep_sessions=3, candle_sessions=4, dry_run=True)
        self.assertEqual(rep["pruned_sessions"], DAYS[:-3])
        self.assertEqual(self.count("funnel"), 3 * len(DAYS))

    def test_vacuum_refused_while_app_holds_lock(self):
        from qtn.ops import InstanceLock
        lock = InstanceLock(self.tmp).acquire()
        try:
            self.assertFalse(rn.vacuum(self.db, self.tmp)["done"])
        finally:
            lock.release()
        self.assertTrue(rn.vacuum(self.db, self.tmp)["done"])

    def test_backup_rotation_keeps_newest_verified(self):
        b = self.tmp / "backups"
        for i in range(5):
            d = b / ("2026-11-1%dT160000" % i)
            d.mkdir(parents=True)
            (d / "MANIFEST.json").write_text(json.dumps({"all_ok": i != 4}))
        removed = rn.rotate_backups(b, keep=2)
        left = sorted(x.name for x in b.iterdir())
        # newest two VERIFIED sets kept; an unverified newer set is kept too (never the reason to drop a good one)
        self.assertEqual(left, ["2026-11-12T160000", "2026-11-13T160000", "2026-11-14T160000"])
        self.assertEqual(len(removed), 2)


class TestAfterPrune(Base):
    """Found on the real-data copy 21 Nov: a re-run after pruning wrote empty v2 files superseding the good ones."""
    def setUp(self):
        super().setUp()
        for d in DAYS:
            dl.learn_session(self.db, self.core, self.learn, d)
        rn.prune(self.db, self.learn, keep_sessions=3, candle_sessions=4)

    def test_empty_day_list_learns_nothing(self):
        self.assertEqual(dl.learn_all(self.db, self.core, self.learn, days=[]), {})

    def test_pruned_day_is_never_superseded_by_a_poorer_version(self):
        p = dl.learn_session(self.db, self.core, self.learn, DAYS[0])
        self.assertEqual(p.name, DAYS[0] + ".json")
        self.assertEqual(json.loads(p.read_text())["source_counts"]["funnel"], 3)
        self.assertEqual(len([r for r in dl.read_index(self.learn) if r["session"] == DAYS[0]]), 1)

    def test_rerun_of_nightly_after_prune_writes_nothing_new(self):
        from qtn import nightly
        from qtn.config import Config
        cfg = Config({"HOME": str(self.tmp), "QTN_DATA_DIR": str(self.tmp), "QTN_DB": str(self.db),
                      "QTN_LEARN_DIR": str(self.learn), "QTN_DATA_RETENTION": "DATA_RETENTION_V1",
                      "QTN_RETENTION_SESSIONS": "3", "QTN_RETENTION_CANDLE_SESSIONS": "4", "QTN_RULES_CHALLENGERS": ""})
        import shutil
        (self.tmp / "core").mkdir()
        shutil.copy(self.core, self.tmp / "core" / "core_paper.sqlite3")   # where nightly reads the Core ledger
        n = len(dl.read_index(self.learn))
        rep = nightly.run(cfg, today=DAYS[-1])
        self.assertEqual(rep["steps"]["learn"]["written_or_kept"], {DAYS[-1]: DAYS[-1] + ".json"})
        self.assertEqual(len(dl.read_index(self.learn)), n)


class TestExport(Base):
    def test_export_zip_contains_learn_files_only(self):
        import io
        import zipfile
        for d in DAYS[-2:]:
            dl.learn_session(self.db, self.core, self.learn, d)
        data = dl.export_zip(self.learn)
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        self.assertIn("learn/index.jsonl", names)
        self.assertTrue(all(n.startswith("learn/") for n in names))
        self.assertEqual(len([n for n in names if n.endswith(".json")]), 2)


if __name__ == "__main__":
    unittest.main()
