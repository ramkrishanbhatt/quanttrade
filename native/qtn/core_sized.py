"""Core V1.1 + PAPER_LIQUIDITY_MAX_V1: a NEW, separately identified Core version (owner decision 19 Nov 2026).

The six Core V1.1 identity files stay byte-identical. This wrapper only:
- computes one frozen sizing decision per horizon for each candidate copy, at the boundary (before Core's own
  decision), so the later Core reservation/fill chronology already applies (decision -> later observed trade);
- replaces the source-runner quantity with the arm's horizon quantity (intraday arms: intraday window;
  delivery_long: delivery window). Capacity must be no older than 60 s at reservation AND at fill;
- gives the version its own config hash: the policy carries the sizing implementation hash, the exact effective
  sizing policy and the frozen V1.1 implementation hash (review R4). Any sizing code/parameter change = new hash.
Positions/reservations of other versions in the same ledger keep their own saved config and quantity.

`_qty` reads the frozen caller's `product`/`arm`/`cfg`/`n` locals. That is safe only for the exact V1.1 code, so the
wrapper refuses to start unless the V1.1 implementation hash is the reviewed one; app.py then falls back to plain
V1.1 with new entries disabled (existing exposure stays monitored).
"""
from __future__ import annotations
import sys
import threading
from pathlib import Path

from . import core_paper, core_runtime
from . import paper_quantity as pq
from .core_paper import CoreBook, load_policy as core_policy, whole

V1_1_IMPLEMENTATION = '59f0ef2711600e2b'   # files_hash(CORE_MODULES) at operational dev e5ac48c
VERSION_SUFFIX = '+' + pq.ID
_swap = threading.Lock()


def sizing_files():
    here = Path(__file__).parent
    return pq.native_files(here) + [here / 'core_sized.py']


def sized_policy(sizing_policy, base=None):
    p = dict(base or core_policy())
    p.update(version=p['version'] + VERSION_SUFFIX, capital_limit=None,
             paper_quantity=dict(pq.identity(sizing_policy, sizing_files()), rule=pq.ID,
                                 core_v1_1_implementation_hash=V1_1_IMPLEMENTATION, policy=sizing_policy,
                                 max_capacity_age_s=pq.MAX_AGE_S))
    return p


def _product(f):
    if f.get('product') in ('DELIVERY', 'INTRADAY'):
        return f['product']
    arm = f.get('arm') or (f.get('r') or {}).get('arm')
    return None if arm is None else 'DELIVERY' if arm == 'delivery_long' else 'INTRADAY'


class SizedCoreBook(CoreBook):
    def __init__(self, path, policy=None, *, clock=None):
        if core_runtime.files_hash(core_runtime.CORE_MODULES) != V1_1_IMPLEMENTATION:
            raise RuntimeError('Core V1.1 implementation changed; sized wrapper not re-reviewed for it')
        if not (policy or {}).get('paper_quantity'):
            raise ValueError('sized Core requires a paper_quantity identity block')
        super().__init__(path, policy, clock=clock)

    def _qty(self, c, price, cfg=None, product=None):
        f = sys._getframe(1).f_locals
        cfg = cfg or f.get('cfg') or self.policy
        if not cfg.get('paper_quantity'):
            return super()._qty(c, price)          # another version's reservation: its own (legacy) rule
        product = product or _product(f)
        now = f.get('n')
        sizing = ((c.get('paper_quantity') or {}).get('delivery' if product == 'DELIVERY' else 'intraday')
                  if product else None) or {}
        n = sizing.get('quantity')
        if not whole(n) or now is None:
            return 0
        try:
            age = (core_paper.at(now) - core_paper.at(sizing['capacity_as_of'])).total_seconds()
            if not 0 <= age <= pq.MAX_AGE_S or core_paper.at(sizing['decision_at']) > core_paper.at(now):
                return 0
        except (KeyError, TypeError, ValueError):
            return 0
        return super()._qty(dict(c, source_quantity=n), price)

    def _save(self, p):
        cfg = p.get('config') or {}
        if cfg.get('paper_quantity') and p.get('state') == 'OPEN' and 'paper_quantity' not in p:
            sz = ((p.get('qualification') or {}).get('paper_quantity') or {}).get(
                'delivery' if p.get('product') == 'DELIVERY' else 'intraday')
            if sz:
                p.update(paper_quantity=sz, quantity_source=pq.ID, quantity_basis=sz['basis'] + '; frozen at entry',
                         paper_quantity_identity=cfg['paper_quantity']['identity_hash'])
        return super()._save(p)

    def accounts(self, now):
        rows = super().accounts(now)
        with self.lock:
            versions = {h for h, payload in self.db.execute('SELECT hash,payload FROM core_versions')
                        if '"paper_quantity"' in payload}
        for r in rows:
            if r['config_hash'] in versions:
                r['quantity_rule'] = pq.ID
        return rows

    def preview_qty(self, c, price, arm, now):
        product = 'DELIVERY' if arm == 'delivery_long' else 'INTRADAY'
        n, cfg = now, self.policy
        return self._qty(c, price, cfg, product)


class SizedCoreRuntime(core_runtime.CoreRuntime):
    def __init__(self, desk, path, stop, *, sizing_policy, sizer, policy=None, **kw):
        self.sizer = sizer
        self.sizing_profile = {'calls': 0}
        with _swap:                                  # CoreRuntime builds its book via the module name CoreBook
            core_runtime.CoreBook = SizedCoreBook
            try:
                super().__init__(desk, path, stop, policy=sized_policy(sizing_policy, policy), **kw)
            finally:
                core_runtime.CoreBook = CoreBook

    def _offer(self, item):
        # Boundary copies are sized here, under the Desk boundary lock, BEFORE Core's own decision clock.
        if item and item[0] == 'boundary':
            for row in item[1]:
                row['paper_quantity'] = {h: pq.safe(self.sizer, row.get('symbol'), h, None) for h in pq.HORIZONS}
                row['quantity_source'] = pq.ID
                self.sizing_profile['calls'] += 2
        return super()._offer(item)
