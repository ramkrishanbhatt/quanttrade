"""Container start-up guard (NATIVE-CONTAINER-V1). Refuses to start on an unsafe or inconsistent configuration,
then execs the CMD (supervisord). Never prints secret values.

Refuses when:
  - QTN_APP_ROOT is not the code root, or QTN_DATA_DIR != QTN_APP_ROOT/data (Native and MAST would read different
    paper_sizing_policy.json files);
  - the data directory is not writable;
  - auth mode is not analytics, or the token is neither in UPSTOX_ANALYTICS_TOKEN nor in a readable non-empty file;
  - HOSTED-NATIVE-V1: the PASSCODE_V1 gate is not on, or a passcode is shorter than 8 characters, or both are equal;
  - any environment variable switches on live/broker execution;
  - SYNC_CHECK_V1 (release v2026.11.1): this container's trading identity (rules, Core code, exit-sprint config,
    trading flags, data-dir policy files) differs from deploy/release_manifest.json committed with the release
    (tools/sync_check.py verify). The current manifest is written to <data>/sync_check/manifest_latest.json.
"""
import os
import subprocess
import sys
from pathlib import Path

LIVE_FLAGS = ("QTN_LIVE_EXECUTION", "QTN_BROKER_ORDERS", "QTN_LIVE_BROKER_EXECUTION", "LIVE_TRADING")


def problems(env, exists=os.path.exists, readable=lambda p: os.access(p, os.R_OK),
             writable=lambda p: os.access(p, os.W_OK), size=os.path.getsize):
    out = []
    root = Path(env.get("QTN_APP_ROOT", ""))
    if not env.get("QTN_APP_ROOT") or not exists(str(root / "qtn" / "__init__.py")):
        out.append("QTN_APP_ROOT must point at the code root (contains qtn/)")
    data = env.get("QTN_DATA_DIR", "")
    if env.get("QTN_APP_ROOT") and Path(data) != root / "data":
        out.append("QTN_DATA_DIR must equal QTN_APP_ROOT/data so Native and MAST share one sizing policy")
    if data and not writable(data):
        out.append("data directory is not writable")
    if env.get("QTN_AUTH_MODE", "").strip().lower() != "analytics":
        out.append("QTN_AUTH_MODE must be analytics in this package (read-only Analytics Token; no OAuth login flow)")
    tok = env.get("QTN_ANALYTICS_TOKEN_FILE", "")
    if not env.get("UPSTOX_ANALYTICS_TOKEN", "").strip() and (not tok or not exists(tok) or not readable(tok) or size(tok) == 0):
        out.append("Upstox Analytics Token missing: set UPSTOX_ANALYTICS_TOKEN in deploy/secrets.env "
                   "(or provide a readable non-empty QTN_ANALYTICS_TOKEN_FILE)")
    if env.get("QTN_ACCESS", "OFF") != "PASSCODE_V1":
        out.append("QTN_ACCESS must be PASSCODE_V1 on a hosted server (the URL is public)")
    else:
        v, o = env.get("QTN_ACCESS_PASSCODE", "").strip(), env.get("QTN_OWNER_PASSCODE", "").strip()
        if len(v) < 8 or len(o) < 8:
            out.append("QTN_ACCESS_PASSCODE and QTN_OWNER_PASSCODE must each be at least 8 characters")
        elif v == o:
            out.append("QTN_ACCESS_PASSCODE and QTN_OWNER_PASSCODE must differ")
    for k in LIVE_FLAGS:
        if str(env.get(k, "")).strip().lower() not in ("", "0", "false", "no", "off"):
            out.append("%s is set: this package is PAPER only" % k)
    return out


def sync_problems(env, run=subprocess.run):
    """tools/sync_check.py verify against the committed release manifest. [] when identical; else one line per
    reason (the tool's own output is printed: hashes and flag names/values only, never a secret)."""
    root = Path(env["QTN_APP_ROOT"])
    cmd = [sys.executable, "-B", str(root / "tools" / "sync_check.py"), "verify",
           "--expected", str(root / "deploy" / "release_manifest.json"),
           "--out", str(Path(env["QTN_DATA_DIR"]) / "sync_check" / "manifest_latest.json")]
    try:
        r = run(cmd, cwd=str(root), env=dict(env), capture_output=True, text=True, timeout=120)
    except Exception as e:
        return ["sync check could not run: %s" % type(e).__name__]
    for line in ((r.stdout or "") + (r.stderr or "")).splitlines():
        print("sync_check: " + line, flush=True)
    if r.returncode != 0:
        return ["trading identity differs from deploy/release_manifest.json (sync_check exit %d; see lines above)"
                % r.returncode]
    return []


def main(argv, run=subprocess.run):
    bad = problems(os.environ)
    if not bad:
        Path(os.environ["QTN_DATA_DIR"], "logs").mkdir(parents=True, exist_ok=True)
        bad = sync_problems(os.environ, run=run)
    if bad:
        for b in bad:
            print("REFUSING TO START: " + b, file=sys.stderr, flush=True)
        return 78
    pol = Path(os.environ["QTN_DATA_DIR"], "paper_sizing_policy.json")
    print("start: app_root=%s data=%s auth=%s access=%s sizing_policy_file=%s" % (
        os.environ["QTN_APP_ROOT"], os.environ["QTN_DATA_DIR"], os.environ.get("QTN_AUTH_MODE"), os.environ.get("QTN_ACCESS"),
        "present" if pol.exists() else "absent (legacy sizing)"), flush=True)
    if not argv:
        return 0
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
