"""Minimal protobuf wire-format decoder for Upstox MarketDataFeedV3 (no protobuf dependency).

Field numbers follow upstox/upstox-python `MarketDataFeedV3.proto` (SDK v2.30.0):
  FeedResponse{type=1 enum, feeds=2 map<string,Feed>, currentTs=3 int64, marketInfo=4}
  Feed{oneof ltpc=1 LTPC, fullFeed=2 FullFeed, firstLevelWithGreeks=3; requestMode=4 enum}
  FullFeed{oneof marketFF=1 MarketFullFeed, indexFF=2 IndexFullFeed}
  MarketFullFeed{ltpc=1, marketLevel=2, optionGreeks=3, marketOHLC=4, atp=5 double, vtt=6 int64,
                 oi=7 double, iv=8 double, tbq=9 double, tsq=10 double}
  IndexFullFeed{ltpc=1, marketOHLC=2}
  LTPC{ltp=1 double, ltt=2 int64, ltq=3 int64, cp=4 double}
  MarketLevel{bidAskQuote=1 repeated Quote}; Quote{bidQ=1 int64, bidP=2 double, askQ=3 int64, askP=4 double}
  MarketOHLC{ohlc=1 repeated OHLC}; OHLC{interval=1 string, open=2, high=3, low=4, close=5 double,
                                        vol=6 int64, ts=7 int64}
  MarketInfo{segmentStatus=1 map<string, MarketStatus enum>}
Unknown fields are skipped, so additive upstream schema changes do not break decoding.
"""
from __future__ import annotations

import struct

FEED_TYPES = {0: "initial_feed", 1: "live_feed", 2: "market_info"}
MARKET_STATUS = {0: "PRE_OPEN_START", 1: "PRE_OPEN_END", 2: "NORMAL_OPEN", 3: "NORMAL_CLOSE",
                 4: "CLOSING_START", 5: "CLOSING_END"}
REQUEST_MODES = {0: "ltpc", 1: "full_d5", 2: "option_greeks", 3: "full_d30"}


class DecodeError(ValueError):
    pass


def _varint(buf: bytes, i: int):
    shift = 0
    out = 0
    while True:
        if i >= len(buf):
            raise DecodeError("truncated varint")
        b = buf[i]
        i += 1
        out |= (b & 0x7F) << shift
        if not b & 0x80:
            return out, i
        shift += 7
        if shift > 70:
            raise DecodeError("varint too long")


def _signed64(v: int) -> int:
    return v - (1 << 64) if v >= (1 << 63) else v


def fields(buf: bytes):
    """Yield (field_number, wire_type, value). LEN values are bytes; I64 values are raw 8 bytes."""
    i = 0
    n = len(buf)
    while i < n:
        key, i = _varint(buf, i)
        fno, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 1:
            if i + 8 > n:
                raise DecodeError("truncated fixed64")
            v = buf[i:i + 8]
            i += 8
        elif wt == 2:
            ln, i = _varint(buf, i)
            if i + ln > n:
                raise DecodeError("truncated length-delimited")
            v = buf[i:i + ln]
            i += ln
        elif wt == 5:
            if i + 4 > n:
                raise DecodeError("truncated fixed32")
            v = buf[i:i + 4]
            i += 4
        else:
            raise DecodeError("unsupported wire type %d" % wt)
        yield fno, wt, v


def _dbl(wt, v):
    if wt == 1:
        return struct.unpack("<d", v)[0]
    if wt == 5:
        return struct.unpack("<f", v)[0]
    raise DecodeError("expected double")


def _i64(wt, v):
    if wt != 0:
        raise DecodeError("expected varint")
    return _signed64(v)


def decode_ltpc(buf):
    out = {}
    for f, wt, v in fields(buf):
        if f == 1:
            out["ltp"] = _dbl(wt, v)
        elif f == 2:
            out["ltt"] = _i64(wt, v)
        elif f == 3:
            out["ltq"] = _i64(wt, v)
        elif f == 4:
            out["cp"] = _dbl(wt, v)
    return out


def decode_quote(buf):
    out = {}
    names = {1: "bidQ", 2: "bidP", 3: "askQ", 4: "askP"}
    for f, wt, v in fields(buf):
        if f in (1, 3):
            out[names[f]] = _i64(wt, v)
        elif f in (2, 4):
            out[names[f]] = _dbl(wt, v)
    return out


def decode_ohlc(buf):
    out = {}
    for f, wt, v in fields(buf):
        if f == 1:
            out["interval"] = v.decode("utf-8", "replace")
        elif f in (2, 3, 4, 5):
            out[{2: "open", 3: "high", 4: "low", 5: "close"}[f]] = _dbl(wt, v)
        elif f == 6:
            out["vol"] = _i64(wt, v)
        elif f == 7:
            out["ts"] = _i64(wt, v)
    return out


def _repeated(buf, fno, fn):
    return [fn(v) for f, wt, v in fields(buf) if f == fno and wt == 2]


def decode_market_full(buf):
    out = {}
    for f, wt, v in fields(buf):
        if f == 1:
            out["ltpc"] = decode_ltpc(v)
        elif f == 2:
            out["depth"] = _repeated(v, 1, decode_quote)
        elif f == 4:
            out["ohlc"] = _repeated(v, 1, decode_ohlc)
        elif f == 5:
            out["atp"] = _dbl(wt, v)
        elif f == 6:
            out["vtt"] = _i64(wt, v)
        elif f == 7:
            out["oi"] = _dbl(wt, v)
        elif f == 9:
            out["tbq"] = _dbl(wt, v)
        elif f == 10:
            out["tsq"] = _dbl(wt, v)
    return out


def decode_index_full(buf):
    out = {}
    for f, wt, v in fields(buf):
        if f == 1:
            out["ltpc"] = decode_ltpc(v)
        elif f == 2:
            out["ohlc"] = _repeated(v, 1, decode_ohlc)
    return out


def decode_feed(buf):
    out = {}
    for f, wt, v in fields(buf):
        if f == 1:
            out["kind"] = "ltpc"
            out["ltpc"] = decode_ltpc(v)
        elif f == 2:
            for g, _wt, w in fields(v):
                if g == 1:
                    out["kind"] = "market_full"
                    out.update(decode_market_full(w))
                elif g == 2:
                    out["kind"] = "index_full"
                    out.update(decode_index_full(w))
        elif f == 4 and wt == 0:
            out["request_mode"] = REQUEST_MODES.get(v, str(v))
    return out


def _map_entry(buf):
    k = val = None
    for f, wt, v in fields(buf):
        if f == 1:
            k = v.decode("utf-8", "replace")
        elif f == 2:
            val = (wt, v)
    return k, val


def decode_feed_response(buf: bytes) -> dict:
    # proto3 never serializes an enum's zero value: a frame with no type field IS initial_feed (0)
    out = {"type": FEED_TYPES[0], "feeds": {}, "current_ts": None, "market_info": None}
    for f, wt, v in fields(buf):
        if f == 1 and wt == 0:
            out["type"] = FEED_TYPES.get(v, str(v))
        elif f == 2 and wt == 2:
            k, val = _map_entry(v)
            if k is not None and val is not None:
                out["feeds"][k] = decode_feed(val[1])
        elif f == 3:
            out["current_ts"] = _i64(wt, v)
        elif f == 4 and wt == 2:
            segs = {}
            for g, _wt, w in fields(v):
                if g == 1:
                    k, val = _map_entry(w)
                    if k is not None and val is not None:
                        segs[k] = MARKET_STATUS.get(val[1], str(val[1]))
            out["market_info"] = segs
    return out


# ---- encoder (tests/fixtures only) ----

def _enc_varint(n: int) -> bytes:
    if n < 0:
        n += 1 << 64
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def enc_field(fno: int, value) -> bytes:
    if isinstance(value, float):
        return _enc_varint(fno << 3 | 1) + struct.pack("<d", value)
    if isinstance(value, int):
        return _enc_varint(fno << 3) + _enc_varint(value)
    if isinstance(value, str):
        value = value.encode()
    return _enc_varint(fno << 3 | 2) + _enc_varint(len(value)) + value


def encode_full_feed_response(key: str, ltp: float, ltt_ms: int, vtt: int, atp: float, cp: float,
                              ohlc_1d=None, current_ts: int = 0, live: bool = True) -> bytes:
    ltpc = enc_field(1, float(ltp)) + enc_field(2, int(ltt_ms)) + enc_field(3, 1) + enc_field(4, float(cp))
    mff = enc_field(1, ltpc) + enc_field(5, float(atp)) + enc_field(6, int(vtt))
    if ohlc_1d:
        o, h, l, c = ohlc_1d
        bar = enc_field(1, "1d") + enc_field(2, float(o)) + enc_field(3, float(h)) + enc_field(4, float(l)) \
            + enc_field(5, float(c)) + enc_field(6, int(vtt)) + enc_field(7, int(ltt_ms))
        mff += enc_field(4, enc_field(1, bar))
    feed = enc_field(2, enc_field(1, mff)) + enc_field(4, 1)
    entry = enc_field(1, key) + enc_field(2, feed)
    return enc_field(1, 1 if live else 0) + enc_field(2, entry) + enc_field(3, int(current_ts))
