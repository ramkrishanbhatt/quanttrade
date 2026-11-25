"""Offline research arithmetic, NOT wired into either app or any order path.

Cash/account-risk caps are intentionally absent, per owner direction 18 Nov.
Callers must supply already validated, timestamped volumes for the intended entry
and liquidation windows. These inputs are share volumes, never money or average
trade size. An estimate is not a fill guarantee. Participation/stress are explicit
research parameters; this file activates no defaults in a trading application.
"""
from decimal import Decimal, ROUND_FLOOR


def capacity(*, entry_volume=None, exit_volume=None, daily_volume=None,
             lot_size=None, participation=None, daily_participation=None,
             stress=None, allocated_qty=None, child_volume=None, depth_qty=None,
             order_limit=None, impact_limit=None, fresh=False, eligible=False):
    out = {'mode': 'RESEARCH_ONLY', 'cash_cap': 'OWNER_EXCLUDED',
           'liquidity_ceiling': None, 'remaining_ceiling': None,
           'child_ceiling': None, 'status': 'UNKNOWN', 'missing': []}

    def d(value, name, zero=True, whole=False):
        if value is None:
            out['missing'].append(name)
            return None
        if isinstance(value, bool):
            raise ValueError(name+' must be numeric, not bool')
        x=Decimal(str(value))
        if not x.is_finite() or x < 0 or (not zero and x == 0):
            raise ValueError(name+' invalid')
        if whole and x != x.to_integral_value():
            raise ValueError(name+' must be integral')
        return x

    try:
        e=d(entry_volume,'entry_volume'); x=d(exit_volume,'exit_volume')
        v=d(daily_volume,'daily_volume'); lot=d(lot_size,'lot_size',False,True)
        p=d(participation,'participation',False)
        pd=d(daily_participation,'daily_participation',False)
        h=d(stress,'stress',False)
        if any(t is None for t in (e,x,v,lot,p,pd,h)):
            return out
        if max(p,pd,h)>1:
            raise ValueError('fractions must be <= 1')
        def floorlot(value):
            return int((value/lot).to_integral_value(rounding=ROUND_FLOOR)*lot)
        caps={'entry_window':floorlot(h*p*e),
              'exit_window':floorlot(h*p*x),
              'daily_participation':floorlot(h*pd*v)}
        out.update(caps=caps, liquidity_ceiling=min(caps.values()),
                   binding=[k for k,q in caps.items() if q==min(caps.values())],
                   status='MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL')
        if out['liquidity_ceiling']==0:
            return dict(out,status='NO_CAPACITY',remaining_ceiling=0,child_ceiling=0)
        reserved=d(allocated_qty,'allocated_qty',whole=True)
        if reserved is not None:
            out['remaining_ceiling']=floorlot(max(Decimal(0),Decimal(out['liquidity_ceiling'])-reserved))
        depth=d(depth_qty,'depth_qty',whole=True)
        child_v=d(child_volume,'child_volume')
        broker=d(order_limit,'order_limit',whole=True)
        impact=d(impact_limit,'impact_limit',whole=True)
        if fresh is not True:out['missing'].append('fresh_valid_quote_and_phase')
        if eligible is not True:out['missing'].append('verified_product_and_instrument_eligibility')
        if out['missing']:
            return out
        child_liq=Decimal(floorlot(h*p*child_v))
        out['child_liquidity_ceiling']=int(child_liq)
        out['child_ceiling']=floorlot(min(Decimal(out['remaining_ceiling']),child_liq,depth,broker,impact))
        out['status']='PRECHECK_ESTIMATE_NOT_A_FILL_GUARANTEE' if out['child_ceiling'] else 'NO_CAPACITY'
        return out
    except (ValueError, ArithmeticError) as exc:
        return dict(out,status='UNKNOWN',liquidity_ceiling=None,remaining_ceiling=None,
                    child_ceiling=None,error=str(exc))
