"""Local-only HTTP fixture for scenario browser acceptance."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(3)
        if self.path == "/shutdown":
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        self.respond({"id": 42, "message": "集成测试验证成功"})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.respond(json.loads(body or b"{}"))

    def respond(self, value):
        body = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 18090), Handler)
    print("Scenario fixture listening on 127.0.0.1:18090", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
