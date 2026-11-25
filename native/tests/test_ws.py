import base64
import hashlib
import json
import socket
import struct
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from qtn import proto  # noqa: E402
from qtn.ws import GUID, WebSocket  # noqa: E402


def serve(sock, received):
    # 1st connection: redirect; 2nd: upgrade, read one client frame, send ping + binary feed frame
    for n in range(2):
        c, _ = sock.accept()
        data = b""
        while b"\r\n\r\n" not in data:
            data += c.recv(4096)
        head = data.decode()
        if n == 0:
            port = sock.getsockname()[1]
            c.sendall(("HTTP/1.1 302 Found\r\nLocation: ws://127.0.0.1:%d/authorized?x=1\r\n\r\n" % port).encode())
            c.close()
            continue
        received["path"] = head.split()[1]
        received["auth"] = [l for l in head.split("\r\n") if l.lower().startswith("authorization")]
        key = [l.split(": ")[1] for l in head.split("\r\n") if l.lower().startswith("sec-websocket-key")][0]
        acc = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
        b1, b2 = c.recv(2)
        n_ = b2 & 0x7F
        if n_ == 126:
            n_ = struct.unpack(">H", c.recv(2))[0]
        mask = c.recv(4)
        payload = b""
        while len(payload) < n_:
            payload += c.recv(n_ - len(payload))
        received["frame"] = bytes(x ^ mask[i % 4] for i, x in enumerate(payload))
        received["opcode"] = b1 & 0x0F
        c.sendall(bytes([0x89, 0]))  # ping
        msg = proto.encode_full_feed_response("NSE_EQ|K", 10.0, 1760600000000, 5, 9.9, 9.5)
        c.sendall(bytes([0x82, 126]) + struct.pack(">H", len(msg)) + msg)
        received["pong"] = c.recv(2)
        c.close()


class TestWS(unittest.TestCase):
    def test_redirect_handshake_frames(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(2)
        got = {}
        t = threading.Thread(target=serve, args=(s, got), daemon=True)
        t.start()
        ws = WebSocket.connect("ws://127.0.0.1:%d/v3/feed" % s.getsockname()[1], {"Authorization": "Bearer T"})
        ws.send(json.dumps({"method": "sub"}).encode(), 0x2)
        op, payload = ws.recv()
        self.assertEqual(op, 0x2)
        self.assertEqual(proto.decode_feed_response(payload)["feeds"]["NSE_EQ|K"]["ltpc"]["ltp"], 10.0)
        t.join(5)
        self.assertEqual(got["path"], "/authorized?x=1")
        self.assertEqual(got["opcode"], 0x2)
        self.assertEqual(json.loads(got["frame"]), {"method": "sub"})
        self.assertEqual(got["pong"][0], 0x8A)
        ws.close()
        s.close()


if __name__ == "__main__":
    unittest.main()
