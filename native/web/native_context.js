/* Cached Native-only context for BOTH Main/Core. Never changes cards' scores/states or sends broker actions. */
(function(root){
  'use strict';
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function link(v){try{const u=new URL(v);return u.protocol==='https:'&&!u.username&&!u.password?u.href:null;}catch(_){return null;}}
  function clock(v){if(!v||Number.isNaN(Date.parse(v)))return 'Unknown';return new Date(v).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'});}
  function headline(a){const u=link(a.url);return u?`<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(a.headline)}</a>`:esc(a.headline);}
  function item(a){return `<div class="news-item"><div class="news-body"><div class="news-hed">${headline(a)}</div>`+
    `<div class="news-meta">${esc(a.spark_note||'CONTEXT')} · ${esc(a.source)} · Published ${clock(a.published_at)} · First received ${clock(a.received_at)}<br>`+
    `${esc(a.timing||'CURRENT CONTEXT ONLY')} · ${a.expired?'EXPIRED / HISTORICAL':'Within context window'} · Sentiment / price impact UNKNOWN</div>`+
    (a.mapping?`<div class="news-meta">Mapping: ${esc(a.mapping)}</div>`:'')+'</div></div>';}
  function sections(v){
    const company=[...(v.upstox||[]),...(v.company||[])],macro=v.macro||[];
    const notes=company.filter(x=>!x.expired).slice(0,2);
    const full=v.capacity?.reached?`<div class="native-spark-note td-warn">⚠ CONTEXT CACHE CAPACITY REACHED (${esc(v.capacity.rows)}/${esc(v.capacity.max_rows)}) · new filings are not being stored; missing items are UNKNOWN</div>`:'';
    const spark=full+(notes.length?notes.map(x=>`<div class="native-spark-note">⚡ <b>${esc(x.spark_note||'COMPANY CONTEXT')}</b> · ${headline(x)}<small> ${esc(x.timing||'CURRENT CONTEXT ONLY')} · no score or trade change</small></div>`).join(''):
      '<div class="native-spark-note">Company catalyst: UNKNOWN · no current matched item in sampled feeds</div>');
    const health=Object.entries(v.sources||{}).map(([k,s])=>`<div class="news-meta">${esc(s.source||k)}: ${esc(v.refresh_failed?'last known '+s.status+' (refresh failed)':s.status)} · last success ${clock(s.last_success)} · latest publication ${clock(s.latest_publication)}${s.unresolved_symbols?` · ${esc(s.unresolved_symbols)} unmatched companies`:''}</div>`).join('');
    const failed=v.refresh_failed?`<p class="td-warn">⚠ Context refresh failed at ${clock(v.refresh_failed)} · showing items cached at ${clock(v.cached_at)} · feed health below is NOT current</p>`:'';
    const html=failed+`<p class="td-warn">CONTEXT ONLY · ${esc(v.coverage_note||'Limited feeds; not complete market coverage.')}<br>Sentiment and directional impact are unverified. News does not override a technical block.</p>`+
      `<div class="csect-title">Company headlines / official filings</div>${company.length?company.map(item).join(''):'No matched company context cached; not proof of no news.'}`+
      `<div class="csect-title">Fundamentals</div><p>${esc(v.fundamentals?.status||'UNKNOWN')} · ${esc(v.fundamentals?.note||'Numeric facts not loaded')}</p>`+
      `<div class="csect-title">Global / energy / weather / policy context</div><p>General context only; no automatic attribution to this stock.</p>${macro.length?macro.map(item).join(''):'No relevant macro items cached.'}`+
      `<details><summary>Native sources and coverage</summary><p>Upstox News: ${esc(v.upstox_status?.status||'UNKNOWN')}</p>${health}<p>Browser / Chartink dependency: none for this context panel.</p></details>`;
    return {spark,html};
  }
  // Stale-while-revalidate: the dashboard re-renders every 5 s, so unchanged context is never rewritten (open
  // <details>, scroll and screen-reader focus survive), cached context stays visible while it is refreshed, and the
  // "loading" note appears only when nothing is cached for the selection (CLAUDE_REVIEW F4).
  // Every context/star request is bounded by ONE deadline covering fetch, status check AND the JSON body read:
  // aborted where AbortController exists, and given up on regardless (Promise.race), so a request or body that
  // ignores abort can never leave the panel or star rounds stuck. A late completion after the deadline is ignored.
  let timeoutMs=10000;
  function timedJson(url){
    const ctl=typeof AbortController!=='undefined'?new AbortController():null;let timer;
    const limit=new Promise((_,rej)=>{timer=setTimeout(()=>{try{ctl?.abort();}catch(_){}rej(Error('Context request timed out'));},timeoutMs);});
    const work=(async()=>{const r=await fetch(url,{cache:'no-store',...(ctl?{signal:ctl.signal}:{})});
      if(!r.ok)throw Error('Context unavailable');return await r.json();})();
    work.catch(()=>{});  // a late rejection after the deadline is not an unhandled error
    return Promise.race([work,limit]).finally(()=>clearTimeout(timer));
  }
  const cache=new Map(),last={spark:null,html:null};let selection=null,request=0;
  function put(el,k,html){if(!el||last[k]===html)return;const open=el.querySelector?.('details')?.open;el.innerHTML=html;last[k]=html;
    if(open){const d=el.querySelector?.('details');if(d)d.open=true;}}
  function show(v){const p=sections(v);put(document.getElementById('native-spark-notes'),'spark',p.spark);put(document.getElementById('news-feed'),'html',p.html);}
  // entry: the paper/declared POSITION entry time only. A candidate has no entry, so its context is current only (F6).
  // The dashboard re-renders every 5 s: a pending request for the same card/stock/entry is reused (never superseded),
  // only a real selection or entry change invalidates it, and a failure stays visible for 30 s before one retry,
  // keeping "unavailable"/"refresh failed" on screen (no "loading" flash) until that retry succeeds.
  const failedAt=new Map();let pending=null;
  const UNAVAILABLE={company:[],macro:[],sources:{},coverage_note:'Native context unavailable. Technical monitoring is unchanged.',
    fundamentals:{status:'UNKNOWN',note:'No verified facts available'},upstox_status:{status:'UNKNOWN'}};
  const failedView=(old,f)=>old?{...old.value,refresh_failed:new Date(f).toISOString(),cached_at:new Date(old.at).toISOString()}:UNAVAILABLE;
  function load(c,entry){
    const id=c?.key||null;
    const spark=document.getElementById('native-spark-notes');
    if(!c?.symbol){selection=id;request++;pending=null;if(spark){spark.textContent='';last.spark=null;}return Promise.resolve();}
    entry=entry||'';const key=c.symbol+'|'+entry,rk=id+'|'+key;
    if(pending&&pending.rk===rk)return pending.promise;
    selection=id;const token=++request;pending=null;
    const old=cache.get(key),f=failedAt.get(key);
    if(old&&!f&&Date.now()-old.at<30000){show(old.value);return Promise.resolve();}
    if(f&&Date.now()-f<30000){show(failedView(old,f));return Promise.resolve();}
    if(f||old)show(f?failedView(old,f):old.value);
    else{const news=document.getElementById('news-feed');
      if(spark){spark.textContent='Company context loading from Native cache…';last.spark=null;}
      if(news){news.innerHTML='<p class="news-meta">Loading '+esc(c.symbol)+' context from the Native cache…</p>';last.html=null;}}
    const url='/api/context?symbol='+encodeURIComponent(c.symbol)+(entry?'&entry_time='+encodeURIComponent(entry):'');
    const promise=(async()=>{
      try{const value=await timedJson(url);
        if(selection!==id||token!==request)return;
        failedAt.delete(key);cache.delete(key);cache.set(key,{at:Date.now(),value});if(cache.size>100)cache.delete(cache.keys().next().value);show(value);
      }catch(_){if(selection!==id||token!==request)return;
        const at=Date.now();failedAt.set(key,at);if(failedAt.size>100)failedAt.delete(failedAt.keys().next().value);
        show(failedView(cache.get(key),at));
      }finally{if(pending&&pending.token===token)pending=null;}
    })();
    pending={rk,token,promise};return promise;
  }
  // ── Card news star: newest company item (last 24 h) per symbol from /api/context/flags (local caches only).
  // Hover/focus shows a flash box with the headline. Sentiment is not classified: a star means "update", never "good".
  const flags=new Map(),queue=new Set();let flagsAt=-Infinity,flagsBusy=false,flagFailures=0;
  const fresh=f=>{const t=Date.parse(f.received_at);return !Number.isNaN(t)&&Date.now()-t<3600000;};
  // the 24 h window is enforced here too, so a cached star expires even while refreshes fail
  const live=f=>{const t=Date.parse(f?.published_at||f?.received_at);return !Number.isNaN(t)&&Date.now()-t<24*3600000;};
  function star(sym){const f=flags.get(sym);if(!live(f))return '';
    return `<span class="ctx-star${fresh(f)?' ctx-new':''}" data-ctx-sym="${esc(sym)}" title="${esc(f.headline)}" aria-label="Company update: ${esc(f.headline)}">★</span>`;}
  function flashHtml(sym){const f=flags.get(sym);if(!live(f))return '';
    return `<div class="ctx-flash-body"><span class="ctx-flash-icon" aria-hidden="true">⇅</span><div><div class="ctx-flash-hed">${esc(f.headline)}</div>`+
      `<div class="ctx-flash-meta">${esc(sym)} · ${esc(f.spark_note||'COMPANY UPDATE')} · ${esc(f.source)} · Published ${clock(f.published_at)} · Received ${clock(f.received_at)}${f.count>1?' · +'+esc(f.count-1)+' more':''}</div>`+
      `<div class="ctx-flash-meta">Context only · sentiment not classified · no score or trade change${link(f.url)?' · click the card, then News for the source link':''}</div></div></div>`;}
  // One round per 60 s, whatever the on-screen list does and whether the last round failed (no retry storm).
  // Symbols seen between rounds are queued (never dropped) and all covered by the next round, in batches of 80
  // (the server cap). A failed batch is re-queued and counted; the other batches still apply.
  async function refreshFlags(symbols,onChange){
    for(const s of symbols||[])if(s)queue.add(s);
    if(!queue.size||flagsBusy||Date.now()-flagsAt<60000)return;
    const list=[...queue].sort();queue.clear();
    flagsBusy=true;flagsAt=Date.now();let changed=false,failed=false;
    try{for(let i=0;i<list.length;i+=80){const part=list.slice(i,i+80);
        try{const got=(await timedJson('/api/context/flags?symbols='+encodeURIComponent(part.join(',')))).flags||{};
          for(const s of part){const a=JSON.stringify(flags.get(s)||null),b=JSON.stringify(got[s]||null);if(a!==b){changed=true;if(got[s])flags.set(s,got[s]);else flags.delete(s);}}
        }catch(_){failed=true;for(const s of part)queue.add(s);/* unknown, never "no news"; retried next round */}}
    }finally{flagFailures=failed?flagFailures+1:0;flagsBusy=false;if(changed&&onChange)onChange();}
  }
  function flagStatus(){return {failures:flagFailures,last_attempt:Number.isFinite(flagsAt)?new Date(flagsAt).toISOString():null,queued:queue.size};}
  // one floating flash box for every star (outside scrolling lists, so it is never clipped)
  if(typeof document!=='undefined'&&document.addEventListener){
    let box=null;
    const hide=()=>{if(box)box.style.display='none';};
    const open=e=>{const st=e.target.closest?.('.ctx-star');if(!st){if(e.type==='mouseover'||e.type==='focusin')hide();return;}
      if(!box){box=document.createElement('div');box.id='ctx-flash';box.setAttribute('role','tooltip');document.body.appendChild(box);}
      box.innerHTML=flashHtml(st.dataset.ctxSym);box.style.display='block';
      const r=st.getBoundingClientRect(),w=Math.min(420,window.innerWidth-16);box.style.width=w+'px';
      box.style.left=Math.max(8,Math.min(r.left-12,window.innerWidth-w-8))+'px';
      const below=r.bottom+8,h=box.offsetHeight;box.style.top=(below+h>window.innerHeight?Math.max(8,r.top-h-8):below)+'px';};
    document.addEventListener('mouseover',open);document.addEventListener('focusin',open);
    document.addEventListener('scroll',hide,true);document.addEventListener('keydown',e=>{if(e.key==='Escape')hide();});
  }
  const api={sections,load,star,flashHtml,refreshFlags,flagStatus,
    setRequestTimeout:ms=>{if(Number.isFinite(ms)&&ms>0)timeoutMs=ms;},requestTimeoutMs:()=>timeoutMs};root.NativeContextView=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
