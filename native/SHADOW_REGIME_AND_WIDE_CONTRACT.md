# Paper shadows: market-direction gate and liquidity-extended universe (v1.0.0, 2026-10-21)

PAPER ONLY. Two new ledgers, each Main (`native_v1@f00e3ab75c00c6ab`) plus ONE change, so each effect is measured
on its own. Main, Shadow, parity and the trend-runner challengers are unchanged; every new behaviour is gated by
keys only these files contain (`regime_gate`, `universe_scope`, `entry_filters`).

| ruleset | file | change vs Main |
|---|---|---|
| `native_v1_regime` | `rules/challengers/native_v1_regime.json` | market-direction entry gate |
| `native_v1_wide` | `rules/challengers/native_v1_wide.json` | NIFTY 500 + liquid NSE stocks, circuit-limit entry filter |

## 1. native_v1_regime: market-direction gate (new entries only; exits unchanged)
At each 5m entry boundary B the desk computes:
* `index_pct` = NIFTY 50 last price vs previous close. Indices carry no volume, so no index VWAP exists; the latest
  index quote at evaluation time (a few seconds after B) is used.
* `adv_share` = share of CORE (NIFTY 500) stocks whose as-of price (last trade at/before B) is above their previous
  close; `n` = stocks with such a quote.

Rules (stated before testing, not fitted): no new LONG while `index_pct < 0` AND `adv_share < 0.35`; no new SHORT
while `index_pct > 0` AND `adv_share > 0.65`; fewer than 300 quotes or no index quote → `REGIME_UNKNOWN` (blocked).
The regime and the gate result are stored on each entry's assessment and in the funnel reasons.

Hindsight check on 2026-10-21 (the day that prompted it): it would have blocked **none** of Main's 37 entries:
from 09:20 to 10:25 NIFTY was +0.6 % to +1.0 % above its previous close with 24–50 % of stocks up; the broad sell-off
came after the entries. It is kept unchanged because tuning it to this one day would be overfitting.

## 2. native_v1_wide: liquidity-extended universe
* Core: the NIFTY 500 list as today (all other rulesets see only this).
* Extension (`core: false` members, `universe_scope: EXTENDED` rulesets only): NSE EQ-series stocks not in the core
  whose MEDIAN daily turnover over the previous 5 sessions' NSE bhavcopies is ≥ ₹5 crore and whose last close is
  ≥ ₹20; must trade in every one of the 5 files; mapped to Upstox by ISIN; capped at 1,400 by turnover. Built from
  previous sessions only (no look-ahead). 2026-10-21 dry run: 561 extra stocks (≈1,061 feed subscriptions incl.
  core; Upstox full-mode limit 2,000). Covers e.g. RAYMOND, IBULLSLTD, ONEPOINT, ARFIN, EMUDHRA, WHEELS, PASHUPATI.
* Circuit filter: no long within 1 % of the upper circuit, no short within 1 % of the lower circuit; limits from the
  Upstox full-quote snapshot at start-up (refreshed only on restart); unknown limits block the entry.
* Extension members are evaluated only after their own history is loaded (`warm`); they never delay the core start.
* Breadth shown in the UI and used by the regime gate stays core-only, so it remains comparable.
* Bhavcopies are fetched from nsearchives.nseindia.com and cached in `data/cache/bhav/`. If NSE is unreachable the
  extension is UNAVAILABLE for the day and everything else runs normally (state in `/api/status` bootstrap.extension).

Limitations: smaller and newer listings have more gaps, wider spreads and circuit risk; simulated fills ignore depth;
universe membership changes daily (survivorship/selection effects); circuit bands can change intraday.

## 3. Operations
Start-up work grows: history for ~1,060 instruments (~2 REST calls each, rate-limited) takes roughly 60–75 minutes
from a cold cache. Start the app by about 08:00 IST; the core (Main) becomes ready first. Measured on 2026-10-19
data: evaluating 7 rulesets on the 497 core stocks took 3.7 s at a 5m boundary (2.7 s with 3 rulesets); the
extension roughly doubles the snapshot work (estimate 6–8 s, not yet measured live).

Switches (in `.env` or the shell): `QTN_EXTENDED_UNIVERSE=` disables the extension; `QTN_RULES_CHALLENGERS=` disables
all challenger/shadow files in `rules/challengers/`; thresholds `QTN_EXT_MIN_TURNOVER_CR` (5), `QTN_EXT_MIN_PRICE`
(20), `QTN_EXT_SESSIONS` (5). Changing a threshold does not change any config hash, but it changes the wide universe,
so record it.

Governance as everywhere: ≥ 10 comparable completed sessions before review, ≥ 18 for walk-forward; minimums, not
proof. **KEEP MAIN / PAPER SHADOWS ONLY.**
