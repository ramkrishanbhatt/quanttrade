"""Explicit dependency-injected history fetch. No settings/token discovery or implicit network calls."""
import gzip,json,hashlib
from pathlib import Path
from .data import month_chunks,safe_output

def download(client,key,start,end,out,root):
    """Caller supplies its already-authorized client. Sequential, one request/month, isolated cache.
    Do not invoke without an account-specific authorized probe. Client owns rate limiting/retry.
    """
    dest=safe_output(out,root);rows={};requests=[]
    for a,b in month_chunks(start,end):
        response=client.historical_candles(key,'minutes',1,b,a)
        candles=response.get('data',{}).get('candles',[]) if isinstance(response,dict) else response
        if not isinstance(candles,list):raise ValueError('Unexpected candle response')
        for r in candles:
            if not isinstance(r,list) or len(r)<6:raise ValueError('Malformed candle')
            if a<=r[0][:10]<=b:rows[r[0]]=r
        requests.append({'from':a,'to':b,'rows':len(candles)})
    payload={'instrument_key':key,'from':start,'to':end,'requests':requests,'candles':sorted(rows.values(),key=lambda r:r[0]),'status':'REQUIRES_COVERAGE_AND_CA_AUDIT'}
    target=dest/('history_'+hashlib.sha256((key+start+end).encode()).hexdigest()[:16]+'.json.gz')
    with gzip.open(target,'wt') as f:json.dump(payload,f)
    return payload
