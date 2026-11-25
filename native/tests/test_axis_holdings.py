"""Axis holdings bridge: Chartink's captured Axis portfolio page -> Native holdings_<date>.csv. Fictional data only."""
import csv
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from qtn import axis_holdings as A

HEAD = ["Overall P&L", "-1,000.00", "(1.00%)", "Today's P&L", "+50", "(0.10%)", "Invested", "₹3,10,000.00",
        "All (2)", "Stocks (2)", "ETF (0)", "SORT & FILTER", "Scrip Name", "LTP", "Qty", "Avg Price",
        "Invested Value", "Current Value", "Overall P&L", "Today's P&L"]
ROW_A = ["ALPHACO", "1,000.00", "100", "1,050.5", "₹1,05,050.00", "1,00,000.00", "-5,050.00", "(4.81%)", "+100.00", "(0.10%)"]
ROW_B = ["BETA-CO", "205.00", "1000", "204.95", "₹2,04,950.00", "2,05,000.00", "+50.00", "(0.02%)", "-50.00", "(0.02%)"]
CAPTURED = datetime(2026, 11, 16, 4, 8, tzinfo=timezone.utc)   # 09:38 IST
NOW = datetime(2026, 11, 16, 4, 30, tzinfo=timezone.utc)


def text(*rows, head=HEAD):
    return "\n".join(head + [x for r in rows for x in r] + ["Pledge Stocks for Instant Liquidity!"])


class Parse(unittest.TestCase):
    def test_rows_and_reconciliation(self):
        h = A.parse(text(ROW_A, ROW_B))
        self.assertEqual([(r["symbol"], r["quantity"], r["average_price"]) for r in h["rows"]],
                         [("ALPHACO", 100, 1050.5), ("BETA-CO", 1000, 204.95)])
        self.assertEqual(h["expected"], 2)
        self.assertAlmostEqual(h["invested_total"], 310000.0)

    def test_exact_average_from_invested_value_not_display_rounding(self):
        row = ["GAMMA", "100.00", "3", "33.33", "₹100.00", "300.00", "+200.00", "(200.00%)", "0.00", "(0.00%)"]
        head = [x.replace("₹3,10,000.00", "₹100.00").replace("(2)", "(1)") for x in HEAD]
        h = A.parse(text(row, head=head))
        self.assertEqual(h["rows"][0]["average_price"], 33.3333)
        self.assertEqual(A.validate(h, CAPTURED, NOW), [])

    def test_badge_line_between_rows_is_skipped_not_truncating(self):
        h = A.parse(text(ROW_A, ["Recommendation"] + ROW_B))
        self.assertEqual(len(h["rows"]), 2)

    def test_validate_accepts_complete_fresh_capture(self):
        self.assertEqual(A.validate(A.parse(text(ROW_A, ROW_B)), CAPTURED, NOW), [])

    def test_missing_row_is_refused(self):
        problems = A.validate(A.parse(text(ROW_A)), CAPTURED, NOW)
        self.assertTrue(any("expected 2" in p for p in problems))

    def test_invested_mismatch_is_refused(self):
        bad = list(ROW_B); bad[4] = "₹2,14,950.00"    # row total no longer reconciles with the page total
        self.assertTrue(any("invested" in p for p in A.validate(A.parse(text(ROW_A, bad)), CAPTURED, NOW)))

    def test_row_average_inconsistent_with_its_invested_value_is_refused(self):
        bad = list(ROW_B); bad[3] = "214.95"          # shifted/garbled average
        self.assertTrue(any("displayed average" in p for p in A.validate(A.parse(text(ROW_A, bad)), CAPTURED, NOW)))

    def test_stale_capture_is_refused(self):
        old = datetime(2026, 11, 14, 4, 0, tzinfo=timezone.utc)
        self.assertTrue(any("old" in p for p in A.validate(A.parse(text(ROW_A, ROW_B)), old, NOW)))

    def test_unrecognised_page_is_refused(self):
        self.assertTrue(A.validate(A.parse("Login\nUser ID\nPassword"), CAPTURED, NOW))

    def test_empty_portfolio_is_refused_not_written_as_zero_holdings(self):
        head = [x.replace("(2)", "(0)") for x in HEAD]
        self.assertTrue(A.validate(A.parse(text(head=head)), CAPTURED, NOW))


class Write(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_writes_dated_csv_readable_by_native(self):
        from qtn.portfolio import read_snapshot, latest_snapshot
        out = A.write(A.parse(text(ROW_A, ROW_B)), CAPTURED, self.dir, source="test")
        self.assertEqual(out["path"].name, "holdings_2026-11-16.csv")
        self.assertEqual(latest_snapshot(self.dir), out["path"])
        rows = read_snapshot(out["path"])
        self.assertEqual(rows[0], {"symbol": "ALPHACO", "quantity": "100", "average_price": "1050.5"})

    def test_unchanged_is_noop_and_changed_keeps_previous_in_history(self):
        h1 = A.parse(text(ROW_A))
        h1["expected"] = 1
        A.write(h1, CAPTURED, self.dir, source="test")
        self.assertEqual(A.write(h1, CAPTURED, self.dir, source="test")["status"], "UNCHANGED")
        out = A.write(A.parse(text(ROW_A, ROW_B)), CAPTURED, self.dir, source="test")
        self.assertEqual(out["status"], "UPDATED")
        kept = list((self.dir / "history").glob("holdings_2026-11-16.*.csv"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(list(self.dir.glob("holdings_*.csv"))), 1, "history must not be picked as latest")
        prov = list((self.dir / "history").glob("*.json"))
        self.assertTrue(prov)


if __name__ == "__main__":
    unittest.main()


class AstraReviewA845a08(unittest.TestCase):
    """HIGH: a failed replacement must leave the active snapshot in place. MEDIUM: every replaced version is kept,
    even with one capture timestamp. MEDIUM: negative / non-finite / duplicate rows are refused."""
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.one = A.parse(text(ROW_A)); self.one["expected"] = 1; self.one["invested_total"] = 105050.0
        self.two = A.parse(text(ROW_A, ROW_B))

    def active(self):
        return (self.dir / "holdings_2026-11-16.csv").read_text()

    def test_failed_temp_write_keeps_active_snapshot(self):
        from unittest.mock import patch
        A.write(self.one, CAPTURED, self.dir, source="t")
        before = self.active()
        real = os.write
        with patch("qtn.axis_holdings.os.write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                A.write(self.two, CAPTURED, self.dir, source="t")
        self.assertEqual(self.active(), before)
        self.assertEqual(sorted(p.name for p in self.dir.glob("holdings_*.csv")), ["holdings_2026-11-16.csv"])
        self.assertFalse([p for p in self.dir.iterdir() if p.name.endswith(".tmp")], "temp file left behind")

    def test_failed_replace_keeps_active_snapshot(self):
        from unittest.mock import patch
        A.write(self.one, CAPTURED, self.dir, source="t")
        before = self.active()
        with patch("qtn.axis_holdings.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                A.write(self.two, CAPTURED, self.dir, source="t")
        self.assertEqual(self.active(), before)
        self.assertFalse([p for p in self.dir.iterdir() if p.name.endswith(".tmp")])

    def test_failed_archive_aborts_before_replacing(self):
        from unittest.mock import patch
        A.write(self.one, CAPTURED, self.dir, source="t")
        before = self.active()
        with patch("qtn.axis_holdings._exclusive", side_effect=OSError("archive failed")):
            with self.assertRaises(OSError):
                A.write(self.two, CAPTURED, self.dir, source="t")
        self.assertEqual(self.active(), before)

    def test_every_replaced_version_kept_with_same_capture_time(self):
        three = A.parse(text(ROW_A, ROW_B)); three["rows"][1] = dict(three["rows"][1], quantity=999)
        for h in (self.one, self.two, three):
            A.write(h, CAPTURED, self.dir, source="t")
        kept = sorted((self.dir / "history").glob("holdings_2026-11-16.replaced-*.csv"))
        self.assertEqual(len(kept), 2, [p.name for p in kept])
        self.assertEqual({p.read_text() for p in kept} & {self.active()}, set())
        self.assertEqual(len(list((self.dir / "history").glob("*.provenance.json"))), 3)

    def test_provenance_keeps_displayed_values_and_derivation(self):
        out = A.write(self.two, CAPTURED, self.dir, source="t")
        prov = json.loads(out["provenance"].read_text())
        self.assertIn("displayed_average", prov["rows"][0])
        self.assertIn("invested", prov["average_basis"])

    def test_negative_values_refused_even_when_totals_agree(self):
        row = ["NEGCO", "100.00", "100", "-1,050.5", "-₹1,05,050.00", "10,000.00", "+1.00", "(1.00%)", "0.00", "(0.00%)"]
        head = [x.replace("₹3,10,000.00", "-₹1,05,050.00").replace("(2)", "(1)") for x in HEAD]
        h = A.parse(text(row, head=head))
        self.assertTrue(A.validate(h, CAPTURED, NOW), "negative cost basis accepted")

    def test_duplicate_symbol_refused(self):
        self.assertTrue(any("duplicate" in p for p in A.validate(A.parse(text(ROW_A, ROW_A)), CAPTURED, NOW)))

    def test_non_finite_max_age_refused(self):
        self.assertTrue(A.validate(self.two, CAPTURED, NOW, max_age_h=float("inf")))
        self.assertTrue(A.validate(self.two, CAPTURED, NOW, max_age_h=float("nan")))


class ProvenanceRecovery(unittest.TestCase):
    """Astra RE_REVIEW_504bc16: an active snapshot must always have a matching provenance record, and a same-content
    retry must verify and repair a missing one (marked as a repair, never presented as the original receipt)."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.old = A.parse(text(ROW_A)); self.old["expected"] = 1; self.old["invested_total"] = 105050.0
        self.new = A.parse(text(ROW_A, ROW_B))

    def records(self):
        return [json.loads(x.read_text()) for x in (self.d / "history").glob("*.provenance.json")]

    def active_sha(self):
        import hashlib
        return hashlib.sha256((self.d / "holdings_2026-11-16.csv").read_bytes()).hexdigest()[:12]

    def fail_provenance(self):
        from unittest.mock import patch
        real = A._exclusive

        def f(base, suffix, data):
            if suffix.endswith("provenance.json"):
                raise OSError("provenance failed")
            return real(base, suffix, data)
        return patch("qtn.axis_holdings._exclusive", side_effect=f)

    def test_provenance_failure_aborts_before_publication(self):
        A.write(self.old, CAPTURED, self.d, source="t")
        before = (self.d / "holdings_2026-11-16.csv").read_text()
        with self.fail_provenance(), self.assertRaises(OSError):
            A.write(self.new, CAPTURED, self.d, source="t")
        self.assertEqual((self.d / "holdings_2026-11-16.csv").read_text(), before, "published without provenance")
        self.assertTrue(any(r["sha256_12"] == self.active_sha() for r in self.records()))
        self.assertFalse([p for p in self.d.iterdir() if p.name.endswith(".tmp")])

    def test_retry_after_failure_publishes_with_matching_provenance(self):
        A.write(self.old, CAPTURED, self.d, source="t")
        with self.fail_provenance(), self.assertRaises(OSError):
            A.write(self.new, CAPTURED, self.d, source="t")
        out = A.write(self.new, CAPTURED, self.d, source="t")
        self.assertEqual(out["status"], "UPDATED")
        self.assertTrue(any(r["sha256_12"] == self.active_sha() for r in self.records()))

    def test_unchanged_retry_repairs_missing_provenance(self):
        out = A.write(self.new, CAPTURED, self.d, source="t")
        out["provenance"].unlink()          # e.g. a snapshot published by an older tool version, or lost audit file
        again = A.write(self.new, CAPTURED, self.d, source="t")
        self.assertEqual(again["status"], "UNCHANGED_PROVENANCE_REPAIRED")
        rec = [r for r in self.records() if r["sha256_12"] == self.active_sha()]
        self.assertEqual(len(rec), 1)
        self.assertTrue(rec[0]["repaired"])
        self.assertIn("not the original", rec[0]["repair_note"])
        self.assertEqual(A.write(self.new, CAPTURED, self.d, source="t")["status"], "UNCHANGED", "repair is idempotent")
        self.assertEqual(len([r for r in self.records() if r["sha256_12"] == self.active_sha()]), 1)

    def test_failure_during_repair_keeps_active_and_history(self):
        A.write(self.old, CAPTURED, self.d, source="t")
        out = A.write(self.new, CAPTURED, self.d, source="t")
        out["provenance"].unlink()
        hist_before = sorted(p.name for p in (self.d / "history").iterdir())
        active = (self.d / "holdings_2026-11-16.csv").read_text()
        with self.fail_provenance(), self.assertRaises(OSError):
            A.write(self.new, CAPTURED, self.d, source="t")
        self.assertEqual((self.d / "holdings_2026-11-16.csv").read_text(), active)
        self.assertEqual(sorted(p.name for p in (self.d / "history").iterdir()), hist_before)

    def test_replace_failure_leaves_prepared_record_and_retry_succeeds(self):
        from unittest.mock import patch
        A.write(self.old, CAPTURED, self.d, source="t")
        with patch("qtn.axis_holdings.os.replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            A.write(self.new, CAPTURED, self.d, source="t")
        self.assertNotIn("BETA-CO", (self.d / "holdings_2026-11-16.csv").read_text())
        out = A.write(self.new, CAPTURED, self.d, source="t")
        self.assertEqual(out["status"], "UPDATED")
        self.assertTrue(any(r["sha256_12"] == self.active_sha() for r in self.records()))


class Cli(unittest.TestCase):
    def run_cli(self, d, write_side_effect=None):
        import contextlib, importlib.util
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location("axis_cli", Path(__file__).resolve().parents[1] / "tools" / "axis_holdings_export.py")
        cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
        out = io.StringIO()
        now = datetime.now(timezone.utc)
        with patch.object(cli, "latest_capture", return_value=(text(ROW_A, ROW_B), now)), contextlib.redirect_stdout(out):
            if write_side_effect:
                with patch.object(cli.A, "write", side_effect=write_side_effect):
                    code = cli.main(["--out", str(d)])
            else:
                code = cli.main(["--out", str(d)])
        return code, out.getvalue()

    def test_write_failure_is_exit_3_and_states_active_snapshot(self):
        code, out = self.run_cli(Path(tempfile.mkdtemp()), OSError("disk full"))
        self.assertEqual(code, 3)
        self.assertIn("WRITE FAILED", out)
        self.assertIn("previous snapshot still active", out)

    def test_success_reports_status_and_provenance(self):
        code, out = self.run_cli(Path(tempfile.mkdtemp()))
        self.assertEqual(code, 0)
        self.assertIn("CREATED", out)
        self.assertIn("provenance", out)
