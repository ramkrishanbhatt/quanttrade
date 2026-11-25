"""Simulated-clock adapter over the production StrategyRunner, using an in-memory ledger.

An event packet MUST carry the original as-of snapshots and timestamped quotes. Candle-only data cannot
supply exchange ATP or order-book history. Missing fields remain UNKNOWN; no synthetic institutional flow.
This adapter never reads settings, creates a broker client, or writes a production database.
"""
from datetime import date,datetime
from qtn.engine import StrategyRunner
from qtn.ledger import Ledger
from qtn.registry import known_fields
from qtn.features import Snapshot
from .data import parity

def replay(rules,session,events,reference=None):
    L=Ledger(':memory:');r=StrategyRunner(rules,L,date.fromisoformat(session),100,known_fields())
    previous=None;quotes={}
    try:
        for event in events:
            t=datetime.fromisoformat(event['time'])
            if t.tzinfo is None:raise ValueError('Event timestamps must be timezone-aware')
            if previous and t<previous:raise ValueError('Events out of chronological order')
            previous=t;kind=event['kind'];sym=event.get('symbol');now=t.isoformat()
            if kind=='boundary':
                B=datetime.fromisoformat(event['boundary'])
                if B>t:raise ValueError('Future boundary')
                for m in event['members']:
                    snap=Snapshot()
                    for k,v in m['snapshot'].items():snap.put(k,v)
                    if m.get('snapshot_available_at') and datetime.fromisoformat(m['snapshot_available_at'])>t:
                        raise ValueError('Snapshot unavailable at decision time')
                    q=dict(m.get('quote') or {})
                    for k in ('recv','ltt'):
                        if isinstance(q.get(k),str):q[k]=datetime.fromisoformat(q[k])
                        if q.get(k) and q[k]>t:raise ValueError('Future quote')
                    quotes[m['instrument_key']]=q
                    r.eval_families(m['symbol'],B,snap,m['kinds'],True,m['fresh'])
                    r.on_exit_events(m['symbol'],B,q, t,now)
                    r.trail(m['symbol'],B,snap,now)
                    if 'm5' in m['kinds']:
                        if r.health_cfg:r.health_check(m['symbol'],B,snap,q,t,now)
                        r.evaluate_bucket(m['symbol'],m['instrument_key'],B,snap,q,True,t)
                r.finalize_boundary(B,now)
                r.time_exit(B,quotes,t,now)
            elif kind=='quote':
                q=dict(event['quote'])
                for k in ('recv','ltt'):q[k]=datetime.fromisoformat(q[k])
                if max(q['recv'],q['ltt'])>t:raise ValueError('Future quote')
                if event.get('instrument_key'):quotes[event['instrument_key']]=q
                r.on_quote(sym,q,[],now,90)
            elif kind=='completed_bar':
                from qtn.bars import Bar
                b=event['bar'];start=datetime.fromisoformat(b['start'])
                bar=Bar(start,1,b['open'],b['high'],b['low'],b['close'],b['volume'],'rest')
                if bar.end>t:raise ValueError('Forming bar not observable')
                r.on_bars(sym,[bar],t,now)
            else:raise ValueError('Unsupported event '+kind)
        positions=[__import__('json').loads(x[0]) for x in L.db.execute('select payload_json from positions')]
        return {'positions':positions,'parity':parity(reference,positions) if reference is not None else {'status':'NOT_CHECKED'},
         'scope':'Production runner event adapter; caller must attest original snapshots/coverage. Entry parity alone is insufficient.'}
    finally:L.db.close()
