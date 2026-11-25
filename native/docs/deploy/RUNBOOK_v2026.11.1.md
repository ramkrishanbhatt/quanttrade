# Runbook: release v2026.11.1 (Mac + Hostinger KVM2), PAPER ONLY

Branch `eng/release-v2026.11.1`. It is **not** merged, pushed, tagged or deployed. Each of those needs the owner's approval.
Astra reviews on the night of 28 Nov.

This release keeps **one code line with two run profiles**. Only the environment differs:

| | Mac | Server (Hostinger KVM2, Mumbai) |
|---|---|---|
| Python | CPython 3.14 (python.org installer, `/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14`) | CPython 3.14 (`python:3.14.10-slim` image) |
| Start | `bash native.sh up` | `docker compose up -d` (Supervisor runs native, mast, controller, nightly) |
| Data dir | `./data` (`QTN_DATA_DIR` unset) | `/app/data` = host `/srv/quanttrade/data` |
| Upstox auth | `oauth` (daily login at `/auth/login`) | `analytics` (read-only Analytics Token in `deploy/secrets.env`) |
| Bind | `127.0.0.1:8788` | `0.0.0.0:8788` inside the container; only Caddy (80/443, TLS) is published |
| Passcode gate `QTN_ACCESS` | OFF | `PASSCODE_V1` (the entrypoint refuses to start without it) |
| UI focus / daily learn / retention | OFF / OFF / OFF | `CORE_FOCUS_V1` / `DAILY_LEARN_V1` / `DATA_RETENTION_V1` |
| Session start/stop | manual (`native.sh up/down`) | `deploy/controller.py` session clock 08:40–15:45 IST, using `data/nse_holidays.json` |
| MAST launcher | `docs/research/2026-11-05/mast_runner.py` (Mac paths hard-coded) | `deploy/mast_entry.py`. Both run the same `python -m qtn.mast_weekly run` with the same readiness rule |
| Nightly | manual: `native.sh sprint`, `native.sh learn` | automatic after both apps stop: sprint replay → learn → backup → prune → VACUUM → rotate |

None of these settings changes a rule, universe, entry, quantity or exit. `tools/sync_check.py` (SYNC_CHECK_V1)
proves it. Its **strict** section must be byte-identical on both machines:

- sha256 of every file under `rules/` (45 files);
- `files_hash(CORE_MODULES)` = **59f0ef2711600e2b** (core_paper, core_runtime, fees, holding_rules, holding_evidence, mast_core);
- exit-sprint config hash = **baacd3b0b5c26607**, and MAST config hash `45f00fff0b6f3bed`;
- sha256 of every `qtn/**.py` and `tools/*.py` (105 files);
- trading flags: provider `upstox`, universe `NIFTY_TOTAL_MARKET`, Core paper ON, native context ON, warm-up
  protection ON, feed `full`, fallback qty 100, stale 90 s, extended universe `LIQUID_NSE` (+ thresholds), rule paths,
  timing trace OFF, deadline prepass OFF, live broker execution **False**;
- runtime: Python major.minor and the SQLite MAJOR version; the full SQLite version is a reported profile field;
- data-dir policy files: `paper_sizing_policy.json` (PAPER_LIQUIDITY_MAX_V1, effective 2026-11-20, missing-volume
  fallback 10) and `mast_weekly/extra_symbols_requested.json`.

The **profile** section holds the hosting rows in the table above plus the holiday calendar. It is printed as
"profile (allowed)" and is never a failure.

`deploy/release_manifest.json` is the reference. It was generated from this tree plus the Mac's live `.env` flags
and `data/` policy files on 25 Nov. It holds no secret values: tokens, passcodes and API keys are not fields of the
manifest. **The container refuses to start** when its manifest differs from this file in the strict section
(`deploy/entrypoint.py`, exit 78, `REFUSING TO START: trading identity differs ...`).

> A change to `rules/`, any `qtn/` or `tools/` Python file, a trading flag, or `paper_sizing_policy.json` is a NEW
> release. Regenerate the manifest (step R below), get a review, then roll it out to BOTH machines.

---

## 0. PENDING before anything else (PY314_RUNTIME_V1, 25 Nov)

`deploy/release_manifest.json` still describes the 3.9 build. It has no `runtime` section and its `code` section
predates the 3.14 commit. **Until it is regenerated under the Mac's Python 3.14 (step R), `native.sh synccheck` and
the container entrypoint both report SYNC FAIL, and the container refuses to start.** Order:
1. Owner installs Python 3.14 from python.org on the Mac. Do NOT use Homebrew; the path must be the framework path above.
2. Run step R with that interpreter, run the full test suite under 3.14, review, commit.
3. Only then merge, tag and deploy.

**SQLite (owner decision 25 Nov):** only the SQLite major version is strict (`runtime.sqlite_major`). The full
version is reported as `profile.sqlite`, because the python.org macOS build (3.50.4 on the Mac) and Debian's libsqlite3
in `python:3.14.10-slim` differ by minor version. Both run the same SQL; no rule depends on SQLite's minor version.

## 1. Mac run

The Mac matches the release only after the owner approves merging `eng/release-v2026.11.1` into `dev`. While `dev`
has not moved since 4623ce5 this is a fast-forward, so the tree is identical. Do it outside market hours, never
during the exit sprint's live hours.

```bash
cd quanttrade_next
bash native.sh down          # graceful stop, after the session close (never mid-session)
git merge --ff-only eng/release-v2026.11.1
bash native.sh synccheck     # must end with: SYNC OK (python 3.14, sqlite as in the manifest)
# first 3.14 start: the next session day at 08:30 IST, so a problem shows before the 09:15 open
bash native.sh up
```

**Python 3.14 on the Mac.** `native.sh` uses the python.org framework interpreter, or `python3.14` on PATH, and
checks that it really is 3.14. Otherwise it refuses with "Python 3.14 is required" and starts nothing. It never falls
back silently to `/usr/bin/python3` (Apple 3.9.6, past end of life). The MAST runner now inherits the same interpreter;
before, it started a bare `python3`.
- Switch only after a session close (after 15:45 IST and the EOD), never mid-session. The first 3.14 start is at
  **08:30 IST** on the next session day.
- **Rollback** (owner decision): `bash native.sh down`, then `PY=/usr/bin/python3 bash native.sh up`. native.sh prints
  `ROLLBACK ... not 3.14`, and synccheck reports `strict.runtime.python` until the Mac is back on 3.14. The ledgers
  are plain SQLite files that both versions read, so rollback needs no data change.

Nothing in the Mac's behaviour changes. The new pieces (`QTN_ACCESS`, `QTN_UI_FOCUS`, `QTN_DAILY_LEARN`,
`QTN_DATA_RETENTION`) are all OFF by default, and the Mac `.env` is not edited.

## 2. Server deploy (evening of Thu 26 Nov 2026, after 16:10 IST)

The Mac keeps running live that day. The server gets a **copy** of the ledgers and stays stopped until the switch-over
(section 3). If the server should take over on Fri 27 Nov, do the switch-over in section 3 the same evening.

1. Host setup, once: `deploy/README.md` steps 1–6 (Docker, user 10001, `/srv/quanttrade/{data,backup}`, DNS name).
2. Code: `git clone` / `git fetch` the repository and check out the reviewed release commit (a tag only after owner approval).
3. Settings: `cp deploy/app.env.example deploy/app.env`. Do **not** change the trading-flag block; it equals the Mac.
4. Secrets (owner, on the server only, never in chat): `cp deploy/secrets.env.example deploy/secrets.env`, fill
   `UPSTOX_ANALYTICS_TOKEN`, `QTN_ACCESS_PASSCODE`, `QTN_OWNER_PASSCODE`, `QTN_SESSION_SECRET`, then `chmod 600`.
5. Holidays: owner verifies `deploy/nse_holidays_2026.DRAFT.json` against NSE's official 2026 CM circular (see §6),
   then `cp deploy/nse_holidays_2026.DRAFT.json /srv/quanttrade/data/nse_holidays.json`.
6. Data: copy from the Mac (section 3, direction Mac → server).
7. `sudo chown -R 10001:10001 /srv/quanttrade/data /srv/quanttrade/backup`
8. `sudo python3 deploy/preflight.py`. It must print `PREFLIGHT OK`. This now includes the same sync check, run on the
   host against `/srv/quanttrade/data` + `deploy/app.env` + the Dockerfile ENV.
9. `QTN_RELEASE_TAG=v2026.11.1 QTN_DOMAIN=<name>.duckdns.org docker compose up -d --build`
10. `docker compose logs quanttrade-next | grep sync_check`. It must show `SYNC OK`. On `SYNC FAIL` the container exits
    and names each difference (`DIFF strict.…`); fix the cause and do not edit the manifest.
11. Compare with the Mac (section 4).

## 3. Switching between Mac and server

**Never have both live on the same Upstox account at the same time.** Only one machine runs Native + MAST in any session.
The other is fully stopped (Mac: `bash native.sh down`; server: `docker compose stop quanttrade-next`).
Switch only outside market hours: after 16:10 IST (on the server, after the nightly marker
`data/learn/nightly/done_<day>` exists) or before 08:40 IST.

The **ledger copy direction is always from the machine that ran last to the one that runs next.** Write down the
direction every time, for example in `data/ops/switch_log.txt` on both machines:
`2026-11-26 19:30 IST  Mac -> server  (last session run on Mac: 2026-11-26)`.

What to copy is the whole data directory, after a clean stop (the WAL is checkpointed on close). Include
`quanttrade_next.sqlite3*`, `core/`, `mast_weekly/`, `paper_sizing_policy.json`, `session_eligibility/`, `cache/`,
`reports/`, `learn/` and `universe_*`. Do not copy `qtn.lock` or `logs/`.

**Mac → server**

```bash
# Mac
bash native.sh down
tar -C quanttrade_next -czf qtn_data_$(date +%F).tgz --exclude=data/qtn.lock --exclude=data/logs data
scp qtn_data_$(date +%F).tgz <server>:/tmp/
# server (container stopped)
sudo tar -C /srv/quanttrade -xzf /tmp/qtn_data_*.tgz   # unpacks into /srv/quanttrade/data
sudo chown -R 10001:10001 /srv/quanttrade/data && sudo python3 deploy/preflight.py
docker compose up -d
```

**Server → Mac**

```bash
# server
docker compose stop quanttrade-next
sudo tar -C /srv/quanttrade -czf /tmp/qtn_data_$(date +%F).tgz --exclude=data/qtn.lock --exclude=data/logs data
# Mac: keep the Mac's previous copy first, never overwrite it blind
bash native.sh down
mv quanttrade_next/data quanttrade_next/data.before_$(date +%F)
scp <server>:/tmp/qtn_data_*.tgz . && tar -C quanttrade_next -xzf qtn_data_*.tgz
bash native.sh synccheck && bash native.sh up
```

Notes:
- The server's `DATA_RETENTION_V1` deletes raw evaluation rows older than 5 sessions and 1m candles older than 10. It
  never touches `positions`, `daily_summary`, `exit_events`, the Core ledger or MAST ledgers (test:
  `tests/test_nightly_order.py`). A ledger copied server → Mac is therefore smaller. Booked P/L and positions are
  intact, but `native.sh sprint all` cannot replay sessions whose raw rows were pruned. `data.before_<date>` keeps them.
- A restart or a copy never re-stops a position that was already closed: Main runner, warm-up protection, Core and
  MAST are covered in `tests/test_restart_no_second_stop.py`.
- Historical P/L is never rewritten by a copy. The ledgers move as files and nothing is recomputed.

## 4. Running sync_check on both machines

Mac:
```bash
bash native.sh synccheck                   # this Mac vs deploy/release_manifest.json; writes data/sync_check/manifest_latest.json
```
Server:
```bash
docker compose exec quanttrade-next python -B tools/sync_check.py verify
docker compose exec quanttrade-next cat /app/data/sync_check/manifest_latest.json > server_manifest.json
```
Mac vs server directly (copy `server_manifest.json` to the Mac):
```bash
bash native.sh synccheck server_manifest.json
# or: python3 -B tools/sync_check.py compare data/sync_check/manifest_latest.json server_manifest.json
```
Exit 0 with `SYNC OK` means identical trading identity. Exit 1 means at least one `DIFF strict.…` line. Exit 2 means a
manifest could not be read. Expected allowed profile differences: access_mode, auth_mode, daily_learn, data_dir,
data_retention, host, ui_focus, nse_holidays.*.

**R. Regenerating the reference (new release only, after review):** stop nothing, then run in the release worktree:
`env -i HOME=/nonexistent-home PATH=/usr/bin:/bin QTN_DATA_DIR=<mac>/data /Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14 -B tools/sync_check.py manifest --env-file <mac>/.env --out deploy/release_manifest.json`.
This reads the Mac `.env` only for flag values. Secrets are never written. Commit the file with the release.

## 5. Nightly order on the server (release v2026.11.1)

`deploy/nightly_loop.py` runs once per session day, 16:10–23:30 IST, after both apps have stopped:
`python -m qtn.nightly --sprint --learn-v1 --backup-dest /backup/quanttrade --keep-backups 7 --vacuum`

1. exit-sprint replay `tools/exit_sprint.py --session <today>` with paths from `/app/data`. A failure blocks the prune.
2. DAILY_LEARN_V1 files, then the LEARN_V1 report `tools/learn.py --data-dir /app/data`.
3. backup + restore check. A failure blocks the prune.
4. prune, per day only after that day's learn file verifies. Evaluation rows older than 5 sessions, 1m candles older than 10.
5. VACUUM, then rotation (keep 7 verified sets).

The in-app EOD hook only writes learn files and **never prunes**. Before this release it pruned at about 15:40,
ahead of the sprint replay and without a backup.

## 6. Holiday calendar (DRAFT)

`deploy/nse_holidays_2026.DRAFT.json` lists 16 weekday closures, including 15 Jan, 26 Mar, 31 Mar and **24 Nov 2026**.
The source is Upstox `/v2/market/holidays` as cached by the live MAST runner. NSE's own site timed out, so the
official circular was **not** read. Public aggregator lists disagree on 15 Jan, 26 Mar, 31 Mar and 24 Nov. The owner
must verify these against the NSE circular. `valid_through` is 2026-12-31, and no January 2027 dates were published
in the source. From 1 Jan 2027 the controller reports `not_covered` and falls back to weekdays, so add the 2027 list
before then.

## 7. Engineering confidence vs trading edge

Engineering: 1322 Python tests (3 skipped) and 33 JS test files pass on this branch under the Mac's 3.9.6. The 3.14
run is pending the owner's install (section 0). Hashes 59f0ef2711600e2b and
baacd3b0b5c26607 are verified, and a simulated server profile (`app.env.example` + Dockerfile ENV + copied policy
files) gives `SYNC OK`. Not yet exercised: a real Docker build and run on the KVM2 (no Docker on this Mac), and a real
Mac ↔ server ledger copy. This release makes **no claim about trading edge**. It only guarantees that both machines run
the same rules.

## 8. Python 3.12–3.14 static audit (25 Nov)

Scope: `qtn/`, `tools/`, `deploy/`, `docs/research/2026-11-05/mast_runner.py` (133 files). Zero behaviour change.
Core files_hash stays 59f0ef2711600e2b and the sprint config hash baacd3b0b5c26607; no CORE_MODULES file changed.

| Area | Finding | Action |
|---|---|---|
| `datetime.utcnow` / `utcfromtimestamp` | not used | none |
| removed modules (asynchat, asyncore, imp, distutils, cgi, telnetlib, …) | not imported | none |
| sqlite3 default date/datetime adapters (deprecated 3.12) | no date/datetime is ever bound as a parameter (full suite run with recording adapters: 0 calls); no `detect_types` | none |
| sqlite3 `isolation_level=None` / `autocommit` | 4 connections use `isolation_level=None`; 3.12+ keeps it under the default `LEGACY_TRANSACTION_CONTROL` | none |
| asyncio `get_event_loop` | asyncio not used | none |
| ssl | `ssl.create_default_context()` only. Note: 3.13+ sets `VERIFY_X509_STRICT`; a custom `SSL_CERT_FILE` bundle with non-conforming CAs could fail. Default certifi/system bundles are fine | watch the first 3.14 feed connect |
| http.server | `BaseHTTPRequestHandler` / `ThreadingHTTPServer` only (no CGI handler) | none |
| zoneinfo | stdlib `ZoneInfo("Asia/Kolkata")`; container installs `tzdata` | none |
| invalid escape sequences (SyntaxWarning 3.12+) | compiled every file with warnings recorded: 0 | none |
| `tarfile.extractall` without filter (warns 3.12–3.13, default changed 3.14) | `tools/make_legacy_backup.py` restore check | pass `filter="data"` when available (identical for its own regular-file archive) |
| multiprocessing forkserver default (3.14 Linux) / fork-with-threads warning | not used | none |
| interpreter used by child processes | Mac MAST launcher ran a bare `python3` (3.9) | uses `sys.executable` (the launcher's 3.14) |

The run with `-W error::DeprecationWarning` under 3.14 is pending the owner's install. Its counts go here.
