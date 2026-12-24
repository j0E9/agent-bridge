"""Use from anywhere: phone -> relay -> computer. Runs the real relay code with Node.
Run: python tests/test_anywhere.py"""
import hashlib
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HOME = tempfile.mkdtemp()
os.environ["AGENT_BRIDGE_HOME"] = HOME
Path(HOME, "config.json").write_text(json.dumps({"phone_host": "127.0.0.1", "phone_port": 0}))
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import anywhere  # noqa: E402
import bridge  # noqa: E402
import phone  # noqa: E402

P = bridge.PHONE


def wait_for(check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


class Pipe:
    """What the phone does: one connection through the relay, as a socket."""
    def __init__(self, port, room):
        self.s = socket.create_connection(("127.0.0.1", port), 10)
        self.s.sendall((f"GET /phone/{room} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\n\r\n").encode())
        self.f = self.s.makefile("rb")
        self.status = int(self.f.readline().split()[1])
        while self.f.readline().strip():
            pass

    def send(self, data):
        self.s.sendall(anywhere.ws_frame(2, data))

    def read(self):
        head = self.f.read(2)
        if len(head) < 2 or head[0] & 15 == 8:
            return b""
        n = head[1]
        if n > 125:
            n = int.from_bytes(self.f.read(2 if n == 126 else 8), "big")
        return self.f.read(n)

    def close(self):
        self.f.close()
        self.s.close()


class Web:
    """HTTPS to the computer over a Pipe."""
    def __init__(self, port, room):
        self.pipe = Pipe(port, room)
        if self.pipe.status != 101:
            raise OSError(self.pipe.status)
        self.inp, self.out = ssl.MemoryBIO(), ssl.MemoryBIO()
        context = ssl._create_unverified_context()
        self.tls = context.wrap_bio(self.inp, self.out)
        self.do(self.tls.do_handshake)
        self.fingerprint = hashlib.sha256(self.tls.getpeercert(True)).hexdigest()

    def do(self, step, *args):
        while True:
            try:
                result = step(*args)
            except ssl.SSLWantReadError:
                result = None
            if self.out.pending:
                data = self.out.read()
                for i in range(0, len(data), 16384):  # as the phone does
                    self.pipe.send(data[i:i + 16384])
            if result == b"":
                raise EOFError  # the computer closed the connection
            if result is not None or step == self.tls.do_handshake and self.tls.version() and self.tls.cipher():
                return result
            data = self.pipe.read()
            if not data:
                raise EOFError
            self.inp.write(data)

    def ask(self, method, path, body=None, token=""):
        data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
        self.do(self.tls.write, (f"{method} {path} HTTP/1.1\r\nHost: x\r\nCookie: agent_bridge={token}\r\n"
                                 f"Content-Length: {len(data)}\r\n\r\n").encode() + data)
        got = b""
        while b"\r\n\r\n" not in got:
            got += self.do(self.tls.read, 65536)
        head, _, rest = got.partition(b"\r\n\r\n")
        size = next(int(h.split(b":")[1]) for h in head.split(b"\r\n") if h.lower().startswith(b"content-length"))
        while len(rest) < size:
            rest += self.do(self.tls.read, 65536)
        return int(head.split()[1]), rest


@unittest.skipUnless(shutil.which("node"), "needs Node.js")
class Anywhere(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.local = bridge.Server(("127.0.0.1", 0), bridge.Handler)
        threading.Thread(target=cls.local.serve_forever, daemon=True).start()
        cls.start_relay()

    @classmethod
    def start_relay(cls, port=0):
        cls.node = subprocess.Popen(["node", str(HERE / "relay_server.mjs"), str(port)], stdout=subprocess.PIPE, text=True)
        cls.port = int(cls.node.stdout.readline())

    @classmethod
    def stop_relay(cls):
        cls.node.kill()
        cls.node.wait()
        cls.node.stdout.close()

    @classmethod
    def tearDownClass(cls):
        P.stop()
        cls.stop_relay()
        cls.local.shutdown()
        cls.local.server_close()

    def api(self, data=None):
        c = http.client.HTTPConnection("127.0.0.1", self.local.server_address[1], timeout=10)
        c.request("POST" if data else "GET", "/api/phone", json.dumps(data) if data else None)
        r = c.getresponse()
        body = json.loads(r.read())
        c.close()
        return r.status, body

    def connect(self):
        status, s = self.api({"action": "relay", "address": f"http://127.0.0.1:{self.port}/"})
        self.assertEqual(status, 200, s)
        self.assertTrue(wait_for(lambda: self.api()[1]["relay"]["connected"]), self.api()[1]["relay"])
        return P.tunnel.room

    def test_phone_pairs_and_works_through_the_relay(self):
        room = self.connect()
        s = self.api({"action": "connect"})[1]
        self.assertIn(f"http://127.0.0.1:{self.port}/{room}", s["addresses"])
        web = Web(self.port, room)
        self.assertEqual(web.fingerprint, P.fingerprint)
        self.assertEqual(web.ask("GET", "/api/projects")[0], 401)  # the relay alone lets nobody in
        web = Web(self.port, room)
        nonce = "ab" * 16
        status, body = web.ask("POST", "/phone/pair", {
            "name": "Phone", "nonce": nonce, "proof": phone.proof(P.code, "phone", web.fingerprint, nonce)})
        self.assertEqual(status, 200)
        token = json.loads(body)["token"]
        status, page = web.ask("GET", "/", token=token)  # a big answer, on the same connection
        self.assertEqual((status, page), (200, (HERE.parent / "ui.html").read_bytes()))
        status, body = web.ask("GET", "/phone/where", token=token)
        self.assertIn(f"/{room}", json.loads(body)["addresses"][-1])
        # A large file, more than the relay's pieces and the waiting room of a connection
        bridge.write_project({"id": "photos", "name": "t", "path": HOME, "messages": [], "sessions": {}})
        big = os.urandom(9_000_000)
        status, body = web.ask("POST", "/api/projects/photos/files?name=big.bin", big, token)
        self.assertEqual((status, json.loads(body)["size"]), (200, len(big)))
        self.assertEqual(bridge.FILES.path("photos", json.loads(body)["id"]).read_bytes(), big)
        self.assertEqual(web.ask("POST", "/api/phone", {"action": "relay", "address": ""}, token)[0], 403)
        # Several connections at once, each with its own data
        results = []
        jobs = [threading.Thread(target=lambda: results.append(Web(self.port, room).ask("GET", "/", token=token)[1] == page))
                for _ in range(8)]
        for j in jobs:
            j.start()
        for j in jobs:
            j.join(30)
        self.assertEqual(results, [True] * 8)

    def test_strangers_are_refused(self):
        room = self.connect()
        for path in ("0" * 32, room[:-1], room + "0", ""):
            p = Pipe(self.port, path)
            p.close()
            self.assertEqual(p.status, 404, path)
        other = anywhere.Tunnel(P.tunnel.address, "1" * 64, ("127.0.0.1", 1), ssl.create_default_context)
        other.start()
        self.assertTrue(wait_for(lambda: "another computer" in other.error))
        other.stop()
        self.assertTrue(P.tunnel.connected)

    def test_reconnects_and_turns_off(self):
        room = self.connect()
        port = self.port
        self.stop_relay()
        self.assertTrue(wait_for(lambda: not P.tunnel.connected and P.tunnel.error))
        self.start_relay(port)
        self.assertTrue(wait_for(lambda: P.tunnel.connected, 30))
        self.assertEqual(P.tunnel.room, room)
        pipe = Pipe(self.port, room)
        self.api({"action": "off"})
        self.assertEqual(pipe.read(), b"")  # open connections end too
        pipe.close()
        self.assertTrue(wait_for(lambda: self.closed_status(room) == 503))

    def closed_status(self, room):
        p = Pipe(self.port, room)
        p.close()
        return p.status

    def test_addresses(self):
        for text, want in (("https://A-b.c.workers.dev/", "a-b.c.workers.dev"), ("a.b", "a.b"), ("a.b:8443", "a.b:8443")):
            self.assertEqual(anywhere.clean_address(text), want)
        for bad in ("", "relay", "http://a.b", "a.b/c", "a.b\r\nX: y", "ftp://a.b", "user@a.b"):
            with self.assertRaises(ValueError, msg=bad):
                anywhere.clean_address(bad)
        self.assertEqual(self.api({"action": "relay", "address": "http://a.b"})[0], 400)


if __name__ == "__main__":
    unittest.main()
