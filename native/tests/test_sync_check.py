"""SYNC_CHECK_V1 (release v2026.11.1): one release, two run profiles (Mac native.sh / hosted container).

The manifest proves the Mac and the server trade with byte-identical rules and Core code:
  strict  - sha256 of every file under rules/, files_hash(CORE_MODULES), the exit-sprint config hash, the MAST
            config hash, a per-file sha of the trading code (qtn/**.py + the nightly tools), the trading flag states and
            the data-dir policy files (paper sizing policy, MAST extra symbols). Any difference -> exit 1.
  profile - hosting-only settings that are DESIGNED to differ (passcode gate, UI focus, daily learn, retention,
            auth mode, host/port, data dir, holiday calendar). Reported, never a failure.
No secret value is ever written: tokens/passcodes/API keys are not part of the manifest at all.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import sync_check as sc  # noqa: E402

MAC_ENV = {"HOME": "/nonexistent-home", "QTN_PROVIDER": "upstox", "QTN_UNIVERSE": "NIFTY_TOTAL_MARKET",
           "QTN_CORE_PAPER_ENABLED": "1", "QTN_NATIVE_CONTEXT_ENABLED": "1", "QTN_PROTECT_DURING_WARMUP": "1",
           "QTN_FEED_MODE": "full", "QTN_PAPER_FALLBACK_QTY": "100", "QTN_STALE_AFTER_S": "90",
           "UPSTOX_API_KEY": "mac-key-must-never-appear", "UPSTOX_API_SECRET": "mac-secret-must-never-appear"}


def server_env(data_dir):
    e = dict(MAC_ENV)
    for k in ("UPSTOX_API_KEY", "UPSTOX_API_SECRET"):
        e.pop(k)
    e.update({"QTN_DATA_DIR": str(data_dir), "QTN_HOST": "0.0.0.0", "QTN_AUTH_MODE": "analytics",
              "UPSTOX_ANALYTICS_TOKEN": "server-token-must-never-appear", "QTN_ACCESS": "PASSCODE_V1",
              "QTN_ACCESS_PASSCODE": "viewer-pass-must-never-appear", "QTN_OWNER_PASSCODE": "owner-pass-never-appear",
              "QTN_SESSION_SECRET": "session-secret-never-appear", "QTN_UI_FOCUS": "CORE_FOCUS_V1",
              "QTN_DAILY_LEARN": "DAILY_LEARN_V1", "QTN_DATA_RETENTION": "DATA_RETENTION_V1"})
    return e


POLICY = {"id": "PAPER_LIQUIDITY_MAX_V1", "enabled": True, "effective_from": "2026-11-20",
          "missing_volume_fallback_quantity": 10}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.mac = self.tmp / "mac_data"
        self.srv = self.tmp / "srv_data"
        for d in (self.mac, self.srv):
            (d / "mast_weekly").mkdir(parents=True)
            (d / "paper_sizing_policy.json").write_text(json.dumps(POLICY, indent=2))
            (d / "mast_weekly" / "extra_symbols_requested.json").write_text('{"symbols": ["ABC"]}')

    def mac_manifest(self, **kw):
        env = dict(MAC_ENV, QTN_DATA_DIR=str(self.mac))
        return sc.build_manifest(env=env, **kw)

    def srv_manifest(self, **kw):
        return sc.build_manifest(env=server_env(self.srv), **kw)


class TestManifest(Base):
    def test_expected_hashes_on_this_release(self):
        m = self.mac_manifest()
        s = m["strict"]
        self.assertEqual(s["core_modules_hash"], "59f0ef2711600e2b")
        self.assertEqual(s["core_modules_hash"], sc.EXPECTED_CORE_HASH)
        self.assertEqual(s["exit_sprint_config_hash"], "baacd3b0b5c26607")
        self.assertEqual(s["exit_sprint_config_hash"], sc.EXPECTED_EXIT_SPRINT_HASH)
        self.assertEqual(s["core_modules"], ["core_paper.py", "core_runtime.py", "fees.py", "holding_rules.py",
                                             "holding_evidence.py", "mast_core.py"])
        self.assertEqual(m["checks"], {"core_modules_hash": True, "exit_sprint_config_hash": True,
                                       "live_broker_execution_off": True})

    def test_every_rules_file_is_hashed(self):
        s = self.mac_manifest()["strict"]
        on_disk = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "rules").rglob("*") if p.is_file()
                         and "__pycache__" not in p.parts)
        self.assertEqual(sorted(s["rules"]), on_disk)
        self.assertTrue(all(len(v) == 64 for v in s["rules"].values()))

    def test_no_secret_value_anywhere(self):
        for m in (self.mac_manifest(), self.srv_manifest()):
            text = json.dumps(m)
            for v in list(MAC_ENV.values()) + list(server_env(self.srv).values()):
                if "never-appear" in v:
                    self.assertNotIn(v, text)

    def test_flags_come_from_env_and_policy_files_from_data_dir(self):
        s = self.mac_manifest()["strict"]
        self.assertEqual(s["trading_flags"]["universe"], "NIFTY_TOTAL_MARKET")
        self.assertIs(s["trading_flags"]["native_context_enabled"], True)
        self.assertIs(s["trading_flags"]["live_broker_execution"], False)
        self.assertEqual(s["data_policies"]["paper_sizing_policy.json"]["summary"],
                         {"id": "PAPER_LIQUIDITY_MAX_V1", "enabled": True, "effective_from": "2026-11-20",
                          "missing_volume_fallback_quantity": 10})
        self.assertEqual(s["data_policies"]["mast_weekly/extra_symbols_requested.json"]["sha256"][:4],
                         sc.sha256_file(self.mac / "mast_weekly" / "extra_symbols_requested.json")[:4])

    def test_absent_policy_file_is_recorded_as_absent(self):
        (self.mac / "paper_sizing_policy.json").unlink()
        s = self.mac_manifest()["strict"]
        self.assertEqual(s["data_policies"]["paper_sizing_policy.json"], {"sha256": None, "present": False})

    def test_rules_path_inside_app_root_is_relative(self):
        s = self.mac_manifest()["strict"]["trading_flags"]
        self.assertEqual(s["rules_main"], "rules/native_v1_main.json")
        self.assertEqual(s["rules_challengers"], "rules/challengers")


class TestCompare(Base):
    def test_mac_and_server_profiles_match_strictly(self):
        diff = sc.compare(self.mac_manifest(), self.srv_manifest())
        self.assertEqual(diff["strict"], [])
        names = {d["key"] for d in diff["profile"]}
        self.assertTrue({"profile.access_mode", "profile.daily_learn", "profile.data_retention",
                         "profile.auth_mode", "profile.host"} <= names, names)

    def test_any_strict_difference_is_reported(self):
        a, b = self.mac_manifest(), self.srv_manifest()
        b["strict"]["rules"]["rules/core/core_paper_v1.json"] = "0" * 64
        b["strict"]["trading_flags"]["universe"] = "NIFTY500"
        keys = {d["key"] for d in sc.compare(a, b)["strict"]}
        self.assertEqual(keys, {"strict.rules.rules/core/core_paper_v1.json", "strict.trading_flags.universe"})

    def test_server_with_default_universe_differs(self):
        env = server_env(self.srv)
        env.pop("QTN_UNIVERSE")                               # the hosted default would silently trade NIFTY500
        keys = {d["key"] for d in sc.compare(self.mac_manifest(), sc.build_manifest(env=env))["strict"]}
        self.assertEqual(keys, {"strict.trading_flags.universe"})

    def test_policy_drift_differs(self):
        (self.srv / "paper_sizing_policy.json").write_text(json.dumps(dict(POLICY, missing_volume_fallback_quantity=20)))
        keys = {d["key"] for d in sc.compare(self.mac_manifest(), self.srv_manifest())["strict"]}
        self.assertEqual(keys, {"strict.data_policies.paper_sizing_policy.json.sha256",
                                "strict.data_policies.paper_sizing_policy.json.summary.missing_volume_fallback_quantity"})

    def test_missing_key_on_one_side_differs(self):
        a, b = self.mac_manifest(), self.srv_manifest()
        del b["strict"]["code"]["qtn/fees.py"]
        self.assertEqual([d["key"] for d in sc.compare(a, b)["strict"]], ["strict.code.qtn/fees.py"])

    def test_schema_mismatch_is_strict(self):
        a, b = self.mac_manifest(), self.srv_manifest()
        b["schema"] = "OTHER"
        self.assertIn("schema", {d["key"] for d in sc.compare(a, b)["strict"]})


class TestCli(Base):
    def run_cli(self, argv, env):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = sc.main(argv, env=env)
        return rc, buf.getvalue()

    def test_manifest_then_compare_exit_codes(self):
        a, b = self.tmp / "mac.json", self.tmp / "srv.json"
        rc, out = self.run_cli(["manifest", "--out", str(a)], dict(MAC_ENV, QTN_DATA_DIR=str(self.mac)))
        self.assertEqual(rc, 0, out)
        self.assertIn("59f0ef2711600e2b", out)
        rc, _ = self.run_cli(["manifest", "--out", str(b)], server_env(self.srv))
        self.assertEqual(rc, 0)
        rc, out = self.run_cli(["compare", str(a), str(b)], {})
        self.assertEqual(rc, 0, out)
        self.assertIn("SYNC OK", out)
        doc = json.loads(b.read_text())
        doc["strict"]["exit_sprint_config_hash"] = "deadbeefdeadbeef"
        b.write_text(json.dumps(doc))
        rc, out = self.run_cli(["compare", str(a), str(b)], {})
        self.assertEqual(rc, 1)
        self.assertIn("strict.exit_sprint_config_hash", out)

    def test_verify_against_expected(self):
        exp = self.tmp / "expected.json"
        self.run_cli(["manifest", "--out", str(exp)], dict(MAC_ENV, QTN_DATA_DIR=str(self.mac)))
        rc, out = self.run_cli(["verify", "--expected", str(exp)], server_env(self.srv))
        self.assertEqual(rc, 0, out)
        (self.srv / "paper_sizing_policy.json").unlink()
        rc, out = self.run_cli(["verify", "--expected", str(exp)], server_env(self.srv))
        self.assertEqual(rc, 1)
        self.assertIn("SYNC FAIL", out)

    def test_verify_missing_expected_fails_closed(self):
        rc, out = self.run_cli(["verify", "--expected", str(self.tmp / "nope.json")], server_env(self.srv))
        self.assertEqual(rc, 2)

    def test_wrong_core_hash_fails_manifest(self):
        orig = sc.EXPECTED_CORE_HASH
        sc.EXPECTED_CORE_HASH = "0000000000000000"
        try:
            rc, out = self.run_cli(["manifest", "--out", str(self.tmp / "x.json")], dict(MAC_ENV, QTN_DATA_DIR=str(self.mac)))
        finally:
            sc.EXPECTED_CORE_HASH = orig
        self.assertEqual(rc, 1)
        self.assertIn("core_modules_hash", out)


def _load_deploy(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location("deploy_sync_" + name, ROOT / "deploy" / (name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class TestWiring(unittest.TestCase):
    """native.sh synccheck, the host preflight and the container entrypoint all run the same verify."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_native_sh_has_synccheck(self):
        sh = (ROOT / "native.sh").read_text()
        self.assertIn("synccheck) synccheck", sh)
        self.assertIn("tools/sync_check.py verify", sh)

    def test_entrypoint_refuses_to_start_when_sync_differs(self):
        ep = _load_deploy("entrypoint")
        env = {"QTN_APP_ROOT": str(ROOT), "QTN_DATA_DIR": str(self.tmp)}
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw))
            return SimpleNamespace(returncode=1, stdout="SYNC FAIL: 1 strict difference(s)", stderr="")
        with mock.patch.object(ep, "problems", return_value=[]), mock.patch.dict(os.environ, env), \
                mock.patch.object(ep.os, "execvp") as ex:
            self.assertEqual(ep.main(["supervisord"], run=run), 78)
            ex.assert_not_called()
        cmd = calls[0][0]
        self.assertEqual(cmd[2:4], [str(ROOT / "tools" / "sync_check.py"), "verify"])
        self.assertEqual(cmd[cmd.index("--expected") + 1], str(ROOT / "deploy" / "release_manifest.json"))
        self.assertEqual(cmd[cmd.index("--out") + 1], str(self.tmp / "sync_check" / "manifest_latest.json"))

    def test_entrypoint_starts_when_sync_ok(self):
        ep = _load_deploy("entrypoint")
        env = {"QTN_APP_ROOT": str(ROOT), "QTN_DATA_DIR": str(self.tmp)}
        ok = lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="SYNC OK", stderr="")  # noqa: E731
        with mock.patch.object(ep, "problems", return_value=[]), mock.patch.dict(os.environ, env), \
                mock.patch.object(ep.os, "execvp") as ex:
            ep.main(["supervisord", "-n"], run=ok)
            ex.assert_called_once_with("supervisord", ["supervisord", "-n"])

    def test_entrypoint_never_runs_sync_before_basic_checks_pass(self):
        ep = _load_deploy("entrypoint")
        with mock.patch.object(ep, "problems", return_value=["bad"]), \
                mock.patch.object(ep, "sync_problems", side_effect=AssertionError("must not run")):
            self.assertEqual(ep.main([]), 78)

    def test_host_preflight_uses_container_env_and_app_env(self):
        pf = _load_deploy("preflight")
        repo = self.tmp / "repo"
        (repo / "deploy").mkdir(parents=True)
        (repo / "Dockerfile").write_text((ROOT / "Dockerfile").read_text())
        self.assertEqual(pf.sync_problems(self.tmp, repo, run=None)[0][:8], "missing:")
        (repo / "deploy" / "app.env").write_text("QTN_UNIVERSE=NIFTY_TOTAL_MARKET\n")
        seen = {}

        def run(cmd, **kw):
            seen.update(cmd=cmd, env=kw["env"])
            return SimpleNamespace(returncode=1, stdout="{}", stderr="SYNC FAIL")
        probs = pf.sync_problems(self.tmp, repo, run=run)
        self.assertTrue(probs and "differs" in probs[0])
        self.assertEqual(seen["env"]["QTN_DATA_DIR"], str(self.tmp / "data"))
        self.assertEqual(seen["env"]["QTN_AUTH_MODE"], "analytics")           # from the Dockerfile ENV block
        self.assertIn(str(repo / "deploy" / "app.env"), seen["cmd"])
        ok = lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="{}", stderr="SYNC OK")  # noqa: E731
        self.assertEqual(pf.sync_problems(self.tmp, repo, run=ok), [])

    def test_server_template_trading_flags_equal_the_release_manifest(self):
        """deploy/app.env.example + the Dockerfile ENV produce exactly the Mac's trading flags (no silent NIFTY500)."""
        pf = _load_deploy("preflight")
        from qtn.config import _load_dotenv
        env = {"HOME": "/nonexistent-home"}
        env.update(pf.container_env(ROOT))
        env["QTN_DATA_DIR"] = str(self.tmp)
        env.update(_load_dotenv(ROOT / "deploy" / "app.env.example"))
        srv = sc.build_manifest(env=env)
        exp = json.loads(sc.RELEASE_MANIFEST.read_text())
        self.assertEqual(srv["strict"]["trading_flags"], exp["strict"]["trading_flags"])
        self.assertEqual(srv["profile"]["access_mode"], "PASSCODE_V1")
        self.assertEqual(srv["profile"]["auth_mode"], "analytics")


class TestCommittedReleaseManifest(unittest.TestCase):
    """The manifest committed with the release must describe THIS tree's code and rules (Mac data/env at build time)."""

    def test_committed_manifest_matches_tree(self):
        exp = json.loads(sc.RELEASE_MANIFEST.read_text())
        here = sc.build_manifest(env={"HOME": "/nonexistent-home"})
        for k in ("rules", "core_modules_hash", "exit_sprint_config_hash", "mast_config_hash"):
            self.assertEqual(exp["strict"][k], here["strict"][k], k)
        self.assertEqual(exp["strict"]["core_modules_hash"], "59f0ef2711600e2b")
        self.assertEqual(exp["strict"]["exit_sprint_config_hash"], "baacd3b0b5c26607")

    def test_committed_manifest_code_and_runtime(self):
        exp = json.loads(sc.RELEASE_MANIFEST.read_text())
        if "runtime" not in exp["strict"]:
            # PY314_RUNTIME_V1: the reference is regenerated only with the Mac's python.org 3.14 (owner install
            # pending, 25 Nov). Until then the Mac synccheck and the container entrypoint report SYNC FAIL.
            self.skipTest("deploy/release_manifest.json predates PY314_RUNTIME_V1; regenerate it under Python 3.14")
        here = sc.build_manifest(env={"HOME": "/nonexistent-home"})
        self.assertEqual(exp["strict"]["code"], here["strict"]["code"])
        self.assertEqual(exp["strict"]["runtime"]["python"], "3.14")


class TestCliSubprocess(unittest.TestCase):
    def test_runs_as_a_script(self):
        r = subprocess.run([sys.executable, "-B", str(ROOT / "tools" / "sync_check.py"), "--help"],
                           capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("manifest", r.stdout)


if __name__ == "__main__":
    unittest.main()
