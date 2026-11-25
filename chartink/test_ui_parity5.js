// Chartink display parity with Native, five shared items (17 Nov 2026), through the REAL dashboard_v4.js render paths:
// 1 horizon/CARRIED chips + per-horizon tiles (ONLY from recorded rule metadata, else HORIZON ?), 2 Newest/Oldest radar
// order, 3 lifecycle colours incl. pending exit and frozen booked loss, 4 derived counts + legend, 5 remembered sorts.
// Also: refresh stability and display-only (records/calls never mutated).
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
let checks=0;const ok=(c,m)=>{assert.ok(c,m);checks++;};const eq=(a,b,m)=>{assert.deepEqual(a,b,m);checks++;};
const S='2026-11-17',PREV='2026-11-14',M='personal-alert-first-v20.0-2026-10-16-diamond-strict',C1='personal-alert-first-v20.1-C1-2026-10-23-trend-exit',NOPOL='legacy-version-without-policy';
const POLICY={[M]:{time_exit_ist:'15:20',source:'rules.json'},[C1]:{time_exit_ist:'15:20',source:'rules_active_shadows/rules_c1_trend_exit.json'},'ambiguous-v':{time_exit_ist:null,time_exit_values:['15:10','15:20']}};
function harness(store={}){
 const els={},listeners={};const mk=id=>({id,innerHTML:'',textContent:'',title:'',className:'',value:'',disabled:false,style:{cssText:''},dataset:{},classList:{add(){},toggle(){},remove(){}},after(n){els[n.id||'x']=n;},addEventListener(){},appendChild(){},insertAdjacentElement(){},querySelector:()=>mk('q'),scrollIntoView(){},setAttribute(){},onclick:null,get parentElement(){return mk('parent');},closest:()=>null,matches:()=>false,remove(){},prepend(){},append(){},before(){}});
 const get=id=>(els[id]=els[id]||mk(id));
 const document={getElementById:get,querySelector:s=>get('qs:'+s),querySelectorAll:()=>[],createElement:()=>mk('created'+Math.random()),addEventListener(t,f){(listeners[t]=listeners[t]||[]).push(f);},body:mk('body'),head:{appendChild(){}}};
 const ls={getItem:k=>Object.prototype.hasOwnProperty.call(store,k)?store[k]:null,setItem:(k,v)=>{store[k]=String(v);}};
 const ctx={document,window:{},console,localStorage:ls,fetch:async()=>({ok:false,json:async()=>({})}),setInterval(){},setTimeout(){},clearTimeout(){},Date,JSON,Math,Number,String,Object,Array,Map,Set,Promise,Intl,isFinite,parseFloat,
  SessionStatus:require('./session_status.js'),PaperLedger:require('./paper_ledger.js'),PnlTiles:require('./pnl_tiles.js'),PositionModel:require('./dashboard_positions.js'),
  LifecycleState:require('./lifecycle_state.js'),ArmTiles:require('./arm_tiles.js'),ChartinkHorizon:require('./chartink_horizon.js'),
  CardVisuals:{...require('./card_visuals.js'),describe:()=>({state:'active'})},TradingMeaning:{filterCalls:x=>x,remark:()=>({text:'',tone:'neutral'}),summary:()=>[]},
  AlertFirstView:{evaluate:()=>({status:'',entryConfirmed:true,passed:3,warnings:[]})}};
 ctx.window=ctx;vm.createContext(ctx);
 try{vm.runInContext(fs.readFileSync(__dirname+'/dashboard_v4.js','utf8'),ctx);}catch(e){if(process.env.DBG)console.error('TOP',e.message);}
 return {ctx,els,store,listeners,run:c=>vm.runInContext(c,ctx)};
}
const call=(sym,side,v,disc,o={})=>({key:JSON.stringify([S,v,side,sym]),symbol:sym,side,session_date:S,rules_version:v,tier:'DIAMOND',candidate_kind:'CALL',lifecycle_status:'ACTIVE',ltp:101,entry_ltp:100,first_discovery:disc,families:['EARLY MOMENTUM DISCOVERY'],...o});
const rec=(sym,side,v,o={})=>({id:JSON.stringify([S,v,side,sym]),symbol:sym,side,session_date:S,rules_version:v,entry_price:100,entry_time:S+'T04:00:00+00:00',quantity:10,paper_state:'OPEN',ltp:101,open_pnl:10,...o});
const sum=(v,o={})=>({session:S,rules_version:v,shadow:false,total_entry_value:5000,deployed_value:5000,missing_valuations:0,booked_pnl:0,open_pnl:0,overall_day_pct:0,booked_contribution_pct:0,open_contribution_pct:0,open:0,exited:0,pending:0,closed_positive_rate:null,stale_valuations:0,status:'COMPLETE',coverage_pct:100,...o});
const CALLS=[call('EARLYCO','long',M,'2026-11-17T09:20:00+05:30'),call('LATECO','long',M,'2026-11-17T13:05:00+05:30'),call('SHORTCO','short',M,'2026-11-17T11:00:00+05:30'),
 call('NOTZ','long',M,'2026-11-17 10:00:00'),call('NOPOLCO','long',NOPOL,'2026-11-17T10:30:00+05:30'),call('SHADCO','long',C1,'2026-11-17T10:45:00+05:30')];
const RECS=[rec('EARLYCO','long',M),
 rec('PENDCO','long',M,{paper_state:'EXIT PENDING QUOTE',exit_pending_reason:'NO QUOTE AT TIME EXIT',open_pnl:-5}),
 rec('LOSSCO','short',M,{paper_state:'EXITED',return_frozen:true,exit_price:103,booked_pct:-3,booked_pnl:-30,exit_reason:'TRAIL STOP'}),
 rec('CARRYCO','long',M,{entry_time:PREV+'T05:00:00+00:00',session_date:S})];
function setup(H,o={}){H.ctx.__calls=JSON.parse(JSON.stringify(o.calls||CALLS));H.ctx.__recs=JSON.parse(JSON.stringify(o.recs||RECS));H.ctx.__pol=o.policy===undefined?POLICY:o.policy;H.ctx.__sums=[sum(M,{open:3,exited:1,pending:1})];
 H.run(`report={session_date:${JSON.stringify(S)},rules_version:${JSON.stringify(M)},portfolio_summary:{},horizon_policy:__pol};healthy=true;lastSession={state:'LIVE',live:true};
  calls=__calls;simulationRecords=__recs;simulationSummaries=__sums;selected=calls[0];renderRadar();renderPositions();renderCard();`);}
const rowOf=(html,sym)=>{const parts=html.split('<button class="opp-row');return parts.find(p=>p.includes('>'+sym+'<')||p.includes(' '+sym+'<'))||'';};

// ---------- 1. Horizon chips from recorded rule metadata only ----------
{const H=harness();setup(H);const R=H.els['radar-list'].innerHTML;
 ok(/class="hz-legend"/.test(R),'horizon legend shown on the radar');
 ok(/hz hz-id[^>]*deadline 15:20 IST[^>]*>INTRADAY</.test(rowOf(R,'EARLYCO')),'long on a ruleset with recorded time exit: INTRADAY with the 15:20 deadline');
 ok(/hz hz-ss[^>]*>SAME-DAY SHORT</.test(rowOf(R,'SHORTCO')),'short: SAME-DAY SHORT');
 ok(/hz hz-un[^>]*>HORIZON \?</.test(rowOf(R,'NOPOLCO'))&&!/INTRADAY/.test(rowOf(R,'NOPOLCO')),'no recorded policy: HORIZON ?, never inferred');
 ok(/>INTRADAY</.test(rowOf(R,'SHADCO')),'shadow ruleset with its own recorded policy: INTRADAY');
 const P=H.els['positions'].innerHTML;
 ok(/CARRIED 11-14/.test(P),'filled position entered on an earlier session shows CARRIED');
 {const H3=harness();setup(H3,{policy:{[C1]:POLICY[C1]}});ok(/hz hz-un[^>]*>HORIZON \?</.test(H3.els['positions'].innerHTML)&&!/>INTRADAY</.test(H3.els['positions'].innerHTML),'paper records on a version without policy: HORIZON ?');}
 ok(/hz-un/.test(H.run('ChartinkHorizon.chips(ArmTiles,{side:"long",rules_version:"ambiguous-v"},report.session_date,report.horizon_policy)')),'several recorded time exits: HORIZON ?');
 ok(/WEEKLY/.test(H.run('ChartinkHorizon.chips(ArmTiles,{side:"long",strategy:"MAST_WEEKLY_ONLY_V1",rules_version:"MAST_WEEKLY_ONLY_V1"},report.session_date,report.horizon_policy)')),'MAST weekly record: WEEKLY (ArmTiles MAST rule)');
 const H2=harness();setup(H2,{policy:null});ok(!/>INTRADAY<|>SAME-DAY SHORT</.test(H2.els['radar-list'].innerHTML.replace(/<div class="hz-legend"[\s\S]*?<\/div>/,'')),'no horizon_policy (server error): every row HORIZON ?');}

// ---------- 1b. Per-horizon tiles ----------
{const H=harness();setup(H);const T=H.els['position-summary'].innerHTML;
 ok(/BY HORIZON/.test(T)&&/Intraday LONG/.test(T)&&/Same-day SHORT/.test(T),'per-horizon blocks for the recorded arms');
 {const H3=harness();setup(H3,{policy:{[C1]:POLICY[C1]}});ok(/4 positions not split by horizon: personal-alert-first-v20.0-2026-10-16-diamond-strict: version not found in the current rules files \(4\)/.test(H3.els['position-summary'].innerHTML)&&!/Intraday LONG/.test(H3.els['position-summary'].innerHTML),'unrecorded-horizon records are counted, not guessed');}
 ok(/Realised P&amp;L|Realised P&L/.test(T),'tiles reuse the standard Total/Unrealised/Realised blocks');}

// ---------- 2. Newest / Oldest radar order (display only) ----------
{const H=harness();setup(H);const order=()=>[...H.els['radar-list'].innerHTML.matchAll(/data-select="([^"]*)"/g)].map(m=>JSON.parse(m[1].replace(/&quot;/g,'"'))[3]).filter((x,i,a)=>a.indexOf(x)===i);
 const best=order();eq(best,CALLS.map(c=>c.symbol),'Ranked order keeps the incoming Chartink order');
 H.run(`setRadarSort('newest')`);eq(order(),['LATECO','SHORTCO','SHADCO','NOPOLCO','EARLYCO','NOTZ'],'newest first; timezone-free time sorts last');
 ok(/Q 13:05:00/.test(H.els['radar-list'].innerHTML)&&/qualified: UNKNOWN/.test(H.els['radar-list'].innerHTML),'qualified time label, UNKNOWN when not timezone-explicit');
 H.run(`setRadarSort('oldest')`);eq(order(),['EARLYCO','NOPOLCO','SHADCO','SHORTCO','LATECO','NOTZ'],'oldest first; unknown still last');
 eq(H.store['quanttrade.radarSort'],'oldest','radar order remembered');
 eq(H.run('calls.map(c=>c.symbol)'),CALLS.map(c=>c.symbol),'sorting never reorders the underlying calls');
 const H2=harness({'quanttrade.radarSort':'newest'});eq(H2.run('radarSort'),'newest','remembered radar order restored on load');
 const H3=harness({'quanttrade.radarSort':'evil<script>'});eq(H3.run('radarSort'),'best','invalid stored value ignored');}

// ---------- 3. Lifecycle colours ----------
{const H=harness();setup(H);const P=H.els['positions'].innerHTML,R=H.els['radar-list'].innerHTML;
 const card=sym=>P.split('class="pos-item').find(x=>x.includes('>'+sym))||'';
 ok(/lc-row-green/.test(card('EARLYCO'))&&/lc-badge lc-green[^>]*>ACTIVE</.test(card('EARLYCO')),'open fresh position: ACTIVE green');
 ok(/lc-row-amber/.test(card('PENDCO'))&&/>EXIT PENDING</.test(card('PENDCO'))&&/EXIT PENDING QUOTE · NO QUOTE AT TIME EXIT/.test(card('PENDCO')),'exit pending: amber, still exposed, original reason kept');
 ok(/lc-row-red/.test(card('LOSSCO'))&&/>EXITED</.test(card('LOSSCO'))&&/-3\.00%/.test(card('LOSSCO')),'frozen booked loss: EXITED red, booked -3.00% unchanged');
 ok(/opp-row[^"]*lc-row-green/.test(R),'radar rows carry the lifecycle tone');
 ok(/id="card-state"><span class="lc-badge/.test(H.els['card-sym'].innerHTML),'centre card shows the lifecycle badge');
 const H2=harness();setup(H2);H2.run('healthy=false;renderPositions();');ok(/>DEGRADED</.test(H2.els['positions'].innerHTML),'stale feed: open position DEGRADED, not ACTIVE');}

// ---------- 4. Derived counts + legend ----------
{const H=harness();setup(H);
 eq(H.els['positions'].innerHTML.match(/id="ledger-counts"[^>]*>([^<]*)</)[1],'4 positions · 3 open/pending · 1 closed (0 net loss, 1 net not recorded) · 4 symbols','counts derived from the shown records; gross-only booked loss is "net not recorded"');
 ok(/id="ledger-legend"[^>]*>A call is an idea, not a trade/.test(H.els['positions'].innerHTML),'legend shown');}

// ---------- 5. Remembered position sort ----------
{const H=harness();setup(H);const click=H.listeners.click.find(f=>/data-position-sort/.test(f.toString()));
 click({target:{closest:s=>s==='[data-position-sort]'?{dataset:{positionSort:'date'}}:null}});
 eq(H.store['quanttrade.positionSort'],'date-desc','position sort saved');
 click({target:{closest:s=>s==='[data-position-sort]'?{dataset:{positionSort:'date'}}:null}});
 eq(H.store['quanttrade.positionSort'],'date-asc','toggle saved');
 eq(harness({'quanttrade.positionSort':'date-asc'}).run('sort'),'date-asc','remembered position sort restored');
 eq(harness({'quanttrade.positionSort':'quality-desc'}).run('sort'),'profit-desc','unknown sort field falls back to the default');}

// ---------- Refresh stability + display only ----------
{const H=harness();setup(H);const before=H.run('JSON.stringify(simulationRecords)+JSON.stringify(calls)');
 const a=[H.els['radar-list'].innerHTML,H.els['positions'].innerHTML,H.els['position-summary'].innerHTML];
 H.run('renderRadar();renderPositions();renderCard();renderRadar();renderPositions();');
 eq([H.els['radar-list'].innerHTML,H.els['positions'].innerHTML,H.els['position-summary'].innerHTML],a,'repeated refresh renders identically');
 eq(H.run('JSON.stringify(simulationRecords)+JSON.stringify(calls)'),before,'records and calls are never mutated');
 eq(H.run('selected.symbol'),'EARLYCO','selection retained across refresh');}

// ================= Astra review of c40adc5: F1 feed health, F2 badge/strip agreement, F3 invalid deadlines =================
const tilesOf=H=>H.els['position-summary'].innerHTML;
const block=(T,label)=>{const i=T.indexOf('>'+label+'<');if(i<0)return '';const j=T.indexOf('class="arm-head"',i+1);return T.slice(i,j<0?undefined:j);};
// ---------- F1 ----------
{const H=harness();setup(H);const before=H.run('JSON.stringify(simulationRecords)');
 ok(/Unrealised P&amp;L<\/div><div class="pnl-main"[^>]*><span style="color:var\(--up\)">\+₹20</.test(block(tilesOf(H),'Intraday LONG')),'healthy: open marks valued (+₹20: EARLYCO +10, CARRYCO +10; pending excluded)');
 H.run('healthy=false;renderPositions();');const L1=block(tilesOf(H),'Intraday LONG'),SS=block(tilesOf(H),'Same-day SHORT');
 ok(/Unrealised P&amp;L<\/div><div class="pnl-main"[^>]*><span style="color:var\(--text2\)">unavailable/.test(L1)&&/no fresh quotes \(3 open\)/.test(L1),'unhealthy (record flags still false): open marks NOT valued, all 3 counted as unvalued');
 ok(!/\+₹20/.test(L1),'no fresh-looking Unrealised figure while unhealthy');
 ok(/Realised P&amp;L<\/div><div class="pnl-main"[^>]*><span style="color:var\(--down\)">-₹30</.test(SS),'closed frozen loss stays visible and unchanged while unhealthy');
 ok(/Feed or session not live: open positions are not valued here/.test(tilesOf(H)),'unhealthy note shown');
 eq(H.run('JSON.stringify(simulationRecords)'),before,'unhealthy rendering never mutates records (stale copies only)');
 eq(H.run('simulationRecords.filter(r=>r.quote_stale).length'),0,'record-level quote_stale flags untouched');
 const sel=H.run('selected.key');H.run('healthy=true;renderPositions();');
 ok(/\+₹20/.test(block(tilesOf(H),'Intraday LONG'))&&!/Feed or session not live/.test(tilesOf(H)),'recovery: valuation returns, note gone');
 eq(H.run('selected.key'),sel,'selection unchanged through unhealthy/recovery');}
{const H=harness();const recs=JSON.parse(JSON.stringify(RECS));recs[0].quote_stale=true;setup(H,{recs});const L1=block(tilesOf(H),'Intraday LONG');
 ok(/partial · 1\/3 open valued/.test(L1)&&/\+₹10</.test(L1),'mixed fresh/stale quotes: only the fresh mark is valued (1 of 3: one stale, one pending)');}
// ---------- F2 ----------
const stripCurrent=H=>{const m=H.els['card-lc'].innerHTML.match(/aria-label="([^"]*) · current"/);return m&&m[1];};
const stripClass=H=>{const m=H.els['card-lc'].innerHTML.match(/class="lc-stage [^"]*active[^"]*"/);return m?m[0]:'';};
const badgeOf=H=>{const m=H.els['card-sym'].innerHTML.match(/id="card-state"><span class="lc-badge[^>]*>([^<]*)</);return m&&m[1];};
function pick(H,sym,v=M){H.run(`selected=calls.find(c=>c.symbol===${JSON.stringify(sym)}&&c.rules_version===${JSON.stringify(v)});renderCard();`);}
{const extra=[call('LOSSCO','short',M,'2026-11-17T10:00:00+05:30'),call('PENDCO','long',M,'2026-11-17T10:05:00+05:30'),call('PROTCO','long',M,'2026-11-17T10:06:00+05:30'),
  call('SHADREC','long',C1,'2026-11-17T10:07:00+05:30')];
 const recs=[...JSON.parse(JSON.stringify(RECS)),rec('PROTCO','long',M,{profit_protection_reached:true}),rec('SHADREC','long',C1,{paper_state:'EXITED',return_frozen:true,exit_price:99,booked_pct:-1,booked_pnl:-10,exit_reason:'TREND TRAIL'})];
 const H=harness();setup(H,{calls:[...CALLS,...extra],recs});
 pick(H,'LOSSCO');eq([badgeOf(H),stripCurrent(H)],['EXITED','EXITED'],'frozen paper exit, call still ACTIVE: badge and strip both EXITED');
 pick(H,'PENDCO');eq([badgeOf(H),stripCurrent(H)],['EXIT PENDING','EXIT PENDING'],'pending paper exit: badge and strip both EXIT PENDING');
 ok(/lc-pending/.test(stripClass(H)),'pending stage styled as pending, not completed');
 pick(H,'PROTCO');eq([badgeOf(H),stripCurrent(H)],['PROTECTION','PROTECTION'],'protection: badge and strip agree');
 pick(H,'SHADREC',C1);eq([badgeOf(H),stripCurrent(H)],['EXITED','EXITED'],'shadow-ledger selection resolves its own paper record');
 pick(H,'EARLYCO');eq([badgeOf(H),stripCurrent(H)],['ACTIVE','ACTIVE'],'open position: ACTIVE in both');
 H.run('healthy=false;');pick(H,'EARLYCO');eq([badgeOf(H),stripCurrent(H)],['DEGRADED','ACTIVE'],'degraded: badge DEGRADED, strip stays at the ACTIVE stage (still open)');
 pick(H,'NOPOLCO',NOPOL);eq([badgeOf(H),stripCurrent(H)],['UNKNOWN','ACTIVE'],'no paper record and no live quote: UNKNOWN badge; strip shows the last recorded stage (ACTIVE), marked not established');
 ok(/lc-unknown/.test(stripClass(H)),'unknown stage styled as not established');}
// ---------- F3 ----------
{for(const bad of ['99:99','24:00','15:60','','1520',' 15:20','15:20 ','9:30',null,1520]){
  const H=harness();setup(H,{policy:{[M]:{time_exit_ist:bad}}});const R=H.els['radar-list'].innerHTML.replace(/<div class="hz-legend"[\s\S]*?<\/div>/,'');
  ok(!/>INTRADAY<|>SAME-DAY SHORT</.test(rowOf(R,'EARLYCO')+rowOf(R,'SHORTCO'))&&/HORIZON \?/.test(rowOf(R,'EARLYCO')),'invalid deadline '+JSON.stringify(bad)+': HORIZON ?, never INTRADAY');
  ok(!/Intraday LONG|Same-day SHORT/.test(tilesOf(H))&&/not split by horizon/.test(tilesOf(H)),'invalid deadline '+JSON.stringify(bad)+': not split into a certified horizon');}
 const H=harness();setup(H,{policy:{[M]:{time_exit_ist:'15:20'}}});
 ok(/hz-un/.test(H.run(`ChartinkHorizon.chips(ArmTiles,{side:'long',rules_version:${JSON.stringify(M)},time_exit_ist:'15:10',entry_time:'2026-11-17T04:00:00+00:00'},report.session_date,report.horizon_policy)`)),'record frozen time exit contradicting the rules file: HORIZON ?');
 ok(/deadline 15:10 IST/.test(H.run(`ChartinkHorizon.chips(ArmTiles,{side:'long',rules_version:'unknown-v',time_exit_ist:'15:10'},report.session_date,report.horizon_policy)`)),'record own valid frozen time exit is used when the rules file has none');
 const H2=harness();setup(H2,{policy:undefined});H2.run('delete report.horizon_policy;report.horizon_policy_error="ValueError";renderRadar();');
 ok(!/>INTRADAY</.test(H2.els['radar-list'].innerHTML.replace(/<div class="hz-legend"[\s\S]*?<\/div>/,'')),'server-error payload: no certified horizon');}

{const H=harness();setup(H,{policy:{[M]:{time_exit_ist:null,time_exit_values:['99:99'],reason:'invalid time_exit_ist (not a 00:00-23:59 clock time)',source:'rules.json'}}});
 ok(/not split by horizon: [^<]*invalid time_exit_ist \(not a 00:00-23:59 clock time\) \[&quot;99:99&quot;\] · rules\.json/.test(tilesOf(H)),'invalid metadata explained with its value and source file');
 const H2=harness();setup(H2,{policy:{[M]:{time_exit_ist:null,time_exit_values:['15:10','15:20'],reason:'conflicting time_exit_ist values',source:'rules.json'}}});
 ok(/conflicting time_exit_ist values \[&quot;15:10&quot;,&quot;15:20&quot;\]/.test(tilesOf(H2)),'conflicting metadata explained');}

console.log(`Chartink UI parity (5 items): ${checks} checks OK`);
