"""ALERT-WATCHDOG-V1 (Astra ROUND2_CROSSCHECK section 4; owner go-ahead 19 Nov 2026): fake-browser tests only.

18 Nov: the alert read timed out at 14:51:43, then 56 cycles recorded "chartink_alerts tab not captured this cycle"
until 16:34:40, with no alarm. The watchdog (OFF unless QUANTTRADE_ALERT_WATCHDOG=1) counts consecutive SOURCE failures,
raises a visible alarm after N=2 (provisional), and makes exactly ONE bounded recovery attempt per incident against
the dedicated Chartink alerts tab only - never a broker/other tab, never a login bypass, no retry loop. Navigation
alone never clears the alarm: only a later successful, non-stale content read does. Rows keep their first-captured time.
No real browser, account or network is used.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import alert_watchdog as aw

T0 = datetime(2026, 11, 18, 9, 21, 43, tzinfo=timezone.utc)      # 14:51:43 IST
ALERT_URL = "https://chartink.com/alert_triggers/all?direction=desc&page=1&per_page=50"


class FakePage:
    def __init__(self, url, goto_error=None, lands_on=None, ctx=None):
        self.url, self.goto_error, self.lands_on, self.ctx = url, goto_error, lands_on, ctx
        self.gotos = []

    def goto(self, url, timeout=None, wait_until=None):
        self.gotos.append((url, timeout))
        if self.goto_error:
            raise self.goto_error
        self.url = self.lands_on or url


class FakeContext:
    def __init__(self, pages, new_lands_on=None):
        self.pages = pages
        self.opened = []
        self.new_lands_on = new_lands_on
        for p in pages:
            p.ctx = self

    def new_page(self):
        p = FakePage("about:blank", lands_on=self.new_lands_on, ctx=self)
        self.pages.append(p)
        self.opened.append(p)
        return p


class FakeBrowser:
    def __init__(self, *contexts):
        self.contexts = list(contexts)


def wd(tmp=None, **kw):
    d = Path(tmp or tempfile.mkdtemp())
    return aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl", **kw), d


def fail(err="chartink_alerts tab not captured this cycle", tabs=0, **kw):
    return dict(alert_source_ok=False, alert_read_error=err, alert_tabs=tabs, alert_url=None, **kw)


def ok(watermark="2026-11-18T14:40:00+05:30", tabs=1, validated=True, **kw):
    return dict(alert_source_ok=True, alert_content_validated=validated, alert_read_error=None, alert_tabs=tabs,
                alert_url=ALERT_URL, newest_trigger=watermark, **kw)


def logs(d):
    p = d / "log.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class OffByDefault(unittest.TestCase):
    def test_disabled_does_nothing(self):
        d = Path(tempfile.mkdtemp())
        w = aw.AlertWatchdog(enabled=False, state_path=d / "s.json", log_path=d / "l.jsonl")
        self.assertIsNone(w.observe(fail(), T0))
        self.assertIsNone(w.observe(fail(), T0))
        self.assertEqual(list(d.iterdir()), [])

    def test_env_default_off(self):
        self.assertFalse(aw.from_env({}).enabled)
        self.assertTrue(aw.from_env({"QUANTTRADE_ALERT_WATCHDOG": "1"}).enabled)
        self.assertEqual(aw.from_env({"QUANTTRADE_ALERT_WATCHDOG": "1"}).n_failures, 2)


class Alarm(unittest.TestCase):
    def test_second_consecutive_failure_alarms_and_requests_one_recovery(self):
        w, d = wd()
        self.assertEqual(w.observe(fail(), T0)["action"], "NONE")
        r2 = w.observe(fail(), T0 + timedelta(minutes=2))
        self.assertEqual(r2["action"], "RECOVER")
        self.assertTrue(r2["alarm"])
        r3 = w.observe(fail(), T0 + timedelta(minutes=4))
        self.assertEqual(r3["action"], "ALARM_ONLY")                 # one attempt per incident, no retry loop
        self.assertEqual(r3["incident_id"], r2["incident_id"])
        self.assertEqual(logs(d)[-1]["consecutive_failures"], 3)

    def test_timeout_then_tab_disappears_is_one_incident(self):
        w, d = wd()
        a = w.observe(fail("alert snapshot raised: Timeout 15000ms exceeded", tabs=1), T0)
        b = w.observe(fail(), T0 + timedelta(minutes=2))
        self.assertEqual(a["category"], "TIMEOUT")
        self.assertEqual(b["category"], "NO_RECOGNISED_TAB")
        self.assertEqual(a["incident_id"], b["incident_id"])
        self.assertEqual(b["action"], "RECOVER")

    def test_candidate_build_failure_is_not_a_source_failure(self):
        w, _ = wd()
        r = w.observe(dict(alert_source_ok=True, alert_read_error="candidate build failed: KeyError: x", alert_tabs=1,
                           alert_url=ALERT_URL, newest_trigger="2026-11-18T14:50:00+05:30"), T0)
        self.assertEqual(r["action"], "NONE")
        self.assertEqual(r["consecutive_failures"], 0)

    def test_success_resets_streak_before_alarm(self):
        w, _ = wd()
        w.observe(fail(), T0)
        w.observe(ok(), T0 + timedelta(minutes=2))
        self.assertEqual(w.observe(fail(), T0 + timedelta(minutes=4))["action"], "NONE")

    def test_state_survives_process_restart(self):
        w, d = wd()
        w.observe(fail(), T0)
        w2 = aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl")
        self.assertEqual(w2.observe(fail(), T0 + timedelta(minutes=2))["action"], "RECOVER")

    def test_logged_url_strips_query(self):
        w, d = wd()
        w.observe(fail("alert snapshot raised: Timeout", tabs=1, alert_url_seen=ALERT_URL + "&token=secret"), T0)
        rec = logs(d)[-1]
        self.assertEqual(rec["alert_url_seen"], "chartink.com/alert_triggers/all")
        self.assertNotIn("secret", json.dumps(rec))


class Recovery(unittest.TestCase):
    def setUp(self):
        self.w, self.d = wd()
        self.w.observe(fail(), T0)
        self.inc = self.w.observe(fail(), T0 + timedelta(minutes=2))

    def test_navigates_only_the_dedicated_alerts_tab(self):
        alerts = FakePage("https://chartink.com/alert_triggers/all?page=3")   # the dedicated alerts tab (stuck/timed out)
        screener = FakePage("https://chartink.com/screener/my-research")      # user's research tab: never touched
        dash = FakePage("https://chartink.com/dashboard/429885")
        broker = FakePage("https://invest.axisdirect.in/portfolio/stocks")
        news = FakePage("https://www.moneycontrol.com/news/")
        res = self.w.recover(FakeBrowser(FakeContext([alerts, screener, dash, broker, news])), self.inc, ALERT_URL)
        self.assertEqual(res["result"], "NAVIGATED")
        self.assertEqual(alerts.gotos[0][0], ALERT_URL)
        self.assertLessEqual(alerts.gotos[0][1], 30_000)                    # bounded
        self.assertEqual((screener.gotos, dash.gotos, broker.gotos, news.gotos), ([], [], [], []))
        self.assertTrue(self.w.state["incident"]["alarm"])                   # navigation alone never clears it

    def test_ambiguous_tabs_are_not_navigated(self):
        a, b = FakePage("https://chartink.com/alert_triggers/all"), FakePage("https://www.chartink.com/alert_triggers/all?page=2")
        res = self.w.recover(FakeBrowser(FakeContext([a, b, FakePage("https://chartink.com/dashboard/429885")])), self.inc, ALERT_URL)
        self.assertEqual(res["result"], "AMBIGUOUS_TAB")
        self.assertEqual((a.gotos, b.gotos), ([], []))

    def test_no_dedicated_tab_opens_nothing_unless_approved(self):
        dash = FakePage("https://chartink.com/dashboard/429885")
        ctx = FakeContext([dash, FakePage("https://invest.axisdirect.in/portfolio/stocks")])
        res = self.w.recover(FakeBrowser(ctx), self.inc, ALERT_URL)
        self.assertEqual(res["result"], "NO_DEDICATED_TAB")
        self.assertEqual(ctx.opened, [])

    def test_approved_setting_opens_one_dedicated_tab_in_the_chartink_context(self):
        w, d = wd(open_tab=True)
        w.observe(fail(), T0)
        inc = w.observe(fail(), T0 + timedelta(minutes=2))
        broker_ctx = FakeContext([FakePage("https://invest.axisdirect.in/portfolio/stocks")])
        ck_ctx = FakeContext([FakePage("https://chartink.com/dashboard/429885")])
        res = w.recover(FakeBrowser(broker_ctx, ck_ctx), inc, ALERT_URL)
        self.assertEqual(res["result"], "OPENED_DEDICATED_TAB")
        self.assertEqual((len(broker_ctx.opened), len(ck_ctx.opened)), (0, 1))
        self.assertEqual(ck_ctx.opened[0].gotos[0][0], ALERT_URL)

    def test_failed_navigation_stays_visible_and_is_not_retried(self):
        lost = FakePage(ALERT_URL, goto_error=TimeoutError("nav timeout"))
        res = self.w.recover(FakeBrowser(FakeContext([lost])), self.inc, ALERT_URL)
        self.assertEqual(res["result"], "RECOVERY_FAILED")
        again = self.w.observe(fail(), T0 + timedelta(minutes=4))
        self.assertEqual(again["action"], "ALARM_ONLY")
        self.assertEqual(len(lost.gotos), 1)
        self.assertEqual(logs(self.d)[-2]["recovery_result"], "RECOVERY_FAILED")

    def test_login_challenge_is_never_bypassed(self):
        lost = FakePage(ALERT_URL, lands_on="https://chartink.com/login")
        res = self.w.recover(FakeBrowser(FakeContext([lost])), self.inc, ALERT_URL)
        self.assertEqual(res["result"], "LOGIN_REQUIRED")
        self.assertEqual(len(lost.gotos), 1)                                 # no credential entry, no second attempt
        self.assertTrue(self.w.state["incident"]["alarm"])

    def test_recover_refuses_without_a_pending_request(self):
        w, _ = wd()
        lost = FakePage(ALERT_URL)
        self.assertEqual(w.recover(FakeBrowser(FakeContext([lost])), {"action": "NONE"}, ALERT_URL)["result"], "NOT_REQUESTED")
        self.assertEqual(lost.gotos, [])


class Closing(unittest.TestCase):
    def test_only_a_later_fresh_content_read_closes_with_continuity(self):
        w, d = wd()
        w.observe(ok(watermark="2026-11-18T14:48:00+05:30"), T0 - timedelta(minutes=3))
        w.observe(fail(), T0)
        inc = w.observe(fail(), T0 + timedelta(minutes=2))
        w.recover(FakeBrowser(FakeContext([FakePage(ALERT_URL)])), inc, ALERT_URL)
        r = w.observe(ok(watermark="2026-11-18T16:33:00+05:30"), T0 + timedelta(minutes=103))
        self.assertEqual(r["action"], "RECOVERED")
        self.assertIsNone(w.state.get("incident"))
        closed = logs(d)[-1]
        self.assertEqual(closed["outcome"], "RECOVERED")
        self.assertEqual(closed["last_good_watermark_before"], "2026-11-18T14:48:00+05:30")
        self.assertEqual(closed["unread_interval"], [(T0 - timedelta(minutes=3)).isoformat(), (T0 + timedelta(minutes=103)).isoformat()])
        self.assertIn("first-captured", closed["continuity_note"])

    def test_stale_content_does_not_close_the_incident(self):
        w, _ = wd()
        w.observe(ok(watermark="2026-11-18T14:48:00+05:30"), T0 - timedelta(minutes=3))
        w.observe(fail(), T0)
        w.observe(fail(), T0 + timedelta(minutes=2))
        r = w.observe(ok(watermark="2026-11-18T14:40:00+05:30"), T0 + timedelta(minutes=10))   # older than before
        self.assertEqual(r["action"], "STALE_CONTENT")
        self.assertTrue(w.state["incident"]["alarm"])

    def test_later_incident_gets_its_own_single_attempt(self):
        w, _ = wd()
        w.observe(fail(), T0)
        first = w.observe(fail(), T0 + timedelta(minutes=2))
        w.recover(FakeBrowser(FakeContext([FakePage(ALERT_URL)])), first, ALERT_URL)
        w.observe(ok(), T0 + timedelta(minutes=10))
        w.observe(fail(), T0 + timedelta(minutes=60))
        second = w.observe(fail(), T0 + timedelta(minutes=62))
        self.assertEqual(second["action"], "RECOVER")
        self.assertNotEqual(second["incident_id"], first["incident_id"])


class CaptureIntegration(unittest.TestCase):
    """capture_cycle returns the alert-source outcome; the dashboard metadata carries the watchdog status."""

    def test_capture_cycle_summary_distinguishes_source_and_candidate_failures(self):
        import quanttrade_playwright as qp
        from unittest import mock
        from test_capture_candidates import CaptureCycle, Page, RULES
        from playwright.sync_api import Error as PlaywrightError
        cc = CaptureCycle("test_missing_alert_tab_keeps_open_call_rows")
        cc.setUp()
        try:
            s = qp.capture_cycle([("chartink_dashboard", cc.dashboard())], RULES)
            self.assertFalse(s["alert_source_ok"])
            self.assertEqual(s["alert_tabs"], 0)
            alert = Page("https://chartink.com/alert_triggers/all", error=PlaywrightError("Timeout 15000ms exceeded"))
            s = qp.capture_cycle([("chartink_alerts", alert), ("chartink_dashboard", cc.dashboard())], RULES)
            self.assertFalse(s["alert_source_ok"])
            self.assertEqual(s["alert_tabs"], 1)
            self.assertIn("Timeout", s["alert_read_error"])
            self.assertIsNotNone(s["alert_read_started_utc"])
            self.assertIsNotNone(s["alert_read_ended_utc"])
        finally:
            cc.doCleanups()

    def test_watchdog_status_is_recorded_in_dashboard_metadata(self):
        import quanttrade_playwright as qp
        from test_capture_candidates import CaptureCycle, RULES
        cc = CaptureCycle("test_missing_alert_tab_keeps_open_call_rows")
        cc.setUp()
        try:
            qp.capture_cycle([("chartink_dashboard", cc.dashboard())], RULES,
                             watchdog_status={"identity": "ALERT-WATCHDOG-V1", "alarm": True, "incident_id": "i1"})
            item, _ = cc.saved_dashboard()
            self.assertEqual(item["capture_metadata"]["alert_watchdog"]["incident_id"], "i1")
            qp.capture_cycle([("chartink_dashboard", cc.dashboard())], RULES)
            self.assertNotIn("alert_watchdog", cc.saved[-1]["capture_metadata"])   # absent when OFF
        finally:
            cc.doCleanups()


if __name__ == "__main__":
    unittest.main()


# ---------------- Astra review of bf85771 (W1/W2 + lifecycle), 19 Nov 2026 ----------------
def incident(w, t=T0):
    w.observe(fail(), t)
    return w.observe(fail(), t + timedelta(minutes=2))


class W1DedicatedTabOnly(unittest.TestCase):
    def test_external_prefix_host_is_never_navigated(self):                 # Astra reproduction 1
        w, _ = wd()
        page = FakePage("https://chartink.com.example.org/alert_triggers/all")
        res = w.recover(FakeBrowser(FakeContext([page])), incident(w))
        self.assertEqual(page.gotos, [])
        self.assertEqual(res["result"], "NO_DEDICATED_TAB")

    def test_unowned_chartink_screener_is_never_repurposed(self):            # Astra reproduction 2
        w, _ = wd()
        page = FakePage("https://chartink.com/screener/my-research")
        res = w.recover(FakeBrowser(FakeContext([page])), incident(w))
        self.assertEqual(page.gotos, [])
        self.assertEqual(res["result"], "NO_DEDICATED_TAB")
        self.assertTrue(w.status()["alarm"])

    def test_non_https_or_lookalike_hosts_are_not_dedicated(self):
        w, _ = wd()
        pages = [FakePage("http://chartink.com/alert_triggers/all"), FakePage("https://evilchartink.com/alert_triggers/all"),
                 FakePage("https://chartink.com.evil.org/alert_triggers/all"), FakePage("https://chartink.com/alert_triggersX")]
        w.recover(FakeBrowser(FakeContext(pages)), incident(w))
        self.assertEqual([p.gotos for p in pages], [[], [], [], []])

    def test_invalid_destination_is_refused(self):
        w, _ = wd()
        page = FakePage(ALERT_URL)
        res = w.recover(FakeBrowser(FakeContext([page])), incident(w), "https://chartink.com.example.org/alert_triggers/all")
        self.assertEqual(res["result"], "INVALID_DESTINATION")
        self.assertEqual(page.gotos, [])

    def test_landing_off_the_alerts_page_is_not_navigated_ok(self):
        w, _ = wd()
        page = FakePage(ALERT_URL, lands_on="https://chartink.com/screener/other")
        self.assertEqual(w.recover(FakeBrowser(FakeContext([page])), incident(w))["result"], "LANDED_ELSEWHERE")

    def test_opened_tab_needs_exact_chartink_dashboard_context(self):
        w, _ = wd(open_tab=True)
        fake_ctx = FakeContext([FakePage("https://chartink.com.example.org/dashboard/429885")])
        res = w.recover(FakeBrowser(fake_ctx), incident(w))
        self.assertEqual(res["result"], "NO_DEDICATED_TAB")
        self.assertEqual(fake_ctx.opened, [])


class W2ContentMustBeValidated(unittest.TestCase):
    def _alarmed(self):
        w, d = wd()
        w.observe(ok(watermark="2026-11-18T14:48:00+05:30"), T0 - timedelta(minutes=3))
        incident(w)
        return w, d

    def test_missing_watermark_keeps_existing_alarm(self):                   # Astra reproduction 3
        w, _ = self._alarmed()
        r = w.observe(ok(watermark=None), T0 + timedelta(minutes=5))
        self.assertEqual(r["action"], "UNVERIFIED_CONTENT")
        self.assertTrue(w.status()["alarm"])

    def test_unvalidated_read_keeps_alarm(self):
        w, _ = self._alarmed()
        r = w.observe(ok(watermark="2026-11-18T14:55:00+05:30", validated=False), T0 + timedelta(minutes=5))
        self.assertEqual(r["action"], "UNVERIFIED_CONTENT")
        self.assertTrue(w.status()["alarm"])

    def test_naive_unparseable_or_other_session_watermark_keeps_alarm(self):
        for wm in ("2026-11-18T16:00:00", "not-a-time", "2026-11-17T15:20:00+05:30", 12345):
            w, _ = self._alarmed()
            r = w.observe(ok(watermark=wm), T0 + timedelta(minutes=5))     # never raises into capture
            self.assertEqual(r["action"], "UNVERIFIED_CONTENT", wm)
            self.assertTrue(w.status()["alarm"], wm)

    def test_contradictory_session_day_keeps_alarm(self):
        w, _ = self._alarmed()
        r = w.observe(ok(alert_session_day="2026-11-19"), T0 + timedelta(minutes=5))
        self.assertEqual(r["action"], "UNVERIFIED_CONTENT")

    def test_unvalidated_read_never_becomes_the_good_watermark(self):
        w, _ = wd()
        w.observe(ok(watermark="2026-11-18T14:48:00+05:30"), T0 - timedelta(minutes=3))
        w.observe(ok(watermark="2026-11-18T14:49:00+05:30", validated=False), T0 - timedelta(minutes=2))
        self.assertEqual(w.state["last_good"]["watermark"], "2026-11-18T14:48:00+05:30")

    def test_previous_session_watermark_does_not_make_new_session_stale(self):
        w, _ = wd()
        w.observe(ok(watermark="2026-11-17T15:29:00+05:30"), T0 - timedelta(days=1))
        incident(w)
        self.assertEqual(w.observe(ok(watermark="2026-11-18T15:00:00+05:30"), T0 + timedelta(minutes=10))["action"], "RECOVERED")


class CaptureContent(unittest.TestCase):
    """capture_cycle separates transport success from validated current-session content (Astra W2)."""

    def _run(self, metadata):
        import quanttrade_playwright as qp
        from unittest.mock import patch
        import test_capture_candidates as cf
        cc = cf.CaptureCycle("test_missing_alert_tab_keeps_open_call_rows")
        cc.setUp()
        self.addCleanup(cc.doCleanups)
        with patch.object(qp, "day_alert_tables", return_value=([], metadata, "")), \
             patch("captured_streams.alerts", return_value={}):
            s = qp.capture_cycle([("chartink_alerts", cf.Page(aw.ALERT_URL)), ("chartink_dashboard", cc.dashboard())], cf.RULES)
        return s, cc

    def _today(self):
        import quanttrade_playwright as qp
        return datetime.now(qp.IST).date().isoformat()

    def test_stale_session_read_is_not_source_healthy(self):                # Astra reproduction 4
        s, cc = self._run(dict(warnings=["Newest live trigger is not from the current IST session (market closed or stale stream)"],
                               day_selected=False, verified_date="2000-01-01", continuity=False, newest_trigger=None))
        self.assertFalse(s["alert_source_ok"])
        self.assertFalse(s["alert_content_validated"])
        self.assertEqual(aw.category(s["alert_read_error"]), "STALE_SESSION")
        item, _ = cc.saved_dashboard()
        self.assertTrue(item["capture_metadata"]["alert_read_ok"])           # capture/filter behaviour unchanged

    def test_empty_feed_is_not_healthy_and_invents_no_watermark(self):
        s, _ = self._run(dict(warnings=["Newest live trigger is not from the current IST session (market closed or stale stream)"],
                              day_selected=False, verified_date=None, continuity=False, newest_trigger=None))
        self.assertFalse(s["alert_source_ok"])
        self.assertIsNone(s["newest_trigger"])

    def test_validated_current_session_read(self):
        day = self._today()
        s, _ = self._run(dict(warnings=[], day_selected=True, verified_date=day, continuity=True,
                              newest_trigger=day + "T10:00:00+05:30", newest_trigger_source="PAGE"))
        self.assertTrue(s["alert_source_ok"])
        self.assertTrue(s["alert_content_validated"])
        self.assertEqual(s["alert_session_day"], day)

    def test_prior_watermark_fallback_or_gap_is_not_validated(self):
        day = self._today()
        s, _ = self._run(dict(warnings=[], day_selected=True, verified_date=day, continuity=True,
                              newest_trigger=day + "T10:00:00+05:30", newest_trigger_source="PRIOR_WATERMARK"))
        self.assertTrue(s["alert_source_ok"]); self.assertFalse(s["alert_content_validated"])
        s, _ = self._run(dict(warnings=[], day_selected=True, verified_date=day, continuity=False,
                              newest_trigger=day + "T10:00:00+05:30", newest_trigger_source="PAGE"))
        self.assertTrue(s["alert_source_ok"]); self.assertFalse(s["alert_content_validated"])

    def test_reader_marks_where_newest_trigger_came_from(self):
        import inspect
        import quanttrade_playwright as qp
        src = inspect.getsource(qp.day_alert_tables)
        self.assertIn('newest_trigger_source"] = "PAGE"', src)
        self.assertIn('newest_trigger_source"] = "PRIOR_WATERMARK"', src)


class Lifecycle(unittest.TestCase):
    def test_restart_during_recovery_never_navigates_twice(self):
        class Killed(BaseException):
            pass
        w, d = wd()
        decision = incident(w)
        page = FakePage(ALERT_URL, goto_error=Killed())
        with self.assertRaises(Killed):                                       # process dies mid-navigation
            w.recover(FakeBrowser(FakeContext([page])), decision)
        w2 = aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl")
        again = w2.observe(fail(), T0 + timedelta(minutes=4))
        self.assertEqual(again["action"], "ALARM_ONLY")
        page2 = FakePage(ALERT_URL)
        self.assertEqual(w2.recover(FakeBrowser(FakeContext([page2])), decision)["result"], "NOT_REQUESTED")
        self.assertEqual((len(page.gotos), page2.gotos), (1, []))
        self.assertEqual(w2.status()["recovery_result"], "INTERRUPTED")

    def test_invalid_state_never_authorises_navigation(self):
        d = Path(tempfile.mkdtemp())
        (d / "state.json").write_text("{not json")
        w = aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl")
        r1 = w.observe(fail(), T0); r2 = w.observe(fail(), T0 + timedelta(minutes=2))
        self.assertEqual((r1["action"], r2["action"]), ("STATE_INVALID", "STATE_INVALID"))
        self.assertTrue(w.status()["alarm"])
        page = FakePage(ALERT_URL)
        self.assertEqual(w.recover(FakeBrowser(FakeContext([page])), dict(r2, action="RECOVER"))["result"], "NOT_REQUESTED")
        self.assertEqual(page.gotos, [])
        self.assertEqual((d / "state.json").read_text(), "{not json")        # preserved for diagnosis
        self.assertEqual(w.observe(ok(), T0 + timedelta(minutes=4))["action"], "STATE_INVALID")

    def test_non_dict_state_is_invalid(self):
        d = Path(tempfile.mkdtemp())
        (d / "state.json").write_text("[1, 2]")
        w = aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl")
        self.assertEqual(w.observe(fail(), T0)["action"], "STATE_INVALID")

    def test_persistence_failure_blocks_recovery(self):
        d = Path(tempfile.mkdtemp())
        w = aw.AlertWatchdog(enabled=True, state_path=d / "sub" / "state.json", log_path=d / "log.jsonl")
        (d / "sub").write_text("x")                                           # now a file where a directory is needed
        w.observe(fail(), T0)
        r = w.observe(fail(), T0 + timedelta(minutes=2))                      # never raises into capture
        self.assertEqual(r["action"], "ALARM_ONLY")
        self.assertTrue(r["persist_failed"])
        page = FakePage(ALERT_URL)
        self.assertEqual(w.recover(FakeBrowser(FakeContext([page])), dict(r, action="RECOVER"))["result"], "NOT_REQUESTED")
        self.assertEqual(page.gotos, [])

    def test_claim_persist_failure_blocks_navigation(self):
        w, d = wd()
        decision = incident(w)
        w.state_path = d / "nofile" / "x" / "state.json"
        (d / "nofile").write_text("x")
        page = FakePage(ALERT_URL)
        self.assertEqual(w.recover(FakeBrowser(FakeContext([page])), decision)["result"], "NOT_ATTEMPTED_PERSIST_FAILED")
        self.assertEqual(page.gotos, [])

    def test_no_recognised_tabs_still_reaches_the_watchdog(self):
        import sys as _sys
        from unittest import mock
        import quanttrade_playwright as qp
        d = Path(tempfile.mkdtemp())
        w = aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl")
        browser = FakeBrowser(FakeContext([FakePage("https://example.org/unrelated")]))

        class PW:
            def __enter__(self):
                return mock.Mock(chromium=mock.Mock(connect_over_cdp=lambda cdp: browser))

            def __exit__(self, *a):
                return False
        with mock.patch.object(_sys, "argv", ["qp", "capture"]), mock.patch.object(qp, "init_database"), \
                mock.patch.object(qp, "sync_playwright", PW), mock.patch.object(aw, "from_env", return_value=w):
            with self.assertRaises(SystemExit):
                qp.main()
        rec = logs(d)[-1]
        self.assertEqual((rec["category"], rec["consecutive_failures"]), ("NO_RECOGNISED_TAB", 1))

    def test_watchdog_errors_never_raise_into_capture(self):
        import quanttrade_playwright as qp

        class Boom:
            enabled = True

            def observe(self, *a):
                raise RuntimeError("bug")
        self.assertIsNone(qp.watchdog_cycle(Boom(), {"alert_source_ok": False}, FakeBrowser()))


# ---------------- Astra review of 4c0c955 (R1 nested state, R2 future evidence), 19 Nov 2026 ----------------
NESTED_BAD = [
    {"consecutive_failures": 2, "incident": {"alarm": True}, "last_good": None},                       # missing id
    {"consecutive_failures": 2, "incident": {"id": "abc", "opened_utc": "2026-11-18T09:00:00+00:00", "alarm": True,
                                            "recovery_requested": False, "recovery_result": None,
                                            "categories": "TIMEOUT"}, "last_good": None},              # categories type
    {"consecutive_failures": 2, "incident": {"id": 7, "opened_utc": "x", "alarm": "yes", "recovery_requested": False,
                                            "recovery_result": None, "categories": []}, "last_good": None},
    {"consecutive_failures": 0, "incident": None, "last_good": {"watermark": 5}},                        # last_good
    {"consecutive_failures": 0, "incident": None, "last_good": {"cycle_utc": "2026-11-18T09:00:00+00:00"}},
    {"consecutive_failures": True, "incident": None, "last_good": None},                                 # bool is not int
    {"consecutive_failures": -1, "incident": None, "last_good": None},
]


class R1NestedState(unittest.TestCase):
    def _w(self, raw):
        d = Path(tempfile.mkdtemp())
        p = d / "state.json"
        p.write_bytes(raw)
        return aw.AlertWatchdog(enabled=True, state_path=p, log_path=d / "log.jsonl"), p, raw

    def _assert_invalid(self, w, p, raw):
        st = w.status()                                                     # never raises
        self.assertTrue(st["alarm"]); self.assertTrue(st.get("state_invalid"))
        r1 = w.observe(fail(), T0); r2 = w.observe(fail(), T0 + timedelta(minutes=2))
        self.assertEqual((r1["action"], r2["action"]), ("STATE_INVALID", "STATE_INVALID"))
        page = FakePage(ALERT_URL)
        self.assertEqual(w.recover(FakeBrowser(FakeContext([page])), {"action": "RECOVER", "incident_id": "abc"})["result"],
                         "NOT_REQUESTED")
        self.assertEqual(page.gotos, [])
        self.assertEqual(p.read_bytes(), raw)                                # preserved

    def test_nested_invalid_states_are_alarmed_and_preserved(self):
        for bad in NESTED_BAD:
            with self.subTest(bad=bad):
                self._assert_invalid(*self._w(json.dumps(bad).encode()))

    def test_invalid_encoding_is_state_invalid(self):
        self._assert_invalid(*self._w(b"\xff\xfe\x00garbage"))

    def test_valid_saved_state_round_trips(self):
        w, d = wd()
        w.observe(ok(), T0 - timedelta(minutes=5))
        incident(w)
        w2 = aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl")
        self.assertFalse(w2.state.get("state_invalid"))
        self.assertTrue(w2.status()["alarm"])

    def test_status_is_fail_safe_even_on_unexpected_state(self):
        w, _ = wd()
        w.state = {"incident": object()}                                    # corrupted in memory
        st = w.status()
        self.assertTrue(st["alarm"]); self.assertIn("status_error", st)

    def test_main_still_captures_with_nested_invalid_state(self):
        import sys as _sys
        from unittest import mock
        import quanttrade_playwright as qp
        d = Path(tempfile.mkdtemp())
        (d / "state.json").write_text(json.dumps(NESTED_BAD[0]))
        w = aw.AlertWatchdog(enabled=True, state_path=d / "state.json", log_path=d / "log.jsonl")
        browser = FakeBrowser(FakeContext([FakePage(ALERT_URL), FakePage("https://chartink.com/dashboard/429885")]))
        seen = {}

        def fake_capture(pages, rules, watchdog_status=None):
            seen["status"] = watchdog_status
            return dict(alert_source_ok=False, alert_read_error="alert snapshot raised: Timeout", alert_tabs=1)

        class PW:
            def __enter__(self):
                return mock.Mock(chromium=mock.Mock(connect_over_cdp=lambda cdp: browser))

            def __exit__(self, *a):
                return False
        with mock.patch.object(_sys, "argv", ["qp", "capture"]), mock.patch.object(qp, "init_database"), \
                mock.patch.object(qp, "sync_playwright", PW), mock.patch.object(aw, "from_env", return_value=w), \
                mock.patch.object(qp, "capture_cycle", side_effect=fake_capture), \
                mock.patch.object(qp, "write_audit_report", return_value="r"):
            qp.main()
        self.assertTrue(seen["status"]["state_invalid"])                     # capture ran, status recorded
        self.assertEqual(logs(d)[-1]["action"], "STATE_INVALID")

    def test_main_still_captures_when_watchdog_construction_fails(self):
        import sys as _sys
        from unittest import mock
        import quanttrade_playwright as qp
        browser = FakeBrowser(FakeContext([FakePage(ALERT_URL)]))
        seen = {}

        class PW:
            def __enter__(self):
                return mock.Mock(chromium=mock.Mock(connect_over_cdp=lambda cdp: browser))

            def __exit__(self, *a):
                return False
        with mock.patch.object(_sys, "argv", ["qp", "capture"]), mock.patch.object(qp, "init_database"), \
                mock.patch.object(qp, "sync_playwright", PW), mock.patch.object(aw, "from_env", side_effect=ValueError("bad N")), \
                mock.patch.object(qp, "capture_cycle", side_effect=lambda p, r, watchdog_status=None: seen.setdefault("s", watchdog_status) or {}), \
                mock.patch.object(qp, "write_audit_report", return_value="r"):
            qp.main()
        self.assertEqual(seen["s"]["identity"], aw.IDENTITY)
        self.assertTrue(seen["s"]["alarm"]); self.assertIn("watchdog_error", seen["s"])


class R2FutureEvidence(unittest.TestCase):
    def _alarmed(self):
        w, d = wd()
        w.observe(ok(watermark=(T0 - timedelta(minutes=1)).isoformat()), T0)
        w.observe(fail(), T0 + timedelta(minutes=1))
        w.observe(fail(), T0 + timedelta(minutes=2))
        return w

    def test_future_watermark_cannot_close_existing_incident(self):             # Astra reproduction
        w = self._alarmed()
        now = T0 + timedelta(minutes=3)
        r = w.observe(ok(watermark=(now + timedelta(hours=1)).isoformat()), now)
        self.assertEqual(r["action"], "UNVERIFIED_CONTENT")
        self.assertIn("future", r["unverified_reason"])
        self.assertTrue(w.status()["alarm"])

    def test_skew_boundary_is_exact(self):
        now = T0 + timedelta(minutes=3)
        w = self._alarmed()
        r = w.observe(ok(watermark=(now + timedelta(seconds=aw.FUTURE_SKEW_S + 1)).isoformat()), now)
        self.assertEqual(r["action"], "UNVERIFIED_CONTENT")
        w = self._alarmed()
        r = w.observe(ok(watermark=(now + timedelta(seconds=aw.FUTURE_SKEW_S)).isoformat()), now)
        self.assertEqual(r["action"], "RECOVERED")
        self.assertEqual(aw.FUTURE_SKEW_S, 60)                               # recorded policy, not silent

    def test_bound_uses_read_end_not_later_observation(self):
        w = self._alarmed()
        now = T0 + timedelta(minutes=10)
        read_end = T0 + timedelta(minutes=3)
        r = w.observe(ok(watermark=(read_end + timedelta(minutes=5)).isoformat(),
                         alert_read_started_utc=(read_end - timedelta(seconds=5)).isoformat(),
                         alert_read_ended_utc=read_end.isoformat()), now)
        self.assertEqual(r["action"], "UNVERIFIED_CONTENT")

    def test_cross_offset_comparison(self):
        w = self._alarmed()
        now = T0 + timedelta(minutes=3)                                      # 14:54:43 IST
        utc_trigger = (now - timedelta(minutes=1)).astimezone(timezone.utc).isoformat()
        self.assertEqual(w.observe(ok(watermark=utc_trigger), now)["action"], "RECOVERED")

    def test_contradictory_read_times_keep_alarm(self):
        now = T0 + timedelta(minutes=3)
        for kw in (dict(alert_read_started_utc=now.isoformat(), alert_read_ended_utc=(now - timedelta(minutes=1)).isoformat()),
                   dict(alert_read_ended_utc=(now + timedelta(minutes=5)).isoformat()),
                   dict(alert_read_ended_utc="garbage"),
                   dict(alert_read_ended_utc="2026-11-18T09:20:00")):              # naive
            w = self._alarmed()
            with self.subTest(kw=kw):
                r = w.observe(ok(watermark=(T0 + timedelta(minutes=1)).isoformat(), **kw), now)
                self.assertEqual(r["action"], "UNVERIFIED_CONTENT")
                self.assertTrue(w.status()["alarm"])

    def test_future_evidence_never_becomes_good_watermark(self):
        w, _ = wd()
        w.observe(ok(watermark=(T0 + timedelta(hours=2)).isoformat()), T0)
        self.assertIsNone(w.state["last_good"])
