"""Prospective PAPER-only quantity policy. Cash is excluded by owner direction 19 Nov.

Uses the existing reviewed LIQCAP volume proxy as a simulated position target, NOT
an executable order maximum. No broker, depth, market impact or fill guarantee.
Independent strategy accounts may each test the same target; never sum them as
one executable allocation. Existing positions are never resized.

Shared byte-identical by Native (qtn/) and Chartink. Contract (review fix R1-R4, 19 Nov):
- decision() validates every container level; malformed input remains UNKNOWN. Owner 20 Nov: the policy key
  missing_volume_fallback_quantity (owner-set, e.g. 10 PAPER shares; absent = block as before) is used ONLY when the
  feed is live and the volume inputs alone are missing; every other guard (stale feed, unknown instrument/lot,
  malformed row, other errors, fill-after-decision) still blocks. Status FALLBACK_PAPER_TARGET, fallback=True.
- A sized entry is a reservation: quantity and evidence are frozen at `decision_at`; the fill must be a later
  observed trade (fill_ok) (R1).
- RemoteSizer has a total wall-clock deadline across all batches and bodies and a bounded number of live fetch
  threads; callers request capacity only after existing positions were processed (R3).
- identity() fingerprints the sizing implementation and the exact effective policy so a sizing change is a new
  study identity (R4).
"""
import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

ID = 'PAPER_LIQUIDITY_MAX_V1'
MAX_AGE_S = 60                 # capacity must be this fresh at the sizing decision
FILL_WINDOW_S = 60             # a reservation expires if no valid later trade arrives within this many seconds
REQUEST_TIMEOUT_S = 2.0        # per socket operation
TOTAL_DEADLINE_S = 3.0         # whole RemoteSizer construction: every batch, header and body
MAX_BODY_BYTES = 4_000_000
MAX_LIVE_FETCHES = 4           # bounded resource use if a service hangs (threads finish at their socket timeout)
MODELLED = 'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL'
HORIZONS = ('intraday', 'delivery')
_live = [0]
_live_lock = threading.Lock()


def native_root():
    override = os.environ.get('QTN_APP_ROOT')
    if override:
        return Path(override)
    for p in Path(__file__).resolve().parents:
        if (p/'quanttrade_next/qtn').is_dir():
            return p/'quanttrade_next'
    raise RuntimeError('Native application root not found')


def moment(v):
    t = datetime.fromisoformat(v) if isinstance(v, str) else v
    if not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None:
        raise ValueError('timezone-aware time required')
    return t


def load_policy(now, data_dir=None):
    """Missing/disabled/pre-effective -> legacy. Malformed existing policy -> enabled but UNKNOWN, never fallback."""
    try:
        path = Path(data_dir) / 'paper_sizing_policy.json' if data_dir is not None else native_root()/'data/paper_sizing_policy.json'
        if not path.exists():
            return None
        p = json.loads(path.read_text())
        if not isinstance(p, dict) or type(p.get('enabled')) is not bool:
            raise ValueError('invalid sizing policy')
        if not p['enabled']:
            return None
        if p.get('id') != ID:
            raise ValueError('unsupported sizing policy')
        if 'missing_volume_fallback_quantity' in p and not _whole(p['missing_volume_fallback_quantity']):
            raise ValueError('missing-volume fallback must be a positive whole share quantity')
        # Session date is IST, independent of machine timezone.
        from zoneinfo import ZoneInfo
        from datetime import date
        effective = date.fromisoformat(p['effective_from'])
        if moment(now).astimezone(ZoneInfo('Asia/Kolkata')).date() < effective:
            return None
        return p
    except Exception as exc:
        return {'id': ID, 'enabled': True, 'error': type(exc).__name__ + ': ' + str(exc)}


def identity(policy, files):
    """Sizing implementation + exact effective policy. Any byte or parameter change gives a new hash."""
    h = hashlib.sha256(json.dumps(policy, sort_keys=True, default=str).encode())
    names = []
    for f in files:
        f = Path(f)
        h.update(b'\0' + f.name.encode() + b'\0' + f.read_bytes())
        names.append(f.name)
    return {'policy_id': ID, 'identity_hash': h.hexdigest()[:16], 'modules': names,
            'policy_hash': hashlib.sha256(json.dumps(policy, sort_keys=True, default=str).encode()).hexdigest()[:16]}


def native_files(qtn_dir):
    return [Path(qtn_dir)/n for n in ('paper_quantity.py', 'liquidity_capacity.py', 'capacity_reference.py')]


def _whole(v):
    return type(v) is int and v >= 1


def _obj(v, what):
    if not isinstance(v, dict):
        raise ValueError('%s is %s, not an object' % (what, type(v).__name__))
    return v


def decision(row, horizon, now, error=None, symbol=None, fallback_quantity=None):
    """Freeze one paper target. Only explicitly missing volume may use the configured paper fallback."""
    out = {'policy': ID, 'cash_limit': None, 'cash_basis': 'OWNER_EXCLUDED', 'quantity': None,
           'status': 'UNKNOWN', 'horizon': horizon, 'decision_at': None,
           'basis': 'Modelled liquidity target; PAPER, not an executable maximum or guaranteed fill',
           'allocation': 'independent paper account; never sum across strategies/apps'}
    try:
        n = moment(now)
        out['decision_at'] = n.isoformat()
        if error:
            raise ValueError(error)
        if horizon not in HORIZONS:
            raise ValueError('unknown sizing horizon %r' % (horizon,))
        if row is None:
            raise ValueError('capacity missing')
        _obj(row, 'capacity row')
        # Peek (without raising) so a stale-only row keeps its own stale_reason as the diagnostic.
        hz0 = row.get('horizons')
        r0 = hz0.get(horizon) if isinstance(hz0, dict) else None
        r0 = r0 if isinstance(r0, dict) else {}
        missing = r0.get('missing')
        volume_missing = (r0.get('status') == 'UNKNOWN' and r0.get('liquidity_ceiling') is None
                          and not r0.get('error') and isinstance(missing, list) and bool(missing)
                          and all(isinstance(x, str) and x in ('entry_volume', 'exit_volume', 'daily_volume')
                                  for x in missing))
        use_fallback = _whole(fallback_quantity) and volume_missing
        # No volume reference can exist when insufficient bars are held. Distinguish that from a stale feed.
        missing_reference_only = (row.get('feed_current') is True and row.get('volume_reference_missing') is True)
        if row.get('stale') is not False and not (use_fallback and missing_reference_only):
            raise ValueError(str(row.get('stale_reason') or 'capacity missing/stale'))
        if symbol is not None and row.get('symbol') is not None and row.get('symbol') != symbol:
            raise ValueError('capacity row is for %r, not %r' % (row.get('symbol'), symbol))
        age = (n - moment(row.get('as_of'))).total_seconds()
        if not 0 <= age <= MAX_AGE_S:
            raise ValueError('capacity timestamp is future or older than 60 seconds')
        lot = row.get('lot_size')
        hz = _obj(row.get('horizons'), 'horizons')
        r = _obj(hz.get(horizon), 'horizons.' + horizon)
        if use_fallback:
            if not _whole(lot) or fallback_quantity % lot:
                raise ValueError('fallback does not fit a verified whole lot')
            if not _whole(r.get('window_minutes')):
                raise ValueError('capacity window missing')
            out.update(quantity=fallback_quantity, status='FALLBACK_PAPER_TARGET', fallback=True,
                       fallback_reason=r.get('reason') or 'missing ' + ', '.join(missing),
                       modelled_liquidity_ceiling=None, capacity_status='UNKNOWN',
                       capacity_as_of=row['as_of'], lot_size=lot, window_minutes=r['window_minutes'],
                       liquidity_policy=row.get('policy'), inputs=row.get('inputs'),
                       instrument_key=row.get('instrument_key'), parameters=row.get('_policy_parameters'),
                       basis='PAPER FALLBACK: %d shares; volume unavailable; not a liquidity estimate or executable size'
                             % fallback_quantity)
            return out
        q = r.get('liquidity_ceiling')
        if not _whole(lot) or not _whole(q) or q % lot:
            raise ValueError('positive whole-lot liquidity capacity unavailable')
        if r.get('status') != MODELLED:
            raise ValueError(str(r.get('reason') or 'capacity not modelled'))
        if not _whole(r.get('window_minutes')):
            raise ValueError('capacity window missing')
        out.update(quantity=q, status='MODELLED_PAPER_TARGET', capacity_as_of=row['as_of'], lot_size=lot,
                   window_minutes=r['window_minutes'], liquidity_policy=row.get('policy'),
                   caps=r.get('caps'), binding=r.get('binding'), inputs=row.get('inputs'),
                   instrument_key=row.get('instrument_key'), parameters=row.get('_policy_parameters'))
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
        out['reason'] = type(exc).__name__ + ': ' + str(exc)
    return out


def fill_ok(sizing, trade_time, window_s=FILL_WINDOW_S):
    """R1: a sized fill must be a trade strictly after the sizing decision, within window_s of it."""
    try:
        d, t = moment(sizing['decision_at']), moment(trade_time)
        if t <= d:
            return False, 'trade not after sizing decision'
        if (t - d).total_seconds() > window_s:
            return False, 'EXPIRED'
        if not _whole(sizing.get('quantity')):
            return False, 'no quantity'
        return True, None
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return False, type(exc).__name__ + ': ' + str(exc)


def expired(sizing, now):
    try:
        return (moment(now) - moment(sizing['decision_at'])).total_seconds() > FILL_WINDOW_S
    except (KeyError, TypeError, ValueError, AttributeError):
        return True


class NativeSizer:
    """No I/O or future bars: compute from completed inputs already held by the Native desk."""
    def __init__(self, desk, policy):
        self.desk, self.policy = desk, policy
        self.calls, self.total_s, self.max_s = 0, 0.0, 0.0      # under-lock cost profile (review R3)

    def __call__(self, symbol, horizon, now=None):
        t0 = time.perf_counter()
        try:
            from .liquidity_capacity import instrument_capacity, feed_freshness, BAR_STALE_AFTER, POLICY
            now = moment(now or self.desk.clock())
            if self.policy.get('error'):
                raise ValueError(self.policy['error'])
            fresh, why = feed_freshness(self.desk, now)
            if not fresh:
                raise ValueError(why or 'Native feed not live')
            m = self.desk.by_symbol[symbol]
            k = m['instrument_key']
            with self.desk.lock:
                bars = self.desk.bars[k].aggregate(5, now)[0]
                daily = list(self.desk.daily.get(k, []))
            r = instrument_capacity(m, bars, daily, now, self.desk.session)
            last = ((r.get('inputs') or {}).get('intraday_5m') or {}).get('last_bar_end')
            stale = last is None or now - moment(last) > BAR_STALE_AFTER
            r.update(stale=stale, stale_reason='completed-bar reference stale' if stale else None,
                     feed_current=True, volume_reference_missing=last is None, _policy_parameters=POLICY)
            return decision(r, horizon, now, fallback_quantity=self.policy.get('missing_volume_fallback_quantity'))
        except Exception as exc:
            return decision(None, horizon, now if now is not None else datetime.now(timezone.utc), type(exc).__name__ + ': ' + str(exc))
        finally:
            dt = time.perf_counter() - t0
            self.calls, self.total_s, self.max_s = self.calls + 1, self.total_s + dt, max(self.max_s, dt)


def _fetch(url, deadline):
    """One batch: header AND body bounded by the shared deadline. Hung workers are daemon threads, bounded in number."""
    box = {}

    def work():
        try:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('capacity total deadline reached')
            with urlopen(url, timeout=min(REQUEST_TIMEOUT_S, left)) as r:
                chunks, size = [], 0
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError('capacity body exceeded total deadline')
                    b = r.read(65536)
                    if not b:
                        break
                    size += len(b)
                    if size > MAX_BODY_BYTES:
                        raise ValueError('capacity body too large')
                    chunks.append(b)
            box['payload'] = json.loads(b''.join(chunks).decode())
        except BaseException as exc:
            box['error'] = exc
        finally:
            with _live_lock:
                _live[0] -= 1

    with _live_lock:
        if _live[0] >= MAX_LIVE_FETCHES:
            raise RuntimeError('capacity fetch backlog: earlier requests still hung')
        _live[0] += 1
    t = threading.Thread(target=work, daemon=True, name='paper-capacity-fetch')
    t.start()
    t.join(max(0.0, deadline - time.monotonic()))
    if t.is_alive():
        raise TimeoutError('capacity request exceeded total deadline')
    if 'error' in box:
        raise box['error']
    return box['payload']


class RemoteSizer:
    """Chartink and separate MAST processes share Native's capacity service. Batches of 200 symbols under ONE
    total deadline. Build it only AFTER existing positions were processed (review R3)."""
    def __init__(self, symbols, now, policy, base='http://127.0.0.1:8788', deadline_s=TOTAL_DEADLINE_S):
        self.rows, self.error, self.policy, self.batches = {}, None, policy, []
        t0 = time.monotonic()
        self.elapsed_s = 0.0
        if policy.get('error'):
            self.error = policy['error']
            return
        syms = sorted(set(symbols))
        deadline = t0 + deadline_s
        for i in range(0, len(syms), 200):
            part = syms[i:i+200]
            try:
                url = base + '/api/capacity?' + urlencode({'symbols': ','.join(part)})
                payload = _obj(_fetch(url, deadline), 'capacity payload')
                rows = _obj(payload.get('rows'), 'capacity rows')
                params = payload.get('policy')
                for symbol in part:
                    v = rows.get(symbol)
                    if v is None:
                        self.rows[symbol] = {'stale': True, 'stale_reason': 'capacity row missing'}
                    elif not isinstance(v, dict):
                        self.rows[symbol] = {'stale': True, 'stale_reason': 'capacity row is %s, not an object' % type(v).__name__}
                    else:
                        self.rows[symbol] = dict(v, _policy_parameters=params)
                self.batches.append({'n': len(part), 'ok': True})
            except Exception as exc:
                # Other successful batches remain usable; this batch stays UNKNOWN.
                for symbol in part:
                    self.rows[symbol] = {'stale': True, 'stale_reason': 'capacity unavailable: ' + type(exc).__name__ + ': ' + str(exc)[:120]}
                self.batches.append({'n': len(part), 'ok': False, 'error': type(exc).__name__})
        self.elapsed_s = round(time.monotonic() - t0, 3)

    def __call__(self, symbol, horizon, now=None):
        return decision(self.rows.get(symbol), horizon, now or datetime.now(timezone.utc), self.error, symbol=symbol,
                        fallback_quantity=self.policy.get('missing_volume_fallback_quantity'))


def remote_for(symbols, now, data_dir=None, base='http://127.0.0.1:8788'):
    p = load_policy(now, data_dir)
    return RemoteSizer(symbols, now, p, base) if p else None


def safe(sizer, symbol, horizon, now):
    """Integration boundary: one sizing fault is an UNKNOWN for that symbol, never an aborted cycle (R2)."""
    try:
        d = sizer(symbol, horizon, now)
        if not isinstance(d, dict):
            raise TypeError('sizer returned %s' % type(d).__name__)
        return d
    except Exception as exc:
        return decision(None, horizon, now, 'sizing failed: ' + type(exc).__name__ + ': ' + str(exc)[:160])
