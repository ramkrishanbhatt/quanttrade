"""Upstox execution-price bridge for Chartink PAPER ledgers (freeze epoch 2026-10-22; C0/C1/C2 only).

Discovery and technical columns stay Chartink. This module only supplies a fresh, causally eligible PRICE (and the
standing-book share for the C1 book exit) from the local QuantTrade Next feed (http://127.0.0.1:8788/api/quotes),
labelled UPSTOX_BRIDGE. It is a shared price source, not independent data validation. Legacy v20.0/v20.1 never call it.

Eligibility (causal): the Upstox trade time must be STRICTLY AFTER the Chartink capture being evaluated, and the quote must
be at most `max_trade_age_s` old when fetched. Anything else -> None (UNKNOWN); a stale position is never marked fresh.
Book: tbq/tsq are STANDING total bid/ask quantities (not executed flow); used only for the declared >60% opposing exit.
"""
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

URL = "http://127.0.0.1:8788/api/quotes?symbols="
_cache = {"t": 0.0, "key": None, "data": None, "stats": {"calls": 0, "failures": 0, "last_error": None}}


def fetch(symbols, timeout=2.0, ttl=2.0):
    """Batched quotes for up to 200 symbols. Returns {symbol: quote} or {} on failure (never raises)."""
    syms = sorted(set(symbols))[:200]
    if not syms:
        return {}
    key = ",".join(syms)
    if _cache["key"] == key and time.monotonic() - _cache["t"] < ttl:
        return _cache["data"]
    _cache["stats"]["calls"] += 1
    try:
        with urllib.request.urlopen(URL + urllib.parse.quote(key, safe=","), timeout=timeout) as r:
            data = json.loads(r.read()).get("quotes", {})
        data["__fetched_utc"] = datetime.now(timezone.utc).isoformat()
    except Exception as e:  # bridge failure: no price, no new admissions that need it; exits stay pending
        _cache["stats"]["failures"] += 1
        _cache["stats"]["last_error"] = str(e)[:160]
        data = {}
    _cache.update(t=time.monotonic(), key=key, data=data)
    return data


def eligible_price(quote, observed_utc, fetched_utc, max_trade_age_s=60.0, session=None):
    """(price, provenance) if the Upstox trade happened strictly after the Chartink capture `observed_utc` and is fresh
    at fetch time; else (None, reason). `session` (BRIDGE-CHRONO-V1: a session_phase.PhaseSource; None = legacy)
    additionally requires the trade's dated, instrument-aware phase (repository qtn/session.py schedule + dated
    eligibility snapshot) to be CONTINUOUS on the capture's session date, and treats an unparseable trade time as
    UNKNOWN instead of raising. The accepted provenance records the phase and its source identities."""
    if not quote or quote.get("status") != "OK" or quote.get("ltp") is None or not quote.get("ltt"):
        return None, "UNKNOWN (" + (quote or {}).get("status", "NO QUOTE") + ")"
    if session is not None:
        try:
            datetime.fromisoformat(quote["ltt"])
        except (TypeError, ValueError):
            return None, "UNKNOWN (TRADE TIME UNPARSEABLE)"
    ltt = datetime.fromisoformat(quote["ltt"])
    obs = datetime.fromisoformat(observed_utc)
    phase = None
    if session is not None:
        import session_phase
        if isinstance(session, dict):          # a policy dict selects the default (repository) phase source
            session = session_phase.source()
        ph, ident = session.phase(quote.get("instrument_key"), ltt)
        if ph is None:
            return None, "PHASE SOURCE UNAVAILABLE (" + str(ident.get("error")) + ")"
        ok, _ph, _id, why = session_phase.evaluate(ph, ident, ltt, observed_utc)
        if not ok:
            return None, why + " trade " + quote["ltt"]
        phase = {"phase": ph, "phase_identity": ident}
    fetched = datetime.fromisoformat(fetched_utc)
    if not ltt > obs:
        return None, "NOT AFTER CAPTURE"
    age = (fetched - ltt).total_seconds()
    if age > max_trade_age_s or age < -1.0:
        return None, "STALE OR FUTURE TRADE (age %.1fs)" % age
    prov = {"source": "UPSTOX_BRIDGE", "ltp": quote["ltp"], "ltt": quote["ltt"],
            "recv": quote.get("recv"), "fetched_utc": fetched_utc, "instrument_key": quote.get("instrument_key")}
    if phase:
        prov.update(phase)
    return float(quote["ltp"]), prov


def book_signal(quote, side, fetched_utc, entry_time_utc, threshold=0.60, max_book_age_s=5.0):
    """(opposing_share, record) if a fresh standing-book observation shows opposing share STRICTLY above threshold
    (long: tsq/(tbq+tsq); short: tbq/(tbq+tsq)); else (share_or_None, None). Invalid/stale/pre-entry -> no signal."""
    if not quote or quote.get("status") != "OK" or not quote.get("recv"):
        return None, None
    try:
        tbq, tsq = float(quote.get("tbq")), float(quote.get("tsq"))
    except (TypeError, ValueError):
        return None, None
    if not (tbq >= 0 and tsq >= 0 and tbq + tsq > 0):
        return None, None
    recv = datetime.fromisoformat(quote["recv"])
    if recv <= datetime.fromisoformat(entry_time_utc):
        return None, None
    if (datetime.fromisoformat(fetched_utc) - recv).total_seconds() > max_book_age_s:
        return None, None
    share = (tsq if side == "long" else tbq) / (tbq + tsq)
    if not share > threshold:
        return share, None
    return share, {"family": "BOOK REVERSAL >%d%% (Upstox standing %s share %.1f%%)" % (int(threshold * 100), "ask" if side == "long" else "bid", 100 * share),
                   "triggered": recv.astimezone(timezone.utc).isoformat(), "first_captured": recv.astimezone(timezone.utc).isoformat(),
                   "processed_at": fetched_utc, "source": "UPSTOX_BRIDGE", "tbq": tbq, "tsq": tsq,
                   "meaning": "standing displayed book quantity, not executed flow"}


def trend_trail(stop, q, vwap, atr, sign, observed_ist_hhmm, policy):
    """C1 monotonic trail: before from_ist the parent multiple (zone+stop); from then 1.0 x 15m ATR around captured
    15m VWAP. Compared at 4 dp; unknown inputs never move the stop; long never falls, short never rises."""
    tt = policy["trend_trail"]
    if vwap is None or atr is None or atr <= 0:
        return stop
    mult = tt["atr_multiple"] if observed_ist_hhmm >= tt["from_ist"] else policy["zone_atr_multiple"] + policy["stop_atr_multiple"]
    proposed = round(vwap - sign * atr * mult, 4)
    if proposed <= 0 or sign * (q - proposed) <= 0:
        return stop
    return proposed if sign * (proposed - round(stop, 4)) > 0 else stop


REGIME_URL = "http://127.0.0.1:8788/api/regime"
_regime_cache = {"t": 0.0, "data": None}


def regime(timeout=2.0, ttl=30.0):
    """Upstox as-of market direction (NIFTY 50 % vs previous close + share of core NIFTY 500 stocks up). {} on failure."""
    if _regime_cache["data"] is not None and time.monotonic() - _regime_cache["t"] < ttl:
        return _regime_cache["data"]
    try:
        with urllib.request.urlopen(REGIME_URL, timeout=timeout) as r:
            data = json.loads(r.read())
    except Exception:
        data = {}
    _regime_cache.update(t=time.monotonic(), data=data)
    return data


def regime_block(reg, gate, side, observed_utc, max_skew_s=120.0):
    """C4 market tilt (ALIGN). None = allowed; otherwise the blocker name. New entries only (exits never blocked).
    The regime must be as of (within max_skew_s of) the capture being evaluated; stale, missing or thin -> UNKNOWN (blocked)."""
    try:
        skew = abs((datetime.fromisoformat(reg["as_of"]) - datetime.fromisoformat(observed_utc)).total_seconds())
    except Exception:
        return "REGIME_UNKNOWN"
    ip, adv, n = reg.get("index_pct"), reg.get("adv_share"), reg.get("n") or 0
    if skew > max_skew_s or ip is None or adv is None or n < gate["min_quotes"]:
        return "REGIME_UNKNOWN"
    if side == "long" and not (ip > 0 and adv >= gate["long_align_min_adv_share"]):
        return "REGIME_NOT_ALIGNED_LONG"
    if side == "short" and not (ip < 0 and adv <= gate["short_align_max_adv_share"]):
        return "REGIME_NOT_ALIGNED_SHORT"
    return None
