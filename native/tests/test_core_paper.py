"""Core paper account and integration contracts. Temporary fixtures; no broker or operational files."""
import json,sqlite3,tempfile,unittest
from copy import deepcopy
from datetime import datetime,timedelta
from pathlib import Path
from qtn.timeutil import IST
from qtn.core_paper import CoreBook,load_policy,daily_signal
T=datetime(2026,11,17,10,0,tzinfo=IST)
def candidate(sym='AAA',score=90,side='long',now=T):
 return dict(symbol=sym,instrument_key='NSE_EQ|'+sym,side=side,score=score,bucket=now.isoformat(),
  families=['BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'],
  credit_groups=['m1_momentum','m5_volume_breakout'],source_rules=[{'id':'native_v1','hash':'source-v1'}],
  assessment={'groups':{'STRUCTURE':'PASS','PARTICIPATION':'PASS','MOMENTUM':'PASS','RANGE_LOCATION':'PASS','TREND':'PASS'},
   'required_groups':['STRUCTURE','PARTICIPATION'],'optional_groups':['MOMENTUM','RANGE_LOCATION','TREND'],'min_optional':2},
  reference_price=100,initial_stop=99 if side=='long' else 101,target1=102,target2=104,
  volume=100000,source_quantity=100,quantity_source='fallback_100',quote={'symbol':sym,'ltp':100,'ltt':now.isoformat(),'recv':now.isoformat()},
  daily={'status':'BULL','close':110,'sma10':105,'st':100,'session':'2026-11-16','anchor':'2025-01-02','source':'research-test'},entry_snapshot={'m5_vol':100000})
def q(sym='AAA',price=100,t=T+timedelta(seconds=1)):
 return {'symbol':sym,'ltp':price,'ltt':t.isoformat(),'recv':t.isoformat(),'eligibility':'NO_AUCTION'}
class CoreFixture(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'core.sqlite3';self.b=CoreBook(self.path)
 def tearDown(self):self.b.close();self.tmp.cleanup()
 def admit(self,c=None):
  self.b.boundary([c or candidate()],T);self.b.observe_quote(q(),T+timedelta(seconds=1));return self.b.positions(method='score')
class CoreTests(CoreFixture):
 def test_selects_but_never_backdates_entry(self):
  self.b.boundary([candidate()],T)
  self.assertEqual(self.b.positions(),[])
  self.b.observe_quote(q(t=T),T+timedelta(seconds=1));self.assertEqual(self.b.positions(),[])
  self.b.observe_quote(q(),T+timedelta(seconds=1));self.assertTrue(self.b.positions())
 def test_highest_ranked_fresh_candidate_first_and_controls_independent(self):
  self.b.boundary([candidate('LOW',70),candidate('HIGH',95)],T)
  r=self.b.reservations();self.assertTrue(all(x['candidate']['symbol']=='HIGH' for x in r if x['method']=='score'))
  self.assertEqual(len({x['account'] for x in r}),6)
 def test_nonlive_and_stale_never_admit(self):
  self.b.boundary([candidate()],T,live=False);self.assertEqual(self.b.reservations(),[])
  c=candidate();c['quote']['ltt']=(T-timedelta(minutes=3)).isoformat();self.b.boundary([c],T);self.assertEqual(self.b.reservations(),[])
 def test_quantity_is_source_runner_quantity_whole_shares_no_cap(self):
  ps=self.admit();self.assertEqual({p['arm'] for p in ps},{'intraday_long','delivery_long'})
  for p in ps:
   self.assertEqual(p['quantity'],100);self.assertIsInstance(p['quantity'],int);self.assertIn('fallback_100',p['quantity_basis'])
   self.assertGreater(p['reservation'],5000)   # notional is reported; no Rs 5,000 cap (owner decision 16 Nov 2026)
 def test_missing_source_quantity_is_blocked_instead_of_invented(self):
  c=candidate();c['source_quantity']=None;self.b.boundary([c],T);self.assertEqual(self.b.reservations(),[])
  c=candidate();c['source_quantity']=True;self.b.boundary([c],T+timedelta(minutes=5));self.assertEqual(self.b.reservations(),[])
 def test_tick_stop_requests_exit_and_next_quote_freezes_net(self):
  ps=self.admit();later=T+timedelta(seconds=3)
  self.b.observe_quote(q(price=98,t=later),later);self.assertTrue(all(p['state']=='EXIT_PENDING' for p in self.b.positions(method='score')))
  self.b.observe_quote(q(price=97,t=later+timedelta(seconds=1)),later+timedelta(seconds=1))
  closed=self.b.positions(method='score');self.assertTrue(all(p['state']=='EXITED' and p['booked_net_pl']<p['booked_pl'] for p in closed))
  saved=deepcopy(closed);self.b.observe_quote(q(price=110,t=later+timedelta(seconds=2)),later+timedelta(seconds=2));self.assertEqual(self.b.positions(method='score'),saved)
 def test_unknown_holding_never_exits_but_invalid_does(self):
  p=self.admit()[0];self.b.holding(p['id'],'UNKNOWN',T+timedelta(seconds=2),reason='missing bar');self.assertEqual(self.b.get(p['id'])['state'],'OPEN')
  self.b.holding(p['id'],'INVALID',T+timedelta(seconds=3),reason='structure failed');self.assertEqual(self.b.get(p['id'])['state'],'EXIT_PENDING')
 def test_trail_only_tightens_and_is_not_backdated(self):
  p=self.admit()[0];self.b.holding(p['id'],'HEALTHY',T+timedelta(seconds=3),floor=100.5)
  self.b.holding(p['id'],'HEALTHY',T+timedelta(seconds=4),floor=98)
  self.assertEqual(self.b.get(p['id'])['stop'],100.5)
 def test_restart_recovers_reservations_and_positions(self):
  self.b.boundary([candidate()],T);before=self.b.reservations();self.b.close();self.b=CoreBook(self.path)
  self.assertEqual(self.b.reservations(),before);self.b.observe_quote(q(),T+timedelta(seconds=1));self.assertTrue(self.b.positions())
 def test_single_writer_lock(self):
  with self.assertRaises(RuntimeError):CoreBook(self.path)
 def test_clock_deadlines_independent_and_shorts_never_carried(self):
  c=candidate(side='short');self.b.boundary([c],T);self.b.observe_quote(q(),T+timedelta(seconds=1))
  self.assertTrue(all(p['arm']=='intraday_short' for p in self.b.positions()))
  self.b.tick(T.replace(hour=14,minute=57));self.assertTrue(all(p['state']=='EXIT_PENDING' for p in self.b.positions()))
 def test_repeated_bucket_is_idempotent_and_age_never_resets(self):
  self.b.boundary([candidate()],T);n=len(self.b.reservations());self.b.boundary([candidate()],T)
  self.assertEqual(len(self.b.reservations()),n)
  c=candidate(now=T+timedelta(minutes=5));self.b.boundary([c],T+timedelta(minutes=5))
  self.assertEqual(self.b.candidates()[0]['first_qualified_at'],T.isoformat())
 def test_daily_anchor_is_shared_and_insufficient_history_unknown(self):
  self.assertEqual(daily_signal([],T,self.b.policy)['status'],'UNKNOWN')
 def test_config_version_does_not_rewrite_open_policy(self):
  ps=self.admit();old=ps[0]['config_hash'];self.b.close();cfg=load_policy();cfg['version']='NEW_TEST_VERSION';cfg['daily_history_anchor']='2025-01-03';self.b=CoreBook(self.path,cfg)
  self.assertEqual(self.b.get(ps[0]['id'])['config_hash'],old)
 def test_real_mode_refused(self):
  cfg=load_policy();cfg['mode']='LIVE'
  with self.assertRaises(ValueError):CoreBook(Path(self.tmp.name)/'other.sqlite3',cfg)
if __name__=='__main__':unittest.main()

class CoreAdversarial(CoreFixture):
 # Reuse isolated setup/helpers; tests below exercise accounting/failure boundaries, not implementation mirrors.
 def test_atomic_audit_failure_rolls_back_entry_and_keeps_reservation(self):
  from unittest import mock
  self.b.boundary([candidate()],T);before=self.b.reservations()
  with mock.patch.object(self.b,'_event',side_effect=OSError('simulated write failure')):
   with self.assertRaises(OSError):self.b.observe_quote(q(),T+timedelta(seconds=1))
  self.assertEqual(self.b.positions(),[]);self.assertEqual(self.b.reservations(),before)
 def test_expiry_releases_all_reserved_cash(self):
  self.b.boundary([candidate()],T);self.assertTrue(any(a['reserved'] for a in self.b.accounts(T)))
  self.b.tick(T+timedelta(seconds=61));self.assertFalse(self.b.reservations());self.assertTrue(all(a['reserved']==0 for a in self.b.accounts(T)))
 def test_future_and_stale_quote_cannot_fill(self):
  self.b.boundary([candidate()],T)
  self.b.observe_quote(q(t=T+timedelta(seconds=10)),T+timedelta(seconds=1));self.assertFalse(self.b.positions())
  old=q(t=T-timedelta(seconds=120));self.b.observe_quote(old,T);self.assertFalse(self.b.positions())
 def test_high_price_is_not_capped_by_cash(self):
  c=candidate(score=100);c['quote']['ltp']=6000;c['reference_price']=6000;c['initial_stop']=5990
  self.b.boundary([c],T);self.assertTrue(all(r['quantity']==100 for r in self.b.reservations()));self.assertTrue(self.b.reservations())
 def test_low_observed_volume_does_not_shrink_source_quantity(self):
  c=candidate();c['volume']=100;self.b.boundary([c],T);self.b.observe_quote(q(),T+timedelta(seconds=1))
  self.assertTrue(all(p['quantity']==100 for p in self.b.positions()))
 def test_stop_on_wrong_side_blocks_entry(self):
  c=candidate();c['initial_stop']=101;self.b.boundary([c],T);self.assertFalse(self.b.reservations())
 def test_gap_loss_is_not_misrepresented_as_capped_risk(self):
  self.admit();t=T+timedelta(seconds=3);self.b.observe_quote(q(price=90,t=t),t);self.b.observe_quote(q(price=70,t=t+timedelta(seconds=1)),t+timedelta(seconds=1))
  self.assertTrue(all(p['booked_net_pl'] < -3000 for p in self.b.positions()))
  a={x['arm']:x for x in self.b.accounts(t) if x['method']=='score'};self.assertLess(a['intraday_long']['booked_net'],-3000);self.assertNotIn('halt_new_entries',a['intraday_long'])
 def test_original_signal_cannot_reenter_after_exit(self):
  self.admit();t=T+timedelta(seconds=3);self.b.observe_quote(q(price=98,t=t),t);self.b.observe_quote(q(price=98,t=t+timedelta(seconds=1)),t+timedelta(seconds=1))
  c=candidate(now=T+timedelta(minutes=5));self.b.boundary([c],T+timedelta(minutes=5));self.assertFalse(self.b.reservations())
 def test_short_has_full_collateral_and_correct_fee_direction(self):
  c=candidate(side='short');self.b.boundary([c],T);self.b.observe_quote(q(),T+timedelta(seconds=1))
  self.assertTrue(all(p['reservation']>=p['quantity']*p['entry_price'] for p in self.b.positions()))
  t=T+timedelta(seconds=3);self.b.observe_quote(q(price=102,t=t),t);self.b.observe_quote(q(price=103,t=t+timedelta(seconds=1)),t+timedelta(seconds=1))
  self.assertTrue(all(p['fees']['buy_value']==p['quantity']*103 and p['fees']['sell_value']==p['quantity']*100 for p in self.b.positions()))
 def test_overnight_carry_requires_explicit_combined_confirmation(self):
  p=next(p for p in self.admit() if p['arm']=='delivery_long')
  late=T.replace(hour=14,minute=55);self.b.holding(p['id'],'HEALTHY',late,carry_allowed=True)
  self.b.tick(late.replace(hour=15,minute=1));self.assertEqual(self.b.get(p['id'])['state'],'OPEN')
  self.b.tick(late+timedelta(days=1));self.assertEqual(self.b.get(p['id'])['entry_session'],'2026-11-17')
  self.b.holding(p['id'],'INVALID',late+timedelta(days=1),reason='DAILY_TREND_NOT_BULL');self.assertEqual(self.b.get(p['id'])['state'],'EXIT_PENDING')
 def test_unapproved_carry_requests_exit_and_stays_exposed_if_no_price(self):
  p=next(p for p in self.admit() if p['arm']=='delivery_long');self.b.tick(T.replace(hour=15,minute=0));self.assertEqual(self.b.get(p['id'])['state'],'EXIT_PENDING')
  self.assertTrue(any(a['unresolved_notional']>0 for a in self.b.accounts(T.replace(hour=16))))
 def test_same_source_group_cannot_count_twice(self):
  c=candidate();c['credit_groups']=['same','same'];self.b.boundary([c],T);self.assertFalse(self.b.reservations())
 def test_fixed_seed_controls_do_not_depend_on_input_order(self):
  cs=[candidate('AAA'),candidate('BBB'),candidate('CCC')];self.b.boundary(cs,T)
  other=CoreBook(Path(self.tmp.name)/'other.sqlite3')
  try:
   other.boundary(list(reversed(cs)),T)
   self.assertEqual([(r['method'],r['arm'],r['candidate']['symbol']) for r in self.b.reservations()],[(r['method'],r['arm'],r['candidate']['symbol']) for r in other.reservations()])
  finally:other.close()
 def test_daily_anchor_ignores_older_history(self):
  d=datetime(2025,1,2,tzinfo=IST).date();rows=[];i=0
  while d<T.date():
   if d.weekday()<5:
    x=100+i*.1;rows.append({'date':d,'open':x,'high':x+1,'low':x-1,'close':x+.5,'volume':1000});i+=1
   d+=timedelta(days=1)
  a=daily_signal(rows,T,self.b.policy);b=daily_signal([dict(rows[0],date=datetime(2024,12,31).date())]+rows,T,self.b.policy)
  self.assertEqual(a,b);self.assertEqual(a['status'],'BULL');self.assertEqual(a['anchor'],self.b.policy['daily_history_anchor'])
 def test_source_mandatory_unknown_does_not_get_news_override(self):
  c=candidate();c['assessment']['groups']['STRUCTURE']='NOT AVAILABLE';c['news']='very positive';self.b.boundary([c],T);self.assertFalse(self.b.reservations())
