"""Run inside the scan image with /work writable and --network none."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from run_review import LOG_PREFIX
from run_scan import main


class TextModel(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert data["model"] == "fixture-text"
        assert self.path == "/v1/chat/completions"
        self.send_response(200)
        self.end_headers()
        batch = json.loads(data["messages"][1]["content"])["本批规则"]
        content = {"摘要": "建议先复核命中位置。", "问题": [
            {"序号": row["序号"], "标题": "示例规则命中", "影响": "影响需结合源码复核。",
             "建议": "根据输入边界调整实现。", "验证": "核对边界用例的结果。"} for row in batch]}
        self.wfile.write(json.dumps({"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(content, ensure_ascii=False)}}]}).encode())

    def log_message(self, *args):
        pass


def invoke(kind, expect_code, **overrides):
    output = io.StringIO()
    with patch.dict(os.environ, {"SCAN_KIND": kind, **overrides}), contextlib.redirect_stdout(output):
        assert main() == expect_code, output.getvalue()
    events = [json.loads(line.removeprefix(LOG_PREFIX)) for line in output.getvalue().splitlines()]
    assert not list(Path("/work").glob("scan-*")), "checkout survived runner exit"
    return events[-1]


def verify():
    with tempfile.TemporaryDirectory(dir="/work") as origin, HTTPServer(("127.0.0.1", 0), TextModel) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        repo = Path(origin)
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
        git("init", "-q", "-b", "feature/fixture")
        (repo / "legacy.c").write_text("void read_input(char *buffer) { gets(buffer); }\n")
        (repo / "sample.py").write_text(
            "def double_odd(xs):\n    result = []\n    for x in xs:\n"
            "        if x % 2:\n            result.append(x * 2)\n    return result\n")
        (repo / "array.js").write_text("const f = xs => xs.reduce((acc, x) => [...acc, x], []);\n")
        git("add", ".")
        git("-c", "user.name=fixture", "-c", "user.email=f@example.test", "commit", "-qm", "scan fixture")
        env = {"SCAN_BRANCH": "feature/fixture", "REVIEW_CLONE_URL": repo.as_uri(), "REVIEW_HEAD_SHA": git("rev-parse", "HEAD"),
               "REVIEW_GITLAB_TOKEN": "fixture", "REVIEW_MODEL_NAME": "fixture-text", "REVIEW_MODEL_KEY": "no-auth",
               "REVIEW_MODEL_URL": f"http://127.0.0.1:{server.server_port}/v1", "REVIEW_TIMEOUT": "120"}
        with patch.dict(os.environ, env):
            for kind in ("security", "performance"):
                result = invoke(kind, 0)["result"]
                rules = [f["rule"] for f in result["findings"]]
                print(kind, result["status"], result["file_count"], rules, result["notes"], flush=True)
                assert result["summary"] == "建议先复核命中位置。"
                assert set(result["interpretations"]) == set(rules)
                assert result["model_sample"] == len(result["findings"])
                assert sum(c["hits"] for c in result["checks"]) == len(rules)
                if kind == "security":
                    assert any("gets" in rule for rule in rules)
                else:
                    assert {"PERF401", "array-copy-in-reduce"} <= set(rules)
            partial = invoke("performance", 0, REVIEW_MODEL_URL="http://127.0.0.1:1/v1")["result"]
            assert partial["status"] == "partial" and partial["total"] >= 2 and partial["notes"]
            assert "error" in invoke("security", 1, REVIEW_HEAD_SHA="f"*40)
    print("Passed pinned checkout, rule and model results, model failure, missing commit and workspace cleanup")


if __name__ == "__main__":
    verify()
