"""INDEX_OPTIONS_PAPER_V1: paper-only index options arm (buy CE on long, buy PE on short), OFF by default.

Covers contract selection, expiry roll, lot sizing, option fees, fills, square-off, OFF = zero subscriptions and
zero writes, and the frozen identities (Core files_hash, exit-sprint config hash) staying unchanged."""
import json
import os
import sqlite3
import tempfile
import tracemalloc
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from qtn import index_options_paper as iop
from qtn import option_fees as of
from qtn.config import Config, ConfigError
from qtn.timeutil import IST

D = date(2026, 11, 26)          # Thursday
NIFTY_EXP = [date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 29)]    # Tuesdays (weekly + monthly)
BANK_EXP = [date(2026, 12, 29), date(2027, 1, 26)]                          # monthly only
NIFTY_KEY, BANK_KEY = "NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank"


def t(hm, d=D, s=0):
    h, m = map(int, hm.split(':'))
    return datetime(d.year, d.month, d.day, h, m, s, tzinfo=IST)


def ms(d):
    return int(datetime(d.year, d.month, d.day, 15, 30, tzinfo=IST).timestamp() * 1000)


def rows_for(sym, ukey, expiries, strikes, lot, step_tick=5.0, weekly=False):   # Upstox tick_size is in PAISE
    out = []
    for e in expiries:
        for k in strikes:
            for typ in ("CE", "PE"):
                out.append({"segment": "NSE_FO", "instrument_type": typ, "underlying_symbol": sym,
                            "underlying_key": ukey, "expiry": ms(e), "strike_price": float(k), "lot_size": lot,
                            "tick_size": step_tick, "weekly": weekly,
                            "instrument_key": "NSE_FO|%s%s%d%s" % (sym, e.strftime('%y%m%d'), k, typ),
                            "trading_symbol": "%s %d %s %s" % (sym, k, typ, e.isoformat())})
    return out


def master():
    rows = rows_for("NIFTY", NIFTY_KEY, NIFTY_EXP, range(23000, 25001, 50), 65, weekly=True)
    rows += rows_for("BANKNIFTY", BANK_KEY, BANK_EXP, range(50000, 56001, 100), 30)
    rows += [{"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "RELIANCE",
              "instrument_key": "NSE_EQ|INE002A01018"},
             # expired contract must be ignored
             *rows_for("NIFTY", NIFTY_KEY, [date(2026, 11, 24)], [24000], 75)]
    return rows


def candles(closes, minutes, end, d=D):
    """Upstox-shaped rows, newest first, the last one ending at `end` (a completed bar)."""
    out = []
    start = end - timedelta(minutes=minutes * len(closes))
    for i, c in enumerate(closes):
        ts = start + timedelta(minutes=minutes * i)
        out.append([ts.isoformat(), c, c + 1, c - 1, c, 1000, 0])
    return list(reversed(out))


class FakeClient:
    """Read-only market data double; records every call (OFF must record none)."""

    def __init__(self, trend=+1, spot=24012.0):
        self.calls = []
        self.trend = trend
        self.spot = spot

    def _series(self, n):
        base = self.spot - self.trend * n
        return [base + self.trend * i for i in range(n)]

    def historical_candles(self, key, unit, interval, to_date, from_date=None):
        self.calls.append(("historical", key, interval))
        return []

    def intraday_candles(self, key, unit="minutes", interval=1):
        self.calls.append(("intraday", key, interval))
        now = self.now
        from qtn.timeutil import last_completed_bucket_end
        end = last_completed_bucket_end(now, interval)
        n = 40
        spot = self.spot if key == NIFTY_KEY else 52040.0
        base = spot - self.trend * n
        return candles([base + self.trend * i for i in range(n)], interval, end)

    def ltp(self, keys):
        self.calls.append(("ltp", tuple(keys)))
        return {k: {"last_price": self.spot if k == NIFTY_KEY else 52040.0, "instrument_token": k} for k in keys}

    def get(self, path, params=None):
        self.calls.append(("get", path, dict(params or {})))
        if path == "/v2/market-quote/quotes":
            key = params["instrument_key"]
            q = self.quotes.get(key, {"last_price": 100.0, "bid": 99.5, "ask": 100.5})
            depth = {"buy": [{"price": q["bid"], "quantity": 650}], "sell": [{"price": q["ask"], "quantity": 650}]} \
                if q.get("bid") is not None else {"buy": [], "sell": []}
            return {"data": {key.replace("|", ":"): {"instrument_token": key, "last_price": q["last_price"],
                                                     "depth": depth,
                                                     "last_trade_time": str(int(self.now.timestamp() * 1000))}}}
        raise AssertionError("unexpected GET " + path)

    quotes = {}
    now = t('10:00')


def info(underlyings=("NIFTY", "BANKNIFTY"), today=D):
    return iop.load_contracts(master(), underlyings, today)


def feed_quote(key, ltp, at):
    return {"key": key, "ltp": ltp, "ltt": at, "recv": at}


class TestFees(unittest.TestCase):
    def test_round_trip_itemised(self):
        # 1 NIFTY lot (65) bought at 100, sold at 120
        r = of.estimate(65, 100.0, 120.0)
        buy, sell = 6500.0, 7800.0
        self.assertEqual(r["brokerage"], 40.0)
        self.assertAlmostEqual(r["stt"], round(sell * 0.15 / 100, 2))
        self.assertAlmostEqual(r["exchange_txn"], round((buy + sell) * 0.03503 / 100, 2))
        self.assertAlmostEqual(r["stamp"], round(buy * 0.003 / 100, 2))
        self.assertAlmostEqual(r["sebi"], round((buy + sell) * 0.0001 / 100, 2))
        gst = (40.0 + (buy + sell) * 0.03503 / 100 + (buy + sell) * 0.0001 / 100) * 0.18
        self.assertAlmostEqual(r["gst"], round(gst, 2))
        self.assertAlmostEqual(r["total"], round(r["brokerage"] + r["stt"] + r["exchange_txn"] + r["stamp"]
                                                 + r["sebi"] + r["gst"], 2), delta=0.03)
        self.assertEqual(r["tariff"], of.TARIFF_ID)

    def test_stt_only_on_sell_and_stamp_only_on_buy(self):
        a = of.estimate(30, 200.0, 100.0)
        b = of.estimate(30, 100.0, 200.0)
        self.assertLess(a["stt"], b["stt"])
        self.assertGreater(a["stamp"], b["stamp"])

    def test_rejects_bad_input(self):
        self.assertIn("error", of.estimate(0, 100.0, 100.0))
        self.assertIn("error", of.estimate(65, -1.0, 100.0))
        self.assertIn("error", of.estimate(65, 100.0, float('nan')))
        self.assertIn("error", of.estimate(True, 100.0, 100.0))

    def test_tariff_marks_unverified_items(self):
        self.assertTrue(of.UNRESOLVED)
        self.assertIn("unverified", of.TARIFF["plan"].lower())

    def test_fees_py_untouched(self):
        from qtn import fees
        self.assertFalse(hasattr(fees, "estimate_option"))
        self.assertNotEqual(of.TARIFF_ID, fees.TARIFF_ID)


class TestDiscovery(unittest.TestCase):
    def test_only_live_fo_index_options_kept(self):
        c = info()
        self.assertEqual(set(c["contracts"]), {"NIFTY", "BANKNIFTY"})
        self.assertEqual(c["index_keys"], {"NIFTY": NIFTY_KEY, "BANKNIFTY": BANK_KEY})
        self.assertTrue(all(x["expiry"] >= D for x in c["contracts"]["NIFTY"]))
        self.assertEqual({x["expiry"] for x in c["contracts"]["NIFTY"]}, set(NIFTY_EXP[:2]))   # next 2 only
        self.assertEqual({x["expiry"] for x in c["contracts"]["BANKNIFTY"]}, set(BANK_EXP))

    def test_missing_underlying_disabled_with_reason(self):
        c = info(("NIFTY", "FINNIFTY"))
        self.assertIn("FINNIFTY", c["disabled"])
        self.assertNotIn("FINNIFTY", c["contracts"])

    def test_inconsistent_lot_size_disables(self):
        rows = master()
        rows.append(dict(rows[0], strike_price=99999.0, lot_size=75,
                         instrument_key="NSE_FO|BAD", trading_symbol="BAD"))
        c = iop.load_contracts(rows, ("NIFTY",), D)
        self.assertIn("NIFTY", c["disabled"])
        self.assertIn("lot", c["disabled"]["NIFTY"])

    def test_nifty500_rejected_no_fno(self):
        with self.assertRaises(ValueError) as cm:
            iop.parse_underlyings("NIFTY,NIFTY500")
        self.assertIn("no F&O", str(cm.exception))
        with self.assertRaises(ValueError):
            iop.parse_underlyings("RELIANCE")
        self.assertEqual(iop.parse_underlyings("nifty, banknifty"), ("NIFTY", "BANKNIFTY"))
        self.assertEqual(iop.parse_underlyings("FINNIFTY,MIDCPNIFTY"), ("FINNIFTY", "MIDCPNIFTY"))

    def test_tick_size_paise_to_rupees(self):
        # Upstox master: IDEA 1.0 = Rs 0.01, RELIANCE 10.0 = Rs 0.10, index options 5.0 = Rs 0.05
        c = info()["contracts"]["NIFTY"][0]
        self.assertAlmostEqual(c["tick"], 0.05)

    def test_iso_expiry_strings_accepted(self):
        rows = rows_for("NIFTY", NIFTY_KEY, NIFTY_EXP[:1], [24000], 65)
        for r in rows:
            r["expiry"] = NIFTY_EXP[0].isoformat()
        c = iop.load_contracts(rows, ("NIFTY",), D)
        self.assertEqual(c["contracts"]["NIFTY"][0]["expiry"], NIFTY_EXP[0])


class TestContractChoice(unittest.TestCase):
    def setUp(self):
        self.c = info()["contracts"]

    def test_nearest_expiry(self):
        self.assertEqual(iop.choose_expiry(NIFTY_EXP, D), NIFTY_EXP[0])

    def test_expiry_day_rolls_to_next(self):
        self.assertEqual(iop.choose_expiry(NIFTY_EXP, NIFTY_EXP[0]), NIFTY_EXP[1])
        self.assertEqual(iop.choose_expiry(NIFTY_EXP, NIFTY_EXP[0], roll_on_expiry_day=False), NIFTY_EXP[0])
        self.assertIsNone(iop.choose_expiry([D], D))           # nothing after today's expiry

    def test_atm_ce_for_long_pe_for_short(self):
        ce = iop.select_contract(self.c["NIFTY"], "LONG", 24012.0, D, iop.POLICY)
        pe = iop.select_contract(self.c["NIFTY"], "SHORT", 24012.0, D, iop.POLICY)
        self.assertEqual((ce["type"], ce["strike"], ce["expiry"]), ("CE", 24000.0, NIFTY_EXP[0]))
        self.assertEqual((pe["type"], pe["strike"], pe["expiry"]), ("PE", 24000.0, NIFTY_EXP[0]))

    def test_tie_goes_to_lower_strike(self):
        ce = iop.select_contract(self.c["NIFTY"], "LONG", 24025.0, D, iop.POLICY)
        self.assertEqual(ce["strike"], 24000.0)

    def test_otm1(self):
        pol = dict(iop.POLICY, moneyness="OTM1")
        ce = iop.select_contract(self.c["NIFTY"], "LONG", 24012.0, D, pol)
        pe = iop.select_contract(self.c["NIFTY"], "SHORT", 24012.0, D, pol)
        self.assertEqual((ce["strike"], pe["strike"]), (24050.0, 23950.0))

    def test_banknifty_monthly_and_expiry_day_roll(self):
        bn = iop.select_contract(self.c["BANKNIFTY"], "LONG", 52040.0, D, iop.POLICY)
        self.assertEqual((bn["strike"], bn["expiry"]), (52000.0, BANK_EXP[0]))
        on_exp = iop.load_contracts(master(), ("BANKNIFTY",), BANK_EXP[0])["contracts"]["BANKNIFTY"]
        bn2 = iop.select_contract(on_exp, "LONG", 52040.0, BANK_EXP[0], iop.POLICY)
        self.assertEqual(bn2["expiry"], BANK_EXP[1])

    def test_no_spot_no_contract(self):
        self.assertIsNone(iop.select_contract(self.c["NIFTY"], "LONG", None, D, iop.POLICY))


class TestLotsAndFills(unittest.TestCase):
    def test_quantity_is_lots_times_master_lot(self):
        c = info()["contracts"]
        ce = iop.select_contract(c["NIFTY"], "LONG", 24012.0, D, iop.POLICY)
        self.assertEqual(iop.lot_quantity(ce, 1), 65)
        self.assertEqual(iop.lot_quantity(ce, 2, dict(iop.POLICY, max_lots_per_trade=2)), 130)
        bn = iop.select_contract(c["BANKNIFTY"], "LONG", 52040.0, D, iop.POLICY)
        self.assertEqual(iop.lot_quantity(bn, 1), 30)
        with self.assertRaises(ValueError):
            iop.lot_quantity(ce, 0)
        with self.assertRaises(ValueError):
            iop.lot_quantity(ce, iop.POLICY["max_lots_per_trade"] + 1)

    def test_fill_uses_bid_ask(self):
        self.assertEqual(iop.fill_price("BUY", 100.0, 99.5, 100.5, 0.05, iop.POLICY), (100.5, "BID_ASK"))
        self.assertEqual(iop.fill_price("SELL", 100.0, 99.5, 100.5, 0.05, iop.POLICY), (99.5, "BID_ASK"))

    def test_fill_fallback_when_depth_missing_or_wide_or_crossed(self):
        for bid, ask in ((None, None), (80.0, 120.0), (101.0, 100.0)):
            p, basis = iop.fill_price("BUY", 100.0, bid, ask, 0.05, iop.POLICY)
            self.assertEqual(basis, "LTP_PLUS_SLIPPAGE")
            self.assertAlmostEqual(p, 101.0)
            p, basis = iop.fill_price("SELL", 100.0, bid, ask, 0.05, iop.POLICY)
            self.assertAlmostEqual(p, 99.0)

    def test_fallback_rounds_to_tick_against_us(self):
        p, _ = iop.fill_price("BUY", 12.34, None, None, 0.05, iop.POLICY)
        self.assertAlmostEqual(p, 12.50)       # 12.4634 -> up to 12.50
        p, _ = iop.fill_price("SELL", 12.34, None, None, 0.05, iop.POLICY)
        self.assertAlmostEqual(p, 12.20)       # 12.2166 -> down to 12.20

    def test_parse_market_quote(self):
        row = {"last_price": 101.0, "depth": {"buy": [{"price": 100.9, "quantity": 0}, {"price": 100.8, "quantity": 5}],
                                               "sell": [{"price": 101.2, "quantity": 65}]},
               "last_trade_time": str(int(t('10:00').timestamp() * 1000))}
        q = iop.parse_market_quote(row)
        self.assertEqual((q["ltp"], q["bid"], q["ask"]), (101.0, 100.8, 101.2))   # zero-qty level skipped
        self.assertEqual(q["ltt"], t('10:00'))
        self.assertEqual(iop.parse_market_quote({})["bid"], None)


class TestSignal(unittest.TestCase):
    def test_trend(self):
        self.assertEqual(iop.trend([100 + i for i in range(30)]), "UP")
        self.assertEqual(iop.trend([100 - i for i in range(30)]), "DOWN")
        self.assertEqual(iop.trend([100.0] * 30), "FLAT")
        self.assertIsNone(iop.trend([100 + i for i in range(10)]))     # not enough completed bars

    def test_combined(self):
        self.assertEqual(iop.combined("UP", "UP"), "LONG")
        self.assertEqual(iop.combined("DOWN", "DOWN"), "SHORT")
        self.assertEqual(iop.combined("UP", "DOWN"), "FLAT")
        self.assertEqual(iop.combined(None, "UP"), "FLAT")

    def test_only_completed_bars(self):
        end = t('10:00')
        rows = candles([100 + i for i in range(30)], 5, end) + [[t('10:00').isoformat(), 1, 1, 1, 1, 1, 0]][:0]
        forming = [[t('10:00').isoformat(), 1.0, 2.0, 0.5, 1.0, 10, 0]] + rows   # bar 10:00-10:05, forming at 10:02
        closes = iop.completed_closes(forming, 5, t('10:02'))
        self.assertEqual(len(closes), 30)
        self.assertEqual(closes[-1], 129)


class ArmCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = Path(self.tmp) / "index_options" / "index_options_paper.sqlite3"
        self.client = FakeClient(trend=+1)
        self.client.quotes = {}
        self.subs = []
        self.arm = iop.IndexOptionsArm(info(), self.path, self.client, D, subscribe=self.subs.extend)

    def at(self, hm, s=0):
        now = t(hm, s=s)
        self.client.now = now
        return now

    def feed_all(self, now, ltp=100.0):
        self.arm.on_quote(feed_quote(NIFTY_KEY, 24012.0, now))
        self.arm.on_quote(feed_quote(BANK_KEY, 52040.0, now))
        for k in list(self.arm.option_keys):
            self.arm.on_quote(feed_quote(k, ltp, now))

    def rows(self, sql="select * from positions"):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql)]
        finally:
            con.close()


class TestArm(ArmCase):
    def test_long_signal_buys_atm_ce_at_ask_with_lot_quantity(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        pos = self.rows()
        self.assertEqual(len(pos), 2)                          # one per underlying
        n = next(p for p in pos if p["underlying"] == "NIFTY")
        self.assertEqual((n["option_type"], n["strike"], n["quantity"], n["lot_size"], n["lots"]),
                         ("CE", 24000.0, 65, 65, 1))
        self.assertEqual((n["entry_price"], n["entry_basis"], n["state"]), (100.5, "BID_ASK", "OPEN"))
        self.assertEqual(n["policy_hash"], iop.policy_hash(iop.POLICY))
        self.assertEqual(n["expiry"], NIFTY_EXP[0].isoformat())

    def test_short_signal_buys_pe(self):
        self.client.trend = -1
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        self.assertEqual({p["option_type"] for p in self.rows()}, {"PE"})

    def test_subscriptions_are_chosen_contracts_only_and_capped(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        keys = set(self.subs)
        self.assertEqual(len(keys), 4)                         # ATM CE + PE for NIFTY and BANKNIFTY
        self.assertTrue(all(k.startswith("NSE_FO|") for k in keys))
        for i in range(200):                                   # index wanders across many strikes
            self.arm.on_quote(feed_quote(NIFTY_KEY, 23100.0 + 50 * i, now))
            self.arm.refresh_subscriptions()
        self.assertLessEqual(len(set(self.subs)), iop.POLICY["max_option_keys"])

    def test_stale_quote_skips_entry(self):
        now = self.at('10:00', 5)
        self.feed_all(now - timedelta(seconds=120))
        self.arm.on_quote(feed_quote(NIFTY_KEY, 24012.0, now))
        self.arm.on_quote(feed_quote(BANK_KEY, 52040.0, now))
        self.arm.step(now)
        for k in self.arm.option_keys:
            self.arm.on_quote(feed_quote(k, 100.0, now - timedelta(seconds=120)))
        self.arm.step(now)
        self.assertEqual(self.rows(), [])
        self.assertTrue(any("stale" in e["detail"] for e in self.rows("select * from events")))

    def test_outside_entry_window_no_entry(self):
        now = self.at('14:45', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        self.assertEqual(self.rows(), [])

    def test_max_open_and_one_entry_per_episode(self):
        now = self.at('10:00', 5)
        for _ in range(3):
            self.feed_all(now)
            self.arm.step(now)
        self.assertEqual(len(self.rows()), 2)
        pol = dict(iop.POLICY, max_open=1)
        arm2 = iop.IndexOptionsArm(info(), Path(self.tmp) / "b.sqlite3", self.client, D, subscribe=[].extend,
                                   policy=pol)
        for _ in range(3):
            arm2.on_quote(feed_quote(NIFTY_KEY, 24012.0, now))
            arm2.on_quote(feed_quote(BANK_KEY, 52040.0, now))
            arm2.step(now)
            for k in list(arm2.option_keys):
                arm2.on_quote(feed_quote(k, 100.0, now))
            arm2.step(now)
        self.assertEqual(len(arm2.ledger.positions()), 1)

    def test_square_off_before_1520_at_bid_with_fees(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        self.client.quotes = {k: {"last_price": 120.0, "bid": 119.5, "ask": 120.5} for k in self.arm.option_keys}
        now = self.at('15:15', 1)
        self.feed_all(now, ltp=120.0)
        self.arm.step(now)
        pos = self.rows()
        self.assertTrue(all(p["state"] == "CLOSED" for p in pos))
        n = next(p for p in pos if p["underlying"] == "NIFTY")
        self.assertEqual((n["exit_price"], n["exit_basis"], n["exit_reason"]), (119.5, "BID_ASK", "SQUARE_OFF"))
        self.assertLess(datetime.fromisoformat(n["exit_time"]), t('15:20'))
        fee = of.estimate(65, 100.5, 119.5)["total"]
        self.assertAlmostEqual(n["gross"], round((119.5 - 100.5) * 65, 2))
        self.assertAlmostEqual(n["fees"], fee)
        self.assertAlmostEqual(n["net"], round(n["gross"] - fee, 2))

    def test_no_fresh_quote_by_1520_closes_at_last_known_flagged(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        self.arm.quote_fn = lambda key: None                    # REST quote unavailable
        now = self.at('15:16')
        self.arm.step(now)                                      # stale feed quote: retry, not closed yet
        self.assertTrue(all(p["state"] == "OPEN" for p in self.rows()))
        now = self.at('15:20')
        self.arm.step(now)
        pos = self.rows()
        self.assertTrue(all(p["state"] == "CLOSED" and p["exit_basis"] == "LAST_KNOWN_STALE" for p in pos))
        self.assertTrue(all(p["exit_price"] == 100.0 for p in pos))

    def test_signal_reversal_exits(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        self.client.trend = -1
        now = self.at('10:05', 5)
        self.feed_all(now)
        self.arm.step(now)
        closed = [p for p in self.rows() if p["state"] == "CLOSED"]
        self.assertEqual(len(closed), 2)
        self.assertEqual({p["exit_reason"] for p in closed}, {"SIGNAL_5M_AGAINST"})

    def _enter_both(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        return [p for p in self.rows() if p["state"] == "OPEN"]

    def test_premium_stop_exits_when_premium_falls_30pct(self):
        opened = self._enter_both()
        self.assertEqual(len(opened), 2)
        entry = opened[0]["entry_price"]
        now = self.at('10:02', 5)                                # same 5m bar: signal unchanged
        self.feed_all(now, ltp=round(entry * 0.6, 2))
        self.arm.step(now)
        closed = [p for p in self.rows() if p["state"] == "CLOSED"]
        self.assertEqual(len(closed), 2)
        self.assertEqual({p["exit_reason"] for p in closed}, {"PREMIUM_STOP"})
        self.assertTrue(all(p["net"] < 0 for p in closed))

    def test_premium_stop_not_hit_above_threshold(self):
        opened = self._enter_both()
        entry = opened[0]["entry_price"]
        now = self.at('10:02', 5)
        self.feed_all(now, ltp=round(entry * 0.8, 2))
        self.arm.step(now)
        self.assertEqual([p for p in self.rows() if p["state"] == "CLOSED"], [])

    def test_premium_stop_ignores_stale_quote(self):
        opened = self._enter_both()
        entry = opened[0]["entry_price"]
        stale = self.at('10:00', 5)
        now = self.at('10:02', 5)
        for k in list(self.arm.option_keys):
            self.arm.on_quote(feed_quote(k, round(entry * 0.5, 2), stale))
        self.arm.step(now)
        self.assertEqual([p for p in self.rows() if p["state"] == "CLOSED"], [])

    def test_owner_delegated_defaults_26nov(self):
        P = iop.POLICY
        self.assertEqual((P["moneyness"], P["roll_on_expiry_day"], P["lots_per_trade"], P["square_off"],
                          P["premium_stop_pct"]), ("ATM", True, 1, "15:15", 30.0))
        self.assertEqual(iop.DEFAULT_UNDERLYINGS, "NIFTY,BANKNIFTY")

    def test_prior_session_open_marked_unresolved_never_priced(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        nxt = date(2026, 11, 27)
        arm2 = iop.IndexOptionsArm(info(today=nxt), self.path, self.client, nxt, subscribe=[].extend)
        pos = arm2.ledger.positions()
        self.assertTrue(all(p["state"] == "UNRESOLVED_PRIOR_SESSION" for p in pos))
        self.assertTrue(all(p["exit_price"] is None and p["net"] is None for p in pos))

    def test_closed_rows_never_rewritten(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        self.feed_all(now)
        self.arm.step(now)
        now = self.at('15:15', 1)
        self.feed_all(now)
        self.arm.step(now)
        before = self.rows()
        self.arm.step(self.at('15:25'))
        self.arm.ledger.close(before[0]["id"], t('15:26'), 1.0, "X", "X", 0, 0, 0)   # second close is a no-op
        self.assertEqual(self.rows(), before)

    def test_snapshot_is_read_only_and_labelled(self):
        now = self.at('10:00', 5)
        self.feed_all(now)
        self.arm.step(now)
        before = self.rows("select count(*) n from events")[0]["n"]
        s = self.arm.snapshot(now)
        self.assertEqual(s["identity"], iop.IDENTITY)
        self.assertTrue(s["paper_only"])
        self.assertIn("NIFTY", s["underlyings"])
        self.assertEqual(self.rows("select count(*) n from events")[0]["n"], before)
        json.dumps(s, default=str)

    def test_exceptions_in_step_never_raise(self):
        def boom(*a, **k):
            raise RuntimeError("network")
        self.client.intraday_candles = boom
        self.arm.step(self.at('10:00', 5))      # logged, not raised
        self.assertIn("network", self.arm.last_error)

    def test_wrap_routes_option_keys_to_arm_only(self):
        seen = []
        self.arm.own_keys = {"NSE_FO|X"}
        self.arm.option_keys.add("NSE_FO|X")
        h = self.arm.wrap(seen.append)
        h(feed_quote("NSE_FO|X", 10.0, t('10:00')))
        h(feed_quote(NIFTY_KEY, 24000.0, t('10:00')))
        h(feed_quote("NSE_EQ|A", 1.0, t('10:00')))
        self.assertEqual([q["key"] for q in seen], [NIFTY_KEY, "NSE_EQ|A"])
        self.assertEqual(self.arm.spot("NIFTY"), 24000.0)

    def test_wrap_survives_arm_error(self):
        seen = []
        self.arm.on_quote = lambda q: 1 / 0
        h = self.arm.wrap(seen.append)
        h(feed_quote(NIFTY_KEY, 24000.0, t('10:00')))
        self.assertEqual(len(seen), 1)


class TestMemory(unittest.TestCase):
    def test_contract_table_and_arm_stay_small(self):
        rows = []
        for sym, key, lot, base, step in (("NIFTY", NIFTY_KEY, 65, 20000, 50), ("BANKNIFTY", BANK_KEY, 30, 45000, 100),
                                          ("FINNIFTY", "NSE_INDEX|Nifty Fin Service", 60, 20000, 50),
                                          ("MIDCPNIFTY", "NSE_INDEX|NIFTY MID SELECT", 120, 10000, 25)):
            rows += rows_for(sym, key, NIFTY_EXP, range(base, base + 200 * step, step), lot)
        tracemalloc.start()
        c = iop.load_contracts(rows, ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"), D)
        with tempfile.TemporaryDirectory() as tmp:
            arm = iop.IndexOptionsArm(c, Path(tmp) / "x.sqlite3", FakeClient(), D, subscribe=[].extend)
            cur, peak = tracemalloc.get_traced_memory()
            arm.ledger.close_db()
        tracemalloc.stop()
        self.assertEqual(sum(len(v) for v in c["contracts"].values()), 4 * 2 * 200 * 2)
        self.assertLess(cur, 8 * 1024 * 1024)


class TestOffAndIdentity(unittest.TestCase):
    def env(self, tmp, **extra):
        e = {"HOME": tmp, "QTN_DATA_DIR": tmp + "/data", "QTN_PROVIDER": "fixture", "UPSTOX_API_KEY": "",
             "UPSTOX_API_SECRET": "", "QTN_RULES_CHALLENGERS": ""}
        e.update(extra)
        return e

    def test_flag_default_off_and_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(Config(self.env(tmp)).index_options_paper, "OFF")
            self.assertEqual(Config(self.env(tmp, QTN_INDEX_OPTIONS_PAPER="INDEX_OPTIONS_PAPER_V1")).index_options_paper,
                             "INDEX_OPTIONS_PAPER_V1")
            with self.assertRaises(ConfigError):
                Config(self.env(tmp, QTN_INDEX_OPTIONS_PAPER="1"))

    def test_flag_is_a_strict_sync_check_trading_flag(self):
        from tools import sync_check
        self.assertIn("index_options_paper", sync_check.TRADING_FIELDS)
        self.assertIn("index_options_underlyings", sync_check.TRADING_FIELDS)
        self.assertNotIn("index_options_paper", sync_check.PROFILE_FIELDS)

    def test_off_zero_subscriptions_zero_calls_zero_writes(self):
        from qtn.app import Runtime
        with tempfile.TemporaryDirectory() as tmp:
            rt = Runtime(Config(self.env(tmp)))
            rt.client = FakeClient()
            before = sorted(p.relative_to(tmp) for p in Path(tmp).rglob("*"))
            base = ["NSE_EQ|A", NIFTY_KEY]
            arm, keys = iop.attach(rt, base)
            self.assertIsNone(arm)
            self.assertEqual(keys, base)
            self.assertIsNone(rt.index_options)
            self.assertEqual(rt.client.calls, [])
            self.assertEqual(sorted(p.relative_to(tmp) for p in Path(tmp).rglob("*")), before)
            self.assertFalse((Path(tmp) / "data" / "index_options").exists())

    def test_on_attach_subscribes_chosen_contracts_only(self):
        from qtn.app import Runtime
        with tempfile.TemporaryDirectory() as tmp:
            rt = Runtime(Config(self.env(tmp, QTN_INDEX_OPTIONS_PAPER="INDEX_OPTIONS_PAPER_V1")))
            rt.client = FakeClient()
            (Path(tmp) / "data").mkdir(exist_ok=True)
            (Path(tmp) / "data" / "instruments_NSE.json").write_text(json.dumps(master()))
            rt.session = D
            base = ["NSE_EQ|A", NIFTY_KEY]
            arm, keys = iop.attach(rt, base)
            self.assertIsNotNone(arm)
            extra = [k for k in keys if k not in base]
            self.assertEqual(sorted(k.split("|")[0] for k in extra), ["NSE_FO"] * 4 + ["NSE_INDEX"])
            self.assertEqual(arm.own_keys, set(extra))
            self.assertTrue((Path(tmp) / "data" / "index_options" / "index_options_paper.sqlite3").exists())

    def test_off_http_404(self):
        import threading
        from http.server import ThreadingHTTPServer
        from urllib.error import HTTPError
        from urllib.request import urlopen
        from qtn.app import Runtime
        from qtn.server import make_handler
        with tempfile.TemporaryDirectory() as tmp:
            rt = Runtime(Config(self.env(tmp)))
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(rt))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                for path in ("/api/index-options", "/index_options.html"):
                    with self.assertRaises(HTTPError) as cm:
                        urlopen("http://127.0.0.1:%d%s" % (httpd.server_address[1], path), timeout=5)
                    self.assertEqual(cm.exception.code, 404)
            finally:
                httpd.shutdown()

    def test_identities_unchanged(self):
        from qtn.core_runtime import CORE_MODULES, files_hash
        from tools import exit_sprint
        self.assertEqual(files_hash(CORE_MODULES), "59f0ef2711600e2b")
        self.assertEqual(exit_sprint.load_config()[1], "baacd3b0b5c26607")
        for f in ("index_options_paper.py", "option_fees.py"):
            self.assertNotIn(f, CORE_MODULES)

    def test_no_order_endpoints(self):
        src = (Path(iop.__file__).read_text() + Path(of.__file__).read_text()).lower()
        for bad in ("/order", "place_order", "placeorder", "method=\"post\"", "method='post'"):
            self.assertNotIn(bad, src)
        from qtn.config import LIVE_BROKER_EXECUTION
        self.assertFalse(LIVE_BROKER_EXECUTION)


if __name__ == "__main__":
    unittest.main()
