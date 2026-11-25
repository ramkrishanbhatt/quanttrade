"""Review reproductions only. No operational database/network use."""
import json
import unittest
from io import BytesIO
from datetime import timedelta,datetime
from types import SimpleNamespace
from unittest.mock import patch
import alert_first_strategy as af
import test_paper_quantity as fixtures
NOW=fixtures.NOW
from paper_quantity import decision


class Review(unittest.TestCase):
    def test_R1_chartink_entry_cannot_precede_quantity_evidence(self):
        import test_v20_contracts as f
        _,db,w=fixtures.ChartinkSizing().setup_case()
        known=NOW+timedelta(seconds=5)
        def sized(*args):
            r={'as_of':known.isoformat(),'lot_size':1,'stale':False,'horizons':{'intraday':{
                'liquidity_ceiling':1001,'window_minutes':5,'status':'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL'}}}
            return decision(r,'intraday',known)
        calls,*_=af.run(db,w,NOW.isoformat(),'16th Oct, 10:30am',f.LIVE,known,paper_sizer=sized)
        self.assertTrue(calls)
        self.assertGreaterEqual(datetime.fromisoformat(calls[0]['entry_time']),
                                datetime.fromisoformat(calls[0]['paper_quantity']['decision_at']))

    def test_R3_mast_existing_exposure_processed_before_capacity_network(self):
        import mast_weekly_chartink as mast
        order=[]
        book=SimpleNamespace(signals=lambda *args:[{'symbol':'NEW'}],
                             positions=lambda *args:[{'symbol':'OPEN'}],
                             on_quote=lambda symbol,*args,**kwargs:order.append('exit:'+symbol))
        def capacity(*args,**kwargs):
            order.append('capacity-network')
            return lambda *args: {'quantity':None,'reason':'unavailable'}
        quotes={'quotes':{s:{'status':'OK'} for s in ('NEW','OPEN')}}
        with patch.object(mast,'urlopen',return_value=BytesIO(json.dumps(quotes).encode())),\
             patch.object(mast,'captured_quantity',return_value=(None,None)),\
             patch('paper_quantity.remote_for',side_effect=capacity):
            mast.run_quotes({},book,NOW)
        self.assertLess(order.index('exit:OPEN'),order.index('capacity-network'),order)


if __name__=='__main__':unittest.main()
