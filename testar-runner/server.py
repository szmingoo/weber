"""Run the official TESTAR WebDriver protocol and return its original report bundle."""
import base64
import hmac
import json
import logging
import os
import shutil
import signal
import subprocess
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import urlsplit, urlunsplit
from zipfile import ZIP_DEFLATED, ZipFile

TESTAR = Path("/opt/testar/bin/testar")
MAX_REPORT_BYTES = 128 * 1024 * 1024
SLOT = Lock()
TOKEN = os.environ.get("TESTAR_RUNNER_TOKEN", "")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def target_url(url):
    if not isinstance(url, str) or len(url) > 2083 or any(c.isspace() or c in '"\\' for c in url):
        raise ValueError("invalid URL")
    target = urlsplit(url)
    host = target.hostname
    port = target.port
    if target.scheme not in {"http", "https"} or not host or target.username is not None:
        raise ValueError("an HTTP(S) URL without credentials is required")
    if host in {"localhost", "127.0.0.1", "::1"}:
        target = target._replace(netloc=f"host.docker.internal:{port}" if port else "host.docker.internal")
    return target


def parse_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("expected an object")
    target = target_url(payload.get("url"))
    actions, seconds = payload.get("max_actions"), payload.get("max_seconds")
    if type(actions) is not int or not 1 <= actions <= 100 or type(seconds) is not int or not 10 <= seconds <= 300:
        raise ValueError("invalid exploration limits")
    login = payload.get("login")
    if login is not None:
        if not isinstance(login, dict):
            raise ValueError("invalid login payload")
        username, password = login.get("username"), login.get("password")
        if any(not isinstance(value, str) or not 1 <= len(value) <= 512
                or any(ord(char) < 32 for char in value) for value in (username, password)):
            raise ValueError("invalid login credentials")
        login_page = target_url(login["url"]) if login.get("url") else target
        if (login_page.scheme, login_page.netloc) != (target.scheme, target.netloc):
            raise ValueError("login and target must be on the same origin")
        login = (urlunsplit(login_page) if login.get("url") else "", username, password)
    return urlunsplit(target), target.netloc, actions, seconds, login


def run_testar(workdir: Path, url: str, host: str, actions: int, seconds: int, login=None):
    output = workdir / "output"
    output.mkdir()
    log_path = workdir / "testar.log"
    env = os.environ.copy()
    if login:
        login_file = workdir / "login"
        fd = os.open(login_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            for value in (url, *login):
                stream.write(base64.b64encode(value.encode()) + b"\n")
        env["WEBER_TESTAR_LOGIN_FILE"] = str(login_file)
    args = [
        "xvfb-run", "-a", "-s", "-screen 0 1440x900x24", "bash", str(TESTAR),
        "sse=weber_login" if login else "sse=webdriver_generic", "Mode=Generate", "SUTConnector=WEB_DRIVER",
        f'SUTConnectorValue="/opt/weber/chromium.exe" "1280x800+0+0" "{url}"',
        f"WebDomainsAllowed={host}", "WebPathsAllowed=.*", "FollowLinks=false",
        "BrowserFullScreen=false", "ShowVisualSettingsDialogOnStartup=false",
        "VisualizeActions=false", "FlashFeedback=false", "Sequences=1", f"SequenceLength={actions}",
        f"MaxTime={seconds}.0", f"OutputDir={output}", f"ProtocolCompileDirectory={workdir}",
    ]
    if login:
        args.append("AlwaysCompile=false")
    with log_path.open("wb") as log:
        process = subprocess.Popen(args, cwd=TESTAR.parent, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=True, env=env)
        try:
            code = process.wait(timeout=seconds + 75)
            if code:
                result = "engine"
            else:
                result = "completed" if any(output.rglob("*.html")) else "no-report"
        except subprocess.TimeoutExpired:
            result = "timeout"
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    if login:
        login_file.unlink(missing_ok=True)
        known_markers = {b"ok", b"login-form", b"login-origin", b"login-failed"}
        login_mark = None
        with log_path.open("rb") as log:
            for line in log:
                prefix, _, marker = line.strip().partition(b"=")
                if prefix == b"WEBER_LOGIN" and marker in known_markers:
                    login_mark = marker
        if login_mark and login_mark != b"ok":
            result = login_mark.decode()
        elif login_mark is None and result == "completed":
            result = "login-failed"

    archive = workdir / "report.zip"
    files = [log_path]
    if not login or login_mark == b"ok":
        files.extend(file for file in output.rglob("*") if file.is_file() and not file.is_symlink())
    if sum(file.stat().st_size for file in files) > MAX_REPORT_BYTES:
        return "report-limit", None
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        for file in files:
            bundle.write(file, file.relative_to(workdir))
    return result, archive


class Runner(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health" and TESTAR.is_file():
            self.send_response(200)
            self.send_header("X-TESTAR-Login", "1")
            self.end_headers()
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/run":
            self.send_error(404)
            return
        if not hmac.compare_digest(self.headers.get("X-Weber-Runner-Token", "").encode(), TOKEN.encode()):
            self.send_error(403)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_error(415)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 32768:
                raise ValueError("invalid payload length")
            args = parse_payload(json.loads(self.rfile.read(length)))
        except (TypeError, ValueError):
            self.send_error(400, "Invalid exploration request")
            return
        if not SLOT.acquire(blocking=False):
            self.send_error(409, "TESTAR is busy")
            return
        try:
            with TemporaryDirectory(prefix="weber-testar-") as directory:
                result, archive = run_testar(Path(directory), *args)
                if archive is None:
                    self.send_error(413, "Report exceeds size limit")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("X-TESTAR-Result", result)
                if args[-1] and result == "completed":
                    self.send_header("X-TESTAR-Login", "1")
                self.send_header("Content-Length", str(archive.stat().st_size))
                self.end_headers()
                with archive.open("rb") as source:
                    try:
                        shutil.copyfileobj(source, self.wfile)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
        except OSError:
            logging.exception("TESTAR runner failed")
            self.send_error(500)
        finally:
            SLOT.release()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8090), Runner).serve_forever()
