"""Run reviews in short-lived Kubernetes Jobs without a shared checkout."""
import json
import ssl
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from app.config import settings
from app.models import CodeReview, CodeScan
from app.services.code_review import CodeReviewError, ReviewStopRequested
from app.services.model_providers import inference_options

SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
LOG_PREFIX = "AUTOTEST_CODE_REVIEW "


def kubernetes_client() -> httpx.Client:
    try:
        token = (SERVICE_ACCOUNT / "token").read_text().strip()
        tls = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    except (OSError, ValueError):
        raise CodeReviewError("审查 Worker 未配置 Kubernetes 服务账号") from None
    return httpx.Client(base_url="https://kubernetes.default.svc", verify=tls, timeout=12, trust_env=False,
                        headers={"Authorization": f"Bearer {token}"})


def request(client: httpx.Client, method: str, path: str, *, allowed=(), **kwargs) -> httpx.Response:
    for attempt in range(3):
        try:
            response = client.request(method, path, **kwargs)
        except httpx.TransportError:
            if attempt == 2:
                break
        else:
            if response.is_success or response.status_code in allowed:
                return response
            if response.status_code in (401, 403):
                raise CodeReviewError("审查 Worker 无权操作 Kubernetes Job，请检查部署权限")
            if response.status_code not in (429, 500, 502, 503, 504):
                raise CodeReviewError(f"Kubernetes 拒绝执行审查任务（HTTP {response.status_code}）")
        time.sleep(attempt + 1)
    raise CodeReviewError("无法连接 Kubernetes 审查执行服务")


def runner_image(review: CodeReview | CodeScan) -> str:
    return (settings.code_scan_image if isinstance(review, CodeScan) else settings.code_review_image).strip()


def runner_environment(review: CodeReview | CodeScan, model: dict) -> dict[str, str]:
    common = {
        "REVIEW_HEAD_SHA": review.head_sha,
        "REVIEW_TIMEOUT": str(settings.code_review_timeout_seconds),
        "REVIEW_MODEL_URL": str(model["base_url"]),
        "REVIEW_MODEL_NAME": str(model["model"]),
    }
    if isinstance(review, CodeScan):
        return common | {"REVIEW_CLONE_URL": review.repository_url + ".git",
                         "SCAN_KIND": review.kind, "SCAN_BRANCH": review.branch,
                         "SCAN_MODEL_CONTEXT": str(model.get("context_window") or 32768),
                         "SCAN_MODEL_OUTPUT": str(model.get("max_tokens") or 1200),
                         "SCAN_MODEL_OPTIONS": json.dumps(inference_options(model))}
    return common | {
        "REVIEW_CLONE_URL": review.clone_url, "REVIEW_MODE": "commit" if review.mr_iid is None else "mr",
        "REVIEW_MR_IID": str(review.mr_iid) if review.mr_iid is not None else "", "REVIEW_BASE_SHA": review.base_sha,
    }


def job_spec(review: CodeReview | CodeScan, name: str, model: dict) -> dict:
    env = [{"name": key, "value": value} for key, value in runner_environment(review, model).items()]
    env.extend({"name": key, "valueFrom": {"secretKeyRef": {"name": name, "key": secret}}}
               for key, secret in (("REVIEW_GITLAB_TOKEN", "gitlab-token"), ("REVIEW_MODEL_KEY", "model-key")))
    return {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": settings.code_review_timeout_seconds,
            "ttlSecondsAfterFinished": 300,
            "template": {"spec": {
                "restartPolicy": "Never", "automountServiceAccountToken": False, "enableServiceLinks": False,
                "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001,
                                    "fsGroup": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
                "containers": [{
                    "name": "review", "image": runner_image(review), "imagePullPolicy": "Always",
                    "env": env,
                    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                        "capabilities": {"drop": ["ALL"]}},
                    "resources": {"requests": {"cpu": "100m", "memory": "128Mi", "ephemeral-storage": "256Mi"},
                                  "limits": {"cpu": "2", "memory": "2Gi", "ephemeral-storage": "5Gi"}},
                    "volumeMounts": [{"name": "workspace", "mountPath": "/work"}],
                }],
                "volumes": [{"name": "workspace", "emptyDir": {"sizeLimit": "4Gi"}}],
            }},
        },
    }


def start_job(client: httpx.Client, review: CodeReview | CodeScan, name: str, model: dict, model_key: str, token: str) -> None:
    namespace = settings.code_review_namespace
    jobs = f"/apis/batch/v1/namespaces/{namespace}/jobs"
    response = request(client, "POST", jobs, allowed=(409,), json=job_spec(review, name, model))
    if response.status_code == 409:
        response = request(client, "GET", f"{jobs}/{name}")
    uid = response.json()["metadata"]["uid"]
    # The Job starts its execution deadline while the Pod waits for this Secret.
    # A worker restart can safely reattach to the same Job and Secret.
    request(client, "POST", f"/api/v1/namespaces/{namespace}/secrets", allowed=(409,), json={
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque", "immutable": True,
        "metadata": {"name": name, "ownerReferences": [
            {"apiVersion": "batch/v1", "kind": "Job", "name": name, "uid": uid}
        ]},
        "stringData": {"gitlab-token": token, "model-key": model_key},
    })


def log_events(logs: str) -> tuple[bool, dict | None]:
    started = False
    report = None
    for line in logs.splitlines():
        if not line.startswith(LOG_PREFIX):
            continue
        try:
            event = json.loads(line[len(LOG_PREFIX):])
        except ValueError:
            continue
        if isinstance(event, dict):
            started = started or event.get("stage") == "reviewing"
            if isinstance(event.get("result"), dict) or isinstance(event.get("error"), str):
                report = event
    return started, report


def wait_for_job(client: httpx.Client, name: str, on_reviewing: Callable[[], None],
                 should_stop: Callable[[], bool]) -> dict:
    namespace = settings.code_review_namespace
    job_path = f"/apis/batch/v1/namespaces/{namespace}/jobs/{name}"
    pods_path = f"/api/v1/namespaces/{namespace}/pods"
    deadline = time.monotonic() + settings.code_review_timeout_seconds + 60
    reviewing = False
    while time.monotonic() < deadline:
        if should_stop():
            raise ReviewStopRequested
        job = request(client, "GET", job_path).json()
        terminal = next((condition for condition in job.get("status", {}).get("conditions", [])
                         if condition.get("type") in {"Complete", "Failed"} and condition.get("status") == "True"), None)
        pods = request(client, "GET", pods_path, params={"labelSelector": f"job-name={name}"}).json().get("items", [])
        pod = next((item for item in pods if any(owner["uid"] == job["metadata"]["uid"]
                   for owner in item["metadata"].get("ownerReferences", []))), None)
        pod_running = pod and pod.get("status", {}).get("phase") in {"Running", "Succeeded", "Failed"}
        if pod and (terminal or (pod_running and not reviewing)):
            logs = request(client, "GET", f"{pods_path}/{pod['metadata']['name']}/log", allowed=(400, 404),
                           params={"container": "review", "limitBytes": 1500000})
            if logs.is_success:
                started, report = log_events(logs.text)
                if started and not reviewing:
                    reviewing = True
                    on_reviewing()
                if terminal and report:
                    return report
        if terminal:
            if terminal.get("reason") == "DeadlineExceeded":
                raise CodeReviewError("审查任务超时，请检查变更范围后重试")
            raise CodeReviewError("审查容器未返回结果，请检查镜像拉取和任务资源")
        time.sleep(4)
    raise CodeReviewError("等待审查容器超时")


def delete_job(client: httpx.Client, name: str) -> None:
    path = f"/apis/batch/v1/namespaces/{settings.code_review_namespace}/jobs/{name}"
    request(client, "DELETE", path, allowed=(404,), params={"propagationPolicy": "Background"})


def stop_job(client: httpx.Client, name: str) -> None:
    namespace = settings.code_review_namespace
    job_path = f"/apis/batch/v1/namespaces/{namespace}/jobs/{name}"
    pods_path = f"/api/v1/namespaces/{namespace}/pods"
    request(client, "DELETE", job_path, allowed=(404,), params={"propagationPolicy": "Foreground"})
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        job = request(client, "GET", job_path, allowed=(404,))
        if job.status_code == 404:
            pods = request(client, "GET", pods_path, params={"labelSelector": f"job-name={name}"}).json()
            if not pods.get("items"):
                return
        time.sleep(1)
    raise CodeReviewError("等待 Kubernetes 审查任务清理超时")
