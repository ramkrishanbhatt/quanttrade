// Astra R3 on the REAL standalone MAST weekly page script (byte-identical in both apps): same-session shorts get the
// 5-min window, weekly longs the 30-min window, a short without verified holding stays UNKNOWN. Offline, injected fetch.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const near=f=>[path.join(__dirname,f),path.join(__dirname,'..','web',f)].find(p=>fs.existsSync(p));
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
const html=fs.readFileSync(near('mast_weekly.html'),'utf8');
const src=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).join('\n');
delete require.cache[require.resolve(near('liquidity_capacity.js'))];const LiqCap=require(near('liquidity_capacity.js'));
const H=q=>({status:'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL',liquidity_ceiling:q,child_ceiling:null,remaining_ceiling:null,binding:['entry_window']});
const ROW=s=>({symbol:s,lot_size:1,as_of:new Date().toISOString(),stale:false,horizons:{intraday:H(1041),delivery:H(6246)},inputs:{intraday_5m:{valid_5m_bars:30},daily:{daily_sessions:20}},native_refs:[]});
const asked=[];
LiqCap.configure({fetch:async u=>{asked.push(u);const syms=decodeURIComponent(u.split('symbols=')[1]).split(',');const rows={};for(const s of syms)rows[s]=ROW(s);return {ok:true,json:async()=>({rows,not_available:{}})};}});
const VIEW={app:'test',strategy:'MAST_WEEKLY_ONLY_V1',config_hash:'h',runner:'RUNNING',completed_week:'w',eligible_session:'2026-11-19',counts:{},notes:[],trends:[],chartink_unconfirmed:[],
 rule:{long:'L',short:'Weekly close < SMA(10) -> SAME-SESSION short: first valid quote, squared off at 15:20 that day',entry:'E',exit:'X',not_used:'N'},
 entries:{long:[{symbol:'WKL',entry_status:'AWAITING_SESSION',close:1,sma10:1,supertrend:1}],short:[{symbol:'SDS',entry_status:'AWAITING_SESSION',close:1,sma10:1,supertrend:1}]},
 ledger:{lifecycles:3,signals:{},positions:[
  {id:1,symbol:'POSS',side:'short',state:'OPEN',quantity:10,entry_price:5,holding:'INTRADAY_SAME_SESSION'},
  {id:2,symbol:'POSL',side:'long',state:'OPEN',quantity:10,entry_price:5,holding:'MULTI_DAY_WEEKLY'},
  {id:3,symbol:'OLDS',side:'short',state:'EXITED',quantity:10,entry_price:5}]}};
const els={};const el=id=>(els[id]=els[id]||{innerHTML:'',textContent:'',value:''});
const ctx={document:{getElementById:el,createElement:()=>({}),head:{appendChild(){}},addEventListener(){}},location:{port:'8788'},LiqCap,console,Date,JSON,Math,Number,String,Object,Array,Promise,isNaN,
 setInterval(){},setTimeout,clearTimeout,fetch:async u=>{if(/mast_weekly_view/.test(u))return {ok:true,json:async()=>VIEW};throw Error('unexpected '+u);}};
vm.createContext(ctx);vm.runInContext(src,ctx);
(async()=>{
 await new Promise(r=>setTimeout(r,30));
 ok(asked.length===1&&['WKL','SDS','POSS','POSL','OLDS'].every(s=>decodeURIComponent(asked[0]).includes(s)),'page asks the service for every MAST symbol');
 vm.runInContext("tab='short';render()",ctx);
 const S=els.out.innerHTML;
 ok(/SDS[\s\S]*LIQ proxy ≤1,041 sh/.test(S)&&!/6,246/.test(S),'short entry (same-session per the published rule): 5-min ceiling, not 30-min');
 vm.runInContext("tab='long';render()",ctx);
 ok(/LIQ proxy ≤6,246 sh/.test(els.out.innerHTML),'weekly long entry: 30-min ceiling');
 vm.runInContext("tab='ledger';render()",ctx);
 const rows=els.out.innerHTML.split('<tr>');const r=s=>rows.find(x=>x.includes('<td>'+s+'</td>'))||'';
 ok(/Ceiling · intraday · 5-min window<\/span><span>1,041 shares/.test(r('POSS')),'same-session short position: intraday window');
 ok(/Ceiling · multi-day · 30-min window<\/span><span>6,246 shares/.test(r('POSL')),'weekly long position: multi-day window');
 ok(/holding not verified/.test(r('OLDS'))&&!/1,041 shares/.test(r('OLDS')),'short position without its own holding: UNKNOWN, not guessed from today\'s rule');
 ok(/Recorded quantity<\/span><span>10 shares/.test(r('POSS')),'recorded quantity shown unchanged');
 console.log('liquidity capacity MAST page: '+n+' checks OK');
})().catch(e=>{console.error(e);process.exit(1);});
