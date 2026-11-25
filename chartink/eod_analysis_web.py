#!/usr/bin/env python3
"""Generate a compact, local-only EOD HTML report from SQLite evidence."""
from __future__ import annotations
import snapshot_store
import html, json, sqlite3, statistics
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DB = ROOT / "quanttrade_evidence.sqlite3"
OUT = ROOT / "output"
IST = ZoneInfo("Asia/Kolkata")

def esc(v): return html.escape(str(v if v not in (None, "") else "—"))
def q(db, sql, args=()): return db.execute(sql, args).fetchall()
def pct(v):
    try: return float(v)
    except (TypeError, ValueError): return None
def table(headers, rows):
    head="<tr>"+"".join(f"<th>{esc(x)}</th>" for x in headers)+"</tr>"
    body="".join("<tr>"+"".join(f"<td>{esc(x)}</td>" for x in r)+"</tr>" for r in rows)
    if not body:
        body = f'<tr><td colspan="{len(headers)}">No evidence available</td></tr>'
    return f"<table><thead>{head}</thead><tbody>{body}</tbody></table>"

def main():
    db=snapshot_store.connect(DB, readonly=True); db.row_factory=sqlite3.Row
    latest=q(db,"select max(d) from (select session_date d from opportunity_ledger union all select session d from architecture_calls union all select session d from lab_trials)")[0][0] or datetime.now(IST).date().isoformat()
    hist=q(db,"select count(distinct session) sessions,count(*) trials from lab_trials")[0]
    start=datetime.fromisoformat(latest+'T09:15:00').replace(tzinfo=IST).astimezone(timezone.utc).isoformat()
    end=datetime.fromisoformat(latest+'T15:30:00').replace(tzinfo=IST).astimezone(timezone.utc).isoformat()
    captures=q(db,"select count(*) n,min(captured_at_utc) first,max(captured_at_utc) last from browser_snapshots where source='chartink_dashboard' and captured_at_utc>=? and captured_at_utc<?",(start,end))
    c=captures[0]
    gaps=[]
    times=[datetime.fromisoformat(r[0].replace('Z','+00:00')) for r in q(db,"select captured_at_utc from browser_snapshots where source='chartink_dashboard' and captured_at_utc>=? and captured_at_utc<? order by captured_at_utc",(start,end))]
    for a,b in zip(times,times[1:]):
        sec=(b-a).total_seconds()
        if sec>600: gaps.append(f"{a.astimezone(IST).strftime('%H:%M:%S')} → {b.astimezone(IST).strftime('%H:%M:%S')} ({sec/60:.1f} min)")
    life=q(db,"select side,symbol,lifecycle_status,entry_ready_utc,entry_ltp,last_payload_json from opportunity_ledger where session_date=? order by side,symbol",(latest,))
    lrows=[]
    for raw, in q(db,'select payload from architecture_calls where session=?',(latest,)):
        p=json.loads(raw);lrows.append([p.get('side'),p.get('symbol'),p.get('tier'),p.get('rank_score'),p.get('lifecycle_status'),p.get('families'),str(p.get('gain_since_entry_pct'))+'% · '+('EXIT SIGNAL (NOT FILL)' if p.get('return_frozen') else 'LAST MARK / MAY BE STALE')])
    exits={(r['side'],r['symbol']):r['ltp'] for r in q(db,'select side,symbol,ltp from research_exit_events where session_date=?',(latest,))}
    for r in life:
        try: p=json.loads(r['last_payload_json'] or '{}')
        except json.JSONDecodeError: p={}
        exit_price=exits.get((r['side'],r['symbol']))
        price=pct(exit_price if exit_price is not None else p.get('ltp'))
        entry=pct(r['entry_ltp'])
        gain=round((price/entry-1)*(100 if r['side']=='long' else -100),4) if entry and price is not None else None
        basis='EXIT SIGNAL (NOT FILL)' if exit_price is not None else 'LAST MARK / MAY BE STALE'
        lrows.append([r['side'],r['symbol'],p.get('grade'),p.get('rank_score'),r['lifecycle_status'],p.get('families'),f'{gain}% · {basis}' if gain is not None else 'UNKNOWN'])
    # Historical Rule Lab statistics span every stored session. Today's
    # gainers/losers below remain restricted to the latest session.
    trials=q(db,"select hash,symbol,payload from lab_trials"); stats={}
    for r in trials:
        try:p=json.loads(r['payload'])
        except json.JSONDecodeError:continue
        key=r['hash']; s=stats.setdefault(key,{'n':0,'closed':0,'wins':0,'returns':[],'stale':0}); s['n']+=1
        ret=pct(p.get('result_pct')); state=str(p.get('state',''))
        if p.get('stale'):s['stale']+=1
        if state not in ('OPEN','') and ret is not None:
            s['closed']+=1;s['returns'].append(ret);s['wins']+=ret>0
    configs={r['hash']:json.loads(r['config_json']) for r in q(db,'select hash,config_json from lab_config')}
    srows=[]
    for k,v in stats.items():
        cfg=configs.get(k,{ }); vals=v['returns']; name=cfg.get('name',k)
        srows.append([name,v['n'],v['closed'],v['wins'],f"{v['wins']/v['closed']*100:.1f}%" if v['closed'] else '—',f"{statistics.mean(vals):.3f}%" if vals else '—',v['stale']])
    top=[]
    for r in q(db,"select symbol,payload from lab_trials where session=?",(latest,)):
        try:p=json.loads(r['payload'])
        except json.JSONDecodeError:continue
        ret=pct(p.get('since_call'))
        if ret is not None:top.append((ret,r['symbol'],p.get('side','—'),p.get('call_time'),p.get('families')))
    top.sort(reverse=True); gain=[[s,side,f'{ret:.2f}%',t,f] for ret,s,side,t,f in top[:10]]; loss=[[s,side,f'{ret:.2f}%',t,f] for ret,s,side,t,f in top[-10:][::-1]]
    generated=datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST')
    report=f'''<!doctype html><meta charset="utf-8"><title>QuantTrade EOD {esc(latest)}</title><style>body{{font:15px system-ui;background:#071a27;color:#d9ecfa;margin:32px;line-height:1.45}}h1,h2{{color:#43e7a2}}.note{{color:#9bb7ca}}table{{border-collapse:collapse;width:100%;margin:12px 0 28px;background:#0b2434}}th,td{{border:1px solid #285066;padding:8px;text-align:left;vertical-align:top}}th{{background:#12384e;color:#bfe2f5}}.warn{{color:#ffd166}}.bad{{color:#ff7180}}a{{color:#7fd6ff}}code{{color:#ffd166}}section{{max-width:1400px}} .metric{{display:inline-block;border:1px solid #285066;padding:14px;margin:4px 8px 18px 0;border-radius:8px}}</style><section><h1>QUANTTRADE AI · EOD RESEARCH</h1><p class="note">Session {esc(latest)} · generated {esc(generated)} · SQLite evidence only · no execution asserted</p><div class="metric">Dashboard captures <b>{esc(c['n'])}</b></div><div class="metric">Capture start <b>{esc(c['first'])}</b></div><div class="metric">Capture end <b>{esc(c['last'])}</b></div><h2>Coverage and gaps</h2><p class="warn">{esc(' | '.join(gaps) if gaps else 'No gap over 10 minutes detected')}</p><p>Missing values remain UNKNOWN. Current candles, scanner pagination, per-widget clocks, costs and corporate-action adjustments are not inferred.</p><h2>Lifecycle calls</h2>{table(['Side','Symbol','Grade','Score','Terminal state','Families','Since call %'],lrows)}<h2>Rule Lab comparison</h2>{table(['Experiment','Calls','Closed','Wins','Closed win %','Mean closed %','Stale'],srows)}<h2>Top observed gainers</h2>{table(['Symbol','Side','Observed %','Call time','Families'],gain)}<h2>Top observed losers</h2>{table(['Symbol','Side','Observed %','Call time','Families'],loss)}<h2>Interpretation</h2><p>These are observed snapshot returns, not fills. Top gainers/losers are outcome labels only. A +1% MFE/protection event is not automatically booked profit. Do not promote a rule from one session; require at least 10 comparable sessions and 18-session walk-forward evidence before any automated execution discussion.</p><p><a href="/">Back to Active Gem</a> · <a href="/rule_lab.html">Open Rule Lab</a></p></section>'''
    report=report.replace('Top observed gainers','Highest strategy marks — may include stale/open duplicates').replace('Top observed losers','Lowest strategy marks — may include stale/open duplicates')
    report=report.replace('Top gainers/losers are outcome labels only.', 'These lists are strategy marks, NOT NSE daily gainers/losers or portfolio returns.')
    checkpoints=[]
    for r in q(db,'select hash,count(distinct session) sessions,count(*) calls from lab_trials group by hash'):
        cfg=configs.get(r['hash'],{})
        checkpoints.append([cfg.get('name',r['hash']),r['sessions'],r['calls'],'REVIEW DUE — manual approval required' if r['sessions']>=5 else f"{5-r['sessions']} sessions to five-session checkpoint"])
    appendix='<h2>Version-specific five-session review</h2>'+table(['Rule','Sessions','Calls','Checkpoint'],checkpoints)+'<p>Five sessions triggers review, never automatic promotion. Market/NIFTY/sector relative performance: UNKNOWN until synchronized benchmark observations and verified symbol-sector mappings are available. Raw context pages are not validated benchmark returns.</p>'
    report=report.replace('</section>',appendix+'</section>')
    from pattern_learning import learn
    learned=learn(ROOT)
    pattern_rows=[[p['version'],p['side'],' + '.join(p['families']),p['time_bucket'],p['sessions'],p['n'],p['closed_n'],p['unresolved_n'],p['winners'],p['losers'],p['positive_closed_pct'],p['mean_closed_pct'],p['median_closed_pct'],p['status']] for p in learned['patterns']]
    report=report.replace('</section>','<h2>Continuously saved patterns · all stored call history</h2><p>Closed observed exits only; unresolved excluded. No automatic promotion. Overlapping calls are correlated and costs are excluded.</p>'+table(['Version','Side','Families','Entry bucket','Sessions','N','Closed','Unresolved','Winners','Losers','Closed positive %','Mean %','Median %','Status'],pattern_rows)+'<p><a href="/pattern_learning.html">Live Pattern Learning</a></p></section>')
    if (OUT/f'eod_audit_{latest}.html').exists():
        report=report.replace('<h2>Coverage and gaps</h2>',f'<p><a href="/output/eod_audit_{latest}.html">Open full immutable-call audit and supplied endpoint top-10 labels</a></p><h2>Coverage and gaps</h2>')
    try:  # 18 Nov: modelled liquidity ceiling per instrument on today's cards (display only; shared Native service)
        from liquidity_eod import section as liq_section
        cards={}
        for r in lrows:
            if r[1]: cards[r[1]]=cards.get(r[1],0)+1
        _rows,liq_html=liq_section(cards)
        report+=liq_html
    except Exception as error:
        report+=f'<h2>Modelled whole-share liquidity ceiling</h2><p>UNKNOWN: {esc(type(error).__name__)}</p>'
    target=OUT/f'eod_analysis_{latest}.html'; target.parent.mkdir(exist_ok=True); target.write_text(report,encoding='utf-8'); (OUT/'eod_latest.html').write_text(report,encoding='utf-8'); print(target)
if __name__=='__main__': main()
