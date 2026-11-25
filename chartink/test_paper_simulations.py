import json,sqlite3,tempfile,unittest
from pathlib import Path
import position_store

def call(symbol,side='long',**kw):
    c=dict(symbol=symbol,side=side,session_date='2026-10-16',rules_version='v20',entry_ltp=100.0,entry_time='2026-10-16T04:00:00+00:00',ltp=101.0,
           initial_stop=99.0 if side=='long' else 101.0,trailing_stop=99.0 if side=='long' else 101.0,target1=101.6,target2=103.4,
           lifecycle_status='ACTIVE',return_frozen=False,technical={'daily buy avg qty':10},quote_stale=False)
    c.update(kw);return c

class Paper(unittest.TestCase):
    def setUp(self):
        self.root=Path(tempfile.mkdtemp());self.db=sqlite3.connect(self.root/'quanttrade_evidence.sqlite3')
        self.db.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(session,hash,side,symbol))')
    def put(self,c):
        self.db.execute('INSERT OR REPLACE INTO architecture_calls VALUES(?,?,?,?,?)',(c['session_date'],'h',c['side'],c['symbol'],json.dumps(c)));self.db.commit()
    def run_(self):return {p['symbol']:p for p in position_store.simulations(self.root)}
    def test_open_long_and_short_signs(self):
        self.put(call('L'));self.put(call('S','short',ltp=99.0))
        r=self.run_();self.assertEqual(r['L']['paper_state'],'OPEN');self.assertAlmostEqual(r['L']['since_call_pct'],1.0);self.assertAlmostEqual(r['L']['open_pnl'],10.0)
        self.assertAlmostEqual(r['S']['since_call_pct'],1.0);self.assertAlmostEqual(r['S']['open_pnl'],10.0)
    def test_no_duplicates_across_runs_and_entry_immutable(self):
        self.put(call('L'));self.run_();self.put(call('L',entry_ltp=150.0,entry_time='2026-10-16T05:00:00+00:00'));r=self.run_()
        self.assertEqual(r['L']['entry_price'],100.0);self.assertEqual(r['L']['entry_time'],'2026-10-16T04:00:00+00:00')
        with position_store.connect(self.root) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM paper_calls').fetchone()[0],1)
    def test_booked_frozen_and_post_exit_separate(self):
        self.put(call('L',return_frozen=True,exit_signal_ltp=99.0,exit_signal_time='t1',lifecycle_status='EXITED — TRAIL STOP',ltp=99.0));r=self.run_()
        self.assertEqual(r['L']['paper_state'],'EXITED');self.assertAlmostEqual(r['L']['booked_pct'],-1.0);self.assertAlmostEqual(r['L']['booked_pnl'],-10.0);self.assertEqual(r['L']['exit_reason'],'TRAIL STOP')
        self.put(call('L',return_frozen=True,exit_signal_ltp=105.0,exit_signal_time='t2',lifecycle_status='EXITED — T2 TARGET',ltp=104.0));r=self.run_()
        self.assertAlmostEqual(r['L']['booked_pct'],-1.0);self.assertAlmostEqual(r['L']['post_exit_pct'],(104/99-1)*100)
    def test_ambiguous_and_pending_and_missing_quote(self):
        self.put(call('A',return_frozen=True,exit_signal_ltp=99.0,exit_signal_time='t',lifecycle_status='EXITED — TRAIL STOP (AMBIGUOUS WITH T2 — STOP ASSUMED FIRST)',ambiguous_same_snapshot=True))
        self.put(call('P',lifecycle_status='EXIT PENDING — NO QUOTE AT TIME EXIT',quote_stale=True))
        self.put(call('Q',ltp=None,quote_stale=True))
        r=self.run_();self.assertEqual(r['A']['paper_state'],'EXITED');self.assertTrue(r['A']['ambiguous']);self.assertEqual(r['P']['paper_state'],'EXIT PENDING QUOTE')
        self.assertEqual(r['Q']['paper_state'],'PRICE STALE');self.assertNotIn('since_call_pct',r['Q'])
    def test_quantity_captured_then_fallback_100_and_frozen(self):
        self.put(call('C',entry_technical={'daily buy avg qty':'14.76'}));self.put(call('N',technical={}));r=self.run_()
        self.assertAlmostEqual(r['C']['quantity'],14.76);self.assertIn('CAPTURED DAILY BUY AVERAGE',r['C']['quantity_basis'])
        self.assertEqual(r['N']['quantity'],100);self.assertIn('FALLBACK 100',r['N']['quantity_basis']);self.assertAlmostEqual(r['N']['open_pnl'],100.0)
        self.put(call('C',entry_technical={'daily buy avg qty':'99'},technical={'daily buy avg qty':'99'}));self.assertAlmostEqual(self.run_()['C']['quantity'],14.76)
    def test_short_booked_formula_and_post_exit_needs_fresh_quote(self):
        self.put(call('S','short',return_frozen=True,exit_signal_ltp=98.0,exit_signal_time='t',lifecycle_status='EXITED — T2 TARGET',ltp=97.0));r=self.run_()['S']
        self.assertAlmostEqual(r['booked_pnl'],10*(100-98));self.assertAlmostEqual(r['booked_pct'],2.0);self.assertAlmostEqual(r['post_exit_pct'],(97/98-1)*-100)
        self.put(call('S','short',return_frozen=True,exit_signal_ltp=98.0,exit_signal_time='t',lifecycle_status='EXITED — T2 TARGET',ltp=90.0,quote_stale=True));r=self.run_()['S']
        self.assertAlmostEqual(r['booked_pnl'],20.0);self.assertIsNone(r['post_exit_pct'])
    def test_manual_trade_never_duplicates_auto_call(self):
        self.put(call('D'));self.run_()
        p=position_store.create(self.root,dict(symbol='D',side='long',rules_version='v20',session_date='2026-10-16'),{})
        self.assertTrue(p.get('duplicate_prevented'))
        with position_store.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM positions').fetchone()[0],0);self.assertEqual(db.execute('SELECT COUNT(*) FROM paper_calls').fetchone()[0],1)
        self.run_();self.run_()
        with position_store.connect(self.root) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM paper_calls').fetchone()[0],1)
    def test_return_on_notional_and_shadow_flag(self):
        self.put(call('K',rules_version='v20.1-SHADOW',ltp=102.0));r=self.run_()['K']
        self.assertEqual(r['entry_notional'],1000.0);self.assertAlmostEqual(r['return_pct'],2.0);self.assertTrue(r['shadow']);self.assertNotIn('pnl_1l',r)
    def test_watchlist_without_entry_never_becomes_position(self):
        self.put(call('W',entry_ltp=None));self.assertNotIn('W',self.run_())

class EngineExits(unittest.TestCase):
    def setUp(self):
        self.pol=json.loads(Path(__file__).with_name('rules.json').read_text())['architecture']
    def c(self,side='long'):
        s=1 if side=='long' else -1
        return dict(side=side,entry_ltp=100,entry_time='2026-10-16T05:00:00+00:00',trailing_stop=100-s,initial_stop=100-s,target1=100+s*1.6,target2=100+s*3.4,
                    trailing_history=[],mfe_pct=0,mae_pct=0,exit_families=['RISK-OFF / LONG EXIT STATE' if side=='long' else 'SHORT EXIT (COVER EXIT)'],return_frozen=False,last_observed_capture='2026-10-16T05:00:00+00:00')
    def test_trailing_stop_never_loosens(self):
        from architecture_strategy import advance
        for side,row in (('long',{'15m vwap':95,'15m avg true range':1}),('short',{'15m vwap':105,'15m avg true range':1})):
            c=advance(self.c(side),100.2 if side=='long' else 99.8,'2026-10-16T05:06:30+00:00',row,[],self.pol)
            self.assertEqual(c['trailing_stop'],99 if side=='long' else 101,side)
    def test_exit_scanner_alert_books_and_freezes(self):
        from architecture_strategy import advance
        c=advance(self.c(),100.5,'2026-10-16T05:06:30+00:00',{},['RISK-OFF / LONG EXIT STATE'],self.pol)
        self.assertTrue(c['return_frozen']);self.assertIn('SCANNER WARNING',c['lifecycle_status']);self.assertAlmostEqual(c['gain_since_entry_pct'],0.5)
        c2=advance(c,90,'2026-10-16T05:12:30+00:00',{},[],self.pol);self.assertAlmostEqual(c2['gain_since_entry_pct'],0.5);self.assertLess(c2['after_exit_pct'],0)
    def test_short_cover_exit(self):
        from architecture_strategy import advance
        c=advance(self.c('short'),99.0,'2026-10-16T05:06:30+00:00',{},['SHORT EXIT (COVER EXIT)'],self.pol)
        self.assertTrue(c['return_frozen']);self.assertAlmostEqual(c['gain_since_entry_pct'],1.0)
