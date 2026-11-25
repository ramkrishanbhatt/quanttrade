"""Read-only full-fresh adapter (qtn/core_fresh.py) and entry-quality carry (qtn/gems.py). Display only."""
import json,tempfile,threading,unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from qtn.core_runtime import CoreRuntime
from qtn.core_fresh import full_fresh,page,snapshot,cached,admission_preview,PAGE_MAX
import qtn.core_fresh as core_fresh
from tests.test_core_paper import candidate,q,T

def cands():
 cs=[candidate('L%02d'%i,score=60+i*3) for i in range(8)]+[candidate('S%02d'%i,score=70+i,side='short') for i in range(6)]
 # quality ties on groups and score: the deterministic identity decides
 cs+= [candidate('TIEA',score=81),candidate('TIEB',score=81)]
 # fewer optional groups passed ranks lower whatever the score
 weak=candidate('WEAK',score=99);weak['assessment']=dict(weak['assessment'],groups={**weak['assessment']['groups'],'TREND':'FAIL'});cs.append(weak)
 return cs

class FullFresh(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.stop=threading.Event()
  rs=json.loads((Path(__file__).resolve().parents[1]/'rules/native_v1_main.json').read_text())
  self.desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[SimpleNamespace(rs=rs)])
  self.core=CoreRuntime(self.desk,Path(self.tmp.name)/'core.sqlite3',self.stop,start=False)
  self.core.book.boundary(cands(),T)
 def tearDown(self):self.stop.set();self.core.close();self.tmp.cleanup()
 def snapshot(self):
  with self.core.book.db as db:
   return [tuple(db.execute('select count(*) from '+t).fetchone()) for t in ('core_positions','core_events','core_batches')],json.dumps(self.core.book.reservations(),default=str)
 def test_top5_equals_view_and_totals_equal_display_coverage(self):
  n=T+timedelta(seconds=2);v=self.core.view(n);f=full_fresh(self.core,n)
  norm=lambda r:json.loads(json.dumps(r,default=str,sort_keys=True))
  for side in ('long','short'):
   for a,b in zip(v['fresh'][side],f['fresh'][side][:5]):
    self.assertEqual(norm(b),norm(a),'whole-row semantic parity (policy metadata, quality, sizing, quote) for '+a['lifecycle_id'])
    self.assertEqual(b['not_used'],['target1','target2'])
  for side in ('long','short'):
   self.assertGreater(f['totals'][side],5,side)
   self.assertEqual(f['totals'][side],v['display_coverage']['fresh_%s_total'%side])
   self.assertEqual([r['lifecycle_id'] for r in f['fresh'][side][:5]],[r['lifecycle_id'] for r in v['fresh'][side]])
   self.assertEqual([r['rank'] for r in f['fresh'][side]],list(range(1,f['totals'][side]+1)))
 def test_ranking_follows_frozen_contract_with_deterministic_ties(self):
  f=full_fresh(self.core,T+timedelta(seconds=2));ids=[r['symbol'] for r in f['fresh']['long']]
  self.assertLess(ids.index('TIEA'),ids.index('TIEB'))
  self.assertGreater(ids.index('WEAK'),ids.index('L00'),'fewer groups passed must rank below every full-group candidate, whatever the score')
  self.assertEqual(ids,[r['symbol'] for r in full_fresh(self.core,T+timedelta(seconds=2))['fresh']['long']])
 def test_adapter_and_paging_are_read_only(self):
  before=self.snapshot();n=T+timedelta(seconds=2)
  for off in range(0,20,5):page(full_fresh(self.core,n),'long',off,5)
  self.assertEqual(before,self.snapshot())
 def test_paging_slices_without_reranking(self):
  f=full_fresh(self.core,T+timedelta(seconds=2));all_ids=[r['lifecycle_id'] for r in f['fresh']['long']]
  got=[];off=0
  while off<len(all_ids):
   p=page(f,'long',off,5);self.assertEqual(p['total'],len(all_ids));got+=[r['lifecycle_id'] for r in p['rows']];off+=5
  self.assertEqual(got,all_ids)
  self.assertEqual(page(f,'long',0,10**6)['limit'],100)
 def test_engine_error_hides_all_fresh_in_both(self):
  self.core.error='fixture failure';n=T+timedelta(seconds=2)
  self.assertEqual(full_fresh(self.core,n)['totals'],{'long':0,'short':0})
  self.assertEqual(self.core.view(n)['display_coverage']['fresh_long_total'],0)
 def test_held_symbol_is_not_fresh_in_either(self):
  top=full_fresh(self.core,T+timedelta(seconds=1))['fresh']['long'][0]['symbol']
  self.core.process(('quote',dict(q(top),key='NSE_EQ|'+top)),T+timedelta(seconds=1))
  n=T+timedelta(seconds=2);self.assertTrue(any(p['symbol']==top for p in self.core.book.positions()))
  f=full_fresh(self.core,n);v=self.core.view(n)
  self.assertNotIn(top,[r['symbol'] for r in f['fresh']['long']])
  self.assertEqual(f['totals']['long'],v['display_coverage']['fresh_long_total'])
 def test_positions_carry_entry_quality_not_a_rescore(self):
  top=full_fresh(self.core,T+timedelta(seconds=1))['fresh']['long'][0]
  self.core.process(('quote',dict(q(top['symbol']),key='NSE_EQ|'+top['symbol'])),T+timedelta(seconds=1))
  v=self.core.view(T+timedelta(seconds=2));held=[r for r in v['active']+v['protection'] if r['symbol']==top['symbol']]
  self.assertTrue(held)
  for r in held:
   qa=r['quality'];self.assertEqual(qa['basis'],'ENTRY');self.assertEqual(qa['score'],top['quality']['score'])
   self.assertEqual(qa['groups_passed'],top['quality']['groups_passed']);self.assertEqual(qa['credit_groups'],2)
   self.assertIn('uncalibrated',qa['score_label']);self.assertIs(qa['news_update'],False,'no news flag in this fixture: never shown as an update')
  self.assertEqual(top['quality']['basis'],'CURRENT')

class CoherentPaging(unittest.TestCase):
 """More than one bounded page per side; pages of one immutable snapshot; expiry refuses instead of mixing."""
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.stop=threading.Event()
  rs=json.loads((Path(__file__).resolve().parents[1]/'rules/native_v1_main.json').read_text())
  self.desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[SimpleNamespace(rs=rs)])
  self.core=CoreRuntime(self.desk,Path(self.tmp.name)/'core.sqlite3',self.stop,start=False)
  self.core.book.boundary([candidate('P%03d'%i,score=50+(i%40)) for i in range(160)]+[candidate('Q%03d'%i,score=60,side='short') for i in range(101)],T)
  core_fresh._SNAP.clear()
 def tearDown(self):self.stop.set();self.core.close();self.tmp.cleanup();core_fresh._SNAP.clear()
 def walk(self,side,want,clock=None):
  first=snapshot(self.core,T+timedelta(seconds=2));got=[];off=0;sid=first['snapshot']
  while off<min(want,first['totals'][side]):
   pl=cached(sid);self.assertIsNotNone(pl);pg=page(pl,side,off,min(PAGE_MAX,want-off))
   self.assertEqual(pg['snapshot'],sid);self.assertEqual(pg['offset'],off);self.assertLessEqual(len(pg['rows']),PAGE_MAX)
   self.assertEqual([r['rank'] for r in pg['rows']],list(range(off+1,off+1+len(pg['rows']))))
   got+=pg['rows'];off+=len(pg['rows'])
  return first,got
 def test_101_and_150_plus_are_reachable_completely_without_duplicates(self):
  for side,want in (('short',101),('long',150),('long',10**4)):
   first,got=self.walk(side,want);ids=[r['lifecycle_id'] for r in got]
   self.assertEqual(len(ids),len(set(ids)),'no duplicates');self.assertEqual(len(ids),min(want,first['totals'][side]))
   self.assertEqual(ids,[r['lifecycle_id'] for r in first['fresh'][side]][:len(ids)],'complete, in ranked order, nothing skipped')
  self.assertEqual(first['totals']['long'],160)
 def test_snapshot_is_immutable_while_book_changes(self):
  first=snapshot(self.core,T+timedelta(seconds=2));before=[r['lifecycle_id'] for r in first['fresh']['long']]
  top=before[0].split(':')[2];self.core.process(('quote',dict(q(top),key='NSE_EQ|'+top)),T+timedelta(seconds=1))
  self.assertEqual([r['lifecycle_id'] for r in page(cached(first['snapshot']),'long',0,100)['rows']],before[:100])
  newer=snapshot(self.core,T+timedelta(seconds=3));self.assertNotEqual(newer['snapshot'],first['snapshot'])
  self.assertNotIn(before[0],[r['lifecycle_id'] for r in newer['fresh']['long']],'held now: only the NEW snapshot reflects it')
 def test_expired_or_evicted_snapshot_is_refused_not_recomputed(self):
  t=[1000.0];clk=lambda:t[0]
  first=snapshot(self.core,T+timedelta(seconds=2),clock=clk);self.assertIsNotNone(cached(first['snapshot'],clock=clk))
  t[0]+=core_fresh.SNAPSHOT_TTL_S+1;self.assertIsNone(cached(first['snapshot'],clock=clk))
  self.assertIsNone(cached('not-a-snapshot'))
  for k in range(core_fresh.SNAPSHOT_KEEP+2):snapshot(self.core,T+timedelta(seconds=2+k))
  self.assertLessEqual(len(core_fresh._SNAP),core_fresh.SNAPSHOT_KEEP)
 def test_page_limit_is_bounded(self):
  pl=snapshot(self.core,T+timedelta(seconds=2))
  self.assertEqual(len(page(pl,'long',0,10**6)['rows']),PAGE_MAX);self.assertEqual(len(page(pl,'long',150,100)['rows']),10)
  self.assertEqual(page(pl,'long',10**6,5)['rows'],[])

class AdmissionPreview(unittest.TestCase):
 """Read-only labels mirror the score-account guards; nothing is written."""
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.stop=threading.Event()
  rs=json.loads((Path(__file__).resolve().parents[1]/'rules/native_v1_main.json').read_text())
  self.desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[SimpleNamespace(rs=rs)])
  self.core=CoreRuntime(self.desk,Path(self.tmp.name)/'core.sqlite3',self.stop,start=False)
 def tearDown(self):self.stop.set();self.core.close();self.tmp.cleanup()
 def test_stopped_out_setup_is_labelled_episode_traded_and_cooldown(self):
  b=self.core.book;c=candidate('AAA');b.boundary([c],T);self.core.process(('quote',dict(q('AAA'),key='NSE_EQ|AAA')),T+timedelta(seconds=1))
  p=[x for x in b.positions(active=True) if x['method']=='score' and x['arm']=='intraday_long'][0]
  t2=T+timedelta(seconds=40);qq=dict(q('AAA',price=p['initial_stop']*.999,t=t2));b.observe_quote(qq,t2)
  qq=dict(q('AAA',price=p['initial_stop']*.999,t=t2+timedelta(seconds=1)));b.observe_quote(qq,t2+timedelta(seconds=1))
  self.assertTrue(any(x['state']=='EXITED' for x in b.positions()))
  n=T+timedelta(seconds=60);row={'lifecycle_id':p['candidate_id'],'symbol':'AAA','side':'long','daily':{'status':'BULL'}}
  with b.db as db:before=db.execute('select count(*) from core_events').fetchone()
  admission_preview(self.core,[row],n);il=row['admission']['arms']['intraday_long']
  self.assertEqual(il['status'],'BLOCKED');self.assertIn('this setup episode was already traded in this account',il['reasons'])
  self.assertTrue(any(r.startswith('cooldown after exit until ') for r in il['reasons']))
  self.assertNotIn('intraday_short',row['admission']['arms'])
  self.assertIn('not an entry',row['admission']['basis'])
  with b.db as db:self.assertEqual(before,db.execute('select count(*) from core_events').fetchone(),'read-only')
  late=dict(row);admission_preview(self.core,[late],T+timedelta(seconds=41+900));il=late['admission']['arms']['intraday_long']
  self.assertFalse(any(r.startswith('cooldown') for r in il['reasons']),'cooldown label ends with the policy cooldown')
 def test_account_full_and_daily_gate(self):
  b=self.core.book;b.boundary([candidate('AAA')],T);self.core.process(('quote',dict(q('AAA'),key='NSE_EQ|AAA')),T+timedelta(seconds=1))
  for k,sym in enumerate(['BBB','CCC'],1):
   t=T+timedelta(minutes=2*k);b.boundary([candidate(sym,now=t)],t);self.core.process(('quote',dict(q(sym,t=t+timedelta(seconds=1)),key='NSE_EQ|'+sym)),t+timedelta(seconds=1))
  n=T+timedelta(minutes=5);row={'lifecycle_id':'x','symbol':'ZZZ','side':'long','daily':{'status':'UNKNOWN'}}
  admission_preview(self.core,[row],n);arms=row['admission']['arms']
  self.assertTrue(any(r.startswith('account full (3/3') for r in arms['intraday_long']['reasons']),arms)
  self.assertIn('daily gate not BULL',arms['delivery_long']['reasons'])

class QualityUnit(unittest.TestCase):
 def test_missing_fields_stay_none(self):
  from qtn.gems import quality
  qa=quality({'score':float('nan')},None,'ENTRY')
  self.assertEqual((qa['groups_passed'],qa['credit_groups'],qa['score'],qa['news_update'],qa['first_qualified_at']),(None,None,None,None,None))
  self.assertFalse(quality({'news_update':False},None,'CURRENT')['news_update'])
  self.assertEqual(quality({'news_update':True,'news':{'has_update':True}},None,'ENTRY')['news_status'],'UPDATE')
  self.assertEqual(quality({'news_update':False,'news':{'has_update':False,'status':'NOT_CHECKED'}},None,'ENTRY')['news_status'],'NOT_CHECKED')
  self.assertIsNone(quality({'news_update':False},None,'ENTRY')['news_status'])
 def test_decision_time_news_flag_reaches_entry_quality(self):
  # Astra news_check.py: Core sets news_update from has_news(c); the display carries it, labelled tie-break only
  import tempfile
  from qtn.core_paper import CoreBook
  from qtn.gems import quality
  with tempfile.TemporaryDirectory() as td:
   b=CoreBook(Path(td)/'x.sqlite3')
   try:
    c=candidate();c['news']={'has_update':True};b.boundary([c],T);stored=b.candidates()[0]
    self.assertIs(stored['news_update'],True);qa=quality({'qualification':stored},None,'ENTRY')
    self.assertIs(qa['news_update'],True);self.assertEqual(qa['news_status'],'UPDATE')
   finally:b.close()
if __name__=='__main__':unittest.main()
