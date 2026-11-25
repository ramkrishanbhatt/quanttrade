"""Regression for the 2026-10-26 21:37 restart (written before the fix): the restarted process, which never evaluated
a live boundary, wrote the automatic EOD again and replaced the live process's report (live since 09:16, 215
instruments with an incomplete latest 5m window, 4097 unobserved instrument-minutes) with "live since NONE · coverage
UNKNOWN". A never-live process keeps an existing EOD for the session; a live process still writes it."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import eod  # noqa: E402
from qtn.app import Runtime  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

D = datetime(2026, 10, 26).date()
NOW = datetime(2026, 10, 26, 21, 37, 45, tzinfo=IST)


def fake_build(desk, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    jp = out_dir / ("eod_%s.json" % desk.session)
    jp.write_text(json.dumps({"live_since": None}))
    return out_dir / ("eod_%s.html" % desk.session), jp


def runtime(tmp, live_since):
    desk = SimpleNamespace(session=D, live_since=live_since, last_boundary=None, runners=[SimpleNamespace(positions={"x": {}}, calls={})])
    return SimpleNamespace(eod_done=False, session=D, desk=desk, cfg=SimpleNamespace(data_dir=Path(tmp), provider="upstox"))


class PostCloseEod(unittest.TestCase):
    def test_never_live_restart_keeps_existing_eod(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(eod, "build_eod", fake_build):
            jp = Path(tmp) / "reports" / ("eod_%s.json" % D)
            jp.parent.mkdir(parents=True)
            jp.write_text(json.dumps({"live_since": "2026-10-26T09:16:00+05:30"}))
            rt = runtime(tmp, None)
            Runtime.maybe_auto_eod(rt, NOW)
            self.assertEqual(json.loads(jp.read_text())["live_since"], "2026-10-26T09:16:00+05:30")
            self.assertTrue(rt.eod_done)

    def test_live_process_still_writes_eod(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(eod, "build_eod", fake_build):
            jp = Path(tmp) / "reports" / ("eod_%s.json" % D)
            jp.parent.mkdir(parents=True)
            jp.write_text(json.dumps({"live_since": "old"}))
            rt = runtime(tmp, datetime(2026, 10, 26, 9, 16, tzinfo=IST))
            Runtime.maybe_auto_eod(rt, NOW - timedelta(hours=6))
            self.assertIsNone(json.loads(jp.read_text())["live_since"])
            self.assertTrue(rt.eod_done)

    def test_never_live_process_writes_when_no_eod_exists(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(eod, "build_eod", fake_build):
            rt = runtime(tmp, None)
            Runtime.maybe_auto_eod(rt, NOW)
            self.assertTrue((Path(tmp) / "reports" / ("eod_%s.json" % D)).exists())


if __name__ == "__main__":
    unittest.main()
