"""PAPER_LIQUIDITY_MAX_V1 for both MAST weekly adapters. Shared byte-identical (Native qtn/, Chartink root).

mast_core.py (Core V1.1 identity, shared) is NOT modified. Sizing wraps the frozen book:
  A. exits/marks for every symbol first, with pending entries hidden from that pass (review R3);
  B. only then the entry-only capacity request (total deadline) and one frozen sizing decision per signal;
  C. a fresh quote fetch; an entry fills only on a trade strictly after its sizing decision (review R1),
     with the frozen integer quantity. Missing/invalid size leaves the signal PENDING (it can still expire).
Round-2 fixes (19 Nov):
  S2  each SIZED decision is persisted in the book DB (table paper_mast_reservations) and reused by later polling
      cycles and after a restart until it fills or its FILL_WINDOW_S passes (EXPIRED; only then a new decision).
  S3  the sizing evidence is put into the position BEFORE its first write (the frozen on_quote's own _save), and the
      reservation is marked FILLED in the same transaction; any failure rolls the whole fill back (signal stays
      PENDING, reservation stays usable). A filled position can never be committed without its evidence/identity.
Absent policy: the adapters keep their legacy loop unchanged (this module is not called).
"""
import json
from datetime import datetime

try:                                    # Native package
    from . import paper_quantity as pq
except ImportError:                     # Chartink flat layout
    import paper_quantity as pq


def _signals_of(book):
    return book.__dict__.get('signals')


def exits_only(book, symbol, q, now):
    """Run the frozen on_quote with every PENDING signal hidden: exits, square-offs and marks only."""
    real = book.signals
    own = _signals_of(book)

    def hidden(state=None):
        return [] if state == 'PENDING' else real(state)
    book.signals = hidden
    try:
        return book.on_quote(symbol, q, now)
    finally:
        if own is None:
            del book.signals
        else:
            book.signals = own


TABLE = 'paper_mast_reservations'


def _db(book):
    return getattr(book, 'db', None)


def _ensure(book):
    db = _db(book)
    if db is not None:
        db.execute('CREATE TABLE IF NOT EXISTS %s(signal_id TEXT NOT NULL,decision_at TEXT NOT NULL,symbol TEXT,'
                   'state TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(signal_id,decision_at))' % TABLE)
    return db


def active_reservation(book, sig_id):
    """The persisted SIZED decision for this signal, or None. Test doubles without a DB keep it on the instance."""
    db = _ensure(book)
    if db is None:
        return book.__dict__.setdefault('_paper_reservations', {}).get(str(sig_id))
    r = db.execute('SELECT payload FROM %s WHERE signal_id=? AND state=? ORDER BY decision_at DESC LIMIT 1' % TABLE,
                   (str(sig_id), 'SIZED')).fetchone()
    return json.loads(r[0]) if r else None


def _put(book, sig, sizing, ident):
    db = _ensure(book)
    rec = {'signal_id': str(sig['id']), 'symbol': sig.get('symbol'), 'paper_quantity': sizing, 'identity': ident}
    if db is None:
        book.__dict__.setdefault('_paper_reservations', {})[str(sig['id'])] = rec
        return rec
    db.execute('INSERT OR REPLACE INTO %s VALUES(?,?,?,?,?)' % TABLE,
               (str(sig['id']), str(sizing['decision_at']), sig.get('symbol'), 'SIZED', json.dumps(rec, default=str)))
    return rec


def _close(book, rec, state, now, reason=None):
    db = _db(book)
    if db is None:
        book.__dict__.setdefault('_paper_reservations', {}).pop(rec['signal_id'], None)
        return
    db.execute('UPDATE %s SET state=?,payload=? WHERE signal_id=? AND decision_at=?' % TABLE,
               (state, json.dumps(dict(rec, closed_at=str(now), reason=reason), default=str),
                rec['signal_id'], str(rec['paper_quantity']['decision_at'])))


def enter(book, symbol, q, now, sig, sizing, ident):
    """Fill exactly one signal with its frozen quantity, atomically with its evidence (round-2 S3).

    The evidence is injected into the position dict before the frozen on_quote's first _save of it, so every write
    of that position (entry and mark) carries paper_quantity / paper_quantity_identity / paper_fill; the reservation
    row is marked FILLED inside the same transaction. On ANY exception the transaction is rolled back (no position,
    signal still PENDING, reservation still SIZED) and the exception is re-raised. Other signals stay hidden."""
    real_signals, own_signals = book.signals, _signals_of(book)
    real_save, own_save = book._save, book.__dict__.get('_save')
    db = _db(book)
    fill = {'basis': 'FIRST VALID QUOTE AFTER SIZING DECISION; PAPER NOT BROKER FILL',
            'decision_at': sizing['decision_at']}
    marked = []

    def only(state=None):
        rows = real_signals(state)
        return [r for r in rows if r['id'] == sig['id']] if state == 'PENDING' else rows

    def save(p, at):
        mine = p.get('signal_id') == sig['id']
        if mine and 'paper_quantity' not in p:
            p.update(paper_quantity=sizing, paper_quantity_identity=ident, quantity_basis=sizing['basis'],
                     paper_fill=dict(fill, fill_trade_time=p.get('entry_quote_time')))
        res = real_save(p, at)
        if mine and not marked and db is not None and p.get('state') == 'OPEN':
            rec = active_reservation(book, sig['id'])
            if rec is not None:
                _close(book, rec, 'FILLED', at, 'position ' + str(p.get('id')))
            marked.append(True)
        return res

    book.signals, book._save = only, save
    try:
        res = book.on_quote(symbol, q, now, sizing['quantity'], pq.ID)
    except BaseException:
        if db is not None:
            db.rollback()
        raise
    finally:
        if own_signals is None:
            del book.signals
        else:
            book.signals = own_signals
        if own_save is None:
            del book._save
        else:
            book._save = own_save
    if db is None:
        book.__dict__.setdefault('_paper_reservations', {}).pop(str(sig['id']), None) if marked else None
    return res


def _usable(q):
    """An explicit non-OK desk status is never used. A quote without a status field (both adapters' desks always set
    one) is passed on; the frozen on_quote._quote_ok still requires ltp>0, an in-session ltt, age <= quote_max_age_s
    and no future trade time."""
    return bool(q) and q.get('status', 'OK') == 'OK'


def _note_unknown(book, now, sig, reason):
    seen = book.__dict__.setdefault('_paper_size_unknown', {})
    if seen.get(sig['id']) != reason:
        seen[sig['id']] = reason
        try:
            book._event(now, 'ENTRY_SIZE_UNKNOWN', sig['symbol'], signal=sig['id'], reason=reason)
            book.db.commit()
        except AttributeError:
            pass


def run_sized(book, syms, fetch, clock, sizer_for, ident):
    """fetch(symbols)->{symbol: quote}; clock()->aware now; sizer_for(symbols, now)->callable or None."""
    out = {}
    q1 = fetch(syms)
    t1 = clock()
    for s in sorted(syms):                                   # A: existing exposure first, no network in between
        q = q1.get(s) or {}
        out[s] = exits_only(book, s, q if _usable(q) else None, t1) or 'APPLIED'
    pending = [g for g in book.signals('PENDING')]
    info = {'identity': ident, 'pending': len(pending), 'sized': 0, 'filled': 0, 'unknown': 0, 'reused': 0, 'expired': 0}
    if not pending:
        return out, q1, info
    t_res = t1                                               # no extra clock read: decision timing is unchanged
    ready, need = [], []                                     # S2: reuse a persisted decision until it fills or expires
    for g in pending:
        rec = active_reservation(book, g['id'])
        if rec is not None and pq.expired(rec['paper_quantity'], t_res):
            _close(book, rec, 'EXPIRED', t_res, 'no valid trade after the decision within %ss' % pq.FILL_WINDOW_S)
            info['expired'] += 1
            rec = None
        if rec is not None:
            info['reused'] += 1
            ready.append((g, rec['paper_quantity'], rec.get('identity', ident)))
        else:
            need.append(g)
    if _db(book) is not None:
        book.db.commit()
    if need:
        try:                                                 # B: entry-only capacity, after exits
            sizer = sizer_for({g['symbol'] for g in need}, clock())
            info.update(capacity_elapsed_s=getattr(sizer, 'elapsed_s', None), batches=getattr(sizer, 'batches', None))
        except Exception as exc:
            sizer, info['capacity_error'] = None, type(exc).__name__ + ': ' + str(exc)[:160]
        decided = clock()
        info['decided_at'] = decided.isoformat() if isinstance(decided, datetime) else str(decided)
        for g in need:
            hz = 'intraday' if book._intraday(g['side']) else 'delivery'
            d = pq.safe(sizer, g['symbol'], hz, decided) if sizer is not None else \
                pq.decision(None, hz, decided, info.get('capacity_error') or 'capacity service unavailable')
            if not d.get('quantity'):
                info['unknown'] += 1
                _note_unknown(book, decided, g, str(d.get('reason')))
                continue
            _put(book, g, d, ident)
            info['sized'] += 1
            ready.append((g, d, ident))
        if _db(book) is not None:
            book.db.commit()                                 # the frozen decision survives the cycle and a restart
    if not ready:
        return out, q1, info
    q2 = fetch({g['symbol'] for g, _, _ in ready})           # C: quotes fetched AFTER every decision used here
    t2 = clock()
    for g, d, who in ready:
        q = q2.get(g['symbol']) or {}
        if not _usable(q):
            continue
        ok, why = pq.fill_ok(d, q.get('ltt'))
        if not ok:
            _note_unknown(book, t2, g, 'no trade after sizing decision: ' + str(why))
            continue
        try:
            out[g['symbol']] = enter(book, g['symbol'], q, t2, g, d, who) or 'APPLIED'
        except Exception as exc:                             # S3: rolled back; signal PENDING, decision reusable
            info.setdefault('fill_errors', []).append({'signal': g['id'], 'error': type(exc).__name__ + ': ' + str(exc)[:160]})
            out[g['symbol']] = 'FILL_ROLLED_BACK'
            continue
        if any(p.get('signal_id') == g['id'] for p in book.positions()):
            info['filled'] += 1
    return out, q1, info
