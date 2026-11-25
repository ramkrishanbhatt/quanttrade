// Main/Core card parity through the REAL dashboard render paths (renderRadar, renderCard, load refresh).
// The same synthetic stock, side, plan and lifecycle is supplied once as a Main call + Main paper record and once as a
// Core lifecycle record (qtn/gems.py view shape). Only strategy-specific content may differ.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const W=__dirname+'/../web/';
function harness(){
 const els={};const mk=id=>({id,innerHTML:'',textContent:'',title:'',className:'',disabled:false,style:{cssText:''},dataset:{},classList:{add(){},toggle(){},remove(){}},after(n){els[n.id||'x']=n;},addEventListener(){},appendChild(){},insertAdjacentElement(){},querySelector:()=>mk('q'),scrollIntoView(){},setAttribute(){},onclick:null,get parentElement(){return mk('parent');},closest:()=>null,matches:()=>false,remove(){},prepend(){},append(){},before(){}});
 const get=id=>(els[id]=els[id]||mk(id));
 const document={getElementById:get,querySelector:s=>get('qs:'+s),querySelectorAll:()=>[],createElement:()=>mk('created'+Math.random()),addEventListener(){},body:mk('body')};
 const ctx={document,window:{},console,localStorage:{getItem:()=>null,setItem(){}},fetch:async()=>({ok:false,json:async()=>({})}),setInterval(){},setTimeout(){},clearTimeout(){},Date,JSON,Math,Number,String,Object,Array,Map,Set,Promise,Intl,isFinite,parseFloat,
  SessionStatus:{sessionState:()=>({live:true,state:'LIVE',tone:'up'})},LifecycleState:require(W+'lifecycle_state.js'),PaperLedger:require(W+'paper_ledger.js'),GemsRadar:require(W+'gems_radar.js'),
  CardVisuals:{...require(W+'card_visuals.js'),describe:()=>({state:'active'})},TradingMeaning:{filterCalls:x=>x,remark:()=>({text:'',tone:'neutral'}),summary:()=>[]},
  PositionModel:{number:v=>{const n=Number(v);return v===null||v===undefined||v===''||!Number.isFinite(n)?null:n;},profit:()=>null,returnPct:()=>null,sinceCall:()=>null,order:x=>x,mark:x=>x,bookedPct:()=>null},
  AlertFirstView:{evaluate:()=>({status:'',entryConfirmed:true,passed:3,warnings:[]})}};
 ctx.window=ctx;vm.createContext(ctx);
 try{vm.runInContext(fs.readFileSync(W+"dashboard_v4.js","utf8"),ctx);}catch(e){if(process.env.DBG)console.error("TOP",e.stack.split("\n").slice(0,3).join(" | "));}
 return {ctx,els,run:c=>vm.runInContext(c,ctx)};
}
const S='2026-11-13',T0='2026-11-13T04:10:00+00:00'/*09:40 IST*/,NOW='2026-11-13T05:00:00+00:00';
const FAMS=['EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'];
function plan(side){const s=side==='long'?1:-1;return {entry_range_low:99.8,entry_range_high:100.2,initial_stop:100-s*1.2,trailing_stop:100-s*0.8,target1:100+s*2,target2:100+s*4,mfe_pct:1.4,mae_pct:-0.6};}
function mainCall(side){return {key:JSON.stringify([S,'v20',side,'PARITY']),symbol:'PARITY',side,session_date:S,rules_version:'v20',tier:'DIAMOND',candidate_kind:'CALL',
 lifecycle_status:'ACTIVE',ltp:101,ltp_time:NOW,percent_change:1.23,score:84,families:FAMS,groups:[{credit_group:'m1_momentum',label:'G1 Momentum',families:[FAMS[0]],credits:1},{credit_group:'m5_volume_breakout',label:'G2 Breakout/Volume',families:[FAMS[1]],credits:1}],first_discovery:T0,latest_confluence:T0,entry_ltp:100,entry_time:T0,...plan(side)};}
function mainPaper(c){return {id:c.key,symbol:c.symbol,side:c.side,session_date:S,rules_version:'v20',strategy:'native_v1',entry_price:100,entry_time:T0,quantity:10,paper_state:'OPEN',return_frozen:false,ltp:101,trailing_stop:c.trailing_stop,target1:c.target1,target2:c.target2,valuation_time:NOW};}
function coreView(side,state='ACTIVE',extra={}){const p=plan(side);return {connected:true,fresh:{long:[],short:[]},history:[],unknown:[],
 active:state==='ACTIVE'?[g()]:[],protection:state!=='ACTIVE'?[g()]:[]};
 function g(){return {lifecycle_id:'core-PARITY-'+side,symbol:'PARITY',side,strategy:'core_diamond_v1',version:'core-diamond-v1-TEST',config_hash:'core-cfg-test',state,
  ltp:101,quote_time:NOW,quote_age_s:3,day_change_pct:1.23,score:84,families:FAMS,groups:[{credit_group:'m1_momentum',label:'G1 Momentum',families:[FAMS[0]],credits:1},{credit_group:'m5_volume_breakout',label:'G2 Breakout/Volume',families:[FAMS[1]],credits:1}],
  first_discovered_at:T0,first_qualified_at:T0,last_alert_at:T0,alert_count:1,reference_price:100,entry_price:100,entry_time:T0,entry_session:S,quantity:10,
  entry_range_low:p.entry_range_low,entry_range_high:p.entry_range_high,initial_stop:p.initial_stop,stop:p.trailing_stop,target1:p.target1,target2:p.target2,mfe_pct:p.mfe_pct,mae_pct:p.mae_pct,pl:10,warnings:[],...extra};}}
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
const metric=(els,k)=>{const m=els['card-snap'].innerHTML.match(new RegExp('<div class="rk">'+k.replace(/[()/]/g,'\\$&')+'</div><div class="rv"[^>]*>([^<]*)</div>'));return m&&m[1];};
const labels=els=>[...els['card-snap'].innerHTML.matchAll(/<div class="rk">([^<]*)<\/div>/g)].map(m=>m[1]);
const micro=h=>(h.match(/<span class="opp-micro"[^>]*>(.*?)<\/span><span class="opp-sub">/)||[])[1];
const SHARED=['First discovery','Latest confluence','Fixed call','Entry zone','Initial SL','Trail SL','Target 1','Target 2','MFE','MAE','Signal state','Pending exit','Exit reason','Re-entry of','Entry','Simulated quantity','Entry value','Mark time'];

for(const side of ['long','short']){
 // ---- Main ----
 const A=harness();A.ctx.__c=mainCall(side);A.ctx.__p=mainPaper(A.ctx.__c);
 A.run(`report={session_date:'${S}',rules_version:'v20'};healthy=true;calls=[__c];simulationRecords=[__p];selected=__c;renderRadar();renderCard();`);
 // ---- Core (same stock/plan/lifecycle) ----
 const B=harness();B.ctx.__v=coreView(side);
 B.run(`report={session_date:'${S}',rules_version:'v20'};healthy=true;calls=[];gemsView=__v;const m=GemsRadar.ledger(gemsView,report.session_date);simulationRecords=m.records;radarSource='gems';selectGem('core-PARITY-${side}');`);
 const ra=A.els['radar-list'].innerHTML,rb=B.els['radar-list'].innerHTML;
 // left: same micro line (LTP · discovery · day change), same badge, same score, same family chips
 ok(micro(ra)&&micro(ra)===micro(rb),side+': radar micro line identical (LTP/discovery/day change)');
 ok(/LTP ₹101/.test(rb)&&/\+1\.23%/.test(rb),side+': Core row has LTP and day change');
 ok(/lc-badge lc-green[^>]*>ACTIVE/.test(ra)&&/lc-badge lc-green[^>]*>ACTIVE/.test(rb),side+': both rows green ACTIVE');
 ok(/opp-score">84</.test(ra)&&/opp-score">84</.test(rb),side+': same score place');
 for(const f of ['EM','VB'])ok(ra.includes('>'+f+'</span>')&&rb.includes('>'+f+'</span>'),side+': family chip '+f+' on both');
 for(const g of ['+MO','+BV'])ok(ra.includes('>'+g+'</span>')&&rb.includes('>'+g+'</span>'),side+': scanner-group chip '+g+' on Main and Core rows');
 {const ga=A.els['layer-evidence'].innerHTML,gb=B.els['layer-evidence'].innerHTML,items=h=>[...h.matchAll(/<div class="conf-item">.*?<\/div>/g)].map(m=>m[0]).join('');
  ok(/Contributing scanner groups/.test(ga)&&/Contributing scanner groups/.test(gb)&&/>\+MO<\/span>/.test(ga)&&/>\+BV<\/span>/.test(ga),side+': Main and Core cards both list contributing scanner groups');
  ok(items(ga)&&items(ga)===items(gb),side+': the group lists on the Main and Core cards are identical');}
 ok(!/✓ ?G1|G1 Momentum|passed/.test(A.els['layer-evidence'].innerHTML+B.els['layer-evidence'].innerHTML),side+': no card claims a pass or shows opaque G1');
 ok(rb.includes('>+MO</span>')&&rb.includes('>+BV</span>'),side+': Core adds evidence-group chips (meaningful codes) without replacing common fields');
 ok(!rb.includes('>G1</span>')&&rb.includes('Momentum (1-min)'),side+': group chip carries its full name in the tooltip, not the opaque G1');
 // centre: same labels; same values for shared fields; ACTIVE stage (never WATCH) on both
 const la=labels(A.els),lb=labels(B.els);
 for(const k of SHARED)ok(la.includes(k)&&lb.includes(k),side+': centre field present on both: '+k);
 for(const k of ['Fixed call','Entry zone','Initial SL','Trail SL','Target 1','Target 2','MFE','MAE','Signal state','Simulated quantity','Entry value'])
  assert.equal(metric(B.els,k),metric(A.els,k),side+': same value '+k),n++;
 for(const E of [A,B]){const lc=E.els['card-lc'].innerHTML;ok(/aria-label="ACTIVE · current"/.test(lc)&&!/WATCH · current/.test(lc),side+': stage ACTIVE, not WATCH');}
 ok(A.els['card-state'].innerHTML===B.els['card-state'].innerHTML,side+': same centre badge');
 const pa=Object.values(A.els).find(e=>String(e.textContent).startsWith('AUTO PAPER')),pb=Object.values(B.els).find(e=>String(e.textContent).startsWith('AUTO PAPER'));
 ok(pa&&pb&&pa.textContent===pb.textContent&&pa.textContent==='AUTO PAPER · '+side.toUpperCase()+' · ACTIVE',side+': same auto-paper pill');
 ok(pa.style.cssText===pb.style.cssText&&/#00e090/.test(pb.style.cssText),side+': same green pill colour');
}
// ---- EXIT_PENDING: amber everywhere, explicit stage, reason shown ----
{const B=harness();B.ctx.__v=coreView('long','EXIT_PENDING',{exit_pending_reason:'TRAIL STOP touched',exit_pending_since:NOW});
 B.run(`report={session_date:'${S}',rules_version:'v20'};healthy=true;calls=[];gemsView=__v;simulationRecords=GemsRadar.ledger(gemsView,report.session_date).records;radarSource='gems';selectGem('core-PARITY-long');`);
 ok(/lc-amber[^>]*>EXIT PENDING/.test(B.els['radar-list'].innerHTML),'pending: radar amber EXIT PENDING');
 ok(/lc-amber[^>]*>EXIT PENDING/.test(B.els['card-state'].innerHTML),'pending: centre amber');
 ok(/aria-label="EXIT PENDING · current"/.test(B.els['card-lc'].innerHTML)&&/lc-pending/.test(B.els['card-lc'].innerHTML),'pending: stage says EXIT PENDING, not EXITED');
 ok(metric(B.els,'Pending exit')==='TRAIL STOP touched','pending: reason shown');
 ok(metric(B.els,'Exit reason')==='Open','pending: not a closed exit');}
// ---- explained gaps: not-used vs not-recorded; values never borrowed ----
{const B=harness();B.ctx.__v=coreView('long','ACTIVE',{target2:undefined,not_used:['target2'],mfe_pct:undefined});
 B.run(`report={session_date:'${S}',rules_version:'v20'};healthy=true;calls=[];gemsView=__v;simulationRecords=GemsRadar.ledger(gemsView,report.session_date).records;radarSource='gems';selectGem('core-PARITY-long');`);
 ok(metric(B.els,'Target 2')==='Not used by this policy','policy-unused field says so');
 ok(metric(B.els,'MFE')==='Not recorded','absent field says not recorded');}
// ---- multi-day carry: original entry date survives selection and a refresh through load() ----
{const B=harness();const v=coreView('long','PROTECTION',{entry_session:'2026-11-12',entry_time:'2026-11-12T08:40:00+00:00',profit_protection_reached:true});
 const routes={'/api/report':{session_date:S,rules_version:'v20',captured_at_utc:new Date().toISOString(),session_valid:true},'/api/status':{feed_state:'FIXTURE'},'/api/history':{history:[]},'/api/gems':v};
 B.ctx.fetch=async u=>{const k=Object.keys(routes).find(r=>String(u).startsWith(r));return k?{ok:true,json:async()=>JSON.parse(JSON.stringify(routes[k]))}:u.startsWith('/api/positions/sync')?{ok:true,json:async()=>({positions:[],simulations:[],summaries:[]})}:{ok:false,json:async()=>({})};};
 B.ctx.renderPositions=()=>{};
 (async()=>{
  await B.run(`load()`);if(!B.run('gemsView'))throw Error('load failed: '+B.els['trade-message'].textContent+' / '+B.els['feed-health'].textContent);B.run(`radarSource='gems';selectGem('core-PARITY-long');`);
  const before=B.run('selected.key');await B.run(`load()`);
  ok(B.run('selected.key')===before,'selection preserved across refresh');
  ok(B.run('selected.session_date')==='2026-11-12','carried entry session kept on the card');
  const rec=B.run(`simulationRecords.find(r=>r.id==='gem:core-PARITY-long')`);
  const sum=B.run(`simulationSummaries.find(x=>x.strategy==='core_diamond_v1')`);
  ok(sum&&B.ctx.PaperLedger.inLedger(rec,sum),'Core record belongs to the Core tab (right panel lists it)');
  ok(rec.ruleset_hash==='core-cfg-test'&&sum.config_hash==='core-cfg-test','record keeps its own config hash');
  ok(rec&&rec.multi_day===true&&rec.session_date===S&&rec.entry_session==='2026-11-12','ledger: valued today, entered 12 Nov');
  ok(/carried from 2026-11-12/.test(metric(B.els,'Entry')||''),'centre shows carried entry date');
  ok(/aria-label="PROTECTION · current"/.test(B.els['card-lc'].innerHTML),'protection stage');
  console.log('card parity: '+n+' checks passed');
 })().catch(e=>{console.error(e);process.exitCode=1;});
}
