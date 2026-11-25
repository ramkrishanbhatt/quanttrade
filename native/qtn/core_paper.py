"""Versioned Core PAPER accounts. No network, broker, login or order API.

Candidate sources supply their actual eligibility evidence. Every admission is a decision followed by a later
observed trade, never an entry at an earlier tick. Each arm/ranking comparator is an independent account.
Owner decision 16 Nov 2026: quantity is the source runner's own quantity; no capital, rupee-risk or loss caps.
Intraday positions exit when the same selection rules fail at a completed boundary; delivery when the daily gate fails.
SQLite transactions bind reservations, positions and audit events. Existing strategies/ledgers are never written.
"""
from __future__ import annotations
import fcntl,hashlib,json,math,sqlite3,threading
from datetime import datetime,date,time,timedelta
from pathlib import Path
from contextlib import contextmanager
from .timeutil import IST
from . import fees,session as SP
from .mast_core import pine_sma,pine_supertrend

ROOT=Path(__file__).resolve().parents[1]
ID='core_diamond_v1'
ARMS={'intraday_long':'long','delivery_long':'long','intraday_short':'short'}
EXPOSED=('OPEN','EXIT_PENDING')
# Bad records are isolated per position/reservation. Storage errors (sqlite/OS) still abort the whole transaction.
DATA_ERRORS=(KeyError,ValueError,TypeError,AttributeError,ZeroDivisionError,IndexError)
def stamp(t):return at(t).isoformat()
def at(t):
 if isinstance(t,str):t=datetime.fromisoformat(t)
 if not isinstance(t,datetime) or t.tzinfo is None or t.utcoffset() is None:raise ValueError('aware timestamp required')
 return t.astimezone(IST)
def finite(v):return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
def positive(v):return finite(v) and v>0
def whole(v):return isinstance(v,int) and not isinstance(v,bool) and v>=1
def digest(o):return hashlib.sha256(json.dumps(o,sort_keys=True,default=str).encode()).hexdigest()[:16]
def encode(o):return json.dumps(o,sort_keys=True,default=lambda x:x.isoformat() if hasattr(x,'isoformat') else str(x),allow_nan=False)
def load_policy():return json.loads((ROOT/'rules/core/core_paper_v1.json').read_text())
def validate_policy(p):
 if p.get('mode')!='PAPER_ONLY':raise ValueError('Core supports PAPER_ONLY; no real order path')
 for k in ('freshness_s','quote_max_age_s','max_extension_pct','cooldown_s','max_evidence_delay_s'):
  if not positive(p.get(k)):raise ValueError('invalid Core setting '+k)
 for k in ('max_entries_per_account_day','max_open_per_account','daily_min_sessions'):
  if not whole(p.get(k)):raise ValueError('invalid '+k)
 if p.get('quantity_rule')!='SOURCE_RUNNER_QUANTITY':raise ValueError('Core quantity must come from the source runner')
 se=p.get('selection_exit') or {}
 if not se.get('mandatory') or not se.get('optional') or not whole(se.get('min_optional')) or se['min_optional']>len(se['optional']):raise ValueError('invalid selection_exit')
 if not set(se.get('applies_to',[]))<=set(ARMS):raise ValueError('invalid selection_exit arms')
 if set(p.get('arms',[]))!=set(ARMS) or set(p.get('ranking_methods',[]))!={'score','first','random'}:raise ValueError('all research arms and controls required')
 date.fromisoformat(p['daily_history_anchor'])
 for k in ('entry_start','entry_end','long_deadline','short_deadline','carry_decision'):time.fromisoformat(p[k])
 if not (p['entry_start']<p['entry_end']<p['carry_decision']<p['long_deadline']):raise ValueError('invalid Core session ordering')

def rule_verdict(assessment,cfg,holding=False):
 """The SAME selection groups the source used to qualify. PASS / FAIL / UNKNOWN; NOT AVAILABLE is never a FAIL.
 FAIL = a mandatory group FAILs, or optional passes can no longer reach the minimum even if every unknown passed.
 Entry uses the source's own required/optional lists. Holding uses the policy's selection_exit lists, which leave out
 one-bucket EVENT groups (PARTICIPATION = a VOLUME BLAST inside that bucket) that cannot persist after entry."""
 a=assessment or {};g=a.get('groups') or {};se=cfg.get('selection_exit') or {}
 if holding:req=list(se.get('mandatory') or ());opt=list(se.get('optional') or ());need=se.get('min_optional')
 else:
  req=list(a.get('required_groups') or list(se.get('mandatory') or ())+list(se.get('entry_only_events') or ()));opt=list(a.get('optional_groups') or se.get('optional') or ())
  need=a.get('min_optional',se.get('min_optional'))
 if not req or not opt or not whole(need):return 'UNKNOWN',0,'selection rule definition unavailable'
 passed=sum(g.get(k)=='PASS' for k in req+opt)
 failed=[k for k in req if g.get(k)=='FAIL']
 if failed:return 'FAIL',passed,'mandatory '+'/'.join(failed)+' FAIL'
 op=sum(g.get(k)=='PASS' for k in opt);ou=sum(g.get(k) not in ('PASS','FAIL') for k in opt)
 if op+ou<need:return 'FAIL',passed,'optional passes %d below minimum %d'%(op,need)
 missing=[k for k in req if g.get(k)!='PASS']
 if missing:return 'UNKNOWN',passed,'mandatory '+'/'.join(missing)+' NOT AVAILABLE'
 if op<need:return 'UNKNOWN',passed,'optional confirmation unresolved (%d PASS, %d NOT AVAILABLE)'%(op,ou)
 return 'PASS',passed,'selection groups pass'
def has_news(c):
 n=c.get('news');return bool(isinstance(n,dict) and n.get('has_update'))

def daily_signal(rows,now,policy,expected_session=None):
 """Completed provider daily trend, pinned to ONE anchor per strategy version. Research, unadjusted lineage.
 Earlier history is ignored. Missing anchor/history or stale last session is UNKNOWN, never a reversal.
 """
 n=at(now);anchor=policy['daily_history_anchor'];known={}
 for r in rows:
  d=str(r.get('date',''))[:10]
  if d<anchor or d>=n.date().isoformat():continue
  if not all(positive(r.get(k)) for k in ('open','high','low','close')) or not r['low']<=min(r['open'],r['close'])<=max(r['open'],r['close'])<=r['high']:return {'status':'UNKNOWN','reason':'invalid daily OHLC'}
  if d in known and known[d]!=r:return {'status':'UNKNOWN','reason':'conflicting daily versions'}
  known[d]=dict(r,date=d)
 rr=[known[k] for k in sorted(known)]
 if len(rr)<policy['daily_min_sessions'] or not rr or rr[0]['date']!=anchor:return {'status':'UNKNOWN','reason':'fixed anchor or daily warm-up missing','anchor':anchor}
 if expected_session and rr[-1]['date']!=str(expected_session):return {'status':'UNKNOWN','reason':'latest provider daily session missing'}
 h=[r['high'] for r in rr];lo=[r['low'] for r in rr];c=[r['close'] for r in rr]
 sma=pine_sma(c,10)[-1];st=pine_supertrend(h,lo,c,3.0,10)[0][-1]
 if not positive(sma) or not positive(st):return {'status':'UNKNOWN','reason':'daily indicator unavailable'}
 out={'status':'BULL' if c[-1]>sma and c[-1]>st else 'NOT_BULL','close':c[-1],'sma10':sma,'st':st,'session':rr[-1]['date'],'anchor':anchor,'sessions':len(rr),'input_hash':digest(rr),'available_at':stamp(n),'source':'Upstox completed daily history; adjustment/calendar lineage UNVERIFIED research'}
 if len(rr)>=5:
  w=rr[-5:]
  if w[2]['low']<min(w[i]['low'] for i in (0,1,3,4)):out['pivot_floor']=w[2]['low']
 return out

class CoreBook:
 def __init__(self,path,policy=None,*,clock=None):
  self.clock=clock
  self.policy=policy or load_policy();validate_policy(self.policy);self.hash=digest(self.policy)
  self.lock=threading.RLock();self.db=None;self.writer=None
  self.alarms={};self._alarmed=set()
  if str(path)!=':memory:':
   path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
   self.writer=open(str(path)+'.writer.lock','a')
   try:fcntl.flock(self.writer,fcntl.LOCK_EX|fcntl.LOCK_NB)
   except BlockingIOError:self.writer.close();self.writer=None;raise RuntimeError('Core ledger already has a writer')
  try:
   self.db=sqlite3.connect(str(path),check_same_thread=False);self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA busy_timeout=5000')
   self.db.executescript('''CREATE TABLE IF NOT EXISTS core_versions(hash TEXT PRIMARY KEY,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS core_candidates(id TEXT PRIMARY KEY,version TEXT,session TEXT,symbol TEXT,side TEXT,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS core_reservations(id TEXT PRIMARY KEY,account TEXT UNIQUE,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS core_positions(id TEXT PRIMARY KEY,account TEXT,state TEXT,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS core_events(seq INTEGER PRIMARY KEY,at TEXT,kind TEXT,id TEXT,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS core_batches(id TEXT PRIMARY KEY,at TEXT);
CREATE INDEX IF NOT EXISTS core_candidate_session ON core_candidates(session);
CREATE INDEX IF NOT EXISTS core_position_account ON core_positions(account,state);
CREATE INDEX IF NOT EXISTS core_exposed_state ON core_positions(state);
CREATE INDEX IF NOT EXISTS core_event_kind ON core_events(kind,at);''')
   with self.db:self.db.execute('INSERT OR IGNORE INTO core_versions VALUES(?,?)',(self.hash,encode(self.policy)))
  except BaseException:self.close();raise
 def close(self):
  with self.lock:
   if self.db is not None:self.db.close();self.db=None
   if self.writer is not None:self.writer.close();self.writer=None
 def __del__(self):
  if hasattr(self,'lock'):self.close()
 def _event(self,kind,id,data,now):self.db.execute('INSERT INTO core_events(at,kind,id,payload) VALUES(?,?,?,?)',(stamp(now),kind,id,encode(data)))
 @contextmanager
 def _record_guard(self):
  """A data error rolls back THIS record's writes before its alarm; storage errors still abort the outer batch."""
  if not self.db.in_transaction:self.db.execute('BEGIN')
  self.db.execute('SAVEPOINT core_record')
  try:
   yield
  except BaseException:
   self.db.execute('ROLLBACK TO core_record')
   self.db.execute('RELEASE core_record')
   raise
  else:
   self.db.execute('RELEASE core_record')
 def _alarm(self,id,where,exc,now):
  """One DATA_ALARM event per (record, place, error type); other records keep being processed."""
  msg=where+': '+type(exc).__name__+': '+str(exc)[:160];self.alarms[id]=msg
  key=(id,where,type(exc).__name__)
  if key in self._alarmed:
   # A later storage failure may have rolled back the event while leaving the memory cache populated.
   prefix=where+': '+type(exc).__name__+':'
   if any((lambda d:d.get('where')==where and d.get('error','').startswith(prefix))(json.loads(r[0])) for r in self.db.execute("SELECT payload FROM core_events WHERE kind='DATA_ALARM' AND id=?",(id,))):return
  self._alarmed.add(key);self._event('DATA_ALARM',id,{'where':where,'error':msg},now)
 def alarm(self,id,where,exc,now):
  with self.lock,self.db:self._alarm(id,where,exc,now)
 def _save(self,p):self.db.execute('INSERT OR REPLACE INTO core_positions VALUES(?,?,?,?)',(p['id'],p['account'],p['state'],encode(p)))
 def _positions(self,active=False):return [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM core_positions"+(" WHERE state!='EXITED'" if active else "")+" ORDER BY id")]
 def positions(self,method=None,active=False):
  with self.lock:return [p for p in self._positions(active=active) if method is None or p['method']==method]
 def get(self,id):
  with self.lock:
   r=self.db.execute('SELECT payload FROM core_positions WHERE id=?',(id,)).fetchone();return json.loads(r[0]) if r else None
 def reservations(self):
  with self.lock:return [json.loads(r[0]) for r in self.db.execute('SELECT payload FROM core_reservations ORDER BY id')]
 def candidates(self,session=None):
  with self.lock:
   q='SELECT payload FROM core_candidates WHERE version=?';a=[self.hash]
   if session:q+=' AND session=?';a.append(str(session))
   return [json.loads(r[0]) for r in self.db.execute(q+' ORDER BY id',a)]
 def events(self,kind,session=None):
  with self.lock:
   q='SELECT at,id,payload FROM core_events WHERE kind=?';a=[kind]
   if session:q+=' AND at LIKE ?';a.append(str(session)+'%')
   return [dict(json.loads(p),at=t,id=i) for t,i,p in self.db.execute(q+' ORDER BY seq',a)]
 def view_positions(self,now):
  with self.lock:
   return [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM core_positions WHERE account LIKE '%:score:%' AND (state!='EXITED' OR json_extract(payload,'$.exit_time') LIKE ?) ORDER BY id",(str(at(now).date())+'%',))]
 def _account_rows(self):
  keys=['booked_net_pl','exit_time','reservation','entry_price','quantity','quote_time','unrealised_pl','estimated_fees','entry_session']
  sql='SELECT id,account,state,'+','.join("json_extract(payload,'$."+k+"')" for k in keys)+' FROM core_positions'
  return [dict(zip(['id','account','state']+keys,r)) for r in self.db.execute(sql)]
 def accounts(self,now):
  with self.lock:
   positions=self._account_rows();reservations=self.reservations();out=[];day=str(at(now).date())
   versions={r[0]:json.loads(r[1]) for r in self.db.execute('SELECT hash,payload FROM core_versions')}
   for h,cfg in versions.items():
    for method in cfg['ranking_methods']:
     for arm in cfg['arms']:
      aid=h+':'+method+':'+arm;ps=[p for p in positions if p['account']==aid];closed=[p for p in ps if p['state']=='EXITED'];exposed=[p for p in ps if p['state'] in EXPOSED]
      booked=round(sum(p['booked_net_pl'] for p in closed),2)
      pending=[r for r in reservations if r['account']==aid]
      up=0;unknown=[]
      for p in exposed:
       try:fresh=0<=(at(now)-at(p['quote_time'])).total_seconds()<=cfg['quote_max_age_s']
       except (KeyError,ValueError,TypeError):fresh=False
       if not fresh:unknown.append(p['id']);continue
       up+=p['unrealised_pl']-(p.get('estimated_fees') or 0)
      notional=round(sum(p['entry_price']*p['quantity'] for p in exposed),2)
      out.append({'id':aid,'config_hash':h,'method':method,'arm':arm,'capital_limit':cfg.get('capital_limit'),
                  'quantity_rule':cfg.get('quantity_rule','LEGACY_CAPITAL_LIMITED'),
                  'reserved':round(sum(p['reservation'] or 0 for p in exposed)+sum(r.get('notional',r.get('budget',0)) for r in pending),2),
                  'open_notional':notional,'unresolved_notional':notional,'booked_net':booked,
                  'booked_net_today':round(sum(p['booked_net_pl'] for p in closed if (p['exit_time'] or '')[:10]==day),2),
                  'unrealised_net_estimate':round(up,2) if not unknown else None,
                  'net_estimate':round(booked+up,2) if not unknown else None,'unpriced_exposure':unknown,
                  'open':len(exposed),'closed':len(closed),'entries_today':sum(p['entry_session']==day for p in ps),'pending_entry':len(pending)})
   return out
 def _quote_ok(self,q,now,cfg,after=None):
  try:
   t,r=at(q['ltt']),at(q['recv']);n=at(now)
   return positive(q['ltp']) and t<=r<=n and 0<=(n-t).total_seconds()<=cfg['quote_max_age_s'] and (after is None or t>at(after)) and SP.phase(t,q.get('eligibility')=='AUCTION' if q.get('eligibility') in ('AUCTION','NO_AUCTION') else None)==SP.CONTINUOUS
  except (ValueError,KeyError,TypeError):return False
 def _qty(self,c,price,cfg=None,product=None):
  """The source runner's own quantity (owner decision). Only a coherent stop is required; no cash/risk/volume cap."""
  n=c.get('source_quantity')
  if not whole(n) or not positive(price) or not positive(c.get('initial_stop')):return 0
  if c['side']=='long' and c['initial_stop']>=price or c['side']=='short' and c['initial_stop']<=price:return 0
  return n
 def _extended(self,c,price,cfg):
  return max(0,(price/(c.get('trigger_price') or c['reference_price'])-1)*(1 if c['side']=='long' else -1)*100)>cfg['max_extension_pct']
 def ranking_key(self,c,method,day):
  """Single ranking contract used by admission and the Gems display. No future news lookup here."""
  cfg=self.policy
  if method=='score':return (-c['groups_passed'],-len(set(c.get('credit_groups',[]))),-c['score'],-int(c.get('news_update',False)),-at(c['first_qualified_at']).timestamp(),c['symbol'],c['id'])
  if method=='first':return (c['first_qualified_at'],c['symbol'],c['id'])
  return (digest([cfg['random_seed'],day,c['id']]),c['symbol'])
 def _decision_now(self,now):
  return max(at(now),at(self.clock())) if self.clock else at(now)
 def boundary(self,candidates,now,live=True,bucket=None):
  n=self._decision_now(now);day=str(n.date());cfg=self.policy
  if not live or not cfg.get('enabled'):return
  bucket=bucket or max((c.get('bucket','') for c in candidates),default=n.replace(second=0,microsecond=0).isoformat())
  if not cfg['entry_start']<=n.strftime('%H:%M')<=cfg['entry_end']:return
  lag=(n-at(bucket)).total_seconds()
  if lag<0 or lag>cfg['max_evidence_delay_s']:
   sid=self.hash+':'+bucket+':SKIPPED'
   with self.lock,self.db:
    if not self.db.execute('SELECT 1 FROM core_batches WHERE id=?',(sid,)).fetchone():
     self.db.execute('INSERT INTO core_batches VALUES(?,?)',(sid,stamp(n)))
     self._event('BOUNDARY_SKIPPED',sid,{'bucket':bucket,'lag_s':round(lag,3),'max_evidence_delay_s':cfg['max_evidence_delay_s'],'candidates':len(candidates),'reason':'bucket in the future' if lag<0 else 'evidence older than max_evidence_delay_s; no admissions from this boundary'},n)
   return
  bid=self.hash+':'+bucket
  with self.lock,self.db:
   if self.db.execute('SELECT 1 FROM core_batches WHERE id=?',(bid,)).fetchone():return
   self.db.execute('INSERT INTO core_batches VALUES(?,?)',(bid,stamp(n)))
   incoming={}
   def preference(c):return (not c['blockers'],c['groups_passed'],len(set(c.get('credit_groups',[]))),c.get('score') if finite(c.get('score')) else -1)
   for original in candidates:
    c=json.loads(encode(original));sym=c.get('symbol');side=c.get('side')
    if not sym or side not in ('long','short'):continue
    q=c.get('quote') or {};q['symbol']=sym;c['quote']=q
    verdict,passed,why=rule_verdict(c.get('assessment'),cfg);c['groups_passed']=passed;c['selection_verdict']=verdict
    blockers=[]
    if not finite(c.get('score')) or not 0<=c['score']<=100:blockers.append('uncalibrated score unavailable')
    if verdict!='PASS':blockers.append('selection groups not PASS: '+why)
    if len(set(c.get('credit_groups',[])))<2:blockers.append('independent source groups below two')
    if not self._quote_ok(q,n,cfg):blockers.append('no fresh continuous-session quote')
    if positive(q.get('atp')) and (q['ltp']<=q['atp'] if side=='long' else q['ltp']>=q['atp']):blockers.append('current price structure no longer confirms')
    if not positive(c.get('reference_price')) or not positive(c.get('initial_stop')):blockers.append('price/stop missing')
    if not whole(c.get('source_quantity')):blockers.append('source runner quantity missing')
    if c.get('corporate_action_block'):blockers.append('known corporate action requires review')
    if c.get('bucket')!=bucket:blockers.append('mixed or stale source boundary')
    c['blockers']=blockers;pair=(sym,side)
    if pair not in incoming:incoming[pair]=c
    elif preference(c)>preference(incoming[pair]):c['source_rules']=c.get('source_rules',[])+incoming[pair].get('source_rules',[]);incoming[pair]=c
    else:incoming[pair]['source_rules']=incoming[pair].get('source_rules',[])+c.get('source_rules',[])
   previous=self.candidates(day);current=[]
   for (sym,side),c in sorted(incoming.items()):
    prior=[x for x in previous if x['symbol']==sym and x['side']==side]
    old=max(prior,key=lambda x:x['episode']) if prior else None
    same=old and old.get('continuous_qualification') and 0<=(at(bucket)-at(old['last_qualified_bucket'])).total_seconds()<=300
    episode=(old['episode'] if same else old['episode']+1 if old else 1)
    first=old['first_qualified_at'] if same else stamp(n)
    cid=':'.join([self.hash,day,sym,side,str(episode)])
    c.update(id=cid,lifecycle_id=cid,version=cfg['version'],config_hash=self.hash,strategy=ID,session=day,episode=episode,first_qualified_at=first,last_qualified_bucket=bucket,last_alert_at=stamp(n),alert_count=(old['alert_count']+1 if same else 1),continuous_qualification=not c['blockers'],eligible=not c['blockers'],news_update=has_news(c))
    if (n-at(first)).total_seconds()>cfg['freshness_s']:c['blockers'].append('original qualification expired');c['eligible']=False
    self.db.execute('INSERT OR REPLACE INTO core_candidates VALUES(?,?,?,?,?,?)',(cid,self.hash,day,sym,side,encode(c)));current.append(c)
   present=set(incoming)
   for old in previous:
    if (old['symbol'],old['side']) not in present and old.get('continuous_qualification'):
     old.update(continuous_qualification=False,eligible=False,blockers=['no longer qualifies in latest completed bucket'])
     self.db.execute('UPDATE core_candidates SET payload=? WHERE id=?',(encode(old),old['id']))
   allpos=self._positions();account_map={a['id']:a for a in self.accounts(n)}
   for method in cfg['ranking_methods']:
    def order(c):return self.ranking_key(c,method,day)
    for arm,side in ARMS.items():
     aid=self.hash+':'+method+':'+arm;a=account_map[aid]
     if a['pending_entry'] or a['open']>=cfg['max_open_per_account']:continue
     if a['entries_today']>=cfg['max_entries_per_account_day']:continue
     for rank,c in enumerate(sorted([c for c in current if c['side']==side and c['eligible']],key=order),1):
      oldp=[p for p in allpos if p['account']==aid and p['symbol']==c['symbol']]
      if any(p['candidate_id']==c['id'] or p['state']!='EXITED' for p in oldp):continue
      if oldp and (n-max(at(p['exit_time']) for p in oldp)).total_seconds()<cfg['cooldown_s']:continue
      if arm=='delivery_long' and (c.get('daily') or {}).get('status')!='BULL':continue
      price=c['quote']['ltp'];product='DELIVERY' if arm=='delivery_long' else 'INTRADAY';qty=self._qty(c,price)
      if self._extended(c,price,cfg) or not qty:continue
      f=fees.estimate(product,qty,price,price)['total']
      decided=self._decision_now(n)
      if decided.date()!=n.date() or not cfg['entry_start']<=decided.strftime('%H:%M')<=cfg['entry_end'] or (decided-at(bucket)).total_seconds()>cfg['max_evidence_delay_s'] or not self._quote_ok(c['quote'],decided,cfg):continue
      r={'id':aid+':'+c['id'],'account':aid,'arm':arm,'method':method,'candidate':c,'candidate_id':c['id'],'decision_at':stamp(decided),'expires_at':stamp(decided+timedelta(seconds=cfg['quote_max_age_s'])),'quantity':qty,'notional':round(price*qty+f,2),'rank':rank,'config':cfg,'config_hash':self.hash}
      self.db.execute('INSERT INTO core_reservations VALUES(?,?,?)',(r['id'],aid,encode(r)));self._event('ENTRY_DECISION',r['id'],r,decided);break
 def selection_checks(self,checks,now):
  """Exit when the SAME selection rules that admitted an intraday position FAIL at a completed boundary after entry.
  Checks come from the position's own source runner. UNKNOWN is recorded and never exits."""
  n=at(now)
  with self.lock,self.db:
   for p in self._positions(active=True):
    if p['state']!='OPEN':continue
    try:
     with self._record_guard():
      se=p['config'].get('selection_exit')
      if not se or p['arm'] not in se.get('applies_to',[]):continue
      src=((p['qualification'].get('source_rules') or [{}])[0] or {}).get('id')
      for c in sorted((c for c in checks if c.get('symbol')==p['symbol'] and c.get('side')==p['side'] and (src is None or c.get('source_id')==src)),key=lambda c:c['bucket']):
       b=at(c['bucket'])
       if b>n:
        self._alarm(p['id'],'selection_checks.future_bucket',ValueError('boundary after decision clock'),n)
        continue
       if b<=at(p['entry_time']) or (p.get('last_rule_bucket') and b<=at(p['last_rule_bucket'])):continue
       expected_hash=((p['qualification'].get('source_rules') or [{}])[0] or {}).get('hash')
       if c.get('source_hash') is not None and expected_hash is not None and c['source_hash']!=expected_hash:
        verdict,passed,why='UNKNOWN',0,'source policy changed; original holding rule not re-evaluated'
       elif c.get('price_evidence_status') not in (None,'VALID'):
        verdict,passed,why='UNKNOWN',0,'price evidence '+str(c.get('price_evidence_status'))
       else:
        verdict,passed,why=rule_verdict(c.get('assessment'),p['config'],holding=True)
       groups=(c.get('assessment') or {}).get('groups')
       p.update(last_rule_bucket=c['bucket'],selection_status=verdict,selection_reason=why,selection_groups=groups,selection_groups_passed=passed)
       self._event('SELECTION_CHECK',p['id'],{'bucket':c['bucket'],'source_id':c.get('source_id'),'verdict':verdict,'reason':why,'groups':groups,'groups_passed':passed,'lag_s':round((n-b).total_seconds(),3),'source_hash':c.get('source_hash'),'price_evidence_status':c.get('price_evidence_status'),'price_trade_time':c.get('price_trade_time')},n)
       if verdict=='FAIL':
        self._pending(p,n,'SELECTION_RULES_FAILED');p['exit_rule_bucket']=c['bucket'];p['exit_rule_reason']=why;p['exit_rule_lag_s']=round((n-b).total_seconds(),3)
        self._save(p);break
       self._save(p)
    except DATA_ERRORS as exc:self._alarm(p.get('id','?'),'selection_checks',exc,n)
 def observe_quote(self,q,now):
  n=at(now);sym=q.get('symbol')
  with self.lock,self.db:
   for r in self.reservations():
    try:
     with self._record_guard():
      if r['candidate']['symbol']!=sym:continue
      cfg=r['config'];c=r['candidate']
      if n>at(r['expires_at']) or n.strftime('%H:%M')>cfg['entry_end']:self.db.execute('DELETE FROM core_reservations WHERE id=?',(r['id'],));self._event('ENTRY_EXPIRED',r['id'],r,n);continue
      if not self._quote_ok(q,n,cfg,r['decision_at']):continue
      price=q['ltp'];product='DELIVERY' if r['arm']=='delivery_long' else 'INTRADAY';qty=self._qty(c,price)
      if self._extended(c,price,cfg) or not qty:
       self.db.execute('DELETE FROM core_reservations WHERE id=?',(r['id'],));self._event('ENTRY_REVALIDATION_BLOCK',r['id'],{'price':price},n);continue
      f=fees.estimate(product,qty,price,price)
      oldp=[p for p in self._positions() if p['account']==r['account'] and p['symbol']==sym and p['state']=='EXITED']
      p={'id':r['id'],'lifecycle_id':r['id'],'candidate_id':c['id'],'account':r['account'],'arm':r['arm'],'method':r['method'],'symbol':sym,'instrument_key':c['instrument_key'],'side':c['side'],'state':'OPEN','entry_time':stamp(n),'entry_trade_time':stamp(q['ltt']),'entry_session':str(n.date()),'entry_price':price,'quantity':qty,'quantity_source':c.get('quantity_source','source runner'),'quantity_basis':'source runner quantity ('+str(c.get('quantity_source','source runner'))+'), frozen at entry; no capital/risk cap (owner decision 16 Nov 2026); full short collateral notional','reservation':round(price*qty+f['total'],2),'initial_stop':c['initial_stop'],'stop':c['initial_stop'],'stop_available_at':stamp(n),'config':cfg,'config_hash':r['config_hash'],'version':cfg['version'],'qualification':c,'entry_rank':r.get('rank'),'ltp':price,'quote_time':stamp(q['ltt']),'last_ltt':stamp(q['ltt']),'mfe_pct':0.,'mae_pct':0.,'unrealised_pl':0.,'estimated_fees':f['total'],'product':product,'horizon':'MULTI_DAY' if r['arm']=='delivery_long' else 'INTRADAY','daily_anchor':cfg['daily_history_anchor'],'entry_snapshot':c.get('entry_snapshot',{}),'entry_range_low':c.get('entry_range_low'),'entry_range_high':c.get('entry_range_high'),'target1':c.get('target1'),'target2':c.get('target2'),'reentry_of':oldp[-1]['id'] if oldp else None,'carry_approved':False,'data_status':'RESEARCH_INPUTS','fill_basis':'SUBSEQUENT OBSERVED TRADE; PAPER NOT BROKER FILL'}
      self._save(p);self.db.execute('DELETE FROM core_reservations WHERE id=?',(r['id'],));self._event('ENTRY_FILL',p['id'],p,n)
    except DATA_ERRORS as exc:self._alarm(r.get('id','?'),'observe_quote.reservation',exc,n)
   for p in self._positions(active=True):
    try:
     with self._record_guard():
      if p['symbol']!=sym or p['state']=='EXITED' or not self._quote_ok(q,n,p['config']):continue
      if at(q['ltt'])<=at(p['last_ltt']):continue
      price=q['ltp'];sign=1 if p['side']=='long' else -1
      if p['state']=='EXIT_PENDING':
       if at(q['ltt'])<=at(p['exit_decided_at']):continue
       buy,sell=(price,p['entry_price']) if p['side']=='short' else (p['entry_price'],price)
       f=fees.estimate(p['product'],p['quantity'],buy,sell);gross=round(sign*(price-p['entry_price'])*p['quantity'],2)
       p.update(state='EXITED',ltp=price,quote_time=stamp(q['ltt']),last_ltt=stamp(q['ltt']),exit_price=price,exit_time=stamp(n),exit_trade_time=stamp(q['ltt']),booked_pl=gross,booked_net_pl=round(gross-f['total'],2),fees=f,return_frozen=True,fill_basis='SUBSEQUENT OBSERVED TRADE AFTER EXIT REQUEST; PAPER NOT BROKER FILL')
       self._save(p);self._event('EXIT_FILL',p['id'],p,n);continue
      ret=sign*(price/p['entry_price']-1)*100
      p.update(ltp=price,quote_time=stamp(q['ltt']),last_ltt=stamp(q['ltt']),unrealised_pl=round(sign*(price-p['entry_price'])*p['quantity'],2),mfe_pct=max(p['mfe_pct'],ret),mae_pct=min(p['mae_pct'],ret))
      if at(q['ltt'])>at(p['stop_available_at']) and sign*(price-p['stop'])<=0:self._pending(p,n,'PROTECTIVE_STOP')
      self._save(p)
    except DATA_ERRORS as exc:self._alarm(p.get('id','?'),'observe_quote.position',exc,n)
 def _pending(self,p,now,reason):
  now=self._decision_now(now)
  if p['state']=='OPEN':p.update(state='EXIT_PENDING',exit_decided_at=stamp(now),exit_reason=reason);self._event('EXIT_DECISION',p['id'],{'reason':reason},now)
 def holding(self,id,status,now,reason='',floor=None,evidence=None,carry_allowed=False):
  n=self._decision_now(now)
  with self.lock,self.db:
   p=self.get(id)
   if not p or p['state']!='OPEN':return
   if n<at(p['entry_time']):return
   p['holding_status']=status;p['holding_reason']=reason;p['holding_evidence']=evidence
   if status=='INVALID':self._pending(p,n,reason or 'HORIZON_FAILURE')
   if status=='HEALTHY' and positive(floor) and (floor>p['stop'] if p['side']=='long' else floor<p['stop']):p.update(stop=floor,stop_available_at=stamp(n))
   if p['arm']=='delivery_long' and n.strftime('%H:%M')>=p['config']['carry_decision'] and status=='HEALTHY' and carry_allowed:p['carry_approved']=True;p['carry_session']=str(n.date())
   self._save(p);self._event('HOLDING_CHECK',p['id'],{'status':status,'reason':reason,'floor':floor,'evidence':evidence},n)
 def tick(self,now):
  n=at(now)
  with self.lock,self.db:
   for r in self.reservations():
    try:
     with self._record_guard():
      if n>at(r['expires_at']):self.db.execute('DELETE FROM core_reservations WHERE id=?',(r['id'],));self._event('ENTRY_EXPIRED',r['id'],{},n)
    except DATA_ERRORS as exc:self._alarm(r.get('id','?'),'tick.reservation',exc,n)
   for p in self._positions(active=True):
    try:
     with self._record_guard():
      if p['state']!='OPEN':continue
      cfg=p['config'];day=at(p['entry_time']).date()
      if p['arm']!='delivery_long' and n.date()>day:p['overnight_breach']=True
      if p['arm']=='delivery_long':
       if n.date()!=day or p.get('carry_approved'):continue
       cutoff=datetime.combine(day,time.fromisoformat(cfg['long_deadline']),IST)
       if n>=cutoff:self._pending(p,n,'CARRY_NOT_APPROVED');self._save(p)
      else:
       hh=cfg['short_deadline'] if p['side']=='short' else cfg['long_deadline'];cutoff=datetime.combine(day,time.fromisoformat(hh),IST)
       if n>=cutoff:self._pending(p,n,'SESSION_DEADLINE');p['deadline']=stamp(cutoff);p['deadline_decision_lag_s']=(at(p['exit_decided_at'])-cutoff).total_seconds();self._save(p)
    except DATA_ERRORS as exc:self._alarm(p.get('id','?'),'tick.position',exc,n)
 def held_keys(self):
  with self.lock:return {p['instrument_key'] for p in self._positions(active=True) if p['state'] in EXPOSED} | {r['candidate']['instrument_key'] for r in self.reservations()}
 def held_pairs(self):
  """(symbol, side) of OPEN positions, for the source runner's selection re-check at each completed boundary."""
  with self.lock:return frozenset((p['symbol'],p['side']) for p in self._positions(active=True) if p['state']=='OPEN')
 def summary(self,now):
  with self.lock:
   accounts=self.accounts(now);return {'strategy':ID,'version':self.policy['version'],'config_hash':self.hash,'paper_only':True,'parameters_status':self.policy['status'],'quantity_rule':self.policy['quantity_rule'],'capital_limit':self.policy.get('capital_limit'),'accounts':accounts,'data_alarms':dict(self.alarms),'note':'Independent virtual accounts; never add as one funded portfolio. Quantity from the source runner; no capital cap. Fees are estimates. No automatic rule learning.'}
 def research(self,now):
  """Deterministic daily learning evidence. Descriptive only; NEVER writes or retunes a policy."""
  with self.lock:
   n=at(now);day=str(n.date());positions=self._positions();groups={}
   for p in positions:
    if p['state']!='EXITED':continue
    key=(p['config_hash'],p['method'],p['arm'],tuple(sorted(set(p['qualification'].get('credit_groups',[])))))
    g=groups.setdefault(key,{'n':0,'net':0,'wins':0,'losses':0});g['n']+=1;g['net']+=p['booked_net_pl'];g['wins']+=p['booked_net_pl']>0;g['losses']+=p['booked_net_pl']<0
   evidence=[{'config_hash':h,'method':m,'arm':a,'credit_groups':list(gg),**v,'net':round(v['net'],2),'conclusion':'INSUFFICIENT SAMPLE' if v['n']<30 else 'DESCRIPTIVE ONLY — independent forward review required'} for (h,m,a,gg),v in sorted(groups.items())]
   exits={}
   for p in positions:
    if p['state']=='EXITED' and p['exit_time'][:10]==day:exits[p.get('exit_reason','UNKNOWN')]=exits.get(p.get('exit_reason','UNKNOWN'),0)+1
   skipped=self.events('BOUNDARY_SKIPPED',day)
   return {'session':day,**self.summary(n),'scope':'Core only; independent paper accounts, not pooled. Model fees and observed quotes are not actual fills.',
     'today_entries':[p for p in positions if p['entry_session']==day],
     'today_exits':[p for p in positions if p['state']=='EXITED' and p['exit_time'][:10]==day],
     'exit_reasons_today':exits,
     'still_exposed':[p for p in positions if p['state'] in EXPOSED],
     'pending_entries':self.reservations(),'candidate_count':len(self.candidates(day)),
     'boundaries_skipped':len(skipped),'boundaries_skipped_detail':skipped[-50:],
     'data_alarms_today':self.events('DATA_ALARM',day)[-50:],
     'groups':evidence,'learning':'Reports only. Changes require a NEW policy version; existing positions retain their own configuration.'}

 def record_bars(self,records):
  with self.lock,self.db:
   self.db.execute("CREATE TABLE IF NOT EXISTS core_bar_versions(symbol TEXT,start TEXT,revision INT,available_at TEXT,payload TEXT,PRIMARY KEY(symbol,start,revision))")
   self.db.executemany("INSERT OR IGNORE INTO core_bar_versions VALUES(?,?,?,?,?)",[(r['symbol'],stamp(r['start']),r['revision'],stamp(r['available_at']),encode(r)) for r in records])
 def record_sources(self,sources,now):
  """Source runner rule/implementation hashes are EVIDENCE, not account identity (M3). Logged once per distinct set."""
  with self.lock,self.db:
   h=digest(sources);sid=self.hash+':sources:'+h
   if not self.db.execute('SELECT 1 FROM core_batches WHERE id=?',(sid,)).fetchone():
    self.db.execute('INSERT INTO core_batches VALUES(?,?)',(sid,stamp(now)));self._event('SOURCE_VERSIONS',sid,sources,now)

 def cancel_reservations(self,now,reason):
  with self.lock,self.db:
   for r in self.reservations():
    self._event('ENTRY_CANCELLED',r['id'],{'reason':reason},now)
   self.db.execute('DELETE FROM core_reservations')
