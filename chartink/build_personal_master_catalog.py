"""Generate source-derived catalogues and readable RFC HTML without DB changes."""
import csv,html,json,sqlite3,re
from pathlib import Path
R=Path(__file__).resolve().parent
O=R/'output/personal_master_2026-10-13'
db=sqlite3.connect(f'file:{R/"quanttrade_evidence.sqlite3"}?mode=ro',uri=True)
headers=list(json.loads(db.execute('select columns_json from dashboard_row_history order by id desc limit 1').fetchone()[0]));db.close()
def write(name,rows):
    with (O/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
catalog=[]
for h in headers:
    k=h.lower();role='AUDIT_CONTEXT';action='Keep in detail view; no extra score';meaning='Source attribute; use explicit as-of and verified expression'
    if k=='symbol':role='IDENTITY_HARD';action='Keep; add exchange/ISIN and versioned mapping';meaning='Instrument identity; exact matching'
    elif k in ['ltp','price','vwap','daily open','% change','daily high','daily low','prev day high','prev day low']:
        role='PRICE_CONTEXT';meaning='Current daily/session or previous-day price reference; verify source clock'
        if k=='ltp':role='QUOTE_HARD';action='Keep as current1m close proxy; add quote source clock'
        if k=='price':action='Rename DAY_CLOSE_FORMING; never silently substitute for LTP'
    elif k=='delivery %':role='QUARANTINE';action='Do not use until exact delivery expression verified';meaning='Pictured Daily High inputs do not establish delivery percentage'
    elif k=='stock vs sector %':role='QUARANTINE';action='Replace with aligned stock-minus-sector return in Python';meaning='Legacy sign/formula unresolved; do not score'
    elif k.startswith('1m buy') or k.startswith('1m sell'):
        role='ORDER_BOOK_AUDIT';action='Keep optional audit; no hard executed-flow or institutional vote';meaning='Pending order quantities differ from executed trade quantities'
    elif k.startswith('5m '):
        role='FORMING_TECHNICAL_AUDIT';action='Keep baseline; append fixed first5m and completed5m aliases';meaning='Current OHLC/volume/executed flow cannot be silently called completed'
    elif '15m' in k:
        role='LATER_TECHNICAL_AUDIT';action='Add completed15m mapping; not mandatory09:20';meaning='Later trend/trail references; verify prior/current offsets'
    elif k in ['ttm eps','as roce','as debt/equity']:
        role='FUNDAMENTAL_SOFT';action='Keep; add units,issuer sector,report date and available_at';meaning='Company quality score only when known before decision and comparable'
    elif k in ['market cap','ttm pe','book value','p/b','as ronw']:
        role='FUNDAMENTAL_CONTEXT';action='Keep optional detail; validate units/publication; no v1 extra score';meaning='Valuation/size/quality context; not a timing trigger'
    elif k.startswith('daily buy') or k.startswith('daily sell'):
        role='DAILY_EXECUTED_FLOW_CONTEXT';action='Keep audit; do not substitute for recent completed5m flow';meaning='Cumulative session executed quantities/VWAP/trade counts'
    elif 'volume' in k or 'vol ' in k or k.startswith('vo '):
        role='VOLUME_CONTEXT';action='Keep audit; do not compare opening cumulative volume to full-day mean for ranking';meaning='Daily cumulative / average daily volume; time-of-day bias'
    elif k in ['ema 20','ema 50']:
        role='TREND_SOFT_SOURCE';action='Append prior completed-day versions for soft score';meaning='Current daily EMA is not a completed prior-day state'
    elif k in ['rsi','adx 14','macd(26,12,9)','supertrend(7,3)','avg true range','52 w high','52 w low']:
        role='TREND_VOLATILITY_CONTEXT';action='Keep diagnostic details; no repeated v1 momentum points';meaning='Parameters/horizon must be explicit;7,3 does not equal10,3'
    catalog.append(dict(column=h,role=role,action=action,meaning=meaning,status='Observed normalized header; live expression/time not certified'))
write('COLUMN_CATALOG.csv',catalog)
inventory=json.loads((R/'output/chartink_lab_v1/original_scanners_inventory.json').read_text())
actions={
 'early-momentum-detector-2':('Discovery only','Opening Impulse replaces admission','Forming1m noise and duplicate direction vote'),
 'breakout-detector-102':('Structure trigger','Replace final role with opening/later complete setups','Forming5m and opening prior-session bar'),
 'institutional-buying-detector-2':('Executed participation/trend proxy','Merge completed same-candle flow into setups','Daily OR recent flow/volume; overlapping evidence; name is not identity'),
 'volume-blast-detector':('Direction-neutral participation','Merge volume requirement; remove separate new-dashboard vote','Same volume basis as breakout'),
 'intraday-universal-exit':('Long warning','New completed5m long warning plus position stop','Daily trend/high-volume prerequisites can delay exit'),
 'short-exit-cover-exit':('Short recovery warning','New completed5m cover warning plus position stop','Forming15m and high-volume prerequisites'),
 'top-exhaustion-short':('Rejection warning','Completed5m amber context only','Higher-high rejection not standalone short entry'),
 'swing-accumulation-builder':('Daily backdrop/carry review','Prior completed-day context; verify live Count status','Forming daily fields; not intraday timing'),
 'scanner-group-a-fresh-weekly-bull-cross':('Weekly context','Trend state optional, no entry vote','Fresh event misses ongoing trend'),
 'scanner-group-b-fresh-weekly-bear-cross':('Weekly context','Remove compulsory opening-short cross','Weekly event is not intraday trigger')}
audit=[]
for x in inventory:
    role,change,problem=actions[x['slug']]
    audit.append(dict(scanner=x['name'],url=x['url'],source_expression=x['atlas_query'],problem=problem,role=role,change=change,preserve_original=True,live_verified=False))
for name in ['Top Gainer Detector','Top Loser Detector']:
    audit.append(dict(scanner=name,url='',source_expression='UNKNOWN: absent from supplied inventory/screenshots',problem='Endpoint bias; exact filters unavailable',role='EOD outcome labels only',change='Keep audit; obtain live definition',preserve_original=True,live_verified=False))
write('SCANNER_AUDIT.csv',audit)
new=[]
def add(alias,formula,layer,required):new.append(dict(alias=alias,meaning_or_expression=formula,owner=layer,required_for=required,status='DESIGN_PENDING_LIVE_SUPPORT_AND_ADAPTER'))
for prefix,label in [('F','fixed first current-session completed5m'),('C5','latest completed5m')]:
    for field in ['OPEN','HIGH','LOW','CLOSE','VOLUME','VWAP','BUY_QTY','SELL_QTY','EXECUTED_RATIO','VOLUME_SMA20']:
        add(prefix+'_'+field,label+' '+field+';same-offset inputs','Chartink verified alias','Opening' if prefix=='F' else 'Later/exit')
for a,f in [('P5_HIGH','preceding current-session completed5m high'),('C5_EMA20','EMA20 evaluated at latest completed5m'),('C15_CLOSE','latest completed15m close'),('C15_VWAP','latest completed15m VWAP'),('C15_EMA20','EMA20 at latest completed15m'),('C15_EMA50','EMA50 at latest completed15m'),('P15_EMA20','EMA20 at preceding completed15m'),('PD_CLOSE','prior completed-day close'),('PD_EMA20','EMA20 at prior completed day'),('PD_EMA50','EMA50 at prior completed day')]:add(a,f,'Chartink verified alias','Later/trend context')
for a,f in [('BAR_END','source bar end timestamp'),('BAR_AVAILABLE_AT','time values became available'),('BAR_COMPLETED','verified completion evidence'),('QUOTE_SOURCE_AT','quote timestamp;capture clock alone insufficient'),('SCANNER_VERSION','full expression hash'),('TICK_SIZE','verified instrument tick size'),('TRADEABLE_PRODUCT','verified instrument/product eligibility'),('SECTOR_ID','dated issuer/index mapping')]:add(a,f,'Source metadata / Python','Hard data/identity as applicable')
for a,f in [('INITIAL_RISK_PCT','side-specific stop distance / quote'),('EXTENSION_PCT','favourable distance from named trigger anchor'),('RS_NIFTY','directional stock minus NIFTY return;matched clocks'),('RS_SECTOR','directional stock minus sector-index return;matched clocks'),('FUND_AVAILABLE_AT','filing information availability'),('EVENT_SOURCE_URL','original dated symbol-matched filing/headline'),('EVENT_STATUS','verified polarity/confidence/expiry and unknown states'),('SCORE_COVERAGE','sum valid weight /100'),('CALL_TIME_IST','immutable observed admission time'),('TRAIL_HISTORY','append-only source-stamped stop changes'),('AFTER_EXIT_PCT','signed current/exit minus1')]:add(a,f,'Python/database','Ranking/lifecycle')
write('NEW_COLUMNS.csv',new)
# Minimal Markdown-to-HTML for a self-contained document, no network assets.
md=(O/'STRATEGY_RFC.md').read_text();parts=[];lines=md.splitlines();i=0
while i<len(lines):
    s=lines[i]
    if s.startswith('|'):
        block=[]
        while i<len(lines) and lines[i].startswith('|'):block.append(lines[i]);i+=1
        cells=lambda line:[html.escape(v.strip()) for v in line.strip('|').split('|')]
        parts.append('<table><thead><tr>'+''.join('<th>'+v+'</th>' for v in cells(block[0]))+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+v+'</td>' for v in cells(b))+'</tr>' for b in block[2:])+'</tbody></table>');continue
    match=re.match(r'^(#{1,3}) (.*)',s)
    if match:parts.append(f'<h{len(match[1])}>{html.escape(match[2])}</h{len(match[1])}>')
    elif s.strip():parts.append('<p>'+html.escape(s)+'</p>')
    i+=1
body=''.join(parts)
body=re.sub(r'https://[^\s&lt;]+',lambda m:'<a href="'+m[0]+'">'+m[0]+'</a>',body) if False else body
doc='<!doctype html><meta charset="utf-8"><title>Personal Intraday Strategy RFC</title><style>body{font:15px system-ui;color:#182b3c;background:#f6f8fa;max-width:1250px;margin:36px auto;padding:0 24px;line-height:1.65}h1,h2{color:#086d7e}h2{margin-top:36px}table{width:100%;border-collapse:collapse;background:white;font-size:13px}td,th{border:1px solid #bdcbd6;padding:10px;vertical-align:top}th{background:#e0eef3;text-align:left}p{overflow-wrap:anywhere}@media print{body{margin:0;font-size:11px}h2{break-after:avoid}tr{break-inside:avoid}}</style>'+body
(O/'STRATEGY_RFC.html').write_text(doc)
print('Generated catalogues for',len(headers),'observed headers and',len(audit),'scanner families')
