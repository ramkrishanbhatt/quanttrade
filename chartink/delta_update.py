"""Delta-update mechanism: send the LLM only what changed since the last cycle.

The dashboard report is several MB of JSON. Re-sending it every minute wastes tokens and
buries the few facts that matter (a new alert, a price that moved, a stop that was hit).
This module reduces each report to a compact per-call state, diffs it against the previous
state and emits only the changes.

Design rules (project policy):
  * Deterministic and pure. No network, no database, no model calls here.
  * The LLM receives the delta for interpretation only. It never decides trades, edits
    rules or places orders; the Python rules and the user keep that authority.
  * A full snapshot is still sent on the first cycle and every ``full_snapshot_every_n_cycles``
    cycles, so a dropped delta can never leave the model permanently out of sync.
"""
from __future__ import annotations

import json
from typing import Any

DEFAULTS = {
    "ltp_change_threshold_pct": 0.1,
    "full_snapshot_every_n_cycles": 60,
}
CALL_KEYS = ("history", "watchlist", "long_lifecycle", "longs", "short_lifecycle", "shorts")
STATE_FIELDS = ("ltp", "lifecycle_status", "trailing_stop", "initial_stop", "target1", "target2",
                "return_frozen", "tier", "quote_stale", "latest_confluence")


def _num(v: Any) -> float | None:
    try:
        f = float(str(v).replace(",", "").replace("₹", ""))
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def extract_state(report: dict[str, Any]) -> dict[str, Any]:
    """Compact, order-independent view of a report: calls keyed by session|rules|side|symbol, plus alert ids."""
    session = report.get("session_date")
    calls: dict[str, dict[str, Any]] = {}
    for key in CALL_KEYS:
        default_side = "short" if key.startswith("short") else "long"
        for c in report.get(key) or []:
            if not isinstance(c, dict) or not c.get("symbol"):
                continue
            side = c.get("side") or default_side
            if (c.get("session_date") or session) != session:
                continue  # only today's session is diffed; history is not live state
            cid = "|".join(str(x) for x in (c.get("session_date") or session, c.get("rules_version", ""), side, c["symbol"]))
            state = {f: c.get(f) for f in STATE_FIELDS if c.get(f) is not None}
            state.update(symbol=c["symbol"], side=side, kind=c.get("candidate_kind") or "CALL",
                         families=sorted(c.get("families") or []), entry_ltp=c.get("entry_ltp"))
            calls[cid] = state
    alerts: dict[str, dict[str, Any]] = {}
    for a in report.get("alerts") or report.get("alert_triggers") or []:
        if isinstance(a, dict):
            aid = "|".join(str(a.get(k, "")) for k in ("alert", "family", "triggered", "triggered_at"))
            alerts[aid] = {k: a.get(k) for k in ("alert", "family", "triggered", "triggered_at", "count") if a.get(k) is not None}
    return {"session_date": session, "bucket": report.get("bucket"), "calls": calls, "alerts": alerts}


def _crossed(side: str, prev: float | None, now: float | None, level: float | None) -> bool:
    """Price crossed ``level`` in the trade's favour (target) between two observations."""
    if prev is None or now is None or level is None:
        return False
    return prev < level <= now if side == "long" else prev > level >= now


def diff_states(prev: dict[str, Any] | None, new: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return only what changed. ``prev=None`` means first cycle (caller sends a full snapshot)."""
    cfg = {**DEFAULTS, **(cfg or {})}
    delta: dict[str, Any] = {"new_calls": [], "lifecycle_changes": [], "ltp_moves": [], "sl_hits": [],
                             "target_hits": [], "new_alerts": [], "dropped_calls": []}
    if prev is None:
        return delta
    threshold = cfg["ltp_change_threshold_pct"]
    for cid, c in new["calls"].items():
        old = prev["calls"].get(cid)
        if old is None:
            delta["new_calls"].append(c)
            continue
        side = c["side"]
        if c.get("lifecycle_status") != old.get("lifecycle_status") or c.get("tier") != old.get("tier"):
            delta["lifecycle_changes"].append(dict(id=cid, symbol=c["symbol"], side=side,
                                                   from_=old.get("lifecycle_status"), to=c.get("lifecycle_status"), tier=c.get("tier")))
        p, n = _num(old.get("ltp")), _num(c.get("ltp"))
        if p and n and abs(n / p - 1) * 100 >= threshold:
            delta["ltp_moves"].append(dict(id=cid, symbol=c["symbol"], ltp=n, prev=p, move_pct=round((n / p - 1) * 100, 3)))
        stop = _num(c.get("trailing_stop"))
        if c.get("return_frozen") and not old.get("return_frozen"):
            delta["sl_hits"].append(dict(id=cid, symbol=c["symbol"], side=side, ltp=n, stop=stop, status=c.get("lifecycle_status")))
        if not c.get("return_frozen"):
            for name in ("target1", "target2"):
                if _crossed(side, p, n, _num(c.get(name))):
                    delta["target_hits"].append(dict(id=cid, symbol=c["symbol"], side=side, target=name, level=_num(c.get(name)), ltp=n))
    delta["dropped_calls"] = [cid for cid in prev["calls"] if cid not in new["calls"]]
    delta["new_alerts"] = [a for aid, a in new["alerts"].items() if aid not in prev["alerts"]]
    return delta


def is_empty(delta: dict[str, Any]) -> bool:
    return not any(delta.get(k) for k in ("new_calls", "lifecycle_changes", "ltp_moves", "sl_hits", "target_hits", "new_alerts", "dropped_calls"))


def approx_tokens(payload: Any) -> int:
    """Rough size estimate (4 characters per token). For monitoring savings, not billing."""
    return len(json.dumps(payload, separators=(",", ":"), default=str)) // 4


class DeltaTracker:
    """Holds the previous state and decides what to send each cycle: full, delta or nothing."""

    def __init__(self, cfg: dict[str, Any] | None = None):
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.prev: dict[str, Any] | None = None
        self.cycle = 0

    def update(self, report: dict[str, Any]) -> dict[str, Any]:
        state = extract_state(report)
        full_due = self.prev is None or self.prev.get("session_date") != state["session_date"] \
            or self.cycle % max(1, int(self.cfg["full_snapshot_every_n_cycles"])) == 0
        delta = diff_states(None if full_due else self.prev, state, self.cfg)
        self.prev, self.cycle = state, self.cycle + 1
        if full_due:
            out = {"mode": "full", "cycle": self.cycle, "state": state}
        elif is_empty(delta):
            out = {"mode": "none", "cycle": self.cycle}  # nothing changed: do not call the LLM at all
        else:
            out = {"mode": "delta", "cycle": self.cycle, "bucket": state["bucket"], "delta": delta}
        out["approx_tokens"] = approx_tokens(out)
        out["full_state_approx_tokens"] = approx_tokens(state)
        out["note"] = "Interpretation input only. Trading decisions stay with the deterministic rules and the user."
        return out
