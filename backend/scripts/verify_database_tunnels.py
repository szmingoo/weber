"""Real loopback SSH and TLS fixtures forwarding read-only PostgreSQL probes."""
from __future__ import annotations

import base64
import hashlib
import io
import select
import socket
import socketserver
import ssl
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import paramiko
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy.engine import make_url

from app.config import settings
from app.project_config.schemas import DatabaseProfile
from app.services.database_connections import merge_profile, probe_database


def bridge(left, right):
    deadline = time.monotonic() + 15
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([left, right], [], [], 0.2)
            for source in ready:
                data = source.recv(65536)
                if not data:
                    return
                (right if source is left else left).sendall(data)
    except (OSError, EOFError):
        pass
    finally:
        left.close()
        right.close()


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    def handle_error(self, request, client_address):
        pass


@contextmanager
def serve(handler):
    with Server(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join(timeout=2)


class TunnelTests(unittest.TestCase):
    def setUp(self):
        self.url = make_url(settings.sync_database_url)
        self.profile = merge_profile(DatabaseProfile(host=self.url.host, port=self.url.port or 5432,
            username=self.url.username, password=self.url.password, database=self.url.database))

    def test_ssh_password_private_key_and_fingerprint_rejection(self):
        host_key = paramiko.RSAKey.generate(2048)
        user_key = paramiko.RSAKey.generate(2048)
        class Authentication(paramiko.ServerInterface):
            def __init__(self): self.destinations = {}
            def get_allowed_auths(self, username): return "password,publickey"
            def check_auth_password(self, username, password):
                return paramiko.AUTH_SUCCESSFUL if username == "fixture" and password == "fixture-password" else paramiko.AUTH_FAILED
            def check_auth_publickey(self, username, key):
                return paramiko.AUTH_SUCCESSFUL if username == "fixture" and key == user_key else paramiko.AUTH_FAILED
            def check_channel_direct_tcpip_request(self, chanid, origin, destination):
                self.destinations[chanid] = destination
                return paramiko.OPEN_SUCCEEDED
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                with paramiko.Transport(self.request) as transport:
                    transport.add_server_key(host_key)
                    auth = Authentication()
                    transport.start_server(server=auth)
                    while transport.is_active():
                        channel = transport.accept(0.2)
                        if channel is not None:
                            remote = socket.create_connection(auth.destinations[channel.get_id()], timeout=5)
                            threading.Thread(target=bridge, args=(channel, remote), daemon=True).start()
        with serve(Handler) as port:
            self.profile["ssh"].update(enabled=True, host="127.0.0.1", port=port, username="fixture", password="fixture-password",
                fingerprint="SHA256:" + base64.b64encode(hashlib.sha256(host_key.asbytes()).digest()).decode().rstrip("="))
            self.assertTrue(probe_database("postgresql", self.profile)["ok"])
            private = io.StringIO()
            user_key.write_private_key(private, password="key-passphrase")
            self.profile["ssh"].update(auth_method="private_key", private_key=private.getvalue(), passphrase="key-passphrase")
            self.assertTrue(probe_database("postgresql", self.profile)["ok"])
            self.profile["ssh"]["fingerprint"] = "SHA256:wrong"
            result = probe_database("postgresql", self.profile)
            self.assertFalse(result["ok"])
            self.assertIn("SSH", result["message"])

    def test_tls_verified_ca_and_invalid_ca_rejection(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
        with tempfile.TemporaryDirectory() as temporary:
            cert_path, key_path = Path(temporary) / "cert.pem", Path(temporary) / "key.pem"
            certificate = cert.public_bytes(serialization.Encoding.PEM).decode()
            cert_path.write_text(certificate)
            key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(cert_path), str(key_path))
            upstream = self.url.host, self.url.port or 5432
            class Handler(socketserver.BaseRequestHandler):
                def handle(self):
                    self.request.settimeout(5)
                    startup = self.request.recv(8, socket.MSG_WAITALL)
                    if startup != b"\x00\x00\x00\x08\x04\xd2\x16\x2f": return
                    self.request.sendall(b"S")
                    try:
                        stream = context.wrap_socket(self.request, server_side=True)
                        bridge(stream, socket.create_connection(upstream, timeout=5))
                    except ssl.SSLError:
                        pass
            with serve(Handler) as port:
                self.profile.update(host="localhost", port=port)
                self.profile["ssl"].update(enabled=True, verify=True, ca_cert=certificate)
                self.assertTrue(probe_database("postgresql", self.profile)["ok"])
                self.profile["ssl"]["ca_cert"] = "not a certificate"
                self.assertFalse(probe_database("postgresql", self.profile)["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
