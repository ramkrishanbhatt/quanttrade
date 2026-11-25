"""Modelled liquidity capacity (display/report only): units, lineage, no lookahead, missing data, no mutation."""
import copy,unittest
from datetime import date,timedelta
from qtn.core_capacity import capacity,annotate,adv,POLICY
from qtn.core_runtime import CORE_MODULES

def pos(arm='intraday_long',v5=200000,qty=100,price=250.0,session='2026-11-17',**kw):
 p={'account':'h:score:'+arm,'arm':arm,'entry_price':price,'quantity':qty,'entry_session':session,'instrument_key':'K','entry_snapshot':{'m5_vol_sma20':v5,'m5_vol':9_000_000}}
 p.update(kw);return p
def daily(n=25,vol=1_000_000,last=date(2026,11,16)):
 return [{'date':last-timedelta(days=i),'volume':vol,'close':1} for i in range(n)]

class Capacity(unittest.TestCase):
 def test_intraday_is_five_percent_of_average_completed_5m_volume_not_the_blast_bar(self):
  c=capacity(pos());self.assertEqual((c['status'],c['quantity']),('ESTIMATE',10000))
  self.assertEqual(c['notional'],2_500_000.0);self.assertEqual(c['multiple_of_benchmark'],100.0);self.assertFalse(c['filled'])
  self.assertIn('NOT AFFORDABILITY OR FILL GUARANTEE',c['label'])
 def test_missing_volume_is_unknown_not_benchmark(self):
  c=capacity(pos(v5=None));self.assertEqual(c['status'],'UNKNOWN');self.assertNotIn('quantity',c)
 def test_delivery_bound_by_adv20_of_prior_completed_days(self):
  c=capacity(pos('delivery_long',v5=2_000_000),daily(vol=1_000_000))
  self.assertEqual(c['quantity'],50000);self.assertIn('ADV20',c['binding'])
 def test_delivery_never_uses_entry_day_or_later_volume(self):
  rows=daily(25,1_000_000)+[{'date':date(2026,11,17),'volume':10**12},{'date':date(2026,11,18),'volume':10**12}]
  a,n=adv(rows,date(2026,11,17));self.assertEqual((a,n),(1_000_000,20))
 def test_delivery_without_20_completed_sessions_is_unknown(self):
  c=capacity(pos('delivery_long'),daily(5));self.assertEqual(c['status'],'UNKNOWN');self.assertIn('fewer than 20',c['reason'])
 def test_delivery_intraday_side_can_bind(self):
  c=capacity(pos('delivery_long',v5=1000),daily());self.assertEqual(c['quantity'],50);self.assertIn('5m',c['binding'])
 def test_below_one_lot_is_unknown(self):
  self.assertEqual(capacity(pos(v5=10))['status'],'UNKNOWN')
 def test_whole_shares(self):
  self.assertIsInstance(capacity(pos(v5=123457))['quantity'],int)
 def test_annotate_never_mutates_quantity_and_skips_candidates(self):
  v={'active':[pos()],'history':[{'symbol':'CAND','state':'EXPIRED'}]};before=copy.deepcopy(v)
  annotate(v,{'K':daily()})
  self.assertEqual(v['active'][0]['quantity'],100);self.assertNotIn('capacity',v['history'][0]);self.assertEqual(v['capacity_policy']['id'],'CAPACITY_V1')
  self.assertEqual({k:x for k,x in v['active'][0].items() if k!='capacity'},before['active'][0])
 def test_bad_record_does_not_break_view(self):
  v={'active':[{'account':'a','entry_price':1,'entry_snapshot':'garbage'}]};annotate(v,{})
  self.assertEqual(v['active'][0]['capacity']['status'],'UNKNOWN')
 def test_outside_baseline_identity(self):
  self.assertNotIn('core_capacity.py',CORE_MODULES);self.assertEqual(POLICY['participation'],0.05)

if __name__=='__main__':unittest.main()
