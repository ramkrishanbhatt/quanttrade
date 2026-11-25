"""Source-tagged adapters for browser captures, not independent market feeds."""
import json,re
import snapshot_store
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from research_policy import number
IST=ZoneInfo('Asia/Kolkata')

def alerts(db,observed,config):
    db.execute('CREATE TABLE IF NOT EXISTS captured_alert_baseline(session TEXT,symbol TEXT,family TEXT,triggered TEXT,first_captured TEXT,declared_count INTEGER,enumerated_count INTEGER,PRIMARY KEY(session,symbol,family,triggered))')
    session=datetime.fromisoformat(observed).astimezone(IST).date().isoformat()
    known=set()
    for side in ('long','short'):
        gate=config[side]['confluence'];known.update(gate['all']+gate['any']+gate['boosters']+config[side]['exit_families'])
    if config.get('alert_first'):
        for key in ('bullish_primary','bearish_primary','supporting_only'):known.update(config['alert_first'][key])
    # Row-level record of every alert trigger, including how many of its
    # declared symbols Chartink actually listed (lists stop at ~199 symbols).
    db.execute('CREATE TABLE IF NOT EXISTS captured_alert_rows(session TEXT,family TEXT,triggered TEXT,first_captured TEXT,declared_count INTEGER,enumerated_count INTEGER,symbols_json TEXT,PRIMARY KEY(session,family,triggered))')
    db.execute('CREATE TABLE IF NOT EXISTS captured_alert_ingest(snapshot_id INTEGER PRIMARY KEY)')
    session_start=datetime.fromisoformat(session).replace(tzinfo=IST).astimezone(timezone.utc).isoformat(timespec='seconds')
    # Ingest every same-session snapshot not yet processed; a fixed "last 3"
    # window silently dropped triggers whenever evaluation skipped cycles.
    # browser_snapshots has no time index and is many GB: walk back by rowid
    # and stop at the session start instead of scanning the whole table.
    done={r[0] for r in db.execute('SELECT snapshot_id FROM captured_alert_ingest')};pending=[]
    for snapshot_id,source,captured in db.execute('SELECT id,source,captured_at_utc FROM browser_snapshots ORDER BY id DESC'):
        if captured<session_start:break
        if source=='chartink_alerts' and captured<=observed and snapshot_id not in done:pending.append((snapshot_id,captured))
    for snapshot_id,captured in reversed(pending):
        raw_tables=snapshot_store.payload(db,snapshot_id)['tables']
        db.execute('INSERT OR IGNORE INTO captured_alert_ingest VALUES(?)',(snapshot_id,))
        for table in raw_tables:
            headers=[str(h).strip().upper() for h in table.get('headers',[])]
            if not all(h in headers for h in ('ALERT NAME','TRIGGERED AT','STOCKS')):continue
            for cells in table.get('rows',[]):
                if len(cells)<len(headers):continue
                r=dict(zip(headers,cells));family=next((f for f in sorted(known,key=len,reverse=True) if f in r['ALERT NAME']),None)
                if not family:continue
                try:t=datetime.strptime(r['TRIGGERED AT'],'%a, %b %d, %Y %I:%M %p').replace(tzinfo=IST)
                except ValueError:continue
                if t.date().isoformat()!=session or t>datetime.fromisoformat(captured):continue
                symbols=[s.strip() for s in r['STOCKS'].split(',') if re.fullmatch(r'[A-Z0-9&-]+',s.strip())]
                count=number(r.get('COUNT'))
                db.execute('INSERT OR IGNORE INTO captured_alert_rows VALUES(?,?,?,?,?,?,?)',(session,family,t.astimezone(timezone.utc).isoformat(),captured,count,len(symbols),json.dumps(symbols)))
                for symbol in symbols:
                    db.execute('INSERT OR IGNORE INTO captured_alert_baseline VALUES(?,?,?,?,?,?,?)',(session,symbol,family,t.astimezone(timezone.utc).isoformat(),captured,count,len(symbols)))
    output={};now=datetime.fromisoformat(observed)
    for symbol,family,t,captured,declared,enumerated in db.execute('SELECT symbol,family,triggered,first_captured,declared_count,enumerated_count FROM captured_alert_baseline WHERE session=? AND first_captured<=?',(session,observed)):
        output.setdefault(symbol,[]).append(dict(family=family,observed_at=t,first_captured=captured,source='Chartink alert',recent=0<=(now-datetime.fromisoformat(t)).total_seconds()<=config.get('alert_persistence_minutes',15)*60,declared_count=declared,enumerated_count=enumerated,membership_complete=declared==enumerated))
    return output

def context(db,observed):
    def latest(source):
        r=db.execute('SELECT id,captured_at_utc,page_url FROM browser_snapshots WHERE source=? AND captured_at_utc<=? ORDER BY id DESC LIMIT 1',(source,observed)).fetchone()
        if not r:return dict(source=source,available=False)
        body=snapshot_store.payload(db,r[0])
        age=(datetime.fromisoformat(observed)-datetime.fromisoformat(r[1])).total_seconds()
        return dict(source=source,available=True,captured_at=r[1],url=r[2],text=body['body_text'],tables=body['tables'],links=body['links'],stale=age>180)
    market=latest('moneycontrol_market');sector=latest('moneycontrol_sector');news=latest('moneycontrol_news')
    indices=[]
    for name in ('NIFTY 50','NIFTY BANK','SENSEX'):
        m=re.search(re.escape(name)+r'\s*\n([\d,.]+)\s*\n([+\-\d,.]+)\(([+\-\d.]+)%\)',market.get('text',''))
        if m:indices.append(dict(name='BANK NIFTY' if name=='NIFTY BANK' else name,ltp=number(m[1]),change=number(m[3]),source='Moneycontrol',asof=market['captured_at'],stale=market['stale']))
    market['indices']=indices
    # Technical stance and counts are not price returns or market breadth.
    lines=[x.strip() for x in sector.get('text','').splitlines() if x.strip()];trends=[]
    for i,line in enumerate(lines):
        if re.fullmatch(r'\d+ Companies',line) and i>0 and i+1<len(lines) and lines[i+1] in ('Bullish','Bearish','Neutral'):
            trends.append(dict(name=lines[i-1],companies=int(line.split()[0]),stance=lines[i+1]))
    sector['trends']=trends
    performance=[]
    for table in market.get('tables',[]):
        headers=[str(h).strip().lower() for h in table.get('headers',[])]
        if 'sector name' not in headers or '% chg' not in headers:continue
        for row in table.get('rows',[]):
            if len(row)<len(headers):continue
            r=dict(zip(headers,row));change=number(r.get('% chg'))
            if change is not None:performance.append(dict(name=r['sector name'],change=change,source='Moneycontrol sector performance',asof=market['captured_at'],stale=market['stale']))
    sector['performance']=sorted(performance,key=lambda r:r['change'],reverse=True)
    breadth={}
    for key,label in [('advances','Advances'),('declines','Declines')]:
        m=re.search(r'\b'+label+r'\s*[:\n]\s*(\d[\d,]*)\b',market.get('text',''),re.I)
        if m:breadth[key]=number(m[1])
    market['breadth']=breadth
    broker={name:latest(name) for name in ('axis_portfolio','axis_positions','axis_orders','axis_margin')}
    return dict(market=market,sector=sector,news=news,broker=broker)
