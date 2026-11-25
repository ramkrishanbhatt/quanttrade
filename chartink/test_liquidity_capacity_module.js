// LIQCAP_V1_RESEARCH card module (liquidity_capacity.js). The SAME test file runs in both apps; the module must be
// byte-identical in both (pinned hash). Display only: recorded quantity, modelled ceiling and child slice stay apart.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const P=fs.existsSync(path.join(__dirname,'liquidity_capacity.js'))?path.join(__dirname,'liquidity_capacity.js'):path.join(__dirname,'..','web','liquidity_capacity.js');
// round-2 F2: fixture estimates are stamped 10:30 IST, so the test clock is pinned to 10:31 IST (the estimate's own
// as_of now decides CURRENT; receipt time no longer hides an old timestamp)
const _PIN=Date.parse('2026-11-18T10:31:00+05:30');Date.now=()=>_PIN;
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};const eq=(a,b,m)=>{assert.deepEqual(a,b,m);n++;};
const PINNED=process.env.LIQCAP_SHA||fs.readFileSync(P+'.sha256','utf8').trim();
eq(crypto.createHash('sha256').update(fs.readFileSync(P)).digest('hex'),PINNED,'module byte-identical to the pinned version used by both apps');
function fresh(){delete require.cache[require.resolve(P)];delete globalThis.LiqCap;return require(P);}
const ARM={horizons:r=>r.arms||['unknown']};
globalThis.ArmTiles=ARM;
const H=(q,o={})=>({status:'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL',liquidity_ceiling:q,child_ceiling:null,remaining_ceiling:null,binding:['entry_window','exit_window'],cash_cap:'OWNER_EXCLUDED',...o});
const ROW=(o={})=>({symbol:'UNIONBANK',lot_size:1,as_of:'2026-11-18T10:30:00+05:30',stale:false,exchange_freeze_quantity:100000,
  horizons:{intraday:H(1041),delivery:H(6247)},inputs:{intraday_5m:{median20_5m:208263,last_5m:208263,p25_held_5m:208263,valid_5m_bars:30,slot_profile:'NOT USED'},daily:{daily_sessions:20},daily_reference:15619722},
  native_refs:[{app:'native',rule:'MAIN',side:'long',kind:'call'},{app:'native',rule:'CORE h:score:intraday_long',side:'long',kind:'core position'}],...o});
const fetchOf=(rows,missing={},calls=[])=>async(url)=>{calls.push(url);return {ok:true,json:async()=>({policy:{id:'LIQCAP_V1_RESEARCH'},rows,not_available:missing})};};

(async()=>{
// horizon mapping: arms -> windows; unknown is never defaulted to intraday
{const L=fresh();
 eq(L.horizonsOf({arms:['intraday_long']}),['intraday'],'intraday long -> 5-min window');
 eq(L.horizonsOf({arms:['intraday_short']}),['intraday'],'same-day short -> 5-min window');
 eq(L.horizonsOf({arms:['delivery_long']}),['delivery'],'multi-day -> 30-min window');
 eq(L.horizonsOf({arms:['weekly_long']}),['delivery'],'MAST weekly -> 30-min window');
 eq(L.horizonsOf({arms:['intraday_long','delivery_unverified']}),['intraday','delivery'],'Core candidate with both arms -> both');
 eq(L.horizonsOf({arms:['unknown']}),null,'unknown horizon -> null, not intraday');}

// refresh: one request per 200 symbols, sorted/unique; rows cached
{const L=fresh(),calls=[];const syms=Array.from({length:450},(_,i)=>'S'+i).concat(['S1','S2']);
 const rows={};for(const s of syms)rows[s]=ROW({symbol:s});
 await L.refresh(syms,{fetch:fetchOf(rows,{},calls)});
 eq(calls.length,3,'450 unique symbols -> 3 requests of at most 200');
 ok(calls.every(u=>decodeURIComponent(u.split('symbols=')[1]).split(',').length<=200),'every request within the server limit');}

// badge + block: recorded vs ceiling vs child kept apart; units; cash excluded; never 100
{const L=fresh();await L.refresh(['UNIONBANK','THINCO','OUTSIDE'],{fetch:fetchOf({UNIONBANK:ROW(),THINCO:ROW({symbol:'THINCO',horizons:{intraday:H(null,{status:'UNKNOWN',reason:'fewer than 20 valid completed 5m bars (12)'}),delivery:H(null,{status:'UNKNOWN',reason:'fewer than 20 valid completed 5m bars (12)'})}})},{OUTSIDE:'not in the Native universe: no volume history held'})});
 const intr={symbol:'UNIONBANK',arms:['intraday_long'],quantity:100,quantity_basis:'Fallback 100 simulated shares',id:'p1'};
 const b=L.badge(intr);
 ok(/LIQ proxy ≤1,041 sh/.test(b)&&!/6,247/.test(b),'intraday card: 5-min ceiling only');
 ok(/LIQ proxy ≤6,247 sh/.test(L.badge({...intr,arms:['delivery_long']})),'multi-day card: 30-min ceiling');
 const unk=L.badge({symbol:'UNIONBANK',arms:['unknown']});
 ok(/HORIZON \?/.test(unk)&&/≤1,041 \/ ≤6,247/.test(unk)&&/not defaulted to intraday/.test(unk),'unknown horizon: both windows, explicitly not defaulted');
 const k=L.block(intr,{key:'x'});
 ok(/Recorded quantity<\/span><span>100 shares \(unchanged; Fallback 100 simulated shares\)/.test(k),'recorded quantity shown unchanged with its basis');
 ok(/Ceiling · intraday · 5-min window<\/span><span>1,041 shares · limited by entry window \+ exit window/.test(k),'ceiling with binding cap');
 ok(/Maximum child slice<\/span><span>UNKNOWN/.test(k)&&/Remaining shared ceiling<\/span><span>UNKNOWN/.test(k),'child slice and remaining shared ceiling UNKNOWN');
 ok(/Cash<\/span><span>excluded by owner/.test(k)&&/no fill guarantee/.test(k),'cash excluded; not a fill');
 ok(/entry-time estimate: not recorded/.test(k)&&/CURRENT estimate as of 10:30 IST/.test(k),'current vs entry-time basis stated');
 ok(/Exchange freeze qty<\/span><span>1,00,000 per order \(child-limit input only; broker limit UNKNOWN\)/.test(k),'freeze quantity is a child-limit input only');
 ok(/shared by 2 cards \/ rules \(native MAIN; native CORE h:score:intraday_long\)/.test(k)&&/never added up across cards/.test(k)&&/other app cards not visible here/.test(k),'shared budget stated, never summed; Native view says Chartink cards not visible');
 const frac=L.block({symbol:'UNIONBANK',arms:['intraday_long'],quantity:49.31,quantity_basis:'Captured daily buy avg qty'},{});
 ok(/49\.31 simulation-reference shares \(unchanged/.test(frac)&&!/>49 shares/.test(frac),'fractional benchmark shown as recorded, never floored or rewritten');
 const closed=L.block({...intr,return_frozen:true,exit_time:'2026-11-18T10:20:00+05:30'},{});
 ok(/not known at original entry; never used for historical P\/L/.test(closed),'closed card: current estimate is not an entry-time value');
 const t=L.block({symbol:'THINCO',arms:['intraday_short'],quantity:100},{});
 ok(/UNKNOWN · fewer than 20 valid completed 5m bars \(12\)/.test(t)&&!/100 shares ·/.test(t.split('Ceiling')[1]||''),'missing data: UNKNOWN with reason, never 100');
 const o=L.block({symbol:'OUTSIDE',arms:['intraday_long'],quantity:3.2},{});
 ok(/UNKNOWN · not in the Native universe/.test(o),'symbol outside the Native universe: UNKNOWN with reason');
 ok(/LIQ proxy UNKNOWN/.test(L.badge({symbol:'NEVERFETCHED',arms:['intraday_long']})),'not yet loaded: UNKNOWN');
 const cand=L.block({symbol:'UNIONBANK',arms:['intraday_long']},{candidate:true});
 ok(/none \(no paper fill recorded\)/.test(cand),'candidate: no recorded quantity invented');
 eq(L.block(intr,{key:'x'}),k,'deterministic: same cache, same HTML (no refresh flicker)');
 const before=JSON.stringify(intr);L.block(intr,{});L.badge(intr);eq(JSON.stringify(intr),before,'card record never mutated');}

// MAST: the lifecycle's holding decides (Astra R3). Same-day short -> 5-min; unverified/overnight short refused; explicit overrides respected
{const L=fresh();await L.refresh(['UNIONBANK'],{fetch:fetchOf({UNIONBANK:ROW()})});
 const ms=L.badge({symbol:'UNIONBANK',side:'short',strategy:'MAST_WEEKLY_ONLY_V1',arms:['intraday_short'],holding:'INTRADAY_SAME_SESSION'});
 ok(/LIQ proxy ≤1,041 sh/.test(ms)&&!/6,247/.test(ms),'MAST same-day short: 5-min ceiling (corrected from blanket refusal)');
 ok(/LIQ proxy UNKNOWN/.test(L.badge({symbol:'UNIONBANK',side:'short',strategy:'MAST_WEEKLY_ONLY_V1',arms:['intraday_short']})),'MAST short with no holding metadata: UNKNOWN');
 ok(/LIQ proxy ≤6,247/.test(L.badge({symbol:'UNIONBANK',side:'long',strategy:'MAST_WEEKLY_ONLY_V1',arms:['weekly_long']})),'MAST weekly long: 30-min window');
 ok(/LIQ proxy ≤6,247/.test(L.badge({symbol:'UNIONBANK'},{horizons:['delivery']})),'explicit horizon override used by standalone pages');}

// Chartink view: local cards add to the shared count; still one ceiling
{const L=fresh();await L.refresh(['UNIONBANK'],{fetch:fetchOf({UNIONBANK:ROW()})});
 L.setLocalRefs({UNIONBANK:[{app:'chartink',rule:'v20.0',side:'long',kind:'call'},{app:'chartink',rule:'C1',side:'long',kind:'call'}]});
 const k=L.block({symbol:'UNIONBANK',arms:['intraday_long'],quantity:49.31},{});
 ok(/shared by 4 cards/.test(k)&&/chartink v20\.0/.test(k)&&!/other app cards not visible/.test(k),'Chartink: both apps\' cards counted against ONE ceiling');
 ok((k.match(/<span>Ceiling · /g)||[]).length===1&&!/4,164|2,082/.test(k),'one ceiling line, never multiplied by the card count');
 const ex=L.exportRows([{symbol:'UNIONBANK',arms:['intraday_long']},{symbol:'UNIONBANK',arms:['intraday_short']},{symbol:'ABC'}]);
 eq(ex.map(r=>[r.symbol,r.cards,r.intraday]),[['ABC',1,null],['UNIONBANK',2,1041]],'export: one row per instrument with its card count, never summed');}

// failure: last-known rows kept, marked stale; first failure without cache -> UNKNOWN with reason
{const L=fresh();await L.refresh(['UNIONBANK'],{fetch:fetchOf({UNIONBANK:ROW()})});
 await L.refresh(['UNIONBANK'],{fetch:async()=>({ok:false,status:503})});
 const b=L.badge({symbol:'UNIONBANK',arms:['intraday_long']});
 ok(/liq-stale/.test(b)&&/≤1,041/.test(b)&&/STALE \/ last-known/.test(b),'refresh failure: last-known ceiling marked STALE');
 const L2=fresh();await L2.refresh(['X'],{fetch:async()=>{throw Error('connection refused');}});
 ok(/capacity service unavailable \(connection refused\)/.test(L2.block({symbol:'X',arms:['intraday_long']},{})),'service down: UNKNOWN with the reason');
 const L3=fresh();await L3.refresh(['UNIONBANK'],{fetch:fetchOf({UNIONBANK:ROW({stale:true})})});
 ok(/liq-stale/.test(L3.badge({symbol:'UNIONBANK',arms:['intraday_long']})),'server-flagged stale bars shown as STALE');
 const L4=fresh();await L4.refresh(['Z'],{fetch:fetchOf({Z:ROW({symbol:'Z',horizons:{intraday:H(0,{status:'NO_CAPACITY'}),delivery:H(0,{status:'NO_CAPACITY'})}})})});
 ok(/0 · no capacity/.test(L4.block({symbol:'Z',arms:['intraday_long']},{})),'zero volume: NO CAPACITY (0), distinct from UNKNOWN');}

// expanded breakdown survives the 5 s refresh
{const L=fresh(),ls={};const doc={addEventListener:(t,f)=>{ls[t]=f;}};L.install(doc);
 await L.refresh(['UNIONBANK'],{fetch:fetchOf({UNIONBANK:ROW()})});
 ls.toggle({target:{dataset:{liqKey:'centre'},open:true}});
 ok(/data-liq-key="centre" open>/.test(L.block({symbol:'UNIONBANK',arms:['intraday_long']},{key:'centre'})),'opened breakdown stays open on re-render');
 ls.toggle({target:{dataset:{liqKey:'centre'},open:false}});
 ok(!/ open>/.test(L.block({symbol:'UNIONBANK',arms:['intraday_long']},{key:'centre'})),'closed breakdown stays closed');}

console.log('liquidity capacity module: '+n+' checks OK');
})().catch(e=>{console.error(e);process.exit(1);});
