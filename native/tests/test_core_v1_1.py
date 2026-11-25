"""Core V1.1: owner design (source quantity, rule-count + news ranking, selection-rule exit) and review fixes M1-M3, L1, L2.
Temporary fixtures only; no operational ledgers, network or broker."""
import json,logging,tempfile,threading,unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from qtn.core_paper import CoreBook,load_policy,rule_verdict
from qtn.core_runtime import CoreRuntime
from tests.test_core_paper import candidate,q,T,CoreFixture

ALL={'STRUCTURE':'PASS','PARTICIPATION':'PASS','MOMENTUM':'PASS','RANGE_LOCATION':'PASS','TREND':'PASS'}
def check(sym='AAA',side='long',bucket=T+timedelta(minutes=5),source='native_v1',**groups):
 g=dict(ALL,PARTICIPATION='FAIL');g.update(groups)   # PARTICIPATION normally FAILs after the entry bucket
 return {'symbol':sym,'side':side,'bucket':bucket.isoformat(),'source_id':source,
         'assessment':{'groups':g,'required_groups':['STRUCTURE','PARTICIPATION'],'optional_groups':['MOMENTUM','RANGE_LOCATION','TREND'],'min_optional':2}}

class Ranking(CoreFixture):
 def score_pick(self):return {r['arm']:r['candidate']['symbol'] for r in self.b.reservations() if r['method']=='score'}
 def test_more_selection_groups_passed_beats_higher_score(self):
  few=candidate('FEW',100);few['assessment']['groups']['TREND']='FAIL'
  many=candidate('MANY',60)
  self.b.boundary([few,many],T);self.assertEqual(self.score_pick()['intraday_long'],'MANY')
 def test_more_distinct_source_groups_beats_score_when_groups_tie(self):
  a=candidate('AAA',100);b=candidate('BBB',60);b['credit_groups']=['m1_momentum','m5_volume_breakout','third']
  self.b.boundary([a,b],T);self.assertEqual(self.score_pick()['intraday_long'],'BBB')
 def test_news_is_tie_break_only(self):
  a=candidate('AAA',90);b=candidate('BBB',90);b['news']={'has_update':True,'sentiment':'UNKNOWN'}
  self.b.boundary([a,b],T);self.assertEqual(self.score_pick()['intraday_long'],'BBB')
 def test_news_never_beats_higher_score_or_rules(self):
  a=candidate('AAA',95);b=candidate('BBB',90);b['news']={'has_update':True}
  self.b.boundary([a,b],T);self.assertEqual(self.score_pick()['intraday_long'],'AAA')
 def test_controls_ignore_news(self):
  a=candidate('AAA',90);b=candidate('BBB',90);plain=CoreBook(Path(self.tmp.name)/'plain.sqlite3')
  try:
   b2=dict(b,news={'has_update':True});self.b.boundary([a,b2],T);plain.boundary([a,b],T)
   pick=lambda book:sorted((r['method'],r['arm'],r['candidate']['symbol']) for r in book.reservations() if r['method']!='score')
   self.assertEqual(pick(self.b),pick(plain))
  finally:plain.close()
 def test_several_open_positions_per_account_up_to_limit(self):
  cs=[candidate(s,90) for s in ('AAA','BBB','CCC','DDD')]
  for i in range(4):
   t=T+timedelta(minutes=5*i);self.b.boundary([dict(c,bucket=t.isoformat(),quote=dict(c['quote'],ltt=t.isoformat(),recv=t.isoformat())) for c in cs],t)
   for s in ('AAA','BBB','CCC','DDD'):self.b.observe_quote(q(s,t=t+timedelta(seconds=1)),t+timedelta(seconds=1))
  open_=[p for p in self.b.positions(active=True) if p['method']=='score' and p['arm']=='intraday_long']
  self.assertEqual(len(open_),self.b.policy['max_open_per_account'])

class SelectionExit(CoreFixture):
 def pos(self,arm='intraday_long'):return next(p for p in self.admit() if p['arm']==arm)
 def test_structure_fail_after_entry_exits_intraday(self):
  p=self.pos();self.b.selection_checks([check(STRUCTURE='FAIL')],T+timedelta(minutes=5,seconds=40))
  x=self.b.get(p['id']);self.assertEqual(x['state'],'EXIT_PENDING');self.assertEqual(x['exit_reason'],'SELECTION_RULES_FAILED')
  self.assertIn('STRUCTURE',x['exit_rule_reason']);self.assertAlmostEqual(x['exit_rule_lag_s'],40)
 def test_optional_below_minimum_exits(self):
  p=self.pos();self.b.selection_checks([check(MOMENTUM='FAIL',TREND='FAIL')],T+timedelta(minutes=5,seconds=5))
  self.assertEqual(self.b.get(p['id'])['exit_reason'],'SELECTION_RULES_FAILED')
 def test_participation_event_is_entry_only_and_never_exits(self):
  p=self.pos();self.b.selection_checks([check(PARTICIPATION='FAIL')],T+timedelta(minutes=5,seconds=5))
  x=self.b.get(p['id']);self.assertEqual(x['state'],'OPEN');self.assertEqual(x['selection_status'],'PASS')
 def test_unknown_never_exits(self):
  p=self.pos();self.b.selection_checks([check(STRUCTURE='NOT AVAILABLE')],T+timedelta(minutes=5,seconds=5))
  x=self.b.get(p['id']);self.assertEqual(x['state'],'OPEN');self.assertEqual(x['selection_status'],'UNKNOWN')
  self.b.selection_checks([check(bucket=T+timedelta(minutes=10),MOMENTUM='NOT AVAILABLE',TREND='FAIL')],T+timedelta(minutes=10,seconds=5))
  self.assertEqual(self.b.get(p['id'])['state'],'OPEN')
 def test_entry_bucket_and_older_checks_are_ignored(self):
  p=self.pos();self.b.selection_checks([check(bucket=T,STRUCTURE='FAIL')],T+timedelta(seconds=5))
  self.assertEqual(self.b.get(p['id'])['state'],'OPEN')
 def test_other_source_runner_cannot_exit_position(self):
  p=self.pos();self.b.selection_checks([check(source='native_v1_shadow',STRUCTURE='FAIL')],T+timedelta(minutes=5,seconds=5))
  self.assertEqual(self.b.get(p['id'])['state'],'OPEN')
 def test_delivery_uses_daily_gate_not_intraday_rules(self):
  p=self.pos('delivery_long');self.b.selection_checks([check(STRUCTURE='FAIL')],T+timedelta(minutes=5,seconds=5))
  self.assertEqual(self.b.get(p['id'])['state'],'OPEN')
 def test_short_side_checked_with_its_own_side(self):
  self.b.boundary([candidate(side='short')],T);self.b.observe_quote(q(),T+timedelta(seconds=1))
  p=next(p for p in self.b.positions() if p['method']=='score');self.b.selection_checks([check(side='long',STRUCTURE='FAIL')],T+timedelta(minutes=5,seconds=5))
  self.assertEqual(self.b.get(p['id'])['state'],'OPEN')
  self.b.selection_checks([check(side='short',STRUCTURE='FAIL')],T+timedelta(minutes=5,seconds=6))
  self.assertEqual(self.b.get(p['id'])['exit_reason'],'SELECTION_RULES_FAILED')
 def test_exit_fills_only_at_later_trade(self):
  p=self.pos();d=T+timedelta(minutes=5,seconds=5);self.b.selection_checks([check(STRUCTURE='FAIL')],d)
  self.b.observe_quote(q(price=100.5,t=d-timedelta(seconds=1)),d);self.assertEqual(self.b.get(p['id'])['state'],'EXIT_PENDING')
  self.b.observe_quote(q(price=100.5,t=d+timedelta(seconds=1)),d+timedelta(seconds=1));self.assertEqual(self.b.get(p['id'])['state'],'EXITED')
 def test_entry_verdict_still_requires_participation(self):
  c=candidate();c['assessment']['groups']['PARTICIPATION']='FAIL';self.b.boundary([c],T);self.assertFalse(self.b.reservations())
 def test_rule_verdict_contract(self):
  cfg=load_policy();a=check()['assessment']
  self.assertEqual(rule_verdict(a,cfg,holding=True)[0],'PASS');self.assertEqual(rule_verdict(a,cfg)[0],'FAIL')
  self.assertEqual(rule_verdict({},cfg)[0],'UNKNOWN')

class ReviewFixes(CoreFixture):
 def test_m1_one_bad_position_does_not_stop_other_deadlines(self):
  ps=self.admit();bad=next(p for p in ps if p['arm']=='intraday_long')
  with self.b.lock,self.b.db:
   raw=json.loads(self.b.db.execute('SELECT payload FROM core_positions WHERE id=?',(bad['id'],)).fetchone()[0]);del raw['entry_time']
   self.b.db.execute('UPDATE core_positions SET payload=? WHERE id=?',(json.dumps(raw),bad['id']))
  t2=T+timedelta(minutes=5);self.b.boundary([candidate('BBB',side='short',now=t2)],t2);self.b.observe_quote(q('BBB',t=t2+timedelta(seconds=1)),t2+timedelta(seconds=1))
  short=next(p for p in self.b.positions() if p['arm']=='intraday_short' and p['method']=='score')
  for i in range(3):self.b.tick(T.replace(hour=14,minute=57,second=i))
  self.assertEqual(self.b.get(short['id'])['state'],'EXIT_PENDING')
  alarms=self.b.events('DATA_ALARM');self.assertEqual(len([a for a in alarms if a['id']==bad['id']]),1);self.assertIn(bad['id'],self.b.alarms)
 def test_m1_worker_log_is_rate_limited(self):
  desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[])
  stop=threading.Event();core=CoreRuntime(desk,Path(self.tmp.name)/'w.sqlite3',stop,start=False)
  try:
   calls=[0]
   def boom(n):
    calls[0]+=1
    if calls[0]>=40:stop.set()
    raise KeyError('x')
   with mock.patch.object(core.book,'tick',side_effect=boom),mock.patch.object(core.stop,'wait'),self.assertLogs('qtn.core',level='ERROR') as logs:core.run()
   self.assertEqual(len(logs.records),1);self.assertGreaterEqual(core.worker_errors,39);self.assertIn('KeyError',core.error)
  finally:stop.set();core.close()
 def test_m2_late_boundary_is_recorded_once_and_reported(self):
  self.b.boundary([candidate()],T+timedelta(seconds=121));self.b.boundary([candidate()],T+timedelta(seconds=150))
  ev=self.b.events('BOUNDARY_SKIPPED');self.assertEqual(len(ev),1);self.assertAlmostEqual(ev[0]['lag_s'],121)
  self.assertFalse(self.b.reservations());self.assertEqual(self.b.research(T)['boundaries_skipped'],1)
 def test_l2_blocked_high_score_copy_does_not_hide_eligible_copy(self):
  hi=candidate(score=100);hi['credit_groups']=['one'];hi['source_rules']=[{'id':'shadow','hash':'s'}]
  lo=candidate(score=60)
  self.b.boundary([hi,lo],T);c=self.b.candidates()[0];self.assertTrue(c['eligible']);self.assertEqual(c['score'],60)
  self.assertEqual({s['id'] for s in c['source_rules']},{'native_v1','shadow'});self.assertEqual(c['source_rules'][0]['id'],'native_v1')

class RuntimeFixes(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.stop=threading.Event()
  rs=json.loads((Path(__file__).resolve().parents[1]/'rules/native_v1_main.json').read_text())
  self.runner=SimpleNamespace(rs=rs,name='native_v1',version='v',hash='h1',fallback_qty=100,core_rule_checks=[])
  self.desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[self.runner],snapshots={})
 def tearDown(self):self.stop.set();self.tmp.cleanup()
 def make(self,**kw):return CoreRuntime(self.desk,Path(self.tmp.name)/'core.sqlite3',self.stop,start=False,**kw)
 def test_m3_source_rule_or_main_code_change_keeps_account_identity(self):
  a=self.make();h=a.book.hash;a.close()
  self.runner.hash='h2'
  with mock.patch('qtn.core_runtime.SOURCE_MODULES',('engine.py','session.py')):b=self.make()
  try:
   self.assertEqual(b.book.hash,h);ev=b.book.events('SOURCE_VERSIONS');self.assertEqual(len(ev),2)
   self.assertEqual({e['source_rule_versions'][0]['hash'] for e in ev},{'h1','h2'})
  finally:b.close()
 def test_selection_checks_flow_even_when_entries_disabled(self):
  core=self.make(entries_enabled=False)
  try:
   from qtn.engine import iso as engine_iso
   B=T+timedelta(minutes=5);self.runner.core_rule_checks=[dict({k:v for k,v in check(bucket=B).items() if k!='source_id'},bucket=engine_iso(B))]
   core.offer_boundary([(self.runner,[])],B,True);ev=core.events.get_nowait()
   self.assertEqual(ev[0],'boundary');self.assertEqual(ev[1],[]);self.assertEqual(ev[3][0]['source_id'],'native_v1')
   with mock.patch.object(core.book,'selection_checks') as sc:core.process(ev,B+timedelta(seconds=30));sc.assert_called_once()
  finally:core.close()
 def test_news_lookup_failure_is_unknown_not_an_error(self):
  core=self.make()
  try:
   core.news_lookup=mock.Mock(side_effect=RuntimeError('db'))
   self.assertTrue(core._news(['AAA'],T)['_status'].startswith('UNKNOWN'))
   core.news_lookup=lambda syms,now:{'flags':{'AAA':{'headline':'h','source':'s','received_at':T.isoformat(),'count':1}}}
   n=core._news(['AAA','BBB'],T);self.assertTrue(n['AAA']['has_update']);self.assertEqual(n['AAA']['sentiment'],'UNKNOWN');self.assertNotIn('BBB',n)
  finally:core.close()

class EngineHooks(unittest.TestCase):
 def runner(self):
  from tests.test_engine import MAIN,D
  from qtn.engine import StrategyRunner
  from qtn.ledger import Ledger
  from qtn.registry import known_fields
  self.led=Ledger(':memory:');r=StrategyRunner(MAIN,self.led,D,100,known_fields());r.core_observer_enabled=True;return r
 def tearDown(self):
  if hasattr(self,'led'):self.led.db.close()
 def test_held_symbol_rechecked_without_being_a_candidate(self):
  from tests.test_engine import long_snap,quote,at
  r=self.runner();r.core_held_pairs=frozenset({('AAA','long')});B=at(10,5)
  rows=r.evaluate_bucket('AAA','NSE_EQ|A',B,long_snap(ltp=100.0),quote(100,B),True,B)
  self.assertEqual(rows,[]);self.assertEqual(len(r.core_rule_checks),1)
  ck=r.core_rule_checks[0];self.assertEqual(ck['side'],'long');self.assertEqual(ck['assessment']['groups']['STRUCTURE'],'FAIL')
  self.assertEqual(r.calls,{});self.assertEqual(r.candidates,[])
 def test_l1_observer_failure_does_not_break_main_evaluation(self):
  from tests.test_engine import long_snap,inject,quote,at
  r=self.runner();B=at(10,0);inject(r,'AAA',B,('BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'))
  with mock.patch.object(r,'_observe_core_qualification',side_effect=KeyError('boom')):
   rows=r.evaluate_bucket('AAA','NSE_EQ|A',B,long_snap(),quote(105,B+timedelta(seconds=3)),True,B+timedelta(seconds=4))
  self.assertEqual(len(r.finalize_boundary(B,'x')),1);self.assertIn('boom',r.core_observer_error);self.assertTrue(rows)
 def test_rule_check_failure_does_not_break_main_evaluation(self):
  from tests.test_engine import long_snap,quote,at
  r=self.runner();r.core_held_pairs=frozenset({('AAA','long')});B=at(10,5)
  with mock.patch.object(r,'_core_rule_check',side_effect=ValueError('bad')):
   r.evaluate_bucket('AAA','NSE_EQ|A',B,long_snap(),quote(105,B),True,B)
  self.assertIn('bad',r.core_observer_error)

if __name__=='__main__':unittest.main()
