// Astra review 18 Nov (R2 bounded deadline + per-symbol freshness + out-of-order guard; R3 MAST same-day shorts;
// volume-proxy label). Offline: injected fetch only, no app is contacted. The SAME file runs in both apps.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const near=f=>[path.join(__dirname,f),path.join(__dirname,'..','web',f)].find(p=>fs.existsSync(p));
const P=near('liquidity_capacity.js'),MT=near('mast_weekly_tab.js');
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};const eq=(a,b,m)=>{assert.deepEqual(a,b,m);n++;};
function fresh(){delete require.cache[require.resolve(P)];return require(P);}
globalThis.ArmTiles={horizons:r=>r.arms||['unknown']};
const H=(q,o={})=>({status:'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL',liquidity_ceiling:q,child_ceiling:null,remaining_ceiling:null,binding:['entry_window'],...o});
const ROW=(sym,q=1041,o={})=>({symbol:sym,lot_size:1,as_of:new Date(Date.now()).toISOString(),stale:false,horizons:{intraday:H(q),delivery:H(q*6)},inputs:{intraday_5m:{valid_5m_bars:30},daily:{daily_sessions:20}},native_refs:[],...o});
const reply=rows=>({ok:true,json:async()=>({policy:{id:'LIQCAP_V1_RESEARCH'},rows,not_available:{}})});
const within=(p,ms)=>Promise.race([p.then(()=>'settled'),new Promise(r=>setTimeout(()=>r('PENDING'),ms))]);
const clock=ms=>{const real=Date.now;Date.now=()=>real()+ms;return ()=>{Date.now=real;};};
const IL={arms:['intraday_long']};

(async()=>{
// ---- R2: one bounded deadline over fetch + headers + JSON, with or without working cancellation
{const L=fresh();
 eq(await within(L.refresh(['A'],{timeoutMs:5,fetch:()=>Promise.resolve({ok:true,json:()=>new Promise(()=>{})})}),60),'settled','stalled JSON body: refresh settles at the deadline');
 ok(/timed out/.test(L._state.error),'stalled body reported as a timeout');
 const L2=fresh();
 eq(await within(L2.refresh(['A'],{timeoutMs:5,fetch:()=>new Promise(()=>{})}),60),'settled','stalled fetch that ignores abort: still settles');
 const AC=globalThis.AbortController;delete globalThis.AbortController;
 try{const L3=fresh();eq(await within(L3.refresh(['A'],{timeoutMs:5,fetch:()=>new Promise(()=>{})}),60),'settled','no AbortController at all: still settles');}
 finally{globalThis.AbortController=AC;}
 ok(/UNKNOWN/.test(L2.badge({symbol:'A',...IL})),'timed-out first load: UNKNOWN, no number');}

// ---- R2: freshness recomputed on render from the symbol's own receive time
{const L=fresh();await L.refresh(['A','B'],{fetch:async()=>reply({A:ROW('A'),B:ROW('B')})});
 ok(!/liq-stale/.test(L.badge({symbol:'A',...IL}))&&/CURRENT estimate/.test(L.block({symbol:'A',...IL},{})),'just received: CURRENT');
 let undo=clock(10*60e3);
 try{
  const b=L.badge({symbol:'A',...IL}),k=L.block({symbol:'A',...IL},{});
  ok(/liq-stale/.test(b)&&/LAST-KNOWN/.test(k)&&!/CURRENT estimate/.test(k),'10 min later with no refresh: LAST-KNOWN, never CURRENT');
  await L.refresh(['A'],{fetch:async()=>reply({A:ROW('A')})});      // another symbol refreshed...
  ok(!/liq-stale/.test(L.badge({symbol:'A',...IL})),'refreshed symbol is current again');
  ok(/liq-stale/.test(L.badge({symbol:'B',...IL})),'...an omitted old symbol is NOT made fresh by it');
 }finally{undo();}}

// Astra repro: a cached 10:30 row (no receive time) viewed at 13:30 is not current
{const L=fresh();L.configure({cache:{ABC:{row:{as_of:'2026-11-18T10:30:00+05:30',stale:false,horizons:{intraday:H(100),delivery:H(600)}}}},error:null});
 const real=Date.now;Date.now=()=>Date.parse('2026-11-18T13:30:00+05:30');
 try{ok(L.resolve({symbol:'ABC'},{horizons:['intraday']}).stale,'3-hour-old cached estimate is stale');
  Date.now=()=>Date.parse('2026-11-18T10:31:00+05:30');ok(!L.resolve({symbol:'ABC'},{horizons:['intraday']}).stale,'1-minute-old estimate is current');}
 finally{Date.now=real;}}

// ---- R2: a failed round marks only its own symbols last-known; recovery clears it
{const L=fresh();await L.refresh(['A','B'],{fetch:async()=>reply({A:ROW('A'),B:ROW('B')})});
 await L.refresh(['A'],{fetch:async()=>({ok:false,status:503})});
 ok(/liq-stale/.test(L.badge({symbol:'A',...IL}))&&/≤1,041/.test(L.badge({symbol:'A',...IL})),'failed round: last-known number kept, marked stale');
 ok(!/liq-stale/.test(L.badge({symbol:'B',...IL})),'symbol not in the failed round keeps its own (fresh) age');
 await L.refresh(['A'],{fetch:async()=>reply({A:ROW('A',900)})});
 ok(!/liq-stale/.test(L.badge({symbol:'A',...IL}))&&/≤900/.test(L.badge({symbol:'A',...IL}))&&L._state.error===null,'recovery: current again, error cleared');}

// ---- R2: an older response can never overwrite a newer one
{const L=fresh();let release;const slow=new Promise(r=>{release=r;});
 const p1=L.refresh(['A'],{fetch:async()=>{await slow;return reply({A:ROW('A',100)});}});
 await L.refresh(['A'],{fetch:async()=>reply({A:ROW('A',200)})});
 release();await p1;
 ok(/≤200/.test(L.badge({symbol:'A',...IL})),'out-of-order completion: newer 200 kept, older 100 discarded');
 const L2=fresh();let rel2;const slow2=new Promise(r=>{rel2=r;});
 const q1=L2.refresh(['A'],{fetch:async()=>{await slow2;throw Error('late failure');}});
 await L2.refresh(['A'],{fetch:async()=>reply({A:ROW('A',300)})});
 rel2();await q1;
 ok(!/liq-stale/.test(L2.badge({symbol:'A',...IL}))&&L2._state.error===null,'a late failure of an older round does not mark newer data stale');}

// ---- R3: MAST same-day shorts use the 5-min window; only genuinely overnight / unverified shorts are refused
{const L=fresh();await L.refresh(['ABC'],{fetch:async()=>reply({ABC:ROW('ABC')})});
 const M='MAST_WEEKLY_ONLY_V1';
 const sd=L.resolve({symbol:'ABC',side:'short',strategy:M,holding:'INTRADAY_SAME_SESSION'},{horizons:['intraday']});
 ok(!sd.unavailable&&sd.rows.length===1&&sd.rows[0].h==='intraday'&&sd.rows[0].q===1041,'verified same-day MAST short: intraday ceiling');
 ok(/LIQ proxy ≤1,041 sh/.test(L.badge({symbol:'ABC',side:'short',strategy:M,holding:'INTRADAY_SAME_SESSION'},{horizons:['delivery']})),'same-day short is never given the 30-min window, even if a page passes delivery');
 ok(/UNKNOWN/.test(L.badge({symbol:'ABC',side:'short',strategy:M,holding:'MULTI_DAY_WEEKLY'}))&&/no overnight cash-short route/.test(L.badge({symbol:'ABC',side:'short',strategy:M,holding:'MULTI_DAY_WEEKLY'})),'overnight MAST short: refused');
 ok(/holding not verified/.test(L.badge({symbol:'ABC',side:'short',strategy:M})),'MAST short without holding metadata: UNKNOWN, not assumed same-day');
 ok(/LIQ proxy ≤6,246 sh/.test(L.badge({symbol:'ABC',side:'long',strategy:M,holding:'MULTI_DAY_WEEKLY'})),'MAST weekly long: 30-min window');
 const V={rule:{short:'Weekly close < SMA(10) ... -> SAME-SESSION short: first valid quote, squared off at 15:20 that day'}};
 const SIG={entry_status:'AWAITING_SESSION'};
 eq([L.mastHolding(V,'short',SIG),L.mastHolding(V,'long',SIG),L.mastHolding({rule:{short:'(simulation)'}},'short',SIG),L.mastHolding(V,'short',{holding:'X'}),L.mastHolding(V,'short',{state:'OPEN',entry_price:5})],
   ['INTRADAY_SAME_SESSION','MULTI_DAY_WEEKLY',null,'X',null],'holding: record first; signal rows from the published rule; a position without its own holding is never guessed');
 const MastTab=require(MT);
 const view={strategy:M,config_hash:'h',rule:V.rule,ledger:{positions:[{id:1,symbol:'ABC',side:'short',state:'OPEN',quantity:10,entry_price:5,holding:'INTRADAY_SAME_SESSION'},{id:2,symbol:'XYZ',side:'long',state:'OPEN',quantity:10,entry_price:5,holding:'MULTI_DAY_WEEKLY'}]},
   entries:{short:[{symbol:'NEW',entry_status:'AWAITING_SESSION',close:1,sma10:1,supertrend:1,week_start:'w'}],long:[]}};
 const recs=MastTab.merge(view,'2026-11-18').records;
 eq(recs.map(r=>[r.symbol,r.holding]),[['ABC','INTRADAY_SAME_SESSION'],['XYZ','MULTI_DAY_WEEKLY'],['NEW','INTRADAY_SAME_SESSION']],'MastTab adapter preserves the real holding metadata');}

// ---- volume-proxy label on the compact badge, tooltip and export
{const L=fresh();await L.refresh(['A'],{fetch:async()=>reply({A:ROW('A')})});
 const b=L.badge({symbol:'A',...IL});
 ok(/>LIQ proxy ≤1,041 sh</.test(b)&&/volume proxy/.test(b),'badge says proxy');
 ok(/volume proxy/.test(L.block({symbol:'A',...IL},{}))&&/not the 20-session time-of-day profile/.test(L.block({symbol:'A',...IL},{})),'breakdown names the method');
 const ex=L.exportRows([{symbol:'A',...IL}]);
 ok(/VOLUME PROXY/.test(ex[0].basis)&&/not entry-time/.test(ex[0].basis),'export basis: current volume proxy, not entry-time sizing');}

console.log('liquidity capacity corrections: '+n+' checks OK');
})().catch(e=>{console.error(e);process.exit(1);});
