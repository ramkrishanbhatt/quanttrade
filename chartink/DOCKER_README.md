# Local report container

This container is deliberately limited to local report generation. It does not
include Chrome credentials, Playwright attachment, broker APIs, or live order
execution. Keep the SQLite database outside the image and mount it only when a
local report is needed.

```bash
docker compose build
docker compose run --rm eod-report
```

The evidence database runs in WAL mode. The container mounts only the main
database file read-only and opens it with SQLite `immutable=1`, so it cannot see
writes still held in `quanttrade_evidence.sqlite3-wal`. Before running the report,
stop the collector and dashboard (closing the last connection checkpoints the WAL),
or checkpoint explicitly on the host:

```bash
sqlite3 quanttrade_evidence.sqlite3 'PRAGMA wal_checkpoint(TRUNCATE);'
```

Do not run the report while the collector is writing.

The generated report is written to `output/`. The browser collector and
dashboard continue to run on the host because they use local Chrome.
