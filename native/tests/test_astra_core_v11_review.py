"""Independent Core V1.1 review; fixtures only, no production records or existing tests modified."""
import sys,threading,tempfile,unittest,json
from pathlib import Path
from datetime import timedelta
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from qtn.core_runtime import CoreRuntime
from qtn.core_paper import CoreBook,stamp,at
from qtn.engine import StrategyRunner
from qtn.ledger import Ledger
from qtn.registry import known_fields
from tests.test_core_paper import CoreFixture,candidate,q,T
from tests.test_core_v1_1 import check
from tests.test_engine import MAIN,long_snap
class Review(CoreFixture):
 def runtime(self):
  rs=json.loads((ROOT/'rules/native_v1_main.json').read_text())
  runner=SimpleNamespace(name='native_v1',hash='h',version='v',fallback_qty=100,rs=rs,core_observer_error=None)
  desk=SimpleNamespace(lock=threading.RLock(),runners=[runner],provider='fixture',session_cal=None,daily={},bars={})
  return CoreRuntime(desk,Path(self.tmp.name)/'runtime.sqlite3',threading.Event(),start=False)
 def test_displayed_best_matches_selection_priority(self):
  core=self.runtime()
  try:
   few=candidate('FEW',100);few['assessment']['groups']['TREND']='FAIL'
   many=candidate('MANY',60);core.book.boundary([few,many],T)
   pick=next(r['candidate']['symbol'] for r in core.book.reservations() if r['method']=='score' and r['arm']=='intraday_long')
   self.assertEqual(pick,'MANY')
   self.assertEqual(core.view(T)['fresh']['long'][0]['symbol'],pick,'Gems #1 differs from paper selection')
  finally:core.close()
 def test_stale_asof_quote_cannot_trigger_selection_exit(self):
  led=Ledger(':memory:');r=StrategyRunner(MAIN,led,T.date(),100,known_fields())
  try:
   c=candidate();c['source_rules'][0]['hash']=r.hash;self.admit(c)
   B=T+timedelta(minutes=5);r.core_held_pairs=frozenset({('AAA','long')});s=long_snap(ltp=102,d_vwap=103)
   s.asof_quote_ltt=B-timedelta(minutes=10)
   r._core_rule_check('AAA',stamp(B),s,False)
   self.b.selection_checks([dict(ck,source_id=r.name) for ck in r.core_rule_checks],B+timedelta(seconds=1))
   p=next(p for p in self.b.positions(method='score') if p['arm']=='intraday_long')
   self.assertEqual(p['state'],'OPEN','stale price became confirmed structural failure')
  finally:led.db.close()
 def test_fresh_matching_source_can_still_trigger_selection_exit(self):
  led=Ledger(':memory:');r=StrategyRunner(MAIN,led,T.date(),100,known_fields())
  try:
   c=candidate();c['source_rules'][0]['hash']=r.hash;self.admit(c)
   B=T+timedelta(minutes=5);r.core_held_pairs=frozenset({('AAA','long')});s=long_snap(ltp=102,d_vwap=103)
   s.asof_quote_ltt=B-timedelta(seconds=10)
   r._core_rule_check('AAA',stamp(B),s,False)
   self.b.selection_checks([dict(ck,source_id=r.name) for ck in r.core_rule_checks],B+timedelta(seconds=1))
   p=next(p for p in self.b.positions(method='score') if p['arm']=='intraday_long')
   self.assertEqual(p['state'],'EXIT_PENDING');self.assertEqual(p['exit_reason'],'SELECTION_RULES_FAILED')
  finally:led.db.close()
 def test_future_bucket_cannot_exit_before_its_close(self):
  self.admit();self.b.selection_checks([check(bucket=T+timedelta(minutes=5),STRUCTURE='FAIL')],T+timedelta(seconds=2))
  p=next(p for p in self.b.positions(method='score') if p['arm']=='intraday_long')
  self.assertEqual(p['state'],'OPEN','future boundary evaluated before it exists')
 def test_observer_failure_visible_in_engine_status(self):
  core=self.runtime()
  try:
   core.desk.runners[0].core_observer_error='rule check: test failure'
   e=core.view(T)['engine']
   self.assertTrue(e.get('source_errors') or e.get('error') or e.get('exits_impaired'),'source exit-check failure invisible while exits_status says OK')
  finally:core.close()

class FurtherReview(CoreFixture):
 runtime=Review.runtime
 def test_news_lookup_covers_more_than_eighty_without_false_missing(self):
  core=self.runtime()
  try:
   calls=[]
   def lookup(symbols,now):
    calls.append(list(symbols));return {'checked':symbols[:80],'flags':{s:{'received_at':T.isoformat(),'published_at':T.isoformat(),'headline':'h','source':'fixture'} for s in symbols[:80]}}
   core.news_lookup=lookup;names=['SYM'+str(i) for i in range(120)];out=core._news(names,T)
   self.assertTrue(all(out.get(s,{}).get('has_update') for s in names));self.assertEqual([len(c) for c in calls],[80,40])
  finally:core.close()
 def test_future_news_never_boosts_selection(self):
  core=self.runtime()
  try:
   core.news_lookup=lambda syms,n:{'flags':{'AAA':{'received_at':T.isoformat(),'published_at':(T+timedelta(seconds=1)).isoformat()}}}
   self.assertFalse(core._news(['AAA'],T).get('AAA',{}).get('has_update',False))
  finally:core.close()
 def test_source_hash_change_does_not_reinterpret_old_trade(self):
  self.admit();c=check(STRUCTURE='FAIL');c['source_hash']='changed-source-rules'
  self.b.selection_checks([c],T+timedelta(minutes=5,seconds=1))
  p=next(p for p in self.b.positions(method='score') if p['arm']=='intraday_long')
  self.assertEqual(p['state'],'OPEN');self.assertEqual(p['selection_status'],'UNKNOWN')

class AtomicRecordReview(CoreFixture):
 def test_data_error_after_position_write_cannot_publish_partial_fill(self):
  from unittest import mock
  self.b.boundary([candidate()],T)
  target=next(r for r in self.b.reservations() if r['method']=='score' and r['arm']=='intraday_long')
  original=self.b._event
  def event(kind,id,payload,now):
   if kind=='ENTRY_FILL' and id==target['id']:raise ValueError('data encoding failure after position write')
   return original(kind,id,payload,now)
  with mock.patch.object(self.b,'_event',side_effect=event):self.b.observe_quote(q(),T+timedelta(seconds=1))
  self.assertIsNone(self.b.get(target['id']),'partial fill committed without its audit')
  self.assertTrue(any(r['id']==target['id'] for r in self.b.reservations()))
  self.assertTrue(self.b.positions(),'other records should continue')
 def test_bad_record_cannot_repeat_orphan_decision_events(self):
  ps=self.admit();p=next(p for p in ps if p['arm']=='intraday_long')
  # Simulate one malformed persisted data record, the case M1 explicitly promises to isolate.
  p['mfe_pct']=float('nan')
  with self.b.db:self.b.db.execute('UPDATE core_positions SET payload=? WHERE id=?',(json.dumps(p),p['id']))
  now=T.replace(hour=15,minute=0)
  for _ in range(3):self.b.tick(now)
  events=[e for e in self.b.events('EXIT_DECISION') if e['id']==p['id']]
  self.assertEqual(events,[],'unsaved decisions are repeatedly committed for the bad record')
  self.assertEqual(len([e for e in self.b.events('DATA_ALARM') if e['id']==p['id']]),1)

class StorageAtomicity(CoreFixture):
 def test_later_storage_failure_rolls_back_all_earlier_records(self):
  from unittest import mock
  self.b.boundary([candidate()],T);before=self.b.reservations();real=self.b._event;count=[0]
  def event(kind,id,payload,now):
   if kind=='ENTRY_FILL':
    count[0]+=1
    if count[0]==2:raise OSError('second fill storage failure')
   return real(kind,id,payload,now)
  with mock.patch.object(self.b,'_event',side_effect=event):
   with self.assertRaises(OSError):self.b.observe_quote(q(),T+timedelta(seconds=1))
  self.assertFalse(self.b.positions());self.assertEqual(self.b.reservations(),before)

class AlarmRollbackReview(CoreFixture):
 def test_alarm_is_not_lost_when_later_storage_failure_rolls_back_batch(self):
  from unittest import mock
  self.admit();ps=self.b.positions();bad=ps[0];target=ps[1]['id'];bad['mfe_pct']=float('nan')
  with self.b.db:self.b.db.execute('UPDATE core_positions SET payload=? WHERE id=?',(json.dumps(bad),bad['id']))
  save=self.b._save
  def failing_save(p):
   if p['id']==target:raise OSError('later disk error')
   return save(p)
  with mock.patch.object(self.b,'_save',side_effect=failing_save):
   with self.assertRaises(OSError):self.b.observe_quote(q(t=T+timedelta(seconds=2)),T+timedelta(seconds=2))
  self.assertFalse(self.b.events('DATA_ALARM'))
  self.b.observe_quote(q(t=T+timedelta(seconds=3)),T+timedelta(seconds=3))
  self.assertEqual(len([e for e in self.b.events('DATA_ALARM') if e['id']==bad['id']]),1,'rolled-back alarm was incorrectly remembered as persisted')

class DecisionClockReview(CoreFixture):
 def test_reservation_uses_commit_clock_after_ranking_work(self):
  self.b.clock=lambda:T+timedelta(seconds=2)
  self.b.boundary([candidate()],T)
  self.assertTrue(all(at(r['decision_at'])>=T+timedelta(seconds=2) for r in self.b.reservations()),'decision backdated to start of processing')
  self.b.observe_quote(q(t=T+timedelta(seconds=1)),T+timedelta(seconds=3));self.assertFalse(self.b.positions(),'trade before actual decision was filled')

 def test_decision_clock_rejects_quote_that_expired_during_work(self):
  self.b.clock=lambda:T+timedelta(minutes=2)
  self.b.boundary([candidate()],T)
  self.assertFalse(self.b.reservations())
 def test_exit_request_uses_actual_decision_clock(self):
  self.admit();p=next(p for p in self.b.positions(method='score') if p['arm']=='intraday_long')
  self.b.clock=lambda:T+timedelta(minutes=5,seconds=2)
  self.b.selection_checks([check(STRUCTURE='FAIL')],T+timedelta(minutes=5))
  p=self.b.get(p['id'])
  self.assertEqual(p['state'],'EXIT_PENDING')
  self.assertEqual(at(p['exit_decided_at']),T+timedelta(minutes=5,seconds=2))

 def test_trailing_floor_availability_uses_actual_clock(self):
  self.admit();p=next(p for p in self.b.positions(method='score') if p['arm']=='delivery_long')
  self.b.clock=lambda:T+timedelta(minutes=5,seconds=2)
  self.b.holding(p['id'],'HEALTHY',T+timedelta(minutes=5),floor=100.5)
  self.assertEqual(at(self.b.get(p['id'])['stop_available_at']),T+timedelta(minutes=5,seconds=2))

if __name__=='__main__':unittest.main()
