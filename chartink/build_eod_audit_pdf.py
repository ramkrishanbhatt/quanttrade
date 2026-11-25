#!/usr/bin/env python3
"""Build the 7 Oct 2026 QuantTrade EOD research audit PDF.

This static report is intentionally research-only.  It documents evidence,
known limitations, and test hypotheses; it does not generate trading orders.
"""
from pathlib import Path
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak,
    KeepTogether,
)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "pdf" / "QUANTTRADE_AI_EOD_RESEARCH_AUDIT_2026-10-07.pdf"
OUT.parent.mkdir(parents=True, exist_ok=True)

NAVY = colors.HexColor("#082333")
PANEL = colors.HexColor("#0D3146")
INK = colors.HexColor("#173042")
MINT = colors.HexColor("#11B981")
RED = colors.HexColor("#D65263")
AMBER = colors.HexColor("#B7791F")
PALE = colors.HexColor("#EDF6F9")


def money(v):
    return v


def p(text, style):
    return Paragraph(text, style)


def table(data, widths, header_color=NAVY, small=False):
    styles = getSampleStyleSheet()
    body = ParagraphStyle("cell", parent=styles["BodyText"], fontName="Helvetica", fontSize=6.9 if small else 7.4,
                          leading=8.5 if small else 9.2, textColor=INK)
    head = ParagraphStyle("head", parent=body, fontName="Helvetica-Bold", textColor=colors.white,
                          alignment=TA_CENTER)
    cooked = [[p(str(cell), head if row == 0 else body) for cell in record] for row, record in enumerate(data)]
    t = Table(cooked, colWidths=widths, repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), header_color),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#B7CBD6")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PALE]),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def footer(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(colors.HexColor("#9DB4C0"))
    canvas.line(18 * mm, 14 * mm, 192 * mm, 14 * mm)
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.HexColor("#5A7180"))
    canvas.drawString(18 * mm, 9 * mm, "QUANTTRADE AI - Research only - no order execution")
    canvas.drawRightString(192 * mm, 9 * mm, f"Page {doc.page}")
    canvas.restoreState()


def build():
    doc = SimpleDocTemplate(str(OUT), pagesize=A4, rightMargin=15 * mm, leftMargin=15 * mm,
                            topMargin=14 * mm, bottomMargin=20 * mm)
    styles = getSampleStyleSheet()
    title = ParagraphStyle("title", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=20,
                           leading=24, textColor=NAVY, spaceAfter=4)
    sub = ParagraphStyle("sub", parent=styles["BodyText"], fontSize=9.5, leading=13, textColor=colors.HexColor("#42606F"))
    h = ParagraphStyle("h", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12,
                       textColor=NAVY, spaceBefore=11, spaceAfter=5)
    body = ParagraphStyle("body", parent=styles["BodyText"], fontSize=8.6, leading=12, textColor=INK)
    callout = ParagraphStyle("callout", parent=body, backColor=colors.HexColor("#E6F5EE"), borderColor=MINT,
                             borderWidth=0.7, borderPadding=7, spaceBefore=5, spaceAfter=7)
    warning = ParagraphStyle("warning", parent=body, backColor=colors.HexColor("#FFF5E5"), borderColor=AMBER,
                             borderWidth=0.7, borderPadding=7, spaceBefore=5, spaceAfter=7)

    story = [
        Paragraph("QUANTTRADE AI", title),
        Paragraph("EOD RESEARCH AUDIT - 7 OCT 2026", ParagraphStyle("tag", parent=title, fontSize=13, textColor=MINT)),
        Paragraph("Deterministic dashboard, Chartink alert history and scanner-export review. Research only; not a recommendation or an automated trading instruction.", sub),
        Spacer(1, 7),
        Paragraph("Executive decision", h),
        Paragraph("The data collector is operating, but the current rules are asymmetric: the Long Diamond gate is too restrictive at the open, while the Short research gate is much too permissive. Keep the evidence capture and lifecycle ledger. Do not promote either revised rule to production until it has been evaluated across multiple sessions.", callout),
        Paragraph("The dashboard screenshots show <b>820 Long lifecycle records</b> and <b>176 Short lifecycle records</b>. These are candidate records, including Watch and Delayed states - they are <b>not trades</b>, therefore they cannot be used as a win-rate denominator.", warning),
        table([
            ["Lifecycle measure", "Long", "Short", "Meaning"],
            ["All retained candidates", "820", "176", "Every observed candidate during the session"],
            ["Active at screenshot", "1 (0.12%)", "4 (2.27%)", "Still technically current; not a completed win"],
            ["Watch", "27 (3.29%)", "3 (1.70%)", "Incomplete technical or quality evidence"],
            ["Delayed", "755 (92.07%)", "168 (95.45%)", "Signal was seen but no longer fresh/current"],
            ["Exit review", "37 (4.51%)", "1 (0.57%)", "Opposing evidence or trail review"],
        ], [38*mm, 29*mm, 29*mm, 78*mm]),
        Paragraph("To cap risk tomorrow, operate a maximum of <b>10 simultaneous Entry Ready / Active records</b>, ranked by freshness, family count, required technical groups and liquidity. Delayed or Watch records do not consume a slot.", body),

        Paragraph("What can be measured as a provisional win rate", h),
        Paragraph("The minute-capture replay used a first valid strict call, fixed entry LTP, observed LTP snapshots, and a +1% favourable-move protection marker. It is not an execution backtest: candle highs/lows, spread, slippage, brokerage, circuit limits and stop-fill prices are not yet present.", body),
        table([
            ["Side", "Replay calls", "Positive / flat", "Rate", "Reached +1% MFE", "Interpretation"],
            ["Long", "7", "6", "85.7%", "4", "Very small sample; selective but low recall"],
            ["Short", "103", "51", "49.5%", "13", "Noise level is unacceptable for a Diamond"],
            ["Combined", "110", "57", "51.8%", "17", "Not suitable as a system-level edge estimate"],
        ], [20*mm, 22*mm, 30*mm, 18*mm, 30*mm, 54*mm]),
        Paragraph("The correct answer to “what is the win rate for 820 Long and 176 Short?” is: <b>unknown</b>. Those figures describe opportunity throughput, not realized or simulated exits. The provisional replay rate is 85.7% Long from only 7 samples, and 49.5% Short from 103 samples.", warning),

        Paragraph("Top winner discovery evidence", h),
        table([
            ["Symbol", "EOD %", "First time", "First same-time confluence"],
            ["INDIAGLYCO", "+19.99%", "09:20", "Early Momentum + Swing"],
            ["CHENNPETRO", "+14.70%", "09:20", "Early Momentum + Breakout + Institutional"],
            ["PRADPME", "+14.08%", "09:25", "Breakout + Volume Blast"],
            ["PNGSREVA", "+15.31%", "09:25", "Institutional Buying + Volume Blast"],
            ["NELCAST", "+17.52%", "09:30", "Early Momentum + Breakout"],
            ["MONQ50", "+17.96%", "09:35", "Breakout + Swing"],
            ["KANOHAR", "+15.76%", "09:35", "Breakout + Swing"],
            ["HTEL", "+19.14%", "10:15", "Breakout + Early Momentum"],
        ], [31*mm, 24*mm, 25*mm, 94*mm]),
        Paragraph("Finding: most major upside moves obtained their first useful two-family confluence between 09:20 and 09:35. The present Long gate rejected many because it uses immature all-day volume metrics, requires three families too early, and treats fundamental quality as a hard intraday blocker.", callout),

        Paragraph("Top downside evidence", h),
        table([
            ["Symbol", "EOD %", "First time", "First same-time confluence"],
            ["SUPREMEINF", "-8.47%", "10:05", "Risk-Off + Top Loser"],
            ["CENTEXT-RE", "-8.33%", "09:30", "Risk-Off + Top Loser"],
            ["RAJSREESUG", "-7.37%", "12:30", "Exhaustion + Risk-Off"],
            ["LEXUS", "-12.30%", "-", "Top Loser only - no validated early confluence"],
            ["AVROIND", "-10.51%", "-", "Top Loser only - no validated early confluence"],
            ["CGVAK", "-9.35%", "-", "Exhaustion + Top Loser only at EOD"],
        ], [31*mm, 24*mm, 25*mm, 94*mm]),
        Paragraph("Finding: a single Top Loser label is an outcome alert, not a trade thesis. Exhaustion + Top Loser and Top Loser + Weekly Bear combinations produced too many weak short candidates in the replay.", warning),

        Paragraph("Column capture audit", h),
        Paragraph("<b>Good news:</b> each Chartink dashboard capture stores the entire visible HTML table payload, including every visible header and cell in each of the 12 scanner widgets. The raw evidence database has 530 dashboard captures and 526 alert-page captures for this review, plus captured Axis and Moneycontrol pages.", body),
        table([
            ["Source", "Captures", "What is retained", "Current gap"],
            ["Chartink Dashboard", "530", "Full visible table headers and row cells for all widgets", "Data that is horizontally clipped, paginated, lazy-loaded or absent from DOM cannot be captured"],
            ["Chartink Alerts", "526", "Visible alert-page text, tables and screenshot", "Exact real-time alert moment needs webhook, not minute polling"],
            ["Axis Portfolio", "227", "Visible holdings, LTP, quantity, average, P&L summary", "No broker execution fills or order history"],
            ["Moneycontrol Market / Sector / Filings", "487-520", "Raw page text and screenshot", "Not yet normalized into structured sentiment records"],
        ], [34*mm, 22*mm, 66*mm, 52*mm], small=True),
        Paragraph("Correction implemented: the normalized history now contains <b>182,350 scanner rows</b> from 323 table-bearing captures, covering 12 families and 2,821 visible symbols. Each row retains session time, completed bucket, family, symbol and every available column/value; raw snapshots remain unchanged as the evidence source.", callout),

        Paragraph("Research-only rule changes to test", h),
        table([
            ["Area", "Keep", "Change for research test", "Do not do"],
            ["Long", "2+ family confluence; Structure, Momentum, Flow", "Before 10:15, accept 5m buyer/seller strength OR same-time Volume Blast as participation. Quality becomes Gold/Silver/Mixed tag.", "Do not block a fresh 09:20 signal solely on all-day volume ratio or ROCE"],
            ["Long freshness", "Fixed initial entry and trail", "Entry Ready only within 15 minutes of first two-family alert; promote at third family or +1% continuation.", "Do not re-label a noon rediscovery as an early call"],
            ["Short", "Research-only label", "Test Risk-Off + Top Loser OR Risk-Off + Exhaustion with all bearish columns and no Cover Exit conflict.", "Do not use Top Loser alone, Exhaustion + Top Loser alone, or Weekly Bear + Top Loser alone"],
            ["Capacity", "Lifecycle ledger", "Rank and show only the best 10 active candidates.", "Do not count Watch/Delayed records as trades"],
        ], [23*mm, 35*mm, 75*mm, 41*mm], small=True),

        Paragraph("News and sentiment layer - evidence only", h),
        Paragraph("Market context on 7 Oct was risk-off: reported market coverage cited the RBI's 25 bps repo-rate increase and calibrated-tightening stance, while Moneycontrol reported Nifty down 0.76% and net FII selling of Rs 6,121 crore against DII buying. This belongs as a market-regime tag, not an entry trigger. Corporate filings should be tagged only when dated, symbol-matched and materially relevant; routine compliance filings are neutral.", body),
        Paragraph("Future AI layer memory fields: capture timestamp, source URL, symbol, headline, event type, materiality, polarity (positive/negative/neutral), confidence, and expiry date. AI may summarize and tag news; it must not override deterministic technical gates or manufacture missing facts.", callout),

        Paragraph("RFC decision", h),
        Paragraph("<b>RFC:</b> retain the collector, raw evidence and lifecycle ledger; reject treating opportunity counts as trades and reject the current broad Short rule. Validate the revised, fresh Long model for 10 sessions, then complete an 18-session walk-forward before considering execution automation.", warning),
        PageBreak(),
        Paragraph("V21 RESEARCH RULEBOOK AND TOMORROW'S EOD INSTRUCTION SET", h),
        Paragraph("This rulebook ranks visible evidence; it does not place an order. Every card has a fixed call time, fixed call-LTP range, current LTP, percentage since call, a one-way trailing stop and a retained trail history. All displayed timestamps must be India Standard Time (IST).", callout),
        Paragraph("Live ranking rulebook", h),
        table([
            ["Rank", "Long rule-group", "Short rule-group - research only"],
            ["Grade 1 Diamond", "All four core groups pass: Structure, Momentum, Buyer Flow and Participation; at least 3 independent bullish families.", "All four bearish groups pass; at least 2 families, including Risk-Off plus Top Loser or Exhaustion; no Short Exit / Cover conflict."],
            ["Grade 2", "At least 3 of 4 core groups and at least 2 bullish families.", "At least 3 of 4 bearish groups and at least 2 permitted bearish families."],
            ["Grade 3", "At least 2 of 4 core groups, Structure must pass, and at least 2 bullish families.", "At least 2 of 4 bearish groups, bearish Structure must pass, and at least 2 permitted bearish families."],
            ["Ranking only", "Trend support: price vs EMA20/EMA50/daily Supertrend; daily flow; RSI/ADX/sector relative strength; liquidity; EPS/ROCE/debt quality.", "Bearish trend support, daily seller flow, RSI/ADX/relative weakness and liquidity."],
        ], [29*mm, 72*mm, 73*mm], small=True),
        Paragraph("Core Long groups use Price, daily VWAP, 15m VWAP, 15m Supertrend, 5m Open/Close, 1m Open, 1m buyer and seller orders, 5m buyer/seller ratio and volume ratio. The supplemental rank uses the visible daily trend, volume, delivery, flow, quality and relative-sector columns only when present. Missing data never passes a rule.", body),
        Paragraph("Lifecycle and risk evidence", h),
        table([
            ["Event", "Required behavior"],
            ["Entry Ready", "Freeze Call LTP, entry range from first qualified 5m candle, and call time in IST. Do not overwrite these values."],
            ["Active", "Update live LTP and Since Call percentage. Trail moves only in the favourable direction using the relevant 15m reference."],
            ["Reversal / exit / SL", "Keep the card visible as a gray diamond. Record the final status and every trail-stop change; never silently delete the card."],
            ["Capacity", "Retain all cards for research. Rank by Grade, deterministic score, family count and support evidence. Only the top 10 Entry Ready / Active cards may be considered for manual review."],
        ], [42*mm, 132*mm]),
        Paragraph("Tomorrow EOD instruction", h),
        Paragraph("1. Use SQLite normalized row history, alert history, raw snapshots and portfolio evidence in that order. Confirm capture coverage and gaps first.<br/>2. Report every Grade 1, Grade 2 and Grade 3 call by fixed call time (IST), fixed entry range, final/last LTP, MFE, MAE, highest trail stop reached, result after the first 1% favourable move, and terminal state.<br/>3. A card that reached +1% MFE must be labelled profit-protection reached even if its later trail stop was hit.<br/>4. Compare outcomes by exact scanner-family combination and rule grade. Include sample size with every conclusion.<br/>5. Analyze the top 10 gainers and top 10 losers separately. Use them as outcome labels, never as proof that an early entry was available.<br/>6. List every unavailable column, missing interval, stale source or timestamp mismatch. Do not infer values.<br/>7. News layer: retain only dated, symbol-matched, material headlines with source URL, polarity, confidence and expiry. Market regime is context only, not a technical override.<br/>8. End with Keep, Test, Reject and Required Sample. No production-rule change from fewer than 10 sessions; require 18-session walk-forward evidence before any automated execution discussion.", body),
    ]
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    print(OUT)


if __name__ == "__main__":
    build()
