// Expanded fresh pages (L1-L4): real dashboard_v4.js loader/selection functions run in a VM with fixture fetches.
// Covers header and body stalls, recovery, generation guard (late response after Show fewer / newer call), coalescing,
// coherent multi-page snapshots (>100), refused out-of-order/mixed/duplicate pages, 409 expiry, and selection identity.
const assert=require('assert'),fs=require('fs'),path=require('path'),vm=require('vm');
const G=require('../web/gems_radar.js');const src=fs.readFileSync(path.join(__dirname,'../web/dashboard_v4.js'),'utf8');
const loader=src.slice(src.indexOf('async function loadFreshPages()'),src.indexOf('function paperFor('));
const selFns=src.slice(src.indexOf('function syncGemSelection()'),src.indexOf('function selectGem(id)'))+src.match(/function selectGem\(id\)\{[^\n]+/)[0];
const AS='2026-11-17T10:10:00+05:30',QT='2026-11-17 10:09:55+05:30';
const FQ='2026-11-17T10:00:00+05:30';
const fr=(n,o=0)=>Array.from({length:n},(_,i)=>({lifecycle_id:'f'+(i+o),symbol:'F'+(i+o),side:'long',state:'FRESH',rank:i+o+1,quote_time:QT,first_qualified_at:FQ}));
const view=(n=5)=>({connected:true,config_hash:'CUR',as_of:AS,params:{quote_max_age_s:60,freshness_s:900},fresh:{long:fr(n),short:[]},display_coverage:{fresh_long_total:150,fresh_short_total:0},active:[],protection:[],history:[],unknown:[]});
const server=(total,opt={})=>{const calls=[];const f=async(url,init)=>{const u=new URL(url,'http://x').searchParams,off=+u.get('offset'),lim=Math.min(100,+u.get('limit'));calls.push({off,lim,snap:u.get('snapshot'),signal:init&&init.signal});
  if(opt.expireAfter!==undefined&&calls.length>opt.expireAfter)return {ok:false,status:409,json:async()=>({code:'SNAPSHOT_EXPIRED'})};
  const all=fr(total);let rows=all.slice(off,off+lim);if(opt.mutate)rows=opt.mutate(rows,off,calls.length);
  return {ok:true,json:async()=>({rows,side:u.get('side'),offset:opt.badOffset?0:off,snapshot:opt.snapshots?'S'+calls.length:'S1',session:'2026-11-17',total,as_of:AS,config_hash:'CUR',quote_max_age_s:60})};};f.calls=calls;return f;};
function ctx(fetch,show=150,timeout=40){const c={gemsShow:{long:show,short:5},gemsExtra:{},fetch,setTimeout,clearTimeout,AbortController,CORE_TIMEOUT_MS:timeout,gemsView:view(),console};vm.createContext(c);vm.runInContext(loader,c);return c;}
const settle=(p,ms)=>Promise.race([p.then(v=>({v}),e=>({e})),new Promise(r=>setTimeout(()=>r('HUNG'),ms))]);
(async()=>{
 // >100: two coherent pages of one snapshot, ranks contiguous, nothing skipped or duplicated
 let s=server(150),c=ctx(s);assert.equal((await settle(vm.runInContext('loadFreshPages()',c),500)).v,true);
 assert.equal(c.gemsExtra.long.rows.length,150);assert.deepEqual(s.calls.map(x=>[x.off,x.lim,x.snap]),[[0,100,null],[100,50,'S1']]);
 assert.deepEqual(c.gemsExtra.long.rows.map(r=>r.lifecycle_id),fr(150).map(r=>r.lifecycle_id));
 s=server(101);c=ctx(s,101);await vm.runInContext('loadFreshPages()',c);assert.equal(c.gemsExtra.long.rows.length,101);
 s=server(230);c=ctx(s,10**4);await vm.runInContext('loadFreshPages()',c);assert.equal(c.gemsExtra.long.rows.length,230);assert.equal(s.calls.length,3);
 // pages from a different snapshot / out of order / duplicated / non-contiguous ranks / expired: the side is rejected whole
 for(const [name,opt] of [['pages from different snapshots',{snapshots:true}],['page out of order',{badOffset:true}],['ranks not contiguous',{mutate:(r,o)=>o?r.map(x=>({...x,rank:x.rank+1})):r}],
   ['duplicate rows',{mutate:(r,o)=>o?[{...r[0],lifecycle_id:'f0',rank:101},...r.slice(1)]:r}],['SNAPSHOT_EXPIRED',{expireAfter:1}]]){
  c=ctx(server(150,opt));await vm.runInContext('loadFreshPages()',c);
  assert(c.gemsExtra.long&&c.gemsExtra.long.error&&!c.gemsExtra.long.rows,name+' -> '+JSON.stringify(c.gemsExtra.long));assert(c.gemsExtra.long.error.includes(name),name);}
 // header stall and body stall: bounded by CORE_TIMEOUT_MS, labelled, request aborted
 let aborted=0;const hang=(url,init)=>new Promise(()=>{init&&init.signal&&init.signal.addEventListener('abort',()=>aborted++);});
 c=ctx(hang,10,20);let r=await settle(vm.runInContext('loadFreshPages()',c),200);assert.notEqual(r,'HUNG','header stall');assert.equal(c.gemsExtra.long.error,'timed out');assert.equal(aborted,1);
 c=ctx(async()=>({ok:true,json:()=>new Promise(()=>{})}),10,20);r=await settle(vm.runInContext('loadFreshPages()',c),200);assert.notEqual(r,'HUNG','body stall');assert.equal(c.gemsExtra.long.error,'timed out');
 // recovery: after a failure the next successful call replaces the error label
 c.fetch=server(150);await vm.runInContext('loadFreshPages()',c);assert.equal(c.gemsExtra.long.rows.length,10);
 // coalescing: a poll while busy does nothing; a user action (force) supersedes and aborts the older work
 let release;const slow=Object.assign((url,init)=>new Promise(res=>{release=()=>res({ok:true,json:async()=>({rows:fr(10),side:'long',offset:0,snapshot:'OLD',session:'2026-11-17',total:150,as_of:AS,config_hash:'CUR'})});}),{});
 c=ctx(slow,10,1000);const first=vm.runInContext('loadFreshPages()',c);assert.equal(await vm.runInContext('loadFreshPages()',c),false,'poll coalesced while busy');
 c.fetch=server(150);const second=vm.runInContext('loadFreshPages(true)',c);release();
 assert.equal(await first,false,'superseded call never writes');assert.equal(await second,true);assert.equal(c.gemsExtra.long.snapshot,'S1');
 // late response after Show fewer: generation bumped, rows never restored
 c=ctx(slow,10,1000);const late=vm.runInContext('loadFreshPages()',c);vm.runInContext("gemsShow.long=5;delete gemsExtra.long;freshGen++;",c);release();
 assert.equal(await late,false);assert.equal(c.gemsExtra.long,undefined,'late page after Show fewer is ignored');
 // stale or disconnected view: nothing requested
 c=ctx(server(150));c.gemsView={...view(),stale_view:'x'};await vm.runInContext('loadFreshPages()',c);assert.equal(c.fetch.calls.length,0);
 // ---- selection (L1): ranks 6, 10 and the last; identity kept through refresh, reorder, collapse and loss of eligibility
 const sc={GemsRadar:G,gemsView:view(),gemsExtra:{long:{rows:fr(12),total:12,config_hash:'CUR',as_of:AS,session:'2026-11-17',snapshot:'S1',quote_max_age_s:60}},report:{session_date:'2026-11-17'},
   $:()=>({textContent:''}),renderRadar(){},renderCard(){},positionSelectionId:null,selected:null};vm.createContext(sc);vm.runInContext(selFns,sc);
 for(const id of ['f5','f9','f11']){vm.runInContext(`selectGem('${id}')`,sc);assert.equal(sc.selected.gem.lifecycle_id,id);assert.equal(sc.selected.symbol,'F'+id.slice(1));}
 vm.runInContext("selectGem('f9')",sc);
 sc.gemsExtra={long:{...sc.gemsExtra.long,rows:[...fr(5),fr(12)[9],...fr(12).slice(5,9),...fr(12).slice(10)].map((r,i)=>({...r,rank:i+1}))}};vm.runInContext('syncGemSelection()',sc);
 assert.equal(sc.selected.gem.lifecycle_id,'f9');assert.equal(sc.selected.rank,6,'reorder: same identity, new rank');assert(!sc.selected.gem.not_listed);
 sc.gemsExtra={};vm.runInContext('syncGemSelection()',sc);   // Show fewer
 assert.equal(sc.selected.gem.lifecycle_id,'f9','never switches to another symbol/episode');assert(sc.selected.gem.not_listed&&sc.selected.quote_stale,'collapsed: labelled last-known/stale, not current');
 assert.equal(sc.selected.lifecycle_status,'UNKNOWN','no FRESH/entry-ready badge for a card that is no longer listed');assert.equal(sc.selected.gem.listed_state,'FRESH');
 assert(/not in the current Core list/.test(sc.selected.gem.warnings.join(' ')));const w=sc.selected.gem.warnings.length;vm.runInContext('syncGemSelection()',sc);assert.equal(sc.selected.gem.warnings.length,w,'label not repeated each poll');
 sc.gemsExtra={long:{rows:fr(12),total:12,config_hash:'CUR',as_of:AS,session:'2026-11-17',snapshot:'S2',quote_max_age_s:60}};vm.runInContext('syncGemSelection()',sc);
 assert(!sc.selected.gem.not_listed&&!sc.selected.quote_stale,'re-expanded: current again');
 sc.gemsView={...view(),history:[{...fr(12)[9],state:'EXPIRED',state_text:'EXPIRED - setup older than freshness limit'}]};vm.runInContext('syncGemSelection()',sc);
 assert.equal(sc.selected.gem.lifecycle_id,'f9');assert.equal(sc.selected.lifecycle_status,'EXPIRED','lost eligibility: the same record, shown with its current non-fresh state');
 assert(!G.rows(G.withFresh(sc.gemsView,sc.gemsExtra),'long').some(r=>r.lifecycle_id==='f9'),'and never listed as fresh from the page');
 sc.gemsView=view();sc.gemsExtra={};vm.runInContext('syncGemSelection()',sc);assert(sc.selected.gem.not_listed,'gone from every list: labelled last-known');
 // a selected expanded row whose setup expires between page time and view time: same identity, labelled, not FRESH
 sc.gemsView=view();sc.gemsExtra={long:{rows:fr(12).map(r=>r.lifecycle_id==='f10'?{...r,first_qualified_at:'2026-11-17T09:54:59+05:30'}:r),total:12,config_hash:'CUR',as_of:'2026-11-17T10:09:50+05:30',session:'2026-11-17',snapshot:'S3',quote_max_age_s:60}};
 vm.runInContext('syncGemSelection()',sc);vm.runInContext("selectGem('f11')",sc);assert.equal(sc.selected.gem.lifecycle_id,'f11');
 vm.runInContext("selectGem('f10')",sc);assert.equal(sc.selected,null,'an expired page row cannot be selected as a fresh idea');
 vm.runInContext("selectGem('f11')",sc);sc.gemsExtra.long.rows=sc.gemsExtra.long.rows.map(r=>r.lifecycle_id==='f11'?{...r,first_qualified_at:'2026-11-17T09:54:59+05:30'}:r);
 vm.runInContext('syncGemSelection()',sc);assert.equal(sc.selected.gem.lifecycle_id,'f11');assert(sc.selected.gem.not_listed&&sc.selected.lifecycle_status==='UNKNOWN','expired while selected: last-known/UNKNOWN, never FRESH');
 vm.runInContext("selectGem('nope')",sc);assert.equal(sc.selected,null,'unknown id selects nothing (no fallback)');
 console.log('ux list loader/selection: all checks passed');
})().catch(e=>{console.error(e);process.exit(1);});
