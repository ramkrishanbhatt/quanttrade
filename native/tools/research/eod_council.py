"""EOD council stats + rule success-rate review (RFC) — read-only over every store. Generalises eod_council_2026_10_23.py.

usage: python3 -I tools/research/eod_council.py <day> <native.sqlite3> <chartink_positions.sqlite3>
                                                <chartink_evidence.sqlite3> <rule_lab_native.sqlite3>
Closed = frozen simulated exit. Pending / stale marks are UNRESOLVED, never wins or losses.
The RFC section pools closed calls per ledger over every session it has; 95% CI = mean +/- 1.96*sd/sqrt(n).
"""
import collections, json, math, sqlite3, statistics, sys

DAY, NAT, CK, EV, LAB = sys.argv[1:6]


def ro(path):
    return sqlite3.connect('file:' + path + '?mode=ro', uri=True)


def ck_name(rv):
    return rv.replace('personal-alert-first-', '').split('-2026')[0]


def summary(recs):
    closed = [r['ret'] for r in recs if r['closed']]
    w = sum(x > 0 for x in closed); l = sum(x < 0 for x in closed)
    mean = statistics.mean(closed) if closed else None
    sd = statistics.stdev(closed) if len(closed) > 1 else None
    ci = 1.96 * sd / math.sqrt(len(closed)) if sd else None
    return dict(n=len(recs), closed=len(closed), w=w, l=l, f=len(closed) - w - l, mean=mean, ci=ci,
                med=statistics.median(closed) if closed else None,
                wr=100 * w / len(closed) if closed else None,
                long=sum(r['side'] == 'long' for r in recs), short=sum(r['side'] == 'short' for r in recs),
                prot=sum(r.get('prot', False) for r in recs),
                sessions=len({r['day'] for r in recs}))


def fmt(x, d=2):
    return 'n/a' if x is None else f'{x:+.{d}f}'


calls = collections.defaultdict(list)  # ledger -> records over all sessions
for day, s, st, pj in ro(NAT).execute("select session_date,strategy,state,payload_json from positions"):
    p = json.loads(pj)
    calls['native:' + s].append(dict(day=day, closed=st == 'EXITED', ret=p.get('return_pct') or 0.0, side=p['side'],
                                     prot=bool(p.get('profit_protection_reached')), sym=p['symbol'],
                                     exit=(p.get('exit_reason') or '').split(' · ')[0], fam=p.get('families') or []))
for (pl,) in ro(CK).execute("select payload from paper_calls"):
    r = json.loads(pl)
    calls['chartink:' + ck_name(r['rules_version'])].append(
        dict(day=r.get('session_date'), closed=str(r.get('lifecycle_status', '')).startswith('EXITED'),
             ret=r.get('return_pct') or 0.0, side=r['side'], sym=r['symbol'], fam=r.get('families') or [],
             exit=(r.get('exit_reason') or '').split(' · ')[0][:40]))

print(f'## Today ({DAY}) per ledger\n')
print('| Ledger | Calls | L/S | Closed | W/L/F | Win % | Mean closed % | Median % | Unresolved | +1% prot |')
print('|---|---|---|---|---|---|---|---|---|---|')
for k in sorted(calls):
    t = [r for r in calls[k] if r['day'] == DAY]
    if not t:
        continue
    s = summary(t)
    print(f"| {k} | {s['n']} | {s['long']}/{s['short']} | {s['closed']} | {s['w']}/{s['l']}/{s['f']} | {fmt(s['wr'],1)} | "
          f"{fmt(s['mean'],3)} | {fmt(s['med'],3)} | {s['n']-s['closed']} | {s['prot']} |")

print(f'\n### Today by side and exit type (closed)\n')
print('| Ledger | Side / exit | n | W/L | Mean % |')
print('|---|---|---|---|---|')
for k in ('native:native_v1', 'native:native_v1_0_1_sym', 'native:tr60_exit_v2_1', 'chartink:v20.0', 'chartink:v20.1-C1',
          'chartink:v20.1-C4'):
    t = [r for r in calls.get(k, []) if r['day'] == DAY and r['closed']]
    groups = collections.defaultdict(list)
    for r in t:
        groups['side ' + r['side']].append(r['ret']); groups['exit ' + (r['exit'] or '?')].append(r['ret'])
    for g in sorted(groups):
        v = groups[g]
        print(f"| {k} | {g} | {len(v)} | {sum(x>0 for x in v)}/{sum(x<0 for x in v)} | {statistics.mean(v):+.3f} |")

print('\n### Day % on entry notional (engine summaries; not a portfolio return)\n')
for rv, pl in ro(CK).execute("select rules_version,payload from daily_strategy_summary where session=?", (DAY,)):
    p = json.loads(pl)
    print(f"- chartink {ck_name(rv)}: day {p['overall_day_pct']}% (booked {p['booked_contribution_pct']}, open {p['open_contribution_pct']})")
for s, pj in ro(NAT).execute("select strategy,payload_json from daily_summary where session_date=?", (DAY,)):
    p = json.loads(pj)
    keys = [k for k in p if 'pct' in k and not isinstance(p[k], (dict, list))][:4]
    print(f"- native {s}: " + ', '.join(f'{k}={p[k]}' for k in keys))

print('\n## RFC: success rate per ledger, all sessions pooled (closed calls only)\n')
print('| Ledger | Sessions | Closed | Win % | Mean % | 95% CI | Median % | Per-session mean % |')
print('|---|---|---|---|---|---|---|---|')
for k in sorted(calls):
    recs = [r for r in calls[k] if r['day'] and r['day'] >= '2026-10-21']
    s = summary(recs)
    if not s['closed']:
        continue
    per = []
    for d in sorted({r['day'] for r in recs}):
        v = [r['ret'] for r in recs if r['day'] == d and r['closed']]
        per.append(f"{d[5:]}:{statistics.mean(v):+.2f}(n{len(v)})" if v else f"{d[5:]}:–")
    ci = f"{s['mean']-s['ci']:+.2f}..{s['mean']+s['ci']:+.2f}" if s['ci'] else 'n/a'
    print(f"| {k} | {s['sessions']} | {s['closed']} | {fmt(s['wr'],1)} | {fmt(s['mean'],3)} | {ci} | {fmt(s['med'],3)} | {' '.join(per)} |")

print('\n### Same-call pairs (same session, symbol, side): challenger minus Main, closed in both\n')
print('| Pair | Pairs n | Mean diff % | Challenger better |')
print('|---|---|---|---|')
for main, chal in (('native:native_v1', 'native:native_v1_0_1'), ('native:native_v1', 'native:tr60_exit_v2_1'),
                   ('native:native_v1', 'native:tr60_exit_reentry_v2_1'), ('native:native_v1', 'native:native_v1_0_1_sym'),
                   ('chartink:v20.1-SHADOW', 'chartink:v20.1-C0'), ('chartink:v20.1-SHADOW', 'chartink:v20.1-C1'),
                   ('chartink:v20.1-C0', 'chartink:v20.1-C1'), ('chartink:v20.1-C1', 'chartink:v20.1-C4')):
    m = {(r['day'], r['sym'], r['side']): r['ret'] for r in calls.get(main, []) if r['closed']}
    d = [r['ret'] - m[(r['day'], r['sym'], r['side'])] for r in calls.get(chal, []) if r['closed'] and (r['day'], r['sym'], r['side']) in m]
    print(f"| {chal.split(':')[1]} vs {main.split(':')[1]} | {len(d)} | {fmt(statistics.mean(d) if d else None,3)} | "
          f"{sum(x>0 for x in d)}/{len(d)} |")

print('\n## Rule Lab success rate per rule (both apps; per session, closed trials only)\n')
for label, db in (('Chartink', EV), ('Upstox native', LAB)):
    con = ro(db)
    names = {h: json.loads(c).get('name', h) for h, c in con.execute("select hash,config_json from lab_config")}
    rows = collections.defaultdict(list)
    for sess, h, pl in con.execute("select session,hash,payload from lab_trials where session>='2026-10-21'"):
        t = json.loads(pl)
        rows[names.get(h, h)].append(dict(day=sess, closed=t.get('state') != 'OPEN' and t.get('result_pct') is not None,
                                          ret=t.get('result_pct') or 0.0, side=t.get('side'), prot=t.get('profit_protection_reached')))
    print(f'\n**{label}**\n')
    print('| Rule | Sessions | Calls | Closed | Win % | Mean % | 95% CI | Today closed / win % / mean % |')
    print('|---|---|---|---|---|---|---|---|')
    for name in sorted(rows):
        s = summary(rows[name]); td = summary([r for r in rows[name] if r['day'] == DAY])
        ci = f"{s['mean']-s['ci']:+.2f}..{s['mean']+s['ci']:+.2f}" if s['ci'] else 'n/a'
        print(f"| {name} | {s['sessions']} | {s['n']} | {s['closed']} | {fmt(s['wr'],1)} | {fmt(s['mean'],3)} | {ci} | "
              f"{td['closed']} / {fmt(td['wr'],1)} / {fmt(td['mean'],3)} |")

print('\n## Chartink admission blockers today (top 12)\n')
ev = ro(EV)
cols = [r[1] for r in ev.execute("pragma table_info(admission_funnel)")]
dc = next((c for c in cols if c in ('observed', 'session') or 'date' in c), None)
bc = next((c for c in cols if 'block' in c), None)
if dc and bc:
    cnt = collections.Counter()
    for (b,) in ev.execute(f"select {bc} from admission_funnel where {dc} like ?", (DAY + '%',)):
        try:
            items = json.loads(b) if b and b.startswith('[') else (b or '').split(',')
        except ValueError:
            items = [b]
        cnt.update(x.strip() for x in items if x and x.strip())
    for b, n in cnt.most_common(12):
        print(f'- {b}: {n}')
else:
    print(f'- admission_funnel columns not recognised: {cols}')

print('\n## Native universe top movers (last 1m close today vs previous session last close) and whether any ledger called them\n')
import csv, os
isin = {}
lst = os.path.join(os.path.dirname(NAT), 'ind_niftytotalmarket_list.csv')
for row in csv.DictReader(open(lst)):
    isin['NSE_EQ|' + row.get('ISIN Code', '').strip()] = row.get('Symbol', '').strip()
nat = ro(NAT)
prev = nat.execute("select max(substr(start_ist,1,10)) from candles_1m where start_ist < ?", (DAY,)).fetchone()[0]
last = {}
for day in (prev, DAY):
    for k, c in nat.execute("select instrument_key, c from candles_1m c1 where start_ist = (select max(start_ist) from candles_1m c2 "
                            "where c2.instrument_key=c1.instrument_key and c2.start_ist like ? and substr(c2.start_ist,12,5)<='15:29')",
                            (day + '%',)):
        last.setdefault(day, {})[k] = c
moves = sorted(((100 * (last[DAY][k] / last[prev][k] - 1), isin.get(k, k)) for k in last.get(DAY, {}) if k in last.get(prev, {}) and last[prev][k]),
               reverse=True)
called = collections.defaultdict(set)
for k, recs in calls.items():
    for r in recs:
        if r['day'] == DAY:
            called[r['sym']].add(f"{k.split(':')[1]}:{r['side'][0]}{r['ret']:+.1f}")
fam = collections.defaultdict(set)
for sym, f, side in nat.execute("select symbol,family,side from family_events where session_date=? and strategy like 'native_v1_0_1_sym@%'", (DAY,)):
    fam[sym].add(f.split(' ')[0])
print(f'Previous session = {prev}; n = {len(moves)}\n')
print('| # | Gainer | % | called by (ledger:side ret) | Loser | % | called by | native families seen |')
print('|---|---|---|---|---|---|---|---|')
for i in range(10):
    g, l = moves[i], moves[-1 - i]
    cg = ', '.join(sorted(called.get(g[1], [])))[:70] or '—'
    cl = ', '.join(sorted(called.get(l[1], [])))[:70] or '—'
    print(f"| {i+1} | {g[1]} | {g[0]:+.2f} | {cg} | {l[1]} | {l[0]:+.2f} | {cl} | {', '.join(sorted(fam.get(l[1], [])))[:50] or '—'} |")

print('\n## Native funnel top blockers today (Main native_v1)\n')
cnt = collections.Counter()
for (rj,) in nat.execute("select reasons_json from funnel where session_date=? and strategy like 'native_v1@%' and classification!='DIAMOND'", (DAY,)):
    try:
        cnt.update(json.loads(rj or '[]'))
    except (ValueError, TypeError):
        pass
for b, n in cnt.most_common(10):
    print(f'- {b}: {n}')
