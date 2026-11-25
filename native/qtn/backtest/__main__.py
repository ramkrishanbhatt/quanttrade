import argparse,json
from pathlib import Path
from .data import safe_output

def main():
    p=argparse.ArgumentParser(description='Isolated offline research; no live rule/ledger changes')
    p.add_argument('command',choices=['rank','mast','swing','native-audit','history-plan','audit','all','public-fetch','public-mast'])
    root=Path(__file__).resolve().parents[2]
    p.add_argument('--out',default=str(root/'docs/research/2026-11-03/astra_review'))
    p.add_argument('--from-date',default='2025-11-03');p.add_argument('--to-date',default='2026-11-02')
    p.add_argument('--instrument',default='NSE_EQ|INE848E01016')
    p.add_argument('--cache',help='public-data cache folder (outside data/); delete it when done')
    p.add_argument('--symbols',default='',help='comma list, e.g. NIFTY,SYNGENE,LAURUSLABS; public-fetch default = live MAST cache list')
    a=p.parse_args()
    if a.command.startswith('public-'):return public(a,root)
    out=safe_output(a.out,root)
    from . import runner
    jobs=['rank','mast','swing','native-audit','audit'] if a.command=='all' else [a.command]
    for job in jobs:
        if job=='rank':
            from .ranking import build
            r=build(root,out);print('rank:',len(r),'strategy identities')
        elif job=='mast':
            from .mast_research import run
            r=run(root,out);print('mast:',r['status'],len(r['trades']),'paired variant rows')
        elif job=='swing':
            r=runner.swing(root,out);print('swing:',r['status'],len(r['results']),'mode/partition results')
        elif job=='native-audit':
            r=runner.native_audit(root,out);print('native:',r['status'])
        elif job=='audit':
            from .ledger_audit import run as ledger_audit
            from .export_audit import run as export_audit
            ledger_audit(root,out);export_audit(root,out);print('audit: read-only MAST, Rule Lab and exported CSV evidence')
        else:
            r=runner.history_plan(a.from_date,a.to_date,a.instrument)
            (out/'history_download_plan.json').write_text(json.dumps(r,indent=2));print('history-plan:',len(r['requests']),'monthly requests; no network call')
def public(a,root):
    if not a.cache:raise SystemExit('--cache is required (a scratch folder outside data/)')
    cache=safe_output(a.cache,root);syms=[x.strip() for x in a.symbols.split(',') if x.strip()]
    if a.command=='public-fetch':
        from .public_data import fetch
        if not syms:
            import gzip
            syms=['NIFTY','BANKNIFTY']+sorted(json.load(gzip.open(root/'data/mast_weekly/weekly_bars_latest.json.gz','rt'))['bars'])
        elif 'NIFTY' not in syms:syms=['NIFTY']+syms
        r=fetch(syms,cache);print('public-fetch:',sum('rows' in v for v in r.values()),'ok,',sum('error' in v for v in r.values()),'failed ->',cache)
    else:
        from .mast_public import run
        out=a.out if a.out!=str(root/'docs/research/2026-11-03/astra_review') else str(root/'docs/research/2026-11-03/public_backtest')
        rep,rows=run(cache,safe_output(out,root),next((root/'rules/staging_mast_weekly').glob('*.json')),[x for x in syms if x.upper()!='NIFTY'] or None)
        b=rep['summary']['BASELINE']['all'];print('public-mast:',rep['symbols'],'symbols,',len(rows),'variant rows; baseline closed',b.get('closed'),'mean net %',b.get('mean_net_pct'),'->',out)

if __name__=='__main__':main()
