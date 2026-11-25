"""Core EOD entry-time-slot evidence: descriptive only, IST slots, net and gross, small samples labelled."""
import json,unittest
from datetime import timedelta
from qtn.core_report import time_slot,time_slot_evidence,add_time_slots
from tests.test_core_paper import CoreFixture,candidate,q,T

class Slots(unittest.TestCase):
 def test_slot_edges_in_ist(self):
  self.assertEqual(time_slot(T),'10:00-10:30');self.assertEqual(time_slot(T-timedelta(seconds=1)),'09:30-10:00')
  self.assertEqual(time_slot(T.replace(hour=13,minute=59)),'13:00-14:00');self.assertEqual(time_slot(T.replace(hour=8)),'OUTSIDE')
  self.assertEqual(time_slot(T.astimezone(__import__('datetime').timezone.utc)),'10:00-10:30')
 def test_net_gross_and_small_sample_label(self):
  base={'state':'EXITED','config_hash':'h','method':'score','arm':'intraday_long','side':'long','entry_price':100,'quantity':100,'entry_time':T.isoformat(),'entry_session':'2026-11-17'}
  ps=[dict(base,booked_pl=100,booked_net_pl=80),dict(base,booked_pl=-50,booked_net_pl=-70),dict(base,state='OPEN',booked_pl=0,booked_net_pl=0)]
  r=time_slot_evidence(ps)[0]
  self.assertEqual((r['n'],r['sessions'],r['win_rate_pct']),(2,1,50.0));self.assertAlmostEqual(r['mean_net_return_pct'],0.05);self.assertAlmostEqual(r['mean_gross_return_pct'],0.25)
  self.assertEqual(r['conclusion'],'INSUFFICIENT SAMPLE')
 def test_bad_record_is_skipped_not_fatal(self):
  self.assertEqual(time_slot_evidence([{'state':'EXITED','entry_price':None,'quantity':1}]),[])
 def test_session_filter(self):
  base={'state':'EXITED','config_hash':'h','method':'score','arm':'intraday_long','side':'long','entry_price':100,'quantity':1,'entry_time':T.isoformat(),'booked_pl':1,'booked_net_pl':1}
  ps=[dict(base,entry_session='2026-11-17'),dict(base,entry_session='2026-11-18')]
  self.assertEqual(time_slot_evidence(ps,'2026-11-18')[0]['n'],1);self.assertEqual(time_slot_evidence(ps)[0]['sessions'],2)

class ResearchIntegration(CoreFixture):
 def test_research_reports_slots_and_never_changes_policy(self):
  self.admit();t=T+timedelta(seconds=3);self.b.observe_quote(q(price=98,t=t),t);self.b.observe_quote(q(price=98,t=t+timedelta(seconds=1)),t+timedelta(seconds=1))
  before=json.dumps(self.b.policy,sort_keys=True);r=add_time_slots(self.b.research(T+timedelta(minutes=1)),self.b.positions(),'2026-11-17')
  self.assertTrue(r['time_slots_today']);self.assertEqual({x['slot'] for x in r['time_slots_all']},{'10:00-10:30'})
  self.assertEqual(json.dumps(self.b.policy,sort_keys=True),before);self.assertIn('No slot filter',r['time_slot_note'])
 def test_eod_html_renders_slot_table_escaped(self):
  from qtn.eod import core_section_html
  self.admit();t=T+timedelta(seconds=3);self.b.observe_quote(q(price=98,t=t),t);self.b.observe_quote(q(price=98,t=t+timedelta(seconds=1)),t+timedelta(seconds=1))
  data=add_time_slots(self.b.research(T+timedelta(minutes=1)),self.b.positions(),'2026-11-17');data['time_slot_note']='<b>x</b>'
  h=core_section_html(data)
  self.assertIn('Booked net TODAY',h);self.assertIn('Booked net CUMULATIVE',h)
  self.assertIn('Core entry time slots',h);self.assertIn('10:00-10:30',h);self.assertIn('INSUFFICIENT SAMPLE',h);self.assertIn('&lt;b&gt;x',h)
  self.assertEqual(core_section_html(None),'')

class Identity(unittest.TestCase):
 def test_report_module_is_not_core_account_identity(self):
  from qtn.core_runtime import CORE_MODULES
  self.assertNotIn('core_report.py',CORE_MODULES);self.assertNotIn('eod.py',CORE_MODULES)

if __name__=='__main__':unittest.main()
