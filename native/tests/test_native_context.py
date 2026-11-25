"""Offline source, causality, isolation and storage regressions. No real account or network."""
import json
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qtn import native_context as C
from qtn.news import NewsCollector, SCHEMA, articles_for
from qtn.ledger import Ledger

NOW = datetime(2026, 11, 14, 5, tzinfo=timezone.utc)
MEMBERS = [{"symbol": "TESTCO", "name": "Test Company Limited", "instrument_key": "NSE_EQ|TEST"}]
XML = b'''<rss><channel><item><title>Test Company Limited</title>
<link>https://nsearchives.nseindia.com/corporate/TESTCO_result.pdf</link>
<description>Financial results | SUBJECT: Results</description>
<pubDate>14-Nov-2026 09:00:00</pubDate></item></channel></rss>'''


def events(raw=XML, recv=NOW):
    return C.parse_feed("nse_announcements", raw, recv, C.SymbolMap(MEMBERS))


class SourceParsing(unittest.TestCase):
    def test_nse_naive_publication_is_ist_not_host_timezone(self):
        e = events()[0]
        self.assertEqual(e["published_at"], "2026-11-14T03:30:00+00:00")
        self.assertEqual(e["symbol"], "TESTCO")
        self.assertIn("RESULTS / EARNINGS", e["topics"])

    def test_exact_name_can_map_when_link_is_generic(self):
        x = XML.replace(b"corporate/TESTCO_result.pdf", b"listing/results")
        self.assertEqual(events(x)[0]["symbol"], "TESTCO")

    def test_unresolved_is_not_guessed_from_text(self):
        x = XML.replace(b"Test Company Limited", b"Other Company").replace(b"TESTCO_result", b"OTHER_result")
        self.assertEqual(events(x)[0]["symbol"], "")

    def test_ambiguous_company_alias_is_unknown(self):
        mapping = C.SymbolMap(MEMBERS + [{"symbol": "OTHER", "name": "Test Company Ltd"}])
        self.assertEqual(mapping.resolve("Test Company Ltd", "https://www.nseindia.com/results")[0], "")

    def test_future_publication_is_not_usable(self):
        self.assertEqual(events(XML.replace(b"09:00:00", b"23:00:00")), [])

    def test_missing_date_is_visible_unknown_not_entry_evidence(self):
        e = events(XML.replace(b"14-Nov-2026 09:00:00", b"bad"))[0]
        self.assertFalse(C.annotate(e, NOW, NOW)["entry_evidence"])

    def test_markup_not_executable_text_and_bad_link_is_rejected(self):
        self.assertNotIn("<script", C.text("<script>alert(1)</script>"))
        self.assertEqual(events(XML.replace(b"https://nsearchives.nseindia.com/corporate/TESTCO_result.pdf", b"javascript:alert(1)")), [])

    def test_reject_entity_expansion(self):
        with self.assertRaises(ValueError):
            events(b'<!DOCTYPE rss [<!ENTITY bomb "x">]><rss/>')

    def test_bounded_xml(self):
        with self.assertRaises(ValueError):
            events(b" " * (C.MAX_BYTES + 1))

    def test_macro_is_not_attached_as_company_fact(self):
        xml = XML.replace(b"Financial results", b"Crude oil prices and military conflict")
        e = C.parse_feed("bbc_world", xml, NOW, C.SymbolMap(MEMBERS))[0]
        self.assertEqual(e["scope"], "macro")
        self.assertEqual(e["symbol"], "")
        self.assertIn("UNVERIFIED", e["event_impact"])

    def test_filing_period_is_retained_but_no_numeric_fact_invented(self):
        e = events(XML.replace(b"Financial results", b"PERIOD ENDED: 30-Sep-2026 | Financial results"))[0]
        self.assertEqual(e["filing_metadata"]["period_ended"], "30-Sep-2026")
        self.assertNotIn("eps", e)

    def test_same_document_changed_text_gets_new_identity(self):
        self.assertNotEqual(events()[0]["id"], events(XML.replace(b"Financial results", b"Revised financial results"))[0]["id"])


class TimingAndStorage(unittest.TestCase):
    def setUp(self):
        self.store = C.ContextStore(":memory:")

    def test_first_receipt_never_backdated_by_redownload(self):
        self.store.add(events())
        self.store.add(events(recv=NOW + timedelta(hours=1)))
        self.assertEqual(self.store.items("TESTCO", NOW + timedelta(hours=2))[0]["received_at"], NOW.isoformat())

    def test_published_before_but_received_after_entry_not_justification(self):
        e = events()[0]
        self.assertFalse(C.annotate(e, NOW, NOW - timedelta(minutes=1))["entry_evidence"])
        self.assertTrue(C.annotate(e, NOW, NOW)["entry_evidence"])

    def test_asof_read_excludes_later_receipts(self):
        self.store.add(events())
        self.assertEqual(self.store.items("TESTCO", NOW - timedelta(seconds=1)), [])

    def test_other_stock_does_not_get_company_news(self):
        self.store.add(events())
        self.assertEqual(self.store.items("OTHER", NOW), [])

    def test_expiry_is_not_a_claim_of_negative_news(self):
        e = C.annotate(events()[0], NOW + timedelta(days=2), NOW)
        self.assertTrue(e["expired"])
        self.assertIn("UNKNOWN", e["polarity"])

    def test_capacity_is_visible_and_atomic_no_deletion(self):
        store = C.ContextStore(":memory:", max_rows=1)
        with self.assertRaisesRegex(RuntimeError, "CAPACITY"):
            store.add(events() + events(XML.replace(b"Financial results", b"Revised results")))
        self.assertEqual(store.items("TESTCO", NOW), [])

    def test_naive_decision_is_refused(self):
        with self.assertRaises(ValueError):
            C.annotate(events()[0], NOW.replace(tzinfo=None))


class Service(unittest.TestCase):
    def setUp(self):
        self.store = C.ContextStore(":memory:")
        self.fake = SimpleNamespace(fetch=lambda source: XML)
        self.s = C.ContextService(self.store, MEMBERS, transport=self.fake, clock=lambda: NOW)

    def test_poll_records_real_receipt_and_no_network_on_snapshot(self):
        self.s.poll_public()
        self.s.transport.fetch = lambda _: self.fail("GET view must not fetch remotely")
        v = self.s.snapshot("TESTCO", NOW)
        self.assertTrue(v["company"])
        self.assertFalse(v["browser_required"])
        self.assertEqual(v["rule_effect"].split(" ")[0], "NONE")
        self.assertEqual(v["fundamentals"]["facts"], [])

    def test_macro_items_cannot_push_company_filings_out_of_view(self):
        self.store.add(events())
        for i in range(40):
            raw = XML.replace(b"Financial results", ("Crude oil prices " + str(i)).encode())
            self.store.add(C.parse_feed("bbc_world", raw, NOW, C.SymbolMap(MEMBERS)))
        view = self.s.snapshot("TESTCO", NOW)
        self.assertEqual(len(view["company"]), 1)
        self.assertEqual(len(view["macro"]), 8)

    def test_retry_after_longer_than_backoff_is_respected(self):
        from urllib.error import HTTPError
        def fail(_):
            raise HTTPError("https://example.org", 429, "rate", {"Retry-After": "7200"}, None)
        self.s.transport.fetch = fail
        self.s.poll_public()
        self.assertTrue(all(datetime.fromisoformat(v["next_due"]) >= NOW + timedelta(hours=2)
                            for v in self.s.state.values()))

    def test_upstox_exception_does_not_skip_public_feeds(self):
        stop = threading.Event()
        self.s.news = SimpleNamespace(maybe_poll=lambda _: (_ for _ in ()).throw(RuntimeError("no")))
        original = self.s.poll_public
        def poll():
            original()
            stop.set()
        self.s.poll_public = poll
        self.s.start(stop)
        self.s.thread.join(3)
        self.assertEqual(self.s.state["nse_results"]["status"], "OK")
        self.assertEqual(self.s.state["upstox_worker"]["status"], "UNAVAILABLE")

    def test_failed_feed_isolated_and_backoff_bounded(self):
        def fail(_):
            raise RuntimeError("secret=do-not-record")
        self.s.transport.fetch = fail
        self.s.poll_public()
        v = self.s.snapshot("TESTCO", NOW)
        self.assertTrue(all(x["status"] == "UNAVAILABLE" for x in v["sources"].values()))
        self.assertNotIn("do-not-record", json.dumps(v))

    def test_unknown_symbol_is_not_fuzzily_mapped(self):
        with self.assertRaises(ValueError):
            self.s.snapshot("TE", NOW)

    def test_not_yet_due_has_no_second_request(self):
        self.s.poll_public()
        self.s.transport.fetch = lambda _: self.fail("not due")
        self.s.poll_public(NOW)


class UpstoxTimingAndCoverage(unittest.TestCase):
    def test_rotate_beyond_first_thirty_positions_without_starving_candidates(self):
        ledger = Ledger(":memory:")
        positions = {str(i): {"instrument_key": "K" + str(i)} for i in range(75)}
        calls = {str(i): {"instrument_key": "C" + str(i), "candidate_kind": "CALL"} for i in range(40)}
        desk = SimpleNamespace(lock=threading.RLock(), runners=[SimpleNamespace(positions=positions, calls=calls)])
        n = NewsCollector(None, ledger, desk)
        batches = [n.watch_keys() for _ in range(5)]
        self.assertTrue(all(len(b) <= 30 and len(b) == len(set(b)) for b in batches))
        seen = set(k for b in batches for k in b)
        self.assertTrue(all("K" + str(i) in seen for i in range(75)))
        self.assertTrue(all("C" + str(i) in seen for i in range(40)))

    def test_upstox_receipt_after_entry_is_never_entry_evidence(self):
        ledger = Ledger(":memory:")
        ledger.db.executescript(SCHEMA)
        ledger.db.execute("INSERT INTO news_items VALUES(?,?,?,?,?,?,?)",
                          ("K", int((NOW - timedelta(hours=1)).timestamp() * 1000), "Results", "https://upstox.com/news/x", "", NOW.isoformat(), "Upstox"))
        a = articles_for(ledger, "K", (NOW - timedelta(minutes=1)).isoformat(), now=NOW)
        self.assertFalse(a[0]["entry_evidence"])
        self.assertEqual(articles_for(ledger, "K", now=NOW - timedelta(seconds=1)), [])

    def test_http_context_read_does_not_require_browser_or_portfolio(self):
        ledger = Ledger(":memory:")
        rt = SimpleNamespace(desk=SimpleNamespace(by_symbol={"TESTCO": MEMBERS[0]}), ledger=ledger)
        v = C.context_view(rt, "TESTCO", now=NOW)
        self.assertFalse(v["browser_required"])
        self.assertEqual(v["upstox"], [])
        with self.assertRaises(ValueError):
            C.context_view(rt, "TESTCO", "2026-11-14T10:00:00", now=NOW)

    def test_engine_does_not_poll_news_when_background_context_runs(self):
        src = (Path(__file__).parents[1] / "qtn/app.py").read_text()
        self.assertIn('if self.news and self.context is None:', src)
        source = (Path(__file__).parents[1] / "qtn/native_context.py").read_text()
        for forbidden in ("playwright", "selenium", "from .engine", "place_order", "portfolio("):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()


class ClaudeReviewFixes(unittest.TestCase):
    """CLAUDE_REVIEW.md F1-F3, F5: each test failed before its fix."""
    UNRESOLVED = XML.replace(b"Test Company Limited", b"Other Company").replace(b"TESTCO_result", b"OTHER_result")

    def macro(self, words="Crude oil prices", recv=NOW):
        return C.parse_feed("bbc_world", XML.replace(b"Financial results", words.encode()), recv, C.SymbolMap(MEMBERS))

    def test_f1_macro_never_labelled_entry_evidence(self):
        e = C.annotate(self.macro()[0], NOW, NOW + timedelta(minutes=1) - timedelta(minutes=1))
        self.assertFalse(e["entry_evidence"])
        self.assertNotIn("ENTRY", e["timing"].replace("not stock evidence", ""))
        self.assertIn("GENERAL CONTEXT", e["timing"])

    def test_f2_unresolved_filings_cannot_hide_macro(self):
        store = C.ContextStore(":memory:")
        s = C.ContextService(store, MEMBERS, transport=SimpleNamespace(fetch=lambda _: XML), clock=lambda: NOW)
        store.add(self.macro(recv=NOW - timedelta(hours=1)))
        for i in range(10):  # newer unresolved company filings, inserted directly (older stores may hold them)
            store.add(C.parse_feed("nse_announcements", self.UNRESOLVED.replace(b"Other Company", f"Other {i}".encode())
                                   .replace(b"09:00:00", b"10:00:00"),
                                   NOW, C.SymbolMap(MEMBERS)))
        self.assertEqual(len(s.snapshot("TESTCO", NOW)["macro"]), 1)

    def test_f3_unresolved_company_items_not_stored_but_counted(self):
        store = C.ContextStore(":memory:", max_rows=1)
        s = C.ContextService(store, MEMBERS, transport=SimpleNamespace(
            fetch=lambda src: self.UNRESOLVED if src.startswith("nse") else b"<rss><channel/></rss>"), clock=lambda: NOW)
        s.poll_public()
        self.assertEqual(store.count(), 0)
        self.assertEqual(s.state["nse_announcements"]["unresolved_symbols"], 1)
        s.transport.fetch = lambda _: XML
        s.state = {k: dict(v, next_due=None) for k, v in s.state.items()}
        s.poll_public()
        self.assertEqual(len(s.snapshot("TESTCO", NOW)["company"]), 1)

    def test_f3_capacity_is_reported_in_snapshot(self):
        store = C.ContextStore(":memory:", max_rows=1)
        s = C.ContextService(store, MEMBERS, transport=SimpleNamespace(fetch=lambda _: XML), clock=lambda: NOW)
        store.add(self.macro())
        s.poll_public()
        v = s.snapshot("TESTCO", NOW)
        self.assertTrue(v["capacity"]["reached"])
        self.assertEqual(v["sources"]["nse_announcements"]["error"], "ContextCapacityReached")

    def test_f5_context_is_off_unless_owner_enables_it(self):
        from qtn.config import Config
        with patch("qtn.config._load_dotenv", return_value={}):
            self.assertFalse(Config(env={}).native_context_enabled)
            self.assertTrue(Config(env={"QTN_NATIVE_CONTEXT_ENABLED": "1"}).native_context_enabled)

