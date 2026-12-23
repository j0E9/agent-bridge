"""Use from anywhere: reaches the phone through a small relay on the internet (see relay/).

This computer calls out to the relay and stays connected, so nothing on it is open to the
internet. The relay passes a phone's connection on to the normal phone access server. That
connection is encrypted between phone and computer, so the relay can't read it.
"""
import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import struct
import threading
import time

OPEN, DATA, CLOSE = 0, 1, 2
MAX_STREAMS = 64
MAX_FRAME = 1024 * 1024
MAX_WAITING = 4 * 1024 * 1024  # bytes for a connection that doesn't read them
PING_SECONDS = 25


class RelayError(Exception):
    pass


def clean_address(text):
    """"https://name.workers.dev/" -> "name.workers.dev". Plain http only for a relay on this computer (tests)."""
    m = re.fullmatch(r"(https?://)?([a-z0-9-]+(?:\.[a-z0-9-]+)*)(:\d{1,5})?/?", str(text).strip().lower())
    if not m:
        raise ValueError("Paste the relay's address, for example agent-bridge-relay.name.workers.dev")
    scheme, host, port = m[1], m[2], m[3] or ""
    if scheme == "http://":
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("The relay's address must start with https://")
        return scheme + host + port
    if "." not in host:
        raise ValueError("Paste the relay's address, for example agent-bridge-relay.name.workers.dev")
    return host + port


def load_key(file):
    try:
        key = file.read_text(encoding="ascii").strip()
        if re.fullmatch("[0-9a-f]{64}", key):
            return key
    except (OSError, ValueError):
        pass
    key = secrets.token_hex(32)
    file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(key)
    return key


class Tunnel:
    def __init__(self, address, key, target, tls):
        """target: (host, port) of the phone access server. tls: makes the SSL context."""
        self.address, self.target, self.tls = address, target, tls
        # Each relay gets its own secret, so one relay can't use it at another.
        self.secret = hmac.new(key.encode(), address.encode(), hashlib.sha256).hexdigest()
        self.room = hashlib.sha256(self.secret.encode()).hexdigest()[:32]
        self.connected, self.error = False, ""
        self.loop = self.task = None
        self.stopped = False
        self.streams = {}

    @property
    def phone_address(self):
        return f"{self.address}/{self.room}"

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self.run()), daemon=True).start()

    def stop(self):
        self.stopped = True
        if self.loop:
            try:
                self.loop.call_soon_threadsafe(self.task.cancel)
            except RuntimeError:
                pass  # it has ended already

    async def run(self):
        self.loop, self.task = asyncio.get_running_loop(), asyncio.current_task()
        wait = 2
        while not self.stopped:
            began = time.monotonic()
            try:
                await self.session()
            except asyncio.CancelledError:
                break
            except RelayError as e:
                self.error = str(e)
            except (OSError, EOFError, ValueError, asyncio.TimeoutError) as e:
                self.error = f"Can't reach the relay ({type(e).__name__}). Trying again."
            finally:
                self.connected = False
            wait = 2 if time.monotonic() - began > 60 else min(wait * 2, 60)
            try:
                await asyncio.sleep(wait)
            except asyncio.CancelledError:
                break

    # ---- the connection to the relay (a WebSocket)
    async def session(self):
        plain = self.address.startswith("http://")
        host, _, port = self.address.removeprefix("http://").partition(":")
        reader, writer = await asyncio.wait_for(asyncio.open_connection(
            host, int(port or (80 if plain else 443)), ssl=None if plain else self.tls(), limit=MAX_FRAME), 15)
        jobs = []
        try:
            key = base64.b64encode(secrets.token_bytes(16)).decode()
            writer.write((f"GET /computer HTTP/1.1\r\nHost: {self.address.removeprefix('http://')}\r\n"
                          "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                          f"Sec-WebSocket-Key: {key}\r\nAuthorization: Bearer {self.secret}\r\n"
                          "User-Agent: agent-bridge\r\n\r\n").encode())
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)).decode("latin-1")
            status = head.split(" ", 2)[1] if head.startswith("HTTP/1.1 ") else ""
            if status == "403":
                raise RelayError("This relay belongs to another computer. Set up your own.")
            accept = base64.b64encode(hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            if status != "101" or accept not in head:
                raise RelayError("There is no Agent Bridge relay at this address.")
            self.connected, self.error, self.heard = True, "", time.monotonic()
            jobs.append(asyncio.create_task(self.keep_alive(writer)))
            await self.receive(reader, writer)
        finally:
            streams, self.streams = self.streams, {}
            for task, _ in streams.values():
                task.cancel()
            for job in jobs:
                job.cancel()
            writer.transport.abort()
            try:  # without waiting, the loop could end before the connection is really closed
                await asyncio.wait_for(writer.wait_closed(), 3)
            except (OSError, EOFError, asyncio.TimeoutError):
                pass

    async def keep_alive(self, writer):
        while True:
            await asyncio.sleep(PING_SECONDS)
            if time.monotonic() - self.heard > PING_SECONDS * 2.5:
                writer.transport.abort()  # e.g. the computer slept or changed networks
                return
            writer.write(ws_frame(1, b"ping"))

    async def receive(self, reader, writer):
        message = b""
        while True:
            first, size = await reader.readexactly(2)
            if size == 126:
                size, = struct.unpack("!H", await reader.readexactly(2))
            elif size == 127:
                size, = struct.unpack("!Q", await reader.readexactly(8))
            if size + len(message) > MAX_FRAME:
                raise ValueError("frame too big")
            data = await reader.readexactly(size)
            self.heard = time.monotonic()
            kind = first & 15
            if kind == 8:
                raise EOFError
            if kind == 9:
                writer.write(ws_frame(10, data))
            elif kind in (0, 1, 2):
                if kind == 1:
                    continue  # the answer to our ping
                message += data
                if first & 128:
                    self.handle(message, writer)
                    message = b""

    def handle(self, message, writer):
        if len(message) < 5:
            return
        number, kind = struct.unpack("!IB", message[:5])
        if kind == OPEN and len(self.streams) < MAX_STREAMS:
            queue = asyncio.Queue()
            queue.bytes = 0
            self.streams[number] = (asyncio.create_task(self.stream(number, queue, writer)), queue)
        elif kind == OPEN:
            writer.write(ws_frame(2, struct.pack("!IB", number, CLOSE)))
        elif number in self.streams:
            task, queue = self.streams[number]
            queue.bytes += len(message) - 5
            if kind == CLOSE or queue.bytes > MAX_WAITING:
                task.cancel()
            else:
                queue.put_nowait(message[5:])

    # ---- one connection from a phone
    async def stream(self, number, queue, relay):
        local = up = None
        try:
            reader, local = await asyncio.open_connection(*self.target)
            up = asyncio.create_task(self.to_computer(queue, local))
            while data := await reader.read(16384):
                relay.write(ws_frame(2, struct.pack("!IB", number, DATA) + data))
                await relay.drain()
        except OSError:
            pass
        finally:
            if up:
                up.cancel()
            if local:
                local.close()
            if self.streams.pop(number, None) and not relay.is_closing():
                relay.write(ws_frame(2, struct.pack("!IB", number, CLOSE)))

    @staticmethod
    async def to_computer(queue, local):
        try:
            while True:
                data = await queue.get()
                queue.bytes -= len(data)
                local.write(data)
                await local.drain()
        except OSError:
            pass


def ws_frame(kind, data):
    """A frame from a client, which the standard says must be masked."""
    n = len(data)
    size = bytes([128 | n]) if n < 126 else b"\xfe" + struct.pack("!H", n) if n < 65536 else b"\xff" + struct.pack("!Q", n)
    mask = secrets.token_bytes(4)
    if n:
        pad = (mask * (n // 4 + 1))[:n]
        data = (int.from_bytes(data, "big") ^ int.from_bytes(pad, "big")).to_bytes(n, "big")
    return bytes([128 | kind]) + size + mask + data
