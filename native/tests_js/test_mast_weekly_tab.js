// MAST Weekly tab (2026-10-29 review fix): valuation status comes from the ledger, never hardcoded COMPLETE;
// unverified price-break exits stay out of booked P/L; signal-only cards never count as positions.
const assert=require('node:assert/strict');
const T=require('../web/mast_weekly_tab.js');
const pos=(o)=>({id:'x',symbol:'ABC',side:'long',state:'OPEN',quantity:10,entry_price:100,since_entry_pct:1,unrealised_pnl:10,...o});
const view=(positions,valuation,extra={})=>({strategy:'MAST_WEEKLY_ONLY_V1',config_hash:'h',generated_at:'2026-11-02T14:00:00+05:30',
  entries:{long:[{symbol:'NEW',entry_status:'ENTRY_WINDOW_OPEN',close:50,sma10:49,supertrend:45,week_start:'2026-10-26'}],short:[]},
  ledger:{positions,valuation,...extra}});
// stale open position -> INCOMPLETE with counts and the mark time (not the view time)
let r=T.merge(view([pos({last_mark_time:'2026-11-02T09:15:05+05:30',valuation:'STALE'})],
  {status:'INCOMPLETE',open_positions:1,fresh:0,stale:1,missing:0,coverage_pct:0,latest_mark_time:'2026-11-02T09:15:05+05:30',oldest_stale_mark_time:'2026-11-02T09:15:05+05:30'}),'2026-11-02');
assert.equal(r.summary.status,'INCOMPLETE');
assert.equal(r.summary.stale_valuations,1);
assert.equal(r.summary.coverage_pct,0);
assert.equal(r.summary.latest_valuation_time,'2026-11-02T09:15:05+05:30');
assert.equal(r.summary.open,1);
assert.equal(r.records.filter(x=>x.signal_only).length,1);
// no valuation block but open positions -> never COMPLETE
r=T.merge(view([pos({})],undefined),'2026-11-02');
assert.equal(r.summary.status,'INCOMPLETE');
// unverified price-break exit excluded from booked P/L
r=T.merge(view([pos({state:'EXITED',realised_pnl:-600,booked_pct:-60,price_break_unverified:true}),pos({id:'y',symbol:'DEF',state:'EXITED',realised_pnl:50,booked_pct:5})],
  {status:'COMPLETE',open_positions:0,fresh:0,stale:0,missing:0,coverage_pct:null},{realised_unverified_excluded:{lifecycles:1,pnl:-600}}),'2026-11-02');
// no open positions, but an unresolved loss: never COMPLETE; denominator excludes the unverified entry value too
assert.equal(r.summary.status,'INCOMPLETE');
assert.equal(r.summary.performance_status,'PROVISIONAL_UNVERIFIED_EXITS');
assert.equal(r.summary.booked_contribution_pct,5);
assert.equal(r.summary.total_entry_value,1000);
assert.equal(r.summary.unverified_exits,1);
assert.equal(r.summary.unverified_entry_value,1000);
assert.equal(r.summary.unverified_pnl,-600);
// Review example (2026-10-29, third pass): verified position entry 100, P/L 0; unverified price-break position still
// EXIT_PENDING, entry 100, unrealised -50. Must NOT show -50% COMPLETE with zero unverified.
r=T.merge(view([pos({id:'v',symbol:'VER',quantity:1,entry_price:100,unrealised_pnl:0,since_entry_pct:0,valuation:'FRESH'}),
  pos({id:'u',symbol:'UNV',quantity:1,entry_price:100,unrealised_pnl:-50,since_entry_pct:-50,state:'EXIT_PENDING',price_break_unverified:true,valuation:'FRESH'})],
  {status:'COMPLETE',open_positions:2,fresh:2,stale:0,missing:0,coverage_pct:100}),'2026-11-02');
assert.equal(r.summary.overall_day_pct,0);
assert.equal(r.summary.total_entry_value,100);
assert.equal(r.summary.deployed_value,100);
// 2026-11-12 broker-style tiles: rupee P/L fields exist and exclude the unverified lifecycle (verified open P/L only)
assert.equal(typeof r.summary.open_pnl,'number');assert.equal(typeof r.summary.booked_pnl,'number');
assert.equal(r.summary.status,'INCOMPLETE');
assert.equal(r.summary.performance_status,'PROVISIONAL_UNVERIFIED_EXITS');
assert.equal(r.summary.unverified_pending,1);
assert.equal(r.summary.unverified_lifecycles,1);
assert.deepEqual(r.summary.unresolved_exposure,{positions:1,entry_value:100,unrealised_pnl:-50});
assert.equal(r.records.find(x=>x.symbol==='UNV').exit_pending_reason,'unverified price break');
// 2026-11-03: MAST tiles show each book on its own basis: open longs on deployed value, booked shorts on closed value
// (the shared contribution fields divide by long+short entry value, which shrank a -2.36% short book to -0.46%).
r=T.merge(view([pos({id:'L',symbol:'LNG',quantity:10,entry_price:100,unrealised_pnl:10,valuation:'FRESH'}),
  pos({id:'S',symbol:'SHT',side:'short',state:'EXITED',quantity:5,entry_price:100,realised_pnl:-25,booked_pct:-5})],
  {status:'COMPLETE',open_positions:1,fresh:1,stale:0,missing:0,coverage_pct:100}),'2026-11-02');
assert.equal(r.summary.open_return_pct,1);
assert.equal(r.summary.booked_return_pct,-5);
assert.equal(r.summary.booked_value,500);
assert.equal(r.summary.booked_contribution_pct,-1.67,'existing contribution field unchanged');

console.log('test_mast_weekly_tab.js OK');

// 2026-11-12 (Astra round 4): verified-only closed counts. One verified exit with missing P/L plus one excluded
// unverified exit must render "no booked P/L (1 closed)", never "1/2 closed valued" with ₹0.
{
  const T=require('../web/pnl_tiles.js');
  const v={strategy:'MAST_WEEKLY_ONLY_V1',config_hash:'h',entries:{long:[],short:[]},ledger:{positions:[
    {id:'v',symbol:'VER',side:'long',state:'EXITED',quantity:1,entry_price:100,realised_pnl:null},
    {id:'u',symbol:'UNV',side:'long',state:'EXITED',quantity:1,entry_price:100,realised_pnl:-50,price_break_unverified:true}],
    valuation:{status:'COMPLETE',stale:0,missing:0}}};
  const s=MastTab.merge(v,'2026-11-12').summary;
  assert.equal(s.exited_verified,1);assert.equal(s.booked_pnl_missing,1);
  const q=T.closedQual(s,{});assert.equal(q.all,true);assert.match(q.text,/no booked P\/L \(1 closed\)/);
  const h=T.render(s,{staleBasis:'last-known'});assert.ok(!/1\/2 closed valued/.test(h),'no mixed denominator');
}
