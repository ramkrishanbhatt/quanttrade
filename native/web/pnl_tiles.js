// Broker-style P&L tiles for the paper summary card (display only; identical copy in both apps).
// Accounting rules (Astra review 2026-11-12):
//  - a missing or non-finite amount is UNAVAILABLE, never ₹0 / 0%; its paired % is then not shown either;
//  - every % shows its denominator visibly;
//  - intraday %s share one base (cumulative entry value) and add up; MAST %s use three different bases and do not;
//  - Unrealised and Total carry the valuation qualification inside the tile (fresh-only subtotal vs last-known marks);
//  - rupees are paper simulation on simulated quantities, labelled as such.
(function(root){
'use strict';
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fin=v=>{if(v===null||v===undefined||v===''||typeof v==='boolean')return null;const n=Number(v);return Number.isFinite(n)?n:null;};
const tone=v=>v===null||v===0?'--text2':v>0?'--up':'--down';
const span=(v,t)=>`<span style="color:var(${tone(v)})">${esc(t)}</span>`;
const pct=v=>(v>0?'+':'')+v.toFixed(2)+'%';
const rs=v=>(v<0?'-':v>0?'+':'')+'₹'+Math.abs(v).toLocaleString('en-IN',{maximumFractionDigits:0});
const inr=v=>v===null?'—':'₹'+v.toLocaleString('en-IN',{maximumFractionDigits:0});
const tm=t=>{if(!t)return null;const d=new Date(t);return isNaN(d)?null:d.toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit'});};
const istDate=t=>{const d=new Date(t);return isNaN(d)?null:d.toLocaleDateString('en-CA',{timeZone:'Asia/Kolkata'});};
// HH:MM, prefixed with the IST date when the mark belongs to an earlier day than the session (or "today" when no session).
const stamp=(t,session)=>{const h=tm(t);if(!h)return null;const d=istDate(t),ref=session||istDate(new Date().toISOString());return d&&ref&&d!==ref?d+' '+h:h;};
const box=(k,main,sub,hint)=>`<div class="pnl-tile" title="${esc(hint||'')}" style="background:#141a26;border:1px solid #1e2a3e;border-radius:6px;padding:6px 8px;min-width:0"><div style="font-size:9px;letter-spacing:.08em;text-transform:uppercase;color:#8593B0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(k)}</div><div class="pnl-main" style="font-size:15px;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${main}</div><div class="pnl-sub" style="font-size:10.5px;line-height:1.3;color:#8593B0">${sub||'&nbsp;'}</div></div>`;
const grid=items=>`<div style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;margin-bottom:4px">${items}</div>`;
const UNAVAILABLE=`<span style="color:var(--text2)">unavailable</span>`;

// amount tile: amount unavailable -> both amount and % unavailable; pctNote replaces the % when it is unreliable.
function money(label,amount,p,base,qual,hint,pctNote){
  const a=fin(amount),q=fin(p);
  if(a===null)return box(label,UNAVAILABLE,esc(qual||'no valuation'),hint);
  const pc=pctNote?esc(pctNote):q===null?'% unavailable':span(q,pct(q))+' '+esc(base);
  return box(label,span(a,rs(a)),pc+(qual?'<br>'+esc(qual):''),hint);
}

// Valuation qualification for open P/L.  staleBasis: 'excluded' (Native: stale/missing omitted from open P/L)
// or 'last-known' (Chartink, MAST: stale positions keep their last-known mark; missing omitted).
function openQual(s,staleBasis){
  const open=fin(s.open)??0,stale=fin(s.stale_valuations)??0,missing=fin(s.missing_valuations)??0;
  const mastMissing=fin(s.open_pnl_missing)??0,mastValued=fin(s.open_pnl_valued);
  const asOf=stamp(s.latest_valuation_time,s.session);
  if(s.multi_day){
    const n=mastValued===null?open:mastValued+mastMissing;
    if(n>0&&mastValued===0)return {all:true,text:'no open marks ('+n+' open)'};
    const parts=[];
    if(mastMissing)parts.push('partial · '+(n-mastMissing)+'/'+n+' open valued');
    if(stale){const o=stamp(s.oldest_stale_valuation_time,s.session);parts.push('last-known marks · '+stale+' stale'+(o?' (oldest '+o+')':''));}
    if(asOf)parts.push('as of '+asOf);
    return {all:false,partial:mastMissing>0,text:parts.join(' · ')};
  }
  if(staleBasis==='excluded'){
    const unvalued=stale+missing;
    if(open>0&&unvalued>=open)return {all:true,text:'no fresh quotes ('+open+' open)'};
    return {all:false,partial:unvalued>0,text:unvalued?'fresh-valued subtotal · '+(open-unvalued)+'/'+open+' open valued':(asOf?'fresh · as of '+asOf:'')};
  }
  // Chartink contract (position_store.strategy_summaries): `open` EXCLUDES exit-pending, so exposed = open + pending.
  // `missing_valuations` counts every position with no simulated P/L; when it covers all exposed ones, nothing is valued.
  const exposed=open+(fin(s.pending)??0);
  if(exposed>0&&missing>=exposed)return {all:true,text:'no valid marks ('+exposed+' exposed)'};
  const at=stamp(s.latest_valuation_time,s.session),oldest=stale?stamp(s.oldest_stale_valuation_time,s.session):null;
  const parts=[];
  if(stale)parts.push('last-known marks · '+stale+' stale'+(oldest?' (oldest '+oldest+')':''));
  if(missing)parts.push(missing+' missing (omitted)');
  if(at)parts.push((parts.length?'':'fresh · ')+'as of '+at);
  return {all:false,partial:missing>0,text:parts.join(' · ')};
}

// Closed-P/L completeness (Astra round 3): a closed position with no booked P/L must not read as a flat ₹0 outcome.
// Count source: MAST summary `booked_pnl_missing`; intraday from the selected ledger's browser-side records (opts.closedMissing).
function closedQual(s,opts){
  // MAST: verified closed lifecycles only (unverified exits are excluded from Realised and disclosed separately).
  const closed=(s.multi_day?fin(s.exited_verified):null)??fin(s.exited)??0,missing=fin(s.booked_pnl_missing)??fin((opts||{}).closedMissing);
  if(closed===0)return {all:false,partial:false,text:s.multi_day&&(fin(s.unverified_exits)??0)>0?'no verified closed positions':'no closed positions'};
  if(missing===null)return {all:false,partial:false,unknown:true,text:'closed · completeness not checked'};
  if(missing>=closed)return {all:true,text:'no booked P/L ('+closed+' closed)'};
  if(missing>0)return {all:false,partial:true,text:'partial · '+(closed-missing)+'/'+closed+' closed valued'};
  return {all:false,partial:false,text:'closed · frozen'};
}

function render(s,opts){
  opts=opts||{};
  const q=openQual(s,opts.staleBasis||'excluded');
  const c=closedQual(s,opts);
  const b=c.all?null:fin(s.booked_pnl),o=q.all?null:fin(s.open_pnl);
  const total=b===null||o===null?null:b+o;
  const cNote=c.partial?'% unavailable (missing booked P/L)':null;
  const tQual=[q.text,c.partial||c.unknown?c.text:''].filter(Boolean).join(' · ');
  const caption=`<div class="pnl-caption" style="font-size:10px;letter-spacing:.06em;color:#8593B0;margin:2px 0 4px">PAPER SIMULATION · simulated quantities${s.multi_day?' (MAST weekly ledger quantities)':opts.qtyNote?' ('+esc(opts.qtyNote)+')':''} · not account P&amp;L</div>`; // the qty note describes the selected ledger only
  if(s.multi_day){
    const pctNote=q.partial?'% unavailable (missing marks)':null;
    return caption+grid(
      money('Total P&L',total,s.overall_day_pct,'of all verified entry value',tQual,'Realised + Unrealised (verified lifecycles only)',pctNote||(c.partial?'% unavailable (missing booked P/L)':null))+
      money('Unrealised P&L',o,s.open_return_pct,'of open entry value (since entry)',q.text,'Open positions at their latest mark',pctNote)+
      money('Realised P&L',b,s.booked_return_pct,'of closed entry value',c.text,'Closed positions; booked at exit',cNote))+
      grid(box('Open Positions',esc(String(fin(s.open)??'—')),esc((fin(s.exited)??0)+' closed · '+(fin(s.pending)??0)+' pending'))+
        box('Open Entry Value',esc(inr(fin(s.deployed_value))),'open entry notional','Σ quantity × entry of positions still open; not cash or margin')+
        box('Total Entry Value',esc(inr(fin(s.total_entry_value))),'open + closed (verified)','Σ quantity × entry of every verified position'))+
      `<div style="font-size:10.5px;color:#8593B0;margin-bottom:2px">MAST %s use three different bases and do not add; ₹ amounts do add (Total = Realised + Unrealised).</div>`;
  }
  return caption+grid(
    money('Total P&L',total,s.overall_day_pct,'of cumulative entry value',tQual,'Realised + Unrealised'+(opts.staleBasis==='excluded'?' (stale/missing open positions omitted)':' (stale positions at last-known mark)'),cNote)+
    money('Unrealised P&L',o,s.open_contribution_pct,'of cumulative entry value',q.text,'Open positions at latest quote')+
    money('Realised P&L',b,s.booked_contribution_pct,'of cumulative entry value',c.text,'Booked on closed positions',cNote))+
    grid(box('Open Positions',esc(String(fin(s.open)??'—')),esc((fin(s.exited)??0)+' closed · '+(fin(s.pending)??0)+' pending'))+
      box('Open Entry Value',esc(inr(fin(s.deployed_value))),'open entry notional','Σ quantity × entry of positions still open; not cash or margin')+
      box('Cumulative Entry Value',esc(inr(fin(s.total_entry_value))),'all entries today · % base','Σ quantity × entry of every position opened today (open + closed); buys only'));
}

function method(s,opts){
  opts=opts||{};
  if(s.multi_day)return 'MAST (multiday): Unrealised % = open P/L ÷ open entry value (since entry); Realised % = booked P/L ÷ closed entry value; Total % = (booked + open) ÷ all verified entry value. The three %s have different bases and must not be added; the ₹ amounts add. Unverified exits are excluded. Missing marks are shown as unavailable or partial, never as zero.';
  return 'Intraday: Total P&L = Realised (closed, frozen at exit) + Unrealised (open). All three %s share one base, the cumulative entry value (Σ quantity × entry of today\'s positions in this ruleset), so they add. Not % of invested money as a broker shows. '+
    (opts.staleBasis==='excluded'?'Stale or missing open positions are omitted from Unrealised (fresh-valued subtotal).':'Stale open positions are included at their last-known mark; missing ones are omitted.');
}

const api={render,method,openQual,closedQual,fin};
root.PnlTiles=api;if(typeof module!=='undefined')module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
