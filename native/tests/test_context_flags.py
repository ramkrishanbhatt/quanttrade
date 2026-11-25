"""Card news star: latest recent company item per symbol, from the local caches only. Display only, no rule effect."""
import unittest
from datetime import timedelta
from types import SimpleNamespace

from qtn import native_context as C
from qtn.ledger import Ledger
from qtn.news import SCHEMA
from tests.test_native_context import MEMBERS, NOW, XML, events

OTHER = {"symbol": "OTHERCO", "name": "Other Company Limited", "instrument_key": "NSE_EQ|OTHER"}


def runtime(store=None):
    ledger = Ledger(":memory:")
    ledger.db.executescript(SCHEMA)
    service = SimpleNamespace(store=store) if store else None
    desk = SimpleNamespace(by_symbol={m["symbol"]: m for m in MEMBERS + [OTHER]})
    return SimpleNamespace(desk=desk, ledger=ledger, context=service)


def upstox(rt, key, heading, published, received):
    rt.ledger.db.execute("INSERT INTO news_items VALUES(?,?,?,?,?,?,?)",
                         (key, int(published.timestamp() * 1000), heading, "https://upstox.com/news/x", "",
                          received.isoformat(), "Upstox"))


class ContextFlags(unittest.TestCase):
    def test_star_only_for_symbols_with_recent_company_item(self):
        store = C.ContextStore(":memory:")
        store.add(events())  # TESTCO filing published 03:30 UTC, received 05:00 UTC
        v = C.context_flags(runtime(store), ["TESTCO", "OTHERCO"], now=NOW + timedelta(minutes=5))
        self.assertEqual(set(v["flags"]), {"TESTCO"})
        f = v["flags"]["TESTCO"]
        self.assertEqual(f["headline"], "Test Company Limited")
        self.assertIn("RESULTS", f["spark_note"])
        self.assertIn("UNKNOWN", f["sentiment"])
        self.assertTrue(v["rule_effect"].startswith("NONE"))

    def test_newest_of_upstox_and_filings_wins_and_is_counted(self):
        store = C.ContextStore(":memory:")
        store.add(events())
        rt = runtime(store)
        upstox(rt, "NSE_EQ|TEST", "Board approves fundraise", NOW, NOW + timedelta(minutes=1))
        f = C.context_flags(rt, ["TESTCO"], now=NOW + timedelta(minutes=5))["flags"]["TESTCO"]
        self.assertEqual(f["headline"], "Board approves fundraise")
        self.assertEqual(f["source"], "Upstox")
        self.assertEqual(f["count"], 2)

    def test_old_future_macro_and_unknown_symbols_never_flag(self):
        store = C.ContextStore(":memory:")
        store.add(events())
        store.add(C.parse_feed("bbc_world", XML.replace(b"Financial results", b"Crude oil prices"), NOW, C.SymbolMap(MEMBERS)))
        rt = runtime(store)
        upstox(rt, "NSE_EQ|OTHER", "Received later", NOW, NOW + timedelta(hours=1))
        self.assertEqual(C.context_flags(rt, ["TESTCO"], now=NOW + timedelta(hours=30))["flags"], {})
        self.assertEqual(C.context_flags(rt, ["OTHERCO", "NOPE", "bad sym!"], now=NOW)["flags"], {})

    def test_works_without_public_context_worker(self):
        rt = runtime()
        upstox(rt, "NSE_EQ|TEST", "Order win", NOW, NOW)
        self.assertEqual(C.context_flags(rt, ["TESTCO"], now=NOW)["flags"]["TESTCO"]["headline"], "Order win")

    def test_symbol_list_is_bounded(self):
        self.assertLessEqual(len(C.context_flags(runtime(), ["TESTCO"] * 500, now=NOW)["checked"]), C.FLAG_MAX_SYMBOLS)


if __name__ == "__main__":
    unittest.main()
