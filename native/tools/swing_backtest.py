"""Swing research backtest on cached Upstox daily candles (PAPER / RESEARCH ONLY; no broker calls).

Usage (from the quanttrade_next folder):
  python3 -B tools/swing_backtest.py                       # newest data/cache/daily_*.json.gz, all target modes
  python3 -B tools/swing_backtest.py --cache data/cache/daily_2026-11-03.json.gz --modes HALF2R_TRAIL
  python3 -B tools/swing_backtest.py --scan                # today's watchlist only (signals at the last close)

Writes data/reports/swing/swing_backtest_<cache date>.json (+ .md summary). The universe is today's index membership
(survivorship bias); candle adjustment for corporate actions is undocumented, so >=25 % gaps are excluded.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import swing as W  # noqa: E402


def load(cache: Path, universe: Path, cfg: dict):
    raw = json.load(gzip.open(cache))
    names = {}
    if universe.exists():
        for m in json.loads(universe.read_text()).get("members", []):
            names[m["instrument_key"]] = m["symbol"]
    out = {}
    for k, candles in raw.items():
        s = W.series_from_upstox(k, names.get(k, k), candles, cfg)
        if s:
            out[k] = s
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=None)
    ap.add_argument("--rules", default=str(ROOT / "rules" / "swing" / "swing_v0.json"))
    ap.add_argument("--universe", default=str(ROOT / "data" / "universe_current.json"))
    ap.add_argument("--modes", default="T2R,T3R,HALF2R_TRAIL")
    ap.add_argument("--out", default=str(ROOT / "data" / "reports" / "swing"))
    ap.add_argument("--scan", action="store_true")
    a = ap.parse_args(argv)
    cfg = json.loads(Path(a.rules).read_text())
    cache = Path(a.cache) if a.cache else Path(sorted(glob.glob(str(ROOT / "data" / "cache" / "daily_*.json.gz")))[-1])
    S = load(cache, Path(a.universe), cfg)
    bt = W.Backtest(S, cfg)
    cal = bt.calendar
    warm = cfg["universe"]["min_history_bars"]
    tradable = cal[warm:]
    if not tradable:
        print("not enough history")
        return 2
    os.makedirs(a.out, exist_ok=True)
    tag = cache.name.replace("daily_", "").replace(".json.gz", "")
    if a.scan:
        sig = bt.scan(cal[-1])
        rep = [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in x.items() if k != "key"} for x in sig]
        p = Path(a.out) / ("swing_scan_%s.json" % cal[-1])
        p.write_text(json.dumps({"as_of_close": cal[-1], "ruleset": cfg["version"], "signals": rep}, indent=1))
        print("signals at close %s: %d -> %s" % (cal[-1], len(rep), p))
        for x in rep[:20]:
            print("  %-12s %-16s RS %5.1f close %.2f structure_low %.2f" % (x["symbol"], x["label"], x["rs_pct"],
                                                                          x["signal_close"], x["structure_low"]))
        return 0
    mid = tradable[len(tradable) // 2]
    halves = [("FIRST HALF", tradable[0], tradable[len(tradable) // 2 - 1]), ("SECOND HALF", mid, tradable[-1]),
              ("FULL", tradable[0], tradable[-1])]
    report = {"ruleset": cfg["version"], "cache": cache.name, "instruments": len(S), "calendar": [cal[0], cal[-1]],
              "warmup_bars": warm, "results": [], "caveats": [
                  "today's index membership applied to the past (survivorship bias)",
                  "costs and slippage are indicative assumptions",
                  "daily bars only: intrabar order of high/low unknown; stop assumed first",
                  "parameters stated before testing; no optimisation was run",
                  "trades in the same week are correlated; sample sizes are small"]}
    md = ["# Swing backtest %s (%s)" % (tag, cfg["version"]), "",
          "| Mode | Period | Trades | Win % | Avg net R | Profit factor | Return % | Max DD % | Avg bars |", "|" + "---|" * 9]
    for mode in a.modes.split(","):
        for name, s0, s1 in halves:
            res = W.Backtest(S, cfg, mode).run(s0, s1)
            m = W.metrics(res)
            m["half"] = name
            report["results"].append({"metrics": m, "trades": res["trades"], "open_at_end": res["open_at_end"]})
            md.append("| %s | %s %s..%s | %s | %s | %s | %s | %s | %s | %s |" % (
                mode, name, s0, s1, m["trades"], m["win_rate_pct"], m["avg_net_r"], m["profit_factor"],
                m["total_return_pct"], m["max_drawdown_pct"], m["avg_bars_held"]))
            print(md[-1])
    pj = Path(a.out) / ("swing_backtest_%s.json" % tag)
    pj.write_text(json.dumps(report, indent=1))
    (Path(a.out) / ("swing_backtest_%s.md" % tag)).write_text("\n".join(md + ["", "Caveats: " + "; ".join(report["caveats"])]) + "\n")
    print("written", pj)
    return 0


if __name__ == "__main__":
    sys.exit(main())
