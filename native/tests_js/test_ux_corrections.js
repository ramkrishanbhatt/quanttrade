// Corrections after the 8802ba1 review: neutral Core summary, evidence-based horizons, CARRIED for any filled record,
// timezone-explicit qualification times, failed-refresh grace hides new candidates.
const assert=require('assert'),fs=require('fs'),path=require('path'),vm=require('vm'),cp=require('child_process');
const A=require('../web/arm_tiles.js'),G=require('../web/gems_radar.js');const S='2026-11-17';
// F10 normal connected Core summary: no gem-off/amber container; compact badge; amber only for real warnings
const acc=[{id:'h:score:intraday_long',method:'score',arm:'intraday_long',config_hash:'h',open:0,closed:0}];
const normal=G.summaryHtml({accounts:acc,current_hash:'h',open:0,exited:0,pending:0});
assert(!normal.includes('gem-off')&&!normal.includes('#1d1606'),'normal Core summary must not use the warning container');
assert(normal.includes('PAPER EXPERIMENT')&&!normal.includes('core-warn'),'compact badge, no warnings when healthy');
assert(normal.includes('Total P&amp;L · gross')||normal.includes('Total P&L · gross'),'gross labelled on the tile');
const warned=G.summaryHtml({accounts:acc,current_hash:'h',open:1,exited:0,pending:1,stale_view:'Core view from 10:00'});
assert((warned.match(/core-warn/g)||[]).length===2,'pending + stale each raise one amber warning');
assert(G.summaryHtml({not_connected:true,reason:'x'}).includes('gem-off'),'disconnected keeps its scoped warning');
// F7 delivery eligibility from actual daily evidence
assert(!A.chips({strategy:'core_diamond_v1',side:'long',daily:{status:'NOT_BULL'}},{session:S}).includes('MULTI-DAY'),'NOT_BULL: no multi-day chip');
assert(A.chips({strategy:'core_diamond_v1',side:'long',daily:{status:'UNKNOWN'}},{session:S}).includes('MULTI-DAY ?'),'UNKNOWN: unverified chip');
assert(!A.chips({strategy:'core_diamond_v1',side:'long',daily:{status:'UNKNOWN'}},{session:S}).includes('Eligible horizon: MULTI-DAY'));
assert(A.chips({gem:{daily:{status:'BULL'}},strategy:'core_diamond_v1',side:'long'},{session:S}).includes('Eligible horizon: MULTI-DAY'));
// F8 CARRIED for any filled record (MAST, Native), never for candidates
const mast={strategy:'MAST_WEEKLY_ONLY_V1',side:'long',multi_day:true,entry_session:'2026-11-16',entry_time:'2026-11-16T10:00:00+05:30'};
assert(A.chips(mast,{session:S}).includes('CARRIED 11-16'),'MAST carried');
assert(A.chips({strategy:'native_v1',side:'long',entry_time:'2026-11-14T10:00:00+05:30',entry_price:50,paper_state:'OPEN'},{session:S}).includes('CARRIED'),'Native carried');
assert(!A.chips({strategy:'MAST_WEEKLY_ONLY_V1',side:'long',multi_day:true,first_discovery:'2026-11-10T10:00:00+05:30'},{session:S}).includes('CARRIED'),'candidate never CARRIED');
// F9 timezone-free qualification times are UNKNOWN; explicit ones identical across host timezones
assert.strictEqual(A.qualifiedAt({first_qualified_at:'2026-11-17T10:00:00'}),null);
assert.strictEqual(A.qualifiedAt({first_qualified_at:'2026-11-17T10:00:00+05:30'}),Date.parse('2026-11-17T04:30:00Z'));
const probe=`const A=require(${JSON.stringify(path.resolve(__dirname,'../web/arm_tiles.js'))});const r=[{symbol:'N',first_qualified_at:'2026-11-17T10:00:00'},{symbol:'Z',first_qualified_at:'2026-11-17T04:40:00Z'},{symbol:'I',first_qualified_at:'2026-11-17T10:05:00+05:30'}];process.stdout.write(A.sortCalls(r,'newest').map(x=>x.symbol).join(''))`;
const orders=['UTC','Asia/Kolkata','America/New_York'].map(tz=>cp.execFileSync(process.execPath,['-e',probe],{env:{...process.env,TZ:tz}}).toString());
assert(orders.every(o=>o===orders[0])&&orders[0]==='ZIN','same order on every host timezone; naive last: '+orders.join(','));
// F6 failed refresh within grace: exposure kept as last-known, fresh candidates hidden immediately
const src=fs.readFileSync(path.join(__dirname,'../web/dashboard_v4.js'),'utf8');
const b=src.indexOf('try{gemsView=await loadCoreView();'),e=src.indexOf("if(typeof GemsRadar!=='undefined'){const m=GemsRadar.ledger",b);
const ctx={gemsView:{connected:true,fresh:{long:[{state:'FRESH',symbol:'OLD'}],short:[]},accounts:[],active:[{symbol:'HELD',state:'ACTIVE'}],protection:[],history:[]},coreOkAt:Date.now()-5000,coreFails:0,Date,CORE_GRACE_MS:20000,GemsRadar:G,loadCoreView:async()=>{throw Error('x')}};
vm.createContext(ctx);
vm.runInContext('(async()=>{'+src.slice(b,e)+'})()',ctx).then(()=>{
  assert.strictEqual(ctx.gemsView.fresh.long.length,0,'fresh hidden');
  assert.strictEqual(ctx.gemsView.active[0].state,'ACTIVE','exposure kept without flicker');
  assert(ctx.gemsView.active[0].warnings.some(w=>/last-known mark/.test(w)),'mark labelled last-known');
  assert(/new candidates hidden/.test(ctx.gemsView.stale_view));
  console.log('UX corrections: neutral Core summary, evidence horizons, CARRIED any filled record, timezone-explicit times, failed-refresh grace pass');
}).catch(err=>{console.error(err);process.exit(1);});
