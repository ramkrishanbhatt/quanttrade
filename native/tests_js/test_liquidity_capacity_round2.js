// Astra round 2 (18 Nov), F2: receipt time never overrides the estimate's own as_of. A successful response whose
// as_of is old, missing, unreadable or materially in the future is LAST-KNOWN, never CURRENT. Both ages are checked
// independently with a small explicit clock-skew tolerance. Offline: injected fetch only. Same file in both apps.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const near=f=>[path.join(__dirname,f),path.join(__dirname,'..','web',f)].find(p=>fs.existsSync(p));
const P=near('liquidity_capacity.js');
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
function fresh(){delete require.cache[require.resolve(P)];return require(P);}
const payload=as_of=>({rows:{ABC:{as_of,stale:false,horizons:{intraday:{liquidity_ceiling:100}}}}});
const reply=as_of=>({fetch:async()=>({ok:true,json:async()=>payload(as_of)})});
const iso=ms=>new Date(Date.now()+ms).toISOString();
const R={symbol:'ABC'},O={horizons:['intraday']};
(async()=>{
// Astra's three response-path cases (round2_regressions.js), in substance
for(const [name,t] of [['old',iso(-3*3600e3)],['missing',null],['future',iso(3*3600e3)]]){
  const L=fresh();await L.refresh(['ABC'],reply(t));const v=L.resolve(R,O);
  ok(v.stale,name+' estimate must not become CURRENT just because it was received now');
  ok(/LAST-KNOWN/.test(L.block(R,O))&&!/CURRENT estimate/.test(L.block(R,O)),name+': block says LAST-KNOWN');}
// reasons are explicit
{const L=fresh();await L.refresh(['ABC'],reply(iso(-3*3600e3)));ok(/estimate as of .* 180 min old/.test(L.resolve(R,O).staleWhy),'old: names the estimate age');}
{const L=fresh();await L.refresh(['ABC'],reply(null));ok(/estimate time missing/.test(L.resolve(R,O).staleWhy),'missing as_of named');}
{const L=fresh();await L.refresh(['ABC'],reply('not-a-time'));ok(/unreadable/.test(L.resolve(R,O).staleWhy),'unreadable as_of named');}
{const L=fresh();await L.refresh(['ABC'],reply(iso(3*3600e3)));ok(/in the future/.test(L.resolve(R,O).staleWhy),'future as_of named');}
// skew tolerance: a server clock slightly ahead is still current; just over the tolerance is not
{const L=fresh();await L.refresh(['ABC'],reply(iso(30e3)));ok(!L.resolve(R,O).stale,'30 s ahead (within 60 s skew): CURRENT');}
{const L=fresh();await L.refresh(['ABC'],reply(iso(2*60e3)));ok(L.resolve(R,O).stale,'2 min ahead: not CURRENT');}
// a just-produced estimate is current; re-receiving an old one later does not refresh it
{const L=fresh();await L.refresh(['ABC'],reply(iso(-60e3)));ok(!L.resolve(R,O).stale,'1-minute-old estimate received now: CURRENT');
 const t=iso(-60e3);await L.refresh(['ABC'],reply(t));
 const real=Date.now;Date.now=()=>real()+10*60e3;
 try{await L.refresh(['ABC'],reply(t));ok(L.resolve(R,O).stale,'same old as_of re-received 10 min later stays LAST-KNOWN');}
 finally{Date.now=real;}}
// receive age still checked independently: a fresh as_of not re-received for > 5 min is last-known
{const L=fresh();await L.refresh(['ABC'],reply(iso(0)));
 L._state.cache.ABC.row.as_of=new Date(Date.now()+10*60e3).toISOString();   // estimate claims later, receipt is old
 const real=Date.now;Date.now=()=>real()+10*60e3;
 try{ok(/not refreshed for 10 min/.test(L.resolve(R,O).staleWhy||''),'receive age > 5 min: last-known even if as_of looks fresh');}
 finally{Date.now=real;}}
// server stale flag and failed-round markers still win
{const L=fresh();await L.refresh(['ABC'],{fetch:async()=>({ok:true,json:async()=>({rows:{ABC:{as_of:iso(0),stale:true,stale_reason:'SESSION CLOSED (after the 15:30 close): last-known proxy, not live',horizons:{intraday:{liquidity_ceiling:100}}}}})})});
 ok(/SESSION CLOSED/.test(L.resolve(R,O).staleWhy),'server phase reason shown');}
{const L=fresh();await L.refresh(['ABC'],reply(iso(0)));await L.refresh(['ABC'],{fetch:async()=>{throw Error('down');}});
 ok(/latest refresh failed/.test(L.resolve(R,O).staleWhy),'failed later round: last-known');}
console.log('PASS test_liquidity_capacity_round2.js ('+n+' checks)');
})().catch(e=>{console.error('FAIL',e.message);process.exitCode=1;});
