// One presentation-state resolver for every Native card (radar, centre card, auto-paper pill, paper and position
// cards, MAST, Gems). Status colour depends on lifecycle only: never on side, never on P/L.
const assert=require('node:assert/strict');
const LS=require('../web/lifecycle_state.js');
let n=0;const eq=(a,b,m)=>{assert.deepEqual(a,b,m);n++;};
const pick=s=>({state:s.state,tone:s.tone,sparkle:s.sparkle});

// --- paper / position records (Main, Shadow, SYM, CAS, TR60, re-entry, MAST share this shape)
const open={paper_state:'OPEN',return_frozen:false,side:'long'};
eq(pick(LS.fromPaper(open,{healthy:true})),{state:'ACTIVE',tone:'green',sparkle:false},'open long active');
eq(pick(LS.fromPaper({...open,side:'short'},{healthy:true})),{state:'ACTIVE',tone:'green',sparkle:false},'active SHORT is green, not red');
eq(pick(LS.fromPaper({...open,open_pnl:-500},{healthy:true})),{state:'ACTIVE',tone:'green',sparkle:false},'losing active stays green');
eq(LS.fromPaper({...open,paper_state:'ACTIVE'},{healthy:true}).state,'ACTIVE','ACTIVE alias');
eq(pick(LS.fromPaper({...open,paper_state:'EXIT PENDING QUOTE'},{healthy:true})),{state:'EXIT_PENDING',tone:'amber',sparkle:false},'native exit pending');
eq(LS.fromPaper({...open,paper_state:'EXIT_PENDING'},{healthy:true}).state,'EXIT_PENDING','alias');
assert.match(LS.fromPaper({...open,paper_state:'EXIT PENDING QUOTE'},{healthy:true}).text,/still exposed/i);n++;
eq(pick(LS.fromPaper({...open,profit_protection_reached:true},{healthy:true})),{state:'PROTECTION',tone:'amber',sparkle:false},'protection');
eq(pick(LS.fromPaper({...open,quote_stale:true},{healthy:true})),{state:'DEGRADED',tone:'amber',sparkle:false},'stale quote degraded');
eq(LS.fromPaper(open,{healthy:false}).state,'DEGRADED','unhealthy feed degraded');
eq(pick(LS.fromPaper({paper_state:'EXITED',return_frozen:true,booked_pnl:900,side:'long'},{healthy:true})),{state:'EXITED',tone:'red',sparkle:false},'profitable exit stays red status');
eq(LS.fromPaper({paper_state:'OPEN',return_frozen:true},{healthy:true}).state,'EXITED','return_frozen wins over a stale OPEN label');
eq(LS.fromPaper({signal_only:true,paper_state:'ENTRY PENDING · 2026-11-14'},{healthy:true}).state,'SIGNAL_ONLY','MAST signal-only is not a position');
eq(LS.fromPaper({signal_only:true},{healthy:true}).tone,'grey','signal-only grey');
eq(pick(LS.fromPaper({paper_state:'WEIRD'},{healthy:true})),{state:'UNKNOWN',tone:'grey',sparkle:false},'unknown state grey');
eq(LS.fromPaper(null,{healthy:true}).state,'UNKNOWN','null record');
eq(LS.fromPaper({paper_state:'EXITED',return_frozen:false},{healthy:true}).state,'UNKNOWN','EXITED label without frozen return is not trusted as booked');

// --- radar calls (signals, not positions)
const today='2026-11-13',ok={healthy:true,session:today,isActive:()=>true};
const ready={symbol:'A',side:'long',tier:'DIAMOND',lifecycle_status:'ENTRY READY',session_date:today};
eq(pick(LS.fromCall(ready,ok)),{state:'FRESH',tone:'diamond',sparkle:true},'fresh diamond sparkles');
eq(LS.fromCall({...ready,side:'short'},ok).tone,'diamond','short fresh is diamond, not red');
eq(LS.fromCall({...ready,quote_stale:true},ok).sparkle,false,'stale never sparkles');
eq(LS.fromCall(ready,{...ok,isActive:()=>false}).sparkle,false,'inactive never sparkles');
eq(LS.fromCall({...ready,candidate_kind:'WATCHLIST'},ok).sparkle,false,'watchlist diamond grade never sparkles');
eq(LS.fromCall({...ready,tier:'EMERALD'},ok).sparkle,false,'non-diamond never sparkles');
eq(pick(LS.fromCall({...ready,session_date:'2026-11-12'},ok)),{state:'EXPIRED',tone:'red',sparkle:false},'old diamond grade is expired history');
eq(pick(LS.fromCall({...ready,return_frozen:true},ok)),{state:'EXITED',tone:'red',sparkle:false},'frozen call exited');
// 2026-11-13 (Astra parity review): an exit status without a frozen return is a signal, not a filled exit.
eq(LS.fromCall({...ready,lifecycle_status:'EXIT ALERT'},ok).state,'EXIT_PENDING','unfrozen exit alert is pending, not closed');
eq(LS.fromCall({...ready,lifecycle_status:'EXIT ALERT',return_frozen:true},ok).state,'EXITED','frozen exit alert closed');
eq(LS.fromCall({...ready,lifecycle_status:'EXIT_PENDING',return_frozen:false},ok).tone,'amber','pending call amber');
// progress strip agrees with the resolved state
eq(LS.stage(LS.make('ACTIVE'),{lifecycle_status:'ACTIVE',rules_version:'core'}).index,3,'active never WATCH');
eq(LS.stage(LS.make('UNKNOWN'),{lifecycle_status:'ACTIVE'}).index,3,'unknown (stale) active keeps ACTIVE stage');
eq(LS.stage(LS.make('UNKNOWN'),{lifecycle_status:'ACTIVE'}).unknown,true,'unknown flagged');
eq(LS.stage(LS.make('EXIT_PENDING'),{}).index,5,'pending at exit stage');
eq(LS.stage(LS.make('EXIT_PENDING'),{}).pending,true,'pending flagged');
eq(LS.stage(LS.make('PROTECTION'),{}).index,4,'protection');
eq(LS.stage(LS.make('FRESH'),{}).index,2,'fresh = entry ready');
eq(LS.stage(LS.make('WATCH'),{lifecycle_status:'WATCH'}).index,1,'watch');
eq(LS.resolve({gem:{state:'ACTIVE'}},{paper_state:'EXIT PENDING QUOTE'},{healthy:true}).state,'EXIT_PENDING','position record wins over gem');
eq(pick(LS.fromCall({...ready,lifecycle_status:'ACTIVE'},ok)),{state:'ACTIVE',tone:'green',sparkle:false},'active call');
eq(LS.fromCall({...ready,lifecycle_status:'PROTECTION'},ok).tone,'amber','protection call');
eq(LS.fromCall({...ready,lifecycle_status:'ACTIVE',profit_protection_reached:true},ok).state,'PROTECTION','protection flag');
eq(LS.fromCall({...ready,lifecycle_status:'WATCH'},ok).tone,'grey','watch grey');
eq(LS.fromCall({...ready,lifecycle_status:'ENTRY READY'},{...ok,healthy:false}).state,'UNKNOWN','no live feed -> unknown, not fresh');
eq(LS.fromCall({...ready,lifecycle_status:'ENTRY READY',fresh:false},ok).sparkle,false,'explicit fresh=false never sparkles');

// --- Gems records already resolved server-side (qtn/gems.py)
eq(pick(LS.fromGem({state:'FRESH',tone:'diamond'})),{state:'FRESH',tone:'diamond',sparkle:true},'gem fresh');
eq(pick(LS.fromGem({state:'EXIT_PENDING',tone:'amber'})),{state:'EXIT_PENDING',tone:'amber',sparkle:false},'gem pending');
eq(LS.fromGem({state:'FRESH',tone:'green'}).tone,'diamond','tone derived from state, not trusted from payload');
eq(LS.fromGem({state:'BOGUS'}).state,'UNKNOWN','unknown gem state');

// --- badge markup: text + colour, escaped
const b=LS.badge(LS.fromPaper({paper_state:'EXIT PENDING QUOTE'},{healthy:true}));
assert.match(b,/lc-badge lc-amber/);assert.match(b,/EXIT PENDING/);n+=2;
assert.doesNotMatch(LS.badge({state:'UNKNOWN',tone:'grey',label:'<b>x</b>'}),/<b>/);n++;
assert.match(LS.badge(LS.fromCall(ready,ok)),/lc-sparkle/);n++;
assert.doesNotMatch(LS.badge(LS.fromCall({...ready,lifecycle_status:'ACTIVE'},ok)),/lc-sparkle/);n++;
console.log(n+' lifecycle presentation-state checks passed');
