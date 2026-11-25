// Card chart lifecycle in a stub DOM: a failed or late load never leaves another symbol's chart on screen,
// failures retry with backoff, every timeframe refreshes while the tab is visible, the HTTP cache is bounded.
const assert=require('assert'),fs=require('fs'),vm=require('vm'),path=require('path');
const file=path.join(__dirname,'../web/card_chart.js');
const src=fs.readFileSync(file,'utf8').replace('})(globalThis);',
 'root.__t={draw,cfg,cache,CACHE_MAX,setRender:f=>{render=f;},setChart:x=>{chart=x;},getChart:()=>chart};})(globalThis);');
function env(){
 const node=()=>({textContent:'',innerHTML:'',style:{},classList:{contains:()=>true},querySelectorAll:()=>[]});
 const els={'qcc-host':node(),'qcc-note':node(),'qcc-sym':node(),'qcc-legend':node(),'qcc-chips':node(),'cv-chart':node()};
 const ctx={console,selected:{symbol:'PATANJALI',key:'k1'},localStorage:{getItem:()=>null},location:{port:'8788'},LightweightCharts:{},
  timers:[],setTimeout(fn,d){ctx.timers.push(d);return ctx.timers.length;},clearTimeout(){},
  document:{readyState:'loading',hidden:false,addEventListener(){},getElementById:id=>els[id]}};
 ctx.fetch=async u=>ctx.respond(decodeURIComponent(/symbol=([^&]+)/.exec(u)[1]),/tf=(\w+)/.exec(u)[1]);
 vm.createContext(ctx);vm.runInContext(src,ctx);
 const rendered=[];ctx.__t.setRender((host,bars,piv,card,sym)=>{rendered.push(sym);ctx.__t.setChart({remove(){ctx.removed.push(sym);}});});
 ctx.removed=[];ctx.__t.cfg.tf='1d';ctx.__t.cfg.ind.piv.on=false;
 const ok=sym=>({json:async()=>({symbol:sym,bars:[{t:0,o:1,h:1,l:1,c:1}],source:'fixture'})});
 return {ctx,els,rendered,ok};
}
let n=0;const check=(c,m)=>{assert(c,m);n++;};
(async()=>{
 // 1. PATANJALI loads; WELSPUNLIV then fails: old canvas removed at once, legend names the new symbol, retry scheduled.
 {const {ctx,els,rendered,ok}=env();ctx.respond=ok;await ctx.__t.draw(true);
  check(rendered[0]==='PATANJALI'&&ctx.timers.pop()===120000,'daily chart refreshes every 2 minutes');
  ctx.selected={symbol:'WELSPUNLIV',key:'k2'};ctx.respond=async()=>{throw Error('offline');};await ctx.__t.draw(true);
  check(ctx.removed.includes('PATANJALI')&&ctx.__t.getChart()===null,'previous symbol chart removed on failed switch');
  check(/WELSPUNLIV/.test(els['qcc-legend'].innerHTML)&&!/PATANJALI/.test(els['qcc-legend'].innerHTML),'legend shows the new symbol only');
  check(els['qcc-chips'].innerHTML==='','chips cleared');
  check(ctx.timers.pop()===5000,'first retry after 5 s');
  await ctx.__t.draw(true);check(ctx.timers.pop()===10000,'backoff doubles');
  // 2. Recovery: the retry succeeds and draws WELSPUNLIV; backoff resets.
  ctx.respond=ok;await ctx.__t.draw(true);check(rendered.pop()==='WELSPUNLIV'&&ctx.timers.pop()===120000,'recovers and resumes refresh');}
 // 3. Same symbol refresh fails: chart kept but dimmed and labelled STALE with the time.
 {const {ctx,els,ok}=env();ctx.respond=ok;await ctx.__t.draw(true);ctx.__t.cache.clear();ctx.respond=async()=>{throw Error('offline');};await ctx.__t.draw(true);
  check(ctx.removed.length===0&&els['qcc-host'].style.opacity==='.35'&&/^STALE/.test(els['qcc-note'].textContent),'same-symbol failure dims and marks stale');}
 // 4. A slow response for the old selection is discarded when the user has moved on.
 {const {ctx,rendered,ok}=env();let release;ctx.respond=sym=>sym==='PATANJALI'?new Promise(r=>{release=()=>r(ok(sym));}):ok(sym);
  const first=ctx.__t.draw(true);ctx.selected={symbol:'WELSPUNLIV',key:'k2'};await ctx.__t.draw(true);release();await first;
  check(rendered.join()==='WELSPUNLIV','late PATANJALI response not rendered');}
 // 5. A response carrying another symbol is rejected.
 {const {ctx,rendered,ok}=env();ctx.respond=()=>ok('OTHER');await ctx.__t.draw(true);check(rendered.length===0,'mismatched response symbol rejected');}
 // 5b. Auto-refresh with unchanged data does not rebuild the chart (no flash); new data rebuilds it.
 {const {ctx,rendered,ok}=env();ctx.respond=ok;await ctx.__t.draw(true);ctx.__t.cache.clear();await ctx.__t.draw(true);
  check(rendered.length===1&&ctx.removed.length===0&&ctx.timers.pop()===120000,'unchanged refresh keeps the chart and still schedules');
  ctx.__t.cache.clear();ctx.respond=sym=>({json:async()=>({symbol:sym,bars:[{t:0,o:1,h:1,l:1,c:1},{t:86400,o:1,h:2,l:1,c:2}],source:'fixture'})});
  await ctx.__t.draw(true);check(rendered.length===2,'new bar rebuilds');}
 // 5c. Same-data recovery after a failed refresh clears the STALE warning; corrections anywhere in the inputs rebuild.
 {const {ctx,els,rendered}=env();const two=(c0,piv)=>sym=>({json:async()=>({symbol:sym,bars:[{t:0,o:1,h:1,l:1,c:c0},{t:86400,o:1,h:2,l:1,c:2}],source:'fixture'})});
  ctx.respond=two(1);await ctx.__t.draw(true);
  ctx.__t.cache.clear();ctx.respond=async()=>{throw Error('offline');};await ctx.__t.draw(true);check(/^STALE/.test(els['qcc-note'].textContent),'stale shown');
  ctx.__t.cache.clear();ctx.respond=two(1);await ctx.__t.draw(true);
  check(rendered.length===1&&!/STALE|Retrying/.test(els['qcc-note'].textContent)&&els['qcc-host'].style.opacity==='','same-data recovery clears the warning without a rebuild');
  ctx.__t.cache.clear();ctx.respond=two(1.5);await ctx.__t.draw(true);check(rendered.length===2,'corrected earlier candle rebuilds');
  ctx.__t.cfg.ind.piv.on=true;ctx.__t.cache.clear();let piv=100;
  ctx.respond=sym=>({json:async()=>({symbol:sym,bars:[{t:0,o:1,h:1,l:1,c:1.5},{t:86400,o:1,h:2,l:1,c:2}],source:'fixture'})});
  ctx.__t.cfg.tf='1w';const pv=ctx.respond;ctx.respond=(sym,tf)=>tf==='1d'?{json:async()=>({symbol:sym,bars:[{t:0,o:1,h:piv,l:1,c:1}],source:'d'})}:pv(sym,tf);
  await ctx.__t.draw(true);const n0=rendered.length;ctx.__t.cache.clear();piv=101;await ctx.__t.draw(true);check(rendered.length===n0+1,'changed pivot source bars rebuild');
  ctx.__t.cache.clear();await ctx.__t.draw(true);check(rendered.length===n0+1,'unchanged pivot inputs do not rebuild');
  ctx.selected={...ctx.selected,entry_time:'1970-01-02T00:00:00Z'};ctx.__t.cache.clear();await ctx.__t.draw(true);check(rendered.length===n0+2,'changed card marker time rebuilds');}
 // 6. Hidden tab: no timers. 7. Cache bounded across many symbols.
 {const {ctx,ok}=env();ctx.respond=ok;ctx.document.hidden=true;await ctx.__t.draw(true);check(ctx.timers.length===0,'no refresh while the tab is hidden');}
 {const {ctx,ok}=env();ctx.respond=ok;for(let i=0;i<30;i++){ctx.selected={symbol:'S'+i,key:'k'+i};await ctx.__t.draw(true);}
  check(ctx.__t.cache.size<=ctx.__t.CACHE_MAX,'client cache bounded at '+ctx.__t.CACHE_MAX);}
 console.log('card chart lifecycle: '+n+' checks passed');
})().catch(e=>{console.error(e);process.exit(1);});
