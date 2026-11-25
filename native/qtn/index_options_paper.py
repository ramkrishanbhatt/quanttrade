"""INDEX_OPTIONS_PAPER_V1: PAPER-ONLY index options arm. OFF by default (QTN_INDEX_OPTIONS_PAPER=OFF).

Design: docs/research/2026-11-26/INDEX_OPTIONS_PAPER_V1.md. Summary:
* Underlyings NIFTY / BANKNIFTY (default), FINNIFTY / MIDCPNIFTY (supported, owner switch). NIFTY 500 has no F&O.
* Contracts discovered from the Upstox instruments master already downloaded by the app (no hard-coded keys).
* Long index signal -> BUY ATM (or 1-OTM) CE; short -> BUY PE. Never sells to open. Nearest listed expiry; on an
  expiry's own day it rolls to the next one. Quantity = lots x master lot size.
* Exits: 5m signal against the side, a premium stop (fresh LTP 30 % below entry), or the 15:15 square-off.
* Premium P/L with qtn.option_fees (NOT qtn.fees). Fills at bid/ask from a read-only market quote, else LTP +/- a
  fallback slippage (basis stored per leg). Square-off 15:15; a position without a fresh quote by 15:20 closes at the
  last known price flagged LAST_KNOWN_STALE.
* Signal: index 5m + 15m EMA(9/21) trend on COMPLETED Upstox candles (qtn.indicators.ema, read-only).
* Own ledger data/index_options/index_options_paper.sqlite3. Closed rows are never updated.

Only read-only market-data GETs are used. When the flag is OFF, attach() returns before touching anything: no feed
keys, no REST call, no file or directory.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import threading
import uuid
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from . import option_fees
from .indicators import ema
from .timeutil import IST, last_completed_bucket_end, now_ist

log = logging.getLogger("qtn.index_options")

IDENTITY = "INDEX_OPTIONS_PAPER_V1"
FLAG_VALUES = ("OFF", IDENTITY)
SUPPORTED = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY")
NO_FNO = {"NIFTY500": "NIFTY 500 has no F&O contract on NSE (no index futures or options); it cannot be an "
                      "options underlying"}
DEFAULT_UNDERLYINGS = "NIFTY,BANKNIFTY"

POLICY = {
    "version": IDENTITY,
    "side_rule": "BUY CE on LONG, BUY PE on SHORT; never sell to open",
    "moneyness": "ATM",                  # ATM | OTM1
    "roll_on_expiry_day": True,
    "entry_start": "09:30",
    "entry_end": "14:30",
    "square_off": "15:15",
    "hard_close": "15:20",
    "quote_max_age_s": 30,
    "spot_max_age_s": 120,
    "lots_per_trade": 1,
    "max_lots_per_trade": 1,
    "max_open": 2,
    "max_open_per_underlying": 1,
    "max_entries_per_day": 6,
    "max_spread_pct": 5.0,
    "fallback_slippage_pct": 1.0,
    # Owner-delegated default (26 Nov 2026): close a bought option when its fresh premium is 30 % below entry.
    "premium_stop_pct": 30.0,
    "max_option_keys": 40,
    "signal": {"timeframes": [5, 15], "fast": 9, "slow": 21, "history_days": 7,
               "entry": "5m and 15m both UP -> LONG, both DOWN -> SHORT",
               "exit": "5m component no longer agrees with the position side"},
    "fee_tariff": option_fees.TARIFF_ID,
    "step_s": 5,
}


def policy_hash(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()[:16]


def _hm(s):
    h, m = map(int, s.split(":"))
    return dtime(h, m)


# ---------------------------------------------------------------- discovery
def parse_underlyings(text):
    out = []
    for raw in (text or "").split(","):
        u = raw.strip().upper()
        if not u:
            continue
        if u.replace(" ", "") in NO_FNO:
            raise ValueError(NO_FNO[u.replace(" ", "")])
        if u not in SUPPORTED:
            raise ValueError("%s is not a supported index options underlying (use %s)" % (u, ", ".join(SUPPORTED)))
        if u not in out:
            out.append(u)
    if not out:
        raise ValueError("no index options underlying configured")
    return tuple(out)


def _expiry(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return datetime.fromtimestamp(v / 1000.0, IST).date()
    if isinstance(v, str) and len(v) >= 10:
        return date.fromisoformat(v[:10])
    raise ValueError("bad expiry %r" % (v,))


def load_contracts(rows, underlyings, today, max_expiries=2):
    """Index option contracts of the enabled underlyings from the instruments master. Inconsistent data disables an
    underlying for the day with a reason; nothing is guessed."""
    by_u = {u: [] for u in underlyings}
    for r in rows:
        if r.get("segment") != "NSE_FO" or r.get("instrument_type") not in ("CE", "PE"):
            continue
        u = r.get("underlying_symbol")
        if u not in by_u:
            continue
        try:
            e = _expiry(r.get("expiry"))
            c = {"key": r["instrument_key"], "symbol": r.get("trading_symbol"), "underlying": u,
                 "underlying_key": r.get("underlying_key"), "expiry": e, "strike": float(r["strike_price"]),
                 "type": r["instrument_type"], "lot_size": int(r["lot_size"]),
                 "tick": float(r.get("tick_size") or 5.0) / 100.0}     # master tick_size is in paise
        except (KeyError, TypeError, ValueError):
            continue
        if e >= today:
            by_u[u].append(c)
    contracts, disabled, index_keys = {}, {}, {}
    for u, cs in by_u.items():
        if not cs:
            disabled[u] = "no live index option contracts for %s in the instruments master" % u
            continue
        exps = sorted({c["expiry"] for c in cs})
        keep = set(exps[:max_expiries + (1 if exps[0] == today else 0)])
        cs = [c for c in cs if c["expiry"] in keep]
        bad = [e for e in sorted(keep) if len({c["lot_size"] for c in cs if c["expiry"] == e}) != 1]
        ukeys = {c["underlying_key"] for c in cs}
        if bad:
            disabled[u] = "lot size differs within expiry %s in the instruments master" % bad[0].isoformat()
            continue
        if len(ukeys) != 1 or not next(iter(ukeys)):
            disabled[u] = "underlying instrument key missing or ambiguous in the instruments master"
            continue
        contracts[u] = cs
        index_keys[u] = next(iter(ukeys))
    return {"underlyings": tuple(underlyings), "contracts": contracts, "disabled": disabled, "index_keys": index_keys}


def choose_expiry(expiries, today, roll_on_expiry_day=True):
    live = sorted(e for e in set(expiries) if e > today or (e == today and not roll_on_expiry_day))
    return live[0] if live else None


def select_contract(contracts, side, spot, today, policy):
    if spot is None or not contracts:
        return None
    e = choose_expiry([c["expiry"] for c in contracts], today, policy.get("roll_on_expiry_day", True))
    if e is None:
        return None
    typ = "CE" if side == "LONG" else "PE"
    pool = sorted((c for c in contracts if c["expiry"] == e and c["type"] == typ), key=lambda c: c["strike"])
    if not pool:
        return None
    atm = min(range(len(pool)), key=lambda i: (abs(pool[i]["strike"] - spot), pool[i]["strike"]))
    if policy.get("moneyness") == "OTM1":
        atm += 1 if typ == "CE" else -1
        if not 0 <= atm < len(pool):
            return None
    return pool[atm]


def lot_quantity(contract, lots, policy=POLICY):
    if isinstance(lots, bool) or not isinstance(lots, int) or not 1 <= lots <= policy["max_lots_per_trade"]:
        raise ValueError("lots must be a whole number in [1, %d]" % policy["max_lots_per_trade"])
    return lots * contract["lot_size"]


# ---------------------------------------------------------------- prices
def _tick_round(p, tick, up):
    n = round(p / tick, 6)
    n = math.ceil(n) if up else math.floor(n)
    return round(n * tick, 2)


def fill_price(order_side, ltp, bid, ask, tick, policy):
    """BUY at the best ask, SELL at the best bid when the book is sane; else LTP -/+ fallback slippage (to tick,
    rounded against us)."""
    if bid and ask and bid > 0 and ask > 0 and ask >= bid:
        mid = (bid + ask) / 2
        if (ask - bid) / mid * 100 <= policy["max_spread_pct"]:
            return (ask if order_side == "BUY" else bid), "BID_ASK"
    s = policy["fallback_slippage_pct"] / 100
    if order_side == "BUY":
        return _tick_round(ltp * (1 + s), tick, True), "LTP_PLUS_SLIPPAGE"
    return _tick_round(ltp * (1 - s), tick, False), "LTP_PLUS_SLIPPAGE"


def _ms_time(v):
    try:
        return datetime.fromtimestamp(int(v) / 1000.0, IST) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def parse_market_quote(row):
    """Upstox full market quote row -> {ltp, bid, ask, ltt}. Zero-quantity levels are not a price."""
    row = row or {}
    depth = row.get("depth") or {}

    def best(levels):
        for lv in levels or []:
            if (lv.get("quantity") or 0) > 0 and (lv.get("price") or 0) > 0:
                return float(lv["price"])
        return None
    return {"ltp": row.get("last_price"), "bid": best(depth.get("buy")), "ask": best(depth.get("sell")),
            "ltt": _ms_time(row.get("last_trade_time"))}


# ---------------------------------------------------------------- signal
def trend(closes, fast=9, slow=21):
    if len(closes) < slow + 1:
        return None
    f, s = ema(closes, fast)[-1], ema(closes, slow)[-1]
    c = closes[-1]
    if c > s and f > s:
        return "UP"
    if c < s and f < s:
        return "DOWN"
    return "FLAT"


def combined(tf5, tf15):
    if tf5 == tf15 == "UP":
        return "LONG"
    if tf5 == tf15 == "DOWN":
        return "SHORT"
    return "FLAT"


def _bars(rows, minutes, now):
    out = {}
    for r in rows or []:
        try:
            st = datetime.fromisoformat(str(r[0]))
            c = float(r[4])
        except (TypeError, ValueError, IndexError):
            continue
        if st.tzinfo is None or c <= 0:
            continue
        if st + timedelta(minutes=minutes) <= now:
            out[st] = c
    return out


def completed_closes(rows, minutes, now):
    b = _bars(rows, minutes, now)
    return [b[k] for k in sorted(b)]


# ---------------------------------------------------------------- ledger
SCHEMA = """
create table if not exists positions(
  id text primary key, identity text, policy_hash text, session text, underlying text, side text,
  option_type text, instrument_key text, trading_symbol text, expiry text, strike real, lot_size integer,
  lots integer, quantity integer, entry_time text, entry_price real, entry_basis text, entry_ltp real,
  entry_bid real, entry_ask real, signal_detail text, exit_time text, exit_price real, exit_basis text,
  exit_reason text, gross real, fees real, fees_json text, net real, state text);
create table if not exists events(ts text, session text, kind text, underlying text, detail text);
"""


class OptionsLedger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.con = sqlite3.connect(str(self.path), check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        self.con.commit()

    def close_db(self):
        with self.lock:
            self.con.close()

    def _rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args)]

    def positions(self, session=None):
        if session is None:
            return self._rows("select * from positions order by entry_time")
        return self._rows("select * from positions where session=? order by entry_time", (str(session),))

    def open_positions(self, session):
        return self._rows("select * from positions where session=? and state='OPEN' order by entry_time",
                          (str(session),))

    def insert(self, row):
        cols = ",".join(row)
        with self.lock:
            self.con.execute("insert into positions(%s) values(%s)" % (cols, ",".join("?" * len(row))),
                             tuple(row.values()))
            self.con.commit()

    def close(self, pid, at, price, basis, reason, gross, fees, net, fees_json=None):
        """Writes the exit once. A row that is not OPEN is never changed."""
        with self.lock:
            cur = self.con.execute(
                "update positions set exit_time=?, exit_price=?, exit_basis=?, exit_reason=?, gross=?, fees=?, "
                "fees_json=?, net=?, state='CLOSED' where id=? and state='OPEN'",
                (at.isoformat(), price, basis, reason, gross, fees, fees_json, net, pid))
            self.con.commit()
            return cur.rowcount == 1

    def mark_unresolved(self, session):
        """Positions still OPEN from an earlier session (app down at square-off): flagged, never priced."""
        with self.lock:
            self.con.execute("update positions set state='UNRESOLVED_PRIOR_SESSION' where state='OPEN' and session<?",
                             (str(session),))
            self.con.commit()

    def event(self, at, session, kind, underlying, detail):
        with self.lock:
            self.con.execute("insert into events values(?,?,?,?,?)",
                             (at.isoformat() if at else None, str(session), kind, underlying, str(detail)[:300]))
            self.con.commit()


# ---------------------------------------------------------------- arm
class IndexOptionsArm:
    def __init__(self, info, ledger_path, client, session, subscribe=None, policy=None):
        self.policy = dict(policy or POLICY)
        self.hash = policy_hash(self.policy)
        self.info = info
        self.client = client
        self.session = session
        self.subscribe = subscribe
        self.ledger = OptionsLedger(ledger_path)
        self.ledger.mark_unresolved(session)
        self.lock = threading.RLock()
        self.underlyings = [u for u in info["underlyings"] if u in info["contracts"]]
        self.index_keys = dict(info["index_keys"])
        self._u_by_index = {v: k for k, v in self.index_keys.items()}
        self.index_ticks = {}          # underlying -> (ltp, ltt)
        self.seed = {}                 # underlying -> REST ltp at start (spot fallback)
        self.quotes = {}               # option key -> last feed quote (only the latest; no history)
        self.option_keys = set()
        self.own_keys = set()
        self.tf = {u: {5: None, 15: None} for u in self.underlyings}
        self.last_close = {}
        self.history = {}              # (underlying, minutes) -> {start: close} of prior sessions (fetched once)
        self.episode = {}
        self._sig_at = None
        self.last_error = None
        self.quote_fn = self._rest_quote
        by_key = {c["key"]: c for u in self.underlyings for c in info["contracts"][u]}
        self.by_key = by_key
        for p in self.ledger.positions(session):
            self.episode[p["underlying"]] = p["side"]
        for p in self.ledger.open_positions(session):
            self.option_keys.add(p["instrument_key"])

    # ---- feed side
    def watched(self):
        return self.option_keys | set(self.index_keys.values())

    def on_quote(self, q):
        k = q.get("key")
        with self.lock:
            if k in self.option_keys:
                self.quotes[k] = {"ltp": q.get("ltp"), "ltt": q.get("ltt")}
            u = self._u_by_index.get(k)
            if u and q.get("ltp"):
                self.index_ticks[u] = (q["ltp"], q.get("ltt"))

    def wrap(self, desk_on_quote):
        def handler(q):
            k = q.get("key")
            if k in self.option_keys or k in self._u_by_index:
                try:
                    self.on_quote(q)
                except Exception:
                    log.exception("index options quote handler failed (desk unaffected)")
            if k not in self.own_keys:
                desk_on_quote(q)
        return handler

    def seed_spot(self, key, ltp):
        u = self._u_by_index.get(key)
        if u and ltp:
            self.seed[u] = float(ltp)

    def spot(self, u, now=None):
        tick = self.index_ticks.get(u)
        if tick and (now is None or (tick[1] and (now - tick[1]).total_seconds() <= self.policy["spot_max_age_s"])):
            return tick[0]
        return self.last_close.get(u) or self.seed.get(u)

    def _fresh(self, q, now):
        return bool(q and q.get("ltp") and q.get("ltt") and
                    0 <= (now - q["ltt"]).total_seconds() + 5 and
                    (now - q["ltt"]).total_seconds() <= self.policy["quote_max_age_s"])

    # ---- REST (read-only GETs)
    def _rest_quote(self, key):
        try:
            data = self.client.get("/v2/market-quote/quotes", {"instrument_key": key}).get("data") or {}
        except Exception as e:
            self.last_error = "market quote %s: %s" % (type(e).__name__, str(e)[:120])
            return None
        rows = list(data.values())
        row = next((r for r in rows if r.get("instrument_token") == key), rows[0] if len(rows) == 1 else None)
        return parse_market_quote(row) if row else None

    def _refresh_signals(self, now):
        end = last_completed_bucket_end(now, 5)
        if end is None or end == self._sig_at:
            return
        self._sig_at = end
        sig = self.policy["signal"]
        for u in self.underlyings:
            key = self.index_keys[u]
            for m in sig["timeframes"]:
                try:
                    if (u, m) not in self.history:
                        rows = self.client.historical_candles(
                            key, "minutes", m, (self.session - timedelta(days=1)).isoformat(),
                            (self.session - timedelta(days=sig["history_days"])).isoformat())
                        self.history[(u, m)] = {k: v for k, v in _bars(rows, m, now).items()
                                                if k.date() < self.session}
                    bars = dict(self.history[(u, m)])
                    bars.update(_bars(self.client.intraday_candles(key, "minutes", m), m, now))
                    closes = [bars[k] for k in sorted(bars)][-400:]
                    self.tf[u][m] = trend(closes, sig["fast"], sig["slow"])
                    if m == 5 and closes:
                        self.last_close[u] = closes[-1]
                except Exception as e:
                    self.tf[u][m] = None
                    self.last_error = "%s %dm candles: %s: %s" % (u, m, type(e).__name__, str(e)[:120])
            s = self.signal(u)
            if self.episode.get(u) and self.episode[u] != s:
                self.episode[u] = None

    def signal(self, u):
        return combined(self.tf[u][5], self.tf[u][15])

    # ---- subscriptions
    def refresh_subscriptions(self, now=None):
        new = []
        for u in self.underlyings:
            sp = self.spot(u, now)
            for side in ("LONG", "SHORT"):
                c = select_contract(self.info["contracts"][u], side, sp, self.session, self.policy)
                if c and c["key"] not in self.option_keys and len(self.option_keys) < self.policy["max_option_keys"]:
                    self.option_keys.add(c["key"])
                    new.append(c["key"])
        if new and self.subscribe is not None:
            self.subscribe(new)
        return new

    # ---- trading
    def step(self, now=None):
        now = now or now_ist()
        if now.date() != self.session:
            return
        try:
            with self.lock:
                self._refresh_signals(now)
                self.refresh_subscriptions(now)
                self._exits(now)
                self._entries(now)
        except Exception as e:
            self.last_error = "step: %s: %s" % (type(e).__name__, str(e)[:160])
            log.exception("index options step failed (desk unaffected)")

    def _exits(self, now):
        p_ = self.policy
        t = now.time()
        for p in self.ledger.open_positions(self.session):
            u = p["underlying"]
            reason = None
            fq0 = self.quotes.get(p["instrument_key"])
            stop = p_.get("premium_stop_pct")
            if t >= _hm(p_["square_off"]):
                reason = "SQUARE_OFF"
            elif stop and self._fresh(fq0, now) and fq0["ltp"] <= p["entry_price"] * (1 - stop / 100.0):
                reason = "PREMIUM_STOP"
            else:
                tf5 = self.tf.get(u, {}).get(5)
                want = "UP" if p["side"] == "LONG" else "DOWN"
                if tf5 is not None and tf5 != want:
                    reason = "SIGNAL_5M_AGAINST"
            if reason is None:
                continue
            fq = self.quotes.get(p["instrument_key"])
            tick = (self.by_key.get(p["instrument_key"]) or {}).get("tick", 0.05)
            rq = self.quote_fn(p["instrument_key"])
            if self._fresh(fq, now) or self._fresh(rq, now):
                ltp = fq["ltp"] if self._fresh(fq, now) else rq["ltp"]
                price, basis = fill_price("SELL", ltp, (rq or {}).get("bid"), (rq or {}).get("ask"), tick, p_)
            elif t >= _hm(p_["hard_close"]):
                last = (fq or {}).get("ltp") or (rq or {}).get("ltp")
                price, basis = (last, "LAST_KNOWN_STALE") if last else (p["entry_price"], "NO_QUOTE_ENTRY_PRICE")
            else:
                self.ledger.event(now, self.session, "EXIT_RETRY", u, "%s: stale or missing quote for %s"
                                  % (reason, p["trading_symbol"]))
                continue
            gross = round((price - p["entry_price"]) * p["quantity"], 2)
            fee = option_fees.estimate(p["quantity"], p["entry_price"], price)
            fees = fee.get("total")
            net = round(gross - fees, 2) if fees is not None else None
            if self.ledger.close(p["id"], now, price, basis, reason, gross, fees, net, json.dumps(fee)):
                self.ledger.event(now, self.session, "EXIT", u, "%s %s @ %s (%s)" % (reason, p["trading_symbol"],
                                                                                     price, basis))

    def _entries(self, now):
        p_ = self.policy
        if not _hm(p_["entry_start"]) <= now.time() < _hm(p_["entry_end"]):
            return
        today = self.ledger.positions(self.session)
        open_ = [p for p in today if p["state"] == "OPEN"]
        if len(today) >= p_["max_entries_per_day"]:
            return
        for u in self.underlyings:
            s = self.signal(u)
            if s not in ("LONG", "SHORT") or self.episode.get(u) == s:
                continue
            if len(open_) >= p_["max_open"] or len(today) >= p_["max_entries_per_day"]:
                return
            if sum(1 for p in open_ if p["underlying"] == u) >= p_["max_open_per_underlying"]:
                continue
            c = select_contract(self.info["contracts"][u], s, self.spot(u, now), self.session, p_)
            if c is None:
                self.ledger.event(now, self.session, "ENTRY_SKIP", u, "no contract (spot or expiry unavailable)")
                continue
            fq = self.quotes.get(c["key"])
            if not self._fresh(fq, now):
                self.ledger.event(now, self.session, "ENTRY_SKIP", u, "stale or missing quote for %s" % c["symbol"])
                continue
            rq = self.quote_fn(c["key"]) or {}
            price, basis = fill_price("BUY", fq["ltp"], rq.get("bid"), rq.get("ask"), c["tick"], p_)
            lots = p_["lots_per_trade"]
            row = {"id": uuid.uuid4().hex, "identity": IDENTITY, "policy_hash": self.hash, "session": str(self.session),
                   "underlying": u, "side": s, "option_type": c["type"], "instrument_key": c["key"],
                   "trading_symbol": c["symbol"], "expiry": c["expiry"].isoformat(), "strike": c["strike"],
                   "lot_size": c["lot_size"], "lots": lots, "quantity": lot_quantity(c, lots, p_),
                   "entry_time": now.isoformat(), "entry_price": price, "entry_basis": basis, "entry_ltp": fq["ltp"],
                   "entry_bid": rq.get("bid"), "entry_ask": rq.get("ask"),
                   "signal_detail": json.dumps({"5m": self.tf[u][5], "15m": self.tf[u][15],
                                                "spot": self.spot(u, now), "bar_end": str(self._sig_at)}),
                   "state": "OPEN"}
            self.ledger.insert(row)
            self.episode[u] = s
            open_.append(row)
            today.append(row)
            self.ledger.event(now, self.session, "ENTRY", u, "%s %s x%d @ %s (%s)" % (s, c["symbol"], row["quantity"],
                                                                                     price, basis))

    # ---- read-only view
    def snapshot(self, now=None):
        now = now or now_ist()
        with self.lock:
            unds = {}
            for u in self.info["underlyings"]:
                if u not in self.underlyings:
                    unds[u] = {"disabled": self.info["disabled"].get(u)}
                    continue
                exps = [c["expiry"] for c in self.info["contracts"][u]]
                e = choose_expiry(exps, self.session, self.policy["roll_on_expiry_day"])
                unds[u] = {"index_key": self.index_keys[u], "spot": self.spot(u, now), "tf5": self.tf[u][5],
                           "tf15": self.tf[u][15], "signal": self.signal(u), "expiry": e.isoformat() if e else None,
                           "lot_size": next((c["lot_size"] for c in self.info["contracts"][u] if c["expiry"] == e),
                                            None)}
            rows = self.ledger.positions(self.session)
            for r in rows:
                q = self.quotes.get(r["instrument_key"]) or {}
                if r["state"] == "OPEN" and q.get("ltp"):
                    r["mark"] = q["ltp"]
                    r["unrealised_gross"] = round((q["ltp"] - r["entry_price"]) * r["quantity"], 2)
            closed = [r for r in rows if r["state"] == "CLOSED"]
            return {"identity": IDENTITY, "paper_only": True, "policy_hash": self.hash, "policy": self.policy,
                    "session": str(self.session), "underlyings": unds, "subscribed_option_keys": len(self.option_keys),
                    "positions": rows,
                    "totals": {"closed": len(closed), "gross": round(sum(r["gross"] or 0 for r in closed), 2),
                               "fees": round(sum(r["fees"] or 0 for r in closed), 2),
                               "net": round(sum(r["net"] or 0 for r in closed), 2)},
                    "fees": {"tariff": option_fees.TARIFF_ID, "unresolved": list(option_fees.UNRESOLVED)},
                    "last_error": self.last_error,
                    "note": "PAPER ONLY. Buys options only; fills are estimates from bid/ask or LTP + slippage, not "
                            "broker fills. Fees are estimates. Edge unknown; no rule is learned automatically."}

    def start(self, stop, subscribe):
        self.subscribe = subscribe

        def run():
            while not stop.wait(self.policy["step_s"]):
                self.step(now_ist())
        threading.Thread(target=run, daemon=True, name="index-options-paper").start()


def attach(rt, base_keys):
    """Called by Runtime.start_upstox. OFF: returns (None, base_keys) before touching anything."""
    cfg = rt.cfg
    if getattr(cfg, "index_options_paper", "OFF") != IDENTITY:
        return None, base_keys
    try:
        unds = parse_underlyings(getattr(cfg, "index_options_underlyings", DEFAULT_UNDERLYINGS))
        rows = json.loads((cfg.data_dir / "instruments_NSE.json").read_text())
        info = load_contracts(rows, unds, rt.session)
        del rows
        arm = IndexOptionsArm(info, cfg.data_dir / "index_options" / "index_options_paper.sqlite3", rt.client,
                              rt.session)
        idx = list(info["index_keys"].values())
        try:
            for k, row in (rt.client.ltp(idx) or {}).items():
                arm.seed_spot(k, (row or {}).get("last_price"))
        except Exception as e:
            arm.last_error = "index ltp: %s" % type(e).__name__
        arm.refresh_subscriptions(None)
        keys = list(dict.fromkeys(list(base_keys) + idx + sorted(arm.option_keys)))
        arm.own_keys = set(keys) - set(base_keys)
        rt.index_options = arm
        return arm, keys
    except Exception as e:
        rt.index_options_error = "index options unavailable: %s: %s" % (type(e).__name__, str(e)[:160])
        log.exception("index options paper arm unavailable; nothing else changes")
        return None, base_keys
