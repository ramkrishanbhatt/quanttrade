"""Core reporting helpers (descriptive only). Kept OUT of Core's account identity (core_runtime.CORE_MODULES):
changing a report must never start new Core paper accounts. Never writes or retunes a policy."""
from __future__ import annotations
from .core_paper import at,positive

TIME_SLOTS=(('09:15','09:30'),('09:30','10:00'),('10:00','10:30'),('10:30','11:00'),('11:00','12:00'),('12:00','13:00'),('13:00','14:00'),('14:00','15:30'))
def time_slot(t):
 """IST entry-time bucket label, e.g. '10:00-10:30'. Outside market hours -> 'OUTSIDE'."""
 hm=at(t).strftime('%H:%M')
 for a,b in TIME_SLOTS:
  if a<=hm<b:return a+'-'+b
 return 'OUTSIDE'
def time_slot_evidence(positions,session=None,min_sessions=20,min_trades=30):
 """Descriptive: closed Core positions by (config, method, arm, side, IST entry slot). Never changes a policy.
 Returns are booked net (estimated fees) and gross, as % of entry notional. Small samples are labelled."""
 g={}
 for p in positions:
  if p.get('state')!='EXITED' or (session and p.get('entry_session')!=str(session)):continue
  try:
   notional=p['entry_price']*p['quantity']
   if not positive(notional):continue
   key=(p['config_hash'],p['method'],p['arm'],p['side'],time_slot(p['entry_time']))
   net=100*p['booked_net_pl']/notional;gross=100*p['booked_pl']/notional
  except (KeyError,TypeError,ValueError):continue
  r=g.setdefault(key,{'n':0,'wins':0,'net_sum':0.,'gross_sum':0.,'sessions':set()})
  r['n']+=1;r['wins']+=net>0;r['net_sum']+=net;r['gross_sum']+=gross;r['sessions'].add(p['entry_session'])
 out=[]
 for (h,m,a,side,slot),r in sorted(g.items()):
  ses=len(r['sessions'])
  out.append({'config_hash':h,'method':m,'arm':a,'side':side,'slot':slot,'n':r['n'],'sessions':ses,
              'win_rate_pct':round(100*r['wins']/r['n'],1),'mean_net_return_pct':round(r['net_sum']/r['n'],3),
              'mean_gross_return_pct':round(r['gross_sum']/r['n'],3),
              'conclusion':'INSUFFICIENT SAMPLE' if ses<min_sessions or r['n']<min_trades else 'DESCRIPTIVE ONLY — needs a new policy version and forward test before any slot filter'})
 return out


SLOT_NOTE='Entry-time slots (IST) are descriptive research. Later entries hold for less time before the deadline, so slot differences are partly holding-time effects. No slot filter is applied.'
def add_time_slots(research,positions,session):
 """Adds time_slots_today / time_slots_all / time_slot_note to a Core research() dict."""
 research.update(time_slots_today=time_slot_evidence(positions,session),time_slots_all=time_slot_evidence(positions),time_slot_note=SLOT_NOTE)
 return research
