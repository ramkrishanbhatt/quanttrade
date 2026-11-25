"""Research sizing arithmetic from explicit inputs; no broker orders."""
from decimal import Decimal, ROUND_FLOOR

def calculate(side, entry, stop, risk_budget, max_notional, max_quantity,
              lot_step=1, cost_allowance_per_share=0):
    def dec(v):
        d=Decimal(str(v))
        if not d.is_finite(): raise ValueError('Inputs must be finite')
        return d
    e,s,r,n,m,l,c=map(dec,(entry,stop,risk_budget,max_notional,max_quantity,lot_step,cost_allowance_per_share))
    if side not in ('long','short'): raise ValueError('Side must be long or short')
    if min(e,s,r,n,m,l)<=0 or c<0: raise ValueError('Positive price/budgets/caps required; costs cannot be negative')
    if m!=m.to_integral_value() or l!=l.to_integral_value(): raise ValueError('Quantity caps and lot step must be integers')
    distance=e-s if side=='long' else s-e
    if distance<=0: raise ValueError('Stop must be below long entry or above short entry')
    risk_per_share=distance+c
    limits={'risk':r/risk_per_share,'notional':n/e,'quantity_cap':m}
    q=(min(limits.values())/l).to_integral_value(rounding=ROUND_FLOOR)*l
    return {'quantity':int(q),'risk_per_share':str(risk_per_share),'planned_risk':str(q*risk_per_share),'notional':str(q*e),'limiting_cap':min(limits,key=limits.get),'broker_eligibility':'NOT_VERIFIED','stop_gap_risk':'Can exceed planned risk'}
