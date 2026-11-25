"""Local EOD summary: reads the ledger read-only and writes a compact summary.json (< 2 KB) for LLM analysis.

Usage: python generate_daily_summary.py [--db quanttrade_evidence.sqlite3] [--session YYYY-MM-DD] [--out summary.json]
Simulated, gross, pre-cost observations only. Not a profitability claim; no raw snapshots are read.
"""
import argparse,json,sqlite3,statistics,sys
from collections import Counter
from datetime import datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
IST=ZoneInfo('Asia/Kolkata');LIMIT=2048

def connect(path):
    return sqlite3.connect('file:%s?mode=ro'%Path(path).resolve(),uri=True,timeout=5)

def has(db,name):return db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(name,)).fetchone() is not None

def build(db,session,calls=None,sources=None):
    """db: live evidence DB (may be None when calls come from the registry and no live DB exists yet)."""
    versions=Counter()
    if calls is None:
        if db is None or not has(db,'architecture_calls'):return dict(session=session,error='NO_LEDGER')
        calls=[]
        for h,side,symbol,raw in db.execute('SELECT hash,side,symbol,payload FROM architecture_calls WHERE session=?',(session,)):
            c=json.loads(raw);c['_hash']=h;calls.append(c)
    for c in calls:versions[c.get('rules_version','?')]+=1
    closed=[c for c in calls if c.get('return_frozen')]
    rs=[];pcts=[]
    for c in closed:
        g=c.get('gain_since_entry_pct');risk=c.get('risk_pct')
        if g is None:continue
        pcts.append(g)
        if risk:rs.append(g/risk)
    wins=sum(1 for g in pcts if g>0)
    ambiguous=sum(1 for c in closed if c.get('ambiguous_same_snapshot'))
    blockers=Counter()
    if db is None:pass
    elif has(db,'admission_funnel'):
        # admission_funnel.observed is UTC ISO; session day is the IST date. Range on the primary key, no full scan.
        start=datetime.fromisoformat(session).replace(tzinfo=IST);end=start+timedelta(days=1)
        for (raw,) in db.execute('SELECT blockers_json FROM admission_funnel WHERE observed>=? AND observed<?',(start.astimezone(timezone.utc).isoformat(),end.astimezone(timezone.utc).isoformat())):
            blockers.update(json.loads(raw or '[]'))
    elif has(db,'alert_discoveries'):  # noqa: legacy fallback
        for (raw,) in db.execute('SELECT payload FROM alert_discoveries WHERE session=?',(session,)):
            blockers.update(json.loads(raw).get('assessment',{}).get('entry_blockers',[]))
    patterns=Counter()
    for c in calls:
        key='+'.join(sorted(a[:12] for a in c.get('families',[])))+'|'+c.get('side','?')
        patterns[key]+=1
    pat_stats={}
    for c in closed:
        key='+'.join(sorted(a[:12] for a in c.get('families',[])))+'|'+c.get('side','?')
        pat_stats.setdefault(key,[]).append(c.get('gain_since_entry_pct') or 0)
    top=[dict(p=k,n=n,avg=round(statistics.fmean(pat_stats[k]),2) if k in pat_stats else None) for k,n in patterns.most_common(3)]
    out=dict(session=session,rules=sorted(versions)[:1] if versions else [],
        calls=len(calls),long=sum(c.get('side')=='long' for c in calls),short=sum(c.get('side')=='short' for c in calls),
        closed=len(pcts),open_unresolved=len(calls)-len(closed),
        win_rate_pct=round(100*wins/len(pcts),1) if pcts else None,
        avg_R=round(statistics.fmean(rs),2) if rs else None,
        avg_pct=round(statistics.fmean(pcts),3) if pcts else None,
        ambiguous_stop_first=ambiguous,
        active_blockers=[[k,n] for k,n in blockers.most_common(5)],
        top_patterns=top,
        evidence=evidence(db,session) if db is not None else dict(status='WAITING FOR FIRST CAPTURE',incidents=[]),
        sources=sources or dict(mode='SINGLE DB'),
        limits=['simulated touches not fills','gross pre-cost','n=%d correlated calls'%len(calls),'UNVALIDATED edge'])
    return out

def evidence(db,session):
    """Storage completeness of the derived logs (evidence_budget); INCOMPLETE is never reported as success."""
    import evidence_budget
    st=evidence_budget.evidence_status(db,session)
    f=st['files']
    return dict(status=st['status'],incidents=sorted({i['kind'] for i in st['incidents']}),
        blocker_basis='decision states (repeats of an unchanged decision counted once), not polls',policy=st['identity']['policy_version'],
        derived_payload_bytes=f['derived_payload_bytes'],db_bytes=f['db_bytes'],wal_bytes=f['wal_bytes'])

def shrink(out):
    # Keep every limitation; trim detail lists first if over budget.
    for key,n in (('top_patterns',2),('active_blockers',3),('top_patterns',1),('active_blockers',2)):
        if len(json.dumps(out,separators=(',',':')))<=LIMIT:break
        if out.get(key) is not None:out[key]=out[key][:n]
    return out

def main(argv=None):
    ap=argparse.ArgumentParser();ap.add_argument('--db');ap.add_argument('--sources',help='evidence_sources.json (archive + live, read-only)');ap.add_argument('--session');ap.add_argument('--out',default='summary.json')
    a=ap.parse_args(argv)
    session=a.session or datetime.now(IST).date().isoformat()
    registry=a.sources or (None if a.db else (Path(__file__).with_name('evidence_sources.json') if Path(__file__).with_name('evidence_sources.json').exists() else None))
    if registry:
        import evidence_sources
        reg=evidence_sources.load_registry(registry)
        usable,prov=evidence_sources.calls_for(reg,where='session=?',params=(session,),max_rows=20000)
        calls=[dict(json.loads(x['payload']),_hash=x['hash']) for x in usable]
        compact=dict(mode='REGISTRY',by_source=prov['by_source'],historical=prov['historical'],conflicts_excluded=prov['conflicts_excluded'],truncated=prov['truncated'])
        live=next((s for s in reg['sources'] if s['role']=='live'),None)
        db=evidence_sources.connect(live) if live else None
        try:
            out=build(db,session,calls,compact)
            if calls and prov['historical']==len(calls) and not prov['by_source'].get('live'):
                # archive-only session: the per-poll funnel was excluded from the archive, so blockers are unknown, not zero
                out.update(active_blockers=None,evidence=dict(status='ARCHIVED SESSION: derived per-poll logs excluded from archive (recoverability PARTIAL)',incidents=[]))
            out=shrink(out)
        finally:
            if db is not None:db.close()
    else:
        with connect(a.db or 'quanttrade_evidence.sqlite3') as db:out=shrink(build(db,session))
    text=json.dumps(out,separators=(',',':'))
    if len(text.encode())>LIMIT:raise SystemExit('summary exceeds %d bytes: %d'%(LIMIT,len(text.encode())))
    Path(a.out).write_text(text);print('%s: %d bytes'%(a.out,len(text.encode())));return out

if __name__=='__main__':main()
