"""Public daily history (Yahoo Finance via the optional `yfinance` package) into an isolated research cache.

Never writes the live DB or data/ tree (safe_output refuses it). `yfinance` is imported lazily so the app and
tests never depend on it. Yahoo OHLC with auto_adjust=False is split/bonus-adjusted but NOT dividend-adjusted.
Universe = whatever symbols are requested; a current symbol list is survivor-biased (delisted names absent)."""
import gzip,json
from datetime import datetime,timezone
from pathlib import Path

INDEX={'NIFTY':'^NSEI','NIFTY50':'^NSEI','BANKNIFTY':'^NSEBANK','NIFTYIT':'^CNXIT','SENSEX':'^BSESN',
       'NIFTYMIDCAP100':'NIFTY_MIDCAP_100.NS','NIFTYSMALLCAP100':'^CNXSC'}

def yahoo_ticker(symbol):
 s=symbol.strip().upper()
 if s.startswith('^') or '.' in s:return s
 return INDEX.get(s.replace(' ','').replace('_',''),s+'.NS')

def cache_file(cache,symbol):
 return Path(cache)/('daily_'+symbol.strip().upper().replace('^','IDX_').replace('/','_')+'.json.gz')

def rows_from_frame(df):
 out=[]
 for ts,r in df.iterrows():
  o,h,l,c=(float(r[k]) for k in ('Open','High','Low','Close'))
  if not all(x==x and x>0 for x in (o,h,l,c)):continue
  out.append({'date':ts.date().isoformat(),'open':o,'high':h,'low':l,'close':c,'volume':float(r.get('Volume',0) or 0)})
 return out

def fetch(symbols,cache,period='max',yf=None):
 """Sequential, one symbol per request. Returns {symbol: rows or error}. `yf` is injectable for tests."""
 if yf is None:
  import yfinance as yf
 cache=Path(cache);cache.mkdir(parents=True,exist_ok=True);report={}
 for s in symbols:
  t=yahoo_ticker(s)
  try:
   rows=rows_from_frame(yf.Ticker(t).history(period=period,interval='1d',auto_adjust=False))
  except Exception as e:
   report[s]={'ticker':t,'error':type(e).__name__};continue
  if not rows:report[s]={'ticker':t,'error':'EMPTY'};continue
  with gzip.open(cache_file(cache,s),'wt') as f:
   json.dump({'symbol':s,'ticker':t,'source':'yahoo_finance_daily_split_adjusted','fetched_at':datetime.now(timezone.utc).isoformat(),'rows':rows},f)
  report[s]={'ticker':t,'rows':len(rows),'first':rows[0]['date'],'last':rows[-1]['date']}
 return report

def load(cache,symbol):
 p=cache_file(cache,symbol)
 if not p.exists():return None
 with gzip.open(p,'rt') as f:return json.load(f)['rows']

def cached_symbols(cache):
 out=[]
 for p in sorted(Path(cache).glob('daily_*.json.gz')):
  with gzip.open(p,'rt') as f:out.append(json.load(f)['symbol'])
 return out
