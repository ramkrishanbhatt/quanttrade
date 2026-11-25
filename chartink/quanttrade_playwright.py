#!/usr/bin/env python3
"""QuantTrade read-only Playwright collector.

This program never clicks Buy/Sell, never submits a form, and never sends data
outside the local machine.  It attaches to an already logged-in Chromium
session over a localhost CDP endpoint, captures the three authorised tabs, and
keeps both raw evidence and a human-readable audit report.

Run `python3 quanttrade_playwright.py probe` before `capture` to verify the
correct tabs are available.
"""

from __future__ import annotations

import argparse
import os
import json
import re
import sqlite3
import sys
import snapshot_store
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from playwright.sync_api import Browser, Error as PlaywrightError, Page, sync_playwright
except ModuleNotFoundError:
    print(
        "Python Playwright is not installed in this Python environment. Run:\n"
        "  python3 -m pip install playwright\n"
        "  python3 -m playwright install chromium",
        file=sys.stderr,
    )
    raise SystemExit(2)


ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "quanttrade_evidence.sqlite3"
EVIDENCE_DIR = ROOT / "evidence"
DEFAULT_CDP = "http://127.0.0.1:9222"

REQUIRED_SOURCE_PATTERNS = {
    "chartink_alerts": "chartink.com/alert_triggers",
    "chartink_dashboard": "chartink.com/dashboard/429885",
    "axis_portfolio": "invest.axisdirect.in/portfolio/stocks",
}

OPTIONAL_SOURCE_PATTERNS = {
    "axis_positions": "invest.axisdirect.in/portfolio/positions",
    "axis_orders": "invest.axisdirect.in/orders",
    "axis_margin": "invest.axisdirect.in/margin",
    "moneycontrol_market": "moneycontrol.com/stocksmarketsindia",
    "moneycontrol_sector": "moneycontrol.com/markets/technicals/sector-trends",
    "moneycontrol_filings": "moneycontrol.com/markets/corporate-filings",
    "moneycontrol_news": "moneycontrol.com/news/",
}

SOURCE_PATTERNS = {**REQUIRED_SOURCE_PATTERNS, **OPTIONAL_SOURCE_PATTERNS}

SCANNER_NAMES = (
    "EARLY MOMENTUM DISCOVERY",
    "INSTITUTIONAL BUYING DETECTOR",
    "SHORT EXIT (COVER EXIT)",
    "SCANNER GROUP A — FRESH WEEKLY BULL CROSS",
    "TOP GAINER DETECTOR",
    "TOP LOSER DETECTOR",
    "EXHAUSTION + SELLER DOMINANCE DETECTOR",
    "SWING ACCUMULATION BUILDER",
    "BREAKOUT DETECTOR",
    "VOLUME BLAST DETECTOR",
    "RISK-OFF / LONG EXIT STATE",
    "SCANNER GROUP B — FRESH WEEKLY BEAR CROSS",
)

# Dashboard tables kept whole even when the candidate filter is on: the
# early-gainer research shadow needs a quote for every alerted mover, not
# only for v20 confluence candidates.
UNFILTERED_DASHBOARD_FAMILIES = frozenset({"TOP GAINER DETECTOR", "TOP LOSER DETECTOR"})


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def utc_now_precise() -> str:
    """Microsecond, timezone-aware UTC. Used only for availability stamps (ALERT-READ-COMPLETED): the seconds-only
    utc_now() truncates, so a read finishing at 10:30:00.900 would look complete before a 10:30:00.100 decision."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def clean_table_header(value: str) -> str:
    """Remove Chartink's visual sort helper from an otherwise real column name."""
    return re.sub(r"\s*Sort table by.*$", "", value.replace("\n", " "), flags=re.IGNORECASE).strip()


def init_database() -> None:
    with snapshot_store.connect(DATABASE) as db:
        snapshot_store.ensure_schema(db)  # file-path schema (payloads live in snapshots/); legacy tables are left alone
        # Original raw snapshots remain the source of truth. This companion
        # table makes each visible scanner row and its complete column set
        # queryable for EOD feature studies.
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS dashboard_row_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_id INTEGER NOT NULL,
                captured_at_utc TEXT NOT NULL,
                completed_bucket_text TEXT,
                scanner_family TEXT,
                table_number INTEGER,
                symbol TEXT,
                headers_json TEXT NOT NULL,
                row_json TEXT NOT NULL,
                columns_json TEXT NOT NULL,
                FOREIGN KEY(snapshot_id) REFERENCES browser_snapshots(id)
            )
            """
        )
        db.execute(
            """CREATE INDEX IF NOT EXISTS idx_dashboard_row_history_lookup
            ON dashboard_row_history(captured_at_utc, scanner_family, symbol)"""
        )


def classify_page(url: str) -> str | None:
    # Broker subpages vary between authenticated account layouts. Recognize
    # only this approved host; classify the path, never submit an order.
    from urllib.parse import urlparse
    parsed=urlparse(url)
    if parsed.hostname=='invest.axisdirect.in':
        path=parsed.path.lower()
        if 'position' in path:return 'axis_positions'
        if 'order' in path:return 'axis_orders'
        if 'margin' in path or 'fund' in path:return 'axis_margin'
    for source, fragment in SOURCE_PATTERNS.items():
        if fragment in url:
            return source
    return None


def table_data(page: Page) -> list[dict[str, Any]]:
    """Extract standard HTML tables without clicking or scrolling the page."""
    return page.locator("table").evaluate_all(
        """(tables, scannerNames) => {
          const scannerFor = table => {
            let node = table;
            for (let level = 0; node && level < 10; level++, node = node.parentElement) {
              const text = node.innerText || '';
              const found = scannerNames.find(name => text.includes(name));
              if (found) return found;
            }
            return null;
          };
          return tables.map((table, number) => ({
            number,
            scanner_name: scannerFor(table),
            headers: Array.from(table.querySelectorAll('thead th')).map(x => x.innerText.trim()),
            rows: Array.from(table.querySelectorAll('tbody tr')).map(row =>
              Array.from(row.querySelectorAll('th,td')).map(cell => cell.innerText.trim()))
          }));
        }""",
        list(SCANNER_NAMES),
    )


def bucket_text(source: str, text: str) -> str | None:
    """Record displayed event/candle text; do not invent a timestamp."""
    patterns = {
        "chartink_alerts": r"(?:Latest market-day triggers|Triggered at).{0,80}",
        "chartink_dashboard": r"\d{1,2}(?:st|nd|rd|th)\s+\w+,?\s+\d{1,2}:\d{2}(?:am|pm).*?(?:candle\s*@\s*\d{1,2}:\d{2}(?:am|pm))?",
    }
    match = re.search(patterns.get(source, r"$^"), text, re.IGNORECASE | re.DOTALL)
    return re.sub(r"\s+", " ", match.group(0)).strip() if match else None


IST = ZoneInfo("Asia/Kolkata")
# Live "Latest" stream: no periodType/periodValue, so Chartink serves the newest
# triggers of the latest trading session instead of a Day (EOD) summary.
ALERT_URL = "https://chartink.com/alert_triggers/all?direction=desc&page={page}&per_page={per_page}"
ALERT_PER_PAGE = 50
ALERT_MAX_PAGES = 12
ALERT_OVERLAP_MINUTES = 10
ALERT_TRIGGER_FORMAT = "%a, %b %d, %Y %I:%M %p"


def parse_trigger(text: str) -> datetime | None:
    try:
        return datetime.strptime(str(text).strip(), ALERT_TRIGGER_FORMAT).replace(tzinfo=IST)
    except ValueError:
        return None


def alert_watermark(day: str) -> datetime | None:
    """Newest trigger time from this session's latest gap-free alert read."""
    session_start = datetime.fromisoformat(day).replace(tzinfo=IST).astimezone(timezone.utc).isoformat(timespec="seconds")
    with snapshot_store.connect(DATABASE) as db:
        if not any(r[1] == "capture_metadata_json" for r in db.execute("PRAGMA table_info(browser_snapshots)")):
            return None
        for (raw,) in db.execute(
            """SELECT capture_metadata_json FROM browser_snapshots
            WHERE source='chartink_alerts' AND captured_at_utc>=? ORDER BY id DESC LIMIT 100""",
            (session_start,),
        ):
            try:
                meta = json.loads(raw or "{}")
            except ValueError:
                continue
            if meta.get("continuity") and meta.get("verified_date") == day and meta.get("newest_trigger"):
                return datetime.fromisoformat(meta["newest_trigger"])
    return None


def load_alert_page(page: Page, number: int) -> tuple[list[dict[str, Any]], str, list[datetime]]:
    """Open one live "Latest" page by URL (a read-only GET) and wait for its own rows.

    Clicking pagination controls and reading after a fixed delay captured the
    previous page's DOM, so every read is a fresh navigation that is verified
    against the requested page, page size and session date before use.
    """
    page.goto(ALERT_URL.format(page=number, per_page=ALERT_PER_PAGE), wait_until="domcontentloaded", timeout=30_000)
    page.wait_for_function(
        """([n, per]) => {
          const text = document.body.innerText;
          if (!/Triggers on|Latest market-day triggers|Triggered at/i.test(text)) return false;
          if (document.querySelectorAll('table tbody tr').length > 0) return true;
          const total = text.match(/(\\d+)\\s+triggers/i);
          return !!total && (n - 1) * per >= parseInt(total[1]);
        }""",
        arg=[number, ALERT_PER_PAGE],
        timeout=20_000,
    )
    tables = table_data(page)
    for _ in range(5):
        page.wait_for_timeout(300)
        settled = table_data(page)
        if json.dumps(settled, sort_keys=True) == json.dumps(tables, sort_keys=True):
            break
        tables = settled
    else:
        raise PlaywrightError("Alert table did not settle")
    query = dict(part.split("=", 1) for part in page.url.split("?", 1)[-1].split("&") if "=" in part)
    # The live stream must stay date-free: a periodType/periodValue means Chartink (or a stale
    # tab state) switched back to a Day summary.
    if query.get("page") != str(number) or query.get("per_page") != str(ALERT_PER_PAGE) or "periodType" in query or "periodValue" in query:
        raise PlaywrightError(f"Chartink redirected alert history to {page.url}")
    body = page.locator("body").inner_text(timeout=15_000)
    times = [t for table in tables if "TRIGGERED AT" in [str(h).strip().upper() for h in table.get("headers", [])]
             for row in table.get("rows", []) if len(row) > 1 and (t := parse_trigger(row[1]))]
    return tables, body, times


def day_alert_tables(page: Page):
    """Read the live "Latest" alert stream newest-first until it overlaps the last gap-free read.

    Never edits alerts. ``continuity`` means every trigger since the session
    start is now in local evidence (this read reached either the end of the
    uncapped Day list or the previous gap-free read's newest trigger).
    """
    day = datetime.now(IST).date().isoformat()
    metadata = {"reader": "live-latest-url-incremental-v3", "day_selected": False, "verified_date": None,
                "pages_read": 0, "per_page": ALERT_PER_PAGE, "pagination_complete": False,
                "continuity": False, "reached_end": False, "reached_watermark": False,
                "newest_trigger": None, "newest_trigger_source": None, "oldest_trigger_read": None, "warnings": [],
                "truncated_rows": []}
    watermark = alert_watermark(day)
    metadata["watermark"] = watermark.isoformat() if watermark else None
    stop_before = watermark - timedelta(minutes=ALERT_OVERLAP_MINUTES) if watermark else None
    all_tables: list[dict[str, Any]] = []
    previous_oldest = None
    first_body = ""
    try:
        for number in range(1, ALERT_MAX_PAGES + 1):
            tables, body, times = load_alert_page(page, number)
            if number == 1:
                first_body = body
                # Live mode has no Day caption. The session date is the date of the newest trigger on
                # page 1, which must be today (IST) while the market is open.
                selected = max(times).date().isoformat() if times else None
                metadata["verified_date"] = selected
                metadata["day_selected"] = selected == day
                metadata["source_capped"] = bool(re.search(r"\d+\s+triggers\s*\(max\)", body, re.I))
                total = re.search(r"(\d+)\s+triggers\b", body, re.I)
                metadata["declared_triggers"] = int(total[1]) if total else None
                if not metadata["day_selected"]:
                    metadata["warnings"].append("Newest live trigger is not from the current IST session (market closed or stale stream)")
                    break
            if any(t.date().isoformat() != day for t in times):
                metadata["warnings"].append(f"Page {number} contains triggers from another date")
                break
            if times and previous_oldest and max(times) > previous_oldest:
                metadata["warnings"].append(f"Page {number} is newer than page {number - 1}; ordering not verified")
                break
            metadata["pages_read"] = number
            all_tables.extend(tables)
            if times:
                newest, oldest = max(times), min(times)
                if number == 1:
                    metadata["newest_trigger"] = newest.isoformat()
                    metadata["newest_trigger_source"] = "PAGE"
                metadata["oldest_trigger_read"] = oldest.isoformat()
                previous_oldest = oldest
            rows_on_page = sum(len(t.get("rows", [])) for t in tables
                               if "TRIGGERED AT" in [str(h).strip().upper() for h in t.get("headers", [])])
            if rows_on_page < ALERT_PER_PAGE:
                metadata["reached_end"] = True
                break
            if stop_before and previous_oldest and previous_oldest < stop_before:
                metadata["reached_watermark"] = True
                break
        else:
            metadata["warnings"].append(f"Stopped after {ALERT_MAX_PAGES} pages without reaching prior evidence")
        if metadata["pages_read"] > 1:
            load_alert_page(page, 1)  # leave the tab, screenshot and body on the newest page
    except PlaywrightError as error:
        metadata["warnings"].append(f"Alert page read failed: {str(error).splitlines()[0][:200]}")
    if metadata["day_selected"] and not metadata["newest_trigger"] and watermark:
        metadata["newest_trigger"] = watermark.isoformat()
        metadata["newest_trigger_source"] = "PRIOR_WATERMARK"
    metadata["continuity"] = bool(
        metadata["day_selected"] and not any("failed" in w or "another date" in w or "ordering" in w for w in metadata["warnings"])
        and (metadata["reached_watermark"] or (metadata["reached_end"] and (not metadata.get("source_capped") or bool(watermark))))
    )
    if metadata["reached_end"] and metadata.get("source_capped") and not watermark:
        metadata["warnings"].append("Day list is capped and no earlier gap-free read exists; session start not covered")
    metadata["pagination_complete"] = metadata["continuity"]
    for table in all_tables:
        headers = [str(h).strip().upper() for h in table.get("headers", [])]
        if "COUNT" not in headers or "STOCKS" not in headers:
            continue
        for row in table.get("rows", []):
            cells = dict(zip(headers, row))
            declared = str(cells.get("COUNT", "")).replace(",", "")
            listed = len([s for s in re.split(r"[,\n]+", str(cells.get("STOCKS", ""))) if s.strip()])
            if declared.isdigit() and listed < int(declared):
                metadata["truncated_rows"].append(dict(alert=cells.get("ALERT NAME"), triggered=cells.get("TRIGGERED AT"),
                                                       declared=int(declared), listed=listed))
    # Chartink lists at most ~199 symbols per trigger. This is recorded per
    # row so only the families that matter to a candidate are treated as unknown.
    metadata["symbol_lists_truncated"] = bool(metadata["truncated_rows"])
    for warning in metadata["warnings"]:
        print("ALERT COVERAGE WARNING: " + warning, file=sys.stderr)
    return all_tables, metadata, first_body


def snapshot_page(page: Page, source: str, candidate_symbols=None) -> dict[str, Any]:
    captured_at = utc_now()
    body = page.locator("body").inner_text(timeout=15_000)
    metadata={}
    if source=='chartink_alerts':
        tables,metadata,first_body=day_alert_tables(page)
        body=page.locator('body').inner_text(timeout=15000) or first_body
        # ALERT-READ-COMPLETED (additive; P1 of COVER-ALERT-VETO-V1): stamped after the full alert read returns.
        # captured_at_utc stays the read START. The stamp certifies nothing about completeness (see continuity etc.).
        metadata['read_completed_utc']=utc_now_precise();metadata['read_completed_precision']='microsecond'
    else:tables=table_data(page)
    if source=='chartink_dashboard' and candidate_symbols is not None:
        for table in tables:
            headers=[clean_table_header(h).lower() for h in table.get('headers',[])]
            if table.get('scanner_name') in UNFILTERED_DASHBOARD_FAMILIES:continue  # research shadows need every mover's quote
            if 'symbol' in headers:
                i=headers.index('symbol');table['rows']=[r for r in table.get('rows',[]) if len(r)>i and r[i].strip().upper() in candidate_symbols]
        metadata['candidate_rows_only']=True;metadata['candidate_count']=len(candidate_symbols)
        metadata['unfiltered_families']=sorted(UNFILTERED_DASHBOARD_FAMILIES)
    links = page.evaluate("""() => Array.from(document.querySelectorAll('a[href]')).filter(a => a.href.startsWith('https://www.moneycontrol.com/news/') && a.innerText.trim().length > 25).slice(0,150).map(a => ({headline:a.innerText.trim(),url:a.href,published_at:a.closest('article')?.querySelector('time[datetime]')?.getAttribute('datetime') || (a.href.split('?')[0]===location.href.split('?')[0] ? document.querySelector('meta[property="article:published_time"]')?.content : null)}))""") if source.startswith('moneycontrol_') else []
    if source=='moneycontrol_news':
        article=page.evaluate("""() => ({headline:document.querySelector('h1')?.innerText?.trim(),url:location.href,published_at:document.querySelector('meta[property="article:published_time"]')?.content || document.querySelector('time[datetime]')?.getAttribute('datetime')})""")
        if article.get('headline'):links.append(article)
    safe_time = re.sub(r"[^0-9A-Za-z]+", "_", captured_at)
    image = None
    if os.environ.get("QUANTTRADE_SCREENSHOTS") == "1":  # off by default: full-page PNGs cost ~29 GB and slow every cycle
        EVIDENCE_DIR.mkdir(exist_ok=True)
        image = EVIDENCE_DIR / f"{safe_time}_{source}.png"
        page.screenshot(path=str(image), full_page=True, timeout=30_000)
    return {
        "captured_at_utc": captured_at,
        "source": source,
        "page_url": page.url,
        "page_title": page.title(),
        "completed_bucket_text": bucket_text(source, body),
        "body_text": body,
        "tables": tables,
        "links": links,
        "screenshot_path": str(image) if image else None,
        "capture_metadata":metadata,
    }


def save_snapshot(item: dict[str, Any]) -> None:
    with snapshot_store.connect(DATABASE) as db:
        snapshot_store.ensure_schema(db)
        if snapshot_store.is_legacy(db):
            raise SystemExit("browser_snapshots still has the legacy inline-payload schema: run migrate_to_snapshot_files.py first")
        snapshot_id = snapshot_store.insert_snapshot(db, item)  # payload file first, then the row
        if item["source"] != "chartink_dashboard":
            return
        for table in item["tables"]:
            family = table.get("scanner_name")
            headers = [str(header).strip() for header in table.get("headers", [])]
            if not family or not headers:
                continue
            normalized_headers = [clean_table_header(header).lower() for header in headers]
            symbol_index = normalized_headers.index("symbol") if "symbol" in normalized_headers else None
            for row in table.get("rows", []):
                values = [str(cell).strip() for cell in row]
                columns = {
                    clean_table_header(headers[index]): values[index] if index < len(values) else ""
                    for index in range(len(headers))
                }
                symbol = values[symbol_index].upper() if symbol_index is not None and symbol_index < len(values) else ""
                db.execute(
                    """INSERT INTO dashboard_row_history
                    (snapshot_id,captured_at_utc,completed_bucket_text,scanner_family,
                     table_number,symbol,headers_json,row_json,columns_json)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        snapshot_id, item["captured_at_utc"], item["completed_bucket_text"], family,
                        table.get("number"), symbol, json.dumps(headers, ensure_ascii=False),
                        json.dumps(values, ensure_ascii=False), json.dumps(columns, ensure_ascii=False),
                    ),
                )


def probe(browser: Browser) -> int:
    found: set[str] = set()
    for context in browser.contexts:
        for page in context.pages:
            source = classify_page(page.url)
            marker = source or "ignored"
            print(f"[{marker}] {page.title()}\n  {page.url}")
            if source:
                found.add(source)
    required = len(found & set(REQUIRED_SOURCE_PATTERNS))
    optional = len(found & set(OPTIONAL_SOURCE_PATTERNS))
    print(f"\nRequired QuantTrade tabs: {required}/{len(REQUIRED_SOURCE_PATTERNS)}")
    print(f"Optional Moneycontrol context tabs: {optional}/{len(OPTIONAL_SOURCE_PATTERNS)}")
    return required


def latest_snapshots() -> list[sqlite3.Row]:
    with snapshot_store.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        return db.execute(
            """SELECT s.* FROM browser_snapshots s
            JOIN (SELECT source, MAX(id) max_id FROM browser_snapshots GROUP BY source) latest
              ON s.source = latest.source AND s.id = latest.max_id
            ORDER BY s.source"""
        ).fetchall()


def backfill_dashboard_history() -> int:
    """Build normalized rows from retained raw dashboard snapshots once."""
    inserted = 0
    with snapshot_store.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        snapshots = db.execute(
            """SELECT id,captured_at_utc,completed_bucket_text
            FROM browser_snapshots WHERE source='chartink_dashboard' ORDER BY id"""
        ).fetchall()
        db.execute("DELETE FROM dashboard_row_history")  # derived table only; raw snapshot files are untouched
        for snapshot in snapshots:
            for table in snapshot_store.payload(db, snapshot["id"])["tables"]:
                family = table.get("scanner_name")
                headers = [str(header).strip() for header in table.get("headers", [])]
                if not family or not headers:
                    continue
                normalized_headers = [clean_table_header(header).lower() for header in headers]
                symbol_index = normalized_headers.index("symbol") if "symbol" in normalized_headers else None
                for row in table.get("rows", []):
                    values = [str(cell).strip() for cell in row]
                    columns = {clean_table_header(headers[index]): values[index] if index < len(values) else "" for index in range(len(headers))}
                    symbol = values[symbol_index].upper() if symbol_index is not None and symbol_index < len(values) else ""
                    db.execute(
                        """INSERT INTO dashboard_row_history
                        (snapshot_id,captured_at_utc,completed_bucket_text,scanner_family,
                         table_number,symbol,headers_json,row_json,columns_json)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                        (snapshot["id"], snapshot["captured_at_utc"], snapshot["completed_bucket_text"], family,
                         table.get("number"), symbol, json.dumps(headers, ensure_ascii=False),
                         json.dumps(values, ensure_ascii=False), json.dumps(columns, ensure_ascii=False)),
                    )
                    inserted += 1
    return inserted


def write_audit_report() -> Path:
    rows = latest_snapshots()
    report = ROOT / "latest_browser_capture.md"
    lines = ["# QuantTrade Browser Capture — Read-only Evidence", ""]
    if not rows:
        lines.append("No snapshots stored yet.")
    with snapshot_store.connect(DATABASE, readonly=True) as payload_db:
        bodies = {row["id"]: snapshot_store.payload(payload_db, row["id"]) for row in rows}
    for row in rows:
        body = bodies[row["id"]]
        lines.extend([
            f"## {row['source'].replace('_', ' ').title()}", "",
            f"- Captured (UTC): {row['captured_at_utc']}",
            f"- Visible bucket text: {row['completed_bucket_text'] or 'NOT DISPLAYED'}",
            f"- URL: {row['page_url']}",
            f"- Screenshot: {row['screenshot_path']}",
            f"- HTML tables captured: {len(body['tables'])}", "",
        ])
        if row["source"] == "axis_portfolio":
            lines += ["### Raw visible portfolio text", "", "```text", body["body_text"][:12000], "```", ""]
    report.write_text("\n".join(lines), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only QuantTrade browser collector")
    parser.add_argument("command", choices=("probe", "capture", "report", "backfill"))
    parser.add_argument("--cdp", default=DEFAULT_CDP, help="Local Chrome CDP endpoint")
    args = parser.parse_args()
    init_database()
    if args.command == "report":
        print(write_audit_report())
        return
    if args.command == "backfill":
        print(f"Backfilled {backfill_dashboard_history()} normalized scanner rows.")
        return
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(args.cdp)
        except PlaywrightError as error:
            if "ECONNREFUSED" in str(error):
                raise SystemExit(
                    "Chrome debugging is not running at " + args.cdp + ".\n\n"
                    "Start the dedicated QuantTrade Chrome instance first:\n"
                    "  open -na \"Google Chrome\" --args \\\n+                    --remote-debugging-address=127.0.0.1 \\\n+                    --remote-debugging-port=9222 \\\n+                    --user-data-dir=/Users/ramkrishanbhatt/QuantTradeChromeProfile\n\n"
                    "Then log into Chartink and Axis Direct in that new window, open the\n"
                    "three approved URLs, and rerun this command."
                ) from error
            raise
        if args.command == "probe":
            count = probe(browser)
            return
        pages = [
            (classify_page(page.url), page)
            for context in browser.contexts
            for page in context.pages
            if classify_page(page.url)
        ]
        watchdog = load_watchdog()
        if not pages:
            watchdog_cycle(watchdog, dict(alert_source_ok=False, alert_content_validated=False, alert_tabs=0,
                                          alert_read_error='chartink_alerts tab not captured this cycle (no recognised QuantTrade tabs)'),
                           browser)
            raise SystemExit("No recognised QuantTrade tabs. Run probe and verify the three URLs.")
        pages.sort(key=lambda item:0 if item[0]=='chartink_alerts' else 1 if item[0]=='chartink_dashboard' else 2)
        summary = capture_cycle(pages, json.loads((ROOT/'rules.json').read_text()), watchdog_status=watchdog_status(watchdog))
        watchdog_cycle(watchdog, summary, browser)
    print(f"Audit report: {write_audit_report()}")


class _WatchdogUnavailable:
    """Stand-in when the watchdog cannot be constructed: capture continues; the failure is visible in metadata."""
    enabled = False

    def __init__(self, error):
        self.error = f"{type(error).__name__}: {error}"

    def status(self):
        import alert_watchdog
        return {"identity": alert_watchdog.IDENTITY, "alarm": True, "watchdog_error": self.error}


def load_watchdog():
    """ALERT-WATCHDOG-V1 (OFF unless QUANTTRADE_ALERT_WATCHDOG=1). Construction errors never stop capture."""
    try:
        import alert_watchdog
        return alert_watchdog.from_env()
    except Exception as error:
        print(f"ALERT WATCHDOG unavailable (capture unaffected): {type(error).__name__}: {error}", file=sys.stderr)
        return _WatchdogUnavailable(error)


def watchdog_status(watchdog):
    """Status for snapshot metadata, evaluated before capture; never raises (Astra R1)."""
    try:
        return watchdog.status()
    except Exception as error:
        return {"identity": "ALERT-WATCHDOG-V1", "alarm": True, "status_error": f"{type(error).__name__}: {error}"}


def watchdog_cycle(watchdog, summary, browser):
    """ALERT-WATCHDOG-V1 per-cycle hook: observe, print the decision to stderr, make the one requested recovery attempt.
    Never raises into capture (a watchdog bug is printed, not propagated). Returns the decision or None."""
    if not getattr(watchdog, "enabled", False):
        return None
    try:
        decision = watchdog.observe(summary, datetime.now(timezone.utc))
        if decision and decision.get("alarm"):
            print(f"ALERT WATCHDOG ALARM: incident {decision.get('incident_id')} - {decision.get('consecutive_failures')} "
                  f"consecutive alert-source failures ({decision.get('category')}); action {decision['action']}", file=sys.stderr)
        if decision and decision["action"] == "RECOVER":
            print(f"ALERT WATCHDOG recovery attempt: {watchdog.recover(browser, decision)}", file=sys.stderr)
        return decision
    except Exception as error:
        print(f"ALERT WATCHDOG error (capture unaffected): {type(error).__name__}: {error}", file=sys.stderr)
        return None


def session_call_symbols(day: str) -> set[str]:
    """Symbols of every architecture call recorded for this IST session (open or exited)."""
    with snapshot_store.connect(DATABASE) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='architecture_calls'").fetchone():
            return set()
        return {str(r[0]).strip().upper() for r in db.execute('SELECT DISTINCT symbol FROM architecture_calls WHERE session=?', (day,)) if r[0]}


def capture_cycle(pages, rules, watchdog_status=None) -> dict:
    """Snapshot each recognised tab once; pages must be sorted alerts -> dashboard -> others.

    Under alert_first_v19 the dashboard keeps only candidate rows. Candidates are
    the alert confluences plus every call recorded this session, so positions that
    are already open keep their quotes. When the alert read failed this cycle the
    candidate list is incomplete, so the filter is switched off and every dashboard
    row is kept (more rows stored for those cycles only, but no position loses its
    quote and new confluences are still visible). The outcome is recorded in the
    dashboard snapshot's capture_metadata. TOP GAINER / TOP LOSER tables
    (UNFILTERED_DASHBOARD_FAMILIES) are never filtered.

    Returns the alert-source outcome for ALERT-WATCHDOG-V1 (return value only; capture behaviour is unchanged):
    alert_transport_ok (the page was read with no failed warning), alert_source_ok (transport ok AND the newest
    trigger is from the current IST session - a stale or empty feed is a source failure), alert_content_validated
    (source ok AND continuity AND the newest trigger was read from the page, not the prior watermark),
    alert_session_day, alert_content (the reader's evidence), alert_read_error (a candidate-build error is internal),
    alert_tabs (recognised alert tabs this cycle), alert_url_seen and read start/end (UTC).
    `watchdog_status` (None when the watchdog is OFF) is recorded in the dashboard capture_metadata.
    """
    candidate_symbols = set() if rules.get('strategy_engine')=='alert_first_v19' else None
    alert_read_ok, alert_read_error = False, 'chartink_alerts tab not captured this cycle'
    alert_transport_ok, alert_source_ok, alert_content_validated, stale_warning = False, False, False, None
    session_day = datetime.now(IST).date().isoformat()
    summary = dict(alert_tabs=sum(1 for s, _ in pages if s == 'chartink_alerts'), alert_url_seen=None,
                   alert_read_started_utc=None, alert_read_ended_utc=None, newest_trigger=None,
                   alert_session_day=session_day, alert_content=None)
    seen: set[str] = set()
    for source, page in pages:
        if source in seen:
            continue
        seen.add(source)
        if source=='chartink_alerts':
            summary.update(alert_url_seen=getattr(page, 'url', None), alert_read_started_utc=utc_now())
        try:
            dashboard_filter = None
            if source=='chartink_dashboard' and candidate_symbols is not None:
                candidate_symbols.update(session_call_symbols(datetime.now(IST).date().isoformat()))
                dashboard_filter = candidate_symbols if alert_read_ok else None
                if not alert_read_ok:
                    print(f"ALERT READ FAILED ({alert_read_error}); dashboard captured unfiltered this cycle", file=sys.stderr)
            item = snapshot_page(page, source, dashboard_filter)
            if source=='chartink_dashboard':
                item['capture_metadata'].update(alert_read_ok=alert_read_ok, alert_read_error=None if alert_read_ok else alert_read_error,
                                                candidate_filter=('off' if candidate_symbols is None else 'candidates' if alert_read_ok
                                                                  else 'disabled_alert_read_failed'))
                if watchdog_status is not None:
                    item['capture_metadata']['alert_watchdog'] = watchdog_status
            save_snapshot(item)
            if source=='chartink_alerts':
                failed = [w for w in item['capture_metadata'].get('warnings', []) if 'failed' in w]
                alert_read_ok, alert_read_error = not failed, '; '.join(failed) or None
                meta = item['capture_metadata']
                content = {k: meta.get(k) for k in ('day_selected', 'verified_date', 'continuity', 'newest_trigger',
                                                    'newest_trigger_source', 'watermark')}
                alert_transport_ok = alert_read_ok
                current = meta.get('day_selected') is True and meta.get('verified_date') == session_day
                alert_source_ok = alert_transport_ok and current
                alert_content_validated = (alert_source_ok and meta.get('continuity') is True
                                           and meta.get('newest_trigger_source') == 'PAGE' and bool(meta.get('newest_trigger')))
                if alert_transport_ok and not current:
                    stale_warning = '; '.join(w for w in meta.get('warnings', []) if 'session' in w) or \
                        f"stale session: newest trigger date {meta.get('verified_date')} is not {session_day}"
                summary.update(alert_read_ended_utc=utc_now(), newest_trigger=meta.get('newest_trigger'), alert_content=content)
                if candidate_symbols is not None:
                    try:
                        from captured_streams import alerts
                        from alert_first_strategy import confluences
                        with snapshot_store.connect(DATABASE) as db:
                            ledger=alerts(db,item['captured_at_utc'],rules)
                            candidate_symbols.update(s for s,events in ledger.items() if any(confluences(events,side,rules,item['captured_at_utc']) for side in ('long','short')))
                    except Exception as error:  # a candidate error must not cost the dashboard its quotes
                        alert_read_ok, alert_read_error = False, f"candidate build failed: {type(error).__name__}: {error}"
                        print(f"Alert candidates unavailable this cycle: {error}", file=sys.stderr)
            print(f"Saved {source}: {item['screenshot_path']}")
        except PlaywrightError as error:
            if source=='chartink_dashboard':raise
            if source=='chartink_alerts':
                alert_read_ok, alert_read_error = False, f"alert snapshot raised: {str(error).splitlines()[0][:200] if str(error) else type(error).__name__}"
                summary['alert_read_ended_utc'] = utc_now()
            print(f"Source unavailable this cycle: {source}: {error}")
    error = None if alert_read_ok else alert_read_error
    if alert_transport_ok and not alert_source_ok:
        error = stale_warning if not error else f"{stale_warning}; {error}"
    summary.update(alert_transport_ok=alert_transport_ok, alert_source_ok=alert_source_ok,
                   alert_content_validated=alert_content_validated, alert_read_error=error)
    return summary


if __name__ == "__main__":
    main()
