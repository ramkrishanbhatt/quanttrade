"""Adversarial sizing review. Reproductions use only in-memory/temporary data."""
import sys
from pathlib import Path
ROOT=next(p for p in Path(__file__).resolve().parents if (p/'qtn').is_dir())
sys.path.insert(0,str(ROOT))
import tempfile
import threading
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from qtn.paper_quantity import decision, ID
from tests.test_paper_quantity import row, NOW


class Review(unittest.TestCase):
    def test_R1_native_entry_cannot_precede_quantity_evidence(self):
        from qtn.engine import StrategyRunner
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        from tests.test_review_p1 import open_long, at
        known=at(10,0,5)
        r=StrategyRunner(MAIN,Ledger(':memory:'),D)
        r.quantity_sizer=lambda *args:decision(dict(row(),as_of=known.isoformat()),'intraday',known)
        _,(p,)=open_long(r)
        from qtn.paper_quantity import moment
        self.assertGreaterEqual(moment(p['entry_time']),moment(p['paper_quantity']['decision_at']),
                                'paper entry must not be dated before quantity evidence was available')

    def test_R2_malformed_capacity_is_unknown_not_exception(self):
        from qtn.paper_quantity import RemoteSizer
        r=RemoteSizer([],NOW,{'id':ID})
        for bad in (None,[],"broken"):
            with self.subTest(bad=bad):
                r.rows={'AAA':dict(row(),horizons={'intraday':bad})}
                self.assertEqual(r('AAA','intraday',NOW)['status'],'UNKNOWN')

    def test_R3_mast_existing_exposure_processed_before_capacity_network(self):
        from qtn import mast_weekly as mast
        order=[]
        book=SimpleNamespace(expire_due=lambda *args:None,signals=lambda *args:[{'symbol':'NEW'}],
                             positions=lambda *args:[{'symbol':'OPEN'}],
                             on_quote=lambda symbol,*args,**kwargs:order.append('exit:'+symbol))
        def capacity(*args,**kwargs):
            order.append('capacity-network')
            return lambda *args: {'quantity':None,'reason':'unavailable'}
        quotes={s:{'status':'OK'} for s in ('NEW','OPEN')}
        with patch.object(mast,'fetch_quotes',return_value=quotes),patch('qtn.paper_quantity.remote_for',side_effect=capacity):
            mast.run_once({},book,clock=lambda:NOW)
        self.assertLess(order.index('exit:OPEN'),order.index('capacity-network'),order)

    def test_R4_sizing_implementation_changes_core_identity(self):
        from qtn.core_runtime import CoreRuntime
        desk=SimpleNamespace(lock=threading.RLock(),session_cal=None,provider='fixture',daily={},bars={},runners=[],
                             paper_quantity_policy={'id':ID,'enabled':True,'effective_from':'2026-11-19'})
        with tempfile.TemporaryDirectory() as tmp:
            hashes=[]
            for revision in ('v1','v2'):
                def fingerprint(paths):return revision if 'paper_quantity.py' in paths else 'unchanged'
                with patch('qtn.core_runtime.files_hash',side_effect=fingerprint):
                    c=CoreRuntime(desk,Path(tmp)/(revision+'.sqlite3'),threading.Event(),start=False)
                hashes.append(c.book.hash);c.close()
            self.assertNotEqual(*hashes,'sizing implementation changes must not silently retain a frozen account identity')


if __name__=='__main__':unittest.main()
