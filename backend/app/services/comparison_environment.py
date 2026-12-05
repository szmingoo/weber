"""Database-backed comparison environments with request-scoped host routing."""
import copy
import hashlib
import ipaddress
import re
import secrets

from sqlalchemy import delete, select, update

from app.config import settings
from app.database import SyncSessionLocal
from app.models import PlatformAppSetting, ScheduledTask, TaskExecution, TestClientData, TestOfflineClientData, TestOnlineClientData, TestTask
from app.services.client_reparse_guard import compare_gate
from app.services.execution_phase import COMPARE_OPEN

KEY = "client_comparison_environment"
MISSING_DATA = "对比数据不存在，请新建任务并重新选择测试数据"
PREPARE_REQUIRED = "当前环境的 JSON 尚未准备完成，请先执行一键重解析"
PROFILES = {
    "pre89": {"label": "预发环境89", "hosts": {"api.designorder.cn": "47.103.98.89", "dtf.designorder.cn": "47.103.98.89"}},
    "pre223": {"label": "预发环境223", "hosts": {"api.designorder.cn": "47.102.138.223", "dtf.designorder.cn": "10.20.10.66"}},
    "production": {"label": "线上", "hosts": {}},
}
TEST_HOSTS = {host: "10.20.60.100" for host in ("api.private.designorder.cn", "dtf.private.designorder.cn", "oss.private.designorder.cn")}
CATALOG_SUFFIX = "/designBackend/v3/doMistServer/esResource/findByConditionPlus"


def hosts_text(hosts):
    return "\n".join(f"{ip} {domain}" for domain, ip in hosts.items())


def parse_hosts(value):
    result = {}
    for line in value.splitlines():
        parts = line.split("#", 1)[0].split()
        if not parts:
            continue
        if len(parts) < 2:
            raise ValueError("hosts 格式应为：IP 域名，可在同一行填写多个域名")
        try:
            address = str(ipaddress.ip_address(parts[0]))
        except ValueError:
            raise ValueError("hosts 中的 IP 地址无效") from None
        for raw in parts[1:]:
            domain = raw.lower().rstrip(".")
            if len(domain) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in domain.split(".")):
                raise ValueError("hosts 中的域名无效，请勿填写协议、端口或路径")
            if domain in result and result[domain] != address:
                raise ValueError(f"域名 {domain} 配置了多个 IP")
            result[domain] = address
    return result


def _defaults():
    return [{"id": "test", "name": "测试环境", "source": "private", "hosts": hosts_text(TEST_HOSTS)},
            *[{"id": key, "name": value["label"], "source": "public", "hosts": hosts_text(value["hosts"])} for key, value in PROFILES.items()]]


def _state(db):
    row = db.scalar(select(PlatformAppSetting).where(PlatformAppSetting.key == KEY).execution_options(populate_existing=True))
    value = copy.deepcopy(row.value or {}) if row else {}
    value.setdefault("profiles", _defaults())
    legacy = value.get("environment", "production")
    value.setdefault("selected_ids", ["test", legacy if legacy in PROFILES else "production"])
    value.setdefault("revision", 0)
    value.setdefault("version", 0)
    return value


def _pair_key(ids):
    if ids[0] == "test" and ids[1] in PROFILES:
        return ids[1]
    return "pair_" + hashlib.sha256("|".join(ids).encode()).hexdigest()[:24]


def selection(db=None):
    if db is None:
        with SyncSessionLocal() as session:
            return selection(session)
    state = _state(db)
    return _pair_key(state["selected_ids"]), int(state["revision"])


def selected_environment(db=None):
    return selection(db)[0]


def selected_labels(db=None):
    if db is None:
        with SyncSessionLocal() as session:
            return selected_labels(session)
    state = _state(db)
    by_id = {profile["id"]: profile for profile in state["profiles"]}
    return {side: by_id[key]["name"] for side, key in zip(("offline", "online"), state["selected_ids"])}


def _service_domains(source):
    suffix = "private.designorder.cn" if source == "private" else "designorder.cn"
    return f"api.{suffix}", f"dtf.{suffix}"


def _host_conflicts(profiles):
    mappings = {}
    for profile in profiles:
        hosts = parse_hosts(profile["hosts"])
        mappings[profile["id"]] = {domain: hosts[domain] for domain in _service_domains(profile["source"]) if domain in hosts}
    return {identifier: [other_id for other_id, other in mappings.items() if identifier != other_id and
                        any(hosts[domain] != other[domain] for domain in hosts.keys() & other.keys())]
            for identifier, hosts in mappings.items()}


def environment_view(db=None):
    if db is None:
        with SyncSessionLocal() as session:
            return environment_view(session)
    state = _state(db)
    by_id = {item["id"]: item for item in state["profiles"]}
    labels = {side: by_id[key]["name"] for side, key in zip(("offline", "online"), state["selected_ids"])}
    return {"environment": _pair_key(state["selected_ids"]), "revision": state["revision"], "version": state["version"],
            "label": labels["online"], "test_label": labels["offline"], "labels": labels,
            "selected_ids": state["selected_ids"], "items": state["profiles"], "host_conflicts": _host_conflicts(state["profiles"]),
            "options": [{"value": profile["id"], "label": profile["name"]} for profile in state["profiles"]]}


def _editable(db, version):
    from app.workers.data_sync import catalog_sync_in_progress
    from app.services.catalog_run import catalog_pending_count
    if not compare_gate(db) or db.scalar(select(TaskExecution.id).where(COMPARE_OPEN).limit(1)):
        raise ValueError("重解析或数据对比正在进行，请完成后再修改环境配置")
    state = _state(db)
    if version is not None and version != state["version"]:
        raise ValueError("环境配置已更新，请刷新页面后重试")
    if catalog_sync_in_progress():
        raise ValueError("文件目录正在同步，请稍后再修改环境配置")
    for identifier in db.scalars(select(ScheduledTask.id).where(ScheduledTask.delete.is_(False), ScheduledTask.enabled.is_(True))):
        if catalog_pending_count(identifier):
            raise ValueError("定时数据对比仍有待执行文件，请完成后再修改环境配置")
    return state


def _persist(db, state, invalidate):
    state["version"] += 1
    state["environment"] = _pair_key(state["selected_ids"])
    if invalidate:
        state["revision"] += 1
        db.execute(update(TestTask).where(TestTask.type == "data_upload", TestTask.sub_type.in_(["client", "3d", "cloud_upload"]))
                   .values(test_client_data_id=None, online_engineering_id=None, offline_engineering_id=None, status=0))
        for model in (TestClientData, TestOnlineClientData, TestOfflineClientData):
            db.execute(delete(model))
    row = db.get(PlatformAppSetting, KEY)
    if row is None:
        db.add(PlatformAppSetting(key=KEY, value=state))
    else:
        row.value = state
    db.commit()
    return environment_view(db)


def _validate_selected_hosts(state):
    selected = [profile for profile in state["profiles"] if profile["id"] in state["selected_ids"]]
    if any(_host_conflicts(selected).values()):
        raise ValueError("所选环境的 API/DTF hosts 中存在相同域名指向不同 IP，请选择其他环境组合")


def select_environments(ids, version=None):
    if len(ids) != 2 or len(set(ids)) != 2:
        raise ValueError("请选择两个不同的对比环境")
    with SyncSessionLocal() as db:
        state = _editable(db, version)
        if any(key not in {profile["id"] for profile in state["profiles"]} for key in ids):
            raise ValueError("所选环境不存在，请刷新页面")
        previous_ids = state["selected_ids"]
        state["selected_ids"] = list(ids)
        _validate_selected_hosts(state)
        if previous_ids == ids:
            return environment_view(db)
        return _persist(db, state, True)


def change_environment(environment):
    """Compatibility for existing clients; new clients submit two environment IDs."""
    if environment not in PROFILES:
        raise ValueError("对比环境无效")
    return select_environments(["test", environment])


def save_environment(payload, identifier=None):
    name = payload["name"].strip()
    if not name:
        raise ValueError("请输入环境名称")
    profile = {"name": name, "source": payload["source"], "hosts": hosts_text(parse_hosts(payload["hosts"]))}
    with SyncSessionLocal() as db:
        state = _editable(db, payload["version"])
        if any(item["name"].casefold() == name.casefold() and item["id"] != identifier for item in state["profiles"]):
            raise ValueError("环境名称已存在")
        if identifier is None:
            profile["id"] = secrets.token_hex(8)
            state["profiles"].append(profile)
            return _persist(db, state, False)
        previous = next((item for item in state["profiles"] if item["id"] == identifier), None)
        if previous is None:
            raise ValueError("环境不存在")
        profile["id"] = identifier
        if previous == profile:
            return environment_view(db)
        state["profiles"] = [profile if item["id"] == identifier else item for item in state["profiles"]]
        if identifier in state["selected_ids"]:
            _validate_selected_hosts(state)
        return _persist(db, state, identifier in state["selected_ids"])


def delete_environment(identifier, version):
    with SyncSessionLocal() as db:
        state = _editable(db, version)
        if identifier in state["selected_ids"]:
            raise ValueError("该环境正在用于数据对比，请先选择其他两个环境")
        if not any(item["id"] == identifier for item in state["profiles"]):
            raise ValueError("环境不存在")
        state["profiles"] = [item for item in state["profiles"] if item["id"] != identifier]
        return _persist(db, state, False)


def sources(environment=None, db=None):
    if db is None:
        with SyncSessionLocal() as session:
            return sources(environment, session)
    state = _state(db)
    ids = state["selected_ids"]
    if environment is not None and environment != _pair_key(ids):
        if environment not in PROFILES:
            raise ValueError("对比环境已更新")
        ids = ["test", environment]
    by_id = {item["id"]: item for item in state["profiles"]}
    result = []
    for side, identifier in zip(("offline", "online"), ids):
        profile = by_id[identifier]
        private = profile["source"] == "private"
        config_side = "offline" if private else "online"
        domain, dtf = _service_domains(profile["source"])
        result.append({"side": side, "label": profile["name"], "environment_id": identifier, "environment": _pair_key(ids),
                       "hosts": parse_hosts(profile["hosts"]), "data_url": f"https://{domain}{CATALOG_SUFFIX}",
                       "api_base": f"https://{domain}/designBackend/v3", "pid": str(getattr(settings, f"{config_side}_data_pid")),
                       "token": getattr(settings, f"{config_side}_data_access_token"), "dtf_url": f"https://{dtf}/api/tasks",
                       "oss_base": "https://oss.private.designorder.cn/designorder/" if private else "https://designorder.oss-cn-shanghai.aliyuncs.com/",
                       "environment_revision": state["revision"]})
    return result


def environment_revision(db=None):
    return selection(db)[1]

