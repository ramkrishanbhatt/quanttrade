"""Core observer on the existing Native feed. Independent worker/database; never imports a broker or pilot OMS.

Only copied eligible candidates, selection re-checks for held symbols and accepted live quotes enter this pipeline.
Slow evaluations do not hold Core's clock deadlines hostage. Queue overflow/worker errors are visible and halt NEW Core
admissions, not Main. A bad record raises a DATA_ALARM for that record only; exits for other positions continue.
"""
from __future__ import annotations
import copy,hashlib,json,logging,queue,threading,time
from collections import deque
from datetime import datetime,timedelta
from pathlib import Path
from . import gems,holding_evidence,holding_rules
from .core_paper import CoreBook,load_policy,at,stamp,positive,daily_signal,ID,DATA_ERRORS
from .timeutil import IST

log=logging.getLogger('qtn.core')
# Account identity = Core policy + Core's OWN modules (M3). Main/runner code is recorded as evidence, not identity.
CORE_MODULES=('core_paper.py','core_runtime.py','fees.py','holding_rules.py','holding_evidence.py','mast_core.py')
SOURCE_MODULES=('engine.py','session.py','desk.py')
def files_hash(names):return hashlib.sha256(b''.join((Path(__file__).parent/f).read_bytes() for f in names)).hexdigest()[:16]
LOG_EVERY=500
class CoreRuntime:
 def __init__(self,desk,path,stop,*,policy=None,start=True,entries_enabled=True):
  self.desk=desk
  chosen=copy.deepcopy(policy or load_policy())
  chosen['implementation_hash']=files_hash(CORE_MODULES)
  sources={'source_rule_versions':[{'id':r.name,'hash':r.hash,'version':getattr(r,'version',None),'quantity':getattr(r,'fallback_qty',None)} for r in desk.runners if hasattr(r,'hash') and not getattr(r,'monitor_only',False)],
           'source_implementation_hash':files_hash(SOURCE_MODULES),'source_modules':list(SOURCE_MODULES)}
  self.news_lookup=None
  self.worker_errors=0
  self.entries_enabled=entries_enabled
  self.daily_cache={}
  self.external_daily={}
  self.data_errors={}
  self.book=CoreBook(path,chosen,clock=(lambda:datetime.now(IST)) if start else None);self.stop=stop;self.events=queue.Queue(maxsize=20000);self.latest={};self.held=self.book.held_keys()
  self.error=None;self.overflow=0;self.last_processed=None;self.bar_versions={};self.qhist={};self.last_holding={};self.running=False
  self.held_symbols={p["instrument_key"]:p["symbol"] for p in self.book.positions(active=True)}
  self.held_pairs=self.book.held_pairs()
  self.book.record_sources(sources,datetime.now(IST))
  if not entries_enabled:self.book.cancel_reservations(datetime.now(IST), "new Core entries disabled; existing positions stay monitored")
  self.thread=None
  if start:self.thread=threading.Thread(target=self.run,daemon=True,name='core-paper');self.thread.start()
 def offer_quote(self,symbol,q):
  qq=dict(q,symbol=symbol)
  cal=self.desk.session_cal
  qq['eligibility']=('AUCTION' if cal.eligibility(q['key'],at(q['ltt']).date()) is True else 'NO_AUCTION' if cal.eligibility(q['key'],at(q['ltt']).date()) is False else 'UNKNOWN') if cal and q.get('ltt') else 'UNKNOWN'
  # Always retain the latest real quote for candidate display. FIFO history is needed only for held/pending keys.
  self.latest[symbol]=qq
  if q.get('key') not in self.held:return
  self._offer(('quote',qq))
 def _offer(self,item):
  try:self.events.put_nowait(item)
  except queue.Full:self.overflow+=1;self.error='Core observation queue overflow; new admissions paused; exposure retained'
 def offer_boundary(self,candidates,B,live):
  if not live:return
  # This runs under Desk's member/finalization lock. It copies only bounded records; no Core I/O here.
  # Selection re-checks for HELD symbols always flow (exits must work even while admissions are paused).
  checks=[]
  for runner,_cs in candidates:
   for ck in getattr(runner,'core_rule_checks',None) or []:
    try:same=at(ck['bucket'])==at(B)
    except (KeyError,ValueError,TypeError):same=False
    if same:checks.append(dict(ck,bucket=stamp(B),source_id=runner.name,source_hash=getattr(runner,'hash',None),assessment=copy.deepcopy(ck['assessment'])))
  source_errors=[{'source_id':r.name,'error':r.core_observer_error} for r,_ in candidates if getattr(r,'core_observer_error',None)]
  admit=not self.error and self.entries_enabled and not source_errors
  out=[]
  expected=max((str(r['date']) for rr in self.desk.daily.values() for r in rr[-1:]),default=None)
  for runner,cs in (candidates if admit else []):
   for source in cs:
    c=source['call'];key=(c['symbol'],c['side']);snap=source.get('snap') or {};full=self.desk.snapshots.get(c['symbol'],(None,{}))[1]
    q=dict(source['quote'],symbol=c['symbol']);cal=self.desk.session_cal
    el=cal.eligibility(source['inst_key'],B.date()) if cal else None;q['eligibility']='AUCTION' if el is True else 'NO_AUCTION' if el is False else 'UNKNOWN'
    row={'symbol':c['symbol'],'instrument_key':source['inst_key'],'side':c['side'],'score':source['assessment']['score'],'bucket':stamp(B),
         'families':list(c['families']),'credit_groups':sorted({f.get('credit_group') for f in runner.rs['families'] if f['name'] in c['families'] and f.get('credit_group')}),
         'source_rules':[{'id':runner.name,'version':runner.version,'hash':runner.hash}],
         'source_quantity':getattr(runner,'fallback_qty',None),'quantity_source':'source runner %s quantity (fallback %s shares)'%(runner.name,getattr(runner,'fallback_qty',None)),
         'assessment':copy.deepcopy(source['assessment']),'reference_price':source['quote']['ltp'],'trigger_price':source['plan']['anchor'],'initial_stop':source['plan']['initial_stop'],
         'entry_range_low':source['plan'].get('entry_range_low'),'entry_range_high':source['plan'].get('entry_range_high'),
         'target1':source['plan']['target1'],'target2':source['plan']['target2'],'volume':full.get('m5_vol'),
         'quote':q,'entry_snapshot':dict(snap),'daily_rows':self.desk.daily.get(source['inst_key'],[]),'expected_daily_session':expected}
    out.append(row)       # every source copy goes to the book, which prefers eligible over blocked (L2)
  if out or checks or source_errors:self._offer(('boundary',out,stamp(B),checks,source_errors))
 def refresh_held(self):
  self.held=self.book.held_keys()
  self.held_symbols={p['instrument_key']:p['symbol'] for p in self.book.positions(active=True)}
  self.held_symbols.update({r['candidate']['instrument_key']:r['candidate']['symbol'] for r in self.book.reservations()})
  self.held_pairs=self.book.held_pairs()
  self.qhist={s:qs for s,qs in self.qhist.items() if s in self.held_symbols.values()}
  self.bar_versions={k:v for k,v in self.bar_versions.items() if k[0] in self.held}

 def process(self,event,now):
  n=at(now)
  if event[0]=='quote':
   q=event[1];self.qhist.setdefault(q['symbol'],deque(maxlen=5000)).append(q)
   self.book.tick(n);self.book.observe_quote(q,n)
  elif event[0]=='boundary':
   rows=event[1];bucket=event[2] if len(event)>2 else None;checks=event[3] if len(event)>3 else []
   source_errors=event[4] if len(event)>4 else []
   for err in source_errors:
    self.book.alarm('source:'+err['source_id'],'source_check',ValueError(err['error']),n)
   if source_errors:self.error='Core source checks unavailable; admissions paused; stops and deadlines continue'
   if checks:self.book.selection_checks(checks,n)
   if self.error or not self.entries_enabled or not rows:
    self.refresh_held();self.last_processed=stamp(n);return
   news=self._news([c['symbol'] for c in rows],n)
   for c in rows:
    c['news']=news.get(c['symbol'],{'has_update':False,'status':news.get('_status','NO_UPDATE_FOUND')})
    rr=c.pop('daily_rows',[]);expected=c.pop('expected_daily_session',None)
    cachekey=(c['instrument_key'],str(n.date()),id(rr),expected)
    if cachekey not in self.daily_cache:
     self.daily_cache={k:v for k,v in self.daily_cache.items() if k[1]==str(n.date())}
     self.daily_cache[cachekey]=daily_signal(rr,n,self.book.policy,expected)
    c['daily']=self.daily_cache[cachekey]
    latest=self.latest.get(c['symbol'])
    if latest:c['quote']=dict(latest)

   # Decision time is the worker's actual time, not the old bucket or its quote.
   n=self.book._decision_now(n)
   self.book.boundary(rows,n,live=True,bucket=bucket)
  self.refresh_held();self.last_processed=stamp(n)
 def run(self):
  self.running=True
  try:
   while not self.stop.is_set():
    try:
     try:event=self.events.get(timeout=0.2)
     except queue.Empty:event=None
     n=datetime.now(IST)
     if event:self.process(event,n)
     n=datetime.now(IST)
     self.book.tick(n)
     if not event or self.events.qsize()<20:self.evaluate_holdings(n)
     self.refresh_held()
    except Exception as exc:
     self.worker_errors+=1
     if self.worker_errors==1 or self.worker_errors%LOG_EVERY==0:log.exception('Core worker error #%d: admissions paused, baseline unaffected',self.worker_errors)
     self.error='Core worker error: '+type(exc).__name__+': '+str(exc)[:160]
     self.stop.wait(0.2)
  finally:self.running=False
 def evaluate_holdings(self,now):
  n=at(now);minute=stamp(n.replace(second=0,microsecond=0))
  for p in self.book.positions(active=True):
   if p['state']!='OPEN' or p['arm']!='delivery_long' or self.last_holding.get(p['id'])==minute:continue
   self.last_holding[p['id']]=minute
   try:self._evaluate_delivery(p,n)
   except DATA_ERRORS as exc:self.book.alarm(p['id'],'evaluate_holdings',exc,n)
 def _evaluate_delivery(self,p,n):
   """Delivery only: completed daily BULL gate, pre-carry 15m check. Intraday exits use the selection re-check."""
   key=p['instrument_key'];sym=p['symbol'];cfg=p['config']
   with self.desk.lock:
    hist=copy.deepcopy(self.external_daily.get(key,self.desk.daily.get(key,[])));expected=max((str(r['date']) for rr in self.desk.daily.values() for r in rr[-1:]),default=None)
    ib=self.desk.bars.get(key);bars=[];new_bars=[]
    if ib:
     for b in list(ib.m1.values()):
      if b.start.date()!=n.date() or b.end>n:continue
      sig=(b.open,b.high,b.low,b.close,b.volume,b.complete,b.source)
      mark=self.bar_versions.get((key,b.start))
      changed=mark is None or mark[0]!=sig
      if changed:mark=(sig,n,(mark[2]+1 if mark else 0));self.bar_versions[(key,b.start)]=mark
      bars.append({'symbol':sym,'start':b.start,'open':b.open,'high':b.high,'low':b.low,'close':b.close,'volume':b.volume,'final':b.complete,'available_at':mark[1],'revision':mark[2]})
      if changed:new_bars.append(bars[-1])
   if new_bars:self.book.record_bars(new_bars)
   quotes=[dict(q,ltt=at(q['ltt']),recv=at(q['recv'])) for q in list(self.qhist.get(sym,[])) if q.get('ltt') and q.get('recv')]
   if not quotes and self.latest.get(sym):
    q=self.latest[sym];quotes=[dict(q,ltt=at(q['ltt']),recv=at(q['recv']))] if q.get('ltt') and q.get('recv') else []
   ev=holding_evidence.build_evidence(cfg['intraday_exit_policy'],sym,at(p['entry_time']),n,bars,quotes)
   fast=holding_rules.evaluate(cfg['intraday_exit_policy'],p['side'],ev,cfg['quote_max_age_s'])
   if p['arm']=='delivery_long':
    d=daily_signal(hist,n,cfg,expected);status='HEALTHY' if d['status']=='BULL' else 'INVALID' if d['status']=='NOT_BULL' else 'UNKNOWN'
    reason='DAILY_TREND_'+d['status'];carry=False
    if n.date()==at(p['entry_time']).date() and n.strftime('%H:%M')>=cfg['carry_decision']:
     carry=status=='HEALTHY' and fast['status']=='HEALTHY' and self.book._quote_ok(self.latest.get(sym) or {},n,cfg)
     if fast['status']=='INVALID':status='INVALID';reason='PRE_CARRY_15M_STRUCTURE_FAILED'
     elif not carry:status='UNKNOWN';reason='CARRY_EVIDENCE_NOT_CONFIRMED'
    self.book.holding(p['id'],status,n,reason=reason,floor=d.get('pivot_floor') if status=='HEALTHY' else None,evidence=d,carry_allowed=carry)
 def view(self,now=None):
  with self.book.lock:return self._view(now)
 def _view(self,now=None):
  n=at(now or datetime.now(IST));cfg=self.book.policy;cs=[];ps=[]
  score_accounts={a['arm']:a for a in self.book.accounts(n) if a['method']=='score' and a['config_hash']==self.book.hash}
  pending=self.book.reservations()
  for c in self.book.candidates(n.date()):
   q=self.latest.get(c['symbol']) or c.get('quote') or {}
   row=dict(c,first_qualified_at=at(c['first_qualified_at']),last_alert_at=at(c['last_alert_at']),quote={'symbol':c['symbol'],'ltp':q.get('ltp'),'as_of':at(q['ltt']) if q.get('ltt') else None,'trade_time':at(q['ltt']) if q.get('ltt') else None},horizon='INTRADAY / DELIVERY RESEARCH',not_used=['target1','target2'],lineage_note='Native technical evidence; unavailable Chartink executed-flow is never fabricated. Fees and daily adjustment/calendar lineage remain unverified research inputs.',invalidation='initial stop; same selection rules failing at a completed 5m boundary (intraday); completed daily trend (delivery); applicable deadline')
   sizing={}
   for arm,account in score_accounts.items():
    if (arm=='intraday_short') != (c['side']=='short'):continue
    own=next((r for r in pending if r['method']=='score' and r['arm']==arm and r['candidate_id']==c['id']),None)
    if own:sizing[arm]=own['quantity']
    elif positive(q.get('ltp')):sizing[arm]=self.book._qty(c,q['ltp'])
   row['sizing']=sizing
   if self.error:row.update(eligible=False,blockers=list(c['blockers'])+[self.error])
   cs.append(row)
  for p in self.book.view_positions(n):
   if p['state']=='EXITED' and p['exit_time'][:10]!=str(n.date()):continue
   qual=p['qualification'];state='EXITED' if p['state']=='EXITED' else 'EXIT_PENDING' if p['state']=='EXIT_PENDING' else 'DEGRADED' if p.get('holding_status')=='UNKNOWN' else 'PROTECTION' if p['stop']!=p['initial_stop'] else 'ACTIVE'
   row=dict(p,strategy=ID,first_qualified_at=at(qual['first_qualified_at']),last_alert_at=at(qual['last_alert_at']),families=qual['families'],score=qual['score'],alert_count=qual['alert_count'],state=state,quote={'symbol':p['symbol'],'ltp':p['ltp'],'as_of':at(p['quote_time']),'trade_time':at(p['quote_time'])},entry_time=at(p['entry_time']),quantity_basis=p['quantity_basis'],not_used=['target1','target2'],profit_protection_reached=p['stop']!=p['initial_stop'],reference_price=qual['reference_price'],target1=qual.get('target1'),target2=qual.get('target2'),exit_pending_reason=p.get('exit_reason') if p['state']=='EXIT_PENDING' else None,exit_pending_since=p.get('exit_decided_at'),invalidation=p.get('holding_reason') or 'original stop plus horizon failure',lineage_note='Independent paper account. Native technical evidence; fees and daily adjustment/calendar lineage unverified. No broker fill.',fees=p.get('fees') or {'total':p.get('estimated_fees'),'estimate_only':True},booked_net_pl=p.get('booked_net_pl'))
   ps.append(row)
  v=gems.build_view(cs,ps,n,self.desk.runners[0].rs,{'freshness_s':cfg['freshness_s'],'quote_max_age_s':cfg['quote_max_age_s']})
  # Preserve the actual admission ordering; the generic renderer's historical score-only sort is not Core V1.1.
  by_id={c['id']:c for c in cs}
  for side in ('long','short'):
   v['fresh'][side].sort(key=lambda r:self.book.ranking_key(by_id[r['lifecycle_id']],'score',str(n.date())))
   for rank,row in enumerate(v['fresh'][side],1):row['rank']=rank
  source_errors=[{'source_id':r.name,'source_hash':getattr(r,'hash',None),'error':r.core_observer_error} for r in self.desk.runners if getattr(r,'core_observer_error',None)]
  v.update(config_hash=self.book.hash,version=cfg['version'],provider=self.desk.provider,paper_only=True,accounts=self.book.accounts(n),engine={'running':self.running,'error':self.error,'queue_depth':self.events.qsize(),'overflow':self.overflow,'last_processed':self.last_processed,'entries_enabled':self.entries_enabled,'held_data_errors':dict(self.data_errors),'worker_errors':self.worker_errors,'data_alarms':dict(self.book.alarms),'source_errors':source_errors,'exits_impaired':bool(self.book.alarms or source_errors),'exits_status':('IMPAIRED: '+str(len(self.book.alarms))+' record(s) raised DATA_ALARM; other positions still managed') if self.book.alarms else ('IMPAIRED: source holding checks unavailable' if source_errors else 'OK')},order='mandatory gates; selection groups passed; distinct source groups; score; recent company news (tie-break, sentiment UNKNOWN); latest qualification; symbol; LONG and SHORT separately')
  v['params']['note']='PROVISIONAL PAPER EXPERIMENT — independent accounts; source runner quantity, no capital cap; uncalibrated scores; fee estimates; no real orders'
  v['reservations']=self.book.reservations()
  v['display_coverage']={'fresh_long_total':len(v['fresh']['long']),'fresh_short_total':len(v['fresh']['short']),'history_total':len(v['history']),'unknown_total':len(v['unknown'])}
  for side in ('long','short'):v['fresh'][side]=v['fresh'][side][:5]
  v['history']=v['history'][-50:];v['unknown']=v['unknown'][-50:]
  # Never truncate open/pending exposure. Full candidate/evidence history remains in SQLite and the EOD report.
  return v
 def _news(self,symbols,now):
  """All requested symbols, bounded batches, local caches only. Failures/unknown time are never positive news."""
  if not self.news_lookup:return {'_status':'NEWS_SOURCE_NOT_CONNECTED'}
  names=list(dict.fromkeys(symbols));out={};n=at(now);since=n-timedelta(hours=self.book.policy.get('news_window_hours',24))
  for i in range(0,len(names),80):
   batch=names[i:i+80]
   try:res=self.news_lookup(batch,n) or {}
   except Exception as exc:
    for sym in batch:out[sym]={'has_update':False,'status':'UNKNOWN: '+type(exc).__name__}
    out['_status']='UNKNOWN: partial news coverage';continue
   checked=set(res.get('checked',batch))
   for sym in batch:
    f=(res.get('flags') or {}).get(sym)
    if not f:
     if sym not in checked:out[sym]={'has_update':False,'status':'NOT_CHECKED'}
     continue
    try:
     received=at(f['received_at']);published=at(f.get('published_at') or f['received_at'])
     known=received<=n and since<=published<=n
    except (KeyError,ValueError,TypeError):known=False
    if not known:out[sym]={'has_update':False,'status':'UNKNOWN_OR_OUTSIDE_DECISION_WINDOW'};continue
    out[sym]={'has_update':True,'headline':f.get('headline'),'source':f.get('source'),'received_at':f.get('received_at'),'published_at':f.get('published_at'),'count':f.get('count'),'sentiment':'UNKNOWN','rule_effect':'TIE-BREAK ONLY; unvalidated'}
  return out
 def close(self):
  if self.thread and self.thread.is_alive():self.thread.join(timeout=3)
  if not self.thread or not self.thread.is_alive():self.book.close()
