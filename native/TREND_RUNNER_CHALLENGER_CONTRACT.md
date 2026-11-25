# trend_runner_v1: paper exit challenger contract (v1.0.0, 2026-10-21)

PAPER ONLY. No broker order exists anywhere in this code path. Main (`native_v1@f00e3ab75c00c6ab`), Shadow
(`native_v1_shadow@7f85c71d3e4bf1e7`) and the parity research ledger are unchanged: their rule files, config hashes,
positions and history are untouched, and every challenger behaviour is gated by keys that only the challenger
rulesets contain (`exit_policy`, `reentry`).

Two isolated ledgers, so exit quality is never confused with re-entry:

| ruleset | file | purpose |
|---|---|---|
| `trend_runner_v1` | `rules/challengers/trend_runner_v1.json` | exit-only comparison: same entries as Main, different exit |
| `trend_runner_v1_reentry` | `rules/challengers/trend_runner_v1_reentry.json` | the same exit plus qualified re-entry |

Config hashes are printed by `python3 -m qtn rules` / shown in Rule Lab and `/api/status`; they change if a file changes.

## 1. Entry: identical to Main (frozen)
Families, confluence, confirmation, vetoes, entry window 09:20–14:00, anchors, `maximum_stop_distance_pct` 2.0 (an
ENTRY rejection gate, not a take-profit), `maximum_trigger_extension_pct` 2.0, 100 simulated shares, max 5 new
entries per 5m bucket. Entry price = first post-qualification trade, as Main. Frozen at entry: price, quantity,
original stop, config hash, entry snapshot and assessment. No symbol-specific rule exists.

## 2. Exit (what differs from Main)
Main today: VWAP − (0.3 + 1.5) × ATR trail (1.8 ATR, not a pure VWAP trail), breakeven after +1 % MFE or T1,
**liquidation at T2 (3.4 R)**, exit-family exits, time exit 15:20.

trend_runner_v1:
1. **No liquidation at T2.** T1/T2 remain reference milestones (T1 still arms breakeven protection). No
   percentage-based partial booking.
2. **Initial protective stop** unchanged (VWAP-zone − 1.5 ATR, ≤ 2 % at entry). It is never loosened.
3. **Before 09:30 IST**: Main's existing early policy (daily ATP/VWAP and completed-5m ATR14 anchors, 1.8 ATR). No
   15m field is used before 09:30.
4. **From 09:30 IST**: favourable-only trail at `m15_session_vwap − 1.0 × m15_atr14` (long; `+` for short), plus
   breakeven once protection is reached and price is beyond entry.
   * `m15_session_vwap` = cumulative session VWAP of typical price (H+L+C)/3 × volume over COMPLETED 15m bars of the
     session. It is NOT a rolling 15-minute VWAP and NOT exchange ATP (`d_vwap`); they are never aliased.
   * Levels update only from completed, coverage-checked bars (an incomplete bucket makes the field unknown and the
     stop simply does not move). Long stops only rise, short stops only fall.
   * Buffer 1.0 ATR is provisional. Replay evidence (tools/exit_variant_replay.py, 5 complete cache sessions
     2026-10-12..16 + 2026-10-21 positions): buffers 0 and 0.5 ATR were WORSE than the current rule on hindsight
     trending movers (paired difference CI below 0 on the short side), 1.0 ATR was not worse; 0 ATR only "helped" on
     2026-10-21's live positions because those entries failed immediately. Not tuned on any single symbol.
5. **Stop test is immediate**: every accepted trade (and every completed 1m bar) is tested against the stop in force
   at that time; a crossing exits at that trade without waiting for a 15m bar. Stop and target in the same bar: stop
   first (conservative). Gap through the stop: filled at the worse of stop and the first price beyond it, less 0.05 %.
6. **Revised exchange bars** (fixes a production gap seen on 2026-10-21, COROMANDEL 10:58): when Upstox's own 1m bar
   arrives after the tick-built bar was already tested and shows a more adverse extreme, it is re-tested against the
   stop that was in force for that minute.
7. **Exit-family exits** (RISK-OFF / LONG EXIT STATE; SHORT EXIT (COVER EXIT)) are a separate immediate path, as in Main:
   signal time = boundary, execution = first tradable quote at/after it; without one the position is EXIT PENDING QUOTE
   (never an invented fill).
8. **FAST_REVERSAL** (independent of the stop; see §3).
9. **Time exit 15:20** unchanged (intraday product).

Signal time, first eligible post-signal trade time and simulated execution time are persisted for every exit.

## 3. FAST_REVERSAL: standing order-book imbalance (honest data semantics)
Upstox Market Data Feed V3 `full` mode carries `tbq` / `tsq`, documented as "Total buy/sell quantity across all
levels": STANDING bid/ask quantity in the order book at the snapshot. They are not Chartink interval order-arrival
quantities, not executed buyer/seller (aggressor) flow and not institutional transactions. Verified 2026-10-21 11:14
via the full-quote API (LTTS: 73,524 bid vs 171,434 ask; 5 depth levels).

Derived per observation: `standing_bid_share = tbq / (tbq + tsq)`, `standing_ask_share = tsq / (tbq + tsq)`, with
receipt time, exchange trade time, source `upstox_feed_full.tbq/tsq`. Missing, negative or zero-total values are
UNKNOWN. Nothing is synthesised from OHLCV; history before this version was never stored and cannot be replayed.

* Opposing observation (long): `standing_ask_share ≥ 0.70` (ask ≥ 2.33 × bid); short: `standing_bid_share ≥ 0.70`.
* Debounce: 3 DISTINCT opposing observations within 90 s, each ≥ 5 s after the previous counted one and with a
  different (tbq, tsq) pair: repeated copies of one snapshot never count. A non-opposing valid observation resets.
* **IMMEDIATE** variant = the debounce alone. **PRICE_CONFIRMED** variant = debounce AND the trade price is below
  the low (long) / above the high (short) of the last completed 1m bar.
* `trend_runner_v1` ACTS on PRICE_CONFIRMED and records IMMEDIATE as a counterfactual signal (exit_events row,
  status `COUNTERFACTUAL — NOT ACTED`), so whipsaws are measurable on identical positions: a whipsaw is an IMMEDIATE
  signal after which the position later made a new MFE high.
* Trade-off: standing ask depth is often large in genuine up-trends (sellers stacking offers), so IMMEDIATE is
  expected to exit early often; price confirmation costs a little price on true reversals but should cut whipsaws.
  0.70 / 3 / 90 s are a-priori, uncalibrated values, stated before any data.
* If no valid book data exists for a position, its FAST_REVERSAL branch is UNAVAILABLE (shown on the position).

## 4. Re-entry (`trend_runner_v1_reentry` only)
* Only after the previous episode EXITED (never while open or EXIT PENDING QUOTE).
* A NEW post-exit qualification: a DIAMOND in a 5m bucket that starts at/after the exit time (families observed after
  the exit), with a fresh post-qualification trade. The old trigger, old bucket and old price are never reused.
* Cooldown 15 minutes after the exit; at most 2 episodes per symbol/side/day (1 re-entry); entry window as Main.
* Each episode is a new position id `<call key>#<n>` linked by `prior_position_id`, with its own call row, so the
  closed episode stays visible in Today's Simulated Calls. Ids are deterministic and persisted, so a restart cannot
  duplicate entries or exits.

## 5. Accounting
Exit freezes booked price, quantity, P/L and reason; post-exit return continues separately. Overall return =
100 × (realised + valid unrealised P/L) / cumulative entry notional (quantity-weighted; every episode's entry counts,
so with re-entry it is turnover, not account capital). Deployed notional = open positions' entry value. Costs are
modeled (indicative rates) and shown separately; stale/missing valuations are counted, never filled in.

## 6. Governance
Research checkpoints: ≥ 30 positions and ≥ 10 comparable COMPLETED sessions for review, ≥ 18 for walk-forward. These
are minimums, not proof of edge. No automatic promotion, no self-modifying rules. Verdict until then:
**KEEP MAIN / PAPER CHALLENGER ONLY**.
