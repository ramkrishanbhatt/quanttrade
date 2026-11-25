// List/count follow-up: derived counts (never literals), booked losses visible, Best quality first (entry quality in
// Core ranking order, deterministic ties), coverage "Showing 5 of N" with Show more, legend. Display only.
const assert=require('assert');const P=require('../web/dashboard_positions.js');const G=require('../web/gems_radar.js');
const S='2026-11-18';
const Q=(g,c,s,news,t)=>({basis:'ENTRY',groups_passed:g,credit_groups:c,score:s,news_update:news,first_qualified_at:t,score_label:'uncalibrated ranking score'});
// ---- a Core view with 12 positions on 10 symbols: 8 open/pending (2 net-negative), 4 closed (all net losses)
const row=(i,o)=>({lifecycle_id:'L'+i,symbol:o.symbol||'S'+i,side:o.side||'long',arm:o.arm||'intraday_long',account:'core:score:'+(o.arm||'intraday_long'),
  state:o.state||'ACTIVE',quantity:100,entry_price:100,ltp:o.ltp??101,pl:o.pl??100,entry_time:S+'T09:3'+(i%10)+':00+05:30',quality:o.quality??Q(5,2,80+i,false,S+'T09:20:00+05:30'),...o.extra});
const active=[0,1,2,3,4,5].map(i=>row(i,{ltp:i<2?99:102,pl:i<2?-100:200}));
active.push(row(6,{symbol:'S0',arm:'delivery_long'}));   // same symbol, both horizons: 2 positions, 1 symbol
const protection=[row(7,{symbol:'S1',state:'EXIT_PENDING',arm:'delivery_long'})];
const history=[8,9,10,11].map(i=>row(i,{state:'EXITED',pl:-50,extra:{exit_price:99.5,exit_time:S+'T11:00:00+05:30',booked_net_pl:-90}}));
const v={connected:true,config_hash:'9b618792a47b227d',fresh:{long:[],short:[]},active,protection,history,unknown:[]};
const recs=G.ledger(v,S).records;
assert.equal(recs.length,12,'all recorded positions, not 8');
const c=P.counts(recs);
assert.deepEqual([c.positions,c.open,c.closed,c.symbols,c.closedNetLoss],[12,8,4,10,4]);
assert.equal(P.countsLabel(c),'12 positions · 8 open/pending · 4 closed (4 net loss) · 10 symbols');
assert(P.order(recs,'profit-desc').filter(r=>r.return_frozen).length===4,'booked losers stay in the list under any sort');
assert(P.order(recs,'quality-desc').filter(r=>r.return_frozen).length===4);
// positive open marks and booked losses side by side: the open mark is never counted as booked
assert.equal(recs.filter(r=>!r.return_frozen&&P.profit(r)>0).length,6);assert.equal(recs.filter(r=>r.return_frozen&&P.profit(r)<0).length,4);
// counts are derived: removing a record changes them (no literal)
assert.equal(P.counts(recs.slice(1)).positions,11);assert.equal(P.counts([]).positions,0);
assert.equal(P.countsLabel(P.counts([{symbol:'A',return_frozen:true}])),'1 position · 0 open/pending · 1 closed (0 net loss, 1 net not recorded) · 1 symbol');
// ---- entry quality carried read-only; only ENTRY basis attaches to a position
assert.equal(recs[0].entry_quality.basis,'ENTRY');
assert.equal(G.ledger({...v,active:[row(0,{quality:{...Q(5,2,90),basis:'CURRENT'}})],protection:[],history:[]},S).records[0].entry_quality,null,'a current re-score is never shown as entry quality');
// ---- Best quality first: groups > credits > score > news > later first qualification > symbol > id
const T=h=>S+'T'+h+':00+05:30';
const qs=[{id:'a',symbol:'ZZ',entry_quality:Q(4,3,99,true,T('09:20'))},{id:'b',symbol:'BB',entry_quality:Q(5,1,70,false,T('09:20'))},
  {id:'c',symbol:'CC',entry_quality:Q(5,2,70,false,T('09:20'))},{id:'d',symbol:'DD',entry_quality:Q(5,2,75,false,T('09:20'))},
  {id:'e',symbol:'EE',entry_quality:Q(5,2,75,true,T('09:20'))},{id:'f',symbol:'FF',entry_quality:Q(5,2,75,true,T('09:30'))},
  {id:'g',symbol:'AA',entry_quality:Q(5,2,75,true,T('09:30'))},{id:'h',symbol:'AA',entry_quality:Q(5,2,75,true,T('09:30'))},
  {id:'u',symbol:'AAA'},{id:'n',symbol:'NN',entry_quality:{groups_passed:null,score:80}}];
assert.deepEqual(P.order(qs,'quality-desc').map(x=>x.id),['g','h','f','e','d','c','b','a','u','n']);
assert.deepEqual(P.order(qs,'quality-asc').map(x=>x.id),['a','b','c','d','e','g','h','f','u','n'],'reverse keeps unknown last; equal-quality ties keep identity order in both directions');
assert.deepEqual(P.order([...qs].reverse(),'quality-desc').map(x=>x.id),P.order(qs,'quality-desc').map(x=>x.id),'input order never changes the result');
// news update is a tie-break only and the label never calls it positive
assert(/not positive sentiment/.test(P.qualityLabel(Q(5,2,75,true))));assert(/not a probability/.test(P.qualityLabel(Q(5,2,75,false))));
assert(/news UNKNOWN \(not recorded\)/.test(P.qualityLabel(Q(5,2,75,null))));
assert(/news UNKNOWN \(NEWS_SOURCE_NOT_CONNECTED\)/.test(P.qualityLabel({...Q(5,2,75,false),news_status:'NEWS_SOURCE_NOT_CONNECTED'})),'a false flag from an unchecked source is UNKNOWN, never "no news"');
assert(/news UNKNOWN \(NOT_CHECKED\)/.test(P.qualityLabel({...Q(5,2,75,false),news_status:'NOT_CHECKED'})));
assert(/not proof of no news/.test(P.qualityLabel({...Q(5,2,75,false),news_status:'NO_UPDATE_FOUND'})));assert.equal(P.qualityLabel(null),'Entry quality not recorded');
// stale / unknown evidence: unparseable time sorts after a valid one with equal evidence; missing score is "not recorded"
assert.deepEqual(P.order([{id:'x',symbol:'X',entry_quality:Q(5,2,75,false,'garbage')},{id:'y',symbol:'Y',entry_quality:Q(5,2,75,false,T('09:20'))}],'quality-desc').map(x=>x.id),['y','x']);
// Main and Core with the same symbol keep separate identities in one sort
const mixed=[{id:'main:X',symbol:'X',strategy:'native_v1'},{id:'gem:X',symbol:'X',strategy:'core_diamond_v1',entry_quality:Q(5,2,80)}];
assert.deepEqual(P.order(mixed,'quality-desc').map(x=>x.id),['gem:X','main:X']);
// display sorting never mutates records (selection, quantities, limits untouched)
const snap=JSON.stringify(recs);P.order(recs,'quality-desc');P.order(recs,'profit-asc');P.counts(recs);assert.equal(JSON.stringify(recs),snap);
// Profit and Date sorts still exist
assert.equal(P.order([{id:1,symbol:'A',overall_pnl:5},{id:2,symbol:'B',overall_pnl:9}],'profit-desc')[0].id,2);
assert.equal(P.order([{id:1,symbol:'A',traded_at:T('09:20')},{id:2,symbol:'B',traded_at:T('09:40')}],'date-desc')[0].id,2);
// ---- coverage + validated merge (L3): more than 5 eligible per side shows "5 of N"; no cap at 8
const AS='2026-11-17T10:10:00+05:30',QT='2026-11-17 10:09:55+05:30';
const FQ='2026-11-17T10:00:00+05:30';   // valid original first qualification (600 s before the view)
const fr=n=>Array.from({length:n},(_,i)=>({lifecycle_id:'f'+i,symbol:'F'+i,side:'long',state:'FRESH',rank:i+1,quote_time:QT,first_qualified_at:FQ}));
const cv={connected:true,config_hash:'CUR',as_of:AS,params:{quote_max_age_s:60,freshness_s:900},fresh:{long:fr(5),short:fr(5).map(x=>({...x,side:'short'}))},display_coverage:{fresh_long_total:12,fresh_short_total:5},active:[],protection:[],history:[],unknown:[]};
const pg=(rows,o={})=>({rows,total:12,config_hash:'CUR',as_of:AS,session:'2026-11-17',snapshot:'S1',quote_max_age_s:60,...o});
const html=G.coverage(cv,'all');
assert(/Long fresh ideas: showing 5 of 12 <button type="button" data-gem-more="long"[^>]*>Show more/.test(html)&&/data-gem-all="long"[^>]*>Show all 12/.test(html));
assert(/Short fresh ideas: showing 5 of 5<\/div>/.test(html),'no Show more when all are shown');
const more=G.withFresh(cv,{long:pg(fr(10))});
assert.equal(G.rows(more,'long').length,10);assert(/showing 10 of 12/.test(G.coverage(more,'long'))&&/data-gem-less/.test(G.coverage(more,'long')));
assert.equal(G.rows(G.withFresh(cv,{long:pg(fr(12))}),'long').length,12,'every eligible candidate reachable');
assert.equal(G.rows(more,'long')[0],cv.fresh.long[0],'rows the view ranks come from the view (newer marks)');
assert.equal(G.rows(G.withFresh(cv,{long:pg(fr(10).map(r=>({...r,quote_age_s:1})))}),'long')[7].quote_age_s,5,'server quote age from the page is replaced by the age at the view time');
const rej=(x,why)=>assert.equal(G.rows(G.withFresh(cv,{long:x}),'long').length,5,why);
rej(pg(fr(10),{config_hash:'OLD'}),'wrong config rejected');rej(pg(fr(10),{config_hash:undefined}),'missing config rejected');
rej(pg(fr(10),{snapshot:undefined}),'missing snapshot rejected');rej(pg(fr(10),{session:'2026-11-16'}),'other session rejected');
rej(pg(fr(10),{as_of:'2026-11-17T10:09:30+05:30'}),'page older than 20 s rejected');rej(pg(fr(10),{as_of:'2026-11-17T10:11:00+05:30'}),'future page rejected');
rej(pg(fr(10).slice(1)),'superseded page (lost a row the view ranks fresh) rejected');rej(pg([...fr(10),fr(10)[7]]),'duplicate ids rejected');
rej({error:'timed out'},'error page never merges');
assert.equal(G.rows(G.withFresh(cv,{long:pg(fr(10),{as_of:'2026-11-17T10:09:45+05:30'})}),'long').length,10,'a page up to 20 s behind the view is accepted');
// row revalidation against the CURRENT view time: lost eligibility and old quotes are dropped
const held={...cv,active:[{lifecycle_id:'f7',state:'ACTIVE'}],history:[{lifecycle_id:'f8',state:'EXPIRED'}]};
assert.deepEqual(G.rows(G.withFresh(held,{long:pg(fr(10))}),'long').map(r=>r.lifecycle_id),['f0','f1','f2','f3','f4','f5','f6','f9']);
const oldq=fr(10).map((r,i)=>i===6?{...r,quote_time:'2026-11-17 10:08:00+05:30'}:i===9?{...r,quote_time:undefined}:r);
assert.deepEqual(G.rows(G.withFresh(cv,{long:pg(oldq)}),'long').map(r=>r.lifecycle_id),['f0','f1','f2','f3','f4','f5','f7','f8'],'old or missing quote time is not current');
// setup expiry (Astra c609351): page-only rows re-checked against the CURRENT view time and params.freshness_s,
// from the ORIGINAL first qualification; the same boundary as gems.build_view (age > limit expired; < -1 s future)
const at=(r,fq,qt=QT)=>({...r,first_qualified_at:fq,quote_time:qt});
const ex=fr(10).map((r,i)=>i===5?at(r,'2026-11-17T09:55:00+05:30'):i===6?at(r,'2026-11-17T09:55:01+05:30'):i===7?at(r,'2026-11-17T09:54:50+05:30','2026-11-17 10:09:59+05:30')
  :i===8?{...r,first_qualified_at:undefined}:i===9?at(r,'2026-11-17T10:10:02+05:30'):r);
const kept=G.rows(G.withFresh(cv,{long:pg(ex)}),'long');
assert.deepEqual(kept.map(r=>r.lifecycle_id),['f0','f1','f2','f3','f4','f5','f6'],'at the limit (900 s) and just before (899 s) kept; expired (910 s, even with a fresh quote), missing and future dropped');
assert.equal(kept[5].setup_age_s,900);assert.equal(kept[6].setup_age_s,899);assert.equal(kept[5].first_qualified_at,'2026-11-17T09:55:00+05:30','first qualification never reset');
assert.equal(G.rows(G.withFresh(cv,{long:pg(fr(10).map((r,i)=>i===5?at(r,'2026-11-17T10:10:01+05:30'):r))}),'long').length,10,'1 s ahead (clock skew) tolerated like build_view');
assert.equal(G.rows(G.withFresh(cv,{long:pg(fr(10).map((r,i)=>i===5?at(r,'garbage'):r))}),'long').length,9,'unparseable qualification is not fresh');
assert.equal(G.rows(G.withFresh({...cv,params:{quote_max_age_s:60}},{long:pg(fr(10))}),'long').length,5,'no configured freshness limit: page-only rows cannot be validated');
const longHistory={...cv,history:Array.from({length:50},(_,i)=>({lifecycle_id:'OTHER'+i,state:'EXPIRED'}))};
assert(!G.rows(G.withFresh(longHistory,{long:pg(ex)}),'long').some(r=>r.lifecycle_id==='f7'),'expired row absent from the truncated history is still removed');
assert.equal(G.rows(G.withFresh(cv,{long:pg(fr(10).map((r,i)=>i<5?at(r,'2026-11-17T09:40:00+05:30'):r))}),'long')[0],cv.fresh.long[0],'rows in the current view stay authoritative');
// candidates hidden (stale view / not connected): no coverage line and no extra rows leak back in
const stale={...cv,fresh:{long:[],short:[]},stale_view:'Core view from 10:00 IST'};
assert.equal(G.coverage(stale,'all'),'');assert.equal(G.rows(G.withFresh(stale,{long:pg(fr(12))}),'long').length,0);
assert.equal(G.coverage({connected:false},'all'),'');
assert(/total not reported/.test(G.coverage({connected:true,fresh:{long:fr(3)}},'long')));
assert(/More ideas unavailable: timed out/.test(G.coverage(cv,'long',{long:{error:'timed out'}})),'a failed page is labelled, not hidden');
// ---- admission labels (read-only preview): a setup is an idea, not an entry
const adm={arms:{intraday_long:{status:'BLOCKED',reasons:['this setup episode was already traded in this account','cooldown after exit until 10:22 IST']},delivery_long:{status:'NOT BLOCKED BY THESE GUARDS',reasons:[]}},basis:'Read-only preview'};
assert(/PARTLY BLOCKED/.test(G.chips({admission:adm}))&&/cooldown after exit until 10:22/.test(G.admission({admission:adm}).text));
assert(/ENTRY BLOCKED NOW/.test(G.chips({admission:{arms:{intraday_short:{status:'BLOCKED',reasons:['account full (3/3 open)']}}}})));
assert.equal(G.admission({}).chip,'');assert(/Admission preview \(read-only/.test(G.cardEvidence({admission:adm,groups:[]})));
// ---- legend
assert(/call is an idea/.test(P.LEGEND)&&/paper position is a simulated entry/.test(P.LEGEND)&&/open mark is not booked/.test(P.LEGEND)&&/net includes estimated fees/.test(P.LEGEND));
console.log('ux list/count follow-up: all checks passed');
