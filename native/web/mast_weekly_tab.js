/* MAST_WEEKLY_ONLY_V1 ledger tab (pure). Turns /mast_weekly_view.json into one more strategy summary + paper records
   for the existing Positions panel. Byte-identical in quanttrade_next/web and chrome_capture_test. Paper only.
   Multi-day ledger: open lifecycles are shown in every session until a completed week exits them. Fresh weekly
   crosses that have not filled are shown as signal-only cards (never counted as positions or P/L). */
(function(root){
const ID='MAST_WEEKLY_ONLY_V1',LABEL='MAST Weekly';
const num=v=>typeof v==='number'&&Number.isFinite(v)?v:null;
const ACTIONABLE={AWAITING_SESSION:'ENTRY PENDING',ENTRY_WINDOW_OPEN:'ENTRY WINDOW OPEN',PENDING:'ENTRY PENDING',AWAITING_CHARTINK_LISTING:'AWAITING CHARTINK LISTING'};
function merge(view,session){
  if(!view||!view.strategy||!session)return {summary:null,records:[]};
  const hash=view.config_hash,rv=ID+'@'+hash,led=(view.ledger&&view.ledger.positions)||[];
  const records=led.map(p=>{
    const booked=p.state==='EXITED',q=num(p.quantity),e=num(p.entry_price);
    return {id:'mast:'+p.id,symbol:p.symbol,side:p.side,quantity:q,entry_price:e,entry_time:p.entry_time,
      exit_price:p.exit_price,exit_time:p.exit_time,exit_reason:p.exit_reason,return_frozen:booked,
      booked_pnl:booked?num(p.realised_pnl):null,execution_policy:p.execution_policy||null,booked_pct:booked?num(p.booked_pct):null,return_pct:booked?num(p.booked_pct):num(p.since_entry_pct),
      since_call_pct:num(p.since_entry_pct),open_pnl:booked?null:num(p.unrealised_pnl),ltp:p.ltp,post_exit_pct:p.post_exit_pct,
      paper_state:booked?'EXITED':p.state==='EXIT_PENDING'?'EXIT PENDING QUOTE':'OPEN',
      exit_pending_reason:p.state!=='EXIT_PENDING'?null:p.price_break_unverified?'unverified price break':p.overnight_breach?'short square-off missed (overnight breach)':p.holding==='INTRADAY_SAME_SESSION'?'15:20 square-off':'weekly MAST state failed',
      valuation:p.valuation||null,last_mark_time:p.last_mark_time||null,overnight_breach:!!p.overnight_breach,price_break_unverified:!!p.price_break_unverified,
      strategy:ID,ruleset_hash:hash,rules_version:rv,session_date:session,trailing_stop:null,target1:null,target2:null,
      quantity_basis:p.quantity_source,multi_day:true,signal_week:p.signal_week,simulation_only:p.simulation_only,
      holding:p.holding||null};   // lifecycle's own holding (INTRADAY_SAME_SESSION / MULTI_DAY_WEEKLY); display metadata only
  });
  const held=new Set(records.filter(r=>!r.return_frozen).map(r=>r.symbol+'|'+r.side));
  let pending=0;
  for(const side of ['long','short'])for(const s of ((view.entries||{})[side]||[])){
    const st=ACTIONABLE[s.entry_status];if(!st||held.has(s.symbol+'|'+side))continue;pending++;
    records.push({id:'mast-signal:'+s.symbol+'|'+side+'|'+s.week_start,symbol:s.symbol,side,quantity:null,entry_price:null,
      entry_time:null,return_frozen:false,signal_only:true,ltp:s.close,return_pct:null,since_call_pct:null,
      paper_state:st+' · '+(s.eligible_session||''),strategy:ID,ruleset_hash:hash,rules_version:rv,session_date:session,
      holding:side==='long'?'MULTI_DAY_WEEKLY':(/SAME-SESSION short/.test(String((view.rule||{}).short||''))?'INTRADAY_SAME_SESSION':null),
      quantity_basis:'weekly close '+s.close+' · SMA10 '+(s.sma10||0).toFixed(2)+' · ST '+(s.supertrend||0).toFixed(2)});
  }
  const pos=records.filter(r=>!r.signal_only),open=pos.filter(r=>!r.return_frozen),exited=pos.filter(r=>r.return_frozen);
  // One basis for numerator and denominator: verified lifecycles only. Unverified price-break lifecycles - exited OR
  // still EXIT_PENDING - are reported apart (count, entry value, booked and unresolved P/L) and make the performance
  // PROVISIONAL: an unresolved loss is never shown as zero, nor mixed into the verified return.
  const unv=pos.filter(r=>r.price_break_unverified),unvExited=unv.filter(r=>r.return_frozen),unvOpen=unv.filter(r=>!r.return_frozen);
  const ver=pos.filter(r=>!r.price_break_unverified),verOpen=ver.filter(r=>!r.return_frozen),verExited=ver.filter(r=>r.return_frozen);
  const notional=r=>(num(r.quantity)||0)*(num(r.entry_price)||0);
  const entryValue=ver.reduce((a,r)=>a+notional(r),0);
  const deployed=verOpen.reduce((a,r)=>a+notional(r),0);
  const bookedPnl=verExited.reduce((a,r)=>a+(num(r.booked_pnl)||0),0),openPnl=verOpen.reduce((a,r)=>a+(num(r.open_pnl)||0),0);
  const pct=v=>entryValue?Math.round(10000*v/entryValue)/100:null;
  // Each book on its own basis for the MAST tiles: open longs on deployed value, booked (same-day shorts) on closed value.
  const bookedValue=verExited.reduce((a,r)=>a+notional(r),0),on=(v,d)=>d?Math.round(10000*v/d)/100:null;
  // Valuation status comes from the ledger (last mark exchange time vs now), never assumed COMPLETE.
  const val=(view.ledger&&view.ledger.valuation)||null;
  const valStatus=val?val.status:(open.length?'INCOMPLETE':'COMPLETE');
  const summary={strategy:ID,label:LABEL,session,config_hash:hash,rules_version:rv,
    status:unv.length?'INCOMPLETE':valStatus,performance_status:unv.length?'PROVISIONAL_UNVERIFIED_EXITS':valStatus,
    unverified_exits:unvExited.length,unverified_pending:unvOpen.length,unverified_lifecycles:unv.length,
    unverified_entry_value:unv.reduce((a,r)=>a+notional(r),0),
    unverified_pnl:unvExited.reduce((a,r)=>a+(num(r.booked_pnl)||0),0)+unvOpen.reduce((a,r)=>a+(num(r.open_pnl)||0),0),
    unverified_booked_pnl:unvExited.reduce((a,r)=>a+(num(r.booked_pnl)||0),0),
    unresolved_exposure:{positions:unvOpen.length,entry_value:unvOpen.reduce((a,r)=>a+notional(r),0),
      unrealised_pnl:unvOpen.reduce((a,r)=>a+(num(r.open_pnl)||0),0)},
    stale_valuations:val?val.stale:open.length,missing_valuations:val?val.missing:0,
    coverage_pct:val?val.coverage_pct:(open.length?0:null),oldest_stale_valuation_time:val?val.oldest_stale_mark_time:null,
    overall_day_pct:pct(bookedPnl+openPnl),booked_contribution_pct:pct(bookedPnl),open_contribution_pct:pct(openPnl),
    open_return_pct:on(openPnl,deployed),booked_return_pct:on(bookedPnl,bookedValue),booked_value:bookedValue,
    booked_pnl:bookedPnl,open_pnl:openPnl,
    // 2026-11-12: count verified open positions whose P/L is missing, so the UI never shows a missing mark as zero.
    open_pnl_valued:verOpen.filter(r=>Number.isFinite(num(r.open_pnl))).length,open_pnl_missing:verOpen.filter(r=>!Number.isFinite(num(r.open_pnl))).length,
    // verified-only closed counts: numerator and denominator on the same basis; unverified exits stay separate.
    exited_verified:verExited.length,
    booked_pnl_missing:verExited.filter(r=>!Number.isFinite(num(r.booked_pnl))).length,total_entry_value:entryValue,deployed_value:deployed,open:open.length,exited:exited.length,pending,
    latest_valuation_time:val?val.latest_mark_time:null,
    unverified_exits_excluded:unv.length,execution_policy:(view.ledger||{}).execution_policy||null,first_entry:null,last_entry:null,closed_positive_rate:null,
    multi_day:true,runner:view.runner,completed_week:view.completed_week,eligible_session:view.eligible_session,
    fresh_long:((view.entries||{}).long||[]).length,fresh_short:((view.entries||{}).short||[]).length};
  return {summary,records};
}
const api={ID,LABEL,merge};root.MastTab=api;if(typeof module!=='undefined')module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
