# native_v1: strategy contract (DRAFT, needs your approval)

**What it is.** A new, UNVALIDATED intraday hypothesis built from the reproducible technical parts of the legacy v20
alert-first model. It is **not** a migration of the Chartink strategy. Chartink's executed buy/sell and incoming
order-quantity conditions cannot be computed from Upstox data, so they are removed or replaced:

| Legacy element | native_v1 |
|---|---|
| INSTITUTIONAL BUYING DETECTOR | disabled (flow branch unavailable) |
| EXHAUSTION + SELLER DOMINANCE | disabled; replaced by EXHAUSTION STRUCTURE (native), the same rule without the seller-flow clause |
| v20 strict RATIO gate (5m buy/sell qty ratio) | replaced by RANGE_LOCATION (LTP in trade-side 40 % of day range), a new rule |
| FLOW group (1m order share ≥ 60 %) | removed |
| Top Loser short support path | not used |
| Families counted individually | Breakout + Volume Blast share one credit group |
| Chartink forming-bar timing | completed, coverage-checked bars only |

Fundamentals, delivery %, sector confirmation and news are **not** inputs. The UI widgets for them show UNAVAILABLE.

## Frozen parameters (config hash recorded per run)
Entry 09:20–14:00 IST · same 5m bucket ≥ 2 credit groups · required STRUCTURE + PARTICIPATION · any 2 of
MOMENTUM / RANGE_LOCATION / TREND · MAST veto · stop ≤ 2 % · trigger extension ≤ 2 % · T1 1.6R · T2 3.4R ·
breakeven after +1 % MFE or T1 · time exit 15:20 · 100 simulated shares · **max 5 new entries per 5m bucket,
no daily cap, no open-position cap, no sector cap**.

Shadow (`native_v1_shadow`): identical except stop ≤ 3.5 % and extension ≤ 3 %.

## Decisions only you can make (not changed)
1. Approve native_v1 as the forward-test baseline, or ask for changes first.
2. Selection limits: keep "5 per bucket, unlimited per day", or declare a daily / open-position / sector cap (that would be a new config hash).
3. Number of comparable forward sessions before any conclusion (governance default: review at 5, promotion review at 10, walk-forward at 18).

## Rules that never change silently
Any edit to `rules/*.json` produces a new config hash, a new ledger namespace and a new summary. Open positions keep
their original policy. Results from different hashes are never pooled.
