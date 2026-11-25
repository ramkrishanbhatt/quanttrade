"""2x2 paper comparison for the v20.2 changes (research only; read-only on the evidence DB).

Parent: v20.1 shadow (rules_shadow.json, hash 3ef8b2...). Factors, each from v20.2 and nothing else:
  C = alert_first.correlated_credit_groups (BREAKOUT + VOLUME BLAST count as ONE confirmation credit)
  T = <side>.first_new_call_ist 09:45 (no new call before 09:45 IST)
Cells: P (parent), C, T, CT (= v20.2 combined).

Stream: the parent's own point-in-time evaluations (architecture_evaluations for the v20.1 hash), so every cell sees the
same captured opportunities. A filtered observation does not end the symbol: a later observation of the same
symbol/side may qualify (Chartink has no per-bucket/day cap, so that is the only replacement path). Entry checks reuse
shadow_replay.qualifies (real evaluate(), coverage, liquidity, entry safety, age, cutoff) and exits reuse
architecture_strategy.advance over later captured rows. Truncated-alert coverage is NOT bypassed (COVERAGE blocks).
Usage: python3 ab_credit_time_replay.py --session 2026-10-21 [--out output/ab_credit_time_<session>.json]
"""
import argparse,collections,copy,json,sqlite3
from datetime import datetime,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from alert_first_strategy import credits,excluded_instruments
from shadow_replay import lower,qualifies,run_variant,summarise
from evidence_budget import assert_poll_complete
IST=ZoneInfo('Asia/Kolkata');UTC=ZoneInfo('UTC');ROOT=Path(__file__).resolve().parent
PARENT_HASH='3ef8b2a3c1938e9a85f08c5dc1bd97054eaba3d6a11cbbce799b8733f36ed148'

def load(db,session,h):
    d=datetime.fromisoformat(session).replace(tzinfo=IST)
    start,end=d.astimezone(UTC).isoformat(),(d+timedelta(days=1)).astimezone(UTC).isoformat()
    assert_poll_complete(db,'architecture_evaluations',session,session)  # one row per poll assumed; untested on deduplicated data
    obs=collections.defaultdict(list)
    for o,side,sym,p in db.execute('SELECT observed,side,symbol,payload FROM architecture_evaluations WHERE hash=? AND observed>=? AND observed<? ORDER BY observed',(h,start,end)):
        obs[o].append((side,sym,json.loads(p)))
    prices=collections.defaultdict(dict)
    for cap,sym,fam,cols in db.execute('SELECT captured_at_utc,symbol,scanner_family,columns_json FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<? ORDER BY captured_at_utc',(start,end)):
        r=prices[sym].get(cap)
        if r is None:prices[sym][cap]=r=[lower(json.loads(cols)),set()]
        r[1].add(fam)
    vb=collections.defaultdict(list)
    for sym,fam,trig,fc in db.execute('SELECT symbol,family,triggered,first_captured FROM captured_alert_baseline WHERE session=?',(session,)):
        vb[(sym,fam)].append((trig,fc))
    return obs,prices,vb

def cells(parent,v202):
    groups=v202['alert_first']['correlated_credit_groups'];t={s:v202[s]['first_new_call_ist'] for s in ('long','short')}
    out=[]
    for name,c_on,t_on in (('P parent v20.1',0,0),('C credit-merge only',1,0),('T 09:45 only',0,1),('CT combined (=v20.2 changes)',1,1)):
        cfg=copy.deepcopy(parent);cfg['_name']=name;cfg['_x']={};cfg['_cell']=dict(credit=bool(c_on),time=bool(t_on))
        if c_on:cfg['alert_first']['correlated_credit_groups']=groups
        if t_on:
            for s in t:cfg[s]['first_new_call_ist']=t[s]
        out.append(cfg)
    return out

def filtered(cfg,obs,stats):
    """Cell-specific gates on the shared stream (the two v20.2 changes; everything else is qualifies())."""
    cell=cfg['_cell'];out={}
    for o,items in obs.items():
        hhmm=datetime.fromisoformat(o).astimezone(IST).strftime('%H:%M');keep=[]
        for side,sym,p in items:
            if cell['time'] and hhmm<cfg[side]['first_new_call_ist']:
                stats['BEFORE_FIRST_NEW_CALL_TIME']+=1;continue
            if cell['credit'] and len(credits(p.get('families',[]),cfg['alert_first']))<2:
                stats['CONFLUENCE_AFTER_CREDIT_MERGE']+=1;continue
            keep.append((side,sym,p))
        if keep:out[o]=keep
    return out

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--session',required=True);ap.add_argument('--db',default=str(ROOT/'quanttrade_evidence.sqlite3'));ap.add_argument('--out')
    a=ap.parse_args();db=sqlite3.connect(f'file:{a.db}?mode=ro',uri=True);db.execute('PRAGMA query_only=1')
    parent=json.loads((ROOT/'rules_shadow.json').read_text());v202=json.loads((ROOT/'rules_staging'/'rules_shadow_v20_2.json').read_text())
    master=excluded_instruments(parent);obs,prices,vb=load(db,a.session,PARENT_HASH)
    live=collections.Counter((r[0],r[1]) for r in db.execute('SELECT side,symbol FROM architecture_calls WHERE session=? AND hash=?',(a.session,PARENT_HASH)))
    rows=[];detail={}
    for cfg in cells(parent,v202):
        stats=collections.Counter();res,reasons=run_variant(cfg,filtered(cfg,obs,stats),prices,vb,master)
        s=summarise(cfg['_name'],res);s.update(first_blocker_counts=dict(reasons.most_common(6)),cell_filter_counts=dict(stats))
        if cfg['_cell']==dict(credit=False,time=False):   # reconciliation of the replayed parent against the live v20.1 ledger
            rep={(r['side'],r['symbol']) for r in res};s['parent_vs_live']=dict(live_calls=len(live),replayed=len(rep),both=len(rep&set(live)),live_only=sorted('%s %s'%k for k in set(live)-rep)[:20],replay_only=sorted('%s %s'%k for k in rep-set(live))[:20])
        rows.append(s);detail[cfg['_name']]=res
    out=Path(a.out or ROOT/'output'/f'ab_credit_time_{a.session}.json');out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(dict(session=a.session,parent_hash=PARENT_HASH,observations=len(obs),summary=rows,detail=detail,
        basis='Re-qualification replay on the parent stream; exits from later captured rows; Rs 1,00,000 notional, 0.20% round-trip cost (shadow_replay assumptions). Development data, not forward evidence.'),indent=1,default=str))
    for s in rows:print(json.dumps({k:v for k,v in s.items() if k not in ('first_blocker_counts',)}))
if __name__=='__main__':main()
