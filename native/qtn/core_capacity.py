"""MODELLED LIQUIDITY CAPACITY — PAPER, NOT AFFORDABILITY OR FILL GUARANTEE (owner brief 17 Nov 2026, section 7).

A display/report-only estimate attached to Core positions. It never changes a Core quantity, fill, P&L or account, so
the SOURCE_RUNNER_QUANTITY benchmark and the V1.1 baseline identity are untouched (this module is outside CORE_MODULES).

Policy CAPACITY_V1 (provisional, chosen a priori, not tuned on winners):
  participation p = 5 % of traded share volume: an UNVALIDATED round-number parameter. It is not a proven low-impact
                    rate or an executable maximum; a completed-volume average describes a past regime, not future liquidity
  intraday arms   : capacity = floor(p x m5_vol_sma20 x 1 bar)       entry side; the exit side uses the same intraday
                    liquidity regime, so the binding side is recorded as 'entry/exit 5m liquidity'
  delivery arm    : capacity = min(intraday capacity, floor(p x ADV20 x 1 session))
                    ADV20 = mean share volume of the 20 most recent COMPLETED daily candles strictly before the entry
                    session (never today's unfinished day)
Inputs and lineage:
  m5_vol_sma20 — SMA20 of COMPLETED 5m share volumes (qtn/registry.py), frozen in the entry snapshot at qualification
  daily volume — Upstox completed daily candles (desk.daily, qtn/bars.daily_bars_from_candles). Downloaded at startup:
                 arrival before the original decision is NOT proven for historical rows; the capture time is not recorded
  Not used: cumulative day volume `vtt` (a counter, not a bar volume), turnover (traded value, not funds), tbq/tsq
  (visible book quantities, cancellable), funds/margin (no broker cash is read; affordability is UNKNOWN).
Missing inputs -> status UNKNOWN (no benchmark substitution, no invented quantity). NSE cash-equity lot = 1 share.
A capacity estimate is NOT a fill: no partial-fill contract exists yet, so capacity-sized orders are never simulated
as filled. Any 'capacity-scaled' figure is illustrative only (benchmark return x capacity notional) and says so.
"""
import math
from datetime import date

POLICY = {'id': 'CAPACITY_V1', 'participation': 0.05, 'intraday_bars': 1, 'delivery_sessions': 1, 'adv_sessions': 20,
          'lot': 1, 'label': 'MODELLED LIQUIDITY CAPACITY — PAPER, NOT AFFORDABILITY OR FILL GUARANTEE'}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else None


def adv(daily_rows, before, n=20):
    """Mean volume of the n most recent completed daily candles dated strictly before `before` (a date)."""
    rows = [r for r in (daily_rows or []) if isinstance(r.get('date'), date) and r['date'] < before and _num(r.get('volume'))]
    rows = sorted(rows, key=lambda r: r['date'])[-n:]
    return (sum(r['volume'] for r in rows) / len(rows), len(rows)) if len(rows) >= n else (None, len(rows))


def capacity(position, daily_rows=None, policy=POLICY):
    """Capacity record for one Core position (or candidate with an arm). Pure; never raises on bad data."""
    p = policy
    snap = (position.get('entry_snapshot') or (position.get('qualification') or {}).get('entry_snapshot') or {})
    v5 = _num(snap.get('m5_vol_sma20'))
    price = _num(position.get('entry_price'))
    out = {'policy': p['id'], 'label': p['label'], 'participation': p['participation'],
           'benchmark_quantity': position.get('quantity'), 'inputs': {'m5_vol_sma20': v5}, 'filled': False}
    if v5 is None:
        return dict(out, status='UNKNOWN', reason='average completed 5m volume unavailable at entry')
    intraday = int(math.floor(p['participation'] * v5 * p['intraday_bars'] / p['lot'])) * p['lot']
    q, binding = intraday, 'entry/exit 5m liquidity (%d%% of avg completed 5m volume)' % round(p['participation'] * 100)
    if position.get('arm') == 'delivery_long':
        try:
            start = date.fromisoformat(str(position.get('entry_session') or position.get('entry_time', ''))[:10])
        except ValueError:
            return dict(out, status='UNKNOWN', reason='entry session unknown')
        a, n = adv(daily_rows, start, p['adv_sessions'])
        out['inputs'].update(adv20=a, adv_sessions=n)
        if a is None:
            return dict(out, status='UNKNOWN', reason='fewer than %d completed daily volumes before entry (%d)' % (p['adv_sessions'], n))
        dq = int(math.floor(p['participation'] * a * p['delivery_sessions'] / p['lot'])) * p['lot']
        if dq < q:
            q, binding = dq, 'liquidation over 1 session (%d%% of ADV20)' % round(p['participation'] * 100)
    if q < p['lot']:
        return dict(out, status='UNKNOWN', reason='capacity below one lot')
    return dict(out, status='ESTIMATE', quantity=q, binding=binding,
                notional=round(q * price, 2) if price else None,
                multiple_of_benchmark=round(q / position['quantity'], 1) if _num(position.get('quantity')) else None)


def annotate(view, daily_by_key):
    """Attach capacity to every Core POSITION row in a /api/gems view (candidates are left alone)."""
    for k in ('active', 'protection', 'history', 'unknown'):
        for r in view.get(k) or []:
            if r.get('account') and r.get('entry_price') is not None:
                try:
                    r['capacity'] = capacity(r, (daily_by_key or {}).get(r.get('instrument_key')))
                except Exception as exc:   # display-only: never break the view
                    r['capacity'] = {'status': 'UNKNOWN', 'reason': 'capacity error ' + type(exc).__name__, 'label': POLICY['label']}
    view['capacity_policy'] = POLICY
    return view
