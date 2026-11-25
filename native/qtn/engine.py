"""Strategy engine: family events -> same-bucket confluence -> confirmation -> rank -> AUTO PAPER lifecycle.

PAPER ONLY. `config.LIVE_BROKER_EXECUTION` is False and this module contains no broker order call.

Timing contract
* evaluate_boundary(B) runs when wall clock passes minute boundary B (+grace). All features use bars COMPLETED by B.
* Family events carry event_time=B and bucket_end=ceil5(B). Confluence for bucket X is evaluated only at X, when
  every event in it is known (never before bucket completion).
* Events produced while warming up / backfilling are stored with live=0 and can never open or close a position.
* An exit-family event after entry exits the position immediately at the first usable quote observed at or after
  the event (quote recv >= B and fresh); otherwise the position becomes EXIT PENDING QUOTE until such a quote.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timedelta

from . import rules as R
from . import session as SP
from .ledger import modeled_costs, sign, strategy_summary
from .timeutil import IST, UTC, session_bounds, to_ist


# Stored precision of stop levels (paper trigger levels, not order prices). Every stored stop is round(x, 4); stops are
# NOT snapped to the exchange tick (Upstox tick_size is in paise; snapping would change strategy semantics).
STOP_PRICE_DP = 4


def ceil5(t: datetime) -> datetime:
    open_, _ = session_bounds(t.date())
    mins = (t - open_).total_seconds() / 60.0
    k = int(-(-mins // 5))
    return open_ + timedelta(minutes=5 * k)


def hhmm(t: datetime) -> str:
    return to_ist(t).strftime("%H:%M")


def iso(t):
    return to_ist(t).isoformat(timespec="seconds") if t else None


def ruleset_hash(rs: dict) -> str:
    return hashlib.sha256(json.dumps(rs, sort_keys=True).encode()).hexdigest()[:16]


def tradable(q, after, now, max_age_s, session):
    """Pricing policy for paper entries/exits (review 2026-10-16).
    A quote is tradable only if it carries an exchange last-trade time (ltt) on the bound session, that trade
    happened AT/AFTER `after` (qualification or exit-event boundary), and it was received within max_age_s of `now`.
    A freshly received snapshot of an older trade is NOT a new tradable price; the position waits (EXIT PENDING
    QUOTE / no entry) until a trade prints. Unchanged prices are fine as long as a new trade printed them."""
    if not q or q.get("ltp") is None or q.get("ltt") is None or q.get("recv") is None:
        return False
    if q["ltt"].date().isoformat() != session or q["ltt"] < after:
        return False
    return (now - q["recv"]).total_seconds() <= max_age_s


class StrategyRunner:
    def __init__(self, ruleset: dict, ledger, session_date, fallback_qty: int = 100, known_fields=None,
                 monitor_only: bool = False):
        R.validate_ruleset(ruleset, known_fields)
        self.rs = ruleset
        self.name = ruleset["ruleset_id"]
        self.hash = ruleset_hash(ruleset)
        self.monitor_only = monitor_only
        self.role = ruleset["role"]
        self.version = ruleset["version"] + {"SHADOW": " · SHADOW", "RESEARCH": " · RESEARCH · SHADOW-LEDGER"}.get(self.role, "") + \
            (" · MONITOR-ONLY (previous config %s)" % self.hash if monitor_only else "")
        self.shadow = ruleset["role"] != "MAIN"   # SHADOW and RESEARCH are both non-main, isolated ledgers
        self.sid = "%s@%s" % (self.name, self.hash)   # every stored row is namespaced by the immutable config hash
        self.summary_id = self.sid
        self.ledger = ledger
        self.session = str(session_date)
        self.fallback_qty = fallback_qty
        self.quantity_sizer = None  # optional prospective PAPER sizing; existing positions retain recorded quantity
        self.pending_entries = {}   # sized reservations (pid -> candidate); filled only by a LATER trade (review R1)
        self.families = [f for f in ruleset["families"] if f.get("enabled", True)]
        self.fam_by_name = {f["name"]: f for f in ruleset["families"]}
        conf = ruleset["confluence"]
        self.primary = {"long": set(conf["long_primary"]), "short": set(conf["short_primary"])}
        self.events = {}        # symbol -> {bucket_end_iso: {family: live}}
        self.first_event = {}   # (symbol, family) -> iso
        self.calls = {}         # key -> call dict
        self.positions = {}     # id -> position dict
        self.candidates = []    # entries proposed at the current boundary
        # Optional read-only Core feed: technical qualification independent of THIS runner's held positions/budget.
        self.core_observer_enabled = False
        self.core_observations = []
        self.core_observer_bucket = None
        self.core_held_pairs = frozenset()   # (symbol, side) Core holds: re-check the SAME selection groups each boundary
        self.core_rule_checks = []
        self.core_observer_error = None
        self.ev_time = {}       # (symbol, bucket, family) -> event_time iso
        # Challenger-only policy (TREND_RUNNER_CHALLENGER_CONTRACT.md). Absent in Main/Shadow rulesets, so every branch
        # gated on these keeps their behaviour byte-for-byte.
        self.xp = ruleset.get("exit_policy") or {}
        self.reentry = ruleset.get("reentry") or {}
        self.trend = self.xp.get("mode") == "TREND_RUNNER"
        # Corrected-release lifecycle fixes (docs/research/2026-10-22/CHANGESET_AND_TESTS.md). Absent in native_v1 Main and
        # Shadow, so their frozen semantics (including the known trail-comparison defect) stay byte-for-byte.
        self.fixes = ruleset.get("lifecycle_fixes") or {}
        self.retest_revised = bool(self.xp.get("retest_revised_bars") or self.fixes.get("retest_revised_bars"))
        # Cash-equity session phases (qtn/session.py). The desk sets session_cal (dated eligibility); None = UNKNOWN.
        self.cas = self.fixes.get("session_phases") == "NSE_CASH_CAS_V1"
        self.session_cal = None
        # TR60 (docs/research/2026-10-22/TR60_CONTRACT.md): immediate standing-book share rule and technical invalidation.
        _fr = (self.xp.get("fast_reversal") or {}) if self.trend else {}
        self.book_rule = _fr if (_fr.get("enabled") and _fr.get("rule") == "OPPOSING_SHARE_GT") else None
        _ti = (self.xp.get("technical_invalidation") or {}) if self.trend else {}
        self.health_cfg = _ti if _ti.get("enabled") else None
        # Exit pricing for TR60 exits (book / invalidation): CAUSAL_POST_DECISION = only a trade strictly after the decision
        # cutoff, received within max_trade_age_s of its trade time and not in the future, may price the exit.
        self.exec_cfg = (self.xp.get("execution") or {}) if self.trend else {}
        self._fr = {}           # position id -> FAST_REVERSAL debounce state (memory only; resets on restart)
        self.extended = ruleset.get("universe_scope") == "EXTENDED"   # else NIFTY 500 core members only
        self.market = {}        # set by the desk each boundary: {"regime": {...}, "circuits": {key: (lo, hi)}}
        ledger.save_ruleset(self.hash, ruleset)
        self._load()

    # ---------- persistence ----------
    def _load(self):
        for c in self.ledger.calls(self.session):
            if c.get("ruleset_hash") == self.hash:
                self.calls[c["key"]] = c
        for p in self.ledger.positions(self.session):
            if p.get("ruleset_hash") == self.hash:
                self.positions[p["id"]] = p
        for e in self.ledger.events(self.sid, self.session):
            self.events.setdefault(e["symbol"], {}).setdefault(e["bucket_end"], {})[e["family"]] = bool(e["live"])
            self.ev_time[(e["symbol"], e["bucket_end"], e["family"])] = e["event_time"]
            k = (e["symbol"], e["family"])
            if k not in self.first_event or e["event_time"] < self.first_event[k]:
                self.first_event[k] = e["event_time"]

    def call_key(self, side, symbol):
        return json.dumps([self.session, self.version, side, symbol, self.hash], separators=(",", ":"))

    # ---------- families ----------
    def eval_families(self, symbol, B, snap, kinds, live, fresh):
        rows = []
        bucket = iso(ceil5(B))
        detail = {}
        for fam in self.families:
            tf_kind = fam["evaluate_on"].split("_")[0]
            if tf_kind not in kinds:
                continue
            if not fresh.get(tf_kind, False):
                detail[fam["name"]] = R.UNKNOWN
                continue
            # candidate-only keys (freeze epoch): no event before its own evidence exists / unless extra windows are fresh
            if fam.get("not_before_ist") and hhmm(B) < fam["not_before_ist"]:
                detail[fam["name"]] = R.UNKNOWN
                continue
            if any(not fresh.get(k, False) for k in fam.get("requires_fresh", ())):
                detail[fam["name"]] = R.UNKNOWN
                continue
            res = R.evaluate(fam["condition"], snap)
            detail[fam["name"]] = res
            if res != R.TRUE:
                continue
            slot = self.events.setdefault(symbol, {}).setdefault(bucket, {})
            if fam["name"] in slot:
                continue
            slot[fam["name"]] = live
            self.ev_time[(symbol, bucket, fam["name"])] = iso(B)
            k = (symbol, fam["name"])
            if k not in self.first_event:
                self.first_event[k] = iso(B)
            rows.append((self.sid, self.session, symbol, fam["name"], fam["side"], bucket, iso(B),
                         datetime.now(UTC).isoformat(timespec="seconds"), 1 if live else 0, fam["credit_group"]))
        return rows, detail

    def bucket_families(self, symbol, bucket_iso, live_only=False):
        slot = self.events.get(symbol, {}).get(bucket_iso, {})
        return {f for f, lv in slot.items() if lv or not live_only}

    # ---------- confluence + confirmation ----------
    def confluence(self, symbol, bucket_iso, side):
        fams = self.bucket_families(symbol, bucket_iso)
        prim = fams & self.primary[side]
        groups = sorted({self.fam_by_name[f]["credit_group"] for f in prim})
        other = "short" if side == "long" else "long"
        opp = fams & self.primary[other]
        opp_groups = {self.fam_by_name[f]["credit_group"] for f in opp}
        conflict = bool(opp) if side == "long" else len(opp_groups) >= 2
        live = all(self.events[symbol][bucket_iso].get(f) for f in prim) if prim else False
        need = self.rs["confluence"]["min_distinct_credit_groups"]
        valid = len(groups) >= need
        req = (self.rs["confluence"].get("required_any_primary") or {}).get(side)
        if req and not (prim & set(req)):          # candidate-only key: e.g. original technical IB must be present
            valid = False
        return {"bucket": bucket_iso, "families": sorted(fams), "primary": sorted(prim), "credit_groups": groups,
                "valid": valid, "conflict": conflict, "live": live,
                "supporting": sorted(fams - prim)}

    def confirm(self, side, snap, early):
        spec = self.rs["confirmation"][side]
        groups, traces = {}, {}
        for g in spec["required"] + spec["optional"]:
            cond = g.get("condition_early") if (early and "condition_early" in g) else g["condition"]
            tr = []
            res = R.evaluate(cond, snap, tr)
            groups[g["name"]] = {"TRUE": "PASS", "FALSE": "FAIL", "UNKNOWN": "NOT AVAILABLE"}[res]
            traces[g["name"]] = tr
        req = [g["name"] for g in spec["required"]]
        opt = [g["name"] for g in spec["optional"]]
        passed_opt = sum(groups[n] == "PASS" for n in opt)
        req_ok = all(groups[n] == "PASS" for n in req)
        req_unknown = any(groups[n] == "NOT AVAILABLE" for n in req)
        return {"groups": groups, "required": req, "optional": opt, "optional_passed": passed_opt,
                "min_optional": spec["min_optional"], "confirmed": req_ok and passed_opt >= spec["min_optional"],
                "required_unknown": req_unknown, "traces": traces}

    def vetoes(self, side, snap):
        out = []
        for v in self.rs.get("veto", []):
            if v["side"] != side:
                continue
            res = R.evaluate(v["condition"], snap)
            out.append({"name": v["name"], "result": res, "policy": v.get("unknown_policy", "disclose")})
        return out

    def entry_plan(self, side, snap, early, quote_ltp):
        risk = self.rs["risk"]
        a = self.rs["entry"]["anchors"]["early" if early else "late"]
        vwap, atr = snap.get(a["vwap"]), snap.get(a["atr"])
        anchor = snap.get(a["resistance"] if side == "long" else a["support"])
        q = quote_ltp
        if any(v is None or v <= 0 for v in (q, vwap, atr, anchor)):
            return None, "PRICE_VWAP_ATR_OR_TRIGGER_MISSING"
        s = sign(side)
        if side == "long":
            low, high = vwap - atr * risk["zone_atr_multiple"], anchor
            stop = low - atr * risk["stop_atr_multiple"]
        else:
            low, high = anchor, vwap + atr * risk["zone_atr_multiple"]
            stop = high + atr * risk["stop_atr_multiple"]
        if low <= 0 or high < low:
            return None, "INVERTED_ENTRY_ZONE"
        if (side == "long" and q < low) or (side == "short" and q > high):
            return None, "QUOTE_BEFORE_ENTRY_ZONE"
        r = s * (q - stop)
        if stop <= 0 or not 0 < 100 * r / q <= risk["maximum_stop_distance_pct"]:
            return None, "INVALID_OR_EXCESSIVE_STOP_DISTANCE"
        ext = max(0.0, s * (q / anchor - 1) * 100)
        if ext > risk["maximum_trigger_extension_pct"]:
            return None, "TRIGGER_EXTENSION_EXCEEDED"
        t1, t2 = (q + s * r * m for m in risk["target_r_multiples"])
        return {"entry_range_low": low, "entry_range_high": high, "initial_stop": stop, "target1": t1, "target2": t2,
                "risk_per_share": r, "risk_pct": 100 * r / q, "extension_pct": ext, "anchor": anchor,
                "anchor_field": a["resistance"] if side == "long" else a["support"], "vwap_field": a["vwap"],
                "atr_field": a["atr"], "vwap": vwap, "atr": atr}, None

    def evaluate_bucket(self, symbol, inst_key, B, snap, quote, live, now_recv):
        """Called at 5m boundaries B (bucket end == B). Returns funnel rows."""
        bucket = iso(B)
        if self.core_observer_enabled and self.core_observer_bucket != bucket:
            self.core_observations = []
            self.core_rule_checks = []
            self.core_observer_bucket = bucket
            self.core_observer_error = None
        rows = []
        early = hhmm(B) < self.rs["entry"]["early_until_ist"]
        if self.core_observer_enabled and self.core_held_pairs and live:
            try:
                self._core_rule_check(symbol, bucket, snap, early)
            except Exception as exc:      # Core-only failure never affects this runner's evaluation (L1)
                self.core_observer_error = "rule check: %s: %s" % (type(exc).__name__, str(exc)[:160])
        for side in ("long", "short"):
            cf = self.confluence(symbol, bucket, side)
            if not cf["primary"]:
                continue
            key = self.call_key(side, symbol)
            reasons = []
            classification = "DISCOVERY"
            call = self.calls.get(key)
            first_disc = min([self.first_event[(symbol, f)] for f in self.primary[side] if (symbol, f) in self.first_event] or [bucket])
            if not cf["valid"]:
                reasons.append("CONFLUENCE_BELOW_%d_CREDIT_GROUPS" % self.rs["confluence"]["min_distinct_credit_groups"])
            if cf["conflict"]:
                reasons.append("DIRECTION_CONFLICT_IN_BUCKET")
            hard = set(self.rs["entry"]["hard_conflict_families"][side]) & set(cf["families"])
            if hard:
                reasons.append("OPPOSING_EXIT_FAMILY:" + ",".join(sorted(hard)))
            assessment = None
            if cf["valid"]:
                snap2 = dict(snap)
                snap2["bucket_volume_blast"] = 1.0 if "VOLUME BLAST DETECTOR" in cf["families"] else 0.0
                conf = self.confirm(side, snap2, early)
                vt = self.vetoes(side, snap)
                vetoed = [v["name"] for v in vt if v["result"] == R.TRUE]
                undisclosed = [v["name"] for v in vt if v["result"] == R.UNKNOWN]
                if vetoed:
                    reasons.append("VETO:" + ",".join(vetoed))
                missing_req = [n for n in conf["required"] if conf["groups"][n] == "NOT AVAILABLE"]
                failed_req = [n for n in conf["required"] if conf["groups"][n] == "FAIL"]
                if failed_req:
                    reasons.append("REQUIRED_FAIL:" + ",".join(failed_req))
                elif missing_req:
                    reasons.append("REQUIRED_UNKNOWN:" + ",".join(missing_req))
                elif not conf["confirmed"]:
                    reasons.append("CONFIRMATION_NOT_MET")
                score = (40 if conf["groups"].get("STRUCTURE") == "PASS" else 0) + 20 * conf["optional_passed"] \
                    + 10 * max(0, len(cf["credit_groups"]) - 2)
                score = min(100, score)
                assessment = {"native": True, "classification": None, "groups": conf["groups"],
                              "required_groups": conf["required"], "optional_groups": conf["optional"],
                              "optional_passed": conf["optional_passed"], "min_optional": conf["min_optional"],
                              "early_15m_excluded": early, "vetoes": vt, "mast": ("MAST NOT SHOWN" if undisclosed else
                              ("MAST CONFLICT" if vetoed else "MAST CLEAR")), "mast_entry_gate": "FAIL" if vetoed else "PASS",
                              "score": score, "score_is_probability": False, "order_share": None,
                              "order_flow_basis": "UNAVAILABLE from Upstox (Chartink order-quantity classification)",
                              "alert_coverage": {"complete": bool(live), "warnings": [] if live else ["Backfill/warm-up bucket: entry blocked"]},
                              "missing_group": ", ".join(k for k, v in conf["groups"].items() if v == "NOT AVAILABLE") or "None",
                              "evaluated_at": bucket, "traces": conf["traces"]}
                if conf["confirmed"] and not vetoed and not cf["conflict"] and not hard:
                    classification = "DIAMOND"
                else:
                    classification = "WATCHLIST"
            # call record (watchlist or call), never an execution signal by itself
            if call is None:
                call = {"key": key, "strategy": self.name, "session_date": self.session, "rules_version": self.version,
                        "ruleset_hash": self.hash, "symbol": symbol, "instrument_key": inst_key, "side": side,
                        "candidate_kind": "WATCHLIST", "tier": "WATCHLIST", "lifecycle_status": "WATCH",
                        "first_discovery": first_disc, "first_valid_confluence": None, "latest_confluence": None,
                        "buckets": [], "families": [], "supporting_families": [], "sequence": [],
                        "shadow": self.shadow}
                self.calls[key] = call
            call["first_discovery"] = min(call["first_discovery"], first_disc)
            if cf["valid"]:
                call["first_valid_confluence"] = call["first_valid_confluence"] or bucket
                call["latest_confluence"] = bucket
                if bucket not in call["buckets"]:
                    call["buckets"].append(bucket)
            call["families"] = cf["primary"]
            call["supporting_families"] = cf["supporting"]
            call["sequence"] = sorted(({"family": f, "observed_at": self.first_event[(symbol, f)]}
                                       for f in set(self.primary[side]) | {"VOLUME BLAST DETECTOR"} if (symbol, f) in self.first_event),
                                      key=lambda x: x["observed_at"])
            call["persistence_state"] = "PERSISTENT" if len(call["buckets"]) > 1 else "NEW"
            if assessment:
                miss = [n for n in assessment.get("required_groups", []) if assessment["groups"].get(n) == "NOT AVAILABLE"]
                fail = [n for n in assessment.get("required_groups", []) if assessment["groups"].get(n) == "FAIL"]
                if classification == "DIAMOND":
                    assessment["classification"] = "LONG DIAMOND" if side == "long" else "SHORT DIAMOND — RESEARCH"
                elif miss and not fail:
                    assessment["classification"] = "WATCHLIST — REQUIRED %s UNAVAILABLE" % "/".join(miss)
                else:
                    assessment["classification"] = "LONG WATCHLIST" if side == "long" else "SHORT WATCHLIST — RESEARCH"
                call["current_assessment"] = assessment
                call["last_observed_capture"] = bucket
                call["score"] = assessment["score"]
            if self.core_observer_enabled and classification == "DIAMOND":
                try:
                    self._observe_core_qualification(call, inst_key, B, snap, quote, live and cf["live"], now_recv, early, assessment)
                except Exception as exc:  # Core-only failure never affects this runner's evaluation (L1)
                    self.core_observer_error = "observer: %s: %s" % (type(exc).__name__, str(exc)[:160])
            # Existing baseline admission/position gates remain unchanged.
            # entry
            if classification == "DIAMOND":
                pid, episode, prior, block = key, 1, None, ("POSITION_EXISTS" if key in self.positions else None)
                if self.reentry.get("enabled"):
                    pid, episode, prior, block = self._episode(key, B)
                if not block and self.pending_entries and any(pc["call"]["symbol"] == symbol for pc in self.pending_entries.values()):
                    block = "PAPER_ENTRY_PENDING"         # sized reservation awaiting its later fill (absent without sizing)
                if not block and self.reentry.get("no_opposite_side_overlap"):
                    other = [p for p in self.open_positions(symbol) if p["side"] != side]
                    pending = [p for p in self.open_positions(symbol) if p["paper_state"] == "EXIT PENDING QUOTE"]
                    block = "EXIT_PENDING_ON_SYMBOL" if pending else ("OPPOSITE_SIDE_POSITION_OPEN" if other else None)
                cutoff_ok = self.rs["entry"]["first_new_entry_ist"] <= hhmm(B) <= self.rs["entry"]["last_new_entry_ist"]
                fresh_quote = tradable(quote, B, now_recv, self.rs["entry"]["quote_max_age_s"], self.session)
                continuous = not fresh_quote or self._continuous(inst_key, quote["ltt"])
                if self.monitor_only:
                    reasons.append("MONITOR_ONLY_CONFIG_NO_NEW_ENTRIES")
                elif block:
                    reasons.append(block)
                elif not live or not cf["live"]:
                    reasons.append("BACKFILL_BUCKET_NO_ENTRY")
                elif not cutoff_ok:
                    reasons.append("OUTSIDE_ENTRY_WINDOW")
                elif not fresh_quote:
                    reasons.append("NO_FRESH_POST_QUALIFICATION_TRADE")
                elif not continuous:
                    reasons.append("NO_CONTINUOUS_TRADING")
                else:
                    plan, why = self.entry_plan(side, snap, early, quote["ltp"])
                    if not why and self.rs.get("regime_gate"):          # shadow-only market-direction gate
                        why = self._regime_block(side)
                        if assessment is not None:
                            assessment["regime"] = dict(self.market.get("regime") or {}, gate=why or "PASS")
                    if not why and self.rs.get("entry_filters"):        # shadow-only circuit-limit gate
                        why = self._circuit_block(side, quote, inst_key)
                    if why:
                        reasons.append(why)
                    else:
                        self.candidates.append({"call": call, "plan": plan, "quote": quote, "assessment": assessment,
                                                "pid": pid, "episode": episode, "prior_id": prior,
                                                "rank": (assessment["score"], len(cf["credit_groups"])),
                                                "first": call["first_discovery"], "inst_key": inst_key, "B": B,
                                                "snap": {k: snap.get(k) for k in plan_fields(plan)}})
                        reasons.append("ELIGIBLE_RANKING")
            rows.append((self.sid, self.session, symbol, side, bucket, classification, json.dumps(reasons),
                         json.dumps((assessment or {}).get("groups")), json.dumps(cf["families"]), 1 if live else 0))
            call["last_funnel"] = {"bucket": bucket, "classification": classification, "reasons": reasons}
        return rows

    def _core_rule_check(self, symbol, bucket, snap, early):
        """Read-only: the SAME confirmation groups this runner uses to select, evaluated for a symbol Core holds,
        whether or not it is a candidate this bucket. Never changes this runner's calls, positions or budget."""
        for side in ("long", "short"):
            if (symbol, side) not in self.core_held_pairs:
                continue
            cf = self.confluence(symbol, bucket, side)
            snap2 = dict(snap)
            snap2["bucket_volume_blast"] = 1.0 if "VOLUME BLAST DETECTOR" in cf["families"] else 0.0
            conf = self.confirm(side, snap2, early)
            # Holding checks must not turn an old as-of quote into a confirmed structural failure.
            # Production snapshots always carry this timestamp; missing evidence is UNKNOWN.
            qt = getattr(snap, "asof_quote_ltt", None)
            try:
                boundary = datetime.fromisoformat(bucket)
                quote_valid = qt is not None and qt.tzinfo is not None and qt.date() == boundary.date() and 0 <= (boundary - qt).total_seconds() <= self.rs["entry"]["quote_max_age_s"]
            except (TypeError, ValueError, AttributeError):
                quote_valid = False
            self.core_rule_checks.append({"symbol": symbol, "side": side, "bucket": bucket,
                                          "source_hash": self.hash,
                                          "price_evidence_status": "VALID" if quote_valid else "MISSING_OR_STALE",
                                          "price_trade_time": qt.isoformat() if isinstance(qt, datetime) else None,
                                          "assessment": {"groups": dict(conf["groups"]), "required_groups": list(conf["required"]),
                                                         "optional_groups": list(conf["optional"]),
                                                         "min_optional": conf["min_optional"], "early_15m_excluded": early}})

    def _observe_core_qualification(self, call, inst_key, B, snap, quote, live, now_recv, early, assessment):
        """Technical evidence observer ONLY. It never opens a source position or changes its selection budget."""
        side = call["side"]
        if self.monitor_only or not live:
            return
        if not self.rs["entry"]["first_new_entry_ist"] <= hhmm(B) <= self.rs["entry"]["last_new_entry_ist"]:
            return
        if not tradable(quote, B, now_recv, self.rs["entry"]["quote_max_age_s"], self.session):
            return
        if not self._continuous(inst_key, quote["ltt"]):
            return
        plan, why = self.entry_plan(side, snap, early, quote["ltp"])
        if why or (self.rs.get("regime_gate") and self._regime_block(side)):
            return
        if self.rs.get("entry_filters") and self._circuit_block(side, quote, inst_key):
            return
        self.core_observations.append({"call": call, "plan": plan, "quote": quote, "assessment": assessment,
                                       "inst_key": inst_key, "B": B,
                                       "snap": {k: snap.get(k) for k in plan_fields(plan)}})

    def _regime_block(self, side):
        """Market-direction gate (ruleset `regime_gate`). Blocks NEW entries against a broad move: longs when the
        index is below its previous close AND few core stocks are up; shorts in the mirror case. Unknown -> blocked."""
        g, m = self.rs["regime_gate"], self.market.get("regime") or {}
        if m.get("index_pct") is None or m.get("adv_share") is None or m.get("n", 0) < g["min_quotes"]:
            return "REGIME_UNKNOWN"
        if g.get("mode") == "ALIGN":              # trend-aligned candidate: trade only WITH the broad market
            if side == "long" and not (m["index_pct"] > 0 and m["adv_share"] >= g["long_align_min_adv_share"]):
                return "REGIME_NOT_ALIGNED_LONG"
            if side == "short" and not (m["index_pct"] < 0 and m["adv_share"] <= g["short_align_max_adv_share"]):
                return "REGIME_NOT_ALIGNED_SHORT"
            return None
        if side == "long" and m["index_pct"] < 0 and m["adv_share"] < g["long_min_adv_share"]:
            return "REGIME_BLOCK_LONG"
        if side == "short" and m["index_pct"] > 0 and m["adv_share"] > g["short_max_adv_share"]:
            return "REGIME_BLOCK_SHORT"
        return None

    def _circuit_block(self, side, quote, inst_key):
        """No long within `circuit_buffer_pct` of the upper circuit, no short near the lower (no realistic fill).
        Limits come from the day's Upstox quote snapshot; unknown limits block the entry."""
        lim = (self.market.get("circuits") or {}).get(inst_key)
        if not lim or not lim[0] or not lim[1]:
            return "CIRCUIT_LIMIT_UNKNOWN"
        buf = self.rs["entry_filters"].get("circuit_buffer_pct", 1.0) / 100.0
        q = quote["ltp"]
        if side == "long" and q >= lim[1] * (1 - buf):
            return "AT_UPPER_CIRCUIT"
        if side == "short" and q <= lim[0] * (1 + buf):
            return "AT_LOWER_CIRCUIT"
        return None

    def _episode(self, call_key, B):
        """Re-entry gate (challenger only). Returns (position id, episode, prior position id, blocking reason or None).
        A new episode needs: previous episode EXITED, episodes < max, a 5m bucket starting at/after the exit (families
        observed after it), and the cooldown elapsed. Ids are deterministic so a restart cannot duplicate an entry."""
        eps = sorted((p for p in self.positions.values() if p.get("call_key", p["id"]) == call_key),
                     key=lambda p: p.get("episode", 1))
        if not eps:
            return call_key, 1, None, None
        last = eps[-1]
        if not last["return_frozen"]:
            return call_key, len(eps), None, "POSITION_EXISTS"
        if len(eps) >= self.reentry.get("max_episodes_per_symbol_side_day", 2):
            return call_key, len(eps), None, "REENTRY_LIMIT"
        exit_t = datetime.fromisoformat(last["exit_time"])
        if B - timedelta(minutes=5) < exit_t:
            return call_key, len(eps), None, "REENTRY_NEEDS_NEW_BUCKET_AFTER_EXIT"
        if B < exit_t + timedelta(minutes=self.reentry.get("cooldown_minutes", 15)):
            return call_key, len(eps), None, "REENTRY_COOLDOWN"
        return "%s#%d" % (call_key, len(eps) + 1), len(eps) + 1, last["id"], None

    def finalize_boundary(self, B, now_utc):
        """Open the highest-ranked eligible candidates for this bucket (declared selection limit)."""
        sel = self.rs.get("selection", {})
        limit = sel.get("max_new_entries_per_bucket", 5)
        day_cap = sel.get("max_new_entries_per_day")       # None = no cap (declared explicitly in the ruleset)
        open_cap = sel.get("max_open_positions")
        picks = sorted(self.candidates, key=lambda c: (-c["rank"][0], -c["rank"][1], c["first"], c["call"]["symbol"]))
        opened = []
        if self.pending_entries:
            self._expire_pending(B, now_utc)
        for i, c in enumerate(picks):
            call = c["call"]
            if i >= limit:
                call["last_funnel"]["reasons"].append("SELECTION_LIMIT_PER_BUCKET")
                continue
            if day_cap is not None and len(self.positions) + len(self.pending_entries) >= day_cap:
                call["last_funnel"]["reasons"].append("SELECTION_LIMIT_PER_DAY")
                continue
            if open_cap is not None and len(self.open_positions()) + len(self.pending_entries) >= open_cap:
                call["last_funnel"]["reasons"].append("SELECTION_LIMIT_OPEN_POSITIONS")
                continue
            if self.quantity_sizer is not None:
                # R1: size now, freeze it in a reservation, fill only on a LATER trade (on_quote -> _fill_pending).
                from .paper_quantity import safe
                sized = safe(self.quantity_sizer, call['symbol'], 'intraday', None)
                call['paper_quantity'] = sized
                if not sized.get('quantity'):
                    call.setdefault('last_funnel', {}).setdefault('reasons', []).append('PAPER_QUANTITY_UNKNOWN: '+str(sized.get('reason','no capacity')))
                    continue
                self.pending_entries[c.get("pid") or call["key"]] = dict(c, paper_quantity=sized)
                call['paper_entry_state'] = 'RESERVED_AWAITING_LATER_TRADE'
                call.setdefault('last_funnel', {}).setdefault('reasons', []).append('PAPER_ENTRY_RESERVED')
                continue
            opened.append(self._open(c, now_utc))
        self.candidates = []
        return opened

    def _expire_pending(self, B, now_utc):
        from .paper_quantity import expired
        for pid, c in list(self.pending_entries.items()):
            if expired(c['paper_quantity'], B):
                self._drop_pending(pid, 'PAPER_ENTRY_EXPIRED_NO_LATER_TRADE')

    def _drop_pending(self, pid, reason):
        c = self.pending_entries.pop(pid)
        c['call']['paper_entry_state'] = reason
        c['call'].setdefault('last_funnel', {}).setdefault('reasons', []).append(reason)

    def _fill_pending(self, symbol, quote, now_utc):
        """Fill a sized reservation at the first accepted trade strictly AFTER the sizing decision (review R1).
        Price is that later trade's own LTP; the pre-decision boundary quote is kept only as `decision_reference`."""
        from .paper_quantity import fill_ok, moment
        opened = []
        for pid, c in [(k, v) for k, v in self.pending_entries.items() if v['call']['symbol'] == symbol]:
            sz, ltt = c['paper_quantity'], quote['ltt']
            ok, why = fill_ok(sz, ltt)
            if why == 'EXPIRED':
                self._drop_pending(pid, 'PAPER_ENTRY_EXPIRED_NO_LATER_TRADE')
                continue
            if not ok:
                continue                                   # trade at/before the decision: wait for a later one
            if not tradable(quote, moment(sz['decision_at']), quote['recv'], self._qmax(), self.session) \
                    or not hhmm(ltt) <= self.rs["entry"]["last_new_entry_ist"] \
                    or (self.cas and not self._continuous(c['inst_key'], ltt)):
                continue
            plan, side, px = c['plan'], c['call']['side'], quote['ltp']
            if (side == 'long' and not plan['initial_stop'] < px < plan['target1']) or \
                    (side == 'short' and not plan['target1'] < px < plan['initial_stop']):
                self._drop_pending(pid, 'PAPER_FILL_PRICE_OUTSIDE_PLAN')
                continue
            ref = c['quote']
            del self.pending_entries[pid]
            p = self._open(dict(c, quote=quote), now_utc)
            p['paper_fill'] = {'basis': 'FIRST ACCEPTED TRADE AFTER SIZING DECISION; PAPER NOT BROKER FILL',
                               'decision_at': sz['decision_at'], 'fill_trade_time': iso(ltt),
                               'decision_reference': {'ltp': ref['ltp'], 'ltt': iso(ref.get('ltt')), 'recv': iso(ref['recv'])}}
            self.ledger.upsert_position(p, now_utc)
            opened.append(p)
        return opened

    def _open(self, c, now_utc):
        call, plan, q = c["call"], c["plan"], c["quote"]
        side = call["side"]
        sizing = c.get('paper_quantity')
        pid = c.get("pid") or call["key"]
        if pid != call["key"]:
            # re-entry: a NEW call row for the new episode; the closed episode's call stays frozen and visible
            call = json.loads(json.dumps({k: v for k, v in call.items() if k not in (
                "exit_signal_ltp", "exit_signal_time", "after_exit_pct", "gain_since_entry_pct", "return_frozen")},
                default=str))                             # deep copy: the episode-1 call keeps its own lists
            call.update(key=pid, episode=c["episode"], prior_position_id=c["prior_id"], call_key=c["call"]["key"])
            self.calls[pid] = call
        p = {"id": pid, "strategy": self.name, "rules_version": self.version, "ruleset_hash": self.hash,
             "session_date": self.session, "symbol": call["symbol"], "instrument_key": c["inst_key"], "side": side,
             "shadow": self.shadow, "paper_state": "OPEN", "return_frozen": False,
             "quantity": sizing['quantity'] if sizing else self.fallback_qty,
             "quantity_source": sizing['policy'] if sizing else 'fallback_100',
             "quantity_basis": sizing['basis'] if sizing else 'Fallback 100 simulated shares (Chartink daily buy avg qty UNAVAILABLE from Upstox); frozen at entry',
             "entry_price": q["ltp"], "entry_time": iso(q["recv"]), "entry_quote_ltt": iso(q.get("ltt")),
             "qualification_time": iso(c["B"]), "first_discovery": call["first_discovery"],
             "first_valid_confluence": call["first_valid_confluence"], "latest_confluence": call["latest_confluence"],
             "families": call["families"], "initial_stop": plan["initial_stop"], "trailing_stop": plan["initial_stop"],
             "target1": plan["target1"], "target2": plan["target2"], "plan": plan, "entry_snapshot": c["snap"],
             "entry_assessment": {k: v for k, v in (c["assessment"] or {}).items() if k != "traces"},
             "pricing_assumption": "Entry at first observed post-qualification LTP; no slippage on entry; no broker fill inferred",
             "ltp": q["ltp"], "valuation_time": iso(q["recv"]), "quote_stale": False, "mfe_pct": 0.0, "mae_pct": 0.0,
             "life_high": q["ltp"], "life_low": q["ltp"], "t1_touched_time": None, "profit_protection_reached": False,
             "stop_since": iso(q["ltt"]), "evidence_until": iso(q["ltt"]), "last_ltt": iso(q["ltt"]),
             "lifecycle_policy": {"config_hash": self.hash, "risk": self.rs["risk"], "entry": self.rs["entry"]},
             "exit_families": self.rs["entry"]["exit_families"][side], "trailing_history": [
                 {"t": iso(q["recv"]), "stop": plan["initial_stop"], "reason": "initial"}]}
        if sizing:
            p['paper_quantity'] = sizing
            call.update(quantity=sizing['quantity'],quantity_source=sizing['policy'],quantity_basis=sizing['basis'],paper_quantity=sizing)
        if self.reentry.get("enabled"):
            p.update(call_key=c["call"]["key"], episode=c.get("episode", 1), prior_position_id=c.get("prior_id"))
        if self.trend:
            p["exit_policy"] = self.xp.get("mode")
        self.positions[pid] = p
        call.update(candidate_kind="CALL", tier="DIAMOND", lifecycle_status="ACTIVE", entry_time=p["entry_time"],
                    entry_ltp=p["entry_price"], initial_stop=p["initial_stop"], trailing_stop=p["trailing_stop"],
                    target1=p["target1"], target2=p["target2"], entry_range_low=plan["entry_range_low"],
                    entry_range_high=plan["entry_range_high"], assessment=p["entry_assessment"], rank_score=call.get("score"))
        self.ledger.upsert_position(p, now_utc)
        self.ledger.add_trail(pid, p["entry_time"], p["initial_stop"], "initial")
        self.ledger.add_path(pid, p["entry_time"], p["entry_price"], "entry")
        self.ledger.upsert_call(call, now_utc)
        return p

    # ---------- monitoring ----------
    # Chronology contract (review 2026-10-16, P1 trailing-stop):
    #  * MFE/MAE use LIFETIME extremes since entry.
    #  * Stop/target evidence is consumed IN ORDER: completed 1m bars (oldest first, each once) then the current
    #    trade. A piece of evidence is tested only against the stop that was in force when it happened; a stop
    #    tightened at boundary B is never tested against evidence from before B (`stop_since`, `evidence_until`).
    #  * A same-piece stop+T2 touch is AMBIGUOUS and resolved conservatively (stop first).
    def open_positions(self, symbol=None):
        return [p for p in self.positions.values() if not p["return_frozen"] and (symbol is None or p["symbol"] == symbol)]

    def _qmax(self):
        return self.rs["entry"]["quote_max_age_s"]

    def on_exit_events(self, symbol, B, quote, now_recv, now_utc):
        """Immediate exit processing for exit-family events produced at boundary B."""
        bucket = iso(ceil5(B))
        fams = self.events.get(symbol, {}).get(bucket, {})
        for p in self.open_positions(symbol):
            if p["paper_state"] == "EXIT PENDING QUOTE":
                continue
            # only LIVE events produced at THIS boundary, strictly after entry (no pre-entry alert can close a position)
            hits = [f for f in p["exit_families"] if fams.get(f) is True
                    and self.ev_time.get((symbol, bucket, f)) == iso(B) and B > datetime.fromisoformat(p["entry_time"])]
            if not hits:
                continue
            fresh = self._priced(quote, B, now_recv, p["instrument_key"])
            reason = "EXIT FAMILY · " + hits[0]
            if fresh:
                self._freeze(p, quote["ltp"], quote["recv"], reason, "FIRST TRADE AFTER EXIT EVENT — NOT A FILL",
                             now_utc, signal_time=B, trade_time=quote["ltt"])
            else:
                p.update(paper_state="EXIT PENDING QUOTE", exit_pending_reason=reason, exit_pending_since=iso(B),
                         exit_signal_time=iso(B))
                self.ledger.upsert_position(p, now_utc)
            self.ledger.add_exit_event((p["id"], hits[0], iso(B), now_utc, now_utc,
                                        iso(quote.get("ltt")) if fresh else None, quote["ltp"] if fresh else None,
                                        "EXITED" if fresh else "EXIT PENDING QUOTE"))

    def _freeze(self, p, price, t, reason, basis, now_utc, signal_time=None, ambiguous=False, trade_time=None):
        s = sign(p["side"])
        p.update(return_frozen=True, paper_state="EXITED", exit_price=price, exit_time=iso(t), exit_reason=reason,
                 exit_basis=basis, ambiguous=ambiguous, exit_signal_time=iso(signal_time) if signal_time else iso(t),
                 exit_trade_time=iso(trade_time) if trade_time else None,
                 booked_pnl=round(s * (price - p["entry_price"]) * p["quantity"], 2),
                 booked_per_share=round(s * (price - p["entry_price"]), 4),
                 booked_pct=round(100 * s * (price / p["entry_price"] - 1), 4), post_exit_pct=0.0)
        p["return_pct"] = p["booked_pct"]
        # full-precision audit (friendly fields above are seconds-only); causality is proven on these, not the display
        p["exit_audit"] = {"exit_time": t.isoformat() if t else None,
                           "exit_trade_time": trade_time.isoformat() if trade_time else None,
                           "signal_or_cutoff_time": signal_time.isoformat() if signal_time else None,
                           "cutoff": p.get("exit_cutoff"), "precision": "microsecond (2026-10-22 freeze epoch)"}
        p.pop("exit_pending_reason", None)
        p["modeled_costs"] = modeled_costs(p, self.rs.get("costs", {}))
        call = self.calls.get(p["id"])
        if call:
            call.update(return_frozen=True, lifecycle_status="EXITED — " + reason, exit_signal_ltp=price,
                        exit_signal_time=p["exit_time"], gain_since_entry_pct=p["booked_pct"], after_exit_pct=0.0)
            self.ledger.upsert_call(call, now_utc)
        self.ledger.upsert_position(p, now_utc)

    def _test_piece(self, p, hi, lo, last, t, kind, now_utc, bar_open=None):
        """Test one chronological piece of evidence against the CURRENT stop/targets. True if the position froze."""
        s = sign(p["side"])
        stop, t1, t2 = p["trailing_stop"], p["target1"], p["target2"]
        adverse = lo if s == 1 else hi
        favour = hi if s == 1 else lo
        stop_hit = (adverse <= stop) if s == 1 else (adverse >= stop)
        t2_hit = (favour >= t2) if s == 1 else (favour <= t2)
        if self.trend and not self.xp.get("liquidate_at_t2", True):
            t2_hit = False                               # T2 is a reference milestone only (challenger)
        if not p["t1_touched_time"] and ((favour >= t1) if s == 1 else (favour <= t1)):
            p["t1_touched_time"] = iso(t)
            p["t1_touch_source"] = "TRADE" if kind == "trade" else "1m BAR HIGH/LOW AFTER ENTRY"
            p["profit_protection_reached"] = True
        if stop_hit:
            slip = self.rs["risk"].get("stop_slippage_pct", 0) / 100.0
            worst = [stop]
            if kind == "trade":
                worst.append(last)                       # traded through the stop
            elif bar_open is not None and ((bar_open < stop) if s == 1 else (bar_open > stop)):
                worst.append(bar_open)                   # bar opened beyond the stop (gap)
            fill = min(worst) if s == 1 else max(worst)
            reason = "TRAIL STOP" if stop != p["initial_stop"] else "STOP"
            if t2_hit:
                reason += " (AMBIGUOUS WITH T2 — STOP ASSUMED FIRST)"
            self._freeze(p, round(fill * (1 - s * slip), 4), t, reason,
                         "OBSERVED TRADE AT/THROUGH STOP — NOT A FILL" if kind == "trade" else "SIMULATED 1m BAR TOUCH — NOT A FILL",
                         now_utc, ambiguous=bool(t2_hit), trade_time=t if kind == "trade" else None)
            return True
        if t2_hit:
            self._freeze(p, t2, t, "T2 TARGET", "OBSERVED TRADE AT T2 — NOT A FILL" if kind == "trade"
                         else "SIMULATED 1m BAR TOUCH — NOT A FILL", now_utc, trade_time=t if kind == "trade" else None)
            return True
        return False

    def _extremes(self, p, hi, lo):
        s = sign(p["side"])
        p["life_high"] = max(p.get("life_high", p["entry_price"]), hi)
        p["life_low"] = min(p.get("life_low", p["entry_price"]), lo)
        fav = p["life_high"] if s == 1 else p["life_low"]
        adv = p["life_low"] if s == 1 else p["life_high"]
        p["mfe_pct"] = round(max(p["mfe_pct"], 100 * s * (fav / p["entry_price"] - 1)), 4)
        p["mae_pct"] = round(min(p["mae_pct"], 100 * s * (adv / p["entry_price"] - 1)), 4)
        if p["mfe_pct"] >= self.rs["risk"]["profit_protection_pct"]:
            p["profit_protection_reached"] = True

    def _consume_bars(self, p, bars, upto, now_utc):
        """Completed 1m bars that started at/after both entry and the current stop, not consumed before."""
        since = datetime.fromisoformat(p["evidence_until"])
        for b in sorted(bars, key=lambda x: x.start):
            if b.start < since or b.end > upto:
                continue
            if self.cas and not self._continuous(p["instrument_key"], b.start):
                continue                                  # placeholder / auction candle: never stop evidence
            self._extremes(p, b.high, b.low)
            p["evidence_until"] = iso(b.end)
            if self._test_piece(p, b.high, b.low, b.close, b.end, "bar", now_utc, bar_open=b.open):
                return True
        return False

    def on_bars(self, symbol, bars, B, now_utc):
        """At boundary B, before any trail change: consume bars completed by B under the stop in force."""
        for p in self.open_positions(symbol):
            if p["paper_state"] == "OPEN":
                self._consume_bars(p, bars, B, now_utc)

    def on_offline_bars(self, symbol, bars, upto, recovered_at, now_utc):
        """Bars completed while no process watched the position (restart gap). A stop breach there could not have been
        acted on, so it becomes an exit request priced by the first fresh trade at/after recovery - never a fill at the
        stop. Offline favourable moves arm nothing and targets touched offline are not credited."""
        for p in self.open_positions(symbol):
            if p["paper_state"] != "OPEN":
                continue
            s = sign(p["side"])
            since = datetime.fromisoformat(p["evidence_until"])
            for b in sorted(bars, key=lambda x: x.start):
                if b.start < since or b.end > upto:
                    continue
                p["evidence_until"] = iso(b.end)
                adverse = b.low if s == 1 else b.high
                p["mae_pct"] = round(min(p["mae_pct"], 100 * s * (adverse / p["entry_price"] - 1)), 4)
                if (adverse <= p["trailing_stop"]) if s == 1 else (adverse >= p["trailing_stop"]):
                    p.update(paper_state="EXIT PENDING QUOTE", exit_pending_reason="STOP BREACHED WHILE OFFLINE",
                             exit_pending_since=iso(recovered_at), exit_signal_time=iso(recovered_at),
                             offline_breach_bar=iso(b.start))
                    break
            self.ledger.upsert_position(p, now_utc)

    def on_quote(self, symbol, quote, bars_since_entry, now_utc, stale_after_s):
        """Accepted (in-order, in-session) trades only: valuation, chronological stop/T2, pending exits, post-exit."""
        ltt = quote.get("ltt")
        if ltt is None or quote.get("ltp") is None:
            return
        if self.pending_entries:
            self._fill_pending(symbol, quote, now_utc)
        ltp, t = quote["ltp"], quote["recv"]
        for p in [x for x in self.positions.values() if x["symbol"] == symbol]:
            s = sign(p["side"])
            if p.get("last_ltt") and ltt < datetime.fromisoformat(p["last_ltt"]):
                continue                                  # never move backwards in exchange time
            if p["return_frozen"]:
                # booked values stay frozen; current LTP / post-exit move independently (and are persisted)
                p.update(ltp=ltp, valuation_time=iso(t), last_ltt=iso(ltt), quote_stale=False,
                         post_exit_pct=round(100 * s * (ltp / p["exit_price"] - 1), 4))
                call = self.calls.get(p["id"])
                if call:
                    call.update(ltp=ltp, ltp_time=iso(t), after_exit_pct=p["post_exit_pct"], quote_stale=False)
                if abs(ltp / p.get("_persisted_ltp", 0.0001) - 1) >= 0.0005:
                    p["_persisted_ltp"] = ltp
                    self.ledger.upsert_position(p, now_utc)
                    if call:
                        self.ledger.upsert_call(call, now_utc)
                continue
            if ltt < datetime.fromisoformat(p["entry_quote_ltt"] or p["entry_time"]):
                continue
            if self.cas and not self._continuous(p["instrument_key"], ltt):
                if p["paper_state"] == "EXIT PENDING QUOTE":
                    self._session_exception(p, ltt, now_utc)
                continue                                  # not a continuous trade: no valuation, stop or fill from it
            if p["paper_state"] == "EXIT PENDING QUOTE" and p.get("exit_price_policy") == "CAUSAL_POST_DECISION":
                if self._causal_eligible(p, quote):
                    self._freeze(p, ltp, t, p["exit_pending_reason"], "FIRST TRADE AFTER DECISION — NOT A FILL",
                                 now_utc, signal_time=datetime.fromisoformat(p["exit_cutoff"]), trade_time=ltt)
                    p["exit_signal_time"] = iso(datetime.fromisoformat(p["exit_pending_since"]))
                    self.ledger.upsert_position(p, now_utc)
                    self.ledger.add_exit_event((p["id"], p.get("exit_family", "TR60"), p["exit_signal_time"], now_utc,
                                                now_utc, ltt.isoformat(), ltp, "EXITED"))
                continue
            if p["paper_state"] == "EXIT PENDING QUOTE":
                if self._priced(quote, datetime.fromisoformat(p["exit_pending_since"]), t, p["instrument_key"]):
                    self._freeze(p, ltp, t, p["exit_pending_reason"], "FIRST TRADE AFTER PENDING EXIT — NOT A FILL",
                                 now_utc, signal_time=datetime.fromisoformat(p["exit_signal_time"]), trade_time=ltt)
                continue
            prev_ltp = p.get("ltp")
            p.update(ltp=ltp, valuation_time=iso(t), last_ltt=iso(ltt), quote_stale=False)
            gain = 100 * s * (ltp / p["entry_price"] - 1)
            p["since_call_pct"] = round(gain, 4)
            p["return_pct"] = p["since_call_pct"]
            p["open_pnl"] = round(s * (ltp - p["entry_price"]) * p["quantity"], 2)
            # 1) completed bars not yet consumed (bounded by this trade's exchange time), 2) this trade
            if self._consume_bars(p, bars_since_entry, ltt, now_utc):
                continue
            self._extremes(p, ltp, ltp)
            if ltt >= datetime.fromisoformat(p["stop_since"]) and self._test_piece(p, ltp, ltp, ltp, ltt, "trade", now_utc):
                continue
            if self.book_rule:
                if self._book_signal(p, quote, quote["recv"], True, now_utc):
                    continue
            elif self.trend and (self.xp.get("fast_reversal") or {}).get("enabled") and \
                    self._fast_reversal(p, quote, bars_since_entry, now_utc):
                continue
            call = self.calls.get(p["id"])
            if call:
                call.update(ltp=ltp, ltp_time=iso(t), gain_since_entry_pct=p["since_call_pct"], mfe_pct=p["mfe_pct"],
                            mae_pct=p["mae_pct"], lifecycle_status="TRAIL SL" if p["profit_protection_reached"] else "ACTIVE",
                            profit_protection_reached=p["profit_protection_reached"], quote_stale=False,
                            last_observed_capture=iso(t))
            if prev_ltp is None or abs(ltp / prev_ltp - 1) >= 0.0005:
                self.ledger.add_path(p["id"], iso(t), ltp, "trade")
            self.ledger.upsert_position(p, now_utc)

    def trail(self, symbol, B, snap, now_utc):
        """At each minute boundary: favourable-only tightening (same VWAP/ATR horizon; breakeven after protection).
        The new stop applies to evidence from B onward only."""
        if self.trend:
            return self._trail_trend(symbol, B, snap, now_utc)
        risk = self.rs["risk"]
        early = hhmm(B) < self.rs["entry"]["early_until_ist"]
        a = self.rs["entry"]["anchors"]["early" if early else "late"]
        for p in self.open_positions(symbol):
            if p["paper_state"] != "OPEN" or p.get("ltp") is None:
                continue
            if self.cas and not self._continuous(p["instrument_key"], B - timedelta(minutes=1)):
                continue                                  # structure from placeholder / auction bars is not evidence
            s = sign(p["side"])
            cands = [p["trailing_stop"]]
            vwap, atr = snap.get(a["vwap"]), snap.get(a["atr"])
            if vwap and atr:
                prop = vwap - s * atr * (risk["zone_atr_multiple"] + risk["stop_atr_multiple"])
                if prop > 0 and s * (p["ltp"] - prop) > 0:
                    cands.append(prop)
            if p["profit_protection_reached"] and s * (p["ltp"] - p["entry_price"]) > 0:
                cands.append(p["entry_price"])
            new = max(cands) if s == 1 else min(cands)
            if self.fixes.get("trail_compare") == "STORED_PRECISION":
                # compare at the stored precision, side-aware: an unchanged or looser stop is not a change and must not
                # move stop_since / evidence_until or write a trail row
                new = round(new, STOP_PRICE_DP)
                changed = s * (new - p["trailing_stop"]) > 0
            else:
                changed = new != p["trailing_stop"]   # frozen native_v1: unrounded vs rounded (repeats an unchanged stop)
            if changed:
                p["trailing_stop"] = round(new, STOP_PRICE_DP)
                p["stop_since"] = iso(B)
                if datetime.fromisoformat(p["evidence_until"]) < B:
                    p["evidence_until"] = iso(B)     # evidence before B was judged under the previous stop
                p["trailing_history"].append({"t": iso(B), "stop": p["trailing_stop"], "reason": "trail"})
                self.ledger.add_trail(p["id"], iso(B), p["trailing_stop"], "trail")
                call = self.calls.get(p["id"])
                if call:
                    call["trailing_stop"] = p["trailing_stop"]
                self.ledger.upsert_position(p, now_utc)

    def time_exit(self, B, quotes, now_recv, now_utc):
        if self.cas:
            return self._time_exit_phased(B, quotes, now_recv, now_utc)
        if hhmm(B) < self.rs["risk"]["time_exit_ist"]:
            return
        for p in self.open_positions():
            if p["paper_state"] == "EXIT PENDING QUOTE":
                continue
            q = quotes.get(p["instrument_key"])
            reason = "TIME EXIT " + self.rs["risk"]["time_exit_ist"]
            if tradable(q, B, now_recv, self._qmax(), self.session):
                self._freeze(p, q["ltp"], q["recv"], reason, "FIRST TRADE AT/AFTER TIME EXIT — NOT A FILL", now_utc,
                             signal_time=B, trade_time=q["ltt"])
            else:
                p.update(paper_state="EXIT PENDING QUOTE", exit_pending_reason=reason, exit_pending_since=iso(B),
                         exit_signal_time=iso(B))
                self.ledger.upsert_position(p, now_utc)

    # ---------- cash-equity session phases (lifecycle_fixes.session_phases) ----------
    def _eligible(self, key, t):
        return self.session_cal.eligibility(key, to_ist(t).date()) if self.session_cal else None

    def _continuous(self, key, t):
        """With the fix, only a trade printed in CONTINUOUS trading may price, trigger or value anything."""
        if not self.cas or t is None:
            return True
        return SP.phase(t, self._eligible(key, t)) == SP.CONTINUOUS

    def _priced(self, q, after, now, key):
        return tradable(q, after, now, self._qmax(), self.session) and self._continuous(key, q["ltt"])

    def _session_exception(self, p, ltt, now_utc):
        """Visible exception: an exit is pending and the market offers no continuous trade to price it."""
        ex = "NO_CONTINUOUS_TRADING:" + SP.phase(ltt, self._eligible(p["instrument_key"], ltt))
        if p.get("session_exception") != ex:
            p["session_exception"] = ex
            self.ledger.upsert_position(p, now_utc)

    def _deadline(self, p, B):
        """(HH:MM, reason): the earliest of the strategy time exit, the pre-auction exit for an auction-eligible or
        UNKNOWN instrument on a CAS date, and the short exit. A deadline is a request time, not a completion."""
        base = self.rs["risk"]["time_exit_ist"]
        out = [(base, "TIME EXIT " + base)]
        el = self._eligible(p["instrument_key"], B)
        p["session_eligibility"] = {True: "AUCTION", False: "NO_AUCTION", None: "UNKNOWN"}[el]
        if el is not False and SP.cas_boundaries(to_ist(B).date()):
            d = self.fixes["auction_eligible_exit_ist"]
            out.append((d, "TIME EXIT %s (PRE-AUCTION)" % d))
        if p["side"] == "short" and self.fixes.get("short_exit_ist"):
            d = self.fixes["short_exit_ist"]
            out.append((d, "SHORT EXIT " + d))
        return min(out)

    def _time_exit_phased(self, B, quotes, now_recv, now_utc):
        for p in self.open_positions():
            if p["paper_state"] == "EXIT PENDING QUOTE":
                continue
            due, reason = self._deadline(p, B)
            if hhmm(B) < due:
                continue
            q = quotes.get(p["instrument_key"])
            if self._priced(q, B, now_recv, p["instrument_key"]):
                self._freeze(p, q["ltp"], q["recv"], reason, "FIRST CONTINUOUS TRADE AT/AFTER TIME EXIT — NOT A FILL",
                             now_utc, signal_time=B, trade_time=q["ltt"])
            else:
                p.update(paper_state="EXIT PENDING QUOTE", exit_pending_reason=reason, exit_pending_since=iso(B),
                         exit_signal_time=iso(B))
                if q and q.get("ltt") is not None and q["ltt"] >= B:
                    self._session_exception(p, q["ltt"], now_utc)
                self.ledger.upsert_position(p, now_utc)

    def mark_stale(self, quotes, now_recv, stale_after_s, now_utc):
        for p in self.positions.values():
            q = quotes.get(p["instrument_key"])
            st = (q is None) or (now_recv - q["recv"]).total_seconds() > stale_after_s
            if st != p.get("quote_stale"):
                p["quote_stale"] = st
                call = self.calls.get(p["id"])
                if call:
                    call["quote_stale"] = st

    # ---------- challenger exit policy (TREND_RUNNER_CHALLENGER_CONTRACT.md) ----------
    def _trail_trend(self, symbol, B, snap, now_utc):
        """Favourable-only trail. Before late_trail.from_ist: Main's early policy. From then: reference VWAP - buffer x
        ATR. A level that is unknown (incomplete coverage -> None) never moves the stop. Changes are compared after
        rounding, so an unchanged stop is not re-recorded (Main's trail_history repeats it every minute)."""
        risk, lt = self.rs["risk"], self.xp["late_trail"]
        if hhmm(B) >= lt["from_ist"]:
            vf, af, k = lt["reference"], lt["atr_field"], lt["buffer_atr_multiple"]
        else:
            a = self.rs["entry"]["anchors"]["early" if hhmm(B) < self.rs["entry"]["early_until_ist"] else "late"]
            vf, af, k = a["vwap"], a["atr"], risk["zone_atr_multiple"] + risk["stop_atr_multiple"]
        vwap, atr = snap.get(vf), snap.get(af)
        for p in self.open_positions(symbol):
            if p["paper_state"] != "OPEN" or p.get("ltp") is None:
                continue
            if self.cas and not self._continuous(p["instrument_key"], B - timedelta(minutes=1)):
                continue
            s = sign(p["side"])
            cands = [p["trailing_stop"]]
            if vwap and atr:
                prop = vwap - s * atr * k
                if prop > 0 and s * (p["ltp"] - prop) > 0:
                    cands.append(prop)
            if self.xp.get("breakeven_after_protection", True) and p["profit_protection_reached"] \
                    and s * (p["ltp"] - p["entry_price"]) > 0:
                cands.append(p["entry_price"])
            new = round(max(cands) if s == 1 else min(cands), 4)
            if s * (new - p["trailing_stop"]) <= 1e-9:
                continue                                  # never loosened, unchanged is not a change
            p["trailing_stop"] = new
            p["stop_since"] = iso(B)
            if datetime.fromisoformat(p["evidence_until"]) < B:
                p["evidence_until"] = iso(B)
            p["trailing_history"].append({"t": iso(B), "stop": new, "reason": "trail (%s - %.1f ATR)" % (vf, k)})
            self.ledger.add_trail(p["id"], iso(B), new, "trail")
            call = self.calls.get(p["id"])
            if call:
                call["trailing_stop"] = new
            self.ledger.upsert_position(p, now_utc)

    def on_revised_bar(self, symbol, bar, now_utc):
        """Upstox's own 1m bar arrived after the tick-built bar for that minute was already tested and is more adverse:
        re-test it, but only against a stop that was in force for the whole minute."""
        if not self.retest_revised:
            return
        for p in self.open_positions(symbol):
            if p["paper_state"] != "OPEN" or bar.start < datetime.fromisoformat(p["stop_since"]) \
                    or bar.start < datetime.fromisoformat(p["entry_time"]) \
                    or bar.end > datetime.fromisoformat(p["evidence_until"]):
                continue                                  # not yet consumed: the normal chronological path tests it
            self._extremes(p, bar.high, bar.low)
            p["revised_bar_retest"] = iso(bar.start)
            self._test_piece(p, bar.high, bar.low, bar.close, bar.end, "bar", now_utc, bar_open=bar.open)

    def _fast_reversal(self, p, q, bars, now_utc):
        """Standing-book imbalance exit (tbq/tsq = total standing bid/ask quantity; NOT executed flow). Returns True if
        the position froze. Counts only DISTINCT observations (new (tbq, tsq) pair, >= min_gap_s apart)."""
        fr = self.xp["fast_reversal"]
        s = sign(p["side"])
        tbq, tsq = q.get("tbq"), q.get("tsq")
        st = self._fr.setdefault(p["id"], {"obs": [], "last": None})
        try:
            tbq, tsq = float(tbq), float(tsq)
            valid = tbq >= 0 and tsq >= 0 and tbq + tsq > 0
        except (TypeError, ValueError):
            valid = False
        if not valid:
            if p.get("fast_reversal_status") != "AVAILABLE":
                p["fast_reversal_status"] = "UNAVAILABLE (no valid tbq/tsq on this quote)"
            return False
        t = q["recv"]
        bid_share = tbq / (tbq + tsq)
        p.update(standing_bid_share=round(bid_share, 4), standing_ask_share=round(1 - bid_share, 4),
                 standing_book_time=iso(t), standing_book_source=fr.get("source"), fast_reversal_status="AVAILABLE")
        last = st["last"]
        if last and ((tbq, tsq) == last[1] or (t - last[0]).total_seconds() < fr["min_gap_s"]):
            return False                                  # repeated snapshot / too soon: not a new observation
        st["last"] = (t, (tbq, tsq))
        opposing = (1 - bid_share) if s == 1 else bid_share
        if opposing < fr["opposing_share_min"]:
            st["obs"] = []
            return False
        st["obs"] = [x for x in st["obs"] if (t - x).total_seconds() <= fr["window_s"]] + [t]
        if len(st["obs"]) < fr["observations"]:
            return False
        done = [b for b in bars if b.end <= t]
        lb = max(done, key=lambda b: b.start) if done else None
        confirmed = lb is not None and s * (q["ltp"] - (lb.low if s == 1 else lb.high)) < 0
        if fr.get("counterfactual") == "IMMEDIATE" and not p.get("fast_reversal_counterfactual"):
            p["fast_reversal_counterfactual"] = {"variant": "IMMEDIATE", "signal_time": iso(t), "trade_time": iso(q["ltt"]),
                                                 "price": q["ltp"], "mfe_pct_at_signal": p["mfe_pct"],
                                                 "standing_ask_share": p["standing_ask_share"]}
            self.ledger.add_exit_event((p["id"], "FAST_REVERSAL_IMMEDIATE", iso(t), now_utc, now_utc, iso(q["ltt"]),
                                        q["ltp"], "COUNTERFACTUAL — NOT ACTED"))
            self.ledger.upsert_position(p, now_utc)
        fire = confirmed if fr["act_on"] == "PRICE_CONFIRMED" else True
        if not fire:
            return False
        p["fast_reversal_signal"] = {"variant": fr["act_on"], "signal_time": iso(t), "observations": [iso(x) for x in st["obs"]],
                                     "standing_ask_share": p["standing_ask_share"],
                                     "last_1m_bar": iso(lb.start) if lb else None}
        self._freeze(p, q["ltp"], t, "FAST_REVERSAL · standing book %s" % fr["act_on"].lower().replace("_", "-"),
                     "OBSERVED TRADE AT BOOK-IMBALANCE SIGNAL — NOT A FILL", now_utc, signal_time=t, trade_time=q["ltt"])
        self.ledger.add_exit_event((p["id"], "FAST_REVERSAL_" + fr["act_on"], iso(t), now_utc, now_utc, iso(q["ltt"]),
                                    q["ltp"], "EXITED"))
        return True

    # ---------- TR60 challenger (docs/research/2026-10-22/TR60_CONTRACT.md) ----------
    def on_book(self, symbol, q, now, now_utc):
        """A depth update that carried NO new trade (the desk rejected it as a duplicate trade). The book can change
        without a trade; its LTP is then an OLD trade and is never used as the exit price."""
        if not self.book_rule:
            return
        for p in self.open_positions(symbol):
            if self.cas and not self._continuous(p["instrument_key"], now):
                continue                                  # an auction order book is not a continuous-market signal
            if p["paper_state"] == "OPEN":
                self._book_signal(p, q, now, False, now_utc)

    def _book_signal(self, p, q, now, new_trade, now_utc):
        """Immediate opposing standing-book share rule. LONG: tsq/(tbq+tsq) > threshold; SHORT: tbq/(tbq+tsq) > threshold
        (strictly greater: exactly the threshold does not trigger). tbq/tsq are STANDING total bid/ask quantities of the
        displayed book, not executed aggressor flow. Returns True if the position froze or went EXIT PENDING QUOTE."""
        fr = self.book_rule
        st = self._fr.setdefault(p["id"], {"last_recv": None, "last_pair": None})
        summ = p.setdefault("book_observations", {"n": 0, "n_above": 0, "max_opposing_share": None, "unknown": 0,
                                                   "stale": 0, "duplicate": 0, "out_of_order": 0,
                                                   "meaning": "standing displayed bid/ask quantity (tbq/tsq); NOT executed flow"})
        t = q.get("recv")
        if t is None or t < datetime.fromisoformat(p["entry_time"]):
            return False                                   # pre-entry evidence never closes a position
        try:
            tbq, tsq = float(q.get("tbq")), float(q.get("tsq"))
            valid = math.isfinite(tbq) and math.isfinite(tsq) and tbq >= 0 and tsq >= 0 and tbq + tsq > 0
        except (TypeError, ValueError):
            valid = False
        if not valid:
            summ["unknown"] += 1
            p["book_status"] = "UNKNOWN (missing/invalid tbq/tsq)"
            return False
        if st["last_recv"] is not None and t <= st["last_recv"]:
            summ["out_of_order"] += 1
            return False
        if self.exec_cfg and (t - now).total_seconds() > self.exec_cfg["future_tolerance_s"]:
            summ["future"] = summ.get("future", 0) + 1
            p["book_status"] = "REJECTED (book receipt later than the evaluation clock)"
            return False
        if (now - t).total_seconds() > fr["max_book_age_s"]:
            summ["stale"] += 1
            p["book_status"] = "STALE (book older than %ss at evaluation)" % fr["max_book_age_s"]
            return False
        if (tbq, tsq) == st["last_pair"] and not new_trade:
            summ["duplicate"] += 1
            st["last_recv"] = t
            return False
        st["last_recv"], st["last_pair"] = t, (tbq, tsq)
        s = sign(p["side"])
        opposing = (tsq if s == 1 else tbq) / (tbq + tsq)
        summ["n"] += 1
        summ["max_opposing_share"] = round(max(summ["max_opposing_share"] or 0.0, opposing), 4)
        p.update(standing_bid_share=round(tbq / (tbq + tsq), 4), standing_ask_share=round(tsq / (tbq + tsq), 4),
                 standing_book_time=iso(t), book_status="AVAILABLE")
        if not opposing > fr["opposing_share_gt"]:
            return False
        summ["n_above"] += 1
        reason = "BOOK REVERSAL · standing %s share %.1f%% > %.0f%%" % ("ask" if s == 1 else "bid", 100 * opposing,
                                                                        100 * fr["opposing_share_gt"])
        p["book_reversal_signal"] = {"signal_time": iso(t), "opposing_share": round(opposing, 4), "tbq": tbq, "tsq": tsq,
                                     "new_trade_in_message": new_trade, "rule": "IMMEDIATE (one valid fresh observation)"}
        ltt = q.get("ltt")
        if self.exec_cfg.get("price_policy") == "CAUSAL_POST_DECISION":
            self._pend_causal(p, reason, t, t, q, "BOOK_REVERSAL_60", now_utc)
            return True
        trade_fresh = new_trade and ltt is not None and q.get("ltp") is not None \
            and (t - ltt).total_seconds() <= fr["max_trade_age_s"]
        if trade_fresh:
            self._freeze(p, q["ltp"], t, reason, "OBSERVED TRADE IN THE SIGNAL MESSAGE — NOT A FILL", now_utc,
                         signal_time=t, trade_time=ltt)
            self.ledger.add_exit_event((p["id"], "BOOK_REVERSAL_60", iso(t), now_utc, now_utc, iso(ltt), q["ltp"], "EXITED"))
        else:   # the message's LTP is an older trade: wait for the first NEW trade after the signal
            p.update(paper_state="EXIT PENDING QUOTE", exit_pending_reason=reason,
                     exit_pending_since=iso(ltt or t), exit_signal_time=iso(t))
            self.ledger.upsert_position(p, now_utc)
            self.ledger.add_exit_event((p["id"], "BOOK_REVERSAL_60", iso(t), now_utc, now_utc, None, None,
                                        "EXIT PENDING QUOTE"))
        return True

    def _pend_causal(self, p, reason, signal_t, cutoff, q, family, now_utc):
        """Decision recorded; execution waits for the first eligible trade strictly after `cutoff` (full precision,
        persisted, restart-safe). The last trade known at the decision is kept only as a valuation mark."""
        p.update(paper_state="EXIT PENDING QUOTE", exit_pending_reason=reason, exit_pending_since=iso(signal_t),
                 exit_signal_time=iso(signal_t), exit_cutoff=cutoff.isoformat(), exit_price_policy="CAUSAL_POST_DECISION",
                 exit_family=family,
                 exit_signal_mark={"ltp": q.get("ltp"), "ltt": q["ltt"].isoformat() if q.get("ltt") else None,
                                   "basis": "LAST TRADE KNOWN AT DECISION — valuation only, not an execution"})
        self.ledger.upsert_position(p, now_utc)
        self.ledger.add_exit_event((p["id"], family, iso(signal_t), now_utc, now_utc, None, None, "EXIT PENDING QUOTE"))

    def _causal_eligible(self, p, quote):
        ltt, recv = quote.get("ltt"), quote.get("recv")
        if ltt is None or recv is None or quote.get("ltp") is None:
            return False
        if not ltt > datetime.fromisoformat(p["exit_cutoff"]):        # strictly after; equal time is not after
            return False
        if not self._continuous(p["instrument_key"], ltt):
            return False
        age = (recv - ltt).total_seconds()
        return -self.exec_cfg["future_tolerance_s"] <= age <= self.exec_cfg["max_trade_age_s"]

    def health_check(self, symbol, B, snap, quote, now_recv, now_utc):
        """TECHNICAL_INVALIDATION at a 5m boundary B: trade-direction STRUCTURE FAIL, or the ongoing MOMENTUM /
        RANGE_LOCATION / TREND groups can no longer reach `min_ongoing_pass` PASS (PASS + UNKNOWN < min). Entry-only
        conditions (PARTICIPATION / Volume Blast, confluence age, ranking, entry cutoff, Radar presence) are never used.
        UNKNOWN inputs are a data alarm, never a FAIL. Re-evaluated only when the evaluated inputs changed."""
        cfg = self.health_cfg
        if not cfg:
            return
        early = hhmm(B) < self.rs["entry"]["early_until_ist"]
        for p in self.open_positions(symbol):
            if p["paper_state"] != "OPEN" or B <= datetime.fromisoformat(p["entry_time"]):
                continue
            conf = self.confirm(p["side"], snap, early)
            names = [cfg["structure_group"]] + cfg["ongoing_groups"]
            g = {n: conf["groups"][n] for n in names}
            fp = json.dumps({n: conf["traces"][n] for n in names}, sort_keys=True, default=str)
            st = self._fr.setdefault(p["id"], {"last_recv": None, "last_pair": None})
            if st.get("health_fp") == fp:
                continue                                    # inputs unchanged: not a new observation
            st["health_fp"] = fp
            ongoing = [g[n] for n in cfg["ongoing_groups"]]
            n_pass, n_unk = ongoing.count("PASS"), ongoing.count("NOT AVAILABLE")
            if g[cfg["structure_group"]] == "FAIL":
                status, why = "INVALID", "%s FAIL" % cfg["structure_group"]
            elif n_pass + n_unk < cfg["min_ongoing_pass"]:
                status, why = "INVALID", "%d of %d ongoing groups PASS (needs %d)" % (n_pass, len(ongoing), cfg["min_ongoing_pass"])
            elif g[cfg["structure_group"]] == "NOT AVAILABLE" or n_pass < cfg["min_ongoing_pass"]:
                status, why = "UNKNOWN", "data alarm: required inputs unavailable; protective stop policy unchanged"
            else:
                status, why = "HEALTHY", None
            p["health"] = {"status": status, "reason": why, "evaluated_at": iso(B), "early_window": early, "groups": g,
                           "traces": {n: conf["traces"][n] for n in names}}
            if status != "INVALID":
                self.ledger.upsert_position(p, now_utc)
                continue
            reason = "TECHNICAL INVALIDATION · " + why
            if self.exec_cfg.get("price_policy") == "CAUSAL_POST_DECISION":
                self._pend_causal(p, reason, B, to_ist(now_recv), quote or {}, "TECHNICAL_INVALIDATION", now_utc)
                continue
            fresh = self._priced(quote, B, now_recv, p["instrument_key"])
            if fresh:
                self._freeze(p, quote["ltp"], quote["recv"], reason, "FIRST TRADE AFTER INVALIDATION — NOT A FILL",
                             now_utc, signal_time=B, trade_time=quote["ltt"])
            else:
                p.update(paper_state="EXIT PENDING QUOTE", exit_pending_reason=reason, exit_pending_since=iso(B),
                         exit_signal_time=iso(B))
                self.ledger.upsert_position(p, now_utc)
            self.ledger.add_exit_event((p["id"], "TECHNICAL_INVALIDATION", iso(B), now_utc, now_utc,
                                        iso(quote.get("ltt")) if fresh else None, quote["ltp"] if fresh else None,
                                        "EXITED" if fresh else "EXIT PENDING QUOTE"))

    def summary(self, now_iso=None):
        out = strategy_summary(list(self.positions.values()), self.name, self.version, self.session, self.shadow, now_iso)
        out.update(config_hash=self.hash, summary_id=self.summary_id, monitor_only=self.monitor_only, role=self.role)
        if self.trend or self.reentry.get("enabled"):
            ps = [p for p in self.positions.values() if p.get("session_date") == self.session]
            cf = [p for p in ps if p.get("fast_reversal_counterfactual")]
            out.update(exit_policy=self.xp.get("mode"), cumulative_entry_notional=out["total_entry_value"],
                       deployed_notional=out["deployed_value"],
                       reentries=sum(1 for p in ps if p.get("episode", 1) > 1),
                       fast_reversal_exits=sum(1 for p in ps if str(p.get("exit_reason", "")).startswith("FAST_REVERSAL")),
                       fast_reversal_immediate_signals=len(cf),
                       fast_reversal_immediate_whipsaws=sum(1 for p in cf if p["mfe_pct"] > p["fast_reversal_counterfactual"]["mfe_pct_at_signal"]),
                       fast_reversal_unavailable=sum(1 for p in ps if str(p.get("fast_reversal_status", "")).startswith("UNAVAILABLE")),
                       book_reversal_signals=sum(1 for p in ps if p.get("book_reversal_signal")),
                       book_reversal_exits=sum(1 for p in ps if p.get("return_frozen") and str(p.get("exit_reason", "")).startswith("BOOK REVERSAL")),
                       technical_invalidation_exits=sum(1 for p in ps if p.get("return_frozen") and str(p.get("exit_reason", "")).startswith("TECHNICAL INVALIDATION")),
                       causal_exits_pending=sum(1 for p in ps if p.get("paper_state") == "EXIT PENDING QUOTE" and p.get("exit_price_policy") == "CAUSAL_POST_DECISION"),
                       accounting_note="Overall % = 100 x (booked + valid open P/L) / cumulative entry notional (every "
                                       "episode's entry; turnover, not account capital).")
        return out


def plan_fields(plan):
    return [plan["anchor_field"], plan["vwap_field"], plan["atr_field"], "ltp", "d_vwap", "m15_session_vwap",
            "m5_open", "m5_close", "m1_open", "day_range_location", "d_close", "d_ema20", "m15_close", "m15_ema20",
            "m5_vol", "m5_vol_sma20", "pct_change"]
