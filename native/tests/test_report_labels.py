"""REPORT-LABELS-V1: EOD/tile label corrections (no value, rule or ledger change).

1. `first_observation` was the OLDEST of each symbol's LATEST quote recv - not the session's first observation. It is
   kept as a legacy alias; the honest names `oldest_latest_quote_recv` and `session_live_since` are added.
2. The EOD Core table's single "Booked net" column was cumulative; it is split into TODAY and CUMULATIVE columns.
"""
import html
import unittest
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
E = lambda v: html.escape("—" if v is None else str(v))


class QuoteTimeFields(unittest.TestCase):
    def _desk(self, live_since):
        return SimpleNamespace(quotes={"A": {"recv": "2026-11-19T10:05:00+05:30"},
                                       "B": {"recv": "2026-11-19T15:29:00+05:30"}}, live_since=live_since)

    def test_legacy_alias_kept_and_honest_names_added(self):
        from qtn.eod import quote_time_fields
        f = quote_time_fields(self._desk(datetime(2026, 11, 19, 9, 20, tzinfo=IST)))
        self.assertEqual(f["first_observation"], "2026-11-19T10:05:00+05:30")          # unchanged value (legacy)
        self.assertEqual(f["oldest_latest_quote_recv"], f["first_observation"])
        self.assertEqual(f["session_live_since"], "2026-11-19T09:20:00+05:30")
        self.assertIn("legacy alias", f["first_observation_note"])
        self.assertIn("not the session's first observation", f["first_observation_note"])

    def test_never_live_and_no_quotes_are_none(self):
        from qtn.eod import quote_time_fields
        f = quote_time_fields(SimpleNamespace(quotes={}, live_since=None))
        self.assertIsNone(f["first_observation"]); self.assertIsNone(f["oldest_latest_quote_recv"])
        self.assertIsNone(f["session_live_since"])


class CoreTable(unittest.TestCase):
    acct = {"arm": "intraday_long", "method": "score", "config_hash": "abcdef123456", "entries_today": 2, "open": 1,
            "open_notional": 5000, "booked_net": -120.5, "booked_net_today": 30.25, "net_estimate": -90}

    def test_today_and_cumulative_columns(self):
        from qtn.eod import core_table_html
        h = core_table_html({"accounts": [self.acct], "status": "PROVISIONAL"}, E)
        self.assertIn("<th>Booked net TODAY</th>", h)
        self.assertIn("<th>Booked net CUMULATIVE</th>", h)
        self.assertNotIn("<th>Booked net</th>", h)
        self.assertIn("<td>30.25</td><td>-120.5</td>", h)                             # today, then cumulative

    def test_missing_today_is_unknown_not_cumulative(self):
        from qtn.eod import core_table_html
        a = dict(self.acct); a.pop("booked_net_today")
        h = core_table_html({"accounts": [a]}, E)
        self.assertIn("<td>UNKNOWN</td><td>-120.5</td>", h)


if __name__ == "__main__":
    unittest.main()
