"""PAPER_LIQUIDITY_MAX_V1 entry reservations for both Chartink entry engines (review fix R1/R3, 19 Nov 2026).

Only used when a sizing policy is active; absent policy, the engines keep their legacy immediate entry.
  capture k : run() advances every existing call of every version FIRST; a new candidate that passes every
              existing gate becomes an AWAITING_SIZE reservation (no call, no P/L, no network inside run()).
  after k   : architecture_report sizes all reservations of the capture in ONE bounded capacity request
              (size_pending) -> SIZED with a frozen integer quantity, or UNKNOWN (never a fallback/captured average).
  capture k+n: the reservation fills at THAT capture's own observed price, only if the capture was observed
              strictly after the sizing decision and within CHARTINK_FILL_WINDOW_S; else it waits or EXPIRES.
              Round-2 fix S1: the engine re-runs its FULL admission (cutoff, cover veto, regime, safety ...) for
              that capture first; the reservation fills only if a new entry would be admitted now, else REFUSED.
The pre-decision candidate price is kept only as `decision_reference`. At fill, the original stop must still be on
the correct side and within the engine's stop-distance limit; targets keep their original R-multiples.
"""
import json
from datetime import datetime, timezone

import paper_quantity as pq

TABLE = 'paper_entry_reservations'
CHARTINK_FILL_WINDOW_S = 180          # three 60-second captures; same bound as the 180 s source-freshness rule
ACTIVE = ('AWAITING_SIZE', 'SIZED')


def ensure(db):
    db.execute('CREATE TABLE IF NOT EXISTS %s(session TEXT,hash TEXT,side TEXT,symbol TEXT,observed TEXT,state TEXT,'
               'payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol,observed))' % TABLE)


def _active(db, day, digest, side, symbol):
    return db.execute('SELECT observed,state,payload FROM %s WHERE session=? AND hash=? AND side=? AND symbol=? AND state IN (?,?) '
                      'ORDER BY observed DESC LIMIT 1' % TABLE, (day, digest, side, symbol) + ACTIVE).fetchone()


def _set(db, day, digest, side, symbol, observed, state, payload):
    db.execute('UPDATE %s SET state=?,payload=? WHERE session=? AND hash=? AND side=? AND symbol=? AND observed=?' % TABLE,
               (state, json.dumps(payload), day, digest, side, symbol, observed))


def reserve(db, day, digest, side, symbol, observed, candidate):
    ensure(db)
    db.execute('INSERT OR IGNORE INTO %s VALUES(?,?,?,?,?,?,?)' % TABLE,
               (day, digest, side, symbol, observed, 'AWAITING_SIZE',
                json.dumps({'candidate': candidate, 'reserved_capture': observed})))


def _refit(c, q, observed, max_stop_pct):
    side = c['side']
    sign = 1 if side == 'long' else -1
    stop, q0 = c.get('initial_stop'), c.get('entry_ltp', c.get('ltp'))
    if not isinstance(q, (int, float)) or q <= 0 or not isinstance(stop, (int, float)) or stop <= 0:
        return None, 'PRICE_OR_STOP_MISSING'
    risk = sign * (q - stop)
    if risk <= 0:
        return None, 'STOP_ON_WRONG_SIDE_AT_FILL'
    if max_stop_pct is not None and risk / q * 100 > max_stop_pct:
        return None, 'STOP_DISTANCE_LIMIT_AT_FILL'
    out = dict(c, ltp=q, entry_ltp=q, entry_time=observed, last_observed_capture=observed, trailing_stop=stop,
               trailing_history=[dict(observed_at_utc=observed, trail_stop=stop)], gain_since_entry_pct=0,
               mfe_pct=0, mae_pct=0, risk_pct=risk / q * 100)
    r0 = sign * (q0 - stop) if isinstance(q0, (int, float)) else None
    for t in ('target1', 'target2'):
        if isinstance(c.get(t), (int, float)) and r0 and r0 > 0:
            out[t] = q + sign * risk * (sign * (c[t] - q0) / r0)
    if 'entry_range_low' in c:
        out['entry_range_low'] = min(c['entry_range_low'], q)
        out['entry_range_high'] = max(c['entry_range_high'], q)
    return out, None


def peek(db, day, digest, side, symbol, observed, q):
    """-> ('NONE'|'WAIT'|'DROPPED'|'FILLABLE', handle). Round-2 fix S1 (19 Nov): never fills by itself.

    FILLABLE only means the sizing decision is usable at this capture (strictly after decision_at, inside the window,
    with a usable price). The engine must then run its FULL current admission for this capture (cutoff/first-call
    time, cover veto, regime, entry safety, confluence ...) and call fill() only if a new entry would be admitted now;
    otherwise refuse() with the blockers. A reservation therefore can never enter after the last-entry cutoff."""
    ensure(db)
    row = _active(db, day, digest, side, symbol)
    if not row:
        return 'NONE', None
    at, state, payload = row[0], row[1], json.loads(row[2])
    handle = dict(at=at, payload=payload)
    if state == 'AWAITING_SIZE':
        try:
            stale = (pq.moment(observed) - pq.moment(at)).total_seconds() > CHARTINK_FILL_WINDOW_S
        except (TypeError, ValueError):
            stale = True
        if stale:                                   # sizing never ran (crash/outage): never block the symbol all day
            _set(db, day, digest, side, symbol, at, 'EXPIRED', dict(payload, closed_at=observed, reason='NEVER_SIZED'))
            return 'DROPPED', None
        return 'WAIT', handle                       # sized after this capture's runs (size_pending)
    ok, why = pq.fill_ok(payload['paper_quantity'], observed, CHARTINK_FILL_WINDOW_S)
    if why == 'EXPIRED':
        _set(db, day, digest, side, symbol, at, 'EXPIRED', dict(payload, closed_at=observed, reason='NO_LATER_CAPTURE_IN_WINDOW'))
        return 'DROPPED', None
    if not ok or q is None:
        return 'WAIT', handle
    return 'FILLABLE', handle


def refuse(db, day, digest, side, symbol, handle, observed, reason):
    _set(db, day, digest, side, symbol, handle['at'], 'REFUSED', dict(handle['payload'], closed_at=observed, reason=reason))


def fill(db, day, digest, side, symbol, handle, current, q, observed, max_stop_pct):
    """current = the candidate the engine's full admission built at THIS capture (all gates passed).
    -> (call, None) with the frozen quantity, or (None, reason) after marking the reservation REFUSED."""
    c, bad = _refit(current, q, observed, max_stop_pct)
    if bad:
        refuse(db, day, digest, side, symbol, handle, observed, bad)
        return None, bad
    payload, sz = handle['payload'], handle['payload']['paper_quantity']
    c.update(quantity=sz['quantity'], quantity_basis=sz['basis'], quantity_source=sz['policy'], paper_quantity=sz,
             paper_quantity_identity=payload.get('identity'),
             paper_fill={'basis': 'FIRST USABLE CAPTURE OBSERVED AFTER SIZING DECISION THAT ALSO PASSES EVERY CURRENT '
                                  'ENTRY GATE; PAPER NOT BROKER FILL',
                         'decision_at': sz['decision_at'], 'fill_capture': observed,
                         'admission': 'RE-EVALUATED AT FILL CAPTURE',
                         'decision_reference': {'ltp': payload['candidate'].get('entry_ltp'), 'capture': handle['at']}})
    _set(db, day, digest, side, symbol, handle['at'], 'FILLED', dict(payload, closed_at=observed))
    return c, None


def blocked_reason(diagnostics, side, symbol):
    """Why this capture's admission did not reach an entry for (side, symbol): its last diagnostic, else no confluence."""
    for d in reversed(diagnostics):
        if d.get('symbol') == symbol and d.get('side') == side:
            parts = list(d.get('blockers') or []) or [d.get('reason') or 'NOT_ADMITTED']
            return 'NOT_ADMISSIBLE_AT_FILL: ' + ','.join(str(p) for p in parts)
    return 'NOT_ADMISSIBLE_AT_FILL: NO_CURRENT_CONFLUENCE'


def settle(db, day, digest, fillable, diagnostics, observed):
    """End of run(): every FILLABLE reservation the admission did not consume is REFUSED with its blockers."""
    for (side, symbol), handle in fillable.items():
        reason = blocked_reason(diagnostics, side, symbol)
        refuse(db, day, digest, side, symbol, handle, observed, reason)
        diagnostics.append(dict(symbol=symbol, side=side, reason='PAPER_RESERVATION_REFUSED_AT_FILL', blockers=[reason], families=[]))


def size_pending(db, sizer_for, clock=lambda: datetime.now(timezone.utc), identity=None):
    """After ALL versions' runs for a capture: one bounded capacity request for every AWAITING_SIZE reservation."""
    ensure(db)
    rows = db.execute('SELECT session,hash,side,symbol,observed,payload FROM %s WHERE state=?' % TABLE,
                      ('AWAITING_SIZE',)).fetchall()
    info = {'reservations': len(rows), 'sized': 0, 'unknown': 0}
    if not rows:
        return info
    try:
        sizer = sizer_for({r[3] for r in rows}, clock())
        info.update(capacity_elapsed_s=getattr(sizer, 'elapsed_s', None), batches=getattr(sizer, 'batches', None))
    except Exception as exc:
        sizer, info['capacity_error'] = None, type(exc).__name__ + ': ' + str(exc)[:160]
    decided = clock()
    for day, digest, side, symbol, observed, raw in rows:
        p = json.loads(raw)
        d = pq.safe(sizer, symbol, 'intraday', decided) if sizer is not None else \
            pq.decision(None, 'intraday', decided, info.get('capacity_error') or 'capacity service unavailable')
        p.update(paper_quantity=d, identity=identity)
        if d.get('quantity'):
            info['sized'] += 1
            _set(db, day, digest, side, symbol, observed, 'SIZED', p)
        else:
            info['unknown'] += 1
            _set(db, day, digest, side, symbol, observed, 'UNKNOWN', dict(p, reason=d.get('reason')))
    return info
