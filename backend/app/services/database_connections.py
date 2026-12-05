from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import select as socket_select
import socket
import socketserver
import ssl
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.project_config.schemas import DatabaseProfile


def _key() -> str:
    value = settings.project_config_encryption_key or settings.auth_secret_key
    if not value:
        raise ValueError("请配置服务端 PROJECT_CONFIG_ENCRYPTION_KEY 或 AUTH_SECRET_KEY")
    return value


async def encrypt_profiles(db: AsyncSession, profiles: dict) -> str:
    return await db.scalar(select(func.encode(func.pgp_sym_encrypt(json.dumps(profiles), _key()), "base64")))


async def decrypt_profiles(db: AsyncSession, encrypted: str) -> dict:
    value = await db.scalar(select(func.pgp_sym_decrypt(func.decode(encrypted, "base64"), _key())))
    return json.loads(value)


def decrypt_profiles_sync(db: Session, encrypted: str) -> dict:
    value = db.scalar(select(func.pgp_sym_decrypt(func.decode(encrypted, "base64"), _key())))
    return json.loads(value)


def merge_profile(profile: DatabaseProfile, previous: dict | None = None) -> dict:
    previous = previous or {}
    result = profile.model_dump(exclude={"password", "ssh", "ssl", "inherit_secrets_from_default"})
    result["password"] = previous.get("password", "") if profile.password is None else profile.password.get_secret_value()
    for section, secret_names in (("ssh", ("password", "private_key", "passphrase")), ("ssl", ("client_key",))):
        model = getattr(profile, section)
        result[section] = model.model_dump(exclude=set(secret_names))
        for name in secret_names:
            secret = getattr(model, name)
            result[section][name] = previous.get(section, {}).get(name, "") if secret is None else secret.get_secret_value()
    ssh = result["ssh"]
    if ssh["enabled"]:
        if not ssh["host"].strip() or not ssh["username"].strip():
            raise ValueError("请填写 SSH 地址和用户名")
        if not ssh["fingerprint"].strip().startswith("SHA256:"):
            raise ValueError("请填写 SSH 主机的 SHA256 指纹")
        if not ssh["password" if ssh["auth_method"] == "password" else "private_key"]:
            raise ValueError("请配置 SSH 认证密码或私钥")
    tls = result["ssl"]
    if tls["enabled"] and bool(tls["client_cert"]) != bool(tls["client_key"]):
        raise ValueError("SSL 客户端证书和私钥需同时配置")
    return result


def public_profile(profile: dict) -> dict:
    result = {key: value for key, value in profile.items() if key not in {"password", "ssh", "ssl"}}
    result["password_configured"] = bool(profile.get("password"))
    for section, names in (("ssh", ("password", "private_key", "passphrase")), ("ssl", ("client_key",))):
        source = profile.get(section, {})
        result[section] = {key: value for key, value in source.items() if key not in names}
        result[section].update({name + "_configured": bool(source.get(name)) for name in names})
    return result


@contextmanager
def _endpoint(profile: dict, port: int):
    ssh = profile["ssh"]
    if not ssh["enabled"]:
        yield profile["host"], port
        return
    import paramiko

    class FingerprintPolicy(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            actual = "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
            if not hmac.compare_digest(actual, ssh["fingerprint"].strip().rstrip("=")):
                raise paramiko.SSHException("SSH 主机指纹不匹配")

    with tempfile.TemporaryDirectory(prefix="autotest-ssh-") as temporary, paramiko.SSHClient() as client:
        client.set_missing_host_key_policy(FingerprintPolicy())
        pkey = None
        if ssh["auth_method"] == "private_key":
            key_path = Path(temporary) / "identity"
            key_path.write_text(ssh["private_key"], encoding="utf-8")
            os.chmod(key_path, 0o600)
            pkey = paramiko.PKey.from_path(key_path, passphrase=ssh["passphrase"].encode("utf-8") if ssh["passphrase"] else None)
        client.connect(
            ssh["host"].strip(), port=ssh["port"], username=ssh["username"].strip(),
            password=ssh["password"] if ssh["auth_method"] == "password" else None,
            pkey=pkey, timeout=5, banner_timeout=5, auth_timeout=5,
            allow_agent=False, look_for_keys=False,
        )
        transport = client.get_transport()

        class ForwardHandler(socketserver.BaseRequestHandler):
            def handle(self):
                channel = transport.open_channel("direct-tcpip", (profile["host"], port), self.request.getpeername(), timeout=5)
                try:
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        ready, _, _ = socket_select.select([self.request, channel], [], [], 1)
                        for source in ready:
                            data = source.recv(65536)
                            if not data:
                                return
                            (channel if source is self.request else self.request).sendall(data)
                finally:
                    channel.close()

        class ForwardServer(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True
            def handle_error(self, request, client_address):
                # The database client reports the connection failure without logging credentials.
                pass

        with ForwardServer(("127.0.0.1", 0), ForwardHandler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            thread.start()
            try:
                yield "127.0.0.1", server.server_address[1]
            finally:
                server.shutdown()
                thread.join(timeout=2)


def probe_database(database_type: str, profile: dict) -> dict:
    started = time.perf_counter()
    try:
        port = profile["port"] or (3306 if database_type == "mysql" else 5432)
        with tempfile.TemporaryDirectory(prefix="autotest-db-") as temporary, _endpoint(profile, port) as (host, endpoint_port):
            tls = profile["ssl"]
            paths = {}
            for name in ("ca_cert", "client_cert", "client_key"):
                if tls.get(name):
                    path = Path(temporary) / name
                    path.write_text(tls[name], encoding="utf-8")
                    os.chmod(path, 0o600)
                    paths[name] = str(path)
            if database_type == "mysql":
                import pymysql
                context = None
                if tls["enabled"]:
                    context = ssl.create_default_context(cafile=paths.get("ca_cert"))
                    if not tls["verify"]:
                        context.check_hostname = False
                        context.verify_mode = ssl.CERT_NONE
                    if paths.get("client_cert"):
                        context.load_cert_chain(paths["client_cert"], paths["client_key"], password="")
                connection = pymysql.connect(
                    host=profile["host"], port=port, user=profile["username"], password=profile["password"],
                    database=profile["database"] or None, connect_timeout=5, read_timeout=5, write_timeout=5,
                    ssl=context, defer_connect=True,
                )
                try:
                    with socket.create_connection((host, endpoint_port), timeout=5) as stream:
                        connection.connect(sock=stream)
                        with connection.cursor() as cursor:
                            if tls["enabled"]:
                                cursor.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                                cipher = cursor.fetchone()
                                if not cipher or not cipher[1]:
                                    raise ssl.SSLError("服务器未建立 SSL 连接")
                            cursor.execute("SELECT 1")
                            cursor.fetchone()
                finally:
                    if connection.open:
                        connection.close()
            else:
                import psycopg2
                kwargs = {
                    "host": profile["host"], "port": endpoint_port, "user": profile["username"],
                    "password": profile["password"], "dbname": profile["database"] or "postgres", "connect_timeout": 5,
                    "options": "-c statement_timeout=5000", "sslmode": "disable",
                }
                if profile["ssh"]["enabled"]:
                    kwargs["hostaddr"] = host
                if tls["enabled"]:
                    kwargs["sslmode"] = "verify-full" if tls["verify"] else "require"
                    if tls["verify"] and not paths.get("ca_cert") and ssl.get_default_verify_paths().cafile:
                        kwargs["sslrootcert"] = ssl.get_default_verify_paths().cafile
                    for name, option in (("ca_cert", "sslrootcert"), ("client_cert", "sslcert"), ("client_key", "sslkey")):
                        if name in paths:
                            kwargs[option] = paths[name]
                connection = psycopg2.connect(**kwargs)
                try:
                    connection.set_session(readonly=True, autocommit=True)
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT 1")
                        cursor.fetchone()
                finally:
                    connection.close()
        return {"ok": True, "message": "连接成功", "elapsed_ms": round((time.perf_counter() - started) * 1000)}
    except Exception as exc:
        # Driver messages can include passwords/DSNs; return a bounded, classified reason.
        import paramiko
        import psycopg2
        import pymysql
        if isinstance(exc, paramiko.AuthenticationException):
            message = "SSH 认证失败，请检查用户名和认证信息"
        elif isinstance(exc, paramiko.SSHException):
            message = "SSH 连接失败，请检查主机指纹、密钥和隧道配置"
        elif isinstance(exc, (ssl.SSLError, ValueError)):
            message = "连接配置或 SSL 证书无效，请检查配置"
        elif getattr(exc, "pgcode", None) == "28P01" or (isinstance(exc, pymysql.MySQLError) and exc.args and exc.args[0] == 1045):
            message = "数据库认证失败，请检查用户名和密码"
        elif isinstance(exc, (OSError, psycopg2.OperationalError, pymysql.MySQLError)):
            message = "连接失败，请检查地址、端口、数据库名、认证信息和网络访问权限"
        else:
            message = "连接测试失败，请检查数据库配置"
        return {"ok": False, "message": message, "elapsed_ms": round((time.perf_counter() - started) * 1000)}
