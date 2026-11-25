"""Configurable snapshot research hypotheses; scores are not probabilities."""
import math
import re
from datetime import datetime
from zoneinfo import ZoneInfo

def number(value):
    try:
        result = float(str(value).replace(',', ''))
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None

def session_valid(observed, bucket, now=None):
    zone = ZoneInfo('Asia/Kolkata')
    capture = datetime.fromisoformat(observed).astimezone(zone)
    now = (now or datetime.now(zone)).astimezone(zone)
    if capture.date() != now.date() or not 0 <= (now-capture).total_seconds() <= 180:
        return False
    if not (9*60+20 <= capture.hour*60+capture.minute <= 15*60+30):
        return False
    match = re.search(r'(\d+)(?:st|nd|rd|th)\s+(\w+),\s*(\d+):(\d+)(am|pm)', bucket, re.I)
    if not match:
        return False
    day, month, hour, minute, period = match.groups()
    if int(day) != capture.day or month.lower() != capture.strftime('%b').lower():
        return False
    source = capture.replace(hour=int(hour)%12+(12 if period.lower()=='pm' else 0), minute=int(minute), second=0, microsecond=0)
    return 0 <= (capture-source).total_seconds() <= 360

def classify(row, side, config):
    get = lambda key: number(row.get(key))
    price, vwap, ratio = get('ltp'), get('15m vwap'), get('5m buy/sell qty ratio')
    stop = vwap if side == 'long' else get('prev 15m high')
    if any(x is None for x in (price, vwap, ratio, stop)) or price <= 0 or vwap <= 0:
        return None, 'Required price/stop/executed-flow data missing'
    if config.get('require_executed_quantities'):
        buy, sell = get('5m buy qty'), get('5m sell qty')
        if buy is None or sell is None or buy < 0 or sell <= 0:
            return None, 'Executed quantities missing or invalid denominator'
        if (side == 'long' and buy <= sell) or (side == 'short' and sell <= buy):
            return None, 'Executed quantities contradict direction'
    risk = (price-stop)/price*100 if side=='long' else (stop-price)/price*100
    extension = abs(price/vwap-1)*100
    if not 0 < risk <= config['maximum_stop_distance_pct']:
        return None, 'Invalid or excessive stop distance'
    if extension > config['maximum_vwap_extension_pct']:
        return None, 'Extended from 15m VWAP'
    if (side=='long' and ratio < config['minimum_executed_ratio']) or (side=='short' and ratio > config['maximum_executed_ratio']):
        return None, 'Executed participation does not confirm direction'
    anchor = get('prev 15m high' if side=='long' else 'prev 15m low')
    breakout = anchor is not None and (price>anchor if side=='long' else price<anchor)
    ema = get('15m ema')
    continuation = ema is not None and (price>ema if side=='long' else price<ema)
    if not (breakout or continuation):
        return None, 'Neither breakout/breakdown nor continuation confirmed'
    label = ('Breakout' if side=='long' else 'Breakdown') if breakout else 'Trend continuation'
    eps, roce, debt = get('ttm eps'), get('as roce'), get('as debt/equity')
    quality = all(x is not None for x in (eps,roce,debt)) and eps>0 and roce>=15 and 0<=debt<=1
    return dict(strategy_id=('L-' if side=='long' else 'S-')+('BREAK' if breakout else 'TREND'),
                strategy_name=label, research_tier='Quality supported' if quality and side=='long' else 'Technical confirmed',
                risk_reference_pct=round(risk,3), extension_pct=round(extension,3),
                evidence_note='Snapshot hypothesis; bar completion unverified; probability uncalibrated'), None
