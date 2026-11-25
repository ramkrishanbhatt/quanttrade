// A stalled request must never leave the star refresh or the context panel stuck (Astra RE_REVIEW_154e8e6 follow-up).
// Covers a fetch that ignores abort entirely (worst case) and one that honours AbortSignal.
const assert=require('assert');
function el(){let h='';return {get innerHTML(){return h;},set innerHTML(v){h=v;},set textContent(v){h=v;},get textContent(){return h;},querySelector:()=>null};}
const els={'native-spark-notes':el(),'news-feed':el()};
global.document={getElementById:id=>els[id]||null};
let now=Date.parse('2026-11-16T05:00:00Z');Date.now=()=>now;
let mode='hang',aborted=0;const reqs=[];
global.fetch=(url,opt)=>{reqs.push(url);
  if(mode==='hang')return new Promise(()=>{});                       // ignores abort completely
  if(mode==='abortable')return new Promise((_,rej)=>opt?.signal?.addEventListener('abort',()=>{aborted++;rej(Error('aborted'));}));
  const sym=(/symbols=([^&]+)/.exec(url)||[])[1];
  return Promise.resolve({ok:true,json:async()=>sym?{flags:{AAA:{headline:'AAA update',source:'NSE',published_at:new Date(now-60000).toISOString(),received_at:new Date(now-60000).toISOString(),count:1}}}:
    {company:[{headline:'AAA filing',source:'NSE',received_at:new Date(now).toISOString()}],macro:[],sources:{},fundamentals:{}}});};
const V=require('../web/native_context.js');
V.setRequestTimeout(30);
const wait=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{
  assert.strictEqual(V.requestTimeoutMs(),30);
  // 1. star round with a request that never settles: round ends, failure counted, not stuck busy
  const round=V.refreshFlags(['AAA']);
  await Promise.race([round,wait(500).then(()=>{throw Error('star refresh stuck on a stalled request');})]);
  assert.strictEqual(V.flagStatus().failures,1,'timeout counted as a failure');
  // 2. next round after the cooldown issues a new request and recovers
  mode='ok';now+=61000;await V.refreshFlags(['AAA']);
  assert.strictEqual(reqs.filter(u=>u.includes('flags')).length,2,'not stuck: a new round ran');
  assert(V.star('AAA').includes('★'));assert.strictEqual(V.flagStatus().failures,0);
  // 3. abortable fetch: the stalled request is actually aborted (no dangling connection)
  mode='abortable';now+=61000;await V.refreshFlags(['AAA']);
  assert.strictEqual(aborted,1,'stalled request not aborted');
  assert(V.star('AAA').includes('★'),'existing star kept on timeout');
  // 4. context panel: a stalled request shows "unavailable" instead of "loading" forever
  mode='hang';const p=V.load({key:'x',symbol:'BBB'});
  await Promise.race([p,wait(500).then(()=>{throw Error('context panel stuck loading');})]);
  assert(/unavailable/i.test(els['news-feed'].innerHTML),'panel still loading after timeout');
  // 5. cached panel + stalled refresh: keeps last items with the refresh-failed warning
  mode='ok';await V.load({key:'y',symbol:'AAA'});now+=31000;mode='hang';
  await Promise.race([V.load({key:'y',symbol:'AAA'}),wait(500).then(()=>{throw Error('cached panel refresh stuck');})]);
  assert(/refresh failed/i.test(els['news-feed'].innerHTML)&&els['news-feed'].innerHTML.includes('AAA filing'));
  console.log('Context timeout: 10 checks passed');
})().catch(e=>{console.error(e.message);process.exit(1);});
