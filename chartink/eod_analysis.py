#!/usr/bin/env python3
"""Read-only EOD research audit for QuantTrade scanner exports and local captures.

It does not submit trades.  The replay is based on captured LTP observations,
not intrabar ticks, so an observed stop cross is a conservative research event.
"""

from __future__ import annotations

import snapshot_store
import argparse
import csv
import json
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import quanttrade_engine as engine


ROOT = Path(__file__).resolve().parent
IST = ZoneInfo("Asia/Kolkata")
FAMILY_BY_FILE = {
    "TOP GAINER DETECTOR": "TOP GAINER DETECTOR",
    "RISK-OFF": "RISK-OFF / LONG EXIT STATE",
    "SWING ACCUMULATION": "SWING ACCUMULATION BUILDER",
    "FRESH WEEKLY BEAR": "SCANNER GROUP B — FRESH WEEKLY BEAR CROSS",
    "TOP LOSER DETECTOR": "TOP LOSER DETECTOR",
    "FRESH WEEKLY BULL": "SCANNER GROUP A — FRESH WEEKLY BULL CROSS",
    "EXHAUSTION": "EXHAUSTION + SELLER DOMINANCE DETECTOR",
    "BREAKOUT": "BREAKOUT DETECTOR",
    "EARLY MOMENTUM": "EARLY MOMENTUM DISCOVERY",
    "INSTITUTIONAL BUYING": "INSTITUTIONAL BUYING DETECTOR",
    "SHORT EXIT": "SHORT EXIT (COVER EXIT)",
    "VOLUME BLAST": "VOLUME BLAST DETECTOR",
}


def number(value: object) -> float | None:
    return engine.number(value)


def family_from_name(name: str) -> str | None:
    upper = name.upper()
    for fragment, family in FAMILY_BY_FILE.items():
        if fragment in upper:
            return family
    return None


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def final_scanner_membership(data_dir: Path) -> dict[str, set[str]]:
    membership: dict[str, set[str]] = defaultdict(set)
    for path in data_dir.glob("*.csv"):
        family = family_from_name(path.stem)
        if not family:
            continue
        for row in read_csv_rows(path):
            symbol = (row.get("Symbol") or "").strip().upper()
            if symbol:
                membership[symbol].add(family)
    return membership


def alert_history(data_dir: Path) -> dict[str, list[tuple[datetime, str]]]:
    # Exports are often saved with a capture-time suffix (for example
    # ``all_alert_triggers 6.37.14 PM.csv``). Prefer the canonical filename,
    # then fall back to the newest matching export instead of requiring a
    # manual rename.
    canonical = data_dir / "all_alert_triggers.csv"
    if canonical.exists():
        source = canonical
    else:
        candidates = sorted(
            data_dir.glob("all_alert_triggers*.csv"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            raise FileNotFoundError(
                f"No all_alert_triggers*.csv export found in {data_dir}"
            )
        source = candidates[0]
    events: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    for row in read_csv_rows(source):
        family = family_from_name(row.get("Alert Name", ""))
        if not family:
            continue
        try:
            occurred = datetime.strptime(row["Triggered At"], "%a, %b %d, %Y %I:%M %p")
        except (ValueError, KeyError):
            continue
        for raw_symbol in row.get("Stocks", "").split(","):
            symbol = raw_symbol.strip().upper()
            if symbol:
                events[symbol].append((occurred, family))
    for entries in events.values():
        entries.sort()
    return events


def first_confluence(symbol: str, events: dict[str, list[tuple[datetime, str]]], side: str) -> tuple[str, str]:
    eligible = set(engine.RULES[side]["primary_families"])
    grouped: dict[datetime, set[str]] = defaultdict(set)
    for occurred, family in events.get(symbol, []):
        if family in eligible:
            grouped[occurred].add(family)
    for occurred in sorted(grouped):
        families = grouped[occurred]
        if len(families) >= 2:
            return occurred.strftime("%H:%M"), " + ".join(sorted(families))
    return "—", "No two-family same-time confluence in alert export"


def eod_leaders(data_dir: Path, name_fragment: str, descending: bool) -> list[dict[str, object]]:
    path = next(path for path in data_dir.glob("*.csv") if name_fragment in path.name)
    output = []
    for row in read_csv_rows(path):
        symbol = (row.get("Symbol") or "").strip().upper()
        change, price = number(row.get("% change")), number(row.get("Price"))
        if symbol and change is not None and price is not None:
            output.append({"symbol": symbol, "change": change, "ltp": price})
    return sorted(output, key=lambda item: item["change"], reverse=descending)[:10]


def widgets_from_tables(tables_json: str) -> dict[str, dict[str, dict[str, str]]]:
    widgets: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    for table in json.loads(tables_json):
        family = table.get("scanner_name")
        if not family:
            continue
        for values in table.get("rows", []):
            row = engine.row_dict(table.get("headers", []), values)
            symbol = row.get("symbol", "").strip().upper()
            if symbol:
                widgets[family][symbol] = row
    return widgets


def row_for(symbol: str, widgets: dict[str, dict[str, dict[str, str]]]) -> dict[str, str] | None:
    possible = [rows[symbol] for rows in widgets.values() if symbol in rows]
    return max(possible, key=lambda row: len(row), default=None)


def replay(session_date: str) -> list[dict[str, object]]:
    """Replay strict calls with a one-percent profit-lock research convention."""
    db = snapshot_store.connect(ROOT / "quanttrade_evidence.sqlite3", readonly=True)
    snapshots = db.execute(
        "SELECT captured_at_utc,completed_bucket_text,id FROM browser_snapshots "
        "WHERE source='chartink_dashboard' ORDER BY captured_at_utc"
    ).fetchall()
    positions: dict[tuple[str, str], dict[str, object]] = {}
    consumed: set[tuple[str, str]] = set()
    for captured_at, bucket, snapshot_id in snapshots:
        local = datetime.fromisoformat(captured_at.replace("Z", "+00:00")).astimezone(IST)
        if local.date().isoformat() != session_date or not (9 * 60 + 20 <= local.hour * 60 + local.minute <= 15 * 60 + 15):
            continue
        widgets = widgets_from_tables(json.dumps(snapshot_store.payload(db, snapshot_id)["tables"]))
        candidates = {
            "long": [item for item in engine.candidates("long", widgets)
                     if item["state"] == "CONFIRMED" and engine.long_diamond_quality(item)[0]],
            "short": [item for item in engine.candidates("short", widgets) if item["state"] == "CONFIRMED"],
        }
        for side, items in candidates.items():
            for item in items:
                key = (side, item["symbol"])
                if key in consumed:
                    continue
                entry = number(item["row"].get("ltp") or item["row"].get("price"))
                stop = number(item["row"].get("15m vwap") if side == "long" else item["row"].get("prev 15m high"))
                if entry is None or stop is None:
                    continue
                positions[key] = {"side": side, "symbol": item["symbol"], "entry_time": local.strftime("%H:%M"),
                                  "entry": entry, "initial_stop": stop, "trail": stop, "mfe": 0.0,
                                  "exit_time": None, "exit_price": None, "outcome": "OPEN AT EOD",
                                  "families": ", ".join(item["families"])}
                consumed.add(key)
        for key, position in list(positions.items()):
            if position["exit_time"]:
                continue
            row = row_for(position["symbol"], widgets)
            price = number((row or {}).get("ltp") or (row or {}).get("price"))
            if price is None:
                continue
            entry = float(position["entry"])
            favorable = ((price - entry) / entry * 100) if position["side"] == "long" else ((entry - price) / entry * 100)
            position["mfe"] = max(float(position["mfe"]), favorable)
            current_stop = number((row or {}).get("15m vwap") if position["side"] == "long" else (row or {}).get("prev 15m high"))
            if current_stop is not None:
                position["trail"] = max(float(position["trail"]), current_stop) if position["side"] == "long" else min(float(position["trail"]), current_stop)
            # Once +1% was observed, protect capital at the entry reference.
            if float(position["mfe"]) >= 1:
                position["trail"] = max(float(position["trail"]), entry) if position["side"] == "long" else min(float(position["trail"]), entry)
            stop_hit = price <= float(position["trail"]) if position["side"] == "long" else price >= float(position["trail"])
            if stop_hit:
                position["exit_time"], position["exit_price"], position["outcome"] = local.strftime("%H:%M"), float(position["trail"]), "TRAIL STOP OBSERVED"
            position["last_price"] = price
    records = []
    for position in positions.values():
        exit_price = float(position["exit_price"] or position.get("last_price", position["entry"]))
        entry = float(position["entry"])
        result = ((exit_price - entry) / entry * 100) if position["side"] == "long" else ((entry - exit_price) / entry * 100)
        position["result_pct"] = round(result, 2)
        position["mfe"] = round(float(position["mfe"]), 2)
        records.append(position)
    return sorted(records, key=lambda item: (item["side"], item["entry_time"], item["symbol"]))


def markdown_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    output = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    output += ["| " + " | ".join(row) + " |" for row in rows] or ["| No rows |" + " |" * (len(headers) - 1)]
    return output


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("data_dir", type=Path)
    parser.add_argument("--session-date", default=datetime.now(IST).date().isoformat())
    args = parser.parse_args()
    membership, events = final_scanner_membership(args.data_dir), alert_history(args.data_dir)
    gainers = eod_leaders(args.data_dir, "TOP GAINER DETECTOR", True)
    losers = eod_leaders(args.data_dir, "TOP LOSER DETECTOR", False)
    calls = replay(args.session_date)
    long_calls, short_calls = [item for item in calls if item["side"] == "long"], [item for item in calls if item["side"] == "short"]

    def leader_rows(rows: list[dict[str, object]], side: str) -> list[list[str]]:
        output = []
        for row in rows:
            timestamp, pattern = first_confluence(str(row["symbol"]), events, side)
            final_families = ", ".join(sorted(membership.get(str(row["symbol"]), set()))) or "None"
            output.append([str(row["symbol"]), f"{float(row['change']):+.2f}%", f"₹{float(row['ltp']):.2f}", timestamp, pattern, final_families])
        return output

    lines = [f"# QuantTrade EOD Audit - {args.session_date}", "", "## Top gainers", ""]
    lines += markdown_table(["Symbol", "% change", "EOD LTP", "First two-family alert", "First confluence", "EOD scanner membership"], leader_rows(gainers, "long"))
    lines += ["", "## Top losers", ""]
    lines += markdown_table(["Symbol", "% change", "EOD LTP", "First two-family alert", "First confluence", "EOD scanner membership"], leader_rows(losers, "short"))
    lines += ["", "## Minute-capture strict-call replay", "", "Research simulation: entry on first strict call; 1% observed MFE locks trail to entry; stop-crosses are assessed only at captured LTP timestamps.", ""]
    call_rows = [[str(x["side"]).upper(), str(x["symbol"]), str(x["entry_time"]), f"₹{float(x['entry']):.2f}", f"₹{float(x['initial_stop']):.2f}", f"{float(x['mfe']):+.2f}%", str(x["exit_time"] or "EOD"), f"{float(x['result_pct']):+.2f}%", str(x["outcome"])] for x in calls]
    lines += markdown_table(["Side", "Symbol", "Call", "Entry", "Initial SL", "Observed MFE", "Exit/EOD", "Result", "Outcome"], call_rows)
    lines += ["", "## Replay summary", "", f"- Strict Long calls: {len(long_calls)}", f"- Strict Short calls: {len(short_calls)}", f"- Positive/flat outcomes: {sum(1 for item in calls if float(item['result_pct']) >= 0)}/{len(calls)}", ""]
    output = ROOT / "eod_audit_2026-10-07.md"
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
