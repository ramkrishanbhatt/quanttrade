"""NSE cash-equity trading phases per instrument and date (PAPER pricing guard; no broker logic).

Closing auction session (CAS) for cash stocks with derivatives — NSE press release, 3 Aug 2026:
  continuous trading ends 15:15; transition 15:15-15:20; order collection to a random closure between 15:28 and
  15:30; then matching; session ends 15:35. Stop-loss orders are not permitted in CAS.
Revision (SEBI circular of 15 Oct 2026, secondary sources; verify against the NSE circular): from 7 Dec 2026
  continuous trading to 15:30 and CAS 15:30-15:40. Its sub-phase timings are not verified here, so the whole
  window is CAS_UNVERIFIED_SUBPHASE.
Stocks without derivatives keep continuous trading to 15:30.

Eligibility comes from a dated instrument list (the broker instrument master saved that day, with its sha256), never
from missing bars. A snapshot is valid for its own date only; any other date is UNKNOWN, which callers treat as
auction-eligible (the conservative choice) and must report.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from .timeutil import to_ist

PRE_OPEN = "PRE_OPEN"
CONTINUOUS = "CONTINUOUS"
CAS_TRANSITION = "CAS_TRANSITION"
CAS_ORDER_COLLECTION = "CAS_ORDER_COLLECTION"
CAS_RANDOM_CLOSURE = "CAS_RANDOM_CLOSURE"
CAS_MATCHING = "CAS_MATCHING"
CAS_UNVERIFIED_SUBPHASE = "CAS_UNVERIFIED_SUBPHASE"
POST_CLOSE = "POST_CLOSE"

OPEN, CASH_CLOSE = "09:15", "15:30"
# A master with fewer stock-future underlyings is treated as incomplete (UNKNOWN), never as "no auction for any stock".
# 224 on 4 Nov 2026; NSE's stock-derivatives list has been ~180-230 names.
MIN_FUT_UNDERLYINGS = 150
# effective date -> ordered (start HH:MM, phase) boundaries for auction-eligible stocks, ending in POST_CLOSE
CAS_SCHEDULE = [
    ("2026-08-03", [("15:15", CAS_TRANSITION), ("15:20", CAS_ORDER_COLLECTION), ("15:28", CAS_RANDOM_CLOSURE),
                    ("15:30", CAS_MATCHING), ("15:35", POST_CLOSE)]),
    ("2026-12-07", [("15:30", CAS_UNVERIFIED_SUBPHASE), ("15:40", POST_CLOSE)]),
]


def cas_boundaries(d: date):
    """The auction schedule in force on date d (never applied before its effective date), or None."""
    cur = None
    for start, b in CAS_SCHEDULE:
        if d.isoformat() >= start:
            cur = b
    return cur


def phase(t: datetime, eligible) -> str:
    """Trading phase of an instrument at instant t. eligible: True / False / None (UNKNOWN -> treated as True)."""
    t = to_ist(t)
    hm = t.strftime("%H:%M")
    if hm < OPEN:
        return PRE_OPEN
    b = cas_boundaries(t.date()) if eligible is not False else None
    if not b:
        return CONTINUOUS if hm < CASH_CLOSE else POST_CLOSE
    if hm < b[0][0]:
        return CONTINUOUS
    cur = b[0][1]
    for start, ph in b:
        if hm >= start:
            cur = ph
    return cur


def continuous_end(d: date, eligible) -> str:
    """HH:MM at which continuous trading ends for this instrument on date d."""
    b = cas_boundaries(d) if eligible is not False else None
    return b[0][0] if b else CASH_CLOSE


@dataclass(frozen=True)
class Eligibility:
    as_of: date
    keys: frozenset
    source: str
    sha256: str

    def __init__(self, as_of, keys, source, sha256):
        object.__setattr__(self, "as_of", as_of)
        object.__setattr__(self, "keys", frozenset(keys))
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "sha256", sha256)

    @classmethod
    def from_instrument_master(cls, records, as_of, source, sha256):
        """Cash instruments that underlie an NSE stock future in the broker instrument master."""
        return cls(as_of, {r["underlying_key"] for r in records if r.get("segment") == "NSE_FO"
                           and r.get("instrument_type") == "FUT" and r.get("underlying_key")}, source, sha256)


class SessionCalendar:
    def __init__(self, eligibility: Eligibility | None):
        self.elig = eligibility

    def eligibility(self, key, d: date):
        """True / False when a snapshot for date d exists, else None (UNKNOWN)."""
        if self.elig is None or self.elig.as_of != d:
            return None
        return key in self.elig.keys

    def phase(self, key, t: datetime):
        return phase(t, self.eligibility(key, to_ist(t).date()))

    def describe(self):
        e = self.elig
        return {"eligibility_as_of": e.as_of.isoformat() if e else None, "eligible_keys": len(e.keys) if e else 0,
                "source": e.source if e else None, "sha256": e.sha256 if e else None,
                "schedule": [[d, [list(x) for x in b]] for d, b in CAS_SCHEDULE]}


def load_dated_eligibility(data_dir, session: date):
    """Eligibility for `session`, frozen once per session in data/session_eligibility/<date>.json with the source
    sha256, so a later replacement of the mutable instrument master is never substituted. Built only from a master
    saved on that date (IST), with a valid schema and at least MIN_FUT_UNDERLYINGS stock-future underlyings;
    otherwise None = UNKNOWN (callers apply the conservative pre-auction deadline)."""
    import hashlib
    import json
    import os
    from pathlib import Path
    from .timeutil import IST
    frozen = Path(data_dir) / "session_eligibility" / ("%s.json" % session.isoformat())
    if frozen.exists():
        f = json.loads(frozen.read_text())
        return Eligibility(date.fromisoformat(f["as_of"]), f["keys"], f["source"], f["sha256"])
    src = Path(data_dir) / "instruments_NSE.json"
    if not src.exists():
        return None
    saved = datetime.fromtimestamp(os.path.getmtime(src), IST)
    if saved.date() != session:
        return None
    raw = src.read_bytes()
    try:
        records = json.loads(raw)
        if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
            return None                                   # schema invalid: UNKNOWN
        e = Eligibility.from_instrument_master(records, session, str(src), hashlib.sha256(raw).hexdigest())
    except (ValueError, TypeError):
        return None
    if len(e.keys) < MIN_FUT_UNDERLYINGS:
        return None                                       # incomplete derivatives universe: UNKNOWN
    frozen.parent.mkdir(parents=True, exist_ok=True)
    frozen.write_text(json.dumps({"as_of": session.isoformat(), "source": e.source, "sha256": e.sha256,
                                  "source_saved_ist": saved.isoformat(timespec="seconds"),
                                  "provenance": "file mtime on the session date; the download itself is not logged, "
                                                "so this is dated-file provenance, not proof of a fresh full fetch",
                                  "n_underlyings": len(e.keys), "min_required": MIN_FUT_UNDERLYINGS,
                                  "derivation": "underlying_key of NSE_FO FUT records", "keys": sorted(e.keys)},
                                 indent=1))
    return e
