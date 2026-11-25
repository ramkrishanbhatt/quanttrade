#!/bin/bash
# Freeze deployment 2026-10-22 (after close). PAPER ONLY. Idempotent file steps; app restarts are done separately
# (native: graceful SIGINT + start; Chartink: no restart needed - its engine subprocess re-reads code/rules every cycle).
set -euo pipefail
ROOT=/Users/ramkrishanbhatt/.codex/.chatgpt-projects/g-p-6ab1277e3e2081919e1b7eb1d34ec747
Q=$ROOT/quanttrade_next; C=$ROOT/chrome_capture_test; F=$C/rules_staging/freeze_2026-10-23
NOW=$(date +%H%M)
[ "$NOW" -ge 1535 ] || { echo "refusing: run after 15:35 IST (session exits + in-app EOD)"; exit 1; }

echo "== Chartink: backup, apply freeze code, allowlist C0/C1/C2"
B=$C/backups/pre_freeze_20261022; mkdir -p $B
for f in alert_first_strategy.py architecture_strategy.py quanttrade_engine.py dashboard_v4.js; do [ -f $B/$f ] || cp $C/$f $B/$f; done
( cd $C && python3 -I -c "import ast;[ast.parse(open('$F/'+f).read()) for f in ('alert_first_strategy.py','architecture_strategy.py','quanttrade_engine.py')]" )
for f in alert_first_strategy.py architecture_strategy.py quanttrade_engine.py; do cp $F/$f $C/.$f.tmp && mv $C/.$f.tmp $C/$f; done
cp $F/test_freeze_c_variants.py $C/test_freeze_c_variants.py
cp $F/dashboard_v4.js $C/.dashboard_v4.js.tmp && mv $C/.dashboard_v4.js.tmp $C/dashboard_v4.js   # label-only: "Stock day" (price direction) vs since-call P/L
mkdir -p $C/rules_active_shadows
cp $C/rules_staging/rules_c0_price_coverage.json $C/rules_staging/rules_c1_trend_exit.json $C/rules_staging/rules_c2_trend_exit_credit_merge.json $C/rules_active_shadows/
( cd $C && python3 -m unittest test_freeze_c_variants test_v20 test_v20_2_shadow test_alert_first_strategy test_exit_alerts 2>&1 | tail -3 )

echo "== Native: allowlist U3/U4 (A1, B, C already active)"
cp $Q/rules/staging/tr60_exit_v2_1_ibt.json $Q/rules/staging/tr60_exit_v2_1_align.json $Q/rules/challengers/
ls $Q/rules/challengers
echo "Next: graceful native restart (Ctrl+C its terminal, then: cd $Q && bash run_native_caffeinate.sh) and verify /api/status hashes."
echo "Rollback Chartink: cp $B/*.py $B/*.js $C/ && rm -rf $C/rules_active_shadows   | Rollback native: move the two files back to rules/staging/"
