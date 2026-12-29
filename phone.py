"""Phone access: lets a paired Android phone use Agent Bridge over the network.

Off until you turn it on. It runs as its own encrypted (TLS) server next to the normal
one, which keeps listening on this computer only.

Pairing: the computer shows a one-time code. Phone and computer each prove they know it
with an HMAC over the code and the fingerprint of the certificate in use. Someone between
them has another certificate, so their proof doesn't match and the phone refuses them.
The phone then gets its own secret token and accepts only that certificate from then on.
"""
import hashlib
import hmac
import json
import os
import secrets
import socket
import ssl
import threading
import time
import uuid
from urllib.parse import quote

import anywhere
import llm

CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no I, O, 0, 1: easy to misread
CODE_LENGTH = 12                                 # 60 bits, valid once and for a short time
CODE_SECONDS = 600
COOKIE = "agent_bridge"


def missing_packages():
    missing = []
    for name in ("cryptography", "segno"):
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    return missing


def clean_code(code):
    return "".join(c for c in str(code).upper() if c.isalnum())


def proof(code, who, *parts):
    return hmac.new(clean_code(code).encode(), "|".join((who,) + parts).encode(), hashlib.sha256).hexdigest()


def local_addresses():
    """This computer's IPv4 addresses, the most likely one first."""
    found = []
    # Connecting a UDP socket sends nothing; it only tells which address would be used.
    # The second one is Tailscale's own address, for people who use it.
    for target in ("8.8.8.8", "100.100.100.100"):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect((target, 53))
                found.append(s.getsockname()[0])
            except OSError:
                pass
    try:
        found += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return [a for a in dict.fromkeys(found) if not a.startswith(("127.", "169.254.", "0."))]


def make_certificate(cert_file, key_file):
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Agent Bridge")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
            .sign(key, hashes.SHA256()))
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


class PhoneAccess:
    def __init__(self, home, server_class, host, port, relay=""):
        self.dir = home / "phone"
        self.server_class, self.host, self.port = server_class, host, port
        self.lock = threading.RLock()
        self.server = None
        self.relay, self.tunnel = relay, None  # see anywhere.py
        self.error = ""
        self.fingerprint = ""
        self.code, self.code_until = "", 0
        self.phones = {}
        try:
            self.phones = json.loads((self.dir / "phones.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

    # ---- turning it on and off
    def start(self, handler):
        """Returns "" when it runs, else what went wrong."""
        with self.lock:
            if self.server:
                return ""
            missing = missing_packages()
            if missing:
                self.error = f"Phone access needs two extra packages. Run: pip install {' '.join(missing)}"
                return self.error
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                cert, key = self.dir / "cert.pem", self.dir / "key.pem"
                if not (cert.exists() and key.exists()):
                    make_certificate(cert, key)
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.load_cert_chain(cert, key)
                self.fingerprint = hashlib.sha256(
                    ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))).hexdigest()
                self.server = tls_server(self.server_class)((self.host, self.port), handler, context)
            except (OSError, ValueError) as e:
                self.error = f"Phone access couldn't start on port {self.port}: {e}"
                return self.error
            self.error = ""
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
            self.open_tunnel()
            return ""

    def stop(self):
        with self.lock:
            server, self.server, self.code = self.server, None, ""
            self.close_tunnel()
        if server:
            server.shutdown()
            server.server_close()

    # ---- use from anywhere
    def open_tunnel(self):
        with self.lock:
            self.close_tunnel()
            if not self.relay or not self.server:
                return
            try:
                address = anywhere.clean_address(self.relay)
                key = anywhere.load_key(self.dir / "relay.key")
            except (OSError, ValueError) as e:
                self.error = str(e)
                return
            host = "127.0.0.1" if self.host in ("", "0.0.0.0") else self.host
            self.tunnel = anywhere.Tunnel(address, key, (host, self.server.server_address[1]), llm.tls_context)
            self.tunnel.start()

    def close_tunnel(self):
        tunnel, self.tunnel = self.tunnel, None
        if tunnel:
            tunnel.stop()

    def set_relay(self, address):
        with self.lock:
            self.relay, self.error = address, ""
            self.open_tunnel()

    def serves(self, server):
        """False for a connection left open from before phone access was turned off."""
        return self.server is server

    # ---- pairing
    def new_code(self):
        with self.lock:
            self.code = "".join(secrets.choice(CODE_CHARS) for _ in range(CODE_LENGTH))
            self.code_until = time.time() + CODE_SECONDS

    def pair(self, data):
        """Checks a phone's proof. Returns the reply for the phone, or None."""
        nonce, given = str(data.get("nonce") or ""), str(data.get("proof") or "")
        with self.lock:
            code = self.code if time.time() < self.code_until else ""
            if not code or not 16 <= len(nonce) <= 128 or not hmac.compare_digest(
                    given.encode(), proof(code, "phone", self.fingerprint, nonce).encode()):
                return None
            self.code = ""  # each code works once
            token = secrets.token_hex(32)
            name = "".join(c for c in str(data.get("name") or "Phone") if c.isprintable())[:40]
            self.phones[uuid.uuid4().hex[:12]] = {
                "name": name, "token": hashlib.sha256(token.encode()).hexdigest(), "added": time.time()}
            self.save()
            return {"token": token, "proof": proof(code, "computer", self.fingerprint, nonce, token)}

    def signed_in(self, cookies):
        for part in (cookies or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                digest = hashlib.sha256(value.encode()).hexdigest()
                with self.lock:
                    return any(hmac.compare_digest(digest, p["token"]) for p in self.phones.values())
        return False

    def remove(self, phone_id):
        with self.lock:
            if self.phones.pop(phone_id, None):
                self.save()

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "phones.tmp"
        tmp.write_text(json.dumps(self.phones, indent=2), encoding="utf-8")
        os.replace(tmp, self.dir / "phones.json")

    def addresses(self):
        hosts = local_addresses() if self.host in ("", "0.0.0.0") else [self.host]
        tunnel = self.tunnel
        return [f"{h}:{self.port}" for h in hosts] + ([tunnel.phone_address] if tunnel else [])

    def status(self):
        with self.lock:
            on = self.server is not None
            s = {"on": on, "error": self.error, "addresses": self.addresses() if on else [],
                 "relay": {"address": self.relay, "connected": bool(self.tunnel and self.tunnel.connected),
                           "error": self.tunnel.error if self.tunnel else ""},
                 "phones": [{"id": i, "name": p["name"], "added": p["added"]} for i, p in self.phones.items()]}
            left = int(self.code_until - time.time())
            if on and self.code and left > 0:
                import segno
                link = f"agentbridge://pair?a={quote(','.join(s['addresses']))}&c={self.code}"
                s["code"] = "-".join(self.code[i:i + 4] for i in range(0, CODE_LENGTH, 4))
                s["seconds"] = left
                s["qr"] = segno.make(link, error="m", micro=False).svg_data_uri(scale=4, border=3, light="#fff")
            return s


def tls_server(base):
    class TlsServer(base):
        def __init__(self, address, handler, context):
            self.context = context
            super().__init__(address, handler)

        def finish_request(self, request, client_address):
            # Runs in the connection's own thread, so a slow phone can't hold up the others.
            request.settimeout(10)
            try:
                secure = self.context.wrap_socket(request, server_side=True)
            except OSError:
                return
            try:
                secure.settimeout(60)
                self.RequestHandlerClass(secure, client_address, self)
                # Say goodbye and wait for the phone to do the same. Just closing can cut off
                # the last answer while the phone is still reading it.
                secure.settimeout(60)  # through the relay it may still be on its way
                secure.unwrap()
            except (OSError, ValueError):
                pass  # the phone lost its connection
            finally:
                secure.close()
    return TlsServer
