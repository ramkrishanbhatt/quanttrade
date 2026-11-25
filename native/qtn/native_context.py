"""Browser-independent, timestamped CONTEXT. No entry/rank/exit or order imports.

Public RSS metadata is a limited observation window, not complete exchange coverage.
Filing notifications are not parsed financial ratios. Unknown facts remain unknown.
All network work runs on a separate worker; HTTP views only read the local cache.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET

from .timeutil import IST

UTC = timezone.utc
VERSION = "native-context-v1"
SOURCES = {
    "nse_announcements": ("NSE announcements", "company", "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"),
    "nse_results": ("NSE financial-result filings", "fundamental", "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml"),
    "nse_actions": ("NSE corporate actions", "corporate_action", "https://nsearchives.nseindia.com/content/RSS/Corporate_action.xml"),
    "bbc_world": ("BBC World RSS", "macro", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    "bbc_business": ("BBC Business RSS", "macro", "https://feeds.bbci.co.uk/news/business/rss.xml"),
}
MAX_BYTES = 1_000_000
TOPICS = {
    "RESULTS / EARNINGS": r"\b(results|earnings|financial performance|financial statements)\b",
    "CORPORATE ACTION": r"\b(dividend|bonus|split|buyback|rights issue)\b",
    "GEOPOLITICAL": r"\b(war|missile|military|sanctions|ceasefire|conflict)\b",
    "ENERGY / CRUDE": r"\b(crude|oil prices?|opec|natural gas|energy prices?)\b",
    "WEATHER / SEASON": r"\b(monsoon|rainfall|drought|cyclone|heatwave|flood|harvest)\b",
    "RATES / POLICY": r"\b(interest rates?|inflation|central bank|reserve bank|tariff|rbi)\b",
    "REGULATORY / LEGAL": r"\b(regulator|sebi|penalty|litigation|court|fraud|investigation)\b",
    "MARKETS / ECONOMY": r"\b(stock market|shares|stocks|gdp|economic growth|recession)\b",
    "TECHNOLOGY / DISRUPTION": r"\b(outage|cyberattack|semiconductors?|artificial intelligence|data centres?)\b",
}


def aware(t):
    if not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return t.astimezone(UTC)


def text(s, limit=500):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()[:limit]


def safe_url(url):
    try:
        if not isinstance(url, str) or len(url) > 2048:
            return None
        p = urlsplit(url or "")
        return url if p.scheme == "https" and p.hostname and not p.username and not p.password else None
    except ValueError:
        return None


def parse_date(s):
    try:
        t = parsedate_to_datetime(s)
        if t.tzinfo is not None:
            return aware(t)
    except (ValueError, TypeError, OverflowError):
        pass
    # NSE's published RSS uses this local-time format, without a zone suffix.
    try:
        return datetime.strptime(s.strip(), "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST).astimezone(UTC)
    except (ValueError, AttributeError):
        return None


def company_name(s):
    s = re.split(r"\s+-\s+Ex-Date:", s, flags=re.I)[0]
    return re.sub(r"[^A-Z0-9]", "", s.upper().replace("LIMITED", "LTD"))


class SymbolMap:
    """Only exact symbols/unique exact company aliases; no fuzzy ticker guessing."""
    def __init__(self, members):
        self.symbols = {m["symbol"].upper() for m in members}
        self.aliases = {}
        for m in members:
            for value in (m.get("name"), m.get("company"), m.get("company_name"), m["symbol"]):
                if value:
                    self.aliases.setdefault(company_name(value), set()).add(m["symbol"].upper())

    def resolve(self, title, link):
        path = unquote(urlsplit(link or "").path)
        if "/corporate/" in path:
            prefix = path.rsplit("/", 1)[-1].split("_", 1)[0].upper()
            if prefix in self.symbols:
                return prefix, "exact NSE attachment symbol"
        candidates = self.aliases.get(company_name(title), set())
        return (next(iter(candidates)), "unique exact company alias") if len(candidates) == 1 else ("", "UNRESOLVED")


def parse_feed(source_id, raw, received_at, symbols):
    name, scope, _ = SOURCES[source_id]
    recv = aware(received_at)
    if len(raw) > MAX_BYTES or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("oversized or unsafe XML")
    root = ET.fromstring(raw)
    items = []
    for node in root.findall("./channel/item")[:250]:
        title, summary = text(node.findtext("title"), 300), text(node.findtext("description"), 600)
        link = safe_url((node.findtext("link") or "").strip())
        pub = parse_date(node.findtext("pubDate"))
        if not title or not link or (pub is not None and pub > recv):
            continue
        sym, basis = ("", "global context; not a stock catalyst") if scope == "macro" else symbols.resolve(title, link)
        tags = [label for label, pattern in TOPICS.items() if re.search(pattern, title + " " + summary, re.I)]
        # World news without an identifiable economic/event topic is not a stock signal.
        if scope == "macro" and not tags:
            continue
        event = {"source_id": source_id, "source": name, "scope": scope, "symbol": sym,
                 "headline": title, "summary": summary, "url": link,
                 "published_at": pub.isoformat() if pub else None, "received_at": recv.isoformat(),
                 "mapping": basis, "topics": tags, "polarity": "UNKNOWN — topics are not sentiment",
                 "event_impact": "UNVERIFIED; no automatic stock/sector direction", "version": VERSION}
        # Preserve what the filing feed actually states; do not infer earnings amounts/ratios.
        period = re.search(r"PERIOD ENDED:\s*([0-9]{2}-[A-Za-z]{3}-[0-9]{4})", summary)
        exdate = re.search(r"Ex-Date:\s*([0-9]{2}-[A-Za-z]{3}-[0-9]{4})", title, re.I)
        event["filing_metadata"] = {"period_ended": period.group(1) if period else None,
                                    "ex_date": exdate.group(1) if exdate else None}
        # Content revisions get separate records. First receipt is immutable for an unchanged item.
        identity = {k: event[k] for k in ("source_id", "symbol", "headline", "summary", "url", "published_at")}
        event["id"] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        items.append(event)
    return items


class PublicTransport:
    def fetch(self, source_id):
        """Fixed public feed URLs, bounded reads, TLS verification; no cookies/browser/auth."""
        url = SOURCES[source_id][2]
        host = urlsplit(url).hostname

        class Redirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if not safe_url(newurl) or urlsplit(newurl).hostname != host:
                    raise ValueError("cross-origin feed redirect refused")
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        req = Request(url, headers={"User-Agent": "QuantTradeNativeContext/1.0 (RSS reader)",
                                    "Accept": "application/rss+xml, application/xml, text/xml"})
        with build_opener(Redirect()).open(req, timeout=8) as response:
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("feed exceeds size limit")
        return raw


class ContextCapacityReached(RuntimeError):
    """The bounded cache is full. Evidence is never deleted automatically; archive explicitly."""


class ContextStore:
    """Separate bounded context cache. At capacity, fail visibly; never delete learning evidence."""
    def __init__(self, path, max_rows=20000):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=2)
        self.db.row_factory = sqlite3.Row
        self.lock, self.max_rows = threading.RLock(), max_rows
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("CREATE TABLE IF NOT EXISTS context_items(id TEXT PRIMARY KEY,symbol TEXT,"
                                 "scope TEXT,published TEXT,received TEXT,payload TEXT);"
                                 "CREATE INDEX IF NOT EXISTS context_symbol ON context_items(symbol,received);"
                                 "CREATE INDEX IF NOT EXISTS context_scope ON context_items(scope,published);")

    def add(self, items):
        count = 0
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                remaining = self.max_rows - self.db.execute("SELECT count(*) FROM context_items").fetchone()[0]
                for item in items:
                    if self.db.execute("SELECT 1 FROM context_items WHERE id=?", (item["id"],)).fetchone():
                        continue
                    if remaining <= 0:
                        raise ContextCapacityReached("CONTEXT_CAPACITY_REACHED; preserve evidence and archive explicitly")
                    self.db.execute("INSERT INTO context_items VALUES(?,?,?,?,?,?)",
                                    (item["id"], item["symbol"], item["scope"], item["published_at"],
                                     item["received_at"], json.dumps(item)))
                    remaining -= 1
                    count += 1
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return count

    def count(self):
        with self.lock:
            return self.db.execute("SELECT count(*) FROM context_items").fetchone()[0]

    def macro_items(self, now, limit=8):
        """Macro by scope, never by empty symbol: unresolved company filings are not macro context."""
        now = aware(now).isoformat()
        with self.lock:
            rows = self.db.execute("SELECT payload FROM context_items WHERE scope='macro' AND received<=? "
                                   "AND (published<=? OR published IS NULL) ORDER BY published DESC LIMIT ?",
                                   (now, now, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def items(self, symbol, now, limit=30):
        now = aware(now).isoformat()
        with self.lock:
            rows = self.db.execute("SELECT payload FROM context_items WHERE symbol=? AND received<=? "
                                   "AND (published<=? OR published IS NULL) ORDER BY published DESC LIMIT ?",
                                   (symbol, now, now, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]


def annotate(item, now, entry=None):
    out = dict(item)
    n = aware(now)
    pub = datetime.fromisoformat(item["published_at"]) if item.get("published_at") else None
    recv = datetime.fromisoformat(item["received_at"])
    hours = 24 if item["scope"] in ("company", "macro") else 24 * 90
    expiry = pub + timedelta(hours=hours) if pub else None
    out["expiry"] = expiry.isoformat() if expiry else None
    out["expired"] = expiry is None or n > expiry
    out["available_at"] = max(pub, recv).isoformat() if pub else None
    if item.get("scope") == "macro":
        # Global context is never evidence for a particular stock's entry (CLAUDE_REVIEW F1).
        out["entry_evidence"] = False
        out["timing"] = "GENERAL CONTEXT — not stock evidence"
        out["spark_note"] = "; ".join(item.get("topics", [])) or "GENERAL CONTEXT"
        return out
    out["entry_evidence"] = bool(entry and pub and max(pub, recv) <= aware(entry) and
                                  aware(entry) <= expiry)
    out["timing"] = ("KNOWN BEFORE ENTRY" if out["entry_evidence"] else
                     "NOT ENTRY EVIDENCE" if entry else "CURRENT CONTEXT ONLY")
    out["spark_note"] = "; ".join(item.get("topics", [])) or "COMPANY FILING"
    return out


class ContextService:
    def __init__(self, store, members, news=None, transport=None, clock=None):
        self.store, self.symbols, self.news = store, SymbolMap(members), news
        self.transport = transport or PublicTransport()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.lock = threading.RLock()
        self.state = {k: {"status": "NOT POLLED", "source": v[0], "next_due": None} for k, v in SOURCES.items()}
        self.thread = None

    def poll_public(self, now=None):
        now = aware(now or self.clock())
        for source in SOURCES:
            with self.lock:
                old = dict(self.state[source])
            if old.get("next_due") and now < datetime.fromisoformat(old["next_due"]):
                continue
            try:
                raw = self.transport.fetch(source)
                # Use actual receipt after download, not request start as evidence availability.
                recv = aware(self.clock())
                items = parse_feed(source, raw, recv, self.symbols)
                # Company items outside the Native universe are counted, not stored: they can never be shown
                # and would otherwise fill the bounded cache and block universe filings (CLAUDE_REVIEW F3).
                inserted = self.store.add([x for x in items if x["scope"] == "macro" or x["symbol"]])
                status = {"status": "OK", "source": SOURCES[source][0], "last_success": recv.isoformat(),
                          "visible_items": len(items), "inserted": inserted,
                          "unresolved_symbols": sum(not x["symbol"] for x in items if x["scope"] != "macro"),
                          "latest_publication": max((x["published_at"] for x in items if x["published_at"]), default=None),
                          "coverage": "LIMITED RSS WINDOW; not complete or guaranteed real-time", "failures": 0}
                delay = 900 if SOURCES[source][1] == "macro" else 300
            except Exception as exc:
                failures = old.get("failures", 0) + 1
                status = dict(old, status="UNAVAILABLE", error=type(exc).__name__, failures=failures)
                # No error body/credentials or bypass of 403/429/login/CAPTCHA; bounded backoff.
                delay = min(3600, 300 * 2 ** min(failures - 1, 4))
                retry = getattr(exc, "headers", {}).get("Retry-After") if getattr(exc, "headers", None) else None
                if retry:
                    try:
                        delay = max(delay, int(retry))
                    except (ValueError, TypeError):
                        at = parse_date(retry)
                        if at:
                            delay = max(delay, (at - aware(self.clock())).total_seconds())
            status["next_due"] = (aware(self.clock()) + timedelta(seconds=delay)).isoformat()
            with self.lock:
                self.state[source] = status

    def start(self, stop):
        if self.thread and self.thread.is_alive():
            return

        def run():
            while not stop.is_set():
                if self.news:
                    try:
                        self.news.maybe_poll(self.clock().astimezone(IST))
                    except Exception:
                        with self.lock:
                            self.state["upstox_worker"] = {"status": "UNAVAILABLE"}
                try:
                    self.poll_public()
                except Exception:
                    # The optional context worker must never interrupt protective/entry processing.
                    with self.lock:
                        self.state["worker"] = {"status": "UNAVAILABLE"}
                stop.wait(5)

        self.thread = threading.Thread(target=run, daemon=True, name="native-context")
        self.thread.start()

    def snapshot(self, symbol, now=None, entry=None):
        now = aware(now or self.clock())
        if symbol and symbol not in self.symbols.symbols:
            raise ValueError("symbol not in Native universe")
        company = [annotate(x, now, entry) for x in self.store.items(symbol, now)] if symbol else []
        macro = [annotate(x, now, entry) for x in self.store.macro_items(now, limit=8)]
        rows = self.store.count()
        capacity = {"rows": rows, "max_rows": self.store.max_rows, "reached": rows >= self.store.max_rows}
        with self.lock:
            health = {k: dict(v) for k, v in self.state.items()}
        return {"version": VERSION, "as_of": now.isoformat(), "symbol": symbol, "context_only": True,
                "rule_effect": "NONE — no score, admission, exit or order changes", "sources": health, "capacity": capacity,
                "company": company, "macro": macro,
                "fundamentals": {"status": "FILING_NOTIFICATIONS_ONLY", "facts": [],
                                 "filings": [{"headline": x["headline"], "url": x["url"],
                                              "published_at": x["published_at"], "received_at": x["received_at"],
                                              **x.get("filing_metadata", {})} for x in company if x["scope"] == "fundamental"],
                                 "note": "NSE RSS is not a numeric fundamentals API. EPS/ROCE/debt/pledge and growth remain UNKNOWN until verified statement data is integrated."},
                "sentiment": "UNKNOWN — topic tagging is not polarity or a probability",
                "technical_source": "Existing Native Upstox candles/quotes; Chartink-only executed-flow fields remain unavailable",
                "browser_required": False}


def context_view(runtime, symbol, entry_time=None, now=None):
    """HTTP read contract shared by Main and Core: symbol context, never a trade identity."""
    now = aware(now or datetime.now(UTC))
    if not re.fullmatch(r"[A-Z0-9&._-]{1,40}", symbol or ""):
        raise ValueError("invalid symbol")
    desk = getattr(runtime, "desk", None)
    member = (getattr(desk, "by_symbol", {}) or {}).get(symbol)
    if not member:
        raise ValueError("symbol not in Native universe")
    if entry_time and isinstance(entry_time, str):
        entry_time = datetime.fromisoformat(entry_time)
    if entry_time:
        entry_time = aware(entry_time)
        if entry_time > now:
            raise ValueError("entry time is in the future")
    service = getattr(runtime, "context", None)
    if service:
        result = service.snapshot(symbol, now, entry_time)
    else:
        result = {"version": VERSION, "symbol": symbol, "as_of": now.isoformat(), "company": [], "macro": [],
                  "sources": {}, "context_only": True, "browser_required": False,
                  "status": "PUBLIC CONTEXT NOT STARTED", "rule_effect": "NONE",
                  "fundamentals": {"status": "UNAVAILABLE", "facts": [], "note": "No verified numeric fundamental facts loaded"},
                  "sentiment": "UNKNOWN — no classifier", "technical_source": "Native Upstox candles/quotes"}
    from .news import articles_for
    articles = articles_for(runtime.ledger, member.get("instrument_key"),
                            entry_time.isoformat() if entry_time else None, now=now)
    for article in articles:
        article["topics"] = [k for k, pattern in TOPICS.items() if re.search(pattern, article["headline"], re.I)]
        article["spark_note"] = "; ".join(article["topics"]) or "COMPANY HEADLINE"
        article["scope"] = "company"
    result["upstox"] = articles
    collector = getattr(runtime, "news", None)
    result["upstox_status"] = dict(collector.state) if collector else {"status": "NOT STARTED"}
    result["coverage_note"] = "Sampled company news and limited public feeds; missing news does not mean no news. Not a rule input."
    return result


FLAG_MAX_SYMBOLS = 80
FLAG_WINDOW_HOURS = 24


def context_flags(runtime, symbols, now=None, hours=FLAG_WINDOW_HOURS):
    """Card news star: the newest company item per symbol received in the last `hours`, from LOCAL caches only
    (public-feed context store when running + Upstox news already collected). No network, no rule effect.
    Macro items never flag a stock. Sentiment is not classified, so a star means "update", never "good news"."""
    now = aware(now or datetime.now(UTC))
    since = now - timedelta(hours=hours)
    by_symbol = getattr(getattr(runtime, "desk", None), "by_symbol", {}) or {}
    service = getattr(runtime, "context", None)
    store = getattr(service, "store", None)
    from .news import articles_for
    checked, flags = [], {}
    for sym in dict.fromkeys(symbols or []):
        if len(checked) >= FLAG_MAX_SYMBOLS:
            break
        if not isinstance(sym, str) or not re.fullmatch(r"[A-Z0-9&._-]{1,40}", sym) or sym not in by_symbol:
            continue
        checked.append(sym)
        found = []
        if store is not None:
            for x in store.items(sym, now, limit=5):
                if x.get("scope") == "macro":
                    continue
                found.append({"headline": x["headline"], "url": x["url"], "source": x["source"],
                              "published_at": x.get("published_at"), "received_at": x["received_at"],
                              "spark_note": "; ".join(x.get("topics", [])) or "COMPANY FILING"})
        for a in articles_for(runtime.ledger, by_symbol[sym].get("instrument_key"), None, now=now, limit=5):
            topics = [k for k, pattern in TOPICS.items() if re.search(pattern, a["headline"] or "", re.I)]
            found.append({"headline": a["headline"], "url": a["url"], "source": a["source"],
                          "published_at": a["published_at"], "received_at": a["received_at"],
                          "spark_note": "; ".join(topics) or "COMPANY HEADLINE"})
        recent = []
        for f in found:
            try:
                recv = aware(datetime.fromisoformat(f["received_at"]))
                pub = aware(datetime.fromisoformat(f["published_at"])) if f.get("published_at") else recv
            except (ValueError, TypeError):
                continue
            if recv <= now and pub <= now and pub >= since:
                recent.append((pub, f))
        if recent:
            recent.sort(key=lambda t: t[0], reverse=True)
            top = recent[0][1]
            flags[sym] = dict(top, url=safe_url(top["url"]), count=len(recent),
                              sentiment="UNKNOWN — not classified; a star means an update, not good news")
    return {"version": VERSION, "as_of": now.isoformat(), "window_hours": hours, "checked": checked, "flags": flags,
            "rule_effect": "NONE — display only; no score, admission, exit or order changes",
            "coverage_note": "Sampled company news and limited public feeds; no star does not mean no news."}
