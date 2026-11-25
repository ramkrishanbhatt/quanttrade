"""SYNC_CHECK_V1 (release v2026.11.1): prove the Mac and the hosted server trade with byte-identical rules and code.

One code line, two run profiles (Mac: native.sh, data ./data; server: deploy/ container, data /app/data). This tool
writes a manifest of everything that decides a paper trade and compares manifests.

  python3 tools/sync_check.py manifest [--out FILE|-] [--env-file F ...]   print + write this machine's manifest
  python3 tools/sync_check.py compare A.json B.json                        exit 1 on any STRICT difference
  python3 tools/sync_check.py verify [--expected FILE] [--out FILE]        this machine vs the committed release manifest
                                                                          (default deploy/release_manifest.json)

Manifest sections
  strict   compared byte-for-byte; ANY difference -> exit 1
           rules            sha256 of every file under rules/
           core_modules_hash files_hash(CORE_MODULES) (qtn/core_runtime.py); must be EXPECTED_CORE_HASH
           exit_sprint_config_hash  tools/exit_sprint.load_config() hash; must be EXPECTED_EXIT_SPRINT_HASH
           mast_config_hash the MAST weekly config hash (names the MAST ledger file)
           code             sha256 of every qtn/**/*.py and tools/*.py (the same release on both machines)
           trading_flags    every Config setting that can change a universe, rule set, entry, quantity or exit
           data_policies    data-dir files that change trading: paper_sizing_policy.json, MAST extra symbols
           runtime          python major.minor and the SQLite MAJOR version (full SQLite version is a reported profile field)
  profile  hosting-only settings DESIGNED to differ between Mac and server (passcode gate, UI focus, daily learn,
           retention, auth mode, host/port, data dir, holiday calendar). Printed, never a failure.
No secret value is read into the manifest: tokens, passcodes, API keys and secrets are not fields of it.
Exit codes: 0 ok, 1 difference / expected-hash mismatch, 2 usage or unreadable expected manifest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA = "SYNC_CHECK_V1"
RELEASE = "v2026.11.1"
RELEASE_MANIFEST = ROOT / "deploy" / "release_manifest.json"
EXPECTED_CORE_HASH = "59f0ef2711600e2b"
EXPECTED_EXIT_SPRINT_HASH = "baacd3b0b5c26607"
DATA_POLICY_FILES = ("paper_sizing_policy.json", "mast_weekly/extra_symbols_requested.json")
POLICY_SUMMARY_KEYS = ("id", "enabled", "effective_from", "missing_volume_fallback_quantity")
# Config attributes that decide what is traded and how (strict). Anything hosting-only goes to PROFILE_FIELDS.
TRADING_FIELDS = ("provider", "universe", "nifty500_csv_url", "niftytotal_csv_url", "instruments_url",
                  "extended_universe", "ext_min_turnover_cr", "ext_min_price", "ext_sessions",
                  "core_paper_enabled", "native_context_enabled", "protect_during_warmup", "feed_mode",
                  "paper_fallback_qty", "stale_after_s", "timing_trace_enabled",
                  "index_options_paper", "index_options_underlyings")   # INDEX_OPTIONS_PAPER_V1: Mac and server must agree
RULE_PATH_FIELDS = ("rules_main", "rules_shadow", "rules_research", "rules_challengers")
PROFILE_FIELDS = ("access_mode", "ui_focus", "daily_learn", "data_retention", "retention_sessions",
                  "retention_candle_sessions", "auth_mode", "host", "port",
                  "index_bars_enabled")   # INDEX_BARS_V1: research capture only, never read by a trading path


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _files(top, pattern, recursive=True):
    it = Path(top).rglob(pattern) if recursive else Path(top).glob(pattern)
    return sorted(p for p in it if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith(".")
                  and p.suffix not in (".pyc", ".tmp"))


def _rel(p):
    return Path(p).resolve().relative_to(ROOT).as_posix()


def _rule_path(p):
    if not p:
        return None
    p = Path(p).resolve()
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return "EXTERNAL:%s:%s" % (p, sha256_file(p) if p.is_file() else "dir")


def _policy(data_dir, name):
    p = Path(data_dir) / name
    if not p.is_file():
        return {"sha256": None, "present": False}
    out = {"sha256": sha256_file(p), "present": True}
    if name == "paper_sizing_policy.json":
        try:
            doc = json.loads(p.read_text())
            out["summary"] = {k: doc.get(k) for k in POLICY_SUMMARY_KEYS} if isinstance(doc, dict) else "INVALID"
        except ValueError:
            out["summary"] = "INVALID_JSON"
    return out


def _holidays(data_dir):
    p = Path(data_dir) / "nse_holidays.json"
    if not p.is_file():
        return {"present": False}
    try:
        doc = json.loads(p.read_text())
        return {"present": True, "sha256": sha256_file(p), "valid_through": doc.get("valid_through"),
                "status": doc.get("status"), "count": len(doc.get("holidays") or [])}
    except (ValueError, AttributeError):
        return {"present": True, "sha256": sha256_file(p), "status": "INVALID"}


def build_manifest(env=None):
    """env None -> the process environment (+ .env in the app root, exactly as the app reads it)."""
    from qtn.config import LIVE_BROKER_EXECUTION, Config
    from qtn.core_runtime import CORE_MODULES, files_hash
    from qtn import mast_core, mast_weekly
    from tools import exit_sprint

    cfg = Config(env)
    _, es_hash = exit_sprint.load_config()
    flags = {k: getattr(cfg, k) for k in TRADING_FIELDS}
    flags.update({k: _rule_path(getattr(cfg, k)) for k in RULE_PATH_FIELDS})
    flags["deadline_prepass"] = bool(getattr(cfg, "deadline_prepass", False))
    flags["live_broker_execution"] = LIVE_BROKER_EXECUTION
    core_hash = files_hash(CORE_MODULES)
    strict = {
        "rules": {_rel(p): sha256_file(p) for p in _files(ROOT / "rules", "*")},
        "core_modules": list(CORE_MODULES),
        "core_modules_hash": core_hash,
        "exit_sprint_config_hash": es_hash,
        "mast_config_hash": mast_core.config_hash(mast_weekly.load_config()),
        "code": {_rel(p): sha256_file(p) for p in _files(ROOT / "qtn", "*.py") + _files(ROOT / "tools", "*.py", False)},
        "trading_flags": flags,
        "data_policies": {n: _policy(cfg.data_dir, n) for n in DATA_POLICY_FILES},
        "runtime": {"python": "%d.%d" % sys.version_info[:2],
                    "sqlite_major": sqlite3.sqlite_version.split(".")[0]},
    }
    profile = {k: getattr(cfg, k) for k in PROFILE_FIELDS}
    profile["data_dir"] = str(cfg.data_dir)
    profile["nse_holidays"] = _holidays(cfg.data_dir)
    profile["sqlite"] = sqlite3.sqlite_version   # full version reported only: python.org and Debian builds differ
    return {"schema": SCHEMA, "release": RELEASE, "strict": strict, "profile": profile,
            "checks": {"core_modules_hash": core_hash == EXPECTED_CORE_HASH,
                       "exit_sprint_config_hash": es_hash == EXPECTED_EXIT_SPRINT_HASH,
                       "live_broker_execution_off": LIVE_BROKER_EXECUTION is False},
            "generated": {"utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "host": platform.node(),
                          "python": platform.python_version()}}


def _walk(a, b, prefix, out):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            key = "%s.%s" % (prefix, k) if prefix else str(k)
            if k not in a or k not in b:
                out.append({"key": key, "a": a.get(k, "<missing>"), "b": b.get(k, "<missing>")})
            else:
                _walk(a[k], b[k], key, out)
    elif a != b:
        out.append({"key": prefix, "a": a, "b": b})


def compare(a, b):
    """{'strict': [differences that must be zero], 'profile': [allowed, reported]}."""
    strict, prof = [], []
    if a.get("schema") != b.get("schema"):
        strict.append({"key": "schema", "a": a.get("schema"), "b": b.get("schema")})
    _walk(a.get("strict") or {}, b.get("strict") or {}, "strict", strict)
    _walk(a.get("profile") or {}, b.get("profile") or {}, "profile", prof)
    return {"strict": strict, "profile": prof}


def _short(v):
    s = json.dumps(v, default=str)
    return s if len(s) <= 90 else s[:87] + "..."


def summary_lines(m):
    s = m["strict"]
    f = s["trading_flags"]
    pol = s["data_policies"]["paper_sizing_policy.json"]
    return ["release           %s (%s)" % (m["release"], m["schema"]),
            "rules files       %d" % len(s["rules"]),
            "core_modules_hash %s  expected %s  %s" % (s["core_modules_hash"], EXPECTED_CORE_HASH,
                                                       "OK" if m["checks"]["core_modules_hash"] else "MISMATCH"),
            "exit_sprint hash  %s  expected %s  %s" % (s["exit_sprint_config_hash"], EXPECTED_EXIT_SPRINT_HASH,
                                                       "OK" if m["checks"]["exit_sprint_config_hash"] else "MISMATCH"),
            "mast config hash  %s" % s["mast_config_hash"],
            "runtime           python %s, sqlite %s (major %s strict)" % (s["runtime"]["python"], m["profile"].get("sqlite"),
                                                                 s["runtime"]["sqlite_major"]),
            "code files        %d" % len(s["code"]),
            "trading flags     %s" % ", ".join("%s=%s" % (k, f[k]) for k in (
                "provider", "universe", "core_paper_enabled", "native_context_enabled", "protect_during_warmup",
                "feed_mode", "paper_fallback_qty", "live_broker_execution")),
            "sizing policy     %s" % (_short(pol.get("summary")) if pol["present"] else "absent (legacy sizing)"),
            "profile           %s" % ", ".join("%s=%s" % (k, m["profile"][k]) for k in (
                "access_mode", "ui_focus", "daily_learn", "data_retention", "auth_mode", "data_dir"))]


def _report(diff, out):
    for d in diff["profile"]:
        out("  profile (allowed) %s: %s -> %s" % (d["key"], _short(d["a"]), _short(d["b"])))
    for d in diff["strict"]:
        out("  DIFF %s: %s -> %s" % (d["key"], _short(d["a"]), _short(d["b"])))
    if diff["strict"]:
        out("SYNC FAIL: %d strict difference(s); the two machines would NOT trade identically" % len(diff["strict"]))
    else:
        out("SYNC OK: rules, Core code, exit-sprint config, trading flags and data policies identical "
            "(%d allowed profile difference(s))" % len(diff["profile"]))


def _write(m, dest):
    text = json.dumps(m, indent=1, sort_keys=True, default=str) + "\n"
    if dest == "-":
        sys.stdout.write(text)
        return
    p = Path(dest)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, p)


def _env_from(files, base):
    if not files:
        return base
    from qtn.config import _load_dotenv
    env = dict(os.environ if base is None else base)
    for f in files:
        env.update(_load_dotenv(Path(f)))
    return env


def main(argv=None, env=None):
    ap = argparse.ArgumentParser(description="SYNC_CHECK_V1: Mac vs server trading-identity manifest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pm = sub.add_parser("manifest", help="print and write this machine's manifest")
    pm.add_argument("--out", default=None, help="file to write (default <data>/sync_check/manifest_latest.json; - = stdout)")
    pm.add_argument("--env-file", action="append", default=[], help="extra KEY=VALUE file(s) applied over the env")
    pc = sub.add_parser("compare", help="compare two manifests; exit 1 on any strict difference")
    pc.add_argument("a")
    pc.add_argument("b")
    pv = sub.add_parser("verify", help="compare this machine with the committed release manifest")
    pv.add_argument("--expected", default=str(RELEASE_MANIFEST))
    pv.add_argument("--out", default=None)
    pv.add_argument("--env-file", action="append", default=[])
    a = ap.parse_args(argv)
    out = print

    if a.cmd == "compare":
        try:
            ma, mb = (json.loads(Path(x).read_text()) for x in (a.a, a.b))
        except (OSError, ValueError) as e:
            out("SYNC FAIL: cannot read manifest: %s" % e)
            return 2
        diff = compare(ma, mb)
        out("A: %s  (%s)" % (a.a, ma.get("generated", {}).get("host")))
        out("B: %s  (%s)" % (a.b, mb.get("generated", {}).get("host")))
        _report(diff, out)
        return 1 if diff["strict"] else 0

    m = build_manifest(_env_from(a.env_file, env))
    to_stdout = getattr(a, "out", None) == "-"
    say = (lambda s: print(s, file=sys.stderr)) if to_stdout else out
    for line in summary_lines(m):
        say(line)
    dest = a.out or str(Path(m["profile"]["data_dir"]) / "sync_check" / "manifest_latest.json")
    _write(m, dest)
    if not to_stdout:
        say("manifest written: %s" % dest)
    bad = [k for k, v in m["checks"].items() if not v]
    if bad:
        say("SYNC FAIL: expected-value check failed: %s" % ", ".join(bad))
        return 1
    if a.cmd == "manifest":
        return 0
    try:
        exp = json.loads(Path(a.expected).read_text())
    except (OSError, ValueError) as e:
        say("SYNC FAIL: cannot read the release manifest %s: %s" % (a.expected, e))
        return 2
    diff = compare(exp, m)
    say("expected: %s (release %s)" % (a.expected, exp.get("release")))
    _report(diff, say)
    return 1 if diff["strict"] else 0


if __name__ == "__main__":
    sys.exit(main())
