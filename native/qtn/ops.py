"""Operations: preflight (READY / BLOCKED), single-instance lock, rotating logs, safe SQLite backups.

Nothing here prints a secret. Credential checks report only "set"/"missing" and expiry metadata.
"""
from __future__ import annotations

import fcntl
import gzip
import json
import logging
import logging.handlers
import os
import shutil
import socket
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import APP_ROOT, LIVE_BROKER_EXECUTION
from .timeutil import IST, now_ist, session_bounds

MIN_FREE_GB = 2.0


# ---------------- logging ----------------
def setup_logging(cfg, verbose=False):
    logdir = cfg.data_dir / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(logdir / "qtn.log", maxBytes=5 * 1024 * 1024, backupCount=10)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.handlers = [fh, sh]
    return logdir / "qtn.log"


# ---------------- single instance ----------------
class InstanceLock:
    """flock on data/qtn.lock: a second `serve` for the same data folder exits instead of double-trading."""

    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.path = data_dir / "qtn.lock"
        self.fh = None

    def acquire(self):
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.seek(0)
            other = self.fh.read().strip()
            self.fh.close()
            self.fh = None
            raise RuntimeError("another QuantTrade Next instance is already running for this data folder (%s)" % other)
        self.fh.seek(0)
        self.fh.truncate()
        self.fh.write("pid=%d started=%s" % (os.getpid(), now_ist().isoformat(timespec="seconds")))
        self.fh.flush()
        return self

    def release(self):
        if self.fh:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            self.fh.close()
            self.fh = None


# ---------------- backup ----------------
def backup_db(cfg, keep=None):
    """Online SQLite backup (consistent while the app writes) -> data/backups/<db>_<ts>.sqlite3.gz + integrity check.
    keep=None keeps every backup (default; nothing is deleted automatically)."""
    src = Path(cfg.db_path)
    if not src.exists():
        return {"ok": False, "error": "database not found: %s" % src}
    out_dir = cfg.data_dir / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = now_ist().strftime("%Y%m%d_%H%M%S")
    tmp = out_dir / ("%s_%s.sqlite3" % (src.stem, ts))
    s = sqlite3.connect("file:%s?mode=ro" % src, uri=True, timeout=30)
    d = sqlite3.connect(str(tmp))
    s.backup(d)
    s.close()
    check = d.execute("PRAGMA integrity_check").fetchone()[0]
    d.close()
    gz = tmp.with_suffix(".sqlite3.gz")
    with open(tmp, "rb") as fi, gzip.open(gz, "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo)
    tmp.unlink()
    removed = []
    if keep:
        olds = sorted(out_dir.glob("%s_*.sqlite3.gz" % src.stem))[:-keep]
        for o in olds:
            o.unlink()
            removed.append(o.name)
    return {"ok": check == "ok", "integrity_check": check, "backup": str(gz), "bytes": gz.stat().st_size, "removed": removed}


# ---------------- preflight ----------------
def _check(name, ok, detail, blocker=True):
    return {"check": name, "status": "OK" if ok else ("BLOCKER" if blocker else "WARN"), "detail": detail}


def preflight(cfg, ping_running=True):
    from .upstox import UpstoxClient
    from .universe import load_current
    out = []
    out.append(_check("python", sys.version_info >= (3, 9), sys.version.split()[0]))
    out.append(_check("paper-only lock", LIVE_BROKER_EXECUTION is False, "LIVE_BROKER_EXECUTION=%s; no order endpoint exists" % LIVE_BROKER_EXECUTION))
    env = APP_ROOT / ".env"
    out.append(_check(".env present", env.exists(), str(env) if env.exists() else "missing: copy .env.example to .env and edit locally"))
    if env.exists():
        mode = oct(env.stat().st_mode & 0o777)
        out.append(_check(".env permissions", (env.stat().st_mode & 0o077) == 0, "%s (run: chmod 600 .env)" % mode, blocker=False))
    cl = UpstoxClient(cfg)
    if cfg.auth_mode == "analytics":
        tok = cl.analytics_token()
        exp = cl.analytics_expiry()
        out.append(_check("auth: Analytics Token", bool(tok), "set" if tok else "missing: UPSTOX_ANALYTICS_TOKEN in .env or file %s" % cfg.analytics_token_file))
        if tok:
            if exp is None:
                out.append(_check("auth: token expiry", True, "UNKNOWN (not a JWT and no UPSTOX_ANALYTICS_TOKEN_GENERATED)", blocker=False))
            else:
                left = (exp - datetime.now(timezone.utc)).days
                out.append(_check("auth: token expiry", left > 0, "expires %s (%d days left)" % (exp.date(), left), blocker=left <= 0))
                if 0 < left <= 14:
                    out.append(_check("auth: renew soon", False, "regenerate the Analytics Token within %d days" % left, blocker=False))
    elif cfg.auth_mode == "oauth":
        out.append(_check("auth: API key/secret", cfg.has_app_credentials, "set" if cfg.has_app_credentials else "missing UPSTOX_API_KEY / UPSTOX_API_SECRET in .env"))
        t = cl.tokens.load()
        out.append(_check("auth: today's login", bool(t), "token present (expires ~03:30 IST)" if t else
                          "not logged in yet: start the app and open http://127.0.0.1:%d/auth/login" % cfg.port, blocker=False))
    else:
        out.append(_check("auth mode", False, "QTN_AUTH_MODE must be analytics or oauth"))
    # storage
    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg.data_dir / ".write_probe"
        probe.write_text("x")
        probe.unlink()
        out.append(_check("storage writable", True, str(cfg.data_dir)))
    except OSError as e:
        out.append(_check("storage writable", False, str(e)))
    free = shutil.disk_usage(cfg.data_dir).free / 1e9
    out.append(_check("free disk", free >= MIN_FREE_GB, "%.1f GB free (minimum %.0f GB)" % (free, MIN_FREE_GB)))
    if Path(cfg.db_path).exists():
        try:
            c = sqlite3.connect("file:%s?mode=ro" % cfg.db_path, uri=True, timeout=5)
            qc = c.execute("PRAGMA quick_check").fetchone()[0]
            c.close()
            out.append(_check("sqlite health", qc == "ok", "quick_check=%s (%s)" % (qc, cfg.db_path)))
        except sqlite3.Error as e:
            out.append(_check("sqlite health", False, str(e)))
    else:
        out.append(_check("sqlite health", True, "new database will be created at %s" % cfg.db_path, blocker=False))
    # rules
    try:
        from .registry import known_fields
        from .rules import validate_ruleset
        from .engine import ruleset_hash
        names = []
        ch = getattr(cfg, "rules_challengers", None)
        challengers = sorted(ch.glob("*.json")) if ch and ch.is_dir() else []
        for p in [cfg.rules_main, cfg.rules_shadow] + ([cfg.rules_research] if cfg.rules_research else []) + challengers:
            rs = json.loads(Path(p).read_text())
            validate_ruleset(rs, known_fields())
            names.append("%s@%s (%s)" % (rs["ruleset_id"], ruleset_hash(rs), rs["role"]))
        out.append(_check("rules valid", True, "; ".join(names)))
    except Exception as e:
        out.append(_check("rules valid", False, str(e)))
    # universe + warm-up (local evidence only)
    u = load_current(cfg.data_dir)
    if not u:
        out.append(_check("universe mapping", False, "not built yet: run  python3 -B -m qtn bootstrap  (needs network)", blocker=False))
    else:
        v = u["version"]
        cov = v["mapped_count"] / max(1, v["constituent_count"])
        out.append(_check("universe mapping", cov >= 0.98, "%d/%d mapped (%.1f%%), %d exceptions, built %s" % (
            v["mapped_count"], v["constituent_count"], 100 * cov, v["exception_count"], v["built_at_ist"]), blocker=cov < 0.9))
        today = now_ist().date()
        dc = cfg.data_dir / "cache" / ("daily_%s.json.gz" % today)
        ic = cfg.data_dir / "cache" / ("intraday_prior_%s.json.gz" % today)
        n = len(u["members"])
        for label, f in (("warm-up daily history", dc), ("warm-up prior 1m sessions", ic)):
            if f.exists():
                got = len(json.loads(gzip.decompress(f.read_bytes())))
                out.append(_check(label, got >= n, "%d/%d instruments cached for %s" % (got, n, today), blocker=False))
            else:
                out.append(_check(label, False, "no cache for %s yet (bootstrap pre-market; ~30-35 min for 500)" % today, blocker=False))
    # session
    now = now_ist()
    open_, close = session_bounds(now.date())
    out.append(_check("session clock", True, "now %s IST; %s" % (now.strftime("%a %H:%M"), "weekend" if now.weekday() >= 5 else
                      "market hours" if open_ <= now < close else "outside market hours"), blocker=False))
    # port / running instance
    s = socket.socket()
    try:
        s.bind((cfg.host, cfg.port))
        port_free = True
    except OSError:
        port_free = False
    finally:
        s.close()
    if port_free:
        out.append(_check("port %d" % cfg.port, True, "free (app not running)", blocker=False))
    elif ping_running:
        try:
            from urllib.request import urlopen
            with urlopen("http://%s:%d/api/health" % (cfg.host, cfg.port), timeout=3) as r:
                h = json.loads(r.read())
            ok = h.get("feed_state") in ("LIVE", "WAITING FOR FIRST BUCKET", "WARMING UP", "PRE-OPEN", "SESSION CLOSED")
            out.append(_check("running app feed", ok, "feed_state=%s, engine=%s, bootstrap=%s" % (
                h.get("feed_state"), h.get("engine"), h.get("bootstrap")), blocker=not ok))
        except Exception as e:
            code = getattr(e, "code", None)
            if code == 503:
                try:
                    h = json.loads(e.read())
                    out.append(_check("running app feed", False, "feed_state=%s engine=%s: %s" % (h.get("feed_state"), h.get("engine"), h.get("last_error"))))
                except Exception:
                    out.append(_check("running app feed", False, "health 503"))
            else:
                out.append(_check("port %d" % cfg.port, False, "in use by another program (%s)" % e))
    blockers = [c for c in out if c["status"] == "BLOCKER"]
    return {"verdict": "READY" if not blockers else "BLOCKED", "blockers": [b["check"] + ": " + b["detail"] for b in blockers],
            "checks": out, "checked_at_ist": now.isoformat(timespec="seconds")}
