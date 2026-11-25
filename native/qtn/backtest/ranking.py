"""Raw-ledger ranking, with explicit denominators and finite-sample uncertainty."""
import collections,csv,json,math,random,statistics
from pathlib import Path
from .data import read_only

def wilson(w,n,z=1.95996398454):
 if not n:return [None,None]
 p=w/n;d=1+z*z/n;m=(p+z*z/(2*n))/d;e=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
 return [100*max(0,m-e),100*min(1,m+e)]

def cluster_interval(days,seed=731,repetitions=2000):
 if len(days)<2:return [None,None]
 rng=random.Random(seed);v=[]
 for _ in range(repetitions):
  a=[days[rng.randrange(len(days))] for _ in days];den=sum(x[1] for x in a)
  if den:v.append(100*sum(x[0] for x in a)/den)
 v.sort();return [v[int(.025*(len(v)-1))],v[int(.975*(len(v)-1))]]

def stats(ps):
 cl=[p for p in ps if p['closed']];unknown=[p for p in ps if not p['closed']]
 if not ps:return {'n':0}
 gross=[p['gross_pct'] for p in cl];net=[p['net_pct'] for p in cl if p['net_pct'] is not None]
 wins=[x for x in gross if x>0];loss=[x for x in gross if x<0];nw=[x for x in net if x>0];nl=[x for x in net if x<0]
 den=sum(p['notional'] for p in ps);closedden=sum(p['notional'] for p in cl);gp=sum(p['gross_pnl'] for p in cl);cost=sum(p['cost'] or 0 for p in cl);hascost=all(p['cost'] is not None for p in cl) and bool(cl)
 day=collections.defaultdict(list)
 for p in ps:day[p['session']].append(p)
 daily=[]
 for d,r in sorted(day.items()):
  rr=[p for p in r if p['closed']];dd=sum(p['notional'] for p in r);g=sum(p['gross_pnl'] for p in rr);cc=sum(p['cost'] or 0 for p in rr)
  daily.append({'session':d,'n':len(r),'closed':len(rr),'unresolved':len(r)-len(rr),'entry_value':dd,'gross_booked_contribution':100*g/dd if dd else None,'net_booked_contribution':100*(g-cc)/dd if dd and hascost else None,'net_pnl':g-cc if hascost else None})
 dc=[d for d in daily if not d['unresolved']];ci=cluster_interval([(d['net_pnl'],d['entry_value']) for d in dc]) if hascost else [None,None]
 payoff=statistics.mean(nw)/abs(statistics.mean(nl)) if nw and nl else None
 pnl=[p['gross_pnl']-(p['cost'] or 0) for p in cl];positive=sum(x for x in pnl if x>0);negative=-sum(x for x in pnl if x<0);top=sum(sorted(pnl,reverse=True)[:3]);total=sum(pnl)
 return {'n':len(ps),'closed':len(cl),'unresolved':len(unknown),'gross_wins':len(wins),'gross_losses':len(loss),'gross_flats':sum(x==0 for x in gross),'gross_win_rate_pct':100*len(wins)/len(cl) if cl else None,'wilson95_pct':wilson(len(wins),len(cl)),
  'net_win_rate_pct':100*len(nw)/len(net) if net else None,'avg_win_gross_pct':statistics.mean(wins) if wins else None,'avg_loss_gross_pct':statistics.mean(loss) if loss else None,
  'gross_payoff_ratio':statistics.mean(wins)/abs(statistics.mean(loss)) if wins and loss else None,'net_wilson95_pct':wilson(len(nw),len(net)),
  'avg_win_net_pct':statistics.mean(nw) if nw else None,'avg_loss_net_pct':statistics.mean(nl) if nl else None,'net_payoff_ratio':payoff,'break_even_win_rate_pct':100/(1+payoff) if payoff else None,
  'mean_gross_trade_pct':statistics.mean(gross) if gross else None,'expectancy_net_trade_pct':statistics.mean(net) if net else None,'expectancy_net_currency':statistics.mean(pnl) if hascost else None,
  'net_profit_factor_currency':positive/negative if hascost and negative else None,'gross_profit_factor_currency':sum(p['gross_pnl'] for p in cl if p['gross_pnl']>0)/(-sum(p['gross_pnl'] for p in cl if p['gross_pnl']<0)) if any(p['gross_pnl']<0 for p in cl) else None,
  'total_entry_value':den,'closed_entry_value':closedden,'booked_gross_pnl':gp,'costs_closed':cost if hascost else None,'booked_contribution_gross_pct':100*gp/den if den else None,'booked_contribution_net_pct':100*(gp-cost)/den if den and hascost else None,
  'closed_only_notional_net_pct':100*(gp-cost)/closedden if closedden and hascost else None,'dates_with_trades':len(day),'all_frozen_dates':len(dc),'positive_net_dates':sum(d['net_booked_contribution']>0 for d in dc if d['net_booked_contribution'] is not None),
  'session_cluster95_net_pct':ci,'top3_net_currency':top if hascost else None,'top3_fraction_total_net_pct':100*top/total if hascost and total>0 else None,'top3_fraction_positive_pnl_pct':100*top/positive if hascost and positive else None,
  'unresolved_all_loss_win_rate_pct':100*len(wins)/len(ps),'unresolved_all_win_win_rate_pct':100*(len(wins)+len(unknown))/len(ps),'daily':daily,
  'best_session':max(dc,key=lambda d:d['net_booked_contribution'] if hascost else d['gross_booked_contribution']) if dc else None,'worst_session':min(dc,key=lambda d:d['net_booked_contribution'] if hascost else d['gross_booked_contribution']) if dc else None,
  'ci_warning':'Wilson assumes independent closed trades; clustered session bootstrap is exploratory with very few dates. Not a corrected multiple-testing or serial-dependence interval. Open outcomes and missing capture can bias both.'}

def build(root,out,through='2026-11-03'):
 root=Path(root);groups=collections.defaultdict(list);sources=[]
 c=read_only(root/'data/quanttrade_next.sqlite3')
 for r in c.execute('select payload_json from positions where session_date<=?',(through,)):
  p=json.loads(r[0]);closed=bool(p.get('return_frozen'));d=p['quantity']*p['entry_price'];cost=p.get('modeled_costs',{}).get('total') if closed else None
  groups['Native '+p['strategy']+'@'+p['ruleset_hash']].append({'session':p['session_date'],'symbol':p['symbol'],'closed':closed,'notional':d,'gross_pct':p.get('booked_pct') if closed else None,'gross_pnl':p.get('booked_pnl',0) if closed else 0,'cost':cost,'net_pct':100*(p['booked_pnl']-cost)/d if closed and cost is not None else None})
 c.close();seen={}
 for path in [root.parent/'chrome_capture_test/archive/evidence_learning_archive_2026-10-27.sqlite3',root.parent/'chrome_capture_test/quanttrade_evidence.sqlite3']:
  c=read_only(path);sources.append(str(path))
  for r in c.execute('select session,hash,side,symbol,payload from architecture_calls where session<=?',(through,)):
   p=json.loads(r[4])
   if 'personal-alert-first-v20.' in p['rules_version']:seen[tuple(r[:4])]=p
  c.close()
 for p in seen.values():
  closed=bool(p.get('return_frozen'));d=p.get('quantity',0)*p.get('entry_ltp',0)
  if not d:continue
  g=p.get('gain_since_entry_pct') if closed else None
  groups['Chartink '+p['rules_version']+'@'+p['config_hash']].append({'session':p['session_date'],'symbol':p['symbol'],'closed':closed,'notional':d,'gross_pct':g,'gross_pnl':d*g/100 if g is not None else 0,'cost':None,'net_pct':None})
 result={k:stats(v) for k,v in groups.items()};out=Path(out);out.mkdir(parents=True,exist_ok=True)
 (out/'rule_ranking.json').write_text(json.dumps({'through':through,'scope':'All recorded matching strategies through cutoff, including 16 October Chartink; not just last eleven dates','strategies':result,'sources':sources},indent=2))
 rows=[]
 for k,v in result.items():rows.append({'strategy':k,**{x:y for x,y in v.items() if x not in ('daily','best_session','worst_session')}})
 with (out/'rule_ranking.csv').open('w') as f:
  w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
 lines=['# Independent rule ranking','', 'Returns below are pooled booked contributions on all entry value, not profit per trade. Open exposure remains in the denominator. Costs are indicative. Chartink costs unavailable.','', '| Strategy | Closed / unresolved | Gross win % [Wilson95] | Mean net/trade % | Pooled gross contribution % | Pooled net contribution % | Session bootstrap95 % | Positive net/all-frozen days |','|---|---|---|---|---|---|---|---|']
 for k,v in sorted(result.items(),key=lambda kv:(kv[1]['booked_contribution_net_pct'] is None,-(kv[1]['booked_contribution_net_pct'] or 0))):
  fmt=lambda x:'NA' if x is None else f'{x:.4f}'
  lines.append('| '+k.split('@')[0]+' | '+str(v['closed'])+' / '+str(v['unresolved'])+' | '+fmt(v['gross_win_rate_pct'])+' '+str([round(x,2) if x is not None else None for x in v['wilson95_pct']])+' | '+fmt(v['expectancy_net_trade_pct'])+' | '+fmt(v['booked_contribution_gross_pct'])+' | '+fmt(v['booked_contribution_net_pct'])+' | '+str([round(x,4) if x is not None else None for x in v['session_cluster95_net_pct']])+' | '+str(v['positive_net_dates'])+'/'+str(v['all_frozen_dates'])+' |')
 lines+=['','Wilson intervals are optimistic when trades co-move. Session bootstrap uses all-frozen dates only, not proof of clean feed coverage. No multiple-comparison adjustment; six dates cannot establish reliable leadership. Full payoff, profit factor, concentration, best/worst sessions and unresolved outcome bounds are in JSON/CSV.','', 'An all-recorded-session Chartink ranking includes 16 October. Claude’s starting figures were from an eleven-session window that excluded that date. Do not call those figures all-history totals.','', 'A 44% win rate requires average net win / average net loss above (1−0.44)/0.44 ≈1.273 merely to break even under the same per-trade weighting. Portfolio expectancy still depends on actual sizing and capital allocation.']
 (out/'RULE_RANKING.md').write_text('\n'.join(lines));return result
