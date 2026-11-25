"""Offline paper exits: horizon separation, observable evidence, persistent pending/frozen exits."""
import tempfile
import unittest
from datetime import datetime,timedelta,date
from pathlib import Path
from qtn.timeutil import IST
from qtn import horizon_protection as H

T=datetime(2026,11,16,10,0,tzinfo=IST)
def daily(day,close=110,ma=100,st=95,**kw):
    end=datetime.combine(day,datetime.min.time(),IST).replace(hour=15,minute=30)
    return dict(symbol='TEST',session=day,end=end,available_at=end+timedelta(seconds=2),close=close,sma10=ma,st=st,
                final=True,source='fixture',adjustment_verified=True,history={'anchor':'2025-01-01','sessions':200,'input_sha256':'fixture'},**kw)
def q(t,price):return dict(symbol='TEST',ltp=price,ltt=t,recv=t+timedelta(milliseconds=100))
class Protection(unittest.TestCase):
 def setUp(self):
    self.d=tempfile.TemporaryDirectory();self.path=Path(self.d.name)/'paper.sqlite3'
    self.b=H.ProtectionBook(self.path,calendar=lambda now:date(2026,11,13))
    self.entry=T-timedelta(days=7)
    self.b.admit('core:test:1','TEST','long','MULTI_DAY',100,5,self.entry,self.entry,initial_stop=90,daily_anchor=date(2025,1,1))
 def tearDown(self):self.d.cleanup()
 def test_daily_failure_pending_never_books_signal_close(self):
    self.b.daily('core:test:1',daily(date(2026,11,13),close=94),T,expected_session=date(2026,11,13))
    p=self.b.get('core:test:1');self.assertEqual(p['state'],'EXIT_PENDING');self.assertIsNone(p.get('exit_price'))
    self.b.quote('core:test:1',q(T-timedelta(seconds=1),94),T+timedelta(seconds=1))
    self.assertEqual(self.b.get('core:test:1')['state'],'EXIT_PENDING')
    self.b.quote('core:test:1',q(T+timedelta(seconds=2),93),T+timedelta(seconds=3))
    self.assertEqual(self.b.get('core:test:1')['exit_price'],93)
 def test_profit_then_daily_failure_exits_winner_without_r_target(self):
    self.b.quote('core:test:1',q(T,125),T+timedelta(seconds=1))
    self.b.daily('core:test:1',daily(date(2026,11,13),close=120,ma=121,st=110),T+timedelta(seconds=2),expected_session=date(2026,11,13))
    self.b.quote('core:test:1',q(T+timedelta(seconds=3),119),T+timedelta(seconds=4))
    self.assertEqual(self.b.get('core:test:1')['booked_pnl_gross'],95)
 def test_intact_daily_trend_ignores_intraday_noise(self):
    self.b.daily('core:test:1',daily(date(2026,11,13)),T,expected_session=date(2026,11,13))
    self.assertEqual(self.b.get('core:test:1')['state'],'OPEN')
    self.assertEqual(self.b.intraday('core:test:1',{},T)['status'],'NOT_APPLICABLE')
 def test_unknown_finality_or_adjustment_never_becomes_failure(self):
    for field in ['final','adjustment_verified']:
     e=daily(date(2026,11,13),close=1);e[field]=False
     self.assertEqual(self.b.daily('core:test:1',e,T,expected_session=date(2026,11,13))['status'],'UNKNOWN')
    self.assertEqual(self.b.get('core:test:1')['state'],'OPEN')
 def test_old_or_late_or_other_symbol_evidence_unknown(self):
    for e in [daily(date(2026,11,12),close=1),{**daily(date(2026,11,13),close=1),'available_at':T+timedelta(days=1)},
              {**daily(date(2026,11,13),close=1),'symbol':'OTHER'}]:
     self.assertEqual(self.b.daily('core:test:1',e,T,expected_session=date(2026,11,13))['status'],'UNKNOWN')
 def test_restart_pending_exit_freeze_and_new_episode(self):
    self.b.daily('core:test:1',daily(date(2026,11,13),close=94),T,expected_session=date(2026,11,13))
    self.b.close();self.b=H.ProtectionBook(self.path,calendar=lambda now:date(2026,11,13))
    self.b.quote('core:test:1',q(T+timedelta(seconds=2),93),T+timedelta(seconds=3))
    p=self.b.get('core:test:1');self.b.quote('core:test:1',q(T+timedelta(seconds=5),150),T+timedelta(seconds=6))
    self.assertEqual(self.b.get('core:test:1')['booked_pnl_gross'],p['booked_pnl_gross'])
    with self.assertRaises(ValueError):self.b.admit('core:test:1','TEST','long','MULTI_DAY',150,5,T,T,initial_stop=140,daily_anchor=date(2025,1,1))
    self.b.admit('core:test:2','TEST','long','MULTI_DAY',150,5,T,T,initial_stop=140,daily_anchor=date(2025,1,1))
 def test_no_overnight_short_admission(self):
    with self.assertRaises(ValueError):self.b.admit('short','TEST','short','MULTI_DAY',100,1,T,T,initial_stop=110)
 def test_existing_stop_still_acts_without_daily_evidence(self):
    self.b.quote('core:test:1',q(T,85),T+timedelta(seconds=1))
    self.assertEqual(self.b.get('core:test:1')['state'],'EXIT_PENDING')
    self.b.quote('core:test:1',q(T+timedelta(seconds=2),80),T+timedelta(seconds=3))
    self.assertEqual(self.b.get('core:test:1')['exit_price'],80)

class SwingTrail(unittest.TestCase):
 setUp=Protection.setUp
 tearDown=Protection.tearDown
 def bars(self,lows):
    out=[]
    for i,lo in enumerate(lows):
     d=date(2026,11,9)+timedelta(days=i)
     b=daily(d);b.update(open=120,high=130,low=lo,close=120)
     out.append(b)
    return out
 def test_confirmed_swing_tightens_never_loosens_or_uses_unconfirmed(self):
    bars=self.bars([115,112,110,113,116]);days=[b['session'] for b in bars]
    result=self.b.trail_daily('core:test:1',bars,T,expected_sessions=days,tick=0.05)
    self.assertEqual(result['status'],'TIGHTENED');self.assertAlmostEqual(self.b.get('core:test:1')['stop'],109.95)
    bars=self.bars([108,105,101,104,109]);self.b.trail_daily('core:test:1',bars,T+timedelta(seconds=1),expected_sessions=days,tick=0.05)
    self.assertAlmostEqual(self.b.get('core:test:1')['stop'],109.95)
 def test_late_pivot_cannot_apply_to_earlier_quote_or_past_peak(self):
    bars=self.bars([115,112,110,113,116]);days=[b['session'] for b in bars]
    bars[-1]['available_at']=T+timedelta(minutes=1)
    self.assertEqual(self.b.trail_daily('core:test:1',bars,T,expected_sessions=days,tick=0.05)['status'],'UNKNOWN')
    self.assertEqual(self.b.get('core:test:1')['stop'],90)
 def test_trail_gap_fill_is_below_floor_and_frozen(self):
    bars=self.bars([115,112,110,113,116]);days=[b['session'] for b in bars]
    self.b.trail_daily('core:test:1',bars,T,expected_sessions=days,tick=0.05)
    self.b.quote('core:test:1',q(T+timedelta(seconds=1),105),T+timedelta(seconds=2))
    self.assertEqual(self.b.get('core:test:1')['state'],'EXIT_PENDING')
    self.b.close();self.b=H.ProtectionBook(self.path,calendar=lambda now:date(2026,11,13))
    self.b.quote('core:test:1',q(T+timedelta(seconds=3),103),T+timedelta(seconds=4))
    self.assertEqual(self.b.get('core:test:1')['exit_price'],103)
 def test_bad_quotes_do_not_trigger_or_fill(self):
    for bad in [{**q(T,80),'symbol':'OTHER'},q(T+timedelta(days=1),80),q(T-timedelta(minutes=5),80)]:
     self.assertEqual(self.b.quote('core:test:1',bad,T+timedelta(seconds=2))['status'],'UNKNOWN_QUOTE')
    self.assertEqual(self.b.get('core:test:1')['state'],'OPEN')

class Intraday(unittest.TestCase):
 def test_completed_15m_failure_and_next_quote_exit(self):
    from tests.test_evidence_adapter import BARS,FAIL_Q,ENTRY,NOW,SYM
    b=H.ProtectionBook(':memory:')
    b.admit('intra',SYM,'long','INTRADAY',100,2,ENTRY,ENTRY,initial_stop=95,deadline=NOW.replace(hour=15,minute=0))
    result=b.intraday('intra',{'bars_1m':BARS,'quotes':FAIL_Q},NOW)
    self.assertEqual(result['status'],'INVALID');self.assertEqual(b.get('intra')['state'],'EXIT_PENDING')
    t=NOW+timedelta(seconds=2)
    b.quote('intra',{'symbol':SYM,'ltp':98,'ltt':t,'recv':t+timedelta(milliseconds=100)},t+timedelta(seconds=1))
    self.assertEqual(b.get('intra')['booked_pnl_gross'],-4)
 def test_short_deadline_survives_without_bars(self):
    b=H.ProtectionBook(':memory:');deadline=T.replace(hour=14,minute=57)
    b.admit('s','TEST','short','INTRADAY',100,1,T,T,initial_stop=105,deadline=deadline)
    b.quote('s',q(deadline+timedelta(seconds=1),99),deadline+timedelta(seconds=2))
    self.assertEqual(b.get('s')['exit_reason'],'SESSION_DEADLINE')

class DailyEvidence(unittest.TestCase):
 def series(self):
    bars=[]
    for i in range(220):
     d=date(2025,1,1)+timedelta(days=i)
     b=daily(d);b.update(open=100+i,high=102+i,low=99+i,close=101+i)
     bars.append(b)
    return bars
 def test_indicators_derived_not_trusted_and_future_revision_ignored(self):
    bars=self.series();days=[b['session'] for b in bars]
    a=H.daily_from_bars('TEST',bars,T,expected_sessions=days,anchor_session=days[0],calendar=lambda now:days[-1])
    self.assertAlmostEqual(a['sma10'],315.5)
    late={**bars[-1],'close':1,'available_at':T+timedelta(days=1)}
    self.assertEqual(a,H.daily_from_bars('TEST',bars+[late],T,expected_sessions=days,anchor_session=days[0],calendar=lambda now:days[-1]))
 def test_gap_conflict_or_bad_price_is_unknown(self):
    bars=self.series();days=[b['session'] for b in bars]
    for bad in [bars[:-1],bars+[{**bars[-1],'close':bars[-1]['close']-1}],
                bars[:-1]+[{**bars[-1],'low':1000}]]:
     self.assertIsNone(H.daily_from_bars('TEST',bad,T,expected_sessions=days,anchor_session=days[0],calendar=lambda now:days[-1]))


class DeadlineMissing(unittest.TestCase):
 def test_missing_short_exit_quote_is_pending_and_overnight_breach_visible(self):
    b=H.ProtectionBook(':memory:');d=T.replace(hour=14,minute=57)
    b.admit('s','TEST','short','INTRADAY',100,1,T,T,initial_stop=105,deadline=d)
    b.expire_due(d+timedelta(seconds=1));self.assertEqual(b.get('s')['state'],'EXIT_PENDING')
    b.expire_due(d+timedelta(days=1));self.assertTrue(b.get('s')['overnight_breach'])
