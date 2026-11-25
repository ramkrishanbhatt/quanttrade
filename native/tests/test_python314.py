"""PY314_RUNTIME_V1 (release v2026.11.1, 25 Nov 2026): Mac and server both run CPython 3.14.

- Dockerfile pins an exact 3.14 patch image (python:3.14.10-slim, released 25 Oct 2026).
- native.sh runs only a 3.14 interpreter (python.org framework path, else python3.14 on PATH); anything else is
  refused with a clear message, never a silent fall back to /usr/bin/python3. An explicit PY=... is the documented
  rollback and is announced loudly.
- The Mac MAST launcher starts the runner with its own interpreter (it used a bare "python3", i.e. 3.9 on the Mac).
- sync_check records python major.minor and the SQLite library version as STRICT fields.
Static audit results are in docs/deploy/RUNBOOK_v2026.11.1.md section 8.
"""
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import sync_check as sc  # noqa: E402


class Image(unittest.TestCase):
    def test_dockerfile_pins_an_exact_314_patch(self):
        froms = [line for line in (ROOT / "Dockerfile").read_text().splitlines() if line.startswith("FROM ")]
        self.assertEqual(len(froms), 1)
        self.assertRegex(froms[0], r"^FROM python:3\.14\.\d+-slim(@sha256:[0-9a-f]{64})?$")

    def test_requirements_comment_names_314(self):
        self.assertIn("Python 3.14", (ROOT / "requirements.txt").read_text())


class NativeSh(unittest.TestCase):
    def run_sh(self, path_dirs, extra_env=None):
        env = {"HOME": tempfile.mkdtemp(), "PATH": ":".join(path_dirs + ["/usr/bin", "/bin"])}
        env.update(extra_env or {})
        return subprocess.run(["bash", str(ROOT / "native.sh"), "synccheck"], env=env, capture_output=True,
                              text=True, timeout=60, cwd=str(ROOT))

    def test_no_silent_default_to_system_python(self):
        sh = (ROOT / "native.sh").read_text()
        self.assertNotIn("PY=python3\n", sh)
        self.assertIn("/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14", sh)

    @unittest.skipIf(Path("/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14").exists(),
                     "a real 3.14 framework install would be picked first")
    def test_refuses_when_no_314(self):
        r = self.run_sh([])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Python 3.14 is required", r.stdout + r.stderr)

    @unittest.skipIf(Path("/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14").exists(),
                     "a real 3.14 framework install would be picked first")
    def test_refuses_a_python314_name_that_is_not_314(self):
        d = Path(tempfile.mkdtemp())
        shim = d / "python3.14"
        shim.write_text("#!/bin/sh\nexec /usr/bin/python3 \"$@\"\n")         # the 3.9 system python under a 3.14 name
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
        r = self.run_sh([str(d)])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Python 3.14 is required", r.stdout + r.stderr)

    def test_explicit_rollback_is_announced(self):
        sh = (ROOT / "native.sh").read_text()
        self.assertIn("ROLLBACK", sh)
        self.assertRegex(sh, r'PY="\$\{PY:-\}"')


class MastLauncher(unittest.TestCase):
    def test_native_runner_uses_the_launcher_interpreter(self):
        src = (ROOT / "docs" / "research" / "2026-11-05" / "mast_runner.py").read_text()
        line = next(x for x in src.splitlines() if x.strip().startswith('"native":'))
        self.assertIn('"cmd": [sys.executable, "-B", "-m", "qtn.mast_weekly", "run"]', line)


class SyncRuntime(unittest.TestCase):
    def manifest(self):
        return sc.build_manifest(env={"HOME": "/nonexistent-home", "QTN_DATA_DIR": tempfile.mkdtemp()})

    def test_runtime_fields_are_strict(self):
        import sqlite3
        m = self.manifest()
        self.assertEqual(m["strict"]["runtime"], {"python": "%d.%d" % sys.version_info[:2],
                                                  "sqlite_major": sqlite3.sqlite_version.split(".")[0]})
        self.assertEqual(m["profile"]["sqlite"], sqlite3.sqlite_version)

    def test_sqlite_minor_difference_is_profile_only(self):
        a, b = self.manifest(), self.manifest()
        b["profile"]["sqlite"] = "3.46.1"
        diff = sc.compare(a, b)
        self.assertEqual(diff["strict"], [])
        self.assertIn("profile.sqlite", {d["key"] for d in diff["profile"]})

    def test_runtime_difference_fails_compare(self):
        a, b = self.manifest(), self.manifest()
        b["strict"]["runtime"]["python"] = "2.7"
        b["strict"]["runtime"]["sqlite_major"] = "4"
        keys = {d["key"] for d in sc.compare(a, b)["strict"]}
        self.assertEqual(keys, {"strict.runtime.python", "strict.runtime.sqlite_major"})


class TarFilter(unittest.TestCase):
    def test_extractall_uses_the_data_filter_when_available(self):
        src = (ROOT / "tools" / "make_legacy_backup.py").read_text()
        self.assertNotRegex(src, r"extractall\(rdir\)")
        self.assertIn('hasattr(tarfile, "data_filter")', src)


if __name__ == "__main__":
    unittest.main()
