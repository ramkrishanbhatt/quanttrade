"""Bounded forward standing-book evidence (FINAL_PAPER_FREEZE, 2026-10-22). Research evidence only; never used for decisions.

Records each feed message (tbq/tsq present) for symbols with an OPEN/pending position in a book-rule ruleset. Writes
hourly gzip JSONL under <data>/book/<date>/<HH>.jsonl.gz via a bounded queue and one writer thread. Hard caps: bytes per
day, bytes in total, and minimum free disk. On any cap the RAW recording stops for that scope and the gap is counted;
trading and risk monitoring are unaffected. A full queue drops rows (counted). Never deletes existing files.
A sampled/dropped tape is NOT full tick history; there is no exchange book timestamp (recv = local receipt)."""
from __future__ import annotations

import gzip
import hashlib
import json
import queue
import shutil
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = {"version": 1, "fields": ["k", "s", "recv", "ltt", "ltp", "tbq", "tsq", "vtt"],
          "source": "upstox_feed_v3 full mode; tbq/tsq = standing total bid/ask quantity (not executed flow)",
          "clocks": "recv = local receipt (IST, microseconds); ltt = exchange last-trade time"}


class BookCapture:
    def __init__(self, root: Path, max_day_mb=300, max_total_mb=2048, min_free_gb=10, queue_max=20000):
        self.root = Path(root)
        self.max_day = max_day_mb * 2 ** 20
        self.max_total = max_total_mb * 2 ** 20
        self.min_free = min_free_gb * 2 ** 30
        self.q = queue.Queue(maxsize=queue_max)
        self.stats = {"state": "RECORDING", "written": 0, "dropped_queue_full": 0, "dropped_budget": 0,
                      "bytes_today": 0, "bytes_total": self._existing_bytes(), "files": 0, "last_error": None}
        self.day = None
        self.th = threading.Thread(target=self._run, daemon=True, name="bookcap")
        self.th.start()

    def _existing_bytes(self):
        return sum(p.stat().st_size for p in self.root.rglob("*.jsonl.gz")) if self.root.exists() else 0

    def offer(self, sym, q):
        if self.stats["state"] != "RECORDING":
            self.stats["dropped_budget"] += 1
            return False
        try:
            self.q.put_nowait((sym, q))
            return True
        except queue.Full:
            self.stats["dropped_queue_full"] += 1
            return False

    def _budget_ok(self, path):
        if self.stats["bytes_today"] >= self.max_day:
            return "DAY_BUDGET_EXHAUSTED"
        if self.stats["bytes_total"] >= self.max_total:
            return "TOTAL_BUDGET_EXHAUSTED"
        try:
            if shutil.disk_usage(path).free < self.min_free:
                return "LOW_DISK"
        except OSError as e:
            return "DISK_CHECK_FAILED: %s" % e
        return None

    def _run(self):
        while True:
            sym, q = self.q.get()
            try:
                recv = q.get("recv")
                day, hour = recv.date().isoformat(), recv.strftime("%H")
                d = self.root / day
                d.mkdir(parents=True, exist_ok=True)
                if day != self.day:
                    self.day, self.stats["bytes_today"] = day, sum(p.stat().st_size for p in d.glob("*.jsonl.gz"))
                    (d / "schema.json").write_text(json.dumps(SCHEMA, indent=1))
                why = self._budget_ok(d)
                if why:
                    self.stats["state"] = why
                    self.stats["dropped_budget"] += 1
                    continue
                rec = {"k": q.get("key"), "s": sym, "recv": recv.isoformat(), "ltt": q["ltt"].isoformat() if q.get("ltt") else None,
                       "ltp": q.get("ltp"), "tbq": q.get("tbq"), "tsq": q.get("tsq"), "vtt": q.get("vtt")}
                f = d / ("%s.jsonl.gz" % hour)
                before = f.stat().st_size if f.exists() else 0
                if not f.exists():
                    self.stats["files"] += 1
                with gzip.open(f, "at") as fh:                       # each append is its own gzip member (valid)
                    fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
                grown = f.stat().st_size - before
                self.stats["bytes_today"] += grown
                self.stats["bytes_total"] += grown
                self.stats["written"] += 1
            except Exception as e:  # evidence capture must never break trading
                self.stats["last_error"] = str(e)[:200]

    def manifest(self, day):
        d = self.root / day
        files = sorted(d.glob("*.jsonl.gz")) if d.exists() else []
        m = {"schema": SCHEMA, "day": day, "stats": dict(self.stats), "generated": datetime.now().isoformat(),
             "files": [{"name": p.name, "bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                       for p in files]}
        if d.exists():
            (d / "manifest.json").write_text(json.dumps(m, indent=1))
        return m
