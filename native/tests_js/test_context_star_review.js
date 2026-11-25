// Astra review of 20e3fba: (1) a failed flags request must also wait 60 s (no 5 s retry storm);
// (2) a cached star must disappear once its item leaves the 24 h window, even if refreshes fail;
// (3) more than 80 on-screen stocks are all covered (server caps 80 per request).
const assert=require('assert');
global.document={getElementById:()=>null};
let now=Date.parse('2026-11-16T05:00:00Z');Date.now=()=>now;
const reqs=[];let fail=true;
global.fetch=async url=>{reqs.push(decodeURIComponent(url));if(fail)throw Error('down');
  const syms=decodeURIComponent(url.split('symbols=')[1]).split(',');assert(syms.length<=80,'request over server cap');
  const flags={};for(const s of syms)if(s==='S000'||s==='S119')flags[s]={headline:s+' update',source:'NSE',
    published_at:new Date(now-60000).toISOString(),received_at:new Date(now-60000).toISOString(),count:1};
  return {ok:true,json:async()=>({flags})};};
const V=require('../web/native_context.js');
(async()=>{
  for(let i=0;i<6;i++){now+=5000;await V.refreshFlags(['AAA'],null);}
  assert.strictEqual(reqs.length,1,'failed request retried every 5 s: '+reqs.length+' requests in 30 s');
  now+=61000;await V.refreshFlags(['AAA'],null);assert.strictEqual(reqs.length,2,'retries after 60 s');
  fail=false;const many=Array.from({length:120},(_,i)=>'S'+String(i).padStart(3,'0'));
  now+=61000;reqs.length=0;await V.refreshFlags(many,null);
  assert(reqs.length>=2,'only one request for 120 symbols');
  assert(V.star('S119').includes('★'),'symbol beyond the first 80 never checked');
  assert(V.star('S000').includes('★'));
  fail=true;now+=25*3600000;
  assert.strictEqual(V.star('S000'),'','star outlived its 24 h window while refreshes failed');
  console.log('Context star review: 6 checks passed');
})().catch(e=>{console.error(e.message);process.exit(1);});
