// Chartink paper panel contract (2026-10-22 presentation epoch). Summaries are grouped by rules_version (no strategy
// field on legacy payloads); one rules_version identity drives tab, summary, list and counts. Freeze-epoch C0/C1/C2
// versions contain no "SHADOW", so they must get their own tabs and never leak into Main. Closed cards show frozen
// booked fields. Original pre-epoch file: backups/pre_ui_identity_20261022/test_paper_panel.js.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const src=fs.readFileSync(__dirname+'/dashboard_v4.js','utf8');const start=src.indexOf('function renderPositions(){');const body=src.slice(start,src.indexOf('\n}\n',start)+2);
const els={};const $=id=>(els[id]=els[id]||{innerHTML:'',textContent:''});
const S='2026-10-16',M='personal-alert-first-v20.0-2026-10-16',SH='personal-alert-first-v20.1-SHADOW-2026-10-16-wider-entry-safety',
 C0='personal-alert-first-v20.1-C0-2026-10-23-price-coverage',C1='personal-alert-first-v20.1-C1-2026-10-23-trend-exit',C2='personal-alert-first-v20.1-C2-2026-10-23-trend-exit-credit-merge';
const id=(v,side,sym)=>JSON.stringify([S,v,side,sym]);
const ctx={$,esc:v=>String(v??''),money:v=>v===null||v===undefined?'—':'₹'+Number(v).toFixed(2),pct:v=>v===null||v===undefined?'—':Number(v).toFixed(2)+'%',report:{session_date:S,rules_version:M,portfolio_summary:{}},healthy:true,promoted:null,sort:'profit-desc',summaryTab:'main',
 PaperLedger:require('./paper_ledger.js'),PnlTiles:require('./pnl_tiles.js'),PositionModel:require('./dashboard_positions.js'),
 mergedPositions:()=>[{id:'h',symbol:'HOLD',side:'long',source:'Portfolio capture',entry_price:10,ltp:9,quantity:100},
   {id:id(M,'long','OPENCO'),symbol:'OPENCO',side:'long',source:'Simulated trade',entry_price:100,ltp:101,quantity:3},
   {id:'m',symbol:'MANUAL',side:'long',source:'Simulated trade',entry_price:50,ltp:51,quantity:2}],
 simulationRecords:[
  {id:id(M,'long','OPENCO'),symbol:'OPENCO',side:'long',session_date:S,rules_version:M,entry_price:100,ltp:101,since_call_pct:1,open_pnl:10,quantity:10,paper_state:'OPEN'},
  {id:id(M,'short','BOOKCO'),symbol:'BOOKCO',side:'short',session_date:S,rules_version:M,entry_price:100,exit_price:101,ltp:95,return_frozen:true,booked_pct:-1,booked_pnl:-5,quantity:5,paper_state:'EXITED',exit_reason:'TRAIL STOP',post_exit_pct:5.94},
  {id:id(M,'long','ZEROCO'),symbol:'ZEROCO',side:'long',session_date:S,rules_version:M,entry_price:100,exit_price:100,ltp:100,return_frozen:true,booked_pct:0,booked_pnl:0,quantity:100,paper_state:'EXITED',exit_reason:'TIME EXIT',ambiguous:true},
  {id:id(M,'long','PENDCO'),symbol:'PENDCO',side:'long',session_date:S,rules_version:M,entry_price:100,ltp:99,return_frozen:false,open_pnl:-10,quantity:10,paper_state:'EXIT PENDING QUOTE'},
  {id:id(SH,'long','SHADCO'),symbol:'SHADCO',side:'long',session_date:S,rules_version:SH,entry_price:100,ltp:102,since_call_pct:2,open_pnl:20,quantity:10,paper_state:'OPEN',pnl_1l:2000,lakh_qty:1000},
  // C0: profitable short covered via the Upstox bridge; price then rose (adverse). Conflicting return_pct must not win.
  {id:id(C0,'short','MANKIND'),symbol:'MANKIND',side:'short',session_date:S,rules_version:C0,config_hash:'08a06971f637c0da',entry_price:2237.2,exit_price:2200,ltp:2290,return_frozen:true,booked_pct:1.66,booked_pnl:3720,return_pct:-2.36,quantity:100,paper_state:'EXITED',exit_reason:'COVER ALERT · UPSTOX_BRIDGE',post_exit_pct:-4.09},
  // C1: profitable long; price then fell after exit
  {id:id(C1,'long','TRENDCO'),symbol:'TRENDCO',side:'long',session_date:S,rules_version:C1,config_hash:'85e5ebef370fce34',entry_price:100,exit_price:103,ltp:97,return_frozen:true,booked_pct:3,booked_pnl:300,quantity:100,paper_state:'EXITED',exit_reason:'TREND TRAIL',post_exit_pct:-5.83},
  {id:id(M,'long','OLDCO'),symbol:'OLDCO',side:'long',session_date:'2026-10-15',rules_version:M,entry_price:1,paper_state:'OPEN'}]};
const sum=(v,o={})=>({session:S,rules_version:v,shadow:/SHADOW/.test(v),total_entry_value:5000,deployed_value:5000,missing_valuations:0,booked_pnl:0,open_pnl:0,overall_day_pct:0,booked_contribution_pct:0,open_contribution_pct:0,open:0,exited:0,pending:0,closed_positive_rate:null,stale_valuations:0,status:'COMPLETE',coverage_pct:100,...o});
ctx.simulationSummaries=[sum(M,{total_entry_value:10000,deployed_value:6000,booked_pnl:-50,open_pnl:-30,overall_day_pct:-0.8,booked_contribution_pct:-0.5,open_contribution_pct:-0.3,open:2,exited:2,pending:1,closed_positive_rate:0,stale_valuations:1,status:'INCOMPLETE',coverage_pct:80}),
 sum(SH,{open_pnl:25,overall_day_pct:0.5,open_contribution_pct:0.5,open:1}),sum(C0,{config_hash:'08a06971f637c0da',booked_pnl:83,overall_day_pct:1.66,exited:1}),sum(C1,{config_hash:'85e5ebef370fce34',exited:1}),sum(C2,{config_hash:'655a1d4ad4c35321'})];
for(const p of ctx.simulationRecords){if(p.return_pct===undefined)p.return_pct=p.return_frozen?p.booked_pct:p.since_call_pct;}
vm.createContext(ctx);vm.runInContext(body,ctx);
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
const render=tab=>{ctx.summaryTab=tab;vm.runInContext('renderPositions();',ctx);const h=els.positions.innerHTML;return {h,list:h.slice(h.indexOf("Today's Simulated Calls")),sum:els['position-summary'].innerHTML,count:els['position-count'].textContent};};
const tabs=s=>[...s.matchAll(/data-summary-tab="([^"]+)"/g)].map(m=>m[1]);
const cardOf=(h,sym)=>{const i=h.indexOf('pos-sym">'+sym);assert.ok(i>=0,sym);return h.slice(i).split('data-select=')[0];};

// Default 'main' tab: Main ledger only; manual trades and holdings separate; counts from the same selection.
let r=render('main');
assert.deepEqual(tabs(r.sum),[M,SH,C0,C1,C2]);n++;
ok(r.sum.includes(`aria-selected="true" data-summary-tab="${M}"`)&&/>Main<\/button>/.test(r.sum)&&/>Shadow v20.1<\/button>/.test(r.sum)&&/>C0 price coverage<\/button>/.test(r.sum),'tab labels');
ok(r.list.includes("Today's Simulated Calls · Main · 4"),'Main list = 4');
ok((r.list.match(/pos-sym">OPENCO/g)||[]).length===1&&!r.list.includes('MANKIND')&&!r.list.includes('TRENDCO')&&!r.list.includes('SHADCO'),'no C0/C1/shadow leakage into Main');
ok(!r.list.includes('MANUAL')&&r.h.includes('Manual / Declared Trades · 1'),'manual separate');
ok(r.list.includes('EXITED · TRAIL STOP')&&r.list.includes('Booked Return:')&&r.list.includes('Post-exit move (not booked):'),'closed labels');
ok(!/₹-?\d/.test(r.list.replace(/@ ₹[\d.]+|Exit ₹[\d.]+|LTP ₹[\d.]+|SL ₹[\d.]+|T1 ₹[\d.]+|T2 ₹[\d.]+/g,'')),'no rupee P/L in simulated calls');
ok(/--down\)">-1.00%/.test(r.list)&&/--text2\)">0.00%/.test(r.list)&&/--up\)">\+1.00%/.test(r.list),'loss red, zero neutral, gain green');
ok(r.list.includes('AMBIGUOUS')&&r.list.includes('EXIT PENDING QUOTE')&&!r.h.includes('OLDCO'),'ambiguous, pending, other session hidden');
ok(r.sum.includes('Total P&amp;L')&&r.sum.includes('Realised P&amp;L')&&r.sum.includes('Unrealised P&amp;L')&&r.sum.includes('Open Positions')&&r.sum.includes('-0.80%')&&r.sum.includes('Provisional valuation')&&r.sum.includes('coverage 80%'),'main summary + banner');
ok(r.sum.includes('Cumulative Entry Value')&&r.sum.includes('Open Entry Value')&&/cumulative entry value/i.test(r.sum)&&!r.sum.includes('+0.50%'),'shadow hidden until chosen');
assert.equal(r.count,'Positions · 2 open / 2 booked · 1 manual');n++;

// Legacy 'shadow' tab value still resolves to the v20.1 shadow ledger.
r=render('shadow');
ok(r.sum.includes('+0.50%')&&!r.sum.includes('Provisional valuation'),'shadow tab, complete -> no banner');
ok(r.list.includes("Today's Simulated Calls · Shadow v20.1 · 1")&&r.list.includes('SHADCO')&&!r.list.includes('OPENCO'),'shadow list only');
assert.equal(r.count,'Positions · 1 open / 0 booked · 1 manual');n++;

// C0: own ledger; booked short stays +1.66% after the adverse post-exit rise, despite conflicting return_pct.
r=render(C0);
ok(r.sum.includes(`aria-selected="true" data-summary-tab="${C0}"`)&&r.list.includes('MANKIND')&&!r.list.includes('TRENDCO'),'C0 selectable and isolated');
ok(/--up\)">\+1.66%/.test(cardOf(r.list,'MANKIND'))&&!cardOf(r.list,'MANKIND').includes('-2.36%'),'booked short canonical');
ok(/Post-exit move \(not booked\)[^]*--down\)">-4.09%/.test(cardOf(r.list,'MANKIND')),'adverse post-exit separate');
ok(r.list.includes('08a06971f637c0da'),'visible config identity');
r=render(C1);
ok(/--up\)">\+3.00%/.test(cardOf(r.list,'TRENDCO'))&&!r.list.includes('MANKIND'),'C1 booked long canonical and isolated');
// C2: valid ledger with zero positions -> explicit empty state, no fallback to Main.
r=render(C2);
ok(r.list.includes('No simulated calls in this ledger today.')&&!r.list.includes('OPENCO'),'empty C2 ledger');
assert.equal(r.count,'Positions · 0 open / 0 booked · 1 manual');n++;
// 2026-10-29: before the first call of a new session, ledgers that traded in the previous session keep their tab
// ("No calls yet") and Main stays the default; MAST (always summarised) is listed last.
ctx.report={...ctx.report,session_date:'2026-10-17'};
ctx.simulationSummaries=[{session:'2026-10-17',strategy:'MAST_WEEKLY_ONLY_V1',label:'MAST Weekly',rules_version:'MAST_WEEKLY_ONLY_V1@h',config_hash:'h',open:0,exited:0,pending:0,status:'COMPLETE',total_entry_value:0,deployed_value:0}];
r=render('main');
const pt=tabs(r.sum);
ok(pt.length===5&&pt[pt.length-1]==='MAST_WEEKLY_ONLY_V1','previous-session ledgers + MAST keep tabs: '+pt.join(','));
ok([M,SH,C0,C1].every(v=>pt.includes(v)),'Main, Shadow, C0, C1 tabs present with no calls today');
ok(r.sum.includes('aria-selected="true" data-summary-tab="'+M+'"'),'Main stays the default tab');
ok(r.sum.includes('No calls yet today (last calls 2026-10-16)'),'no-calls-yet label');
ok(r.list.includes('No simulated calls in this ledger today.'),'empty list for placeholder ledger');
console.log('paper panel: '+n+' checks passed');
