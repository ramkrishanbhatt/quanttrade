"""TIMING-TRACE-V1: bounded, OFF-by-default timing diagnostics (Astra ROUND2_CROSSCHECK section 2, 18 Nov 2026).

Enabled only with QTN_TIMING_TRACE_ENABLED=1. Disabled: emit() is a no-op, no thread is started, no file is written.
Enabled: emit() is a non-blocking put on a bounded queue; a daemon writer appends JSON lines to a per-session file.

Session budget (Astra review R3): max_bytes is a budget for the whole session FILE, across restarts - the existing
file size counts against it, and a file already over budget is disclosed (`preexisting_over_cap`). Every record
carries this run's `run_id`; per-run counters (`run_bytes`, drops, errors) stay distinct from the session file size
and are persisted to `<file>.runs.json` on each drain and on close(). A full queue, the cap or a write error only
increments visible counters - never blocks or raises into trading code. `complete` is False while anything is
queued/being written or was dropped; an abrupt kill can lose the queued tail, which is then UNKNOWN (the counters
file shows emitted vs written as of its last update).

Clocks: `mono` = monotonic nanoseconds (durations); wall times come from the caller (desk clock / frame recv).
A websocket read-return time is when the app's read returned - NOT physical packet/NIC arrival.
"""
import json
import os
import queue
import threading
import time
import uuid

IDENTITY = "TIMING-TRACE-V1"


class TimingTrace:
    def __init__(self, enabled=False, path=None, max_bytes=50_000_000, queue_max=20_000, mono=time.monotonic_ns,
                 start_writer=True):
        self.enabled = bool(enabled)
        self.path = path
        self.max_bytes = int(max_bytes)
        self.mono = mono
        self.run_id = uuid.uuid4().hex[:16]
        self._q = queue.Queue(maxsize=int(queue_max)) if self.enabled else None
        self._session_start_bytes = 0
        if self.enabled and path is not None:
            try:
                self._session_start_bytes = os.path.getsize(path)
            except OSError:
                self._session_start_bytes = 0
        self._bytes = self._session_start_bytes                 # session file budget used (all runs)
        self._run_bytes = 0
        self._inflight = False
        self._counts = {"emitted": 0, "written": 0, "dropped_queue": 0, "dropped_cap": 0, "write_errors": 0,
                        "counter_errors": 0}
        self._lock = threading.Lock()
        self._wlock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        if self.enabled and start_writer:
            self._thread = threading.Thread(target=self._run, daemon=True, name="qtn-timing-trace")
            self._thread.start()

    def describe(self):
        return {"identity": IDENTITY, "enabled": self.enabled, "max_bytes": self.max_bytes,
                "budget": "per session file, across restarts", "run_id": self.run_id if self.enabled else None,
                "path": str(self.path) if self.path and self.enabled else None}

    def emit(self, kind, **fields):
        """Queue one record; False if disabled or dropped. Never blocks, never raises."""
        if not self.enabled:
            return False
        fields["kind"] = kind
        fields["run_id"] = self.run_id
        fields.setdefault("mono_ns", self.mono())
        try:
            self._q.put_nowait(fields)
        except queue.Full:
            with self._lock:
                self._counts["dropped_queue"] += 1
            return False
        with self._lock:
            self._counts["emitted"] += 1
        return True

    def stats(self):
        with self._lock:
            out = dict(self._counts)
        pending = self._q.qsize() if self._q is not None else 0
        over = self._session_start_bytes > self.max_bytes
        records_complete = (out["dropped_queue"] == 0 and out["dropped_cap"] == 0 and out["write_errors"] == 0
                            and pending == 0 and not self._inflight and not over)
        counters_durable = out["counter_errors"] == 0
        # records_complete: every emitted record reached the file. counters_durable: the .runs.json sidecar was
        # saved without error. `complete` requires both (Astra round-2 N2).
        out.update(identity=IDENTITY, enabled=self.enabled, run_id=self.run_id, run_bytes=self._run_bytes,
                   session_file_bytes=self._bytes, session_start_bytes=self._session_start_bytes,
                   max_bytes=self.max_bytes, preexisting_over_cap=over, pending=pending, inflight=self._inflight,
                   records_complete=records_complete, counters_durable=counters_durable,
                   complete=records_complete and counters_durable)
        return out

    def drain(self):
        """Write every queued record now (writer thread, close() and tests), then persist this run's counters."""
        if not self.enabled:
            return
        with self._wlock:
            batch = []
            while True:
                try:
                    batch.append(self._q.get_nowait())
                except queue.Empty:
                    break
            if batch:
                self._inflight = True
                try:
                    self._write(batch)
                finally:
                    self._inflight = False
                self._save_counters()

    def _write(self, batch):
        lines, add = [], 0
        for rec in batch:
            line = json.dumps(rec, default=str, separators=(",", ":")) + "\n"
            n = len(line.encode())
            if self._bytes + add + n > self.max_bytes:
                with self._lock:
                    self._counts["dropped_cap"] += 1
                continue
            add += n
            lines.append(line)
        if not lines:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a") as f:
                f.writelines(lines)
            self._bytes += add
            self._run_bytes += add
            with self._lock:
                self._counts["written"] += len(lines)
        except Exception:
            with self._lock:
                self._counts["write_errors"] += 1

    def _save_counters(self):
        """Small sidecar of per-run counters (outside the record budget; one entry per run)."""
        if self.path is None:
            return
        side = str(self.path) + ".runs.json"
        try:
            try:
                with open(side) as f:
                    runs = json.load(f)
            except (OSError, ValueError):
                runs = {}
            st = self.stats()
            runs[self.run_id] = {k: st[k] for k in ("emitted", "written", "dropped_queue", "dropped_cap", "write_errors",
                                                    "counter_errors", "records_complete", "run_bytes",
                                                    "session_start_bytes", "preexisting_over_cap")}
            runs[self.run_id]["updated_mono_ns"] = self.mono()
            tmp = side + ".tmp"
            with open(tmp, "w") as f:
                json.dump(runs, f, indent=1)
            os.replace(tmp, side)
        except Exception:
            with self._lock:
                self._counts["counter_errors"] += 1

    def _run(self):
        while not self._stop.wait(0.5):
            self.drain()
        self.drain()

    def close(self):
        """Orderly shutdown: flush the queue and persist final counters."""
        if not self.enabled:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self.drain()
        self._save_counters()


def from_cfg(cfg, session=None):
    """Disabled unless cfg.timing_trace_enabled (QTN_TIMING_TRACE_ENABLED=1)."""
    if not getattr(cfg, "timing_trace_enabled", False):
        return TimingTrace(enabled=False)
    d = getattr(cfg, "data_dir", None)
    from pathlib import Path
    path = Path(d or ".") / "timing_trace" / ("timing_trace_%s.jsonl" % (session or "session"))
    return TimingTrace(enabled=True, path=path, max_bytes=getattr(cfg, "timing_trace_max_bytes", 50_000_000))
