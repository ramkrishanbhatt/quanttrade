"""Deterministic order manager for the supervised live pilot. Long cash delivery, limit orders only.

Rules enforced here (each has a test in tests/test_live_oms.py):
* An intent is persisted (state SUBMITTING) before the broker call. A timeout leaves it UNKNOWN; nothing for that
  symbol is sent again until `reconcile()` finds the order by its client reference or confirms it absent twice.
* Executed quantity and price come only from broker trades (unique trade ids). Order status never creates a fill.
* Every entry opens a new lifecycle id; a re-entry is a new lifecycle. Booked P/L uses confirmed fills and fees.
* Entries need: a valid authorization, kill switch NONE, broker session OK, clean reconciliation, history ready,
  a fresh quote within the spread limit, and every policy limit. Exits of live positions skip the entry-only gates
  (warm-up, loss limits, kill switch, entry counts) but never sell more than the broker holds above the baseline.
* Kill switch levels: 1 block entries, 2 also cancel working entries, 3 also request flattening.
No LLM, no rule logic: the strategy decides WHAT; this module decides only whether and how an order may be sent.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from .broker import BrokerAuthError, BrokerReject, BrokerTimeout
from .policy import LOSS_ACTIONS, on_tick, tick_ceil, tick_floor

ACTIVE = ("SUBMITTING", "UNKNOWN", "OPEN", "PARTIAL", "CANCEL_REQUESTED")
KILL = ("NONE", "BLOCK_ENTRIES", "CANCEL_PENDING_ENTRIES", "FLATTEN_REQUESTED")
REF_PREFIX = "QT"


@dataclass
class Market:
    bid: float = None
    ask: float = None
    age_s: float = None       # seconds since the quote was received
    tick: float = None        # the instrument's price tick from the broker's instrument master


@dataclass
class DataHealth:
    feed_ok: bool
    history_ready: bool       # universe warm-up complete (entries only; exits never wait for it)


class Blocked(Exception):
    def __init__(self, reasons):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class OrderManager:
    def __init__(self, ledger, broker, policy, authorization, clock, session_date):
        bad = policy.problems()
        if bad:
            raise ValueError("live policy rejected: " + "; ".join(bad))
        self.L, self.broker, self.policy, self.auth = ledger, broker, policy, authorization
        self.clock, self.session = clock, str(session_date)

    # ---------- state views ----------
    def kill_level(self):
        return self.L.get("kill_level", 0)

    def _qty(self, lid):
        f = self.L.fills(lifecycle_id=lid)
        eq = sum(x["qty"] for x in f if x["purpose"] == "ENTRY")
        xq = sum(x["qty"] for x in f if x["purpose"] == "EXIT")
        ev = sum(x["qty"] * x["price"] for x in f if x["purpose"] == "ENTRY")
        xv = sum(x["qty"] * x["price"] for x in f if x["purpose"] == "EXIT")
        return {"entry_qty": eq, "exit_qty": xq, "open_qty": eq - xq, "entry_avg": ev / eq if eq else None,
                "exit_value": xv, "fees": sum(x["fees"] or 0 for x in f)}

    def position(self, lid):
        q = self._qty(lid)
        realised = (q["exit_value"] - q["entry_avg"] * q["exit_qty"]) if q["exit_qty"] else 0.0
        return dict(q, realised_net=round(realised - q["fees"], 2))

    def open_lifecycles(self):
        return self.L.lifecycles("state IN ('PENDING','OPEN','CLOSING')")

    def unmarked(self, marks):
        return sorted({lc["symbol"] for lc in self.open_lifecycles()
                       if self._qty(lc["lifecycle_id"])["open_qty"] and not marks.get(lc["symbol"])})

    def pnl(self, marks, today_only=False):
        """Realised (confirmed fills, net of fees) plus open positions marked at `marks[symbol]` (unmarked positions
        are excluded here; `entry_blockers` refuses entries while any open position has no mark)."""
        total = 0.0
        for lc in self.L.lifecycles():
            if today_only and lc["session_date"] != self.session and lc["state"] in ("CLOSED", "VOID"):
                continue
            p = self.position(lc["lifecycle_id"])
            total += p["realised_net"]
            if p["open_qty"]:
                m = marks.get(lc["symbol"])
                total += p["open_qty"] * (m - p["entry_avg"]) if m else 0.0
        return round(total, 2)

    def deployed_inr(self):
        d = 0.0
        for lc in self.open_lifecycles():
            p = self._qty(lc["lifecycle_id"])
            d += p["open_qty"] * (p["entry_avg"] or 0)
            for i in self.L.intents("lifecycle_id=? AND purpose='ENTRY' AND state IN (%s)" % _q(ACTIVE),
                                    (lc["lifecycle_id"],)):
                d += (i["qty"] - i["filled_qty"]) * i["limit_price"]
        return d

    def _symbol_inr(self, symbol):
        return sum(self._qty(lc["lifecycle_id"])["open_qty"] * (self._qty(lc["lifecycle_id"])["entry_avg"] or 0)
                   for lc in self.open_lifecycles() if lc["symbol"] == symbol)

    def unresolved(self, symbol=None):
        w, a = "state IN ('SUBMITTING','UNKNOWN')", ()
        if symbol:
            w, a = w + " AND symbol=?", (symbol,)
        return self.L.intents(w, a)

    # ---------- gates ----------
    def entry_blockers(self, symbol, qty, limit_price, market, health, marks=None):
        P, now, r = self.policy, self.clock(), []
        if self.auth is None or not self.auth.entries_allowed(P, now):
            r.append("no valid live authorization for this policy (entries)")
        if self.kill_level() > 0:
            r.append("kill switch %s" % KILL[self.kill_level()])
        if not self.broker.auth_ok():
            r.append("broker session not authenticated")
        if not self.L.get("reconciled_clean", False):
            r.append("reconciliation not clean: %s" % (self.L.get("reconcile_issues") or ["never reconciled"]))
        if self.unresolved():
            r.append("unresolved order outcome (UNKNOWN) must be reconciled first")
        if not health.feed_ok:
            r.append("market data feed not healthy")
        if not health.history_ready:
            r.append("history warm-up not complete")
        r += self._quote_problems(market, side="BUY", limit_price=limit_price)
        if P.allowed_symbols and symbol not in P.allowed_symbols:
            r.append("%s not in the approved symbol list" % symbol)
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
            r.append("quantity must be a whole number of shares >= 1 (paper fractional quantities are never reused)")
            qty = 0
        notional = qty * (limit_price or 0)
        if notional > P.max_order_notional_inr:
            r.append("order notional %.2f > per-order cap %.2f" % (notional, P.max_order_notional_inr))
        if self._symbol_inr(symbol) + notional > P.max_symbol_notional_inr:
            r.append("symbol exposure cap %.2f exceeded" % P.max_symbol_notional_inr)
        if self.deployed_inr() + notional > P.max_deployed_inr:
            r.append("deployed notional cap %.2f exceeded" % P.max_deployed_inr)
        if any(lc["symbol"] == symbol for lc in self.open_lifecycles()):
            r.append("%s already has an open or working position" % symbol)
        if len(self.open_lifecycles()) >= P.max_open_positions:
            r.append("max open positions %d reached" % P.max_open_positions)
        if len(self.L.lifecycles("session_date=? AND state != 'VOID'", (self.session,))) >= P.max_entries_per_day:
            r.append("max entries per day %d reached" % P.max_entries_per_day)
        marks = marks or {}
        if self.unmarked(marks):
            r.append("no current price for open position(s) %s: loss limits cannot be checked" % self.unmarked(marks))
        if self.pnl(marks, today_only=True) <= -P.daily_loss_stop_inr:
            r.append("daily loss stop %.2f reached" % P.daily_loss_stop_inr)
        if self.pnl(marks) <= -P.cumulative_loss_stop_inr or self.L.get("cumulative_stop_hit"):
            self.L.put("cumulative_stop_hit", True)
            r.append("cumulative pilot loss stop %.2f reached (user reset required)" % P.cumulative_loss_stop_inr)
        return r

    def _quote_problems(self, m, side, limit_price):
        P, r = self.policy, []
        if m is None or m.bid is None or m.ask is None or m.age_s is None or m.bid <= 0 or m.ask < m.bid:
            return ["no usable two-sided quote"]
        if m.age_s > P.max_quote_age_s:
            r.append("quote %.1fs old > %.1fs" % (m.age_s, P.max_quote_age_s))
        mid = (m.bid + m.ask) / 2
        if (m.ask - m.bid) / mid * 100 > P.max_spread_pct:
            r.append("spread %.2f%% > %.2f%%" % ((m.ask - m.bid) / mid * 100, P.max_spread_pct))
        if not m.tick or m.tick <= 0:
            r.append("instrument tick size unknown")
        if limit_price is None or limit_price <= 0:
            r.append("limit price required (market orders are not used)")
        elif m.tick and m.tick > 0 and not on_tick(limit_price, m.tick):
            r.append("limit %.4f is not a multiple of the tick %.4f" % (limit_price, m.tick))
        elif side == "BUY" and limit_price > m.ask * (1 + P.max_slippage_pct / 100) + 1e-9:
            r.append("buy limit %.2f above slippage collar" % limit_price)
        elif side == "SELL" and limit_price < m.bid * (1 - P.max_slippage_pct / 100) - 1e-9:
            r.append("sell limit %.2f below slippage collar" % limit_price)
        return r

    def entry_limit(self, m):
        return tick_floor(m.ask * (1 + self.policy.max_slippage_pct / 100), m.tick)

    def exit_limit(self, m):
        return tick_ceil(m.bid * (1 - self.policy.max_slippage_pct / 100), m.tick)

    # ---------- orders ----------
    def open_long(self, symbol, qty, limit_price, market, health, marks=None):
        reasons = self.entry_blockers(symbol, qty, limit_price, market, health, marks)
        if reasons:
            self.L.audit("entry_blocked", symbol=symbol, qty=qty, reasons=reasons)
            raise Blocked(reasons)
        lid = "L" + uuid.uuid4().hex[:15]
        self.L.add_lifecycle(lid, symbol, self.session)
        return self._submit(lid, "ENTRY", symbol, "BUY", qty, limit_price)

    def exit_long(self, lid, limit_price, market, reason):
        lc = (self.L.lifecycles("lifecycle_id=?", (lid,)) or [None])[0]
        r = []
        if lc is None:
            raise Blocked(["unknown lifecycle"])
        if self.auth is None or not self.auth.matches(self.policy):
            r.append("authorization revoked: flatten manually at the broker")
        if self.L.intents("lifecycle_id=? AND state IN ('SUBMITTING','UNKNOWN')", (lid,)):
            r.append("an order of this position has an UNKNOWN outcome: reconcile first")
        if self.L.intents("lifecycle_id=? AND purpose='EXIT' AND state IN (%s)" % _q(ACTIVE), (lid,)):
            r.append("an exit order is already working")
        if not self.broker.auth_ok():
            r.append("broker session not authenticated: log in again or exit manually at the broker")
        r += self._quote_problems(market, side="SELL", limit_price=limit_price)
        qty = self._qty(lid)["open_qty"]
        if not r:
            try:   # never sell more than the broker holds above the pre-pilot baseline (no accidental short sale)
                held = self.broker.positions().get(lc["symbol"], 0) - self.L.get("baseline", {}).get(lc["symbol"], 0)
            except (BrokerTimeout, BrokerAuthError) as e:
                held = None
                r.append("broker positions unavailable (%s): exit manually if urgent" % e)
            if held is not None:
                qty = min(qty, held)
        if not r and qty < 1:
            r.append("no confirmed quantity to sell")
        if r:
            self.L.put("manual_attention", {"lifecycle_id": lid, "reasons": r})
            self.L.audit("exit_blocked", lifecycle_id=lid, reasons=r, why=reason)
            raise Blocked(r)
        self.L.audit("exit_requested", lifecycle_id=lid, why=reason, qty=qty)
        return self._submit(lid, "EXIT", lc["symbol"], "SELL", qty, limit_price)

    def _submit(self, lid, purpose, symbol, side, qty, limit_price):
        iid = "I" + uuid.uuid4().hex[:15]
        ref = REF_PREFIX + iid[1:13]
        self.L.add_intent({"intent_id": iid, "lifecycle_id": lid, "purpose": purpose, "symbol": symbol, "side": side,
                           "qty": qty, "limit_price": limit_price, "state": "SUBMITTING", "client_ref": ref,
                           "broker_order_id": None, "reason": None})
        try:
            oid = self.broker.place(ref, symbol, side, qty, limit_price, self.policy.product)
        except BrokerTimeout as e:
            self.L.update_intent(iid, state="UNKNOWN", reason=str(e))
        except BrokerReject as e:
            self.L.update_intent(iid, state="REJECTED", reason=str(e))
            if purpose == "EXIT":
                self.L.put("manual_attention", {"lifecycle_id": lid, "reasons": ["exit rejected: %s" % e]})
        except BrokerAuthError as e:
            self.L.update_intent(iid, state="REJECTED", reason="auth: %s" % e)
        else:
            self.L.update_intent(iid, state="OPEN", broker_order_id=oid)
        self._refresh(lid)
        return self.L.intent(iid)

    def cancel(self, intent_id):
        i = self.L.intent(intent_id)
        if i is None or i["state"] not in ("OPEN", "PARTIAL"):
            return i
        self.L.update_intent(intent_id, state="CANCEL_REQUESTED")
        try:
            self.broker.cancel(i["broker_order_id"])
        except BrokerReject as e:      # already filled/cancelled: the books decide
            self.L.audit("cancel_refused", intent_id=intent_id, reason=str(e))
        except (BrokerTimeout, BrokerAuthError) as e:
            self.L.audit("cancel_unconfirmed", intent_id=intent_id, reason=str(e))
            return self.L.intent(intent_id)
        self.reconcile()
        return self.L.intent(intent_id)

    # ---------- broker updates ----------
    def on_status(self, st):
        i = self.L.intent_by(st.broker_order_id, st.client_ref)
        if i is None or st.seq <= (i["last_seq"] or 0):
            return False                      # unknown order or an old / replayed update
        new = st.status
        if i["state"] == "CANCEL_REQUESTED" and new in ("OPEN", "PARTIAL"):
            new = "CANCEL_REQUESTED"
        if i["state"] in ("FILLED", "REJECTED", "NOT_PLACED"):
            new = i["state"]                  # terminal; late fills arrive as trades, not status
        self.L.update_intent(i["intent_id"], state=new, broker_order_id=st.broker_order_id, last_seq=st.seq,
                             absent_checks=0, reason=st.reason or i["reason"])
        self._refresh(i["lifecycle_id"])
        return True

    def on_trade(self, t):
        i = self.L.intent_by(t.broker_order_id, t.client_ref)
        if i is None:
            self.L.audit("orphan_trade", trade_id=t.trade_id, symbol=t.symbol, qty=t.qty)
            return False
        if not self.L.add_fill(t, i["intent_id"]):
            return False
        f = self.L.fills(intent_id=i["intent_id"])
        q = sum(x["qty"] for x in f)
        avg = sum(x["qty"] * x["price"] for x in f) / q
        state = i["state"]
        if q >= i["qty"]:
            state = "FILLED"
        elif state in ("OPEN", "SUBMITTING", "UNKNOWN"):
            state = "PARTIAL"
        if i["state"] in ("CANCELLED", "CANCEL_REQUESTED") and q < i["qty"]:
            self.L.audit("fill_after_cancel_request", intent_id=i["intent_id"], trade_id=t.trade_id)
        self.L.update_intent(i["intent_id"], filled_qty=q, avg_price=round(avg, 4), state=state)
        self._refresh(i["lifecycle_id"])
        return True

    def _refresh(self, lid):
        q = self._qty(lid)
        its = self.L.intents("lifecycle_id=?", (lid,))
        working_exit = any(i["purpose"] == "EXIT" and i["state"] in ACTIVE for i in its)
        working_entry = any(i["purpose"] == "ENTRY" and i["state"] in ACTIVE for i in its)
        if q["open_qty"] > 0:
            state = "CLOSING" if working_exit else "OPEN"
        elif q["exit_qty"] > 0:
            state = "CLOSED"
        elif working_entry:
            state = "PENDING"
        else:
            state = "VOID"
        cur = self.L.lifecycles("lifecycle_id=?", (lid,))[0]["state"]
        if cur != state:
            self.L.set_lifecycle(lid, state)

    # ---------- reconciliation ----------
    def set_baseline(self):
        """Record holdings that pre-date the pilot so they are never sold or counted as pilot positions."""
        self.L.put("baseline", self.broker.positions())

    def reconcile(self):
        """Pull order book, trade book and positions; resolve UNKNOWN intents; compare positions. Returns issues."""
        issues = []
        try:
            orders, trades, pos = self.broker.orders(), self.broker.trades(), self.broker.positions()
        except (BrokerTimeout, BrokerAuthError) as e:
            self.L.put("reconciled_clean", False)
            self.L.put("reconcile_issues", ["broker books unavailable: %s" % e])
            return ["broker books unavailable: %s" % e]
        by_ref = {o.client_ref: o for o in orders}
        for i in self.L.intents("state IN ('SUBMITTING','UNKNOWN')"):
            o = by_ref.get(i["client_ref"])
            if o is not None:
                self.L.update_intent(i["intent_id"], state="OPEN", broker_order_id=o.broker_order_id, absent_checks=0)
            else:
                n = (i["absent_checks"] or 0) + 1
                if n >= 2:
                    self.L.update_intent(i["intent_id"], state="NOT_PLACED", absent_checks=n,
                                         reason="absent from two order-book reconciliations")
                    self._refresh(i["lifecycle_id"])
                else:
                    self.L.update_intent(i["intent_id"], absent_checks=n)
                    issues.append("order %s not yet found in the order book (check again)" % i["client_ref"])
        for o in orders:
            if not self.on_status(o) and self.L.intent_by(o.broker_order_id, o.client_ref) is None \
                    and o.client_ref.startswith(REF_PREFIX):
                issues.append("broker has pilot-tagged order %s missing from the live ledger" % o.client_ref)
        for t in trades:
            if self.L.intent_by(t.broker_order_id, t.client_ref) is None:
                if t.client_ref.startswith(REF_PREFIX):
                    issues.append("broker trade %s has no live intent" % t.trade_id)
                continue
            self.on_trade(t)
        base = self.L.get("baseline")
        if base is None:
            issues.append("no baseline holdings recorded (run set_baseline before the first order)")
        else:
            expect = dict(base)
            for lc in self.open_lifecycles():
                expect[lc["symbol"]] = expect.get(lc["symbol"], 0) + self._qty(lc["lifecycle_id"])["open_qty"]
            for sym in set(expect) | set(pos):
                if expect.get(sym, 0) != pos.get(sym, 0):
                    issues.append("%s: broker %s vs expected %s" % (sym, pos.get(sym, 0), expect.get(sym, 0)))
        if self.unresolved():
            issues.append("unresolved order outcomes remain")
        self.L.put("reconciled_clean", not issues)
        self.L.put("reconcile_issues", issues)
        self.L.audit("reconcile", issues=issues)
        return issues

    # ---------- loss stops ----------
    def enforce_loss_stops(self, marks, quotes=None):
        """Run after every fill and mark update. Entries are already refused at a stop (`entry_blockers`); this also
        applies the policy's `loss_stop_action`. A stop does NOT cap the loss: gaps, slippage, rejected or unfilled
        exits and unmarked positions can take the loss past the threshold. The kill level stays until the user resets."""
        P, hit = self.policy, []
        if self.pnl(marks, today_only=True) <= -P.daily_loss_stop_inr:
            hit.append("daily")
        if self.pnl(marks) <= -P.cumulative_loss_stop_inr or self.L.get("cumulative_stop_hit"):
            self.L.put("cumulative_stop_hit", True)
            hit.append("cumulative")
        if not hit:
            return None
        level = LOSS_ACTIONS[P.loss_stop_action]
        if self.kill_level() >= level:
            return {"hit": hit, "level": level, "applied": False}
        self.L.audit("loss_stop", hit=hit, action=P.loss_stop_action)
        return dict(self.set_kill(level, quotes), hit=hit, level=level, applied=True)

    # ---------- kill switch ----------
    def set_kill(self, level, marks_quotes=None):
        """1 block entries; 2 also cancel working entries; 3 also request flattening of every live position.
        `marks_quotes` = {symbol: Market} for level 3; a position without a usable quote is left for manual exit."""
        self.L.put("kill_level", max(level, 0))
        self.L.audit("kill_switch", level=KILL[level])
        out = {"cancelled": [], "exits": [], "manual": []}
        if level >= 2:
            for i in self.L.intents("purpose='ENTRY' AND state IN ('OPEN','PARTIAL')"):
                self.cancel(i["intent_id"])
                out["cancelled"].append(i["intent_id"])
        if level >= 3:
            for lc in self.open_lifecycles():
                m = (marks_quotes or {}).get(lc["symbol"])
                try:
                    if m is None:
                        raise Blocked(["no quote"])
                    out["exits"].append(self.exit_long(lc["lifecycle_id"], self.exit_limit(m), m, "kill switch")["intent_id"])
                except Blocked as e:
                    out["manual"].append({"lifecycle_id": lc["lifecycle_id"], "symbol": lc["symbol"], "why": e.reasons})
        return out


def _q(states):
    return ",".join("'%s'" % s for s in states)
