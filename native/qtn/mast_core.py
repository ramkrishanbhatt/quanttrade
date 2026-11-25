"""MAST_WEEKLY_ONLY_V1 - shared, dependency-free core (2026-10-29).

This file is kept BYTE-IDENTICAL in both QuantTrade applications:
  quanttrade_next/qtn/mast_core.py   and   chrome_capture_test/mast_core.py
(tests assert equal SHA-256). Each app wraps it with its own adapter and its own ledger file.

Attribution. The state definition re-implements the two lines of the "MAST Trend" Pine Script v4 study,
(c) NiftyKishore, Mozilla Public License 2.0 (https://mozilla.org/MPL/2.0/):
    sma = sma(close, 10)
    [superTrend, dir] = supertrend(3, 10)        // factor 3, ATR length 10
    col2 = close < sma ? (close > superTrend ? blue : red) : (close < superTrend ? purple : lime)
That study is an INDICATOR: it plots and colours, it never enters or exits. The explicit strategy below
(fresh completed-week state transition -> next-session paper entry; exit when the completed-week state fails)
is OUR definition, not the author's. The "Supertrend Strategy 10 3" arrows in the reference screenshot are a
different, unverified script and are not reproduced here.

Equality. The indicator colours close == sma as lime/purple and close == superTrend (below sma) as red.
For strategy decisions this module treats any equality as NEUTRAL (strict > / < only). Missing or
insufficiently warmed-up values are UNKNOWN - never a confirmed cross.

Research only. No broker code, no orders. Multi-day SHORT lifecycles are simulations: a cash-delivery
overnight short is not executable without a separately verified borrowing/delivery mechanism.
"""
import hashlib
import json
import math
import sqlite3
from datetime import date, datetime, time, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
except Exception:                                     # pragma: no cover - py<3.9 fallback
    IST = timezone(timedelta(hours=5, minutes=30))

STRATEGY_ID = "MAST_WEEKLY_ONLY_V1"
BULL, BEAR, NEUTRAL, UNKNOWN = "BULL", "BEAR", "NEUTRAL", "UNKNOWN"
SESSION_OPEN, SESSION_CLOSE = time(9, 15), time(15, 30)


# ---------------------------------------------------------------- Pine-compatible indicators

def pine_sma(x, n):
    """ta.sma: mean of the last n values; na until n values exist or if any of them is na."""
    out = [None] * len(x)
    for i in range(n - 1, len(x)):
        w = x[i - n + 1:i + 1]
        if all(v is not None for v in w):
            out[i] = sum(w) / n
    return out


def pine_tr(h, l, c):
    """ta.tr(true): first bar high-low, then max(high-low, |high-close[1]|, |low-close[1]|)."""
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))] \
        if c else []


def pine_rma(x, n):
    """ta.rma: seeded with ta.sma(x, n) on the first bar where it exists, then alpha = 1/n recursion."""
    out = [None] * len(x)
    for i in range(len(x)):
        if out[i - 1] is None if i else True:
            if i >= n - 1:
                out[i] = sum(x[i - n + 1:i + 1]) / n
        else:
            out[i] = (x[i] + (n - 1) * out[i - 1]) / n
    return out


def pine_atr(h, l, c, n):
    return pine_rma(pine_tr(h, l, c), n)


def pine_supertrend(h, l, c, factor=3.0, atr_len=10):
    """Literal port of TradingView's built-in supertrend(factor, atrPeriod) (Pine v4 / ta.supertrend in v5).
    Returns (line, direction, upper, lower). TradingView convention: direction == -1 is UPTREND (line = lower
    band), +1 is DOWNTREND (line = upper band). The first bar with an ATR value is always direction +1 because
    na(atr[1]) holds there, exactly as in Pine; nz() of a missing previous band is 0."""
    a = pine_atr(h, l, c, atr_len)
    N = len(c)
    line, dirn, up, lo = [None] * N, [None] * N, [None] * N, [None] * N
    for i in range(N):
        if a[i] is None:
            continue
        src = (h[i] + l[i]) / 2.0
        u, lw = src + factor * a[i], src - factor * a[i]
        pl = lo[i - 1] if i and lo[i - 1] is not None else 0.0
        pu = up[i - 1] if i and up[i - 1] is not None else 0.0
        cp = c[i - 1] if i else None
        lw = lw if (lw > pl or (cp is not None and cp < pl)) else pl
        u = u if (u < pu or (cp is not None and cp > pu)) else pu
        if not i or a[i - 1] is None:
            d = 1
        elif line[i - 1] == pu:
            d = -1 if c[i] > u else 1
        else:
            d = 1 if c[i] < lw else -1
        lo[i], up[i], dirn[i] = lw, u, d
        line[i] = lw if d == -1 else u
    return line, dirn, up, lo


def mast_colour(c, ma, st):
    """The indicator's own colour expression (equality behaviour of the Pine source, for display only)."""
    if None in (c, ma, st):
        return None
    if c < ma:
        return "blue" if c > st else "red"
    return "purple" if c < st else "lime"


def _finite(*v):
    return all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v)


def mast_state(c, ma, st):
    """Strategy state: strict comparisons; any equality -> NEUTRAL; any missing/non-finite value -> UNKNOWN."""
    if None in (c, ma, st) or not _finite(c, ma, st):
        return UNKNOWN
    if c > ma and c > st:
        return BULL
    if c < ma and c < st:
        return BEAR
    return NEUTRAL


# ---------------------------------------------------------------- weekly bars and states

def iso_monday(d):
    d = d if isinstance(d, date) and not isinstance(d, datetime) else _to_date(d)
    return d - timedelta(days=d.weekday())


def _to_date(v):
    if isinstance(v, datetime):
        return v.astimezone(IST).date() if v.tzinfo else v.date()
    if isinstance(v, date):
        return v
    s = str(v)
    return datetime.fromisoformat(s).astimezone(IST).date() if "T" in s and ("+" in s[10:] or "Z" in s) \
        else date.fromisoformat(s[:10])


def valid_bars(bars):
    """Keep only well-formed bars: finite, positive prices with low <= open, close <= high. Broker pre-listing
    placeholders (MAZDOCK 2017-18 all-zero) and malformed rows are dropped; the removed span then shows up as a
    DATA_GAP in weekly_states()."""
    out = []
    for b in bars:
        o, h, l, c = (b.get(k) for k in ("open", "high", "low", "close"))
        if not _finite(o, h, l, c) or min(o, h, l, c) <= 0:
            continue
        eps = 1e-9 * h
        if l > min(o, c) + eps or h < max(o, c) - eps:
            continue
        out.append(b)
    return out


def completed_weeks(bars, as_of):
    """Drop the forming week. A week is COMPLETE only once as_of is in a later ISO week (conservative: it
    never needs a holiday calendar to know that no session remains, and next-session entry happens in a
    later week anyway). `bars` are dicts with week_start (ISO Monday, date or str), open, high, low, close."""
    cur = iso_monday(_to_date(as_of))
    return [b for b in valid_bars(bars) if iso_monday(_to_date(b["week_start"])) < cur]


def resample_daily_to_weeks(daily):
    """ISO-week resample of daily OHLC dicts (date, open, high, low, close, volume) - used to cross-check the
    broker's own weekly candles. Weeks contain only the sessions that traded (holidays simply absent)."""
    weeks = {}
    for d in sorted(daily, key=lambda x: _to_date(x["date"])):
        weeks.setdefault(iso_monday(_to_date(d["date"])), []).append(d)
    return [{"week_start": k.isoformat(), "open": v[0]["open"], "high": max(x["high"] for x in v),
             "low": min(x["low"] for x in v), "close": v[-1]["close"], "volume": sum(x.get("volume", 0) for x in v),
             "sessions": len(v), "last_session": _to_date(v[-1]["date"]).isoformat()} for k, v in sorted(weeks.items())]


def ca_breaks(bars, q):
    """Indices of bars that start a new price regime: open vs previous close beyond `ca_gap_pct`, or a close-to-close
    move beyond +`ca_week_move_pct` / its reciprocal (unadjusted splits/bonuses/demergers, broker pre-listing
    placeholder prices such as PRIVISCL 0.15 -> 553). History before a break is not comparable with history after."""
    up = 1 + q["ca_week_move_pct"] / 100.0
    out = []
    for i in range(1, len(bars)):
        pc, o, c = bars[i - 1]["close"], bars[i]["open"], bars[i]["close"]
        if abs(o / pc - 1) * 100 > q["ca_gap_pct"] or not (1 / up <= c / pc <= up):
            out.append(i)
    return out


def weekly_states(bars, cfg):
    """Completed weekly bars (ascending) -> one record per bar with close, ma, st, direction, state, reasons.
    The indicator is computed separately on each segment between corporate-action/price-regime breaks
    (ca_breaks), so a break restarts SMA, ATR and Supertrend from scratch. UNKNOWN when: indicator not computable,
    fewer than `warmup_weeks` bars after the segment's first ATR value (seed sensitivity; reason WARMUP or
    WARMUP_AFTER_CA_BREAK), or within `post_gap_unknown_weeks` after a data gap of more than `max_week_gap` weeks."""
    p = cfg["mast"]
    n_ma, atr_len, factor = p["sma_length"], p["atr_length"], p["factor"]
    q = cfg["data_quality"]
    breaks = ca_breaks(bars, q)
    out = []
    for k, (a, z) in enumerate(zip([0] + breaks, breaks + [len(bars)])):
        seg = bars[a:z]
        h = [x["high"] for x in seg]
        l = [x["low"] for x in seg]
        c = [x["close"] for x in seg]
        ma = pine_sma(c, n_ma)
        st, dirn, _, _ = pine_supertrend(h, l, c, factor, atr_len)
        taint_until = -1
        for j, x in enumerate(seg):
            i = a + j
            ws = iso_monday(_to_date(x["week_start"]))
            flags = ["PRICE_BREAK_UNVERIFIED"] if (k and j == 0) else []
            if i and (ws - iso_monday(_to_date(bars[i - 1]["week_start"]))).days > 7 * q["max_week_gap"]:
                taint_until = max(taint_until, j + q["post_gap_unknown_weeks"])
                flags.append("DATA_GAP")
            state = mast_state(c[j], ma[j], st[j])
            reason = None
            if k and j < atr_len - 1 + q["warmup_weeks"]:          # every bar of a post-break warm-up, computable or not
                state, reason = UNKNOWN, "WARMUP_AFTER_CA_BREAK"
            elif state != UNKNOWN and j < atr_len - 1 + q["warmup_weeks"]:
                state, reason = UNKNOWN, ("WARMUP_AFTER_CA_BREAK" if k else "WARMUP")
            elif state != UNKNOWN and j <= taint_until:
                state, reason = UNKNOWN, "DATA_GAP"
            elif state == UNKNOWN:
                reason = "INSUFFICIENT_HISTORY"
            out.append({"week_start": ws.isoformat(), "open": x["open"], "high": h[j], "low": l[j], "close": c[j],
                        "ma": ma[j], "st": st[j], "direction": dirn[j], "state": state, "reason": reason,
                        "colour": mast_colour(c[j], ma[j], st[j]), "flags": flags})
    return out


def fresh_signal(states, i):
    """'long' / 'short' / None / UNKNOWN for completed index i.  Fresh LONG = BULL[t] AND NOT BULL[t-1];
    NOT BULL requires a KNOWN previous state (BEAR or NEUTRAL) - an UNKNOWN previous week is never a cross."""
    if i <= 0:
        return UNKNOWN
    s, p = states[i]["state"], states[i - 1]["state"]
    if s == UNKNOWN:
        return UNKNOWN
    if s in (BULL, BEAR) and p == UNKNOWN:
        return UNKNOWN
    if s == BULL and p != BULL:
        return "long"
    if s == BEAR and p != BEAR:
        return "short"
    return None


# ---------------------------------------------------------------- calendar and costs

def next_session(after, holidays=()):
    """First NSE weekday strictly after `after` that is not a listed holiday."""
    hs = {(_to_date(x)) for x in holidays}
    d = _to_date(after) + timedelta(days=1)
    while d.weekday() >= 5 or d in hs:
        d += timedelta(days=1)
    return d


def week_signal_times(week_start, holidays=()):
    """(bar_close_time, signal_available_time, eligible_session) for completed ISO week `week_start`.
    The bar is final at 15:30 IST of its last weekday; the signal is treated as available at the next ISO
    Monday 00:00 IST (completeness rule above); entry is permitted only in the next trading session."""
    ws = iso_monday(_to_date(week_start))
    friday = ws + timedelta(days=4)
    close_t = datetime.combine(friday, SESSION_CLOSE, IST)
    avail = datetime.combine(ws + timedelta(days=7), time(0, 0), IST)
    return close_t, avail, next_session(ws + timedelta(days=6), holidays)


def delivery_costs(side, qty, entry, exit_, cc):
    """Indicative multi-day (delivery-style) equity costs. ASSUMPTION - rates unverified for 2026.
    For SHORT the same schedule is applied to a simulation that is not executable as cash delivery."""
    buy_val, sell_val = (qty * entry, qty * exit_) if side == "long" else (qty * exit_, qty * entry)
    br = lambda v: min(cc["brokerage_per_order_inr"], v * cc["brokerage_pct_cap"] / 100)
    brokerage = br(buy_val) + br(sell_val)
    stt = (buy_val + sell_val) * cc["stt_each_side_pct"] / 100
    txn = (buy_val + sell_val) * cc["exchange_txn_pct"] / 100
    sebi = (buy_val + sell_val) * cc["sebi_pct"] / 100
    stamp = buy_val * cc["stamp_buy_pct"] / 100
    dp = cc.get("dp_charge_per_sell_inr", 0.0)
    gst = (brokerage + txn + sebi + dp) * cc["gst_pct"] / 100
    total = brokerage + stt + txn + sebi + stamp + dp + gst
    return {"total": round(total, 2), "brokerage": round(brokerage, 2), "stt": round(stt, 2),
            "exchange": round(txn, 2), "sebi": round(sebi, 4), "stamp": round(stamp, 2), "dp": round(dp, 2),
            "gst": round(gst, 2), "status": cc.get("status")}


def config_hash(cfg):
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def sgn(side):
    return 1 if side == "long" else -1


# ---------------------------------------------------------------- ledger / live paper state machine

# Execution-policy identity, stored on every lifecycle. The config hash covers the rule parameters only; behaviour
# changed in code (e.g. the 2026-10-29 forced exit on an unverified price break) is identified by this version.
EXECUTION_POLICY = "mast-exec-2-2026-10-29 (unverified price break -> flagged exit; backfilled weeks; ltt>=first_observed)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS observations(symbol TEXT, week_start TEXT, provisional INT, state TEXT, close REAL,
  ma REAL, st REAL, direction INT, reason TEXT, source TEXT, observed_at TEXT,
  PRIMARY KEY(symbol, week_start, provisional));
CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY, symbol TEXT, side TEXT, week_start TEXT,
  bar_close_time TEXT, available_time TEXT, first_observed TEXT, eligible_session TEXT, state TEXT,
  reason TEXT, decision_time TEXT, position_id TEXT, discovery_json TEXT, UNIQUE(symbol, side, week_start));
CREATE TABLE IF NOT EXISTS positions(id TEXT PRIMARY KEY, symbol TEXT, side TEXT, state TEXT,
  payload_json TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS marks(position_id TEXT, session_date TEXT, ltp REAL, ltt TEXT, post_exit INT,
  PRIMARY KEY(position_id, session_date, post_exit));
CREATE TABLE IF NOT EXISTS events(at TEXT, kind TEXT, symbol TEXT, detail_json TEXT);
"""


class MastWeeklyBook:
    """One paper ledger for one configuration hash. All times are passed in explicitly (testable, replayable);
    nothing here reads the wall clock or the network."""

    def __init__(self, db_path, cfg, source_label, holidays=()):
        self.cfg, self.hash, self.source = cfg, config_hash(cfg), source_label
        self.holidays = list(holidays)
        self.db = sqlite3.connect(str(db_path))
        self.db.executescript(SCHEMA)
        row = self.db.execute("SELECT value FROM meta WHERE key='config_hash'").fetchone()
        if row and row[0] != self.hash:
            raise ValueError("ledger %s belongs to config %s, not %s - use a new ledger file" % (db_path, row[0], self.hash))
        self.db.execute("INSERT OR IGNORE INTO meta VALUES('config_hash', ?)", (self.hash,))
        self.db.execute("INSERT OR IGNORE INTO meta VALUES('strategy', ?)", (cfg["id"],))
        self.db.commit()

    # -- helpers
    def _intraday(self, side):
        """SHORT is a same-session trade (enter first valid quote, square off the same day): an overnight cash
        short is not executable. LONG stays a multi-day weekly hold."""
        return side == "short" and self.cfg["execution"].get("short_mode") == "INTRADAY_SAME_SESSION"

    def _square_off_time(self):
        hh, mm = self.cfg["execution"].get("short_square_off", "15:20").split(":")
        return time(int(hh), int(mm))

    def _costs(self, side):
        return self.cfg["costs_intraday"] if self._intraday(side) and "costs_intraday" in self.cfg else self.cfg["costs"]

    def _event(self, at, kind, symbol, **detail):
        self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (_iso(at), kind, symbol, json.dumps(detail, default=str)))

    def _pos(self, pid):
        r = self.db.execute("SELECT payload_json FROM positions WHERE id=?", (pid,)).fetchone()
        return json.loads(r[0]) if r else None

    def _save(self, p, at):
        self.db.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?,?,?)",
                        (p["id"], p["symbol"], p["side"], p["state"], json.dumps(p, default=str), _iso(at)))

    def positions(self, states=None):
        q = "SELECT payload_json FROM positions" + (" WHERE state IN (%s)" % ",".join("?" * len(states)) if states else "")
        return [json.loads(r[0]) for r in self.db.execute(q, tuple(states or ()))]

    def signals(self, state=None):
        cols = [d[1] for d in self.db.execute("PRAGMA table_info(signals)")]
        q = "SELECT * FROM signals" + (" WHERE state=?" if state else "") + " ORDER BY available_time, symbol, side"
        return [dict(zip(cols, r)) for r in self.db.execute(q, (state,) if state else ())]

    # -- completed-week ingestion
    def _last_ingested_week(self, symbol):
        r = self.db.execute("SELECT max(week_start) FROM observations WHERE symbol=? AND provisional=0", (symbol,)).fetchone()
        return r[0] if r else None

    def ingest_completed(self, symbol, states, observed_at, discovery=None, require_discovery=False):
        """`states`: weekly_states() over COMPLETED bars only. Processes, in order, every completed week not yet
        ingested for this symbol (so a week missed while the runner was down still triggers its exit), and always
        re-evaluates the latest week (idempotent; lets a late Chartink discovery be picked up). On first sight of a
        symbol only the latest week is evaluated - an existing trend at startup is never backdated.
        discovery: {completed_week_start: {side: evidence}} (or legacy {side: evidence} for the latest week)."""
        if not states:
            return
        if discovery and set(discovery) <= {"long", "short"}:
            discovery = {states[-1]["week_start"]: discovery}
        last = self._last_ingested_week(symbol)
        idx = [i for i, x in enumerate(states) if last is not None and x["week_start"] > last]
        if len(states) - 1 not in idx:
            idx.append(len(states) - 1)
        for t in idx:
            self._ingest_week(symbol, states, t, observed_at, (discovery or {}).get(states[t]["week_start"]),
                              require_discovery)
        self.db.commit()

    def _ingest_week(self, symbol, states, t, observed_at, discovery, require_discovery):
        s = states[t]
        ws = s["week_start"]
        seen = self.db.execute("SELECT 1 FROM observations WHERE symbol=? AND week_start=? AND provisional=0",
                               (symbol, ws)).fetchone() is not None
        if not seen:
            self.db.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (symbol, ws, 0, s["state"], s["close"], s["ma"], s["st"], s["direction"], s["reason"],
                             self.source, _iso(observed_at)))
        close_t, avail, session = week_signal_times(ws, self.holidays)
        for p in self.positions(("OPEN",)):
            if p["symbol"] != symbol or ws <= p["signal_week"] or p.get("holding") == "INTRADAY_SAME_SESSION":
                continue
            want = BULL if p["side"] == "long" else BEAR
            exit_avail = max(avail, _as_ist(observed_at))            # never act before the failure was observed
            if s["state"] == UNKNOWN and s["reason"] == "WARMUP_AFTER_CA_BREAK":
                # Unverified price break (split/bonus/demerger OR a genuine collapse - magnitude cannot tell them
                # apart). Policy: do not hold blind; exit at the next valid quote and flag the booked result as
                # unverified so it is reported separately, never mixed into realised totals.
                p.update(state="EXIT_PENDING", exit_signal_week=ws, exit_reason="UNVERIFIED_PRICE_BREAK",
                         exit_available_time=_iso(exit_avail), exit_eligible_from=max(session, exit_avail.date()).isoformat(),
                         exit_week_close=s["close"], price_break_unverified=True)
                self._save(p, observed_at)
                self._event(observed_at, "EXIT_PENDING_PRICE_BREAK", symbol, position=p["id"], week=ws)
            elif s["state"] == UNKNOWN:
                if not seen:
                    self._event(observed_at, "HOLD_STATE_UNKNOWN", symbol, position=p["id"], week=ws, reason=s["reason"])
            elif s["state"] != want:
                p.update(state="EXIT_PENDING", exit_signal_week=ws, exit_reason="MAST_STATE_FAILED:%s" % s["state"],
                         exit_available_time=_iso(exit_avail), exit_eligible_from=max(session, exit_avail.date()).isoformat(),
                         exit_week_close=s["close"], exit_detected_late=exit_avail > avail + timedelta(days=1))
                self._save(p, observed_at)
                self._event(observed_at, "EXIT_PENDING", symbol, position=p["id"], week=ws, state=s["state"])
        sig = fresh_signal(states, t)
        if sig in ("long", "short"):
            sid = "%s|%s|%s|%s|%s" % (self.cfg["id"], self.hash, symbol, sig, ws)
            if self.db.execute("SELECT 1 FROM signals WHERE id=?", (sid,)).fetchone():
                return                                           # repeated observation of the same transition
            obs_date = _to_date(observed_at)
            disc = (discovery or {}).get(sig)
            past = obs_date > session or (obs_date == session and _as_ist(observed_at).time() >= SESSION_CLOSE)
            if disc and disc.get("available_at"):
                avail = max(avail, _as_ist(disc["available_at"]))
            if require_discovery and not disc and not past:
                return                                           # await discovery during the eligible session
            if require_discovery and not disc:
                state, reason = "NOT_DISCOVERED", "confirmed transition but no same-side discovery before its session ended"
            elif past:
                state, reason = "MISSED", "first observed after its only eligible session (%s); not backdated" % session
            elif any(p["symbol"] == symbol and p["side"] == sig for p in self.positions(("OPEN", "EXIT_PENDING"))):
                state, reason = "BLOCKED_DUPLICATE", "same symbol/side lifecycle still open"
            else:
                state, reason = "PENDING", None
            self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (sid, symbol, sig, ws, _iso(close_t), _iso(avail), _iso(observed_at), session.isoformat(),
                             state, reason, None, None, json.dumps(disc, default=str) if disc else None))
            self._event(observed_at, "SIGNAL_" + state, symbol, side=sig, week=ws, eligible_session=session.isoformat())
        elif s["state"] in (BULL, BEAR) and not seen:
            self._event(observed_at, "EXISTING_TREND_OBSERVED", symbol, state=s["state"], week=ws)

    def record_provisional(self, symbol, forming_state, observed_at):
        """Forming-week observation: stored for display, never acted upon."""
        s = forming_state
        self.db.execute("INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (symbol, s["week_start"], 1, s["state"], s["close"], s["ma"], s["st"], s.get("direction"),
                         "PROVISIONAL_FORMING_WEEK", self.source, _iso(observed_at)))
        self.db.commit()

    # -- quotes
    def _quote_ok(self, q, now):
        if not q or q.get("ltp") is None or q["ltp"] <= 0 or q.get("ltt") is None:
            return False, "NO_QUOTE"
        ltt = _as_ist(q["ltt"])
        if not (SESSION_OPEN <= ltt.time() <= SESSION_CLOSE) or ltt.weekday() >= 5:
            return False, "OUTSIDE_SESSION"
        if (_as_ist(now) - ltt).total_seconds() > self.cfg["execution"]["quote_max_age_s"]:
            return False, "STALE_QUOTE"
        if ltt > _as_ist(now) + timedelta(seconds=1):
            return False, "FUTURE_QUOTE"
        return True, None

    def on_quote(self, symbol, q, now, quantity=None, quantity_source=None):
        """Apply one quote: exits first, then the symbol's pending entry, then marks for open positions."""
        ok, why = self._quote_ok(q, now)
        if not ok:
            return why
        ltt, ltp, sess = _as_ist(q["ltt"]), float(q["ltp"]), _as_ist(q["ltt"]).date()
        for p in self.positions(("OPEN",)):
            if p["symbol"] == symbol and p.get("holding") == "INTRADAY_SAME_SESSION" and ltt >= _as_ist(p["square_off_at"]):
                if sess > _to_date(p["square_off_at"]):
                    p["overnight_breach"] = True
                p.update(state="EXIT_PENDING", exit_reason="SAME_SESSION_SQUARE_OFF_%s" % self.cfg["execution"].get("short_square_off", "15:20"),
                         exit_available_time=p["square_off_at"], exit_eligible_from=_to_date(p["square_off_at"]).isoformat())
                self._save(p, now)
        for p in self.positions(("EXIT_PENDING",)):
            if p["symbol"] != symbol or sess < _to_date(p["exit_eligible_from"]) or ltt < _as_ist(p["exit_available_time"]):
                continue
            s = sgn(p["side"])
            if p.get("holding") == "INTRADAY_SAME_SESSION" and sess > _to_date(p["entry_quote_time"]):
                p["overnight_breach"] = True                     # covered on a later session: never silent
            p.update(state="EXITED", exit_price=ltp, exit_quote_time=_iso(ltt), exit_decision_time=_iso(now),
                     exit_delay_s=round((ltt - _as_ist(p["exit_available_time"])).total_seconds(), 1),
                     exit_basis="FIRST VALID FRESH QUOTE AFTER CONFIRMATION - NOT A BROKER FILL")
            p["booked_per_share"] = round(s * (ltp - p["entry_price"]), 6)
            p["booked_pnl"] = round(p["booked_per_share"] * p["quantity"], 2)
            p["booked_pct"] = round(100 * s * (ltp / p["entry_price"] - 1), 4)
            p["costs"] = delivery_costs(p["side"], p["quantity"], p["entry_price"], ltp, self._costs(p["side"]))
            p["booked_pnl_net"] = round(p["booked_pnl"] - p["costs"]["total"], 2)
            p["return_frozen"] = True
            self._save(p, now)
            self._event(now, "EXITED", symbol, position=p["id"], price=ltp, booked_pct=p["booked_pct"])
        for sig in self.signals("PENDING"):
            if sig["symbol"] != symbol:
                continue
            if sess > _to_date(sig["eligible_session"]):
                self._expire(sig, now)
                continue
            if (sess < _to_date(sig["eligible_session"]) or ltt < _as_ist(sig["available_time"])
                    or ltt < _as_ist(sig["first_observed"])):
                continue                                         # never fill on a quote older than the observation
            if self._intraday(sig["side"]) and ltt.time() >= self._square_off_time():
                continue                                         # too late to open a same-session short; expires
            qty = quantity or self.cfg["execution"]["fallback_quantity"]
            pid = "%s|%s|%s|%s|%s" % (self.cfg["id"], self.hash, symbol, sig["side"], sig["week_start"])
            p = {"id": pid, "strategy": self.cfg["id"], "config_hash": self.hash, "execution_policy": EXECUTION_POLICY,
                 "symbol": symbol,
                 "side": sig["side"], "state": "OPEN", "signal_week": sig["week_start"], "signal_id": sig["id"],
                 "weekly_bar_close_time": sig["bar_close_time"], "signal_available_time": sig["available_time"],
                 "first_observed_time": sig["first_observed"], "decision_time": _iso(now), "entry_quote_time": _iso(ltt),
                 "entry_price": ltp, "quantity": qty,
                 "quantity_source": quantity_source or "fallback_%d (captured daily buy avg qty unavailable)" % qty,
                 "entry_basis": "FIRST VALID FRESH QUOTE IN NEXT SESSION - NOT A BROKER FILL", "source": self.source,
                 "simulation_only": sig["side"] == "short", "mfe_pct": 0.0, "mae_pct": 0.0,
                 "discovery": json.loads(sig["discovery_json"]) if sig["discovery_json"] else None,
                 "holding": "INTRADAY_SAME_SESSION" if self._intraday(sig["side"]) else "MULTI_DAY_WEEKLY"}
            if self._intraday(sig["side"]):
                p["square_off_at"] = _iso(datetime.combine(sess, self._square_off_time(), IST))
                p["simulation_only"] = False                     # same-session short: intraday-executable in principle
            self._save(p, now)
            self.db.execute("UPDATE signals SET state='FILLED', decision_time=?, position_id=? WHERE id=?",
                            (_iso(now), pid, sig["id"]))
            self._event(now, "ENTERED", symbol, position=pid, price=ltp, side=sig["side"])
        for p in self.positions():
            if p["symbol"] != symbol:
                continue
            if p["state"] in ("OPEN", "EXIT_PENDING"):
                s = sgn(p["side"])
                r = 100 * s * (ltp / p["entry_price"] - 1)
                p["mfe_pct"], p["mae_pct"] = round(max(p["mfe_pct"], r), 4), round(min(p["mae_pct"], r), 4)
                self._save(p, now)
                self.db.execute("INSERT OR REPLACE INTO marks VALUES(?,?,?,?,0)", (p["id"], sess.isoformat(), ltp, _iso(ltt)))
            elif p["state"] == "EXITED" and ltt > _as_ist(p["exit_quote_time"]):
                p["post_exit_pct"] = round(100 * sgn(p["side"]) * (ltp / p["exit_price"] - 1), 4)   # never alters booked
                self._save(p, now)
                self.db.execute("INSERT OR REPLACE INTO marks VALUES(?,?,?,?,1)", (p["id"], sess.isoformat(), ltp, _iso(ltt)))
        self.db.commit()
        return None

    def _expire(self, sig, now):
        self.db.execute("UPDATE signals SET state='EXPIRED', reason=?, decision_time=? WHERE id=?",
                        ("no valid fresh quote during eligible session %s" % sig["eligible_session"], _iso(now), sig["id"]))
        self._event(now, "SIGNAL_EXPIRED", sig["symbol"], side=sig["side"], week=sig["week_start"])

    def expire_due(self, now):
        """PENDING signals whose only eligible session has ended -> EXPIRED. EXIT_PENDING never expires.
        A same-session short still OPEN after the close (no quote at/after square-off) -> EXIT_PENDING, flagged."""
        n = _as_ist(now)
        for p in self.positions(("OPEN",)):
            if p.get("holding") == "INTRADAY_SAME_SESSION":
                so = _as_ist(p["square_off_at"])
                if n.date() > so.date() or (n.date() == so.date() and n.time() > SESSION_CLOSE):
                    p.update(state="EXIT_PENDING", exit_reason="SQUARE_OFF_QUOTE_MISSING (no valid quote after %s)" % so.time().strftime("%H:%M"),
                             exit_available_time=_iso(so), exit_eligible_from=so.date().isoformat(), overnight_breach=True)
                    self._save(p, now)
                    self._event(now, "SQUARE_OFF_MISSED", p["symbol"], position=p["id"])
        for sig in self.signals("PENDING"):
            es = _to_date(sig["eligible_session"])
            if n.date() > es or (n.date() == es and n.time() > SESSION_CLOSE):
                self._expire(sig, now)
        self.db.commit()

    # -- accounting
    def summary(self, now=None):
        """Realised (frozen) and unrealised P/L kept apart; entry notional counted once per lifecycle;
        daily mark-to-market return per open position relative to the previous session's last mark.
        Valuation coverage: an open position is FRESH only if its last mark's exchange time is within
        `valuation_stale_s` of `now`; otherwise STALE (or MISSING without any mark) and the summary is INCOMPLETE.
        Exits flagged price_break_unverified are reported apart and never added to realised totals."""
        rows = []
        now = _as_ist(now) if now is not None else None
        stale_s = self.cfg["execution"].get("valuation_stale_s", 900)
        for p in self.positions():
            marks = self.db.execute("SELECT session_date, ltp, ltt FROM marks WHERE position_id=? AND post_exit=0 "
                                    "ORDER BY session_date", (p["id"],)).fetchall()
            s = sgn(p["side"])
            last = marks[-1][1] if marks else None
            prev = marks[-2][1] if len(marks) > 1 else p["entry_price"]
            rows.append({"id": p["id"], "symbol": p["symbol"], "side": p["side"], "state": p["state"],
                         "entry_price": p["entry_price"], "quantity": p["quantity"],
                         "entry_notional": round(p["entry_price"] * p["quantity"], 2),
                         "realised_pnl": p.get("booked_pnl") if p["state"] == "EXITED" else None,
                         "realised_pnl_net": p.get("booked_pnl_net") if p["state"] == "EXITED" else None,
                         "booked_pct": p.get("booked_pct"), "post_exit_pct": p.get("post_exit_pct"),
                         "unrealised_pnl": round(s * (last - p["entry_price"]) * p["quantity"], 2)
                         if (p["state"] != "EXITED" and last is not None) else None,
                         "since_entry_pct": round(100 * s * (last / p["entry_price"] - 1), 4)
                         if (p["state"] != "EXITED" and last is not None) else None,
                         "daily_mtm_pct": round(100 * s * (last / prev - 1), 4)
                         if (p["state"] != "EXITED" and last is not None) else None,
                         "simulation_only": p.get("simulation_only"), "ltp": last,
                         "last_mark_session": marks[-1][0] if marks else None,
                         "entry_time": p.get("entry_quote_time"), "exit_price": p.get("exit_price"),
                         "exit_time": p.get("exit_quote_time"), "exit_reason": p.get("exit_reason"),
                         "signal_week": p.get("signal_week"), "quantity_source": p.get("quantity_source"),
                         "mfe_pct": p.get("mfe_pct"), "mae_pct": p.get("mae_pct"), "costs": p.get("costs"),
                         "last_mark_time": marks[-1][2] if marks else None, "holding": p.get("holding"),
                         "overnight_breach": p.get("overnight_breach", False),
                         "price_break_unverified": p.get("price_break_unverified", False),
                         "execution_policy": p.get("execution_policy", "pre-review (unrecorded)")})
            r = rows[-1]
            if r["state"] == "EXITED":
                r["valuation"] = "FROZEN"
            elif not r["last_mark_time"]:
                r["valuation"] = "MISSING"
            elif now is not None and (now - _as_ist(r["last_mark_time"])).total_seconds() <= stale_s:
                r["valuation"] = "FRESH"
            else:
                r["valuation"] = "STALE"
        realised = [r for r in rows if r["realised_pnl"] is not None and not r["price_break_unverified"]]
        unverified = [r for r in rows if r["realised_pnl"] is not None and r["price_break_unverified"]]
        unresolved = [r for r in rows if r["state"] != "EXITED" and r["price_break_unverified"]]
        live = [r for r in rows if r["state"] != "EXITED"]
        fresh = [r for r in live if r["valuation"] == "FRESH"]
        marks_t = [r["last_mark_time"] for r in live if r["last_mark_time"]]
        stale = [r for r in live if r["valuation"] == "STALE"]
        valuation = {"status": "COMPLETE" if len(fresh) == len(live) else "INCOMPLETE",
                     "open_positions": len(live), "fresh": len(fresh), "stale": len(stale),
                     "missing": sum(1 for r in live if r["valuation"] == "MISSING"),
                     "coverage_pct": round(100 * len(fresh) / len(live), 1) if live else None,
                     "latest_mark_time": max(marks_t) if marks_t else None,
                     "oldest_stale_mark_time": min(r["last_mark_time"] for r in stale) if stale else None,
                     "stale_after_s": stale_s, "as_of": _iso(now)}
        verified = [r for r in rows if not r["price_break_unverified"]]
        # Performance basis: numerator and denominator both exclude unverified exits; their entry value and P/L are
        # reported apart, and their presence makes the performance PROVISIONAL (an unresolved loss is never zero).
        perf = {"status": "PROVISIONAL_UNVERIFIED_EXITS" if (unverified or unresolved) else valuation["status"],
                "basis": "verified lifecycles only (unverified price-break exits excluded from numerator AND denominator)",
                "entry_notional_verified": round(sum(r["entry_notional"] for r in verified), 2),
                "entry_notional_unverified_excluded": round(sum(r["entry_notional"] for r in unverified + unresolved), 2),
                "unresolved_exposure": {"positions": len(unresolved),
                                        "entry_notional": round(sum(r["entry_notional"] for r in unresolved), 2),
                                        "unrealised_pnl": round(sum(r["unrealised_pnl"] or 0 for r in unresolved), 2)}}
        return {"strategy": self.cfg["id"], "config_hash": self.hash, "source": self.source, "positions": rows,
                "execution_policy": EXECUTION_POLICY, "valuation": valuation, "performance": perf,
                "realised_unverified_excluded": {"lifecycles": len(unverified),
                                                 "pnl": round(sum(r["realised_pnl"] for r in unverified), 2)},
                "lifecycles": len(rows), "entry_notional_total": round(sum(r["entry_notional"] for r in rows), 2),
                "realised_pnl": round(sum(r["realised_pnl"] for r in realised), 2),
                "realised_pnl_net": round(sum(r["realised_pnl_net"] for r in realised), 2),
                "unrealised_pnl": round(sum(r["unrealised_pnl"] or 0 for r in rows if not r["price_break_unverified"]), 2),
                "signals": {k: v for k, v in self.db.execute("SELECT state, count(*) FROM signals GROUP BY state")}}


def _as_ist(v):
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    return v.astimezone(IST) if v.tzinfo else v.replace(tzinfo=IST)


def _iso(v):
    return _as_ist(v).isoformat() if v is not None else None


# ---------------------------------------------------------------- historical replay (weekly bars only)

def replay_symbol(symbol, bars, cfg):
    """Chronological replay on COMPLETED weekly bars. Information rule: a transition at week t is acted on at
    the OPEN of week t+1's bar (= first session's opening trade; labelled NEXT_SESSION_OPEN_PROXY because no
    historical tick quote exists). An exit confirmed at week k fills at week k+1's open. Positions still open
    at the last bar are reported OPEN (marked at the last close, unrealised); an exit confirmed on the last bar is
    kept as open_at_end with exit_pending=True. Same price-break policy as the live book: a post-break warm-up week
    exits the position (flagged). Trades whose window touches a PRICE_BREAK_UNVERIFIED / DATA_GAP flag are tainted:
    excluded from the headline statistics and reported separately by summarize()."""
    bars = valid_bars(bars)
    states = weekly_states(bars, cfg)
    trades, pos = [], None
    for t in range(len(states)):
        s = states[t]
        if pos and t > pos["signal_idx"]:
            if s["flags"]:
                pos["tainted"] = True
            want = BULL if pos["side"] == "long" else BEAR
            brk = s["state"] == UNKNOWN and s["reason"] == "WARMUP_AFTER_CA_BREAK"
            if brk or (s["state"] != UNKNOWN and s["state"] != want):
                if brk:
                    pos["tainted"] = pos["price_break_exit"] = True
                if t + 1 < len(bars):
                    pos.update(exit_idx=t + 1, exit_week=states[t + 1]["week_start"], exit_price=bars[t + 1]["open"],
                               exit_signal_week=s["week_start"], exit_state=s["state"])
                    if states[t + 1]["flags"]:
                        pos["tainted"] = True
                    trades.append(_close_trade(pos, bars, cfg))
                else:
                    pos.update(exit_pending=True, exit_pending_from_week=s["week_start"])
                    continue                                     # stays as open_at_end (exit pending), not dropped
                pos = None
        sig = fresh_signal(states, t)
        if sig == "short" and cfg["execution"].get("short_mode") == "INTRADAY_SAME_SESSION":
            sig = None                                           # replayed separately on daily bars (same session)
        if pos is None and sig in ("long", "short") and t + 1 < len(bars):
            if trades and trades[-1].get("exit_idx", -1) > t + 1:
                continue
            pos = {"symbol": symbol, "side": sig, "signal_idx": t, "signal_week": s["week_start"],
                   "entry_idx": t + 1, "entry_week": states[t + 1]["week_start"], "entry_price": bars[t + 1]["open"],
                   "signal_close": s["close"], "tainted": bool(states[t + 1]["flags"])}
    if pos:
        last = len(bars) - 1
        pos.update(open_at_end=True, mark_price=bars[last]["close"], mark_week=states[last]["week_start"])
        trades.append(_close_trade(pos, bars, cfg, open_=True))
    return trades


def _close_trade(pos, bars, cfg, open_=False):
    s = sgn(pos["side"])
    end = len(bars) - 1 if open_ else pos["exit_idx"]
    px = pos["mark_price"] if open_ else pos["exit_price"]
    # Excursions stop at the fill: the exit bar's own range happens after the opening fill, so it is excluded.
    hold = bars[pos["entry_idx"]:end + 1] if open_ else bars[pos["entry_idx"]:end]
    highs = [b["high"] for b in hold] + [px]
    lows = [b["low"] for b in hold] + [px]
    best = max(highs) if s == 1 else min(lows)
    worst = min(lows) if s == 1 else max(highs)
    qty = cfg["execution"]["backtest_notional_inr"] / pos["entry_price"]
    gross_pct = 100 * s * (px / pos["entry_price"] - 1)
    costs = delivery_costs(pos["side"], qty, pos["entry_price"], px, cfg["costs"])
    notional = qty * pos["entry_price"]
    t = dict(pos)
    t.update(open_at_end=open_, exit_pending=bool(pos.get("exit_pending")), gross_pct=round(gross_pct, 4),
             net_pct=round(gross_pct - 100 * costs["total"] / notional, 4),
             mfe_pct=round(100 * s * (best / pos["entry_price"] - 1), 4),
             mae_pct=round(100 * s * (worst / pos["entry_price"] - 1), 4),
             hold_weeks=end - pos["entry_idx"],
             entry_gap_pct=round(100 * s * (pos["entry_price"] / pos["signal_close"] - 1), 4),
             cost_pct=round(100 * costs["total"] / notional, 4))
    t["giveback_pct"] = round(t["mfe_pct"] - gross_pct, 4)
    return t


def summarize(trades):
    """Closed, untainted trades only for the headline; open and tainted (break/gap) trades are reported separately,
    because excluding them after the fact is a retrospective selection."""
    closed = [t for t in trades if not t["open_at_end"] and not t["tainted"]]

    def block(ts):
        if not ts:
            return {"trades": 0}
        g = [t["gross_pct"] for t in ts]
        n = [t["net_pct"] for t in ts]
        wins = [x for x in n if x > 0]
        losses = [x for x in n if x <= 0]
        hw = sorted(t["hold_weeks"] for t in ts)
        eq = peak = dd = 0.0
        for t in sorted(ts, key=lambda x: (x["exit_week"], x["symbol"])):
            eq += t["net_pct"]
            peak = max(peak, eq)
            dd = min(dd, eq - peak)
        return {"trades": len(ts), "win_rate_pct": round(100 * len(wins) / len(ts), 2),
                "mean_gross_pct": round(sum(g) / len(g), 4), "mean_net_pct": round(sum(n) / len(n), 4),
                "avg_win_net_pct": round(sum(wins) / len(wins), 4) if wins else None,
                "avg_loss_net_pct": round(sum(losses) / len(losses), 4) if losses else None,
                "expectancy_net_pct": round(sum(n) / len(n), 4),
                "median_net_pct": round(sorted(n)[len(n) // 2], 4),
                "median_hold_weeks": hw[len(hw) // 2], "max_hold_weeks": hw[-1],
                "mean_mfe_pct": round(sum(t["mfe_pct"] for t in ts) / len(ts), 4),
                "mean_giveback_pct": round(sum(t["giveback_pct"] for t in ts) / len(ts), 4),
                "mean_entry_gap_pct": round(sum(t["entry_gap_pct"] for t in ts) / len(ts), 4),
                "max_drawdown_sum_of_trade_pct": round(dd, 2),
                "worst_trade_net_pct": round(min(n), 4), "best_trade_net_pct": round(max(n), 4)}
    by_year = {}
    for t in closed:
        by_year.setdefault(t["entry_week"][:4], []).append(t)
    return {"all": block(closed), "long": block([t for t in closed if t["side"] == "long"]),
            "short": block([t for t in closed if t["side"] == "short"]),
            "by_entry_year": {y: block(v) for y, v in sorted(by_year.items())},
            "open_at_end": sum(t["open_at_end"] for t in trades),
            "open_at_end_exit_pending": sum(1 for t in trades if t["open_at_end"] and t.get("exit_pending")),
            "excluded_tainted": sum(1 for t in trades if t["tainted"] and not t["open_at_end"]),
            "tainted_closed": block([t for t in trades if t["tainted"] and not t["open_at_end"]]),
            "price_break_exits": sum(1 for t in trades if t.get("price_break_exit"))}


# ---------------------------------------------------------------- Chartink evidence (read-only) and the page view

CHARTINK_FAMILY_SIDE = (("SCANNER GROUP A", "long"), ("SCANNER GROUP B", "short"))
SUPPORT_COLUMNS = ("rsi", "adx 14", "delivery %", "daily buy/sell qty ratio", "daily buy avg qty", "ttm pe",
                   "as roce", "market cap", "stock vs sector %", "% change")


def chartink_family_side(family):
    for prefix, side in CHARTINK_FAMILY_SIDE:
        if (family or "").upper().startswith(prefix):
            return side
    return None


def chartink_discoveries(evidence_db, since=None):
    """{(symbol, side, iso_week_of_session): first listing} from Chartink SCANNER GROUP A/B captures (read-only).
    Repeated alerts in the same ISO week are folded into one record (alerts counter, last_triggered)."""
    out = {}
    con = sqlite3.connect("file:%s?mode=ro" % evidence_db, uri=True)
    try:
        q = ("SELECT session, family, triggered, first_captured, declared_count, enumerated_count, symbols_json "
             "FROM captured_alert_rows WHERE family LIKE 'SCANNER GROUP %'" + (" AND session >= ?" if since else "") +
             " ORDER BY triggered, family")
        for session, family, trig, first, declared, enumerated, syms in con.execute(q, (since,) if since else ()):
            side = chartink_family_side(family)
            if not side:
                continue
            wk = iso_monday(_to_date(session)).isoformat()
            for s in json.loads(syms or "[]"):
                key = (s, side, wk)
                if key in out:
                    out[key]["alerts"] += 1
                    out[key]["last_triggered"] = trig
                    continue
                out[key] = {"symbol": s, "side": side, "week_start": wk, "family": family, "session": session,
                            "first_triggered": trig, "first_captured": first, "last_triggered": trig, "alerts": 1,
                            "declared_count": declared, "enumerated_count": enumerated,
                            "list_truncated": (declared or 0) > (enumerated or 0),
                            "role": "DISCOVERY_ONLY_COMPLETED_WEEK_LISTING"}
    finally:
        con.close()
    return out


def chartink_supporting(evidence_db, symbols, since_utc):
    """Latest captured Chartink columns per symbol since `since_utc` - ADD-ON CONTEXT ONLY, never an entry gate."""
    want, out = set(symbols), {}
    if not want:
        return out
    con = sqlite3.connect("file:%s?mode=ro" % evidence_db, uri=True)
    try:
        for at, sym, heads, row in con.execute(
                "SELECT captured_at_utc, symbol, headers_json, row_json FROM dashboard_row_history "
                "WHERE captured_at_utc >= ? ORDER BY captured_at_utc", (since_utc,)):
            if sym not in want:
                continue
            hs = [h.split("\n")[0].strip().lower() for h in json.loads(heads)]
            vals = json.loads(row)
            rec = {"captured_at_utc": at}
            for col in SUPPORT_COLUMNS:
                if col in hs and hs.index(col) < len(vals):
                    rec[col] = vals[hs.index(col)]
            out[sym] = rec
    finally:
        con.close()
    return out


def weeks_in_state(states):
    n, s = 0, states[-1]["state"]
    for x in reversed(states):
        if x["state"] != s:
            break
        n += 1
    return n


def build_view(app, cfg, states_by_sym, meta, now, discoveries=None, supporting=None, book=None, runner=None,
               holidays=(), require_discovery=False):
    """Everything the MAST Weekly page shows, from completed weeks only. Pure: reads nothing itself.
    Entry status per fresh signal: ledger state when the runner recorded it, else computed against `now`."""
    now = _as_ist(now)
    discoveries = discoveries or {}
    supporting = supporting or {}
    led = {}
    if book is not None:
        for s in book.signals():
            led[(s["symbol"], s["side"], s["week_start"])] = s
    completed = max((v[-1]["week_start"] for v in states_by_sym.values() if v), default=None)
    listing_week = (_to_date(completed) + timedelta(days=7)).isoformat() if completed else None
    _, _, session = week_signal_times(completed, holidays) if completed else (None, None, None)
    entries, trends, counts = {"long": [], "short": []}, [], {}
    for sym, st in sorted(states_by_sym.items()):
        if not st:
            continue
        last = st[-1]
        counts[last["state"]] = counts.get(last["state"], 0) + 1
        sig = fresh_signal(st, len(st) - 1)
        base = {"symbol": sym, "close": last["close"], "sma10": last["ma"], "supertrend": last["st"],
                "state": last["state"], "reason": last["reason"], "prev_state": st[-2]["state"] if len(st) > 1 else None,
                "weeks_in_state": weeks_in_state(st), "week_start": last["week_start"],
                "dist_sma_pct": round(100 * (last["close"] / last["ma"] - 1), 2) if last["ma"] else None,
                "dist_st_pct": round(100 * (last["close"] / last["st"] - 1), 2) if last["st"] else None}
        trends.append(base)
        if last["week_start"] != completed or sig not in ("long", "short"):
            continue
        row = dict(base, side=sig, eligible_session=session.isoformat() if session else None,
                   chartink=discoveries.get((sym, sig, listing_week)), support=supporting.get(sym))
        l = led.get((sym, sig, last["week_start"]))
        if l:
            row["entry_status"], row["entry_note"] = l["state"], l["reason"]
        elif session and (now.date() > session or (now.date() == session and now.time() > SESSION_CLOSE)):
            row["entry_status"], row["entry_note"] = "MISSED", "eligible session %s has passed; never backdated" % session
            if require_discovery and not row["chartink"]:
                row["entry_status"], row["entry_note"] = "NOT_DISCOVERED", "not listed by Chartink before %s ended" % session
        elif require_discovery and not row["chartink"]:
            row["entry_status"], row["entry_note"] = "AWAITING_CHARTINK_LISTING", "needs Group %s listing during %s" % (
                "A" if sig == "long" else "B", session)
        elif session and now.date() == session and now.time() >= SESSION_OPEN:
            row["entry_status"], row["entry_note"] = "ENTRY_WINDOW_OPEN", "first valid fresh quote today"
        else:
            row["entry_status"], row["entry_note"] = "AWAITING_SESSION", "enters at first valid quote on %s" % session
        entries[sig].append(row)
    for side in entries:
        entries[side].sort(key=lambda r: r["symbol"])                    # deterministic; no score ranking
    unconfirmed = []
    confirmed = {(r["symbol"], r["side"]) for side in entries for r in entries[side]}
    for (sym, side, wk), d in sorted(discoveries.items()):
        if wk == listing_week and (sym, side) not in confirmed:
            st = states_by_sym.get(sym)
            unconfirmed.append({"symbol": sym, "side": side, "first_captured": d["first_captured"],
                                "alerts": d["alerts"], "list_truncated": d["list_truncated"],
                                "mast_state": st[-1]["state"] if st else "NOT_IN_SHARED_SOURCE",
                                "mast_reason": (st[-1]["reason"] if st else None)})
    return {"app": app, "strategy": cfg["id"], "config_hash": config_hash(cfg), "status": cfg.get("status"),
            "generated_at": now.isoformat(), "runner": runner or "NOT STARTED (view only)",
            "data_as_of": meta.get("as_of"), "source": meta.get("source"), "completed_week": completed,
            "chartink_listing_week": listing_week, "eligible_session": session.isoformat() if session else None,
            "rule": {"long": "Weekly close > SMA(10) and close > Supertrend(10,3); previous completed week not BULL",
                     "short": ("Weekly close < SMA(10) and close < Supertrend(10,3); previous completed week not BEAR -> "
                               "SAME-SESSION short: first valid quote, squared off at %s that day"
                               % cfg["execution"].get("short_square_off", "15:20"))
                     if cfg["execution"].get("short_mode") == "INTRADAY_SAME_SESSION" else
                     "Weekly close < SMA(10) and close < Supertrend(10,3); previous completed week not BEAR (simulation)",
                     "exit": ("LONG: completed week no longer BULL -> next valid quote (multi-day). SHORT: same-session square-off."
                              if cfg["execution"].get("short_mode") == "INTRADAY_SAME_SESSION" else
                              "Completed week no longer BULL (long) / BEAR (short) -> next valid quote"),
                     "entry": "First valid fresh quote (<=%ss) in the next trading session; else EXPIRED" % cfg["execution"]["quote_max_age_s"],
                     "not_used": "No stop, trail, target, VWAP, 15:20, score, veto or confluence filter. "
                                 "Support columns are context only."},
            "counts": counts, "entries": entries, "chartink_unconfirmed": unconfirmed, "trends": trends,
            "ledger": book.summary(now) if book is not None else None}
