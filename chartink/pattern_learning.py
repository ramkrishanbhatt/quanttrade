"""Continuous descriptive pattern logging. No live-rule promotion or broker actions."""
import snapshot_store
import json,sqlite3,hashlib,statistics
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

def observation(c):
    """Features and outcome of one recorded call (entry/exit evidence only; never a hindsight gainer list)."""
    entry=c.get('entry_time')
    if not entry:return None
    t=datetime.fromisoformat(entry).astimezone(ZoneInfo('Asia/Kolkata'));bucket='09:20–10:00' if t.hour<10 else '10:00–12:00' if t.hour<12 else '12:00–14:00' if t.hour<14 else '14:00+'
    features=dict(version=c.get('rules_version'),config_hash=c.get('config_hash'),side=c.get('side'),families=sorted(c.get('families',[])),time_bucket=bucket,groups_won=(c.get('group_scoring') or {}).get('groups_won'),winning_groups=sorted(g['name'] for g in (c.get('group_scoring') or {}).get('groups',[]) if g['passed']))
    pattern=hashlib.sha256(json.dumps(features,sort_keys=True).encode()).hexdigest()
    closed=bool(c.get('return_frozen'));ret=c.get('gain_since_entry_pct') if closed else None
    outcome='WINNER' if closed and ret is not None and ret>0 else 'LOSER' if closed and ret is not None and ret<0 else 'FLAT' if closed and ret==0 else 'UNRESOLVED'
    obs=dict(features,session=c.get('session_date'),symbol=c.get('symbol'),entry_time=entry,entry_price=c.get('entry_ltp'),outcome=outcome,return_pct=ret,exit_time=c.get('exit_signal_time'),mfe=c.get('mfe_pct'),mae=c.get('mae_pct'),stale=c.get('quote_stale'),protection=c.get('profit_protection_reached',False),features_at_entry=c.get('entry_technical'))
    return pattern,obs

def summarise(grouped):
    patterns=[]
    for pattern,rows in grouped.items():
        closed=[r for r in rows if r['return_pct'] is not None];returns=[r['return_pct'] for r in closed];sessions=len({r['session'] for r in rows})
        p={k:rows[0][k] for k in ('version','side','families','time_bucket','groups_won')}
        closed_sessions=len({r['session'] for r in closed})
        p.update(winning_groups=rows[0]['winning_groups'],closed_sessions=closed_sessions,n=len(rows),closed_n=len(closed),unresolved_n=len(rows)-len(closed),sessions=sessions,winners=sum(r['outcome']=='WINNER' for r in closed),losers=sum(r['outcome']=='LOSER' for r in closed),positive_closed_pct=100*sum(v>0 for v in returns)/len(returns) if returns else None,mean_closed_pct=statistics.mean(returns) if returns else None,median_closed_pct=statistics.median(returns) if returns else None,protection_n=sum(bool(r['protection']) for r in rows),status='REVIEW SAMPLE' if closed_sessions>=10 else 'INSUFFICIENT CLOSED SESSIONS',auto_promote=False)
        if any('_sources' in r for r in rows):
            p.update(archive_n=sum('archive' in r.get('_roles',()) for r in rows),live_n=sum('live' in r.get('_roles',()) for r in rows))
        patterns.append((pattern,p))
    return patterns

def learn(root):
    """Live calls are recorded into the live DB as before. With an evidence_sources.json next to the DB, the returned
    patterns are computed over archive + live through the read-only registry (deduplicated by session/config/side/
    symbol; conflicting copies excluded and listed); archive calls are never written into the live DB."""
    root=Path(root);registry=root/'evidence_sources.json'
    with snapshot_store.connect(root/'quanttrade_evidence.sqlite3') as db:
        db.execute('CREATE TABLE IF NOT EXISTS learned_call_outcomes(id TEXT PRIMARY KEY,session TEXT,version TEXT,side TEXT,pattern TEXT,payload TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS learned_patterns(pattern TEXT PRIMARY KEY,payload TEXT)')
        has_calls=db.execute("SELECT 1 FROM sqlite_master WHERE name='architecture_calls'").fetchone()
        for raw, in (db.execute('SELECT payload FROM architecture_calls').fetchall() if has_calls else []):
            c=json.loads(raw);o=observation(c)
            if not o:continue
            identity=json.dumps([c['session_date'],c.get('config_hash'),c['side'],c['symbol']])
            db.execute('INSERT OR REPLACE INTO learned_call_outcomes VALUES(?,?,?,?,?,?)',(identity,c['session_date'],c['rules_version'],c['side'],o[0],json.dumps(o[1])))
        live={}
        for pattern,raw in db.execute('SELECT pattern,payload FROM learned_call_outcomes'):
            live.setdefault(pattern,[]).append(json.loads(raw))
        live_patterns=summarise(live)
        for pattern,p in live_patterns:  # the live table describes live evidence only
            db.execute('INSERT OR REPLACE INTO learned_patterns VALUES(?,?)',(pattern,json.dumps(p)))
    if registry.exists():
        import evidence_sources
        usable,sources=evidence_sources.calls_for(evidence_sources.load_registry(registry))
        grouped={}
        for x in usable:
            o=observation(json.loads(x['payload']))
            if not o:continue
            roles=sorted({p['role'] for p in x['_provenance']})
            grouped.setdefault(o[0],[]).append(dict(o[1],_sources=[p['source'] for p in x['_provenance']],_roles=roles,historical=x['_historical']))
        patterns=[p for _,p in summarise(grouped)]
        if not has_calls and not usable:return {'patterns':[],'observations':0,'sources':sources}
    else:
        if not has_calls:return {'patterns':[],'observations':0,'sources':dict(mode='LIVE ONLY (no evidence_sources.json)')}
        patterns=[p for _,p in live_patterns];sources=dict(mode='LIVE ONLY (no evidence_sources.json)')
    return dict(observations=sum(p['n'] for p in patterns),patterns=sorted(patterns,key=lambda p:(p['closed_n'],p['n']),reverse=True),
        method='Recorded observed exits; unresolved excluded; overlapping rules/symbols not independent trades; before costs',
        sources=sources,auto_promote=False)

if __name__=='__main__':
    root=Path(__file__).resolve().parent;result=learn(root)
    output=root/'output'/'continuous_patterns.json';output.parent.mkdir(exist_ok=True);tmp=output.with_suffix('.tmp');tmp.write_text(json.dumps(result,indent=2));tmp.replace(output)
    print(output)
