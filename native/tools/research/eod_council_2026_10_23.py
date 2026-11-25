"""EOD council stats for 2026-10-23 — read-only over both SQLite stores (apps stopped).

usage: python3 -I tools/research/eod_council_2026_10_23.py <native.sqlite3> <chartink_positions.sqlite3>
Closed = EXITED (frozen simulated exit). EXIT PENDING / stale marks are UNRESOLVED, never wins or losses.
"""
import json, sqlite3, statistics, sys, collections

DAY = '2026-10-23'
NAT, CK = sys.argv[1], sys.argv[2]


def ro(path):
    return sqlite3.connect('file:' + path + '?mode=ro', uri=True)


def stats(name, recs):
    closed = [r for r in recs if r['closed']]
    rets = [r['ret'] for r in closed]
    w = sum(1 for x in rets if x > 0); l = sum(1 for x in rets if x < 0); f = len(rets) - w - l
    mean = round(statistics.mean(rets), 3) if rets else None
    sides = collections.Counter(r['side'] for r in recs)
    print(f"| {name} | {len(recs)} | {sides.get('long',0)}/{sides.get('short',0)} | {len(closed)} | {w}/{l}/{f} | "
          f"{mean if mean is not None else 'n/a'} | {len(recs)-len(closed)} | {sum(1 for r in recs if r['prot'])} |")


print('| Ledger | Calls | L/S | Closed n | W/L/F | Mean closed % | Unresolved | +1% protection |')
print('|---|---|---|---|---|---|---|---|')
by = collections.defaultdict(list)
for s, st, pj in ro(NAT).execute("select strategy,state,payload_json from positions where session_date=?", (DAY,)):
    p = json.loads(pj)
    by['native:' + s].append(dict(closed=st == 'EXITED', ret=p.get('return_pct') or 0.0, side=p['side'],
                                  prot=bool(p.get('profit_protection_reached'))))
ck = ro(CK)
for (pl,) in ck.execute("select payload from paper_calls"):
    r = json.loads(pl)
    if r.get('session_date') != DAY:
        continue
    name = r['rules_version'].replace('personal-alert-first-', '').split('-2026')[0]
    by['chartink:' + name].append(dict(closed=str(r.get('lifecycle_status', '')).startswith('EXITED'),
                                       ret=r.get('return_pct') or 0.0, side=r['side'], prot=False))
for k in sorted(by):
    stats(k, by[k])

print('\nDay % on total entry notional (engine summary; not a portfolio return):')
for rv, pl in ck.execute("select rules_version,payload from daily_strategy_summary where session=?", (DAY,)):
    p = json.loads(pl)
    print(f"- chartink {rv}: day {p['overall_day_pct']}% (booked {p['booked_contribution_pct']}, open {p['open_contribution_pct']})")
