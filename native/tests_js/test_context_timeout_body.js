// Astra REVIEW of 89eb482: (1) one deadline must cover fetch AND body read, for both callers; (2) the 5 s dashboard
// re-render must not supersede a pending request for the same card, and a failure must stay visible between renders.
const assert=require('assert');
function el(){let h='';return {get innerHTML(){return h;},set innerHTML(v){h=v;},set textContent(v){h=v;},get textContent(){return h;},querySelector:()=>null};}
const els={'native-spark-notes':el(),'news-feed':el()};
global.document={getElementById:id=>els[id]||null};
let now=Date.parse('2026-11-16T05:00:00Z');Date.now=()=>now;
let mode='ok',reqs=[],late=null;
const body=url=>{const sym=(/symbol=([^&]+)/.exec(url)||[])[1];
  return /flags/.test(url)?{flags:{AAA:{headline:'AAA update',source:'NSE',published_at:new Date(now-60000).toISOString(),received_at:new Date(now-60000).toISOString(),count:1}}}:
    {company:[{headline:sym+' filing',source:'NSE',received_at:new Date(now).toISOString()}],macro:[],sources:{},fundamentals:{}};};
global.fetch=(url,opt)=>{reqs.push(url);
  if(mode==='stall-body')return Promise.resolve({ok:true,json:()=>new Promise(()=>{})});
  if(mode==='abortable-body')return Promise.resolve({ok:true,json:()=>new Promise((_,rej)=>opt?.signal?.addEventListener('abort',()=>rej(Error('aborted'))))});
  if(mode==='bad-json')return Promise.resolve({ok:true,json:()=>Promise.reject(SyntaxError('Unexpected token'))});
  if(mode==='late')return new Promise(r=>{late=()=>r({ok:true,json:async()=>body(url)});});
  if(mode==='hang')return new Promise(()=>{});
  return Promise.resolve({ok:true,json:async()=>body(url)});};
const V=require('../web/native_context.js');V.setRequestTimeout(30);
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const within=(p,ms,msg)=>Promise.race([p,wait(ms).then(()=>{throw Error(msg);})]);
const feed=()=>els['news-feed'].innerHTML;
(async()=>{
  // ── (1) star rounds: body stall, abort-ignoring and abortable body, malformed JSON, late completion, recovery
  for(const m of ['stall-body','abortable-body','bad-json']){mode=m;now+=61000;
    await within(V.refreshFlags(['AAA']),300,'star round stuck: '+m);
    assert(V.flagStatus().failures>=1,'failure not counted: '+m);}
  mode='late';now+=61000;const r=V.refreshFlags(['AAA']);await within(r,300,'late response kept round open');
  late();await wait(10);assert.strictEqual(V.star('AAA'),'','late response after the deadline was applied');
  mode='ok';now+=61000;await V.refreshFlags(['AAA']);
  assert(V.star('AAA').includes('★'),'no recovery after timeouts');assert.strictEqual(V.flagStatus().failures,0);
  // ── (1) panel: stalled body / malformed JSON show unavailable, not loading
  for(const [m,k] of [['stall-body','p1'],['bad-json','p2']]){mode=m;
    await within(V.load({key:k,symbol:k.toUpperCase()}),300,'panel stuck: '+m);
    assert(/unavailable/i.test(feed()),'panel not unavailable after '+m);}
  // ── (2) dashboard cadence: same card re-rendered every 5 ms with a 30 ms timeout → one request, then unavailable
  mode='hang';reqs=[];
  for(let i=0;i<12;i++){V.load({key:'a',symbol:'QQQ'});await wait(5);}
  assert.strictEqual(reqs.length,1,'same-card re-render started new requests: '+reqs.length);
  assert(/unavailable/i.test(feed()),'failure hidden by re-renders: '+feed().slice(0,80));
  // failure stays visible through ordinary renders (no loading flash, no new request inside 30 s)
  for(let i=0;i<4;i++){now+=5000;V.load({key:'a',symbol:'QQQ'});await wait(1);}
  assert.strictEqual(reqs.length,1,'retried within 30 s of a failure');assert(/unavailable/i.test(feed()));
  // retry after 30 s keeps the failure visible until it succeeds, then recovers
  mode='ok';now+=31000;await V.load({key:'a',symbol:'QQQ'});
  assert(feed().includes('QQQ filing'),'no recovery after failure');
  // ── (2) stock switch while a request is pending: old stock's response never shown
  mode='late';const pa=V.load({key:'s1',symbol:'OLD'});const releaseOld=late;
  mode='ok';await V.load({key:'s2',symbol:'NEW'});releaseOld();await pa;await wait(5);
  assert(feed().includes('NEW filing')&&!feed().includes('OLD filing'),'old stock response accepted after switch');
  console.log('Context timeout body/poll: 17 checks passed');
})().catch(e=>{console.error(e.message);process.exit(1);});
