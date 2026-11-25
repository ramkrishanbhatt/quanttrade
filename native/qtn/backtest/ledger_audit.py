"""Independent MAST frozen accounting and Rule Lab inspection; read-only DBs."""
import json,statistics
from pathlib import Path
from .data import read_only

def run(root,out,day='2026-11-03'):
    root=Path(root);books={}
    oldpath=root/'docs/research/2026-11-02/gpt_eod_audit/supplement.json'
    old=json.loads(oldpath.read_text()) if oldpath.exists() else {}
    paths=list((root/'data/mast_weekly').glob('*.sqlite3'))+list(root.parent.joinpath('chrome_capture_test').glob('mast_weekly_chartink_*.sqlite3'))
    for path in paths:
        c=read_only(path);ps=[json.loads(r[0]) for r in c.execute('select payload_json from positions')]
        ps=[p for p in ps if p['entry_quote_time'][:10]<=day]
        if not ps:c.close();continue
        sides={};details=[];frozen=[]
        prev={p['id']:p for p in old.get('mast',{}).get(path.name,{}).get('positions',[])}
        for side in ['long','short']:
            pp=[p for p in ps if p['side']==side];num=den=0;positive=negative=0
            for p in pp:
                mark=p.get('exit_price') if p.get('return_frozen') else None
                if not p.get('return_frozen'):
                    m=c.execute('select ltp,ltt from marks where position_id=? and session_date=? order by ltt desc limit 1',(p['id'],day)).fetchone()
                    mark=m[0] if m else p.get('mark_price')
                notional=p['quantity']*p['entry_price'];den+=notional
                ret=(1 if side=='long' else -1)*(mark/p['entry_price']-1) if mark else None
                if ret is not None:num+=notional*ret;positive+=ret>0;negative+=ret<0
                details.append({k:p.get(k) for k in ['symbol','side','entry_price','entry_quote_time','exit_price','exit_quote_time','booked_pct','mfe_pct','exit_reason']})
                if p.get('return_frozen') and p['id'] in prev:
                    changes=[k for k in ['entry_price','quantity','exit_price','exit_quote_time','booked_pnl','booked_pct'] if p.get(k)!=prev[p['id']].get(k)]
                    ev=[dict(r) for r in c.execute('select * from events where symbol=?',(p['symbol'],))]
                    frozen.append({'id':p['id'],'symbol':p['symbol'],'changed_fields':changes,'events':ev})
            sides[side]={'n':len(pp),'closed':sum(bool(p.get('return_frozen')) for p in pp),'positive':positive,'negative':negative,'entry_value':den,'gross_pnl':num,'gross_weighted_pct':100*num/den if den else None}
        books[path.name]={'sides':sides,'frozen_comparison':frozen,'details':details};c.close()
    report={'books':books,'note':'Snapshot equality plus available event evidence, not a cryptographic proof of all prior database states.'}
    Path(out,'mast_ledger_audit.json').write_text(json.dumps(report,indent=2));return report
