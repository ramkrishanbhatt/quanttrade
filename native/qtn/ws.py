"""Minimal RFC 6455 WebSocket client (stdlib only, TLS verified, follows HTTP redirects).

Only what the Upstox V3 feed needs: client-masked binary/text frames, ping/pong, close, fragmentation.
TLS certificate verification is ALWAYS on (the official SDK disables it; we deliberately do not).
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WSError(OSError):
    pass


class WebSocket:
    def __init__(self, sock):
        self.sock = sock
        self._buf = b""
        self.closed = False

    # --- connection ---
    @classmethod
    def connect(cls, url: str, headers: dict = None, timeout: float = 15.0, max_redirects: int = 3,
                ssl_context: ssl.SSLContext = None):
        headers = dict(headers or {})
        for _ in range(max_redirects + 1):
            parts = urlsplit(url)
            secure = parts.scheme in ("wss", "https")
            host = parts.hostname
            port = parts.port or (443 if secure else 80)
            path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
            raw = socket.create_connection((host, port), timeout=timeout)
            if secure:
                if ssl_context is None:
                    from .upstox import tls_context
                    ssl_context = tls_context()
                ctx = ssl_context
                raw = ctx.wrap_socket(raw, server_hostname=host)
            key = base64.b64encode(os.urandom(16)).decode()
            lines = ["GET %s HTTP/1.1" % path, "Host: %s" % host, "Upgrade: websocket", "Connection: Upgrade",
                     "Sec-WebSocket-Key: %s" % key, "Sec-WebSocket-Version: 13"]
            lines += ["%s: %s" % (k, v) for k, v in headers.items()]
            raw.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            status, resp_headers, rest = cls._read_http_head(raw)
            if status in (301, 302, 303, 307, 308) and resp_headers.get("location"):
                raw.close()
                url = resp_headers["location"]
                continue
            if status != 101:
                raw.close()
                raise WSError("websocket handshake failed: HTTP %s" % status)
            expect = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            if resp_headers.get("sec-websocket-accept") != expect:
                raw.close()
                raise WSError("bad Sec-WebSocket-Accept")
            ws = cls(raw)
            ws._buf = rest
            return ws
        raise WSError("too many redirects")

    @staticmethod
    def _read_http_head(sock):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                raise WSError("connection closed during handshake")
            data += chunk
            if len(data) > 65536:
                raise WSError("handshake header too large")
        head, rest = data.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        try:
            status = int(lines[0].split()[1])
        except (IndexError, ValueError):
            raise WSError("bad status line")
        hdrs = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        return status, hdrs, rest

    # --- framing ---
    def _recv_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                self.closed = True
                raise WSError("connection closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send(self, payload, opcode: int = 0x2):
        if isinstance(payload, str):
            payload = payload.encode()
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv(self):
        """Return (opcode, payload) for the next complete data message; answers pings transparently."""
        msg = b""
        msg_op = None
        while True:
            b1, b2 = self._recv_exact(2)
            fin, op = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b2 & 0x80 else None
            data = self._recv_exact(n) if n else b""
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x9:
                self.send(data, 0xA)
                continue
            if op == 0xA:
                continue
            if op == 0x8:
                self.closed = True
                try:
                    self.send(data[:2], 0x8)
                except OSError:
                    pass
                return 0x8, data
            if op != 0x0:
                msg_op = op
            msg += data
            if fin:
                return msg_op, msg

    def close(self):
        if not self.closed:
            try:
                self.send(struct.pack(">H", 1000), 0x8)
            except OSError:
                pass
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass
