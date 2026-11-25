"""Rule Lab + cross-session pattern store. Descriptive only; NEVER edits active rules.

* Every number is grouped by immutable config hash (`<ruleset_id>@<hash>`); different hashes are never pooled.
* Main and Shadow run on the same desk, same snapshots and same quotes, so a session where both have a summary is a
  like-for-like comparison ("comparable session").
* Governance gates (minimums, not proof): review >= 10 comparable sessions, walk-forward >= 18.
* Improvement proposals live in rules/proposals/*.json with status PROPOSED; activation is a manual file change that
  creates a new config hash (and therefore a new ledger namespace).
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

REVIEW_MIN, WALKFORWARD_MIN = 10, 18
SCHEMA = """CREATE TABLE IF NOT EXISTS pattern_daily(strategy TEXT, session_date TEXT, payload_json TEXT,
  PRIMARY KEY(strategy, session_date)) WITHOUT ROWID;"""


def ensure(ledger):
    with ledger.lock:
        ledger.db.executescript(SCHEMA)


def save_patterns(ledger, session, learned):
    ensure(ledger)
    by = defaultdict(list)
    for g in learned["groups"]:
        by[g["strategy"]].append(g)
    st = learned.get("report_state", "UNKNOWN")
    rows = [(sid, session, json.dumps({"groups": gs, "funnel": learned["rejection_funnel"].get(sid, {}), "report_state": st}))
            for sid, gs in by.items()]
    for sid, f in learned["rejection_funnel"].items():
        if sid not in by:
            rows.append((sid, session, json.dumps({"groups": [], "funnel": f, "report_state": st})))
    if rows:
        ledger.tx(lambda d: d.executemany("INSERT OR REPLACE INTO pattern_daily VALUES(?,?,?)", rows))


def patterns_across_sessions(ledger):
    """Aggregate exact family-combination groups across sessions WITHIN one config hash only."""
    ensure(ledger)
    agg = defaultdict(lambda: defaultdict(lambda: {"n": 0, "WIN": 0, "LOSS": 0, "FLAT": 0, "UNRESOLVED": 0, "booked_positive": 0,
                                                         "booked_negative": 0, "booked_zero": 0, "sessions": set()}))
    sessions = defaultdict(set)
    states = defaultdict(dict)
    for r in ledger.q("SELECT * FROM pattern_daily ORDER BY session_date"):
        sessions[r["strategy"]].add(r["session_date"])
        payload = json.loads(r["payload_json"])
        states[r["strategy"]][r["session_date"]] = payload.get("report_state", "UNKNOWN (pre-2026-10-21 row)")
        for g in payload["groups"]:
            k = (g["side"], g["families"], g["entry_half_hour"])
            a = agg[r["strategy"]][k]
            for f in ("n", "WIN", "LOSS", "FLAT", "UNRESOLVED", "booked_positive", "booked_negative", "booked_zero"):
                a[f] += g.get(f, 0)
            a["sessions"].add(r["session_date"])
    out = {}
    for sid, groups in agg.items():
        rows = []
        for (side, fams, hh), a in sorted(groups.items(), key=lambda kv: -kv[1]["n"]):
            rows.append({"side": side, "families": fams, "entry_half_hour": hh, "n": a["n"], "WIN": a["WIN"],
                         "LOSS": a["LOSS"], "FLAT": a["FLAT"], "UNRESOLVED": a["UNRESOLVED"], "sessions": len(a["sessions"]),
                         "booked_positive": a["booked_positive"], "booked_negative": a["booked_negative"],
                         "booked_zero": a["booked_zero"],
                         "conclusion": "INSUFFICIENT SAMPLE (n<30)" if a["n"] < 30 else "descriptive only — not a rule change"})
        out[sid] = {"sessions": sorted(sessions[sid]), "session_states": states[sid], "groups": rows}
    return {"by_config": out, "flat_band_pct": 0.25, "note": "WIN/LOSS/FLAT use a +-0.25% gross booked band; exact "
            "booked signs are counted separately. Rows from INTRADAY PROVISIONAL reports still contain open positions. "
            "Grouped by immutable config hash; never pooled across hashes. Rules are never changed by this report."}


def session_completion(summary, session_date, updated_utc):
    """None if the stored summary describes a completed, fully valued session; otherwise the exclusion reason.
    Summaries are rewritten every 5 minutes during the session, so a stored row alone proves nothing: it must have been
    written at/after the 15:30 IST boundary (explicit `session_complete`, or for older rows the write time)."""
    from datetime import datetime
    from .timeutil import session_bounds
    if summary.get("session_complete") is False:
        return "not completed (closing boundary not evaluated)"
    if not summary.get("session_complete"):
        _o, close = session_bounds(datetime.fromisoformat(session_date).date())
        try:
            written = datetime.fromisoformat(str(updated_utc))
        except ValueError:
            return "not completed (unknown summary time)"
        if written.tzinfo is None or written < close:
            return "not completed (last summary before 15:30 IST)"
    if summary.get("positions") and summary.get("status") != "COMPLETE":
        return "valuations incomplete (%s)" % summary.get("status")
    return None


def rule_lab_report(ledger, proposals_dir: Path):
    rows = ledger.q("SELECT strategy, session_date, payload_json, updated_utc FROM daily_summary ORDER BY session_date")
    by_cfg = defaultdict(dict)
    for r in rows:
        p = json.loads(r["payload_json"])
        if "config_hash" not in p:
            continue  # pre-hash (v1 schema) rows are retained but not comparable
        p["_completion"] = session_completion(p, r["session_date"], r["updated_utc"])
        by_cfg[r["strategy"]][r["session_date"]] = p
    configs = {}
    for sid, sess in by_cfg.items():
        D = sum(s["total_entry_value"] or 0 for s in sess.values())
        booked = sum(s["booked_pnl"] or 0 for s in sess.values())
        costs = sum(s.get("modeled_costs_closed") or 0 for s in sess.values())
        complete = [d for d, s in sess.items() if s["status"] == "COMPLETE"]
        any_s = next(iter(sess.values()))
        configs[sid] = {"rules_version": any_s["rules_version"], "shadow": any_s["shadow"], "role": any_s.get("role"),
                        "sessions": len(sess),
                        "complete_valuation_sessions": len(complete),
                        "completed_sessions": sum(1 for x in sess.values() if not x["_completion"]), "positions": sum(s["positions"] for s in sess.values()),
                        "total_entry_value": round(D, 2), "booked_pnl_gross": round(booked, 2),
                        "modeled_costs": round(costs, 2),
                        "booked_return_on_entry_value_gross_pct": round(100 * booked / D, 4) if D else None,
                        "booked_return_net_modeled_pct": round(100 * (booked - costs) / D, 4) if D else None,
                        "per_session": [{"session": d, "day_pct": s["overall_day_pct"], "status": s["status"],
                                         "positions": s["positions"], "coverage_pct": s["coverage_pct"],
                                         "completion": s["_completion"] or "COMPLETED"}
                                        for d, s in sorted(sess.items())]}
    mains = [k for k, v in configs.items() if v.get("role", "MAIN" if not v["shadow"] else "SHADOW") == "MAIN"]
    shadows = [k for k, v in configs.items() if k not in mains]
    pairs = []
    for m in mains:
        for s in shadows:
            shared = sorted(set(by_cfg[m]) & set(by_cfg[s]))
            excluded = {d: by_cfg[m][d]["_completion"] or by_cfg[s][d]["_completion"] for d in shared
                        if by_cfg[m][d]["_completion"] or by_cfg[s][d]["_completion"]}
            common = [d for d in shared if d not in excluded]
            n = len(common)
            pairs.append({"main": m, "shadow": s, "comparable_sessions": n,
                          "review_gate": "OPEN" if n >= REVIEW_MIN else "NOT YET (%d/%d sessions)" % (n, REVIEW_MIN),
                          "walk_forward_gate": "OPEN" if n >= WALKFORWARD_MIN else "NOT YET (%d/%d sessions)" % (n, WALKFORWARD_MIN),
                          "sessions": common, "excluded_sessions": excluded,
                          "per_session_day_pct": [{"session": d, "main": by_cfg[m][d]["overall_day_pct"],
                                                   "shadow": by_cfg[s][d]["overall_day_pct"]} for d in common]})
    props = []
    if proposals_dir.exists():
        for f in sorted(proposals_dir.glob("*.json")):
            try:
                j = json.loads(f.read_text())
            except ValueError:
                continue
            props.append({"file": f.name, "status": j.get("status", "PROPOSED"), "title": j.get("title"),
                          "parent_config": j.get("parent_config"), "change": j.get("change")})
    return {"configs": configs, "main_vs_shadow": pairs, "proposals": props,
            "assumptions": "Gross P/L on frozen quantity x entry; modeled costs use rules' indicative (unverified) rates; "
                           "simulated touches/trades, not fills. Gates are minimum review checkpoints, not proof of edge.",
            "promotion": "MANUAL ONLY. No report changes rules/*.json."}
