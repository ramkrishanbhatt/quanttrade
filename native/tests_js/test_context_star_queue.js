// Astra REVIEW 1d5ad9f: one flags round per 60 s regardless of list changes or failures; symbols seen in the
// meantime are queued for the next round (never dropped); batches of 80; a failed batch does not lose the others.
const assert=require('assert');
global.document={getElementById:()=>null};
let now=Date.parse('2026-11-16T05:00:00Z');Date.now=()=>now;
let mode='fail',gate=null;const reqs=[];
const hit=s=>({headline:s+' update',source:'NSE',published_at:new Date(now-60000).toISOString(),received_at:new Date(now-60000).toISOString(),count:1});
global.fetch=async url=>{const syms=decodeURIComponent(url.split('symbols=')[1]).split(',');reqs.push(syms);
  assert(syms.length<=80,'batch over 80');
  if(gate)await gate;
  if(mode==='fail')throw Error('offline');
  if(mode==='partial'&&syms.includes('S000'))return {ok:false,json:async()=>({})};
  const flags={};for(const s of syms)flags[s]=hit(s);return {ok:true,json:async()=>({flags})};};
const V=require('../web/native_context.js');
const tick=()=>new Promise(r=>setImmediate(r));
(async()=>{
  // 1. changing list while failing: one request in 30 s (Astra's reproduction)
  for(let i=0;i<6;i++){now+=5000;await V.refreshFlags(['AAA',...Array.from({length:i},(_,j)=>'NEW'+j)]);}
  assert.strictEqual(reqs.length,1,'changed list bypassed the cooldown: '+reqs.length);
  assert.strictEqual(V.flagStatus().failures,1,'failure counted');
  // 2. queued symbols are all covered by the next round
  mode='ok';now+=60000;await V.refreshFlags(['AAA']);
  const round=reqs.slice(1).flat();
  for(const s of ['AAA','NEW0','NEW4'])assert(round.includes(s),'queued symbol dropped: '+s);
  assert(V.star('NEW4').includes('★'));assert.strictEqual(V.flagStatus().failures,0,'failures reset after success');
  // 3. additions/removals/reordering while a request is pending: no second request, next round has the latest additions
  let release;gate=new Promise(r=>release=r);now+=60000;reqs.length=0;
  const pending=V.refreshFlags(['BBB','AAA']);
  now+=5000;await V.refreshFlags(['CCC','AAA']);now+=5000;await V.refreshFlags(['AAA','CCC','DDD']);
  assert.strictEqual(reqs.length,1,'second request while one is pending');
  release();gate=null;await pending;await tick();
  now+=60000;reqs.length=0;await V.refreshFlags(['AAA']);
  const r3=reqs.flat();for(const s of ['CCC','DDD'])assert(r3.includes(s),'addition during pending request lost: '+s);
  // 4. more than 80 queued: batches of 80, all covered in one round; a failed batch keeps the other batch's results
  const many=Array.from({length:170},(_,i)=>'S'+String(i).padStart(3,'0'));
  mode='partial';now+=60000;reqs.length=0;await V.refreshFlags(many);
  assert.strictEqual(reqs.length,3,'170 symbols should be 3 batches, got '+reqs.length);
  assert(V.star('S169').includes('★'),'later batch lost after an earlier batch failed');
  assert.strictEqual(V.star('S000'),'','failed batch shows no star (unknown, not "no news")');
  assert.strictEqual(V.flagStatus().failures,1,'partial failure counted');
  console.log('Context star queue: 13 checks passed');
})().catch(e=>{console.error(e.message);process.exit(1);});
