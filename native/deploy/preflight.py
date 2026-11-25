"""Host preflight before `docker compose up` (NATIVE-CONTAINER-V1 r2, Astra R3). Read-only; prints problems only.

  sudo python3 deploy/preflight.py            # on the VM, from the repository checkout

Checks the bind-mount layout the compose file expects, with the container user UID 10001:
  /srv/quanttrade/data      directory, owned by 10001, writable by owner; EVERY file/dir inside (migrated ledgers)
                            owned by 10001 and owner read/write, no symlinks
  /srv/quanttrade/backup    directory, owned by 10001 (must be a separate disk; reported as a reminder)
  deploy/secrets.env (HOSTED-NATIVE-V1)            regular file, chmod 600, every secret key non-empty (names only
                                                    are reported, values never printed). TLS is Caddy's, automatic.
  SYNC_CHECK_V1 (release v2026.11.1)              tools/sync_check.py verify with the container's fixed env
                                                    (Dockerfile ENV) + deploy/app.env, reading /srv/quanttrade/data:
                                                    rules, Core code, exit-sprint config, trading flags and policy
                                                    files must equal deploy/release_manifest.json. The container
                                                    entrypoint repeats this check and refuses to start on a difference.
Exit 0 only when every check passes.
"""
import os
import stat
import subprocess
import sys
from pathlib import Path

UID = 10001
ROOT = Path("/srv/quanttrade")
REPO = Path(__file__).resolve().parent.parent
SECRET_KEYS = ("UPSTOX_ANALYTICS_TOKEN", "QTN_ACCESS_PASSCODE", "QTN_OWNER_PASSCODE", "QTN_SESSION_SECRET")


def secrets_env_problems(path, lstat=os.lstat):
    """deploy/secrets.env: a regular file, not group/world readable, every key present and non-empty.
    Only key NAMES are reported; values are never printed."""
    try:
        s = lstat(str(path))
    except FileNotFoundError:
        return ["missing: %s (copy deploy/secrets.env.example, fill it, chmod 600)" % path]
    out = []
    if not stat.S_ISREG(s.st_mode):
        return ["%s must be a regular file" % path]
    if s.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        out.append("%s must be chmod 600 (no group/other access)" % path)
    vals = {}
    for line in Path(path).read_text().splitlines():
        k, sep, v = line.partition("=")
        if sep and not k.strip().startswith("#"):
            vals[k.strip()] = v.strip()
    for k in SECRET_KEYS:
        if not vals.get(k):
            out.append("%s: %s is empty or missing" % (path.name, k))
    a, b = vals.get("QTN_ACCESS_PASSCODE", ""), vals.get("QTN_OWNER_PASSCODE", "")
    if a and b and (len(a) < 8 or len(b) < 8 or a == b):
        out.append("%s: passcodes must be >= 8 characters and different" % path.name)
    return out


def _tree(top, uid, lstat):
    """Every file/dir copied into the data volume (e.g. ledgers migrated from the Mac): owner uid, owner rw (+x for
    directories). A Mac copy keeps the Mac numeric owner (often 501), which the container user cannot write."""
    out = []
    if not os.path.isdir(top):
        return out
    for dirpath, dirs, files in os.walk(top):
        for name in dirs + files:
            path = os.path.join(dirpath, name)
            try:
                s = lstat(path)
            except OSError:
                continue
            need = stat.S_IRUSR | stat.S_IWUSR | (stat.S_IXUSR if stat.S_ISDIR(s.st_mode) else 0)
            if stat.S_ISLNK(s.st_mode):
                out.append("%s is a symlink (not allowed in the data volume)" % path)
            elif s.st_uid != uid or (s.st_mode & need) != need:
                out.append("%s must be owned by uid %d and owner-readable/writable (chown -R %d:%d data)" % (
                    path, uid, uid, uid))
        if len(out) > 20:
            out.append("... more ownership/permission problems under %s" % top)
            break
    return out


def container_env(repo=REPO):
    """The ENV block of the Dockerfile (fixed container settings), parsed without Docker."""
    text = (Path(repo) / "Dockerfile").read_text()
    block = text.split("ENV ", 1)[1].split("\n\n", 1)[0].replace("\\\n", " ")
    return dict(tok.split("=", 1) for tok in block.split() if "=" in tok)


def sync_problems(root=ROOT, repo=REPO, run=subprocess.run):
    """Host-side SYNC_CHECK_V1: same manifest the container will compute (data read from the host bind mount)."""
    repo = Path(repo)
    env = {"HOME": "/nonexistent", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    env.update(container_env(repo))
    env["QTN_DATA_DIR"] = str(Path(root) / "data")
    cmd = [sys.executable, "-B", str(repo / "tools" / "sync_check.py"), "verify", "--out", "-"]
    if (repo / "deploy" / "app.env").is_file():
        cmd += ["--env-file", str(repo / "deploy" / "app.env")]
    else:
        return ["missing: %s (copy deploy/app.env.example)" % (repo / "deploy" / "app.env")]
    try:
        r = run(cmd, cwd=str(repo), env=env, capture_output=True, text=True, timeout=120)
    except Exception as e:
        return ["sync check could not run: %s" % type(e).__name__]
    for line in (r.stderr or "").splitlines():
        print("sync_check: " + line)
    return [] if r.returncode == 0 else ["sync_check: trading identity differs from deploy/release_manifest.json "
                                         "(exit %d; see sync_check lines above)" % r.returncode]


def check(root=ROOT, uid=UID, lstat=os.lstat, repo=REPO):
    root, probs = Path(root), []

    def st(p):
        try:
            return lstat(str(p))
        except FileNotFoundError:
            probs.append("missing: %s" % p)
            return None

    for d in ("data", "backup"):
        s = st(root / d)
        if s is None:
            continue
        if not stat.S_ISDIR(s.st_mode):
            probs.append("%s must be a directory" % (root / d))
        elif s.st_uid != uid or not s.st_mode & stat.S_IWUSR:
            probs.append("%s must be owned and writable by uid %d" % (root / d, uid))
    probs += _tree(root / "data", uid, lstat)
    probs += secrets_env_problems(Path(repo) / "deploy" / "secrets.env", lstat)
    return probs


def main():
    probs = check()
    probs += sync_problems()
    for p in probs:
        print("PREFLIGHT FAIL: " + p)
    if not probs:
        print("PREFLIGHT OK (reminder: /srv/quanttrade/backup must be a separate disk)")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
