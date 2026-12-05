import hashlib
import json
import logging
import time
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlencode

from sqlalchemy import select

from app.config import settings
from app.database import SyncSessionLocal
from app.models import TestClientData, TestOfflineClientData, TestOnlineClientData
from app.services.execution_snapshot import execution_json_paths, rematch_task_catalog, snapshot_tasks_from_catalog
from app.services.private_http import HttpStatusError, https_request, https_stream_to_path
from app.services.private_http import host_scope
from app.services.comparison_environment import selection, sources as environment_sources
from app.services.redis_locks import CATALOG_LOCK_KEY, redis_client
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

_CATALOG_FINGERPRINT_KEY = "autotest:catalog_fingerprint"
_CATALOG_SYNCED_AT_KEY = "autotest:catalog_synced_at"
_LEGACY_CATALOG_LOCK_KEY = "autotest:catalog_sync_lock"


def _redis():
    return redis_client()


def _records_fingerprint(online: list[dict], offline: list[dict]) -> str:
    payload = {
        "online": sorted((str(item["id"]), str(item.get("name") or "")) for item in online),
        "offline": sorted((str(item["id"]), str(item.get("name") or "")) for item in offline),
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _https_post(url: str, data: bytes, headers: dict[str, str], timeout: int) -> tuple[int, str | None, bytes, str]:
    return https_request(url, method="POST", data=data, headers=headers, timeout=timeout)


def catalog_sync_in_progress() -> bool:
    redis = _redis()
    return bool(redis.get(CATALOG_LOCK_KEY) or redis.get(_LEGACY_CATALOG_LOCK_KEY))


def _touch_catalog_lock(redis, ttl: int) -> None:
    redis.expire(CATALOG_LOCK_KEY, ttl)


def _catalog_is_empty() -> bool:
    with SyncSessionLocal() as db:
        return db.query(TestClientData).count() == 0


def _fetch_side(url: str, pid: str, access_token: str, table_name: str) -> list[dict] | None:
    if not access_token:
        raise ValueError(f"{table_name}目录访问令牌未配置")
    return _request_data(url, pid, access_token)


def _response_preview(url: str, status: int, content_type: str | None, raw: bytes, peer: str = "") -> str:
    snippet = raw[:300].decode("utf-8", errors="replace").replace("\n", " ").strip()
    peer_part = f" peer={peer}" if peer else ""
    return f"{url} HTTP {status}{peer_part} content-type={content_type or ''} body={snippet!r}"


def _parse_catalog_payload(url: str, status: int, content_type: str | None, raw: bytes, peer: str = "") -> list[dict]:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text or text[0] not in "{[":
        raise ValueError(_response_preview(url, status, content_type, raw, peer))
    try:
        response_data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(_response_preview(url, status, content_type, raw, peer)) from exc
    if not isinstance(response_data, dict):
        raise ValueError(f"{url} 返回的 JSON 不是对象")
    if status != 200 or response_data.get("success") is not True or response_data.get("code") not in (200, "200"):
        raise ValueError(f"目录请求未成功处理（HTTP {status}）")
    result = response_data.get("result")
    if not isinstance(result, list):
        raise ValueError(f"{url} 返回的 result 不是数组")
    return [item for item in result if isinstance(item, dict) and item.get("id") is not None]


def _request_data(url: str, pid: str, access_token: str) -> list[dict]:
    payload = {
        "conditionRelationship": "or",
        "conditions": [{"includeAllChildren": False, "pid": pid, "types": ["file", "folder"]}],
        "sortVo": {"orderBy": "businessSort", "sort": "desc"},
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    headers = {
        "x-access-token": access_token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Connection": "close",
        "User-Agent": "autotest-catalog-sync/1.0",
    }
    entries, pages = {}, set()
    for number in range(1, 1001):
        full_url = url.split("?", 1)[0] + "?" + urlencode({"pageNumber": number, "pageSize": 200, "currentApp": "shanshe2"})
        status, content_type, raw, peer = _https_post(full_url, payload_bytes, headers, timeout=30)
        rows = _parse_catalog_payload(full_url, status, content_type, raw, peer)
        if not rows:
            return list(entries.values())
        fingerprint = tuple(str(row["id"]) for row in rows)
        if fingerprint in pages:
            raise ValueError("目录分页未前进，无法读取完整文件列表")
        pages.add(fingerprint)
        for row in rows:
            if row.get("type") == "file":
                entries[str(row["id"])] = row
    raise ValueError("目录超过分页上限")


def _sync_records(model: type[TestOnlineClientData] | type[TestOfflineClientData], records: Iterable[dict]) -> int:
    incoming: dict[str, dict[str, str]] = {}
    for record in records:
        engineering_id = str(record["id"])
        incoming[engineering_id] = {
            "engineering_id": engineering_id,
            "name": str(record.get("name") or ""),
            "project_part_file_type": str(record.get("projectPart_file_type") or ""),
        }
    with SyncSessionLocal() as db:
        existing_rows = list(db.query(model).all())
        by_id: dict[str, TestOnlineClientData | TestOfflineClientData] = {}
        for row in existing_rows:
            current = by_id.get(row.engineering_id)
            if current is None:
                by_id[row.engineering_id] = row
            else:
                db.delete(row)
        for engineering_id, payload in incoming.items():
            row = by_id.get(engineering_id)
            if row is None:
                db.add(model(**payload))
                continue
            row.name = payload["name"]
            row.project_part_file_type = payload["project_part_file_type"]
        for engineering_id, row in by_id.items():
            if engineering_id not in incoming:
                db.delete(row)
        db.commit()
    return len(incoming)


def _apply_catalog(online_records: list[dict] | None, offline_records: list[dict] | None) -> dict[str, int]:
    online_saved = 0
    offline_saved = 0
    if online_records is not None:
        online_saved = _sync_records(TestOnlineClientData, online_records)
    if offline_records is not None:
        offline_saved = _sync_records(TestOfflineClientData, offline_records)
    refresh = _refresh_test_data()
    return {
        "online_saved": online_saved,
        "offline_saved": offline_saved,
        "catalog_matched": refresh["matched"],
        "rebound": refresh["rebound"],
        "cleared": refresh["cleared"],
        "unchanged": 0,
    }


def ensure_catalog() -> dict[str, int | str]:
    """全量同步目录。锁被占用时等到对方提交后直接用它写入的结果，不再拉第二遍。"""
    lock_ttl = max(30, int(settings.catalog_sync_lock_seconds))
    deadline = time.time() + lock_ttl
    while True:
        if catalog_sync_in_progress():
            if time.time() >= deadline:
                return {"skipped": 1, "reason": "lock_timeout"}
            time.sleep(0.25)
            if not catalog_sync_in_progress():
                return {"skipped": 1, "reason": "waited"}
            continue
        result = sync_catalog(force=True, wait=False)
        if str(result.get("reason") or "") != "locked":
            return result
        if time.time() >= deadline:
            return {"skipped": 1, "reason": "lock_timeout"}
        time.sleep(0.25)


def sync_catalog(*, force: bool = False, wait: bool = True) -> dict[str, int | str]:
    redis = _redis()
    debounce = max(0, int(settings.catalog_sync_debounce_seconds))
    now = time.time()

    lock_ttl = max(30, int(settings.catalog_sync_lock_seconds))
    redis.delete(_LEGACY_CATALOG_LOCK_KEY)
    acquired = bool(redis.set(CATALOG_LOCK_KEY, "1", nx=True, ex=lock_ttl))
    if not acquired:
        if not wait:
            return {"skipped": 1, "reason": "locked"}
        deadline = now + lock_ttl
        while time.time() < deadline:
            time.sleep(0.25)
            if redis.get(CATALOG_LOCK_KEY) is None:
                break
        if redis.get(CATALOG_LOCK_KEY) is not None:
            return {"skipped": 1, "reason": "lock_timeout"}
        if not force and not _catalog_is_empty():
            return {"skipped": 1, "reason": "waited"}
        acquired = bool(redis.set(CATALOG_LOCK_KEY, "1", nx=True, ex=lock_ttl))
        if not acquired:
            return {"skipped": 1, "reason": "lock_timeout"}

    try:
        # Serialize taking the configuration snapshot with configuration writes.
        # The catalog Redis lock then prevents changes throughout network I/O.
        from sqlalchemy import text
        from app.services.client_reparse_guard import GATE
        with SyncSessionLocal() as guard_db:
            guard_db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": GATE})
            environment, revision = selection(guard_db)
            sources = {source["side"]: source for source in environment_sources(db=guard_db)}
        cache_suffix = f":{environment}:{revision}"
        synced_key = _CATALOG_SYNCED_AT_KEY + cache_suffix
        fingerprint_key = _CATALOG_FINGERPRINT_KEY + cache_suffix
        if not force:
            last = redis.get(synced_key)
            if last is not None and time.time() - float(last) < debounce and not _catalog_is_empty():
                return {"skipped": 1, "reason": "debounce"}
        errors: list[str] = []
        online_records: list[dict] | None = None
        offline_records: list[dict] | None = None
        try:
            with host_scope(sources["online"]["hosts"]):
                online_records = _fetch_side(sources["online"]["data_url"], sources["online"]["pid"], sources["online"]["token"], TestOnlineClientData.__tablename__)
        except Exception as exc:
            logger.exception("online catalog fetch failed")
            errors.append(f"online: {exc}")
        _touch_catalog_lock(redis, lock_ttl)
        try:
            with host_scope(sources["offline"]["hosts"]):
                offline_records = _fetch_side(sources["offline"]["data_url"], sources["offline"]["pid"], sources["offline"]["token"], TestOfflineClientData.__tablename__)
        except Exception as exc:
            logger.exception("offline catalog fetch failed")
            errors.append(f"offline: {exc}")
        _touch_catalog_lock(redis, lock_ttl)
        if errors:
            if _catalog_is_empty():
                raise RuntimeError("; ".join(errors))
            logger.warning("catalog fetch failed; keep existing catalog: %s", "; ".join(errors))
            return {"skipped": 1, "reason": "fetch_failed"}

        fingerprint = _records_fingerprint(online_records or [], offline_records or [])
        previous = redis.get(fingerprint_key)
        if previous == fingerprint and not _catalog_is_empty():
            return {
                "unchanged": 1,
                "online_saved": len(online_records or []),
                "offline_saved": len(offline_records or []),
            }

        from sqlalchemy import text
        from app.services.client_reparse_guard import GATE
        with SyncSessionLocal() as guard_db:
            guard_db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": GATE})
            if selection(guard_db) != (environment, revision):
                return {"skipped": 1, "reason": "environment_changed"}
            applied = _apply_catalog(online_records, offline_records)
            redis.set(fingerprint_key, fingerprint)
            redis.set(synced_key, str(time.time()))
        return applied
    finally:
        redis.delete(CATALOG_LOCK_KEY, _LEGACY_CATALOG_LOCK_KEY)


def download_execution_json(
    execution_id: int,
    online_engineering_id: str,
    offline_engineering_id: str,
) -> tuple[Path, Path]:
    online_path, offline_path = execution_json_paths(execution_id)
    mark = time.perf_counter()
    _request_client_tasks(settings.online_client_task_url, online_engineering_id, online_path)
    dtf_online = time.perf_counter() - mark
    mark = time.perf_counter()
    _request_client_tasks(settings.offline_client_task_url, offline_engineering_id, offline_path)
    dtf_offline = time.perf_counter() - mark
    logger.info(
        "download timing execution_id=%s dtf_online=%.3fs dtf_offline=%.3fs online_bytes=%s offline_bytes=%s",
        execution_id,
        dtf_online,
        dtf_offline,
        online_path.stat().st_size if online_path.exists() else 0,
        offline_path.stat().st_size if offline_path.exists() else 0,
    )
    return online_path, offline_path


def _refresh_test_data() -> dict[str, int]:
    with SyncSessionLocal() as db:
        snapshot_tasks_from_catalog(db)
        db.flush()
        rows = db.execute(
            select(TestOnlineClientData, TestOfflineClientData)
            .join(TestOfflineClientData, TestOfflineClientData.name == TestOnlineClientData.name)
            .order_by(TestOnlineClientData.name.asc())
        ).all()
        desired: dict[str, tuple[str, str, str]] = {}
        for online, offline in rows:
            if online.name not in desired:
                desired[online.name] = (
                    str(online.engineering_id),
                    str(offline.engineering_id),
                    str(online.project_part_file_type or ""),
                )
        existing = {row.name: row for row in db.query(TestClientData).all()}
        for name, (online_id, offline_id, file_type) in desired.items():
            row = existing.get(name)
            if row is None:
                db.add(
                    TestClientData(
                        online_engineering_id=online_id,
                        offline_engineering_id=offline_id,
                        name=name,
                        project_part_file_type=file_type,
                    )
                )
                continue
            row.online_engineering_id = online_id
            row.offline_engineering_id = offline_id
            row.project_part_file_type = file_type
        for name, row in existing.items():
            if name not in desired:
                db.delete(row)
        db.flush()
        rematch = rematch_task_catalog(db)
        db.commit()
        return {"matched": len(desired), **rematch}


def _request_client_tasks(url: str, engineering_id: str, output_path: Path) -> Path:
    payload = {
        "filter": {
            "taskCategory": "PROCESS",
            "engineeringId": engineering_id,
        },
        "page": {
            "pageNumber": 1,
            "pageSize": settings.client_task_page_size,
        },
    }
    request_headers = {"Content-Type": "application/json", "Accept-Encoding": "identity", "Connection": "close"}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        try:
            https_stream_to_path(
                url,
                output_path,
                method="POST",
                data=json.dumps(payload).encode("utf-8"),
                headers=request_headers,
            )
        except HttpStatusError as exc:
            raise ValueError(
                _response_preview(exc.url, exc.status, exc.content_type, exc.preview, exc.peer)
            ) from exc
        return output_path
    except Exception:
        output_path.unlink(missing_ok=True)
        raise


@celery_app.task(name="sync_online_data")
def sync_online_data() -> dict[str, int | str]:
    return sync_catalog(force=True)


@celery_app.task(name="sync_offline_data")
def sync_offline_data() -> dict[str, int | str]:
    return sync_catalog(force=True)


