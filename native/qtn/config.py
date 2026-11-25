"""Configuration from environment / .env (secrets never logged, never committed).

Precedence: process environment > .env file in the app root. Tokens live OUTSIDE the repository in
QTN_TOKEN_FILE (default ~/.quanttrade_next/upstox_token.json, chmod 600).
"""
from __future__ import annotations

import os
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent

LIVE_BROKER_EXECUTION = False  # hard-coded. There is no code path that places a broker order.


def _load_dotenv(path: Path):
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if v[:1] in ('"', "'"):                      # quoted: keep everything inside the quotes (incl. '#')
            q = v[0]
            end = v.find(q, 1)
            v = v[1:end] if end > 0 else v[1:]
        else:                                        # unquoted: ' #' or tab-# starts an inline comment
            for sep in (" #", "\t#"):
                i = v.find(sep)
                if i >= 0:
                    v = v[:i]
            v = v.strip()
        out[k.strip()] = v
    return out


class ConfigError(ValueError):
    """A setting has a value the app does not understand. Raised at startup instead of guessing."""


def _choice(name, value, allowed):
    v = (value or "").strip()
    if v not in allowed:
        raise ConfigError("%s=%r is not valid; use one of %s (check .env for typos or trailing text)" % (
            name, value, ", ".join(sorted(allowed))))
    return v


class Config:
    def __init__(self, env: dict = None):
        merged = _load_dotenv(APP_ROOT / ".env")
        merged.update(os.environ if env is None else env)
        g = merged.get
        self.api_key = g("UPSTOX_API_KEY", "")
        self.api_secret = g("UPSTOX_API_SECRET", "")
        self.redirect_uri = g("UPSTOX_REDIRECT_URI", "http://127.0.0.1:8788/auth/callback")
        home = Path(g("HOME", str(Path.home())))
        self.token_file = Path(g("QTN_TOKEN_FILE", str(home / ".quanttrade_next" / "upstox_token.json")))
        self.data_dir = Path(g("QTN_DATA_DIR", str(APP_ROOT / "data")))
        self.db_path = Path(g("QTN_DB", str(self.data_dir / "quanttrade_next.sqlite3")))
        self.host = g("QTN_HOST", "127.0.0.1")
        self.port = int(g("QTN_PORT", "8788"))
        self.universe = _choice("QTN_UNIVERSE", g("QTN_UNIVERSE", "NIFTY500"), {"NIFTY500", "NIFTY_TOTAL_MARKET"})
        self.nifty500_csv_url = g("QTN_NIFTY500_URL", "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv")
        self.niftytotal_csv_url = g("QTN_NIFTYTOTAL_URL", "https://nsearchives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv")
        # Default is the commonly used Upstox BOD path; NOT verified from official docs (link not in page text).
        self.instruments_url = g("QTN_INSTRUMENTS_URL", "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz")
        self.rules_main = Path(g("QTN_RULES_MAIN", str(APP_ROOT / "rules" / "native_v1_main.json")))
        self.rules_shadow = Path(g("QTN_RULES_SHADOW", str(APP_ROOT / "rules" / "native_v1_shadow.json")))
        # Strict Chartink-parity research ledger (never MAIN, never executes). Set QTN_RULES_RESEARCH= to disable.
        _r = g("QTN_RULES_RESEARCH", str(APP_ROOT / "rules" / "chartink_parity_v19_3.json"))
        self.rules_research = Path(_r) if _r else None
        # Paper exit challengers (TREND_RUNNER_CHALLENGER_CONTRACT.md): every *.json in this folder, own ledgers.
        # Set QTN_RULES_CHALLENGERS= (empty) to run without them.
        _c = g("QTN_RULES_CHALLENGERS", str(APP_ROOT / "rules" / "challengers"))
        self.rules_challengers = Path(_c) if _c else None
        # Liquidity extension for EXTENDED-scope shadows only (core NIFTY 500 runners never see it).
        # QTN_EXTENDED_UNIVERSE= (empty) disables it.
        self.extended_universe = g("QTN_EXTENDED_UNIVERSE", "LIQUID_NSE") or None
        self.ext_min_turnover_cr = float(g("QTN_EXT_MIN_TURNOVER_CR", "5"))
        self.ext_min_price = float(g("QTN_EXT_MIN_PRICE", "20"))
        self.ext_sessions = int(g("QTN_EXT_SESSIONS", "5"))
        self.provider = _choice("QTN_PROVIDER", g("QTN_PROVIDER", "upstox"), {"upstox", "fixture"})
        # Optional public-feed context worker: OFF unless the owner sets QTN_NATIVE_CONTEXT_ENABLED=1 (CLAUDE_REVIEW F5).
        self.native_context_enabled = _choice("QTN_NATIVE_CONTEXT_ENABLED", g("QTN_NATIVE_CONTEXT_ENABLED", "0"), {"0", "1"}) == "1"
        # INDEX_BARS_V1 (25 Nov 2026): persist 1m bars of the subscribed NSE_INDEX keys into candles_1m with
        # source='index_feed' (research capture for LEARN_V1_1). OFF by default; never read by any trading path.
        self.index_bars_enabled = _choice("QTN_INDEX_BARS", g("QTN_INDEX_BARS", "0"), {"0", "1"}) == "1"
        # Parallel provisional paper experiment; never enables broker execution or changes Main.
        self.core_paper_enabled = _choice("QTN_CORE_PAPER_ENABLED", g("QTN_CORE_PAPER_ENABLED", "1"), {"0", "1"}) == "1"

        # Authentication is an EXPLICIT choice (never switched silently):
        #   analytics - read-only Upstox Analytics Token (1-year validity, GET market-data APIs only, no orders)
        #   oauth     - standard daily login at /auth/login (token expires ~03:30 IST next day)
        self.auth_mode = _choice("QTN_AUTH_MODE", g("QTN_AUTH_MODE", "oauth").strip().lower(), {"oauth", "analytics"})
        self.analytics_token = g("UPSTOX_ANALYTICS_TOKEN", "")
        self.analytics_token_file = Path(g("QTN_ANALYTICS_TOKEN_FILE", str(home / ".quanttrade_next" / "analytics_token")))
        self.analytics_generated = g("UPSTOX_ANALYTICS_TOKEN_GENERATED", "")  # YYYY-MM-DD, optional metadata
        # Sent on every Upstox REST call and the feed handshake (urllib's default UA is blocked: Cloudflare 1010).
        self.http_user_agent = g("QTN_HTTP_USER_AGENT", "") or "QuantTradeNext/0.1 (paper-research; Python)"
        self.stale_after_s = float(g("QTN_STALE_AFTER_S", "90"))
        # Exit protection for open positions before the universe warm-up completes (qtn/desk.py protective_step).
        # Off by default: a separate engineering identity, enabled only by the owner.
        self.protect_during_warmup = g("QTN_PROTECT_DURING_WARMUP", "0") == "1"
        # TIMING-TRACE-V1 (18 Nov 2026, Astra ROUND2 section 2): bounded diagnostic timing trace. Off by default; it never
        # changes prices, quantities or rules. Daily byte cap; drops are counted, never blocking.
        self.timing_trace_enabled = g("QTN_TIMING_TRACE_ENABLED", "0") == "1"
        self.timing_trace_max_bytes = int(g("QTN_TIMING_TRACE_MAX_BYTES", "50000000"))
        self.feed_mode = _choice("QTN_FEED_MODE", g("QTN_FEED_MODE", "full"), {"full", "ltpc"})  # full needed for atp/vtt
        # Frozen convention: qty = Chartink "Daily buy avg qty", fallback 100. That field is UNAVAILABLE from
        # Upstox, so every native paper entry uses the fallback quantity (recorded as quantity_source=fallback_100).
        self.paper_fallback_qty = int(g("QTN_PAPER_FALLBACK_QTY", "100"))

        # HOSTED-NATIVE-V1 (21 Nov 2026, owner direction). Every item is a named variant, OFF by default; the hosted
        # container turns them on in deploy/app.env. None of them changes a rule, quantity, entry or exit.
        #   QTN_ACCESS=PASSCODE_V1      shared viewer passcode + separate owner passcode in front of every page/API
        #   QTN_UI_FOCUS=CORE_FOCUS_V1  dashboard opens on Core Gems (display only)
        #   QTN_DAILY_LEARN=DAILY_LEARN_V1        after EOD: write data/learn/<day>.json (copied booked values)
        #   QTN_DATA_RETENTION=DATA_RETENTION_V1  after a VERIFIED learn file: prune raw evaluation rows of old sessions
        self.access_mode = _choice("QTN_ACCESS", g("QTN_ACCESS", "OFF"), {"OFF", "PASSCODE_V1"})
        self.access_passcode = g("QTN_ACCESS_PASSCODE", "")
        self.owner_passcode = g("QTN_OWNER_PASSCODE", "")
        self.session_secret = g("QTN_SESSION_SECRET", "")
        self.ui_focus = _choice("QTN_UI_FOCUS", g("QTN_UI_FOCUS", "OFF"), {"OFF", "CORE_FOCUS_V1"})
        self.daily_learn = _choice("QTN_DAILY_LEARN", g("QTN_DAILY_LEARN", "OFF"), {"OFF", "DAILY_LEARN_V1"})
        self.data_retention = _choice("QTN_DATA_RETENTION", g("QTN_DATA_RETENTION", "OFF"), {"OFF", "DATA_RETENTION_V1"})
        self.retention_sessions = int(g("QTN_RETENTION_SESSIONS", "5"))
        self.retention_candle_sessions = int(g("QTN_RETENTION_CANDLE_SESSIONS", "10"))
        if self.retention_sessions < 2 or self.retention_candle_sessions < self.retention_sessions:
            raise ConfigError("QTN_RETENTION_SESSIONS must be >= 2 and QTN_RETENTION_CANDLE_SESSIONS >= it")
        self.learn_dir = Path(g("QTN_LEARN_DIR", str(self.data_dir / "learn")))
        # INDEX_OPTIONS_PAPER_V1 (26 Nov 2026, design docs/research/2026-11-26/INDEX_OPTIONS_PAPER_V1.md): paper-only
        # index options arm with its own ledger. OFF by default; switched on only after owner approval.
        self.index_options_paper = _choice("QTN_INDEX_OPTIONS_PAPER", g("QTN_INDEX_OPTIONS_PAPER", "OFF"),
                                           {"OFF", "INDEX_OPTIONS_PAPER_V1"})
        self.index_options_underlyings = g("QTN_INDEX_OPTIONS_UNDERLYINGS", "NIFTY,BANKNIFTY")

    @property
    def has_app_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def redacted(self) -> dict:
        return {"api_key": ("set" if self.api_key else "missing"), "api_secret": ("set" if self.api_secret else "missing"),
                "redirect_uri": self.redirect_uri, "token_file": str(self.token_file), "db": str(self.db_path),
                "port": self.port, "universe": self.universe, "provider": self.provider, "auth_mode": self.auth_mode,
                "analytics_token": "set" if (self.analytics_token or self.analytics_token_file.exists()) else "missing",
                "instruments_url": self.instruments_url, "live_broker_execution": LIVE_BROKER_EXECUTION}
