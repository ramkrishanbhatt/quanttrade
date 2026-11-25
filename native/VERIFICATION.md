# Verification results and readiness — 2026-10-16

Where: cloud workspace (Python 3.13, Node 22, headless Chromium). Mac code paths are Python 3.9 compatible by
construction (stdlib only, `from __future__ import annotations`), **but nothing has been run on the Mac yet**: the Mac
shell bridge fails with `listen EIO`.

## Ran and passed
| Check | Evidence |
|---|---|
| 75 Python unit/integration tests (19 review regressions + 14 ops/parity/auth/portfolio) | cloud: `bash run_tests.sh` → `Ran 75 tests … OK` (`docs/evidence/full_suite_AFTER.txt`). **Mac: must be run by you** |
| Review regressions failing before fixes | `docs/evidence/review_p1_BEFORE.txt`: 17 of 18 failed |
| Official protobuf golden bytes (runs without the SDK) | `tests/golden_feed_v3.hex` |
| 2 UI scripts (paper panel 16 checks, card binding 6 checks) | run against the native `web/` assets |
| Protobuf decoder vs official Upstox `MarketDataFeedV3.proto` | encoded with the official generated module, decoded by `qtn/proto.py` (ltp, ltt, atp, vtt, tbq, depth, 1d OHLC, market status) and the reverse |
| WebSocket client | local server: 302 redirect followed, handshake accept key, masked client binary frame, ping→pong, 126-length binary feed frame decoded |
| Session-aligned bars | 09:15 alignment, 15m not complete before 09:30, forming bar excluded, duplicate/out-of-order ticks counted, vtt-delta volume |
| Indicators | SMA/EMA, RSI vs Wilder's reference series (70.53), TR/ATR, Supertrend direction, AccDist |
| Rules | tri-state AND/OR/NOT, schema rejects unknown ops/keys/fields, early-session conditions cannot use 15m fields |
| Universe | ISIN join, ETF/FUT excluded by instrument metadata, symbol-mismatch exception recorded |
| Token store | file mode 0600, 03:30 IST expiry computation |
| Engine | correlated families earn one credit; DIAMOND opens once with fallback 100; restart reload prevents duplicates; backfill buckets never enter; stale/pre-qualification quotes block entry; early entries use daily ATP/5m anchors; exit-family exits immediately at first post-event quote; pre-entry alert cannot close; EXIT PENDING QUOTE resolves on next quote; short stop+T2 same update → AMBIGUOUS, loss sign correct; frozen booked % with post-exit updates; accounting Booked+Open = Day on one denominator, stale positions → INCOMPLETE |
| Fixture day (6 instruments) | events never precede bucket completion; unique position ids; entry ≥ qualification time; summaries reconcile |
| HTTP contract | `/api/report`, `/api/status`, `/api/positions/sync` (Main + Shadow summaries), `/api/columns` (UNAVAILABLE strings), `/api/registry`, `/api/eod` HTML, static UI, path traversal blocked, manual orders 403, `/auth/login` 401 without key |
| Desk in a real browser | headless Chromium on the fixture server: state `FIXTURE`, radar 6 calls, Main/Shadow tabs, booked tiles, card selection, decision evidence; only console error = blocked Google Fonts request in the sandbox |
| Upstox mode without network/credentials | desk reports `FEED ERROR` with the universe download error and `/api/health` 503 — no fabricated data |
| Legacy backup script on a copy | archive sha256, per-file hashes, SQLite integrity `ok`, py_compile, isolated legacy server smoke HTTP 200/200, `.fuse_hidden*` inventoried not copied, missing history reported |

## Not verified (blocked or needs you)
| Item | Why | What unblocks it |
|---|---|---|
| Real Upstox OAuth + token exchange | needs your API app + login | `.env` + `/auth/login` on the Mac |
| Real feed timestamps, subscription acks, reconnects, clock skew | needs authorised stream | first authorised session; `/api/status → feed_health` |
| Instrument BOD file URL | official page text has no link; default is configurable | first universe build |
| I1 OHLC `ts` semantics, candle adjustment basis | not in fetched docs | live sample |
| Rate-limit behaviour at 1,000 calls | limiter unit-free in cloud | first warm-up (≈30–35 min) |
| Column parity tolerances vs Chartink | needs same-session samples | see SCANNER_COLUMN_PARITY.md *Pending parity checks* |
| Legacy recovery package on the Mac | Mac shell bridge down | run `tools/make_legacy_backup.py` (LEGACY_RESTORE.md) |
| Python 3.9 runtime on the Mac | not run there by me (Codex ran the earlier 30-test version on the Mac) | `bash run_tests.sh` on the Mac |

## Measured performance
Snapshot build ≈14 ms per instrument per minute in the cloud container → ≈7 s per minute for 500 instruments on a
single thread (M2 is expected to be faster; measure with `/api/status → last_eval_ms`). Evaluation runs once per
completed minute; quotes are buffered meanwhile.

## Readiness (measured, not promised)
* Ready: offline engine, rules, lifecycle, accounting, storage, UI wiring, fixture checks.
* Not ready to call LIVE: no authorised Upstox session has been observed yet.
* Not ready for any real-money use: rules are unvalidated; governance checkpoints (5 / 10 / 18 sessions) start from
  the first full native session. Live broker execution is disabled and out of scope.
