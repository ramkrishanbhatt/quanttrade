// Smoke-render the real renderCard/renderRadar with a permissive fake DOM.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const els={};const mk=id=>{const e={id,innerHTML:'',textContent:'',title:'',className:'',disabled:false,style:{cssText:''},dataset:{},classList:{add(){},toggle(){},remove(){}},after(n){els[n.id||'x']=n;},addEventListener(){},appendChild(){},insertAdjacentElement(){},querySelector:()=>mk('q'),scrollIntoView(){},setAttribute(){},onclick:null};return e;};
const get=id=>(els[id]=els[id]||mk(id));
const document={getElementById:get,querySelector:s=>get('qs:'+s),querySelectorAll:()=>[],createElement:()=>mk('created'+Math.random()),addEventListener(){},body:mk('body')};
const ctx={document,window:{},console,localStorage:{getItem:()=>null,setItem(){}},fetch:async()=>({ok:false,json:async()=>({})}),setInterval(){},setTimeout(){},Date,JSON,Math,Number,String,Object,Array,Map,Set,Promise,Intl,isFinite,parseFloat,
 SessionStatus:require('./session_status.js'),PaperLedger:require('./paper_ledger.js'),
 CardVisuals:{...require('./card_visuals.js'),describe:()=>({state:'active'})},TradingMeaning:{filterCalls:()=>[],remark:()=>({text:'',tone:'neutral'}),summary:()=>[]},PositionModel:{number:v=>{const n=Number(v);return v===null||v===undefined||v===''||!Number.isFinite(n)?null:n;},profit:()=>null,returnPct:()=>null,sinceCall:()=>null,order:x=>x,mark:x=>x},AlertFirstView:{evaluate:()=>({status:'',entryConfirmed:true,passed:3,warnings:[]})}};
ctx.window=ctx;vm.createContext(ctx);
let src=fs.readFileSync(__dirname+'/dashboard_v4.js','utf8');
try{vm.runInContext(src,ctx);}catch(e){ /* top-level wiring may touch absent DOM; functions are already defined */ }
vm.runInContext(`report={session_date:'2026-10-16',rules_version:'v20'};healthy=true;
 const c={key:'["2026-10-16","v20","short","RESPONDIND"]',symbol:'RESPONDIND',side:'short',session_date:'2026-10-16',rules_version:'v20',entry_ltp:150.45,ltp:150.45,trailing_stop:152.56,target1:147.07,entry_time:'2026-10-16T06:40:00+00:00',families:[]};
 calls=[c];selected=c;simulationRecords=[{id:c.key,symbol:'RESPONDIND',side:'short',session_date:'2026-10-16',rules_version:'v20',entry_price:150.45,trailing_stop:152.56,target1:147.07,quantity:70.39,quantity_basis:'CAPTURED DAILY BUY AVERAGE',paper_state:'OPEN',entry_time:c.entry_time}];
 renderCard();`,ctx);
assert.ok(els['card-sym'].innerHTML.includes('SHORT'),'SHORT badge');
const pill=Object.values(els).find(e=>e.textContent&&String(e.textContent).startsWith('AUTO PAPER'));
assert.ok(pill&&pill.textContent==='AUTO PAPER · SHORT','auto paper pill');
assert.equal(els['trade-message'].textContent,'Paper position recorded · quantity frozen at entry');
assert.ok(els['trade-message'].title.includes('70.39'),'quantity definition in tooltip');
assert.equal(get('qs:.execution-actions').style.display,'none','faded buttons hidden');
vm.runInContext(`lastSession={state:'CAPTURE ERROR',live:false};calls=[];renderRadar();`,ctx);
assert.ok(els['radar-list'].innerHTML.includes('Fresh candidates unavailable · capture error')&&els['radar-list'].innerHTML.includes("Show today's recorded calls"));
vm.runInContext(`lastSession={state:'LIVE',live:true};TradingMeaning.filterCalls=x=>x;const r=['v20.0-main','v20.1-C0-x','v20.1-SHADOW-x'].map(v=>({key:JSON.stringify(['2026-10-16',v,'short','AUROPHARMA']),symbol:'AUROPHARMA',side:'short',session_date:'2026-10-16',rules_version:'personal-alert-first-'+v,families:[]}));calls=r;selected=r[1];renderRadar();`,ctx);
{const h=els['radar-list'].innerHTML;assert.equal((h.match(/class="opp-row/g)||[]).length,1,'one radar row for three ledger calls');
 assert.ok(h.includes('>C0<')&&h.includes('>Shadow<')&&h.includes('class="opp-row side-short state-active selected"'),'ledger chips selectable; row stays selected');}
vm.runInContext(`simulationRecords=[{id:'mast:M|h|WELSPUNLIV|long|2026-10-26',symbol:'WELSPUNLIV',side:'long',session_date:'2026-10-16',rules_version:'MAST_WEEKLY_ONLY_V1@h',strategy:'MAST_WEEKLY_ONLY_V1',multi_day:true,entry_price:227.68,ltp:249.33,since_call_pct:9.51,quantity:100,paper_state:'OPEN',trailing_stop:null,target1:null}];calls=[];selectCall('mast:M|h|WELSPUNLIV|long|2026-10-26');`,ctx);
assert.ok(els['card-sym'].innerHTML.includes('WELSPUNLIV'),'MAST position opens its own card');
assert.equal(els['card-chg'].textContent,'Since entry +9.51%');
assert.equal(els['execution-stop'].textContent,'None · weekly MAST exit');
console.log('card binding: 11 checks passed');
