/* Persist declared positions independently of signal history. No broker orders. */
(function(root){
  const number=v=>{if(v===null||v===undefined||v==='')return null;const n=Number(String(v).replace(/[₹,%\s,]/g,''));return Number.isFinite(n)?n:null;};
  // Closed (frozen) records: booked fields are canonical; fallback is frozen entry/exit prices; never the current LTP.
  const dir=p=>p.side==='short'?-1:1;
  function bookedPct(p){const b=number(p.booked_pct);if(b!==null)return b;const e=number(p.entry_price),x=number(p.exit_price);return e!==null&&e>0&&x!==null?(x/e-1)*100*dir(p):null;}
  function bookedPnl(p){const b=number(p.booked_pnl);if(b!==null)return b;const q=number(p.quantity),e=number(p.entry_price),x=number(p.exit_price);return q!==null&&e!==null&&x!==null?(x-e)*q*dir(p):null;}
  function profit(p){if(p.return_frozen)return bookedPnl(p);const supplied=number(p.overall_pnl);if(supplied!==null)return supplied;const q=number(p.quantity),e=number(p.entry_price),l=number(p.exit_price??p.ltp);return q!==null&&e!==null&&l!==null?(l-e)*q*(p.side==='short'?-1:1):null;}
  function returnPct(p){if(p.return_frozen)return bookedPct(p);const supplied=number(p.return_pct);if(supplied!==null)return supplied;const e=number(p.entry_price),l=number(p.exit_price??p.ltp);return e!==null&&e>0&&l!==null?(l/e-1)*100*(p.side==='short'?-1:1):null;}
  function sinceCall(p){return number(p.since_call_pct);}
  // ENTRY quality in Core's frozen ranking order (core_paper.ranking_key 'score'): groups passed, distinct credit groups,
  // uncalibrated score, news-update tie-break, later original first qualification, then symbol and id. Display order
  // only: it never feeds selection, quantities or limits. A score is not a probability; news is not positive sentiment.
  function qualityKey(p){const q=p.entry_quality||p.quality;if(!q)return null;const g=number(q.groups_passed),s=number(q.score);if(g===null||s===null)return null;
    const t=Date.parse(q.first_qualified_at);return [-g,-(number(q.credit_groups)??0),-s,-(q.news_update===true?1:0),Number.isFinite(t)?-t:Infinity];}
  const ident=p=>[String(p.symbol??''),String(p.lifecycle_id??p.id??'')];
  function byIdentity(a,b){const x=ident(a),y=ident(b);return x[0]<y[0]?-1:x[0]>y[0]?1:x[1]<y[1]?-1:x[1]>y[1]?1:0;}
  function byQuality(a,b,dir){const x=qualityKey(a),y=qualityKey(b);
    if(x===null||y===null)return x===y?byIdentity(a,b):x===null?1:-1;   // quality not recorded: always last, either direction
    for(let i=0;i<x.length;i++)if(x[i]!==y[i])return (x[i]<y[i]?-1:1)*dir;
    return byIdentity(a,b);}
  // Derived from the records actually shown (never a literal or a limit). Closed net losses use booked NET where recorded.
  function counts(items){const list=items||[],closed=list.filter(p=>p.return_frozen);
    const net=p=>number(p.booked_net_pnl??p.booked_net_pl);
    return {positions:list.length,open:list.length-closed.length,closed:closed.length,symbols:new Set(list.map(p=>p.symbol)).size,
      closedNetLoss:closed.filter(p=>net(p)!==null&&net(p)<0).length,closedNetUnknown:closed.filter(p=>net(p)===null).length};}
  function countsLabel(c){return `${c.positions} position${c.positions===1?'':'s'} · ${c.open} open/pending · ${c.closed} closed`+
    (c.closed?` (${c.closedNetLoss} net loss${c.closedNetUnknown?', '+c.closedNetUnknown+' net not recorded':''})`:'')+` · ${c.symbols} symbol${c.symbols===1?'':'s'}`;}
  function qualityLabel(q){if(!q)return 'Entry quality not recorded';const n=v=>number(v);
    return `Entry quality (as admitted): ${n(q.groups_passed)??'?'} groups passed · ${n(q.credit_groups)??'?'} independent credit${n(q.credit_groups)===1?'':'s'} · score ${n(q.score)===null?'?':n(q.score).toFixed(1)} (uncalibrated, not a probability)`+
      (q.news_update===true?' · news update (tie-break only; not positive sentiment)':
       q.news_status==='NO_UPDATE_FOUND'?' · no matched news item in the checked local sources (not proof of no news)':
       ' · news UNKNOWN ('+(q.news_status||(q.news_update===false?'input status not recorded':'not recorded'))+')');}
  const LEGEND='A call is an idea, not a trade · a paper position is a simulated entry · an open mark is not booked · net includes estimated fees · quality is uncalibrated entry evidence, not a probability';
  function order(items,sort='profit-desc',promoted=null){return [...items].sort((a,b)=>{
    if(promoted&&(a.id===promoted||b.id===promoted))return a.id===promoted?-1:1;
    const field=sort.replace(/-(asc|desc)$/,'');
    if(field==='quality')return byQuality(a,b,sort.endsWith('asc')?-1:1);
    const read=p=>field==='date'?Date.parse(p.traded_at||p.entry_time||p.position_date):field==='symbol'?String(p.symbol):field==='side'?String(p.side):field==='action'?String(p.return_frozen?'BOOKED':p.signal||p.action||''):field==='return'?returnPct(p):field==='sincecall'?sinceCall(p):field==='session'?number(p.session_change_pct):field==='profit'?profit(p):number(p[field]);
    const av=read(a),bv=read(b);
    if(['symbol','side','action'].includes(field))return String(av).localeCompare(String(bv))*(sort.endsWith('asc')?1:-1);
    const aa=Number.isFinite(av)?av:null,bb=Number.isFinite(bv)?bv:null;
    if(aa===null||bb===null)return aa===bb?String(a.symbol).localeCompare(String(b.symbol)):aa===null?1:-1;
    return (aa-bb)*(sort.endsWith('asc')?1:-1)||String(a.symbol).localeCompare(String(b.symbol));
  });}
  function create(call,quantity,now=new Date().toISOString()){
    const q=number(quantity),price=number(call.ltp);if(!q||q<1||!Number.isInteger(q)||!price||price<=0)throw Error('Enter a whole-number quantity and use a valid captured price.');
    return {id:JSON.stringify([call.session_date,call.rules_version,call.side,call.symbol]),symbol:call.symbol,side:call.side,traded_at:now,entry_price:price,quantity:q,ltp:price,source:'Declared trade',call_entry:call.entry_ltp,signal_key:call.key,stop:call.trailing_stop??call.initial_stop??call.stop};
  }
  function mark(p,call,healthy){
    const result={...p,ltp:call?.ltp??p.ltp,stop:call?.trailing_stop??p.stop,signal:call?.lifecycle_status||'Quote unavailable',quote_stale:!call||call.quote_stale||!healthy};
    if(!result.exit_price&&call?.return_frozen&&Date.parse(call.exit_signal_time||call.exit_signal_time_utc)>=Date.parse(p.traded_at)){
      result.exit_price=number(call.exit_signal_ltp);result.exit_time=call.exit_signal_time||call.exit_signal_time_utc;
    }
    return result;
  }
  root.PositionModel={number,profit,returnPct,bookedPct,bookedPnl,sinceCall,order,create,mark,qualityKey,qualityLabel,counts,countsLabel,LEGEND};
  if(typeof module!=='undefined')module.exports=root.PositionModel;
})(typeof window!=='undefined'?window:globalThis);
