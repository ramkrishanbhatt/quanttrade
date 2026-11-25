# SCANNER_COLUMN_PARITY — Chartink legacy → Upstox-native (native_v1)

Generated 2026-10-16 from `qtn/registry.py` and `rules/native_v1_main.json` (machine-readable copy: `docs/field_registry.json`).

**Statuses.** EXACT SOURCE = field delivered by Upstox as-is · VERIFIED DERIVATION = standard formula reproduced from
Upstox inputs on completed, session-aligned bars · APPROXIMATION = reproducible but Chartink's exact internals
(seeding, smoothing, forming-bar timing) are unpublished, so tolerance must be measured · UNAVAILABLE = not obtainable
from Upstox; never simulated · REPLACED EXPERIMENT = legacy rule changed into a new, separately documented rule.

**What "verified" does not mean yet.** No timestamp-aligned comparison against live Chartink values has been run: that
needs an authorised Upstox session on a trading day (see *Pending parity checks*). Until then every APPROXIMATION and
VERIFIED DERIVATION is a formula-level statement, not a measured tolerance.

## Evidence from legacy exports (2026-10-15, 600 scanner rows)
| Observation | Share | Consequence |
|---|---|---|
| `5m close` == `Ltp` and `15m close` == `Ltp` | 600/600 | Chartink intraday columns are the **forming** bar. Native uses the last **completed** bar → systematic timing difference. |
| `15m vwap` == `Vwap` | 504/600 | Legacy "15m vwap" behaves like session VWAP. Native: exchange ATP for daily VWAP, HLC3×V over completed 15m bars for "15m vwap". |
| `Vo 20 sma - v/smar` ≈ Daily volume / Daily avg vol 20d (±5%) | 593/600 | Ratio is cumulative-day volume vs 20-day average — **not** time-of-day RVOL, not 5m relative volume. |
| `Daily buy avg qty` == buy qty / buy trade count | 597/597 | The frozen paper-quantity convention depends on executed-trade classification → UNAVAILABLE → fallback 100. |
| `Stock vs sector %` == `% change` | 600/600 | Legacy column did not measure sector-relative performance. |
| `5m buy vwap` == `Daily buy vwap` | 579/600 | Legacy 5m flow VWAPs are largely daily values (legacy data quality issue). |
| `Price` == `Ltp` | 57/600 | "Price" is an alert-time price, not LTP. |

## Critical feasibility constraint
Upstox Market Data Feed V3 provides LTP/LTT/LTQ, close price, 5/30-level depth, total bid/ask quantity (`tbq`/`tsq`,
*standing* depth), average traded price (`atp`), volume today (`vtt`) and OHLC (1d, I1). It provides **no trade tape and
no aggressor classification**. Therefore every Chartink buyer/seller-initiated quantity, trade count, average trade size,
buy/sell VWAP and "orders received" quantity is **UNAVAILABLE**. `tbq/tsq` are not substituted for incoming order
quantities, candle colour is not used as executed flow, and no proxy is labelled as parity.

## Scanner families
### BREAKOUT DETECTOR
- side/role: long / primary · credit group `m5_volume_breakout` · evaluated on `m5_complete` · enabled: **True**
- parity: **VERIFIED DERIVATION (completed-bar timing)**
- rule: `ALL(m5_close > m5_high_1; m5_close > m5_open; m5_vol > m5_vol_sma20 x 1.5)`
- rationale: Completed 5m bar closes above the prior 5m high on a green body with volume >1.5x its 20-bar SMA.
- invalidation: Next completed 5m close back below the breakout bar's low or a RISK-OFF event.
### EARLY MOMENTUM DISCOVERY
- side/role: long / primary · credit group `m1_momentum` · evaluated on `m1_complete` · enabled: **True**
- parity: **APPROXIMATION (1m VWAP = session HLC3xV from 1m bars; Chartink formula unpublished)**
- rule: `ALL(m1_close > m1_open; m1_close > m1_close_1; m1_close > m1_vwap; m1_vol > m1_vol_sma10 x 1.5)`
- rationale: Completed 1m bar green, above the prior 1m close and above session VWAP with volume >1.5x 10-bar SMA.
- invalidation: 1m close back below session VWAP.
### VOLUME BLAST DETECTOR
- side/role: long / primary · credit group `m5_volume_breakout` · evaluated on `m5_complete` · enabled: **True**
- parity: **VERIFIED DERIVATION (completed-bar timing)**
- rule: `ALL(m5_vol > m5_vol_sma20 x 2)`
- rationale: Completed 5m volume >2x its 20-bar SMA. Direction-neutral volume expansion; shares credit group with Breakout because both are 5m volume-vs-SMA20 tests (no duplicate credit).
- invalidation: Not applicable (event).
### SWING ACCUMULATION BUILDER
- side/role: long / primary · credit group `daily_accumulation` · evaluated on `m5_complete` · enabled: **True**
- parity: **APPROXIMATION (daily = completed history + in-progress session; AccDist formula assumed standard)**
- rule: `ALL(d_close > d_ema20; d_ema20 > d_ema50; d_rsi14 > 50; d_accdist > d_accdist_1; d_accdist_up2_count10 >= 4)`
- rationale: Daily trend up (close>EMA20>EMA50), RSI14>50, AccDist rising today and on >=4 of the last 10 days vs 2 days earlier.
- invalidation: Daily close below EMA20.
### INSTITUTIONAL BUYING DETECTOR
- side/role: long / primary · credit group `flow_trend` · evaluated on `m5_complete` · enabled: **False**
- parity: **UNAVAILABLE (flow branch) - family disabled**
- rule: `ALL(m15_close > m15_ema20; m15_ema20 > m15_ema50; d_accdist > d_accdist_1; d_close > d_vwap; ANY(ALL(m5_buy_sell_qty_ratio > 1.25; m5_buy_sell_trade_ratio > 1.25; m5_buy_vwap > m5_sell_vwap) | ALL(d_buy_sell_qty_ratio > 1.25; d_buy_sell_trade_ratio > 1.25; d_buy_vwap > d_sell_vwap)); ANY(m5_vol > m5_vol_sma10 x 2 | m15_vol > m15_vol_sma20 x 1.5 | d_vol > d_vol_sma20 x 1.2))`
- rationale: Legacy: 15m trend + daily AccDist/VWAP + executed-flow ratios + volume expansion.
- invalidation: n/a
- disabled because: UNAVAILABLE: requires Chartink buyer/seller-initiated quantity, trade-count and buy/sell VWAP fields that Upstox does not provide. Legacy label only; name does not identify institutions.
### RISK-OFF / LONG EXIT STATE
- side/role: short / primary · credit group `m15_breakdown` · evaluated on `m5_complete` · enabled: **True**
- parity: **VERIFIED DERIVATION (completed 15m bars; daily close = live LTP)**
- rule: `ALL(m15_close < m15_ema20; m15_high < m15_high_1; m15_vol > m15_vol_sma20 x 1.5; ANY(d_close < d_sma10 | d_close < d_supertrend_10_3))`
- rationale: 15m close below EMA20 with a lower 15m high on volume >1.5x SMA20, and daily close below SMA10 or Supertrend(10,3). Bearish primary AND immediate long exit.
- invalidation: 15m close back above EMA20 (see SHORT EXIT).
### EXHAUSTION + SELLER DOMINANCE DETECTOR
- side/role: short / primary · credit group `m5_exhaustion` · evaluated on `m5_complete` · enabled: **False**
- parity: **UNAVAILABLE (flow clause) - family disabled**
- rule: `ALL(m5_high >= m5_high_1; m5_close < m5_open; m5_close < m5_close_1; m15_ema20 <= m15_ema20_1; m5_buy_sell_qty_ratio < 0.8)`
- rationale: Legacy: new high rejected (red bar, lower close), 15m EMA20 flat/falling, sellers dominate executed flow.
- invalidation: n/a
- disabled because: UNAVAILABLE: clause '5m buyer/seller qty ratio < 0.80' needs Chartink executed-flow classification. See EXHAUSTION STRUCTURE (native) for the reproducible subset.
### EXHAUSTION STRUCTURE (native)
- side/role: short / primary · credit group `m5_exhaustion` · evaluated on `m5_complete` · enabled: **True**
- parity: **REPLACED EXPERIMENT (legacy Exhaustion minus the unavailable seller-dominance clause; NOT seller dominance)**
- rule: `ALL(m5_high >= m5_high_1; m5_close < m5_open; m5_close < m5_close_1; m15_ema20 <= m15_ema20_1)`
- rationale: Completed 5m bar makes/equals a new high but closes red below the prior close while the 15m EMA20 is flat or falling.
- invalidation: Next completed 5m close above the exhaustion bar high.
### SHORT EXIT (COVER EXIT)
- side/role: short / exit · credit group `m15_reclaim` · evaluated on `m5_complete` · enabled: **True**
- parity: **VERIFIED DERIVATION (completed 15m bars)**
- rule: `ALL(m15_close > m15_ema20; m15_low > m15_low_1; m15_vol > m15_vol_sma20 x 1.5)`
- rationale: 15m close above EMA20 with a higher 15m low on volume >1.5x SMA20: immediate short exit and short-entry veto.
- invalidation: n/a (exit event).
### SCANNER GROUP A — FRESH WEEKLY BULL CROSS
- side/role: long / context · credit group `weekly_mast` · evaluated on `m5_complete` · enabled: **True**
- parity: **VERIFIED DERIVATION (weeks = ISO weeks from daily candles; completed weeks only)**
- rule: `ALL(w_close_1 > w_sma10_1; w_close_1 > w_supertrend_1; ANY(w_close_2 <= w_sma10_2 | w_close_2 <= w_supertrend_2))`
- rationale: Last completed week closed above weekly SMA10 and Supertrend(10,3) after being at/below one of them the week before.
- invalidation: Weekly close back below SMA10.
### SCANNER GROUP B — FRESH WEEKLY BEAR CROSS
- side/role: short / context · credit group `weekly_mast` · evaluated on `m5_complete` · enabled: **True**
- parity: **VERIFIED DERIVATION (mirror of Group A)**
- rule: `ALL(w_close_1 < w_sma10_1; w_close_1 < w_supertrend_1; ANY(w_close_2 >= w_sma10_2 | w_close_2 >= w_supertrend_2))`
- rationale: Last completed week closed below weekly SMA10 and Supertrend(10,3) after being at/above one of them the week before.
- invalidation: Weekly close back above SMA10.
### TOP GAINER DETECTOR / TOP LOSER DETECTOR
- **Documented gap.** Formulas were not present in the supplied screenshots. They are outcome labels, not confluence or score
  inputs (handbook §4). The native EOD shows top movers *within the declared universe* only. The legacy
  one-bearish-family + Top Loser short path is **not** carried into native_v1.

## Confluence, confirmation and entry (native_v1 vs legacy v20)
- Same completed 5m bucket; ≥ 2 **distinct credit groups** among side primaries. Breakout and Volume Blast share
  `m5_volume_breakout` (both 5m volume-vs-SMA20 tests) → no duplicate credit. Legacy counted families.
- Conflict: long blocked by any bearish primary in the bucket; short blocked by ≥ 2 bullish credit groups (legacy rule).
- Hard conflict: same-bucket exit family for that side (RISK-OFF for longs, COVER for shorts).
- Confirmation required: STRUCTURE (LTP vs daily VWAP/ATP; after 09:30 also vs 15m session VWAP) and PARTICIPATION (Volume
  Blast in bucket). Optional, any 2 of 3: MOMENTUM, RANGE_LOCATION (**REPLACED EXPERIMENT** for the unavailable v20 5m
  buy/sell ratio gate), TREND. Unknown required input → WATCHLIST, never entry.
- Veto: fresh weekly cross against the trade (MAST); UNKNOWN is disclosed, not assumed.
- Entry: 09:20–14:00 IST, live (non-backfill) bucket, first post-qualification quote ≤ 90 s old, VWAP±0.3·ATR zone,
  stop 1.5·ATR beyond, stop distance ≤ 2 % (shadow 3.5 %), trigger extension ≤ 2 % (shadow 3 %) measured from the
  **completed** bar's high/low (never a moving high), T1 1.6R, T2 3.4R, ≤ 5 new entries per bucket.
- Before 09:30: daily ATP VWAP, 5m ATR and completed 5m high/low anchors; no 15m field enters any required calculation.

## Column registry
| Legacy column | Native field | Status | Timeframe/offset | Derivation / note | Missing behaviour |
|---|---|---|---|---|---|
| Ltp | `ltp` | EXACT SOURCE | tick | Upstox V3 feed ltpc.ltp (ltt = exchange last-trade time) | MISSING -> UNKNOWN; stale after QTN_STALE_AFTER_S |
| Price | `ltp` | APPROXIMATION | tick | Chartink 'Price' differs from 'Ltp' in 90.5% of 600 legacy rows (alert-time vs capture-time price). Native shows LTP only. · legacy: Price==Ltp in 57/600 rows | MISSING |
| Vwap | `d_vwap` | EXACT SOURCE | 1d session | Upstox full feed `atp` (average traded price, exchange-published) | MISSING (ltpc mode carries no atp) |
| Daily open | `d_open` | EXACT SOURCE | 1d | feed marketOHLC interval 1d .open | fallback: first 1m bar open (APPROXIMATION, flagged) |
| Daily high | `d_high` | EXACT SOURCE | 1d | feed marketOHLC 1d .high | fallback: max 1m high |
| Daily low | `d_low` | EXACT SOURCE | 1d | feed marketOHLC 1d .low | fallback: min 1m low |
| % change | `pct_change` | VERIFIED DERIVATION | 1d | 100*(ltp-cp)/cp, cp = feed ltpc.cp (previous close) · legacy: Day/session change; NOT return since entry or after exit | MISSING |
| Prev day high | `prev_day_high` | EXACT SOURCE | 1d [-1] | historical daily candle of previous session | MISSING |
| Prev day low | `prev_day_low` | EXACT SOURCE | 1d [-1] | historical daily candle of previous session | MISSING |
| Daily volume | `d_vol` | EXACT SOURCE | 1d session | feed `vtt` (volume traded today) | fallback: sum of 1m volumes (flagged) |
| Daily avg vol 20d | `d_avg_vol_20` | VERIFIED DERIVATION | 1d | SMA of the 20 previous COMPLETED daily volumes (today excluded) | INSUFFICIENT |
| Daily avg vol 30d | `d_avg_vol_30` | VERIFIED DERIVATION | 1d | SMA of 30 previous completed daily volumes | INSUFFICIENT |
| Vo 20 sma - v/smar | `d_vol_ratio` | VERIFIED DERIVATION | 1d | today's cumulative volume / SMA20 of prior daily volumes. NOT time-of-day RVOL and NOT 5m relative volume. · legacy: matches Daily volume / Daily avg vol 20d within 5% in 593/600 rows | INSUFFICIENT |
| Ema 20 | `d_ema20` | APPROXIMATION | 1d incl. forming session | EMA20 (SMA seed) over completed daily closes + live LTP as today's close · legacy: Chartink daily seeding/history depth unknown; tolerance to be measured | INSUFFICIENT |
| Ema 50 | `d_ema50` | APPROXIMATION | 1d incl. forming | EMA50 as above | INSUFFICIENT |
| Supertrend(7,3) | `d_supertrend_7_3` | APPROXIMATION | 1d incl. forming | Supertrend ATR(7, Wilder) x3, standard final-band carry · legacy: Chartink ATR smoothing unpublished | INSUFFICIENT |
| Rsi | `d_rsi14` | APPROXIMATION | 1d incl. forming | RSI14 Wilder · legacy: legacy column period not labelled; 14 assumed | INSUFFICIENT |
| Adx 14 | `d_adx14` | APPROXIMATION | 1d incl. forming | Wilder DMI/ADX14 | INSUFFICIENT |
| Macd(26,12,9) | `d_macd` | APPROXIMATION | 1d incl. forming | EMA12-EMA26 line (signal stored as d_macd_signal) · legacy: legacy column shows the MACD line only | INSUFFICIENT |
| Avg true range | `d_atr14` | APPROXIMATION | 1d incl. forming | ATR14 Wilder · legacy: period not labelled; 14 assumed | INSUFFICIENT |
| 52 w high | `w52_high` | VERIFIED DERIVATION | 1d | max high of last 250 daily candles incl. today · legacy: unadjusted vs adjusted basis to be confirmed with Upstox candle docs | INSUFFICIENT |
| 52 w low | `w52_low` | VERIFIED DERIVATION | 1d | min low of last 250 daily candles incl. today | INSUFFICIENT |
| Market cap | `market_cap` | UNAVAILABLE |  | not in Upstox market-data APIs · legacy: needs licensed fundamentals source | UNAVAILABLE |
| Delivery % | `delivery_pct` | UNAVAILABLE |  | NSE delivery data is end-of-day and not in the Upstox feed · legacy: NSE bhavcopy/MTO would be a separate dated source | UNAVAILABLE |
| Daily buy qty | `d_buy_qty` | UNAVAILABLE | 1d | Chartink buyer-initiated classification of executed trades; Upstox gives no trade tape | UNAVAILABLE |
| Daily sell qty | `d_sell_qty` | UNAVAILABLE | 1d | seller-initiated classification | UNAVAILABLE |
| Daily buy/sell qty ratio | `d_buy_sell_qty_ratio` | UNAVAILABLE | 1d |  | UNAVAILABLE |
| Daily buy vwap | `d_buy_vwap` | UNAVAILABLE | 1d |  | UNAVAILABLE |
| Daily sell vwap | `d_sell_vwap` | UNAVAILABLE | 1d |  | UNAVAILABLE |
| Daily buy trade count | `d_buy_trades` | UNAVAILABLE | 1d |  | UNAVAILABLE |
| Daily sell trade count | `d_sell_trades` | UNAVAILABLE | 1d |  | UNAVAILABLE |
| Daily buy avg qty | `d_buy_avg_qty` | UNAVAILABLE | 1d | = Daily buy qty / Daily buy trade count in legacy (100% of 597 rows); both inputs unavailable · legacy: basis of the frozen quantity convention | UNAVAILABLE; paper quantity uses fallback 100 (simulation quantity, not a market value) |
| Daily sell avg qty | `d_sell_avg_qty` | UNAVAILABLE | 1d |  | UNAVAILABLE |
| 15m open | `m15_open` | VERIFIED DERIVATION | 15m completed [0] | first open of 1m bars in the session-aligned 15m window (09:15, 09:30, ...) · legacy: legacy 15m close == Ltp in 600/600 rows: Chartink columns are the FORMING bar; native uses the last COMPLETED bar | EARLY_SESSION before 09:30 |
| 15m high | `m15_high` | VERIFIED DERIVATION | 15m completed [0] | max high of window · legacy: forming vs completed difference | EARLY_SESSION |
| Prev 15m high | `m15_high_1` | VERIFIED DERIVATION | 15m completed [-1] | high of the completed bar before [0] · legacy: native anchor uses m15_high (last completed) as the fixed trigger, never a moving forming high | EARLY_SESSION |
| 15m low | `m15_low` | VERIFIED DERIVATION | 15m completed |  | EARLY_SESSION |
| Prev 15m low | `m15_low_1` | VERIFIED DERIVATION | 15m completed [-1] |  | EARLY_SESSION |
| 15m close | `m15_close` | VERIFIED DERIVATION | 15m completed |  | EARLY_SESSION |
| 15m volume | `m15_vol` | VERIFIED DERIVATION | 15m completed | sum of 1m volumes (REST candles or vtt deltas) | EARLY_SESSION |
| 15m vwap | `m15_session_vwap` | APPROXIMATION | session, 15m bars | cumulative HLC3 x volume over today's completed 15m bars. NOT exchange ATP. · legacy: legacy '15m vwap' == 'Vwap' in 504/600 rows: it behaves like session VWAP | EARLY_SESSION |
| 15m ema | `m15_ema20` | APPROXIMATION | 15m completed, continuous across sessions | EMA20 over completed 15m closes incl. 5 prior sessions · legacy: period not labelled; 20 assumed from scanner formulas | EARLY_SESSION |
| 15m avg true range | `m15_atr14` | APPROXIMATION | 15m completed | ATR14 Wilder over completed 15m bars | EARLY_SESSION |
| 15m supertrend(7,3) | `m15_supertrend_7_3` | APPROXIMATION | 15m completed | Supertrend(7,3) · legacy: not used by native structure (v20 structure is VWAP-only) | EARLY_SESSION |
| 5m open | `m5_open` | VERIFIED DERIVATION | 5m completed |  · legacy: legacy 5m close == Ltp in 600/600 rows (forming bar) | MISSING |
| 5m high | `m5_high` | VERIFIED DERIVATION | 5m completed |  | MISSING |
| 5m low | `m5_low` | VERIFIED DERIVATION | 5m completed |  | MISSING |
| 5m close | `m5_close` | VERIFIED DERIVATION | 5m completed |  | MISSING |
| 5m volume | `m5_vol` | VERIFIED DERIVATION | 5m completed |  | MISSING |
| 5m buy qty | `m5_buy_qty` | UNAVAILABLE | 5m | executed buyer-initiated quantity | UNAVAILABLE |
| 5m sell qty | `m5_sell_qty` | UNAVAILABLE | 5m |  | UNAVAILABLE |
| 5m buy/sell qty ratio | `m5_buy_sell_qty_ratio` | UNAVAILABLE | 5m | v20 strict RATIO gate input; replaced by RANGE_LOCATION in native_v1 (REPLACED EXPERIMENT) | UNAVAILABLE |
| 5m buy vwap | `m5_buy_vwap` | UNAVAILABLE | 5m |  · legacy: == Daily buy vwap in 579/600 legacy rows (legacy data-quality issue) | UNAVAILABLE |
| 5m sell vwap | `m5_sell_vwap` | UNAVAILABLE | 5m |  | UNAVAILABLE |
| 1m open | `m1_open` | VERIFIED DERIVATION | 1m completed |  | MISSING |
| 1m high | `m1_high` | VERIFIED DERIVATION | 1m completed |  | MISSING |
| 1m low | `m1_low` | VERIFIED DERIVATION | 1m completed |  | MISSING |
| 1m buy orders quantity | `m1_buy_orders_qty` | UNAVAILABLE | 1m | Chartink incoming buy-order quantity in the interval. Upstox `tbq` is STANDING total bid quantity of displayed depth: a different metric, not substituted. | UNAVAILABLE |
| 1m sell order quantity | `m1_sell_orders_qty` | UNAVAILABLE | 1m | as above (`tsq` is standing ask depth) | UNAVAILABLE |
| 1m buy vs sell orders quantity ratio | `m1_buy_sell_orders_ratio` | UNAVAILABLE | 1m | legacy order-share FLOW group input | UNAVAILABLE |
| Ttm eps | `ttm_eps` | UNAVAILABLE |  | fundamentals not in Upstox market data | UNAVAILABLE |
| Ttm pe | `ttm_pe` | UNAVAILABLE |  |  | UNAVAILABLE |
| Book value | `book_value` | UNAVAILABLE |  |  | UNAVAILABLE |
| P/b | `pb` | UNAVAILABLE |  |  | UNAVAILABLE |
| As roce | `roce` | UNAVAILABLE |  |  | UNAVAILABLE |
| As ronw | `ronw` | UNAVAILABLE |  |  | UNAVAILABLE |
| As debt/equity | `debt_equity` | UNAVAILABLE |  |  | UNAVAILABLE |
| Stock vs sector % | `stock_vs_sector_pct` | UNAVAILABLE |  | no sector index mapping in v1 · legacy: == '% change' in 600/600 legacy rows: legacy column did not measure sector-relative performance | UNAVAILABLE |

### Native-only fields
| Field | Status | Meaning |
|---|---|---|
| `m1_vwap` | APPROXIMATION | session HLC3xV over completed 1m bars (EARLY MOMENTUM input) |
| `m1_close_1` | VERIFIED DERIVATION | previous completed 1m close |
| `m1_vol_sma10` | VERIFIED DERIVATION | SMA10 of completed 1m volumes (continuous across sessions) |
| `m5_high_1` | VERIFIED DERIVATION | previous completed 5m high |
| `m5_close_1` | VERIFIED DERIVATION | previous completed 5m close |
| `m5_low_1` | VERIFIED DERIVATION | previous completed 5m low |
| `m5_vol_sma10` | VERIFIED DERIVATION | SMA10 of completed 5m volumes |
| `m5_vol_sma20` | VERIFIED DERIVATION | SMA20 of completed 5m volumes |
| `m5_atr14` | APPROXIMATION | ATR14 Wilder on completed 5m bars (early-session stop reference before 09:30) |
| `m15_ema20_1` | VERIFIED DERIVATION | 15m EMA20 one completed bar earlier |
| `m15_ema50` | APPROXIMATION | 15m EMA50 |
| `m15_vol_sma20` | VERIFIED DERIVATION | SMA20 of completed 15m volumes |
| `d_sma10` | VERIFIED DERIVATION | SMA10 of daily closes incl. live LTP |
| `d_supertrend_10_3` | APPROXIMATION | daily Supertrend(10,3) |
| `d_accdist` | APPROXIMATION | cumulative accumulation/distribution (standard CLV x volume) |
| `d_accdist_1` | APPROXIMATION | AccDist one session earlier |
| `d_accdist_up2_count10` | APPROXIMATION | count of last 10 sessions with AccDist > AccDist 2 sessions earlier |
| `d_vol_sma20` | VERIFIED DERIVATION | SMA20 of prior daily volumes |
| `w_close_1` | VERIFIED DERIVATION | last COMPLETED ISO-week close |
| `w_sma10_1` | VERIFIED DERIVATION | weekly SMA10 at last completed week |
| `w_supertrend_1` | APPROXIMATION | weekly Supertrend(10,3) at last completed week |
| `w_close_2` | VERIFIED DERIVATION | close two completed weeks ago |
| `w_sma10_2` | VERIFIED DERIVATION |  |
| `w_supertrend_2` | APPROXIMATION |  |
| `day_range_location` | VERIFIED DERIVATION | (LTP - day low)/(day high - day low): NEW native rule input |
| `prev_close` | EXACT SOURCE | feed ltpc.cp |
| `bucket_volume_blast` | VERIFIED DERIVATION | 1 if VOLUME BLAST fired in the same completed 5m bucket |
| `m1_close` | VERIFIED DERIVATION | completed 1m close |
| `m1_vol` | VERIFIED DERIVATION | completed 1m volume |
| `m15_vol` | VERIFIED DERIVATION |  |
| `d_close` | EXACT SOURCE | live LTP as today's daily close |

## Distinctions kept explicit
- LTP & session change (`% change`) ≠ return since entry (`since_call_pct`) ≠ booked return ≠ post-exit %.
- Daily VWAP (exchange ATP) ≠ 15m session VWAP (HLC3×V approximation) ≠ 1m VWAP (HLC3×V approximation).
- Completed daily/weekly indicators (weekly references use completed ISO weeks) vs daily-with-forming-session (EMA/RSI/ADX/MACD/ATR/Supertrend use live LTP as today's close).
- Daily volume/SMA20 ≠ time-of-day RVOL ≠ 5m volume/SMA20.
- Incoming order quantities (Chartink, UNAVAILABLE) ≠ standing depth `tbq/tsq` (available, unused by rules).
- Executed buyer/seller classification (UNAVAILABLE) ≠ OHLCV/depth.

## Pending parity checks (need an authorised trading session)
1. Record Upstox feed + REST candles for one full session and the legacy Chartink export for the same session.
2. Compare at completed 5m boundaries: daily VWAP vs `atp`, 5m/15m OHLCV (expect forming-vs-completed offset), EMA/RSI/ATR/Supertrend tolerances, V/SMAR.
3. Confirm Upstox candle adjustment basis (corporate actions) and I1 OHLC `ts` semantics (bar start assumed).
4. Confirm the instruments BOD file URL (configurable `QTN_INSTRUMENTS_URL`; default not found in the docs page text).
5. Family-event overlap: per family, share of Chartink alerts reproduced within ±1 bucket, and native-only events.

## Strict Chartink-parity research mode (`rules/chartink_parity_v19_3.json`, role RESEARCH)
| Original V19.3 condition | Required data | Upstox availability | Exact / Approx / Unavailable | Native implementation | Validation status |
|---|---|---|---|---|---|
| LTP > Daily VWAP | LTP, session VWAP | `ltpc.ltp`, `atp` (full feed) | Exact source | `ltp > d_vwap` (as-of quote) | formula verified offline; live values not yet compared |
| LTP > 15m VWAP | session VWAP on 15m bars | derived from 1m candles | Approximation (HLC3×V, completed bars) | `ltp > m15_session_vwap` | pending live comparison |
| LTP > 15m Supertrend(7,3) | 15m OHLC | derived | Approximation (Wilder ATR) | `ltp > m15_supertrend_7_3` | pending |
| 5m Close ≥ 5m Open | 5m OHLC | derived | Verified derivation (completed bar, not forming) | `m5_close >= m5_open` | unit-tested |
| LTP ≥ 1m Open | 1m open | derived | Verified derivation | `ltp >= m1_open` | unit-tested |
| 1m Buy Quantity > 1m Sell Quantity | executed buyer/seller-initiated qty | **not provided** | **Unavailable** | `m1_buy_qty > m1_sell_qty` → UNKNOWN | — |
| Same-bucket Volume Blast | 5m volume, SMA20 | derived | Verified derivation | `bucket_volume_blast == 1` | unit-tested |
| Executed 5m buy/sell ratio ≥ 1.30 (≤ 09:35) / ≥ 1.50 | executed classification | **not provided** | **Unavailable** | `m5_buy_sell_qty_ratio` → UNKNOWN | — |
| Volume/SMA20 ≥ 2.00 | day volume, 20-day average | `vtt` + daily candles | Verified derivation | `d_vol_ratio >= 2.0` | pending live comparison |
| HARD: 1m Buy Orders Qty > 1m Sell Orders Qty | incoming order quantities | **not provided** (`tbq/tsq` are standing depth, NOT substituted) | **Unavailable** | `m1_buy_orders_qty > m1_sell_orders_qty` → UNKNOWN | — |

Result: STRUCTURE/IMPULSE/PARTICIPATION can PASS, but the hard FLOW gate is always UNKNOWN, so this mode records
**WATCHLIST — REQUIRED FLOW UNAVAILABLE** and opens no positions. That is the honest outcome of literal parity on
Upstox data. Before 09:30 the 15m structure fields are EARLY_SESSION → UNKNOWN (documented difference from the
all-timeframe V19.3 recipe). Short side = mirrored recipe; mirrored ratio thresholds are an assumption.

## Native experimental mode (`native_v1`, MAIN) — not equivalent to Chartink
Replaces the unavailable flow inputs with RANGE_LOCATION (price position in day range). That is **not** executed buying
or selling and is not labelled as such. Institutional Buying is disabled; Top Gainer/Loser add no confluence or score.
Long: required STRUCTURE (LTP > daily VWAP, and > 15m VWAP after 09:30) + PARTICIPATION (same-bucket Volume Blast) +
any 2 of MOMENTUM / RANGE_LOCATION ≥ 0.6 / TREND. Short: mirror (RANGE_LOCATION ≤ 0.4). Veto: opposite fresh weekly
cross; opposing exit family in the bucket; direction conflict. Caps: 5 per bucket, per-day and open caps declared
`null` (no cap) pending your decision.
