// CLAUDE_REVIEW F3 (card-level capacity), F4 (5 s refresh must not rewrite/collapse/flash), F6 (entry only for a position).
const assert=require('assert');
function el(){let h='',writes=0;const d={open:false};return {get innerHTML(){return h;},set innerHTML(v){h=v;writes++;d.open=false;},
  set textContent(v){h=v;writes++;},get textContent(){return h;},get writes(){return writes;},querySelector:s=>s==='details'?d:null,details:d};}
const els={'native-spark-notes':el(),'news-feed':el()};
global.document={getElementById:id=>els[id]||null};
const urls=[];let now=1e9;const realNow=Date.now;Date.now=()=>now;
const payload={company:[],macro:[],sources:{},upstox_status:{status:'OK'},fundamentals:{status:'UNKNOWN',note:'n'}};
global.fetch=async url=>{urls.push(url);return {ok:true,json:async()=>payload};};
const V=require('../web/native_context.js');
const tick=()=>new Promise(r=>setImmediate(r));
(async()=>{
  const c={key:'gem:1',symbol:'TESTCO',entry_time:'2026-11-14T03:00:00Z',first_qualified_at:'2026-11-14T03:00:00Z'};
  // F6: a candidate without a paper position sends no entry time
  await V.load(c);await tick();
  assert(!urls[0].includes('entry_time'),'F6: candidate call/qualification time sent as entry: '+urls[0]);
  await V.load(c,'2026-11-14T03:05:00Z');await tick();
  assert(urls[1].includes('entry_time=2026-11-14T03%3A05%3A00Z'),'F6: paper entry time must be sent');
  // F4: repeated 5 s refreshes of the same selection: no rewrite, details stay open, no "loading" flash after expiry
  const news=els['news-feed'],spark=els['native-spark-notes'];
  const w=news.writes,ws=spark.writes;news.details.open=true;
  for(let i=0;i<8;i++){now+=5000;await V.load(c,'2026-11-14T03:05:00Z');await tick();}
  assert.strictEqual(news.writes,w,'F4: unchanged context rewrote #news-feed');
  assert.strictEqual(spark.writes,ws,'F4: spark flashed or was rewritten');
  assert(news.details.open,'F4: sources <details> collapsed');
  assert(urls.length>2,'cache expiry still revalidates in the background');
  // changed content rewrites once and keeps the sources panel open
  payload.upstox_status={status:'UNAVAILABLE'};now+=31000;news.details.open=true;
  await V.load(c,'2026-11-14T03:05:00Z');await tick();
  assert.strictEqual(news.writes,w+1);assert(news.details.open,'F4: open state lost on content change');
  // F3: capacity reached is visible on the card, not only in collapsed health
  const s=V.sections({...payload,capacity:{rows:20000,max_rows:20000,reached:true}});
  assert(/CAPACITY REACHED/.test(s.spark),'F3: capacity not on card');
  Date.now=realNow;console.log('Native context refresh: F3/F4/F6 checks passed');
})().catch(e=>{console.error(e.message);process.exit(1);});
