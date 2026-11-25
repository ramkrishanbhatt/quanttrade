"""Gems — Core Experimental: view model for the CORE_DIAMOND_V1 paper tab (research only; not wired to any engine).

Pure functions. Inputs are candidate and position records; output is the JSON the tab renders:

  fresh.long / fresh.short : entry-eligible fresh candidates, ranked separately per side
  active                   : ACTIVE positions (green status; P/L colour is independent)
  protection               : PROTECTION / EXIT_PENDING / DEGRADED positions (amber, exact reason; still exposed)
  history                  : EXPIRED / REJECTED candidates and EXITED positions (red status; booked P/L frozen)
  unknown                  : anything whose state or data cannot be established (grey)

Frozen order inside fresh (proposal for the 19 Nov council; parameters are NOT approved defaults):
  1. eligibility and data validity first: expired, blocked, already-held, stale-quote or unscored setups never
     enter `fresh`;
  2. score descending (uncalibrated ranking score, never a probability);
  3. lower setup age (now - FIRST qualification; a repeated alert never resets it);
  4. earlier first-qualification time; 5. symbol; 6. lifecycle id (deterministic).
Evidence groups come from the rule config's `credit_group`: families sharing a group (BREAKOUT + VOLUME BLAST)
are one credit, never two votes.
"""
from __future__ import annotations

import math
from datetime import datetime

GROUP_LABELS = {
    "m1_momentum": "G1 Momentum",
    "m5_volume_breakout": "G2 Breakout/Volume",
    "daily_accumulation": "G3 Daily trend/accumulation",
    "flow_trend": "Flow (unavailable)",
    "m15_breakdown": "S1 Risk-off breakdown",
    "m5_exhaustion": "S2 Exhaustion",
    "m15_reclaim": "Cover/reclaim",
    "weekly_mast": "Weekly MAST",
}
POSITION_SECTIONS = {"ACTIVE": ("active", "green", "ACTIVE"),
                     "PROTECTION": ("protection", "amber", "PROTECTION - stop/protective monitoring engaged"),
                     "EXIT_PENDING": ("protection", "amber", "EXIT PENDING - signal sent, not filled; still exposed"),
                     "DEGRADED": ("protection", "amber", "DEGRADED - data problem; protective monitoring only"),
                     "EXITED": ("history", "red", "EXITED - booked P/L frozen")}
SCORE_LABEL = "uncalibrated ranking score"


def _ts(x):
    return x if isinstance(x, datetime) and x.tzinfo is not None else None


def _fin(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _check_params(params):
    for k in ("freshness_s", "quote_max_age_s"):
        if not _fin(params.get(k)) or params[k] <= 0:
            raise ValueError("%s must be a finite positive number of seconds" % k)


def not_connected_payload(now):
    """What the NORMAL Native server returns until the Core engine/ledger exists: no records, no demo data."""
    return {"connected": False, "reason": "Core Experimental engine and ledger not connected on this build",
            "fresh": {"long": [], "short": []}, "active": [], "protection": [], "history": [], "unknown": [],
            "as_of": now}


def evidence_groups(families, cfg):
    cmap = {f["name"]: f.get("credit_group") for f in cfg.get("families", [])}
    groups, unknown = {}, []
    for fam in dict.fromkeys(families or []):          # de-duplicate, keep order
        if fam not in cmap:
            unknown.append(fam)
            continue
        g = cmap[fam]
        groups.setdefault(g, []).append(fam)
    out = [{"credit_group": g, "label": GROUP_LABELS.get(g, g), "families": fs, "credits": 1}
           for g, fs in groups.items()]
    out.sort(key=lambda g: g["label"])
    for fam in unknown:
        out.append({"credit_group": None, "label": "%s (not in config: no credit)" % fam, "families": [fam],
                    "credits": 0})
    return out


def merge_alert(c, alert):
    """A repeat alert updates last_alert_at / alert_count / families_seen. It NEVER moves first_qualified_at, never
    adds to `families` (the CURRENT qualifying evidence), and an earlier-stamped alert does not move clocks backwards."""
    out = dict(c)
    at = _ts(alert.get("at"))
    out["alert_count"] = int(c.get("alert_count") or 0) + 1
    last = _ts(c.get("last_alert_at"))
    if at and (last is None or at > last):
        out["last_alert_at"] = at
    seen = list(c.get("families_seen") or c.get("families") or [])
    out["families_seen"] = list(dict.fromkeys(seen + list(alert.get("families") or [])))
    return out


def _quote_age(q, now):
    t = _ts((q or {}).get("as_of"))
    return (now - t).total_seconds() if t else None


def _quote_problem(r, now, qmax):
    q = r.get("quote")
    if not isinstance(q, dict):
        return "quote missing"
    if q.get("symbol") not in (None, r.get("symbol")):
        return "quote belongs to another symbol"
    if not _fin(q.get("ltp")) or q["ltp"] <= 0:
        return "price missing / non-finite / non-positive"
    age = _quote_age(q, now)
    if age is None:
        return "quote time missing"
    if age < -1:
        return "quote time is in the future"
    if age > qmax:
        return "quote stale (> %ss)" % qmax
    return None


# Fields copied unchanged from the source record when present (same names as the Main card uses). Absent stays absent
# (the UI says "Not recorded"); a field the policy does not use is listed by the source in `not_used` (UI: "Not used by
# this policy"). Nothing is filled from another strategy or ledger.
CARRY = ("config_hash", "entry_session", "first_discovered_at", "reference_price", "entry_range_low", "entry_range_high",
         "initial_stop", "target1", "target2", "not_used", "invalidation", "persistence", "mfe_pct", "mae_pct",
         "entry_snapshot", "quantity_basis", "profit_protection_reached", "exit_reason", "exit_pending_reason",
         "exit_pending_since", "fees", "booked_net_pl", "episode", "account", "arm", "method", "source_rules", "holding_reason", "lineage_note", "sizing", "daily",
         "instrument_key")   # 18 Nov: keep the identity so display-only capacity can find daily volumes


def _base(r, now):
    q = r.get("quote") if isinstance(r.get("quote"), dict) else {}
    out = {"lifecycle_id": r.get("lifecycle_id"), "symbol": r.get("symbol"), "side": r.get("side"),
           "strategy": r.get("strategy"), "version": r.get("version"), "horizon": r.get("horizon"),
           "ltp": q.get("ltp"), "quote_time": _ts(q.get("as_of")), "trade_time": _ts(q.get("trade_time")),
           "day_change_pct": q.get("day_change_pct") if _fin(q.get("day_change_pct")) else None,
           "quote_age_s": _quote_age(q, now), "warnings": []}
    out.update({k: r[k] for k in CARRY if r.get(k) is not None})
    return out


def _qualification(r, c, now, cfg, basis="CURRENT"):
    """Discovery/ranking context; positions keep the context they were admitted with."""
    first = _ts(c.get("first_qualified_at"))
    groups = evidence_groups(c.get("families"), cfg)
    r.update(score=c.get("score"), score_label=SCORE_LABEL, first_qualified_at=first,
             setup_age_s=(now - first).total_seconds() if first else None,
             last_alert_at=_ts(c.get("last_alert_at")), alert_count=c.get("alert_count"), groups=groups,
             distinct_credits=sum(g["credits"] for g in groups), families=list(c.get("families") or []),
             families_seen=list(c.get("families_seen") or c.get("families") or []))
    r["quality"] = quality(c, first, basis)
    return first


def quality(c, first, basis):
    """Display-only quality fields in the frozen Core ranking order (core_paper.ranking_key 'score'): groups passed,
    distinct independent credit groups, uncalibrated score, news-update tie-break, original first qualification.
    A held/closed record reads its ENTRY qualification (as admitted), never a later re-score. Missing stays None
    (the UI sorts it last and says "not recorded"); nothing here is a probability or feeds selection."""
    src = c.get("qualification") if isinstance(c.get("qualification"), dict) else c
    gp = src.get("groups_passed")
    cg = src.get("credit_groups")
    sc = src.get("score")
    return {"basis": basis, "groups_passed": gp if _fin(gp) else None,
            "credit_groups": len(set(cg)) if isinstance(cg, (list, tuple)) else None,
            "score": sc if _fin(sc) else None, "score_label": SCORE_LABEL,
            "news_update": bool(src["news_update"]) if "news_update" in src else None,
            # decision-time news input status (core_runtime attaches it; has_news() sets news_update from it).
            # Only UPDATE / NO_UPDATE_FOUND were actually checked; anything else is UNKNOWN, never "no news".
            "news_status": ("UPDATE" if (src.get("news") or {}).get("has_update") else (src.get("news") or {}).get("status"))
                           if isinstance(src.get("news"), dict) else None,
            "first_qualified_at": first.isoformat() if first else None}


def build_view(candidates, positions, now, cfg, params):
    _check_params(params)
    fresh_s, qmax = params["freshness_s"], params["quote_max_age_s"]
    out = {"fresh": {"long": [], "short": []}, "active": [], "protection": [], "history": [], "unknown": [],
           "connected": True, "as_of": now, "params": dict(params, note="DEMO/PROPOSED parameters - not frozen or approved"),
           "order": "eligible+valid first; score desc; setup age asc; first qualified; symbol; lifecycle id"}
    held = {(p.get("strategy"), p.get("symbol"), p.get("side")) for p in positions
            if p.get("state") in ("ACTIVE", "PROTECTION", "EXIT_PENDING", "DEGRADED")}

    for p in positions:
        r = _base(p, now)
        _qualification(r, p, now, cfg, "ENTRY")
        r.update(entry_time=p.get("entry_time"), entry_price=p.get("entry_price"), quantity=p.get("quantity"),
                 stop=p.get("stop"), reentry_of=p.get("reentry_of"))
        if _fin(p.get("entry_price")) and _fin(p.get("quantity")):
            r["entry_value"] = p["entry_price"] * p["quantity"]
        sec = POSITION_SECTIONS.get(p.get("state"))
        if not sec:
            r.update(state="UNKNOWN", tone="grey", state_text="UNKNOWN - state not established")
            out["unknown"].append(r)
            continue
        section, tone, text = sec
        r.update(state=p["state"], tone=tone, state_text=text)
        if p["state"] == "EXITED":
            r.update(pl=p.get("booked_pl"), pl_kind="BOOKED (frozen)", exit_time=p.get("exit_time"),
                     exit_price=p.get("exit_price"))
            if r["ltp"] and p.get("exit_price"):
                s = 1 if p.get("side", "long") == "long" else -1
                r["post_exit_move_pct"] = s * (r["ltp"] / p["exit_price"] - 1) * 100
        else:
            r.update(pl=p.get("unrealised_pl"), pl_kind="UNREALISED")
            qp = _quote_problem(p, now, qmax)
            if qp:
                r["warnings"].append("%s: P/L not current" % qp)
        out[section].append(r)

    ranked = {"long": [], "short": []}
    for c in candidates:
        r = _base(c, now)
        first = _qualification(r, c, now, cfg)
        age = r["setup_age_s"]
        r["blockers"] = list(c.get("blockers") or [])
        score = c.get("score")
        if c.get("side") not in ("long", "short") or first is None or not _fin(score) or age < -1:
            r.update(state="UNKNOWN", tone="grey",
                     state_text="UNKNOWN - side/score/qualification time missing, invalid or in the future")
            out["unknown"].append(r)
            continue
        if age > fresh_s:
            r.update(state="EXPIRED", tone="red", state_text="EXPIRED - setup older than freshness limit")
            out["history"].append(r)
            continue
        if (c.get("strategy"), c.get("symbol"), c.get("side")) in held:
            r.update(state="REJECTED", tone="red", state_text="REJECTED - position already held")
            r["warnings"].append("already held in this strategy: not a new buy")
            out["history"].append(r)
            continue
        if not c.get("eligible") or r["blockers"]:
            r.update(state="REJECTED", tone="red", state_text="REJECTED - " + (", ".join(r["blockers"]) or "ineligible"))
            out["history"].append(r)
            continue
        qp = _quote_problem(c, now, qmax)
        if qp:
            r.update(state="UNKNOWN", tone="grey", state_text="UNKNOWN - " + qp)
            r["warnings"].append(qp)
            out["unknown"].append(r)
            continue
        r.update(state="FRESH", tone="diamond", state_text="FRESH - entry eligible")
        ranked[c["side"]].append(r)

    for side, rows in ranked.items():
        rows.sort(key=lambda r: (-r["score"], r["setup_age_s"], r["first_qualified_at"], r["symbol"] or "",
                                 r["lifecycle_id"] or ""))
        for i, r in enumerate(rows, 1):
            r["rank"] = i
        out["fresh"][side] = rows
    # Exited positions go last in history: a consumer that keeps only the newest history rows (Core's view keeps the
    # last 50) must never drop booked trades in favour of expired/rejected candidates.
    out["history"] = ([r for r in out["history"] if r["state"] != "EXITED"]
                      + [r for r in out["history"] if r["state"] == "EXITED"])
    return out
