#!/usr/bin/env python3
"""Read-only EOD evidence helpers (research only; never writes a ledger, never changes a rule).

Written for the 2026-10-26 independent review after two comparison errors: re-entry episodes were paired with the
original Main trade (171 "pairs"), and unresolved marks were mixed into booked results. Every function takes plain
records and returns plain dicts so the same code backs the tests and the daily scorecard.

* match_original_entries: one-to-one on (session, symbol, side, entry_time, entry_price). Tolerance is ZERO: derived
  ledgers price their entry from the same post-qualification tick, so any difference means a different entry (a
  different cohort), not rounding. Re-entry episodes (episode > 1) are never paired; unresolved records are listed.
* realised_stats: closed (frozen) records only; unresolved counted separately, never as wins.
* membership_coverage: process continuity (timestamps) is reported apart from stock membership (truncated lists).
* source_entry: a call's entry is its own ledger's timestamp and price; an earlier sighting from another source is
  reported as a sighting only, and a return since discovery needs a same-source price at discovery.
"""
from __future__ import annotations

import statistics
from collections import Counter
from datetime import timedelta


def _closed(p):
    return bool(p.get("return_frozen")) and p.get("booked_pct") is not None


def realised_stats(positions):
    closed = [p for p in positions if _closed(p)]
    r = [p["booked_pct"] for p in closed]
    return {"n": len(positions), "closed": len(closed), "unresolved": len(positions) - len(closed),
            "wins": sum(v > 0 for v in r), "losses": sum(v < 0 for v in r), "flat": sum(v == 0 for v in r),
            "booked_mean_pct": statistics.mean(r) if r else None}


def match_original_entries(main, challenger):
    key = lambda p: (p["session_date"], p["symbol"], p["side"], p["entry_time"], p["entry_price"])
    pool = {}
    for m in main:
        pool.setdefault(key(m), []).append(m)
    pairs, unmatched_ch, reentries, unresolved, qty_mismatch = [], [], [], [], []
    used = set()
    for c in sorted(challenger, key=lambda p: (p["session_date"], p["entry_time"], p["symbol"])):
        if c.get("episode", 1) > 1:
            reentries.append(c)
            continue
        m = next((x for x in pool.get(key(c), []) if id(x) not in used), None)
        if m is None:
            unmatched_ch.append(c)
            continue
        used.add(id(m))
        if not (_closed(m) and _closed(c)):
            unresolved.append((m, c))
            continue
        if m.get("quantity") != c.get("quantity"):
            qty_mismatch.append((m, c))
        pairs.append((m, c))
    d = [c["booked_pct"] - m["booked_pct"] for m, c in pairs]
    by_day = {}
    for (m, c), v in zip(pairs, d):
        by_day.setdefault(m["session_date"], []).append(v)
    return {"pairs": pairs, "n": len(pairs), "mean_diff_pp": statistics.mean(d) if d else None,
            "better": sum(v > 0 for v in d), "worse": sum(v < 0 for v in d), "equal": sum(v == 0 for v in d),
            "by_session": {k: (len(v), statistics.mean(v)) for k, v in sorted(by_day.items())},
            "unmatched_main": [m for m in main if id(m) not in used], "unmatched_challenger": unmatched_ch,
            "reentry_episodes": reentries, "unresolved_pairs": unresolved, "quantity_mismatch": qty_mismatch}


def membership_coverage(alerts, session_start, session_end, max_gap_min=5):
    """alerts: [{"name", "at": datetime, "count": int, "listed": int}]. Continuity = no gap > max_gap_min between
    consecutive firing timestamps (and from the open / to the close); membership is complete only if no list was
    truncated (count > listed): a symbol absent from a truncated list is UNKNOWN, not negative."""
    ts = sorted({a["at"] for a in alerts})
    edges = [session_start] + ts + [session_end]
    gaps = [(a, b) for a, b in zip(edges, edges[1:]) if b - a > timedelta(minutes=max_gap_min)]
    trunc = [a for a in alerts if a["count"] > a["listed"]]
    return {"firings": len(alerts), "timestamps": len(ts), "process_continuity_complete": not gaps, "gaps": gaps,
            "truncated": len(trunc), "truncated_by_name": dict(Counter(a["name"] for a in trunc)),
            "membership_complete": not trunc}


def source_entry(position, sightings, same_source_price_at=None):
    """position: {"source", "entry_time", "entry_price"}; sightings: [{"source", "time"}]. Never moves the entry
    earlier and never pairs one source's time with another source's price."""
    first = min(sightings, key=lambda s: s["time"]) if sightings else None
    out = {"entry_source": position["source"], "entry_time": position["entry_time"],
           "entry_price": position["entry_price"], "first_sighting": first, "discovery_to_entry_pct": "UNKNOWN"}
    if first and first["source"] == position["source"] and same_source_price_at:
        out["discovery_to_entry_pct"] = 100 * (position["entry_price"] / same_source_price_at - 1)
    return out
