// Astra's independent parity regressions (2026-11-13 core_card_parity_review/regressions.js), copied unchanged except the path.
const assert=require('assert');const path=require('path');
const wt=path.resolve(__dirname,'..');
const G=require(path.join(wt,'web/gems_radar.js'));const L=require(path.join(wt,'web/lifecycle_state.js'));
let failed=0;
function test(name,fn){try{fn();console.log('PASS '+name);}catch(e){failed++;console.log('FAIL '+name+': '+e.message);}}
test('Core selection preserves supplied plan/metadata',()=>{
 const src={lifecycle_id:'a',symbol:'DEMO',side:'long',state:'ACTIVE',entry_price:100,stop:99,initial_stop:97,target1:104,target2:108,mfe_pct:5,mae_pct:-1,horizon:'MULTI_DAY',entry_range_low:99.5,entry_range_high:100.5};
 const out=G.selection(src,'2026-11-13');
 for(const k of ['initial_stop','target1','target2','mfe_pct','mae_pct','horizon','entry_range_low','entry_range_high'])assert.strictEqual(out[k],src[k],k+' lost');
});
test('Core ledger retains pending-exit evidence and mark timestamp',()=>{
 const p={lifecycle_id:'p',symbol:'DEMO',side:'long',state:'EXIT_PENDING',entry_price:100,ltp:99,quantity:10,exit_pending_reason:'STRUCTURE_FAILED',exit_pending_since:'2026-11-13T10:00:00+05:30',valuation_time:'2026-11-13T10:01:00+05:30',warnings:[]};
 const out=G.ledger({connected:true,fresh:{long:[],short:[]},active:[],protection:[p],history:[]},'2026-11-13').records[0];
 assert.strictEqual(out.exit_pending_reason,p.exit_pending_reason,'exit reason lost');assert.strictEqual(out.valuation_time,p.valuation_time,'mark timestamp lost');
});
test('An unfilled pending call cannot be labelled closed',()=>{
 const s=L.fromCall({lifecycle_status:'EXIT_PENDING',return_frozen:false,session_date:'2026-11-13'}, {healthy:true,session:'2026-11-13',isActive:()=>false});
 assert.notStrictEqual(s.state,'EXITED','pending exit described as Closed: booked P/L frozen');
});
process.exitCode=failed?1:0;
