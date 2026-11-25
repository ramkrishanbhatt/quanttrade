# QuantTrade Next — architecture (as implemented, 2026-10-16)

One Python process (`python3 -B -m qtn serve`), standard library only, port 8788. PAPER ONLY: there is no order code.

## Storage: SQLite only (no Redis, no Celery, no extra services)
Why: one process, one writer, roughly 500 instruments × 1 evaluation per minute. SQLite in WAL mode with short
transactions handles that with no extra moving parts. A cache server would add a failure point without a measured need.

| Lives in memory (rebuilt on restart) | Persists in `data/quanttrade_next.sqlite3` | Files under `data/` |
|---|---|---|
| Latest quote per instrument; last 240 accepted quotes per instrument (for as-of snapshots); 1m bars for today + ≤5 prior sessions; aggregated 5m/15m caches; latest snapshot per symbol | Rulesets by config hash (full JSON); family events; funnel rows; calls; paper positions (entry, exit, frozen P/L, trail, MFE/MAE, current LTP); trail history; sampled price paths; exit events; daily summaries; completed 1m candles; universe versions; news items; pattern observations | `universe_current.json` (+ dated versions); instrument file; `cache/daily_<date>.json.gz`, `cache/intraday_prior_<date>.json.gz`; `reports/eod_<date>.{html,json}`; `logs/qtn.log` (rotating, 5 MB × 10); `backups/*.sqlite3.gz` |

**Survives restart:** every call, position, trail and booked exit (loaded by config hash), plus events, so there are no
duplicate entries. Bars are rebuilt from cached history plus today's backfill. Backfilled minutes are evaluated as
history only, so they never open or close a trade.

## Components
```
 Upstox (read-only)                    qtn/                                     you
 ───────────────────                   ─────────────────────────────────────    ─────────────
 instrument file (public) ──┐          universe.py   Nifty 500 ⨝ ISIN, exceptions
 NSE index CSV (public) ────┴────────▶ upstox.py     auth (analytics|oauth), REST, rate limit 20/s·200/min·900/30min
 historical candles v3 ─────────────▶ app.py        bootstrap: 2y daily + 5 prior 1m sessions (cached, measured)
 intraday candles v3 (restart) ─────▶
 Market Data Feed V3 (wss) ─────────▶ ws.py+proto.py+feed.py  decode, normalize, watchdog, backoff+jitter
                                      bars.py       1m→5m/15m @09:15, coverage (observed / no-trade / UNKNOWN)
                                      features.py   as-of snapshot per boundary, indicators, UNKNOWN reasons
                                      rules.py      JSON ALL/ANY/NOT/AT-LEAST, tri-state, schema validation
                                      engine.py     families → same-bucket confluence → confirmation → rank →
                                                    paper entry → chronological stop/T2/trail → exit families →
                                                    time exit → frozen booking   (one runner per config hash)
                                      desk.py       clock, Main / Shadow / Parity-research / monitor-only runners
                                      ledger.py     SQLite + accounting
                                      report.py     desk JSON (reused UI)      ──────────────────────▶ browser :8788
 News API v2 (OAuth only) ──────────▶ news.py       headlines as context, sentiment UNKNOWN
                                      portfolio.py  holdings snapshot review   ◀── data/portfolio/holdings_<date>.csv
                                      eod.py lab.py auto EOD, coverage, patterns, Rule Lab ──────────▶ /reports, /rule_lab.html
                                      ops.py        preflight, lock, logs, backup
```

## Execution sequence (one trading day)
1. **startup**: single-instance lock, rotating log, load the Main / Shadow / Parity rulesets (each gets a config hash and a stored snapshot), plus monitor-only runners for any open positions from older hashes.
2. **authentication**: `QTN_AUTH_MODE=analytics` reads the read-only token (no daily login). `oauth` waits for `/auth/login`. The desk shows AUTH REQUIRED until one is valid.
3. **universe**: today's built universe, or download the instrument file + Nifty 500 CSV, join by ISIN, save the version and exceptions.
4. **historical warm-up**: per instrument, 2 years of daily and ~5 prior sessions of 1m candles (≈1,000 calls, ≈30–35 min first run, measured in `/health`). Cached per date.
5. **live feed**: WebSocket V3 `full` mode for the universe + 3 benchmarks + holdings + open positions. 45 s silence in market hours = hang → reconnect (1 → 60 s backoff + jitter).
6. **completed candles**: every minute boundary B (+3 s grace). A 5m/15m window counts only with zero UNKNOWN minutes.
7. **rules**: families evaluated on completed bars with the as-of quote (last trade ≤ B). Events go in bucket ceil5(B), and a bucket is judged only when it closes.
8. **ranked candidates**: ≥ 2 credit groups in the same bucket → required + optional confirmations → veto → entry window / risk plan → rank (score, groups, earliest discovery) → caps (per bucket, per day, open).
9. **paper entry**: the first trade printed at/after B (fresh `ltt`, received ≤ 90 s). Quantity 100 (fallback), frozen.
10. **trailing / exit**: evidence is consumed in time order: completed bars, then trades. A stop tightened at B ignores pre-B evidence. Exit-family event → exit at the first post-event trade, else EXIT PENDING QUOTE. Stop/T2 checked continuously; time exit at 15:20.
11. **frozen results**: exit price, time, reason and booked P/L freeze once. Current LTP and post-exit % keep updating separately.
12. **EOD**: written automatically at 15:35 (`data/reports/eod_<date>.html/.json`) with coverage warnings. Pattern observations are saved per config hash. Rule Lab compares configs over identical sessions.

## Main vs Shadow vs Parity, and config hashes
* `native_v1` (MAIN), `native_v1_shadow` (SHADOW: wider risk limits) and `chartink_parity_v19_3` (RESEARCH: literal V19.3) all run on the **same** snapshots and quotes.
* Each ruleset's hash = sha256 of its JSON. Every stored row is keyed `<id>@<hash>`. Changing one character of a rules file makes a new namespace. Old rows are kept, never merged and never relabelled.
* Open positions whose hash is no longer loaded are monitored by a **monitor-only** runner rebuilt from the stored ruleset snapshot (original stop/target/time-exit policy, no new entries).
* Non-MAIN ledgers can never be confused with MAIN in the UI (separate tabs) or in Rule Lab.

## What is deliberately absent
Broker order placement (none). Redis/Celery (not needed). LLMs in the decision loop (none). Fundamentals (no official
Upstox fundamentals API found → UNAVAILABLE). Executed-flow / order-quantity fields (not provided by Upstox → UNKNOWN).
