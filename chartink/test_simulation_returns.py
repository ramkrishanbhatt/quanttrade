import unittest,json,tempfile
from pathlib import Path
import position_store as ps

def pos(sym,qty,entry,val,side='long',frozen=False,stale=False,version='v20',state=None):
    p=dict(id=sym,symbol=sym,side=side,session_date='2026-10-16',rules_version=version,quantity=qty,entry_price=entry,entry_time='2026-10-16T04:00:00+00:00',
           return_frozen=frozen,quote_stale=stale,paper_state=state or ('EXITED' if frozen else 'OPEN'))
    if frozen:p.update(exit_price=val,exit_time='t')
    else:p.update(ltp=val,quote_time='t')
    return ps.value_position(p,1 if side=='long' else -1)

class Accounting(unittest.TestCase):
    def test_weighted_not_averaged(self):
        a=pos('A',10,100,110);b=pos('B',90,100,98)
        self.assertEqual(a['entry_notional'],1000);self.assertAlmostEqual(a['sim_pnl'],100);self.assertAlmostEqual(a['return_pct'],10)
        self.assertEqual(b['entry_notional'],9000);self.assertAlmostEqual(b['sim_pnl'],-180);self.assertAlmostEqual(b['return_pct'],-2)
        s=ps.strategy_summaries([a,b],'2026-10-16')[0]
        self.assertAlmostEqual(s['overall_day_pct'],-0.80);self.assertNotAlmostEqual(s['overall_day_pct'],4.0)
        self.assertEqual(s['total_entry_notional'],10000);self.assertEqual(s['denominator'],'Return on total entry notional')
    def test_booked_plus_open_reconciles(self):
        a=pos('A',10,100,110,frozen=True);b=pos('B',90,100,98);c=pos('C',5,200,190,side='short',frozen=True)
        s=ps.strategy_summaries([a,b,c],'2026-10-16')[0]
        self.assertAlmostEqual(s['booked_contribution_pct']+s['open_contribution_pct'],s['overall_day_pct'],places=3)
        self.assertAlmostEqual(s['booked_pnl'],100+50);self.assertAlmostEqual(s['open_pnl'],-180);self.assertEqual((s['open'],s['exited']),(1,2))
    def test_short_direction(self):
        c=pos('S',5,200,190,side='short');self.assertAlmostEqual(c['sim_pnl'],50);self.assertAlmostEqual(c['return_pct'],5)
        d=pos('S2',5,200,210,side='short');self.assertAlmostEqual(d['return_pct'],-5)
    def test_frozen_exit_ignores_later_ltp(self):
        a=pos('A',10,100,110,frozen=True);a['ltp']=50;ps.value_position(a,1);self.assertAlmostEqual(a['return_pct'],10);self.assertEqual(a['valuation_basis'],'FROZEN SIMULATED EXIT')
    def test_incomplete_coverage_and_missing(self):
        a=pos('A',10,100,110);b=pos('B',10,100,99,stale=True);c=pos('C',10,100,None)
        s=ps.strategy_summaries([a,b,c],'2026-10-16')[0]
        self.assertEqual(s['status'],'INCOMPLETE');self.assertEqual(s['missing_valuations'],1);self.assertEqual(s['stale_valuations'],2-1+0 if False else 1)
        self.assertAlmostEqual(s['coverage_pct'],33.3);self.assertAlmostEqual(s['total_entry_notional'],3000)
    def test_empty_gives_none_not_zero(self):
        self.assertEqual(ps.strategy_summaries([],'2026-10-16'),[])
        z=pos('Z',None,100,101);self.assertEqual(ps.strategy_summaries([z],'2026-10-16'),[])
    def test_separate_ledgers_never_combined(self):
        rows=ps.strategy_summaries([pos('A',10,100,110),pos('A',10,100,90,version='v20.1-SHADOW')],'2026-10-16')
        self.assertEqual(len(rows),2);self.assertEqual({r['overall_day_pct'] for r in rows},{10.0,-10.0});self.assertTrue([r for r in rows if r['shadow']])
    def test_saved_for_eod(self):
        d=Path(tempfile.mkdtemp());rows=ps.save_summaries(d,[dict(pos('A',10,100,110),session_date=__import__('datetime').datetime.now(__import__('zoneinfo').ZoneInfo('Asia/Kolkata')).date().isoformat())])
        f=next((d/'output').glob('eod_*/simulation_summary.json'));j=json.loads(f.read_text())
        self.assertAlmostEqual(j['strategies'][0]['overall_day_pct'],10.0);self.assertEqual(j['positions'][0]['return_pct'],10.0)
        with ps.connect(d) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM daily_strategy_summary').fetchone()[0],1)
if __name__=='__main__':unittest.main()
