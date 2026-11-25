// Astra 17 Nov review, A1 + A2, through the REAL dashboard render paths (display only).
// A1: report.groups_error must be visible (radar + card), never a pass, the call still listed; recovery clears it.
// A2: an opened Chip key stays open across changed-price refreshes, repeated refreshes and selection changes,
//     per radar source (Main / Core) when switching sources.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const W=path.join(__dirname,'..','web')+'/';
let checks=0;const ok=(c,m)=>{assert.ok(c,m);checks++;};
function harness(){
 const els={};const mk=id=>({id,innerHTML:'',textContent:'',title:'',className:'',disabled:false,style:{cssText:''},dataset:{},classList:{add(){},toggle(){},remove(){}},after(n){els[n.id||'x']=n;},addEventListener(){},appendChild(){},insertAdjacentElement(){},querySelector:()=>null,scrollIntoView(){},setAttribute(){},onclick:null,get parentElement(){return mk('parent');},closest:()=>null,matches:()=>false,remove(){},prepend(){},append(){},before(){}});
 // radar-list behaves like the DOM for the one thing under test: setting innerHTML creates a NEW <details> node
 // whose open state comes only from the markup.
 const radar=mk('radar-list');let html='',key=null;
 Object.defineProperty(radar,'innerHTML',{get:()=>html,set:h=>{html=h;key=/<details class="chip-key"/.test(h)?{open:/<details class="chip-key" open/.test(h)}:null;}});
 radar.querySelector=s=>s==='details.chip-key'?key:null;els['radar-list']=radar;
 const get=id=>(els[id]=els[id]||mk(id));
 const document={getElementById:get,querySelector:s=>get('qs:'+s),querySelectorAll:()=>[],createElement:()=>mk('created'+Math.random()),addEventListener(){},body:mk('body')};
 const ctx={document,window:{},console,localStorage:{getItem:()=>null,setItem(){}},fetch:async()=>({ok:false,json:async()=>({})}),setInterval(){},setTimeout(){},clearTimeout(){},Date,JSON,Math,Number,String,Object,Array,Map,Set,Promise,Intl,isFinite,parseFloat,
  SessionStatus:{sessionState:()=>({live:true,state:'LIVE',tone:'up'})},LifecycleState:require(W+'lifecycle_state.js'),PaperLedger:require(W+'paper_ledger.js'),GemsRadar:require(W+'gems_radar.js'),
  CardVisuals:{...require(W+'card_visuals.js'),describe:()=>({state:'active'})},TradingMeaning:{filterCalls:x=>x,remark:()=>({text:'',tone:'neutral'}),summary:()=>[]},
  PositionModel:{number:v=>{const n=Number(v);return v===null||v===undefined||v===''||!Number.isFinite(n)?null:n;},profit:()=>null,returnPct:()=>null,sinceCall:()=>null,order:x=>x,mark:x=>x,bookedPct:()=>null},
  AlertFirstView:{evaluate:()=>({status:'',entryConfirmed:true,passed:3,warnings:[]})}};
 ctx.window=ctx;vm.createContext(ctx);
 try{vm.runInContext(fs.readFileSync(W+'dashboard_v4.js','utf8'),ctx);}catch(e){if(process.env.DBG)console.error('TOP',e.stack.split('\n').slice(0,3).join(' | '));}
 return {ctx,els,radar,key:()=>radar.querySelector('details.chip-key'),run:c=>vm.runInContext(c,ctx)};
}
const S='2026-11-13',T0='2026-11-13T04:10:00+00:00',NOW='2026-11-13T05:00:00+00:00';
const FAMS=['EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'];
const GROUPS=[{credit_group:'m1_momentum',label:'G1 Momentum',families:[FAMS[0]],credits:1},{credit_group:'m5_volume_breakout',label:'G2 Breakout/Volume',families:[FAMS[1]],credits:1}];
function mainCall(sym,ltp,groups=true){const c={key:JSON.stringify([S,'v20','long',sym]),symbol:sym,side:'long',session_date:S,rules_version:'v20',tier:'DIAMOND',candidate_kind:'CALL',
 lifecycle_status:'ACTIVE',ltp,ltp_time:NOW,percent_change:1.23,score:84,families:FAMS,first_discovery:T0,latest_confluence:T0,entry_ltp:100,entry_time:T0,
 entry_range_low:99.8,entry_range_high:100.2,initial_stop:98.8,trailing_stop:99.2,target1:102,target2:104};if(groups)c.groups=GROUPS;return c;}
function coreView(ltp){return {connected:true,fresh:{long:[],short:[]},history:[],unknown:[],protection:[],active:[{lifecycle_id:'core-PARITY-long',symbol:'PARITY',side:'long',strategy:'core_diamond_v1',version:'core-diamond-v1-TEST',config_hash:'core-cfg-test',state:'ACTIVE',
 ltp,quote_time:NOW,quote_age_s:3,day_change_pct:1.23,score:84,families:FAMS,groups:GROUPS,first_discovered_at:T0,first_qualified_at:T0,last_alert_at:T0,alert_count:1,reference_price:100,entry_price:100,entry_time:T0,entry_session:S,quantity:10,
 entry_range_low:99.8,entry_range_high:100.2,initial_stop:98.8,stop:99.2,target1:102,target2:104,mfe_pct:1.4,mae_pct:-0.6,pl:10,warnings:[]}]};}
const setMain=(H,ltp,extra='')=>{H.ctx.__c=[mainCall('PARITY',ltp),mainCall('OTHER',50)];H.run(`report={session_date:${JSON.stringify(S)},rules_version:"v20"${extra}};healthy=true;calls=__c;radarSource='main';renderRadar();`);};
const setCore=(H,ltp)=>{H.ctx.__v=coreView(ltp);H.run(`gemsView=__v;radarSource='gems';renderRadar();`);};

// ---------- A2: Chip key open state ----------
{const H=harness();
 setMain(H,100);ok(H.key(),'Main radar renders the Chip key');ok(!H.key().open,'closed by default');
 H.key().open=true;                                       // user opens it
 const before=H.radar.innerHTML;setMain(H,101);
 ok(H.radar.innerHTML!==before,'changed price really re-renders the list');ok(H.key().open,'Main key stays open after a changed-price refresh');
 setMain(H,102);setMain(H,103);ok(H.key().open,'stays open across repeated refreshes');
 H.run(`selected=calls[1];renderRadar();`);ok(H.key().open,'stays open after a selection change');
 setCore(H,100);ok(H.key(),'Core radar renders the Chip key');ok(!H.key().open,'Core key has its own state (closed) after switching source');
 H.key().open=true;setCore(H,101);ok(H.key().open,'Core key stays open after a changed-price refresh');
 setMain(H,104);ok(H.key().open,'switching back to Main restores Main\'s open state');
 H.key().open=false;setMain(H,105);ok(!H.key().open,'a key the user closed stays closed');
 setCore(H,102);ok(H.key().open,'Core state kept independently');}

// ---------- A1: groups_error visible, never a pass; recovery ----------
{const H=harness();
 H.ctx.__c=[mainCall('PARITY',101,false)];
 H.run(`report={session_date:${JSON.stringify(S)},rules_version:"v20",groups_error:"ValueError"};healthy=true;calls=__c;selected=__c[0];radarSource='main';renderRadar();renderCard();`);
 const radar=H.radar.innerHTML,rows=radar.replace(/<details class="chip-key"[\s\S]*?<\/details>/,''),card=H.els['layer-evidence']?.innerHTML||'';
 ok(/Scanner groups unavailable \(ValueError\)/.test(radar),'radar shows the group-mapping failure');
 ok(/PARITY/.test(radar),'the call is still listed');
 ok(!/grp-chip|\+MO|\+BV/.test(rows),'no group credit chips are shown or implied');
 ok(/Contributing scanner groups unavailable/.test(card)&&/ValueError/.test(card),'card shows the group-mapping failure');
 ok(!/passed|✓/.test(card.match(/groups-unavailable[\s\S]*$/)[0]),'no pass wording in the failure notice');
 const sel=H.run('selected.key');
 H.ctx.__c=[mainCall('PARITY',102,true)];
 H.run(`report={session_date:${JSON.stringify(S)},rules_version:"v20"};calls=__c;renderRadar();renderCard();`);
 ok(!/unavailable/.test(H.radar.innerHTML),'recovery: the warning disappears from the radar');
 ok(/grp-chip/.test(H.radar.innerHTML.replace(/<details class="chip-key"[\s\S]*?<\/details>/,'')),'recovery: group chips return');
 ok(!/groups unavailable/i.test(H.els['layer-evidence']?.innerHTML||''),'recovery: the card warning disappears');
 ok(H.run('selected.key')===sel,'selection retained through failure and recovery');}

// ---------- A1: no error, no groups -> unchanged earlier-version text ----------
{const H=harness();H.ctx.__c=[mainCall('PARITY',101,false)];
 H.run(`report={session_date:${JSON.stringify(S)},rules_version:"v20"};healthy=true;calls=__c;selected=__c[0];renderRadar();renderCard();`);
 ok(!/unavailable/.test(H.radar.innerHTML+(H.els['layer-evidence']?.innerHTML||'')),'no warning when the server reported no error');}

console.log(`chip fixes (A1 groups_error visible, A2 chip key state): ${checks} checks OK`);
