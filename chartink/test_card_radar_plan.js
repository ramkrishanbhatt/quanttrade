// Radar shows one row per session/side/symbol (each paper ledger's call stays selectable); the card's since-call and
// SL / T1 fall back to the clicked position and say why a level is absent instead of a bare dash. Display only.
const assert=require('node:assert/strict'),path=require('node:path');
const dir=require('node:fs').existsSync(path.join(__dirname,'card_visuals.js'))?__dirname:path.join(__dirname,'..','web');
const {groupRadar,ledgerName,sinceCall,plan}=require(path.join(dir,'card_visuals.js'));

const k=(rv,side='short',sym='AUROPHARMA')=>({key:JSON.stringify(['2026-11-03',rv,side,sym]),session_date:'2026-11-03',side,symbol:sym,rules_version:rv});
const main=k('personal-alert-first-v20.0-2026-10-16-diamond-strict'),c0=k('personal-alert-first-v20.1-C0-2026-10-23-price-coverage');
const sh=k('personal-alert-first-v20.1-SHADOW-2026-10-16-wider-entry-safety'),watch={...k('legacy'),candidate_kind:'WATCHLIST'};
const other=k('personal-alert-first-v20.0-2026-10-16-diamond-strict','long','DMART');
const g=groupRadar([watch,main,other,c0,sh]);
assert.equal(g.length,2,'one AUROPHARMA short row + one DMART row');
assert.equal(g[0].symbol,'AUROPHARMA');assert.equal(g[0].key,main.key,'a real call represents the group, not the watchlist row');
assert.deepEqual(g[0].ledgers.map(x=>x.key),[watch.key,main.key,c0.key,sh.key],'every ledger call kept and selectable');
assert.equal(groupRadar([{...main,side:'long'},main]).length,2,'long and short of one symbol stay separate');
assert.deepEqual([main,c0,sh,watch].map(ledgerName),['Main v20','C0','Shadow','Watch']);
assert.equal(ledgerName({rules_version:'MAST_WEEKLY_ONLY_V1@45f00fff0b6f3bed'}),'MAST');

// since-call: the call's own value; else the clicked position (MAST multi-day record); booked when frozen
assert.equal(sinceCall({gain_since_entry_pct:-0.1}).pct,-0.1);
const mast={multi_day:true,strategy:'MAST_WEEKLY_ONLY_V1',side:'long',entry_price:227.68,ltp:249.33,since_call_pct:9.51,trailing_stop:null,target1:null};
assert.deepEqual(sinceCall({lifecycle_status:'WATCH',position_details:mast}),{pct:9.51,frozen:false,source:'position'});
assert.equal(sinceCall({position_details:{...mast,since_call_pct:null}}).pct,9.51,'derived from entry and LTP');
assert.equal(sinceCall({position_details:{...mast,side:'short',since_call_pct:null}}).pct,-9.51,'short sign');
assert.deepEqual(sinceCall({position_details:{return_frozen:true,booked_pct:-0.57}}),{pct:-0.57,frozen:true,source:'position'});
assert.equal(sinceCall({}).pct,null);
assert.equal(sinceCall({lifecycle_status:'WATCH',paper_id:'mast:x'},mast).pct,9.51,'opened from the paper record (native data-paper path)');
assert.equal(sinceCall({gain_since_entry_pct:0.4},{since_call_pct:0.41}).pct,0.4,'intraday call keeps its own value');

// SL / T1: numbers when the plan exists; explicit reason when it cannot exist
assert.deepEqual(plan({trailing_stop:1686.58,target1:1633.58},null),{stop:1686.58,target:1633.58,missing:null});
assert.deepEqual(plan({initial_stop:10,t1:12},null),{stop:10,target:12,missing:null});
assert.deepEqual(plan({trailing_stop:1686.58,target1:1633.58,position_details:mast},mast),{stop:null,target:null,missing:'None · weekly MAST exit'},
  'a MAST position never borrows another ledger\'s intraday stop');
assert.equal(plan({},{...mast,side:'short'}).missing,'None · MAST short squares off 15:20 same day');
assert.deepEqual(plan({candidate_kind:'WATCHLIST'},null),{stop:null,target:null,missing:'Not set · watchlist, no call'});
assert.deepEqual(plan({},{trailing_stop:197.17,target1:207.41}),{stop:197.17,target:207.41,missing:null});
console.log('card radar/plan: 23 checks passed');
