"""Required regression tests for the MAST exit study (preregistration rev 3.1, section 7.1). Synthetic data only."""
import datetime as dt
import unittest

from qtn.backtest import mast_exits as X

CC = {"brokerage_per_order_inr": 20.0, "brokerage_pct_cap": 0.1, "stt_each_side_pct": 0.1,
      "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.015, "dp_charge_per_sell_inr": 15.93,
      "gst_pct": 18.0}


def days(n, start="2024-01-01"):
    d0 = dt.date.fromisoformat(start)
    return [(d0 + dt.timedelta(days=i)).isoformat() for i in range(n)]


def series(closes, rng=2.0, start="2024-01-01"):
    out = []
    prev = closes[0]
    for d, c in zip(days(len(closes), start), closes):
        o = prev
        out.append({"date": d, "open": o, "high": max(o, c) + rng / 2, "low": min(o, c) - rng / 2, "close": c})
        prev = c
    return out


def pos(entry_date, exit_date, entry=100.0, exit_=100.0, closes=None, ce=0.0, cx=0.0):
    return {"entry_date": entry_date, "entry_price": entry, "entry_cost_pct": ce, "exit_date": exit_date,
            "exit_price": exit_, "exit_cost_pct": cx, "closes": closes or {}}


class Funding(unittest.TestCase):
    def test_F1_fails_after_accumulated_losses(self):
        cal = days(6)
        # capital 25k, unit 10k: two concurrent entries always fit (20k) -- but earlier realised losses do not.
        ps = [pos(cal[0], cal[1], exit_=40.0), pos(cal[1], cal[2], exit_=40.0),     # lose 6k each
              pos(cal[3], None), pos(cal[3], None)]                                  # 20k needed, cash only 13k
        with self.assertRaises(X.FundingFail) as cm:
            X.account("C1", ps, cal, capital=25_000, unit=10_000)
        self.assertEqual(cm.exception.date, cal[3])
        self.assertAlmostEqual(cm.exception.shortfall, 7_000.0, places=6)

    def test_F2_ample_capital_and_exit_before_entry(self):
        cal = days(4)
        # same-day exit at the open frees cash for that day's entry: 10k capital, exit then re-enter on cal[1]
        ps = [pos(cal[0], cal[1], exit_=100.0), pos(cal[1], None)]
        eq, pl = X.account("C0", ps, cal, capital=10_000, unit=10_000)
        self.assertEqual(len(eq), 4)
        self.assertAlmostEqual(eq[-1], 10_000.0)

    def test_F3_each_arm_checked_independently(self):
        cal = days(5)
        early = [pos(cal[0], cal[1], exit_=50.0), pos(cal[2], None)]     # arm exits early at a loss
        late = [pos(cal[0], None), pos(cal[2], None)]                       # control still holding
        X.account("C0", late, cal, capital=20_000, unit=10_000)            # fits
        with self.assertRaises(X.FundingFail) as cm:
            X.account("C1", early, cal, capital=14_000, unit=10_000)
        self.assertEqual(cm.exception.arm, "C1")
        X.account("C1", early, cal, capital=20_000, unit=10_000)


class CorporateActions(unittest.TestCase):
    def setUp(self):
        base = [100 + i * 0.8 for i in range(40)] + [132 - i * 0.6 for i in range(40)]
        self.clean = series(base)
        self.ex = 30
        raw = []
        for i, b in enumerate(self.clean):            # raw vendor data: pre-ex prices 5x (1:5 split at ex)
            raw.append(dict(b, **{k: b[k] * 5 for k in ("open", "high", "low", "close")}) if i < self.ex else dict(b))
        self.raw = raw

    def run_arms(self, d):
        out = {}
        for arm in ("C0", "C1", "C2", "C3"):
            r = X.simulate(d, 20, None, len(d) - 1, arm)
            m = X.trade_metrics(d, 20, r, CC, 100000)
            out[arm] = (r["exit_i"], round(m["gross_pct"], 9), r["reason"])
        return out

    def test_A1_raw_split_adjusted_equals_no_split(self):
        adj, st = X.resolve_series(self.raw, self.ex, 5)
        self.assertEqual(st, "VENDOR_UNADJUSTED")
        self.assertEqual(self.run_arms(adj), self.run_arms(self.clean))
        a1 = X.atr_series(adj)
        a0 = X.atr_series(self.clean)
        self.assertAlmostEqual(a1[50] / adj[50]["close"], a0[50] / self.clean[50]["close"], places=9)

    def test_A2_vendor_adjusted_not_adjusted_again(self):
        ref = self.raw[self.ex - 1]["close"]                  # earlier raw download value
        d, st = X.resolve_series(self.clean, self.ex, 5, ref_raw_prev_close=ref)
        self.assertEqual(st, "VENDOR_ADJUSTED")
        self.assertIs(d, self.clean)
        adj, _ = X.resolve_series(self.raw, self.ex, 5)
        self.assertEqual(self.run_arms(d), self.run_arms(adj))

    def test_A3_double_adjustment_guard(self):
        with self.assertRaises(X.DoubleAdjustment):
            X.apply_factor(self.clean, self.ex, 5, "VENDOR_ADJUSTED")
        # a factor forced onto an already adjusted series leaves an inverse step -> AMBIGUOUS (UNRESOLVED)
        twice = [dict(b, **{k: b[k] / 5 for k in ("open", "high", "low", "close")}) if i < self.ex else dict(b)
                 for i, b in enumerate(self.clean)]
        self.assertEqual(X.classify_vendor_state(twice, self.ex, 5), "AMBIGUOUS")
        _, st = X.resolve_series(twice, self.ex, 5)
        self.assertEqual(st, "AMBIGUOUS")

    def test_A4_entry_basis_and_value_across_ex_date(self):
        adj, _ = X.resolve_series(self.raw, self.ex, 5)
        r = X.simulate(adj, 20, None, len(adj) - 1, "C0")
        # entry fill comes from the study's own (adjusted) series, not the raw/recorded price
        self.assertAlmostEqual(adj[20]["open"], self.clean[20]["open"])
        q = X.UNIT_INR / adj[20]["open"]
        q_raw = X.UNIT_INR / self.raw[20]["open"]
        # value before the ex-date on raw basis == value on adjusted basis (qty x price consistent)
        self.assertAlmostEqual(q_raw * self.raw[25]["close"], q * adj[25]["close"], places=6)
        self.assertAlmostEqual(q_raw * 5 * self.raw[60]["close"], q * adj[60]["close"], places=6)
        self.assertTrue(r["censored"])


class Timing(unittest.TestCase):
    def setUp(self):
        self.d = series([100 + (i % 7) * 0.5 + i * 0.3 for i in range(60)])

    def test_T1_entry_day_range_does_not_change_atr_entry(self):
        i0 = 30
        wild = [dict(b) for b in self.d]
        wild[i0] = dict(wild[i0], high=wild[i0]["high"] + 40, low=wild[i0]["low"] - 40, close=wild[i0]["close"] + 15)
        self.assertEqual(X.atr_at_entry(self.d, i0), X.atr_at_entry(wild, i0))
        self.assertEqual(X.simulate(self.d, i0, None, 59, "C2")["atr_entry"],
                         X.simulate(wild, i0, None, 59, "C2")["atr_entry"])
        self.assertIsNotNone(X.atr_at_entry(self.d, i0))

    def test_T1b_atr_unavailable_flag_before_warmup(self):
        r = X.simulate(self.d, 5, None, 59, "C2")
        self.assertIn("ATR_UNAVAILABLE", r["flags"])

    def test_T2_c1_never_exits_on_entry_session(self):
        # crash on the entry day itself: stop only exists after that close; exit no earlier than next open
        closes = [100.0] * 30 + [60.0] + [60.0] * 10
        d = series(closes)
        r = X.simulate(d, 30, None, len(d) - 1, "C1")
        self.assertGreaterEqual(r["exit_i"], 31)

    def test_T3_swing_low_unusable_before_confirmation(self):
        lows = [10, 9, 8, 7, 8, 9, 10, 11]
        d = [{"date": x, "open": l + 1, "high": l + 2, "low": l, "close": l + 1} for x, l in zip(days(8), lows)]
        sw = X.confirmed_swing_lows(d, 2)
        self.assertEqual(sw, [(5, 3, 7)])
        self.assertEqual([s for s in sw if s[0] <= 4], [])

    def test_T4_truncation_never_changes_earlier_decisions(self):
        import random
        rnd = random.Random(7)
        c, cl = 100.0, []
        for _ in range(120):
            c *= 1 + rnd.uniform(-0.04, 0.045)
            cl.append(c)
        d = series(cl, rng=3.0)
        for arm in ("C1", "C2", "C3"):
            full = X.simulate(d, 30, None, len(d) - 1, arm)
            for cut in range(31, len(d)):
                part = X.simulate(d[:cut + 1], 30, None, cut, arm)
                if full["exit_i"] <= cut:
                    self.assertEqual((part["exit_i"], part["reason"]), (full["exit_i"], full["reason"]), (arm, cut))
                else:
                    self.assertTrue(part["censored"], (arm, cut))


class Reproduction(unittest.TestCase):
    def test_R1_c0_exits_at_control_open(self):
        d = series([100 + i for i in range(30)])
        r = X.simulate(d, 5, 17, 29, "C0")
        self.assertEqual((r["exit_i"], r["exit_price"], r["reason"]), (17, d[17]["open"], "C0"))
        for arm in ("C1", "C2", "C3"):            # rising series: no arm fires; all exit with the control
            self.assertEqual(X.simulate(d, 5, 17, 29, arm)["exit_i"], 17)

    def test_R2_censoring_identical_and_no_later_pl(self):
        d = series([100 + i for i in range(40)])
        cut = 25
        for arm in ("C0", "C1", "C2", "C3"):
            r = X.simulate(d, 5, None, cut, arm)
            self.assertTrue(r["censored"])
            self.assertEqual((r["exit_i"], r["exit_price"]), (cut, d[cut]["close"]))
            m = X.trade_metrics(d, 5, r, CC, 100000)
            self.assertEqual(m["exit_cost_pct"], 0.0)


class Stats(unittest.TestCase):
    def test_bootstrap_uses_rupee_pl_and_common_capital(self):
        pl_c = [100, -500, 200, -800, 300] * 20
        pl_a = [80, -200, 150, -300, 250] * 20
        rel = X.paired_dd_bootstrap(pl_c, pl_a, capital=1_000_000, block=5, n=200)
        self.assertTrue(all(r > 0 for r in rel))
        # capital independence: rupee drawdown does not depend on the capital level
        self.assertEqual(X.max_drawdown_inr(pl_c, 1_000_000), X.max_drawdown_inr(pl_c, 50_000_000))

    def test_holm(self):
        h = X.holm({"C1": 0.01, "C2": 0.04, "C3": 0.03})
        self.assertAlmostEqual(h["C1"], 0.03)
        self.assertAlmostEqual(h["C3"], 0.06)
        self.assertAlmostEqual(h["C2"], 0.06)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- review of 509c71e (failing first, then fixed)
class ReviewFixes(unittest.TestCase):
    def test_primary_costs_use_actual_unit_quantity(self):
        d = series([100.0] * 10 + [110.0] * 10)
        r = X.simulate(d, 5, 15, 19, "C0")
        prim = X.trade_metrics(d, 5, r, CC)                       # primary: default notional = UNIT_INR
        legacy = X.trade_metrics(d, 5, r, CC, 100000)            # legacy diagnostic only
        ce, cx = X.cost_pcts(d[5]["open"], r["exit_price"], CC, X.UNIT_INR)
        self.assertAlmostEqual(prim["entry_cost_pct"] + prim["exit_cost_pct"], ce + cx, places=9)
        # fixed DP charge does not scale: Rs 10k trade pays a larger % than Rs 1 lakh
        self.assertGreater(prim["entry_cost_pct"] + prim["exit_cost_pct"],
                           legacy["entry_cost_pct"] + legacy["exit_cost_pct"] + 0.1)

    def test_A5_continuity_without_reference_is_ambiguous(self):
        d = series([100 + i * 0.5 for i in range(60)])
        self.assertEqual(X.classify_vendor_state(d, 30, 5), "AMBIGUOUS")
        _, st = X.resolve_series(d, 30, 5)
        self.assertEqual(st, "AMBIGUOUS")
        ref = d[29]["close"] * 5
        self.assertEqual(X.classify_vendor_state(d, 30, 5, ref_raw_prev_close=ref), "VENDOR_ADJUSTED")
        self.assertEqual(X.classify_vendor_state(d, 30, 5, ref_raw_prev_close=ref * 1.5), "AMBIGUOUS")


class DownloadResume(unittest.TestCase):
    def setUp(self):
        import tempfile, gzip, hashlib, json
        from pathlib import Path
        from qtn.backtest import mast_exit_data as D
        self.D, self.dir = D, Path(tempfile.mkdtemp())
        rows = [["%sT00:00:00+05:30" % x, 1.0, 2.0, 0.5, 1.5, 10, 0] for x in ("2023-09-01", "2024-06-03", "2024-11-08")]
        self.blob = gzip.compress(json.dumps(rows).encode())
        self.fp = self.dir / "ABC.json.gz"
        self.fp.write_bytes(self.blob)
        self.entry = {"status": "OK", "rows": 3, "first": "2023-09-01", "last": "2024-11-08",
                      "sha256": hashlib.sha256(self.blob).hexdigest()}
        self.rng = ("2023-09-01", "2024-11-08")

    def test_valid_file_is_skipped(self):
        self.assertEqual(self.D.validate_saved(self.entry, self.fp, *self.rng), (True, "OK"))

    def test_missing_file_refetched(self):
        self.fp.unlink()
        self.assertFalse(self.D.validate_saved(self.entry, self.fp, *self.rng)[0])

    def test_checksum_mismatch_refetched(self):
        self.fp.write_bytes(self.blob + b"x")
        self.assertFalse(self.D.validate_saved(self.entry, self.fp, *self.rng)[0])

    def test_bad_structure_refetched(self):
        import gzip, hashlib, json
        b = gzip.compress(json.dumps([["2024-01-01", "x"]]).encode())
        self.fp.write_bytes(b)
        e = dict(self.entry, sha256=hashlib.sha256(b).hexdigest())
        self.assertFalse(self.D.validate_saved(e, self.fp, *self.rng)[0])

    def test_short_coverage_not_ok(self):
        self.assertFalse(self.D.validate_saved(self.entry, self.fp, "2023-08-01", "2024-11-08")[0])

    def test_manifest_status_alone_not_trusted(self):
        e = dict(self.entry, rows=99)
        self.assertFalse(self.D.validate_saved(e, self.fp, *self.rng)[0])


# ---------------------------------------------------------------- owner conditions on AM-1: internal-session coverage
class SessionCoverage(unittest.TestCase):
    def setUp(self):
        from qtn.backtest import mast_exit_data as D
        self.D = D
        self.cal = ["2024-01-%02d" % i for i in range(1, 21)]           # 20 sessions

    def rows(self, dates, o=10.0):
        return [["%sT00:00:00+05:30" % x, o, o + 1, o - 1, o + 0.5, 100, 0] for x in dates]

    def test_row_integrity(self):
        ok = self.rows(self.cal[:3])
        self.assertEqual(self.D.validate_rows(ok), (True, "OK"))
        self.assertFalse(self.D.validate_rows(list(reversed(ok)))[0])                       # unsorted
        self.assertFalse(self.D.validate_rows(ok + ok[-1:])[0])                            # duplicate date
        bad = [list(r) for r in ok]; bad[1][4] = float("nan")
        self.assertFalse(self.D.validate_rows(bad)[0])                                     # non-finite
        bad = [list(r) for r in ok]; bad[1][1] = -1.0
        self.assertFalse(self.D.validate_rows(bad)[0])                                     # non-positive
        bad = [list(r) for r in ok]; bad[1][2] = 5.0
        self.assertFalse(self.D.validate_rows(bad)[0])                                     # high below open/close

    def test_endpoints_alone_never_establish_completeness(self):
        dates = [self.cal[0], self.cal[9], self.cal[-1]]          # right endpoints, 17 sessions missing inside
        cov = self.D.session_coverage(dates, self.cal, self.cal[0], self.cal[-1])
        self.assertEqual(cov["status"], "INCOMPLETE")
        self.assertEqual(len(cov["missing_internal"]), 17)

    def test_later_listing_and_suspension_need_evidence(self):
        dates = self.cal[5:]
        cov = self.D.session_coverage(dates, self.cal, self.cal[0], self.cal[-1])
        self.assertEqual(cov["before_first"], 5)
        self.assertEqual(cov["before_first_class"], "LATER_LISTING_UNVERIFIED")
        self.assertEqual(cov["status"], "COMPLETE_FROM_FIRST_BAR")
        gap = [d for d in self.cal if d not in self.cal[8:11]]
        c1 = self.D.session_coverage(gap, self.cal, self.cal[0], self.cal[-1])
        self.assertEqual(c1["missing_class"], {d: "MISSING_UNVERIFIED" for d in self.cal[8:11]})
        ev = [{"from": self.cal[8], "to": self.cal[10], "kind": "SUSPENSION", "source": "NSE circular X"}]
        c2 = self.D.session_coverage(gap, self.cal, self.cal[0], self.cal[-1], evidence=ev)
        self.assertEqual(set(c2["missing_class"].values()), {"VERIFIED_SUSPENSION"})
        self.assertEqual(c2["status"], "COMPLETE_WITH_VERIFIED_GAPS")
        bad_ev = [{"from": self.cal[8], "to": self.cal[10], "kind": "SUSPENSION", "source": ""}]
        c3 = self.D.session_coverage(gap, self.cal, self.cal[0], self.cal[-1], evidence=bad_ev)
        self.assertEqual(c3["status"], "INCOMPLETE")                                        # no source -> no verification

    def test_consensus_calendar(self):
        many = {"S%d" % i: self.cal for i in range(9)}
        many["S9"] = self.cal[:10] + ["2024-01-25"]                    # one stray date: not a session
        cal, amb = self.D.consensus_calendar(many, min_share=0.5)
        self.assertEqual(cal, self.cal)
        self.assertEqual(amb, ["2024-01-25"])                         # reported as ambiguous, not silently dropped

    def test_trade_needs_decision_fill_and_warmup_bars(self):
        full = self.cal
        need = dict(entry_date=self.cal[16], end_date=self.cal[19], warmup=15)
        self.assertEqual(self.D.trade_coverage(full, self.cal, **need)[0], "OK")
        miss_decision = [d for d in full if d != self.cal[18]]
        st, why = self.D.trade_coverage(miss_decision, self.cal, **need)
        self.assertEqual(st, "INSUFFICIENT"); self.assertIn(self.cal[18], why)
        miss_warm = [d for d in full if d != self.cal[5]]
        self.assertEqual(self.D.trade_coverage(miss_warm, self.cal, **need)[0], "INSUFFICIENT")
        short = dict(need, warmup=17)                                  # not enough calendar history before entry
        self.assertEqual(self.D.trade_coverage(full, self.cal, **short)[0], "INSUFFICIENT")
        ev = [{"from": self.cal[18], "to": self.cal[18], "kind": "SUSPENSION", "source": "NSE circular Y"}]
        st, why = self.D.trade_coverage(miss_decision, self.cal, evidence=ev, **need)
        self.assertEqual(st, "INSUFFICIENT")       # even a verified suspension leaves no decision/fill bar
        self.assertIn("VERIFIED_SUSPENSION", why)
