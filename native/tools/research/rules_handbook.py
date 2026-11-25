"""Build the plain-equation rules handbook (HTML; print to PDF with headless Chrome).

usage: python3 -I tools/research/rules_handbook.py <project_root> <out.html>
Native rules are rendered straight from rules/*.json so the handbook matches what runs. Chartink scanner
definitions come from analysis/v19_scanner_catalog_2026-09-30.json; the Chartink decision layer is transcribed
from chrome_capture_test/alert_first_strategy.py + rules*.json. Track record is read-only from both SQLite stores.
"""
import collections, html, json, math, sqlite3, statistics, sys
from datetime import datetime
from pathlib import Path

ROOT, OUT = Path(sys.argv[1]), Path(sys.argv[2])
Q, C = ROOT / 'quanttrade_next', ROOT / 'chrome_capture_test'
e = html.escape

TF = {'m1': '1m', 'm5': '5m', 'm15': '15m', 'd': 'Daily', 'w': 'Weekly'}
BASE = {'close': 'Close', 'open': 'Open', 'high': 'High', 'low': 'Low', 'vol': 'Volume', 'vwap': 'VWAP',
        'session_vwap': 'Session VWAP', 'ema20': 'EMA20(Close)', 'ema50': 'EMA50(Close)', 'sma10': 'SMA10(Close)',
        'vol_sma10': 'SMA10(Volume)', 'vol_sma20': 'SMA20(Volume)', 'rsi14': 'RSI(14)', 'accdist': 'Acc/Dist',
        'supertrend_10_3': 'Supertrend(10,3)', 'supertrend_7_3': 'Supertrend(7,3)', 'supertrend': 'Supertrend(10,3)',
        'atr14': 'ATR(14)', 'vol_ratio': 'Volume / SMA20(Volume)', 'buy_sell_qty_ratio': 'Buy qty / Sell qty (executed)',
        'buy_sell_trade_ratio': 'Buy trades / Sell trades', 'buy_vwap': 'Buyer VWAP', 'sell_vwap': 'Seller VWAP',
        'buy_orders_qty': 'Buy order qty (resting)', 'sell_orders_qty': 'Sell order qty (resting)'}
SPECIAL = {'ltp': 'LTP', 'prev_day_low': 'Previous-day Low', 'minutes_since_open': 'Minutes since 09:15',
           'day_range_location': '(LTP − Day Low) / (Day High − Day Low)',
           'bucket_volume_blast': 'VOLUME BLAST fired in the same 5m bucket',
           'd_accdist_up2_count10': 'No. of days Acc/Dist rose (last 10)'}


def field(name):
    if name in SPECIAL:
        return SPECIAL[name]
    pre, _, rest = name.partition('_')
    if pre not in TF:
        return name
    lag = ''
    if rest[-2:] in ('_1', '_2') and rest[:-2] in BASE:
        lag, rest = rest[-1], rest[:-2]
    label = f"{TF[pre]} {BASE.get(rest, rest)}"
    if pre == 'w':
        return label + (' [1 week ago]' if lag == '1' else ' [2 weeks ago]' if lag == '2' else '')
    return label + ('[-1]' if lag == '1' else '[-2]' if lag == '2' else '[0]' if pre in ('m1', 'm5', 'm15') else '')


OPS = {'>': '&gt;', '<': '&lt;', '>=': '≥', '<=': '≤', '==': '='}


def cond(c, depth=0):
    """Render an all/any tree as indented equations."""
    if 'left' in c:
        r = c['right']
        right = field(r) if isinstance(r, str) else str(r)
        if 'mult' in c:
            right = f"{c['mult']} × {right}"
        return f"<code>{e(field(c['left']))} {OPS[c['op']]} {e(right) if '&' not in right else right}</code>"
    for k, word in (('all', 'AND'), ('any', 'OR')):
        if k in c:
            parts = [cond(x, depth + 1) for x in c[k]]
            if not parts:
                return '<i>(none)</i>'
            body = f"<br>{'&nbsp;' * 4 * (depth + 1)}<b>{word}</b> ".join(parts)
            return body if depth == 0 else f"( {body} )"
    return ''


def ro(p):
    return sqlite3.connect('file:' + str(p) + '?mode=ro', uri=True)


def track():
    rows = []
    for s, day, st, pj in ro(Q / 'data/quanttrade_next.sqlite3').execute(
            "select strategy,session_date,state,payload_json from positions"):
        p = json.loads(pj)
        rows.append(('Upstox ' + s, day, st == 'EXITED', p.get('return_pct') or 0.0, p['side']))
    for (pl,) in ro(C / 'quanttrade_positions.sqlite3').execute("select payload from paper_calls"):
        r = json.loads(pl)
        if 'v20' not in r['rules_version']:
            continue
        name = 'Chartink ' + r['rules_version'].replace('personal-alert-first-', '').split('-2026')[0]
        rows.append((name, r.get('session_date'), str(r.get('lifecycle_status', '')).startswith('EXITED'),
                     r.get('return_pct') or 0.0, r['side']))
    by = collections.defaultdict(list)
    for n, d, c, x, s in rows:
        by[n].append((d, c, x, s))
    out = []
    for n in sorted(by):
        v = by[n]
        cl = [x for d, c, x, s in v if c]
        days = sorted({d for d, *_ in v})
        mean = statistics.mean(cl) if cl else None
        ci = 1.96 * statistics.stdev(cl) / math.sqrt(len(cl)) if len(cl) > 2 else None
        lo = [x for d, c, x, s in v if c and s == 'long']
        sh = [x for d, c, x, s in v if c and s == 'short']
        out.append((n, len(days), len(cl), sum(x > 0 for x in cl), mean, ci, lo, sh))
    return out


def pct(x):
    return '—' if x is None else f"{x:+.2f}%"


nat = json.loads((Q / 'rules/challengers/native_v1_0_1_sym_align.json').read_text())
tr60 = json.loads((Q / 'rules/challengers/tr60_exit_v2_1.json').read_text())
ibt = json.loads((Q / 'rules/challengers/tr60_exit_v2_1_ibt.json').read_text())
main = json.loads((Q / 'rules/native_v1_main.json').read_text())
cat = json.loads((ROOT / 'analysis/v19_scanner_catalog_2026-09-30.json').read_text())['scanners']
ck = json.loads((C / 'rules.json').read_text())
disabled = {f['name'] for f in main['families'] if f.get('enabled') is False}

H = []
w = H.append
w("""<!doctype html><html><head><meta charset="utf-8"><title>QuantTrade Rules Handbook</title><style>
@page{size:A4;margin:14mm 13mm}
body{font:10.5px/1.45 -apple-system,Helvetica,Arial,sans-serif;color:#17202a}
h1{font-size:22px;margin:0 0 4px}h2{font-size:15px;border-bottom:2px solid #1f6f8b;padding-bottom:3px;margin:18px 0 8px;page-break-after:avoid}
h3{font-size:12px;margin:12px 0 4px;color:#1f6f8b;page-break-after:avoid}
table{border-collapse:collapse;width:100%;margin:4px 0 10px;page-break-inside:auto}tr{page-break-inside:avoid}
td,th{border:1px solid #c9d3da;padding:4px 6px;vertical-align:top;text-align:left}th{background:#e9f1f5}
code{font:10px Menlo,Consolas,monospace;background:#f3f6f8;padding:1px 3px;border-radius:3px}
.box{border:1px solid #c9d3da;border-left:4px solid #1f6f8b;padding:6px 10px;margin:8px 0;background:#fafcfd}
.warn{border-left-color:#c0392b;background:#fdf6f5}.ok{border-left-color:#1e8449}
.neg{color:#c0392b}.pos{color:#1e8449}.small{font-size:9px;color:#5d6d7e}
.flow{display:flex;gap:4px;flex-wrap:wrap;margin:6px 0}.flow div{border:1px solid #1f6f8b;border-radius:4px;padding:4px 6px;background:#eef6f9;font-size:9.5px}
.pb{page-break-before:always}
</style></head><body>""")

w(f"<h1>QuantTrade AI: Trading Rules in Plain Equations</h1>"
  f"<div class='small'>Generated {datetime.now().strftime('%d %b %Y %H:%M')} IST from the live rule files · PAPER trading only · "
  "no rule is validated or approved for real money</div>")
w("""<div class='box'><b>How to read the equations</b><br>
<code>5m Close[0]</code> = close of the last <i>completed</i> 5-minute candle; <code>[-1]</code> = the candle before it.
<code>LTP</code> = live traded price. <code>1.5 × SMA20(Volume)</code> = 1.5 times the 20-candle average volume.
<b>AND</b> = every line must be true; <b>OR</b> = at least one. "Scanner" (or "family") = one Chartink alert / one native detector.
A <b>bucket</b> = one 5-minute window (09:15–09:20, 09:20–09:25 …); signals only combine when they fire in the same bucket.</div>""")

# 1 status
w("<h2>1. Honest status: how confident are we?</h2>")
w("<table><tr><th>Ledger</th><th>Sessions</th><th>Closed trades</th><th>Win rate</th><th>Average per trade (95% range)</th>"
  "<th>Longs n / avg</th><th>Shorts n / avg</th></tr>")
for n, days, ncl, wins, mean, ci, lo, sh in track():
    if ncl == 0:
        continue
    rng = f" ({mean - ci:+.2f} to {mean + ci:+.2f})" if ci is not None else ''
    cls = 'neg' if mean < 0 else 'pos'
    w(f"<tr><td>{e(n)}</td><td>{days}</td><td>{ncl}</td><td>{100 * wins / ncl:.0f}%</td><td class='{cls}'>{pct(mean)}{rng}</td>"
      f"<td>{len(lo)} / {pct(statistics.mean(lo) if lo else None)}</td><td>{len(sh)} / {pct(statistics.mean(sh) if sh else None)}</td></tr>")
w("</table>")
w("""<div class='box warn'><b>Verdict: confidence that the rules make money is LOW.</b>
<ul style='margin:4px 0'>
<li><b>Correctly built: high confidence.</b> The code does what the equations below say; there are 100+ automated tests per app.</li>
<li><b>Profitable: no evidence yet.</b> Every ledger with enough trades has a <i>negative</i> average and a 33–41% win rate.
The longest record (Chartink v20.0) has 5 sessions and 84 closed trades, averaging −0.43% per trade. Its 95% range sits below zero,
which means the loss is unlikely to be bad luck.</li>
<li><b>Shorts: unknown.</b> Upstox shorts look positive (+0.97% on n=5, +1.29% on n=8), but that is far too few trades to trust.
Chartink shorts are negative (−0.32%, n=28).</li>
<li><b>New variants (C0–C4, U5/U6): no evidence.</b> They have 0–1 sessions. The plan needs ≥10 clean sessions and ≥30 closed trades per variant before any verdict.</li>
</ul>Returns are per trade, before costs; they are not portfolio returns and must not be added together.</div>""")

# 2 crash
w("<h2>2. Why the 23 Oct fall was not caught in time</h2><table><tr><th>#</th><th>Reason</th><th>Evidence</th></tr>")
for i, (a, b) in enumerate([
    ("<b>The laptop slept for most of the afternoon.</b>", "Lid closed on battery at 12:32 (macOS power log). Asleep 12:32–13:48 and 14:21–15:30. "
     "Breadth of the fall: RISK-OFF alerts covered 79 stocks at 13:15 and 378 at 15:30, so most of the fall came while both apps were blind. Chartink's last call was at 12:11."),
    ("<b>Upstox Main barely shorts.</b>", "It took 5 shorts in 3 sessions. Its only short families are RISK-OFF (a slow 15-minute rule that also needs Daily Close &lt; SMA10) and EXHAUSTION STRUCTURE. "
     "The Top-Loser and Breakdown short detectors were added the same evening (U5/U6) and start Monday."),
    ("<b>Two different signals must agree in the same 5-minute bucket.</b>", "Upstox blocked 4,229 candidate-buckets for 'fewer than 2 credit groups'. "
     "A single strong bearish signal is never enough on its own."),
    ("<b>Chartink's safety gates rejected the big movers.</b>", "AFCONS (−7.7%) fired four bearish alerts by 09:35 but was blocked: no fresh price, 'liquidity' "
     "(actually missing data), and not confirmed. SWIGGY (−16.8%) and J&amp;KBANK (−16%) never reached the Chartink candidate list."),
    ("<b>The calls that did open were stopped out on bounces.</b>", "MGL (−2.2%) and SKYWAYS (−1.7%) shorts were stopped within 10 minutes of a bounce. "
     "Exits on the first price after waking (CRAFTSMAN −2.6%) added losses that were artefacts of the gap."),
    ("<b>No new calls after 14:00.</b>", "This is by design (last_new_call 14:00). A late-afternoon fall can't be entered even when the apps are awake."),
], 1):
    w(f"<tr><td>{i}</td><td>{a}</td><td>{b}</td></tr>")
w("</table>")

# 3 pipeline
w("<h2>3. One trade, start to finish (both apps)</h2><div class='flow'>"
  + ''.join(f"<div>{x}</div>" for x in [
      "① Scanners fire", "② ≥2 different credits in the SAME 5m bucket (confluence)", "③ No opposite signal in that bucket",
      "④ Confirmation checks pass", "⑤ Safety blockers clear (price fresh, liquidity, stop ≤2%, not stretched, 09:20–14:00)",
      "⑥ Paper entry at live price", "⑦ Stop / target / trailing stop", "⑧ Exit: stop · exit alert · book reversal · 15:20"])
  + "</div>")

# 4 Chartink scanners
w("<h2 class='pb'>4. Chartink scanners (signal source)</h2>"
  "<div class='box warn small'>Scanner text is taken from the scanner catalog of 30 Sep 2026. The input folder for 24 Oct says the scanner filters were updated, "
  "so <b>please check these against the live Chartink screens</b>. Where Chartink's exact text is not on file, the Upstox reconstruction is shown and marked.</div>")
w("<table><tr><th style='width:22%'>Scanner</th><th style='width:8%'>Side / role</th><th>Condition</th></tr>")
CAT_NAMES = {'breakout_v2': 'BREAKOUT DETECTOR', 'early_momentum_v2': 'EARLY MOMENTUM DISCOVERY', 'volume_blast_v2': 'VOLUME BLAST DETECTOR',
             'institutional_buying_v2': 'INSTITUTIONAL BUYING DETECTOR', 'swing_accumulation_v2': 'SWING ACCUMULATION BUILDER',
             'risk_off_v2': 'RISK-OFF / LONG EXIT STATE', 'exhaustion_v2': 'EXHAUSTION + SELLER DOMINANCE DETECTOR',
             'short_cover_v2': 'SHORT EXIT (COVER EXIT)', 'mast_bull_v1': 'SCANNER GROUP A — FRESH WEEKLY BULL CROSS',
             'mast_bear_v1': 'SCANNER GROUP B — FRESH WEEKLY BEAR CROSS'}
famcond = {f['name']: f for f in nat['families']}
for s in cat:
    name = CAT_NAMES.get(s['key'], s['family'])
    d = s['definition']
    if d.startswith('Chartink composite') and name in famcond:
        d = f"<i>Chartink composite (exact text not on file). Upstox reconstruction:</i><br>{cond(famcond[name]['condition'])}"
    else:
        d = '<code>' + e(d).replace(' AND ', '</code><br><b>AND</b> <code>').replace(' OR ', '</code> <b>OR</b> <code>') + '</code>'
    w(f"<tr><td><b>{e(name)}</b></td><td>{e(s['side'])} / {e(s['role'])}</td><td>{d}</td></tr>")
w("<tr><td><b>TOP GAINER DETECTOR</b></td><td>long / outcome label</td><td><i>Chartink text not on file.</i> Treated as an <b>outcome label only</b>: it never counts toward a long entry (it already describes a finished move).</td></tr>")
w(f"<tr><td><b>TOP LOSER DETECTOR</b></td><td>short / counted</td><td><i>Chartink text not on file.</i> Per the user rule, <b>it counts</b> toward a short. "
  f"Upstox version (U5/U6):<br>{cond(famcond['TOP LOSER DETECTOR (native)']['condition'])}</td></tr></table>")

# 5 Chartink decision
af = ck['alert_first']
arch = ck['architecture']
liq = ck['universe']['liquidity']
cf = ck['column_filter']
w("<h2>5. Chartink decision rules (v20.0 Main; C0–C4 change only what is listed)</h2>")
w("<h3>5.1 Confluence: which scanners must agree</h3><table>"
  f"<tr><td style='width:22%'><b>Long primaries</b></td><td>{e(', '.join(af['bullish_primary']))}</td></tr>"
  f"<tr><td><b>Short primaries</b></td><td>{e(', '.join(af['bearish_primary']))}</td></tr>"
  "<tr><td><b>Rule</b></td><td><code>distinct primary credits in the same completed 5m bucket ≥ 2</code><br><b>OR</b> (short only) "
  "<code>≥1 bearish primary AND TOP LOSER in the same bucket</code> (Top-Loser support path)</td></tr>"
  "<tr><td><b>Conflict</b></td><td>Long rejected if RISK-OFF fires in the bucket. Short rejected if SHORT EXIT (COVER EXIT) is active. "
  "Rejected if the weekly MAST cross points the other way.</td></tr>"
  f"<tr><td><b>Freshness</b></td><td><code>age of latest confluence ≤ {af['maximum_entry_confluence_age_minutes']} min</code>; alert history must be ≤180 s old and gap-free</td></tr></table>")
w("<h3>5.2 Confirmation (all three required: 'strict layers')</h3><table><tr><th style='width:16%'>Check</th><th>Long</th><th>Short</th></tr>"
  "<tr><td><b>STRUCTURE</b></td><td>before 09:30: <code>LTP &gt; VWAP</code><br>after: <code>LTP &gt; VWAP</code> <b>AND</b> <code>LTP &gt; 15m VWAP</code></td>"
  "<td>mirror: <code>LTP &lt; VWAP</code> (<b>AND</b> <code>LTP &lt; 15m VWAP</code> after 09:30)</td></tr>"
  f"<tr><td><b>RATIO (order flow)</b></td><td><code>5m executed Buy qty / Sell qty ≥ {cf['long_minimum_ratio']}</code></td>"
  f"<td><code>5m executed Buy qty / Sell qty ≤ {cf['short_maximum_ratio']}</code></td></tr>"
  "<tr><td><b>PARTICIPATION</b></td><td>VOLUME BLAST fired in the same bucket</td><td>EXHAUSTION + SELLER DOMINANCE fired in the same bucket</td></tr>"
  "<tr><td><b>Score (display only)</b></td><td colspan=2><code>40 (structure) + 20 × passed{MOMENTUM, FLOW, PARTICIPATION} + 5 if the weekly MAST agrees</code>, capped at 100. "
  "Not a probability. MOMENTUM: <code>5m Close ≥ 5m Open AND LTP ≥ 1m Open</code>. FLOW: <code>1m resting buy qty / (buy+sell) ≥ 0.60</code> (sell share for shorts).</td></tr></table>")
w("<h3>5.3 Safety blockers (any one blocks a new call)</h3><table>"
  f"<tr><td style='width:22%'>Liquidity</td><td><code>Daily volume ≥ {liq['minimum_daily_volume_shares']:,} shares</code> <b>OR</b> <code>LTP × Daily volume ≥ ₹{liq['minimum_turnover_rupees'] / 1e7:.0f} crore</code> (missing data also blocks)</td></tr>"
  f"<tr><td>Stop distance</td><td><code>|LTP − Stop| / LTP ≤ {arch['maximum_stop_distance_pct']}%</code> (v20.1 Shadow: 3.5%)</td></tr>"
  f"<tr><td>Not stretched</td><td><code>(LTP / Anchor − 1) ≤ {arch['maximum_trigger_extension_pct']}%</code>; anchor = previous 15m High (long) / Low (short); 5m High/Low before 09:30 (Shadow: 3%)</td></tr>"
  f"<tr><td>Time</td><td>new calls 09:20 – {ck['long']['last_new_call_ist']}; one call per symbol per side per day</td></tr>"
  "<tr><td>Universe</td><td>cash equities only (ETFs, indices, rights and warrants excluded)</td></tr>"
  "<tr><td>Price</td><td>a fresh Upstox quote: traded after the Chartink capture and ≤60 s old</td></tr></table>")
w("<h3>5.4 Stop, targets and exits</h3><table>"
  f"<tr><td style='width:22%'>Initial stop (after 09:30)</td><td><code>Long: Stop = 15m VWAP − ({arch['zone_atr_multiple']} + {arch['stop_atr_multiple']}) × 15m ATR</code>; short mirrored. Before 09:30: <code>Stop = 5m Low</code> (short: 5m High)</td></tr>"
  f"<tr><td>Targets</td><td><code>T1 = Entry + {arch['target_r_multiples'][0]} × R</code>, <code>T2 = Entry + {arch['target_r_multiples'][1]} × R</code>, where <code>R = Entry − Stop</code></td></tr>"
  f"<tr><td>Profit protection</td><td>once <code>gain ≥ +{arch['profit_protection_pct']}%</code>, the stop moves to entry (breakeven)</td></tr>"
  f"<tr><td>Exit alerts</td><td>Long: RISK-OFF / LONG EXIT fires. Short: SHORT EXIT (COVER EXIT) fires.</td></tr>"
  f"<tr><td>Time exit</td><td>{arch['time_exit_ist']}</td></tr></table>")
w("<h3>5.5 Chartink variants (each changes only the listed item)</h3><table><tr><th style='width:14%'>Ledger</th><th>Change</th></tr>"
  "<tr><td>v20.0 Main</td><td>Rules above. Frozen.</td></tr>"
  "<tr><td>v20.1 Shadow</td><td>Wider safety: stop distance ≤3.5%, extension ≤3%.</td></tr>"
  "<tr><td>C0</td><td>v20.1 + Upstox price for open calls when Chartink has no row price.</td></tr>"
  "<tr><td>C1</td><td>C0 + trend trail: <code>Long stop = max(previous stop, 15m VWAP − 1.0 × 15m ATR)</code> from 09:30 (short mirrored). No profit-taking at T1/T2. "
  "Exit when <code>opposing resting-book share &gt; 60%</code> (long: <code>Sell qty / (Buy+Sell) &gt; 0.60</code>).</td></tr>"
  "<tr><td>C2</td><td>C1 + BREAKOUT and VOLUME BLAST count as <b>one</b> credit (they are near-duplicates).</td></tr>"
  "<tr><td>C4 (from 26 Oct)</td><td>C1 + market filter: new long only if <code>NIFTY 50 % &gt; 0 AND share of stocks up ≥ 55%</code>; "
  "new short only if <code>NIFTY 50 % &lt; 0 AND share up ≤ 45%</code>. Unknown market state → no new entries.</td></tr></table>")

# 6 native
w("<h2 class='pb'>6. Upstox native rules (completed candles from Upstox data)</h2>"
  "<div class='box small'>Rendered directly from <code>rules/challengers/native_v1_0_1_sym_align.json</code> (U5). Main uses the same families, "
  "except it has no TOP LOSER / BREAKDOWN shorts and no market filter. Families marked <b>off</b> need executed buy/sell flow data that Upstox does not provide.</div>")
w("<h3>6.1 Detectors (families)</h3><table><tr><th style='width:22%'>Family</th><th style='width:9%'>Side / credit</th><th>Condition</th></tr>")
for f in nat['families']:
    off = ' <b class="neg">(off: needs flow data)</b>' if f['name'] in disabled else ''
    w(f"<tr><td><b>{e(f['name'])}</b>{off}<br><span class='small'>{e(f.get('timeframe', ''))}</span></td>"
      f"<td>{e(f['side'])} / {e(f.get('role', ''))}<br><span class='small'>{e(f.get('credit_group', ''))}</span></td><td>{cond(f['condition'])}</td></tr>")
ib = next(f for f in ibt['families'] if 'ORIGINAL' in f['name'])
w(f"<tr><td><b>{e(ib['name'])}</b><br><span class='small'>U3 only</span></td><td>long / required</td><td>{cond(ib['condition'])}</td></tr></table>")
cfx = nat['confluence']
w("<h3>6.2 Confluence</h3><table>"
  f"<tr><td style='width:22%'>Rule</td><td><code>distinct credit groups among primaries in the same 5m bucket ≥ {cfx['min_distinct_credit_groups']}</code> "
  "(BREAKOUT and VOLUME BLAST share one credit group)</td></tr>"
  f"<tr><td>Conflict</td><td>Long: {e(cfx['long_conflict'])}. Short: {e(cfx['short_conflict'])}.</td></tr>"
  f"<tr><td>Freshness</td><td><code>confluence age ≤ {cfx['max_entry_confluence_age_minutes']} min</code></td></tr></table>")
w("<h3>6.3 Confirmation: both REQUIRED checks + at least 2 of the 3 OPTIONAL checks</h3><table><tr><th style='width:16%'>Check</th><th>Long</th><th>Short</th></tr>")
L, S = nat['confirmation']['long'], nat['confirmation']['short']
for kind in ('required', 'optional'):
    for gl, gs in zip(L[kind], S[kind]):
        early = lambda g: (f"before 09:30: {cond(g['condition_early'])}<br>after: " if 'condition_early' in g else '')
        w(f"<tr><td><b>{e(gl['name'])}</b><br><span class='small'>{kind}</span></td><td>{early(gl)}{cond(gl['condition'])}</td><td>{early(gs)}{cond(gs['condition'])}</td></tr>")
w("</table>")
w("<h3>6.4 Vetoes</h3><table>")
for v in nat['veto']:
    w(f"<tr><td style='width:22%'><b>{e(v['name'])}</b></td><td>{cond(v['condition'])}</td></tr>")
w("</table>")
en, rk, sel = nat['entry'], nat['risk'], nat['selection']
w("<h3>6.5 Entry, stop and size</h3><table>"
  f"<tr><td style='width:22%'>Time</td><td>new entries {en['first_new_entry_ist']}–{en['last_new_entry_ist']}; quote ≤{en['quote_max_age_s']} s old; ≤{sel['max_new_entries_per_bucket']} new per bucket; one per symbol per side per day</td></tr>"
  f"<tr><td>Stop</td><td><code>Long: Stop = 15m Session VWAP − ({rk['zone_atr_multiple']} + {rk['stop_atr_multiple']}) × 15m ATR(14)</code> (before 09:30: Daily VWAP and 5m ATR); short mirrored</td></tr>"
  f"<tr><td>Safety</td><td><code>stop distance ≤ {rk['maximum_stop_distance_pct']}%</code>, <code>extension ≤ {rk['maximum_trigger_extension_pct']}%</code> (Shadow: 3.5% / 3.0%)</td></tr>"
  f"<tr><td>Targets / protection</td><td><code>T1 = {rk['target_r_multiples'][0]}R</code>, <code>T2 = {rk['target_r_multiples'][1]}R</code>; breakeven once gain ≥ +{rk['profit_protection_pct']}%; "
  f"stop slippage {rk['stop_slippage_pct']}%; if stop and target hit in the same candle, assume the stop</td></tr>"
  f"<tr><td>Quantity</td><td>100 shares (fixed)</td></tr><tr><td>Exits</td><td>stop, targets, exit family (RISK-OFF for longs, SHORT EXIT for shorts), {rk['time_exit_ist']} time exit</td></tr></table>")
ep = tr60['exit_policy']
w("<h3>6.6 TR60 exit variants (B, C, U3, U4): same entries, different exit</h3><table>"
  f"<tr><td style='width:22%'>Trend trail</td><td><code>Long stop = max(previous stop, 15m Session VWAP − {ep['late_trail']['buffer_atr_multiple']} × 15m ATR(14))</code> from 09:30; no selling at T2</td></tr>"
  f"<tr><td>Book reversal</td><td>Long exit if <code>Sell qty / (Buy qty + Sell qty) &gt; {ep['fast_reversal']['opposing_share_gt']}</code> on the resting order book (short: buy share); book ≤5 s old</td></tr>"
  "<tr><td>Technical invalidation</td><td>Exit if STRUCTURE fails <b>OR</b> fewer than 2 of MOMENTUM / RANGE_LOCATION / TREND still pass (checked every 5m)</td></tr>"
  "<tr><td>C (re-entry)</td><td>B + re-entry after a new Diamond: 15 min cool-down, max 2 per symbol per side per day</td></tr></table>")
rg = nat['regime_gate']
w("<h3>6.7 Market filter (U4, U5)</h3><table>"
  f"<tr><td style='width:22%'>New long allowed</td><td><code>NIFTY 50 % change &gt; 0</code> <b>AND</b> <code>stocks above previous close / stocks quoted ≥ {rg['long_align_min_adv_share']}</code></td></tr>"
  f"<tr><td>New short allowed</td><td><code>NIFTY 50 % change &lt; 0</code> <b>AND</b> <code>share of stocks up ≤ {rg['short_align_max_adv_share']}</code></td></tr>"
  f"<tr><td>Data rule</td><td>NIFTY quote ≤120 s old; stock quotes ≤900 s old; ≥{rg['min_quotes']} stocks. Otherwise no new entries. Exits are never blocked.</td></tr></table>")
w("<h3>6.8 Upstox ledgers</h3><table><tr><th style='width:20%'>Ledger</th><th>What it is</th></tr>"
  "<tr><td>Main v1.0.0</td><td>Rules above, long + RISK-OFF/EXHAUSTION shorts. Frozen.</td></tr>"
  "<tr><td>Shadow</td><td>Main with wider safety (3.5% / 3.0%)</td></tr>"
  "<tr><td>A1 v1.0.1</td><td>Main + trailing-stop bookkeeping fixes</td></tr>"
  "<tr><td>B / C</td><td>A1 + TR60 exit (C adds re-entry)</td></tr>"
  "<tr><td>U3</td><td>B + original Institutional Buying required for every long</td></tr>"
  "<tr><td>U4</td><td>B + market filter</td></tr>"
  "<tr><td>U6 (from 26 Oct)</td><td>A1 + TOP LOSER and BREAKDOWN short detectors</td></tr>"
  "<tr><td>U5 (from 26 Oct)</td><td>U6 + market filter</td></tr></table>")

w("<h2>7. Questions for the expert</h2><ol>"
  "<li>Our longs lose on average (−0.3% to −0.5% per trade over 84–134 trades). Is a 2-signal confluence on 5-minute candles too late, i.e. are we buying the top of the move?</li>"
  "<li>Is <code>15m VWAP − 1.8 × ATR</code> a sensible initial stop for intraday, or too loose next to targets of 1.6R / 3.4R?</li>"
  "<li>Chartink 'Buy/Sell qty ratio' measures executed trades; Upstox gives only the resting order book. Is resting-book share (&gt;60%) a valid exit signal?</li>"
  "<li>On a strong down day, should the confirmation rules be loosened for shorts (for example, Top Loser + one more signal), or should the market filter decide the side?</li>"
  "<li>Is a 14:00 cut-off for new trades right, given that falls often deepen after 14:00?</li>"
  "<li>Which of these scanners are near-duplicates and should share one credit (we already merge Breakout and Volume Blast)?</li></ol>")
w("<p class='small'>Paper research only. No broker orders. Every figure is before costs. Source files: quanttrade_next/rules/*.json, "
  "chrome_capture_test/rules*.json, alert_first_strategy.py, analysis/v19_scanner_catalog_2026-09-30.json.</p></body></html>")
OUT.write_text('\n'.join(H), encoding='utf-8')
print('wrote', OUT)
