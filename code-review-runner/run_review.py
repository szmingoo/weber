"""Review a pinned GitLab merge request range or commit."""
import base64
import http.client
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from diff_recovery import analyze_diff, review_files

LOG_PREFIX = "AUTOTEST_CODE_REVIEW "
SHA = re.compile(r"[0-9a-f]{40}")
MAX_OUTPUT = 20 * 1024 * 1024
MAX_FINDINGS = 100
DEFAULT_CONCURRENCY = 4
REVIEW_FAILURE_REASONS = {"budget", "provider", "timeout", "cancelled", "configuration", "input"}
REVIEW_STOP_MESSAGES = {
    "reached the maximum tool-request rounds without finishing": "max_rounds",
    "stopped after repeated rounds without a usable tool result": "empty_rounds",
    "stopped because context compression exceeded its threshold": "compression",
}
REVIEW_FAILURE_CODES = REVIEW_FAILURE_REASONS | set(REVIEW_STOP_MESSAGES.values())
IMPACT_STOP_REASONS = {"token_budget", "compression", "max_rounds", "empty_rounds"}


class ReviewFailure(Exception):
    pass


def publish(event: dict) -> None:
    print(LOG_PREFIX + json.dumps(event, ensure_ascii=False), flush=True)


def checkout(repo: Path, url: str, base: str, head: str, iid: str, token: str, env: dict, deadline: float,
             *, branch: str | None = None) -> str:
    def git(*args, credentials=False):
        command_env = env
        if credentials:
            auth = base64.b64encode(f"oauth2:{token}".encode()).decode()
            command_env = env | {
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "http.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {auth}",
                "GIT_CONFIG_KEY_1": "http.followRedirects",
                "GIT_CONFIG_VALUE_1": "false",
            }
        return subprocess.run(["git", *args], cwd=repo, env=command_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=max(1, deadline - time.monotonic()))

    def git_ok(*args):
        result = git(*args)
        if result.returncode:
            raise ReviewFailure("无法准备 Git 工作区，请检查提交和仓库访问权限")
        return result.stdout.decode().strip()

    git_ok("init", "--quiet", "--template=")
    git_ok("remote", "add", "origin", url)
    fetch = ("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "origin")
    if branch is not None:
        if git(*fetch, "--depth=1", head, credentials=True).returncode:
            git(*fetch, "--depth=1", f"refs/heads/{branch}", credentials=True)
        if git("cat-file", "-e", f"{head}^{{commit}}").returncode:
            raise ReviewFailure("无法拉取本次扫描锁定的分支提交，请重新开始扫描")
    elif iid:
        if git(*fetch, head, base, credentials=True).returncode:
            git(*fetch, f"refs/merge-requests/{iid}/head", credentials=True)
        if any(git("cat-file", "-e", f"{sha}^{{commit}}").returncode for sha in (base, head)):
            raise ReviewFailure("无法拉取本次审查绑定的 Git 提交，请检查权限或重新提交 MR")
        if git_ok("merge-base", base, head) != base:
            raise ReviewFailure("拉取的 Git 提交历史与 GitLab MR 差异范围不符")
    else:
        if git(*fetch, "--depth=2", head, credentials=True).returncode:
            # Servers that disallow fetching by SHA can still serve advertised branches.
            git(*fetch, credentials=True)
        parents = git_ok("show", "-s", "--format=%P", head).split()
        if (parents[0] if parents else "") != base:
            raise ReviewFailure("提交的第一父提交与 GitLab 返回的信息不一致")
        if not base:
            base = git_ok("mktree")
    git_ok("-c", "core.hooksPath=/dev/null", "checkout", "--quiet", "--detach", head)
    return base


def report_from_ocr(data: dict, exit_code: int, secrets: tuple[str, ...]) -> dict:
    def safe(value, limit: int) -> str:
        if not isinstance(value, str):
            return ""
        for secret in secrets:
            if secret and secret != "no-auth":
                value = value.replace(secret, "[已隐藏]")
        return value.replace("\x00", "")[:limit]

    def number(value):
        return value if type(value) is int and value >= 0 else None

    source_comments = data.get("comments") or []
    if not isinstance(source_comments, list):
        raise ReviewFailure("OCR 返回的缺陷列表格式不正确")
    comments = []
    seen_comments = set()
    unique_source_count = 0
    for row in source_comments:
        if not isinstance(row, dict):
            continue
        comment = {
            "path": safe(row.get("path"), 500), "severity": safe(row.get("severity"), 20),
            "category": safe(row.get("category"), 30), "content": safe(row.get("content"), 1800),
            "start_line": number(row.get("start_line")), "end_line": number(row.get("end_line")),
            "suggestion": safe(row.get("suggestion_code"), 1500),
        }
        key = (comment["path"], comment["start_line"], comment["end_line"],
               comment["content"], comment["category"], comment["severity"])
        if key in seen_comments:
            continue
        seen_comments.add(key)
        unique_source_count += 1
        if len(comments) < MAX_FINDINGS:
            comments.append(comment)
    analysis_meta = data.get("analysis_meta") or {}
    impact = safe(data.get("analysis"), 50000)
    impact_status = safe(analysis_meta.get("execution_status"), 40) or "skipped"
    summary = data.get("summary") or {}
    coverage = (data.get("manifest") or {}).get("coverage") or {}
    completed_items = coverage.get("completed")
    failed_items = coverage.get("failed")
    failure_reasons = sorted({
        reason for item in failed_items if isinstance(item, dict)
        if (reason := REVIEW_STOP_MESSAGES.get(safe(item.get("reason"), 100))
            or safe(item.get("classification"), 40)) in REVIEW_FAILURE_CODES
    }) if isinstance(failed_items, list) else []
    impact_stop_reason = safe(analysis_meta.get("stop_reason"), 40)
    review_status = safe(data.get("review_status") or data.get("status"), 40)
    covered = review_status in {"success", "complete", "completed"}
    impact_complete = impact_status in {"complete", "completed", "success"}
    truncated = unique_source_count > MAX_FINDINGS or len(data.get("analysis") or "") > 50000
    if review_status == "skipped" and not impact and not exit_code:
        status = "skipped"
    elif covered and impact_complete and impact.strip() and not exit_code and not truncated:
        status = "completed"
    elif completed_items or comments or impact.strip() or covered or review_status in {"partial", "completed_with_warnings", "completed_with_errors"}:
        status = "partial"
    else:
        status = "failed"
    return {
        "status": status, "review_status": review_status, "findings": comments, "impact": impact,
        "impact_status": impact_status, "impact_completion": safe(analysis_meta.get("declared_completion"), 40),
        "reviewed_files": number(summary.get("files_reviewed")), "truncated": truncated,
        "completed_files": len(completed_items) if isinstance(completed_items, list) else None,
        "failed_files": len(failed_items) if isinstance(failed_items, list) else None,
        "review_failure_reasons": failure_reasons,
        "recovered_files": number(data.get("recovered_files")),
        "impact_stop_reason": impact_stop_reason if impact_stop_reason in IMPACT_STOP_REASONS else "",
        "impact_source": "diff" if analysis_meta.get("source") == "diff" else "",
    }


def review_limits(model_url: str, model_name: str, model_key: str, context: int) -> tuple[int, int]:
    endpoint = urlsplit(model_url)
    if (endpoint.scheme != "http" or endpoint.port != 1234 or
            endpoint.hostname not in {"127.0.0.1", "localhost", "host.docker.internal", "::1"}):
        return context, DEFAULT_CONCURRENCY

    # LM Studio's native endpoint exposes loaded model IDs and instance limits.
    connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=4)
    try:
        headers = {"Authorization": f"Bearer {model_key}"} if model_key != "no-auth" else {}
        connection.request("GET", "/api/v1/models", headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            return context, DEFAULT_CONCURRENCY
        data = json.loads(response.read(1024 * 1024))
    except (OSError, ValueError, http.client.HTTPException):
        return context, DEFAULT_CONCURRENCY
    finally:
        connection.close()

    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list) or any(
        not isinstance(model, dict) or not isinstance(model.get("loaded_instances"), list) for model in models
    ):
        return context, DEFAULT_CONCURRENCY
    instances = [instance for model in models for instance in model["loaded_instances"] if isinstance(instance, dict)]
    active = next((instance for instance in instances if instance.get("id") == model_name), None)
    if active is None:
        raise ReviewFailure(f"LM Studio 未加载模型 {model_name}，请加载该模型或更新平台模型配置")

    config = active.get("config")
    if not isinstance(config, dict):
        return context, DEFAULT_CONCURRENCY
    loaded_context = config.get("context_length")
    parallel = config.get("parallel")
    if type(loaded_context) is int and loaded_context > 0:
        context = min(context, loaded_context)
    if type(parallel) is not int or parallel < 1:
        return context, DEFAULT_CONCURRENCY
    return context, min(parallel, DEFAULT_CONCURRENCY)


def recover_review(data: dict, repo: Path, base: str, head: str, env: dict, deadline: float,
                   model_url: str, model_name: str, model_key: str, context: int, *, timed_out: bool) -> bool:
    manifest = data.get("manifest") or {}
    coverage = manifest.get("coverage") or {}
    failed = coverage.get("failed") or []
    paths = list(dict.fromkeys(
        item["path"] for item in failed
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]
        and ((isinstance(item.get("reason"), str) and item["reason"] in REVIEW_STOP_MESSAGES)
             or item.get("classification") == "timeout"
             or (timed_out and item.get("classification") == "cancelled"))
    ))
    if not paths:
        return False
    recovered = review_files(repo, base, head, env, deadline, model_url, model_name, model_key, context, paths)
    if not recovered:
        return False

    findings = data.get("comments") or []
    known = {(item.get("path"), item.get("start_line"), item.get("content"))
             for item in findings if isinstance(item, dict)}
    for additions in recovered.values():
        for finding in additions:
            key = (finding["path"], finding["start_line"], finding["content"])
            if key not in known:
                findings.append(finding)
                known.add(key)
    data["comments"] = findings
    data["recovered_files"] = len(recovered)
    completed = coverage.get("completed") or []
    completed.extend(
        {key: value for key, value in item.items() if key not in {"classification", "reason"}}
        for item in failed if isinstance(item, dict) and item.get("path") in recovered
    )
    coverage["completed"] = completed
    coverage["failed"] = [item for item in failed if not isinstance(item, dict) or item.get("path") not in recovered]
    completed_paths = {item.get("path") for group in ("completed", "reused") for item in coverage.get(group) or []}
    selected_paths = {item.get("path") for item in coverage.get("selected") or []}
    if (not coverage["failed"] and selected_paths and selected_paths <= completed_paths
            and (timed_out or not manifest.get("run_failure"))):
        data["review_status"] = "complete"
        return True
    return False


def run_ocr(command: list[str], repo: Path, env: dict, deadline: float) -> tuple[int, bool]:
    remaining = max(0.1, deadline - time.monotonic())
    reserve = min(240, remaining / 5) if remaining >= 300 else 0
    with subprocess.Popen(command, cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            return process.wait(timeout=remaining - reserve), False
        except subprocess.TimeoutExpired:
            if reserve:
                # The first SIGTERM lets OCR write its coverage manifest and findings.
                process.terminate()
                try:
                    return process.wait(timeout=10), True
                except subprocess.TimeoutExpired:
                    pass
            process.kill()
            process.wait()
            raise


def run(work: Path, deadline: float) -> dict:
    url = os.environ["REVIEW_CLONE_URL"]
    remote = urlsplit(url)
    base, head, iid = (os.environ[f"REVIEW_{name}"] for name in ("BASE_SHA", "HEAD_SHA", "MR_IID"))
    mode = os.environ.get("REVIEW_MODE", "mr")
    if remote.scheme != "https" or not remote.hostname or remote.username is not None or remote.password is not None:
        raise ReviewFailure("GitLab 仓库地址无效")
    if mode == "mr":
        valid_target = SHA.fullmatch(base) and re.fullmatch(r"[1-9][0-9]{0,9}", iid)
    else:
        valid_target = mode == "commit" and not iid and (not base or SHA.fullmatch(base))
    if not valid_target or not SHA.fullmatch(head):
        raise ReviewFailure("审查目标的提交信息无效")

    git_token = os.environ.pop("REVIEW_GITLAB_TOKEN")
    model_key = os.environ.pop("REVIEW_MODEL_KEY")
    model_url = os.environ["REVIEW_MODEL_URL"]
    model_name = os.environ["REVIEW_MODEL_NAME"]
    # Local LM Studio: review_limits reads the actually loaded context/parallel and
    # overrides this value. The fallback only applies to online (non-LM-Studio) providers.
    context = int(os.environ.get("REVIEW_MODEL_CONTEXT", "32768"))
    context, concurrency = review_limits(model_url, model_name, model_key, context)
    ocr_home = work / "ocr"
    ocr_home.mkdir(mode=0o700)
    (ocr_home / "config.json").write_text(json.dumps({
        "language": "简体中文", "provider": "platform",
        "custom_providers": {"platform": {
            "protocol": "openai", "url": model_url, "api_key": model_key, "model": model_name,
        }},
    }), encoding="utf-8")
    repo = work / "repo"
    repo.mkdir()
    env = os.environ.copy() | {
        "OCR_HOME": str(ocr_home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "OCR_RAW_LOGGING": "0",
    }
    if concurrency == 1:
        # Review and analysis can queue behind each other on a single LM Studio slot.
        env.setdefault("OCR_LLM_TIMEOUT", "600")
    base = checkout(repo, url, base, head, iid, git_token, env, deadline)
    publish({"stage": "reviewing"})

    # Use the tool configuration selected by the platform, not rule files supplied by the MR.
    rules = ocr_home / "review-rules.json"
    rules.write_text('{"rules":[]}', encoding="utf-8")
    output = work / "result.json"
    prompt_budget = max(4096, min(200000, context - max(16384, context // 5)))
    command = [
        "ocr", "review", *(["--commit", head] if mode == "commit" else ["--from", base, "--to", head]),
        "--analysis", "--format", "json",
        "--audience", "agent", "--output", str(output), "--rule", str(rules), "--concurrency", str(concurrency),
        "--max-tokens", str(prompt_budget), "--max-tokens-budget", "0", "--analysis-max-tokens-budget", "0",
        # Bound tool-call rounds so a model stuck in submit_analysis retries writes a partial
        # report instead of looping until the context is exhausted (min allowed by OCR is 50).
        "--max-tools", "50",
        # Bound the per-task budget (minutes) so a model stuck emitting prose without tool
        # calls still freezes a recoverable report well before the outer 10-minute deadline.
        "--timeout", "5",
    ]
    exit_code, timed_out = run_ocr(command, repo, env, deadline)
    if not output.is_file() or output.stat().st_size > MAX_OUTPUT:
        if timed_out and not output.is_file():
            raise ReviewFailure("OCR 审查超时，未写出可恢复的报告")
        raise ReviewFailure("OCR 未生成可用报告，请检查模型的连通性、工具调用支持或变更范围")
    data = json.loads(output.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ReviewFailure("OCR 返回的报告格式无效")
    analysis_meta = data.get("analysis_meta") or {}
    recover_impact = (timed_out or analysis_meta.get("stop_reason") in {"compression", "empty_rounds", "timeout"}
                      or "analysis timed out" in (analysis_meta.get("errors") or []))
    review_recovered = recover_review(
        data, repo, base, head, env, deadline, model_url, model_name, model_key, context, timed_out=timed_out,
    )
    if (recover_impact and not data.get("analysis")
            and (data.get("review_status") or data.get("status")) != "skipped" and time.monotonic() < deadline):
        recovered = analyze_diff(repo, base, head, env, deadline, model_url, model_name, model_key, context)
        if recovered:
            data["analysis"] = recovered
            data["analysis_meta"] = {
                "execution_status": "completed", "declared_completion": "complete", "source": "diff",
            }
    return report_from_ocr(data, 0 if review_recovered else exit_code, (git_token, model_key))


def watch_worker() -> None:
    try:
        while os.read(0, 1):
            pass
    finally:
        # Docker removes the container and its anonymous volume when PID 1 exits.
        os._exit(1)


def main() -> int:
    signal.signal(signal.SIGTERM, lambda signum, _frame: os._exit(128 + signum))
    if os.environ.get("REVIEW_WATCH_WORKER") == "1":
        threading.Thread(target=watch_worker, daemon=True).start()
    try:
        deadline = time.monotonic() + int(os.environ.get("REVIEW_TIMEOUT", "1800")) - 15
        with tempfile.TemporaryDirectory(prefix="review-", dir="/work") as work:
            report = run(Path(work), deadline)
        if report["status"] == "failed":
            message = ("模型请求超时，本次未能完成审查" if "timeout" in report["review_failure_reasons"]
                       else "OCR 未完成审查，请检查模型配置后重试")
            publish({"result": report, "error": message})
            return 1
        publish({"result": report})
        return 0
    except ReviewFailure as error:
        publish({"error": str(error)})
    except subprocess.TimeoutExpired:
        publish({"error": "拉取代码或审查超时，请检查变更范围后重试"})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        publish({"error": "审查容器配置或 OCR 报告格式无效"})
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
