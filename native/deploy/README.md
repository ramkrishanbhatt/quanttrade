# HOSTED-NATIVE-V1 quick start (21 Nov 2026) — read this first

Native (Upstox) only. Chartink is retired; nothing reads it. PAPER only: no code path places a broker order.
Everything runs by itself. Your only recurring jobs: renew the Upstox Analytics Token once a year, and deploy monthly.

**What changed versus NATIVE-CONTAINER-V1 (below):**
- **Access:** nginx basic auth is replaced by the app's own passcode gate, `PASSCODE_V1`.
  - One shared viewer passcode for invitees.
  - A separate owner passcode, which adds the learn-history download.
  - Signed 30-day cookies; lockout after repeated wrong passcodes.
- **TLS:** Caddy, with automatic Let's Encrypt certificates and renewal. You only need a DNS name: a free `*.duckdns.org` name works.
- **Secrets** come from environment variables in `deploy/secrets.env` (chmod 600, gitignored): the Analytics Token and the passcodes. No secret files or htpasswd.
- **Nightly program** `nightly`. After the 15:45 close, once both apps are stopped, it runs:
  (order fixed in release v2026.11.1)
  1. exit-sprint replay for today (`tools/exit_sprint.py`, read-only; a failure blocks the prune);
  2. a learn file per session (`DAILY_LEARN_V1`) and the LEARN_V1 report (`tools/learn.py`);
  3. backup and restore check (a failure blocks the prune);
  4. verify each day's learn file, then prune raw evaluation rows older than 5 sessions, and 1m candles older than 10
     (`DATA_RETENTION_V1`; positions, Core and MAST ledgers are never touched);
  5. VACUUM;
  6. keep the 7 newest verified backups.
  The in-app hook after the automatic EOD only writes learn files; it never prunes.
- **Sync check** (`SYNC_CHECK_V1`): the container refuses to start unless its rules, Core code, exit-sprint config,
  trading flags and data policy files equal `deploy/release_manifest.json`. See `docs/deploy/RUNBOOK_v2026.11.1.md`.
- **Desk:**
  - It opens on "◆ Gems · Core" (`CORE_FOCUS_V1`); other rulesets stay one click away as paper research.
  - The "🔔 Alerts" button gives each browser its own buzz and voice alert when a Core card turns exit-pending, exited or degraded (`EXIT_VOICE_ALERT_V1`).

## Server

Ubuntu 24.04, India region. At least 2 vCPU, **8 GB RAM** (Native uses about 3 GB after the 747-symbol warm-up) and 80 GB disk. Steps:

1. Install Docker Engine and the Compose plugin.
2. Open ports 80 and 443 only; restrict SSH to your IP.
3. Point a DNS name at the server's public IP, e.g. a free DuckDNS name.
4. Clone the repo and prepare the host:

   ```bash
   git clone <repo> quanttrade && cd quanttrade
   sudo bash deploy/prepare_host.sh
   ```

   This creates `/srv/quanttrade/{data,backup}`, plus `deploy/secrets.env` (chmod 600) and `deploy/app.env`.
5. Edit `deploy/secrets.env` (nano is fine) and fill:
   - `UPSTOX_ANALYTICS_TOKEN`: from the Upstox developer console, "Analytics Token", valid 1 year;
   - `QTN_ACCESS_PASSCODE`: the code you share;
   - `QTN_OWNER_PASSCODE`: yours, different;
   - `QTN_SESSION_SECRET`: the output of `openssl rand -hex 32`.

   Never paste these anywhere else.
6. Optional: copy the paper ledgers from the Mac (§6 below: stop the Mac app first), and `paper_sizing_policy.json` and `nse_holidays.json`, into `/srv/quanttrade/data`. Then:

   ```bash
   sudo chown -R 10001:10001 /srv/quanttrade/data
   ```

7. Run `sudo python3 deploy/preflight.py`. It must print `PREFLIGHT OK`.
8. Start:

   ```bash
   QTN_RELEASE_TAG=v2026.11.1 QTN_DOMAIN=<name>.duckdns.org docker compose up -d --build
   ```

9. Open `https://<name>.duckdns.org` and enter your passcode. The controller starts the apps at 08:40 IST on session days.

**Learn history on the Mac:**
- Use the "⬇ Learn history" button (owner login), or run:

  ```bash
  bash tools/pull_learn.sh https://<name>.duckdns.org
  ```

  This saves to `~/Documents/QuantTrade_learn/`.
- Each session is one JSON file; `index.jsonl` lists every version with its SHA-256.

**Monthly release:** `git pull`, then `docker compose up -d --build` with a new `QTN_RELEASE_TAG`, on a weekend or after 16:30 IST. Roll back by checking out the previous tag. Backups are in `/srv/quanttrade/backup/quanttrade/`.

**What is lost by design:** raw per-bucket evaluation rows (funnel, family events, calls, tick price paths) older than 5 sessions, and 1m candles older than 10. Each pruned day stays in its learn file: booked P/L, exits, MFE/MAE, rejection reasons, family counts and data quality. Positions, daily summaries, exit events, the Core ledger and MAST ledgers are never pruned.

---

# NATIVE-CONTAINER-V1 (r5): Native-only PAPER server package

Branch `eng/native-container-20261119`. **Not deployed, not merged, nothing started.** PAPER only. The package has no code path that places a broker order (`LIVE_BROKER_EXECUTION` is hard-coded `False`).

r2 answers Astra's review of `7330384`:
- R1: recovery budget and verified outcomes;
- R2: streamed, inventoried backup with a restore check;
- R3: host layout, types and permissions;
- R4: daily session lifecycle.

r3 answers Astra's review of `2e17e58`:
- C1: idempotent, independent and verified stop at close and at rollover;
- C2: one persisted, backed-off retry budget across the whole controller;
- C3: schema-validated state and holiday calendar;
- plus: `verify` re-runs the integrity check, operations and MAST state are backed up, the identity covers every rule file, and the release tag is forwarded.

r4 answers Astra's review of `11121ac`:
- S1: a storm shutdown is reported as stopped only once confirmed; it is resumable and bounded, and ends as "exposed" if it never stops.
- S2: the watchdog honours the shared retry deadline.

r5 answers Astra's review of `9a273c8`:
- W1: no storm stop is sent unless the hold and the attempt were saved first;
- a failed save after a command is reported separately from the observed outcome, in the watchdog and in the session clock.

## Layout

```
browser -> HTTPS + basic auth (htpasswd) -> nginx (only published port: 443)
                                   |  private compose network
                         quanttrade-next container (1 replica, uid 10001)
                         supervisord:
                           native      python -B -m qtn serve        autostart=false  (started by the controller)
                           mast        deploy/mast_entry.py          autostart=false  (started by the controller)
                           controller  deploy/controller.py          always on: session clock, then watchdog
                                   |
                         /srv/quanttrade/data   -> /app/data   (local SSD; SQLite WAL; never a network filesystem)
                         /srv/quanttrade/backup -> /backup     (SEPARATE disk)
                         /srv/quanttrade/secrets/upstox_analytics_token -> /run/secrets (read-only)
```

**Auth, as built.** Upstox access is the read-only **Analytics Token** only (`QTN_AUTH_MODE=analytics`). There is no OAuth login flow in the container. The UI is protected by Nginx basic auth over TLS. Nothing in the package can place, modify or cancel a broker order.

**Fixed settings, enforced by `deploy/entrypoint.py`, which refuses to start otherwise:**
- `QTN_APP_ROOT=/app` and `QTN_DATA_DIR=/app/data`, so Native and MAST read the same `paper_sizing_policy.json`.
- The analytics auth mode, with a non-empty token file.
- No live or broker flags.

## Daily lifecycle: `deploy/controller.py` (Astra R4)

Native binds a process to the session date it started on, and needs a restart for the next session. The controller runs one loop every 30 s.

**1. Session clock** (`deploy/session_clock.py`). A session day is a weekday that is not in `data/nse_holidays.json`.
- **08:40–15:45 IST**:
  - **Startup in progress**: a program in STARTING or BACKOFF gets no new command. If it is still not up after 5 min, one alert is raised (`SESSION_START_STUCK`).
  - **Rollover**: a process still bound to an older session (Friday→Monday, after a holiday) is rolled over: stop `mast`, restart `native`, start `mast`. The `mast` stop is idempotent, and restarting `native` does not depend on it.
  - **Missing programs**: a missing program is started, `native` first; starting stops at the first failure. A mid-session crash restarts only the program that is missing.
  - **Retries**: the first start or rollover of the day is the scheduled action. **Every later one is a retry.** A retry needs the shared daily budget (below) and waits out a persisted backoff of 2, 5, then 10 min. When the budget is used up the day is held (`HELD_LIMIT`, one alert), and the hold survives controller and container restarts.
- **From 15:45, once per day**:
  - Waits for the app's `eod_written`, giving up at 16:30.
  - Runs `tools/eod_check.py --session <day> --print` **once**. Its result is recorded separately from shutdown.
  - Stops `mast` and `native` **independently**. An already-stopped program counts as stopped without a command. A failed stop is re-checked against Supervisor's process table, never assumed.
  - Records the day closed **only after both are confirmed stopped**.
  - A failed close is retried every 5 min, at most 3 times, then held and alerted (`SESSION_CLOSE_LIMIT`). It is never recorded as closed.
- **Weekends and holidays**: nothing runs.
- **Calendar problems**: the calendar is checked every tick and re-read when the file changes. If it is missing, malformed or does not cover today (`valid_through`), the clock alerts `HOLIDAY_CALENDAR_PROBLEM` once per day and treats weekdays as sessions. **A valid calendar covering the whole absence is a gate for unattended use.**

**2. Watchdog** (`deploy/watchdog.py`). It runs every tick except right after a **successful** clock action, and only inside the 09:00–15:35 window on session days. After a failed clock action it still runs.
- **Hung native**: after 6 failed `/api/health` polls (3 min), it restarts native.
- **One shared daily budget**: at most **3 recovery attempts per IST day**. Clock retries and watchdog restarts draw from the same count.
  - The budget is persisted in `data/ops/controller_state.json`.
  - Each attempt is saved *before* the command runs. It therefore survives a controller restart, a container recreation and a VM reboot.
  - **Both paths honour one persisted retry deadline** (`next_at`: 2, 5, then 10 min after each attempt). During that wait the watchdog still counts and reports failures (`RETRY_BACKOFF`). It acts on the first poll after the deadline.
- **Restart outcomes**: a non-zero exit, timeout or exception is reported as `RESTART_FAILED`. Recovery is reported only after a later healthy poll.
- **Restart storm**: a storm is more than 6 unplanned pid changes in a day. Only clock starts that **Supervisor accepted** are excluded from the count; a failed command earns no exemption. A storm sets two separate, persisted things.
  - **Start hold** (`storm_hold`): no start or rollover for the rest of the day. It is saved before any stop command and is never cleared that day.
  - **Shutdown** (`shutdown`): a stop command is sent, then Supervisor's process table is re-read.
    - **Confirmed**: both programs STOPPED, EXITED or FATAL gives `stopped` (`STORM_STOPPED`).
    - **Not confirmed**: a non-zero exit, timeout, partial stop or unknown status gives `failed` (`STORM_STOP_FAILED`, alert).
    - **Retries**: an unfinished shutdown is retried after 1, 3 and 5 min by this controller or any recreated one. There are at most 4 stop attempts. After that the state is `exposed` (`STORM_STOP_EXPOSED`, alerted once): **programs may still be running, and this is never reported as stopped.**
    - **Reopening**: a confirmed stop that later shows a running program reopens the shutdown.
    - **Window**: storm stops run inside the 09:00–15:35 watchdog window. The 15:45 close then stops both programs independently in any case.
    - **No health restarts**: while a hold is active, the watchdog never restarts Native.
    - **Durable before acting**: the hold and the attempt count are saved *before* every stop command. If that save fails (disk full, permission denied), **no stop is sent**. The result is `STORM_STATE_BLOCKED`, with a `STORM_SHUTDOWN_NOT_DURABLE` alert, and nothing claims a hold or attempt was recorded. The programs may still be running: fix the storage, or stop them by hand. This is a deliberate choice over a non-durable emergency stop, because without durable state the attempt limit and the day's hold cannot be guaranteed.
    - **Unsaved afterwards**: if the save fails *after* a command, the observed outcome is reported apart from the bookkeeping (`<outcome>_UNRECORDED`, with a `STORM_STATE_UNRECORDED` or `CLOCK_STATE_UNRECORDED` alert). The next poll re-checks the process table and records the outcome.
- **MAST alerts**: one alert when MAST is FATAL, BACKOFF, STOPPED or EXITED during the session, and one when the MAST heartbeat is older than 15 min.
- **Alert sink**: an alert-sink failure never stops the loop. An unexpected controller error is alerted (`CONTROLLER_ERROR`) and reported as `BLOCKED`.

**State validation (both).** Every field of the state file is checked before any action:
- real ISO dates;
- non-negative integer counters (a bool is rejected);
- pid and count maps;
- real booleans and alert lists;
- no missing or unknown fields.

If the JSON is unreadable or the schema is invalid, the result is `BLOCKED`, with no start, restart or stop and an alert. The file is left untouched and never reset; the operator inspects it. Only a valid record from an earlier day is replaced by a fresh one.

## VM setup (owner, after approval)

1. **VM.** Create an India-region Linux VM: 2 vCPU, 4 GB RAM, local SSD. Restrict SSH to your own IP. Install Docker Engine and the Compose plugin.
2. **Host layout.**

   ```bash
   sudo bash deploy/prepare_host.sh
   ```

   This creates `/srv/quanttrade/{data,backup,secrets,tls}` owned by the right users. It creates the token and `htpasswd` as empty **files**, never directories, and writes no secret.
3. **Fill the owner-provided files.** Keep these out of git and out of `deploy/app.env`.
   - The Analytics Token into `secrets/upstox_analytics_token`. Keep owner 10001 and mode 0600.
   - The htpasswd file: `htpasswd -B /srv/quanttrade/htpasswd <user>`.
   - `tls/fullchain.pem` and `tls/privkey.pem`.
   - Mount a **separate disk** at `/srv/quanttrade/backup`.
4. **Preflight.**

   ```bash
   sudo python3 deploy/preflight.py
   ```

   It must print `PREFLIGHT OK`. It checks types, owner uid 10001 and modes. It never reads secret contents.
5. **Settings.**
   - Copy `deploy/app.env.example` to `deploy/app.env` and copy the non-secret `QTN_*` flags across from the Mac.
   - Put the reviewed `paper_sizing_policy.json` into `/srv/quanttrade/data/`.
   - Put `nse_holidays.json` there too: `{"holidays": ["YYYY-MM-DD", ...], "valid_through": "YYYY-MM-DD", "source": "<NSE circular>"}`. `valid_through` must cover the whole unattended period.
   - To update the calendar, replace the file atomically by writing a temp file and then `mv`. The controller re-reads and re-validates it on the next tick.
6. **Ledger migration: owner decision, choose one and record it.**
   - **(a) Continue the Mac book.**
     1. Stop every Mac writer first: the Native app, the MAST runner and the Chartink bridge.
     2. Take a backup on the Mac.
     3. Copy the ledgers into `/srv/quanttrade/data`.
     4. Run `sudo chown -R 10001:10001 /srv/quanttrade/data`. A Mac copy keeps the Mac's numeric owner.
     5. Rerun `deploy/preflight.py`. It checks every file and folder inside `data/`.
     6. Run `deploy/backup.py --verify` against the copy.

     After that, the Mac must never write those ledgers again.
   - **(b) Start a new, labelled paper book on the VM.** Mac history stays on the Mac as read-only evidence. Do not mix the two books in one report.
7. **Build and start.**

   ```bash
   QTN_RELEASE_TAG=<tag> docker compose up -d --build
   ```

   Compose refuses to start without `QTN_RELEASE_TAG`. The tag is forwarded into the container and recorded in every backup's identity.

   Only the controller autostarts. It starts the apps at the next 08:40 on a session day.

**Status:**

```bash
docker compose exec quanttrade-next supervisorctl -c /app/deploy/supervisord.conf status
```

**Stop:**

```bash
docker compose stop
```

Supervisor sends TERM with a 60 s grace period per program.

**Backup** (`deploy/backup.py`, Astra R2):

```bash
docker compose exec quanttrade-next python -B deploy/backup.py --dest /backup/quanttrade
```

```bash
docker compose exec quanttrade-next python -B deploy/backup.py --verify /backup/quanttrade/<timestamp>
```

- **Required ledgers**: `quanttrade_next.sqlite3`, `core/core_paper.sqlite3` and at least one `mast_weekly/mast_weekly_only_v1_*.sqlite3`. Context and rule-lab databases are optional. `backups/`, archives and `FIXTURE` files are excluded.
- **Copy**: an SQLite online backup in pages, with a streamed SHA-256 (1 MiB chunks). It never loads a database into memory.
- **Operations and MAST state** (aux files, each with a SHA-256):
  - `ops/controller_state.json`, which holds the daily budget, holds and close state;
  - `nse_holidays.json`;
  - `paper_sizing_policy.json`;
  - `mast_weekly/*.json` and `*.json.gz`.

  Lock files are excluded.
- **Checks**: an integrity check and table row counts on every copy.
- **Identity**:
  - the release tag;
  - the SHA-256 of **every** `rules/**/*.json` in the image (main, Core, MAST, challengers, staging, lab, proposals);
  - one `rules_digest` over all of them;
  - the sizing policy hash.
- **Failure**: `all_ok` is false (exit 1) if the source is missing or empty, or a required ledger is missing.
- **Verify**: `--verify` re-checks:
  - the full required ledger inventory against the manifest;
  - `PRAGMA integrity_check` on every copy (a matching hash does not hide damage);
  - checksums;
  - row counts;
  - every aux file.
- **Destination**: the destination may not be inside the data directory. The tool never deletes anything.
- **Restore**: restore the ledgers **and** `ops/controller_state.json` from the **same** set, with the controller stopped. Restoring the ledgers with a fresh or older state file would erase that day's budget and holds. If in doubt, leave the controller stopped for the rest of that day. Restore `nse_holidays.json` and `mast_weekly/*.json` from the same set as well. Rehearse this restore on the VM, including restoring the controller state.

## Acceptance before unattended paper (Astra checklist)

| # | Check | Status |
|---|---|---|
| 1 | Image builds and starts on fixture data. `controller` is RUNNING. `native` and `mast` start at 08:40 on a session day. The startup log shows the policy file and auth mode. | **Not run.** Docker is not installed on the Mac. **Gate: fixture build on the VM.** |
| 2 | Analytics Token works for every required endpoint, including reconnect and restart; never printed | **Owner account needed** |
| 3 | CPU, RAM, disk growth, quote receive lag, dispatch latency and skipped boundaries with the full universe | On the VM, during rehearsal |
| 4 | Sized entries and later-trade fills reconcile. Unavailable volume blocks entries. Old positions stay frozen. | Mac session, then again on the VM |
| 5 | Orderly stop, single writer, crash restart, shared budget, failed-start hold, storm stop, rollover, verified EOD close (including a failed stop), alert delivery, backup, verify, and restore of ledgers plus controller state | Unit-tested offline (`tests/test_container_package.py`, plus Astra's two regression sets). **Live drill on the VM with real Supervisor exit codes.** |
| 6 | Three market sessions, **26, 27 and 30 Nov**, including one overnight rollover | Pending |
| 7 | Freeze image digest, release, config, rule and policy hashes. Record credit expiry. Paper only through the vacation. | Pending |

## Not in this package (still proposals)

- The nightly learning job and month-end packet.
- Phone push. `QTN_ALERT_WEBHOOK` is a generic sink.
- Disk-growth budget and retention.
- Holdings CSV or screenshot import.
