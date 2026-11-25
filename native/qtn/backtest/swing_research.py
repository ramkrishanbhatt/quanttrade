"""Isolated corrected accounting adapter. Live qtn.swing remains untouched.
Run implementation derived from qtn.swing.Backtest.run on 2026-11-03.
Signals, sizing and stop/target policy inherited unchanged; cash fees and quarantine accounting corrected.
A quarantined corporate-action position is NOT fabricated as a previous-close exit.
"""
import math
from . import swing_reference as W
from .swing_reference import Position, costs, plan_stop, position_size, step_position, summarize

class CorrectedSwing(W.Backtest):
    def run(self, start: str, end: str) -> dict:
        cfg, R = self.cfg, self.cfg["risk"]
        equity = float(R["starting_equity_inr"])
        cash = equity
        open_pos: List[Position] = []
        closed: List[dict] = []
        pending: List[dict] = []
        cooldown: Dict[str, str] = {}
        curve, skipped = [], {}
        quarantine = set()
        last_marks = {}
        days = [d for d in self.calendar if start <= d <= end]
        for d in days:
            # (1) fills for orders decided at the previous close
            filled_today = []
            slots = R["max_open_positions"] - len(open_pos)
            for sig in pending[:max(0, min(slots, R["max_new_entries_per_day"]))]:
                s = self.S[sig["key"]]
                i = s.idx.get(d)
                if i is None:
                    skipped["NO_BAR_NEXT_DAY"] = skipped.get("NO_BAR_NEXT_DAY", 0) + 1
                    continue
                if s.ca_gap[i]:
                    skipped["CORPORATE_ACTION_GAP_AT_ENTRY"] = skipped.get("CORPORATE_ACTION_GAP_AT_ENTRY", 0) + 1
                    continue
                o = s.o[i]
                if o > sig["signal_close"] * (1 + R["max_gap_up_entry_pct"] / 100.0):
                    skipped["GAP_UP_TOO_FAR"] = skipped.get("GAP_UP_TOO_FAR", 0) + 1
                    continue
                entry = o * (1 + cfg["costs"]["slippage_pct_each_side"] / 100.0)
                stop, why = plan_stop(sig, entry, cfg)
                if stop is None:
                    skipped[why] = skipped.get(why, 0) + 1
                    continue
                mtm = curve[-1][1] if curve else equity          # equity at the previous close (known before the open)
                planned = position_size(mtm, entry, stop, sig["adv_shares"], cfg)
                qty = min(planned, math.floor(cash / entry)) if entry > 0 else 0
                while qty > 0 and qty * entry + costs(qty * entry, 0.0, cfg) > cash:
                    qty -= 1
                if planned > 0 and qty < R.get("min_fill_fraction_of_planned_risk", 0.0) * planned:
                    skipped["INSUFFICIENT_CASH"] = skipped.get("INSUFFICIENT_CASH", 0) + 1
                    continue
                if qty <= 0:
                    skipped["SIZE_ZERO_OR_NO_CASH"] = skipped.get("SIZE_ZERO_OR_NO_CASH", 0) + 1
                    continue
                pos = Position(sig["key"], sig["symbol"], sig["setup"], sig["label"], sig["date"], d, entry, qty,
                               stop, stop, entry - stop, self._targets(entry, entry - stop), sig["rs_pct"])
                pos.cost_inr += costs(qty * entry, 0.0, cfg)
                cash -= qty * entry + pos.cost_inr
                open_pos.append(pos)
                filled_today.append(pos)
            pending = []
            # (2) manage open positions on bar d
            still = []
            for p in open_pos:
                s = self.S[p.key]
                i = s.idx.get(d)
                if i is None:
                    still.append(p)
                    continue
                if s.ca_gap[i] and p not in filled_today:
                    quarantine.add(p.key)
                if p.key in quarantine:
                    # No executable adjusted price exists: preserve liability and last known mark.
                    still.append(p)
                    continue
                before = len(p.legs)
                cost_before = p.cost_inr
                step_position(p, s, i, cfg, entered_today=p in filled_today)
                for leg in p.legs[before:]:
                    cash += leg[1] * leg[2]
                cash -= p.cost_inr - cost_before
                if p.open_qty <= 0:
                    row=summarize(p)
                    row['net_inr_unrounded']=sum(q*(px-p.entry) for _,q,px,_ in p.legs)-p.cost_inr
                    closed.append(row)
                    cooldown[p.key] = d
                else:
                    still.append(p)
            open_pos = still
            # (3) mark to market
            mtm = cash
            for p in open_pos:
                s = self.S[p.key]
                i = s.idx.get(d)
                px = s.c[i] if i is not None and p.key not in quarantine else last_marks.get(p.key, p.entry)
                last_marks[p.key] = px
                mtm += p.open_qty * px
            curve.append((d, mtm))
            # (4) signals at the close for tomorrow's open
            held = {p.key for p in open_pos}
            cd = R["cooldown_bars_after_exit"]
            for sig in self.scan(d):
                if sig["key"] in held:
                    continue
                last_exit = cooldown.get(sig["key"])
                if last_exit and self.calendar.index(d) - self.calendar.index(last_exit) < cd:
                    continue
                pending.append(sig)
        open_marks = []
        for p in open_pos:
            mark = last_marks.get(p.key, p.entry)
            realized = sum(q * (px - p.entry) for _, q, px, _ in p.legs)
            open_marks.append({"symbol": p.symbol, "entry_date": p.entry_date,
                "qty": p.qty, "open_qty": p.open_qty, "entry": p.entry, "mark": mark,
                "quarantined": p.key in quarantine, "realized_gross": realized,
                "costs": p.cost_inr, "unrealized_gross": p.open_qty * (mark-p.entry)})
        net_closed = sum(t['net_inr_unrounded'] for t in closed)
        net_open = sum(t['realized_gross'] + t['unrealized_gross'] - t['costs'] for t in open_marks)
        residual = (curve[-1][1] if curve else equity) - (equity + net_closed + net_open)
        return {"mode": self.mode, "start": start, "end": end, "trades": closed,
                "open_at_end": open_marks, "equity_curve": curve, "skipped_entries": skipped,
                "starting_equity": equity, "cash_final": cash, "accounting_residual": residual,
                "quarantined": sorted(quarantine), "status": "PROVISIONAL" if quarantine else "RESEARCH_ONLY"}
