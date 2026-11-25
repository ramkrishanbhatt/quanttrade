/* Auto paper ledger helpers (pure). Booked values come only from frozen records; percentages are never summed. */
(function(root){
const n=v=>typeof v==='number'&&Number.isFinite(v)?v:null;
function today(records,session){return (records||[]).filter(p=>p&&p.session_date===session);}
function totals(paper,manual,PM){
  let bookedPnl=0,openPnl=0,open=0,booked=0,pending=0;
  for(const p of paper||[]){
    if(p.signal_only)continue;
    if(p.return_frozen){booked++;bookedPnl+=n(p.booked_pnl)??0;}
    else{open++;if(p.paper_state==='EXIT PENDING QUOTE')pending++;else openPnl+=n(p.open_pnl)??0;}
  }
  for(const p of manual||[]){const v=n(PM.profit(p));if(p.return_frozen){booked++;bookedPnl+=v??0;}else{open++;openPnl+=v??0;}}
  return {bookedPnl,openPnl,open,booked,pending};
}
function lakh(paper){let booked=0,open=0,costs=0;for(const p of paper||[]){const v=n(p.pnl_1l);if(p.paper_state==='EXIT PENDING QUOTE')continue;costs+=200;if(p.return_frozen)booked+=v??0;else open+=v??0;}return {booked,open,costs};}
// Ledger identity = strategy + config hash (+ session, filtered by the caller). Tab key: the strategy id for the one current
// config of that strategy; strategy@config_hash for previous (monitor-only) or otherwise duplicated configs. Legacy
// summaries without a strategy fall back to rules_version.
function ledgerKeys(sums){
  const cur=new Map();for(const x of sums||[])if(x.strategy&&!x.monitor_only)cur.set(x.strategy,(cur.get(x.strategy)||0)+1);
  return (sums||[]).map(x=>!x.strategy?String(x.rules_version):!x.monitor_only&&cur.get(x.strategy)===1?x.strategy:x.strategy+'@'+(x.config_hash||x.rules_version));
}
function inLedger(p,x){
  if(!p||!x)return false;
  if(x.strategy)return p.strategy===x.strategy&&(p.ruleset_hash==null||x.config_hash==null||p.ruleset_hash===x.config_hash);
  return p.rules_version===x.rules_version;
}
const api={today,totals,lakh,ledgerKeys,inLedger};root.PaperLedger=api;if(typeof module!=='undefined')module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
