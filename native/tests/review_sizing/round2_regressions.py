"""Review 58fb9f7 / 4e05403. Temporary books only; no app, network or operational ledger."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
ROOT=next(p for p in Path(__file__).resolve().parents if (p/'quanttrade_next').is_dir())
NATIVE=ROOT/'qtn_worktrees/paper-max-liquidity-fix-20261119'
CHARTINK=ROOT/'ck_worktrees/paper-max-liquidity-fix-20261119'
sys.path.insert(0,str(NATIVE));sys.path.insert(0,str(CHARTINK))


class ReviewRound2(unittest.TestCase):
    def test_S1_chartink_reserved_entry_still_obeys_last_entry_cutoff(self):
        import alert_first_strategy as af
        import paper_reservation as pr
        import test_paper_quantity as f
        cfg=copy.deepcopy(f.f.LIVE);cfg['long']['last_new_call_ist']='10:31'
        _,db,w=f.ChartinkSizing().setup_case()
        first=af.run(db,w,f.NOW.isoformat(),'16th Oct, 10:30am',cfg,f.NOW,paper_sizer=f.POLICY)[0]
        self.assertEqual(first,[])
        decided=f.NOW+f.timedelta(seconds=5)
        pr.size_pending(db,f.sizer_for(1234,decided),clock=lambda:decided)
        calls=af.run(db,w,f.LATER.isoformat(),'16th Oct, 10:31am',cfg,f.LATER,paper_sizer=f.POLICY)[0]
        self.assertEqual(len(calls),0,'a sizing reservation must not bypass the configured last-new-call cutoff')

    def new_book(self, directory):
        from tests.test_mast_weekly import mc,CFG,st_rows,ist
        book=mc.MastWeeklyBook(str(Path(directory)/'book.sqlite3'),CFG,'TEST')
        book.ingest_completed('ABC',st_rows([mc.BEAR,mc.BEAR,mc.NEUTRAL,mc.NEUTRAL,mc.BULL]),ist('2026-10-10T10:00:00'))
        return book

    def test_S2_mast_keeps_frozen_size_until_later_quote_in_next_cycle(self):
        from qtn import mast_sized as ms,paper_quantity as pq
        from tests.test_mast_weekly import ist,quote
        from tests.test_paper_quantity import row
        with tempfile.TemporaryDirectory() as tmp:
            b=self.new_book(tmp)
            try:
                for stamp,trade in [('09:15:20','09:15:05'),('09:15:35','09:15:21')]:
                    now=ist('2026-10-12T'+stamp)
                    qt=quote(101.,'2026-10-12T'+trade+'+05:30')
                    def sizes(syms,t):
                        return lambda s,h,n:pq.decision(dict(row(),as_of=n.isoformat()),h,n)
                    ms.run_sized(b,{'ABC'},lambda syms:{'ABC':qt},lambda:now,sizes,'identity')
                self.assertEqual(len(b.positions()),1,
                                 '09:15:21 is after the first decision (09:15:20) and inside its fill window')
                self.assertEqual(b.positions()[0]['paper_quantity']['decision_at'],ist('2026-10-12T09:15:20').isoformat())
            finally:b.db.close()

    def test_S3_mast_cannot_publish_sized_fill_without_sizing_evidence(self):
        from qtn import mast_sized as ms,paper_quantity as pq
        from tests.test_mast_weekly import ist,quote
        from tests.test_paper_quantity import row
        with tempfile.TemporaryDirectory() as tmp:
            b=self.new_book(tmp)
            try:
                sig=b.signals('PENDING')[0];now=ist('2026-10-12T09:15:20')
                d=pq.decision(dict(row(),as_of=now.isoformat()),'delivery',now)
                original=b._save
                def fail_audit(p,t):
                    if 'paper_quantity' in p:raise OSError('simulated sizing-evidence save failure')
                    return original(p,t)
                try:
                    with patch.object(b,'_save',side_effect=fail_audit):
                        ms.enter(b,'ABC',quote(101.,'2026-10-12T09:15:21+05:30'),ist('2026-10-12T09:15:22'),sig,d,'identity')
                except OSError:pass
                import sqlite3,json
                with sqlite3.connect(str(Path(tmp)/'book.sqlite3')) as reader:
                    durable=[json.loads(r[0]) for r in reader.execute('SELECT payload_json FROM positions')]
                self.assertTrue(durable,'this reproduction must exercise an actually committed fill')
                for p in durable:
                    self.assertIn('paper_quantity',p,'filled position was committed before its required evidence')
                    self.assertIn('paper_quantity_identity',p)
            finally:b.db.close()


if __name__=='__main__':unittest.main()
