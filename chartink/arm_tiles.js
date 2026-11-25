/* Ported from Native quanttrade_next/web/arm_tiles.js @ fd11f37 (Chartink display parity, 17 Nov 2026). Only change:
   an optional api.horizonResolver(r) hook so Chartink can supply horizons from ITS OWN recorded rules metadata
   (chartink_horizon.js); without a resolver this file behaves exactly as Native's.
   Standard per-horizon P&L tiles for EVERY auto-paper ledger (Native rulesets, MAST, Core). Display only.
   One block per arm: Intraday LONG · Multi-day LONG · Same-day SHORT, each with the same six tiles as the MAST/Native
   summary (web/pnl_tiles.js): Total / Unrealised / Realised P&L, then Open Positions / Open Entry Value / Entries Today.
   Accounting rules (same as pnl_tiles.js):
    - ₹ headline is GROSS paper P&L before costs; an optional "net" line comes only from a ledger that estimates fees;
    - every % names its base; the three %s have different bases and do not add; ₹ amounts do add;
    - an open position with a stale or missing quote is OMITTED and counted, never valued at ₹0;
    - a closed position with no booked P/L makes Realised "partial" (or unavailable), never ₹0.
   Arms are never pooled across ledgers. Core's arms are independent accounts and are never added together. */
(function(root){
'use strict';
const ARMS=[['intraday_long','Intraday LONG','ID'],['delivery_long','Multi-day LONG','MD'],['intraday_short','Same-day SHORT','SS']];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fin=v=>typeof v==='number'&&Number.isFinite(v)?v:null;
const tone=v=>v===null||v===0?'--text2':v>0?'--up':'--down';
const col=(v,t)=>`<span style="color:var(${tone(v)})">${esc(t)}</span>`;
const pct=v=>(v>0?'+':'')+v.toFixed(2)+'%';
const rs=v=>(v<0?'-':v>0?'+':'')+'₹'+Math.abs(v).toLocaleString('en-IN',{maximumFractionDigits:0});
const inr=v=>v===null?'—':'₹'+v.toLocaleString('en-IN',{maximumFractionDigits:0});
const NA='<span style="color:var(--text2)">unavailable</span>';
const tile=(k,main,sub,hint)=>`<div class="pnl-tile" title="${esc(hint||'')}" style="background:#141a26;border:1px solid #1e2a3e;border-radius:6px;padding:6px 8px;min-width:0"><div style="font-size:9px;letter-spacing:.08em;text-transform:uppercase;color:#8593B0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(k)}</div><div class="pnl-main" style="font-size:15px;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${main}</div><div class="pnl-sub" style="font-size:10.5px;line-height:1.3;color:#8593B0">${sub||'&nbsp;'}</div></div>`;
const grid=items=>`<div style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;margin-bottom:4px">${items}</div>`;

// Which arm a paper record belongs to. Explicit arm (Core) wins; a short is always same-day; a long is multi-day when
// the ledger marks it so (MAST weekly, delivery product, multi-day horizon), otherwise intraday.
function armOf(r){
  if(r&&r.arm&&ARMS.some(a=>a[0]===r.arm))return r.arm;
  if(r?.side==='short')return 'intraday_short';
  return r&&(r.multi_day||r.product==='DELIVERY'||/MULTI/i.test(String(r.horizon||'')))?'delivery_long':'intraday_long';
}
const value=r=>fin(r.entry_value)??(fin(r.entry_price)!==null&&fin(r.quantity)!==null?r.entry_price*r.quantity:null);
function stats(records,session){
  const out={};
  for(const r of records||[]){
    if(!r||r.signal_only)continue;
    const a=out[armOf(r)]||(out[armOf(r)]={open_pl:0,open_value:0,valued:0,unvalued:0,pending:0,booked:0,closed_value:0,closed:0,closed_missing:0,open_notional:0,entries_today:0});
    const v=value(r);
    if(session&&String(r.entry_session||r.entry_time||'').slice(0,10)===session)a.entries_today++;
    if(r.return_frozen){const b=fin(r.booked_pnl)??fin(r.sim_pnl);if(b!==null&&v!==null){a.booked+=b;a.closed_value+=v;a.closed++;}else a.closed_missing++;continue;}
    if(v!==null)a.open_notional+=v;
    if(r.paper_state==='EXIT PENDING QUOTE'){a.pending++;a.unvalued++;continue;}
    const o=fin(r.open_pnl);
    if(!r.quote_stale&&o!==null&&v!==null){a.open_pl+=o;a.open_value+=v;a.valued++;}else a.unvalued++;
  }
  return out;
}
function money(label,amount,base,baseText,net,qual,hint){
  if(amount===null)return tile(label,NA,esc(qual||'no valuation'),hint);
  const p=fin(base)&&base>0?col(amount,pct(amount/base*100))+' '+esc(baseText):'% unavailable';
  const n=net===undefined?'':'<br>net '+(fin(net)!==null?col(net,rs(net)):'UNKNOWN')+' after est. fees';
  return tile(label,col(amount,rs(amount)),p+n+(qual?'<br>'+esc(qual):''),hint);
}
// One arm block. o: {label, note, net:{total,open,booked} (optional), open, entries, limits, closedText, bookedKnown}
function block(s,o){
  s=s||{open_pl:0,open_value:0,valued:0,unvalued:0,pending:0,booked:0,closed_value:0,closed:0,closed_missing:0,open_notional:0,entries_today:0};
  const openAll=s.unvalued>0&&s.valued===0,o_=openAll?null:s.open_pl;
  const bAll=s.closed_missing>0&&s.closed===0||o.bookedKnown===false,b=bAll?null:s.booked,t=o_!==null&&b!==null?o_+b:null;
  const oq=s.unvalued?(openAll?'no fresh quotes ('+s.unvalued+' open)':'partial · '+s.valued+'/'+(s.valued+s.unvalued)+' open valued'):'';
  const bq=o.bookedKnown===false?'closed · not in view':s.closed_missing?'partial · '+s.closed+'/'+(s.closed+s.closed_missing)+' closed valued':s.closed?(o.closedText||'closed · frozen at exit'):'no closed positions';
  const net=o.net||{};const hasNet=!!o.net;
  const openN=o.open??(s.valued+s.unvalued),closedN=s.closed+s.closed_missing;
  return `<div class="arm-head" style="font-size:11px;font-weight:700;margin:6px 0 3px">${esc(o.label)}${o.note?` <small style="color:#8593B0;font-weight:400">· ${esc(o.note)}</small>`:''}</div>`+
    grid(money('Total P&L',t,s.open_value+s.closed_value,'of entry value',hasNet?net.total:undefined,[oq,s.closed_missing?bq:''].filter(Boolean).join(' · '),'Realised + Unrealised, gross before costs')+
      money('Unrealised P&L',o_,s.open_value,'of open entry value',hasNet?net.open:undefined,oq,'Open positions at their latest fresh quote, gross')+
      money('Realised P&L',b,s.closed_value,'of closed entry value',hasNet?net.booked:undefined,bq,'Closed positions; booked at exit, gross'))+
    grid(tile('Open Positions',esc(String(openN)),esc(closedN+' closed · '+(o.pending??s.pending)+' pending'))+
      tile('Open Entry Value',esc(inr(fin(o.openNotional)??s.open_notional)),'open entry notional','Σ quantity × entry of positions still open; not cash or margin')+
      tile('Entries Today',esc(String(o.entries??s.entries_today)),esc(o.limits||'new entries this session'),'Positions opened this session in this arm'));
}
// All arms present in one ledger's records (Native/MAST). Arms with no records are skipped.
function render(records,session,opts){
  opts=opts||{};const st=stats(records,session);
  const shown=ARMS.filter(([id])=>st[id]);
  if(!shown.length)return '';
  return `<div class="arm-tiles" style="margin-top:6px"><div style="font-size:10px;letter-spacing:.06em;color:#8593B0;margin-bottom:2px">BY HORIZON · same ledger, split by arm</div>`+
    shown.map(([id,label])=>block(st[id],{label,closedText:opts.closedText})).join('')+'</div>';
}
// ---------- Horizon chips (one legend for every card location: radar row, centre card, right paper card) ----------
// Horizon comes ONLY from the record's own policy metadata (Core arm / candidate side, MAST weekly ledger, Native intraday
// runners). Never inferred from EMA/SMA, card colour or profit. Unknown metadata -> HORIZON ?.
const HZ={intraday_long:['INTRADAY','INTRADAY LONG','hz-id'],delivery_long:['MULTI-DAY','MULTI-DAY LONG','hz-md'],
  intraday_short:['SAME-DAY SHORT','INTRADAY SHORT / SAME-DAY ONLY','hz-ss'],weekly_long:['WEEKLY','WEEKLY LONG (MAST weekly ledger)','hz-wk'],
  delivery_unverified:['MULTI-DAY ?','MULTI-DAY NOT VERIFIED — the daily gate is UNKNOWN / not evaluated; not eligible for delivery until it reads BULL','hz-un'],
  unknown:['HORIZON ?','HORIZON UNKNOWN — no horizon metadata on this record','hz-un']};
const NATIVE=/^(native_|tr60_|chartink_parity)/,MAST=/^MAST_/;
function horizons(r){
  if(!r)return ['unknown'];
  if(typeof api!=='undefined'&&typeof api.horizonResolver==='function'){const h=api.horizonResolver(r);if(Array.isArray(h)&&h.length&&h.every(x=>HZ[x]))return h;}
  const strategy=String(r.strategy||'');
  if(r.arm&&HZ[r.arm])return [r.arm];                                       // filled Core position: its own arm
  if(strategy==='core_diamond_v1'||r.gem){                                  // Core candidate: ACTUAL eligibility evidence
    if(r.side==='short')return ['intraday_short'];
    if(r.side!=='long')return ['unknown'];
    const d=String(((r.daily||r.gem&&r.gem.daily)||{}).status||'').toUpperCase();
    return d==='BULL'?['intraday_long','delivery_long']:d===''||d==='UNKNOWN'?['intraday_long','delivery_unverified']:['intraday_long']; // NOT_BULL etc: intraday only
  }
  if(MAST.test(strategy)||MAST.test(String(r.rules_version||'')))return r.side==='short'?['intraday_short']:['weekly_long'];
  if(NATIVE.test(strategy))return r.side==='short'?['intraday_short']:r.side==='long'?['intraday_long']:['unknown'];
  return ['unknown'];
}
const istDate=t=>{const d=new Date(t);return isNaN(d)?null:d.toLocaleDateString('en-CA',{timeZone:'Asia/Kolkata'});};
const istStamp=t=>{const d=new Date(t);return isNaN(d)?null:d.toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',hour12:false});};
// A FILLED paper position (any ledger: Core, MAST, Native) — identified by its own position identity/state, never by
// arm availability. Candidates (no entry time) are never treated as positions.
const POS_STATES=/^(OPEN|ACTIVE|PROTECTION|EXIT_PENDING|EXIT PENDING|DEGRADED|EXITED|ENTRY_FILLED)/i;
function isFilled(r){
  if(!r)return false;
  if(r.arm&&HZ[r.arm])return true;
  if(!r.entry_time)return false;
  return Number.isFinite(Number(r.entry_price))&&r.entry_price!==null||!!r.entry_session||!!r.paper_state||POS_STATES.test(String(r.state||''))||r.multi_day===true;
}
// ctx: {session, deadline}. A filled position additionally shows CARRIED when its entry date is before the session.
function chips(r,ctx){
  ctx=ctx||{};const hs=horizons(r),filled=isFilled(r);
  const dl=ctx.deadline||(r&&r.config&&(r.side==='short'?r.config.short_deadline:r.arm==='delivery_long'?null:r.config.long_deadline));
  let out=hs.map(h=>{const [t,full,cls]=HZ[h];const title=(h==='delivery_unverified'?'':filled?'Position horizon: ':hs.length>1?'Eligible horizon: ':'Horizon: ')+full+(dl&&h!=='delivery_long'&&h!=='weekly_long'?' · deadline '+dl+' IST':'');
    return `<span class="hz ${cls}" title="${esc(title)}" aria-label="${esc(title)}">${esc(t)}</span>`;}).join('');
  const es=r&&(r.entry_session||istDate(r.entry_time));
  if(filled&&ctx.session&&es&&es<ctx.session)out+=`<span class="hz hz-cy" title="${esc('Carried: entered '+(istStamp(r.entry_time)||es)+' IST')}" aria-label="${esc('Carried position, entered '+es)}">CARRIED ${esc(es.slice(5))}</span>`;
  return out;
}
const CHIP_CSS='.hz{display:inline-block;font-size:9px;font-weight:800;letter-spacing:.04em;padding:1px 5px;border-radius:4px;margin-right:3px;vertical-align:middle;border:1px solid currentColor}'+
  '.hz-id{color:#22d3ee;background:rgba(34,211,238,.10)}.hz-md{color:#c084fc;background:rgba(192,132,252,.12)}.hz-ss{color:#fb923c;background:rgba(251,146,60,.12)}'+
  '.hz-wk{color:#60a5fa;background:rgba(96,165,250,.12)}.hz-un{color:#94a3b8;background:rgba(148,163,184,.10)}.hz-cy{color:#facc15;background:rgba(250,204,21,.10)}';
const LEGEND=`<div class="hz-legend" style="font-size:10px;color:#8593B0;margin:2px 0 4px">Horizon: ${['intraday_long','delivery_long','intraday_short','weekly_long','unknown'].map(h=>`<span class="hz ${HZ[h][2]}" title="${esc(HZ[h][1])}">${esc(HZ[h][0])}</span>`).join('')} <span class="hz hz-cy">CARRIED</span></div>`;
function installCss(doc){try{if(doc&&!doc.getElementById('hz-css')){const st=doc.createElement('style');st.id='hz-css';st.textContent=CHIP_CSS;doc.head.appendChild(st);}}catch(_){}}
if(typeof document!=='undefined')installCss(document);

// ---------- Core independent-account block (server cohort from qtn/core_accounting.py) ----------
// Gross headline (same basis as MAST/Native) + net line; % = return on entry notional of this account's cumulative
// cohort (not portfolio ROI, not return on cash). Stale marks -> UNKNOWN with the priced subset shown.
function netLine(v,p){return 'net '+(fin(v)!==null?col(v,rs(v))+(fin(p)!==null?' ('+col(v,pct(p))+')':' (% N/A)'):'UNKNOWN')+' after est. fees';}
function accountMoney(label,gross,grossPct,base,net,netPct,qual,hint){
  if(gross===null||gross===undefined)return tile(label,NA,esc(qual||'no complete valuation')+(fin(net)!==null?'<br>'+netLine(net,netPct):''),hint);
  return tile(label,col(gross,rs(gross)),(fin(grossPct)!==null?col(gross,pct(grossPct))+' '+esc(base):'% N/A')+'<br>'+netLine(net,netPct)+(qual?'<br>'+esc(qual):''),hint);
}
const EMPTY={closed:0,closed_gross:0,closed_net:0,realised_gross_pct:null,realised_net_pct:null,open_gross:0,open_net:0,unrealised_gross_pct:null,unrealised_net_pct:null,
  combined_gross:0,combined_net:0,combined_gross_pct:null,combined_net_pct:null,unpriced:[],priced_subset:{positions:0,of:0,net:0,net_pct:null}};
function accountBlock(a,r,o){
  o=o||{};r=r||(!(a.open||0)&&!(a.closed||0)&&!(a.pending_entry||0)?EMPTY:null);   // an account with no positions is ₹0 / % N/A, not unknown
  const unpriced=r&&r.unpriced&&r.unpriced.length,sub=r&&r.priced_subset;
  const oq=unpriced?'UNKNOWN: '+unpriced+' open without a fresh mark · priced subset '+sub.positions+'/'+sub.of+' net '+rs(sub.net)+(fin(sub.net_pct)!==null?' ('+pct(sub.net_pct)+')':''):'';
  const base='of entry notional';
  const blocks=r?
    grid(accountMoney('Total P&L · gross',r.combined_gross,r.combined_gross_pct,base+' (all)',r.combined_net,r.combined_net_pct,oq,'Closed + open, cumulative cohort of this account. Gross headline; net deducts estimated fees once.')+
      accountMoney('Unrealised P&L · gross',r.open_gross,r.unrealised_gross_pct,'of open entry notional',r.open_net,r.unrealised_net_pct,oq,'OPEN + EXIT_PENDING at fresh marks')+
      accountMoney('Realised P&L · gross',r.closed?r.closed_gross:0,r.realised_gross_pct,'of closed entry notional',r.closed_net,r.realised_net_pct,r.closed?'closed · frozen at exit':'no closed positions','Closed positions; booked at the simulated fill'))
    :grid(accountMoney('Total P&L',null,null,'',a.net_estimate,null,'cohort % unavailable','')+accountMoney('Unrealised P&L',null,null,'',a.unrealised_net_estimate,null,'','')+accountMoney('Realised P&L',null,null,'',a.booked_net,null,'',''));
  return `<div class="arm-head" style="font-size:11px;font-weight:700;margin:6px 0 3px">${esc(o.label||a.arm)} <small style="color:#8593B0;font-weight:400">· account ${esc(String(a.config_hash||'').slice(0,8))}${o.version?' · '+esc(o.version):''} · ${esc(a.method)} method${a.admission_paused?' · ADMISSIONS PAUSED':''}</small></div>`+blocks+
    grid(tile('Open Positions',esc(String(a.open??0)),esc((a.closed??0)+' closed · '+(a.pending_entry||0)+' entry pending'))+
      tile('Open Entry Value',esc(inr(fin(a.open_notional))),'open entry notional','Σ quantity × entry of open positions; not cash or margin')+
      tile('Entries Today',esc(String(a.entries_today??0)),esc(o.limits||''),'Positions opened this session in this account'));
}
// ---------- Call-list display sort (never changes selection/admission order) ----------
// Timestamp = ORIGINAL qualification of the immutable episode: Core first_qualified_at; Main first_valid_confluence,
// else first_discovery. Repeated alerts never reset it. Parsed as timezone-aware instants; unknown sorts last; ties by
// immutable identity. 'best' keeps the incoming (quality/rank) order.
const SORTS={best:'Best quality',newest:'Newest call first',oldest:'Oldest call first'};
// Only timezone-explicit ISO strings are accepted (Z or ±hh:mm). A timezone-free value is ambiguous (its instant would
// depend on the viewer's host timezone), so it is UNKNOWN and sorts last.
const TZ_ISO=/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?([zZ]|[+-]\d\d:?\d\d)$/;
function qualifiedAt(c){const g=c&&c.gem||{};const t=g.first_qualified_at||c&&(c.first_qualified_at||c.first_valid_confluence||c.first_discovery);
  if(typeof t!=='string'||!TZ_ISO.test(t.trim()))return null;const ms=Date.parse(t.trim().replace(' ','T'));return Number.isNaN(ms)?null:ms;}
function sortCalls(list,mode){
  const rows=[...(list||[])];if(mode!=='newest'&&mode!=='oldest')return rows;
  const id=c=>String(c.lifecycle_id||c.gem?.lifecycle_id||c.key||c.symbol||'');
  return rows.sort((a,b)=>{const x=qualifiedAt(a),y=qualifiedAt(b);
    if(x===null||y===null)return x===y?id(a).localeCompare(id(b)):x===null?1:-1;
    return (mode==='newest'?y-x:x-y)||id(a).localeCompare(id(b));});
}
function qualifiedLabel(c,session){const ms=qualifiedAt(c);if(ms===null)return 'qualified: UNKNOWN';const d=new Date(ms);
  const day=d.toLocaleDateString('en-CA',{timeZone:'Asia/Kolkata'}),hm=d.toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  return 'Q '+(session&&day!==session?day.slice(5)+' ':'')+hm;}
const api={ARMS,armOf,stats,block,render,horizons,chips,isFilled,LEGEND,CHIP_CSS,accountBlock,SORTS,sortCalls,qualifiedAt,qualifiedLabel};
root.ArmTiles=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
