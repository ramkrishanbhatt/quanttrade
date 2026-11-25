"""Isolated paper protection controller; NOT registered with any live/runtime strategy.

Existing intraday evaluator and minute-evidence adapter are shared pure modules. Daily
indicator evidence must be supplied by a trusted as-of/calendar/adjustment adapter; no
network or data-quality claims are manufactured here. Candidate policies, not proven edge.
"""
import json
import math
import sqlite3
import threading
import fcntl
import os
import hashlib
from pathlib import Path
from datetime import datetime,time,date
from .timeutil import IST
from . import holding_rules as R
from . import holding_evidence as E

VERSION='HORIZON_HOLDING_FAILURE_PAPER_V1_1'
MIN_DAILY_SESSIONS=200
def ts(t):
    if not isinstance(t,datetime) or t.tzinfo is None or t.utcoffset() is None:raise ValueError('aware time required')
    return t.astimezone(IST)
def num(v):return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>0
def stamp(t):return ts(t).isoformat()

class ProtectionBook:
    """Persistent exit-only comparison ledger. No discovery, sizing, broker or order API.

    admit copies a separately approved entry; it is NOT Core selection or a funded account.
    Stops/time exits are independent of holding evidence. Gross P/L is frozen; net remains
    unknown until an actual-size verified cost engine is attached. Re-entry needs a new ID.
    """
    def __init__(self,path,*,calendar=None):
        self.db=None;self._writer_lock=None;self.calendar=calendar
        self.lock=threading.RLock()
        try:
            if str(path)!=':memory:':
                target=Path(path).resolve()
                fd=os.open(str(target)+'.writer.lock',os.O_CREAT|os.O_RDWR,0o600)
                self._writer_lock=os.fdopen(fd,'a')
                try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:raise RuntimeError('protection ledger already has a writer')
            self.db=sqlite3.connect(str(path),check_same_thread=False)
            self.db.executescript('CREATE TABLE IF NOT EXISTS protection_positions(id TEXT PRIMARY KEY,payload TEXT);'
                                 'CREATE TABLE IF NOT EXISTS protection_events(id TEXT,at TEXT,kind TEXT,payload TEXT);')
        except BaseException:
            self.close();raise
    def close(self):
        with self.lock:
            try:
                if self.db is not None:self.db.close();self.db=None
            finally:
                if self._writer_lock is not None:self._writer_lock.close();self._writer_lock=None
    def __del__(self):
        if hasattr(self,'lock'):self.close()
    def get(self,id):
        with self.lock:r=self.db.execute('SELECT payload FROM protection_positions WHERE id=?',(id,)).fetchone()
        return json.loads(r[0]) if r else None
    def _save(self,p,now,kind):
        p['last_observed_at']=stamp(now)
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO protection_positions VALUES(?,?)',(p['id'],json.dumps(p)))
            self.db.execute('INSERT INTO protection_events VALUES(?,?,?,?)',(p['id'],stamp(now),kind,json.dumps(p)))
    def _read(self,id,now):
        now=ts(now);p=self.get(id)
        if not p:raise ValueError('unknown lifecycle')
        if now<datetime.fromisoformat(p['last_observed_at']):raise ValueError('observation clock moved backwards')
        return p,now
    def admit(self,id,symbol,side,horizon,price,quantity,entry_time,observed_at,*,initial_stop,deadline=None,daily_anchor=None):
        with self.lock:
            e,n=ts(entry_time),ts(observed_at)
            if self.get(id):raise ValueError('duplicate lifecycle')
            if not isinstance(id,str) or not id or not isinstance(symbol,str) or not symbol:raise ValueError('identity required')
            if side not in ('long','short') or horizon not in ('INTRADAY','MULTI_DAY'):raise ValueError('invalid side/horizon')
            if side=='short' and horizon=='MULTI_DAY':raise ValueError('no overnight cash short')
            if horizon=='MULTI_DAY' and (not isinstance(daily_anchor,date) or isinstance(daily_anchor,datetime)):raise ValueError('pinned daily history anchor required')
            if not num(price) or not num(initial_stop) or not isinstance(quantity,int) or isinstance(quantity,bool) or quantity<=0:raise ValueError('invalid entry')
            if n<e or (side=='long' and initial_stop>=price) or (side=='short' and initial_stop<=price):raise ValueError('invalid entry/stop timing')
            if horizon=='INTRADAY' and (deadline is None or ts(deadline).date()!=e.date() or ts(deadline)<=e):raise ValueError('explicit same-session deadline required')
            p=dict(id=id,symbol=symbol,side=side,horizon=horizon,entry_price=price,quantity=quantity,
                   entry_time=stamp(e),observed_entry_at=stamp(n),stop=initial_stop,stop_available_at=stamp(n),
                   deadline=stamp(deadline) if deadline else None,daily_anchor=daily_anchor.isoformat() if daily_anchor else None,state='OPEN',version=VERSION,
                   simulation_only=True,booked_pnl_net=None,cost_status='NOT_EVALUATED',mfe_pct=0.0,mae_pct=0.0)
            self._save(p,n,'ENTRY_COPY');return p
    def _pending(self,p,now,why):
        if p['state']=='OPEN':
            p.update(state='EXIT_PENDING',exit_reason=why,exit_decided_at=stamp(now))
            self._save(p,now,'EXIT_DECISION')
    def daily(self,id,evidence,now,*,expected_session):
        with self.lock:
            p,n=self._read(id,now)
            if p['horizon']!='MULTI_DAY':return {'status':'NOT_APPLICABLE'}
            if p['state']!='OPEN':return {'status':p['state']}
            e=evidence
            try:
                latest=self.calendar(n) if callable(self.calendar) else None
                end,av=ts(e['end']),ts(e['available_at'])
                valid=(latest is not None and expected_session==latest and e['symbol']==p['symbol'] and e['session']==expected_session and end.date()==expected_session
                       and end.time().replace(tzinfo=None)==time(15,30) and av>=end and av<=n and end<=n
                       and end.date()>=datetime.fromisoformat(p['entry_time']).date() and e.get('final') is True
                       and e.get('adjustment_verified') is True and bool(e.get('source'))
                       and all(num(e.get(k)) for k in ('close','sma10','st'))
                       and e.get('history',{}).get('sessions',0)>=MIN_DAILY_SESSIONS
                       and e.get('history',{}).get('anchor')==p['daily_anchor'] and bool(e.get('history',{}).get('input_sha256')))
            except (KeyError,ValueError,TypeError):valid=False
            if not valid:
                p['data_status']='UNKNOWN_DAILY';self._save(p,n,'DATA_ALARM');return {'status':'UNKNOWN'}
            # Same daily MAST-style trend predicate, new horizon/exit-only candidate. Equality is neutral/failure.
            bull=e['close']>e['sma10'] and e['close']>e['st']
            p['daily_evidence']={k:(stamp(v) if isinstance(v,datetime) else str(v) if k=='session' else v) for k,v in e.items()}
            p['data_status']='VERIFIED_INPUT'
            if not bull:self._pending(p,n,'DAILY_NOT_BULL')
            else:self._save(p,n,'DAILY_HEALTHY')
            return {'status':'INVALID' if not bull else 'HEALTHY'}
    def trail_daily(self,id,bars,now,*,expected_sessions,tick):
        """Candidate: strict 2-left/2-right DAILY pivot low, less one verified instrument tick.

        Last five actual sessions must be calendar supplied, adjusted on one basis, final and
        known now. No newly observed floor applies to trades before its observation time.
        """
        from decimal import Decimal, ROUND_FLOOR
        with self.lock:
            p,n=self._read(id,now)
            if p['horizon']!='MULTI_DAY' or p['side']!='long':return {'status':'NOT_APPLICABLE'}
            if p['state']!='OPEN':return {'status':p['state']}
            try:
                valid=(callable(self.calendar) and self.calendar(n)==expected_sessions[-1] and num(tick) and len(bars)==5 and len(expected_sessions)==5
                       and sorted(set(expected_sessions))==list(expected_sessions)
                       and [b['session'] for b in bars]==list(expected_sessions))
                for b in bars:
                    end,av=ts(b['end']),ts(b['available_at'])
                    valid=valid and (b['symbol']==p['symbol'] and end.date()==b['session']
                        and end.time().replace(tzinfo=None)==time(15,30) and end<=av<=n
                        and b.get('final') is True and b.get('adjustment_verified') is True and bool(b.get('source'))
                        and all(num(b.get(k)) for k in ('open','high','low','close'))
                        and b['low']<=min(b['open'],b['close'])<=max(b['open'],b['close'])<=b['high'])
                valid=valid and bars[2]['session']>=datetime.fromisoformat(p['entry_time']).date()
            except (KeyError,ValueError,TypeError):valid=False
            if not valid:
                p['data_status']='UNKNOWN_PIVOT';self._save(p,n,'DATA_ALARM');return {'status':'UNKNOWN'}
            pivot=bars[2]['low']
            if not all(pivot<b['low'] for j,b in enumerate(bars) if j!=2):return {'status':'NO_CONFIRMED_PIVOT'}
            step=Decimal(str(tick));level=float(((Decimal(str(pivot))-step)/step).to_integral_value(rounding=ROUND_FLOOR)*step)
            if level<=p['stop']:return {'status':'UNCHANGED'}
            p.update(stop=level,stop_available_at=stamp(n),stop_basis='CONFIRMED_DAILY_PIVOT_2_2_MINUS_TICK',
                     pivot_available_at=stamp(max(ts(b['available_at']) for b in bars)))
            self._save(p,n,'TRAIL_TIGHTENED');return {'status':'TIGHTENED','stop':level}
    def intraday(self,id,evidence,now):
        with self.lock:
            p,n=self._read(id,now)
            if p['horizon']!='INTRADAY':return {'status':'NOT_APPLICABLE'}
            if p['state']!='OPEN':return {'status':p['state']}
            # Always reconstruct from timestamped raw records; never trust a caller's pass/fail.
            ev=E.build_evidence('SF_STRUCTURE_15M_V1',p['symbol'],datetime.fromisoformat(p['entry_time']),n,
                                evidence.get('bars_1m',[]),evidence.get('quotes',[]),evidence.get('no_trade',[]))
            result=R.evaluate('SF_STRUCTURE_15M_V1',p['side'],ev,max_quote_age_s=90)
            if ev['adapter']['alarms']:result=dict(result,status='UNKNOWN',reason='evidence adapter alarms')
            if result['status']=='INVALID':self._pending(p,n,'15M_STRUCTURE_FAILED')
            else:p['data_status']=result['status'];self._save(p,n,'INTRADAY_EVIDENCE')
            return result
    def expire_due(self,now):
        """Timer-driven paper deadline. No quote is required to expose an overdue pending exit."""
        n=ts(now)
        with self.lock:
            ids=[r[0] for r in self.db.execute('SELECT id FROM protection_positions')]
            for id in ids:
                try:
                    p=self.get(id)
                    if p['state']=='EXITED' or p['horizon']!='INTRADAY':continue
                    last=ts(datetime.fromisoformat(p['last_observed_at']))
                    observed=max(n,last)  # stale timer callbacks must not backdate or skip later positions
                    if observed>=datetime.fromisoformat(p['deadline']):
                        if observed>n:p['timer_clock_skew_s']=(observed-n).total_seconds()
                        if observed.date()>datetime.fromisoformat(p['entry_time']).date():p['overnight_breach']=True
                        if p['state']=='OPEN':self._pending(p,observed,'SESSION_DEADLINE')
                        else:self._save(p,observed,'DEADLINE_PENDING')
                except (ValueError,TypeError,KeyError) as exc:
                    with self.db:self.db.execute('INSERT INTO protection_events VALUES(?,?,?,?)',
                        (id,stamp(n),'TIMER_DATA_ALARM',json.dumps({'error':type(exc).__name__})))
    def quote(self,id,q,now):
        with self.lock:
            p,n=self._read(id,now)
            if p['state']=='EXITED':return p
            try:
                t,recv=ts(q['ltt']),ts(q['recv'])
                valid=(q['symbol']==p['symbol'] and num(q['ltp']) and datetime.fromisoformat(p['entry_time'])<=t<=recv<=n
                       and (n-t).total_seconds()<=90)
            except (KeyError,TypeError,ValueError):valid=False
            if not valid:return {'status':'UNKNOWN_QUOTE'}
            if p['horizon']=='INTRADAY' and t.date()>datetime.fromisoformat(p['entry_time']).date():p['overnight_breach']=True
            if p['state']=='EXIT_PENDING':
                if t<=datetime.fromisoformat(p['exit_decided_at']):return p
                sign=1 if p['side']=='long' else -1
                p.update(state='EXITED',exit_price=q['ltp'],exit_time=stamp(t),return_frozen=True,
                         booked_pnl_gross=round(sign*(q['ltp']-p['entry_price'])*p['quantity'],2),
                         fill_basis='FIRST SUBSEQUENT FRESH QUOTE; PAPER NOT BROKER FILL')
                self._save(p,n,'EXIT_FILL');return p
            r=100*(q['ltp']/p['entry_price']-1)*(1 if p['side']=='long' else -1)
            p['mfe_pct']=max(p['mfe_pct'],r);p['mae_pct']=min(p['mae_pct'],r);p['ltp']=q['ltp']
            p['quote_time']=stamp(t)
            deadline=p.get('deadline')
            if deadline and t>=datetime.fromisoformat(deadline):self._pending(p,n,'SESSION_DEADLINE')
            elif t>=datetime.fromisoformat(p['stop_available_at']) and (q['ltp']<=p['stop'] if p['side']=='long' else q['ltp']>=p['stop']):self._pending(p,n,'PROTECTIVE_STOP')
            else:self._save(p,n,'MARK')
            return p

def daily_from_bars(symbol,bars,now,*,expected_sessions,anchor_session=None,calendar=None):
    """As-of daily indicator evidence, no network. Calendar and adjusted-series lineage supplied explicitly.

    This adapter verifies timestamps, finality, exact session coverage and OHLC; it cannot
    establish corporate-action correctness merely from a caller flag. A verified provider
    and recorded adjustment lineage are deployment prerequisites. Conflicting known versions
    return UNKNOWN; unknown future versions cannot poison earlier decisions.
    """
    from .mast_core import pine_sma,pine_supertrend
    n=ts(now);known={}
    if not isinstance(anchor_session,date) or isinstance(anchor_session,datetime) or not callable(calendar):return None
    expected_sessions=[d for d in expected_sessions if d>=anchor_session]
    if (len(expected_sessions)<MIN_DAILY_SESSIONS or sorted(set(expected_sessions))!=list(expected_sessions)
        or expected_sessions[0]!=anchor_session or expected_sessions[-1]!=calendar(n)):return None
    try:
        for b in bars:
            if isinstance(b.get('session'),date) and b['session']<anchor_session:continue
            av=ts(b['available_at'])
            if av>n:continue
            if b.get('symbol')!=symbol:continue
            end=ts(b['end']);day=b['session']
            if (end.date()!=day or end.time().replace(tzinfo=None)!=time(15,30) or not(end<=av<=n)
                or b.get('final') is not True or b.get('adjustment_verified') is not True or not b.get('source')
                or not all(num(b.get(k)) for k in ('open','high','low','close'))
                or not(b['low']<=min(b['open'],b['close'])<=max(b['open'],b['close'])<=b['high'])):return None
            if day in known and any(known[day][k]!=b[k] for k in ('open','high','low','close','source')):return None
            if day not in known or av<ts(known[day]['available_at']):known[day]=b
        if sorted(known)!=list(expected_sessions):return None
        bs=[known[d] for d in expected_sessions];c=[b['close'] for b in bs]
        ma=pine_sma(c,10)[-1];st=pine_supertrend([b['high'] for b in bs],[b['low'] for b in bs],c,3.0,10)[0][-1]
        if not num(ma) or not num(st):return None
        return dict(symbol=symbol,session=expected_sessions[-1],end=bs[-1]['end'],
                    available_at=max(ts(b['available_at']) for b in bs),close=c[-1],sma10=ma,st=st,final=True,
                    adjustment_verified=True,history={'anchor':anchor_session.isoformat(),'sessions':len(bs),
                    'first':expected_sessions[0].isoformat(),'last':expected_sessions[-1].isoformat(),
                    'input_sha256':hashlib.sha256(json.dumps(bs,sort_keys=True,default=str).encode()).hexdigest()},
                    source='DAILY_PINE_DERIVED:'+','.join(sorted(set(b['source'] for b in bs))))
    except (KeyError,ValueError,TypeError):return None
