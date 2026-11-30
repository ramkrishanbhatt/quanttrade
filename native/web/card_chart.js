// Card chart (display only, 2026-11-03 v2; 2026-11-04 v3 corrections after Astra's review). Shared byte-identical by both dashboards. Adds a "Chart" tab to the trade card:
// candles from the native app's /api/candles (stored data only), TradingView/Chartink-style indicators, the "MAST Trend"
// study (Pine v4, (c) NiftyKishore, MPL-2.0) with its long/short state transitions, and the selected card's own levels.
// Indicator maths mirrors qtn/mast_core.py. Nothing here places, changes or ranks a trade.
(function(root){
 'use strict';
 // ---------------------------------------------------------------- indicators (pure; null until warmed up)
 // Lengths must be positive integers; anything else gives an all-null series (never NaN on the chart).
 const okLen=n=>Number.isInteger(n)&&n>0;
 function sma(x,n){const o=Array(x.length).fill(null);if(!okLen(n))return o;let s=0,k=0;for(let i=0;i<x.length;i++){if(x[i]===null){s=0;k=0;continue;}s+=x[i];k++;if(k>n){s-=x[i-n];k=n;}if(k===n)o[i]=s/n;}return o;}
 function ema(x,n){const o=Array(x.length).fill(null),k=2/(n+1);if(!okLen(n))return o;for(let i=n-1;i<x.length;i++)o[i]=i===n-1?x.slice(0,n).reduce((a,b)=>a+b,0)/n:x[i]*k+o[i-1]*(1-k);return o;}
 function rma(x,n){const o=Array(x.length).fill(null);if(!okLen(n))return o;for(let i=0;i<x.length;i++){if(i>0&&o[i-1]!==null)o[i]=(x[i]+(n-1)*o[i-1])/n;else if(i>=n-1&&x.slice(i-n+1,i+1).every(v=>v!==null))o[i]=x.slice(i-n+1,i+1).reduce((a,b)=>a+b,0)/n;}return o;}
 function atr(h,l,c,n){return rma(c.map((_,i)=>i?Math.max(h[i]-l[i],Math.abs(h[i]-c[i-1]),Math.abs(l[i]-c[i-1])):h[0]-l[0]),n);}
 // Literal port of mast_core.pine_supertrend: direction -1 = uptrend (line = lower band), +1 = downtrend.
 function supertrend(h,l,c,factor,n){
  const a=atr(h,l,c,n),N=c.length,line=Array(N).fill(null),dir=Array(N).fill(null),up=Array(N).fill(null),lo=Array(N).fill(null);
  for(let i=0;i<N;i++){
   if(a[i]===null)continue;
   const src=(h[i]+l[i])/2;let u=src+factor*a[i],lw=src-factor*a[i];
   const pl=i&&lo[i-1]!==null?lo[i-1]:0,pu=i&&up[i-1]!==null?up[i-1]:0,cp=i?c[i-1]:null;
   lw=(lw>pl||(cp!==null&&cp<pl))?lw:pl;u=(u<pu||(cp!==null&&cp>pu))?u:pu;
   let d;if(!i||a[i-1]===null)d=1;else if(line[i-1]===pu)d=c[i]>u?-1:1;else d=c[i]<lw?1:-1;
   lo[i]=lw;up[i]=u;dir[i]=d;line[i]=d===-1?lw:u;
  }
  return {line,dir};
 }
 function bollinger(c,n,k){if(!okLen(n))n=0;const m=sma(c,n),sd=m.map((v,i)=>v===null?null:Math.sqrt(c.slice(i-n+1,i+1).reduce((s,x)=>s+(x-v)**2,0)/n));return {mid:m,upper:m.map((v,i)=>v===null?null:v+k*sd[i]),lower:m.map((v,i)=>v===null?null:v-k*sd[i])};}
 function rsi(c,n){const g=c.map((v,i)=>i?Math.max(v-c[i-1],0):null),d=c.map((v,i)=>i?Math.max(c[i-1]-v,0):null);const ag=rma(g.slice(1),n),al=rma(d.slice(1),n);return [null,...ag.map((v,i)=>v===null?null:al[i]===0?100:100-100/(1+v/al[i]))];}
 function macd(c,f,s,sig){const a=ema(c,f),b=ema(c,s),m=a.map((v,i)=>v===null||b[i]===null?null:v-b[i]);const first=m.findIndex(v=>v!==null);const sg=Array(c.length).fill(null);if(first>=0){const e=ema(m.slice(first),sig);e.forEach((v,i)=>sg[first+i]=v);}return {macd:m,signal:sg,hist:m.map((v,i)=>v===null||sg[i]===null?null:v-sg[i])};}
 // Session VWAP: resets each IST day (bar times are IST wall-clock seconds).
 function vwap(bars){let day=null,pv=0,vv=0;return bars.map(b=>{const d=Math.floor(b.t/86400);if(d!==day){day=d;pv=0;vv=0;}const tp=(b.h+b.l+b.c)/3;pv+=tp*(b.v||0);vv+=b.v||0;return vv?pv/vv:null;});}
 // MAST Trend colour per bar (the study's own col2 expression; same as mast_core.mast_colour).
 function mastColour(c,ma,st){if(c===null||ma===null||st===null)return null;return c<ma?(c>st?'blue':'red'):(c<st?'purple':'lime');}
 // Strategy state, as mast_core.mast_state: strict comparisons, equality NEUTRAL, missing UNKNOWN.
 function mastStates(c,ma,st){return c.map((v,i)=>ma[i]===null||st[i]===null?'UNKNOWN':v>ma[i]&&v>st[i]?'BULL':v<ma[i]&&v<st[i]?'BEAR':'NEUTRAL');}
 // Fresh transitions (mast_core.fresh_signal): long = BULL after a KNOWN non-BULL; short = BEAR after a KNOWN non-BEAR.
 // A long is entered at the next bar's open and exits at the open after the first non-BULL bar (live MAST long rule);
 // shorts are same-session in the app, so no multi-bar result is shown for them.
 function mastSignals(bars,states){
  const out=[];
  for(let i=1;i<states.length;i++){
   const s=states[i],p=states[i-1];
   if(s==='UNKNOWN'||p==='UNKNOWN')continue;
   if(s==='BULL'&&p!=='BULL'){
    const sig={i,side:'long',forming:i===bars.length-1};
    if(i+1<bars.length){const e=bars[i+1].o;let x=null;for(let j=i+1;j<states.length;j++){if(states[j]!=='BULL'&&states[j]!=='UNKNOWN'){x=j+1<bars.length?bars[j+1].o:null;sig.open=x===null;break;}}
     sig.pct=x!==null?100*(x/e-1):100*(bars[bars.length-1].c/e-1);if(x===null)sig.open=true;}
    out.push(sig);
   }else if(s==='BEAR'&&p!=='BEAR')out.push({i,side:'short',forming:i===bars.length-1});
  }
  return out;
 }
 // Traditional pivots from the previous period's high/low/close, exactly as TradingView documents
 // "Pivot Points Standard: Traditional" (support/solutions/43000521824): R3 = 2P + (H - 2L), S3 = 2P - (2H - L), etc.
 function pivotLevels(h,l,c){const p=(h+l+c)/3;return {P:p,R1:2*p-l,S1:2*p-h,R2:p+(h-l),S2:p-(h-l),R3:2*p+(h-2*l),S3:2*p-(2*h-l),
  R4:3*p+(h-3*l),S4:3*p-(3*h-l),R5:4*p+(h-4*l),S5:4*p-(4*h-l)};}
 // Auto pivot timeframe as documented by TradingView: up to 15m -> 1D, above 15m and below 1D -> 1W, 1D and above -> 1M.
 // Periods are always built from daily bars, so a week straddling two months cannot corrupt a monthly high/low/close.
 const PIVOT_PERIOD={'1m':'day','5m':'day','15m':'day','1h':'week','1d':'month','1w':'month'};
 function periodKey(t,kind){const d=new Date(t*1000),y=d.getUTCFullYear(),m=d.getUTCMonth();
  if(kind==='day')return Math.floor(t/86400);if(kind==='month')return y*12+m;if(kind==='year')return y;
  const day=Math.floor(t/86400);return day-((new Date(day*86400000).getUTCDay()+6)%7);}
 // Groups chart bars into periods; each period gets levels from the previous COMPLETED period of `base` bars.
 function pivotPeriods(bars,base,kind,count){
  const hlc=new Map();for(const b of base){const k=periodKey(b.t,kind),x=hlc.get(k);if(!x)hlc.set(k,{h:b.h,l:b.l,c:b.c});else{x.h=Math.max(x.h,b.h);x.l=Math.min(x.l,b.l);x.c=b.c;}}
  const keys=[...hlc.keys()].sort((a,b)=>a-b),groups=[];
  for(const b of bars){const k=periodKey(b.t,kind);if(!groups.length||groups[groups.length-1].k!==k)groups.push({k,start:b.t,end:b.t});else groups[groups.length-1].end=b.t;}
  const out=[];for(const g of groups){const prev=keys.filter(k=>k<g.k).pop();if(prev===undefined)continue;const x=hlc.get(prev);out.push({start:g.start,end:g.end,levels:pivotLevels(x.h,x.l,x.c)});}
  return out.slice(-count);
 }

 const num=v=>{const n=typeof v==='string'&&v.trim()!==''?Number(v):v;return typeof n==='number'&&Number.isFinite(n)?n:null;};
 const wall=v=>{const t=Date.parse(v);return Number.isNaN(t)?null:Math.floor(t/1000)+19800;};
 // Levels for the selected card from its own recorded fields only (a MAST position has no stop/target).
 function levels(c){
  if(!c)return [];
  const p=c.position_details||{},L=[];
  const add=(price,title,color,style)=>{const v=num(price);if(v!==null)L.push({price:v,title,color,style});};
  add(p.entry_price??c.entry_ltp,c.side==='short'?'Short entry':'Entry',c.side==='short'?'#ff5c7a':'#00c8bc',0);
  const mast=p.multi_day||/MAST_WEEKLY/.test(String(p.strategy||c.rules_version||''));
  if(!mast){add(c.initial_stop,'Initial SL','#ef5350',2);add(p.trailing_stop??c.trailing_stop,'Trail SL','#ff8a80',1);
   add(p.target1??c.target1??c.t1,'T1','#66bb6a',2);add(p.target2??c.target2??c.t2,'T2','#2e7d32',2);}
  add(p.exit_price??c.exit_signal_ltp,'Exit','#bdbdbd',1);
  return L;
 }
 function markers(c,bars){
  if(!c||!bars.length)return [];
  const p=c.position_details||{},out=[],short=c.side==='short';
  const at=t=>{if(t===null)return null;let k=null;for(const b of bars){if(b.t<=t)k=b.t;else break;}return k;};
  const e=at(wall(p.entry_time||p.entry_quote_time||c.entry_time||c.first_discovery)),x=at(wall(p.exit_time||p.exit_quote_time||c.exit_signal_time));
  const ep=num(p.entry_price??c.entry_ltp),xp=num(p.exit_price??c.exit_signal_ltp);
  if(e!==null)out.push({time:e,position:short?'aboveBar':'belowBar',color:short?'#ff5c7a':'#00c8bc',shape:short?'arrowDown':'arrowUp',text:'Card '+(short?'SHORT':'LONG')+(ep!==null?' @'+ep:'')});
  if(x!==null)out.push({time:x,position:short?'belowBar':'aboveBar',color:'#bdbdbd',shape:'circle',text:'Exit'+(xp!==null?' @'+xp:'')});
  return out.sort((a,b)=>a.time-b.time);
 }

 // Per-field schema: 'i' = integer length [1,500], 'f' = decimal factor (0,20], 'b' = RSI band [0,100]; plus cross-field rules.
 const SCHEMA={vol:'i',piv:'ii',st:'if',sma:'i',ema:'i',vwap:'',bb:'if',mast:'iif',msig:'',mbar:'',rsi:'iibb',macd:'iii'};
 function validParams(k,p){const s=SCHEMA[k];if(!s||!Array.isArray(p)||p.length!==s.length)return false;
  if(!p.every((v,i)=>typeof v==='number'&&Number.isFinite(v)&&(s[i]==='i'?Number.isInteger(v)&&v>=1&&v<=500:s[i]==='f'?v>0&&v<=20:v>=0&&v<=100)))return false;
  if(k==='piv'&&p[1]>5)return false;if(k==='rsi'&&!(p[2]>p[3]))return false;if(k==='macd'&&!(p[0]<p[1]))return false;return true;}
 const api={sma,ema,rma,atr,supertrend,bollinger,rsi,macd,vwap,mastColour,mastStates,mastSignals,pivotLevels,pivotPeriods,periodKey,PIVOT_PERIOD,levels,markers,validParams};
 // HOSTED-SAME-ORIGIN-V1: hosted pages (http/https on a non-loopback host) call their own origin; local use is unchanged.
 function appBase(loc){return loc&&(loc.port==='8788'||(/^https?:$/.test(loc.protocol||'')&&!/^(127\.0\.0\.1|localhost|\[::1\])$/.test(loc.hostname||'')))?'':'http://127.0.0.1:8788';}
 api.appBase=appBase;
 root.CardChart=api;
 if(typeof module!=='undefined'&&module.exports){module.exports=api;return;}

 // ---------------------------------------------------------------- settings
 const TFS=['1m','5m','15m','1h','1d','1w'];
 // p = periods. Defaults follow the user's TradingView / Chartink layouts (3 Nov screenshots).
 const DEF={vol:{on:true,p:[9]},piv:{on:true,p:[15,5]},st:{on:true,p:[10,3]},sma:{on:true,p:[10]},ema:{on:true,p:[10]},vwap:{on:true,p:[]},
  bb:{on:true,p:[20,2]},mast:{on:false,p:[10,10,3]},msig:{on:false,p:[]},mbar:{on:false,p:[]},rsi:{on:true,p:[14,14,60,40]},macd:{on:true,p:[12,26,9]}};
 const META={vol:['Volume','SMA'],piv:['Pivots Traditional','periods','levels'],st:['SuperTrend','ATR','factor'],sma:['SMA','length'],ema:['EMA','length'],vwap:['VWAP'],
  bb:['Bollinger','length','σ'],mast:['MAST Trend','SMA','ATR','factor'],msig:['MAST long/short signals'],mbar:['Colour candles by MAST'],rsi:['RSI','length','SMA','upper','lower'],macd:['MACD','fast','slow','signal']};
 const PRESETS={
  standard:{label:'Standard',on:['vol','piv','st','sma','ema','vwap','bb','rsi','macd']},
  mast:{label:'MAST weekly',on:['vol','mast','msig','rsi','macd'],tf:'1w'},
  clean:{label:'Clean',on:['vol','vwap','st','rsi']}};
 const KEY='quanttrade.cardchart.v2';
 const clone=o=>JSON.parse(JSON.stringify(o));
 let cfg={tf:'15m',preset:'standard',ind:clone(DEF)};
 try{const s=JSON.parse(localStorage.getItem(KEY)||'null');if(s&&TFS.includes(s.tf)){cfg.tf=s.tf;cfg.preset=PRESETS[s.preset]?s.preset:'custom';
  for(const k in DEF)if(s.ind?.[k]){const p=(s.ind[k].p||[]).map(Number);cfg.ind[k]={on:!!s.ind[k].on,p:validParams(k,p)?p:DEF[k].p.slice()};}}}catch(_){}
 const save=()=>{try{localStorage.setItem(KEY,JSON.stringify(cfg));}catch(_){}};
 const base=root.CARD_CHART_BASE??appBase(location);
 const C={up:'#26a69a',down:'#ef5350',ema:'#26c6da',sma:'#ff9800',vwap:'#2962ff',bb:'#5c9ded',stUp:'#2e7d32',stDn:'#c62828',piv:'#f59f00',
  lime:'#00e676',blue:'#2962ff',red:'#ff1744',purple:'#aa00ff',rsi:'#7e57c2',rsiMa:'#2196f3',macd:'#2196f3',sig:'#ff9800',grid:'#161e2e',text:'#9aa4b2',bg:'#0b0f17'};
 const A={lime:'rgba(0,230,118,.3)',blue:'rgba(41,98,255,.3)',red:'rgba(255,23,68,.3)',purple:'rgba(170,0,255,.3)'};
 const fmt=v=>v===null||v===undefined||!Number.isFinite(v)?'—':Math.abs(v)>=1000?v.toFixed(2):Math.abs(v)>=1?v.toFixed(2):v.toFixed(3);
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

 // Canvas overlay for what Lightweight Charts has no series for (band fills, period pivots). Drawn behind candles.
 class Overlay{
  constructor(paint,front){this.paint=paint;this.front=!!front;}
  attached(p){this.chart=p.chart;this.series=p.series;this.req=p.requestUpdate;}
  detached(){}
  updateAllViews(){}
  paneViews(){const self=this,p=t=>t.useBitmapCoordinateSpace(s=>self.paint(s,self.chart,self.series));
   return [{zOrder:()=>self.front?'normal':'bottom',renderer:()=>self.front?{draw:p}:{draw(){},drawBackground:p}}];}
 }
 // Fill between two value arrays, one colour per segment; a segment is skipped where `brk` marks a regime change.
 function bandPaint(pts){return ({context:ctx,horizontalPixelRatio:hr,verticalPixelRatio:vr},chart,series)=>{
  const ts=chart.timeScale();let prev=null;
  for(const p of pts){const x=ts.timeToCoordinate(p.time),ya=p.a==null?null:series.priceToCoordinate(p.a),yb=p.b==null?null:series.priceToCoordinate(p.b);
   if(x===null||ya===null||yb===null||p.brk){prev=x===null||ya===null||yb===null?null:{x,ya,yb};continue;}
   if(prev&&p.color){ctx.fillStyle=p.color;ctx.beginPath();ctx.moveTo(prev.x*hr,prev.ya*vr);ctx.lineTo(x*hr,ya*vr);ctx.lineTo(x*hr,yb*vr);ctx.lineTo(prev.x*hr,prev.yb*vr);ctx.closePath();ctx.fill();}
   prev={x,ya,yb};}};}
 // Line with real gaps (Pine plot.style_linebr): Lightweight Charts joins points across whitespace, so draw it here.
 function linePaint(t,vals,color,width){return ({context:ctx,horizontalPixelRatio:hr,verticalPixelRatio:vr},chart,series)=>{
  const ts=chart.timeScale();ctx.strokeStyle=color;ctx.lineWidth=Math.max(1,width*hr);ctx.lineJoin='round';let open=false;ctx.beginPath();
  for(let i=0;i<vals.length;i++){const x=vals[i]==null?null:ts.timeToCoordinate(t[i]),y=x===null?null:series.priceToCoordinate(vals[i]);
   if(x===null||y===null){open=false;continue;}if(open)ctx.lineTo(x*hr,y*vr);else{ctx.moveTo(x*hr,y*vr);open=true;}}
  ctx.stroke();};}
 function pivotPaint(periods,names,lastOpen){return ({context:ctx,horizontalPixelRatio:hr,verticalPixelRatio:vr,bitmapSize},chart,series)=>{
  const ts=chart.timeScale();ctx.font=Math.round(10*vr)+'px system-ui,sans-serif';ctx.textBaseline='bottom';
  periods.forEach((g,gi)=>{let x0=ts.timeToCoordinate(g.start),x1=ts.timeToCoordinate(g.end);if(x0===null||x1===null)return;
   if(gi===periods.length-1&&lastOpen)x1=bitmapSize.width/hr;
   for(const n of names){const y=series.priceToCoordinate(g.levels[n]);if(y===null)continue;
    ctx.strokeStyle=n==='P'?'rgba(245,159,0,.95)':'rgba(245,159,0,.6)';ctx.lineWidth=Math.max(1,Math.round(hr));
    ctx.beginPath();ctx.moveTo(x0*hr,Math.round(y*vr)+.5);ctx.lineTo(x1*hr,Math.round(y*vr)+.5);ctx.stroke();
    if(x1-x0>26){ctx.fillStyle='rgba(245,159,0,.85)';ctx.fillText(n,x0*hr+2*hr,y*vr-1*vr);}}});};}

 // ---------------------------------------------------------------- UI (browser only)
 let chart=null,shown=null,timer=null,seq=0,ro=null;
 const cur=()=>{try{return typeof selected!=='undefined'?selected:null;}catch(_){return null;}};
 const symOf=c=>c?(c.dashboard_symbol||c.symbol||'').toUpperCase():'';
 const intraday=()=>/m|h/.test(cfg.tf);
 const CSS=`
#cv-chart .qcc{padding:6px 10px 8px;font:11px/1.3 system-ui,-apple-system,Segoe UI,sans-serif;color:#dfe6f3}
#cv-chart .qcc-bar{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:5px}
#cv-chart .qcc-sym{font-weight:700;font-size:13px;margin-right:4px}
#cv-chart .qcc-seg{display:inline-flex;border:1px solid #243049;border-radius:5px;overflow:hidden}
#cv-chart .qcc-seg button,#cv-chart .qcc-btn{background:#111827;color:#c9d2e0;border:0;border-radius:0;padding:3px 8px;font:inherit;cursor:pointer;line-height:1.4;min-width:0}
#cv-chart .qcc-seg button+button{border-left:1px solid #243049}
#cv-chart .qcc-seg button.on{background:#0f2b33;color:#00c8bc;font-weight:700}
#cv-chart .qcc-btn{border:1px solid #243049;border-radius:5px}
#cv-chart .qcc-btn:hover,#cv-chart .qcc-seg button:hover{color:#fff}
#cv-chart select.qcc-btn{padding:3px 4px}
#cv-chart .qcc-sp{flex:1}
#cv-chart .qcc-menu{position:absolute;z-index:20;right:10px;top:34px;background:#0f1522;border:1px solid #243049;border-radius:6px;padding:8px;box-shadow:0 8px 24px rgba(0,0,0,.5);display:grid;grid-template-columns:auto 1fr;gap:5px 10px;align-items:center;max-width:min(470px,calc(100% - 20px))}
#cv-chart .qcc-menu label{display:flex;align-items:center;gap:5px;white-space:nowrap;cursor:pointer}
#cv-chart .qcc-menu input[type=number]{width:46px;padding:1px 3px;background:#111827;color:#dfe6f3;border:1px solid #243049;border-radius:3px;font:inherit}
#cv-chart .qcc-menu .qcc-p{display:flex;gap:4px;align-items:center;color:#8a94a6}
#cv-chart .qcc-chips{display:flex;gap:4px;flex-wrap:wrap;margin-bottom:5px}
#cv-chart .qcc-chip{padding:2px 7px;border-radius:10px;border:1px solid #243049;background:#111827;white-space:nowrap}
#cv-chart .qcc-chip.up{color:#26a69a;border-color:#1d5a52;background:#0c201d}
#cv-chart .qcc-chip.dn{color:#ef5350;border-color:#6b2523;background:#241010}
#cv-chart .qcc-chip.nt{color:#c9a227;border-color:#5a4a14;background:#1d190b}
#cv-chart .qcc-host{position:relative;width:100%;height:540px;border:1px solid #1a2333;border-radius:6px;overflow:hidden}
#cv-chart .qcc-legend{position:absolute;left:8px;top:6px;z-index:5;pointer-events:none;font:11px/1.45 system-ui,sans-serif;color:#9aa4b2;text-shadow:0 0 3px #0b0f17}
#cv-chart .qcc-legend b{color:#dfe6f3;font-weight:600}
#cv-chart .qcc-pl{position:absolute;left:8px;z-index:5;pointer-events:none;font:11px system-ui,sans-serif;color:#9aa4b2;text-shadow:0 0 3px #0b0f17}
#cv-chart .qcc-note{font-size:10px;color:#7d8798;margin-top:4px}
#cv-chart.qcc-full{position:fixed!important;inset:0;z-index:9999;background:#0b0f17;overflow:auto}
#cv-chart.qcc-full .qcc-host{height:calc(100vh - 92px)}`;

 function mount(){
  const nav=document.getElementById('card-nav'),panel=document.getElementById('card-panel');
  if(!nav||!panel||document.getElementById('cv-chart'))return;
  const st=document.createElement('style');st.textContent=CSS;document.head.appendChild(st);
  const s=document.createElement('section');s.className='card-view';s.id='cv-chart';
  const b=document.createElement('button');b.className='cnav-tab';b.textContent='Chart';
  b.onclick=()=>{if(typeof switchCard==='function')switchCard('chart',b);draw(true);requestAnimationFrame(()=>s.scrollIntoView({block:'start',behavior:'smooth'}));};
  nav.insertBefore(b,nav.children[1]||null);
  s.innerHTML='<div class="qcc" style="position:relative"><div class="qcc-bar" id="qcc-bar"></div><div class="qcc-chips" id="qcc-chips"></div>'+
   '<div class="qcc-host" id="qcc-host"><div class="qcc-legend" id="qcc-legend"></div></div><div class="qcc-note" id="qcc-note"></div></div>';
  const after=document.getElementById('cv-overview');after?after.after(s):panel.appendChild(s);
  controls();
  new MutationObserver(()=>{if(s.classList.contains('active'))draw(false);}).observe(document.getElementById('card-sym')||s,{childList:true,subtree:true,characterData:true});
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&s.classList.contains('qcc-full'))full(false);});
  document.addEventListener('click',e=>{const m=document.getElementById('qcc-menu');if(m&&!m.contains(e.target)&&e.target.id!=='qcc-ind')m.remove();});
 }
 function full(on){const s=document.getElementById('cv-chart');s.classList.toggle('qcc-full',on);controls();}
 function controls(){
  const bar=document.getElementById('qcc-bar'),isFull=document.getElementById('cv-chart')?.classList.contains('qcc-full');
  bar.innerHTML='<span class="qcc-sym" id="qcc-sym"></span><span class="qcc-seg">'+TFS.map(t=>`<button data-tf="${t}" class="${t===cfg.tf?'on':''}">${t.toUpperCase()}</button>`).join('')+'</span>'+
   `<select class="qcc-btn" id="qcc-preset" title="Indicator preset">${Object.entries(PRESETS).map(([k,v])=>`<option value="${k}" ${k===cfg.preset?'selected':''}>${v.label}</option>`).join('')}${cfg.preset==='custom'?'<option value="custom" selected>Custom</option>':''}</select>`+
   '<button class="qcc-btn" id="qcc-ind" title="Indicators and periods">Indicators ▾</button><span class="qcc-sp"></span>'+
   '<button class="qcc-btn" id="qcc-fit" title="Fit all bars">Fit</button>'+
   `<button class="qcc-btn" id="qcc-full" title="${isFull?'Exit full screen (Esc)':'Full screen'}">${isFull?'✕':'⛶'}</button>`;
  bar.querySelectorAll('[data-tf]').forEach(x=>x.onclick=()=>{cfg.tf=x.dataset.tf;save();controls();draw(true);});
  bar.querySelector('#qcc-preset').onchange=e=>{const p=PRESETS[e.target.value];if(!p)return;cfg.preset=e.target.value;for(const k in cfg.ind)cfg.ind[k].on=p.on.includes(k);if(p.tf)cfg.tf=p.tf;save();controls();draw(true);};
  bar.querySelector('#qcc-ind').onclick=e=>{e.stopPropagation();menu();};
  bar.querySelector('#qcc-fit').onclick=()=>chart&&chart.timeScale().fitContent();
  bar.querySelector('#qcc-full').onclick=()=>full(!isFull);
  const sym=symOf(cur());document.getElementById('qcc-sym').textContent=sym||'—';
 }
 function menu(){
  const old=document.getElementById('qcc-menu');if(old){old.remove();return;}
  const m=document.createElement('div');m.className='qcc-menu';m.id='qcc-menu';
  m.innerHTML=Object.keys(DEF).map(k=>`<label><input type="checkbox" data-ind="${k}" ${cfg.ind[k].on?'checked':''}>${esc(META[k][0])}</label><span class="qcc-p">${cfg.ind[k].p.map((v,i)=>`${esc(META[k][i+1])}<input type="number" step="${SCHEMA[k][i]==='f'?'any':'1'}" min="${SCHEMA[k][i]==='b'?0:1}" data-p="${k}:${i}" value="${v}">`).join('')}</span>`).join('')+
   '<span></span><span><button class="qcc-btn" id="qcc-reset">Reset defaults</button></span>';
  document.querySelector('#cv-chart .qcc').appendChild(m);
  const changed=()=>{cfg.preset='custom';save();controls();draw(true);};
  m.querySelectorAll('[data-ind]').forEach(x=>x.onchange=()=>{cfg.ind[x.dataset.ind].on=x.checked;changed();});
  m.querySelectorAll('[data-p]').forEach(x=>x.onchange=()=>{const [k,i]=x.dataset.p.split(':'),v=Number(x.value),next=cfg.ind[k].p.slice();next[+i]=v;if(validParams(k,next)){cfg.ind[k].p=next;changed();}else{x.value=cfg.ind[k].p[+i];x.title='Rejected: lengths are whole numbers 1-500, factors 0-20, RSI upper > lower, MACD fast < slow';}});
  m.querySelector('#qcc-reset').onclick=()=>{cfg={tf:cfg.tf,preset:'standard',ind:clone(DEF)};save();m.remove();controls();draw(true);};
 }
 // Bounded LRU of HTTP results (CACHE_MAX symbol|timeframe responses); oldest evicted first.
 const cache=new Map(),CACHE_MAX=12;
 async function get(sym,tf){const k=sym+'|'+tf,c=cache.get(k);if(c&&Date.now()-c.at<(/m|h/.test(tf)?25000:60000)){cache.delete(k);cache.set(k,c);return c.data;}
  const r=await fetch(base+'/api/candles?symbol='+encodeURIComponent(sym)+'&tf='+tf,{cache:'no-store'});if(r.ok===false)throw Error('HTTP '+r.status);
  const data=await r.json();if(!data||!Array.isArray(data.bars))throw Error('bad response');
  cache.delete(k);cache.set(k,{at:Date.now(),data});while(cache.size>CACHE_MAX)cache.delete(cache.keys().next().value);return data;}
 // Refresh cadence for the forming bar (every timeframe forms), and capped exponential backoff after failures.
 const REFRESH={intraday:30000,daily:120000},RETRY=[5000,10000,20000,40000,80000,120000];
 let drawn=null,drawnSig=null,fails=0;
 const el=id=>document.getElementById(id),dim=on=>{const h=el('qcc-host');if(h&&h.style)h.style.opacity=on?'.35':'';};
 // Removes everything that belongs to the previously charted symbol at once: canvas, levels, markers, chips, legend, pane labels.
 function clearChart(msg){
  if(chart){try{chart.remove();}catch(_){}chart=null;}
  if(ro){ro.disconnect();ro=null;}drawn=null;drawnSig=null;
  const host=el('qcc-host'),lg=el('qcc-legend'),ch=el('qcc-chips');
  if(host&&host.querySelectorAll)host.querySelectorAll('.qcc-pl').forEach(e=>e.remove());
  dim(false);
  if(ch)ch.innerHTML='';if(lg)lg.innerHTML=msg?esc(msg):'';
 }
 const clock=ms=>new Date(ms+19800000).toISOString().slice(11,19);
 const barTime=t=>{const d=new Date(t*1000).toISOString();return cfg.tf==='1d'||cfg.tf==='1w'?d.slice(0,10):d.slice(0,16).replace('T',' ');};
 function schedule(delay){clearTimeout(timer);const s=el('cv-chart');
  if(s&&s.classList&&s.classList.contains('active')&&!(typeof document.hidden==='boolean'&&document.hidden))timer=setTimeout(()=>draw(true),delay);}
 // FNV-1a over every bar's time and OHLCV: any corrected or back-filled candle changes it.
 function fingerprint(bars){if(!bars||!bars.length)return '0';let h=2166136261;
  for(const x of bars)for(const v of [x.t,x.o,x.h,x.l,x.c,x.v||0]){const str=String(v);for(let i=0;i<str.length;i++){h^=str.charCodeAt(i);h=Math.imul(h,16777619);}h^=124;h=Math.imul(h,16777619);}
  return bars.length+':'+(h>>>0).toString(16);}
 // One success note for every successful response; it replaces any earlier STALE/retry warning.
 function okNote(data,unchanged){const bars=data.bars,lastT=bars.length?bars[bars.length-1].t:null;
  return (bars.length?bars.length+' bars · last bar '+barTime(lastT)+' IST (may still be forming) · ':'')+(unchanged?'checked ':'loaded ')+clock(Date.now())+' IST'+
   (unchanged?' (no new data)':'')+' · '+(data.source||'')+'. Display only: levels are the card\'s recorded values; chart signals ignore the live MAST warm-up/data-quality rules; VWAP is bar-based (HLC3), not exchange ATP. Scroll to zoom, drag to pan.';}
 async function draw(force){
  const c=cur(),sym=symOf(c),host=el('qcc-host'),note=el('qcc-note');
  if(!host)return;
  const symEl=el('qcc-sym');if(symEl)symEl.textContent=sym||'—';
  const id=sym+'|'+cfg.tf+'|'+(c?.key||''),want=id+'|'+JSON.stringify(cfg.ind);
  if(!force&&want===shown)return;shown=want;clearTimeout(timer);const my=++seq;
  // A different symbol/timeframe/card must never leave the previous chart on screen while loading or after a failure.
  if(drawn!==id)clearChart(sym?'Loading '+sym+' · '+cfg.tf.toUpperCase()+' …':'');
  if(!sym){note.textContent='Select a card to chart it.';return;}
  if(typeof LightweightCharts==='undefined'){note.textContent='Chart library not loaded.';return;}
  let data,pivBase=null;
  try{data=await get(sym,cfg.tf);if(cfg.ind.piv.on)pivBase=cfg.tf==='1d'?data:await get(sym,'1d');
   if(data.symbol&&String(data.symbol).toUpperCase()!==sym)throw Error('response for '+data.symbol);}
  catch(e){
   if(my!==seq)return;
   const wait=RETRY[Math.min(fails,RETRY.length-1)];fails++;
   if(drawn===id&&chart){dim(true);note.textContent='STALE: refresh failed at '+clock(Date.now())+' IST ('+(e&&e.message||'error')+'). Showing '+sym+' as last loaded. Retrying in '+wait/1000+' s.';}
   else{clearChart(sym+' · '+cfg.tf.toUpperCase()+': candles unavailable');note.textContent='Candles unavailable for '+sym+' ('+(e&&e.message||'native app on port 8788 not reachable')+'). Retrying in '+wait/1000+' s.';}
   schedule(wait);return;}
  // Ignore a response if the selection moved on while it was in flight.
  if(my!==seq||symOf(cur())!==sym)return;
  fails=0;
  // Auto-refresh of the same chart: skip the rebuild only when every rendered input is unchanged (all candles, pivot
  // source bars, card levels and markers); keep the user's zoom when something did change.
  const sig=want+'|'+fingerprint(data.bars)+'|'+fingerprint(pivBase?.bars)+'|'+JSON.stringify(levels(c))+'|'+JSON.stringify(markers(c,data.bars));
  const same=drawn===id&&chart,unchanged=same&&sig===drawnSig;
  if(!unchanged){
   let keep=null;if(same){try{keep=chart.timeScale().getVisibleLogicalRange();}catch(_){}}
   try{render(host,data.bars,pivBase?.bars||[],c,sym,keep);drawn=id;drawnSig=sig;}
   catch(e){clearChart(sym+': chart could not be drawn');note.textContent='Chart error: '+(e&&e.message||e)+'. Check indicator settings.';return;}
  }
  dim(false);note.textContent=okNote(data,unchanged);
  schedule(intraday()?REFRESH.intraday:REFRESH.daily);
 }
 document.addEventListener('visibilitychange',()=>{if(!document.hidden&&el('cv-chart')?.classList.contains('active'))draw(true);else if(document.hidden)clearTimeout(timer);});
 function render(host,bars,pivBars,card,sym,keep){
  if(chart){chart.remove();chart=null;}
  if(ro){ro.disconnect();ro=null;}
  host.querySelectorAll('.qcc-pl').forEach(e=>e.remove());
  const legend=document.getElementById('qcc-legend'),chips=document.getElementById('qcc-chips');legend.innerHTML='';chips.innerHTML='';
  const L=LightweightCharts,I=cfg.ind,iday=intraday();
  chart=L.createChart(host,{autoSize:true,layout:{background:{color:C.bg},textColor:C.text,fontSize:11,panes:{separatorColor:'#1e2a3e',separatorHoverColor:'#2a3a55',enableResize:true}},
   grid:{vertLines:{color:C.grid},horzLines:{color:C.grid}},rightPriceScale:{borderColor:'#1e2a3e'},
   timeScale:{borderColor:'#1e2a3e',timeVisible:iday,secondsVisible:false,rightOffset:6,barSpacing:iday?7:6},crosshair:{mode:0},
   localization:{priceFormatter:p=>fmt(p)}});
  if(!bars.length){legend.innerHTML='<b>'+esc(sym)+'</b> · no stored candles for '+cfg.tf.toUpperCase();return;}
  const t=bars.map(b=>b.t),h=bars.map(b=>b.h),l=bars.map(b=>b.l),cl=bars.map(b=>b.c),n=bars.length,V={};
  const line=(vals,color,pane,o)=>{const s=chart.addSeries(L.LineSeries,{color,lineWidth:1,priceLineVisible:false,lastValueVisible:false,crosshairMarkerVisible:false,...(o||{})},pane||0);
   s.setData(vals.map((v,i)=>v===null||v===undefined?{time:t[i]}:{time:t[i],value:v}));return s;};
  // MAST Trend study (Pine v4): SMA coloured by col2, grey Supertrend stops split by direction, col2 fill at 70% transparency.
  let mcol=null,mstate=null;
  if(I.mast.on||I.msig.on||I.mbar.on){const [mn,ma,mf]=I.mast.p,m=sma(cl,mn),s=supertrend(h,l,cl,mf,ma);mcol=cl.map((v,i)=>mastColour(v,m[i],s.line[i]));mstate=mastStates(cl,m,s.line);
   V.mast={sma:m,st:s.line};
   if(I.mast.on){V.mastFill=t.map((x,i)=>({time:x,a:m[i],b:s.line[i],color:mcol[i]?A[mcol[i]]:null,brk:i>0&&s.dir[i]!==s.dir[i-1]}));
    V.mastStops=[s.line.map((v,i)=>s.dir[i]===-1?v:null),s.line.map((v,i)=>s.dir[i]===1?v:null)];
    const ms=chart.addSeries(L.LineSeries,{lineWidth:2,priceLineVisible:false,lastValueVisible:false,crosshairMarkerVisible:false},0);
    ms.setData(m.map((v,i)=>v===null?{time:t[i]}:{time:t[i],value:v,color:C[mcol[i]]||'#9e9e9e'}));}}
  if(I.bb.on){const b=bollinger(cl,I.bb.p[0],I.bb.p[1]);V.bb=b;V.bbFill=t.map((x,i)=>({time:x,a:b.upper[i],b:b.lower[i],color:'rgba(33,150,243,.07)'}));
   line(b.upper,C.bb);line(b.mid,'rgba(255,152,0,.7)');line(b.lower,C.bb);}
  const candle=chart.addSeries(L.CandlestickSeries,{upColor:C.up,downColor:C.down,borderVisible:false,wickUpColor:C.up,wickDownColor:C.down,priceLineColor:'#5d6b82'},0);
  candle.setData(bars.map((b,i)=>({time:b.t,open:b.o,high:b.h,low:b.l,close:b.c,...(I.mbar.on&&mcol&&mcol[i]?{color:C[mcol[i]],wickColor:C[mcol[i]]}:{})})));
  if(V.mastFill)candle.attachPrimitive(new Overlay(bandPaint(V.mastFill)));
  if(V.mastStops)V.mastStops.forEach(v=>candle.attachPrimitive(new Overlay(linePaint(t,v,'#9e9e9e',1),true)));
  if(V.bbFill)candle.attachPrimitive(new Overlay(bandPaint(V.bbFill)));
  if(I.piv.on&&pivBars.length){const per=pivotPeriods(bars,pivBars,PIVOT_PERIOD[cfg.tf],I.piv.p[0]),k=Math.max(1,Math.min(5,Math.round(I.piv.p[1])));
   const names=['P',...Array.from({length:k},(_,i)=>'R'+(i+1)),...Array.from({length:k},(_,i)=>'S'+(i+1))];
   if(per.length){candle.attachPrimitive(new Overlay(pivotPaint(per,names,true)));V.piv=per[per.length-1].levels;
    for(const nm of names)candle.createPriceLine({price:V.piv[nm],color:'rgba(245,159,0,.8)',lineVisible:false,axisLabelVisible:true,title:nm,axisLabelColor:'#7a5200',axisLabelTextColor:'#ffd27a'});}}
  if(I.sma.on){V.sma=sma(cl,I.sma.p[0]);line(V.sma,C.sma,0,{lineWidth:1});}
  if(I.ema.on){V.ema=ema(cl,I.ema.p[0]);line(V.ema,C.ema,0,{lineWidth:1});}
  if(I.vwap.on&&iday){V.vwap=vwap(bars);line(V.vwap,C.vwap,0,{lineWidth:2});}
  if(I.st.on){const s=supertrend(h,l,cl,I.st.p[1],I.st.p[0]);V.st=s;
   candle.attachPrimitive(new Overlay(linePaint(t,s.line.map((v,i)=>s.dir[i]===-1?v:null),C.stUp,2),true));
   candle.attachPrimitive(new Overlay(linePaint(t,s.line.map((v,i)=>s.dir[i]===1?v:null),C.stDn,2),true));}
  for(const x of levels(card))candle.createPriceLine({price:x.price,color:x.color,lineStyle:x.style,lineWidth:1,axisLabelVisible:true,title:x.title});
  let mk=markers(card,bars);
  if(I.msig.on&&mstate){V.sigs=mastSignals(bars,mstate);
   // Arrows for every transition; text only on the newest five so the chart stays readable.
   const lab=new Set(V.sigs.slice(-5));
   mk=mk.concat(V.sigs.map(s=>s.side==='long'?{time:t[s.i],position:'belowBar',color:'#00e676',shape:'arrowUp',text:!lab.has(s)?'':'MAST Long'+(s.pct!==undefined?' '+(s.pct>=0?'+':'')+s.pct.toFixed(1)+'%'+(s.open?' open':''):'')+(s.forming?' (forming)':'')}
    :{time:t[s.i],position:'aboveBar',color:'#ff1744',shape:'arrowDown',text:lab.has(s)?'MAST Short'+(s.forming?' (forming)':''):''})).sort((a,b)=>a.time-b.time);}
  if(mk.length&&L.createSeriesMarkers)L.createSeriesMarkers(candle,mk);
  if(I.vol.on){const v=chart.addSeries(L.HistogramSeries,{priceFormat:{type:'volume'},priceScaleId:'vol',priceLineVisible:false,lastValueVisible:false},0);
   v.setData(bars.map(b=>({time:b.t,value:b.v||0,color:b.c>=b.o?'rgba(38,166,154,.35)':'rgba(239,83,80,.35)'})));
   V.volMa=sma(bars.map(b=>b.v||0),I.vol.p[0]);line(V.volMa,'rgba(255,193,7,.7)',0,{priceScaleId:'vol'});
   chart.priceScale('vol').applyOptions({scaleMargins:{top:.82,bottom:0},visible:false});}
  candle.priceScale().applyOptions({scaleMargins:{top:.06,bottom:I.vol.on?.2:.06}});
  let pane=1;const paneLabels=[];
  if(I.rsi.on){const [rn,rm,hi,lo]=I.rsi.p;V.rsi=rsi(cl,rn);V.rsiMa=sma(V.rsi,rm);
   const r=line(V.rsi,C.rsi,pane,{lineWidth:1.5});line(V.rsiMa,C.rsiMa,pane);
   r.createPriceLine({price:hi,color:'#5d6b82',lineStyle:2,lineWidth:1,axisLabelVisible:false,title:''});r.createPriceLine({price:lo,color:'#5d6b82',lineStyle:2,lineWidth:1,axisLabelVisible:false,title:''});
   r.attachPrimitive(new Overlay(bandPaint(t.map(x=>({time:x,a:hi,b:lo,color:'rgba(126,87,194,.10)'})))));
   paneLabels.push({pane,html:()=>''});V.rsiPane=pane++;}
  if(I.macd.on){const [f,s,g]=I.macd.p;V.macd=macd(cl,f,s,g);const hs=chart.addSeries(L.HistogramSeries,{priceLineVisible:false,lastValueVisible:false},pane);
   hs.setData(V.macd.hist.map((v,i)=>{if(v===null)return {time:t[i]};const p=V.macd.hist[i-1]??0;return {time:t[i],value:v,color:v>=0?(v>=p?'#26a69a':'#b2dfdb'):(v<p?'#ff5252':'#ffcdd2')};}));
   line(V.macd.macd,C.macd,pane);line(V.macd.signal,C.sig,pane);V.macdPane=pane++;}
  // Relative heights keep RSI/MACD readable at any size (card, full screen, window resize).
  const ps=chart.panes();ps.forEach((p,i)=>p.setStretchFactor(i?1:ps.length>2?3:3.5));
  // One-glance chips on the newest bar.
  const i=n-1,chip=(txt,tone,title)=>`<span class="qcc-chip ${tone}" title="${esc(title||'')}">${esc(txt)}</span>`,out=[];
  if(card)out.push(chip('Card '+(card.side==='short'?'SHORT':'LONG'),card.side==='short'?'dn':'up','Direction of the selected card (its recorded side), not a chart signal'));
  if(mstate){const s=mstate[i],cc=mcol[i];out.push(chip('MAST '+s+(cc?' · '+cc:''),s==='BULL'?'up':s==='BEAR'?'dn':'nt','MAST Trend state on this timeframe (lime = above SMA & Supertrend, red = below both, blue/purple = mixed)'));}
  if(V.st)out.push(chip('ST '+(V.st.dir[i]===-1?'Up':'Down'),V.st.dir[i]===-1?'up':'dn','SuperTrend '+I.st.p.join(',')+' direction'));
  if(V.vwap&&V.vwap[i]!==null)out.push(chip((cl[i]>=V.vwap[i]?'Above':'Below')+' VWAP',cl[i]>=V.vwap[i]?'up':'dn','Session VWAP '+fmt(V.vwap[i])));
  if(V.ema&&V.sma&&V.ema[i]!==null&&V.sma[i]!==null)out.push(chip('EMA'+(V.ema[i]>=V.sma[i]?'>':'<')+'SMA',V.ema[i]>=V.sma[i]?'up':'dn','EMA '+I.ema.p[0]+' vs SMA '+I.sma.p[0]));
  if(V.rsi&&V.rsi[i]!==null){const r=V.rsi[i],m=V.rsiMa[i];out.push(chip('RSI '+r.toFixed(1)+(m!==null?(r>=m?' ↑':' ↓'):''),r>=I.rsi.p[2]?'up':r<=I.rsi.p[3]?'dn':'nt','RSI vs its SMA; above '+I.rsi.p[2]+' strong, below '+I.rsi.p[3]+' weak'));}
  if(V.macd&&V.macd.hist[i]!==null)out.push(chip('MACD '+(V.macd.hist[i]>=0?'+':'−')+(V.macd.hist[i]>=(V.macd.hist[i-1]??0)?' rising':' falling'),V.macd.hist[i]>=0?'up':'dn','MACD histogram sign and slope'));
  if(V.piv){const p=V.piv,c0=cl[i],names=['S5','S4','S3','S2','S1','P','R1','R2','R3','R4','R5'];let lo='below S5',hi='';for(let k=0;k<names.length;k++){if(c0>=p[names[k]])lo=names[k];else{hi=names[k];break;}}
   out.push(chip('Pivot '+(hi?lo+'–'+hi:'above R5'),c0>=p.P?'up':'dn','Price position between this period\'s Traditional pivot levels'));}
  chips.innerHTML=out.join('');
  // TradingView-style legend: values at the crosshair, newest bar otherwise.
  const idx=new Map(t.map((x,k)=>[x,k]));
  const show=k=>{const b=bars[k],chg=k?100*(b.c/bars[k-1].c-1):0,col=b.c>=b.o?C.up:C.down,row=[];
   row.push(`<b>${esc(sym)}</b> · ${cfg.tf.toUpperCase()} &nbsp;O <b style="color:${col}">${fmt(b.o)}</b> H <b style="color:${col}">${fmt(b.h)}</b> L <b style="color:${col}">${fmt(b.l)}</b> C <b style="color:${col}">${fmt(b.c)}</b> <span style="color:${chg>=0?C.up:C.down}">${chg>=0?'+':''}${chg.toFixed(2)}%</span>`);
   if(I.vol.on)row.push(`Vol <b>${(b.v||0).toLocaleString('en-IN')}</b> · SMA ${I.vol.p[0]} <span style="color:#ffc107">${V.volMa[k]===null?'—':Math.round(V.volMa[k]).toLocaleString('en-IN')}</span>`);
   const ind=[];
   if(V.st)ind.push(`SuperTrend ${I.st.p.join(' ')} <span style="color:${V.st.dir[k]===-1?C.stUp:C.stDn}">${fmt(V.st.line[k])}</span>`);
   if(V.sma)ind.push(`SMA ${I.sma.p[0]} <span style="color:${C.sma}">${fmt(V.sma[k])}</span>`);
   if(V.ema)ind.push(`EMA ${I.ema.p[0]} <span style="color:${C.ema}">${fmt(V.ema[k])}</span>`);
   if(V.vwap)ind.push(`VWAP (bars) <span style="color:${C.vwap}">${fmt(V.vwap[k])}</span>`);
   if(V.bb)ind.push(`BB ${I.bb.p.join(' ')} <span style="color:#ff9800">${fmt(V.bb.mid[k])}</span> <span style="color:${C.bb}">${fmt(V.bb.upper[k])} ${fmt(V.bb.lower[k])}</span>`);
   if(V.mast)ind.push(`MAST Trend ${I.mast.p[2]} ${I.mast.p[1]} <span style="color:${C[mcol[k]]||'#9e9e9e'}">${fmt(V.mast.sma[k])}</span> <span style="color:#9e9e9e">${fmt(V.mast.st[k])}</span>`);
   legend.innerHTML=row.concat(ind.map(x=>x)).join('<br>');
   const top=p=>ps.slice(0,p).reduce((s,x)=>s+x.getHeight()+1,0)+3;
   const pl=(id,p,html)=>{let e=host.querySelector('#'+id);if(!e){e=document.createElement('div');e.className='qcc-pl';e.id=id;host.appendChild(e);}e.style.top=top(p)+'px';e.innerHTML=html;};
   if(V.rsiPane)pl('qcc-pl-rsi',V.rsiPane,`RSI ${I.rsi.p[0]} SMA ${I.rsi.p[1]} <span style="color:${C.rsi}">${fmt(V.rsi[k])}</span> <span style="color:${C.rsiMa}">${fmt(V.rsiMa[k])}</span>`);
   if(V.macdPane)pl('qcc-pl-macd',V.macdPane,`MACD ${I.macd.p.join(' ')} <span style="color:${(V.macd.hist[k]??0)>=0?C.up:C.down}">${fmt(V.macd.hist[k])}</span> <span style="color:${C.macd}">${fmt(V.macd.macd[k])}</span> <span style="color:${C.sig}">${fmt(V.macd.signal[k])}</span>`);};
  let last=n-1;chart.subscribeCrosshairMove(p=>{const k=p&&p.time!==undefined?idx.get(p.time):undefined;last=k===undefined?n-1:k;show(last);});
  if(ro)ro.disconnect();ro=new ResizeObserver(()=>requestAnimationFrame(()=>chart&&show(last)));ro.observe(host);
  const vis=cfg.tf==='1w'?160:cfg.tf==='1d'?160:iday?130:150;
  chart.timeScale().setVisibleLogicalRange(keep&&Number.isFinite(keep.from)?keep:{from:Math.max(0,n-vis),to:n+5});
  requestAnimationFrame(()=>show(n-1));
 }
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount);else mount();
})(globalThis);
