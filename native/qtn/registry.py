"""Field registry: every legacy Chartink dashboard column mapped to its native Upstox status.

Statuses: EXACT SOURCE | VERIFIED DERIVATION | APPROXIMATION | UNAVAILABLE | REPLACED EXPERIMENT
"Verified" means the formula is standard and reproduced from Upstox inputs on completed bars; it does NOT mean
values were matched against a timestamp-aligned Chartink sample (that comparison needs a live authorized session;
see SCANNER_COLUMN_PARITY.md section 'Pending parity checks').
Legacy evidence (2026-10-15 scanner CSV exports, 600 rows) is quoted where it constrains meaning.
"""
from __future__ import annotations

import json

# (legacy column, native field, status, timeframe, meaning/units, derivation, warm-up, missing behaviour, legacy evidence)
R = [
    ("Ltp", "ltp", "EXACT SOURCE", "tick", "INR, last traded price", "Upstox V3 feed ltpc.ltp (ltt = exchange last-trade time)", "none", "MISSING -> UNKNOWN; stale after QTN_STALE_AFTER_S", ""),
    ("Price", "ltp", "APPROXIMATION", "tick", "INR", "Chartink 'Price' differs from 'Ltp' in 90.5% of 600 legacy rows (alert-time vs capture-time price). Native shows LTP only.", "none", "MISSING", "Price==Ltp in 57/600 rows"),
    ("Vwap", "d_vwap", "EXACT SOURCE", "1d session", "INR, session volume-weighted average price", "Upstox full feed `atp` (average traded price, exchange-published)", "none", "MISSING (ltpc mode carries no atp)", ""),
    ("Daily open", "d_open", "EXACT SOURCE", "1d", "INR", "feed marketOHLC interval 1d .open", "none", "fallback: first 1m bar open (APPROXIMATION, flagged)", ""),
    ("Daily high", "d_high", "EXACT SOURCE", "1d", "INR", "feed marketOHLC 1d .high", "none", "fallback: max 1m high", ""),
    ("Daily low", "d_low", "EXACT SOURCE", "1d", "INR", "feed marketOHLC 1d .low", "none", "fallback: min 1m low", ""),
    ("% change", "pct_change", "VERIFIED DERIVATION", "1d", "% vs previous close", "100*(ltp-cp)/cp, cp = feed ltpc.cp (previous close)", "none", "MISSING", "Day/session change; NOT return since entry or after exit"),
    ("Prev day high", "prev_day_high", "EXACT SOURCE", "1d [-1]", "INR", "historical daily candle of previous session", "1 session", "MISSING", ""),
    ("Prev day low", "prev_day_low", "EXACT SOURCE", "1d [-1]", "INR", "historical daily candle of previous session", "1 session", "MISSING", ""),
    ("Daily volume", "d_vol", "EXACT SOURCE", "1d session", "shares", "feed `vtt` (volume traded today)", "none", "fallback: sum of 1m volumes (flagged)", ""),
    ("Daily avg vol 20d", "d_avg_vol_20", "VERIFIED DERIVATION", "1d", "shares", "SMA of the 20 previous COMPLETED daily volumes (today excluded)", "20 sessions", "INSUFFICIENT", ""),
    ("Daily avg vol 30d", "d_avg_vol_30", "VERIFIED DERIVATION", "1d", "shares", "SMA of 30 previous completed daily volumes", "30 sessions", "INSUFFICIENT", ""),
    ("Vo 20 sma - v/smar", "d_vol_ratio", "VERIFIED DERIVATION", "1d", "ratio", "today's cumulative volume / SMA20 of prior daily volumes. NOT time-of-day RVOL and NOT 5m relative volume.", "20 sessions", "INSUFFICIENT", "matches Daily volume / Daily avg vol 20d within 5% in 593/600 rows"),
    ("Ema 20", "d_ema20", "APPROXIMATION", "1d incl. forming session", "INR", "EMA20 (SMA seed) over completed daily closes + live LTP as today's close", "~60 sessions for convergence", "INSUFFICIENT", "Chartink daily seeding/history depth unknown; tolerance to be measured"),
    ("Ema 50", "d_ema50", "APPROXIMATION", "1d incl. forming", "INR", "EMA50 as above", "~150 sessions", "INSUFFICIENT", ""),
    ("Supertrend(7,3)", "d_supertrend_7_3", "APPROXIMATION", "1d incl. forming", "INR", "Supertrend ATR(7, Wilder) x3, standard final-band carry", "~30 sessions", "INSUFFICIENT", "Chartink ATR smoothing unpublished"),
    ("Rsi", "d_rsi14", "APPROXIMATION", "1d incl. forming", "0-100", "RSI14 Wilder", "~100 sessions", "INSUFFICIENT", "legacy column period not labelled; 14 assumed"),
    ("Adx 14", "d_adx14", "APPROXIMATION", "1d incl. forming", "0-100", "Wilder DMI/ADX14", "~60 sessions", "INSUFFICIENT", ""),
    ("Macd(26,12,9)", "d_macd", "APPROXIMATION", "1d incl. forming", "INR", "EMA12-EMA26 line (signal stored as d_macd_signal)", "~100 sessions", "INSUFFICIENT", "legacy column shows the MACD line only"),
    ("Avg true range", "d_atr14", "APPROXIMATION", "1d incl. forming", "INR", "ATR14 Wilder", "~60 sessions", "INSUFFICIENT", "period not labelled; 14 assumed"),
    ("52 w high", "w52_high", "VERIFIED DERIVATION", "1d", "INR", "max high of last 250 daily candles incl. today", "200+ sessions", "INSUFFICIENT", "unadjusted vs adjusted basis to be confirmed with Upstox candle docs"),
    ("52 w low", "w52_low", "VERIFIED DERIVATION", "1d", "INR", "min low of last 250 daily candles incl. today", "200+ sessions", "INSUFFICIENT", ""),
    ("Market cap", "market_cap", "UNAVAILABLE", "", "INR cr", "not in Upstox market-data APIs", "", "UNAVAILABLE", "needs licensed fundamentals source"),
    ("Delivery %", "delivery_pct", "UNAVAILABLE", "", "%", "NSE delivery data is end-of-day and not in the Upstox feed", "", "UNAVAILABLE", "NSE bhavcopy/MTO would be a separate dated source"),
    ("Daily buy qty", "d_buy_qty", "UNAVAILABLE", "1d", "shares", "Chartink buyer-initiated classification of executed trades; Upstox gives no trade tape", "", "UNAVAILABLE", ""),
    ("Daily sell qty", "d_sell_qty", "UNAVAILABLE", "1d", "shares", "seller-initiated classification", "", "UNAVAILABLE", ""),
    ("Daily buy/sell qty ratio", "d_buy_sell_qty_ratio", "UNAVAILABLE", "1d", "ratio", "", "", "UNAVAILABLE", ""),
    ("Daily buy vwap", "d_buy_vwap", "UNAVAILABLE", "1d", "INR", "", "", "UNAVAILABLE", ""),
    ("Daily sell vwap", "d_sell_vwap", "UNAVAILABLE", "1d", "INR", "", "", "UNAVAILABLE", ""),
    ("Daily buy trade count", "d_buy_trades", "UNAVAILABLE", "1d", "count", "", "", "UNAVAILABLE", ""),
    ("Daily sell trade count", "d_sell_trades", "UNAVAILABLE", "1d", "count", "", "", "UNAVAILABLE", ""),
    ("Daily buy avg qty", "d_buy_avg_qty", "UNAVAILABLE", "1d", "shares/trade", "= Daily buy qty / Daily buy trade count in legacy (100% of 597 rows); both inputs unavailable", "", "UNAVAILABLE; paper quantity uses fallback 100 (simulation quantity, not a market value)", "basis of the frozen quantity convention"),
    ("Daily sell avg qty", "d_sell_avg_qty", "UNAVAILABLE", "1d", "shares/trade", "", "", "UNAVAILABLE", ""),
    ("15m open", "m15_open", "VERIFIED DERIVATION", "15m completed [0]", "INR", "first open of 1m bars in the session-aligned 15m window (09:15, 09:30, ...)", "1 bar", "EARLY_SESSION before 09:30", "legacy 15m close == Ltp in 600/600 rows: Chartink columns are the FORMING bar; native uses the last COMPLETED bar"),
    ("15m high", "m15_high", "VERIFIED DERIVATION", "15m completed [0]", "INR", "max high of window", "1 bar", "EARLY_SESSION", "forming vs completed difference"),
    ("Prev 15m high", "m15_high_1", "VERIFIED DERIVATION", "15m completed [-1]", "INR", "high of the completed bar before [0]", "2 bars", "EARLY_SESSION", "native anchor uses m15_high (last completed) as the fixed trigger, never a moving forming high"),
    ("15m low", "m15_low", "VERIFIED DERIVATION", "15m completed", "INR", "", "1 bar", "EARLY_SESSION", ""),
    ("Prev 15m low", "m15_low_1", "VERIFIED DERIVATION", "15m completed [-1]", "INR", "", "2 bars", "EARLY_SESSION", ""),
    ("15m close", "m15_close", "VERIFIED DERIVATION", "15m completed", "INR", "", "1 bar", "EARLY_SESSION", ""),
    ("15m volume", "m15_vol", "VERIFIED DERIVATION", "15m completed", "shares", "sum of 1m volumes (REST candles or vtt deltas)", "1 bar", "EARLY_SESSION", ""),
    ("15m vwap", "m15_session_vwap", "APPROXIMATION", "session, 15m bars", "INR", "cumulative HLC3 x volume over today's completed 15m bars. NOT exchange ATP.", "1 bar", "EARLY_SESSION", "legacy '15m vwap' == 'Vwap' in 504/600 rows: it behaves like session VWAP"),
    ("15m ema", "m15_ema20", "APPROXIMATION", "15m completed, continuous across sessions", "INR", "EMA20 over completed 15m closes incl. 5 prior sessions", "~60 bars", "EARLY_SESSION", "period not labelled; 20 assumed from scanner formulas"),
    ("15m avg true range", "m15_atr14", "APPROXIMATION", "15m completed", "INR", "ATR14 Wilder over completed 15m bars", "~40 bars", "EARLY_SESSION", ""),
    ("15m supertrend(7,3)", "m15_supertrend_7_3", "APPROXIMATION", "15m completed", "INR", "Supertrend(7,3)", "~30 bars", "EARLY_SESSION", "not used by native structure (v20 structure is VWAP-only)"),
    ("5m open", "m5_open", "VERIFIED DERIVATION", "5m completed", "INR", "", "1 bar", "MISSING", "legacy 5m close == Ltp in 600/600 rows (forming bar)"),
    ("5m high", "m5_high", "VERIFIED DERIVATION", "5m completed", "INR", "", "1 bar", "MISSING", ""),
    ("5m low", "m5_low", "VERIFIED DERIVATION", "5m completed", "INR", "", "1 bar", "MISSING", ""),
    ("5m close", "m5_close", "VERIFIED DERIVATION", "5m completed", "INR", "", "1 bar", "MISSING", ""),
    ("5m volume", "m5_vol", "VERIFIED DERIVATION", "5m completed", "shares", "", "1 bar", "MISSING", ""),
    ("5m buy qty", "m5_buy_qty", "UNAVAILABLE", "5m", "shares", "executed buyer-initiated quantity", "", "UNAVAILABLE", ""),
    ("5m sell qty", "m5_sell_qty", "UNAVAILABLE", "5m", "shares", "", "", "UNAVAILABLE", ""),
    ("5m buy/sell qty ratio", "m5_buy_sell_qty_ratio", "UNAVAILABLE", "5m", "ratio", "v20 strict RATIO gate input; replaced by RANGE_LOCATION in native_v1 (REPLACED EXPERIMENT)", "", "UNAVAILABLE", ""),
    ("5m buy vwap", "m5_buy_vwap", "UNAVAILABLE", "5m", "INR", "", "", "UNAVAILABLE", "== Daily buy vwap in 579/600 legacy rows (legacy data-quality issue)"),
    ("5m sell vwap", "m5_sell_vwap", "UNAVAILABLE", "5m", "INR", "", "", "UNAVAILABLE", ""),
    ("1m open", "m1_open", "VERIFIED DERIVATION", "1m completed", "INR", "", "1 bar", "MISSING", ""),
    ("1m high", "m1_high", "VERIFIED DERIVATION", "1m completed", "INR", "", "1 bar", "MISSING", ""),
    ("1m low", "m1_low", "VERIFIED DERIVATION", "1m completed", "INR", "", "1 bar", "MISSING", ""),
    ("1m buy orders quantity", "m1_buy_orders_qty", "UNAVAILABLE", "1m", "shares", "Chartink incoming buy-order quantity in the interval. Upstox `tbq` is STANDING total bid quantity of displayed depth: a different metric, not substituted.", "", "UNAVAILABLE", ""),
    ("1m sell order quantity", "m1_sell_orders_qty", "UNAVAILABLE", "1m", "shares", "as above (`tsq` is standing ask depth)", "", "UNAVAILABLE", ""),
    ("1m buy vs sell orders quantity ratio", "m1_buy_sell_orders_ratio", "UNAVAILABLE", "1m", "ratio", "legacy order-share FLOW group input", "", "UNAVAILABLE", ""),
    ("Ttm eps", "ttm_eps", "UNAVAILABLE", "", "INR", "fundamentals not in Upstox market data", "", "UNAVAILABLE", ""),
    ("Ttm pe", "ttm_pe", "UNAVAILABLE", "", "x", "", "", "UNAVAILABLE", ""),
    ("Book value", "book_value", "UNAVAILABLE", "", "INR", "", "", "UNAVAILABLE", ""),
    ("P/b", "pb", "UNAVAILABLE", "", "x", "", "", "UNAVAILABLE", ""),
    ("As roce", "roce", "UNAVAILABLE", "", "%", "", "", "UNAVAILABLE", ""),
    ("As ronw", "ronw", "UNAVAILABLE", "", "%", "", "", "UNAVAILABLE", ""),
    ("As debt/equity", "debt_equity", "UNAVAILABLE", "", "x", "", "", "UNAVAILABLE", ""),
    ("Stock vs sector %", "stock_vs_sector_pct", "UNAVAILABLE", "", "%", "no sector index mapping in v1", "", "UNAVAILABLE", "== '% change' in 600/600 legacy rows: legacy column did not measure sector-relative performance"),
]

NATIVE_ONLY = [
    ("m1_vwap", "APPROXIMATION", "session HLC3xV over completed 1m bars (EARLY MOMENTUM input)"),
    ("m1_close_1", "VERIFIED DERIVATION", "previous completed 1m close"),
    ("m1_vol_sma10", "VERIFIED DERIVATION", "SMA10 of completed 1m volumes (continuous across sessions)"),
    ("m5_high_1", "VERIFIED DERIVATION", "previous completed 5m high"), ("m5_close_1", "VERIFIED DERIVATION", "previous completed 5m close"),
    ("m5_low_1", "VERIFIED DERIVATION", "previous completed 5m low"),
    ("m5_vol_sma10", "VERIFIED DERIVATION", "SMA10 of completed 5m volumes"), ("m5_vol_sma20", "VERIFIED DERIVATION", "SMA20 of completed 5m volumes"),
    ("m5_atr14", "APPROXIMATION", "ATR14 Wilder on completed 5m bars (early-session stop reference before 09:30)"),
    ("m15_ema20_1", "VERIFIED DERIVATION", "15m EMA20 one completed bar earlier"), ("m15_ema50", "APPROXIMATION", "15m EMA50"),
    ("m15_vol_sma20", "VERIFIED DERIVATION", "SMA20 of completed 15m volumes"),
    ("d_sma10", "VERIFIED DERIVATION", "SMA10 of daily closes incl. live LTP"),
    ("d_supertrend_10_3", "APPROXIMATION", "daily Supertrend(10,3)"), ("d_accdist", "APPROXIMATION", "cumulative accumulation/distribution (standard CLV x volume)"),
    ("d_accdist_1", "APPROXIMATION", "AccDist one session earlier"), ("d_accdist_up2_count10", "APPROXIMATION", "count of last 10 sessions with AccDist > AccDist 2 sessions earlier"),
    ("d_vol_sma20", "VERIFIED DERIVATION", "SMA20 of prior daily volumes"),
    ("d_vol_sma10", "VERIFIED DERIVATION", "SMA10 of prior daily volumes (Chartink Top Loser volume test)"),
    ("w_close_1", "VERIFIED DERIVATION", "last COMPLETED ISO-week close"), ("w_sma10_1", "VERIFIED DERIVATION", "weekly SMA10 at last completed week"),
    ("w_supertrend_1", "APPROXIMATION", "weekly Supertrend(10,3) at last completed week"), ("w_close_2", "VERIFIED DERIVATION", "close two completed weeks ago"),
    ("w_sma10_2", "VERIFIED DERIVATION", ""), ("w_supertrend_2", "APPROXIMATION", ""),
    ("day_range_location", "VERIFIED DERIVATION", "(LTP - day low)/(day high - day low): NEW native rule input"),
    ("prev_close", "EXACT SOURCE", "feed ltpc.cp"),
    ("bucket_volume_blast", "VERIFIED DERIVATION", "1 if VOLUME BLAST fired in the same completed 5m bucket"),
    ("m1_close", "VERIFIED DERIVATION", "completed 1m close"), ("m1_vol", "VERIFIED DERIVATION", "completed 1m volume"),
    ("m15_vol", "VERIFIED DERIVATION", ""), ("d_close", "EXACT SOURCE", "live LTP as today's daily close"),
    ("minutes_since_open", "VERIFIED DERIVATION", "minutes from 09:15 IST to the evaluation boundary (time-dependent thresholds)"),
    ("m1_buy_qty", "UNAVAILABLE", "Chartink 1m executed buyer-initiated quantity (V19.3 impulse input); not in Upstox"),
    ("m1_sell_qty", "UNAVAILABLE", "Chartink 1m executed seller-initiated quantity; not in Upstox"),
]


def known_fields():
    from .features import UNAVAILABLE_FIELDS
    out = {r[1] for r in R} | {n[0] for n in NATIVE_ONLY} | set(UNAVAILABLE_FIELDS)
    out |= {"m1_session_vwap", "m5_session_vwap", "m15_session_vwap", "d_macd_signal", "m1_high_1", "m1_low_1",
            "m15_open_1", "m5_open_1", "m1_open_1", "m1_vol_sma20", "m15_vol_sma10", "m5_vol_partial",
            "m1_vol_partial", "m15_vol_partial", "m5_ema20"}
    return out


def legacy_columns(snap) -> dict:
    """Legacy-named columns for /api/columns. Unavailable values are explicit strings, never numbers."""
    out = {}
    for legacy, native, status, *_rest in R:
        v = snap.get(native) if snap is not None else None
        if status == "UNAVAILABLE":
            out[legacy] = "UNAVAILABLE (not provided by Upstox)"
        elif v is None:
            reason = getattr(snap, "status", {}).get(native, "MISSING") if snap is not None else "MISSING"
            out[legacy] = None if reason != "EARLY_SESSION" else "Not used before 09:30 IST"
        else:
            out[legacy] = round(v, 4) if isinstance(v, float) else v
    return out


def registry_json():
    rows = [{"legacy_column": r[0], "native_field": r[1], "status": r[2], "timeframe_offset": r[3], "meaning_units": r[4],
             "derivation": r[5], "warmup": r[6], "missing_behaviour": r[7], "legacy_evidence": r[8],
             "original_source": "Chartink scanner dashboard column", "precision": "float64; display 2 dp (INR)",
             "timestamp": "evaluation boundary B (IST); quote fields carry ltt/recv", "adjustment_basis":
             "Upstox candles as delivered; corporate-action adjustment basis NOT YET VERIFIED"} for r in R]
    rows += [{"legacy_column": None, "native_field": n, "status": s, "derivation": d, "original_source": "native"}
             for n, s, d in NATIVE_ONLY]
    return {"schema": "qtn.field_registry.v1", "statuses": ["EXACT SOURCE", "VERIFIED DERIVATION", "APPROXIMATION",
                                                              "UNAVAILABLE", "REPLACED EXPERIMENT"], "fields": rows}


if __name__ == "__main__":
    print(json.dumps(registry_json(), indent=1, ensure_ascii=False))
