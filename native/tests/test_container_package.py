"""NATIVE-CONTAINER-V1 (19 Nov 2026): Native-only PAPER container package. Offline; no Docker needed.

Covers Astra's deployment review: one data root shared by Native and MAST (sizing policy), MAST supervised beside
Native, tools/ shipped, analytics token as a read-only secret file, no published app port, hung-process recovery,
consistent backups. A real image build/run rehearsal still requires Docker on the VM (deploy/README.md).
"""
import configparser
import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
IST = timezone(timedelta(hours=5, minutes=30))


def load(name):
    spec = importlib.util.spec_from_file_location("deploy_" + name, ROOT / "deploy" / (name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def dockerfile_env():
    env, text = {}, (ROOT / "Dockerfile").read_text()
    block = text.split("ENV ", 1)[1].split("\n\n", 1)[0].replace("\\\n", " ")
    for tok in block.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            env[k] = v
    return env, text


class PackageShape(unittest.TestCase):
    def test_dockerfile_paths_tools_and_auth(self):
        env, text = dockerfile_env()
        self.assertEqual(env["QTN_APP_ROOT"], "/app")
        self.assertEqual(env["QTN_DATA_DIR"], "/app/data")
        self.assertEqual(env["QTN_AUTH_MODE"], "analytics")
        self.assertEqual(env["QTN_ANALYTICS_TOKEN_FILE"], "/run/secrets/upstox_analytics_token")
        self.assertNotIn("QTN_TOKEN_FILE", env)
        for d in ("qtn", "web", "rules", "tools", "deploy"):
            self.assertIn("COPY %s ./%s" % (d, d), text)
        self.assertNotIn("COPY .env", text)
        self.assertIn("USER qtn", text)

    def test_supervisor_runs_native_mast_and_controller_once_each(self):
        cp = configparser.RawConfigParser()
        cp.read(ROOT / "deploy" / "supervisord.conf")
        progs = {s.split(":", 1)[1]: dict(cp[s]) for s in cp.sections() if s.startswith("program:")}
        self.assertEqual(set(progs), {"native", "mast", "controller", "nightly"})
        self.assertEqual(progs["nightly"]["autostart"], "true")             # HOSTED-NATIVE-V1 learn/prune/backup loop
        self.assertIn("deploy/nightly_loop.py", progs["nightly"]["command"])
        self.assertEqual(progs["native"]["autostart"], "false")       # session clock is the single starter
        self.assertEqual(progs["mast"]["autostart"], "false")
        self.assertEqual(progs["native"]["command"], "python -B -m qtn serve")
        self.assertIn("deploy/mast_entry.py", progs["mast"]["command"])
        for p in ("native", "mast"):
            self.assertEqual(progs[p]["stopsignal"], "TERM")
            self.assertEqual(progs[p]["stopasgroup"], "true")
            self.assertTrue(0 < int(progs[p]["startretries"]) <= 10)
            self.assertNotIn("numprocs", progs[p])
        self.assertIn("qtn.mast_weekly", (ROOT / "deploy" / "mast_entry.py").read_text())

    def test_compose_publishes_only_caddy_and_reads_secrets_from_env_file(self):
        # HOSTED-NATIVE-V1: Caddy (automatic HTTPS) replaces nginx + htpasswd; the app gate is PASSCODE_V1.
        text = (ROOT / "docker-compose.yml").read_text()
        app = text.split("  caddy:")[0]
        self.assertNotIn("ports:", app)
        self.assertIn('ports: ["80:80", "443:443"]', text)
        self.assertIn("deploy/secrets.env", app)                                 # owner-filled, chmod 600, gitignored
        self.assertIn("deploy/app.env", app)
        self.assertIn("/app/data", app)
        self.assertNotIn("env_file: .env", text)
        self.assertNotIn("replicas", text)
        self.assertNotIn("nginx", text)
        self.assertIn("/srv/quanttrade/backup:/backup", app)                     # real backup mount (R2)
        caddy = (ROOT / "deploy" / "Caddyfile").read_text()
        self.assertIn("reverse_proxy quanttrade-next:8788", caddy)
        self.assertIn("{$QTN_DOMAIN}", caddy)
        self.assertNotIn("basicauth", caddy)
        self.assertIn("max_size", caddy)
        for k in ("QTN_ACCESS=PASSCODE_V1", "QTN_UI_FOCUS=CORE_FOCUS_V1", "QTN_DAILY_LEARN=DAILY_LEARN_V1",
                  "QTN_DATA_RETENTION=DATA_RETENTION_V1"):
            self.assertIn(k, (ROOT / "deploy" / "app.env.example").read_text())
        sec = (ROOT / "deploy" / "secrets.env.example").read_text()
        for k in ("UPSTOX_ANALYTICS_TOKEN=", "QTN_ACCESS_PASSCODE=", "QTN_OWNER_PASSCODE=", "QTN_SESSION_SECRET="):
            self.assertIn(k, sec)
        self.assertIn("deploy/secrets.env", (ROOT / ".gitignore").read_text().split())

    def test_dockerignore_keeps_secrets_and_data_out(self):
        ign = (ROOT / ".dockerignore").read_text().split()
        for p in (".env", "data/", "*.sqlite3*", "deploy/app.env", "deploy/secrets.env"):
            self.assertIn(p, ign)


class SharedSizingPolicy(unittest.TestCase):
    """The defect Astra flagged: Native reads cfg.data_dir, MAST/sizer read QTN_APP_ROOT/data."""
    def test_container_env_makes_native_and_mast_read_the_same_policy_file(self):
        from qtn import paper_quantity as pq
        from qtn.config import Config
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "app"
            (app / "qtn").mkdir(parents=True)
            (app / "data").mkdir()
            pol = dict(id=pq.ID, enabled=True, effective_from="2026-11-20", cash_limit=None)
            (app / "data" / "paper_sizing_policy.json").write_text(json.dumps(pol))
            env = {"QTN_APP_ROOT": str(app), "QTN_DATA_DIR": str(app / "data"), "HOME": td}
            now = datetime(2026, 11, 20, 9, 30, tzinfo=IST)
            with patch.dict(os.environ, env):
                native = pq.load_policy(now, Config(env).data_dir)      # qtn/app.py / desk path
                mast = pq.load_policy(now)                               # qtn/mast_weekly.py path
            self.assertEqual(native, mast)
            self.assertIsNone(native.get("error"))

    def test_without_app_root_an_app_dir_cannot_resolve_and_sizing_would_block(self):
        from qtn import paper_quantity as pq
        with patch.dict(os.environ, {"QTN_APP_ROOT": ""}), \
                patch.object(pq, "__file__", "/app/qtn/paper_quantity.py"):
            p = pq.load_policy(datetime(2026, 11, 20, 9, 30, tzinfo=IST))
        self.assertIn("error", p)                                        # UNKNOWN -> entries blocked, never fallback


class Entrypoint(unittest.TestCase):
    def setUp(self):
        self.ep = load("entrypoint")

    def env(self, **kw):
        e = {"QTN_APP_ROOT": "/app", "QTN_DATA_DIR": "/app/data", "QTN_AUTH_MODE": "analytics",
             "QTN_ANALYTICS_TOKEN_FILE": "/run/secrets/t", "QTN_ACCESS": "PASSCODE_V1",
             "QTN_ACCESS_PASSCODE": "viewer-code-1", "QTN_OWNER_PASSCODE": "owner-code-22"}
        e.update(kw)
        return e

    def probs(self, env, files=("/app/qtn/__init__.py", "/run/secrets/t"), size=10):
        return self.ep.problems(env, exists=lambda p: p in files, readable=lambda p: True,
                                writable=lambda p: True, size=lambda p: size)

    def test_good_config_passes(self):
        self.assertEqual(self.probs(self.env()), [])

    def test_refuses_oauth_override(self):
        self.assertTrue(any("analytics" in p for p in self.probs(self.env(QTN_AUTH_MODE="oauth"))))

    def test_refuses_split_data_dir(self):
        self.assertTrue(any("QTN_DATA_DIR" in p for p in self.probs(self.env(QTN_DATA_DIR="/data"))))

    def test_token_from_environment_variable_is_enough(self):
        self.assertEqual(self.probs(self.env(UPSTOX_ANALYTICS_TOKEN="tok"), files=("/app/qtn/__init__.py",)), [])

    def test_refuses_without_passcode_gate_or_with_weak_codes(self):
        self.assertTrue(any("QTN_ACCESS" in p for p in self.probs(self.env(QTN_ACCESS="OFF"))))
        self.assertTrue(any("8 characters" in p for p in self.probs(self.env(QTN_ACCESS_PASSCODE="short"))))
        self.assertTrue(any("differ" in p for p in self.probs(self.env(QTN_OWNER_PASSCODE="viewer-code-1"))))

    def test_problems_never_contain_secret_values(self):
        e = self.env(QTN_ACCESS_PASSCODE="leak-me-1", QTN_OWNER_PASSCODE="leak-me-1", UPSTOX_ANALYTICS_TOKEN="tok-xyz")
        self.assertNotIn("leak-me-1", " ".join(self.probs(e)))
        self.assertNotIn("tok-xyz", " ".join(self.probs(e)))

    def test_refuses_missing_or_empty_token(self):
        self.assertTrue(self.probs(self.env(), files=("/app/qtn/__init__.py",)))
        self.assertTrue(self.probs(self.env(), size=0))

    def test_refuses_live_flags(self):
        self.assertTrue(any("PAPER only" in p for p in self.probs(self.env(QTN_BROKER_ORDERS="1"))))


class MastEntry(unittest.TestCase):
    def setUp(self):
        self.m = load("mast_entry")
        self.now = datetime(2026, 11, 20, 9, 30, tzinfo=IST)

    def fake(self, health, recv_age=10, status="OK"):
        urls = []

        def get(url, timeout=5.0):
            urls.append(url)
            if url.endswith("/api/health"):
                return health
            recv = (self.now - timedelta(seconds=recv_age)).isoformat()
            return {"quotes": {"RELIANCE": {"status": status, "ltp": 1300.0, "recv": recv}}}
        return get, urls

    def test_ready_needs_health_bootstrap_and_fresh_quote(self):
        ok_h = {"ok": True, "bootstrap": {"stage": "ready"}, "live_broker_execution": False}
        get, urls = self.fake(ok_h)
        self.assertTrue(self.m.native_ready(now=self.now, get=get)[0])
        self.assertIn("symbols=RELIANCE%2CHDFCBANK%2CINFY", urls[-1])
        self.assertFalse(self.m.native_ready(now=self.now, get=self.fake(ok_h, recv_age=600)[0])[0])
        self.assertFalse(self.m.native_ready(now=self.now, get=self.fake(dict(ok_h, live_broker_execution=True))[0])[0])
        self.assertFalse(self.m.native_ready(now=self.now, get=self.fake(dict(ok_h, bootstrap={"stage": "warming"}))[0])[0])

    def test_wait_ready_gives_up_at_deadline(self):
        t = [0.0]
        ok = self.m.wait_ready(check=lambda: (False, "x"), deadline_s=30, poll_s=10,
                               clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
        self.assertFalse(ok)


FRI = datetime(2026, 11, 20, 11, 0, tzinfo=IST)              # Friday


class Proc:
    def __init__(self, rc=0):
        self.returncode = rc


class WatchdogRecovery(unittest.TestCase):
    """Astra R1: persisted daily budget, verified outcomes, storms, MAST, unsafe state."""
    def setUp(self):
        self.w = load("watchdog")
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name) / "ops" / "controller_state.json"
        self.cal = SimpleNamespace(is_session_day=lambda d: d.weekday() < 5)

    def tearDown(self):
        self.td.cleanup()

    def ticking(self, start=FRI):
        """A clock shared across recreations that advances one 30 s poll per step."""
        t = [start - timedelta(seconds=30)]

        def now():
            t[0] += timedelta(seconds=30)
            return t[0]
        return now

    def make(self, healthy=False, restart=None, at=FRI, status=None, notes=None, notify=None, stop=None, hb=None):
        notes = notes if notes is not None else []
        clock = at if callable(at) else (lambda: at)
        return self.w.Watchdog(check=lambda: healthy, restart=restart or (lambda: Proc(0)), clock=clock,
                               notify=notify or (lambda k, now, **d: notes.append(k)), state_path=self.state,
                               status=status, calendar=self.cal, stop=stop or (lambda: Proc(0)),
                               heartbeat_age=hb or (lambda now: None))

    def drive(self, wd, n):
        return [wd.step() for _ in range(n)]

    def test_budget_persists_across_watchdog_and_container_recreation(self):
        calls, clock = [], self.ticking()
        for _ in range(3):                                   # three recreations on the same IST day (~1 h)
            self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), at=clock), self.w.FAILS_TO_RESTART * 20)
        self.assertEqual(len(calls), self.w.MAX_RESTARTS)
        self.assertEqual(json.loads(self.state.read_text())["watchdog"]["attempts"], self.w.MAX_RESTARTS)

    def test_new_ist_day_gets_a_new_budget(self):
        calls = []
        self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), at=self.ticking()), self.w.FAILS_TO_RESTART * 20)
        self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), at=self.ticking(FRI + timedelta(days=3))),
                   self.w.FAILS_TO_RESTART * 20)              # Monday
        self.assertEqual(len(calls), 2 * self.w.MAX_RESTARTS)

    def test_failed_and_timed_out_restarts_are_reported_and_consume_budget(self):
        notes, clock = [], self.ticking()
        out = self.drive(self.make(restart=lambda: Proc(1), notes=notes, at=clock), self.w.FAILS_TO_RESTART)
        self.assertEqual(out[-1], "RESTART_FAILED")
        import subprocess as sp

        def boom():
            raise sp.TimeoutExpired("supervisorctl", 120)
        out = self.drive(self.make(restart=boom, notes=notes, at=clock), self.w.FAILS_TO_RESTART)
        self.assertEqual(out[-1], "RESTART_FAILED")
        self.assertNotIn("NATIVE_RESTART_REQUESTED", notes)
        self.assertEqual(json.loads(self.state.read_text())["watchdog"]["attempts"], 2)

    def test_recovery_reported_only_after_a_later_healthy_poll(self):
        notes, health = [], [False]
        wd = self.w.Watchdog(check=lambda: health[0], restart=lambda: Proc(0), clock=lambda: FRI,
                             notify=lambda k, now, **d: notes.append(k), state_path=self.state, calendar=self.cal)
        self.assertEqual(self.drive(wd, self.w.FAILS_TO_RESTART)[-1], "RESTART_REQUESTED")
        self.assertNotIn("NATIVE_RECOVERED", notes)
        health[0] = True
        self.assertEqual(wd.step(), "OK")
        self.assertIn("NATIVE_RECOVERED", notes)

    def test_corrupt_or_unwritable_state_blocks_restart(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_text("{not json")
        calls, notes = [], []
        out = self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), notes=notes), self.w.FAILS_TO_RESTART)
        self.assertEqual((out[-1], calls), ("BLOCKED", []))
        self.assertIn("WATCHDOG_STATE_UNREADABLE", notes)
        self.state.write_text("{}")
        os.chmod(self.state.parent, 0o500)
        try:
            out = self.drive(self.make(restart=lambda: calls.append(1) or Proc(0)), self.w.FAILS_TO_RESTART)
        finally:
            os.chmod(self.state.parent, 0o700)
        self.assertEqual((out[-1], calls), ("BLOCKED", []))

    def test_alert_sink_failure_does_not_stop_the_loop(self):
        def bad(*a, **k):
            raise OSError("disk full")
        out = self.drive(self.make(notify=bad), self.w.FAILS_TO_RESTART)
        self.assertEqual(out[-1], "RESTART_REQUESTED")

    def test_health_restart_honours_the_shared_retry_deadline(self):
        """Astra r3 S2: failures are still reported during backoff, but nothing acts before next_at."""
        calls, clock = [], self.ticking()
        wd = self.make(restart=lambda: calls.append(wd.clock_now) or Proc(0), at=lambda: setattr(wd, "clock_now", clock()) or wd.clock_now)
        out = self.drive(wd, 60)
        self.assertIn("RETRY_BACKOFF", out)
        self.assertEqual(len(calls), self.w.MAX_RESTARTS)
        gaps = [(b - a).total_seconds() for a, b in zip(calls, calls[1:])]
        ops = load("opsstate")
        self.assertGreaterEqual(gaps[0], ops.RETRY_BACKOFF_S[0])
        self.assertGreaterEqual(gaps[1], ops.RETRY_BACKOFF_S[1])

    def test_clock_retry_deadline_also_delays_the_watchdog(self):
        self.seed()
        st = json.loads(self.state.read_text())
        st["watchdog"]["attempts"], st["watchdog"]["next_at"] = 1, (FRI + timedelta(minutes=10)).isoformat()
        self.state.write_text(json.dumps(st))
        calls, clock = [], self.ticking()
        out = self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), at=clock), 19)   # until 11:09
        self.assertEqual(calls, [])
        self.assertEqual(out[-1], "RETRY_BACKOFF")
        self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), at=clock), self.w.FAILS_TO_RESTART)
        self.assertEqual(len(calls), 1)                  # recreated: a fresh 6-poll streak, now past 11:10

    def seed(self, **clock):
        """Write a complete, valid state file for FRI (the schema rejects partial records)."""
        ops = load("opsstate")
        st = {}
        ops.watchdog_day(st, "2026-11-20")
        ops.clock_day(st, "2026-11-20").update(clock)
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(st))

    def test_accepted_clock_starts_are_not_a_storm_but_unaccepted_ones_are(self):
        pid = [100]

        def status():
            pid[0] += 1
            return {"native": {"state": "RUNNING", "pid": pid[0]}, "mast": {"state": "RUNNING", "pid": 7}}
        self.seed(planned_starts={"native": 20})
        self.assertNotIn("STORM_STOPPED", self.drive(self.make(healthy=True, status=status), 15))
        self.state.unlink()
        pid[0] = 100
        self.seed(planned_starts={})                      # same pid churn, nothing accepted -> storm
        out = self.drive(self.make(healthy=True, status=status), 15)
        self.assertTrue(any(o.startswith("STORM") for o in out), out)
        self.assertNotIn("STORM_STOPPED", out)            # this status never shows a stop: not confirmed

    def test_damaged_state_blocks_restart_and_is_left_untouched(self):
        ops = load("opsstate")
        good = {}
        ops.watchdog_day(good, "2026-11-20")
        cases = {
            "negative counter": dict(attempts=-5), "bool counter": dict(attempts=True), "string counter": dict(attempts="0"),
            "null counter": dict(attempts=None), "bad day": dict(day="2026-13-40"), "day not a date": dict(day=20261120),
            "starts wrong type": dict(starts=[]), "negative start count": dict(starts={"native": -1}),
            "pid zero": dict(last_pid={"native": 0}), "storm flag string": dict(storm_hold="no"), "shutdown unknown value": dict(shutdown="maybe"),
            "alerted not list": dict(alerted="x"), "next_at naive": dict(next_at="2026-11-20T11:00:00"),
        }
        for name, patch_ in list(cases.items()) + [("missing field", None), ("section wrong type", "list"),
                                                     ("unknown section", "extra")]:
            with self.subTest(name):
                doc = json.loads(json.dumps(good))
                if patch_ is None:
                    del doc["watchdog"]["attempts"]
                elif patch_ == "list":
                    doc["watchdog"] = []
                elif patch_ == "extra":
                    doc["mystery"] = {}
                else:
                    doc["watchdog"].update(patch_)
                self.state.parent.mkdir(parents=True, exist_ok=True)
                raw = json.dumps(doc)
                self.state.write_text(raw)
                calls, notes = [], []
                out = self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), notes=notes),
                                 self.w.FAILS_TO_RESTART * 4)
                self.assertEqual(calls, [])
                self.assertIn("BLOCKED", out)
                self.assertIn("WATCHDOG_STATE_UNREADABLE", notes)
                self.assertEqual(self.state.read_text(), raw)       # never silently reset

    def test_validated_prior_day_record_resets_for_a_new_day(self):
        self.seed()
        st = json.loads(self.state.read_text())
        st["watchdog"]["attempts"] = 3
        self.state.write_text(json.dumps(st))
        calls = []
        self.drive(self.make(restart=lambda: calls.append(1) or Proc(0), at=FRI + timedelta(days=3)),
                   self.w.FAILS_TO_RESTART)
        self.assertEqual(len(calls), 1)

    def test_mast_fatal_and_stale_heartbeat_alert_once(self):
        notes = []
        st = lambda: {"native": {"state": "RUNNING", "pid": 1}, "mast": {"state": "FATAL", "pid": None}}
        self.drive(self.make(healthy=True, status=st, notes=notes), 5)
        self.assertEqual(notes.count("MAST_NOT_RUNNING"), 1)
        st2 = lambda: {"native": {"state": "RUNNING", "pid": 1}, "mast": {"state": "RUNNING", "pid": 2}}
        self.drive(self.make(healthy=True, status=st2, notes=notes, hb=lambda now: 3600), 3)
        self.assertEqual(notes.count("MAST_HEARTBEAT_STALE"), 1)

    def test_weekend_and_holiday_are_idle(self):
        self.assertEqual(set(self.drive(self.make(at=FRI + timedelta(days=1)), 10)), {"IDLE"})
        self.cal = SimpleNamespace(is_session_day=lambda d: False)
        self.assertEqual(set(self.drive(self.make(), 10)), {"IDLE"})


class StormShutdown(unittest.TestCase):
    """Astra r3 S1: a crash storm holds the day's starts AND drives a verified, bounded, resumable shutdown."""
    def setUp(self):
        self.w, self.ops = load("watchdog"), load("opsstate")
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name) / "ops" / "controller_state.json"
        self.notes, self.t = [], [FRI]

    def tearDown(self):
        self.td.cleanup()

    def make(self, sup, stop=None):
        return self.w.Watchdog(check=lambda: True, restart=lambda: sup("restart", "native"), clock=lambda: self.t[0],
                               notify=lambda k, now, **d: self.notes.append(k), state_path=self.state,
                               status=sup.status, calendar=weekday_cal(),
                               stop=stop or (lambda: sup("stop", "mast", "native")), heartbeat_age=lambda now: None)

    def storm(self, sup, wd):
        out = []
        for _ in range(self.w.STORM_LIMIT + 2):
            if sup.state["native"] == "RUNNING":
                sup.pids["native"] = sup._new()               # Supervisor autorestart after RUNNING
            out.append(wd.step())
            if out[-1].startswith("STORM"):
                break
            self.t[0] += timedelta(seconds=30)
        return out

    def wd_state(self):
        return json.loads(self.state.read_text())["watchdog"]

    def test_successful_stop_is_confirmed_from_the_process_table(self):
        sup = FakeSup(running=("native", "mast"))
        out = self.storm(sup, self.make(sup))
        self.assertEqual(out[-1], "STORM_STOPPED")
        w = self.wd_state()
        self.assertEqual((w["storm_hold"], w["shutdown"]), (True, "stopped"))
        self.assertIn("STORM_STOPPED", self.notes)

    def test_nonzero_or_timed_out_stop_is_failed_never_stopped(self):
        import subprocess as sp

        def timeout():
            raise sp.TimeoutExpired("supervisorctl", 180)
        for name, stop in (("nonzero", None), ("timeout", timeout)):
            with self.subTest(name):
                if self.state.exists():
                    self.state.unlink()
                self.notes.clear()
                sup = FakeSup(running=("native", "mast"), fail={("stop", "mast", "native"): 1})
                out = self.storm(sup, self.make(sup, stop=stop))
                self.assertEqual(out[-1], "STORM_STOP_FAILED")
                self.assertNotIn("STORM_STOPPED", self.notes)
                w = self.wd_state()
                self.assertEqual((w["storm_hold"], w["shutdown"]), (True, "failed"))
                self.assertEqual(sup.state, {"native": "RUNNING", "mast": "RUNNING"})

    def test_partial_stop_then_resumed_by_a_new_controller_after_backoff(self):
        sup = FakeSup(running=("native", "mast"))
        partial = lambda: (sup("stop", "mast"), Proc(1))[1]  # mast stops, native does not
        self.assertEqual(self.storm(sup, self.make(sup, stop=partial))[-1], "STORM_STOP_FAILED")
        self.assertEqual(sup.state, {"native": "RUNNING", "mast": "STOPPED"})
        n = len(sup.calls)
        self.t[0] += timedelta(seconds=30)
        self.assertEqual(self.make(sup).step(), "STORM_STOP_BACKOFF")      # recreated, deadline not reached
        self.assertEqual(len(sup.calls), n)
        self.t[0] += timedelta(minutes=10)
        self.assertEqual(self.make(sup).step(), "STORM_STOPPED")          # recreated again: resumes and confirms
        self.assertEqual(sup.state, {"native": "STOPPED", "mast": "STOPPED"})
        self.assertEqual(self.wd_state()["shutdown"], "stopped")

    def test_unknown_status_after_stop_is_not_stopped(self):
        sup = FakeSup(running=("native", "mast"))
        calls = [0]

        def status():
            calls[0] += 1
            return sup.status() if sup.state["native"] == "RUNNING" else None
        wd = self.w.Watchdog(check=lambda: True, clock=lambda: self.t[0], notify=lambda k, now, **d: self.notes.append(k),
                             state_path=self.state, status=status, calendar=weekday_cal(),
                             stop=lambda: sup("stop", "mast", "native"), heartbeat_age=lambda now: None)
        out = self.storm(sup, wd)
        self.assertEqual(out[-1], "STORM_STOP_FAILED")
        self.assertNotEqual(self.wd_state()["shutdown"], "stopped")

    def test_exhausted_stop_attempts_report_exposed_not_stopped_and_never_start(self):
        sup = FakeSup(running=("native", "mast"), fail={("stop", "mast", "native"): 1})
        self.storm(sup, self.make(sup))
        out = []
        for _ in range(240):                                  # 2 hours of polls, recreated every 10
            self.t[0] += timedelta(seconds=30)
            out.append(self.make(sup).step())
        stops = sup.calls.count(("stop", "mast", "native"))
        self.assertEqual(stops, self.w.MAX_STORM_STOP_ATTEMPTS)
        self.assertEqual(out[-1], "STORM_EXPOSED")
        self.assertEqual(self.notes.count("STORM_STOP_EXPOSED"), 1)
        self.assertNotIn("STORM_STOPPED", self.notes)
        self.assertEqual(self.wd_state()["shutdown"], "exposed")
        self.assertEqual(sup.starts(), [])
        clock = load("session_clock").SessionClock(clock=lambda: self.t[0], health=lambda: None, status=sup.status,
                                                   sup=sup, eod=lambda d: Proc(0), calendar=weekday_cal(),
                                                   notify=lambda *a, **k: None, state_path=self.state)
        self.assertEqual(clock.step(), "HELD_STORM")

    def test_hold_is_persisted_before_the_stop_command_runs(self):
        sup = FakeSup(running=("native", "mast"))
        seen = []

        def stop():
            seen.append(json.loads(self.state.read_text())["watchdog"]["storm_hold"])
            return sup("stop", "mast", "native")
        self.storm(sup, self.make(sup, stop=stop))
        self.assertEqual(seen, [True])


class StormStateWriteFailure(unittest.TestCase):
    """Astra r4 W1: hold and attempt must be DURABLE before any storm stop; bookkeeping failure reported apart."""
    def setUp(self):
        self.w, self.ops = load("watchdog"), load("opsstate")
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name) / "ops" / "controller_state.json"
        self.notes = []

    def tearDown(self):
        os.chmod(self.state.parent, 0o700) if self.state.parent.exists() else None
        self.td.cleanup()

    def seed(self, **fields):
        st = {}
        self.ops.watchdog_day(st, "2026-11-20").update(fields)
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(st))

    def make(self, sup, stop=None):
        return self.w.Watchdog(check=lambda: True, clock=lambda: FRI, notify=lambda k, now, **d: self.notes.append(k),
                               state_path=self.state, status=sup.status, calendar=weekday_cal(),
                               stop=stop or (lambda: sup("stop", "mast", "native")), heartbeat_age=lambda now: None)

    def failures(self):
        """Disk full (save raises) and permission denied (read-only state dir)."""
        disk_full = lambda: patch.object(self.w.ops, "save_state", side_effect=OSError(28, "No space left on device"))

        class ReadOnly:
            def __enter__(s):
                os.chmod(self.state.parent, 0o500)

            def __exit__(s, *a):
                os.chmod(self.state.parent, 0o700)
        return (("disk_full", disk_full), ("permission_denied", ReadOnly))

    def test_pending_shutdown_sends_no_stop_while_state_cannot_be_saved_across_recreation(self):
        for name, failing in self.failures():
            with self.subTest(name):
                self.notes.clear()
                self.seed(storm_hold=True, shutdown="pending")
                raw = self.state.read_text()
                sup = FakeSup(running=("native", "mast"), fail={("stop", "mast", "native"): 1})
                with failing():
                    out = [self.make(sup).step() for _ in range(self.w.MAX_STORM_STOP_ATTEMPTS + 2)]
                self.assertEqual(sup.calls, [])
                self.assertEqual(set(out), {"STORM_STATE_BLOCKED"})
                self.assertIn("STORM_SHUTDOWN_NOT_DURABLE", self.notes)
                self.assertEqual(self.state.read_text(), raw)
                out = self.make(sup).step()                          # storage recovers: normal bounded path resumes
                self.assertEqual(out, "STORM_STOP_FAILED")
                self.assertEqual(json.loads(self.state.read_text())["watchdog"]["shutdown_attempts"], 1)

    def test_new_storm_sends_no_stop_until_the_hold_is_durable(self):
        for name, failing in self.failures():
            with self.subTest(name):
                self.notes.clear()
                self.seed(starts={"native": self.w.STORM_LIMIT}, last_pid={"native": 1})
                sup = FakeSup(running=("native", "mast"))
                sup.pids["native"] = 2                                # one more unplanned start crosses the limit
                with failing():
                    self.assertEqual(self.make(sup).step(), "STORM_STATE_BLOCKED")
                self.assertEqual(sup.calls, [])
                self.assertFalse(json.loads(self.state.read_text())["watchdog"]["storm_hold"])   # truthfully not held
                sup.pids["native"] = 3
                self.assertEqual(self.make(sup).step(), "STORM_STOPPED")                       # storage back
                w = json.loads(self.state.read_text())["watchdog"]
                self.assertEqual((w["storm_hold"], w["shutdown"], w["shutdown_attempts"]), (True, "stopped", 1))

    def test_post_command_save_failure_is_reported_apart_from_the_observed_stop(self):
        self.seed(storm_hold=True, shutdown="pending")
        sup = FakeSup(running=("native", "mast"))
        real, n = self.w.ops.save_state, [0]

        def second_save_fails(doc, path=None):
            n[0] += 1
            if n[0] > 1:
                raise OSError(28, "No space left on device")
            return real(doc, path)
        with patch.object(self.w.ops, "save_state", side_effect=second_save_fails):
            out = self.make(sup).step()
        self.assertEqual(out, "STORM_STOPPED_UNRECORDED")
        self.assertEqual(sup.state, {"native": "STOPPED", "mast": "STOPPED"})      # physical fact
        self.assertIn("STORM_STATE_UNRECORDED", self.notes)                         # bookkeeping fact
        w = json.loads(self.state.read_text())["watchdog"]
        self.assertEqual((w["shutdown_attempts"], w["shutdown"]), (1, "pending"))   # durable attempt, outcome unsaved
        self.assertEqual(self.make(sup).step(), "STORM_STOPPED")                    # next poll records it


class FakeSup:
    """Supervisor double. Accepted start/restart -> RUNNING with a new pid; accepted stop -> STOPPED.
    fail: {(verb, name): returncode} for rejected commands (state unchanged)."""
    def __init__(self, running=(), states=None, fail=None):
        self.state = {n: ("RUNNING" if n in running else "STOPPED") for n in ("native", "mast")}
        self.state.update(states or {})
        self.fail, self.calls, self.pid = dict(fail or {}), [], 100
        self.pids = {n: (self._new() if s == "RUNNING" else None) for n, s in self.state.items()}

    def _new(self):
        self.pid += 1
        return self.pid

    def __call__(self, *args, timeout=120):
        self.calls.append(args)
        verb, names = args[0], args[1:]
        rc = self.fail.get(args, 0)
        if rc == 0:
            for n in names:
                self.state[n] = "STOPPED" if verb == "stop" else "RUNNING"
                self.pids[n] = None if verb == "stop" else self._new()
        return Proc(rc)

    def status(self):
        return {n: {"state": s, "pid": self.pids[n]} for n, s in self.state.items()}

    def starts(self):
        return [c for c in self.calls if c[0] in ("start", "restart")]


def weekday_cal(holidays=()):
    return SimpleNamespace(is_session_day=lambda d: d.weekday() < 5 and d.isoformat() not in holidays, missing=False)


class SessionLifecycle(unittest.TestCase):
    """Astra R4 + r2 C1/C2: rollover, idempotent and verified close, bounded retries, persisted holds."""
    def setUp(self):
        self.sc, self.ops = load("session_clock"), load("opsstate")
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name) / "ops" / "controller_state.json"
        self.notes = []

    def tearDown(self):
        self.td.cleanup()

    def clock(self, at, sup, health=None, holidays=(), eods=None, cal=None):
        at = at if callable(at) else (lambda a=at: a)
        return self.sc.SessionClock(clock=at, health=lambda: health, status=sup.status, sup=sup,
                                    eod=lambda day: (eods.append(day) if eods is not None else None) or Proc(0),
                                    calendar=cal or weekday_cal(holidays),
                                    notify=lambda k, now, **d: self.notes.append(k), state_path=self.state)

    def saved(self):
        return json.loads(self.state.read_text())

    def run_ticks(self, start, end, sup, step_s=30, **kw):
        t, out = [start], []
        c = self.clock(lambda: t[0], sup, **kw)
        while t[0] < end:
            out.append(c.step())
            t[0] += timedelta(seconds=step_s)
        return out

    # -- start ------------------------------------------------------------------------------------------------
    def test_morning_start_native_then_mast_records_only_accepted_starts(self):
        sup = FakeSup()
        self.assertEqual(self.clock(FRI.replace(hour=8, minute=45), sup).step(), "STARTED")
        self.assertEqual(sup.calls, [("start", "native"), ("start", "mast")])
        c = self.saved()["clock"]
        self.assertEqual((c["planned_starts"], c["initial_done"]), ({"native": 1, "mast": 1}, True))
        self.assertEqual(self.saved()["watchdog"]["attempts"], 0)      # the scheduled start is not a retry

    def test_failed_start_earns_no_storm_exemption_and_stops_at_first_failure(self):
        sup = FakeSup(fail={("start", "native"): 1})
        self.assertEqual(self.clock(FRI, sup).step(), "START_FAILED")
        self.assertEqual(sup.calls, [("start", "native")])
        self.assertEqual(self.saved()["clock"]["planned_starts"], {})

    def test_nothing_before_0840_or_on_weekend(self):
        sup = FakeSup()
        self.assertEqual(self.clock(FRI.replace(hour=8, minute=0), sup).step(), "IDLE")
        self.assertEqual(self.clock(FRI + timedelta(days=1), sup).step(), "IDLE")
        self.assertEqual(sup.calls, [])

    def test_holiday_then_next_session(self):
        sup = FakeSup()
        tue = datetime(2026, 11, 24, 9, 0, tzinfo=IST)
        self.assertEqual(self.clock(tue, sup, holidays=("2026-11-24",)).step(), "IDLE")
        self.assertEqual(sup.calls, [])
        self.assertEqual(self.clock(tue + timedelta(days=1), sup, holidays=("2026-11-24",)).step(), "STARTED")

    def test_starting_or_backoff_waits_without_new_commands_and_alerts_once_after_grace(self):
        sup = FakeSup(states={"native": "RUNNING", "mast": "BACKOFF"})
        out = self.run_ticks(FRI, FRI + timedelta(minutes=12), sup)
        self.assertEqual(set(out), {"WAIT_START"})
        self.assertEqual(sup.calls, [])
        self.assertEqual(self.notes.count("SESSION_START_STUCK"), 1)

    # -- rollover ---------------------------------------------------------------------------------------------
    def bound(self, d):
        return {"ok": True, "last_error": "bound to session %s; restart the app for next" % d}

    def test_friday_to_monday_rollover(self):
        sup = FakeSup(running=("native", "mast"))
        mon = (FRI + timedelta(days=3)).replace(hour=8, minute=50)
        self.assertEqual(self.clock(mon, sup, health=self.bound("2026-11-20")).step(), "ROLLED_OVER")
        self.assertEqual(sup.calls, [("stop", "mast"), ("restart", "native"), ("start", "mast")])

    def test_rollover_with_mast_already_stopped_or_unstoppable_still_restarts_native(self):
        for states, fail in (({"mast": "STOPPED"}, {}), ({"mast": "RUNNING"}, {("stop", "mast"): 2})):
            with self.subTest(states=states, fail=fail):
                if self.state.exists():
                    self.state.unlink()
                sup = FakeSup(running=("native",), states=states, fail=fail)
                out = self.clock(FRI, sup, health=self.bound("2026-11-19")).step()
                self.assertIn(("restart", "native"), sup.calls)
                self.assertEqual(out, "ROLLED_OVER")

    def test_repeated_rollover_failure_is_bounded_and_held(self):
        sup = FakeSup(running=("native", "mast"), fail={("restart", "native"): 1})
        out = self.run_ticks(FRI.replace(hour=8, minute=40), FRI.replace(hour=15, minute=44), sup,
                             health=self.bound("2026-11-19"))
        self.assertLessEqual(len(sup.starts()), 1 + self.ops.MAX_ATTEMPTS)
        self.assertEqual(out[-1], "HELD_LIMIT")
        self.assertEqual(self.notes.count("SESSION_RETRY_LIMIT"), 1)

    # -- retries ----------------------------------------------------------------------------------------------
    def test_repeated_fatal_failed_starts_bounded_with_backoff_and_hold_survives_recreation(self):
        sup = FakeSup(states={"native": "FATAL", "mast": "FATAL"}, fail={("start", "native"): 1})
        out = self.run_ticks(FRI.replace(hour=8, minute=40), FRI.replace(hour=15, minute=44), sup)
        self.assertEqual(len(sup.starts()), 1 + self.ops.MAX_ATTEMPTS)
        self.assertIn("RETRY_BACKOFF", out)
        self.assertEqual(out[-1], "HELD_LIMIT")
        n = len(sup.calls)
        self.assertEqual(self.clock(FRI.replace(hour=15), sup).step(), "HELD_LIMIT")   # new controller, same day
        self.assertEqual(len(sup.calls), n)

    def test_partial_start_then_mid_session_crash_retries_only_missing_program(self):
        sup = FakeSup(fail={("start", "mast"): 1})
        self.assertEqual(self.clock(FRI.replace(hour=8, minute=45), sup).step(), "START_FAILED")
        self.assertEqual(self.saved()["clock"]["planned_starts"], {"native": 1})
        del sup.fail[("start", "mast")]
        self.assertEqual(self.clock(FRI.replace(hour=8, minute=46), sup).step(), "RETRY_BACKOFF")
        self.assertEqual(self.clock(FRI.replace(hour=8, minute=48), sup).step(), "STARTED")
        self.assertEqual(sup.calls[-1], ("start", "mast"))
        self.assertEqual(self.saved()["watchdog"]["attempts"], 1)
        sup.state["mast"] = "FATAL"                                          # crash after RUNNING, Supervisor gave up
        self.assertEqual(self.clock(FRI.replace(hour=11), sup).step(), "STARTED")
        self.assertEqual(sup.calls[-1], ("start", "mast"))
        self.assertEqual(self.saved()["watchdog"]["attempts"], 2)

    def test_healthy_current_session_is_left_alone(self):
        sup = FakeSup(running=("native", "mast"))
        self.assertEqual(self.clock(FRI, sup, health={"ok": True, "last_error": None}).step(), "IN_SESSION")
        self.assertEqual(sup.calls, [])

    # -- close ------------------------------------------------------------------------------------------------
    def test_close_waits_for_app_eod_then_checks_and_stops_once(self):
        sup, eods = FakeSup(running=("native", "mast")), []
        at = FRI.replace(hour=15, minute=50)
        self.assertEqual(self.clock(at, sup, health={"eod_written": False}, eods=eods).step(), "WAIT_EOD")
        self.assertEqual(self.clock(at, sup, health={"eod_written": True}, eods=eods).step(), "CLOSED")
        self.assertEqual(eods, ["2026-11-20"])
        self.assertEqual(sup.calls, [("stop", "mast"), ("stop", "native")])
        self.assertEqual(self.clock(at.replace(hour=17), sup, eods=eods).step(), "IDLE")
        self.assertTrue(self.saved()["clock"]["closed"])

    def test_close_with_mast_already_stopped_still_stops_native(self):
        sup = FakeSup(running=("native",), states={"mast": "EXITED"}, fail={("stop", "mast"): 7})
        self.assertEqual(self.clock(FRI.replace(hour=16, minute=31), sup, health={"eod_written": True}).step(), "CLOSED")
        self.assertEqual(sup.calls, [("stop", "native")])

    def test_failed_mast_stop_does_not_skip_native_and_day_is_not_closed(self):
        sup = FakeSup(running=("native", "mast"), fail={("stop", "mast"): 1})
        self.assertEqual(self.clock(FRI.replace(hour=16, minute=31), sup, health=None).step(), "CLOSE_FAILED")
        self.assertEqual(sup.calls, [("stop", "mast"), ("stop", "native")])
        self.assertFalse(self.saved()["clock"]["closed"])

    def test_failed_native_stop_retried_with_backoff_then_held_never_closed_eod_once(self):
        sup, eods = FakeSup(running=("native", "mast"), fail={("stop", "native"): 1}), []
        out = self.run_ticks(FRI.replace(hour=16, minute=31), FRI.replace(hour=18), sup, eods=eods)
        self.assertEqual(out.count("CLOSE_FAILED"), self.sc.MAX_CLOSE_ATTEMPTS)
        self.assertIn("CLOSE_BACKOFF", out)
        self.assertEqual(out[-1], "CLOSE_HELD")
        self.assertEqual(sup.calls.count(("stop", "native")), self.sc.MAX_CLOSE_ATTEMPTS)
        self.assertEqual(eods, ["2026-11-20"])
        c = self.saved()["clock"]
        self.assertEqual((c["closed"], c["eod_done"]), (False, True))
        self.assertIn("SESSION_CLOSE_LIMIT", self.notes)

    def test_close_gives_up_waiting_at_1630(self):
        sup = FakeSup(running=("native", "mast"))
        self.assertEqual(self.clock(FRI.replace(hour=16, minute=31), sup, health={"eod_written": False}).step(), "CLOSED")

    # -- holds and state ----------------------------------------------------------------------------------------
    def write_state(self, **wd):
        st = {}
        self.ops.watchdog_day(st, "2026-11-20").update(wd)
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(st))

    def test_storm_held_day_is_not_restarted(self):
        self.write_state(storm_hold=True, shutdown="stopped")
        sup = FakeSup()
        self.assertEqual(self.clock(FRI, sup).step(), "HELD_STORM")
        self.assertEqual(sup.calls, [])

    def test_damaged_clock_state_blocks_every_action_and_is_left_untouched(self):
        for bad in ([], {"clock": {"day": "2026-11-20"}}, {"clock": "x"},
                    {"watchdog": {"day": "2026-11-20", "attempts": -5, "next_at": None, "starts": {}, "last_pid": {},
                                  "storm_hold": False, "shutdown": None, "shutdown_attempts": 0,
                                  "shutdown_next_at": None, "alerted": []}}):
            for at in (FRI, FRI.replace(hour=16, minute=31)):
                with self.subTest(bad=bad, at=at.time()):
                    self.state.parent.mkdir(parents=True, exist_ok=True)
                    self.state.write_text(json.dumps(bad))
                    sup = FakeSup(running=("native",))
                    self.assertEqual(self.clock(at, sup, health={"eod_written": True}).step(), "BLOCKED")
                    self.assertEqual(sup.calls, [])
                    self.assertEqual(json.loads(self.state.read_text()), bad)


class ClockPostCommandSave(unittest.TestCase):
    """Astra r4: a failed save AFTER a clock command is reported apart from the observed outcome."""
    def setUp(self):
        self.sc, self.ops = load("session_clock"), load("opsstate")
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name) / "ops" / "controller_state.json"
        self.notes = []

    def tearDown(self):
        self.td.cleanup()

    def clock(self, at, sup, health=None):
        return self.sc.SessionClock(clock=lambda: at, health=lambda: health, status=sup.status, sup=sup,
                                    eod=lambda d: Proc(0), calendar=weekday_cal(),
                                    notify=lambda k, now, **d: self.notes.append(k), state_path=self.state)

    def failing_after(self, n_ok):
        real, n = self.sc.ops.save_state, [0]

        def save(doc, path=None):
            n[0] += 1
            if n[0] > n_ok:
                raise OSError(28, "No space left on device")
            return real(doc, path)
        return patch.object(self.sc.ops, "save_state", side_effect=save)

    def test_start_then_unsaved_bookkeeping(self):
        sup = FakeSup()
        with self.failing_after(1):
            self.assertEqual(self.clock(FRI.replace(hour=8, minute=45), sup).step(), "STARTED_UNRECORDED")
        self.assertEqual(sup.state, {"native": "RUNNING", "mast": "RUNNING"})
        self.assertIn("CLOCK_STATE_UNRECORDED", self.notes)
        self.assertTrue(json.loads(self.state.read_text())["clock"]["initial_done"])   # pre-command save was durable

    def test_close_then_unsaved_bookkeeping_is_rerecorded_without_new_commands(self):
        sup = FakeSup(running=("native", "mast"))
        at = FRI.replace(hour=16, minute=31)
        with self.failing_after(2):                       # eod record + attempt saved; the closed flag is not
            self.assertEqual(self.clock(at, sup, {"eod_written": True}).step(), "CLOSED_UNRECORDED")
        self.assertFalse(json.loads(self.state.read_text())["clock"]["closed"])
        n = len(sup.calls)
        self.assertEqual(self.clock(at.replace(minute=40), sup, {"eod_written": True}).step(), "CLOSED")
        self.assertEqual(len(sup.calls), n)               # already stopped: verified, no command
        self.assertTrue(json.loads(self.state.read_text())["clock"]["closed"])


class HolidayCalendar(unittest.TestCase):
    """Astra r2: calendar schema and coverage validated; changes reloaded."""
    def setUp(self):
        self.ops = load("opsstate")
        self.td = tempfile.TemporaryDirectory()
        self.f = Path(self.td.name) / "nse_holidays.json"

    def tearDown(self):
        self.td.cleanup()

    def test_schema_and_coverage(self):
        d = FRI.date()
        self.assertEqual(self.ops.Calendar(self.f).problem(d), "missing")
        for bad in ({}, "x", {"holidays": "2026-11-24", "valid_through": "2026-12-31", "source": "NSE"},
                    {"holidays": ["2026-11-31"], "valid_through": "2026-12-31", "source": "NSE"},
                    {"holidays": [], "valid_through": "2026-12-31"}, {"holidays": [], "source": "NSE"}):
            with self.subTest(bad=bad):
                self.f.write_text(json.dumps(bad))
                os.utime(self.f, (1, 1 + len(json.dumps(bad))))
                self.assertTrue(self.ops.Calendar(self.f).problem(d).startswith("invalid"))
        self.f.write_text(json.dumps({"holidays": ["2026-11-24"], "valid_through": "2026-11-19", "source": "NSE"}))
        self.assertEqual(self.ops.Calendar(self.f).problem(d), "not_covered")

    def test_valid_file_and_reload_on_change(self):
        self.f.write_text(json.dumps({"holidays": [], "valid_through": "2026-12-31", "source": "NSE circular"}))
        cal = self.ops.Calendar(self.f)
        tue = datetime(2026, 11, 24).date()
        self.assertEqual((cal.problem(tue), cal.is_session_day(tue)), (None, True))
        self.f.write_text(json.dumps({"holidays": ["2026-11-24"], "valid_through": "2026-12-31", "source": "NSE circular"}))
        os.utime(self.f, (2_000_000_000, 2_000_000_000))
        cal.refresh()
        self.assertFalse(cal.is_session_day(tue))

    def test_clock_alerts_calendar_problem_once_per_day(self):
        sc, notes = load("session_clock"), []
        st = Path(self.td.name) / "ops" / "state.json"
        cal = self.ops.Calendar(self.f)
        sup = FakeSup(running=("native", "mast"))
        for _ in range(3):
            sc.SessionClock(clock=lambda: FRI, health=lambda: None, status=sup.status, sup=sup, eod=lambda d: Proc(0),
                            calendar=cal, notify=lambda k, now, **d: notes.append(k), state_path=st).step()
        self.assertEqual(notes, ["HOLIDAY_CALENDAR_PROBLEM"])


class ControllerIntegration(unittest.TestCase):
    """Astra r2 C2: the REAL Controller.step() with clock + watchdog sharing one state file."""
    def setUp(self):
        self.ctl, self.sc, self.wd, self.ops = load("controller"), load("session_clock"), load("watchdog"), load("opsstate")
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name) / "ops" / "controller_state.json"
        self.notes = []

    def tearDown(self):
        self.td.cleanup()

    def make(self, sup, t, healthy=lambda: False):
        cal = weekday_cal()
        note = lambda k, now, **d: self.notes.append(k)
        clock = self.sc.SessionClock(clock=lambda: t[0], health=lambda: None, status=sup.status, sup=sup,
                                     eod=lambda d: Proc(0), calendar=cal, notify=note, state_path=self.state)
        dog = self.wd.Watchdog(check=healthy, restart=lambda: sup("restart", "native"), clock=lambda: t[0], notify=note,
                               state_path=self.state, status=sup.status, calendar=cal,
                               stop=lambda: sup("stop", "mast", "native"), heartbeat_age=lambda now: None)
        return self.ctl.Controller(clock_obj=clock, watchdog_obj=dog, notify=note, clock=lambda: t[0])

    def session(self, sup, start, end, recreate_every=None, **kw):
        t, out, c, i = [start], [], None, 0
        while t[0] < end:
            if c is None or (recreate_every and i % recreate_every == 0):
                c = self.make(sup, t, **kw)
            out.append(c.step())
            t[0] += timedelta(seconds=30)
            i += 1
        return out

    def test_whole_day_of_failed_starts_and_restarts_is_bounded_across_recreation(self):
        sup = FakeSup(states={"native": "FATAL", "mast": "FATAL"},
                      fail={("start", "native"): 1, ("restart", "native"): 1})
        out = self.session(sup, FRI.replace(hour=8, minute=40), FRI.replace(hour=15, minute=44), recreate_every=7)
        self.assertLessEqual(len(sup.starts()), 1 + self.ops.MAX_ATTEMPTS)
        self.assertTrue(any(w not in ("SKIPPED",) for _, w in out))           # recovery monitoring ran after failures
        self.assertEqual(json.loads(self.state.read_text())["watchdog"]["attempts"], self.ops.MAX_ATTEMPTS)

    def test_crash_loop_after_running_is_storm_stopped_and_hold_survives_restart(self):
        sup = FakeSup()
        t = [FRI.replace(hour=9, minute=5)]
        c = self.make(sup, t, healthy=lambda: True)
        self.assertEqual(c.step()[0], "STARTED")
        for _ in range(12):                                   # Supervisor autorestarts native: new pid every poll
            t[0] += timedelta(seconds=30)
            if sup.state["native"] == "RUNNING":
                sup.pids["native"] = sup._new()
            c.step()
        self.assertIn("STORM_STOPPED", self.notes)
        self.assertEqual(sup.state, {"native": "STOPPED", "mast": "STOPPED"})
        n = len(sup.calls)
        t[0] += timedelta(minutes=30)
        self.assertEqual(self.make(sup, t, healthy=lambda: True).step()[0], "HELD_STORM")
        self.assertEqual(len(sup.calls), n)

    def test_failed_storm_stop_is_resumed_by_the_controller_and_never_restarted(self):
        sup = FakeSup()
        t = [FRI.replace(hour=9, minute=5)]
        c = self.make(sup, t, healthy=lambda: True)
        c.step()
        sup.fail[("stop", "mast", "native")] = 1
        for _ in range(12):
            t[0] += timedelta(seconds=30)
            if sup.state["native"] == "RUNNING":
                sup.pids["native"] = sup._new()
            c.step()
        self.assertIn("STORM_STOP_FAILED", self.notes)
        self.assertNotIn("STORM_STOPPED", self.notes)
        del sup.fail[("stop", "mast", "native")]
        out = []
        for i in range(40):                                   # 20 min, controller recreated every 5 ticks
            t[0] += timedelta(seconds=30)
            if i % 5 == 0:
                c = self.make(sup, t, healthy=lambda: True)
            out.append(c.step())
        self.assertIn("STORM_STOPPED", self.notes)
        self.assertEqual(sup.state, {"native": "STOPPED", "mast": "STOPPED"})
        self.assertEqual(sup.starts()[-1], ("start", "mast"))    # only the 09:05 scheduled start; nothing after
        self.assertEqual(len(sup.starts()), 2)

    def test_successful_clock_action_skips_watchdog_and_errors_are_alerted(self):
        dog = SimpleNamespace(fails=4, step=lambda: "FAILING")
        c = self.ctl.Controller(clock_obj=SimpleNamespace(step=lambda: "ROLLED_OVER"), watchdog_obj=dog,
                                notify=lambda k, now, **d: self.notes.append(k), clock=lambda: FRI)
        self.assertEqual(c.step(), ("ROLLED_OVER", "SKIPPED"))
        self.assertEqual(dog.fails, 0)
        c.clock = SimpleNamespace(step=lambda: "START_FAILED")
        self.assertEqual(c.step(), ("START_FAILED", "FAILING"))

        def boom():
            raise KeyError("x")
        c.clock = SimpleNamespace(step=boom)
        self.assertEqual(c.step(), ("BLOCKED", "FAILING"))
        self.assertIn("CONTROLLER_ERROR", self.notes)


def ledger(path, rows=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path))
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE positions(id TEXT, payload_json TEXT)")
    c.executemany("INSERT INTO positions VALUES(?,?)", [(str(i), "{}") for i in range(rows)])
    c.commit()
    return c


class Backup(unittest.TestCase):
    """Astra R2: required inventory, archives excluded, streamed hashing, identity, restore check."""
    def setUp(self):
        self.b = load("backup")
        self.td = tempfile.TemporaryDirectory()
        self.data, self.dest = Path(self.td.name) / "data", Path(self.td.name) / "backup"
        self.data.mkdir()

    def tearDown(self):
        self.td.cleanup()

    def full(self):
        live = ledger(self.data / "quanttrade_next.sqlite3", 500)        # writer stays open (WAL not checkpointed)
        for rel in ("core/core_paper.sqlite3", "mast_weekly/mast_weekly_only_v1_45f00fff0b6f3bed.sqlite3"):
            ledger(self.data / rel).close()
        ledger(self.data / "backups" / "old" / "quanttrade_next.sqlite3").close()
        ledger(self.data / "quanttrade_next_FIXTURE.sqlite3").close()
        (self.data / "paper_sizing_policy.json").write_text("{}")
        return live

    def test_consistent_copy_inventory_identity_and_restore_check(self):
        live = self.full()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("must stream")), \
                patch.object(Path, "write_bytes", lambda self, b: self.open("wb").write(b)):
            doc = self.b.run(self.data, self.dest, now=FRI, app_root=ROOT)
        live.close()
        self.assertTrue(doc["all_ok"], doc)
        rels = sorted(r["relpath"] for r in doc["files"])
        self.assertEqual(rels, ["core/core_paper.sqlite3", "mast_weekly/mast_weekly_only_v1_45f00fff0b6f3bed.sqlite3",
                                "quanttrade_next.sqlite3"])                       # backups/ and FIXTURE excluded
        main = next(r for r in doc["files"] if r["relpath"] == "quanttrade_next.sqlite3")
        self.assertEqual(main["tables"], {"positions": 500})
        self.assertIsNotNone(doc["identity"]["files"]["rules/core/core_paper_v1.json"])
        self.assertTrue((self.data / "quanttrade_next.sqlite3").exists())          # source untouched
        bdir = self.dest / FRI.strftime("%Y-%m-%dT%H%M%S")
        self.assertTrue(self.b.verify(bdir)["ok"])
        c = sqlite3.connect(str(bdir / "core/core_paper.sqlite3"))
        c.execute("DELETE FROM positions"); c.commit(); c.close()
        v = self.b.verify(bdir)
        self.assertFalse(v["ok"])
        self.assertTrue(any("core/core_paper.sqlite3" in p for p in v["problems"]))

    def test_missing_required_ledger_is_failure(self):
        ledger(self.data / "quanttrade_next.sqlite3").close()
        doc = self.b.run(self.data, self.dest, now=FRI, app_root=ROOT)
        self.assertFalse(doc["all_ok"])
        self.assertIn("core/core_paper.sqlite3", doc["missing_required"])

    def test_missing_or_empty_source_is_failure(self):
        with self.assertRaises(FileNotFoundError):
            self.b.run(self.data / "nope", self.dest, now=FRI)
        self.assertFalse(self.b.run(self.data, self.dest, now=FRI)["all_ok"])
        self.assertEqual(self.b.main(["--data", str(self.data / "nope"), "--dest", str(self.dest)]), 1)

    def test_refuses_destination_inside_data_dir(self):
        with self.assertRaises(SystemExit):
            self.b.main(["--data", str(self.data), "--dest", str(self.data / "backups")])


class BackupRecovery(unittest.TestCase):
    """Astra r2: verify really re-runs integrity + required inventory; ops/calendar/MAST state and release identity."""
    def setUp(self):
        self.b = load("backup")
        self.td = tempfile.TemporaryDirectory()
        self.data, self.dest = Path(self.td.name) / "data", Path(self.td.name) / "backup"
        for rel in ("quanttrade_next.sqlite3", "core/core_paper.sqlite3",
                    "mast_weekly/mast_weekly_only_v1_45f00fff0b6f3bed.sqlite3"):
            ledger(self.data / rel, 2000).close()
        aux = {"ops/controller_state.json": "{}", "nse_holidays.json": "{}", "paper_sizing_policy.json": "{}",
               "mast_weekly/states_latest.json": "{}", "mast_weekly/runner_health.json": "{}",
               "mast_weekly/extra_symbols_requested.json": "[]", "mast_weekly/mast_runner_native.lock": ""}
        for rel, txt in aux.items():
            (self.data / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.data / rel).write_text(txt)

    def tearDown(self):
        self.td.cleanup()

    def backup(self):
        with patch.dict(os.environ, {"QTN_RELEASE_TAG": "v1-rc2"}):
            doc = self.b.run(self.data, self.dest, now=FRI, app_root=ROOT)
        return doc, self.dest / FRI.strftime("%Y-%m-%dT%H%M%S")

    def manifest(self, bdir, doc=None):
        f = bdir / "MANIFEST.json"
        if doc is None:
            return json.loads(f.read_text())
        f.write_text(json.dumps(doc))

    def test_ops_calendar_policy_and_mast_state_are_backed_up_and_verified(self):
        doc, bdir = self.backup()
        self.assertTrue(doc["all_ok"], doc)
        aux = sorted(a["relpath"] for a in doc["aux"])
        self.assertEqual(aux, ["mast_weekly/extra_symbols_requested.json", "mast_weekly/runner_health.json",
                               "mast_weekly/states_latest.json", "nse_holidays.json", "ops/controller_state.json",
                               "paper_sizing_policy.json"])                       # lock file excluded
        self.assertTrue(self.b.verify(bdir)["ok"])
        (bdir / "ops/controller_state.json").write_text('{"tampered": 1}')
        self.assertTrue(any("ops/controller_state.json" in x for x in self.b.verify(bdir)["problems"]))

    def test_verify_reruns_integrity_check_not_only_hash_and_counts(self):
        doc, bdir = self.backup()
        f = bdir / "quanttrade_next.sqlite3"
        size = f.stat().st_size
        with open(f, "r+b") as h:                    # damage interior pages, keep header + schema page
            h.seek(size // 2)
            h.write(b"\x00\xff" * 2048)
        m = self.manifest(bdir)
        for r in m["files"]:
            if r["relpath"] == "quanttrade_next.sqlite3":
                r["sha256"] = self.b.sha256_file(f)            # a matching hash must not hide damage
        self.manifest(bdir, m)
        v = self.b.verify(bdir)
        self.assertFalse(v["ok"])
        self.assertTrue(any("integrity" in x and "quanttrade_next" in x for x in v["problems"]), v["problems"])

    def test_verify_requires_full_inventory_in_manifest(self):
        doc, bdir = self.backup()
        m = self.manifest(bdir)
        m["files"] = [r for r in m["files"] if r["relpath"] != "core/core_paper.sqlite3"]
        self.manifest(bdir, m)
        v = self.b.verify(bdir)
        self.assertFalse(v["ok"])
        self.assertTrue(any("core/core_paper.sqlite3" in x for x in v["problems"]), v["problems"])

    def test_release_identity_covers_every_rule_file_and_tag(self):
        doc, _ = self.backup()
        ident = doc["identity"]
        self.assertEqual(ident["release_tag"], "v1-rc2")
        want = sorted(str(q.relative_to(ROOT)) for q in (ROOT / "rules").rglob("*.json"))
        self.assertEqual(sorted(k for k in ident["files"] if k.startswith("rules/")), want)
        self.assertIn("rules/staging/tr60_exit_v2_1.json", ident["files"])        # a challenger, not just main/Core/MAST
        self.assertEqual(len(ident["rules_digest"]), 64)

    def test_compose_forwards_an_explicit_release_tag(self):
        app = (ROOT / "docker-compose.yml").read_text()
        self.assertIn("QTN_RELEASE_TAG: ${QTN_RELEASE_TAG:?", app)


class HostPreflight(unittest.TestCase):
    """Astra R3: mount types, ownership and modes for the container user (uid injected for the test)."""
    def setUp(self):
        self.p = load("preflight")
        self.td = tempfile.TemporaryDirectory()
        self.r = Path(self.td.name)
        self.uid = os.getuid()

    def tearDown(self):
        self.td.cleanup()

    GOOD = ("UPSTOX_ANALYTICS_TOKEN=t0k\nQTN_ACCESS_PASSCODE=viewer-code-1\nQTN_OWNER_PASSCODE=owner-code-22\n"
            "QTN_SESSION_SECRET=abc\n")

    def good(self, secrets=None):
        for d in ("data", "backup", "deploy"):
            (self.r / d).mkdir()
        sec = self.r / "deploy" / "secrets.env"
        sec.write_text(self.GOOD if secrets is None else secrets)
        os.chmod(sec, 0o600)

    def check(self, uid=None, **kw):
        return self.p.check(self.r, self.uid if uid is None else uid, repo=self.r, **kw)

    def test_good_layout_passes(self):
        self.good()
        self.assertEqual(self.check(), [])

    def test_secrets_env_mode_and_keys_checked_without_printing_values(self):
        self.good("UPSTOX_ANALYTICS_TOKEN=\nQTN_ACCESS_PASSCODE=same-code-1\nQTN_OWNER_PASSCODE=same-code-1\n")
        os.chmod(self.r / "deploy" / "secrets.env", 0o644)
        probs = " ".join(self.check())
        self.assertIn("chmod 600", probs)
        self.assertIn("UPSTOX_ANALYTICS_TOKEN is empty", probs)
        self.assertIn("QTN_SESSION_SECRET is empty", probs)
        self.assertIn("must be >= 8 characters and different", probs)
        self.assertNotIn("same-code-1", probs)
        (self.r / "deploy" / "secrets.env").unlink()
        self.assertTrue(any("missing" in x and "secrets.env" in x for x in self.check()))

    def test_wrong_owner_is_rejected(self):
        self.good()
        probs = self.check(self.uid + 1)
        self.assertTrue(any("data must be owned" in x for x in probs))

    def test_copied_ledgers_must_be_owned_and_read_writable_by_the_container_user(self):
        self.good()
        db = self.r / "data" / "core" / "core_paper.sqlite3"
        db.parent.mkdir()
        db.write_text("x")
        os.chmod(db, 0o444)
        probs = " ".join(self.check())
        self.assertIn("core_paper.sqlite3", probs)
        os.chmod(db, 0o640)
        self.assertEqual(self.check(), [])
        real = os.lstat

        def fake(path):                       # a Mac copy keeping the Mac user's numeric uid
            st = real(path)
            if path.endswith("core_paper.sqlite3"):
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, 501 if self.uid != 501 else 502,
                                       st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
            return st
        self.assertTrue(any("core_paper.sqlite3" in x for x in self.check(lstat=fake)))

    def test_prepare_script_writes_no_secret_and_locks_secrets_file(self):
        sh = (ROOT / "deploy" / "prepare_host.sh").read_text()
        self.assertIn('install -m 0600 "$HERE/secrets.env.example" "$HERE/secrets.env"', sh)
        self.assertIn('chmod 600 "$HERE/secrets.env"', sh)
        self.assertIn("-o 10001", sh)
        self.assertNotIn("htpasswd", sh)
        ex = (ROOT / "deploy" / "secrets.env.example").read_text()
        self.assertTrue(all(l.strip().endswith("=") for l in ex.splitlines() if l and not l.startswith("#")))


class NightlyLoop(unittest.TestCase):
    """HOSTED-NATIVE-V1: learn/prune/backup runs once per session day, only after the clock stopped both apps."""
    def setUp(self):
        self.m = load("nightly_loop")
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)

        class Cal:
            def is_session_day(self, d):
                return d.weekday() < 5
        self.cal = Cal()
        self.calls = []

    def tearDown(self):
        self.td.cleanup()

    def run_(self, rc=0):
        def r(cmd, **kw):
            self.calls.append(cmd)
            return type("R", (), {"returncode": rc, "stdout": "{}", "stderr": ""})()
        return r

    def st(self, native="STOPPED", mast="EXITED"):
        return lambda: {"native": {"state": native, "pid": None}, "mast": {"state": mast, "pid": None},
                        "controller": {"state": "RUNNING", "pid": 3}}

    def at(self, h, m=0, day=20):
        return datetime(2026, 11, day, h, m, tzinfo=IST)

    def test_runs_once_after_close_with_apps_stopped(self):
        self.assertEqual(self.m.step(self.at(16, 15), self.cal, self.st(), self.run_(), self.dir), "DONE")
        self.assertIn("--vacuum", self.calls[0])
        self.assertIn("/backup/quanttrade", self.calls[0])
        self.assertEqual(self.m.step(self.at(16, 20), self.cal, self.st(), self.run_(), self.dir), "already done")
        self.assertEqual(len(self.calls), 1)

    def test_never_while_app_running_or_outside_window_or_off_days(self):
        self.assertTrue(self.m.step(self.at(16, 15), self.cal, self.st(native="RUNNING"), self.run_(), self.dir)
                        .startswith("app still running"))
        self.assertEqual(self.m.step(self.at(15, 50), self.cal, self.st(), self.run_(), self.dir), "outside 16:10-23:30")
        self.assertEqual(self.m.step(self.at(23, 45), self.cal, self.st(), self.run_(), self.dir), "outside 16:10-23:30")
        self.assertEqual(self.m.step(self.at(17, 0, day=21), self.cal, self.st(), self.run_(), self.dir), "not a session day")
        self.assertEqual(self.m.step(self.at(17, 0), self.cal, lambda: None, self.run_(), self.dir), "supervisor status unknown")
        self.assertEqual(self.calls, [])

    def test_failures_bounded_to_three_attempts_per_day(self):
        for _ in range(3):
            self.assertEqual(self.m.step(self.at(17, 0), self.cal, self.st(), self.run_(1), self.dir), "FAILED")
        self.assertEqual(self.m.step(self.at(17, 5), self.cal, self.st(), self.run_(1), self.dir), "attempt limit reached")
        self.assertEqual(len(self.calls), 3)

if __name__ == "__main__":
    unittest.main()
