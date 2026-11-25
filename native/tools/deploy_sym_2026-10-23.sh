#!/bin/bash
# Symmetric-short + market-tilt deployment, user-approved freeze exception (2026-10-23). PAPER ONLY. Run AFTER 15:35 IST.
# Upstox: U5/U6 rulesets + engine code (d_vol_sma10, /api/regime) load on the next graceful restart.
# Chartink: C4 ledger + gated regime code; its engine re-reads code/rules every cycle (no restart).
set -euo pipefail
ROOT=/Users/ramkrishanbhatt/.codex/.chatgpt-projects/g-p-6ab1277e3e2081919e1b7eb1d34ec747
Q=$ROOT/quanttrade_next; C=$ROOT/chrome_capture_test; S=$C/rules_staging/sym_2026-10-23
NOW=$(date +%H%M)
[ "$NOW" -ge 1535 ] || [ "$NOW" -lt 0830 ] || { echo "refusing: run after 15:35 IST or before 08:30 (never during a session)"; exit 1; }

echo "== Chartink: backup, apply staged code (regime gate is inert unless a config has regime_gate), allowlist C4"
B=$C/backups/pre_sym_20261023; mkdir -p $B
for f in alert_first_strategy.py paper_bridge.py quanttrade_engine.py; do [ -f $B/$f ] || cp -p $C/$f $B/$f; done
( cd $S && PYTHONPATH=$C python3 -m unittest test_freeze_c_variants test_v20 test_v20_2_shadow test_alert_first_strategy test_exit_alerts test_c4_market_align 2>&1 | tail -2 )
for f in alert_first_strategy.py paper_bridge.py quanttrade_engine.py; do cp $S/$f $C/.$f.tmp && mv $C/.$f.tmp $C/$f; done
cp $S/rules_c4_trend_exit_market_align.json $C/rules_active_shadows/
ls $C/rules_active_shadows

echo "== Upstox: allowlist U5/U6 (Main/Shadow/A1/B/C/U3/U4 unchanged)"
( cd $Q && python3 -m unittest tests.test_symmetric_short 2>&1 | tail -2 )
cp $Q/rules/staging/native_v1_0_1_sym.json $Q/rules/staging/native_v1_0_1_sym_align.json $Q/rules/challengers/
ls $Q/rules/challengers
echo "Next: graceful Upstox restart (Ctrl+C in its terminal, then: cd $Q && bash run_native_caffeinate.sh) and verify /api/status lists"
echo "      native_v1_0_1_sym c24b3a778e56d6bf and native_v1_0_1_sym_align f89dfc6ba9887fa2; curl -s http://127.0.0.1:8788/api/regime"
echo "Rollback Chartink: cp $B/*.py $C/ && rm $C/rules_active_shadows/rules_c4_trend_exit_market_align.json"
echo "Rollback Upstox:   rm $Q/rules/challengers/native_v1_0_1_sym*.json and restart"
