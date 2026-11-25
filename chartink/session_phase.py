"""Dated, instrument-aware trading phase for BRIDGE-CHRONO-V1 (Astra implementation review R1, 18 Nov 2026).

No new schedule is defined here. The phase comes from the repository's own dated schedule, QuantTrade Next
`qtn/session.py` (CAS_SCHEDULE: continuous to 15:15 for auction-eligible stocks from 2026-08-03; continuous to 15:30
with a 15:30-15:40 auction from 2026-12-07). Eligibility comes from Native's per-session frozen snapshot
`data/session_eligibility/<date>.json` (derived from that day's instrument master, with its sha256). Both are read-only:
this module never builds or writes an eligibility file.

UNKNOWN eligibility (no snapshot for the date, no instrument key) is treated as auction-eligible - the conservative
choice used by Native - and is reported explicitly. If the schedule itself cannot be loaded, every phase is
UNAVAILABLE and callers refuse the price. Weekends are NON_SESSION. Each answer carries the identity of its sources.
"""
import hashlib
import importlib
import importlib.util
import json
import os
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONTINUOUS = "CONTINUOUS"


def _find_native_root():
    env = os.environ.get("QTN_APP_ROOT")
    if env and (Path(env) / "qtn" / "session.py").exists():
        return Path(env)
    for p in [HERE, *HERE.parents]:
        cand = p / "quanttrade_next"
        if (cand / "qtn" / "session.py").exists():
            return cand
    return None


class PhaseSource:
    def __init__(self, native_root=None, data_dir=None):
        self.native_root = Path(native_root) if native_root else _find_native_root()
        self.data_dir = Path(data_dir) if data_dir else (self.native_root / "data" if self.native_root else None)
        self.session = None
        self.error = None
        self.schedule_sha256 = None
        self._elig = {}
        if self.native_root is None:
            self.error = "NATIVE SCHEDULE NOT FOUND"
            return
        src = self.native_root / "qtn" / "session.py"
        try:
            self.schedule_sha256 = hashlib.sha256(src.read_bytes()).hexdigest()
            # Private package name: never collides with (or reuses) another `qtn` already imported in this process.
            pkg_dir = self.native_root / "qtn"
            name = "_ck_native_schedule_" + hashlib.sha256(str(pkg_dir.resolve()).encode()).hexdigest()[:12]
            if name not in sys.modules:
                spec = importlib.util.spec_from_file_location(name, pkg_dir / "__init__.py",
                                                              submodule_search_locations=[str(pkg_dir)])
                mod = importlib.util.module_from_spec(spec)
                sys.modules[name] = mod
                spec.loader.exec_module(mod)
            self.session = importlib.import_module(name + ".session")
            if Path(self.session.__file__).resolve() != src.resolve():
                raise ImportError("schedule resolved to %s" % self.session.__file__)
        except Exception as e:  # never raise into the strategy loop: phase becomes UNAVAILABLE (refuse, visibly)
            self.session = None
            self.error = "SCHEDULE LOAD FAILED: %s" % str(e)[:120]

    def _eligibility_file(self, day):
        """Validated, read-only dated snapshot: {"keys", "as_of", ...} or {"error": why}. Any missing, unreadable or
        malformed snapshot is an error -> eligibility UNKNOWN (conservative), never False and never an exception."""
        if day in self._elig:
            return self._elig[day]
        out = {"error": "no snapshot for %s" % day}
        f = self.data_dir / "session_eligibility" / ("%s.json" % day) if self.data_dir else None
        if f is not None and f.exists():
            try:
                raw = f.read_bytes()
                d = json.loads(raw)
            except (OSError, ValueError, UnicodeDecodeError) as e:
                out = {"error": "snapshot unreadable: %s" % str(e)[:80], "file": str(f)}
            else:
                why = _invalid_snapshot(d, day)
                out = ({"error": "invalid snapshot: " + why, "file": str(f)} if why else
                       {"keys": frozenset(d["keys"]), "as_of": day, "master_sha256": d["sha256"], "source": d["source"],
                        "file": str(f), "file_sha256": hashlib.sha256(raw).hexdigest()})
        self._elig[day] = out
        return out

    def phase(self, key, t):
        """(phase or None, identity). None means the schedule is unavailable: refuse."""
        ist = None
        ident = {"schedule": "qtn/session.py CAS_SCHEDULE", "schedule_sha256": self.schedule_sha256}
        if self.session is None:
            ident.update(error=self.error)
            return None, ident
        from zoneinfo import ZoneInfo
        ist = t.astimezone(ZoneInfo("Asia/Kolkata"))
        day = ist.date().isoformat()
        e = self._eligibility_file(day)
        ok = "error" not in e
        elig = None if (not ok or not key) else (key in e["keys"])
        ident.update(instrument_key=key, eligibility="UNKNOWN" if elig is None else elig,
                     eligibility_as_of=e["as_of"] if ok else None, eligibility_master_sha256=e["master_sha256"] if ok else None,
                     eligibility_file_sha256=e["file_sha256"] if ok else None,
                     cas_schedule_in_force=[list(x) for x in (self.session.cas_boundaries(ist.date()) or [])])
        if ist.weekday() >= 5:
            return "NON_SESSION", ident
        ph = self.session.phase(ist, elig)
        if not ok:
            ident["eligibility_error"] = e["error"]
        elif not key:
            ident["eligibility_error"] = "no instrument key"
        if elig is None:
            ident["unknown_treated_as"] = "AUCTION_ELIGIBLE (conservative)"
        return ph, ident


def _invalid_snapshot(d, day):
    """None if `d` is a valid frozen eligibility snapshot for `day` (Native data/session_eligibility schema), else why."""
    if not isinstance(d, dict):
        return "top-level is %s, not an object" % type(d).__name__
    if not isinstance(d.get("as_of"), str) or d["as_of"] != day:
        return "as_of %r does not match %s" % (d.get("as_of"), day)
    keys = d.get("keys")
    if not isinstance(keys, list) or not keys:
        return "keys must be a non-empty list (got %s)" % type(keys).__name__
    if not all(isinstance(k, str) and k for k in keys):
        return "keys must all be non-empty strings"
    for f in ("sha256", "source"):
        if not isinstance(d.get(f), str) or not d[f]:
            return "provenance field %s missing or invalid" % f
    return None


_SOURCE = None


def source():
    global _SOURCE
    if _SOURCE is None:
        _SOURCE = PhaseSource()
    return _SOURCE


def set_source(src):
    """Tests / explicit wiring only."""
    global _SOURCE
    _SOURCE = src


def check(key, t, observed_utc=None, src=None):
    """(ok, phase, identity, reason). ok only for CONTINUOUS on the capture's own session date."""
    ph, ident = (src or source()).phase(key, t)
    return evaluate(ph, ident, t, observed_utc)


def evaluate(ph, ident, t, observed_utc=None):
    if ph is None:
        return False, None, ident, "PHASE SOURCE UNAVAILABLE (" + str(ident.get("error")) + ")"
    if observed_utc is not None:
        from zoneinfo import ZoneInfo
        z = ZoneInfo("Asia/Kolkata")
        if t.astimezone(z).date() != datetime.fromisoformat(observed_utc).astimezone(z).date():
            return False, ph, ident, "OUTSIDE CONTINUOUS SESSION (different session date)"
    if ph != CONTINUOUS:
        why = "OUTSIDE CONTINUOUS SESSION (%s" % ph
        if ident.get("eligibility") == "UNKNOWN":
            why += "; eligibility UNKNOWN treated as auction-eligible"
        return False, ph, ident, why + ")"
    return True, ph, ident, None
