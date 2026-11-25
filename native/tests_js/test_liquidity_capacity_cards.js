// LIQCAP_V1_RESEARCH on every Native card location, through the REAL dashboard_v4.js render paths (display only):
// Main radar, Core radar, centre execution box, Core/auto-paper position cards, manual position cards.
// Recorded quantity, modelled ceiling and child slice stay separate; nothing is mutated; missing -> UNKNOWN.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const W=path.join(__dirname,'..','web')+'/';
// round-2 F2: fixture estimates are stamped 10:30 IST, so the test clock is pinned to 10:31 IST (the estimate's own
// as_of now decides CURRENT; receipt time no longer hides an old timestamp)
const _PIN=Date.parse('2026-11-18T10:31:00+05:30');Date.now=()=>_PIN;
let checks=0;const ok=(c,m)=>{assert.ok(c,m);checks++;};
function harness(){
 const els={};const mk=id=>({id,innerHTML:'',textContent:'',title:'',className:'',disabled:false,style:{cssText:''},dataset:{},classList:{add(){},toggle(){},remove(){}},after(n){els[n.id||'x']=n;},addEventListener(){},appendChild(){},insertAdjacentElement(){},querySelector:()=>null,querySelectorAll:()=>[],setAttribute(){},removeAttribute(){},scrollIntoView(){},onclick:null,get parentElement(){return mk('parent');},closest:()=>null,matches:()=>false,remove(){},prepend(){},append(){},before(){}});
 const get=id=>(els[id]=els[id]||mk(id));
 const urls=[];
 const document={getElementById:get,querySelector:s=>get('qs:'+s),querySelectorAll:()=>[],createElement:()=>mk('created'+Math.random()),addEventListener(){},body:mk('body'),head:{appendChild(){}}};
 delete require.cache[require.resolve(W+'liquidity_capacity.js')];
 const LiqCap=require(W+'liquidity_capacity.js');
 const ctx={document,window:{},console,localStorage:{getItem:()=>null,setItem(){}},fetch:async(u)=>{urls.push(u);return {ok:false,json:async()=>({})};},setInterval(){},setTimeout(){},clearTimeout(){},Date,JSON,Math,Number,String,Object,Array,Map,Set,Promise,Intl,isFinite,parseFloat,
  SessionStatus:{sessionState:()=>({live:true,state:'LIVE',tone:'up'})},LifecycleState:require(W+'lifecycle_state.js'),PaperLedger:require(W+'paper_ledger.js'),GemsRadar:require(W+'gems_radar.js'),
  ArmTiles:require(W+'arm_tiles.js'),LiqCap,
  CardVisuals:{...require(W+'card_visuals.js'),describe:()=>({state:'active'})},TradingMeaning:{filterCalls:x=>x,remark:()=>({text:'',tone:'neutral'}),summary:()=>[]},
  PositionModel:require(W+'dashboard_positions.js'),PnlTiles:require(W+'pnl_tiles.js'),
  AlertFirstView:{evaluate:()=>({status:'',entryConfirmed:true,passed:3,warnings:[]})}};
 ctx.window=ctx;vm.createContext(ctx);
 try{vm.runInContext(fs.readFileSync(W+'dashboard_v4.js','utf8'),ctx);}catch(e){if(process.env.DBG)console.error('TOP',e.stack.split('\n').slice(0,3).join(' | '));}
 LiqCap.configure({fetch:(u,o)=>ctx.fetch(u,o)});   // never the real network (no live app is ever contacted)
 return {ctx,els,urls,LiqCap,run:c=>vm.runInContext(c,ctx)};
}
const S='2026-11-18',T0='2026-11-18T04:10:00+00:00',NOW='2026-11-18T05:00:00+00:00';
const FAMS=['EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'];
const H1=(q,o={})=>({status:'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL',liquidity_ceiling:q,child_ceiling:null,remaining_ceiling:null,binding:['entry_window','exit_window'],...o});
const ROW=(sym,i,d)=>({symbol:sym,lot_size:1,as_of:'2026-11-18T10:30:00+05:30',stale:false,horizons:{intraday:H1(i),delivery:H1(d)},inputs:{intraday_5m:{valid_5m_bars:30},daily:{daily_sessions:20}},
 native_refs:[{app:'native',rule:'MAIN',side:'long',kind:'call'},{app:'native',rule:'SHADOW',side:'long',kind:'call'}]});
const ROWS={PARITY:ROW('PARITY',1041,6247),CORECO:ROW('CORECO',300,1800),MANUAL:ROW('MANUAL',50,300)};
const fetchRows=async u=>({ok:true,json:async()=>{const syms=decodeURIComponent(u.split('symbols=')[1]).split(',');const rows={},na={};for(const s of syms)if(ROWS[s])rows[s]=ROWS[s];else na[s]='not in the Native universe: no volume history held';return {policy:{id:'LIQCAP_V1_RESEARCH'},rows,not_available:na};}});
function mainCall(sym,o={}){return {key:JSON.stringify([S,'v20','long',sym]),symbol:sym,side:'long',session_date:S,rules_version:'v20',strategy:'native_v1',tier:'DIAMOND',candidate_kind:'CALL',
 lifecycle_status:'ACTIVE',ltp:101,ltp_time:NOW,score:84,families:FAMS,first_discovery:T0,latest_confluence:T0,entry_ltp:100,entry_time:T0,initial_stop:98.8,trailing_stop:99.2,target1:102,target2:104,...o};}
function coreView(){return {connected:true,fresh:{long:[],short:[]},history:[],unknown:[],protection:[],accounts:[],engine:{},
 active:[{lifecycle_id:'core-CORECO-long',symbol:'CORECO',side:'long',strategy:'core_diamond_v1',version:'core-v1',config_hash:'c',state:'ACTIVE',account:'h:score:delivery_long',arm:'delivery_long',method:'score',
  ltp:101,quote_time:NOW,quote_age_s:3,score:84,families:FAMS,first_qualified_at:T0,entry_price:100,entry_time:T0,entry_session:S,quantity:100,quantity_basis:'Fallback 100 simulated shares',initial_stop:98.8,stop:99.2,warnings:[],
  capacity:{status:'ESTIMATE',quantity:201,notional:20100,binding:'entry/exit 5m liquidity (5% of avg completed 5m volume)',label:'MODELLED LIQUIDITY CAPACITY'}}]};}

(async()=>{
const H=harness();
await H.LiqCap.refresh(['PARITY','CORECO','MANUAL','OUTSIDE'],{fetch:fetchRows});
H.ctx.__c=[mainCall('PARITY'),mainCall('OUTSIDE'),mainCall('NOHZ',{strategy:'mystery'})];H.ctx.__v=coreView();
H.ctx.__srv=[{id:'m1',symbol:'MANUAL',side:'long',quantity:7,entry_price:50,source:'Portfolio capture',session_date:S}];
H.run(`report={session_date:${JSON.stringify(S)},rules_version:"v20"};healthy=true;calls=__c;gemsView=__v;serverPositions=__srv;radarSource='main';
 {const m=GemsRadar.ledger(gemsView,report.session_date);simulationRecords=m.records;simulationSummaries=m.summary?[m.summary]:[];}
 selected=calls[0];renderRadar();renderCard();renderPositions();`);
const rowOf=(html,sym)=>html.split('<button class="opp-row').find(p=>p.includes(sym+'<'))||'';
const R=H.els['radar-list'].innerHTML;
ok(/class="liq-badge liq-ok"[^>]*>LIQ proxy ≤1,041 sh</.test(rowOf(R,'PARITY')),'Main radar row: intraday ceiling badge');
ok(/liq-badge liq-unk[^>]*>LIQ proxy UNKNOWN</.test(rowOf(R,'OUTSIDE')),'Main radar row outside the universe: UNKNOWN, never 100');
ok(/LIQ proxy · HORIZON \? UNKNOWN|LIQ proxy · HORIZON \?/.test(rowOf(R,'NOHZ')),'unknown horizon on the radar: HORIZON ?, not intraday');
const C=H.els['liq-capacity'].innerHTML;
ok(/Recorded quantity<\/span><span>none \(no paper fill recorded\)/.test(C),'centre card, unfilled call: no quantity invented');
ok(/Ceiling · intraday · 5-min window<\/span><span>1,041 shares/.test(C)&&/Maximum child slice<\/span><span>UNKNOWN/.test(C),'centre card: ceiling and child slice kept apart');
ok(/other app cards not visible here/.test(C)&&/shared by 2 cards/.test(C),'centre card: shared budget across Native rules, Chartink not claimed');
H.run(`radarSource='gems';renderRadar();`);
ok(/LIQ proxy ≤1,800 sh/.test(rowOf(H.els['radar-list'].innerHTML,'CORECO')),'Core radar row: multi-day (30-min) ceiling from its own arm');
const P=H.els['positions'].innerHTML;
ok(/Recorded quantity<\/span><span>100 shares \(unchanged; Fallback 100 simulated shares\)/.test(P),'Core paper card: recorded benchmark unchanged');
ok(/Ceiling · multi-day · 30-min window<\/span><span>1,800 shares/.test(P),'Core paper card: LIQ ceiling for its horizon');
ok(/Entry-snapshot capacity · CAPACITY_V1 \(older 5% policy; not the LIQ ceiling; not a fill\): 201 sh/.test(P),'older CAPACITY_V1 line relabelled, kept separate');
ok(/Recorded quantity<\/span><span>7 shares/.test(P)&&/Ceiling · HORIZON|Horizon<\/span><span>UNKNOWN/.test(P),'manual position card: actual holding shown; unknown horizon not defaulted');
ok(H.run('simulationRecords[0].quantity')===100&&H.run('serverPositions[0].quantity')===7&&H.ctx.__v.active[0].quantity===100,'records never mutated');
// refresh wiring: LQR asks the service for every symbol on screen, once per 30 s unless the set changes
H.ctx.fetch=async u=>{H.urls.push(u);return fetchRows(u);};
H.run('LQR(true)');await new Promise(r=>setImmediate(r));
const asked=decodeURIComponent((H.urls.find(u=>/\/api\/capacity/.test(u))||'').split('symbols=')[1]||'').split(',');
ok(['CORECO','MANUAL','NOHZ','OUTSIDE','PARITY'].every(s=>asked.includes(s)),'LQR requests Main, Core and manual symbols together');
const n0=H.urls.length;H.run('LQR()');ok(H.urls.length===n0,'unchanged symbol set inside 30 s: no extra request');
// Astra R3 through the dashboard's own LQK wrapper: MAST records from the real MastTab adapter keep their holding
{const MT=require(W+'mast_weekly_tab.js');
 const V={strategy:'MAST_WEEKLY_ONLY_V1',config_hash:'h',rule:{short:'... -> SAME-SESSION short: first valid quote, squared off at 15:20 that day'},entries:{long:[],short:[]},
  ledger:{positions:[{id:1,symbol:'PARITY',side:'short',state:'OPEN',quantity:10,entry_price:5,holding:'INTRADAY_SAME_SESSION'},{id:2,symbol:'PARITY',side:'long',state:'OPEN',quantity:10,entry_price:5,holding:'MULTI_DAY_WEEKLY'},{id:3,symbol:'PARITY',side:'short',state:'EXITED',quantity:10,entry_price:5}]}};
 H.ctx.__m=MT.merge(V,'2026-11-18').records;
 ok(/Ceiling · intraday · 5-min window<\/span><span>1,041 shares/.test(H.run('LQK(__m[0],{})')),'dashboard MAST same-session short card: 5-min window');
 ok(/Ceiling · multi-day · 30-min window<\/span><span>6,247 shares/.test(H.run('LQK(__m[1],{})')),'dashboard MAST weekly long card: 30-min window');
 ok(/holding not verified/.test(H.run('LQB(__m[2])')),'dashboard MAST short without its own holding: UNKNOWN');}
console.log('liquidity capacity on Native cards: '+checks+' checks OK');
})().catch(e=>{console.error(e);process.exit(1);});
