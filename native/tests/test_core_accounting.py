"""Per-account return on entry notional: denominators, signs, fees once, stale -> UNKNOWN, no pooling."""
import unittest
from datetime import datetime,timedelta
from qtn.core_accounting import account_returns
from qtn.core_runtime import CORE_MODULES
from qtn.timeutil import IST
NOW=datetime(2026,11,17,11,0,tzinfo=IST)
def p(acct,state,price=100,qty=100,side='long',**kw):
 d={'id':acct+str(len(kw))+state+str(price),'account':acct,'state':state,'entry_price':price,'quantity':qty,'side':side,'quote_time':(NOW-timedelta(seconds=5)).isoformat()}
 d.update(kw);return d
class Returns(unittest.TestCase):
 def test_formulas_and_denominators(self):
  r=account_returns([p('A','EXITED',booked_pl=200,booked_net_pl=150),p('A','EXITED',price=200,booked_pl=-100,booked_net_pl=-160),
                     p('A','OPEN',unrealised_pl=300,estimated_fees=50)],NOW,60)['A']
  self.assertEqual((r['closed_net'],r['closed_notional']),(-10.0,30000.0));self.assertAlmostEqual(r['realised_net_pct'],-10/30000*100,4)
  self.assertEqual(r['open_net'],250);self.assertAlmostEqual(r['unrealised_net_pct'],2.5)
  self.assertAlmostEqual(r['combined_net_pct'],round(100*240/40000,4));self.assertAlmostEqual(r['combined_gross_pct'],round(100*400/40000,4))
 def test_short_uses_positive_notional(self):
  r=account_returns([p('S','EXITED',side='short',booked_pl=-50,booked_net_pl=-80)],NOW,60)['S']
  self.assertEqual(r['closed_notional'],10000.0);self.assertAlmostEqual(r['realised_net_pct'],-0.8)
 def test_exit_pending_is_exposed(self):
  r=account_returns([p('A','EXIT_PENDING',unrealised_pl=-20,estimated_fees=10)],NOW,60)['A']
  self.assertEqual((r['open'],r['open_net']),(1,-30))
 def test_stale_mark_makes_open_and_combined_unknown_with_labelled_subset(self):
  r=account_returns([p('A','OPEN',unrealised_pl=100,estimated_fees=0),p('A','OPEN',price=50,unrealised_pl=999,quote_time=(NOW-timedelta(minutes=5)).isoformat())],NOW,60)['A']
  self.assertIsNone(r['open_net']);self.assertIsNone(r['unrealised_net_pct']);self.assertIsNone(r['combined_net_pct'])
  self.assertEqual(r['priced_subset'],{'positions':1,'of':2,'net':100.0,'net_pct':1.0})
 def test_zero_denominator_is_na_not_zero(self):
  r=account_returns([p('A','OPEN',unrealised_pl=0,estimated_fees=0)],NOW,60)['A']
  self.assertIsNone(r['realised_net_pct']);self.assertEqual(r['unrealised_net_pct'],0.0)
 def test_accounts_never_pooled(self):
  r=account_returns([p('A','EXITED',booked_pl=1,booked_net_pl=1),p('B','EXITED',booked_pl=-1,booked_net_pl=-1)],NOW,60)
  self.assertEqual(set(r),{'A','B'});self.assertEqual((r['A']['closed_net'],r['B']['closed_net']),(1.0,-1.0))
 def test_missing_quote_time_is_unpriced(self):
  d=p('A','OPEN',unrealised_pl=5);d.pop('quote_time');self.assertIsNone(account_returns([d],NOW,60)['A']['open_net'])
 def test_outside_baseline_identity(self):self.assertNotIn('core_accounting.py',CORE_MODULES)
if __name__=='__main__':unittest.main()
