# Staged Chartink paper shadows (NOT loaded)

Nothing in this folder runs. The live engine (quanttrade_engine.architecture_report) loads rules.json (v20.0 Main),
rules_shadow.json (v20.1) and, only if the file exists at the repository root, rules_shadow_v20_2.json.

| File | Version | Hash (sha256 of sort_keys JSON, first 16) | Change vs v20.1 |
|---|---|---|---|
| rules_shadow_v20_2.json | v20.2 | 6f9ec7bb3e591481 | credit merge (BREAKOUT+VOLUME BLAST = 1) AND no new call before 09:45 |
| rules_shadow_v20_2a_credit_only.json | v20.2a | 3ac19e1d0994635d | credit merge only |
| rules_shadow_v20_2b_time_only.json | v20.2b | 0e29a83dca909495 | 09:45 only |

v20.2 was moved here on 2026-10-22 (pre-open) so that no candidate runs without owner approval. It had evaluated only
after the Oct 21 close (9 post-close cycles, 0 calls). Offline 2x2 evidence: ab_credit_time_replay.py and
quanttrade_next/docs/research/2026-10-22/.

Activation (owner approval only; the engine re-reads files every cycle, so this takes effect on the next capture):
* v20.2 alone, no code change: `mv rules_staging/rules_shadow_v20_2.json .`
* full 2x2 (v20.1 + 2a + 2b + 2): apply ACTIVATION_PATCH_active_shadows.diff (not applied), then
  `mkdir -p rules_active_shadows && cp rules_staging/rules_shadow_v20_2*.json rules_active_shadows/`
Deactivation: move the file back here. Ledgers are keyed by config hash and are never deleted.

## COVER-ALERT-VETO-V1 (staged 2026-11-19, NOT loaded)

`rules_shadow_cover_alert_veto_v1.json` = live `rules.json` (v20.0 Main) + `alert_first.cover_alert_veto` block + its own
version/purpose/`shadow: true` (hash 69b4d468f6da8258). Additive new-short check only (spec rev3,
`quanttrade_next/docs/research/2026-11-18/claude_eod_followup/SPEC_COVER_ALERT_VETO_V1_REV3_2026-11-19.md`); module
`cover_alert_veto.py`, tests `test_cover_alert_veto.py`. Requires P1 (`read_completed_utc`) in the collector; start only on
a fresh, fully instrumented session. Activation is a separate owner action (copy into `rules_active_shadows/`).
