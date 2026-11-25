# QuantTrade Next — Upstox-native Nifty 500 paper desk

**Status:** research software. Review fixes 2026-10-16: see `REVIEW_RESPONSE_2026-10-16.md`; strategy contract awaiting approval: `NATIVE_STRATEGY_CONTRACT.md`. PAPER ONLY. Live broker execution is disabled in code (`LIVE_BROKER_EXECUTION = False`; no
order endpoint exists). Rules are UNVALIDATED; nothing here claims a profitable edge.

* Port **8788** (legacy Chartink/Playwright app stays on 8787).
* Python **3.9+ standard library only** (no pip install). Node 18+ only for the UI tests.
* Separate database: `data/quanttrade_next.sqlite3` (fixture mode: `data/quanttrade_next_FIXTURE.sqlite3`).
* Reuses the approved three-panel desk UI (`web/`). Unavailable Chartink columns show `UNAVAILABLE (not provided by Upstox)`.

## Paths on your Mac
```
ROOT="/Users/ramkrishanbhatt/.codex/.chatgpt-projects/g-p-6ab1277e3e2081919e1b7eb1d34ec747"
APP="$ROOT/quanttrade_next"        # this app
LEGACY="$ROOT/chrome_capture_test"  # legacy app (untouched)
```

## One-time Upstox setup (you do this; never paste secrets into chat)
1. In the Upstox developer console create an API app. Redirect URL: `http://127.0.0.1:8788/auth/callback`.
2. Only if `.env` does not exist yet (never overwrite an existing one), run each line separately:
   ```
   cd "$APP"
   [ -f .env ] || cp .env.example .env
   open -e .env
   ```
   Fill `UPSTOX_API_KEY` and `UPSTOX_API_SECRET` locally.
3. `chmod 600 .env`

## Daily start (native)
```
cd "$APP"
python3 -B -m qtn doctor          # config check, shows whether a token exists (never prints secrets)
bash run_native.sh                   # serves http://127.0.0.1:8788
```
Then open **http://127.0.0.1:8788/auth/login** in your browser once per day (Upstox tokens expire ~03:30 IST).
The token is saved to `~/.quanttrade_next/upstox_token.json` (mode 600). The desk shows `AUTH REQUIRED` until then.

**History warm-up.** First start downloads ~2 years of daily candles and the last ~5 sessions of 1-minute candles for
every constituent (≈1,000 REST calls). Upstox allows 1,000 calls per 30 minutes per API, so the first warm-up takes
about **30–35 minutes**; start by **08:30 IST** (or run `python3 -B -m qtn bootstrap` after logging in). Caches live in
`data/cache/`. Instruments without history stay UNKNOWN and are never entered.

**Universe.** Downloads the Upstox NSE instrument file and the official Nifty 500 constituent CSV
(`ind_nifty500list.csv`). If NSE blocks the scripted download, save the CSV from niftyindices.com/nseindia.com to
`data/ind_nifty500list.csv` and restart. Membership version (sha256) and mapping exceptions are saved in
`data/universe_current.json` and the DB.

**Stop:** `Ctrl+C` in the terminal. If started elsewhere: `lsof -nP -iTCP:8788 -sTCP:LISTEN` then `kill <that PID>`.

## Fixture mode (no credentials, no market data)
`bash run_fixture.sh` → http://127.0.0.1:8788 runs a deterministic synthetic session, labelled **FIXTURE** everywhere,
in a separate database. Use it to see the UI/lifecycle; it is never LIVE.

## Tests
`bash run_tests.sh` (50 Python tests + 2 UI scripts). Live connection tests need an authorised session (see VERIFICATION.md).

## Desk states
`AUTH REQUIRED · CONNECTING · FEED ERROR · PRE-OPEN · WAITING FOR FIRST BUCKET · LIVE · DATA STALE · SESSION CLOSED ·
FIXTURE`. LIVE requires a streaming Upstox connection with a quote newer than 90 s.

## How a paper trade happens
1. Family conditions (`rules/native_v1_main.json`) are evaluated on completed, 09:15-aligned 1m/5m/15m bars.
2. Same completed 5m bucket with ≥2 distinct credit groups → confluence. Correlated families share a credit group.
3. Required STRUCTURE + PARTICIPATION and any 2 of MOMENTUM / RANGE_LOCATION / TREND; MAST veto.
4. Entry window 09:20–14:00, first fresh post-qualification quote, stop ≤2 %, extension ≤2 % → automatic paper
   position, 100 shares (fallback; Chartink daily buy avg qty is unavailable from Upstox), frozen at entry.
5. Exits: exit-family event after entry (immediate, first post-event quote, else EXIT PENDING QUOTE), stop/trail, T2,
   15:20 time exit. Same-update stop+T2 → AMBIGUOUS, stop assumed. Booked values freeze; later quotes update post-exit only.
6. Main (`native_v1`) and Shadow (`native_v1_shadow`, wider risk limits) are separate ledgers; Shadow never executes.

## Files
`qtn/` engine · `rules/` versioned JSON rulesets · `web/` reused UI · `tests/` + `tests_js/` · `tools/make_legacy_backup.py`
· `SCANNER_COLUMN_PARITY.md` + `docs/field_registry.json` · `LEGACY_RESTORE.md` · `VERIFICATION.md` · `CLEANUP_LEDGER.md`
