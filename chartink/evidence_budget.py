"""Bounded storage for derived per-poll evaluation logs (architecture_evaluations, admission_funnel).

Operational only: governed by storage_policy.json, never by rules.json, and never consulted by admission or exits.
- Identical polls: the first row of a decision state is written with its original timestamp; repeats only extend
  evidence_log_runs (first_observed, last_observed, repeat_count). A changed decision is always written.
  Individual repeat poll times are NOT stored; decision_history() returns intervals and never invents them.
- Outside 09:15-15:30 IST (+grace) no derived row is written; the poll is counted as off_session.
- Free disk is checked on EVERY poll (repeat and off-session included; cached per check_interval_s).
- Two separate per-session bounds: derived_payload_budget_mb_per_session (payload bytes of the derived rows) and
  metadata_budget_runs_per_session (evidence_log_runs rows). Neither is a bound on the DB file, which also holds the
  essential tables, indexes and page overhead, plus the -wal file; evidence_status() reports those sizes separately.
- A reached budget or low disk stops new derived rows (payload budget: the decision change is still recorded with
  payload_logged=0) and leaves an incident, so the session reports INCOMPLETE.
- SQLITE_FULL on a derived write is contained by a savepoint; if SQLite already rolled the transaction back the
  essential writes in it are gone, so EvidenceStorageError is raised instead of reporting success.
Essential tables (dashboard rows, calls, events, configs, snapshots, incidents) are never routed through here.
Every call touches primary keys only: no table scans, no VACUUM."""
import copy,hashlib,json,os,shutil,sqlite3,time
from datetime import datetime,timedelta,timezone
from pathlib import Path

IST=timezone(timedelta(hours=5,minutes=30))
HERE=Path(__file__).resolve().parent
POLICY_PATH=HERE/'storage_policy.json'
SCHEMA="""
CREATE TABLE IF NOT EXISTS evidence_log_runs(tbl TEXT,session TEXT,hash TEXT,side TEXT,symbol TEXT,first_observed TEXT,
  last_observed TEXT,fingerprint TEXT,repeat_count INTEGER,payload_logged INTEGER,PRIMARY KEY(tbl,session,hash,side,symbol,first_observed));
CREATE TABLE IF NOT EXISTS evidence_budget_usage(tbl TEXT,session TEXT,bytes INTEGER DEFAULT 0,rows INTEGER DEFAULT 0,
  repeats INTEGER DEFAULT 0,off_session INTEGER DEFAULT 0,dropped INTEGER DEFAULT 0,run_rows INTEGER DEFAULT 0,
  last_off_session TEXT,PRIMARY KEY(tbl,session));
CREATE TABLE IF NOT EXISTS evidence_incidents(session TEXT,tbl TEXT,kind TEXT,first_observed TEXT,last_observed TEXT,
  occurrences INTEGER,detail TEXT,policy_version TEXT,PRIMARY KEY(session,tbl,kind));
"""
USAGE_COLUMNS=('bytes','rows','repeats','off_session','dropped','run_rows','last_off_session')
_policy_cache={}
_disk_cache={}
_pending=[]  # incidents that could not be written because the transaction was lost

class EvidenceStorageError(RuntimeError):
    """A storage failure rolled back the capture transaction; the capture must not be reported as successful."""

class IncompatibleEvidenceError(RuntimeError):
    """Deduplicated (state-change-only) evaluations cannot feed a replay that assumes one row per poll."""

def load_policy(path=None):
    path=Path(path or POLICY_PATH)
    key=(str(path),path.stat().st_mtime_ns)
    if key not in _policy_cache:_policy_cache.clear();_policy_cache[key]=json.loads(path.read_text())
    return copy.deepcopy(_policy_cache[key])

def code_identity(path=None):
    """Separate code identity for this storage layer (chrome_capture_test has no git)."""
    p=load_policy(path)
    return dict(policy_version=p['policy_version'],module_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                policy_sha256=hashlib.sha256(Path(path or POLICY_PATH).read_bytes()).hexdigest())

def session_of(observed):
    return datetime.fromisoformat(observed).astimezone(IST).date().isoformat()

def _bounds(t,policy):
    s=policy['session_ist'];h,m=map(int,s['start'].split(':'));eh,em=map(int,s['end'].split(':'))
    start=t.replace(hour=h,minute=m,second=0,microsecond=0)
    return start,t.replace(hour=eh,minute=em,second=0,microsecond=0)+timedelta(minutes=s.get('grace_minutes',0))

def in_session(observed,policy):
    t=datetime.fromisoformat(observed).astimezone(IST);start,end=_bounds(t,policy)
    return t.weekday()<5 and start<=t<=end

def after_session(observed,policy):
    t=datetime.fromisoformat(observed).astimezone(IST)
    return t>_bounds(t,policy)[1]

def fingerprint(decision,volatile):
    d=copy.deepcopy(decision)
    for path in volatile:
        parent=d
        for part in path.split('.')[:-1]:
            parent=parent.get(part) if isinstance(parent,dict) else None
            if parent is None:break
        if isinstance(parent,dict):parent.pop(path.split('.')[-1],None)
    return hashlib.sha256(json.dumps(d,sort_keys=True,default=str).encode()).hexdigest()

def ensure_schema(db):
    for stmt in SCHEMA.strip().split(';'):
        if stmt.strip():db.execute(stmt)
    try:db.execute('SELECT run_rows,last_off_session FROM evidence_budget_usage LIMIT 0')
    except sqlite3.OperationalError:  # table from storage-2026-10-27.1
        db.execute('ALTER TABLE evidence_budget_usage ADD COLUMN run_rows INTEGER DEFAULT 0')
        db.execute('ALTER TABLE evidence_budget_usage ADD COLUMN last_off_session TEXT')

def _incident(db,session,tbl,kind,observed,detail,policy):
    db.execute('INSERT INTO evidence_incidents VALUES(?,?,?,?,?,1,?,?) ON CONFLICT(session,tbl,kind) DO UPDATE SET '
               'last_observed=excluded.last_observed,occurrences=occurrences+1,detail=excluded.detail',
               (session,tbl,kind,observed,observed,detail,policy['policy_version']))

def _bump(db,tbl,session,set_=None,**inc):
    db.execute('INSERT OR IGNORE INTO evidence_budget_usage(tbl,session) VALUES(?,?)',(tbl,session))
    parts=[f'{k}={k}+?' for k in inc]+[f'{k}=?' for k in (set_ or {})]
    db.execute('UPDATE evidence_budget_usage SET '+','.join(parts)+' WHERE tbl=? AND session=?',(*inc.values(),*(set_ or {}).values(),tbl,session))

def _usage_row(db,tbl,session):
    r=db.execute('SELECT '+','.join(USAGE_COLUMNS)+' FROM evidence_budget_usage WHERE tbl=? AND session=?',(tbl,session)).fetchone()
    return dict(zip(USAGE_COLUMNS,r)) if r else dict.fromkeys(USAGE_COLUMNS,0)

def disk_level(path,policy,disk_usage=None):
    """'OK' | 'WARN' | 'CRITICAL' | 'UNKNOWN'. Cached per check_interval_s unless a disk_usage function is injected."""
    d=policy['disk'];now=time.monotonic()
    if disk_usage is None:
        hit=_disk_cache.get(str(path))
        if hit and now-hit[0]<d.get('check_interval_s',60):return hit[1]
    try:free=(disk_usage or shutil.disk_usage)(str(path)).free/1024**3
    except OSError:level='UNKNOWN'
    else:level='CRITICAL' if free<d['critical_free_gb'] else 'WARN' if free<d['warn_free_gb'] else 'OK'
    if disk_usage is None:_disk_cache[str(path)]=(now,level)
    return level

def _db_file(db):
    try:return db.execute('PRAGMA database_list').fetchone()[2] or None
    except (sqlite3.Error,AttributeError,TypeError):return None

def _check_disk(db,table,session,observed,policy,disk_usage):
    f=_db_file(db);level=disk_level(Path(f).parent if f else HERE,policy,disk_usage)
    if level=='WARN':_incident(db,session,table,'LOW_DISK_WARNING',observed,f"free < {policy['disk']['warn_free_gb']} GB",policy)
    elif level=='UNKNOWN':_incident(db,session,table,'DISK_STATE_UNKNOWN',observed,'free space could not be read',policy)
    elif level=='CRITICAL':_incident(db,session,table,'LOW_DISK_CRITICAL',observed,f"free < {policy['disk']['critical_free_gb']} GB: new derived rows suspended",policy)
    return level

def log_derived(db,table,values,observed,digest,side,symbol,decision,policy=None,disk_usage=None):
    """Write one derived row unless it repeats the current decision state. Returns
    WRITTEN | REPEAT | OFF_SESSION | BUDGET | METADATA_BUDGET | LOW_DISK | STORAGE_FULL."""
    policy=policy or load_policy()
    if table not in policy['tables']:raise ValueError(f'{table} is not a governed derived table')
    cfg=policy['tables'][table];session=session_of(observed)
    ensure_schema(db)
    level=_check_disk(db,table,session,observed,policy,disk_usage)
    if not in_session(observed,policy):
        _bump(db,table,session,set_=dict(last_off_session=observed),off_session=1);return 'OFF_SESSION'
    fp=fingerprint(decision,cfg.get('volatile_keys',[]))
    cur=db.execute('SELECT first_observed,fingerprint FROM evidence_log_runs WHERE tbl=? AND session=? AND hash=? AND side=? AND symbol=? '
                   'ORDER BY first_observed DESC LIMIT 1',(table,session,digest,side,symbol)).fetchone()
    if cur and cur[1]==fp:  # in-place update: no growth, allowed at every disk level
        db.execute('UPDATE evidence_log_runs SET last_observed=?,repeat_count=repeat_count+1 WHERE tbl=? AND session=? AND hash=? AND side=? AND symbol=? AND first_observed=?',
                   (observed,table,session,digest,side,symbol,cur[0]))
        _bump(db,table,session,repeats=1);return 'REPEAT'
    used=_usage_row(db,table,session)
    if used['run_rows']>=cfg['metadata_budget_runs_per_session']:
        _incident(db,session,table,'METADATA_BUDGET_REACHED',observed,f"{cfg['metadata_budget_runs_per_session']} decision runs: new states no longer tracked",policy)
        _bump(db,table,session,dropped=1);return 'METADATA_BUDGET'
    size=sum(len(v) if isinstance(v,str) else 8 for v in values)
    outcome='LOW_DISK' if level=='CRITICAL' else 'WRITTEN'
    if outcome=='WRITTEN' and used['bytes']+size>cfg['derived_payload_budget_mb_per_session']*1024*1024:
        _incident(db,session,table,'BUDGET_REACHED',observed,f"derived payload budget {cfg['derived_payload_budget_mb_per_session']} MB reached: payload rows stopped",policy)
        outcome='BUDGET'
    if outcome=='WRITTEN':
        db.execute('SAVEPOINT evidence_budget')
        try:
            db.execute(f'INSERT OR IGNORE INTO {table} VALUES({",".join("?"*len(values))})',values)
        except sqlite3.OperationalError as error:
            if 'full' not in str(error).lower():raise
            if not db.in_transaction:
                _pending.append(dict(session=session,tbl=table,kind='TRANSACTION_ROLLED_BACK',observed=observed,detail=str(error)))
                print('EVIDENCE STORAGE FAILURE: transaction rolled back:',error,flush=True)
                raise EvidenceStorageError(str(error)) from error
            db.execute('ROLLBACK TO evidence_budget');db.execute('RELEASE evidence_budget')
            _incident(db,session,table,'STORAGE_FULL',observed,str(error),policy)
            print('EVIDENCE STORAGE FULL: derived row skipped:',error,flush=True)
            outcome='STORAGE_FULL'
        else:
            db.execute('RELEASE evidence_budget')
            _bump(db,table,session,bytes=size,rows=1)
    if outcome!='WRITTEN':_bump(db,table,session,dropped=1)
    if outcome in ('LOW_DISK','STORAGE_FULL'):
        # critical disk / contained SQLITE_FULL: a new state adds no metadata row either (the stream stays on its
        # previous state, so later polls of the new state are counted as dropped until space returns)
        return outcome
    db.execute('INSERT OR REPLACE INTO evidence_log_runs VALUES(?,?,?,?,?,?,?,?,1,?)',
               (table,session,digest,side,symbol,observed,observed,fp,int(outcome=='WRITTEN')))
    _bump(db,table,session,run_rows=1)
    return outcome

class Bounded(list):
    truncated=False

def decision_history(db,table,session,digest=None,side=None,symbol=None,max_rows=10000):
    """Decision intervals of a deduplicated stream: first_observed/last_observed/repeat_count as stored.
    The individual repeat poll times were never stored and are not reconstructed."""
    if table not in load_policy()['tables']:raise ValueError(table)
    out=Bounded()
    if not _has(db,'evidence_log_runs'):return out
    sql='SELECT session,hash,side,symbol,first_observed,last_observed,repeat_count,payload_logged FROM evidence_log_runs WHERE tbl=? AND session=?'
    args=[table,session]
    for col,val in (('hash',digest),('side',side),('symbol',symbol)):
        if val is not None:sql+=f' AND {col}=?';args.append(val)
    cols=[r[1] for r in db.execute(f'PRAGMA table_info({table})')]
    for r in db.execute(sql+' ORDER BY hash,side,symbol,first_observed LIMIT ?',(*args,max_rows+1)):
        if len(out)==max_rows:out.truncated=True;break
        sess,h,sd,sym,first,last,n,logged=r
        row=db.execute(f'SELECT * FROM {table} WHERE observed=? AND hash=? AND side=? AND symbol=?',(first,h,sd,sym)).fetchone() if logged else None
        rowd=dict(zip(cols,row)) if row else None
        out.append(dict(session=sess,hash=h,side=sd,symbol=sym,first_observed=first,last_observed=last,repeat_count=n,
            poll_times='NOT RECORDED: only first and last observed are stored',
            payload=(rowd.get('payload') if 'payload' in rowd else json.dumps(rowd)) if rowd else None,
            payload_status='LOGGED' if rowd else 'NOT LOGGED (budget, disk or storage failure; see incidents)'))
    return out

def assert_poll_complete(db,table,session_from,session_to=None):
    """Raise IncompatibleEvidenceError if any session in [session_from, session_to] was written deduplicated."""
    if not _has(db,'evidence_log_runs'):return
    sql='SELECT session FROM evidence_log_runs WHERE tbl=? AND session>=?'+(' AND session<=?' if session_to else '')+' LIMIT 1'
    hit=db.execute(sql,(table,session_from,session_to) if session_to else (table,session_from)).fetchone()
    if hit:
        raise IncompatibleEvidenceError(f'{table} for session {hit[0]} is deduplicated (one row per decision state, '
            'not per poll). This replay assumes one row per poll and has not been tested on deduplicated data.')

def pending_incidents():
    return list(_pending)

def clear_pending():
    """Process-level; call only after the pending incidents have been reported."""
    _pending.clear()

def _has(db,name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None

def usage(db,session):
    if not _has(db,'evidence_budget_usage'):return {}
    ensure_schema_readonly=[r[1] for r in db.execute('PRAGMA table_info(evidence_budget_usage)')]
    cols=[c for c in USAGE_COLUMNS if c in ensure_schema_readonly]
    return {r[0]:dict(zip(cols,r[1:])) for r in db.execute('SELECT tbl,'+','.join(cols)+' FROM evidence_budget_usage WHERE session=?',(session,))}

def storage_files(db,session=None):
    """Actual file sizes, reported apart from the derived-payload accounting."""
    f=_db_file(db)
    size=lambda p:os.path.getsize(p) if p and os.path.exists(p) else None
    payload=sum(u.get('bytes') or 0 for u in usage(db,session).values()) if session else None
    return dict(path=f,db_bytes=size(f),wal_bytes=size(f and f+'-wal'),shm_bytes=size(f and f+'-shm'),derived_payload_bytes=payload,
                note='derived_payload_bytes counts only the governed derived rows of this session; db/wal sizes are the whole files')

def evidence_status(db,session,policy=None):
    """COMPLETE | INCOMPLETE | NO IN-SESSION EVIDENCE | UNVERIFIED | WAITING FOR FIRST CAPTURE.
    Any incident (or unwritten pending incident) is INCOMPLETE; skipped off-session polls never make a session COMPLETE."""
    policy=policy or load_policy()
    incidents=[]
    if _has(db,'evidence_incidents'):
        cols=('session','tbl','kind','first_observed','last_observed','occurrences','detail','policy_version')
        incidents=[dict(zip(cols,r)) for r in db.execute('SELECT '+','.join(cols)+' FROM evidence_incidents WHERE session=?',(session,))]
    incidents+=[dict(i,occurrences=1) for i in _pending if i['session']==session]
    u=usage(db,session)
    in_session_activity=sum((x.get('rows') or 0)+(x.get('repeats') or 0)+(x.get('dropped') or 0) for x in u.values())
    late=any(x.get('last_off_session') and after_session(x['last_off_session'],policy) for x in u.values())
    captured=_has(db,'browser_snapshots') and db.execute('SELECT 1 FROM browser_snapshots LIMIT 1').fetchone() is not None
    if incidents:status='INCOMPLETE'
    elif in_session_activity:status='COMPLETE'
    elif late:status='NO IN-SESSION EVIDENCE'
    elif captured and not _has(db,'evidence_budget_usage'):status='UNVERIFIED'  # evidence written before this layer existed
    else:status='WAITING FOR FIRST CAPTURE'
    return dict(status=status,session=session,scope='derived-log storage only; feed and data gaps are reported separately',
                incidents=incidents,usage=u,files=storage_files(db,session),identity=code_identity())

def status_for_path(path,session):
    path=Path(path)
    if not path.exists() or path.stat().st_size==0:
        return dict(status='WAITING FOR FIRST CAPTURE',session=session,incidents=[],usage={},
                    files=dict(path=str(path),db_bytes=None,wal_bytes=None,shm_bytes=None,derived_payload_bytes=None),identity=code_identity())
    from urllib.parse import quote
    db=sqlite3.connect(f'file:{quote(str(path.resolve()))}?mode=rw',uri=True,timeout=30)
    try:
        db.execute('PRAGMA query_only=ON');return evidence_status(db,session)
    finally:db.close()

def prune_derived(db,table,keep_sessions,today,dry_run=True):
    """Plan (and only with dry_run=False, perform) removal of derived rows older than keep_sessions IST dates.
    Range on the leading primary-key column; never called automatically."""
    if table not in load_policy()['tables']:raise ValueError(table)
    day=datetime.fromisoformat(today).date()-timedelta(days=keep_sessions-1)
    cutoff=datetime(day.year,day.month,day.day,tzinfo=IST).astimezone(timezone.utc).isoformat()
    n=db.execute(f'SELECT COUNT(*) FROM {table} WHERE observed<?',(cutoff,)).fetchone()[0]
    if not dry_run:db.execute(f'DELETE FROM {table} WHERE observed<?',(cutoff,))
    return dict(table=table,cutoff_utc=cutoff,rows=n,dry_run=dry_run)
