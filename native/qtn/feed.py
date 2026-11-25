"""Upstox Market Data Feed V3 client: subscribe, decode, normalize, reconnect. READ-ONLY.

Normalized quote: {key, ltp, ltt (aware IST), recv (aware IST), cp, atp, vtt, day_open, day_high, day_low,
                   i1: [ {start, open, high, low, close, vol}... ], tbq, tsq, source}
Health: per-connection last message time, reconnect count, decode errors, duplicate frames, clock skew
(local receive time - exchange ltt), subscription acknowledgements (first snapshot containing the key).
"""
from __future__ import annotations

import json
import logging
import random
import socket
import threading
import time
import uuid
from datetime import datetime

from . import proto
from .timeutil import IST, UTC
from .ws import WebSocket, WSError

log = logging.getLogger("qtn.feed")
FEED_URL = "wss://api.upstox.com/v3/feed/market-data-feed"
SUB_CHUNK = 100  # instrument keys per subscribe frame


def normalize(key: str, f: dict, recv: datetime) -> dict:
    l = f.get("ltpc") or {}
    q = {"key": key, "ltp": l.get("ltp"), "cp": l.get("cp"), "ltq": l.get("ltq"),
         "ltt": datetime.fromtimestamp(l["ltt"] / 1000.0, UTC).astimezone(IST) if l.get("ltt") else None,
         "recv": recv, "atp": f.get("atp"), "vtt": f.get("vtt"), "tbq": f.get("tbq"), "tsq": f.get("tsq"),
         "source": "upstox_v3_" + f.get("kind", "?"), "i1": []}
    for o in f.get("ohlc", []) or []:
        iv = (o.get("interval") or "").lower()
        if iv == "1d":
            q.update(day_open=o.get("open"), day_high=o.get("high"), day_low=o.get("low"))
        elif iv == "i1" and o.get("ts"):
            q["i1"].append({"start": datetime.fromtimestamp(o["ts"] / 1000.0, UTC).astimezone(IST), "open": o.get("open"),
                            "high": o.get("high"), "low": o.get("low"), "close": o.get("close"), "vol": o.get("vol")})
    if q["atp"] == 0:
        q["atp"] = None
    return q


class FeedClient(threading.Thread):
    def __init__(self, client, keys, on_quote, mode="full", on_state=None):
        super().__init__(daemon=True, name="upstox-feed")
        self.client = client
        self.keys = list(dict.fromkeys(keys))
        self.on_quote = on_quote
        self.on_state = on_state or (lambda s: None)
        self.mode = mode
        self.stop_flag = threading.Event()
        self.health = {"state": "STARTING", "connected": False, "last_message_utc": None, "messages": 0,
                       "reconnects": 0, "decode_errors": 0, "duplicates": 0, "acknowledged": 0,
                       "subscribed": len(self.keys), "market_status": None, "max_skew_s": None, "last_error": None,
                       # 2026-10-27: skew only from plausible same-day exchange times; unknown times are counted, not
                       # measured. In-session gaps and reconnects are recorded and logged (the 11:21 gap left no line).
                       "ltt_unknown": 0, "ltt_future": 0, "quotes_accepted": 0, "last_quote_recv_utc": None,
                       "max_dispatch_ms": None, "longest_gap_s": None, "gaps": []}
        self.gap_alert_s = 60
        self._last_data_recv = None
        self.idle_timeout_s = 45
        self._acked = set()
        self._last_frame = None
        self.ws = None
        # TIMING-TRACE-V1 (off unless the app attaches an enabled trace): read/handler/dispatch timings per frame
        self.trace = None
        self.trace_keys = ()            # set, or callable returning the held instrument keys
        self._frame_id = 0
        self._read_marks = None
        self._prior_frame = None        # (handle_started_ns, handle_end_ns) of the previous decoded frame

    @staticmethod
    def in_session(now=None):
        from .timeutil import session_bounds
        now = now or datetime.now(IST)
        open_, close = session_bounds(now.date())
        return now.weekday() < 5 and open_ <= now < close

    def update_keys(self, keys):
        new = [k for k in keys if k not in self.keys]
        self.keys.extend(new)
        self.health["subscribed"] = len(self.keys)
        if new and self.ws and not self.ws.closed:
            self._subscribe(new)

    def _subscribe(self, keys):
        for i in range(0, len(keys), SUB_CHUNK):
            frame = {"guid": uuid.uuid4().hex, "method": "sub",
                     "data": {"mode": self.mode, "instrumentKeys": keys[i:i + SUB_CHUNK]}}
            self.ws.send(json.dumps(frame).encode(), 0x2)  # Upstox expects binary frames carrying JSON

    def stop(self):
        self.stop_flag.set()
        if self.ws:
            self.ws.close()

    def run(self):
        backoff = 1.0
        while not self.stop_flag.is_set():
            try:
                token = self.client.access_token()
                self.health["state"] = "CONNECTING"
                self.on_state("CONNECTING")
                try:
                    self.ws = WebSocket.connect(FEED_URL, {"Authorization": "Bearer " + token, "Accept": "*/*",
                                                           "User-Agent": self.client.cfg.http_user_agent})
                except WSError as e:
                    if "HTTP 401" in str(e):              # only 401 means the token itself is bad
                        from .upstox import AuthRequired
                        raise AuthRequired("feed handshake rejected (%s): token expired/revoked; log in again" % e)
                    if "HTTP 403" in str(e):              # edge/permission block: keep the token, back off and retry
                        raise WSError("feed handshake forbidden (HTTP 403): edge block or feed not enabled for this "
                                      "app/account; token kept, retrying with backoff")
                    raise
                self.ws.sock.settimeout(self.idle_timeout_s)   # a silent socket is detected, not waited on forever
                self.health.update(connected=True, state="SUBSCRIBING", last_error=None)
                self._subscribe(self.keys)
                got_data = False
                while not self.stop_flag.is_set():
                    tr = self.trace if self.trace is not None and self.trace.enabled else None
                    rs = tr.mono() if tr else None
                    try:
                        op, payload = self.ws.recv()
                        if tr:
                            self._note_read(rs, tr.mono())
                    except socket.timeout:
                        if self.in_session():
                            raise WSError("no feed message for %ds during market hours (feed hang)" % self.idle_timeout_s)
                        continue                         # quiet after hours is normal
                    if op == 0x8:
                        raise WSError("server closed feed")
                    if op != 0x2:
                        continue
                    if not got_data:
                        got_data = True
                        backoff = 1.0                    # reset backoff only after real data, never on bare connect
                    self._handle(payload)
            except Exception as e:  # network, auth, protocol
                name = type(e).__name__
                self.health.update(connected=False, last_error="%s: %s" % (name, str(e)[:200]))
                self.health["state"] = "AUTH REQUIRED" if name == "AuthRequired" else "FEED ERROR"
                self.on_state(self.health["state"])
                if name == "AuthRequired":
                    if "handshake rejected" in str(e):     # server said the token is bad
                        if self.client.cfg.auth_mode == "analytics":
                            self.client._analytics_rejected = True
                        else:
                            self.client.tokens.clear()
                    self.stop_flag.wait(15)               # only re-checks the local token file; no network storm
                    continue
                self.health["reconnects"] += 1
                delay = backoff * (1 + random.uniform(0, 0.25))   # 1, 2, 4 ... 60 s with jitter: no retry storm
                self.health["next_retry_s"] = round(delay, 1)
                log.warning("feed error (reconnect #%d in %.1fs): %s", self.health["reconnects"], delay,
                            self.health["last_error"])
                self.stop_flag.wait(delay)
                backoff = min(backoff * 2, 60)
            finally:
                if self.ws:
                    self.ws.close()

    def _note_read(self, started_ns, returned_ns):
        """Read-return time of the websocket frame (app read returned; NOT physical packet arrival)."""
        self._read_marks = (started_ns, returned_ns)

    def _handle(self, payload: bytes, recv: datetime = None):
        recv = recv or datetime.now(IST)
        tr = self.trace if self.trace is not None and self.trace.enabled else None
        if tr:
            h0 = tr.mono()
            reads, self._read_marks = self._read_marks, None
            held_keys = self.trace_keys() if callable(self.trace_keys) else self.trace_keys
            held, disp_total, disp_max = [], 0, 0
        if payload == self._last_frame:
            self.health["duplicates"] += 1
            return
        self._last_frame = payload
        try:
            msg = proto.decode_feed_response(payload)
        except proto.DecodeError as e:
            self.health["decode_errors"] += 1
            self.health["last_error"] = "decode: %s" % e
            return
        if tr:
            d1 = tr.mono()
        self.health["messages"] += 1
        self.health["last_message_utc"] = recv.astimezone(UTC).isoformat(timespec="seconds")
        prev, self._last_data_recv = self._last_data_recv, recv
        if prev is not None and self.in_session(prev) and self.in_session(recv):
            gap = (recv - prev).total_seconds()
            if gap > self.gap_alert_s:
                self.health["longest_gap_s"] = max(self.health["longest_gap_s"] or 0, round(gap, 1))
                self.health["gaps"] = (self.health["gaps"] + [{"from": prev.isoformat(timespec="seconds"),
                                                               "to": recv.isoformat(timespec="seconds"),
                                                               "seconds": round(gap, 1)}])[-20:]
                log.warning("in-session feed gap %.0fs (%s -> %s); connected=%s reconnects=%d", gap,
                            prev.isoformat(timespec="seconds"), recv.isoformat(timespec="seconds"),
                            self.health["connected"], self.health["reconnects"])
        if msg.get("market_info"):
            self.health["market_status"] = msg["market_info"].get("NSE_EQ")
        if msg["type"] in ("initial_feed", "live_feed"):
            self.health["state"] = "STREAMING"
        for key, f in msg["feeds"].items():
            if key not in self._acked:
                self._acked.add(key)
                self.health["acknowledged"] = len(self._acked)
            q = normalize(key, f, recv)
            if q["ltt"] is not None:
                skew = (recv - q["ltt"]).total_seconds()
                if q["ltt"].date() != recv.date():
                    self.health["ltt_unknown"] += 1      # placeholder (~1980) or previous-session trade: not a skew
                elif skew < -5:
                    self.health["ltt_future"] += 1
                elif self.health["max_skew_s"] is None or skew > self.health["max_skew_s"]:
                    self.health["max_skew_s"] = round(skew, 2)
            q["feed_type"] = msg["type"]
            t0 = time.perf_counter()
            if tr:
                b_ns = tr.mono()
            self.on_quote(q)
            if tr:
                e_ns = tr.mono()
                disp_total += e_ns - b_ns
                disp_max = max(disp_max, e_ns - b_ns)
                if key in held_keys:
                    held.append({"key": key, "ltt": q["ltt"].isoformat() if q.get("ltt") else None,
                                 "dispatch_begin_ns": b_ns, "dispatch_end_ns": e_ns})
            ms_ = (time.perf_counter() - t0) * 1000
            if self.health["max_dispatch_ms"] is None or ms_ > self.health["max_dispatch_ms"]:
                self.health["max_dispatch_ms"] = round(ms_, 2)
            self.health["quotes_accepted"] += 1
            self.health["last_quote_recv_utc"] = recv.astimezone(UTC).isoformat(timespec="seconds")
        if tr:
            end = tr.mono()
            prior, self._prior_frame = self._prior_frame, (h0, end)
            self._frame_id += 1
            read_wait = (reads[1] - reads[0]) if reads else None
            prior_proc = (prior[1] - prior[0]) if prior else None
            hint = None
            if prior_proc is not None and read_wait is not None and prior_proc >= 1_000_000_000 and read_wait < 1_000_000:
                hint = "PRIOR_FRAME_PROCESSING_THEN_IMMEDIATE_READ"     # consistent with a locally buffered backlog
            tr.emit("frame", frame_id=self._frame_id, recv=recv.isoformat(), msg_type=msg.get("type"),
                    read_started_ns=reads[0] if reads else None, read_returned_ns=reads[1] if reads else None,
                    read_wait_ns=read_wait, handle_started_ns=h0, decode_end_ns=d1, handle_end_ns=end,
                    n_quotes=len(msg["feeds"]), dispatch_total_ns=disp_total, dispatch_max_ns=disp_max, held=held,
                    prior_frame_end_ns=prior[1] if prior else None, prior_frame_processing_ns=prior_proc,
                    local_delay_hint=hint,
                    note="read_return_is_not_packet_arrival; recv is stamped at handler entry for every quote in the frame")
