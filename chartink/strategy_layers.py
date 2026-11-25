"""Admission layers over captured browser evidence. No independent price feed."""
from datetime import datetime,timedelta
import re
from research_policy import number

def columns(row,side,policy):
    get=lambda k:number(row.get(k))
    q=get('ltp');daily=get('vwap');vwap=get('15m vwap');st=get('15m supertrend(7,3)')
    close,opened,one=get('5m close'),get('5m open'),get('1m open')
    buy,sell=get('5m buy qty'),get('5m sell qty')
    ratio=buy/sell if buy is not None and sell is not None and buy>=0 and sell>0 else None
    volume=get('vo 20 sma - v/smar')
    if volume is None:
        vol,avg=get('daily volume'),get('daily avg vol 20')
        if vol is not None and vol>=0 and avg is not None and avg>0:volume=vol/avg
    sign=1 if side=='long' else -1
    checks={
      'LTP vs daily VWAP':q is not None and daily is not None and q>0 and daily>0 and sign*(q-daily)>0,
      'LTP vs 15m VWAP':q is not None and vwap is not None and vwap>0 and sign*(q-vwap)>0,
      'LTP vs 15m Supertrend':q is not None and st is not None and st>0 and sign*(q-st)>0,
      '5m Close vs Open':close is not None and opened is not None and close>0 and opened>0 and sign*(close-opened)>0,
      'LTP vs 1m Open':q is not None and one is not None and one>0 and sign*(q-one)>0,
      'Executed quantities nonnegative':buy is not None and sell is not None and buy>=0 and sell>=0,
      'Executed flow ratio':ratio is not None and (ratio>=policy['long_minimum_ratio'] if side=='long' else ratio<=policy['short_maximum_ratio']),
      'Participation':(volume is not None and volume>=policy['minimum_volume_ratio']) or (side=='long' and ratio is not None and ratio>=policy['long_participation_ratio'])}
    eps,roce,debt=get('ttm eps'),get('as roce'),get('as debt/equity')
    fundamental='UNKNOWN' if any(x is None for x in (eps,roce,debt)) else 'QUALITY SUPPORTED' if eps>0 and roce>=policy['fundamental']['minimum_roce'] and 0<=debt<=policy['fundamental']['maximum_debt_equity'] else 'QUALITY NOT CONFIRMED'
    if policy['fundamental']['mode']=='required':checks['Fundamental quality']=fundamental=='QUALITY SUPPORTED'
    return {'passed':all(checks.values()),'checks':checks,'executed_ratio':ratio,'volume_ratio':volume,'fundamental':fundamental,'fundamental_values':dict(eps=eps,roce=roce,debt_equity=debt),'failed':[k for k,v in checks.items() if not v]}

def catalyst(symbol,side,articles,observed,policy):
    now=datetime.fromisoformat(observed);matched=[]
    positive=re.compile(r'\b(order win|wins? (?:an? )?order|profit (?:rises|surges)|approval|acquisition)\b',re.I)
    negative=re.compile(r'\b(default|fraud|profit (?:falls|drops)|loss widens|downgrade|investigation)\b',re.I)
    for a in articles:
        if not a.get('published_at'):continue
        if not re.search(r'(?<![A-Z0-9])'+re.escape(symbol)+r'(?![A-Z0-9])',a.get('headline','').upper()):continue
        try:
            published=datetime.fromisoformat(str(a.get('published_at','')).replace('Z','+00:00'))
            captured=datetime.fromisoformat(a['captured_at'])
            expiry=published+timedelta(hours=policy['expiry_hours'])
            if published.tzinfo is None or not published<=captured<=now<=expiry:continue
        except (ValueError,KeyError,TypeError):continue
        url=a.get('url','')
        if not re.match(r'https://(?:www\.)?moneycontrol\.com/news/',url):continue
        title=a['headline'];pos=bool(positive.search(title));neg=bool(negative.search(title))
        if pos==neg:continue
        matched.append({**a,'symbol':symbol,'polarity':'NEGATIVE' if neg else 'POSITIVE','confidence':'RULE-BASED / REVIEW','expiry':expiry.isoformat()})
    contrary=any(a['polarity']==('NEGATIVE' if side=='long' else 'POSITIVE') for a in matched)
    return {'passed':not contrary,'status':'CONTRARY MATERIAL NEWS' if contrary else 'MATCHED MATERIAL NEWS' if matched else 'UNKNOWN','articles':matched}

def captured_news(db,observed):
    import snapshot_store
    has=db.execute('PRAGMA table_info(browser_snapshots)').fetchall()
    if not any(r[1] in ('links_json','snapshot_path') for r in has):return []
    articles=[]
    for snapshot_id,captured in db.execute("SELECT id,captured_at_utc FROM browser_snapshots WHERE source LIKE 'moneycontrol_%' AND captured_at_utc<=? ORDER BY id DESC LIMIT 12",(observed,)).fetchall():
        try:links=snapshot_store.payload(db,snapshot_id)['links']
        except (OSError,ValueError,KeyError):links=[]  # a missing/corrupt file must not stop evaluation; news stays UNKNOWN
        for a in links:articles.append({**a,'captured_at':captured})
    return articles
