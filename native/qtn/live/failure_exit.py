"""Setup-failure exit lifecycle on top of the existing OrderManager (simulator / paper only; LONG positions only).

decision persisted -> entry-remainder cancellation (a durable, resumable step) -> EXIT_PENDING -> exit order only on
a quote whose exchange trade time is AFTER the decision, not in the future, fresh by the policy clock and consistent
with the bid/ask snapshot -> remaining quantity stays pending until zero. CLOSED is re-checked against confirmed
fills on every call and on `reconcile_all()` (restart): a late entry fill re-opens the record and is exited too.
No price is ever invented: without a usable later quote the position stays pending with an alert. Booked P/L comes
only from broker trades (OMS). Emergency stops, loss stops, kill switch and deadlines have their own paths and are
never delayed by this; when one of their exits is working, this controller adds no second order.
"""
from __future__ import annotations

import math
from datetime import datetime

from .broker import BrokerAuthError, BrokerReject, BrokerTimeout
from .oms import ACTIVE, Blocked, _q

INDEX = "failure_exit_index"
MAX_CLOCK_SKEW_S = 1.0          # quote stamped later than now + this: refused
SNAPSHOT_TOLERANCE_S = 1.5      # bid/ask age must agree with the quote trade time within this


def _aware(t):
    return isinstance(t, datetime) and t.tzinfo is not None and t.utcoffset() is not None


def _fin(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


class FailureExitController:
    def __init__(self, oms):
        self.oms, self.L = oms, oms.L

    # ---------- records ----------
    def _key(self, lid):
        return "failure_exit:" + lid

    def pending(self, lid):
        return self.L.get(self._key(lid))

    def _save(self, rec):
        self.L.put(self._key(rec["lifecycle_id"]), rec)

    def _recorded(self):
        """Every durable decision, found from the records themselves (the index is only a repaired cache)."""
        rows = self.L.db.execute("SELECT k FROM controls WHERE k LIKE 'failure_exit:%' ORDER BY k").fetchall()
        return [r[0][len("failure_exit:"):] for r in rows]

    def _index(self, lid):
        idx = self.L.get(INDEX, [])
        if lid not in idx:
            self.L.put(INDEX, idx + [lid])

    def _active(self, lid, purpose):
        return self.L.intents("lifecycle_id=? AND purpose=? AND state IN (%s)" % _q(ACTIVE), (lid, purpose))

    # ---------- decision ----------
    def on_decision(self, lid, decision, decision_time):
        """decision: output of exit_policies.evaluate. Only INVALID acts; UNKNOWN raises a data alarm. A repeated call
        (retry / restart) never re-decides but resumes any unfinished entry cancellation."""
        rec = self.pending(lid)
        if rec:
            self._index(lid)                               # repair an index write lost to a crash
            self._resume_cancel(rec)
            return rec
        if decision.get("status") == "UNKNOWN":
            self.L.audit("setup_failure_data_alarm", lifecycle_id=lid, reason=decision.get("reason"))
            return None
        if decision.get("status") != "INVALID":
            return None
        if not _aware(decision_time):
            self.L.audit("setup_failure_data_alarm", lifecycle_id=lid, reason="decision time not timezone-aware")
            return None
        rec = {"lifecycle_id": lid, "state": "EXIT_PENDING", "entry_cancel": "PENDING",
               "decision_time": decision_time.isoformat(), "reason": "SETUP FAILURE · " + decision["reason"],
               "policy": decision["policy"], "version": decision["version"],
               "evidence": decision.get("evidence") or {}, "alerts": [], "reopened": 0}
        db = self.L.db                                     # record + audit + index: one atomic transaction,
        db.execute("BEGIN IMMEDIATE")                      # durable BEFORE any broker call
        try:
            self._save(rec)
            self.L.audit("setup_failure_decision", **rec)
            self._index(lid)
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
        self._resume_cancel(rec)
        return rec

    def _resume_cancel(self, rec):
        """Idempotent: cancel every still-working ENTRY order of the lifecycle; re-send unconfirmed cancels."""
        lid = rec["lifecycle_id"]
        for i in self._active(lid, "ENTRY"):
            if i["state"] in ("OPEN", "PARTIAL"):
                self.oms.cancel(i["intent_id"])
            elif i["state"] == "CANCEL_REQUESTED":
                try:
                    self.oms.broker.cancel(i["broker_order_id"])
                except BrokerReject as e:              # already filled / cancelled: the books decide
                    self.L.audit("cancel_refused", intent_id=i["intent_id"], reason=str(e))
                except (BrokerTimeout, BrokerAuthError) as e:
                    self.L.audit("cancel_unconfirmed", intent_id=i["intent_id"], reason=str(e))
                    continue
                self.oms.reconcile()
            else:                                      # SUBMITTING / UNKNOWN: resolve from the books first
                self.oms.reconcile()
        left = self._active(lid, "ENTRY")
        rec = self.pending(lid) or rec
        rec["entry_cancel"] = "PENDING" if left else "DONE"
        self._save(rec)
        if left:
            self._alert(rec, "entry remainder cancellation not yet confirmed; retrying")
        return rec

    # ---------- exit ----------
    def _quote_problem(self, rec, market, qt):
        now = self.oms.clock()
        if not _aware(qt):
            return "quote trade time missing or not timezone-aware"
        if qt <= datetime.fromisoformat(rec["decision_time"]):
            return "awaiting an executable quote traded after the decision"
        age = (now - qt).total_seconds()
        if -age > MAX_CLOCK_SKEW_S:
            return "quote trade time is in the future (clock skew / bad timestamp)"
        if age > self.oms.policy.max_quote_age_s:
            return "quote is stale"
        if market is None or not (_fin(market.bid) and _fin(market.ask)) or market.bid > market.ask:
            return "no usable two-sided quote"
        a = market.age_s
        if not isinstance(a, (int, float)) or isinstance(a, bool) or not math.isfinite(a) or a < 0 \
                or abs(a - max(age, 0.0)) > SNAPSHOT_TOLERANCE_S:
            return "bid/ask snapshot does not match the quote trade time"
        return None

    def try_exit(self, lid, market, quote_trade_time):
        """Attempt the exit order. quote_trade_time: exchange last-trade time of `market` (aware datetime)."""
        rec = self.pending(lid)
        if not rec:
            return None
        rec = self._resume_cancel(rec)
        rec = self._recheck(rec)
        if rec["state"] == "CLOSED":
            return rec
        open_qty = self.oms.position(lid)["open_qty"]
        if self._active(lid, "EXIT"):
            return rec                                   # an exit (this one or an emergency/deadline one) is working
        if rec["state"] == "EXIT_WORKING":               # our exit ended without selling everything
            rec["state"] = "EXIT_PENDING"
            self._save(rec)
        if open_qty < 1:
            return rec                                   # only an entry remainder is still live (cancel pending)
        why = self._quote_problem(rec, market, quote_trade_time)
        if why:
            return self._alert(rec, why)
        try:
            self.oms.exit_long(lid, self.oms.exit_limit(market), market, rec["reason"])
        except Blocked as e:
            return self._alert(rec, "exit blocked: " + "; ".join(e.reasons))
        rec["state"] = "EXIT_WORKING"
        self._save(rec)
        return rec

    def _recheck(self, rec):
        """CLOSED only while nothing is held or working. Late fills after CLOSED re-open the record."""
        lid = rec["lifecycle_id"]
        exposed = self.oms.position(lid)["open_qty"] >= 1 or bool(self._active(lid, "ENTRY"))
        busy = exposed or bool(self._active(lid, "EXIT"))
        if rec["state"] == "CLOSED" and exposed:
            rec["state"], rec["reopened"] = "EXIT_PENDING", rec.get("reopened", 0) + 1
            self.L.audit("setup_failure_reopened", lifecycle_id=lid, open_qty=self.oms.position(lid)["open_qty"])
            self._save(rec)
            return self._alert(rec, "shares found after CLOSED (late fill): protected, exit pending")
        if rec["state"] != "CLOSED" and not busy:
            rec["state"] = "CLOSED"
            self._save(rec)
        return rec

    def reconcile_all(self):
        """Restart / periodic sweep over every recorded decision: resume cancellations, re-open late exposure.
        Places no exit order (that needs a fresh quote via try_exit). Returns records still needing action."""
        need = []
        for lid in sorted(set(self.L.get(INDEX, [])) | set(self._recorded())):
            self._index(lid)
            rec = self.pending(lid)
            if rec:
                rec = self._recheck(self._resume_cancel(rec))
                if rec["state"] != "CLOSED":
                    need.append(rec)
        return need

    def _alert(self, rec, msg):
        if msg not in rec["alerts"]:
            rec["alerts"].append(msg)
            self.L.audit("setup_failure_alert", lifecycle_id=rec["lifecycle_id"], alert=msg)
        self._save(rec)
        return rec


def reentry_blockers(oms, symbol, cfg, now, last_exit_time, episodes_today, new_completed_bar, fresh_setup):
    """FRESH_SETUP_V1 gate (pure check; places nothing). Returns reasons; empty means a NEW lifecycle may be opened
    through the normal entry gates (which re-check cash, risk and limits). Earlier episodes are never modified."""
    r = []
    if not isinstance(cfg, dict) or cfg.get("mode") != "FRESH_SETUP_V1":
        return ["re-entry is OFF"]
    for lc in oms.L.lifecycles("symbol=?", (symbol,)):
        lid = lc["lifecycle_id"]
        if oms.position(lid)["open_qty"] > 0:
            r.append("an earlier episode still holds shares")
        if oms.L.intents("lifecycle_id=? AND state IN (%s)" % _q(ACTIVE), (lid,)):
            r.append("an order of an earlier episode is working or unresolved")
        fx = oms.L.get("failure_exit:" + lid)
        if fx and fx["state"] != "CLOSED":
            r.append("a setup-failure exit is pending")
    if episodes_today >= cfg["max_episodes_per_symbol_day"]:
        r.append("episode cap reached")
    if not (_aware(now) and (last_exit_time is None or _aware(last_exit_time))):
        r.append("re-entry times missing or not timezone-aware")
    elif last_exit_time is not None and (now - last_exit_time).total_seconds() < 60 * cfg["cooldown_minutes"]:
        r.append("cooldown not elapsed")
    if not new_completed_bar:
        r.append("no new completed bar since the exit")
    if not fresh_setup:
        r.append("no fresh setup evidence")
    return sorted(set(r))
