"""Bounded read-only inputs and explicit replay capability reporting."""
import calendar,gzip,hashlib,json,sqlite3
from collections import Counter
from datetime import date,timedelta
from pathlib import Path

def read_only(path):
 c=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)
 c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');c.execute('BEGIN');return c

def digest(path):
 h=hashlib.sha256()
 with open(path,'rb') as f:
  for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
 return h.hexdigest()

def load_gz(path):
 with gzip.open(path,'rt') as f:return json.load(f)

def time_split(dates,fraction=.30):
 ds=sorted(set(dates))
 if not 0<fraction<1 or len(ds)<2:raise ValueError('Need >=2 dates and fraction between zero and one')
 n=max(1,min(len(ds)-1,int(len(ds)*fraction+.999999)))
 return ds[:-n],ds[-n:]

def month_chunks(start,end):
 a,b=date.fromisoformat(start),date.fromisoformat(end)
 if a>b:raise ValueError('from > to')
 while a<=b:
  last=date(a.year,a.month,calendar.monthrange(a.year,a.month)[1]);z=min(last,b)
  yield a.isoformat(),z.isoformat();a=z+timedelta(days=1)

def safe_output(path,root):
 p=Path(path).resolve();root=Path(root).resolve()
 # Only isolated artifacts. Refuse paths in either app's data/live input trees.
 for forbidden in [root/'data',root.parent/'chrome_capture_test',root/'sources',root.parent/'sources']:
  if p==forbidden or forbidden in p.parents:raise ValueError('Output overlaps protected/live input tree')
 p.mkdir(parents=True,exist_ok=True);return p

def capabilities(rules):
 blocked=[]
 if rules.get('regime_gate',{}).get('enabled',True) and rules.get('regime_gate'):blocked+=['As-of index quotes and point-in-time core breadth']
 if (rules.get('exit_policy',{}).get('fast_reversal') or {}).get('enabled'):blocked+=['Historical standing tbq/tsq and receipt/trade times']
 for f in rules.get('families',[]):
  if f.get('enabled',True) and any(k in json.dumps(f.get('condition',{})) for k in ['buy_sell','buy_qty','sell_qty']):blocked+=['Executed flow fields: '+f['name']]
 return {'as_written_exact_replay':False,'missing_for_all_native':['Exchange ATP (d_vwap)','Original timestamped quote/receipt stream','Historical point-in-time universe/corporate actions'], 'additional_missing':blocked,
         'ohlcv_proxy_allowed':not blocked,'policy':'No silent substitution. Proxy gets a separate id/hash and cannot claim live-day parity.'}

def parity(reference,replayed):
 def key(p):return (p.get('symbol'),p.get('side'),p.get('entry_time'),p.get('entry_price'))
 a,b=Counter(map(key,reference)),Counter(map(key,replayed))
 return {'matched':sum((a&b).values()),'missing':sorted((a-b).elements(),key=str),'extra':sorted((b-a).elements(),key=str),'exact_match':a==b,
         'note':'Entry-set match only. Does not prove input/feature or execution-path parity.'}
