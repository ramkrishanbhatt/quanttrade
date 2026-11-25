"""Indicators on oldest-first float lists. Each returns a list aligned to input (None where undefined).

Conventions (documented in SCANNER_COLUMN_PARITY.md; Chartink's exact internals are not published):
  SMA      simple mean of last n
  EMA      seeded with SMA(n) at index n-1, alpha = 2/(n+1)
  RSI      Wilder smoothing (seed = mean of first n gains/losses)
  ATR      Wilder smoothing of true range (seed = mean of first n TR)
  ADX      Wilder DMI/ADX
  MACD     EMA12 - EMA26, signal EMA9 of MACD
  Supertrend(n, m)  ATR(n) Wilder, basic bands (H+L)/2 +- m*ATR, standard final-band carry rules
  AccDist  cumulative sum of ((C-L)-(H-C))/(H-L) * V  (H==L contributes 0)
  VWAP     sum(typical*V)/sum(V) from session open, typical=(H+L+C)/3 (bar approximation; Upstox `atp` is the
           exchange daily average price and is preferred for daily VWAP when present)
"""
from __future__ import annotations


def sma(xs, n):
    out = [None] * len(xs)
    s = 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(xs, n):
    out = [None] * len(xs)
    if len(xs) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(xs[:n]) / n
    out[n - 1] = e
    for i in range(n, len(xs)):
        e = xs[i] * k + e * (1 - k)
        out[i] = e
    return out


def _wilder(xs, n):
    out = [None] * len(xs)
    if len(xs) < n:
        return out
    v = sum(xs[:n]) / n
    out[n - 1] = v
    for i in range(n, len(xs)):
        v = (v * (n - 1) + xs[i]) / n
        out[i] = v
    return out


def rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = _wilder(gains, n), _wilder(losses, n)
    for i in range(len(gains)):
        if ag[i] is None:
            continue
        out[i + 1] = 100.0 if al[i] == 0 else 100.0 - 100.0 / (1.0 + ag[i] / al[i])
    return out


def true_range(h, l, c):
    tr = []
    for i in range(len(c)):
        if i == 0:
            tr.append(h[i] - l[i])
        else:
            tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    return tr


def atr(h, l, c, n=14):
    return _wilder(true_range(h, l, c), n)


def supertrend(h, l, c, n=10, m=3.0):
    """Returns (line, direction) lists; direction +1 bullish (close above line), -1 bearish."""
    a = atr(h, l, c, n)
    line = [None] * len(c)
    dirn = [None] * len(c)
    fu = fl = None
    for i in range(len(c)):
        if a[i] is None:
            continue
        mid = (h[i] + l[i]) / 2.0
        bu, bl = mid + m * a[i], mid - m * a[i]
        if fu is None:
            fu, fl = bu, bl
            d = 1 if c[i] > fu else -1
        else:
            fu = bu if (bu < fu or c[i - 1] > fu) else fu
            fl = bl if (bl > fl or c[i - 1] < fl) else fl
            prev = dirn[i - 1] or 1
            if prev == -1 and c[i] > fu:
                d = 1
            elif prev == 1 and c[i] < fl:
                d = -1
            else:
                d = prev
        dirn[i] = d
        line[i] = fl if d == 1 else fu
    return line, dirn


def adx(h, l, c, n=14):
    ln = len(c)
    out = [None] * ln
    if ln < 2 * n + 1:
        return out
    pdm, ndm = [0.0], [0.0]
    for i in range(1, ln):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(up if (up > dn and up > 0) else 0.0)
        ndm.append(dn if (dn > up and dn > 0) else 0.0)
    tr = true_range(h, l, c)
    s_tr, s_p, s_n = _wilder(tr[1:], n), _wilder(pdm[1:], n), _wilder(ndm[1:], n)
    dx = []
    for i in range(len(s_tr)):
        if s_tr[i] is None or s_tr[i] == 0:
            dx.append(None)
            continue
        pdi, ndi = 100 * s_p[i] / s_tr[i], 100 * s_n[i] / s_tr[i]
        dx.append(0.0 if pdi + ndi == 0 else 100 * abs(pdi - ndi) / (pdi + ndi))
    valid = [(i, x) for i, x in enumerate(dx) if x is not None]
    if len(valid) < n:
        return out
    start = valid[0][0]
    a = _wilder([x for _, x in valid], n)
    for j, v in enumerate(a):
        if v is not None:
            out[start + j + 1] = v
    return out


def macd(closes, fast=12, slow=26, sig=9):
    ef, es = ema(closes, fast), ema(closes, slow)
    line = [None if (a is None or b is None) else a - b for a, b in zip(ef, es)]
    vals = [x for x in line if x is not None]
    s = ema(vals, sig)
    signal = [None] * len(line)
    off = len(line) - len(vals)
    for i, v in enumerate(s):
        signal[off + i] = v
    return line, signal


def accdist(h, l, c, v):
    out, s = [], 0.0
    for i in range(len(c)):
        rng = h[i] - l[i]
        mfm = 0.0 if rng == 0 else ((c[i] - l[i]) - (h[i] - c[i])) / rng
        s += mfm * v[i]
        out.append(s)
    return out


def session_vwap(h, l, c, v):
    out, pv, vv = [], 0.0, 0.0
    for i in range(len(c)):
        tp = (h[i] + l[i] + c[i]) / 3.0
        pv += tp * v[i]
        vv += v[i]
        out.append(pv / vv if vv else None)
    return out


def last(xs, back=0):
    """Value `back` bars before the latest (0 = latest). None if unavailable."""
    i = len(xs) - 1 - back
    return xs[i] if 0 <= i < len(xs) else None
