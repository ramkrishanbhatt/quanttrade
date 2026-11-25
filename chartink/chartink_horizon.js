/* Chartink horizon adapter (display only, 17 Nov 2026). Horizon comes ONLY from Chartink's own recorded rules metadata:
   /api/report.horizon_policy = {rules_version: {time_exit_ist, source}} read from the rule files (live_dashboard.py).
   A rules version with a recorded same-day time exit is INTRADAY (long) / SAME-DAY SHORT (short), with that deadline.
   No policy entry -> HORIZON ? (never inferred from side, profit, card colour or name). MAST weekly records are left to
   ArmTiles' own MAST rule (WEEKLY). It never changes rules, ranking, quantities, exits or ledgers. */
(function(root){
'use strict';
const MAST=/^MAST_/;
// A real IST clock time HH:MM (00:00–23:59). Shape alone is not enough: 99:99 is UNKNOWN (17 Nov review F3).
const CLOCK=/^([01]\d|2[0-3]):[0-5]\d$/;
const validClock=t=>typeof t==='string'&&CLOCK.test(t);
const isMast=r=>!!r&&(MAST.test(String(r.strategy||''))||MAST.test(String(r.rules_version||'')));
function policyFor(r,policy){const v=r&&r.rules_version;return v&&policy&&Object.prototype.hasOwnProperty.call(policy,v)?policy[v]:null;}
// The deadline that applies to a record. A record's OWN frozen time exit (if it carries one) wins; the current rules
// file for its version is used otherwise. Invalid values, or a record value that contradicts the rules file -> null.
function deadline(r,policy){
  if(!r)return null;const p=policyFor(r,policy),own=r.time_exit_ist,cur=p?p.time_exit_ist:undefined;
  if(own!==undefined&&own!==null){if(!validClock(own))return null;if(cur!==undefined&&cur!==null&&cur!==own)return null;return own;}
  return validClock(cur)?cur:null;
}
function horizon(r,policy){
  if(!r||isMast(r))return null;                       // null = let ArmTiles decide (MAST -> WEEKLY)
  if(!deadline(r,policy))return ['unknown'];
  return r.side==='short'?['intraday_short']:r.side==='long'?['intraday_long']:['unknown'];
}
function install(AT,getPolicy){if(AT)AT.horizonResolver=r=>horizon(r,getPolicy());}
function chips(AT,r,session,policy){return AT?AT.chips(r,{session,deadline:deadline(r,policy)}):'';}
// Per-horizon tiles for one ledger. Only records whose horizon is RECORDED are split; others are counted, never guessed.
// ctx.healthy=false (the dashboard's feed/session health): open marks are NOT fresh, so open records are passed as stale
// COPIES (unvalued, counted) while closed records keep their frozen booked values. Inputs are never mutated (F1).
function tiles(AT,records,session,policy,ctx){
  if(!AT)return '';ctx=ctx||{};const unhealthy=ctx.healthy===false;
  const known=[],unknown=[];
  for(const r0 of records||[]){const r=unhealthy&&!r0.return_frozen?{...r0,quote_stale:true}:r0;
    const h=horizon(r,policy);if(h===null)known.push(r);else if(h[0]==='unknown')unknown.push(r);else known.push({...r,arm:h[0]});}
  const body=AT.render(known,session,{closedText:ctx.closedText});
  const feed=unhealthy&&known.some(r=>!r.return_frozen)?`<div class="hz-feed-note" style="font-size:10px;color:#f5c46b;margin-top:2px">Feed or session not live: open positions are not valued here (last-known marks are not fresh). Realised P&amp;L stays frozen at exit.</div>`:'';
  const src=`<div class="hz-src-note" style="font-size:10px;color:#8593B0;margin-top:2px">Horizon = the same-day time exit in each version's current rules file (a record's own frozen value wins; conflicts show HORIZON ?).</div>`;
  const why=r=>{const p=policyFor(r,policy);if(r.time_exit_ist!==undefined&&r.time_exit_ist!==null&&!validClock(r.time_exit_ist))return 'record time exit '+JSON.stringify(r.time_exit_ist)+' is not a valid clock time';
    if(p&&r.time_exit_ist&&validClock(p.time_exit_ist)&&p.time_exit_ist!==r.time_exit_ist)return 'record time exit '+r.time_exit_ist+' contradicts the rules file ('+p.time_exit_ist+')';
    if(!policy)return 'horizon policy unavailable from the server';if(!p)return 'version not found in the current rules files';
    return (p.reason||'no valid time exit recorded')+(p.time_exit_values?' '+JSON.stringify(p.time_exit_values):'')+(p.source?' · '+p.source:'');};
  const groups=new Map();for(const r of unknown){const k=(r.rules_version||'unversioned')+': '+why(r);groups.set(k,(groups.get(k)||0)+1);}
  const note=unknown.length?`<div class="hz-unknown-note" style="font-size:10px;color:#94a3b8;margin-top:2px"><span class="hz hz-un">HORIZON ?</span>${unknown.length} position${unknown.length===1?'':'s'} not split by horizon: ${[...groups].map(([k,n])=>esc(k)+(n>1?' ('+n+')':'')).join(' · ')}</div>`:'';
  return body+feed+note+(body?src:'');
}
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const api={horizon,deadline,install,chips,tiles,isMast,validClock};
root.ChartinkHorizon=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
