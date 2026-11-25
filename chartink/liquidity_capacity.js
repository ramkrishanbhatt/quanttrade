/* Modelled whole-share liquidity ceiling on every card, in BOTH apps (LIQCAP_V1_RESEARCH, display only, 18 Nov 2026).
   One service: Native /api/capacity (qtn/liquidity_capacity.py). Chartink fetches the same endpoint (CORS), so both apps
   show the SAME instrument ceiling. This file is byte-identical in quanttrade_next/web and chrome_capture_test.
   Every card keeps three things apart:
     recorded quantity  : the frozen benchmark (100 / captured average) — never changed, never floored, never rewritten
     modelled ceiling   : whole-lot liquidity ceiling for the card's horizon window — research estimate, cash excluded
     maximum child slice: UNKNOWN until depth, broker limit, impact allowance and eligibility are verified
   One ceiling per instrument, shared by every card and rule in both apps; it is never added up across cards.
   Missing data -> UNKNOWN with the reason. Unknown horizon is never defaulted to intraday. Not a fill, order or sizing rule. */
(function(root){
const esc=v=>String(v==null?'':v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt=n=>Number(n).toLocaleString('en-IN',{maximumFractionDigits:0});
const qfmt=n=>Number(n).toLocaleString('en-IN',{maximumFractionDigits:2});
const hm=t=>{const d=new Date(t);return isNaN(d)?'—':d.toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata',hour12:false,hour:'2-digit',minute:'2-digit'});};
const ARM={intraday_long:'intraday',intraday_short:'intraday',delivery_long:'delivery',delivery_unverified:'delivery',weekly_long:'delivery'};
const HNAME={intraday:'intraday · 5-min window',delivery:'multi-day · 30-min window'};
const state={base:'',cache:{},policy:null,fetchedAt:null,error:null,localRefs:{},open:new Set(),includeLocal:false,seq:0,errSeq:0};
const MAX_AGE_MS=5*60e3;   // a row not re-received within 5 min is LAST-KNOWN, never CURRENT (recomputed on every render)
const SKEW_MS=60e3;        // clock-skew allowance for an estimate time slightly ahead of this browser's clock
const PROXY='volume proxy: last-20-bar median capped by the last bar (exit also P25 of held bars); 30-min = 6 x one 5-min bar; not the 20-session time-of-day profile';
const EXPORT_BASIS='CURRENT VOLUME PROXY at render time; not entry-time sizing; not the 20-session time-of-day profile';

function configure(o){Object.assign(state,o||{});}
/** Card horizons from the app's own horizon metadata (ArmTiles, with Chartink's resolver installed). null = unknown. */
function horizonsOf(r,arm){
  const at=arm||(typeof ArmTiles!=='undefined'?ArmTiles:null);
  let arms=[];try{arms=at?at.horizons(r):[];}catch(_){arms=[];}
  const hs=[...new Set(arms.map(a=>ARM[a]).filter(Boolean))];
  return hs.length?hs:null;
}
/** Fetch ceilings for the symbols on screen. ONE deadline bounds the whole round (fetch, headers, JSON, every batch),
    even when cancellation is missing or ignored. Each round has a sequence number: an older round can never overwrite
    or stale-mark data from a newer one. A failed round marks only its own symbols last-known. */
function deadline(p,ms){let t;const to=new Promise((_,rej)=>{t=setTimeout(()=>{const e=Error('deadline');e.name='AbortError';rej(e);},ms);});
  return Promise.race([p,to]).finally(()=>clearTimeout(t));}
async function refresh(symbols,o={}){
  const f=o.fetch||state.fetch||(root.fetch?root.fetch.bind(root):null),uniq=[...new Set((symbols||[]).filter(Boolean))].sort();
  if(!f||!uniq.length)return state;
  const seq=++state.seq,ms=o.timeoutMs||2500;
  const ctl=typeof AbortController!=='undefined'?new AbortController():null;
  const round=async()=>{const rows={},missing={};let policy=null;
    for(let i=0;i<uniq.length;i+=200){
      const r=await f(state.base+'/api/capacity?symbols='+encodeURIComponent(uniq.slice(i,i+200).join(',')),{cache:'no-store',signal:ctl?ctl.signal:undefined});
      if(!r||r.ok===false)throw Error('HTTP '+(r&&r.status));
      const d=await r.json();Object.assign(rows,d.rows||{});Object.assign(missing,d.not_available||{});policy=d.policy||policy;
    }return {rows,missing,policy};};
  try{
    const {rows,missing,policy}=await deadline(round(),ms);
    const at=Date.now();
    for(const s of uniq){const c=state.cache[s];if(c&&c.seq>seq)continue;   // a newer round already answered
      state.cache[s]=rows[s]?{row:rows[s],receivedAt:at,seq}:{missing:missing[s]||'no capacity row returned',receivedAt:at,seq};}
    if(seq>=state.errSeq){state.error=null;state.errSeq=seq;}
    if(seq===state.seq||!state.policy)state.policy=policy||state.policy;state.fetchedAt=o.now||at;
  }catch(e){
    if(ctl)try{ctl.abort();}catch(_){}
    for(const s of uniq){const c=state.cache[s];if(c&&(c.seq||0)<seq)c.failedSeq=Math.max(c.failedSeq||0,seq);}
    const newer=Object.values(state.cache).some(c=>c&&c.seq>seq);
    if(seq>state.errSeq&&!newer){state.errSeq=seq;state.error=(e&&e.name==='AbortError')?'capacity service timed out':'capacity service unavailable ('+((e&&e.message)||'error')+')';}
  }
  return state;
}
function setLocalRefs(map){state.localRefs=map||{};state.includeLocal=true;}
function refsFor(sym,row){const n=(row&&row.native_refs)||[],l=state.includeLocal?(state.localRefs[sym]||[]):[];return n.concat(l);}
function entryOf(sym){return sym?state.cache[sym]:null;}
/** MAST holding: the record's own metadata first. Only a not-yet-entered SIGNAL row may take it from the published MAST
    rule (long = weekly; short = same-session only when the view's rule says so). A lifecycle without its own holding is
    never guessed from today's config: null (unverified). */
function mastHolding(view,side,rec){
  if(rec&&rec.holding)return rec.holding;
  if(rec&&!rec.signal_only&&rec.entry_status==null)return null;
  if(side==='long')return 'MULTI_DAY_WEEKLY';
  return side==='short'&&/SAME-SESSION short/.test(String(((view||{}).rule||{}).short||''))?'INTRADAY_SAME_SESSION':null;
}
/** Why a cached row is not current, recomputed at render time (never trusted from the cache alone). */
function staleWhy(e,row,now){
  if(row.stale)return row.stale_reason||'server flagged stale bars/feed';
  if(e.failedSeq&&e.failedSeq>(e.seq||0))return 'latest refresh failed';
  // the estimate's OWN time and the receive time are checked independently: receipt never makes old evidence current
  const src=row.as_of==null||row.as_of===''?NaN:Date.parse(row.as_of);
  if(row.as_of==null||row.as_of==='')return 'estimate time missing';
  if(!isFinite(src))return 'estimate time unreadable ('+String(row.as_of).slice(0,40)+')';
  if(src-now>SKEW_MS)return 'estimate time is in the future ('+hm(src)+'; beyond '+SKEW_MS/1e3+' s clock-skew allowance)';
  const sAge=now-src;if(sAge>MAX_AGE_MS)return 'estimate as of '+hm(src)+' is '+Math.round(sAge/60e3)+' min old';
  if(e.receivedAt!=null){const rAge=now-e.receivedAt;if(!isFinite(rAge))return 'receive time unknown';
    if(rAge>MAX_AGE_MS)return 'not refreshed for '+Math.round(rAge/60e3)+' min';}
  return null;
}
/** {hs, rows:[{h, q, status, reason, binding}], stale, missing} for one card. Pure on the cache. */
function resolve(r,o={}){
  const sym=r&&r.symbol,e=entryOf(sym);let hs=o.horizons||horizonsOf(r);
  if(o.unavailable)return {sym,hs,unavailable:o.unavailable};
  if(r&&/^MAST_/.test(String(r.strategy||r.rules_version||''))){   // MAST: the lifecycle's own holding decides the window
    const hold=r.holding;
    if(r.side==='short'){
      if(hold==='INTRADAY_SAME_SESSION')hs=['intraday'];
      else return {sym,hs,unavailable:hold?'MAST short holding '+hold+': no overnight cash-short route (simulation only, not given a ceiling)':
        'MAST short holding not verified (no holding metadata): same-day vs overnight unknown'};
    }else if(r.side==='long')hs=(!hold||hold==='MULTI_DAY_WEEKLY')?['delivery']:null;
  }
  if(!e)return {sym,hs,unavailable:state.error||'capacity not loaded yet'};
  if(e.missing)return {sym,hs,unavailable:e.missing};
  const row=e.row,lst=(hs||['intraday','delivery']).map(h=>{const x=(row.horizons||{})[h]||{};
    return {h,q:Number.isInteger(x.liquidity_ceiling)?x.liquidity_ceiling:null,status:x.status||'UNKNOWN',reason:x.reason||x.error||(x.missing&&x.liquidity_ceiling==null?'missing '+x.missing.join(', '):''),binding:x.binding||[],x};});
  const why=staleWhy(e,row,o.now||Date.now());
  return {sym,hs,row,rows:lst,stale:!!why,staleWhy:why,asOf:row.as_of};
}
function short(v){if(v.unavailable)return 'UNKNOWN';
  const parts=v.rows.map(x=>x.q===null?'?':(x.status==='NO_CAPACITY'?'0':'≤'+fmt(x.q)));
  return parts.join(' / ')+' sh';}
/** Compact chip for radar rows, centre header and position cards. */
function badge(r,o={}){
  const v=resolve(r,o);
  const tone=v.unavailable?'unk':v.stale?'stale':v.hs?'ok':'unk';
  const lead=v.hs?'LIQ proxy':'LIQ proxy · HORIZON ?';
  const tip=v.unavailable?'Modelled liquidity ceiling UNKNOWN: '+v.unavailable:
    (v.hs?'':'Horizon unknown: both windows shown, not defaulted to intraday. ')+v.rows.map(x=>HNAME[x.h]+': '+(x.q===null?'UNKNOWN'+(x.reason?' ('+x.reason+')':''):fmt(x.q)+' shares')).join(' · ')+
    ' · modelled whole-lot ceiling from a '+PROXY+' · research only, cash excluded, not a fill · child slice UNKNOWN'+(v.stale?' · STALE / last-known ('+v.staleWhy+')':'');
  return '<span class="liq-badge liq-'+tone+'" title="'+esc(tip)+'">'+esc(lead)+' '+esc(short(v))+(v.stale&&!v.unavailable?' ⏱':'')+'</span>';
}
function recordedText(r,o){
  const q=r&&r.quantity;
  if(q===null||q===undefined)return o&&o.candidate?'none (no paper fill recorded)':'not recorded';
  const frac=Number(q)!==Math.floor(Number(q));
  return qfmt(q)+(frac?' simulation-reference shares':' shares')+' (unchanged; '+esc(r.quantity_basis||r.quantity_source||'recorded benchmark')+')';
}
/** Expandable breakdown: recorded vs ceiling vs child, basis, window, binding cap, lineage, sharing, cash exclusion. */
function block(r,o={}){
  const v=resolve(r,o),key=String(o.key||((r&&r.symbol)||'')+'|'+((r&&(r.id||r.key||r.lifecycle_id))||''));
  const closed=!!(r&&(r.return_frozen||r.exit_time||/EXIT|CLOSED|EXPIRED/.test(String(r.paper_state||r.state||''))));
  const L=[];
  L.push(['Recorded quantity',recordedText(r,o)]);
  if(v.unavailable)L.push(['Modelled whole-share ceiling','UNKNOWN · '+esc(v.unavailable)]);
  else{
    if(!v.hs)L.push(['Horizon','UNKNOWN · both windows shown; not defaulted to intraday']);
    for(const x of v.rows)L.push(['Ceiling · '+HNAME[x.h],x.q===null?'UNKNOWN'+(x.reason?' · '+esc(x.reason):''):
      (x.status==='NO_CAPACITY'?'0 · no capacity (zero valid volume or below one lot)':fmt(x.q)+' shares')+(x.binding.length?' · limited by '+esc(x.binding.join(' + ').replace(/_/g,' ')):'')]);
  }
  L.push(['Remaining shared ceiling','UNKNOWN · no reconciled order/portfolio allocation']);
  L.push(['Maximum child slice','UNKNOWN · needs fresh depth within a price budget, broker limit, impact allowance and verified eligibility']);
  if(!v.unavailable){
    const row=v.row,i=(row.inputs||{}),m5=i.intraday_5m||{},d=i.daily||{};
    L.push(['Basis',(v.stale?'LAST-KNOWN estimate (STALE: '+esc(v.staleWhy)+') as of ':'CURRENT estimate as of ')+hm(v.asOf)+' IST from completed bars · entry-time estimate: not recorded'+(closed?' · not known at original entry; never used for historical P/L':'')]);
    L.push(['Method',esc(PROXY)]);
    L.push(['Inputs','5m: median20 '+(m5.median20_5m!=null?fmt(m5.median20_5m):'—')+', last '+(m5.last_5m!=null?fmt(m5.last_5m):'—')+', P25 '+(m5.p25_held_5m!=null?fmt(m5.p25_held_5m):'—')+' ('+esc(m5.valid_5m_bars??0)+' bars) · daily ref '+(i.daily_reference!=null?fmt(i.daily_reference):'UNKNOWN')+' ('+esc(d.daily_sessions??0)+' sessions) · lot '+esc(row.lot_size??'UNKNOWN')+' · '+esc(m5.slot_profile||'')]);
    if(row.exchange_freeze_quantity!=null)L.push(['Exchange freeze qty',fmt(row.exchange_freeze_quantity)+' per order (child-limit input only; broker limit UNKNOWN)']);
    const refs=refsFor(v.sym,row);
    L.push(['Shared budget','One ceiling for '+esc(v.sym)+(refs.length?', shared by '+refs.length+' card'+(refs.length>1?'s':'')+' / rules ('+esc([...new Set(refs.map(x=>x.app+' '+x.rule))].join('; '))+')':'')+' · never added up across cards'+(state.includeLocal?'':' · other app cards not visible here')]);
  }
  L.push(['Cash','excluded by owner for capacity research']);
  L.push(['Status','modelled research estimate · no fill guarantee · not an order or sizing rule']);
  const open=state.open.has(key)?' open':'';
  return '<details class="liq-block" data-liq-key="'+esc(key)+'"'+open+'><summary>'+badge(r,o)+' <span class="liq-sum">Liquidity ceiling (modelled)</span></summary>'+
    L.map(([k,t])=>'<div class="liq-line"><span>'+esc(k)+'</span><span>'+t+'</span></div>').join('')+'</details>';
}
/** Keep expanded breakdowns open across the 5 s refresh (same lesson as the Chip key, A2). */
function install(doc){
  if(!doc||state._installed)return;state._installed=true;
  doc.addEventListener('toggle',e=>{const k=e.target&&e.target.dataset&&e.target.dataset.liqKey;if(k===undefined)return;if(e.target.open)state.open.add(k);else state.open.delete(k);},true);
}
const CSS='.liq-badge{display:inline-block;font:700 10px/1.4 ui-monospace,monospace;padding:1px 5px;border-radius:3px;border:1px solid #3a4560;color:#9fb0d0;margin-left:4px;white-space:nowrap}'+
 '.liq-badge.liq-ok{border-color:#2f6f8f;color:#7cc8ec}.liq-badge.liq-stale{border-color:#8a6d2a;color:#f5c46b}.liq-badge.liq-unk{border-style:dashed;color:#8593B0}'+
 '.liq-block{font-size:10px;color:#8593B0;margin-top:3px}.liq-block summary{cursor:pointer;list-style:none}.liq-block summary::-webkit-details-marker{display:none}'+
 '.liq-line{display:flex;justify-content:space-between;gap:8px;padding:1px 0;border-top:1px dotted #26304a}.liq-line span:first-child{color:#6f7d9c;white-space:nowrap}.liq-line span:last-child{text-align:right}';
function exportRows(cards){ // EOD/export: ONE row per instrument with every card referencing it; never summed
  const by={};for(const r of cards||[]){if(!r||!r.symbol)continue;(by[r.symbol]=by[r.symbol]||{symbol:r.symbol,cards:[]}).cards.push(r);}
  return Object.values(by).sort((a,b)=>a.symbol<b.symbol?-1:1).map(g=>{const v=resolve(g.cards[0]);
    return {symbol:g.symbol,cards:g.cards.length,intraday:v.unavailable?null:((v.row.horizons||{}).intraday||{}).liquidity_ceiling??null,
      delivery:v.unavailable?null:((v.row.horizons||{}).delivery||{}).liquidity_ceiling??null,status:v.unavailable?'UNKNOWN: '+v.unavailable:(v.stale?'STALE: '+v.staleWhy:'CURRENT'),as_of:v.asOf||null,basis:EXPORT_BASIS};});
}
const api={configure,refresh,horizonsOf,mastHolding,resolve,badge,block,install,setLocalRefs,exportRows,recordedText,CSS,_state:state};
root.LiqCap=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
