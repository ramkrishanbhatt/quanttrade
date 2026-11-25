"""Astra review regressions for the EOD checker (copied unchanged from astra_review/regressions.py except the import path)."""
import sys,json,tempfile,unittest
from pathlib import Path
from unittest import mock
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from qtn import eod_check as C
from tests.test_eod_check import native_db,mast_db,mast_pos,closed,DAY
class Regressions(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.d=Path(self.tmp.name);self.n=self.d/'native.sqlite3';self.m=self.d/'mast.sqlite3';self.e=self.d/'eod.json';native_db(self.n,[])
 def tearDown(self):self.tmp.cleanup()
 def build(self):return C.build(DAY,native_db=self.n,mast_dbs=[self.m] if self.m.exists() else [],eod_report=self.e if self.e.exists() else None)
 def ck(self,r,k):return next(x for x in r['checks'] if x['id']==k)
 def test_wrong_day_feed_cannot_pass(self):
  self.e.write_text(json.dumps({'session':'2026-11-13','status':{'feed_health':{'decode_errors':0,'longest_gap_s':0,'max_dispatch_ms':0,'reconnects':0}},'data_coverage':{'members':748,'unknown_instrument_minutes':0}}))
  r=self.build();self.assertNotEqual(self.ck(r,'FEED_HEALTH')['status'],'OK','old report silently certified current feed')
 def test_missing_deadline_audit_is_not_zero_deadlines_ok(self):
  self.n.unlink();native_db(self.n,[closed('A',1,exit_reason='TIME EXIT 15:20',exit_time='2026-11-16T15:20:10+05:30',exit_audit={})])
  self.assertNotEqual(self.ck(self.build(),'INTRADAY_DEADLINE_LAG')['status'],'OK','deadline exit silently dropped')
 def test_utc_after_close_is_late_in_ist(self):
  self.n.unlink();native_db(self.n,[closed('A',1,exit_time='2026-11-16T10:01:00+00:00')])
  self.assertEqual(self.ck(self.build(),'INTRADAY_EXIT_IN_SESSION')['status'],'FAIL','15:31 IST passed as 10:01')
 def test_auction_phase_is_not_certified_continuous(self):
  self.n.unlink();native_db(self.n,[closed('A',1,exit_time='2026-11-16T15:27:00+05:30',session_eligibility='AUCTION')])
  self.assertNotEqual(self.ck(self.build(),'INTRADAY_EXIT_IN_SESSION')['status'],'OK','known auction-phase price certified in-session')
 def test_exit_pending_multiday_remains_exposure(self):
  mast_db(self.m,[mast_pos('A',state='EXIT_PENDING')],[])
  r=self.build();self.assertEqual(r['performance']['multi_day']['mast']['open_notional'],1000,'pending exposure disappears')
 def test_second_publish_failure_preserves_pair(self):
  r=self.build();o=self.d/'out';paths=C.write(r,o);before={k:Path(p).read_bytes() for k,p in paths.items()};original=C.os.replace;calls=[]
  def fail_second(src,dst):
   calls.append(dst)
   if len(calls)==2:raise OSError('second publication failed')
   return original(src,dst)
  with mock.patch.object(C.os,'replace',side_effect=fail_second):
   with self.assertRaises(OSError):C.write(dict(r,data_status='FAIL'),o)
  self.assertEqual({k:Path(p).read_bytes() for k,p in paths.items()},before,'JSON replaced while Markdown stayed previous')
if __name__=='__main__':unittest.main()
