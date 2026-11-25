# Operator checklist (PAPER ONLY)

```
APP="/Users/ramkrishanbhatt/.codex/.chatgpt-projects/g-p-6ab1277e3e2081919e1b7eb1d34ec747/quanttrade_next"
```

## A. One-time (before Monday)
1. **Upstox app.** Upstox Developer Apps → create app. Redirect URL: `http://127.0.0.1:8788/auth/callback`.
   The API key and secret are shown on that app's page. Base API access is free per Upstox's API page.
   The Analytics Token is free. No paid plan is needed for this app.
2. **Choose ONE auth mode and add it to `.env` (edit locally; never paste secrets anywhere).**
   * Recommended for leaving it running: **Analytics Token** (read-only, valid 1 year, no daily login).
     Developer Apps → **Analytics** tab → *Generate Token* → copy. Add to `.env`:
     ```
     QTN_AUTH_MODE=analytics
     UPSTOX_ANALYTICS_TOKEN=<paste here, in .env only>
     UPSTOX_ANALYTICS_TOKEN_GENERATED=<YYYY-MM-DD>
     ```
     Limit: Upstox lists Feed V3, historical candles V3, quotes and market status for this token. **News is not
     listed**, so headlines stay UNAVAILABLE in this mode. Restart-time intraday backfill may also be refused; if so,
     start the app before 09:15 so the stream covers the whole day.
   * Alternative: **OAuth** (`QTN_AUTH_MODE=oauth`, `UPSTOX_API_KEY`, `UPSTOX_API_SECRET`). Needs a browser login
     every day (token expires ~03:30 IST). Upstox also has an "Access Token Request" flow that sends an approval to
     your phone, but it needs a public webhook and your daily approval. It is not implemented, and not unattended.
3. `chmod 600 "$APP/.env"`
4. Python 3.9+ (`python3 --version`). No pip packages. Node only for the UI tests.
5. Optional holdings review: save `data/portfolio/holdings_<YYYY-MM-DD>.csv` with header `symbol,quantity,average_price,isin`.

## B. Every trading day
| When | Action | Analytics mode | OAuth mode |
|---|---|---|---|
| by 08:30 | start the app (warm-up ≈30–35 min the first time; less once cached) | `bash run_native.sh` | same |
| after start | log in | **not needed** | open `http://127.0.0.1:8788/auth/login` |
| any time | check | `http://127.0.0.1:8788/health` and `python3 -B -m qtn preflight` | same |
| after 15:35 | EOD report is written automatically | `data/reports/eod_<date>.html` | same |
| next day | **restart** the app (one process = one session date) | Ctrl+C, start again | same + login |

No Chartink or Moneycontrol browser tabs are needed for the new app.

## C. Commands (each on its own line)
```
cd "$APP"
python3 -B -m qtn preflight          # READY or exact blockers (no secrets printed)
python3 -B -m qtn bootstrap          # optional pre-market warm-up, measured
bash run_native.sh                   # start (foreground)
bash run_native_caffeinate.sh        # start and keep the Mac awake while it runs (optional)
bash run_tests.sh                    # all tests
python3 -B -m qtn backup             # consistent DB backup -> data/backups/*.sqlite3.gz
```
**Stop:** Ctrl+C in that Terminal. If started elsewhere: `lsof -nP -iTCP:8788 -sTCP:LISTEN`, then `kill <that PID>`.
A second instance refuses to start (lock file `data/qtn.lock`).

## D. Recovery
* **Health shows AUTH REQUIRED:** analytics → generate a new token, update `.env`, restart. oauth → `/auth/login`.
* **FEED ERROR / DATA STALE:** it retries by itself (1 → 60 s backoff). New entries pause; exits wait for fresh trades.
* **ENGINE STALLED:** Ctrl+C, start again. Positions reload from SQLite; no duplicates.
* **Database restore:** stop the app.
  `cp data/quanttrade_next.sqlite3 data/quanttrade_next.sqlite3.before_restore`
  `gunzip -c data/backups/<file>.sqlite3.gz > data/quanttrade_next.sqlite3`
  Then start again.

## E. Leaving the Mac running: honest limits
* Lid closed on battery → the Mac sleeps → no data, and the app shows DATA STALE afterwards. Use AC power. `caffeinate -s` only works on AC.
* Wi-Fi loss → automatic reconnect. Minutes that weren't observed stay UNKNOWN (no invented prices).
* Reboot or logout → the app stops. Start it again; there is no auto-start (no macOS settings were changed).
* NSE holidays: the holiday API is used in OAuth mode. If it isn't reachable, a holiday looks like a feed with no trades, and no entries can occur.
