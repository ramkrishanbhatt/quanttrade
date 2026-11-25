'use strict';
// Interpret observed values, never invent crossings, institutional identity or fills.
const TradingMeaning=(()=>{
 const number=v=>v===null||v===undefined||String(v).trim()===''?null:(Number.isFinite(Number(String(v).replace(/[₹,%\s,]/g,'')))?Number(String(v).replace(/[₹,%\s,]/g,'')):null);
 const get=(r,k)=>number(Object.entries(r||{}).find(([n])=>n.toLowerCase()===k)?.[1]);
 const result=(text,tone='neutral')=>({text,tone});
 function remark(key,raw,row){
  const k=key.toLowerCase(),n=number(raw),ltp=get(row,'ltp');
  if(raw===null||raw===undefined||String(raw).trim()===''||/^(n\/a|nan|unknown|—|-)$/i.test(String(raw)))return result('Unavailable · cannot confirm this condition','warn');
  if(/^UNAVAILABLE|^Not used before/.test(String(raw)))return result(String(raw),'warn')
  if(/symbol|stock name|sector|industry/.test(k)&&!/%/.test(k))return result('Source identification / classification');
  if(n===null)return result('Source text · not a numeric trading signal');
  if(/buy.*sell.*ratio/.test(k)){if(n<0)return result('Invalid negative ratio','warn');const prefix=/order/.test(k)?'Order-book imbalance (not executed trades): ':'';return n>=1.3?result(prefix+'Aggressive buying pressure','up'):n<=0.7?result(prefix+'Selling pressure dominates','down'):result(prefix+'Balanced buying / selling');}
  if(/vwap|ema|supertrend/.test(k)){if(ltp===null)return result('LTP missing · directional comparison unavailable','warn');return ltp>n?result('Bullish support reference · LTP above '+key,'up'):ltp<n?result('Bearish resistance reference · LTP below '+key,'down'):result('LTP at reference · direction undecided');}
  if(/rsi/.test(k))return n<0||n>100?result('Invalid RSI range','warn'):n>70?result('Strong momentum but overbought · chase risk','warn'):n>60?result('Strong bullish momentum zone','up'):n>=50?result('Positive momentum zone','up'):n<30?result('Oversold · rebound risk; not a buy confirmation','warn'):n<40?result('Bearish momentum zone','down'):result('Weak / neutral momentum');
  if(/adx/.test(k))return result(n>=25?'Strong trend strength · direction requires price confirmation':'Weak trend strength / range risk',n>=25?'up':'warn');
  if(/macd/.test(k))return result(n>0?'Positive MACD line · no crossover inferred':n<0?'Negative MACD line · no crossover inferred':'MACD at neutral line',n>0?'up':n<0?'down':'neutral');
  if(/vsma|v\/smar|vo 20 sma|volume.*ratio|vol\/sma/.test(k))return result(n>=1.5?'Elevated participation · volume ≥ 1.5× average':'Participation below 1.5× average',n>=1.5?'up':'warn');
  if(/avg true range|\batr\b/.test(k))return result(n>0?'Volatility / stop-distance reference · not direction':'Invalid volatility reference','warn');
  if(/buy avg qty|sell avg qty/.test(k))return result(n<0?'Invalid negative quantity':(/buy/.test(k)?'Average buyer-initiated trade size · exact Trade quantity source':'Average seller-initiated trade size')+' · not total capital flow',n<0?'warn':'neutral');
  if(/daily avg vol/.test(k))return result('Historical average daily volume · participation baseline, not current buying');
  if(/qty|quantity|trade count|volume/.test(k))return result(n<0?'Invalid negative activity':n===0?'No observed activity':'Observed participation size · compare opposing flow and history',n<0?'warn':'neutral');
  if(/roce|rown|ronw/.test(k))return result(n>=15?'Positive profitability quality annotation':'Low profitability quality annotation',n>=15?'up':'warn');
  if(/debt.*equity/.test(k))return result(n>=0&&n<=1?'Moderate leverage quality annotation':'High / invalid leverage · quality caution',n>=0&&n<=1?'up':'warn');
  if(/eps/.test(k))return result(n>0?'Positive trailing earnings': 'Non-positive trailing earnings · quality caution',n>0?'up':'warn');
  if(/market cap/.test(k))return result('Company size reference · not proof of liquidity or buying');
  if(/sector.*%|stock vs sector/.test(k))return result('Relative formula needs verification · not used as directional proof','warn');
  if(/change/.test(k))return result(n>0?'Positive session move · not since-call profit':n<0?'Negative session move · not since-call loss':'Flat session move',n>0?'up':n<0?'down':'neutral');
  if(/^(5m|15m) close$/.test(k)){const open=get(row,k.replace('close','open'));return open===null?result('Opening price missing · candle direction UNKNOWN','warn'):result((n>open?'Bullish candle body':n<open?'Bearish candle body':'Flat candle body')+' · completion unverified',n>open?'up':n<open?'down':'neutral');}
  if(k==='1m open'&&ltp!==null)return result(ltp>n?'Positive 1m direction · LTP above open':ltp<n?'Negative 1m direction · LTP below open':'Flat 1m direction',ltp>n?'up':ltp<n?'down':'neutral');
  if(/open|high|low|close|ltp|price/.test(k))return result('Price / structure reference · intraday candle completion unverified');
  if(/delivery/.test(k))return result('Delivery participation · verify publication date before use','warn');
  if(/pe|p\/b|book value/.test(k))return result('Valuation reference · compare sector; not an intraday trigger');
  return result('Available source measure · no standalone entry condition configured');
 }
 function summary(row,side){
  const short=side==='short',q=get(row,'ltp'),dir=(a,b)=>a!==null&&b!==null&&(short?a<b:a>b);
  const trend=['vwap','15m vwap','15m supertrend(7,3)'].map(k=>[k,get(row,k)]);
  const trendKnown=q!==null&&trend.every(([,n])=>n!==null),trendPass=trendKnown&&trend.every(([,n])=>dir(q,n));
  const b=get(row,'5m close'),o=get(row,'5m open'),one=get(row,'1m open');
  const buy=get(row,'5m buy qty'),sell=get(row,'5m sell qty');
  const ratio=buy!==null&&sell!==null&&buy>=0&&sell>0?buy/sell:null;
  const vol=get(row,'vo 20 sma - v/smar');
  return [result(trendKnown?(trendPass?'In trend ('+(short?'Bearish':'Bullish')+') · LTP '+(short?'below':'above')+' daily VWAP, 15m VWAP & Supertrend':'Mixed trend · price references do not all align'):'Trend UNKNOWN · required price references missing',trendPass?(short?'down':'up'):'warn'),
   result(b!==null&&o!==null&&q!==null&&one!==null?(dir(b,o)&&dir(q,one)?'In momentum · 5m & 1m direction aligned':'Mixed momentum · 5m / 1m direction not aligned'):'Momentum UNKNOWN · required intraday values missing',dir(b,o)&&dir(q,one)?(short?'down':'up'):'warn'),
   result(ratio===null?'Executed flow UNKNOWN':(short?ratio<=0.7:ratio>=1.3)?'Directional executed flow confirmed · Buy/Sell '+ratio.toFixed(2):'Executed flow too weak / opposing · Buy/Sell '+ratio.toFixed(2),ratio!==null&&(short?ratio<=0.7:ratio>=1.3)?(short?'down':'up'):'warn'),
   result(vol!==null&&vol>=1.5||!short&&ratio!==null&&ratio>=2?'Strong participation · elevated volume or permitted executed-flow strength':'Participation weak / UNKNOWN · no confirmation',vol!==null&&vol>=1.5||!short&&ratio!==null&&ratio>=2?'up':'warn')];
 }
 function filterCalls(calls,filter,session,isActive){
  const group=c=>c.current_group_scoring||c.group_scoring;
  const diamond=c=>isActive(c)&&c.tier==='DIAMOND'&&/ENTRY READY/.test(c.lifecycle_status||'');
  return calls.filter(c=>filter==='history'||c.session_date===session&&(filter==='active'?isActive(c):filter==='all'||c.side===filter)).sort((a,b)=>Number(diamond(b))-Number(diamond(a))||(group(b)?.groups_won??-1)-(group(a)?.groups_won??-1)||(group(b)?.score??b.score??b.rank_score??0)-(group(a)?.score??a.score??a.rank_score??0)||String(a.symbol).localeCompare(String(b.symbol)));
 }
 return {remark,summary,filterCalls};
})();
if(typeof module!=='undefined')module.exports=TradingMeaning;
