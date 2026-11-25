"""Single operations controller (NATIVE-CONTAINER-V1 r2): session clock first, then the health watchdog, in ONE loop,
so the two never issue competing restarts. Supervisor runs this as program `controller`.

After a SUCCESSFUL clock action the watchdog is skipped for that cycle and its failure streak resets, so a planned
restart is never mistaken for a hung engine. After a failed clock action the watchdog still runs (shared budget).
"""
import time
from pathlib import Path
import importlib.util as _u


def _load(name):
    s = _u.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    m = _u.module_from_spec(s)
    s.loader.exec_module(m)
    return m


ops, wd, sc = _load("opsstate"), _load("watchdog"), _load("session_clock")
SUCCEEDED = {"STARTED", "ROLLED_OVER", "CLOSED", "STARTED_UNRECORDED", "ROLLED_OVER_UNRECORDED", "CLOSED_UNRECORDED"}


class Controller:
    """One tick = session clock, then watchdog. The watchdog is skipped only after a SUCCESSFUL clock action (a fresh
    start must not look like a hung engine). After a FAILED clock action (START_FAILED, ROLLOVER_FAILED,
    CLOSE_FAILED, BLOCKED, ...) recovery monitoring still runs; both share one persisted daily attempt budget, so the
    pair cannot loop without bound. An unexpected error is alerted and reported as BLOCKED, never swallowed."""
    def __init__(self, clock_obj=None, watchdog_obj=None, notify=None, clock=None):
        cal = ops.Calendar()
        self.notify = notify or wd.alert
        self.now = clock or ops.ist_now
        self.clock = clock_obj or sc.SessionClock(calendar=cal, notify=self.notify)
        self.watchdog = watchdog_obj or wd.Watchdog(status=ops.status, calendar=cal, notify=self.notify)

    def _alert(self, part, e):
        try:
            self.notify("CONTROLLER_ERROR", self.now(), part=part, error="%s: %s" % (type(e).__name__, str(e)[:160]))
        except Exception:
            print("controller error (%s): %s: %s" % (part, type(e).__name__, e), flush=True)

    def step(self):
        try:
            c = self.clock.step()
        except Exception as e:
            self._alert("clock", e)
            c = "BLOCKED"
        if c in SUCCEEDED:
            self.watchdog.fails = 0
            return c, "SKIPPED"
        try:
            return c, self.watchdog.step()
        except Exception as e:
            self._alert("watchdog", e)
            return c, "BLOCKED"


def main():
    ctl = Controller()
    while True:
        try:
            ctl.step()
        except Exception as e:                       # never die silently; Supervisor restarts us if we exit
            print("controller error: %s: %s" % (type(e).__name__, e), flush=True)
        time.sleep(wd.POLL_S)


if __name__ == "__main__":
    main()
