// Paper panel contract (2026-10-22 presentation epoch): one ledger identity = strategy + config hash (today's session)
// drives tab, summary, list and counts; holdings and manual trades stay separate; closed cards show frozen booked fields.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const src=fs.readFileSync(__dirname+'/../web/dashboard_v4.js','utf8');
const fn=name=>{const start=src.indexOf('function '+name+'(');assert.ok(start>=0,name);return src.slice(start,src.indexOf('\n',start));};
const start=src.indexOf('function renderPositions(){');const body=src.slice(start,src.indexOf('\n}\n',start)+2);
const els={};const $=id=>(els[id]=els[id]||{innerHTML:'',textContent:''});
const S='2026-10-16',MAIN='native-v1.0.0',B='tr60-exit-2.1.0 · SHADOW',C='tr60-exit-reentry-2.1.0 · SHADOW';
const rec=(o)=>({side:'long',session_date:S,quantity:10,entry_price:100,ltp:101,paper_state:'OPEN',return_frozen:false,...o});
const records=[
 rec({id:'m-open',symbol:'OPENCO',strategy:'native_v1',ruleset_hash:'mainhash',rules_version:MAIN,since_call_pct:1,open_pnl:10}),
 rec({id:'m-book',symbol:'BOOKCO',side:'short',strategy:'native_v1',ruleset_hash:'mainhash',rules_version:MAIN,exit_price:101,ltp:95,return_frozen:true,booked_pct:-1,booked_pnl:-5,quantity:5,paper_state:'EXITED',exit_reason:'TRAIL STOP',post_exit_pct:5.94}),
 rec({id:'m-zero',symbol:'ZEROCO',strategy:'native_v1',ruleset_hash:'mainhash',rules_version:MAIN,exit_price:100,ltp:100,return_frozen:true,booked_pct:0,booked_pnl:0,quantity:100,paper_state:'EXITED',exit_reason:'TIME EXIT',ambiguous:true}),
 rec({id:'m-pend',symbol:'PENDCO',strategy:'native_v1',ruleset_hash:'mainhash',rules_version:MAIN,ltp:99,open_pnl:-10,paper_state:'EXIT PENDING QUOTE'}),
 rec({id:'m-old',symbol:'OLDCO',strategy:'native_v1',ruleset_hash:'mainhash',rules_version:MAIN,session_date:'2026-10-15'}),
 // B: profitable long exited, then the price fell after exit (adverse post-exit move must not change booked +5%)
 rec({id:'b-long',symbol:'BLONG',strategy:'tr60_exit_v2_1',ruleset_hash:'bnew',rules_version:B,shadow:true,exit_price:105,ltp:90,return_frozen:true,booked_pct:5,booked_pnl:50,return_pct:-7,paper_state:'EXITED',exit_reason:'BOOK REVERSAL',post_exit_pct:-14.3}),
 // B: profitable short exited, price then rose (adverse for the short)
 rec({id:'b-short',symbol:'BSHORT',side:'short',strategy:'tr60_exit_v2_1',ruleset_hash:'bnew',rules_version:B,shadow:true,exit_price:96,ltp:104,return_frozen:true,booked_pct:4,booked_pnl:40,paper_state:'EXITED',exit_reason:'TRAIL STOP',post_exit_pct:-8.3}),
 // B under the previous config hash (same strategy, same symbol/side as C below)
 rec({id:'b-old-ep1',symbol:'SAMECO',strategy:'tr60_exit_v2_1',ruleset_hash:'bold',rules_version:B,shadow:true,entry_price:200,exit_price:190,return_frozen:true,booked_pct:-5,booked_pnl:-100,paper_state:'EXITED',exit_reason:'STOP'}),
 // C: same symbol/side, two episodes
 rec({id:'c-ep1',symbol:'SAMECO',strategy:'tr60_exit_reentry_v2_1',ruleset_hash:'chash',rules_version:C,shadow:true,episode:1,entry_price:100,exit_price:102,return_frozen:true,booked_pct:2,booked_pnl:20,paper_state:'EXITED',exit_reason:'BOOK REVERSAL'}),
 rec({id:'c-ep1#2',symbol:'SAMECO',strategy:'tr60_exit_reentry_v2_1',ruleset_hash:'chash',rules_version:C,shadow:true,episode:2,prior_position_id:'c-ep1',entry_price:103,exit_price:101.97,return_frozen:true,booked_pct:-1,booked_pnl:-10.3,paper_state:'EXITED',exit_reason:'TRAIL STOP'})];
const sum=(strategy,config_hash,rules_version,o={})=>({session:S,strategy,config_hash,rules_version,total_entry_value:10000,deployed_value:6000,missing_valuations:0,booked_pnl:10,open_pnl:0,overall_day_pct:0.1,booked_contribution_pct:0.1,open_contribution_pct:0,open:0,exited:0,pending:0,closed_positive_rate:null,stale_valuations:0,status:'COMPLETE',coverage_pct:100,...o});
const summaries=[sum('native_v1','mainhash',MAIN,{booked_pnl:-50,open_pnl:-30,overall_day_pct:-0.8,booked_contribution_pct:-0.5,open_contribution_pct:-0.3,open:2,exited:2,pending:1,stale_valuations:1,status:'INCOMPLETE',coverage_pct:80}),
 sum('tr60_exit_v2_1','bnew',B,{booked_pnl:50,overall_day_pct:0.5,exited:2,shadow:true}),
 sum('tr60_exit_v2_1','bold',B,{monitor_only:true,exited:1,shadow:true}),
 sum('tr60_exit_reentry_v2_1','chash',C,{exited:2,shadow:true}),
 sum('tr60_exit_v2_1_align','uhash','tr60-align · SHADOW',{shadow:true})];
const ctx={$,esc:v=>String(v??''),money:v=>v===null||v===undefined?'—':'₹'+Number(v).toFixed(2),pct:v=>v===null||v===undefined?'—':(Number(v)>=0?'+':'')+Number(v).toFixed(2)+'%',report:{session_date:S,portfolio_summary:{}},healthy:true,promoted:null,sort:'profit-desc',summaryTab:null,
 PaperLedger:require('../web/paper_ledger.js'),PnlTiles:require('../web/pnl_tiles.js'),PositionModel:require('../web/dashboard_positions.js'),
 mergedPositions:()=>[{id:'h',symbol:'HOLD',side:'long',source:'Portfolio capture',entry_price:10,ltp:9,quantity:100},
   {id:'man',symbol:'MANUAL',side:'long',source:'Declared trade',entry_price:50,ltp:51,quantity:2}],
 simulationRecords:records,simulationSummaries:summaries,calls:[],$call:null};
vm.createContext(ctx);vm.runInContext(body+';\n'+fn('paperFor')+'\n'+fn('paperSelection'),ctx);
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
const render=tab=>{ctx.summaryTab=tab;vm.runInContext('renderPositions();',ctx);const h=els.positions.innerHTML;return {h,list:h.slice(h.indexOf("Today's Simulated Calls")),sum:els['position-summary'].innerHTML,count:els['position-count'].textContent};};
const tabs=s=>[...s.matchAll(/data-summary-tab="([^"]+)"/g)].map(m=>m[1]);

// Tabs: composite identity; current B is the default; previous config has its own tab.
let r=render(null);
assert.deepEqual(tabs(r.sum),['native_v1','tr60_exit_v2_1','tr60_exit_v2_1@bold','tr60_exit_reentry_v2_1','tr60_exit_v2_1_align']);n++;
ok(r.sum.includes('aria-selected="true" data-summary-tab="tr60_exit_v2_1"'),'B current is default');
ok(r.sum.includes('(previous config)'),'previous config labelled');

// Main ledger: only Main records; holdings and manual trades are separate groups; counts from the same selection.
r=render('native_v1');
ok(r.list.includes("Today's Simulated Calls · Main")&&/id="ledger-counts"[^>]*>4 positions · /.test(r.list),'Main list = 4 today records (derived counts line)');
ok((r.list.match(/pos-sym">OPENCO/g)||[]).length===1&&!r.list.includes('BLONG')&&!r.list.includes('SAMECO'),'no B/C leakage into Main');
ok(!r.list.includes('MANUAL')&&r.h.includes('Manual / Declared Trades · 1')&&r.h.includes('Declared Positions (Holdings) · 1'),'manual and holdings separate');
assert.equal(r.count,'Positions · 2 open / 2 booked · 1 manual');n++;
ok(r.list.includes('EXITED · TRAIL STOP')&&r.list.includes('Booked Return:')&&r.list.includes('Post-exit move (not booked):'),'closed card labels');
ok(!/₹-?\d/.test(r.list.replace(/@ ₹[\d.]+|Exit ₹[\d.]+|LTP ₹[\d.]+|SL ₹[\d.]+|T1 ₹[\d.]+|T2 ₹[\d.]+/g,'')),'no rupee P/L in simulated calls');
ok(/--down\)">-1.00%/.test(r.list)&&/--text2\)">\+0.00%/.test(r.list)&&/--up\)">\+1.00%/.test(r.list),'loss red, zero neutral, gain green');
ok(r.list.includes('AMBIGUOUS')&&r.list.includes('EXIT PENDING QUOTE')&&!r.h.includes('OLDCO'),'ambiguous, pending, other session hidden');
ok(r.sum.includes('Total P&amp;L')&&r.sum.includes('-0.80%')&&r.sum.includes('Provisional valuation')&&r.sum.includes('coverage 80%'),'Main summary + banner');
ok(r.sum.includes('Realised P&amp;L')&&r.sum.includes('Unrealised P&amp;L')&&r.sum.includes('Open Positions'),'broker-style P&L labels');
ok(r.sum.includes('Cumulative Entry Value')&&r.sum.includes('Open Entry Value')&&/cumulative entry value/i.test(r.sum)&&!r.sum.includes('+0.50%'),'method text; B hidden');
ok(r.list.includes('native_v1@mainhash'),'visible ledger identity');

// B current: profitable long and short stay booked positive after adverse post-exit moves.
r=render('tr60_exit_v2_1');
assert.equal(r.count,'Positions · 0 open / 2 booked · 1 manual');n++;
ok(r.sum.includes('+0.50%')&&!r.sum.includes('Provisional valuation'),'B summary, complete');
const cardOf=(h,sym)=>{const i=h.indexOf('pos-sym">'+sym);assert.ok(i>=0,sym);return h.slice(i).split('data-paper=')[0];};
ok(/--up\)">\+5.00%/.test(cardOf(r.list,'BLONG'))&&!cardOf(r.list,'BLONG').includes('-7.00%'),'long booked +5% despite conflicting return_pct -7%');
ok(/Post-exit move \(not booked\)[^]*--down\)">-14.30%/.test(cardOf(r.list,'BLONG')),'adverse post-exit shown separately');
ok(/--up\)">\+4.00%/.test(cardOf(r.list,'BSHORT')),'short booked +4% after adverse rise');
ok(!r.list.includes('SAMECO')&&!r.list.includes('OPENCO'),'previous-config and Main records excluded');

// Previous config: its own record only.
r=render('tr60_exit_v2_1@bold');
ok(r.sum.includes('aria-selected="true" data-summary-tab="tr60_exit_v2_1@bold"'),'previous config selectable');
ok(r.list.includes('SAMECO')&&r.list.includes('-5.00%')&&!r.list.includes('BLONG'),'previous config shows its own record');
assert.equal(r.count,'Positions · 0 open / 1 booked · 1 manual');n++;

// Valid ledger with zero positions: explicit empty state, never a fallback to Main.
r=render('tr60_exit_v2_1_align');
ok(r.list.includes('No simulated calls in this ledger today.')&&!r.list.includes('OPENCO'),'empty ledger');
assert.equal(r.count,'Positions · 0 open / 0 booked · 1 manual');n++;

// Unknown tab key falls back to the default identity.
ok(render('no_such').sum.includes('aria-selected="true" data-summary-tab="tr60_exit_v2_1"'),'unknown tab -> default');

// C: both episodes listed, #2 badge, each routes to its own record.
r=render('tr60_exit_reentry_v2_1');
ok((r.list.match(/pos-sym">SAMECO/g)||[]).length===2&&r.list.includes('>#2</small>'),'two episodes, #2 badge');
ok(r.list.includes('data-paper="c-ep1"')&&r.list.includes('data-paper="c-ep1#2"'),'cards carry exact episode ids');
// Exact routing (also after a refresh): episode #2 never resolves to #1 or to the other config's same symbol/side.
for(const [id,entry,booked] of [['c-ep1',100,2],['c-ep1#2',103,-1],['b-old-ep1',200,-5]]){
 let sel=vm.runInContext(`paperSelection(${JSON.stringify(id)})`,ctx);ctx.$call=sel;
 let p=vm.runInContext('paperFor($call)',ctx);assert.equal(p.id,id);assert.equal(p.entry_price,entry);assert.equal(ctx.PositionModel.bookedPct(p),booked);
 sel=vm.runInContext('paperSelection($call.paper_id,$call)',ctx);ctx.$call=sel;p=vm.runInContext('paperFor($call)',ctx);assert.equal(p.id,id);n++;
}
console.log('paper panel: '+n+' checks passed');
