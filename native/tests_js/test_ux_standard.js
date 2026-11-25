// Standard UX across ledgers: per-horizon tiles, Core account blocks (gross + net ₹/%), horizon chips, call sorting.
const assert=require('assert');const A=require('../web/arm_tiles.js');const G=require('../web/gems_radar.js');
// ---- horizon chips: from policy metadata only
const S='2026-11-18';
assert.deepEqual(A.horizons({strategy:'native_v1',side:'long'}),['intraday_long']);
assert.deepEqual(A.horizons({strategy:'tr60_exit_v2_1',side:'short'}),['intraday_short']);
assert.deepEqual(A.horizons({strategy:'MAST_WEEKLY_ONLY_V1',side:'long',multi_day:true}),['weekly_long']);
assert.deepEqual(A.horizons({strategy:'MAST_WEEKLY_ONLY_V1',side:'short'}),['intraday_short']);
assert.deepEqual(A.horizons({strategy:'core_diamond_v1',side:'long',daily:{status:'BULL'}}),['intraday_long','delivery_long'],'Core long candidate with BULL daily gate: both eligibilities');
assert.deepEqual(A.horizons({strategy:'core_diamond_v1',side:'long'}),['intraday_long','delivery_unverified'],'daily gate not evaluated: delivery shown as unverified, never eligible');
assert.deepEqual(A.horizons({strategy:'core_diamond_v1',side:'long',arm:'delivery_long'}),['delivery_long'],'filled position: own arm only');
assert.deepEqual(A.horizons({strategy:'somethingelse',side:'long',return_pct:5}),['unknown'],'never inferred from profit');
const carried=A.chips({strategy:'core_diamond_v1',side:'long',arm:'delivery_long',entry_session:'2026-11-17',entry_time:'2026-11-17T09:35:00+05:30'},{session:S});
assert(carried.includes('MULTI-DAY')&&carried.includes('CARRIED 11-17'),'carried label with original date');
assert(!A.chips({strategy:'core_diamond_v1',side:'long',arm:'intraday_long',entry_session:S},{session:S}).includes('CARRIED'));
const sh=A.chips({strategy:'core_diamond_v1',side:'short',arm:'intraday_short',config:{short_deadline:'14:57',long_deadline:'15:00'}},{session:S});
assert(sh.includes('SAME-DAY SHORT')&&sh.includes('deadline 14:57'),'short shows same-day + its deadline');
assert(A.chips({symbol:'<b>'},{}).includes('HORIZON ?'));
// same symbol in Main and Core keeps separate identities
assert.notDeepEqual(A.horizons({strategy:'native_v1',side:'long',symbol:'X'}),A.horizons({strategy:'core_diamond_v1',side:'long',symbol:'X',arm:'delivery_long'}));
// ---- call sorting: original qualification instant, unknown last, ties by identity, best keeps order
const calls=[{key:'a',first_valid_confluence:'2026-11-18T09:40:00+05:30',first_discovery:'2026-11-18T09:16:00+05:30'},
 {key:'b',first_valid_confluence:'2026-11-18T04:05:00Z'},   // 09:35 IST written in UTC
 {key:'c'},{key:'d',gem:{first_qualified_at:'2026-11-18T10:05:00+05:30',lifecycle_id:'d'}},{key:'e',first_valid_confluence:'2026-11-18T09:40:00+05:30'}];
assert.deepEqual(A.sortCalls(calls,'newest').map(c=>c.key),['d','a','e','b','c']);
assert.deepEqual(A.sortCalls(calls,'oldest').map(c=>c.key),['b','a','e','d','c']);
assert.deepEqual(A.sortCalls(calls,'best').map(c=>c.key),['a','b','c','d','e']);
assert.equal(A.qualifiedLabel(calls[1],S),'Q 09:35:00');assert.equal(A.qualifiedLabel({first_discovery:'2026-11-17T15:00:00+05:30'},S),'Q 11-17 15:00:00');
assert.equal(A.qualifiedLabel({},S),'qualified: UNKNOWN');
// repeated alerts never reset: last_alert_at is ignored
assert.equal(A.qualifiedAt({gem:{first_qualified_at:'2026-11-18T09:30:00+05:30',last_alert_at:'2026-11-18T11:00:00+05:30'}}),Date.parse('2026-11-18T09:30:00+05:30'));
// ---- per-horizon tiles for Native/MAST records
const rec=(x)=>({strategy:'native_v1',side:'long',entry_price:100,quantity:100,session_date:S,entry_time:S+'T09:40:00+05:30',...x});
const h=A.render([rec({open_pnl:200}),rec({open_pnl:50,quote_stale:true}),rec({return_frozen:true,booked_pnl:-100}),rec({side:'short',return_frozen:true,booked_pnl:30}),
  rec({strategy:'MAST_WEEKLY_ONLY_V1',multi_day:true,open_pnl:500,entry_time:'2026-11-12T09:20:00+05:30'})],S);
assert(h.includes('Intraday LONG')&&h.includes('Same-day SHORT')&&h.includes('Multi-day LONG'));
assert(h.includes('partial · 1/2 open valued'),'stale omitted and counted, not ₹0');
assert(h.includes('+₹200')&&h.includes('+2.00%'),'unrealised % on valued open entry value');
assert(h.includes('-₹100')&&h.includes('-1.00%'),'realised % on closed entry value');
assert.equal(A.render([],S),'','no arms, no block');
// ---- Core: independent account blocks from the server cohort (gross headline + net ₹/% line), no pooling
const accts=['intraday_long','delivery_long','intraday_short'].map(arm=>({id:'H:score:'+arm,arm,method:'score',config_hash:'HASH1234xyz',open:1,closed:1,open_notional:10000,entries_today:2,pending_entry:0,booked_net:-10,unrealised_net_estimate:5,net_estimate:-5}));
accts.push({...accts[0],id:'H:random:intraday_long',method:'random'},{...accts[0],id:'OLD:score:intraday_long',config_hash:'OLDHASH',open:0,pending_entry:0});
const ret={'H:score:intraday_long':{closed:1,closed_gross:-60,closed_net:-111.62,realised_gross_pct:-0.3,realised_net_pct:-0.5581,open_gross:300,open_net:250,unrealised_gross_pct:3,unrealised_net_pct:2.5,
  combined_gross:240,combined_net:138.38,combined_gross_pct:0.8,combined_net_pct:0.4613,unpriced:[],priced_subset:{positions:1,of:1,net:250,net_pct:2.5}},
  'H:score:intraday_short':{closed:0,closed_gross:0,closed_net:0,realised_gross_pct:null,realised_net_pct:null,open_gross:null,open_net:null,unrealised_gross_pct:null,unrealised_net_pct:null,
  combined_gross:null,combined_net:null,combined_gross_pct:null,combined_net_pct:null,unpriced:['p1'],priced_subset:{positions:0,of:1,net:0,net_pct:null}}};
const v={connected:true,version:'CORE_PAPER_V1_1',config_hash:'HASH1234xyz',engine:{},fresh:{long:[],short:[]},unknown:[],active:[],protection:[],history:[],accounts:accts,account_returns:ret,params:{max_open_per_account:3,max_entries_per_account_day:6}};
const c=G.summaryHtml(G.ledger(v,S).summary);
assert.equal((c.match(/class="pnl-tile"/g)||[]).length,18,'3 current score accounts × 6 tiles; controls and exposure-free old versions hidden');
assert(c.includes('+₹240')&&c.includes('+0.80%'),'gross combined headline');
assert(c.includes('net <span style="color:var(--up)">+₹138</span> (<span style="color:var(--up)">+0.46%</span>) after est. fees'),'net ₹ and net %');
assert(c.includes('-0.56%'),'realised net %');
assert(c.includes('UNKNOWN: 1 open without a fresh mark'),'stale short account -> UNKNOWN with priced subset');
assert(c.includes('limits: 3 open · 6 a day'));assert(c.includes('Do not add them as one portfolio'));
assert(!c.includes('OLDHASH'.slice(0,8)),'old version without exposure hidden');
const v2={...v,accounts:[...accts.slice(0,3),{...accts[4],open:2}]};
assert(G.summaryHtml(G.ledger(v2,S).summary).includes('previous version'),'old version with exposure shown and labelled');
const esc=G.summaryHtml(G.ledger({...v,version:'<script>x</script>'},S).summary);assert(!esc.includes('<script>x'));
const stale=G.summaryHtml(G.ledger({...v,stale_view:'Core view from 10:31:00 IST'},S).summary);assert(stale.includes('Core view from 10:31'));
console.log('UX standard: horizon chips, carried/deadline, call sorting, per-horizon tiles, Core gross+net ₹/% blocks, no pooling, escaping pass');
// ---- right-panel Date sort uses the paper record's own entry_time (it previously read only traded_at)
const PM=require('../web/dashboard_positions.js');
const ps=[{id:'1',symbol:'B',entry_time:'2026-11-18T09:40:00+05:30'},{id:'2',symbol:'A',entry_time:'2026-11-17T09:35:00+05:30'},{id:'3',symbol:'C'},{id:'4',symbol:'D',entry_time:'2026-11-18T04:20:00Z'}];
assert.deepEqual(PM.order(ps,'date-desc').map(p=>p.symbol),['D','B','A','C'],'newest first (04:20Z = 09:50 IST); carried earlier date below; unknown last');
assert.deepEqual(PM.order(ps,'date-asc').map(p=>p.symbol),['A','B','D','C']);
console.log('Positions Date sort: entry_time, UTC/IST, carried and missing pass');
