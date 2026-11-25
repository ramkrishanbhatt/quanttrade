"""Offline entry points. Never reads credentials, starts runners, or opens a broker client."""
import json,math
from pathlib import Path
from .data import digest,load_gz,read_only,time_split,capabilities,month_chunks

def swing(root,out):
    from . import swing_reference as W
    from .swing_research import CorrectedSwing
    cfgpath=Path(__file__).with_name('swing_source_config.json');cfg=json.loads(cfgpath.read_text())
    cache=sorted((root/'data/cache').glob('daily_*.json.gz'))[-1]
    names={m['instrument_key']:m['symbol'] for m in json.loads((root/'data/universe_current.json').read_text())['members']}
    series={};invalid=0
    for k,rs in load_gz(cache).items():
        valid=[]
        for r in rs:
            if len(r)<6 or not all(isinstance(x,(int,float)) and math.isfinite(x) for x in r[1:6]) or min(r[1:5])<=0 or r[5]<0 or r[2]<max(r[1],r[3],r[4]) or r[3]>min(r[1],r[2],r[4]):
                invalid+=1;continue
            valid.append(r)
        s=W.series_from_upstox(k,names.get(k,k),valid,cfg)
        if s:series[k]=s
    cal=CorrectedSwing(series,cfg).calendar[cfg['universe']['min_history_bars']:]
    train,test=time_split(cal);results=[]
    for mode in cfg['exits']['target_modes']:
        for label,ds in [('EARLIER70',train),('LATER30',test),('FULL',cal)]:
            r=CorrectedSwing(series,cfg,mode).run(ds[0],ds[-1]);m=W.metrics(r)
            results.append({'mode':mode,'partition':label,'metrics':m,'accounting_residual':r['accounting_residual'],'status':r['status'],'quarantined':r['quarantined'],'trades':r['trades'],'open_at_end':r['open_at_end'],'equity_curve':r['equity_curve']})
    report={'status':'EXPLORATORY_SURVIVOR_BIASED','cache_sha256':digest(cache),'source_sha256':digest(Path(__file__).with_name('swing_reference.py')),'config_sha256':digest(cfgpath),'symbols':len(series),'invalid_rows_dropped':invalid,'variants':3,'holdout_start':test[0],
      'caveats':['Latest30% is retrospective, not pristine unseen OOS: original work already reported this history.',
       'Each partition starts flat; prior bars are indicator warm-up only. This is a fixed split, not rolling re-optimisation.',
       'Current membership applied historically; strict PIT result BLOCKED until membership/corporate actions supplied.',
       'Existing signals/stops/sizing unchanged in isolated adapter. Fee debit fixed. CA suspect holdings quarantined, not sold at invented prices.',
       'Quarantine uses last known mark: portfolio performance provisional; unknown economic loss not erased.',
       'Exit friction remains original policy (stop slippage only on stops); commissions indicative, targets have no extra slippage.',
       'Trade excursions inherited from daily bar extrema are bounds, not timestamped pre-exit executable peaks.'], 'results':results}
    Path(out,'swing_backtest.json').write_text(json.dumps(report,indent=2));return report

def native_audit(root,out):
    """Capability and coverage gate; a production strategy is not silently replaced by a bar proxy."""
    c=read_only(root/'data/quanttrade_next.sqlite3');members=json.loads((root/'data/universe_current.json').read_text())['members']
    rows=[]
    for m in members[:10]:
        r=c.execute('select min(start_ist),max(start_ist),count(*) from candles_1m where instrument_key=?',(m['instrument_key'],)).fetchone()
        rows.append({'symbol':m['symbol'],'first':r[0],'last':r[1],'bars':r[2]})
    c.close();rules={}
    for p in [root/'rules/native_v1_main.json',root/'rules/native_v1_shadow.json',*sorted((root/'rules/challengers').glob('*.json'))]:
        rules[p.name]={'sha256':digest(p),**capabilities(json.loads(p.read_text()))}
    report={'status':'BLOCKED_EXACT_REPLAY_INPUTS','sample_coverage':rows,'coverage_note':'First 10 current members, not global oldest date or complete historical-session coverage. Indexed reads only.',
     'rules':rules,'parity':'NOT_PROVEN: original quote receipt stream/ATP and historical membership absent; OHLC cannot reconstruct live tick timing.',
     'existing_replay_warning':'tools/session_replay.py synthetic intra-minute path uses full current minute OHLC/volume to construct earlier quotes; do not treat it as exact causal tick replay.'}
    Path(out,'native_capabilities.json').write_text(json.dumps(report,indent=2));return report

def history_plan(start,end,key):
    return {'status':'DRY_RUN_NO_AUTH_READ','instrument':key,'interval':'1 minute','requests':[{'from':a,'to':b} for a,b in month_chunks(start,end)],
      'official_source':'https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/',
      'advertised_depth':'minute/hour data from Jan 2022; account-specific access unverified',
      'limit':'1–15 minute intervals: max one month per request',
      'next':'Download only after explicit account-authorized probe; no token read or request made by this tool.'}
