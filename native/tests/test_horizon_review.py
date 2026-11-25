"""Independent-review regressions. Offline temporary ledgers only."""
import subprocess,sys,tempfile,unittest
from pathlib import Path
from datetime import date,datetime,timedelta
from qtn import horizon_protection as H
from qtn.timeutil import IST
N=datetime(2026,11,16,15,10,tzinfo=IST)
class Review(unittest.TestCase):
 def test_second_book_same_file_refused_and_close_releases(self):
  with tempfile.TemporaryDirectory() as d:
   path=Path(d)/'paper.sqlite3';a=H.ProtectionBook(path)
   try:
    with self.assertRaises(RuntimeError):H.ProtectionBook(path)
   finally:a.close()
   b=H.ProtectionBook(path);b.close()
 def test_timer_clock_skew_does_not_skip_other_deadlines(self):
  b=H.ProtectionBook(':memory:');entry=N.replace(hour=10,minute=0);deadline=N.replace(minute=10)
  for id in ['A','B']:b.admit(id,id,'long','INTRADAY',100,1,entry,entry,initial_stop=90,deadline=deadline)
  t=N-timedelta(seconds=1)
  b.quote('A',dict(symbol='A',ltp=110,ltt=t,recv=t),N+timedelta(milliseconds=500))
  b.expire_due(N)
  self.assertEqual(b.get('B')['state'],'EXIT_PENDING');self.assertEqual(b.get('A')['state'],'EXIT_PENDING')
  self.assertEqual(b.get('A')['exit_reason'],'SESSION_DEADLINE')
 def test_history_anchor_required_not_just_small_arbitrary_window(self):
  bars=[]
  for i in range(20):
   day=date(2026,10,1)+timedelta(days=i);end=datetime.combine(day,datetime.min.time(),IST).replace(hour=15,minute=30)
   bars.append(dict(symbol='TEST',session=day,end=end,available_at=end,final=True,adjustment_verified=True,source='fixture',open=100,high=102,low=99,close=101))
  self.assertIsNone(H.daily_from_bars('TEST',bars,N,expected_sessions=[x['session'] for x in bars]))


class ExtendedReview(unittest.TestCase):
 def test_fixed_anchor_is_invariant_to_extra_older_history(self):
  from tests.test_horizon_protection import DailyEvidence,T
  bars=DailyEvidence().series();days=[b['session'] for b in bars]
  before={**bars[0],'session':days[0]-timedelta(days=1),'open':1,'close':1,'high':2,'low':0.5}
  kw=dict(expected_sessions=days,anchor_session=days[0],calendar=lambda now:days[-1])
  a=H.daily_from_bars('TEST',bars,T,**kw)
  self.assertIsNotNone(a)
  kw['expected_sessions']=[before['session']]+days
  self.assertEqual(a,H.daily_from_bars('TEST',[before]+bars,T,**kw))
  self.assertIsNone(H.daily_from_bars('TEST',bars[20:],T,**kw))
 def test_old_daily_or_changed_anchor_is_unknown_even_when_caller_agrees(self):
  from tests.test_horizon_protection import T,daily
  b=H.ProtectionBook(':memory:',calendar=lambda now:date(2026,11,13));entry=T-timedelta(days=7)
  b.admit('a','TEST','long','MULTI_DAY',100,1,entry,entry,initial_stop=90,daily_anchor=date(2025,1,1))
  self.assertEqual(b.daily('a',daily(date(2026,11,12),close=1),T,expected_session=date(2026,11,12))['status'],'UNKNOWN')
  e=daily(date(2026,11,13),close=1);e['history']['anchor']='2024-01-01'
  self.assertEqual(b.daily('a',e,T,expected_session=date(2026,11,13))['status'],'UNKNOWN')
 def test_process_writer_lock_refused_and_released_after_holder_killed(self):
  with tempfile.TemporaryDirectory() as d:
   path=Path(d)/'paper.sqlite3'
   code='from qtn.horizon_protection import ProtectionBook;import sys,time;b=ProtectionBook(sys.argv[1]);print("READY",flush=True);time.sleep(30)'
   child=subprocess.Popen([sys.executable,'-c',code,str(path)],stdout=subprocess.PIPE,text=True)
   try:
    self.assertEqual(child.stdout.readline().strip(),'READY')
    with self.assertRaises(RuntimeError):H.ProtectionBook(path)
   finally:
    child.kill();child.wait();child.stdout.close()
   b=H.ProtectionBook(path);b.close()
 def test_exited_and_bad_position_do_not_abort_deadline_sweep(self):
  b=H.ProtectionBook(':memory:');entry=N.replace(hour=10);deadline=N
  b.admit('good','GOOD','long','INTRADAY',100,1,entry,entry,initial_stop=90,deadline=deadline)
  with b.db:
   b.db.execute('INSERT INTO protection_positions VALUES(?,?)',('bad','{}'))
   b.db.execute('INSERT INTO protection_positions VALUES(?,?)',('closed','{"state":"EXITED","last_observed_at":"2030-01-01T00:00:00+05:30"}'))
  b.expire_due(N);self.assertEqual(b.get('good')['state'],'EXIT_PENDING')
