"""Astra v1.1 review regressions (copied unchanged from astra_review/regressions_v1_1.py except the import path)."""
import sys,sqlite3,unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from qtn import eod_check as C
from tests.test_eod_check import Base,native_db,mast_db,mast_pos,closed,deadline,LATER,DAY
class ReviewV11(Base):
 def test_missing_price_time_is_not_completion_time(self):
  native_db(self.native,[deadline('A',DAY+'T14:57:00+05:30',DAY+'T14:57:01+05:30',trade_time=None)])
  v=self.check(self.run_check(),'INTRADAY_DEADLINE_LAG')['value']
  self.assertIsNone(v['max_price_lag_s'],'missing trade time was invented from completion')
 def test_price_after_completion_cannot_be_certified(self):
  native_db(self.native,[deadline('A',DAY+'T14:57:00+05:30',DAY+'T14:57:01+05:30',trade_time=DAY+'T15:31:00+05:30')])
  r=self.run_check()
  self.assertTrue(any(x['status']=='FAIL' for x in r['checks']),'future price after completion/session passed')
 def test_naive_entry_time_is_invalid(self):
  native_db(self.native,[closed('A',10,entry_time='2026-11-16T09:20:00')])
  self.assertEqual(self.check(self.run_check(),'INTRADAY_RECORD_VALIDITY')['status'],'FAIL')
 def test_future_position_without_future_mark_refuses_historical_view(self):
  native_db(self.native,[])
  p=mast_pos('A');p['entry_time']='2026-11-17T09:20:00+05:30'
  mast_db(self.mast,[p],[])
  r=self.run_check()
  self.assertTrue(any(x['scope']=='multi_day' and x['status']=='UNKNOWN' for x in r['checks']),'future holding counted as historical exposure')
 def test_later_closed_holding_without_later_mark_refuses_historical_view(self):
  native_db(self.native,[])
  p=mast_pos('A',state='EXITED');p['entry_time']='2026-11-13T09:20:00+05:30';p['exit_time']='2026-11-17T10:00:00+05:30'
  mast_db(self.mast,[p],[('M|A',DAY,105.0,DAY+'T15:29:00+05:30',0)])
  r=self.run_check()
  self.assertTrue(any(x['scope']=='multi_day' and x['status']=='UNKNOWN' for x in r['checks']),'historically open holding disappears without refusal')
 def test_auction_end_follows_dated_local_session_policy(self):
  from datetime import datetime
  from qtn.timeutil import IST
  from qtn import session as SP
  day='2026-12-10';ex=day+'T15:20:00+05:30'
  self.assertEqual(SP.phase(datetime.fromisoformat(ex),True),SP.CONTINUOUS)
  native_db(self.native,[closed('A',10,session_date=day,entry_time=day+'T09:20:00+05:30',exit_time=ex,session_eligibility='AUCTION')],run_day=day)
  r=C.build(day,native_db=self.native,mast_dbs=[],eod_report=None,now=datetime(2026,12,10,18,tzinfo=IST))
  self.assertNotEqual(self.check(r,'INTRADAY_EXIT_IN_SESSION')['status'],'FAIL','fixed 15:15 conflicts with dated session policy')
 def test_copy_fallback_cannot_mix_checkpoint_epochs(self):
  src=self.d/'wal.sqlite3';w=sqlite3.connect(src)
  try:
   w.execute('pragma journal_mode=WAL');w.execute('pragma wal_autocheckpoint=0')
   w.execute('create table a(x)');w.execute('create table b(x)');w.execute('insert into a values(1)');w.execute('insert into b values(1)');w.commit();w.execute('pragma wal_checkpoint(TRUNCATE)')
   real_read=C._read_all;real_copy=C.shutil.copy2
   def read(target,*args,**kwargs):
    if str(target).startswith('file:'):raise sqlite3.OperationalError('force fallback')
    return real_read(target,*args,**kwargs)
   def copy(source,dest):
    ret=real_copy(source,dest)
    if Path(source)==src:
     w.execute('update a set x=2');w.commit();w.execute('pragma wal_checkpoint(TRUNCATE)')
     w.execute('update b set x=3');w.commit()
    return ret
   with mock.patch.object(C,'_read_all',side_effect=read),mock.patch.object(C.shutil,'copy2',side_effect=copy):
    try:result=C._snapshot(src,[('select x from a',()),('select x from b',())])
    except sqlite3.Error:return # refusal is safe
   self.assertNotEqual(result,[[(1,)],[(3,)]],'copied database/WAL combine states that never coexisted')
  finally:w.close()
if __name__=='__main__':unittest.main()
