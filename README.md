# QuantTrade

Two paper-trading research apps for NSE equities. **Paper only: no code here places broker orders. Not investment advice.**

| Folder | App |
|---|---|
| `native/` | QuantTrade Native: Upstox market data, paper desk, Core rules, daily learning, hosted (Docker + Caddy) build. Python 3.14. |
| `chartink/` | The retired Chartink capture app (code only, kept for reference). |

Not in this repo: `.env` and secrets files, market data and ledgers (`data/`), installed libraries
(`node_modules`, virtualenvs), third-party vendor bundles, and research notes.

Native's chart library is not committed: put `lightweight-charts-5.0.8.standalone.production.js` (from
https://unpkg.com/lightweight-charts@5.0.8/dist/) into `native/web/vendor/`. Settings templates: `native/.env.example`,
`native/deploy/app.env.example`, `native/deploy/secrets.env.example`.
