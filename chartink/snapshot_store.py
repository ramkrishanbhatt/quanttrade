"""Raw browser-snapshot payloads live in compressed files; SQLite keeps only the path.

Why: body_text / tables_json inlined in ``browser_snapshots`` grew the evidence database to ~17 GB
(a dashboard capture alone is ~440 KB of JSON/text) and every cycle rewrote large rows inside
a rollback-journal database. Now a snapshot is one gzip JSON file::

    snapshots/<IST date>/<source>/<UTC compact time>_<source>.json.gz     payload = {body_text, tables, links}

and the row stores ``snapshot_path`` (relative to the project root), ``snapshot_sha256`` and
``snapshot_bytes``. Readers go through :func:`payload`, which also understands the legacy schema
(payload columns still in the row) so old databases/tests keep working.

Safety: files are written atomically (tmp + os.replace) *before* the row is inserted; a crash leaves
at most an orphan file, never a row pointing at nothing. Nothing here deletes anything.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import sqlite3
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent
IST = ZoneInfo("Asia/Kolkata")
SNAP_DIR = Path(os.environ.get("QUANTTRADE_SNAPSHOTS", ROOT / "snapshots"))
BUSY_MS = 30_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS browser_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at_utc TEXT NOT NULL,
    source TEXT NOT NULL,
    page_url TEXT NOT NULL,
    page_title TEXT NOT NULL,
    completed_bucket_text TEXT,
    snapshot_path TEXT NOT NULL,
    snapshot_sha256 TEXT,
    snapshot_bytes INTEGER,
    screenshot_path TEXT,
    capture_metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_browser_snapshots_source_time ON browser_snapshots(source, captured_at_utc);
"""


LEGACY_LEDGER = """
CREATE TABLE IF NOT EXISTS signal_ledger (side TEXT NOT NULL, symbol TEXT NOT NULL, first_seen_utc TEXT NOT NULL, last_seen_utc TEXT NOT NULL, latest_bucket_text TEXT NOT NULL, PRIMARY KEY(side, symbol));
CREATE TABLE IF NOT EXISTS opportunity_ledger (session_date TEXT NOT NULL, side TEXT NOT NULL, symbol TEXT NOT NULL, first_seen_utc TEXT NOT NULL, last_seen_utc TEXT NOT NULL, latest_bucket_text TEXT NOT NULL, lifecycle_status TEXT NOT NULL, last_payload_json TEXT NOT NULL, entry_ready_utc TEXT, entry_ltp REAL, entry_range_low REAL, entry_range_high REAL, trailing_stop REAL, trailing_history_json TEXT, PRIMARY KEY(session_date, side, symbol));
CREATE TABLE IF NOT EXISTS research_call_events (session_date TEXT, side TEXT, symbol TEXT, observed_at TEXT, rules_version TEXT, payload_json TEXT, PRIMARY KEY(session_date,side,symbol));
CREATE TABLE IF NOT EXISTS research_exit_events (session_date TEXT, side TEXT, symbol TEXT, observed_at TEXT, ltp REAL, prior_stop REAL, PRIMARY KEY(session_date,side,symbol));
CREATE TABLE IF NOT EXISTS research_exit_reasons (session_date TEXT, side TEXT, symbol TEXT, reason TEXT, PRIMARY KEY(session_date,side,symbol));
"""


def connect(path: str | os.PathLike, readonly: bool = False) -> sqlite3.Connection:
    """Connection with a long busy timeout. Writers ask for WAL (readers then never block the writer).

    Read-only users get a normal connection with ``query_only`` (a ``mode=ro`` URI cannot open a WAL
    database that has no live writer). WAL must only be used by processes on the *same machine*.

    ``QUANTTRADE_DB_IMMUTABLE=1`` (set in the Docker report container) opens read-only users with
    ``immutable=1``: no -shm/-wal access, which a read-only single-file mount or a VM boundary cannot
    provide. Committed pages still in -wal are then invisible, so the host must have checkpointed first.
    """
    if readonly and os.environ.get("QUANTTRADE_DB_IMMUTABLE") == "1":
        from urllib.parse import quote
        full = Path(path).resolve()
        wal = Path(str(full) + "-wal")
        if wal.exists() and wal.stat().st_size > 0:
            raise RuntimeError(f"{wal.name} is not empty: stop the collector/dashboard (or run PRAGMA wal_checkpoint(TRUNCATE)) before an immutable read")
        return sqlite3.connect(f"file:{quote(str(full))}?mode=ro&immutable=1", uri=True)
    if readonly:  # mode=rw never *creates* a missing file; query_only makes every statement read-only
        from urllib.parse import quote
        db = sqlite3.connect(f"file:{quote(str(Path(path).resolve()))}?mode=rw", uri=True, timeout=BUSY_MS / 1000)
    else:
        db = sqlite3.connect(str(path), timeout=BUSY_MS / 1000)
    db.execute(f"PRAGMA busy_timeout={BUSY_MS}")
    if readonly:
        db.execute("PRAGMA query_only=ON")
    else:
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            pass  # another connection holds the file; keep the current mode
        try:
            db.executescript(LEGACY_LEDGER)  # empty on a fresh DB so readers (dashboard, positions) never hit a missing table
        except sqlite3.Error:
            pass
    return db


def ensure_schema(db: sqlite3.Connection) -> None:
    """Create the file-path schema on a fresh database. An existing legacy table is left untouched."""
    db.executescript(SCHEMA) if not _has_table(db, "browser_snapshots") else _ensure_new_columns(db)


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _columns(db: sqlite3.Connection) -> set[str]:
    return {r[1] for r in db.execute("PRAGMA table_info(browser_snapshots)")}


def _ensure_new_columns(db: sqlite3.Connection) -> None:
    cols = _columns(db)
    if "snapshot_path" not in cols and "tables_json" in cols:
        return  # legacy table: keep working in legacy mode until the migration has been run
    if "capture_metadata_json" not in cols:
        db.execute("ALTER TABLE browser_snapshots ADD COLUMN capture_metadata_json TEXT NOT NULL DEFAULT '{}'")


def is_legacy(db: sqlite3.Connection) -> bool:
    cols = _columns(db)
    return "snapshot_path" not in cols and "tables_json" in cols


def _rel_path(captured_at_utc: str, source: str) -> Path:
    t = datetime.fromisoformat(captured_at_utc).astimezone(timezone.utc)
    day = t.astimezone(IST).date().isoformat()
    safe_source = re.sub(r"[^0-9A-Za-z_-]+", "_", source)
    return Path(day) / safe_source / f"{t.strftime('%Y%m%dT%H%M%S')}Z_{safe_source}.json.gz"


def write_payload(captured_at_utc: str, source: str, body_text: str, tables, links, base: Path | None = None) -> dict:
    """Atomically write one compressed snapshot; returns the metadata to store in the row.

    ``snapshot_path`` is stored as ``<base dir name>/<IST date>/<source>/<file>`` i.e. relative to the
    base directory's parent (the project root by default), so the project folder can be moved.
    """
    base = Path(base) if base else SNAP_DIR
    rel = _rel_path(captured_at_utc, source)
    target = base / rel
    n = 0
    while target.exists():  # same second + source (e.g. a retry): never overwrite evidence
        n += 1
        target = base / rel.with_name(rel.name.replace(".json.gz", f"_{n}.json.gz"))
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps({"body_text": body_text, "tables": tables, "links": links or []}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    data = gzip.compress(raw, compresslevel=6, mtime=0)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)
    return {"snapshot_path": (Path(base.name) / target.relative_to(base)).as_posix(),
            "snapshot_sha256": hashlib.sha256(data).hexdigest(), "snapshot_bytes": len(data)}


def abs_path(snapshot_path: str, root: Path | None = None) -> Path:
    p = Path(snapshot_path)
    return p if p.is_absolute() else Path(root or SNAP_DIR.parent) / p


@lru_cache(maxsize=12)
def _read_cached(full_path: str, mtime_ns: int, verify_sha: str | None) -> dict:
    data = Path(full_path).read_bytes()
    if verify_sha and hashlib.sha256(data).hexdigest() != verify_sha:
        raise ValueError(f"snapshot checksum mismatch: {full_path}")
    obj = json.loads(gzip.decompress(data).decode("utf-8"))
    return {"body_text": obj.get("body_text", ""), "tables": obj.get("tables", []), "links": obj.get("links", [])}


def read_payload(snapshot_path: str, sha256: str | None = None, root: Path | None = None) -> dict:
    full = abs_path(snapshot_path, root)
    return _read_cached(str(full), full.stat().st_mtime_ns, sha256)


def payload(db: sqlite3.Connection, snapshot_id: int, root: Path | None = None, verify: bool = False) -> dict:
    """{'body_text','tables','links'} for one snapshot id, from the file (new schema) or the row (legacy)."""
    if is_legacy(db):
        cols = _columns(db)
        pick = lambda name, default: name if name in cols else f"'{default}'"
        row = db.execute(f"SELECT {pick('body_text', '')},{pick('tables_json', '[]')},{pick('links_json', '[]')} FROM browser_snapshots WHERE id=?", (snapshot_id,)).fetchone()
        if row is None:
            raise KeyError(snapshot_id)
        return {"body_text": row[0] or "", "tables": json.loads(row[1] or "[]"), "links": json.loads(row[2] or "[]")}
    row = db.execute("SELECT snapshot_path,snapshot_sha256 FROM browser_snapshots WHERE id=?", (snapshot_id,)).fetchone()
    if row is None:
        raise KeyError(snapshot_id)
    return read_payload(row[0], row[1] if verify else None, root)


def insert_snapshot(db: sqlite3.Connection, item: dict, base: Path | None = None) -> int:
    """Write the payload file, then insert the row. Returns the new snapshot id."""
    meta = write_payload(item["captured_at_utc"], item["source"], item.get("body_text", ""), item.get("tables", []), item.get("links", []), base)
    cur = db.execute(
        """INSERT INTO browser_snapshots(captured_at_utc,source,page_url,page_title,completed_bucket_text,
           snapshot_path,snapshot_sha256,snapshot_bytes,screenshot_path,capture_metadata_json)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (item["captured_at_utc"], item["source"], item["page_url"], item["page_title"], item.get("completed_bucket_text"),
         meta["snapshot_path"], meta["snapshot_sha256"], meta["snapshot_bytes"], item.get("screenshot_path"),
         json.dumps(item.get("capture_metadata", {}))),
    )
    return cur.lastrowid
