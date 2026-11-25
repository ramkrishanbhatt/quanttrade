"""Read-only union of the live evidence DB and registered archives (evidence_sources.json).

- Archives open with mode=ro&immutable=1; the live DB with mode=rw + query_only (a missing live DB is reported as
  WAITING FOR FIRST CAPTURE and is never created). Nothing here writes, ATTACHes or copies an archive into live.
- Rows keep their stored columns (original timestamps, payloads) and gain _provenance [{source, role, sha256}].
- De-duplication is by the caller's stable identity key (e.g. session, config hash, side, symbol). The same identity
  with identical content collapses to one row with several provenance entries; with different content every variant
  is returned with _conflict=True.
- Archive rows are _historical=True and _active=False: an archived open call is history, never a live position.
- A table listed under the archive manifest's excluded_tables is MISSING, with its recorded range; never replayed."""
import hashlib,json,re,sqlite3
from pathlib import Path
from urllib.parse import quote

HERE=Path(__file__).resolve().parent
REGISTRY_PATH=HERE/'evidence_sources.json'
IDENT=re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}$')

def load_registry(path=None):
    path=Path(path or REGISTRY_PATH);reg=json.loads(path.read_text());base=path.parent
    for s in reg['sources']:
        s['_abs']=str((base/s['path']).resolve())
        if s.get('manifest'):s['_manifest_abs']=str((base/s['manifest']).resolve())
    live={s['_abs'] for s in reg['sources'] if s['role']=='live'}
    if any(s['role']=='archive' and s['_abs'] in live for s in reg['sources']):
        raise ValueError('an archive path is registered as the live DB')
    return reg

def connect(source):
    p=Path(source['_abs'])
    if source['role']=='archive':
        return sqlite3.connect(f'file:{quote(str(p))}?mode=ro&immutable=1',uri=True)
    if not p.exists():return None
    db=sqlite3.connect(f'file:{quote(str(p))}?mode=rw',uri=True,timeout=30)
    db.execute('PRAGMA query_only=ON')
    return db

def file_sha256(path,chunk=8<<20):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while b:=f.read(chunk):h.update(b)
    return h.hexdigest()

def verify(source,full_hash=False):
    """Existence, size and (on request, ~30 s per 10 GB) the archive's own SHA-256 against the registry."""
    p=Path(source['_abs']);out=dict(id=source['id'],exists=p.exists(),bytes=p.stat().st_size if p.exists() else None)
    out['sha256_status']='NOT CHECKED'
    if full_hash and p.exists() and source.get('sha256'):
        out['sha256_status']='VERIFIED' if file_sha256(p)==source['sha256'] else 'MISMATCH'
    return out

def _excluded(source,table):
    m=source.get('_manifest_abs')
    if not m or not Path(m).exists():return None
    return json.loads(Path(m).read_text()).get('excluded_tables',{}).get(table)

MAX_ROWS=50000

def read(table,key,columns='*',where='',params=(),registry=None,max_rows=MAX_ROWS):
    """Rows of `table` from every registered source, de-duplicated by `key` (tuple of column names).
    Bounded: at most max_rows rows are read in total; beyond that the result is truncated=True and the source that
    hit the bound says TRUNCATED. Callers must treat a truncated read as incomplete, never as the whole history."""
    for name in (table,*key):
        if not IDENT.match(name):raise ValueError(f'invalid identifier {name!r}')
    if columns!='*' and not all(IDENT.match(c) for c in columns):raise ValueError('invalid column')
    reg=registry or load_registry()
    sql=f'SELECT {columns if columns=="*" else ",".join(columns)} FROM {table}'+(f' WHERE {where}' if where else '')
    status={};merged={};order=[];total=0;truncated=False
    for s in reg['sources']:
        if truncated:
            status[s['id']]=dict(status='NOT READ (row bound reached earlier)');continue
        excl=_excluded(s,table) if s['role']=='archive' else None
        if excl is not None:
            status[s['id']]=dict(status='MISSING (excluded from archive)',**excl);continue
        db=connect(s)
        if db is None:
            status[s['id']]=dict(status='WAITING FOR FIRST CAPTURE');continue
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                status[s['id']]=dict(status='TABLE ABSENT');continue
            db.row_factory=sqlite3.Row;n=0
            for r in db.execute(sql+' LIMIT ?',(*params,max_rows-total+1)):
                if total>=max_rows:truncated=True;break
                row=dict(r);n+=1;total+=1
                ident=tuple(row[k] for k in key)
                content=json.dumps(row,sort_keys=True,default=str)
                prov=dict(source=s['id'],role=s['role'],sha256=s.get('sha256'))
                variants=merged.setdefault(ident,[])
                if ident not in order:order.append(ident)
                same=next((v for v in variants if v[0]==content),None)
                if same:same[1]['_provenance'].append(prov);continue
                hist=s['role']=='archive'
                variants.append((content,dict(row,_provenance=[prov],_historical=hist,_active=False if hist else None,_conflict=False)))
            status[s['id']]=dict(status=f'TRUNCATED at {max_rows} rows' if truncated else 'READ',rows=n)
        finally:db.close()
    rows=[];conflicts=0
    for ident in order:
        vs=merged[ident]
        if len(vs)>1:
            conflicts+=1
            for _,v in vs:v['_conflict']=True
        for _,v in vs:
            if not v['_historical'] and any(p['role']=='archive' for p in v['_provenance']):v['_historical']=True;v['_active']=False
            rows.append(v)
    return dict(table=table,key=list(key),rows=rows,conflicts=conflicts,sources=status,truncated=truncated,max_rows=max_rows)

CALL_KEY=('session','hash','side','symbol')

def calls_for(registry=None,where='',params=(),max_rows=MAX_ROWS):
    """architecture_calls across sources for EOD / Pattern Learning. Returns (usable, provenance): conflicting
    identities are excluded from `usable` and listed, never resolved by picking one."""
    r=read('architecture_calls',CALL_KEY,where=where,params=params,registry=registry,max_rows=max_rows)
    usable=[x for x in r['rows'] if not x['_conflict']]
    conflicted=sorted({tuple(x[k] for k in CALL_KEY) for x in r['rows'] if x['_conflict']})
    by_source={}
    for x in usable:
        for p in x['_provenance']:by_source[p['source']]=by_source.get(p['source'],0)+1
    return usable,dict(mode='REGISTRY',conflicts_excluded=len(conflicted),conflicted_identities=[list(i) for i in conflicted],
                       by_source=by_source,historical=sum(bool(x['_historical']) for x in usable),truncated=r['truncated'],
                       max_rows=r['max_rows'],sources=r['sources'])
