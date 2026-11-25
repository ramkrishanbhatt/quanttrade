"""Declarative tri-state rule evaluation. JSON only; no expressions, no eval, no code.

Condition node (exactly one form):
  {"all": [node, ...]}                    AND   - FALSE if any FALSE, else UNKNOWN if any UNKNOWN, else TRUE
  {"any": [node, ...]}                    OR    - TRUE if any TRUE, else UNKNOWN if any UNKNOWN, else FALSE
  {"not": node}                           NOT   - UNKNOWN stays UNKNOWN
  {"atleast": k, "of": [node, ...]}       K-OF-N - TRUE if >=k TRUE; FALSE if even all UNKNOWNs could not reach k;
                                                   otherwise UNKNOWN
  {"left": field, "op": op, "right": field|number, "mult": number?, "add": number?}
      compares snapshot[left] op (snapshot[right] or right) * mult + add.  Missing/None input -> UNKNOWN.
ops: > >= < <= ==
"""
from __future__ import annotations

TRUE, FALSE, UNKNOWN = "TRUE", "FALSE", "UNKNOWN"
OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
       "==": lambda a, b: a == b}
LEAF_KEYS = {"left", "op", "right", "mult", "add", "note"}


class RuleSchemaError(ValueError):
    pass


def validate_node(node, known_fields=None, path="condition"):
    if not isinstance(node, dict):
        raise RuleSchemaError("%s: node must be an object" % path)
    forms = [k for k in ("all", "any", "not", "left", "atleast") if k in node]
    if len(forms) != 1:
        raise RuleSchemaError("%s: exactly one of all/any/not/left required, got %s" % (path, forms))
    f = forms[0]
    if f in ("all", "any"):
        extra = set(node) - {f, "note"}
        if extra or not isinstance(node[f], list) or not node[f]:
            raise RuleSchemaError("%s.%s: non-empty list required (extra keys %s)" % (path, f, sorted(extra)))
        for i, ch in enumerate(node[f]):
            validate_node(ch, known_fields, "%s.%s[%d]" % (path, f, i))
    elif f == "not":
        validate_node(node["not"], known_fields, path + ".not")
    elif f == "atleast":
        extra = set(node) - {"atleast", "of", "note"}
        k, of = node.get("atleast"), node.get("of")
        if extra or not isinstance(k, int) or isinstance(k, bool) or not isinstance(of, list) or not 1 <= k <= len(of):
            raise RuleSchemaError("%s.atleast: need integer 1<=k<=len(of) and a list 'of'" % path)
        for i, ch in enumerate(of):
            validate_node(ch, known_fields, "%s.of[%d]" % (path, i))
    else:
        extra = set(node) - LEAF_KEYS
        if extra:
            raise RuleSchemaError("%s: unknown keys %s" % (path, sorted(extra)))
        if node.get("op") not in OPS:
            raise RuleSchemaError("%s: op must be one of %s" % (path, sorted(OPS)))
        if not isinstance(node["left"], str):
            raise RuleSchemaError("%s: left must be a field name" % path)
        r = node.get("right")
        if not isinstance(r, (str, int, float)) or isinstance(r, bool):
            raise RuleSchemaError("%s: right must be a field name or number" % path)
        for k in ("mult", "add"):
            if k in node and (not isinstance(node[k], (int, float)) or isinstance(node[k], bool)):
                raise RuleSchemaError("%s: %s must be numeric" % (path, k))
        if known_fields is not None:
            for fld in [node["left"]] + ([r] if isinstance(r, str) else []):
                if fld not in known_fields:
                    raise RuleSchemaError("%s: unknown field %r" % (path, fld))


def fields_used(node, out=None):
    out = set() if out is None else out
    if "left" in node:
        out.add(node["left"])
        if isinstance(node.get("right"), str):
            out.add(node["right"])
    for k in ("all", "any", "of"):
        for ch in node.get(k, []):
            fields_used(ch, out)
    if "not" in node:
        fields_used(node["not"], out)
    return out


def evaluate(node, snap, trace=None):
    """Return TRUE/FALSE/UNKNOWN. `trace` (list) collects leaf explanations."""
    trace = [] if trace is None else trace
    if "all" in node:
        rs = [evaluate(ch, snap, trace) for ch in node["all"]]
        return FALSE if FALSE in rs else UNKNOWN if UNKNOWN in rs else TRUE
    if "any" in node:
        rs = [evaluate(ch, snap, trace) for ch in node["any"]]
        return TRUE if TRUE in rs else UNKNOWN if UNKNOWN in rs else FALSE
    if "atleast" in node:
        rs = [evaluate(ch, snap, trace) for ch in node["of"]]
        t, u = rs.count(TRUE), rs.count(UNKNOWN)
        return TRUE if t >= node["atleast"] else FALSE if t + u < node["atleast"] else UNKNOWN
    if "not" in node:
        r = evaluate(node["not"], snap, trace)
        return UNKNOWN if r == UNKNOWN else (FALSE if r == TRUE else TRUE)
    lv = snap.get(node["left"])
    r = node["right"]
    rv = snap.get(r) if isinstance(r, str) else float(r)
    status = getattr(snap, "status", {})
    if lv is None or rv is None:
        missing = [x for x in ([node["left"]] + ([r] if isinstance(r, str) else [])) if snap.get(x) is None]
        trace.append({"left": node["left"], "op": node["op"], "right": r, "result": UNKNOWN,
                      "missing": {m: status.get(m, "MISSING") for m in missing}})
        return UNKNOWN
    target = rv * node.get("mult", 1.0) + node.get("add", 0.0)
    ok = OPS[node["op"]](lv, target)
    trace.append({"left": node["left"], "op": node["op"], "right": r, "mult": node.get("mult"), "lv": lv,
                  "target": target, "result": TRUE if ok else FALSE})
    return TRUE if ok else FALSE


def describe(node) -> str:
    """Human-readable rule text for the Rules view (no raw JSON)."""
    if "all" in node:
        return "ALL(" + "; ".join(describe(c) for c in node["all"]) + ")"
    if "any" in node:
        return "ANY(" + " | ".join(describe(c) for c in node["any"]) + ")"
    if "not" in node:
        return "NOT " + describe(node["not"])
    if "atleast" in node:
        return "AT LEAST %d OF(" % node["atleast"] + " | ".join(describe(c) for c in node["of"]) + ")"
    r = node["right"]
    rhs = str(r)
    if "mult" in node:
        rhs += " x %g" % node["mult"]
    if "add" in node:
        rhs += " + %g" % node["add"]
    return "%s %s %s" % (node["left"], node["op"], rhs)


FAMILY_KEYS = {"name", "side", "role", "credit_group", "timeframe", "evaluate_on", "parity", "rationale",
               "invalidation", "condition", "enabled", "disabled_reason", "legacy_label_note", "not_before_ist", "requires_fresh"}
RULESET_KEYS = {"ruleset_id", "role", "version", "description", "parent", "changes_from_parent", "families",
                "confluence", "confirmation", "entry", "risk", "selection", "costs", "governance", "veto",
                "exit_policy", "reentry",   # challenger-only blocks (TREND_RUNNER_CHALLENGER_CONTRACT.md)
                "regime_gate", "universe_scope", "entry_filters",   # shadow-only (SHADOW_REGIME_AND_WIDE_CONTRACT.md)
                "lifecycle_fixes"}   # corrected-release candidates only (docs/research/2026-10-22/CHANGESET_AND_TESTS.md)
LIFECYCLE_FIXES = {"trail_compare": {"STORED_PRECISION"}, "retest_revised_bars": {True, False},
                   # cash-equity session phases (qtn/session.py): no pricing outside CONTINUOUS trading, a pre-auction
                   # time exit for auction-eligible (or UNKNOWN) instruments, and the user's 14:57 short exit
                   "session_phases": {"NSE_CASH_CAS_V1"}, "auction_eligible_exit_ist": {"15:00", "15:05", "15:10"},
                   "short_exit_ist": {"14:57"}}


def _validate_tr60(rs):
    """TR60 keys (docs/research/2026-10-22/TR60_CONTRACT.md). Absent keys = legacy behaviour."""
    xp = rs.get("exit_policy") or {}
    fr = xp.get("fast_reversal") or {}
    if fr.get("rule") == "OPPOSING_SHARE_GT":
        thr = fr.get("opposing_share_gt")
        if not isinstance(thr, (int, float)) or not 0.5 <= thr < 1:
            raise RuleSchemaError("fast_reversal.opposing_share_gt must be in [0.5, 1)")
        for k in ("max_book_age_s", "max_trade_age_s"):
            if not isinstance(fr.get(k), (int, float)) or fr[k] <= 0:
                raise RuleSchemaError("fast_reversal.%s must be > 0" % k)
    ex = xp.get("execution") or {}
    if ex:
        if ex.get("price_policy") != "CAUSAL_POST_DECISION":
            raise RuleSchemaError("exit_policy.execution.price_policy must be CAUSAL_POST_DECISION")
        if not isinstance(ex.get("max_trade_age_s"), (int, float)) or ex["max_trade_age_s"] <= 0:
            raise RuleSchemaError("exit_policy.execution.max_trade_age_s must be > 0")
        if not isinstance(ex.get("future_tolerance_s"), (int, float)) or not 0 <= ex["future_tolerance_s"] <= 5:
            raise RuleSchemaError("exit_policy.execution.future_tolerance_s must be in [0, 5]")
    ti = xp.get("technical_invalidation") or {}
    if ti.get("enabled"):
        names = {g["name"] for side in ("long", "short") for g in rs["confirmation"][side]["required"] + rs["confirmation"][side]["optional"]}
        if ti.get("structure_group") not in names or not set(ti.get("ongoing_groups") or []) <= names:
            raise RuleSchemaError("technical_invalidation groups must exist in confirmation")
        if "PARTICIPATION" in ti["ongoing_groups"] or ti.get("structure_group") == "PARTICIPATION":
            raise RuleSchemaError("technical_invalidation must not use entry-only PARTICIPATION")
        if not isinstance(ti.get("min_ongoing_pass"), int) or not 1 <= ti["min_ongoing_pass"] <= len(ti["ongoing_groups"]):
            raise RuleSchemaError("technical_invalidation.min_ongoing_pass out of range")


def validate_ruleset(rs: dict, known_fields=None):
    extra = set(rs) - RULESET_KEYS
    if extra:
        raise RuleSchemaError("ruleset: unknown keys %s" % sorted(extra))
    for k in ("ruleset_id", "role", "version", "families", "confluence", "confirmation", "entry", "risk"):
        if k not in rs:
            raise RuleSchemaError("ruleset: missing %s" % k)
    for k, v in (rs.get("lifecycle_fixes") or {}).items():
        if k not in LIFECYCLE_FIXES or v not in LIFECYCLE_FIXES[k]:
            raise RuleSchemaError("lifecycle_fixes.%s: unsupported value %r" % (k, v))
    lf = rs.get("lifecycle_fixes") or {}
    if lf.get("session_phases") and "auction_eligible_exit_ist" not in lf:
        raise RuleSchemaError("lifecycle_fixes.session_phases requires auction_eligible_exit_ist")
    _validate_tr60(rs)
    req = (rs.get("confluence") or {}).get("required_any_primary")
    if req is not None:
        names = {f["name"] for f in rs["families"] if f.get("enabled", True)}
        for side, lst in req.items():
            if side not in ("long", "short") or not lst or not set(lst) <= names:
                raise RuleSchemaError("confluence.required_any_primary.%s must list enabled families" % side)
    rg = rs.get("regime_gate") or {}
    if rg.get("mode") == "ALIGN":
        for k in ("long_align_min_adv_share", "short_align_max_adv_share"):
            if not isinstance(rg.get(k), (int, float)) or not 0 < rg[k] < 1:
                raise RuleSchemaError("regime_gate.%s must be in (0, 1)" % k)
    if rs["role"] not in ("MAIN", "SHADOW", "RESEARCH"):
        raise RuleSchemaError("ruleset.role must be MAIN, SHADOW or RESEARCH")
    names = set()
    for i, fam in enumerate(rs["families"]):
        extra = set(fam) - FAMILY_KEYS
        if extra:
            raise RuleSchemaError("families[%d]: unknown keys %s" % (i, sorted(extra)))
        for k in ("name", "side", "role", "credit_group", "evaluate_on", "condition", "rationale", "invalidation"):
            if k not in fam:
                raise RuleSchemaError("families[%d]: missing %s" % (i, k))
        if fam["side"] not in ("long", "short"):
            raise RuleSchemaError("families[%d].side" % i)
        if fam["role"] not in ("primary", "exit", "participation", "context"):
            raise RuleSchemaError("families[%d].role" % i)
        if fam["evaluate_on"] not in ("m1_complete", "m5_complete", "m15_complete"):
            raise RuleSchemaError("families[%d].evaluate_on" % i)
        if fam["name"] in names:
            raise RuleSchemaError("duplicate family %s" % fam["name"])
        names.add(fam["name"])
        validate_node(fam["condition"], known_fields, "families[%d].condition" % i)
    for side in ("long", "short"):
        conf = rs["confirmation"].get(side)
        if not conf:
            raise RuleSchemaError("confirmation.%s missing" % side)
        for g in conf.get("required", []) + conf.get("optional", []):
            validate_node(g["condition"], known_fields, "confirmation.%s.%s" % (side, g.get("name")))
            if "condition_early" in g:  # used before 09:30, must not reference 15m fields
                validate_node(g["condition_early"], known_fields, "confirmation.%s.%s.early" % (side, g.get("name")))
                bad = [f for f in fields_used(g["condition_early"]) if f.startswith("m15_")]
                if bad:
                    raise RuleSchemaError("confirmation.%s.%s.early uses 15m fields %s" % (side, g.get("name"), bad))
    for v in rs.get("veto", []):
        validate_node(v["condition"], known_fields, "veto.%s" % v.get("name"))
    return True
