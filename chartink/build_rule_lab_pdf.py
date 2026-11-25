from pathlib import Path
import json
from html import escape
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Image
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib import colors

ROOT=Path(__file__).resolve().parent
OUT=ROOT/'output/pdf/QUANTTRADE_CHARTINK_INTRADAY_RULE_LAB.pdf'
OUT.parent.mkdir(parents=True,exist_ok=True)
styles=getSampleStyleSheet()
styles['Normal'].fontSize=10
styles['Normal'].leading=15
styles['Heading1'].textColor=colors.HexColor('#0c536e')
story=[]
def p(text,style='Normal'):
    story.append(Paragraph(escape(text),styles[style]));story.append(Spacer(1,7))
def page(title):
    if story:story.append(PageBreak())
    p(title,'Heading1')

page('QUANTTRADE AI | Intraday Rule Lab')
p('Chartink evidence handoff and implemented experiment specification | 9 October 2026','Heading2')
p('Purpose: compare independent long and short snapshot hypotheses without changing the existing active rulebook. This is research assistance, not an execution system or a claim of a profitable strategy.')
p('Four named experiments: Long Breakout, Long Continuation, Short Breakdown, Short Continuation. Each has a separate JSON configuration, immutable configuration hash, fixed call price, independent lifecycle and comparison tab.')
p('No best-performing strategy has been established by this implementation. Thresholds below are proposed test parameters, not historical optimizations. A single day cannot establish robustness. Retain the existing review gates: at least 10 comparable sessions for production-rule review; at least 18 walk-forward sessions before automated execution discussion.')
p('Scope and provenance','Heading2')
p('Source A: New scanner filters.zip, supplied Desktop/QuantTrade_V15_Beta_Research_Package archive. Eleven screenshots dated 30 September 2026 represent ten distinct families; Swing Accumulation is duplicated. Top Gainer and Top Loser definitions are absent. This dated archive does not prove today’s live scanner definitions are unchanged.')
p('Source B: three supplied Chartink column-design screenshots, reproduced in the appendix. Source C: existing scanner_filter_review.md transcription and normalized dashboard schema. Synced project sources and original inputs are not modified.')
p('Official documentation: https://chartink.com/articles/scanner/scanner-user-guide/ and https://chartink.com/articles/backtest/backtest-results-faq/ (consulted 9 October 2026). Chartink distinguishes current and prior candle offsets; current candles and mixed-timeframe backtest results can change before completion. Therefore a captured membership is evidence at capture time, not proof of an earlier executable signal.')
p('Important: scanner-filter conditions are reference data. Suggestions shown as Magic Filters are not treated as applied conditions.')

page('1 | Existing scanner logic')
review=(ROOT/'research_2026-10-08/scanner_filter_review.md').read_text()
entries=[]
for line in review.splitlines():
    if line.startswith('| ') and 'Visible definition' not in line:
        bits=line.split('|');entries.append((bits[1].strip(),bits[2].strip()))
for name,definition in entries[:5]:p(name,'Heading2');p(definition)
page('2 | Existing scanner logic, continued')
for name,definition in entries[5:]:p(name,'Heading2');p(definition)
p('Interpretation safeguards','Heading2')
p('Volume Blast is direction-neutral. Short Exit is a covering/recovery condition, not a short-entry condition. Risk-Off is not sufficient evidence of a short entry. Breakout and Volume Blast share volume inputs and must not be counted as independent confirmations. Institutional Buying measures a technical proxy, not institutional identity.')

page('3 | Column design and intended use')
groups=[
('Daily prices / participation','VWAP, PRICE (daily close), daily open, daily % change, daily high/low, previous-day high/low; daily volume, average volume 20/30 days, volume/SMA20 ratio. Price structure and participation context; cumulative daily volume ratios vary with time of day.'),
('Daily trend / volatility','EMA20, EMA50, Supertrend(7,3), RSI14, ADX14, MACD(26,12,9), ATR14, 52-week high/low. Lab continuation uses EMA alignment; other fields remain available for later isolated tests, not automatic extra votes.'),
('Daily executed-flow proxies','Initiated buy/sell quantities and ratio, buy/sell VWAP, buy/sell trade counts, buy/sell average quantities. These are not pending order-book quantities or verified institutional trades.'),
('15-minute fields','Current open/high/low/close/volume/VWAP/EMA20/ATR14/Supertrend(7,3), prior 15-minute high/low. Lab uses VWAP trail, Supertrend structure, previous high/low breakout or EMA continuation.'),
('5-minute fields','Current OHLC, volume, initiated buy/sell quantities and ratio, buy/sell VWAP. Lab uses candle direction and executed-quantity ratio.'),
('1-minute fields','Current OHLC, close aliased LTP, buy/sell order quantities and ratio. Lab uses LTP and open; order-book ratio is deliberately not substituted for executed-flow confirmation.'),
('Fundamentals','Market cap, TTM EPS/PE, book value, price/book, ROCE, RONW and debt/equity. Retained for future quality overlays, not used to time intraday entries; point-in-time availability needs verification.'),
('Quarantined custom fields','Delivery % appears to use Daily High twice; observed 100 values require validation. STOCK VS SECTOR screenshot computes sector change minus stock change, so negative implies outperformance. Captured values require formula reconciliation before use.')]
for title,body in groups:p(title,'Heading2');p(body)

page('4 | Missing inputs and capture limitations')
p('To independently reproduce every scanner, add: previous 5m high/close; previous 1m close; 1m VWAP and volume/SMA10; 5m volume SMA10/SMA20; 15m volume SMA20; 15m EMA50 and previous EMA20; AccDist history; initiated trade-count ratios; daily SMA10 and Supertrend(10,3); previous weekly SMA10/Supertrend(10,3) comparisons.')
p('Existing Supertrend(7,3) is not a substitute for Supertrend(10,3). Current [0] candles may be forming. Required missing fields fail a candidate or produce UNKNOWN; no values are inferred.')
p('Required capture improvements','Heading2')
p('Capture per-widget source timestamp, candle start/end and completion flag; all pagination/virtualized rows; explicit scanner version; stable symbol identifiers; corporate-action adjustments; capture failures and intervals. The present Lab checks the existing global bucket only, which cannot prove every widget is fresh.')
p('The Lab evaluates normalized rows from the latest dashboard snapshot only. It uses a single most-complete row per symbol rather than stitching differing widget values; conflicting LTPs are rejected. Empty/missing symbols cannot receive invented updates. The capture timestamp index is used to avoid scanning the whole database.')
p('Not a full NSE universe test: only symbols captured by the existing scanners are available. If a symbol disappears from every scanner, its trial becomes stale. Minute snapshots cannot reveal every intra-minute stop crossing; MFE/MAE are observed extrema, not guaranteed market extrema.')
p('No historical success claim','Heading2')
p('This release performs forward observation, not a retrospective proof that today’s top gainers could have been entered earlier. EOD gainer/loser lists can later be outcome labels only. Historical data must first pass session coverage, timestamp, missing-column and corporate-action checks.')

def explain(node):
    if 'all' in node:return '('+' AND '.join(explain(n) for n in node['all'])+')'
    if 'any' in node:return '('+' OR '.join(explain(n) for n in node['any'])+')'
    return f"{node['field']} {node['op']} {node.get('other',node.get('value'))}"
page('5 | Exact implemented test rules')
p('Common AND requirements','Heading2')
p('Directional LTP versus daily VWAP, 15m VWAP and 15m Supertrend; directional 5m close versus open and LTP versus 1m open; executed 5m buy/sell ratio >=1.3 long or <=0.7 short; nonnegative buy quantity and positive sell quantity; LTP times daily volume >= INR 10,000,000 (1 crore proxy); initial VWAP stop distance >0% and <=2%.')
p('Participation OR group: daily volume/SMA20 >=1.5 OR stronger executed ratio (>=2 long, <=0.5 short). The 1-crore and percentage thresholds are hypotheses, not proven optimal liquidity or risk settings. A zero sell quantity is excluded rather than interpreted as infinite buying strength.')
for f in sorted((ROOT/'rule_lab').glob('rules*.json')):
    c=json.loads(f.read_text());p(c['name']+' | '+f.name,'Heading2')
    branch=c['entry']['all'][11:-1]
    p('Additional AND: '+' AND '.join(explain(n) for n in branch))
p('These rules use the available columns; they are not exact replicas of the scanner conditions. Fundamentals and market-news context are not entry overrides. No top-gainer membership is required, avoiding dependence on a late outcome label.')

page('6 | Lifecycle, database and fair comparison')
p('Entry: first fresh qualifying forward snapshot per symbol, strategy hash and IST session. Fixed entry range is [call LTP, call LTP]; this intentionally does not invent a tradable price band. Capture eligibility: same session date, 09:20-15:30 IST, capture age <=180 seconds, parsed global bucket age <=360 seconds. No exchange holiday calendar is integrated.')
p('Trail: initial 15m VWAP; subsequent valid VWAP can tighten, never loosen. At observed +1% favourable movement, persist profit-protection reached and allow a breakeven reference. First test the prior stop against the new LTP; then update the next stop. Short trails tighten downwards. The tightest trail and all changes are retained.')
p('Exit: observed LTP crossing the prior stop, or a fresh capture in the 15:30 minute. Freeze the observed-price result at exit. This is not an execution fill; gaps/slippage and costs are unmodelled. Without a closing capture the trial remains unresolved, not a fabricated EOD win. Missing quotes are stale, not automatically reversal or exit.')
p('Persistence: lab_config stores full configuration plus hash; lab_batches makes snapshot evaluation idempotent; lab_evaluations stores PASS/FAIL/UNKNOWN with source snapshot ID; lab_trials stores independent fixed-entry lifecycles; lab_events records entry, trail and exit evidence. Existing opportunity and production configuration files are unchanged.')
p('Comparison: calls, open, closed, positive/negative/flat closed counts, positive rate with closed denominator, mean observed closed return, and +1% reached count. All are gross research statistics. Summing call percentages is not a portfolio return. Two overlapping strategies must not be counted as independent trades in a combined portfolio.')
p('UI: Opportunity Radar navigation links to Intraday Rule Lab. Separate named tabs expose all retained experiment rows and exact JSON. The capture/engine loop runs the Lab after its normal report; it does not place orders. Running the Lab alone does not fetch fresh market data.')
p('Custom rules: copy an existing rules_*.json, choose a unique id/name, edit nested all/any numeric comparisons, test before enabling. A changed configuration creates a new hash; old database evidence is retained. Current UI shows current configurations and latest captured session, not an archive browser.')

page('7 | Review decision and next evidence')
for title,body in [
('KEEP','Immutable calls, directional returns, prior-stop chronology, separate strategies, full raw capture retention, stale-state honesty, and research-only operation.'),
('TEST','The four configurations independently across matched sessions. Add estimated costs, spread/slippage and day-clustered uncertainty before interpreting positive rates. Test time-of-day liquidity adjustment and completed-bar-only variants once fields exist.'),
('REJECT','One-day winner promotion; selection based on EOD outcomes; treating +1% MFE as booked profit; counting correlated scanner names as independent probability; using unavailable columns or stale snapshots as confirmation.'),
('REQUIRED SAMPLE','At least 10 comparable sessions before production-rule review and at least 18 walk-forward sessions before any automated execution discussion. These are minimum governance gates, not statistical proof. Require sufficient independent calls per strategy, adequate quote coverage, and holdout performance after costs.')]:p(title,'Heading2');p(body)
p('Handoff questions: confirm clipped Institutional Buying conditions; whether the Swing Count marker enables or disables that condition; Top Gainer/Loser definitions; per-widget clock availability; intended custom Delivery and sector formulas. Do not optimize thresholds until these ambiguities and capture gaps are resolved.')

for i,name in enumerate(['codex-clipboard-65f54850-ddfc-4c67-9eef-9943f8facd67.png','codex-clipboard-a7f26862-d304-4b74-ac4a-d8652471b6c8.png','codex-clipboard-9b459c8c-5980-4bda-81be-74ea83e1f6f0.png'],1):
    page('Appendix | Original column design '+str(i))
    path=Path('/var/folders/x0/rbbfxgvn5d3blcg__qt3fm900000gn/T')/name
    im=Image(str(path));im.drawHeight=480*im.imageHeight/im.imageWidth;im.drawWidth=480
    story.append(im)
    p('User-supplied reference. Interpret aliases and offsets using the cautions in sections 3-4.')

def footer(canvas,doc):
    canvas.setFont('Helvetica',8);canvas.setFillColor(colors.HexColor('#526b78'))
    canvas.drawString(42,24,'QUANTTRADE AI | RESEARCH ONLY | 09 OCT 2026')
    canvas.drawRightString(553,24,str(doc.page))
SimpleDocTemplate(str(OUT),rightMargin=42,leftMargin=42,topMargin=38,bottomMargin=42).build(story,onFirstPage=footer,onLaterPages=footer)
print(OUT)
