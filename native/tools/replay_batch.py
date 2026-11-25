#!/usr/bin/env python3
"""Run tools/session_replay.py over several sessions with bounded concurrency and resource logging (RESEARCH ONLY).

Defaults are conservative for a shared 16 GB laptop that also runs Chrome and both apps:
  * --workers 1 (default). 2 is allowed. More than 2 is refused unless --allow-workers-above-2 is passed, which should
    only be done after a measured 2-worker benchmark (docs/research/2026-10-22/REPLAY_RESOURCE_PLAN.md).
  * Admission guard: a new worker starts only if system free+inactive memory >= --min-free-mb AND swap used <=
    --max-swap-mb AND both were actually measured. Otherwise it waits, printing and logging the reason
    (LOW_MEMORY / HIGH_SWAP / MEMORY_MEASUREMENT_UNAVAILABLE). There is no bypass. After --admission-timeout-s of
    continuous waiting the batch stops launching, marks the remaining sessions NOT_STARTED and exits 3. Running
    workers are never killed by this tool.
  * Skip-completed (NOT checkpoint recovery): a session whose finished, validated output has the same code/rules/window
    identity is skipped. A worker that dies mid-session restarts that session from 09:15; the 15-minute progress
    files are observability only and cannot resume a session.
  * Completion is reported per session from the worker's exit code AND a validated output file (parses, identity
    matches, full window unless --until): COMPLETE / FAILED(rc) / INVALID_OUTPUT(reason) / NOT_STARTED.
  * Aggregate log <out>/batch_resources.jsonl every --sample-s: per-worker RSS/CPU% plus system memory and swap.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def system_memory():
    """{free_mb, inactive_mb, swap_used_mb} on macOS (vm_stat / sysctl); None values elsewhere."""
    out = {"free_mb": None, "inactive_mb": None, "swap_used_mb": None}
    try:
        vm = subprocess.check_output(["vm_stat"], text=True)
        page = int(re.search(r"page size of (\d+)", vm).group(1))
        pages = {k.strip(): int(v.strip().rstrip(".")) for k, v in re.findall(r"^([^:\n]+):\s+(\d+)\.?$", vm, re.M)}
        out["free_mb"] = round((pages.get("Pages free", 0) + pages.get("Pages speculative", 0)) * page / 2 ** 20)
        out["inactive_mb"] = round(pages.get("Pages inactive", 0) * page / 2 ** 20)
        sw = subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True)
        out["swap_used_mb"] = float(re.search(r"used = ([\d.]+)M", sw).group(1))
    except Exception:
        pass
    return out


def proc_stats(pids):
    if not pids:
        return {}
    try:
        txt = subprocess.check_output(["ps", "-o", "pid=,rss=,%cpu=", "-p", ",".join(str(p) for p in pids)], text=True)
    except subprocess.CalledProcessError:
        return {}
    res = {}
    for line in txt.strip().splitlines():
        pid, rss, cpu = line.split()
        res[int(pid)] = {"rss_mb": round(int(rss) / 1024, 1), "cpu_pct": float(cpu)}
    return res


def admission(mem, min_free_mb, max_swap_mb):
    """(ok, reason). Unmeasured memory or swap is a wait, never a pass."""
    if mem.get("free_mb") is None or mem.get("inactive_mb") is None or mem.get("swap_used_mb") is None:
        return False, "MEMORY_MEASUREMENT_UNAVAILABLE"
    avail = mem["free_mb"] + mem["inactive_mb"]
    if avail < min_free_mb:
        return False, "LOW_MEMORY free+inactive=%d MB < %d MB" % (avail, min_free_mb)
    if mem["swap_used_mb"] > max_swap_mb:
        return False, "HIGH_SWAP used=%.0f MB > %d MB" % (mem["swap_used_mb"], max_swap_mb)
    return True, "OK free+inactive=%d MB swap=%.0f MB" % (avail, mem["swap_used_mb"])


def validate_output(out: Path, session: str, rules, until):
    """(status, detail) for a finished worker's output file."""
    spec = importlib.util.spec_from_file_location("session_replay", ROOT / "tools" / "session_replay.py")
    sr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sr)
    jp = out / ("replay_%s%s.json" % (session, "_until%s" % until.replace(":", "") if until else ""))
    if not jp.exists():
        return "INVALID_OUTPUT", "missing %s" % jp.name
    try:
        d = json.loads(jp.read_text())
    except ValueError as e:
        return "INVALID_OUTPUT", "unparseable: %s" % e
    if d.get("identity") != sr.identity(rules, 5, until):
        return "INVALID_OUTPUT", "identity mismatch (code/rules/window changed?)"
    if d.get("session") != session or d.get("partial_until") != until:
        return "INVALID_OUTPUT", "session/window mismatch"
    if len(d.get("rulesets", [])) != len(rules):
        return "INVALID_OUTPUT", "expected %d rulesets, got %d" % (len(rules), len(d.get("rulesets", [])))
    return "COMPLETE", jp.name


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sessions", nargs="+", required=True)
    ap.add_argument("--rules", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--allow-workers-above-2", action="store_true")
    ap.add_argument("--min-free-mb", type=int, default=1500, help="free+inactive memory required to start a worker")
    ap.add_argument("--max-swap-mb", type=int, default=2500, help="do not start a worker above this swap use")
    ap.add_argument("--sample-s", type=float, default=15.0)
    ap.add_argument("--admission-timeout-s", type=float, default=1800.0,
                    help="stop launching after this long continuously waiting for admission (no bypass)")
    ap.add_argument("--until")
    ap.add_argument("--no-persist-candles", action="store_true")
    a = ap.parse_args(argv)
    if a.workers > 2 and not a.allow_workers_above_2:
        sys.exit("refusing --workers %d: benchmark 2 workers first, then pass --allow-workers-above-2" % a.workers)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    log = out / "batch_resources.jsonl"
    queue, running, done = list(a.sessions), {}, []
    t0 = time.time()
    last_sample = 0.0
    wait_since, last_reason = None, None

    def write(rec):
        with open(log, "a") as f:
            f.write(json.dumps(rec) + "\n")

    write({"event": "batch_start", "workers": a.workers, "sessions": a.sessions, "system": system_memory()})
    while queue or running:
        for s, p in list(running.items()):
            if p.poll() is not None:
                if p.returncode == 0:
                    status, detail = validate_output(out, s, a.rules, a.until)
                else:
                    status, detail = "FAILED(rc=%d)" % p.returncode, "see log_%s.txt" % s
                done.append({"session": s, "returncode": p.returncode, "status": status, "detail": detail,
                             "wall_s": round(time.time() - p._t0, 1)})
                write({"event": "worker_end", **done[-1]})
                print("worker_end %s %s %s" % (s, status, detail), flush=True)
                del running[s]
        if queue and len(running) < a.workers:
            mem = system_memory()
            ok, reason = admission(mem, a.min_free_mb, a.max_swap_mb)
            if not ok:
                wait_since = wait_since or time.time()
                if reason != last_reason:
                    print("admission_wait: %s" % reason, flush=True)
                    last_reason = reason
                if time.time() - wait_since >= a.admission_timeout_s:
                    for s in queue:
                        done.append({"session": s, "returncode": None, "status": "NOT_STARTED",
                                     "detail": "admission timeout after %.0f s: %s" % (a.admission_timeout_s, reason)})
                    write({"event": "admission_timeout", "reason": reason, "not_started": queue})
                    print("admission_timeout: %s; not started: %s" % (reason, queue), flush=True)
                    queue = []
            else:
                wait_since, last_reason = None, None
            if ok:
                s = queue.pop(0)
                cmd = [sys.executable, str(ROOT / "tools" / "session_replay.py"), "--session", s, "--out", str(out),
                       "--sample-s", str(a.sample_s), "--rules", *a.rules]
                if a.until:
                    cmd += ["--until", a.until]
                if a.no_persist_candles:
                    cmd += ["--no-persist-candles"]
                p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=open(out / ("log_%s.txt" % s), "a"), stderr=subprocess.STDOUT)
                p._t0 = time.time()
                running[s] = p
                write({"event": "worker_start", "session": s, "pid": p.pid, "system": mem})
            elif queue and time.time() - last_sample >= a.sample_s:
                write({"event": "admission_wait", "reason": reason, "system": mem})
        if time.time() - last_sample >= a.sample_s:
            st = proc_stats([p.pid for p in running.values()])
            write({"t_wall_s": round(time.time() - t0, 1), "workers": {s: st.get(p.pid) for s, p in running.items()},
                   "aggregate_rss_mb": round(sum(v["rss_mb"] for v in st.values()), 1),
                   "aggregate_cpu_pct": round(sum(v["cpu_pct"] for v in st.values()), 1), "system": system_memory()})
            last_sample = time.time()
        time.sleep(1)
    write({"event": "batch_end", "wall_s": round(time.time() - t0, 1), "done": done})
    print(json.dumps(done))
    if any(d["status"] == "NOT_STARTED" for d in done):
        sys.exit(3)
    if any(d["status"] != "COMPLETE" for d in done):
        sys.exit(2)


if __name__ == "__main__":
    main()
