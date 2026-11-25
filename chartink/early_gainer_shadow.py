"""early-gainer-v0: research shadow of the manual "watch the dashboard top gainers" idea (paper only, read-only).

Point-in-time and hindsight-free: every symbol whose first TOP GAINER trigger falls in the entry window is a record
(the denominator), whether it later became a top gainer or not. Entry is the first dashboard LTP captured strictly
after that trigger; exits use only later captured LTPs (ATR stop, trailing stop, 15:20). Excluded symbols get the
same hypothetical trade so their returns can be compared with the calls.

Never writes to the evidence or positions databases and is not read by quanttrade_engine.py, so the main ledger,
accounting and UI (FREEZE_UI_ACCOUNTING_V1) are untouched. Output: output/research_early_gainer_v0/.
Usage: python3 early_gainer_shadow.py --session 2026-10-19 [--session ...] [--db quanttrade_evidence.sqlite3]
"""
import argparse,collections,json,sqlite3,statistics
from datetime import datetime,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from research_policy import number
IST=ZoneInfo('Asia/Kolkata');ROOT=Path(__file__).resolve().parent
CONFIG=ROOT/'rules_research_early_gainer_v0.json';OUT=ROOT/'output'/'research_early_gainer_v0'
RULE_EXCLUSIONS=('PRICE_BELOW_MINIMUM','CIRCUIT_LOCKED','NO_DAILY_VOLUME')

def ist(t):return datetime.fromisoformat(t).astimezone(IST)
def hhmm(t):return ist(t).strftime('%H:%M')
def lower(d):return {str(k).strip().lower():v for k,v in (d or {}).items()}

def load(db,session,cfg):
    """Alert triggers, row truncation and dashboard quotes for one IST session (read-only)."""
    start=datetime.fromisoformat(session).replace(tzinfo=IST)
    fams={cfg[s]['alert_family']:s for s in ('long','short')}
    triggers={'long':collections.defaultdict(list),'short':collections.defaultdict(list)}
    for sym,fam,t,fc in db.execute('SELECT symbol,family,triggered,first_captured FROM captured_alert_baseline WHERE session=? AND family IN (?,?)',(session,*fams)):
        triggers[fams[fam]][sym].append((t,fc))
    rows={'long':[],'short':[]}
    for fam,t,fc,declared,listed in db.execute('SELECT family,triggered,first_captured,declared_count,enumerated_count FROM captured_alert_rows WHERE session=? AND family IN (?,?) ORDER BY triggered',(session,*fams)):
        rows[fams[fam]].append(dict(triggered=t,first_captured=fc,declared=declared,listed=listed))
    wanted={s for side in triggers.values() for s in side}
    lo=start.replace(hour=9,minute=15).astimezone(ZoneInfo('UTC')).isoformat()
    hi=(start+timedelta(days=1)).astimezone(ZoneInfo('UTC')).isoformat()  # post-close rows only feed the close proxy
    quotes=collections.defaultdict(dict)
    for cap,sym,cols in db.execute('SELECT captured_at_utc,symbol,columns_json FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<=? ORDER BY captured_at_utc,id',(lo,hi)):
        if sym in wanted and cap not in quotes[sym]:quotes[sym][cap]=lower(json.loads(cols))  # one row per snapshot
    return triggers,rows,{s:sorted(q.items()) for s,q in quotes.items()}

def in_window(t,cfg):return cfg['entry_window_ist'][0]<=hhmm(t)<=cfg['entry_window_ist'][1]

def truncation(rows,cfg):
    """Chartink stops listing symbols at ~199 per alert row; a truncated row hides part of the denominator."""
    def part(rs):
        cut=[r for r in rs if r['declared'] is not None and r['listed'] is not None and r['declared']>r['listed']]
        declared=sum(r['declared'] or 0 for r in rs)
        return dict(alert_rows=len(rs),truncated_rows=len(cut),declared_symbols=declared,listed_symbols=sum(r['listed'] or 0 for r in rs),
                    unlisted_share_pct=round(100*sum(r['declared']-r['listed'] for r in cut)/declared,1) if declared else None,
                    max_declared=max((r['declared'] or 0 for r in rs),default=None))
    return dict(entry_window=part([r for r in rows if in_window(r['triggered'],cfg)]),session=part(rows))

def exclusion(row,side,cfg):
    """Rule exclusion of the entry row, or None. Mirrored for shorts (lower circuit at the day low)."""
    q,o,h,l=(number(row.get(k)) for k in ('ltp','daily open','daily high','daily low'))
    chg,vol=number(row.get('% change')),number(row.get('daily volume'))
    if q is None or q<cfg['minimum_price_rupees']:return 'PRICE_BELOW_MINIMUM'
    if None not in (o,h,l) and o==h==l:return 'CIRCUIT_LOCKED'
    extreme=h if side=='long' else l;sign=1 if side=='long' else -1
    if extreme is not None and chg is not None and sign*(q-extreme)>=0 and any(abs(sign*chg-b)<=cfg['circuit_change_tolerance_pct'] for b in cfg[side]['circuit_change_bands_pct']):
        return 'CIRCUIT_LOCKED'
    if vol is None or vol<=0:return 'NO_DAILY_VOLUME'
    return None

def simulate(side,entry_time,entry_row,path,cfg):
    """Exit at the first later captured LTP that breaches the ATR/trailing stop, else the first quote at/after 15:20."""
    sign=1 if side=='long' else -1;entry=number(entry_row.get('ltp'));atr=number(entry_row.get(cfg['atr_field']))
    stop=entry-sign*cfg['stop_atr_multiple']*atr;best=entry;trail=None;last=None
    for cap,row in path:
        q=number(row.get('ltp'))
        if cap<=entry_time or q is None or q<=0 or hhmm(cap)>cfg['market_close_ist']:continue
        if hhmm(cap)>=cfg['time_exit_ist']:return dict(exit_time=cap,exit_price=q,exit_reason='TIME_1520',closed=True,initial_stop=stop,trailing_stop=trail)
        level=max(sign*stop,sign*trail) if trail is not None else sign*stop
        if sign*q<=level:
            reason='TRAIL_STOP' if trail is not None and sign*trail>sign*stop else 'ATR_STOP'
            return dict(exit_time=cap,exit_price=q,exit_reason=reason,closed=True,initial_stop=stop,trailing_stop=trail)
        last=(cap,q)
        if sign*q>sign*best:best=q
        if sign*(best-entry)>=cfg['trail_activation_atr_multiple']*atr:
            cand=best-sign*cfg['trail_atr_multiple']*atr
            if trail is None or sign*cand>sign*trail:trail=cand  # tightens only
    return dict(exit_time=last[0] if last else None,exit_price=last[1] if last else entry,exit_reason='UNRESOLVED_NO_1520_QUOTE',closed=False,initial_stop=stop,trailing_stop=trail)

def record(side,sym,trigs,path,cfg):
    trig,first_cap=min((t for t in trigs if in_window(t[0],cfg)),key=lambda t:t[0])
    base=dict(side=side,symbol=sym,trigger_utc=trig,trigger_ist=hhmm(trig),alert_first_captured_utc=first_cap,
              day_first_trigger_ist=hhmm(min(t for t,_ in trigs)))
    nxt=next(((c,r) for c,r in path if c>trig and number(r.get('ltp')) and hhmm(c)<cfg['time_exit_ist']),None)
    if nxt is None:return dict(base,status='NO_QUOTE',reason='No dashboard quote after the trigger')
    cap,row=nxt
    delay=(datetime.fromisoformat(cap)-datetime.fromisoformat(trig)).total_seconds()/60
    base.update(entry_utc=cap,entry_ist=hhmm(cap),entry_delay_min=round(delay,1),entry_price=number(row['ltp']),
                alert_known_at_entry=first_cap<=cap,change_at_entry_pct=number(row.get('% change')),daily_volume=number(row.get('daily volume')),
                atr=number(row.get(cfg['atr_field'])))
    if delay>cfg['maximum_entry_delay_minutes']:return dict(base,status='NO_QUOTE',reason=f'First quote {delay:.0f} min after trigger')
    why=exclusion(row,side,cfg)
    if not base['atr'] or base['atr']<=0:return dict(base,status='EXCLUDED_DATA' if why is None else 'EXCLUDED',reason=why or 'NO_ATR')
    sim=simulate(side,cap,row,path,cfg);sign=1 if side=='long' else -1
    sim['return_pct']=round(sign*(sim['exit_price']/base['entry_price']-1)*100,3)
    if not sim['closed']:  # labelled proxy for the missing 15:20 quote; never counted as a closed exit
        post=next(((c,number(r.get('ltp'))) for c,r in path if hhmm(c)>cfg['market_close_ist'] and number(r.get('ltp'))),None)
        if post:sim.update(close_proxy_time=post[0],close_proxy_price=post[1],close_proxy_return_pct=round(sign*(post[1]/base['entry_price']-1)*100,3))
    if sim['exit_time']:sim['exit_ist']=hhmm(sim['exit_time'])
    return dict(base,**sim,status='EXCLUDED' if why else 'CALL',reason=why)

def stats(rs):
    closed=[r['return_pct'] for r in rs if r.get('closed')];marked=[r['return_pct'] for r in rs if 'return_pct' in r]
    proxy=[r['return_pct'] if r.get('closed') else r['close_proxy_return_pct'] for r in rs if r.get('closed') or 'close_proxy_return_pct' in r]
    return dict(n=len(rs),closed=len(closed),unresolved=len(marked)-len(closed),
                closed_win_pct=round(100*sum(x>0 for x in closed)/len(closed),1) if closed else None,
                mean_closed_return_pct=round(statistics.mean(closed),3) if closed else None,
                median_closed_return_pct=round(statistics.median(closed),3) if closed else None,
                mean_marked_return_pct=round(statistics.mean(marked),3) if marked else None,
                closed_or_close_proxy=len(proxy),win_pct_with_close_proxy=round(100*sum(x>0 for x in proxy)/len(proxy),1) if proxy else None,
                mean_return_with_close_proxy_pct=round(statistics.mean(proxy),3) if proxy else None,
                median_return_with_close_proxy_pct=round(statistics.median(proxy),3) if proxy else None)

def run_session(db,session,cfg):
    triggers,alert_rows,quotes=load(db,session,cfg);out=dict(session=session,version=cfg['version'],sides={})
    for side in ('long','short'):
        trunc=truncation(alert_rows[side],cfg)
        recs=[record(side,s,ts,quotes.get(s,[]),cfg) for s,ts in sorted(triggers[side].items()) if any(in_window(t,cfg) for t,_ in ts)]
        disabled=None
        if side=='short' and cfg['short'].get('require_untruncated_alert_rows') and (trunc['entry_window']['truncated_rows'] or not alert_rows[side]):
            w=trunc['entry_window']
            disabled=(f"SCANNER FILTER PROBLEM (fix in Chartink): {w['truncated_rows']}/{w['alert_rows']} in-window {cfg['short']['alert_family']} alert rows "
                      f"are truncated (declared up to {w['max_declared']}, listed at most 199; {w['unlisted_share_pct']}% of declared symbols never reached the system). "
                      "Tighten that scanner so each trigger matches fewer than 199 stocks. Short shadow not evaluated.") if alert_rows[side] else 'No TOP LOSER alert rows captured.'
        calls=[r for r in recs if r['status']=='CALL'];excl=[r for r in recs if r['status']=='EXCLUDED']
        s=dict(alert_family=cfg[side]['alert_family'],enabled=disabled is None,disabled_reason=disabled,alert_truncation=trunc,
               alerted_symbols_in_window=len(recs),status_counts=dict(collections.Counter(r['status'] for r in recs)),
               exclusion_reasons=dict(collections.Counter(r['reason'] for r in recs if r['status'].startswith('EXCLUDED'))),
               no_quote_reasons=dict(collections.Counter('delay' if 'min after' in r['reason'] else 'never quoted' for r in recs if r['status']=='NO_QUOTE')),
               calls=stats(calls),excluded=stats(excl),exit_reasons=dict(collections.Counter(r.get('exit_reason') for r in calls)),
               calls_entered_before_alert_was_captured=sum(not r['alert_known_at_entry'] for r in calls),
               quote_coverage_pct=round(100*sum(r['status']!='NO_QUOTE' for r in recs)/len(recs),1) if recs else None,records=recs)
        if disabled:s.update(calls=stats([]),excluded=stats([]),exit_reasons={},status_counts=dict(DISABLED=len(recs)))
        out['sides'][side]=s
    return out

def cumulative(results,cfg):
    """Pool every session written so far. Promotion is never automatic; it is only reviewable after N sessions."""
    n=len(results);need=cfg['minimum_sessions_before_promotion'];pooled={}
    for side in ('long','short'):
        live=[r for r in results if r['sides'][side]['enabled']]
        pooled[side]=dict(sessions_evaluated=len(live),calls=stats([x for r in live for x in r['sides'][side]['records'] if x['status']=='CALL']),
                          excluded=stats([x for r in live for x in r['sides'][side]['records'] if x['status']=='EXCLUDED']))
    return dict(version=cfg['version'],sessions=sorted(r['session'] for r in results),session_count=n,minimum_sessions_before_promotion=need,
                promotion='NOT ELIGIBLE: research shadow only' if n<need else 'REVIEWABLE (manual decision; never automatic)',pooled=pooled)

def table(res):
    lines=[f"# early-gainer-v0 research shadow — {res['session']}",'']
    for side,s in res['sides'].items():
        lines.append(f"## {side.upper()} · {s['alert_family']}")
        t=s['alert_truncation']['entry_window']
        lines.append(f"- Alert rows in window: {t['alert_rows']} · truncated: {t['truncated_rows']} · unlisted share: {t['unlisted_share_pct']}%")
        if not s['enabled']:lines+=[f"- DISABLED: {s['disabled_reason']}",''];continue
        c,e=s['calls'],s['excluded']
        lines+=[f"- Alerted symbols (denominator): {s['alerted_symbols_in_window']} · status {s['status_counts']} · quote coverage {s['quote_coverage_pct']}%",
                f"- Calls: {c['n']} · closed {c['closed']} · closed win {c['closed_win_pct']}% · mean {c['mean_closed_return_pct']}% · median {c['median_closed_return_pct']}% · unresolved {c['unresolved']}",
                f"- Calls incl. post-close proxy for unresolved ({c['closed_or_close_proxy']}): win {c['win_pct_with_close_proxy']}% · mean {c['mean_return_with_close_proxy_pct']}% · median {c['median_return_with_close_proxy_pct']}%",
                f"- Excluded ({s['exclusion_reasons']}): closed {e['closed']} · mean {e['mean_closed_return_pct']}% · median {e['median_closed_return_pct']}% · incl. proxy ({e['closed_or_close_proxy']}) mean {e['mean_return_with_close_proxy_pct']}%",
                f"- Exits {s['exit_reasons']} · calls entered before the alert was captured: {s['calls_entered_before_alert_was_captured']}",'']
    return '\n'.join(lines)

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--db',default=str(ROOT/'quanttrade_evidence.sqlite3'));ap.add_argument('--session',action='append',required=True)
    ap.add_argument('--out',default=str(OUT));a=ap.parse_args()
    cfg=json.loads(CONFIG.read_text());out=Path(a.out);out.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(f'file:{a.db}?mode=ro',uri=True);db.execute('PRAGMA query_only=ON')
    for session in a.session:
        res=run_session(db,session,cfg)
        (out/f'{session}.json').write_text(json.dumps(res,indent=1));(out/f'{session}.md').write_text(table(res));print(table(res))
    results=[json.loads(p.read_text()) for p in sorted(out.glob('20??-??-??.json'))]
    summary=cumulative(results,cfg);(out/'summary.json').write_text(json.dumps(summary,indent=1))
    print(f"Sessions: {summary['session_count']}/{summary['minimum_sessions_before_promotion']} · {summary['promotion']}")

if __name__=='__main__':main()
