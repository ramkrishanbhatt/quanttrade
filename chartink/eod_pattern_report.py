"""EOD confluence-pattern report: which alert patterns produced a >2R move today?

Descriptive research only. It never changes rules.json, never ranks a pattern as "profitable"
below the minimum sample, and never infers fills.

Inputs (all already captured by the engine, nothing is fetched here):
  * intraday alert rows   -> table ``captured_alert_rows``
  * today's calls         -> table ``architecture_calls`` (payload JSON per call)
  * Moneycontrol news     -> ``strategy_layers.captured_news`` / ``catalyst`` (explicit timestamp and exact symbol)

"R" definition: a call's risk is |entry - initial stop|. ``mfe_pct`` is the best favourable move the
engine OBSERVED between snapshots, so R reached is sampled, not a tick-exact or filled result.
"""
from __future__ import annotations

import snapshot_store
import json
import logging
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("eod_pattern_report")
ROOT = Path(__file__).resolve().parent
GAINERS, LOSERS = "TOP GAINER DETECTOR", "TOP LOSER DETECTOR"


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def r_multiple(call: dict[str, Any]) -> float | None:
    """Best observed favourable excursion in R, or None when entry/stop are missing."""
    entry, stop, mfe = _num(call.get("entry_ltp")), _num(call.get("initial_stop")), _num(call.get("mfe_pct"))
    if not entry or stop is None or mfe is None:
        return None
    risk_pct = abs(entry - stop) / entry * 100
    return round(mfe / risk_pct, 3) if risk_pct > 0 else None


def _pattern(call: dict[str, Any]) -> str:
    families = sorted(call.get("families") or [])
    gates = ((call.get("assessment") or {}).get("modern_gates") or {}).get("gates") or {}
    passed = sorted(k for k, v in gates.items() if v == "PASS")
    return f"{call.get('side', 'long').upper()} | {' + '.join(families) or 'NO FAMILIES'}" + (f" | gates: {', '.join(passed)}" if passed else "")


def _alert_sets(db: sqlite3.Connection, day: str) -> dict[str, dict[str, Any]]:
    """family -> symbols listed across the day. Chartink lists at most ~199 symbols per row, so this is a floor."""
    out: dict[str, dict[str, Any]] = defaultdict(lambda: {"symbols": set(), "rows": 0, "truncated_rows": 0})
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='captured_alert_rows'").fetchone():
        return out
    for family, declared, enumerated, raw in db.execute(
            "SELECT family,declared_count,enumerated_count,symbols_json FROM captured_alert_rows WHERE session=?", (day,)):
        bucket = out[family]
        bucket["symbols"].update(json.loads(raw or "[]"))
        bucket["rows"] += 1
        if declared is None or enumerated is None or enumerated < declared:
            bucket["truncated_rows"] += 1
    return out


def _alerts_db(registry: dict[str, Any], day: str) -> sqlite3.Connection | None:
    """Read-only connection to the first registered source (live first) holding alert rows for `day`."""
    import evidence_sources
    for s in sorted(registry["sources"], key=lambda s: s["role"] != "live"):
        db = evidence_sources.connect(s)
        if db is None:
            continue
        try:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='captured_alert_rows'").fetchone() and \
                    db.execute("SELECT 1 FROM captured_alert_rows WHERE session=? LIMIT 1", (day,)).fetchone():
                return db
        except sqlite3.Error:
            pass
        db.close()
    return sqlite3.connect(":memory:")  # no source holds alerts for the day: mover sets stay empty (disclosed)


def generate_eod_pattern_report(db_path: str | Path | None = None, day: str | None = None, observed: str | None = None,
                                config: dict[str, Any] | None = None, write: bool = True,
                                db: sqlite3.Connection | None = None, registry: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build, log and (optionally) write the report. Returns the report dict.

    Without an explicit db, calls come from every registered evidence source (evidence_sources.json: archive + live,
    read-only, bounded). Conflicting copies of one call identity are excluded and listed, never resolved; alert and
    news evidence come from the first source that holds alert rows for the day."""
    config = config or json.loads((ROOT / "rules.json").read_text())
    cfg = config.get("eod_pattern_report", {})
    threshold, minimum = float(cfg.get("winner_threshold_r", 2.0)), int(cfg.get("minimum_sample_for_any_conclusion", 30))
    day = day or datetime.now().date().isoformat()
    close = observed or f"{day}T15:30:00+05:30"
    sources, caller_db = None, db
    if registry is None and db is None and db_path is None and (ROOT / "evidence_sources.json").exists():
        import evidence_sources
        registry = evidence_sources.load_registry()
    if registry is not None:
        import evidence_sources
        usable, sources = evidence_sources.calls_for(registry, where="session=?", params=(day,), max_rows=20000)
        registry_calls = [dict(json.loads(x["payload"]), _provenance=[p["source"] for p in x["_provenance"]],
                               _historical=x["_historical"]) for x in usable]
        db = db or _alerts_db(registry, day)
    owns = caller_db is None  # never close a connection the caller passed in
    db = db or snapshot_store.connect(db_path or ROOT / "quanttrade_evidence.sqlite3", readonly=True)
    try:
        sets = _alert_sets(db, day)
        gainers, losers = sets[GAINERS]["symbols"], sets[LOSERS]["symbols"]
        calls = []
        if registry is not None:
            calls = registry_calls
        elif db.execute("SELECT 1 FROM sqlite_master WHERE name='architecture_calls'").fetchone():
            calls = [json.loads(p) for (p,) in db.execute("SELECT payload FROM architecture_calls WHERE session=?", (day,))]
        try:
            from strategy_layers import captured_news, catalyst
            news = captured_news(db, close)
        except Exception as error:  # news layer unavailable: sentiment stays UNKNOWN, never guessed
            log.warning("Moneycontrol sentiment unavailable: %s", error)
            news, catalyst = [], None
        rows = []
        for c in calls:
            r, side, sym = r_multiple(c), c.get("side", "long"), c.get("symbol")
            aligned = (sym in gainers) if side == "long" else (sym in losers)
            sentiment = catalyst(sym, side, news, close, config.get("catalyst_filter", {"expiry_hours": 24}))["status"] if catalyst else "UNKNOWN"
            rows.append(dict(symbol=sym, side=side, pattern=_pattern(c), rules_version=c.get("rules_version"), r_reached=r,
                             hit=bool(r is not None and r > threshold), in_top_gainers=sym in gainers, in_top_losers=sym in losers,
                             direction_aligned_with_movers=aligned, moneycontrol_sentiment=sentiment,
                             first_discovery=c.get("first_discovery"), exit_status=c.get("lifecycle_status"),
                             **(dict(provenance=c["_provenance"], historical=c["_historical"]) if "_provenance" in c else {})))
        patterns: dict[str, dict[str, Any]] = {}
        for row in rows:
            p = patterns.setdefault(row["pattern"], dict(calls=0, measurable=0, over_threshold=0, aligned=0, r_values=[]))
            p["calls"] += 1
            p["aligned"] += row["direction_aligned_with_movers"]
            if row["r_reached"] is not None:
                p["measurable"] += 1
                p["over_threshold"] += row["hit"]
                p["r_values"].append(row["r_reached"])
        summary = []
        for name, p in sorted(patterns.items(), key=lambda kv: (-kv[1]["over_threshold"], -kv[1]["calls"])):
            n, rv = p["measurable"], p.pop("r_values")
            summary.append(dict(pattern=name, **p, hit_rate_pct=round(100 * p["over_threshold"] / n, 1) if n else None,
                                mean_r=round(sum(rv) / n, 3) if n else None,
                                verdict="INSUFFICIENT_SAMPLE" if n < minimum else "DESCRIPTIVE_ONLY"))
        called = {r["symbol"] for r in rows}
        report = dict(
            session=day, generated_for=close, threshold_r=threshold, minimum_sample=minimum, calls=len(rows),
            measurable_calls=sum(r["r_reached"] is not None for r in rows), calls_over_threshold=sum(r["hit"] for r in rows),
            top_gainers_listed=len(gainers), top_losers_listed=len(losers),
            mover_alerts_truncated=bool(sets[GAINERS]["truncated_rows"] or sets[LOSERS]["truncated_rows"]),
            movers_with_alerts_but_no_call=dict(gainers=len(gainers - called), losers=len(losers - called)),
            patterns=summary, calls_detail=rows,
            limitations=["R is the best OBSERVED excursion between snapshots, not a fill or tick-exact value.",
                         "Top gainer/loser lists are capped at ~199 listed symbols per Chartink row, so membership is a floor.",
                         "Moneycontrol sentiment needs an exact symbol and explicit timestamp; otherwise it is UNKNOWN.",
                         f"No pattern is called effective below {minimum} measurable calls. Gross, before costs. One session only."],
            changes_rules=False,
            evidence_sources=sources or dict(mode="SINGLE DB"))
        if sources and (sources["conflicts_excluded"] or sources["truncated"]):
            report["limitations"].append(f"{sources['conflicts_excluded']} conflicting call identities excluded; truncated read: {sources['truncated']}.")
        log.info("EOD %s: %d calls, %d over %.1fR, %d patterns", day, report["calls"], report["calls_over_threshold"], threshold, len(summary))
        for s in summary[:10]:
            log.info("  %-90s calls=%d over_%gR=%d hit_rate=%s verdict=%s", s["pattern"][:90], s["calls"], threshold, s["over_threshold"], s["hit_rate_pct"], s["verdict"])
        if write:
            out = ROOT / "output"
            out.mkdir(exist_ok=True)
            target = out / f"eod_pattern_report_{day}.json"
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(report, indent=2, default=str))
            tmp.replace(target)
        return report
    finally:
        if owns:
            db.close()


generateEODPatternReport = generate_eod_pattern_report

if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    result = generate_eod_pattern_report(day=sys.argv[1] if len(sys.argv) > 1 else None)
    print(json.dumps({k: v for k, v in result.items() if k not in ("calls_detail", "patterns")}, indent=2, default=str))
