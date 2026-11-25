"""Read-only capability check for an external research blueprint JSON (2026-10-27 independent review).

Maps every condition field to the native field registry (qtn/registry.py) and reports what the blueprint would need
before it could even be proposed: UNAVAILABLE fields FAIL, unregistered fields are UNKNOWN (never PASS), and
top-level sections or operators the current rules schema does not support are listed as required schema changes.
A PASS means "every field exists natively"; it is not validation, not evidence and never activation. Nothing is
written or loaded into the app.

Usage: python3 tools/research/blueprint_check.py BLUEPRINT.json [--template rules/native_v1_main.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from qtn import registry  # noqa: E402
from qtn.features import UNAVAILABLE_FIELDS  # noqa: E402
from qtn.rules import OPS, RuleSchemaError, validate_node  # noqa: E402

BOOK = {"tbq": "STANDING total bid quantity of the displayed book (Upstox full feed); NOT executed aggressor flow",
        "tsq": "STANDING total ask quantity of the displayed book (Upstox full feed); NOT executed aggressor flow"}


def field_status():
    st = {}
    for r in registry.R:                      # first row wins: 'Ltp' (EXACT SOURCE) before 'Price' (APPROXIMATION)
        st.setdefault(r[1], r[2])
    for n, s, _ in registry.NATIVE_ONLY:
        st.setdefault(n, s)
    for f in registry.known_fields():
        st.setdefault(f, "VERIFIED DERIVATION")
    st.update({f: "UNAVAILABLE" for f in UNAVAILABLE_FIELDS})
    st.update({f: "EXACT SOURCE" for f in BOOK})
    return st


def _conditions(node, path="$", disabled=False):
    """Yield (path, condition-root, disabled) for every rule condition tree in the blueprint."""
    if isinstance(node, dict):
        if any(k in node for k in ("all", "any", "not", "atleast", "left")) and ("op" in node or "left" not in node):
            yield path, node, disabled
            return
        disabled = disabled or node.get("enabled") is False
        for k, v in node.items():
            yield from _conditions(v, "%s.%s" % (path, k), disabled)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _conditions(v, "%s[%d]" % (path, i), disabled)


def _bad_ops(node, out):
    if isinstance(node, dict):
        if "op" in node and node["op"] not in OPS:
            out.append(node["op"])
        for v in node.values():
            _bad_ops(v, out)
    elif isinstance(node, list):
        for v in node:
            _bad_ops(v, out)
    return out


def _fields(node, out):
    if isinstance(node, dict):
        for k in ("left", "right"):
            if isinstance(node.get(k), str):
                out.add(node[k])
        for v in node.values():
            _fields(v, out)
    elif isinstance(node, list):
        for v in node:
            _fields(v, out)
    return out


def check(blueprint, template):
    status = field_status()
    conds, fields, errors = [], {}, []
    for path, root, disabled in _conditions(blueprint):
        try:
            validate_node(root, None, path)
            err = None
        except RuleSchemaError as e:
            bad = _bad_ops(root, [])
            err = str(e) + (" (unsupported op %s)" % ", ".join(map(repr, bad)) if bad else "")
            errors.append(err)
        fs = sorted(_fields(root, set()))
        sts = [status.get(f, "UNKNOWN") for f in fs]
        fields.update({f: s for f, s in zip(fs, sts)})
        verdict = ("FAIL" if err else "DISABLED (not evaluated)" if disabled else
                   "FAIL" if "UNAVAILABLE" in sts else "UNKNOWN" if "UNKNOWN" in sts else "PASS")
        conds.append({"path": path, "fields": fs, "verdict": verdict, "schema_error": err})
    unsupported = sorted(set(blueprint) - set(template))
    missing = sorted(set(template) - set(blueprint))
    verdicts = {c["verdict"] for c in conds}
    if errors or unsupported or missing or "FAIL" in verdicts:
        overall = "FAIL"
    elif "UNKNOWN" in verdicts or not conds:
        overall = "UNKNOWN"
    else:
        overall = "PASS (fields exist natively; not validated, not activated)"
    return {"verdict": overall, "fields": fields, "conditions": conds, "schema_errors": errors,
            "unsupported_top_level_keys": unsupported, "missing_top_level_keys": missing,
            "notes": {f: BOOK[f] for f in fields if f in BOOK}}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("blueprint")
    ap.add_argument("--template", default=str(ROOT / "rules" / "native_v1_main.json"))
    a = ap.parse_args(argv)
    r = check(json.loads(Path(a.blueprint).read_text()), json.loads(Path(a.template).read_text()))
    print(json.dumps(r, indent=1))


if __name__ == "__main__":
    main()
