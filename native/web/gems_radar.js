/* Gems — Core Experimental inside the EXISTING Native dashboard (display only).
   This module only NORMALISES /api/gems (qtn/gems.py) into the SAME record shapes the Main radar, centre card and
   right-hand paper cards already render (one card design; Main and Core differ only in strategy data). It renders no
   abbreviated card of its own. Field names are Main's; a value absent from the Core source stays absent (the card says
   "Not recorded"); a value the policy does not use is listed in `not_used` ("Not used by this policy"). Nothing is
   copied from Main or any other ledger.
   The normal server returns connected:false until the Core engine and ledger exist: then no rows and no totals.
   Identity is the immutable lifecycle id (strategy + side + lifecycle), never the symbol alone. */
(function(root){
const ID='core_diamond_v1',LABEL='◆ Core Experimental';
const esc=v=>String(v==null?'':v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fin=v=>typeof v==='number'&&Number.isFinite(v);
const age=s=>!fin(s)?'—':s<60?Math.round(s)+'s':Math.floor(s/60)+'m '+String(Math.round(s%60)).padStart(2,'0')+'s';
const clock=t=>{const d=Date.parse(t);return Number.isNaN(d)?'—':new Date(d).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit',hour12:false});};
const POSITION=new Set(['ACTIVE','PROTECTION','EXIT_PENDING','DEGRADED','EXITED']);
function key(g){return 'gem:'+g.lifecycle_id;}
function all(v){if(!v)return [];return [...(v.fresh?.long||[]),...(v.fresh?.short||[]),...(v.active||[]),...(v.protection||[]),...(v.history||[]),...(v.unknown||[])];}
// Radar list for the existing filter tabs. Fresh eligible Gems come first, LONG then SHORT, each in server rank order.
function rows(v,filter){
  if(!v||v.connected===false)return [];
  const fl=v.fresh?.long||[],fs=v.fresh?.short||[];
  if(filter==='long')return fl;
  if(filter==='short')return fs;
  if(filter==='active')return [...(v.active||[]),...(v.protection||[])];
  if(filter==='history')return [...(v.history||[]),...(v.unknown||[])];
  return [...fl,...fs,...(v.active||[]),...(v.protection||[]),...(v.history||[]),...(v.unknown||[])];
}
function header(v){
  if(!v)return '<div class="card-section empty-radar">Gems view loading…</div>';
  if(v.connected===false)return `<div class="card-section empty-radar gem-off"><b>◆ Core ledger not connected</b><br>${esc(v.reason||'')}. No Core candidates or positions are shown, and nothing is substituted.</div>`;
  return `<div class="gem-head">${v.demo?'<b class="demo-tag">DEMO · SIMULATED</b> ':''}Fresh eligible first · ${esc(v.order||'')}<br><small>${esc(v.params?.note||'')}</small>${CHIP_KEY}</div>`;
}
// Coverage of the fresh lists: Core's view keeps 5 per side; display_coverage carries the real totals. Never implies a
// cap: "Show more" reads /api/gems/fresh (read-only adapter, same ranking, coherent snapshot paging). Hidden when the
// view hides candidates (stale / not connected). `extra[side].error` is shown, never silently replaced by old rows.
function coverage(v,filter,extra){
  if(!v||v.connected===false||v.stale_view)return '';
  const B='style="display:inline;width:auto;margin:0 0 0 6px;padding:1px 6px;font-size:10px;border:1px solid #1e2a3e;border-radius:4px;background:none;color:#00c8bc;cursor:pointer"';
  const dc=v.display_coverage||{},sides=filter==='long'?['long']:filter==='short'?['short']:filter==='all'?['long','short']:[];
  return sides.map(s=>{const shown=(v.fresh?.[s]||[]).length,total=dc['fresh_'+s+'_total'],name=s==='long'?'Long':'Short',err=extra?.[s]?.error;
    const head=`<div class="gem-cov" data-cov="${s}" style="padding:2px 10px;font-size:11px;color:#8593B0">`;
    if(!Number.isFinite(total))return `${head}${name} fresh ideas: showing ${shown} · total not reported</div>`;
    return `${head}${name} fresh ideas: showing ${shown} of ${total}`+
      (shown<total?` <button type="button" data-gem-more="${s}" ${B}>Show more</button>`+(total-shown>5?` <button type="button" data-gem-all="${s}" ${B}>Show all ${total}</button>`:''):'')+
      (shown>5||err?` <button type="button" data-gem-less="${s}" ${B}>Show fewer</button>`:'')+
      (err?`<br><span class="gem-cov-err" style="color:#f5a524">More ideas unavailable: ${esc(err)} · showing Core's top ${shown}; retrying on the next refresh</span>`:'')+'</div>';}).join('');
}
const tsOf=x=>{const t=Date.parse(String(x??'').replace(' ','T'));return Number.isFinite(t)?t:null;};
const PAGE_MAX_AGE_MS=20000;   // an expanded page may lag the current view by at most this (about 4 polls); else it is dropped
// Validate and merge read-only /api/gems/fresh rows into the CURRENT view. The single source the radar renders AND
// that selection / selection-refresh read. Rejected (falls back to the view's own 5) when: the view hides candidates;
// the page is an error; config, session or snapshot metadata is missing or differs; the page is older than
// PAGE_MAX_AGE_MS or from the future relative to the view; or the page no longer contains every row the view ranks
// fresh (superseded). Rows the current view shows as held / history / unknown are dropped, and each page row's own
// quote time is re-checked against the view time (old server-computed quote ages are never trusted). Rows present in
// the view are taken from the view (newer marks).
function withFresh(v,extra,nowMs){
  if(!v||v.connected===false||v.stale_view||!extra)return v;
  const vt=tsOf(v.as_of),now=Number.isFinite(nowMs)?nowMs:vt,fresh={...(v.fresh||{})},dc={...(v.display_coverage||{})};
  const gone=new Set([...(v.active||[]),...(v.protection||[]),...(v.history||[]),...(v.unknown||[])].map(r=>r.lifecycle_id));
  for(const s of ['long','short']){
    const x=extra[s],base=v.fresh?.[s]||[];
    if(!x||x.error||!Array.isArray(x.rows)||!base.length)continue;
    const pt=tsOf(x.as_of),qmax=Number(x.quote_max_age_s??v.params?.quote_max_age_s),fmax=Number(v.params?.freshness_s);
    if(!x.snapshot||!x.config_hash||x.config_hash!==v.config_hash)continue;
    if(vt===null||pt===null||vt-pt>PAGE_MAX_AGE_MS||pt-vt>PAGE_MAX_AGE_MS)continue;
    if(!x.session||x.session!==String(v.as_of).slice(0,10))continue;
    const ids=new Set(x.rows.map(r=>r.lifecycle_id));if(ids.size!==x.rows.length||base.some(r=>!ids.has(r.lifecycle_id)))continue;
    const own=new Map(base.map(r=>[r.lifecycle_id,r]));
    // Page-only rows must still be fresh NOW, by the same boundary as gems.build_view: setup age from the ORIGINAL
    // first qualification (never reset) <= the current view's params.freshness_s, not more than 1 s in the future;
    // missing/unparseable qualification or no configured limit -> not fresh. The expired record may be missing from
    // the view's truncated history, so this does not rely on the `gone` set.
    const setupOk=r=>{const fq=tsOf(r.first_qualified_at);if(fq===null||!Number.isFinite(fmax))return false;const age=(now-fq)/1000;return age>=-1&&age<=fmax;};
    fresh[s]=x.rows.filter(r=>own.has(r.lifecycle_id)||(!gone.has(r.lifecycle_id)&&r.state==='FRESH'&&setupOk(r)&&Number.isFinite(qmax)&&tsOf(r.quote_time)!==null&&now-tsOf(r.quote_time)<=qmax*1000))
      .map(r=>own.get(r.lifecycle_id)||{...r,quote_age_s:Math.round((now-tsOf(r.quote_time))/100)/10,setup_age_s:(now-tsOf(r.first_qualified_at))/1000,
        expanded_page:{snapshot:x.snapshot,as_of:x.as_of}});   // quote and setup ages recomputed at the view time
    if(Number.isFinite(x.total))dc['fresh_'+s+'_total']=x.total;
  }
  return {...v,fresh,display_coverage:dc};
}
// Read-only admission-guard labels (server: qtn/core_fresh.admission_preview). A setup is an idea, not an entry.
function admission(g){
  const arms=Object.entries(g?.admission?.arms||{}),blocked=arms.filter(([,a])=>a.status==='BLOCKED');
  if(!arms.length)return {chip:'',text:''};
  const name={intraday_long:'Intraday',delivery_long:'Multi-day',intraday_short:'Same-day short'};
  const text=arms.map(([k,a])=>`${name[k]||k}: ${a.status==='BLOCKED'?'blocked · '+a.reasons.join('; '):'not blocked by these guards'}`).join(' | ');
  const chip=blocked.length?`<span class="sc sc-le adm-chip" title="${esc(text+' · '+(g.admission.basis||''))}" style="color:#f5a524">${blocked.length===arms.length?'ENTRY BLOCKED NOW':'PARTLY BLOCKED'}</span>`:'';
  return {chip,text};
}
// Extra chips Core adds to the shared row (contributing evidence groups). They never replace the common fields.
// Contributing scanner groups (built server-side from scanner membership, qtn/gems.py evidence_groups) get a meaningful
// 2-letter code and colour. They are NOT technical checks and NOT proof anything passes now: credited groups show "+"
// ("one credit"); unmapped scanners (credits 0) show "?" and "no credit". Display only; unknown codes fall back to the label.
const GROUP_CODE={m1_momentum:['MO','Momentum (1-min)','#3d8fff'],m5_volume_breakout:['BV','Breakout + volume (5-min)','#a78bfa'],
  daily_accumulation:['DT','Daily trend / accumulation','#22c55e'],m15_breakdown:['RB','Risk-off breakdown (15-min)','#ef4444'],
  m5_exhaustion:['XH','Exhaustion (5-min)','#f97316'],m15_reclaim:['RC','Cover / reclaim (15-min)','#14b8a6'],
  weekly_mast:['WK','Weekly MAST','#eab308'],flow_trend:['FL','Order flow (unavailable)','#94a3b8']};
function groupChip(x){
  const fams=(x.families||[]),credited=Number(x.credits)>0,c=credited?GROUP_CODE[x.credit_group]:null;
  if(!credited){
    const tip=`Unmapped scanner — no credit: ${fams.join(' + ')||String(x.label||'unknown')}`;
    return `<span class="sc grp-chip grp-none" data-group="" title="${esc(tip)}" aria-label="${esc(tip)}" style="color:#94a3b8;border:1px dashed #94a3b8;background:transparent">?${esc(String(fams[0]||x.label||'').split(' ')[0].slice(0,4).toUpperCase()||'?')}</span>`;
  }
  const code=c?c[0]:String(x.label||'?').split(' ')[0],name=c?c[1]:String(x.label||x.credit_group||'group'),col=c?c[2]:'#94a3b8';
  const tip=`Contributing scanner group — one credit: ${name}${x.label?' ('+x.label+')':''} · scanners that fired: ${fams.join(' + ')||'—'}${fams.length>1?' (together one credit, not separate votes)':''} · scanner membership, not a technical check; not proof it passes now`;
  return `<span class="sc grp-chip" data-group="${esc(x.credit_group||'')}" title="${esc(tip)}" aria-label="${esc(tip)}" style="color:${col};border:1px solid ${col};background:transparent">+${esc(code)}</span>`;
}
const CHIP_KEY='<details class="chip-key"><summary>Chip key</summary><b>+MO +BV +DT</b> = contributing scanner groups, one credit each (Momentum · Breakout+volume · Daily trend; shorts: +RB risk-off breakdown · +XH exhaustion) — scanner membership, not technical checks · <b>?</b> = unmapped scanner, no credit · plain <b>BO EM VB…</b> = scanners that fired (BO breakout · EM early momentum · VB volume blast · SA swing accumulation · IB institutional buying) · hover any chip for its full name · these are scanner memberships, not technical checks</details>';
function chips(g){
  return admission(g).chip+(g.groups||[]).map(groupChip).join('');
}
// Same group chips for any strategy's row (Main calls carry `groups` from Main's own ruleset); no admission chip.
function groupChips(c){return (c&&Array.isArray(c.groups)?c.groups:[]).map(groupChip).join('');}
// The normalised Core record in the Main call shape (radar row + centre card read these names).
function selection(g,session){
  if(!g)return null;
  const exited=g.state==='EXITED',isPos=POSITION.has(g.state);
  const persistence=fin(g.alert_count)?`${g.alert_count} alert(s) · first qualified ${clock(g.first_qualified_at)}${g.alert_count>1?' · repeats never reset age':''}`:null;
  return {key:key(g),gem:g,symbol:g.symbol,side:g.side,strategy:ID,arm:isPos?g.arm:undefined,config:isPos?g.config:undefined,capacity:g.capacity,rules_version:g.version||ID,config_hash:g.config_hash,
    session_date:g.entry_session||session,entry_session:g.entry_session,horizon:g.horizon,
    tier:(g.state==='FRESH'||isPos)?'DIAMOND':'',candidate_kind:g.state==='FRESH'?'CALL':'GEM',
    lifecycle_status:String(g.state||'UNKNOWN').replace(/_/g,' '),state_text:g.state_text,
    ltp:g.ltp,ltp_time:g.quote_time,trade_time:g.trade_time,quote_age_s:g.quote_age_s,percent_change:g.day_change_pct,
    quote_stale:!fin(g.quote_age_s)||(g.warnings||[]).some(w=>/stale|missing|future|another symbol/.test(w)),
    entry_ltp:g.reference_price??g.entry_price,entry_time:g.entry_time||g.first_qualified_at,entry_price:g.entry_price,
    quantity:g.quantity,sizing:g.sizing||null,entry_value:g.entry_value,first_discovery:g.first_discovered_at||g.first_qualified_at,
    first_qualified_at:g.first_qualified_at,latest_confluence:g.last_alert_at,persistence_state:persistence,
    entry_range_low:g.entry_range_low,entry_range_high:g.entry_range_high,initial_stop:g.initial_stop,trailing_stop:g.stop,
    target1:g.target1,target2:g.target2,not_used:g.not_used||[],invalidation:g.invalidation,
    mfe_pct:g.mfe_pct,mae_pct:g.mae_pct,after_exit_pct:g.post_exit_move_pct,return_frozen:exited,
    exit_reason:g.exit_reason,exit_pending_reason:g.exit_pending_reason,profit_protection_reached:!!g.profit_protection_reached,
    score:g.score,rank:g.rank,families:g.families||[],families_seen:g.families_seen||[],groups:g.groups||[],
    reentry_of:g.reentry_of,episode:g.episode??(g.reentry_of?2:1),
    age_label:fin(g.setup_age_s)?'Setup age '+age(g.setup_age_s)+' (from first qualification)':null};
}
// Core-specific evidence for the centre card (the shared card keeps all its common sections around it).
// Card list of contributing scanner groups, shared by Core and Main cards. Same codes/colours as the row chips.
function groupList(gs){
  return (Array.isArray(gs)?gs:[]).map(x=>{const credited=Number(x.credits)>0,c=credited?GROUP_CODE[x.credit_group]:null,fams=x.families||[];
    const mark=credited?'+'+(c?c[0]:String(x.label||'?').split(' ')[0]):'?',col=c?c[2]:'#94a3b8';
    const name=credited?(c?c[1]:String(x.label||x.credit_group||'group')):'Unmapped scanner — no credit';
    return `<div class="conf-item"><span class="conf-check" style="color:${col};font-family:var(--font-mono);font-weight:800;min-width:30px;display:inline-block">${esc(mark)}</span><span class="conf-name">${esc(name)}<small style="display:block;color:#8593B0">${esc(fams.join(' + '))}${credited?(fams.length>1?' · one credit together':' · one credit'):''}</small></span></div>`;}).join('');
}
function cardEvidence(g){
  if(!g)return '';
  const groups=groupList(g.groups);
  const seen=(g.families_seen||[]).filter(f=>!(g.groups||[]).some(x=>x.families.includes(f)));
  return `<div class="gem-evidence"><div class="csect-title">◆ Contributing scanner groups · ${esc(g.distinct_credits??'—')} distinct credits</div>${groups||'No scanner groups recorded'}`+
   (seen.length?`<p style="color:#8593B0;font-size:11px">Seen in later alerts (not current qualifying evidence): ${esc(seen.join(', '))}</p>`:'')+
   `<p style="font-size:11px;color:#8593B0">Rank ${esc(g.rank??'—')} · score ${esc(g.score??'—')} (${esc(g.score_label||'uncalibrated ranking score')}) · first qualified ${esc(clock(g.first_qualified_at))} · ${esc(g.alert_count??0)} alert(s); repeats never reset age.${g.invalidation?' Invalidation: '+esc(g.invalidation)+'.':''}</p>`+
   (g.lineage_note?'<p style="font-size:11px;color:#8593B0">'+esc(g.lineage_note)+'</p>':'')+
   (admission(g).text?'<p class="adm-text" style="font-size:11px;color:#8593B0">Admission preview (read-only; Core decides at the next boundary): '+esc(admission(g).text)+'</p>':'')+
   ((g.warnings||[]).length?'<p class="td-warn">⚠ '+esc(g.warnings.join(' · '))+'</p>':'')+'</div>';
}
// Right panel: Core positions in the paper-record shape the existing panel renders, plus one summary.
// session_date is the VALUATION session (ledger membership, as MAST does); entry_session/entry_time keep the original
// entry date so a carried multi-day position never looks like today's entry.
function ledger(v,session){
  if(!v)return {summary:null,records:[]};
  const base={strategy:ID,label:LABEL,session,config_hash:v.config_hash||'unfrozen',rules_version:v.version||'core-diamond-v1 (paper, unfrozen)'};
  if(v.connected===false)return {summary:{...base,not_connected:true,reason:v.reason,open:0,exited:0,pending:0},records:[]};
  const recs=[...(v.active||[]),...(v.protection||[]),...(v.history||[]).filter(r=>r.state==='EXITED')].map(r=>{
    const exited=r.state==='EXITED',sgn=r.side==='short'?-1:1;
    return {id:'gem:'+r.lifecycle_id,lifecycle_id:r.lifecycle_id,symbol:r.symbol,side:r.side,strategy:ID,account:r.account,arm:r.arm,config:r.config,capacity:r.capacity,
      ruleset_hash:r.config_hash||base.config_hash,rules_version:r.version||base.rules_version,horizon:r.horizon,
      session_date:session,entry_session:r.entry_session,multi_day:!!(r.entry_session&&r.entry_session!==session),
      quantity:r.quantity,quantity_basis:r.quantity_basis,entry_price:r.entry_price,entry_time:r.entry_time,entry_value:r.entry_value,
      ltp:r.ltp,valuation_time:r.valuation_time??r.quote_time,valuation_basis:r.mark?r.mark.source:null, // EOD_MARK_V1 provenance (display only)
      trailing_stop:r.stop,initial_stop:r.initial_stop,target1:r.target1,target2:r.target2,not_used:r.not_used||[],
      exit_price:r.exit_price,exit_time:r.exit_time,exit_reason:exited?(r.exit_reason||null):null,return_frozen:exited,
      booked_pnl:exited?r.pl:null,booked_net_pnl:exited?r.booked_net_pl:null,fees:r.fees?{...r.fees,estimated_inr:r.fees.total??r.fees.estimated_inr,basis:r.fees.basis||'Standard tariff estimate; account plan unverified'}:null,
      open_pnl:exited?null:r.pl,post_exit_pct:r.post_exit_move_pct,mfe_pct:r.mfe_pct,mae_pct:r.mae_pct,
      return_pct:!exited&&fin(r.ltp)&&fin(r.entry_price)&&r.entry_price>0?sgn*(r.ltp/r.entry_price-1)*100:null,
      // existing panel vocabulary: still-open states are OPEN; the amber reason travels in the flags the resolver reads
      paper_state:exited?'EXITED':r.state==='EXIT_PENDING'?'EXIT PENDING QUOTE':['ACTIVE','PROTECTION','DEGRADED'].includes(r.state)?'OPEN':'UNKNOWN',
      exit_pending_reason:r.exit_pending_reason,exit_pending_since:r.exit_pending_since,
      profit_protection_reached:r.state==='PROTECTION'||!!r.profit_protection_reached,
      quote_stale:r.state==='DEGRADED'||(r.warnings||[]).length>0,
      reentry_of:r.reentry_of,episode:r.episode??(r.reentry_of?2:1),demo:!!v.demo,
      entry_quality:r.quality&&r.quality.basis==='ENTRY'?r.quality:null}; // read-only, as admitted; never a re-score
  });
  // the summary's identity is the config its records share, so the existing tab membership test (strategy + hash) holds
  const hashes=[...new Set(recs.map(r=>r.ruleset_hash))];if(hashes.length===1)base.config_hash=hashes[0];else if(hashes.length>1)base.config_hash=null; // explicit all-Core-version view; original hashes stay on each record
  const open=recs.filter(r=>!r.return_frozen);
  // Gross per-account totals from the records in view (same basis as the MAST/Native tiles: gross, before costs).
  // Open positions with a stale/missing quote are omitted and counted; exited ones carry booked P/L frozen at exit.
  const gross={};
  for(const r of recs){
    if(!r.account)continue;
    const g=gross[r.account]||(gross[r.account]={open_pl:0,open_value:0,valued:0,unvalued:0,booked:0,closed_value:0,closed:0,closed_missing:0});
    if(r.return_frozen){if(fin(r.booked_pnl)&&fin(r.entry_value)){g.booked+=r.booked_pnl;g.closed_value+=r.entry_value;g.closed++;}else g.closed_missing++;}
    else if(!r.quote_stale&&fin(r.open_pnl)&&fin(r.entry_value)){g.open_pl+=r.open_pnl;g.open_value+=r.entry_value;g.valued++;}
    else g.unvalued++;
  }
  return {summary:{...base,core:true,demo:!!v.demo,accounts:v.accounts||[],gross,returns:v.account_returns||null,current_hash:v.config_hash||null,stale_view:v.stale_view||null,
    limits:v.params&&v.params.max_open_per_account?{open:v.params.max_open_per_account,day:v.params.max_entries_per_account_day}:null,engine:v.engine||{},version:v.version,open:open.length,exited:recs.length-open.length,
    pending:open.filter(r=>r.paper_state==='EXIT PENDING QUOTE').length},records:recs};
}
const AT=typeof ArmTiles!=='undefined'?ArmTiles:(typeof require==='function'?require('./arm_tiles.js'):null);
function summaryHtml(s){
  if(!s)return '';
  if(s.not_connected)return `<div class="gem-off" role="status"><b>◆ Core ledger not connected</b> · ${esc(s.reason||'')}. No Core totals are shown; nothing is substituted.</div>`;
  if(s.accounts?.length){
    const arms={intraday_long:'Intraday LONG',delivery_long:'Multi-day LONG',intraday_short:'Same-day SHORT'};
    // current Core version first; an older version's account appears only while it still has exposure
    const main=s.accounts.filter(a=>a.method==='score'&&(!s.current_hash||a.config_hash===s.current_hash||a.open>0||a.pending_entry>0));
    const lim=s.limits?('limits: '+s.limits.open+' open · '+s.limits.day+' a day'):'';
    // Normal connected Core uses Main's neutral layout (no warning container). Amber is reserved for real warnings.
    const warn=t=>`<div class="core-warn" role="status" style="background:#3a2a05;border:1px solid #f5a524;color:#f5c46b;border-radius:6px;padding:6px 8px;margin-bottom:6px;font-weight:700;font-size:12px">${esc(t)}</div>`;
    const paused=main.filter(a=>a.admission_paused).length;
    const warnings=[s.engine?.error,s.engine?.exits_impaired?'Core exits impaired · '+(s.engine.exits_status||''):null,s.stale_view,
      s.pending?s.pending+' exit pending (signal sent, not filled; still exposed)':null,paused?paused+' account(s): new admissions paused':null].filter(Boolean);
    return `<div class="core-summary">${warnings.map(warn).join('')}`+
      `<div class="core-head" style="font-size:11px;color:#8593B0;margin:0 0 4px"><span class="core-badge" style="display:inline-block;font-size:9px;font-weight:800;letter-spacing:.06em;padding:1px 5px;border-radius:4px;border:1px solid #2a3a55;color:#b8c4dc;margin-right:4px">PAPER EXPERIMENT</span><b style="color:#dfe6f3">◆ Core</b> · ${esc(s.version||'')} · ${s.open} filled open · ${s.exited} exited today · ${s.pending} exit pending</div>`+
      `<div class="pnl-caption" style="font-size:10px;letter-spacing:.06em;color:#8593B0;margin:2px 0 4px">PAPER SIMULATION · source-runner quantities · not account P&amp;L · headline gross, net line after est. fees</div>`+
      main.map(a=>AT.accountBlock(a,(s.returns||{})[a.id],{label:arms[a.arm]||a.arm,limits:lim,version:a.config_hash!==s.current_hash?'previous version':''})).join('')+
      `<small style="display:block;margin-top:4px;color:#8593B0">Each account is separate. Do not add them as one portfolio. Headline ₹ and % are GROSS, before costs (as on MAST and Native); the "net" line deducts estimated fees once. % = return on entry notional of this account's cumulative positions; not portfolio ROI or return on cash. Stale prices make totals UNKNOWN (priced subset shown). Provisional rules; no broker orders.</small></div>`;
  }
  return `<div class="gem-off" role="status">${s.demo?'<b class="demo-tag">DEMO · SIMULATED</b> ':''}<b>◆ Core Experimental</b> · ${s.open} open · ${s.exited} exited · ${s.pending} exit pending<br><small>Capital account and fee totals not built yet: no account P/L shown. Per-position values below come from each record.</small></div>`;
}
function unavailable(v,reason){
  if(!v||v.connected===false)return {connected:false,reason};
  const stale=r=>({...r,state:r.state==='EXIT_PENDING'?'EXIT_PENDING':'DEGRADED',state_text:'DEGRADED — last known exposure; '+reason,warnings:[...(r.warnings||[]),'Core API unavailable; stale evidence']});
  return {...v,fresh:{long:[],short:[]},active:[],protection:[...(v.active||[]),...(v.protection||[])].map(stale),
    accounts:(v.accounts||[]).map(a=>({...a,net_estimate:null,unrealised_net_estimate:null})),engine:{...(v.engine||{}),error:reason}};
}
const api={ID,LABEL,key,all,rows,header,chips,groupChips,groupList,CHIP_KEY,GROUP_CODE,selection,cardEvidence,ledger,summaryHtml,unavailable,coverage,withFresh,admission,PAGE_MAX_AGE_MS};
root.GemsRadar=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
