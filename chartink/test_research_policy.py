import copy
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
import quanttrade_engine as e
from research_policy import classify, session_valid

import hashlib

# LEGACY v3 engine path (quanttrade_engine.candidates / update_opportunity_ledger), not used by the current default
# configs: rules.json (v20.0), rules_shadow.json and rules_active_shadows/* are alert_first_v19 and route to
# architecture_report(). The path stays reachable via an explicit QUANTTRADE_RULES override, so its contract is kept.
# These 11 tests were written for personal-quality-2026-10-09-v3; they previously read the live rules.json and failed
# after the 16 Oct v20 schema change (config drift, not code drift - audit 19 Nov 2026, Astra-approved). Pinned to a
# byte-identical copy of backups/pre_architecture_20261013/rules.json (backups/ is not tracked).
LEGACY_RULES_FIXTURE = Path(__file__).resolve().parent / "tests_fixtures" / "rules_personal-quality-2026-10-09-v3.json"
LEGACY_RULES_SHA256 = "e5bd9f9d522972a9aa6c6a29a26d90eeb948841284cd4efdcf0276d5816880d9"
LEGACY_RULES = json.loads(LEGACY_RULES_FIXTURE.read_text(encoding="utf-8"))


class ResearchTests(unittest.TestCase):
    """LEGACY v3 suite (report separately from current-version tests)."""

    def setUp(self):
        p = patch.object(e, "RULES", copy.deepcopy(LEGACY_RULES))
        p.start()
        self.addCleanup(p.stop)

    def test_legacy_fixture_is_the_recorded_v3_file(self):
        self.assertEqual(hashlib.sha256(LEGACY_RULES_FIXTURE.read_bytes()).hexdigest(), LEGACY_RULES_SHA256)
        self.assertEqual(LEGACY_RULES["version"], "personal-quality-2026-10-09-v3")

    def test_nonfinite_and_conflicting_widgets(self):
        self.assertIsNone(e.number('inf'))
        widgets={'A':{'X':{'ltp':'100'}},'B':{'X':{'ltp':'101'}}}
        self.assertIsNone(e.best_row('X',['A'],widgets))
        self.assertIsNone(e.latest_symbol_row('X',widgets))
        widgets['B']['X']['ltp']='100.0'
        self.assertIsNotNone(e.best_row('X',['A'],widgets))

    def test_executed_quantities_required(self):
        conf=e.RULES['long']['research_policy']
        row={'ltp':'100','15m vwap':'99','5m buy/sell qty ratio':'1.5','prev 15m high':'99.5'}
        self.assertIsNone(classify(row,'long',conf)[0])
        row.update({'5m buy qty':'150','5m sell qty':'100'})
        self.assertIsNotNone(classify(row,'long',conf)[0])
        row['5m sell qty']='0'
        self.assertIsNone(classify(row,'long',conf)[0])

    def test_cover_exit_is_absolute_short_veto(self):
        row={'ltp':'100','prev 15m high':'101'}
        widgets={family:{'X':row} for family in e.RULES['short']['primary_families']}
        widgets['SHORT EXIT (COVER EXIT)']={'X':row}
        with patch.object(e,'short_groups',return_value={'a':True,'b':True,'c':True,'d':True}), patch.object(e,'classify',return_value=({},None)):
            self.assertEqual(e.candidates('short',widgets),[])
            del widgets['SHORT EXIT (COVER EXIT)']
            self.assertEqual(len(e.candidates('short',widgets)),1)

    def test_cutoff_only_blocks_new_calls(self):
        rules=copy.deepcopy(e.RULES)
        rules['long'].pop('research_policy',None)
        row={'ltp':'100','15m vwap':'99'}
        def item(symbol):return dict(symbol=symbol,state='CONFIRMED',families=['BREAKOUT DETECTOR'],row=row,groups={'L-STRUCTURE':True})
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'DATABASE',Path(tmp)/'test.db'), patch.object(e,'RULES',rules):
            e.update_opportunity_ledger('long',[item('AAA')],{},'', '2026-10-09T08:29:00+00:00')
            result=e.update_opportunity_ledger('long',[item('AAA'),item('BBB')],{},'', '2026-10-09T08:30:00+00:00')
            self.assertEqual([x['symbol'] for x in result],['AAA'])
            self.assertTrue(result[0]['lifecycle_status'].startswith('ACTIVE'))

    def test_personal_budget_and_quarantined_relative(self):
        self.assertTrue(all(e.RULES[s]['max_daily_candidates'] is None for s in ('long','short')))
        row={'rsi':'60','adx 14':'25','stock vs sector %':'-5'}
        self.assertEqual(e.supplemental_groups(row,'long'),e.supplemental_groups(dict(row,**{'stock vs sector %':'5'}),'long'))

    def test_session_and_stale(self):
        now=datetime.fromisoformat('2026-10-09T09:25:00+05:30')
        self.assertTrue(session_valid(now.isoformat(),'9th Oct, 9:24am',now))
        self.assertFalse(session_valid(now.isoformat(),'8th Oct, 3:29pm',now))
        self.assertFalse(session_valid('2026-10-09T09:10:00+05:30','9th Oct, 9:09am',now))

    def test_risk_and_missing(self):
        row={'ltp':'100','15m vwap':'99','5m buy/sell qty ratio':'1.5','prev 15m high':'99.5','15m ema':'99'}
        conf={'maximum_stop_distance_pct':3,'maximum_vwap_extension_pct':2,'minimum_executed_ratio':1.3}
        self.assertEqual(classify(row,'long',conf)[0]['strategy_id'],'L-BREAK')
        self.assertIsNone(classify(dict(row,**{'5m buy/sell qty ratio':'NaN'}),'long',conf)[0])
        self.assertIsNone(classify(dict(row,**{'15m vwap':'95'}),'long',conf)[0])

    def test_daily_cap_and_terminal_without_candidate(self):
        rules=copy.deepcopy(e.RULES);rules['long']['max_daily_candidates']=1
        rules['long'].pop('research_policy',None)
        row={'ltp':'100','5m low':'99','5m high':'101','15m vwap':'99'}
        def item(symbol):return dict(symbol=symbol,state='CONFIRMED',families=['BREAKOUT DETECTOR'],row=row,groups={'L-STRUCTURE':True})
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'DATABASE',Path(tmp)/'test.db'), patch.object(e,'RULES',rules):
            first=e.update_opportunity_ledger('long',[item('AAA')],{},'9th Oct, 9:24am','2026-10-09T03:55:00+00:00')
            self.assertEqual(len(first),1)
            second=e.update_opportunity_ledger('long',[item('BBB')],{'TOP GAINER DETECTOR':{'AAA':{'ltp':'98'}}},'9th Oct, 9:25am','2026-10-09T03:56:00+00:00')
            self.assertEqual(len(second),1)
            self.assertIn('TRAIL SL HIT',second[0]['lifecycle_status'])
            third=e.update_opportunity_ledger('long',[item('AAA')],{},'9th Oct, 9:26am','2026-10-09T03:57:00+00:00')
            self.assertIn('TRAIL SL HIT',third[0]['lifecycle_status'])
            self.assertEqual(third[0]['gain_since_entry_pct'],-2.0)
            self.assertEqual(third[0]['market_since_entry_pct'],0.0)
            self.assertTrue(third[0]['return_frozen'])
            with sqlite3.connect(e.DATABASE) as db:
                self.assertEqual(db.execute('select count(*) from research_call_events').fetchone()[0],1)
                self.assertEqual(db.execute('select ltp from research_exit_events').fetchone()[0],98)

    def test_short_cover_exit_freezes_and_preserves_entry_version(self):
        rules=copy.deepcopy(e.RULES)
        rules['short'].pop('research_policy',None)
        row={'ltp':'100','prev 15m high':'101','15m vwap':'101'}
        item=dict(symbol='AAA',state='CONFIRMED',families=['RISK-OFF / LONG EXIT STATE'],row=row,groups={'S-STRUCTURE':True})
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'DATABASE',Path(tmp)/'test.db'), patch.object(e,'RULES',rules):
            e.update_opportunity_ledger('short',[item],{},'', '2026-10-09T04:00:00+00:00')
            original=rules['version']
            rules['version']='new-monitoring-version'
            exited=e.update_opportunity_ledger('short',[],{'SHORT EXIT (COVER EXIT)':{'AAA':{'ltp':'99'}}},'', '2026-10-09T04:01:00+00:00')[0]
            self.assertEqual(exited['gain_since_entry_pct'],1.0)
            self.assertIn('EXIT',exited['lifecycle_status'])
            self.assertEqual(exited['rules_version'],original)
            item['row']['ltp']='98'
            later=e.update_opportunity_ledger('short',[item],{},'', '2026-10-09T04:02:00+00:00')[0]
            self.assertEqual(later['gain_since_entry_pct'],1.0)
            self.assertEqual(later['market_since_entry_pct'],2.0)
            self.assertTrue(later['return_frozen'])

    def test_unlimited_research_admission(self):
        rules=copy.deepcopy(e.RULES);rules['long'].pop('research_policy',None)
        items=[dict(symbol=f'S{i}',state='CONFIRMED',families=['BREAKOUT DETECTOR'],row={'ltp':'100','15m vwap':'99'},groups={'L-STRUCTURE':True}) for i in range(25)]
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'DATABASE',Path(tmp)/'test.db'), patch.object(e,'RULES',rules):
            result=e.update_opportunity_ledger('long',items,{},'', '2026-10-09T04:00:00+00:00')
            self.assertEqual(len(result),25)

    def test_rejections_are_auditable(self):
        audit=[]
        widgets={'TOP GAINER DETECTOR':{'OUTSIDE':{'ltp':'100'}},'BREAKOUT DETECTOR':{'SINGLE':{'ltp':'100'}}}
        self.assertEqual(e.candidates('long',widgets,audit),[])
        reasons={r['symbol']:r['reason'] for r in audit}
        self.assertEqual(reasons['OUTSIDE'],'NO_PRIMARY_SCANNER_FAMILY')
        self.assertEqual(reasons['SINGLE'],'INSUFFICIENT_PRIMARY_FAMILIES')

if __name__=='__main__':unittest.main()
