(function(root){
 function describe(c){
  const status=String(c?.lifecycle_status||c?.signal||c?.action||'').toUpperCase();
  const exit=!!c?.return_frozen||/EXIT|REVERSAL|TRAIL HIT/.test(status);
  const watch=!c||c.quote_stale||c.candidate_kind==='WATCHLIST'||/WATCH|STALE|REVIEW/.test(status);
  const state=exit?'exit':watch?'watch':/ENTRY READY/.test(status)?'ready':/ACTIVE|PROTECTION|RUNNER|T1 HIT/.test(status)?'active':'watch';
  const diamond=c?.candidate_kind!=='WATCHLIST'&&/DIAMOND/.test(c?.tier||'');
  const short=c?.side==='short';
  return {state,gem:diamond?(short?'Red Diamond':'Diamond'):'Pearl',icon:diamond?'◆':'●',gemClass:diamond?(short?'gem-red':'gem-diamond'):'gem-pearl',status:state==='exit'?'EXIT ALERT':state==='ready'?'ENTRY READY':state==='active'?'ACTIVE':'WATCH'};
 }
 const num=v=>{const n=typeof v==='string'&&v.trim()!==''?Number(v):v;return typeof n==='number'&&Number.isFinite(n)?n:null;};
 // One radar row per session/side/symbol. Each paper ledger keeps its own call (ledgers[]); a real call represents the
 // group in preference to a watchlist row. First-seen order is kept, so the caller's ranking is unchanged.
 function groupRadar(list){
  const out=[],at=new Map(),isCall=x=>x.candidate_kind!=='WATCHLIST';
  for(const c of list||[]){
   const k=JSON.stringify([c.session_date,c.side,c.symbol]),i=at.get(k);
   if(i===undefined){at.set(k,out.length);out.push({...c,ledgers:[c]});continue;}
   const ledgers=out[i].ledgers;ledgers.push(c);
   if(!isCall(out[i])&&isCall(c))out[i]={...c,ledgers};
  }
  return out;
 }
 function ledgerName(c){
  const rv=String(c?.rules_version||'');
  if(c?.candidate_kind==='WATCHLIST')return 'Watch';
  if(/MAST_WEEKLY/.test(rv))return 'MAST';
  if(c?.strategy==='core_diamond_v1'||/core-diamond/.test(rv))return 'Core';
  const m=rv.match(/-(C\d)-/);if(m)return m[1];
  if(/-SHADOW-|shadow/i.test(rv))return 'Shadow';
  if(/v20\.0/.test(rv))return 'Main v20';
  return rv.split(/[@ ·]/)[0]||'—';
 }
 // Since-call for the card header. A multi-day (MAST) position, or a call without its own value, uses the position
 // record (it carries since_call_pct, not gain_since_entry_pct); otherwise the call's own value is kept unchanged.
 // Booked return when the position is frozen. `pr` is the paper record when the card was opened from it.
 function sinceCall(c,pr){
  const p=c?.position_details||pr||null;
  if(p&&(p.multi_day||num(c?.gain_since_entry_pct)===null)){
   if(p.return_frozen)return {pct:num(p.booked_pct),frozen:true,source:'position'};
   let v=num(p.since_call_pct)??num(p.return_pct);
   const e=num(p.entry_price),l=num(p.ltp);
   if(v===null&&e&&l!==null)v=Math.round(10000*(p.side==='short'?-1:1)*(l/e-1))/100;
   if(v!==null)return {pct:v,frozen:false,source:'position'};
  }
  return {pct:num(c?.gain_since_entry_pct),frozen:!!c?.return_frozen,source:c&&num(c.gain_since_entry_pct)!==null?'call':null};
 }
 // SL / T1 for the execution panel. A MAST position (weekly long; same-day short) has no stop or target by design and never borrows
 // another ledger's levels; a watchlist row is not a call, so no plan exists yet.
 function plan(c,pr){
  const p=pr||c?.position_details||null;
  // MAST weekly records (multi-day, no fixed stop/target). A Core lifecycle record carries its own plan even when multi-day.
  if(p&&!p.lifecycle_id&&(p.multi_day||/MAST_WEEKLY/.test(String(p.strategy||p.rules_version||''))))return {stop:null,target:null,missing:p.side==='short'?'None · MAST short squares off 15:20 same day':'None · weekly MAST exit'};
  const stop=num(p?.trailing_stop)??num(c?.trailing_stop)??num(c?.initial_stop);
  const target=num(p?.target1)??num(c?.target1)??num(c?.t1)??num(c?.targets?.[0]);
  const missing=stop===null&&target===null&&!p&&c?.candidate_kind==='WATCHLIST'?'Not set · watchlist, no call':null;
  return {stop,target,missing};
 }
 // Shared empty-field wording for Main and Core cards: a field the record's policy does not use (listed by the source in
 // not_used) says so; an absent value says "Not recorded". Values are never borrowed from another strategy.
 function why(c,k,v){
  const nu=(c&&c.not_used)||[];
  if(nu.includes(k)||(k==='entry_range'&&nu.includes('entry_range_low')))return 'Not used by this policy';
  if(c&&(v==null||v===''||v==='—'||v==='— – —'))return 'Not recorded';
  return v;
 }
 root.CardVisuals={describe,groupRadar,ledgerName,sinceCall,plan,why};
 if(typeof module!=='undefined'&&module.exports)module.exports=root.CardVisuals;
})(globalThis);
