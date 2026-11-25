// Card news star + hover flash (display only), and two context-panel fixes (Astra 14 Nov): previous stock's headlines
// must not stay visible while another stock loads; a failed refresh must not keep showing cached "OK" health.
const assert=require('assert');
function el(){let h='';return {get innerHTML(){return h;},set innerHTML(v){h=v;},set textContent(v){h=v;},get textContent(){return h;},querySelector:()=>null};}
const els={'native-spark-notes':el(),'news-feed':el()};
global.document={getElementById:id=>els[id]||null};
let now=2e12;Date.now=()=>now;
const calls=[];let flagBody={flags:{}},ctxOk=true;
global.fetch=async url=>{calls.push(url);
  if(url.startsWith('/api/context/flags'))return {ok:true,json:async()=>JSON.parse(JSON.stringify(flagBody))};
  if(!ctxOk)return {ok:false,json:async()=>({})};
  const sym=/symbol=([^&]+)/.exec(url)[1];
  return {ok:true,json:async()=>({company:[{headline:sym+' filing',source:'NSE',received_at:'2026-11-16T04:00:00Z',published_at:'2026-11-16T03:59:00Z',spark_note:'X'}],macro:[],sources:{nse:{status:'OK',source:'NSE'}},upstox_status:{status:'OK'},fundamentals:{}})};};
const V=require('../web/native_context.js');
const tick=()=>new Promise(r=>setImmediate(r));
(async()=>{
  assert.strictEqual(V.star('IIFL'),'','no star before any flag is known');
  let changes=0;const onChange=()=>changes++;
  flagBody={flags:{IIFL:{headline:'IIFL board approves <b>fundraise</b>',source:'Upstox',url:'javascript:x',spark_note:'COMPANY HEADLINE',
    published_at:new Date(now-10*60000).toISOString(),received_at:new Date(now-9*60000).toISOString(),count:2,sentiment:'UNKNOWN'}}};
  await V.refreshFlags(['IIFL','TCS','IIFL'],onChange);await tick();
  assert.strictEqual(calls.filter(u=>u.includes('flags')).length,1);
  assert(calls[0].includes('symbols=IIFL%2CTCS')||calls[0].includes('symbols=IIFL,TCS'),'deduplicated symbol list: '+calls[0]);
  assert.strictEqual(changes,1,'new flag triggers one re-render');
  const s=V.star('IIFL');
  assert(s.includes('★')&&s.includes('data-ctx-sym="IIFL"'),'star rendered');
  assert(s.includes('ctx-new'),'item received within the hour pulses');
  assert(!s.includes('<b>'),'headline escaped in the star');
  assert.strictEqual(V.star('TCS'),'','no star without an item');
  const f=V.flashHtml('IIFL');
  assert(f.includes('IIFL board approves &lt;b&gt;fundraise&lt;/b&gt;'),'flash headline escaped');
  assert(/not classified/i.test(f)&&/no score or trade change/i.test(f),'flash says context only, not good/bad');
  assert(!f.includes('javascript:'),'unsafe link dropped');
  assert(f.includes('+1 more'),'count of further updates shown');
  // throttled: same symbols within 60 s → no request; unchanged after 60 s → no re-render
  await V.refreshFlags(['IIFL','TCS'],onChange);await tick();
  assert.strictEqual(calls.filter(u=>u.includes('flags')).length,1,'refresh throttled to 60 s');
  now+=61000;await V.refreshFlags(['IIFL','TCS'],onChange);await tick();
  assert.strictEqual(changes,1,'unchanged flags do not re-render');
  now+=61*60000;assert(!V.star('IIFL').includes('ctx-new'),'pulse stops after an hour');
  // Astra fix 1: switching stocks never leaves the previous stock's headlines visible
  await V.load({key:'a',symbol:'AAA'});await tick();
  assert(els['news-feed'].innerHTML.includes('AAA filing'));
  ctxOk=true;const p=V.load({key:'b',symbol:'BBB'});
  assert(!els['news-feed'].innerHTML.includes('AAA filing'),'previous stock headlines shown while loading another');
  await p;await tick();assert(els['news-feed'].innerHTML.includes('BBB filing'));
  // Astra fix 2: failed refresh keeps last items but says so and does not claim feeds are OK
  now+=31000;ctxOk=false;await V.load({key:'b',symbol:'BBB'});await tick();
  const h=els['news-feed'].innerHTML;
  assert(h.includes('BBB filing'),'last good items kept');
  assert(/refresh failed/i.test(h),'failure is visible');
  assert(!/: OK ·/.test(h),'cached OK health not shown after a failed refresh');
  console.log('Context star: 22 checks passed');
})().catch(e=>{console.error(e.message);process.exit(1);});
