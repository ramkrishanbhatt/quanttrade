/* Shared lifecycle presentation state for every Native dashboard card (pure; display only).
   Status colour is decided by LIFECYCLE alone, never by side (LONG/SHORT) and never by P/L:
     diamond + sparkle : FRESH — qualified, eligible, timely candidate only
     green             : ACTIVE (long or short)
     amber             : PROTECTION · EXIT_PENDING (signal sent, still exposed) · DEGRADED (stale/unhealthy data)
     red               : EXITED (booked P/L frozen) · EXPIRED · REJECTED
     grey              : UNKNOWN · WATCH · SIGNAL_ONLY (not a position)
   It never changes ledger states, quantities, stops, fills or totals; it only names what the record already says. */
(function(root){
const DEF={FRESH:['diamond','FRESH','Fresh, entry-eligible candidate'],
  ACTIVE:['green','ACTIVE','Position open'],
  PROTECTION:['amber','PROTECTION','Profit protection / protective stop engaged; still open'],
  EXIT_PENDING:['amber','EXIT PENDING','Exit signalled, not filled: still exposed'],
  DEGRADED:['amber','DEGRADED','Price data stale or feed unhealthy: last-known values; still open'],
  EXITED:['red','EXITED','Closed: booked P/L frozen'],
  EXPIRED:['red','EXPIRED','Earlier-session or timed-out setup: history, not a new call'],
  REJECTED:['red','REJECTED','Blocked by an admission gate'],
  WATCH:['grey','WATCH','Observed, not entry-eligible'],
  SIGNAL_ONLY:['grey','SIGNAL ONLY','Signal recorded; not a position and not counted in P/L'],
  UNKNOWN:['grey','UNKNOWN','State cannot be established from the record']};
function make(state,extra){const d=DEF[state]||DEF.UNKNOWN,s=DEF[state]?state:'UNKNOWN';
  return {state:s,tone:d[0],label:d[1],text:(extra?extra+' · ':'')+d[2],sparkle:s==='FRESH'};}
const up=v=>String(v==null?'':v).toUpperCase();
function fromPaper(p,ctx){
  if(!p||typeof p!=='object')return make('UNKNOWN');
  if(p.signal_only)return make('SIGNAL_ONLY',p.paper_state||'');
  const st=up(p.paper_state);
  if(p.return_frozen===true)return make('EXITED',p.exit_reason||'');
  if(/^EXIT(_| )PENDING/.test(st))return make('EXIT_PENDING',p.exit_pending_reason||'');
  if(st==='EXITED')return make('UNKNOWN','EXITED label without a frozen booked return');
  if(st===''||st==='OPEN'||st==='ACTIVE'){
    if(p.quote_stale||!(ctx&&ctx.healthy))return make('DEGRADED');
    if(p.profit_protection_reached)return make('PROTECTION');
    return make('ACTIVE');
  }
  return make('UNKNOWN',p.paper_state);
}
// Radar / centre-card call. ctx = {healthy, session, isActive(c)}: isActive is the dashboard's existing active() test.
function fromCall(c,ctx){
  if(!c||typeof c!=='object')return make('UNKNOWN');
  const st=up(c.lifecycle_status||c.signal||c.action);
  // Only a frozen return is a closed record. An exit status without one is a signal not yet filled: still exposed.
  if(c.return_frozen===true)return make('EXITED',c.lifecycle_status||'');
  if(/EXIT|REVERSAL|TRAIL HIT|TRAIL STOP/.test(st))return make('EXIT_PENDING',(c.exit_pending_reason||c.lifecycle_status||'')+' · return not frozen');
  if(ctx&&ctx.session&&c.session_date&&c.session_date!==ctx.session)return make('EXPIRED',c.session_date);
  if(!(ctx&&ctx.healthy)||c.quote_stale)return make('UNKNOWN','no live quote');
  const live=!!(ctx&&ctx.isActive&&ctx.isActive(c));
  if(/PROTECTION/.test(st)||(c.profit_protection_reached&&/ACTIVE|RUNNER|T1 HIT/.test(st)))return make('PROTECTION');
  if(/ACTIVE|RUNNER|T1 HIT/.test(st))return make(live?'ACTIVE':'DEGRADED');
  if(/ENTRY READY/.test(st)&&live&&c.fresh!==false&&c.candidate_kind!=='WATCHLIST'&&/DIAMOND/.test(c.tier||''))return make('FRESH');
  return make('WATCH',c.lifecycle_status||'');
}
// One resolver for the card AND its progress strip: position record first (paper), then gem, then call.
function resolve(c,pr,ctx){if(!c)return make('UNKNOWN');if(pr)return fromPaper(pr,ctx);if(c.gem)return fromGem(c.gem);return fromCall(c,ctx);}
// Progress-strip stage (DISCOVERED 0 · WATCH 1 · ENTRY READY 2 · ACTIVE 3 · PROTECTION 4 · EXITED 5) from the resolved state.
// States that say nothing about the stage (UNKNOWN, EXPIRED, WATCH, DEGRADED of a call) fall back to the record's own status
// text, so a stale ACTIVE position never shows WATCH. pending = exit signalled, not filled; unknown = state not established.
const STAGE={FRESH:2,ACTIVE:3,DEGRADED:3,PROTECTION:4,EXIT_PENDING:5,EXITED:5};
function stage(s,c){
  const st=up(c&&(c.lifecycle_status||c.signal||c.action));
  let i=STAGE[s&&s.state];
  if(i===undefined)i=c&&c.return_frozen?5:/PROTECTION/.test(st)||(c&&c.profit_protection_reached)?4:/ACTIVE|RUNNER|T1 HIT|DEGRADED/.test(st)?3:/ENTRY READY|FRESH/.test(st)?2:c?1:0;
  return {index:i,pending:!!s&&s.state==='EXIT_PENDING',unknown:!!s&&s.state==='UNKNOWN'};
}
// Gems records arrive with a server-resolved state (qtn/gems.py); the tone is re-derived here, never trusted.
function fromGem(g){return make(g&&DEF[g.state]?g.state:'UNKNOWN',g&&g.state_text||'');}
const esc=v=>String(v==null?'':v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function badge(s){return '<span class="lc-badge lc-'+esc(s.tone)+(s.sparkle?' lc-sparkle':'')+'" title="'+esc(s.text||'')+'">'+(s.sparkle?'◆ ':'')+esc(s.label||s.state)+'</span>';}
const api={fromPaper,fromCall,fromGem,resolve,stage,badge,make,STATES:Object.keys(DEF)};
root.LifecycleState=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
