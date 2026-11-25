// GemsRadar adapter: not-connected never invents records; still-open Core states use the existing panel vocabulary.
const assert=require('assert');const G=require('../web/gems_radar.js');const LS=require('../web/lifecycle_state.js');
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
const off=G.ledger({connected:false,reason:'x'},'2026-11-13');
ok(off.records.length===0&&off.summary.not_connected,'not connected: no records, flagged');
ok(G.rows({connected:false},'all').length===0,'not connected: no radar rows');
ok(/not connected/.test(G.summaryHtml(off.summary)),'not connected: says so');
const v={connected:true,fresh:{long:[{lifecycle_id:'f1',symbol:'A',side:'long',state:'FRESH',score:90}],short:[{lifecycle_id:'f2',symbol:'Z',side:'short',state:'FRESH',score:60}]},
 active:[{lifecycle_id:'a1',symbol:'B',side:'short',state:'ACTIVE',ltp:90,entry_price:100,warnings:[]}],
 protection:[{lifecycle_id:'p1',symbol:'C',side:'long',state:'DEGRADED',ltp:101,entry_price:100,warnings:['quote stale']},
             {lifecycle_id:'p2',symbol:'D',side:'long',state:'PROTECTION',ltp:105,entry_price:100,warnings:[]},
             {lifecycle_id:'p3',symbol:'E',side:'long',state:'EXIT_PENDING',ltp:99,entry_price:100,warnings:[]}],
 history:[{lifecycle_id:'x1',symbol:'F',side:'long',state:'EXITED',exit_price:104,entry_price:100,ltp:103,pl:40,warnings:[]},
          {lifecycle_id:'x2',symbol:'G',side:'long',state:'EXPIRED',warnings:[]}],unknown:[]};
ok(G.rows(v,'all').map(g=>g.lifecycle_id).join()==='f1,f2,a1,p1,p2,p3,x1,x2','fresh eligible first, long then short');
ok(G.rows(v,'short').map(g=>g.lifecycle_id).join()==='f2','short filter: fresh shorts only');
const recs=Object.fromEntries(G.ledger(v,'d').records.map(r=>[r.symbol,r]));
ok(!recs.G,'expired candidate is not a paper record');
ok(recs.B.paper_state==='OPEN'&&Math.abs(recs.B.return_pct-10)<1e-9,'short return is directional');
ok(recs.C.paper_state==='OPEN'&&LS.fromPaper(recs.C,{healthy:true}).state==='DEGRADED','degraded stays open, resolver says DEGRADED');
ok(LS.fromPaper(recs.D,{healthy:true}).state==='PROTECTION','protection resolves amber PROTECTION');
ok(recs.E.paper_state==='EXIT PENDING QUOTE'&&LS.fromPaper(recs.E,{healthy:true}).state==='EXIT_PENDING','exit pending still exposed');
ok(recs.F.return_frozen&&recs.F.booked_pnl===40&&recs.F.open_pnl===null&&recs.F.return_pct===null,'exited: booked only, frozen');
ok(LS.fromPaper(recs.F,{healthy:true}).tone==='red'&&LS.fromPaper(recs.B,{healthy:true}).tone==='green','status colour independent of P/L sign');
ok(G.key(v.fresh.long[0])==='gem:f1'&&recs.B.id==='gem:a1','identity is lifecycle id');
console.log('gems radar: '+n+' checks passed');
