"""Read-only adapter: ALL currently eligible fresh Core candidates, in Core's own admission order.

Core's `/api/gems` view (qtn/core_runtime.py `_view`, an identity-bearing module that must stay byte-identical)
keeps only the top 5 fresh candidates per side and reports the totals in `display_coverage`. The dashboard needs
"Showing 5 of N" plus Show more, so this adapter repeats the same candidate preparation WITHOUT the display cap.

- It reads the book under the same re-entrant lock and writes nothing (no reservation, event, cursor or position).
- Rows are SEMANTICALLY identical to the view's rows, including the policy display metadata the runtime adds
  (`horizon`, `not_used`, `lineage_note`, `invalidation`): an expanded card must never present source T1/T2 as Core
  targets. A test compares whole rows (every field) for the view's top 5, not only ids and ranks.
- Ranking is `book.ranking_key(candidate, 'score', day)`: the frozen contract used by admission and by the view.
- Paging is coherent: the first page creates an immutable server-side SNAPSHOT (bounded cache, short TTL); later
  pages name that snapshot, so rows from different rankings are never mixed. An expired snapshot is refused (409)
  and the client starts again. Pages are bounded (<= 100 rows).
- `admission_preview` labels the score-account admission guards (episode already traded, symbol held, cooldown,
  account full, daily entry limit, pending entry, daily gate) read-only. It never changes admission.
- Display only. Sorting or paging here can never change selection, quantities, limits, cooldowns or deadlines.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta

from . import gems
from .core_paper import ID, ARMS, at, positive
from .timeutil import IST

# Exactly the policy display fields CoreRuntime._view adds to every candidate row (qtn/core_runtime.py, frozen).
# The whole-row parity test fails if either side changes.
CANDIDATE_POLICY_FIELDS = {
    'horizon': 'INTRADAY / DELIVERY RESEARCH',
    'not_used': ['target1', 'target2'],
    'lineage_note': 'Native technical evidence; unavailable Chartink executed-flow is never fabricated. Fees and daily '
                    'adjustment/calendar lineage remain unverified research inputs.',
    'invalidation': 'initial stop; same selection rules failing at a completed 5m boundary (intraday); completed daily '
                    'trend (delivery); applicable deadline',
}
PAGE_MAX = 100
SNAPSHOT_TTL_S = 60
SNAPSHOT_KEEP = 8


def _candidate_rows(rt, n):
    """Same row shape as CoreRuntime._view for candidates (quote, policy metadata, sizing preview, engine error)."""
    score_accounts = {a['arm']: a for a in rt.book.accounts(n) if a['method'] == 'score' and a['config_hash'] == rt.book.hash}
    pending = rt.book.reservations()
    out = []
    for c in rt.book.candidates(n.date()):
        q = rt.latest.get(c['symbol']) or c.get('quote') or {}
        row = dict(c, first_qualified_at=at(c['first_qualified_at']), last_alert_at=at(c['last_alert_at']),
                   quote={'symbol': c['symbol'], 'ltp': q.get('ltp'), 'as_of': at(q['ltt']) if q.get('ltt') else None,
                          'trade_time': at(q['ltt']) if q.get('ltt') else None},
                   **{k: (list(v) if isinstance(v, list) else v) for k, v in CANDIDATE_POLICY_FIELDS.items()})
        sizing = {}
        for arm in score_accounts:
            if (arm == 'intraday_short') != (c['side'] == 'short'):
                continue
            own = next((r for r in pending if r['method'] == 'score' and r['arm'] == arm and r['candidate_id'] == c['id']), None)
            if own:
                sizing[arm] = own['quantity']
            elif positive(q.get('ltp')):
                sizing[arm] = rt.book._qty(c, q['ltp'])
        row['sizing'] = sizing
        if rt.error:
            row.update(eligible=False, blockers=list(c['blockers']) + [rt.error])
        out.append(row)
    return out


def _held_rows(rt, n):
    """Only what `build_view` needs to reject already-held candidates: strategy, symbol, side and a holding state."""
    return [{'strategy': ID, 'symbol': p['symbol'], 'side': p['side'], 'state': 'ACTIVE', 'lifecycle_id': p['id']}
            for p in rt.book.view_positions(n) if p['state'] != 'EXITED']


def full_fresh(rt, now=None):
    """Every eligible fresh candidate per side, ranked exactly as Core's view ranks them. Read-only."""
    with rt.book.lock:
        n = at(now or datetime.now(IST))
        cfg = rt.book.policy
        cs = _candidate_rows(rt, n)
        v = gems.build_view(cs, _held_rows(rt, n), n, rt.desk.runners[0].rs,
                            {'freshness_s': cfg['freshness_s'], 'quote_max_age_s': cfg['quote_max_age_s']})
        by_id = {c['id']: c for c in cs}
        fresh = {}
        for side in ('long', 'short'):
            rows = sorted(v['fresh'][side], key=lambda r: rt.book.ranking_key(by_id[r['lifecycle_id']], 'score', str(n.date())))
            for rank, row in enumerate(rows, 1):
                row['rank'] = rank
            fresh[side] = rows
        return {'connected': True, 'as_of': n, 'session': str(n.date()), 'config_hash': rt.book.hash,
                'version': cfg['version'], 'paper_only': True, 'quote_max_age_s': cfg['quote_max_age_s'],
                'fresh': fresh, 'totals': {'long': len(fresh['long']), 'short': len(fresh['short'])},
                'order': 'Core admission order: groups passed, distinct credit groups, uncalibrated score, news-update '
                         'tie-break, original first qualification, symbol, id (display only)'}


def admission_preview(rt, rows, now=None):
    """Read-only labels: would Core's score-account guards block this candidate right now? Mirrors the guard order in
    CoreBook.boundary for the displayed (score) accounts only. Price extension, quote and timing checks happen at
    the boundary itself and are NOT previewed. Adds `admission` to each row; never writes or changes admission."""
    with rt.book.lock:
        n = at(now or datetime.now(IST))
        cfg = rt.book.policy
        accounts = {a['arm']: a for a in rt.book.accounts(n) if a['method'] == 'score' and a['config_hash'] == rt.book.hash}
        positions = rt.book.positions()
        for r in rows:
            arms = {}
            for arm, side in ARMS.items():
                if side != r.get('side') or arm not in accounts:
                    continue
                a, why = accounts[arm], []
                own = [p for p in positions if p['account'] == a['id'] and p['symbol'] == r.get('symbol')]
                if a.get('pending_entry'):
                    why.append('entry order pending in this account')
                if a['open'] >= cfg['max_open_per_account']:
                    why.append('account full (%d/%d open)' % (a['open'], cfg['max_open_per_account']))
                if a['entries_today'] >= cfg['max_entries_per_account_day']:
                    why.append('daily entry limit reached (%d/%d)' % (a['entries_today'], cfg['max_entries_per_account_day']))
                if any(p.get('candidate_id') == r.get('lifecycle_id') for p in own):
                    why.append('this setup episode was already traded in this account')
                if any(p['state'] != 'EXITED' for p in own):
                    why.append('symbol already held in this account')
                exits = [at(p['exit_time']) for p in own if p['state'] == 'EXITED' and p.get('exit_time')]
                if exits and (n - max(exits)).total_seconds() < cfg['cooldown_s']:
                    until = max(exits) + timedelta(seconds=cfg['cooldown_s'])
                    why.append('cooldown after exit until %s IST' % until.astimezone(IST).strftime('%H:%M'))
                if arm == 'delivery_long' and (r.get('daily') or {}).get('status') != 'BULL':
                    why.append('daily gate not BULL')
                arms[arm] = {'status': 'BLOCKED' if why else 'NOT BLOCKED BY THESE GUARDS', 'reasons': why}
            r['admission'] = {'arms': arms, 'as_of': n,
                              'basis': 'Read-only preview of Core score-account guards. A setup is an idea, not an '
                                       'entry: Core decides at the next completed boundary (price, quote and timing '
                                       'checks are not previewed).'}
        return rows


_SNAP: 'OrderedDict[str, tuple[float, dict]]' = OrderedDict()
_SNAP_LOCK = threading.Lock()


def snapshot(rt, now=None, clock=time.monotonic):
    """Compute the full ranked list once and keep it immutable for coherent paging. Bounded: newest 8, 60 s."""
    payload = full_fresh(rt, now)
    ids = {s: [r['lifecycle_id'] for r in payload['fresh'][s]] for s in ('long', 'short')}
    sid = hashlib.sha256(json.dumps([payload['config_hash'], str(payload['as_of']), ids]).encode()).hexdigest()[:16]
    payload['snapshot'] = sid
    with _SNAP_LOCK:
        t = clock()
        for k in [k for k, (exp, _) in _SNAP.items() if exp < t]:
            del _SNAP[k]
        _SNAP[sid] = (t + SNAPSHOT_TTL_S, payload)
        _SNAP.move_to_end(sid)
        while len(_SNAP) > SNAPSHOT_KEEP:
            _SNAP.popitem(last=False)
    return payload


def cached(sid, clock=time.monotonic):
    with _SNAP_LOCK:
        hit = _SNAP.get(sid)
        if not hit or hit[0] < clock():
            return None
        return hit[1]


def page(payload, side, offset=0, limit=5):
    """One bounded page of one side of an immutable payload. Paging never re-ranks; it only slices."""
    rows = payload['fresh'].get(side, [])
    offset, limit = max(0, int(offset)), max(1, min(int(limit), PAGE_MAX))
    return {**{k: v for k, v in payload.items() if k not in ('fresh', 'totals')}, 'side': side, 'offset': offset,
            'limit': limit, 'total': len(rows), 'rows': rows[offset:offset + limit]}
