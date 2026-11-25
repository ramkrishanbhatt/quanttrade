"""Per-account RETURN ON ENTRY NOTIONAL for Core (owner brief 17 Nov 2026, section 5). Display/report only; outside
CORE_MODULES. Cohort = every position ever opened in ONE independent account (config hash + method + arm), cumulative.
  realised net %   = 100 * sum(closed booked_net_pl) / sum(closed entry notional)
  unrealised net % = 100 * sum(open marked net estimate) / sum(open entry notional)   (OPEN + EXIT_PENDING exposure)
  combined net %   = 100 * (closed net + open marked net) / (closed + open entry notional)
Open marked net = unrealised_pl - estimated round-trip fees (fees appear exactly once). Gross equivalents use
booked_pl / unrealised_pl. Entry notional = entry_price * quantity, positive for shorts. Zero denominator -> None (N/A).
Any open position without a fresh mark makes unrealised/combined UNKNOWN (None); a priced subset with coverage is
reported separately and labelled. After the valuation session closes, an EOD_MARK_V1 mark (qtn/eod_mark.py; passed as
eod_marks={position id: mark}) decides instead: AUCTION_1529 / LAST_TRADE price the position at the mark, STALE /
UNKNOWN leave it unpriced; per-account mark provenance is reported in 'eod_marks'. This is NOT portfolio ROI, compounded return or return on cash: no funded cash
account exists. Accounts are never added together."""
from datetime import datetime

EXPOSED = ('OPEN', 'EXIT_PENDING')


def _at(t):
    return datetime.fromisoformat(str(t))


def _pct(num, den):
    return round(100 * num / den, 4) if den else None


def account_returns(positions, now, quote_max_age_s, eod_marks=None):
    out = {}
    eod_marks = eod_marks or {}
    for p in positions:
        a = out.setdefault(p['account'], {'closed': 0, 'closed_net': 0.0, 'closed_gross': 0.0, 'closed_notional': 0.0,
                                          'open': 0, 'open_net': 0.0, 'open_gross': 0.0, 'open_notional': 0.0,
                                          'priced': 0, 'priced_net': 0.0, 'priced_gross': 0.0, 'priced_notional': 0.0, 'unpriced': []})
        notional = abs(p['entry_price'] * p['quantity'])
        if p['state'] == 'EXITED':
            a['closed'] += 1; a['closed_net'] += p['booked_net_pl']; a['closed_gross'] += p['booked_pl']; a['closed_notional'] += notional
        elif p['state'] in EXPOSED:
            a['open'] += 1; a['open_notional'] += notional
            mark = eod_marks.get(p.get('id'))
            if mark is not None:                       # closed session: the EOD mark decides (display/valuation only)
                src = mark.get('source')
                a.setdefault('eod_marks', {})
                a['eod_marks'][src] = a['eod_marks'].get(src, 0) + 1
                fresh = bool(mark.get('usable'))
                gross = ((-1 if p.get('side') == 'short' else 1) * (mark['price'] - p['entry_price']) * p['quantity']
                         if fresh else None)
            else:
                try:
                    fresh = 0 <= (now - _at(p['quote_time'])).total_seconds() <= quote_max_age_s
                except (KeyError, TypeError, ValueError):
                    fresh = False
                gross = p.get('unrealised_pl')
            if fresh and isinstance(gross, (int, float)):
                net = gross - (p.get('estimated_fees') or 0)
                a['priced'] += 1; a['priced_net'] += net; a['priced_gross'] += gross; a['priced_notional'] += notional
            else:
                a['unpriced'].append(p['id'])
    for a in out.values():
        complete = not a['unpriced']
        a['open_net'] = a['priced_net'] if complete else None
        a['open_gross'] = a['priced_gross'] if complete else None
        a['realised_net_pct'] = _pct(a['closed_net'], a['closed_notional'])
        a['realised_gross_pct'] = _pct(a['closed_gross'], a['closed_notional'])
        a['unrealised_net_pct'] = _pct(a['open_net'], a['open_notional']) if complete else None
        a['unrealised_gross_pct'] = _pct(a['open_gross'], a['open_notional']) if complete else None
        den = a['closed_notional'] + a['open_notional']
        a['combined_net'] = a['closed_net'] + a['open_net'] if complete else None
        a['combined_gross'] = a['closed_gross'] + a['open_gross'] if complete else None
        a['combined_net_pct'] = _pct(a['combined_net'], den) if complete else None
        a['combined_gross_pct'] = _pct(a['combined_gross'], den) if complete else None
        a['priced_subset'] = {'positions': a['priced'], 'of': a['open'], 'net': round(a['priced_net'], 2),
                              'net_pct': _pct(a['priced_net'], a['priced_notional'])}
        for k in ('closed_net', 'closed_gross', 'closed_notional', 'open_notional', 'priced_net', 'priced_gross', 'priced_notional'):
            a[k] = round(a[k], 2)
        a['basis'] = 'cumulative cohort of this account; return on entry notional, not portfolio ROI or return on cash'
    return out
