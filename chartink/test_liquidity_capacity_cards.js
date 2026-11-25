// LIQCAP_V1_RESEARCH on every Chartink card location, through the REAL dashboard_v4.js render paths (display only):
// radar rows (strict Main + shadow/challenger versions), centre execution box, paper cards, manual position cards.
// The ceiling comes from the SAME Native service; Chartink's own cards are counted against ONE shared ceiling.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
// round-2 F2: fixture estimates are stamped 10:30 IST, so the test clock is pinned to 10:31 IST (the estimate's own
// as_of now decides CURRENT; receipt time no longer hides an old timestamp)
const _PIN=Date.parse('2026-11-18T10:31:00+05:30');Date.now=()=>_PIN;
let checks=0;const ok=(c,m)=>{assert.ok(c,m);checks++;};
const S='2026-11-18',M='personal-alert-first-v20.0-2026-10-16-diamond-strict',C1='personal-alert-first-v20.1-C1-2026-10-23-trend-exit',NOPOL='legacy-version-without-policy';
const POLICY={[M]:{time_exit_ist:'15:20',source:'rules.json'},[C1]:{time_exit_ist:'15:20',source:'rules_active_shadows/rules_c1_trend_exit.json'}};
function harness(){
 const els={};const mk=id=>({id,innerHTML:'',textContent:'',title:'',className:'',value:'',disabled:false,style:{cssText:''},dataset:{},classList:{add(){},toggle(){},remove(){}},after(n){els[n.id||'x']=n;},addEventListener(){},appendChild(){},insertAdjacentElement(){},querySelector:()=>null,querySelectorAll:()=>[],scrollIntoView(){},setAttribute(){},onclick:null,get parentElement(){return mk('parent');},closest:()=>null,matches:()=>false,remove(){},prepend(){},append(){},before(){}});
 const get=id=>(els[id]=els[id]||mk(id));
 const document={getElementById:get,querySelector:s=>get('qs:'+s),querySelectorAll:()=>[],createElement:()=>mk('created'+Math.random()),addEventListener(){},body:mk('body'),head:{appendChild(){}}};
 delete require.cache[require.resolve('./liquidity_capacity.js')];const LiqCap=require('./liquidity_capacity.js');
 const urls=[];
 const ctx={document,window:{},console,localStorage:{getItem:()=>null,setItem(){}},fetch:async u=>{urls.push(u);return {ok:false,json:async()=>({})};},setInterval(){},setTimeout(){},clearTimeout(){},Date,JSON,Math,Number,String,Object,Array,Map,Set,Promise,Intl,isFinite,parseFloat,
  SessionStatus:require('./session_status.js'),PaperLedger:require('./paper_ledger.js'),PnlTiles:require('./pnl_tiles.js'),PositionModel:require('./dashboard_positions.js'),
  LifecycleState:require('./lifecycle_state.js'),ArmTiles:require('./arm_tiles.js'),ChartinkHorizon:require('./chartink_horizon.js'),LiqCap,
  CardVisuals:{...require('./card_visuals.js'),describe:()=>({state:'active'})},TradingMeaning:{filterCalls:x=>x,remark:()=>({text:'',tone:'neutral'}),summary:()=>[]},
  AlertFirstView:{evaluate:()=>({status:'',entryConfirmed:true,passed:3,warnings:[]})}};
 ctx.window=ctx;vm.createContext(ctx);
 try{vm.runInContext(fs.readFileSync(__dirname+'/dashboard_v4.js','utf8'),ctx);}catch(e){if(process.env.DBG)console.error('TOP',e.message);}
 LiqCap.configure({fetch:(u,o)=>ctx.fetch(u,o)});   // never the real network
 return {ctx,els,urls,LiqCap,run:c=>vm.runInContext(c,ctx)};
}
const H1=(q)=>({status:'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL',liquidity_ceiling:q,child_ceiling:null,remaining_ceiling:null,binding:['entry_window','exit_window']});
const ROW=(sym,i,d)=>({symbol:sym,lot_size:1,as_of:'2026-11-18T10:30:00+05:30',stale:false,horizons:{intraday:H1(i),delivery:H1(d)},inputs:{intraday_5m:{valid_5m_bars:30},daily:{daily_sessions:20}},
 native_refs:[{app:'native',rule:'MAIN',side:'long',kind:'call'}]});
const ROWS={DELTAMAGNT:ROW('DELTAMAGNT',812,4872),SHORTCO:ROW('SHORTCO',90,540)};
const fetchRows=async u=>({ok:true,json:async()=>{const syms=decodeURIComponent(u.split('symbols=')[1]).split(',');const rows={},na={};for(const s of syms)if(ROWS[s])rows[s]=ROWS[s];else na[s]='not in the Native universe: no volume history held';return {policy:{id:'LIQCAP_V1_RESEARCH'},rows,not_available:na};}});
const call=(sym,side,v,o={})=>({key:JSON.stringify([S,v,side,sym]),symbol:sym,side,session_date:S,rules_version:v,tier:'DIAMOND',candidate_kind:'CALL',lifecycle_status:'ACTIVE',ltp:54.4,entry_ltp:54,first_discovery:S+'T09:30:00+05:30',families:['BREAKOUT DETECTOR'],technical:{'daily buy avg qty':49.31},...o});
const rec=(sym,side,v,o={})=>({id:JSON.stringify([S,v,side,sym]),symbol:sym,side,session_date:S,rules_version:v,entry_price:54,entry_time:S+'T04:00:00+00:00',quantity:49.31,quantity_basis:'CAPTURED DAILY BUY AVERAGE (average buyer-initiated trade size; fractional = simulation reference, not a fill)',paper_state:'OPEN',ltp:54.4,open_pnl:1,...o});
(async()=>{
const H=harness();
H.ctx.__calls=[call('DELTAMAGNT','long',M),call('DELTAMAGNT','long',C1),call('SHORTCO','short',M),call('NOTNATIVE','long',M),call('NOPOLCO','long',NOPOL)];
H.ctx.__recs=[rec('DELTAMAGNT','long',M),rec('DELTAMAGNT','long',C1,{return_frozen:true,paper_state:'EXITED',exit_price:55,booked_pct:1.85,exit_time:S+'T05:00:00+00:00'})];
H.ctx.__srv=[{id:'man1',symbol:'SHORTCO',side:'short',quantity:12,entry_price:90,source:'Manual',session_date:S}];
H.ctx.fetch=async u=>{H.urls.push(u);return fetchRows(u);};
H.run(`report={session_date:${JSON.stringify(S)},rules_version:${JSON.stringify(M)},portfolio_summary:{},horizon_policy:${JSON.stringify(POLICY)}};healthy=true;lastSession={state:'LIVE',live:true};
 calls=__calls;simulationRecords=__recs;simulationSummaries=[];serverPositions=__srv;selected=calls[0];LQR(true);`);
await new Promise(r=>setTimeout(r,20));
const asked=decodeURIComponent((H.urls.find(u=>/\/api\/capacity/.test(u))||'').split('symbols=')[1]||'').split(',');
ok(['DELTAMAGNT','NOPOLCO','NOTNATIVE','SHORTCO'].every(s=>asked.includes(s)),'Chartink asks the shared Native service for every symbol on screen');
ok(/^http:\/\/127\.0\.0\.1:8788\/api\/capacity/.test(H.urls.find(u=>/\/api\/capacity/.test(u))),'same Native endpoint as the chart (port 8788)');
H.run(`renderRadar();renderCard();renderPositions();`);
const rows=H.els['radar-list'].innerHTML.split('<button class="opp-row');const rowsOf=s=>rows.filter(p=>p.includes('>'+s+'<')||p.includes(' '+s+'<'));
ok(rowsOf('DELTAMAGNT').length>=1&&rowsOf('DELTAMAGNT').every(r=>/LIQ proxy ≤812 sh/.test(r)),'Main and C1 radar rows show the SAME intraday ceiling');
ok(/LIQ proxy ≤90 sh/.test(rowsOf('SHORTCO')[0]||''),'same-day short: 5-min ceiling');
ok(/LIQ proxy UNKNOWN/.test(rowsOf('NOTNATIVE')[0]||''),'symbol outside the Native universe: UNKNOWN');
ok(/HORIZON \?/.test((rowsOf('NOPOLCO')[0]||'').split('liq-badge')[1]||''),'no recorded horizon policy: LIQ HORIZON ?, not intraday');
const C=H.els['liq-capacity'].innerHTML;
ok(/Recorded quantity<\/span><span>49\.31 simulation-reference shares \(unchanged/.test(C),'centre card: 49.31 recorded benchmark kept as is, not floored');
ok(/Ceiling · intraday · 5-min window<\/span><span>812 shares/.test(C)&&/Maximum child slice<\/span><span>UNKNOWN/.test(C),'centre card: whole-share ceiling and child slice separate');
ok(/shared by 4 cards/.test(C)&&/native MAIN/.test(C)&&/chartink personal-alert-first-v20\.1-C1/.test(C)&&/never added up/.test(C),'both apps\' cards counted against ONE ceiling, never summed');
const P=H.els['positions'].innerHTML;
ok((P.match(/Ceiling · intraday · 5-min window<\/span><span>812 shares/g)||[]).length>=2,'every paper card shows the same ceiling (not split, not multiplied)');
ok(/not known at original entry; never used for historical P\/L/.test(P),'closed paper card: current estimate never presented as entry-time');
ok(/Recorded quantity<\/span><span>12 shares/.test(P),'manual position card: actual quantity shown');
ok(H.run('simulationRecords[0].quantity')===49.31&&H.run('simulationRecords[1].booked_pct')===1.85,'recorded quantity and booked P/L untouched');
// Astra R3 through the dashboard's own LQK wrapper: MAST records from the real MastTab adapter keep their holding
{const MT=require('./mast_weekly_tab.js');
 const V={strategy:'MAST_WEEKLY_ONLY_V1',config_hash:'h',rule:{short:'... -> SAME-SESSION short: first valid quote, squared off at 15:20 that day'},entries:{long:[],short:[]},
  ledger:{positions:[{id:1,symbol:'DELTAMAGNT',side:'short',state:'OPEN',quantity:10,entry_price:5,holding:'INTRADAY_SAME_SESSION'},{id:2,symbol:'DELTAMAGNT',side:'long',state:'OPEN',quantity:10,entry_price:5,holding:'MULTI_DAY_WEEKLY'},{id:3,symbol:'DELTAMAGNT',side:'short',state:'EXITED',quantity:10,entry_price:5}]}};
 H.ctx.__m=MT.merge(V,'2026-11-18').records;
 ok(/Ceiling · intraday · 5-min window<\/span><span>812 shares/.test(H.run('LQK(__m[0],{})')),'dashboard MAST same-session short card: 5-min window');
 ok(/Ceiling · multi-day · 30-min window<\/span><span>4,872 shares/.test(H.run('LQK(__m[1],{})')),'dashboard MAST weekly long card: 30-min window');
 ok(/holding not verified/.test(H.run('LQB(__m[2])')),'dashboard MAST short without its own holding: UNKNOWN');}
console.log('liquidity capacity on Chartink cards: '+checks+' checks OK');
})().catch(e=>{console.error(e);process.exit(1);});
