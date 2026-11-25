import sys,json,gzip,time
sys.path.insert(0,'/Users/ramkrishanbhatt/.codex/.chatgpt-projects/g-p-6ab1277e3e2081919e1b7eb1d34ec747/quanttrade_next')
from pathlib import Path
from qtn import universe
from qtn.config import Config
from qtn.upstox import UpstoxClient, RateLimiter, UpstoxError
d=Path('/Users/ramkrishanbhatt/.codex/.chatgpt-projects/g-p-6ab1277e3e2081919e1b7eb1d34ec747/quanttrade_next/data')
bh=[(p.stem[5:],p.read_bytes()) for p in sorted((d/'cache'/'bhav').glob('*'))[-5:]]
ins=json.loads((d/'instruments_NSE.json').read_text())
mem=universe.build_liquid_extension(bh,ins,set(),10,50,max_members=2000)['members']
out=d/'cache'/'research_1m_2026-08-10_2026-09-20.json.gz'
data=json.loads(gzip.decompress(out.read_bytes())) if out.exists() else {}
cl=UpstoxClient(Config(), RateLimiter(limits=((5,1.0),(250,60.0),(1000,1800.0))))
t0=time.time(); err=0
for i,m in enumerate(mem):
    k=m['instrument_key']
    if m['symbol'] in data: continue
    try: data[m["symbol"]]={"key":k,"rows":cl.historical_candles(k,"minutes",1,"2026-09-09","2026-08-10")+cl.historical_candles(k,"minutes",1,"2026-09-20","2026-09-10")}
    except UpstoxError as e: err+=1; print("ERR",m['symbol'],str(e)[:80],flush=True)
    if (i+1)%100==0:
        out.write_bytes(gzip.compress(json.dumps(data).encode())); print(i+1,"done",round(time.time()-t0),"s",flush=True)
out.write_bytes(gzip.compress(json.dumps(data).encode()))
print("FINISHED symbols",len(data),"errors",err,"secs",round(time.time()-t0),flush=True)
