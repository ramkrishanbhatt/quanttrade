"""EOD 2026-10-22 analysis (read-only). Inputs: both apps' /api/positions/sync dumps, native SQLite (ro), Chartink CSVs."""
import csv, json, sqlite3, statistics, sys, collections, re
from datetime import datetime, timedelta, timezone

S, D, QDB = sys.argv[1], sys.argv[2], sys.argv[3]
IST = timezone(timedelta(hours=5, minutes=30))
DAY = '2026-10-22'
out = {}

def ist(s):
    if not s: return None
    t = datetime.fromisoformat(s)
    return t.astimezone(IST) if t.tzinfo else t.replace(tzinfo=IST)

def bucket(t):
    hm = t.strftime('%H:%M')
    return '09:15-10:00' if hm < '10:00' else '10:00-12:00' if hm < '12:00' else '12:00-14:00' if hm < '14:00' else '14:00+'

def outcome(b):
    return 'WIN' if b > 0.25 else 'LOSS' if b < -0.25 else 'FLAT'

# ---------- native ----------
nat = json.load(open(S + '/sync_8788.json'))
recs = [p for p in nat['simulations'] if p.get('session_date') == DAY]
by = collections.defaultdict(list)
for p in recs: by[p['strategy']].append(p)
nat_stats = {}
for k, ps in by.items():
    closed = [p for p in ps if p.get('return_frozen')]
    b = [p['booked_pct'] for p in closed]
    prot = [p for p in closed if (p.get('mfe_pct') or 0) >= 1.0]
    prot_neg = [p for p in prot if p['booked_pct'] <= 0]
    ent = sum(p['entry_price'] * p['quantity'] for p in closed)
    pnl = sum(p['booked_pnl'] for p in closed)
    sides = collections.Counter(p['side'] for p in ps)
    st = {'n': len(ps), 'closed': len(closed), 'open': len(ps) - len(closed), 'long': sides['long'], 'short': sides['short'],
          'win': sum(1 for x in b if x > 0.25), 'loss': sum(1 for x in b if x < -0.25), 'flat': sum(1 for x in b if -0.25 <= x <= 0.25),
          'pos': sum(1 for x in b if x > 0), 'neg': sum(1 for x in b if x < 0),
          'mean': round(statistics.mean(b), 3) if b else None, 'median': round(statistics.median(b), 3) if b else None,
          'notional_ret_pct': round(100 * pnl / ent, 3) if ent else None, 'prot': len(prot), 'prot_then_nonpositive': len(prot_neg),
          'mean_mfe': round(statistics.mean(p.get('mfe_pct') or 0 for p in closed), 3) if closed else None,
          'reasons': collections.Counter(re.sub(r' ·.*| \d\d:\d\d', '', p.get('exit_reason') or '?') for p in closed).most_common(),
          'buckets': {}, 'reentries': sum(1 for p in ps if (p.get('episode') or 1) > 1)}
    for bk in ['09:15-10:00', '10:00-12:00', '12:00-14:00', '14:00+']:
        xs = [p['booked_pct'] for p in closed if bucket(ist(p['entry_time'])) == bk]
        if xs: st['buckets'][bk] = {'n': len(xs), 'pos': sum(1 for x in xs if x > 0), 'mean': round(statistics.mean(xs), 3)}
    for sd in ['long', 'short']:
        xs = [p['booked_pct'] for p in closed if p['side'] == sd]
        if xs: st[sd + '_stat'] = {'n': len(xs), 'pos': sum(1 for x in xs if x > 0), 'mean': round(statistics.mean(xs), 3)}
    nat_stats[k] = st
out['native'] = nat_stats

# Main calls table (native_v1 = the user's Main ledger)
main = sorted(by['native_v1'], key=lambda p: p['entry_time'])
out['main_calls'] = [{'sym': p['symbol'], 'side': p['side'], 'entry_ist': ist(p['entry_time']).strftime('%H:%M:%S'), 'entry': p['entry_price'],
                      'exit_ist': ist(p['exit_time']).strftime('%H:%M:%S') if p.get('exit_time') else None, 'exit': round(p['exit_price'], 2) if p.get('exit_price') else None,
                      'reason': p.get('exit_reason'), 'booked': round(p['booked_pct'], 2), 'mfe': round(p.get('mfe_pct') or 0, 2), 'mae': round(p.get('mae_pct') or 0, 2),
                      'stop0': p.get('initial_stop'), 'stop': p.get('trailing_stop'), 'prot': (p.get('mfe_pct') or 0) >= 1.0,
                      'families': p.get('families')} for p in main]

# ---------- native candles for Chartink pending resolution / top movers ----------
db = sqlite3.connect('file:' + QDB + '?mode=ro', uri=True)
key_of = {}
for p in nat['simulations']:
    if p.get('instrument_key'): key_of[p['symbol']] = p['instrument_key']
try:
    for row in db.execute("select payload from universe_versions order by rowid desc limit 1"):
        u = json.loads(row[0])
        items = u if isinstance(u, list) else u.get('instruments') or u.get('items') or []
        for it in items:
            if isinstance(it, dict) and it.get('symbol') and it.get('instrument_key'): key_of.setdefault(it['symbol'], it['instrument_key'])
except Exception as e:
    out['universe_err'] = str(e)[:120]

import urllib.request
need=set()
for p in json.load(open(S + '/sync_8787.json'))['simulations']:
    if p.get('session_date') == DAY: need.add(p['symbol'])
for f in ['🏆 TOP GAINER DETECTOR.csv', '🔻 TOP LOSER DETECTOR.csv']:
    for r in list(csv.DictReader(open(D + '/' + f, encoding='utf-8-sig')))[:10]: need.add(r['Symbol'])
need=sorted(need)
for i in range(0, len(need), 150):
    q = json.loads(urllib.request.urlopen('http://127.0.0.1:8788/api/quotes?symbols=' + ','.join(need[i:i+150]), timeout=20).read())['quotes']
    for sym, v in q.items():
        if isinstance(v, dict) and v.get('instrument_key'): key_of[sym] = v['instrument_key']
out['upstox_mapped'] = {'needed': len(need), 'mapped': sum(1 for s in need if s in key_of)}

def candles(sym):
    k = key_of.get(sym)
    if not k: return []
    return db.execute("select start_ist,o,h,l,c from candles_1m where instrument_key=? and start_ist like ? order by start_ist", (k, DAY + '%')).fetchall()

def first_after(sym, t):
    for st, o, h, l, c in candles(sym):
        if ist(st) >= t.replace(second=0, microsecond=0) + timedelta(minutes=1): return st, o
    return None

# ---------- Chartink ----------
ck = json.load(open(S + '/sync_8787.json'))
crecs = [p for p in ck['simulations'] if p.get('session_date') == DAY]
cby = collections.defaultdict(list)
for p in crecs: cby[p['rules_version']].append(p)
ck_stats = {}
for v, ps in cby.items():
    ex = [p for p in ps if p.get('paper_state') == 'EXITED']
    pend = [p for p in ps if p.get('paper_state') != 'EXITED']
    r = [p.get('return_pct') if p.get('return_pct') is not None else p.get('since_call_pct') for p in ex]
    r = [x for x in r if x is not None]
    res = []  # Upstox-resolved pending (offline audit, not booked)
    unres = 0
    for p in pend:
        when = ist(p.get('exit_pending_since')) if p.get('exit_pending_since') else datetime.fromisoformat(DAY + 'T15:20:00+05:30')
        fa = first_after(p['symbol'], when)
        if fa and p.get('entry_price'):
            sgn = 1 if p['side'] == 'long' else -1
            res.append({'sym': p['symbol'], 'side': p['side'], 'entry': p['entry_price'], 'upstox_px': fa[1], 'upstox_t': fa[0][11:16],
                        'pct': round(sgn * (fa[1] / p['entry_price'] - 1) * 100, 3), 'why': (p.get('exit_pending_reason') or p.get('lifecycle_status') or '')[:60]})
        else:
            unres += 1
    rr = [x['pct'] for x in res]
    ck_stats[v] = {'n': len(ps), 'exited': len(ex), 'pending': len(pend), 'long': sum(p['side'] == 'long' for p in ps), 'short': sum(p['side'] == 'short' for p in ps),
                   'pos': sum(1 for x in r if x > 0), 'neg': sum(1 for x in r if x < 0), 'mean_exited': round(statistics.mean(r), 3) if r else None,
                   'pending_upstox_resolved': len(res), 'pending_unresolvable': unres,
                   'resolved_pos': sum(1 for x in rr if x > 0), 'resolved_mean': round(statistics.mean(rr), 3) if rr else None,
                   'combined_mean': round(statistics.mean(r + rr), 3) if r + rr else None, 'combined_n': len(r + rr),
                   'combined_pos': sum(1 for x in r + rr if x > 0),
                   'resolved_rows': sorted(res, key=lambda x: x['pct'])}
    for sd in ['long', 'short']:
        xs = [(p.get('return_pct') if p.get('return_pct') is not None else p.get('since_call_pct')) for p in ex if p['side'] == sd]
        xs = [x for x in xs if x is not None]
        if xs: ck_stats[v][sd + '_exited'] = {'n': len(xs), 'pos': sum(1 for x in xs if x > 0), 'mean': round(statistics.mean(xs), 3)}
out['chartink'] = ck_stats

# ---------- top gainers / losers (Chartink 15:29 snapshots, row-capped at 50) ----------
def load(name):
    return list(csv.DictReader(open(D + '/' + name, encoding='utf-8-sig')))
tg = load('🏆 TOP GAINER DETECTOR.csv')[:10]
tl = load('🔻 TOP LOSER DETECTOR.csv')[:10]
alerts = []
for f in ['all_alert_triggers.csv', 'all_alert_triggers 1-20PM to EOD.csv']:
    for r in csv.DictReader(open(D + '/' + f, encoding='utf-8-sig')):
        t = datetime.strptime(r['Triggered At'], '%a, %b %d, %Y %I:%M %p').replace(tzinfo=IST)
        alerts.append((t, r['Alert Name'].replace('Alert for ', ''), int(r['Count']), [s.strip() for s in r['Stocks'].split(',')]))
alerts.sort()
first_seen = {}
for t, a, n, syms in alerts:
    for s in syms:
        first_seen.setdefault(s, {}).setdefault(a, t)
calls_any = collections.defaultdict(list)
for p in recs: calls_any[p['symbol']].append(('U:' + p['strategy'], p['side'], ist(p['entry_time']), p['entry_price']))
for p in crecs: calls_any[p['symbol']].append(('C:' + ('v20.1S' if 'SHADOW' in p['rules_version'] else 'v20.0'), p['side'], ist(p['entry_time']) if p.get('entry_time') else None, p.get('entry_price')))

def mover(r, side_word):
    s = r['Symbol']; px = float(r['Price']); ch = float(r['% change'])
    fs = first_seen.get(s, {})
    first = min(fs.values()) if fs else None
    fam = sorted(fs, key=lambda a: fs[a])[:4]
    cs = calls_any.get(s, [])
    callrows = [{'ledger': c[0], 'side': c[1], 't': c[2].strftime('%H:%M') if c[2] else None, 'entry': c[3],
                 'to_eod_pct': round((1 if c[1] == 'long' else -1) * (px / c[3] - 1) * 100, 2) if c[3] else None} for c in cs]
    ca = 'SUSPECT CORPORATE ACTION' if abs(ch) > 25 else ''
    return {'sym': s, 'chg': ch, 'eod_px': px, 'first_alert_ist': first.strftime('%H:%M') if first else 'NOT IN ALERTS', 'first_alerts': fam,
            'mcap_cr': r.get('Market cap'), 'vol_x20': r.get('Vo 20 sma - v/smar'), 'calls': callrows, 'quality': ca,
            'in_upstox_universe': s in key_of}
out['top_gainers'] = [mover(r, 'gain') for r in tg]
out['top_losers'] = [mover(r, 'loss') for r in tl]
# native-universe movers (from native EOD) — whether a native call preceded
out['alerts_meta'] = {'slots': len({t for t, *_ in alerts}), 'first': alerts[0][0].strftime('%H:%M'), 'last': alerts[-1][0].strftime('%H:%M'),
                      'toploser_capped_2000': sum(1 for t, a, n, _ in alerts if 'TOP LOSER' in a and n >= 2000),
                      'toploser_total': sum(1 for t, a, n, _ in alerts if 'TOP LOSER' in a),
                      'max_counts': {a: max(n for t, b, n, _ in alerts if b == a) for a in {x[1] for x in alerts}}}
json.dump(out, open(S + '/eod_results.json', 'w'), indent=1, default=str)
print(json.dumps({k: v for k, v in out.items() if k not in ('main_calls',)}, indent=1, default=str)[:20000])
