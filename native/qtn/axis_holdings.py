"""Axis holdings bridge (review only): the Axis Direct portfolio page that the Chartink app already captures from
the user's own signed-in Chrome -> Native's dated holdings snapshot data/portfolio/holdings_<YYYY-MM-DD>.csv.

Native has no Axis API (Upstox cannot read an Axis account), so this is still a SNAPSHOT, never live
reconciliation. A capture is written only when it is complete and self-consistent:
  * the page's own "Stocks (N)" count equals the parsed rows (no silent truncation),
  * the rows' Invested Value sum equals the page's own "Invested" total within Rs 1, and each row's quantity x
    displayed average agrees with its Invested Value within the 2-decimal display rounding (no shifted columns),
  * the capture is recent (default 18 h) and has at least one holding.
Otherwise nothing is written and the previous snapshot stays in use. No order, login or credential path.
"""
from __future__ import annotations

import csv
import fcntl
import hashlib
import io
import json
import math
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
NUM = re.compile(r"[+-]?₹?[\d,]+(?:\.\d+)?")
PCT = re.compile(r"\([+-]?[\d.,]+%\)")
SYMBOL = re.compile(r"[A-Z0-9&-]{1,30}")
MAX_AGE_H = 18


def num(s):
    return float(s.replace("₹", "").replace(",", "").replace("+", ""))


def parse(body_text):
    lines = [l.strip() for l in (body_text or "").splitlines() if l.strip()]
    out = {"rows": [], "expected": None, "invested_total": None}
    for l in lines:
        m = re.fullmatch(r"Stocks \((\d+)\)", l)
        if m:
            out["expected"] = int(m.group(1))
            break
    if "Invested" in lines:
        i = lines.index("Invested")
        if i + 1 < len(lines) and NUM.fullmatch(lines[i + 1]):
            out["invested_total"] = num(lines[i + 1])
    try:
        pos = lines.index("Scrip Name") + 8
    except ValueError:
        return out
    skipped = 0
    while pos + 9 < len(lines) and skipped <= 3:
        sym, ltp, qty, avg, inv, cur, ov, ovp, td, tdp = lines[pos:pos + 10]
        ok = (SYMBOL.fullmatch(sym) and all(NUM.fullmatch(x) for x in (ltp, qty, avg, inv, cur, ov, td))
              and PCT.fullmatch(ovp) and PCT.fullmatch(tdp) and num(qty) > 0 and float(num(qty)).is_integer())
        if not ok:
            # a badge such as "Recommendation" between rows: skip it, but never more than a few lines in a row
            pos += 1
            skipped += 1
            continue
        skipped = 0
        q, invested = int(num(qty)), num(inv)
        # Axis displays the average rounded to 2 decimals; invested / quantity is the broker's exact average,
        # so Native's P/L then matches Axis's own Overall P&L instead of drifting by the rounding.
        out["rows"].append({"symbol": sym, "quantity": q, "displayed_average": num(avg),
                            "average_price": round(invested / q, 4), "invested_value": invested, "broker_ltp": num(ltp)})
        pos += 10
    return out


def _pos(x):
    return isinstance(x, (int, float)) and math.isfinite(x) and x > 0


def validate(h, captured_at, now=None, max_age_h=MAX_AGE_H):
    now = now or datetime.now(timezone.utc)
    problems = []
    if not _pos(max_age_h):
        return ["max age must be a finite positive number of hours"]
    seen = set()
    for r in h["rows"]:
        if r["symbol"] in seen:
            problems.append("duplicate holding row %s (ambiguous)" % r["symbol"])
        seen.add(r["symbol"])
        for k in ("quantity", "displayed_average", "average_price", "invested_value"):
            if not _pos(r.get(k)):
                problems.append("%s: %s must be finite and positive (got %r)" % (r["symbol"], k, r.get(k)))
    if h["invested_total"] is not None and not _pos(h["invested_total"]):
        problems.append("page 'Invested' total must be finite and positive")
    if not h["rows"]:
        problems.append("no holdings parsed (not the portfolio page, signed out, or empty portfolio)")
    if h["expected"] is None:
        problems.append("page count 'Stocks (N)' not found")
    elif h["expected"] != len(h["rows"]):
        problems.append("parsed %d rows, expected %d from the page count" % (len(h["rows"]), h["expected"]))
    if h["invested_total"] is None:
        problems.append("page 'Invested' total not found")
    elif h["rows"]:
        total = sum(r["invested_value"] for r in h["rows"])
        if abs(total - h["invested_total"]) > 1.0:
            problems.append("row invested values sum to %.2f but page invested = %.2f" % (total, h["invested_total"]))
    for r in h["rows"]:
        if abs(r["quantity"] * r["displayed_average"] - r["invested_value"]) > r["quantity"] * 0.005 + 1.0:
            problems.append("%s: quantity x displayed average does not match its invested value" % r["symbol"])
    if captured_at.tzinfo is None:
        problems.append("capture time has no timezone")
    elif now - captured_at > timedelta(hours=max_age_h):
        problems.append("capture is too old (%s); open the Axis portfolio page in the capture Chrome" % captured_at.isoformat())
    elif captured_at > now + timedelta(minutes=5):
        problems.append("capture time is in the future")
    return problems


def _write_fd(fd, data: bytes):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]
    os.fsync(fd)


def _exclusive(base: Path, suffix: str, data: bytes) -> Path:
    """Create a NEW file base[-n]+suffix (O_EXCL): an existing history/provenance file is never overwritten."""
    n = 1
    while True:
        path = Path("%s%s%s" % (base, "" if n == 1 else "-%d" % n, suffix))
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            n += 1
            continue
        try:
            _write_fd(fd, data)
        except BaseException:
            os.close(fd)
            path.unlink(missing_ok=True)
            raise
        os.close(fd)
        return path


def _has_provenance(hist: Path, day: str, sha12: str) -> bool:
    for f in hist.glob("holdings_%s.*.provenance.json" % day):
        try:
            if json.loads(f.read_text()).get("sha256_12") == sha12:
                return True
        except (OSError, ValueError):
            continue
    return False


def write(h, captured_at, folder: Path, source: str):
    """Write holdings_<capture IST date>.csv without ever losing the active snapshot, an earlier version, or the
    active snapshot's provenance.

    Order (serialised by a lock file): new content to a unique temp file -> the current active file COPIED (not
    moved) to a uniquely named history file -> provenance record for the NEW content written (prepared) -> atomic
    os.replace(temp, active). Any failure before the replace leaves the active file untouched and removes only the
    temp file, so a published snapshot always has a matching provenance record (a prepared record whose content never
    became active is harmless: publication is decided by the active file's hash).
    Same-content retry verifies that a record matching the active file exists and, if missing (e.g. a snapshot
    published by an older tool), writes one explicitly marked as a repair."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    hist = folder / "history"
    hist.mkdir(exist_ok=True)
    day = captured_at.astimezone(IST).date().isoformat()
    stamp = captured_at.astimezone(IST).strftime("%H%M%S")
    target = folder / ("holdings_%s.csv" % day)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["symbol", "quantity", "average_price"])
    for r in sorted(h["rows"], key=lambda r: r["symbol"]):
        w.writerow([r["symbol"], r["quantity"], ("%.4f" % r["average_price"]).rstrip("0").rstrip(".")])
    content = buf.getvalue().encode("utf-8")
    sha = lambda b: hashlib.sha256(b).hexdigest()[:12]
    new_sha = sha(content)

    def record(**extra):
        return json.dumps(dict({
            "source": source, "captured_at_utc": captured_at.astimezone(timezone.utc).isoformat(),
            "written_file": target.name, "sha256_12": new_sha,
            "page_count": h["expected"], "page_invested": h["invested_total"],
            "average_basis": "average_price = row invested value / quantity (4 dp); a derived snapshot cost basis, "
                             "not lot-level tax basis or fees",
            "rows": [{k: r[k] for k in ("symbol", "quantity", "displayed_average", "average_price", "invested_value")}
                     for r in h["rows"]],
            "note": "Axis portfolio page snapshot via the Chartink capture Chrome; not live reconciliation"},
            **extra), indent=1).encode("utf-8")
    prov_base = hist / ("holdings_%s.%s-%s" % (day, stamp, new_sha))
    with open(folder / ".holdings.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = target.read_bytes() if target.exists() else None
        if old == content:
            if _has_provenance(hist, day, new_sha):
                return {"status": "UNCHANGED", "path": target, "rows": len(h["rows"]), "provenance": None}
            prov = _exclusive(prov_base, ".provenance.json", record(
                repaired=True, repaired_at_utc=datetime.now(timezone.utc).isoformat(),
                repair_note="Provenance repaired on a same-content retry; capture time/source above are from the "
                            "capture used for this repair, not the original publication, whose record was missing."))
            return {"status": "UNCHANGED_PROVENANCE_REPAIRED", "path": target, "rows": len(h["rows"]), "provenance": prov}
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".holdings_%s." % day, suffix=".tmp")
        try:
            try:
                _write_fd(fd, content)
            finally:
                os.close(fd)
            if old is not None:
                _exclusive(hist / ("holdings_%s.replaced-%s-%s" % (day, stamp, sha(old))), ".csv", old)
            prov = _exclusive(prov_base, ".provenance.json", record(
                replaced_previous=old is not None, repaired=False,
                publication="prepared before the atomic replace; published iff the active file hash equals sha256_12"))
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return {"status": "UPDATED" if old is not None else "CREATED", "path": target, "rows": len(h["rows"]),
            "provenance": prov}
