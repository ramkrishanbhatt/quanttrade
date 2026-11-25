"""Existing app integration, isolated data and pure live-adapter checks."""
import copy,json,tempfile,threading,unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from qtn.core_runtime import CoreRuntime
from qtn.core_paper import at
from qtn.config import Config
from qtn.app import Runtime
from tests.test_core_paper import candidate,q,T
class RuntimeIntegration(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.stop=threading.Event()
  rs=json.loads((Path(__file__).resolve().parents[1]/'rules/native_v1_main.json').read_text())
  self.desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[SimpleNamespace(rs=rs)])
  self.core=CoreRuntime(self.desk,Path(self.tmp.name)/'core.sqlite3',self.stop,start=False)
 def tearDown(self):self.stop.set();self.core.close();self.tmp.cleanup()
 def test_view_is_real_connected_account_data_not_demo_or_main(self):
  c=candidate();self.core.book.boundary([c],T);self.core.process(('quote',dict(q(),key=c['instrument_key'])),T+timedelta(seconds=1))
  v=self.core.view(T+timedelta(seconds=2));self.assertTrue(v['connected']);self.assertTrue(v['paper_only']);self.assertFalse(v.get('demo',False));self.assertEqual(len(v['accounts']),9)
  self.assertEqual(len(v['active']),2);self.assertTrue(all(x['quantity']==100 for x in v['active']))
 def test_core_failure_is_visible_and_does_not_invent_positions(self):
  self.core.error='fixture failure';v=self.core.view(T);self.assertEqual(v['engine']['error'],'fixture failure');self.assertFalse(v['active'])
 def test_replay_boundary_does_not_admit(self):
  self.core.offer_boundary([],T,live=False);self.assertTrue(self.core.events.empty());self.assertFalse(self.core.book.positions())
 def test_queue_overflow_halts_new_core_entries_and_preserves_exposure(self):
  self.core.events=__import__('queue').Queue(maxsize=1);self.core._offer(('quote',q()));self.core._offer(('quote',q()))
  self.assertEqual(self.core.overflow,1);self.assertIn('paused',self.core.error)
 def test_config_has_paper_only_opt_out(self):
  self.assertTrue(Config({'QTN_CORE_PAPER_ENABLED':'1'}).core_paper_enabled);self.assertFalse(Config({'QTN_CORE_PAPER_ENABLED':'0'}).core_paper_enabled)
 def test_existing_runtime_gets_connected_core_in_separate_fixture_database(self):
  cfg=Config({'QTN_DATA_DIR':self.tmp.name,'QTN_DB':str(Path(self.tmp.name)/'main.sqlite3'),'QTN_PROVIDER':'fixture','QTN_RULES_CHALLENGERS':'','QTN_CORE_PAPER_ENABLED':'1'})
  rt=Runtime(cfg);rt.build_desk([], 'fixture')
  try:
   self.assertIsNotNone(rt.core);self.assertTrue(rt.core.view(T)['connected']);self.assertTrue((Path(self.tmp.name)/'core/core_paper_FIXTURE.sqlite3').exists())
   self.assertFalse(rt.core.book.positions());self.assertTrue(all(r.name!='core_diamond_v1' for r in rt.desk.runners))
  finally:rt.stop.set();rt.core.close();rt.ledger.db.close()
 def test_no_main_snapshot_changes_from_core_account_operations(self):
  source=candidate();before=copy.deepcopy(source);self.core.book.boundary([source],T);self.assertEqual(source,before)
if __name__=='__main__':unittest.main()

class MonitorAndViews(unittest.TestCase):
 def test_disabling_new_entries_cancels_unfilled_reservations_but_keeps_open_positions(self):
  from tests.test_core_paper import CoreBook
  with tempfile.TemporaryDirectory() as td:
   path=Path(td)/'core.sqlite3';b=CoreBook(path);b.boundary([candidate()],T);self.assertTrue(b.reservations());b.close()
   desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[])
   stop=threading.Event();core=CoreRuntime(desk,path,stop,start=False,entries_enabled=False)
   try:self.assertFalse(core.book.reservations());self.assertFalse(core.entries_enabled)
   finally:stop.set();core.close()
 def test_missing_daily_history_never_creates_a_delivery_admission(self):
  from tests.test_core_paper import CoreBook
  with tempfile.TemporaryDirectory() as td:
   b=CoreBook(Path(td)/'b.sqlite3')
   try:
    c=candidate();c['daily']={'status':'UNKNOWN'};b.boundary([c],T)
    self.assertTrue(b.reservations());self.assertTrue(all(r['arm']!='delivery_long' for r in b.reservations()))
   finally:b.close()
 def test_daily_learning_is_descriptive_and_no_rule_is_mutated(self):
  from tests.test_core_paper import CoreBook
  with tempfile.TemporaryDirectory() as td:
   b=CoreBook(Path(td)/'b.sqlite3')
   try:
    before=json.dumps(b.policy,sort_keys=True);r=b.research(T)
    self.assertIn('NEW policy version',r['learning']);self.assertEqual(json.dumps(b.policy,sort_keys=True),before)
   finally:b.close()

class CandidateIndependence(unittest.TestCase):
 def test_main_held_position_does_not_hide_technical_candidate_from_core(self):
  from tests.test_engine import MAIN,D,long_snap,inject,quote,at as engine_at
  from qtn.engine import StrategyRunner
  from qtn.ledger import Ledger
  from qtn.registry import known_fields
  led=Ledger(':memory:');r=StrategyRunner(MAIN,led,D,100,known_fields());r.core_observer_enabled=True
  fam=('BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR');B=engine_at(10,0)
  inject(r,'AAA',B,fam);r.evaluate_bucket('AAA','NSE_EQ|A',B,long_snap(),quote(105,B+timedelta(seconds=3)),True,B+timedelta(seconds=4));self.assertEqual(len(r.finalize_boundary(B,'x')),1)
  B=engine_at(10,5);inject(r,'AAA',B,fam);rows=r.evaluate_bucket('AAA','NSE_EQ|A',B,long_snap(),quote(105,B+timedelta(seconds=3)),True,B+timedelta(seconds=4))
  self.assertIn('POSITION_EXISTS',rows[0][6]);self.assertEqual(r.finalize_boundary(B,'x'),[])
  self.assertEqual(len(r.core_observations),1);self.assertEqual(r.core_observations[0]['call']['symbol'],'AAA')
