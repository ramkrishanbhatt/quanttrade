#!/usr/bin/env python3
"""Read-only deterministic QuantTrade evaluator.

It consumes only locally saved Playwright captures. Rules live in rules.json.
It does not fetch news, connect to a broker, submit orders, or infer missing
values. Run after each `quanttrade_playwright.py capture`.
"""

from __future__ import annotations

import json
import hashlib
import math
import os
from research_policy import classify, session_valid
import re
import sqlite3
import snapshot_store
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "quanttrade_evidence.sqlite3"
JSON_REPORT = ROOT / "latest_quanttrade_report.json"
RULES_PATH = Path(os.environ.get("QUANTTRADE_RULES", str(ROOT / "rules.json")))
RULES = json.loads(RULES_PATH.read_text(encoding="utf-8"))
SYMBOL_MAP = json.loads((ROOT / "symbol_map.json").read_text(encoding="utf-8"))


def number(value: Any) -> float | None:
    try:
        value = str(value).replace(",", "").replace("₹", "").strip()
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def clean_header(value: str) -> str:
    return re.sub(r"\s*Sort table by.*$", "", value.replace("\n", " "), flags=re.I).strip().lower()


def row_dict(headers: list[str], values: list[str]) -> dict[str, str]:
    return {clean_header(header): values[index] for index, header in enumerate(headers) if index < len(values)}


def value(row: dict[str, str], key: str) -> float | None:
    return number(row.get(key))


def all_required(*items: float | None) -> bool:
    return all(item is not None for item in items)


def long_groups(row: dict[str, str], rules: dict[str, Any]) -> dict[str, bool]:
    price, vwap, vwap15, st15 = (value(row, key) for key in ("price", "vwap", "15m vwap", "15m supertrend(7,3)"))
    close5, open5, ltp, open1 = (value(row, key) for key in ("5m close", "5m open", "ltp", "1m open"))
    buy1, sell1 = (value(row, key) for key in ("1m buy orders quantity", "1m sell order quantity"))
    ratio5, volume_ratio = (value(row, key) for key in ("5m buy/sell qty ratio", "vo 20 sma - v/smar"))
    structure = all_required(price, vwap, vwap15, st15) and price > vwap and price > vwap15 and price > st15
    momentum = all_required(close5, open5, ltp, open1) and close5 >= open5 and ltp >= open1
    flow = all_required(buy1, sell1) and buy1 > sell1
    participation = (
        (ratio5 is not None and ratio5 >= rules["minimum_5m_buy_sell_ratio"])
        or (volume_ratio is not None and volume_ratio >= rules["minimum_volume_ratio"])
    )
    return {"L-STRUCTURE": structure, "L-MOMENTUM": momentum, "L-FLOW": flow, "L-PARTICIPATION": participation}


def short_groups(row: dict[str, str], rules: dict[str, Any], families: list[str]) -> dict[str, bool]:
    price, vwap, vwap15, st15 = (value(row, key) for key in ("price", "vwap", "15m vwap", "15m supertrend(7,3)"))
    close5, open5, ltp, open1 = (value(row, key) for key in ("5m close", "5m open", "ltp", "1m open"))
    buy1, sell1 = (value(row, key) for key in ("1m buy orders quantity", "1m sell order quantity"))
    ratio5, volume_ratio = (value(row, key) for key in ("5m buy/sell qty ratio", "vo 20 sma - v/smar"))
    structure = all_required(price, vwap, vwap15, st15) and price < vwap and price < vwap15 and price < st15
    momentum = all_required(close5, open5, ltp, open1) and close5 <= open5 and ltp <= open1
    flow = all_required(buy1, sell1) and sell1 > buy1
    participation = (
        (ratio5 is not None and ratio5 <= rules["maximum_5m_buy_sell_ratio"])
        or (volume_ratio is not None and volume_ratio >= rules["minimum_volume_ratio"])
        or (rules.get("exhaustion_auto_participation", True)
            and "EXHAUSTION + SELLER DOMINANCE DETECTOR" in families)
    )
    return {"S-STRUCTURE": structure, "S-MOMENTUM": momentum, "S-FLOW": flow, "S-PARTICIPATION": participation}


def latest_snapshot(source: str) -> dict | None:
    """Newest snapshot row plus its payload (body_text, tables, links) loaded from the snapshot file."""
    with snapshot_store.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT * FROM browser_snapshots WHERE source=? ORDER BY id DESC LIMIT 1", (source,)
        ).fetchone()
        if row is None:
            return None
        record = dict(row)
        record.update(snapshot_store.payload(db, record["id"]))
        return record


def dashboard_data() -> tuple[dict[str, dict[str, dict[str, str]]], str, str]:
    snapshot = latest_snapshot("chartink_dashboard")
    if not snapshot:
        raise SystemExit("No dashboard capture found. Run quanttrade_playwright.py capture first.")
    widgets: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    for table in snapshot["tables"]:
        family = table.get("scanner_name")
        if not family or not table.get("headers"):
            continue
        for row in table.get("rows", []):
            parsed = row_dict(table["headers"], row)
            symbol = parsed.get("symbol", "").strip().upper()
            if symbol:
                widgets[family][symbol] = parsed
    bucket = snapshot["completed_bucket_text"] or snapshot["captured_at_utc"]
    return widgets, bucket, snapshot["captured_at_utc"]


def best_row(symbol: str, families: list[str], widgets: dict[str, dict[str, dict[str, str]]]) -> dict[str, str] | None:
    if conflicting_quotes(symbol, widgets):
        return None
    candidates = [widgets[family][symbol] for family in families if symbol in widgets.get(family, {})]
    if not candidates:
        return None
    return max(candidates, key=lambda item: sum(v not in ("", "NaN") for v in item.values()))


def conflicting_quotes(symbol, widgets):
    """Do not choose a convenient quote from asynchronously disagreeing widgets."""
    quotes = {value(rows[symbol], 'ltp') for rows in widgets.values() if symbol in rows}
    return len(quotes - {None}) > 1


def latest_symbol_row(symbol: str, widgets: dict[str, dict[str, dict[str, str]]]) -> dict[str, str] | None:
    """Find the latest visible quote for a retained card across all widgets.

    A lifecycle card may stop matching its entry families while its quote is
    still present in another scanner.  Using the last qualifying row in that
    case freezes ``Since call`` incorrectly, so retained cards use the most
    complete current row for the symbol without changing their fixed entry.
    """
    if conflicting_quotes(symbol, widgets):
        return None
    candidates = [rows[symbol] for rows in widgets.values() if symbol in rows]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: (
            value(item, "ltp") is not None or value(item, "price") is not None,
            sum(v not in ("", "NaN") for v in item.values()),
        ),
    )


def candidates(side: str, widgets: dict[str, dict[str, dict[str, str]]], audit=None) -> list[dict[str, Any]]:
    config = RULES[side]
    primary = config["primary_families"]
    occurrence: dict[str, list[str]] = defaultdict(list)
    for family in primary:
        for symbol in widgets.get(family, {}):
            occurrence[symbol].append(family)
    output: list[dict[str, Any]] = []
    for symbol, families in occurrence.items():
        def record(decision, reason, groups=None):
            if audit is not None:
                audit.append(dict(symbol=symbol, side=side, decision=decision,
                                  reason=reason, families=families, groups=groups))
        if len(families) < config["minimum_families"]:
            record('REJECT', 'INSUFFICIENT_PRIMARY_FAMILIES')
            continue
        conflicts = [family for family in config.get("conflict_families", []) if symbol in widgets.get(family, {})]
        if any(symbol in widgets.get(family, {}) for family in config.get('hard_conflict_families', [])):
            record('REJECT', 'HARD_SCANNER_CONFLICT')
            continue
        # A Long is invalidated by any live bearish conflict. A Short is
        # invalidated only by a *two-family* bullish confluence, matching V19.9.
        if (side == "long" and conflicts) or (side == "short" and len(conflicts) >= 2):
            record('REJECT', 'OPPOSING_SCANNER_CONFLUENCE')
            continue
        row = best_row(symbol, families, widgets)
        if not row:
            record('REJECT', 'MISSING_OR_CONFLICTING_QUOTE')
            continue
        groups = long_groups(row, config) if side == "long" else short_groups(row, config, families)
        if side == "short":
            ltp, stop = value(row, "ltp"), value(row, "prev 15m high")
            if not all_required(ltp, stop) or stop <= ltp:
                record('REJECT', 'INVALID_SHORT_STOP', groups)
                continue
        passed = sum(groups.values())
        confirmed = passed == 4
        # Keep a two-group structure-aligned confluence in the lifecycle as a
        # Grade 3 card. It is deliberately ranked below Grade 1/2, never
        # silently discarded, and can be studied at EOD.
        early = not confirmed and groups[list(groups)[0]] and passed >= 2
        minimum_core = int(config.get("minimum_core_groups", 2))
        if passed < minimum_core:
            record('REJECT', 'MANDATORY_CORE_GROUP_FAILED_OR_UNKNOWN', groups)
            continue
        if not (confirmed or early):
            record('REJECT', 'STRUCTURE_NOT_QUALIFIED', groups)
            continue
        research = None
        if config.get("research_policy"):
            research, rejection = classify(row, side, config["research_policy"])
            if rejection:
                record('REJECT', str(rejection), groups)
                continue
        record('TECHNICALLY_QUALIFIED', 'LIFECYCLE_AND_SESSION_CHECKS_PENDING', groups)
        output.append({
            "symbol": symbol,
            "state": "CONFIRMED" if confirmed else "EARLY",
            "families": families,
            "groups": groups,
            "row": row,
            "research": research,
        })
    ranked = sorted(output, key=lambda item: (-rule_grade(item, side)[1], item["symbol"]))
    if audit is not None:
        for symbol in sorted({s for rows in widgets.values() for s in rows} - set(occurrence)):
            audit.append(dict(symbol=symbol, side=side, decision='REJECT',
                              reason='NO_PRIMARY_SCANNER_FAMILY', families=[], groups=None))
    # Daily admission is enforced in the ledger. Never drop a currently valid
    # retained symbol merely because another symbol outranks it on a refresh.
    limit = None if config.get("max_daily_candidates") else config.get("max_candidates")
    return ranked[:int(limit)] if limit else ranked


def long_diamond_quality(item: dict[str, Any]) -> tuple[bool, str]:
    """Strict quality gate. Missing source data is a fail, never an assumption."""
    quality = RULES["long"]["diamond_quality"]
    row = item["row"]
    checks = {
        "families": len(item["families"]) >= quality["minimum_families"],
        "market cap": (value(row, "market cap") or -1) >= quality["minimum_market_cap"],
        "ttm eps": (value(row, "ttm eps") or -1) > quality["minimum_ttm_eps"],
        "roce": (value(row, "as roce") or -1) >= quality["minimum_roce"],
        "debt/equity": (value(row, "as debt/equity") is not None and value(row, "as debt/equity") <= quality["maximum_debt_equity"]),
        "volume ratio": (value(row, "vo 20 sma - v/smar") or -1) >= quality["minimum_volume_ratio"],
        "5m buy/sell": (value(row, "5m buy/sell qty ratio") or -1) >= quality["minimum_5m_buy_sell_ratio"],
    }
    failed = [name for name, passed in checks.items() if not passed]
    return not failed, "QUALITY PASS" if not failed else "FAIL: " + ", ".join(failed)


def parse_portfolio() -> list[dict[str, str]]:
    snapshot = latest_snapshot("axis_portfolio")
    if not snapshot:
        return []
    text = snapshot["body_text"]
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Axis' full portfolio view is rendered as divs rather than a semantic
    # HTML table. Its text order is nevertheless stable and broker-owned.
    try:
        start = lines.index("Scrip Name") + 8
        rows = []
        position = start
        while position + 9 < len(lines) and re.fullmatch(r"[A-Z0-9&-]+", lines[position]):
            symbol, ltp, quantity, average, invested, current, overall, overall_pct, today, today_pct = lines[position:position + 10]
            # Reject shifted headers / order-page layouts instead of parsing
            # DELIVERY, percentages or action labels as holdings. LTP / Avg Price
            # may or may not carry '₹' (Axis dropped it on 2026-11-03); they must
            # be plain prices, quantity positive, and Overall % bracketed.
            price = lambda x: re.fullmatch(r"₹?[\d,]+(?:\.\d+)?", x) is not None
            if not price(ltp) or not price(average) or value({'v':quantity},'v') is None or value({'v':quantity},'v')<=0 \
                    or not re.fullmatch(r"\([+-]?[\d.,]+%\)", overall_pct):
                break
            rows.append({
                "symbol": symbol, "quantity": quantity, "average_price": average.replace("₹", ""),
                "broker_ltp": ltp.replace("₹", ""), "invested_value": invested,
                "current_value": current, "overall_pnl": overall, "overall_pnl_pct": overall_pct,
                "today_pnl": today, "today_pnl_pct": today_pct,
            })
            position += 10
        if rows:
            return rows
    except ValueError:
        pass
    # Axis direct compact holding cards: SYMBOL, exchange, Qty N @ AVG, ₹ LTP.
    pattern = re.compile(
        r"(?m)^([A-Z0-9&-]+)\s*\n(?:NSE|BSE)\s*\nQty\s+(\d+)\s+@\s+([\d,.]+)\s*\n₹([\d,.]+)"
    )
    return [
        {"symbol": item[0], "quantity": item[1], "average_price": item[2], "broker_ltp": item[3]}
        for item in pattern.findall(text)
    ]


def parse_portfolio_summary() -> dict[str, str]:
    """Read the portfolio totals shown by Axis Direct; never derive them."""
    snapshot = latest_snapshot("axis_portfolio")
    if not snapshot:
        return {}
    lines = [line.strip() for line in snapshot["body_text"].splitlines() if line.strip()]

    def value_after(label: str) -> str | None:
        try:
            index = lines.index(label) + 1
            raw = lines[index]
            # Axis occasionally wraps the two decimal digits of Current Value.
            if raw.endswith(".") and index + 1 < len(lines) and re.fullmatch(r"\d{1,2}", lines[index + 1]):
                raw += lines[index + 1]
            return raw
        except (ValueError, IndexError):
            return None

    return {
        "current_value": value_after("Current Value") or "NOT AVAILABLE",
        "overall_pnl": value_after("Overall P&L") or "NOT AVAILABLE",
        "today_pnl": value_after("Today's P&L") or "NOT AVAILABLE",
        "invested_value": value_after("Invested") or "NOT AVAILABLE",
    }


def fmt(value: str | None) -> str:
    return value if value not in (None, "") else "NOT AVAILABLE"


def markdown_table(headers: list[str], rows: list[list[str]], empty: str) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    if not rows:
        lines.append("| " + " | ".join([empty] + ["—"] * (len(headers) - 1)) + " |")
    else:
        lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def update_ledger(items: list[dict[str, Any]], side: str, bucket: str, observed_at: str) -> dict[str, str]:
    with snapshot_store.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            """CREATE TABLE IF NOT EXISTS signal_ledger (
                side TEXT NOT NULL, symbol TEXT NOT NULL, first_seen_utc TEXT NOT NULL,
                last_seen_utc TEXT NOT NULL, latest_bucket_text TEXT NOT NULL,
                PRIMARY KEY(side, symbol))"""
        )
        for item in items:
            db.execute(
                """INSERT INTO signal_ledger(side,symbol,first_seen_utc,last_seen_utc,latest_bucket_text)
                VALUES(?,?,?,?,?)
                ON CONFLICT(side,symbol) DO UPDATE SET
                first_seen_utc=CASE WHEN excluded.first_seen_utc < signal_ledger.first_seen_utc
                    THEN excluded.first_seen_utc ELSE signal_ledger.first_seen_utc END,
                last_seen_utc=excluded.last_seen_utc,
                latest_bucket_text=excluded.latest_bucket_text""",
                (side, item["symbol"], observed_at, observed_at, bucket),
            )
        return {
            row["symbol"]: row["first_seen_utc"]
            for row in db.execute("SELECT symbol,first_seen_utc FROM signal_ledger WHERE side=?", (side,))
        }


IST = ZoneInfo("Asia/Kolkata")


def session_key(observed_at: str) -> str:
    """Use an India-market calendar day so opportunities never leak into tomorrow."""
    timestamp = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    return timestamp.astimezone(IST).date().isoformat()


def ist_time(observed_at: str | None) -> str:
    """Display evidence time in India time without changing its UTC source."""
    if not observed_at:
        return "NOT AVAILABLE"
    try:
        timestamp = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        return timestamp.astimezone(IST).strftime("%d %b %Y, %I:%M:%S %p IST")
    except ValueError:
        return observed_at


def supplemental_groups(row: dict[str, str], side: str) -> dict[str, bool]:
    """Use additional visible dashboard columns as ranking evidence only.

    Missing values never pass a check and none of these supplemental groups can
    override the four deterministic entry groups.
    """
    price = value(row, "price") or value(row, "ltp")
    ema20, ema50, daily_st = value(row, "ema 20"), value(row, "ema 50"), value(row, "supertrend(7,3)")
    daily_ratio = value(row, "daily buy/sell qty ratio")
    buy_avg, sell_avg = value(row, "daily buy avg qty"), value(row, "daily sell avg qty")
    rsi, adx, relative = value(row, "rsi"), value(row, "adx 14"), value(row, "stock vs sector %")
    eps, roce, debt = value(row, "ttm eps"), value(row, "as roce"), value(row, "as debt/equity")
    volume, volume20 = value(row, "daily volume"), value(row, "daily avg vol 20d")
    if side == "long":
        return {
            "Trend support": all_required(price, ema20, ema50, daily_st) and price > ema20 and ema20 >= ema50 and price > daily_st,
            "Daily flow": (daily_ratio is not None and daily_ratio >= 1.0) or (all_required(buy_avg, sell_avg) and buy_avg > sell_avg),
            "Strength": all_required(rsi, adx) and 55 <= rsi <= 85 and adx >= 20,
            "Fundamental quality": all_required(eps, roce, debt) and eps > 0 and roce >= 10 and debt <= 1,
            "Liquidity": all_required(volume, volume20) and volume >= volume20,
        }
    return {
        "Trend support": all_required(price, ema20, ema50, daily_st) and price < ema20 and ema20 <= ema50 and price < daily_st,
        "Daily flow": (daily_ratio is not None and daily_ratio <= 1.0) or (all_required(buy_avg, sell_avg) and sell_avg > buy_avg),
        "Strength": all_required(rsi, adx) and rsi <= 45 and adx >= 20,
        "Liquidity": all_required(volume, volume20) and volume >= volume20,
    }


def rule_grade(item: dict[str, Any], side: str) -> tuple[int, int, list[str], list[str]]:
    """Rank deterministic rule groups without hiding lower-confidence cards."""
    core_passed = [name for name, passed in item["groups"].items() if passed]
    support = supplemental_groups(item["row"], side)
    support_passed = [name for name, passed in support.items() if passed]
    family_count = len(item["families"])
    core_count = len(core_passed)
    if core_count == 4 and family_count >= 3:
        grade = 1
    elif core_count >= 3 and family_count >= 2:
        grade = 2
    else:
        grade = 3
    # Core groups dominate; visible higher-timeframe, liquidity and quality
    # fields only break ties between otherwise comparable opportunities.
    score = core_count * 25 + min(family_count, 5) * 7 + len(support_passed) * 3
    return grade, score, core_passed, support_passed


def item_payload(item: dict[str, Any], side: str, quality: str | None = None) -> dict[str, Any]:
    """A compact, auditable snapshot kept with each intraday opportunity."""
    row = item["row"]
    grade, score, core_passed, support_passed = rule_grade(item, side)
    return {
        "symbol": item["symbol"],
        "side": side,
        "signal_state": item["state"],
        "rules_version": RULES.get("version", "production-rules.json"),
        "research": item.get("research"),
        "ltp": fmt(row.get("ltp") or row.get("price")),
        "percent_change": fmt(row.get("% change")),
        "quantity": fmt(row.get("daily buy avg qty") if side == "long" else row.get("daily sell avg qty")),
        "stop": fmt(row.get("15m vwap") if side == "long" else row.get("prev 15m high")),
        "families": item["families"],
        "passed_groups": core_passed,
        "support_groups": support_passed,
        "grade": grade,
        "rank_score": score,
        "rule_set": f"GRADE {grade} · {len(core_passed)}/4 core groups · {len(item['families'])} family confluence",
        "quality": quality,
    }


def ensure_opportunity_ledger(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS opportunity_ledger (
            session_date TEXT NOT NULL,
            side TEXT NOT NULL,
            symbol TEXT NOT NULL,
            first_seen_utc TEXT NOT NULL,
            last_seen_utc TEXT NOT NULL,
            latest_bucket_text TEXT NOT NULL,
            lifecycle_status TEXT NOT NULL,
            last_payload_json TEXT NOT NULL,
            entry_ready_utc TEXT,
            entry_ltp REAL,
            entry_range_low REAL,
            entry_range_high REAL,
            trailing_stop REAL,
            PRIMARY KEY(session_date, side, symbol)
        )"""
    )
    # Add the lifecycle price fields to databases created by earlier versions.
    existing = {row[1] for row in db.execute("PRAGMA table_info(opportunity_ledger)")}
    for name, data_type in (
        ("entry_ready_utc", "TEXT"), ("entry_ltp", "REAL"),
        ("entry_range_low", "REAL"), ("entry_range_high", "REAL"),
        ("trailing_stop", "REAL"),
        ("trailing_history_json", "TEXT"),
    ):
        if name not in existing:
            db.execute(f"ALTER TABLE opportunity_ledger ADD COLUMN {name} {data_type}")


def lifecycle_status_for(item: dict[str, Any], side: str, was_ready: bool) -> tuple[str, str | None]:
    """States describe evidence only; none of them represent a placed trade."""
    grade, _, _, _ = rule_grade(item, side)
    if side == "long":
        quality_pass, quality = long_diamond_quality(item)
        quality_label = "QUALITY PASS" if quality_pass else "QUALITY TAG — " + quality.replace("FAIL: ", "mixed: ")
        return (f"ACTIVE — GRADE {grade}" if was_ready else f"ENTRY READY — GRADE {grade}"), quality_label
    return (f"ACTIVE — GRADE {grade} — RESEARCH" if was_ready else f"ENTRY READY — GRADE {grade} — RESEARCH"), None


def entry_reference(item: dict[str, Any], side: str) -> tuple[float | None, float | None, float | None, float | None]:
    """Immutable reference range: the 5m candle that first became entry-ready.

    This is stored evidence, not an order price or a trade recommendation.
    """
    row = item["row"]
    ltp = value(row, "ltp") or value(row, "price")
    low, high = value(row, "5m low"), value(row, "5m high")
    if ltp is not None:
        low = min(low, ltp) if low is not None else ltp
        high = max(high, ltp) if high is not None else ltp
    stop = value(row, "15m vwap") if side == "long" else value(row, "prev 15m high")
    return ltp, low, high, stop


def update_opportunity_ledger(
    side: str,
    items: list[dict[str, Any]],
    widgets: dict[str, dict[str, dict[str, str]]],
    bucket: str,
    observed_at: str,
) -> list[dict[str, Any]]:
    """Keep an opportunity visible for its complete market day.

    Current candidates advance their state. A previous candidate that loses its
    entry conditions remains visible as ENTRY DELAYED; a visible opposing family
    moves it to EXIT REVIEW. Nothing is deleted during the session.
    """
    market_day = session_key(observed_at)
    config = RULES[side]
    active_symbols = set()
    with snapshot_store.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        ensure_opportunity_ledger(db)
        db.execute('CREATE TABLE IF NOT EXISTS research_call_events (session_date TEXT, side TEXT, symbol TEXT, observed_at TEXT, rules_version TEXT, payload_json TEXT, PRIMARY KEY(session_date,side,symbol))')
        db.execute('CREATE TABLE IF NOT EXISTS research_exit_events (session_date TEXT, side TEXT, symbol TEXT, observed_at TEXT, ltp REAL, prior_stop REAL, PRIMARY KEY(session_date,side,symbol))')
        # First observed exit is immutable. This is a signal mark, never a fill.
        db.execute('CREATE TABLE IF NOT EXISTS research_exit_reasons (session_date TEXT, side TEXT, symbol TEXT, reason TEXT, PRIMARY KEY(session_date,side,symbol))')
        exits = {r['symbol']: dict(r) for r in db.execute(
            'SELECT * FROM research_exit_events WHERE session_date=? AND side=?', (market_day, side))}
        admitted = db.execute('SELECT COUNT(*) FROM opportunity_ledger WHERE session_date=? AND side=?', (market_day, side)).fetchone()[0]
        valid_capture = not config.get('research_policy') or session_valid(observed_at, bucket)
        for item in items:
            previous = db.execute(
                "SELECT lifecycle_status,entry_ready_utc,entry_ltp,entry_range_low,entry_range_high,trailing_stop,trailing_history_json FROM opportunity_ledger "
                "WHERE session_date=? AND side=? AND symbol=?",
                (market_day, side, item["symbol"]),
            ).fetchone()
            if not valid_capture:
                continue
            if previous is None:
                cutoff = config.get('last_new_call_ist')
                if cutoff and datetime.fromisoformat(observed_at).astimezone(IST).strftime('%H:%M') >= cutoff:
                    continue
                daily_limit = config.get('max_daily_candidates')
                if daily_limit is not None and admitted >= daily_limit:
                    continue
                admitted += 1
            active_symbols.add(item["symbol"])
            was_ready = bool(previous and previous["entry_ready_utc"])
            status, quality = lifecycle_status_for(item, side, was_ready)
            payload = item_payload(item, side, quality)
            is_ready = status.startswith("ENTRY READY") or status.startswith("ACTIVE")
            current_ltp, range_low, range_high, current_stop = entry_reference(item, side)
            entry_time = previous["entry_ready_utc"] if previous else None
            entry_ltp = previous["entry_ltp"] if previous else None
            stored_low = previous["entry_range_low"] if previous else None
            stored_high = previous["entry_range_high"] if previous else None
            prior_trailing = previous["trailing_stop"] if previous else None
            prior_status = previous["lifecycle_status"] if previous else ""
            stop_hit = bool(previous and current_ltp is not None and prior_trailing is not None and
                            ((side == 'long' and current_ltp <= prior_trailing) or
                             (side == 'short' and current_ltp >= prior_trailing)))
            terminal = item['symbol'] in exits or 'TRAIL SL HIT' in prior_status or stop_hit
            trail_history = json.loads(previous["trailing_history_json"] or "[]") if previous else []
            if is_ready and entry_time is None:
                entry_time, entry_ltp = observed_at, current_ltp
                stored_low, stored_high = range_low, range_high
            # A trail only moves in the favourable direction while evidence is current.
            trailing = prior_trailing
            if is_ready and not terminal and current_stop is not None:
                if trailing is None:
                    trailing = current_stop
                elif side == "long":
                    trailing = max(trailing, current_stop)
                else:
                    trailing = min(trailing, current_stop)
            if trailing is not None and trailing != prior_trailing:
                trail_history.append({"observed_at_utc": observed_at, "trail_stop": trailing})
            # A recorded stop cross is terminal for this session's evidence
            # card. It remains visible and grey rather than being re-promoted
            # by a later scanner refresh.
            if terminal:
                status = prior_status if item['symbol'] in exits else "TRAIL SL HIT — REVIEW"
                if 'EXIT' not in status and 'TRAIL SL HIT' not in status:
                    status = 'EXIT SIGNAL RECORDED — REVIEW'
            if stop_hit and 'TRAIL SL HIT' not in prior_status:
                db.execute('INSERT OR IGNORE INTO research_exit_events VALUES(?,?,?,?,?,?)',
                           (market_day, side, item['symbol'], observed_at, current_ltp, prior_trailing))
            if previous is None:
                db.execute('INSERT OR IGNORE INTO research_call_events VALUES(?,?,?,?,?,?)',
                           (market_day, side, item['symbol'], observed_at, RULES.get('version','legacy'),
                            json.dumps(dict(payload, entry_ltp=entry_ltp, entry_low=stored_low, entry_high=stored_high, initial_stop=trailing))))
            db.execute(
                """INSERT INTO opportunity_ledger(
                    session_date,side,symbol,first_seen_utc,last_seen_utc,
                    latest_bucket_text,lifecycle_status,last_payload_json,
                    entry_ready_utc,entry_ltp,entry_range_low,entry_range_high,trailing_stop,trailing_history_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(session_date,side,symbol) DO UPDATE SET
                    last_seen_utc=excluded.last_seen_utc,
                    latest_bucket_text=excluded.latest_bucket_text,
                    lifecycle_status=excluded.lifecycle_status,
                    last_payload_json=excluded.last_payload_json,
                    entry_ready_utc=COALESCE(opportunity_ledger.entry_ready_utc,excluded.entry_ready_utc),
                    entry_ltp=COALESCE(opportunity_ledger.entry_ltp,excluded.entry_ltp),
                    entry_range_low=COALESCE(opportunity_ledger.entry_range_low,excluded.entry_range_low),
                    entry_range_high=COALESCE(opportunity_ledger.entry_range_high,excluded.entry_range_high),
                    trailing_stop=COALESCE(excluded.trailing_stop,opportunity_ledger.trailing_stop),
                    trailing_history_json=excluded.trailing_history_json""",
                (market_day, side, item["symbol"], observed_at, observed_at,
                 bucket, status, json.dumps(payload), entry_time, entry_ltp,
                 stored_low, stored_high, trailing, json.dumps(trail_history)),
            )

        stored = db.execute(
            "SELECT * FROM opportunity_ledger WHERE session_date=? AND side=?",
            (market_day, side),
        ).fetchall()
        for record in stored:
            symbol = record["symbol"]
            if symbol in active_symbols:
                continue
            # Keep the retained card's quote current even after its entry
            # families disappear from the latest dashboard snapshot.  The
            # entry LTP/range remain immutable; only the live quote fields
            # are refreshed for correct Since-call performance.
            current_row = latest_symbol_row(symbol, widgets) if valid_capture else None
            retained_payload = json.loads(record["last_payload_json"])
            retained_payload['quote_stale'] = current_row is None
            if current_row:
                current_ltp = current_row.get("ltp") or current_row.get("price")
                current_change = current_row.get("% change")
                if current_ltp not in (None, ""):
                    retained_payload["ltp"] = current_ltp
                if current_change not in (None, ""):
                    retained_payload["percent_change"] = current_change
                db.execute(
                    "UPDATE opportunity_ledger SET last_payload_json=?, last_seen_utc=? "
                    "WHERE session_date=? AND side=? AND symbol=?",
                    (json.dumps(retained_payload), observed_at, market_day, side, symbol),
                )
            opposing = [family for family in config.get("conflict_families", []) if symbol in widgets.get(family, {})]
            quote = number(current_row.get('ltp')) if current_row else None
            stop = record['trailing_stop']
            hit = quote is not None and stop is not None and ((side=='long' and quote<=stop) or (side=='short' and quote>=stop))
            if symbol in exits:
                status = record['lifecycle_status']
                if 'EXIT' not in status and 'TRAIL SL HIT' not in status:
                    status = 'EXIT SIGNAL RECORDED — REVIEW'
            elif 'TRAIL SL HIT' in record['lifecycle_status'] or hit:
                status = 'TRAIL SL HIT — REVIEW'
                if hit and 'TRAIL SL HIT' not in record['lifecycle_status']:
                    db.execute('INSERT OR IGNORE INTO research_exit_events VALUES(?,?,?,?,?,?)',
                               (market_day, side, symbol, observed_at, quote, stop))
            elif current_row is None:
                status = 'DATA STALE — REVIEW'
            elif (side == "long" and opposing) or (side == "short" and
                    (len(opposing) >= 2 or any(f in opposing for f in config.get('hard_conflict_families', [])))):
                status = "EXIT REVIEW — OPPOSING SIGNAL"
                if quote is not None and quote > 0:
                    db.execute('INSERT OR IGNORE INTO research_exit_events VALUES(?,?,?,?,?,?)',
                               (market_day, side, symbol, observed_at, quote, stop))
                    db.execute('INSERT OR IGNORE INTO research_exit_reasons VALUES(?,?,?,?)',
                               (market_day, side, symbol, status))
            else:
                status = "WATCH — QUALIFICATION LOST"
            db.execute('UPDATE opportunity_ledger SET last_payload_json=? WHERE session_date=? AND side=? AND symbol=?',
                       (json.dumps(retained_payload), market_day, side, symbol))
            db.execute(
                "UPDATE opportunity_ledger SET lifecycle_status=?, latest_bucket_text=? WHERE session_date=? AND side=? AND symbol=?",
                (status, bucket, market_day, side, symbol),
            )

        results = db.execute(
            """SELECT * FROM opportunity_ledger WHERE session_date=? AND side=?
            ORDER BY CASE lifecycle_status
                WHEN 'ENTRY READY' THEN 0
                WHEN 'ENTRY READY — RESEARCH' THEN 0
                WHEN 'ACTIVE — VALID' THEN 1
                WHEN 'ACTIVE — VALID — RESEARCH' THEN 1
                WHEN 'WATCH — QUALITY FILTER' THEN 2
                WHEN 'WATCH — TECHNICAL BUILD' THEN 3
                WHEN 'ENTRY DELAYED — SIGNAL NOT CURRENT' THEN 4
                WHEN 'ENTRY DELAYED — SIGNAL WEAKENED' THEN 4
                WHEN 'EXIT REVIEW — OPPOSING SIGNAL' THEN 5
                WHEN 'TRAIL SL HIT — REVIEW' THEN 6
                ELSE 7 END,
            last_seen_utc DESC""",
            (market_day, side),
        ).fetchall()
        exits = {r['symbol']: dict(r) for r in db.execute(
            'SELECT * FROM research_exit_events WHERE session_date=? AND side=?', (market_day, side))}
        entry_versions = {r['symbol']: r['rules_version'] for r in db.execute(
            'SELECT symbol,rules_version FROM research_call_events WHERE session_date=? AND side=?', (market_day, side))}

    output = []
    for record in results:
        payload = json.loads(record["last_payload_json"])
        payload['monitoring_rules_version'] = RULES.get('version')
        payload['rules_version'] = entry_versions.get(record['symbol'], payload.get('rules_version'))
        payload.update({
            "first_observed_capture": record["first_seen_utc"],
            "last_observed_capture": record["last_seen_utc"],
            "latest_bucket": record["latest_bucket_text"],
            "lifecycle_status": record["lifecycle_status"],
            "entry_time": record["entry_ready_utc"],
            "entry_ltp": record["entry_ltp"],
            "entry_range_low": record["entry_range_low"],
            "entry_range_high": record["entry_range_high"],
            "trailing_stop": record["trailing_stop"],
            "trailing_history": json.loads(record["trailing_history_json"] or "[]"),
            "first_observed_ist": ist_time(record["first_seen_utc"]),
            "last_observed_ist": ist_time(record["last_seen_utc"]),
            "entry_time_ist": ist_time(record["entry_ready_utc"]),
        })
        live_ltp = number(payload.get("ltp"))
        entry_ltp = record["entry_ltp"]
        if live_ltp is not None and entry_ltp not in (None, 0):
            gain = ((live_ltp - entry_ltp) / entry_ltp) * 100
            payload["gain_since_entry_pct"] = round(gain if side == "long" else -gain, 2)
        else:
            payload["gain_since_entry_pct"] = None
        payload['market_since_entry_pct'] = payload['gain_since_entry_pct']
        exit_event = exits.get(record['symbol'])
        payload['return_frozen'] = bool(exit_event)
        payload['return_basis'] = 'OBSERVED EXIT SIGNAL — NOT A FILL' if exit_event else 'LAST OBSERVED QUOTE'
        if exit_event:
            payload['exit_signal_ltp'] = exit_event['ltp']
            payload['exit_signal_time_ist'] = ist_time(exit_event['observed_at'])
            exit_price = number(exit_event['ltp'])
            payload['gain_since_entry_pct'] = (round((exit_price / entry_ltp - 1) *
                (100 if side == 'long' else -100), 2) if exit_price is not None and entry_ltp else None)
        payload["trail_history_ist"] = [
            {"time": ist_time(event.get("observed_at_utc")), "trail_stop": event.get("trail_stop")}
            for event in payload["trailing_history"]
        ]
        output.append(payload)
    def strength(item: dict[str, Any]) -> tuple[int, int, str]:
        status = item.get("lifecycle_status", "")
        terminal = 1 if ("REVIEW" in status or "TRAIL SL HIT" in status) else 0
        return (terminal, -int(item.get("rank_score", 0)), item.get("symbol", ""))
    return sorted(output, key=strength)


def architecture_report(widgets, bucket, observed_at):
    from architecture_strategy import run
    import paper_quantity
    # PAPER_LIQUIDITY_MAX_V1 (absent policy -> None -> legacy immediate entries). No network before existing calls run.
    sizing_policy=paper_quantity.load_policy(datetime.fromisoformat(observed_at))
    with snapshot_store.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        watchlist=[]
        if RULES.get('strategy_engine')=='alert_first_v19':
            from alert_first_strategy import run as alert_run
            # v20.1 always; further paper shadows only when the owner places an approved file in rules_active_shadows/
            shadows=[]
            for shadow_path in (ROOT/'rules_shadow.json',*sorted((ROOT/'rules_active_shadows').glob('*.json'))):
                if not shadow_path.exists():continue
                try:
                    shadow=json.loads(shadow_path.read_text())
                    if shadow.get('shadow'):shadows.append((shadow_path,shadow))
                except Exception as error:
                    print('shadow engine skipped:',shadow_path.name,error)
            # Each active ledger is advanced only by its own pass (2026-10-23 fix; see alert_first_strategy.run).
            active={hashlib.sha256(json.dumps(c,sort_keys=True).encode()).hexdigest() for c in [RULES]+[s for _,s in shadows]}
            calls,diagnostics,digest,watchlist=alert_run(db,widgets,observed_at,bucket,RULES,active_hashes=active,paper_sizer=sizing_policy)
            for shadow_path,shadow in shadows:  # parallel paper ledgers (own config hash); never break the main engine
                try:
                    alert_run(db,widgets,observed_at,bucket,shadow,active_hashes=active,paper_sizer=sizing_policy)
                except Exception as error:
                    print('shadow engine skipped:',shadow_path.name,error)
        else:
            calls, diagnostics, digest = run(db, widgets, observed_at, bucket, RULES, paper_sizer=sizing_policy)
        if sizing_policy:
            # R3: every version's existing calls were advanced above; commit, THEN the entry-only capacity request.
            import paper_reservation
            db.commit()
            try:
                here=Path(__file__).parent
                ident=paper_quantity.identity(sizing_policy,[here/'paper_quantity.py',here/'paper_reservation.py'])
                paper_reservation.size_pending(db,lambda s,t:paper_quantity.RemoteSizer(s,t,sizing_policy),identity=ident)
            except Exception as error:   # sizing never breaks the capture; reservations stay AWAITING_SIZE / expire
                print('paper sizing skipped:',type(error).__name__,error)
        day = session_key(observed_at)
        legacy=[]
        # Read the prior engine's evidence for the History tab. Never rewrite it
        # under the new rules or apply the new trailing policy retrospectively.
        for record in db.execute('SELECT * FROM opportunity_ledger WHERE session_date=?',(day,)):
            payload=json.loads(record['last_payload_json'])
            original=db.execute('SELECT rules_version,payload_json FROM research_call_events WHERE session_date=? AND side=? AND symbol=?',(day,record['side'],record['symbol'])).fetchone()
            exit_event=db.execute('SELECT observed_at,ltp FROM research_exit_events WHERE session_date=? AND side=? AND symbol=?',(day,record['side'],record['symbol'])).fetchone()
            entry=record['entry_ltp'];quote=number(payload.get('ltp'));sign=1 if record['side']=='long' else -1
            original_payload=json.loads(original['payload_json']) if original else payload
            payload.update(symbol=record['symbol'],side=record['side'],session_date=day,
                rules_version=original['rules_version'] if original else 'legacy',
                grade=original_payload.get('grade'),families=original_payload.get('families',[]),
                rank_score=original_payload.get('rank_score'),entry_ltp=entry,
                entry_time=record['entry_ready_utc'],entry_range_low=record['entry_range_low'],entry_range_high=record['entry_range_high'],
                initial_stop=original_payload.get('initial_stop'),trailing_stop=record['trailing_stop'],
                trailing_history=json.loads(record['trailing_history_json'] or '[]'),
                first_observed_capture=record['first_seen_utc'],last_observed_capture=record['last_seen_utc'],
                lifecycle_status=record['lifecycle_status'],quote_stale=True,legacy=True,
                quantity=None,quantity_basis='User fill/size not recorded',
                technical=latest_symbol_row(record['symbol'],widgets) or {},return_frozen=bool(exit_event),
                gain_since_entry_pct=sign*((exit_event['ltp'] if exit_event else quote)/entry-1)*100 if entry and (exit_event or quote) else None)
            if exit_event:
                payload.update(exit_signal_ltp=exit_event['ltp'],exit_signal_time=exit_event['observed_at'],after_exit_pct=sign*(quote/exit_event['ltp']-1)*100 if quote else None)
            legacy.append(payload)
    for c in calls:
        c['session_date']=day
    portfolio=parse_portfolio()
    portfolio_data=[dict(symbol=h['symbol'],ltp=h['broker_ltp'],quantity=h['quantity'],average_price=h['average_price'],overall_pnl=h.get('overall_pnl'),current_value=h.get('current_value'),action='REVIEW',dashboard_symbol=SYMBOL_MAP.get(h['symbol'])) for h in portfolio]
    indices=[]
    for name,aliases in [('NIFTY 50',['NIFTY','NIFTY50']),('BANK NIFTY',['BANKNIFTY','NIFTYBANK']),('SENSEX',['SENSEX']),('INDIA VIX',['INDIAVIX'])]:
        found=next(((sym,latest_symbol_row(sym,widgets)) for sym in aliases if any(sym in w for w in widgets.values())),None)
        row=found[1] if found else None
        indices.append(dict(name=name,ltp=value(row,'ltp') if row else None,change=value(row,'% change') if row else None,asof=observed_at,source='Captured Chartink row' if row else 'UNAVAILABLE'))
    payload=dict(title='QuantTrade AI · Personal trading workspace',session_date=day,
        rules_file=str(RULES_PATH),rules_version=RULES['version'],rules_hash=digest,rules_mode='SNAPSHOT RESEARCH',
        strategy_effective_from=RULES['effective_from_session'],captured_at_utc=observed_at,bucket=bucket,
        session_valid=session_valid(observed_at,bucket),long_lifecycle=[c for c in calls if c['side']=='long'],
        short_lifecycle=[c for c in calls if c['side']=='short'],history=legacy,
        portfolio=portfolio_data,portfolio_summary=parse_portfolio_summary(),indices=indices,
        scanner_inventory=[dict(name=f,rows=len(r)) for f,r in widgets.items()],
        decision_diagnostics=diagnostics,architecture=RULES['architecture'],confluence={s:RULES[s]['confluence'] for s in ('long','short')},
        market_regime='UNKNOWN',sector_context='UNKNOWN',verified_news='UNKNOWN',broker_connected=False,
        column_filter=RULES.get('column_filter'),catalyst_filter=RULES.get('catalyst_filter'))
    from captured_streams import context
    with snapshot_store.connect(DATABASE) as source_db:
        payload['external_context']=context(source_db,observed_at)
        payload['scanner_fires']=[dict(symbol=s,family=f,triggered_at=t,declared_count=d,enumerated_count=e) for s,f,t,d,e in source_db.execute('SELECT symbol,family,triggered,declared_count,enumerated_count FROM captured_alert_baseline WHERE session=? AND first_captured<=? ORDER BY triggered DESC LIMIT 60',(day,observed_at))]
    payload['grouped_scoring']=RULES.get('grouped_scoring')
    payload['watchlist']=watchlist
    payload['alert_first_policy']=RULES.get('alert_first')
    with snapshot_store.connect(DATABASE) as audit_db:
        meta_column=any(r[1]=='capture_metadata_json' for r in audit_db.execute('PRAGMA table_info(browser_snapshots)'))
        query='SELECT captured_at_utc,'+('capture_metadata_json' if meta_column else "'{}'")+" FROM browser_snapshots WHERE source='chartink_alerts' AND captured_at_utc<=? ORDER BY id DESC LIMIT 1"
        audit=audit_db.execute(query,(observed_at,)).fetchone()
        payload['alert_history_audit']=dict(captured_at=audit[0],metadata=json.loads(audit[1]),coverage=('AVAILABLE PAGES READ / SOURCE CAPPED' if json.loads(audit[1]).get('source_capped') else 'VERIFIED PAGE COVERAGE') if json.loads(audit[1]).get('day_selected') and json.loads(audit[1]).get('pagination_complete') else 'NOT VERIFIED / PARTIAL') if audit else dict(coverage='NOT AVAILABLE')
    mc_indices=payload['external_context']['market'].get('indices',[])
    for index in payload['indices']:
        if index['ltp'] is None:
            fallback=next((r for r in mc_indices if r['name']==index['name']),None)
            if fallback:index.update(fallback)
    temporary=JSON_REPORT.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(payload,indent=2),encoding='utf-8');temporary.replace(JSON_REPORT)
    target=ROOT/'latest_quanttrade_report.md'
    target.write_text('# QuantTrade — volume confluence model\n\nVersion '+RULES['version']+'; effective '+RULES['effective_from_session']+'.\n\nNew-model calls: '+str(len(calls))+'. Prior-version history: '+str(len(legacy))+'.\n\nSnapshot research; no broker execution.\n')
    return target


def report() -> Path:
    widgets, bucket, observed_at = dashboard_data()
    if RULES.get('strategy_engine') in ('architecture_v1','alert_first_v19'):
        return architecture_report(widgets,bucket,observed_at)
    evaluation_audit = []
    all_longs, all_shorts = candidates("long", widgets, evaluation_audit), candidates("short", widgets, evaluation_audit)
    longs = [item for item in all_longs if item["state"] == "CONFIRMED" and long_diamond_quality(item)[0]]
    shorts = [item for item in all_shorts if item["state"] == "CONFIRMED"]
    # The lifecycle uses all qualified technical candidates, not only the
    # strict Diamond subset. That gives the user a visible WATCH → READY →
    # DELAYED / EXIT REVIEW history instead of silently removing a card.
    long_lifecycle = update_opportunity_ledger("long", all_longs, widgets, bucket, observed_at)
    short_lifecycle = update_opportunity_ledger("short", all_shorts, widgets, bucket, observed_at)
    # Append-only decision evidence; never confuses technical eligibility with admission.
    config_json = json.dumps(RULES, sort_keys=True)
    config_hash = hashlib.sha256(config_json.encode()).hexdigest()
    with snapshot_store.connect(DATABASE) as audit_db:
        audit_db.execute('CREATE TABLE IF NOT EXISTS primary_evaluation_audit (observed_at TEXT, rules_hash TEXT, side TEXT, symbol TEXT, evaluation_time TEXT, payload_json TEXT, PRIMARY KEY(observed_at,rules_hash,side,symbol))')
        audit_db.execute('CREATE TABLE IF NOT EXISTS primary_rule_versions (rules_hash TEXT PRIMARY KEY, config_json TEXT)')
        audit_db.execute('INSERT OR IGNORE INTO primary_rule_versions VALUES(?,?)', (config_hash, config_json))
        for evidence in evaluation_audit:
            evidence['source'] = 'chartink_dashboard'
            evidence['rules_version'] = RULES.get('version')
            evidence['source_event_time'] = None
            evidence['bucket_text'] = bucket
            evidence['session_valid'] = session_valid(observed_at, bucket)
            cutoff = RULES[evidence['side']].get('last_new_call_ist')
            evidence['new_entry_time_allowed'] = not cutoff or datetime.fromisoformat(observed_at).astimezone(IST).strftime('%H:%M') < cutoff
            evidence['context'] = {'market': 'UNKNOWN', 'sector': 'UNKNOWN', 'verified_news': 'UNKNOWN'}
            audit_db.execute('INSERT OR IGNORE INTO primary_evaluation_audit VALUES(?,?,?,?,?,?)',
                (observed_at, config_hash, evidence['side'], evidence['symbol'],
                 datetime.now(timezone.utc).isoformat(), json.dumps(evidence)))
    admitted_long = {x['symbol'] for x in long_lifecycle if x['lifecycle_status'].startswith(('ENTRY READY', 'ACTIVE'))}
    admitted_short = {x['symbol'] for x in short_lifecycle if x['lifecycle_status'].startswith(('ENTRY READY', 'ACTIVE'))}
    longs = [x for x in longs if x['symbol'] in admitted_long]
    shorts = [x for x in shorts if x['symbol'] in admitted_short]
    first_long = update_ledger(longs, "long_diamond", bucket, observed_at)
    first_short = update_ledger(shorts, "short_diamond", bucket, observed_at)
    report_path = ROOT / "latest_quanttrade_report.md"
    lines = [
        f"# QUANTTRADE — Deterministic Live Evidence — {bucket}", "",
        f"- Local capture time (UTC): {observed_at}",
        "- Research only. No order action is produced by this report.",
        "- First observed capture is not the true first alert time; a Chartink webhook is required for that field.", "",
    ]
    long_headers = ["Symbol", "State", "First observed capture", "LTP", "Daily Buy Avg Qty", "SL (15m VWAP)", "Families", "Quality", "Passed groups"]
    long_data = [{
        "symbol": item["symbol"], "state": item["state"],
        "first_observed_capture": first_long.get(item["symbol"], "NOT AVAILABLE"),
        "ltp": fmt(item["row"].get("ltp") or item["row"].get("price")),
        "quantity": fmt(item["row"].get("daily buy avg qty")),
        "stop": fmt(item["row"].get("15m vwap")),
        "families": item["families"], "quality": long_diamond_quality(item)[1],
        "passed_groups": [name for name, passed in item["groups"].items() if passed],
    } for item in longs]
    long_rows = [[
        item["symbol"], item["state"], item["first_observed_capture"], item["ltp"], item["quantity"],
        item["stop"], ", ".join(item["families"]), item["quality"], ", ".join(item["passed_groups"]),
    ] for item in long_data]
    lines += ["## Long Diamond", ""] + markdown_table(long_headers, long_rows, "No qualifying rows") + [""]
    short_headers = ["Symbol", "State", "First observed capture", "LTP", "Daily Sell Avg Qty", "SL (Prev 15m High)", "Families", "Passed groups"]
    short_data = [{
        "symbol": item["symbol"], "state": item["state"],
        "first_observed_capture": first_short.get(item["symbol"], "NOT AVAILABLE"),
        "ltp": fmt(item["row"].get("ltp") or item["row"].get("price")),
        "quantity": fmt(item["row"].get("daily sell avg qty")),
        "stop": fmt(item["row"].get("prev 15m high")),
        "families": item["families"],
        "passed_groups": [name for name, passed in item["groups"].items() if passed],
    } for item in shorts]
    short_rows = [[
        item["symbol"], item["state"], item["first_observed_capture"], item["ltp"], item["quantity"],
        item["stop"], ", ".join(item["families"]), ", ".join(item["passed_groups"]),
    ] for item in short_data]
    lines += ["## Short Diamond — Research", ""] + markdown_table(short_headers, short_rows, "No qualifying rows") + [""]
    confirmed_long = {item["symbol"] for item in longs if item["state"] == "CONFIRMED"}
    confirmed_short = {item["symbol"] for item in shorts if item["state"] == "CONFIRMED"}
    portfolio_rows = []
    portfolio_data = []
    for holding in parse_portfolio():
        mapped = SYMBOL_MAP.get(holding["symbol"])
        if mapped in confirmed_short:
            action = "REVIEW EXIT — current bearish confirmation"
        elif mapped in confirmed_long:
            action = "HOLD — current bullish confirmation"
        else:
            action = "NO RULE ACTION — no current deterministic evidence"
        portfolio_data.append({
            "symbol": holding["symbol"], "ltp": holding["broker_ltp"], "quantity": holding["quantity"],
            "average_price": holding["average_price"], "dashboard_symbol": mapped or "UNMAPPED", "action": action,
            "invested_value": holding.get("invested_value", "NOT AVAILABLE"),
            "current_value": holding.get("current_value", "NOT AVAILABLE"),
            "overall_pnl": holding.get("overall_pnl", "NOT AVAILABLE"),
            "overall_pnl_pct": holding.get("overall_pnl_pct", "NOT AVAILABLE"),
            "today_pnl": holding.get("today_pnl", "NOT AVAILABLE"),
            "today_pnl_pct": holding.get("today_pnl_pct", "NOT AVAILABLE"),
        })
        portfolio_rows.append([holding["symbol"], holding["broker_ltp"], holding["quantity"], holding["average_price"], mapped or "UNMAPPED", action])
    lines += ["## Portfolio — Review Only", ""] + markdown_table(
        ["Broker Symbol", "Broker LTP", "Quantity", "Average Price", "Dashboard Symbol", "Action"],
        portfolio_rows, "Portfolio source not captured",
    )
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    JSON_REPORT.write_text(json.dumps({
        "title": f"QUANTTRADE — Deterministic Live Evidence — {bucket}",
        "rules_file": str(RULES_PATH),
        "rules_version": RULES.get("version", "production-rules.json"),
        "rules_mode": "SHADOW RESEARCH" if "shadow" in RULES_PATH.name.lower() else "PRODUCTION CONFIGURATION",
        "rule_limits": {side: RULES[side].get('max_daily_candidates') for side in ('long','short')},
        "rule_library": ["Breakout / breakdown", "Trend continuation", "Quality supported (fundamental annotation)"],
        "bucket": bucket, "captured_at_utc": observed_at,
        "longs": long_data, "shorts": short_data,
        "long_lifecycle": long_lifecycle, "short_lifecycle": short_lifecycle,
        "portfolio": portfolio_data, "portfolio_summary": parse_portfolio_summary(),
    }, indent=2), encoding="utf-8")
    return report_path


if __name__ == "__main__":
    if not DATABASE.exists():
        raise SystemExit("No evidence database found. Run quanttrade_playwright.py capture first.")
    print(report())
    # Isolated forward-only experiments do not alter the production ledger.
    from rule_lab import run as run_rule_lab
    try:
        run_rule_lab()
    except Exception as exc:
        # A research configuration error must not suppress the main report.
        print(f"Rule Lab evaluation failed (main report preserved): {exc}")
