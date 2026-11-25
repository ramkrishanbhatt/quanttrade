"""Upstox News API collector — CONTEXT ONLY, never a rule input.

Verified (docs page fetched 2026-10-16): GET https://api.upstox.com/v2/news?category=instrument_keys&instrument_keys=
a,b (max 30 keys)&page_number&page_size. Response: data{instrument_key: [ {heading, summary, thumbnail, article_link,
published_time (epoch ms)} ]}. The page documents NO publisher/source field, NO sentiment, NO rate limit and NO
entitlement statement, so:
  * sentiment is always UNKNOWN (no invented score; no keyword classifier),
  * `source` is recorded as "Upstox News API" + the article link's host,
  * items are keyed by the stable instrument_key the API returned them under,
  * every item stores published_time and receipt time; an item published after an entry is flagged and can never be
    shown as that entry's justification,
  * company news only: the API is per instrument; sector/global context is not provided by it.
If the account is not entitled or the call fails, the state is UNAVAILABLE and nothing else changes.
"""
from __future__ import annotations

import json
import logging
from contextlib import nullcontext
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from .timeutil import IST, UTC

log = logging.getLogger("qtn.news")
POLL_EVERY_S = 300
EXPIRY_HOURS = 24
SCHEMA = """CREATE TABLE IF NOT EXISTS news_items(instrument_key TEXT, published_ms INT, heading TEXT, link TEXT,
  summary TEXT, received_utc TEXT, source TEXT, PRIMARY KEY(instrument_key, published_ms, heading)) WITHOUT ROWID;"""


class NewsCollector:
    def __init__(self, client, ledger, desk):
        self.client, self.ledger, self.desk = client, ledger, desk
        self.last_poll = None
        self._position_offset = self._candidate_offset = 0
        self.state = {"status": "NOT STARTED", "last_error": None, "items": 0}
        with ledger.lock:
            ledger.db.executescript(SCHEMA)

    def watch_keys(self):
        """Rotate open positions AND candidates: fixed first-30 selection starves other symbols.

        One bounded API batch per poll; this is sampled coverage, not all-universe real-time news.
        """
        with getattr(self.desk, "lock", nullcontext()):
            positions = list(dict.fromkeys(p["instrument_key"] for r in self.desk.runners
                                          for p in r.positions.values() if not p.get("return_frozen")))
            candidates = list(dict.fromkeys(c["instrument_key"] for r in self.desk.runners
                                           for c in r.calls.values() if c.get("candidate_kind") == "CALL"))
        candidates = [k for k in candidates if k not in positions]
        def take(pool, offset, n):
            if not pool:
                return []
            return [pool[(offset + i) % len(pool)] for i in range(min(n, len(pool)))]
        selected = take(positions, self._position_offset, 15 if candidates else 30)
        new = take(candidates, self._candidate_offset, 30 - len(selected))
        if len(selected) + len(new) < 30:
            selected = take(positions, self._position_offset, 30 - len(new))
        self._position_offset += len(selected)
        self._candidate_offset += len(new)
        return selected + new

    def maybe_poll(self, now):
        if self.last_poll and (now - self.last_poll).total_seconds() < POLL_EVERY_S:
            return
        self.last_poll = now
        keys = self.watch_keys()
        if not keys:
            return
        try:
            resp = self.client.get("/v2/news", {"category": "instrument_keys", "instrument_keys": ",".join(keys),
                                                 "page_size": 50})
        except Exception as e:  # not entitled / network / auth: visible, harmless
            self.state.update(status="UNAVAILABLE", last_error=str(e)[:200])
            return
        recv = datetime.now(UTC).isoformat(timespec="seconds")
        rows = []
        for key, items in (resp.get("data") or {}).items():
            for it in items or []:
                if not it.get("published_time") or not it.get("heading"):
                    continue
                host = urlsplit(it.get("article_link") or "").hostname or "unknown"
                rows.append((key, int(it["published_time"]), it["heading"][:300], it.get("article_link"),
                             (it.get("summary") or "")[:600], recv, "Upstox News API · " + host))
        if rows:
            self.ledger.tx(lambda d: d.executemany("INSERT OR IGNORE INTO news_items VALUES(?,?,?,?,?,?,?)", rows))
        self.state.update(status="OK", last_error=None, items=self.state["items"] + len(rows), last_poll_ist=now.isoformat())


def articles_for(ledger, instrument_key, entry_time_iso=None, now=None, limit=10):
    """Items for one instrument, newest first, each labelled relative to entry. Sentiment is always UNKNOWN."""
    try:
        rows = ledger.q("SELECT * FROM news_items WHERE instrument_key=? ORDER BY published_ms DESC LIMIT ?",
                        (instrument_key, limit))
    except Exception:
        return []
    try:
        entry = datetime.fromisoformat(entry_time_iso) if entry_time_iso else None
        if entry and entry.tzinfo is None:
            entry = None
    except ValueError:
        entry = None
    now = now or datetime.now(UTC)
    out = []
    for r in rows:
        pub = datetime.fromtimestamp(r["published_ms"] / 1000.0, UTC).astimezone(IST)
        try:
            received = datetime.fromisoformat(r["received_utc"])
            if received.tzinfo is None or received > now or pub > now:
                continue
        except (ValueError, TypeError):
            continue
        exp = pub + timedelta(hours=EXPIRY_HOURS)
        before = bool(entry and max(pub, received) <= entry <= exp)
        out.append({"headline": r["heading"], "url": r["link"], "published_at": pub.isoformat(),
                    "received_at": r["received_utc"], "expiry": exp.isoformat(), "source": r["source"],
                    "polarity": "SENTIMENT UNKNOWN (not classified)", "confidence": "—",
                    "relevance": "company news (instrument-keyed by Upstox)",
                    "entry_evidence": before, "expired": now > exp,
                    "timing": ("KNOWN BEFORE ENTRY" if before else "NOT ENTRY EVIDENCE" if entry else
                               "CURRENT CONTEXT ONLY")})
    return out
