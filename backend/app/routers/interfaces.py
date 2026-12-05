from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.apitest.case_types import ALL_KEYS, types_by_group
from app.apitest.generator import generate_cases as gen_non_business_cases
from app.apitest.post_operations import PostOperation
from app.apitest.pre_operations import PreOperation
from app.database import get_db
from app.models import ApiInterface, ApiTestCase
from app.schemas import (
    ApiInterfaceCreate,
    ApiInterfaceListOut,
    ApiInterfaceLockOut,
    ApiInterfaceOut,
    ApiInterfaceUpdate,
    ApiTestCaseCreate,
    ApiTestCaseOut,
    ApiTestCaseUpdate,
    GenerateCasesIn,
    GenerateCasesOut,
    serialize_dt_token,
)
from app.routers.url_lock import acquire, busy_holder, release
from app.services.case_gen_lock import (
    CasesBusy,
    cases_holder,
    cases_lock,
    generate_lock,
)
from app.services.schedule_timing import shanghai_now
from app.services.api_interface_har import parse_api_interface_har
from app.services.api_interface_swagger import parse_swagger
from app.services.api_test_concurrency import (
    BUSY_DETAIL,
    CASE_CONFLICT_DETAIL,
    INTERFACE_CONFLICT_DETAIL,
)
from app.services.api_test_case_files import (
    discard_case_files,
    discard_cases_files,
    discard_unreferenced,
    settle_case_files,
    strip_interface_files,
)
from app.services.api_test_file_storage import extract_file_paths

router = APIRouter(prefix="/api/interfaces", tags=["interfaces"])

ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"})



_CONFIG_KEYS = ("params", "headers", "body_mode", "body_text", "form", "timeout", "verify_ssl")


class ApiInterfaceHarImport(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_b64: str  # 不限制导入文件大小


def _validate_method(method: str) -> None:
    if method not in ALLOWED_METHODS:
        raise HTTPException(status_code=400, detail=f"不支持的请求方法：{method}")


def _normalize_config(config: dict | None) -> dict:
    if not isinstance(config, dict):
        return {}
    cleaned = {key: config[key] for key in _CONFIG_KEYS if key in config}
    return cleaned


def _normalize_case_config(config: dict | None) -> dict:
    cleaned = _normalize_config(config)
    if isinstance(config, dict):
        cleaned.update({key: config[key] for key in ("method", "url") if key in config})
        if "pre_operations" in config:
            try:
                pre_operations = TypeAdapter(list[PreOperation]).validate_python(config["pre_operations"])
            except ValidationError:
                raise HTTPException(status_code=422, detail="前置操作配置格式错误") from None
            if len(pre_operations) > 200 or len({item.id for item in pre_operations}) != len(pre_operations):
                raise HTTPException(status_code=422, detail="前置操作最多 200 项，且标识不能重复")
            cleaned["pre_operations"] = [item.model_dump() for item in pre_operations]
        if "post_operations" in config:
            try:
                operations = TypeAdapter(list[PostOperation]).validate_python(config["post_operations"])
            except ValidationError:
                raise HTTPException(status_code=422, detail="后置操作配置格式错误") from None
            if len(operations) > 200 or len({item.id for item in operations}) != len(operations):
                raise HTTPException(status_code=422, detail="后置操作最多 200 项，且标识不能重复")
            cleaned["post_operations"] = [item.model_dump() for item in operations]
    return cleaned


async def _require_database_access(config: dict | None, request: Request, db: AsyncSession) -> None:
    operations = (config.get("pre_operations", []) + config.get("post_operations", [])) if isinstance(config, dict) else []
    if isinstance(operations, list) and any(isinstance(item, dict) and (item.get("type") == "database" or item.get("source") == "database") for item in operations):
        from app.routers.project_config import require_project_config
        await require_project_config(request, db)


def _base_case_config(interface: ApiInterface) -> dict:
    cfg = interface.config if isinstance(interface.config, dict) else {}
    base = {
        "method": interface.method,
        "url": interface.url,
        "params": cfg.get("params") or [],
        "headers": cfg.get("headers") or [],
        "body_mode": cfg.get("body_mode") or "none",
        "body_text": cfg.get("body_text") or "",
        "form": cfg.get("form") or [],
        "timeout": cfg.get("timeout") if isinstance(cfg.get("timeout"), int) else 30,
        "verify_ssl": bool(cfg.get("verify_ssl")),
    }
    return base


async def _get_interface_or_404(db: AsyncSession, interface_id: int) -> ApiInterface:
    interface = await db.get(ApiInterface, interface_id)
    if interface is None or interface.delete:
        raise HTTPException(status_code=404, detail="接口不存在")
    return interface


@router.get("/case-types")
async def list_case_types():
    """返回非业务用例的角度类型分组元数据（前端生成用例弹窗用）。"""
    return {"groups": types_by_group()}


@router.get("", response_model=ApiInterfaceListOut)
async def list_interfaces(
    name: str = Query(default=""),
    url: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    query = select(ApiInterface).where(ApiInterface.delete.is_(False))
    count_query = select(func.count()).select_from(ApiInterface).where(ApiInterface.delete.is_(False))
    name_kw = name.strip()
    if name_kw:
        like = f"%{name_kw}%"
        query = query.where(ApiInterface.name.ilike(like))
        count_query = count_query.where(ApiInterface.name.ilike(like))
    url_kw = url.strip()
    if url_kw:
        like = f"%{url_kw}%"
        query = query.where(ApiInterface.url.ilike(like))
        count_query = count_query.where(ApiInterface.url.ilike(like))
    total = int(await db.scalar(count_query) or 0)
    result = await db.execute(
        query.order_by(ApiInterface.id.desc()).offset((page - 1) * page_size).limit(page_size)
    )
    return ApiInterfaceListOut(
        items=list(result.scalars().all()), total=total, page=page, page_size=page_size
    )


@router.post("/import-har")
async def parse_interface_import_har(payload: ApiInterfaceHarImport):
    if not payload.filename.lower().endswith(".har"):
        raise HTTPException(status_code=400, detail="仅支持 Charles 导出的 .har 文件")
    try:
        items = parse_api_interface_har(payload.content_b64)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for item in items:
        try:
            _validate_method(item["method"])
            ApiInterfaceCreate.model_validate(item)
        except HTTPException as exc:
            raise HTTPException(status_code=400, detail=f"第 {item['entry']} 条请求校验失败：{exc.detail}") from exc
        except ValidationError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"第 {item['entry']} 条请求校验失败：URL 路径不能超过 128 个字符，请求地址不能超过 2048 个字符",
            ) from exc
    return {"items": items}


@router.post("/parse-swagger")
def preview_swagger_interfaces(document: dict):
    try:
        return {"items": parse_swagger(document, ALLOWED_METHODS)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _new_interface(payload: ApiInterfaceCreate) -> ApiInterface:
    _validate_method(payload.method)
    now = shanghai_now()
    return ApiInterface(
        name=payload.name.strip(),
        method=payload.method,
        url=payload.url.strip(),
        # 接口维度不保存服务端文件：新增时即抹掉 form 行的 file_path
        config=strip_interface_files(_normalize_config(payload.config)),
        schema_=payload.schema,
        created_at=now,
        updated_at=now,
    )


@router.post("/import-swagger", status_code=201)
async def import_swagger_interfaces(items: list[ApiInterfaceCreate], db: AsyncSession = Depends(get_db)):
    if not items:
        raise HTTPException(status_code=400, detail="请至少选择一个接口")
    interfaces = [_new_interface(item) for item in items]
    db.add_all(interfaces)
    await db.commit()
    return {"created": len(interfaces)}


@router.post("", response_model=ApiInterfaceOut, status_code=201)
async def create_interface(payload: ApiInterfaceCreate, db: AsyncSession = Depends(get_db)):
    interface = _new_interface(payload)
    db.add(interface)
    await db.commit()
    await db.refresh(interface)
    return interface


@router.get("/{interface_id}", response_model=ApiInterfaceOut)
async def get_interface(interface_id: int, db: AsyncSession = Depends(get_db)):
    return await _get_interface_or_404(db, interface_id)


@router.get("/{interface_id}/lock-status", response_model=ApiInterfaceLockOut)
async def get_interface_lock_status(interface_id: int, db: AsyncSession = Depends(get_db)):
    """返回该接口是否被别的操作占用（用例锁或 URL 锁任一被持有即忙碌）。"""
    interface = await _get_interface_or_404(db, interface_id)
    return ApiInterfaceLockOut(
        busy=busy_holder(interface.url) is not None or cases_holder(interface_id) is not None
    )


@router.put("/{interface_id}", response_model=ApiInterfaceOut)
async def update_interface(interface_id: int, payload: ApiInterfaceUpdate, db: AsyncSession = Depends(get_db)):
    interface = await _get_interface_or_404(db, interface_id)
    # 该 URL 正在压测或调试时，禁止修改（避免别人边测边被改）
    if busy_holder(interface.url) is not None:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)
    old_paths = extract_file_paths(interface.config)
    url_token = None
    try:
        with cases_lock(interface_id, "维护接口"):
            # 整个修改过程持有 URL 锁：补上「A 正在改接口、B 同时发起压测/调试」的反向互斥
            url_token, busy = await acquire(interface.url, "maintain", ttl=30)
            if busy:
                raise HTTPException(status_code=409, detail=BUSY_DETAIL)
            # 加锁后取最新值再比对，避免会话缓存读到旧 updated_at 而漏判冲突
            await db.refresh(interface)
            if (
                payload.base_updated_at is not None
                and serialize_dt_token(interface.updated_at) != payload.base_updated_at
            ):
                raise HTTPException(
                    status_code=409, detail={"code": "stale", "message": INTERFACE_CONFLICT_DETAIL}
                )
            if payload.name is not None:
                interface.name = payload.name.strip()
            if payload.method is not None:
                _validate_method(payload.method)
                interface.method = payload.method
            if payload.url is not None:
                interface.url = payload.url.strip()
            if payload.config is not None:
                # 接口维度不保存服务端文件：下次打开该行留空，调试时需重新选择文件
                interface.config = strip_interface_files(_normalize_config(payload.config))
            if payload.schema is not None:
                interface.schema_ = payload.schema
            interface.updated_at = shanghai_now()
            await db.commit()
            await db.refresh(interface)
            # 事务提交后清理被丢弃的引用；仍在锁内，避免他人并发执行时读到正在被删的文件
            if old_paths:
                await discard_unreferenced(db, old_paths - extract_file_paths(interface.config))
    except CasesBusy:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)
    finally:
        if url_token:
            await release(interface.url, url_token)
    return interface


@router.delete("/{interface_id}", status_code=204)
async def delete_interface(interface_id: int, db: AsyncSession = Depends(get_db)):
    interface = await _get_interface_or_404(db, interface_id)
    # 该 URL 正在压测或调试时，禁止删除（接口测试页 / 性能测试页删除均走此入口）
    if busy_holder(interface.url) is not None:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)
    now = shanghai_now()
    doomed_case_ids: list[int] = []
    doomed_configs: list[dict] = []
    url_token = None
    try:
        with cases_lock(interface_id, "删除接口"):
            # 删除期间同样持有 URL 锁，补「A 正在删接口、B 同时发起压测/调试」的反向互斥
            url_token, busy = await acquire(interface.url, "maintain", ttl=30)
            if busy:
                raise HTTPException(status_code=409, detail=BUSY_DETAIL)
            doomed = await db.execute(
                select(ApiTestCase.id, ApiTestCase.config).where(
                    ApiTestCase.interface_id == interface_id, ApiTestCase.delete.is_(False)
                )
            )
            doomed_rows = doomed.all()
            doomed_case_ids = [int(row[0]) for row in doomed_rows]
            doomed_configs = [row[1] or {} for row in doomed_rows]
            doomed_configs.append(interface.config or {})
            interface.delete = True
            interface.updated_at = now
            await db.execute(
                ApiTestCase.__table__.update()
                .where(ApiTestCase.interface_id == interface_id, ApiTestCase.delete.is_(False))
                .values(delete=True)
            )
            await db.commit()
            # 事务提交后删除该接口下所有用例的服务端文件；仍在锁内，避免并发使用者读到半删状态
            await discard_cases_files(db, doomed_case_ids, doomed_configs)
    except CasesBusy:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)
    finally:
        if url_token:
            await release(interface.url, url_token)


@router.get("/{interface_id}/cases", response_model=list[ApiTestCaseOut])
async def list_cases(interface_id: int, db: AsyncSession = Depends(get_db)):
    await _get_interface_or_404(db, interface_id)
    result = await db.execute(
        select(ApiTestCase)
        .where(ApiTestCase.interface_id == interface_id, ApiTestCase.delete.is_(False))
        .order_by(
            case(
                (ApiTestCase.name.like("%（副本）"), 0),
                (ApiTestCase.name == "[默认请求] 正常", 1),
                else_=2,
            ),
            ApiTestCase.created_at.desc(),
            ApiTestCase.id.desc(),
        )
    )
    return list(result.scalars().all())


@router.post("/{interface_id}/cases", response_model=ApiTestCaseOut, status_code=201)
async def create_case(interface_id: int, payload: ApiTestCaseCreate, request: Request, db: AsyncSession = Depends(get_db)):
    await _get_interface_or_404(db, interface_id)
    await _require_database_access(payload.config, request, db)
    now = shanghai_now()
    try:
        with cases_lock(interface_id, "维护用例"):
            case = ApiTestCase(
                interface_id=interface_id,
                name=payload.name.strip(),
                config={},
                assertions=payload.assertions or {},
                created_at=now,
                updated_at=now,
            )
            db.add(case)
            # 先 flush 拿到 case.id，才能建立该用例专属的文件目录
            await db.flush()
            # 每个用例独享文件：staging 转正 / 别人的文件复制一份，不与其它用例共享
            settled, _moved = settle_case_files(case.id, _normalize_case_config(payload.config))
            case.config = _normalize_case_config(settled)
            await db.commit()
            await db.refresh(case)
            return case
    except CasesBusy:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)


@router.delete("/cases/{case_id}", status_code=204)
async def delete_case(case_id: int, db: AsyncSession = Depends(get_db)):
    case = await db.get(ApiTestCase, case_id)
    if case is None or case.delete:
        raise HTTPException(status_code=404, detail="用例不存在")
    try:
        with cases_lock(case.interface_id, "维护用例"):
            case.delete = True
            case.updated_at = shanghai_now()
            await db.commit()
            # 事务提交后删除该用例的服务端文件；仍在锁内，避免并发执行者读到半删状态
            await discard_case_files(db, case_id, case.config)
    except CasesBusy:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)


@router.patch("/cases/{case_id}", response_model=ApiTestCaseOut)
async def update_case(case_id: int, payload: ApiTestCaseUpdate, request: Request, db: AsyncSession = Depends(get_db)):
    case = await db.get(ApiTestCase, case_id)
    if case is None or case.delete:
        raise HTTPException(status_code=404, detail="用例不存在")
    await _require_database_access(payload.config, request, db)
    old_paths = extract_file_paths(case.config)
    try:
        with cases_lock(case.interface_id, "维护用例"):
            # 加锁后取最新值再比对，避免会话缓存读到旧 updated_at 而漏判冲突
            await db.refresh(case)
            if (
                payload.base_updated_at is not None
                and serialize_dt_token(case.updated_at) != payload.base_updated_at
            ):
                raise HTTPException(status_code=409, detail={"code": "stale", "message": CASE_CONFLICT_DETAIL})
            if payload.name is not None:
                case.name = payload.name.strip()
            if payload.config is not None:
                settled, moved = settle_case_files(case.id, _normalize_case_config(payload.config))
                case.config = _normalize_case_config(settled)
                old_paths |= moved
            if payload.assertions is not None:
                case.assertions = payload.assertions
            if payload.verification_status is not None:
                case.verification_status = payload.verification_status
            case.updated_at = shanghai_now()
            await db.commit()
            await db.refresh(case)
            # 事务提交后清理本次不再引用的文件（删行 / 换文件 / 改类型 / 整体覆盖配置）
            # 仍在锁内，避免他人并发执行该用例时读到正在被删的文件
            if old_paths:
                await discard_unreferenced(db, old_paths - extract_file_paths(case.config))
    except CasesBusy:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)
    return case


@router.post("/{interface_id}/cases/generate", response_model=GenerateCasesOut)
async def generate_cases(
    interface_id: int,
    payload: GenerateCasesIn = GenerateCasesIn(),
    db: AsyncSession = Depends(get_db),
):
    import asyncio

    interface = await _get_interface_or_404(db, interface_id)
    selected = [k for k in (payload.case_types or []) if k in ALL_KEYS] or list(ALL_KEYS)

    # 有定时任务在跑时，不允许生成用例（接口级互斥由下方 generate_lock 保证）

    iface_dict = {
        "method": interface.method,
        "url": interface.url,
        "config": interface.config or {},
    }
    # 未手写 schema 时，自动从 cURL 导入的请求体(body_text)反推 JSON Schema
    body_schema = interface.schema_
    if not body_schema:
        from app.apitest.generator import infer_schema_from_body_text
        body_schema = infer_schema_from_body_text((interface.config or {}).get("body_text"))
    # hypothesis/schemathesis 是 CPU 密集，放到线程里避免阻塞事件循环
    try:
        with generate_lock(interface_id):
            specs = await asyncio.to_thread(
                gen_non_business_cases, iface_dict, body_schema, selected
            )

            # 旧用例全部软删（不保留），再全新生成，保证列表 = 本次结果
            existing = await db.execute(
                select(ApiTestCase).where(
                    ApiTestCase.interface_id == interface_id, ApiTestCase.delete.is_(False)
                )
            )
            doomed = existing.scalars().all()
            doomed_case_ids = [int(c.id) for c in doomed]
            doomed_configs = [c.config or {} for c in doomed]
            for old_case in doomed:
                old_case.delete = True

            def _strip_nul(obj):
                # PostgreSQL text/JSONB 不允许存储 NUL(\u0000)，fuzz 注入值里可能含空字节
                if isinstance(obj, str):
                    return obj.replace("\x00", "")
                if isinstance(obj, dict):
                    return {k: _strip_nul(v) for k, v in obj.items()}
                if isinstance(obj, list):
                    return [_strip_nul(v) for v in obj]
                return obj

            now = shanghai_now().replace(microsecond=0)
            created: list[ApiTestCase] = []
            for spec in specs:
                case = ApiTestCase(
                    interface_id=interface_id, name=spec["name"][:128], created_at=now,
                )
                case.config = {}
                case.assertions = _strip_nul(spec.get("assertions", {}))
                case.updated_at = now
                db.add(case)
                created.append(case)
            # flush 后才有 id，据此把每个用例的文件结算为各自专属的一份
            await db.flush()
            for case, spec in zip(created, specs, strict=False):
                settled, _moved = settle_case_files(int(case.id), _strip_nul(spec["config"]))
                case.config = settled
            await db.commit()
            for case in created:
                await db.refresh(case)
    except CasesBusy:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)
    # 事务提交后再清理被本次软删的旧用例文件
    if doomed_case_ids:
        await discard_cases_files(db, doomed_case_ids, doomed_configs)
    return GenerateCasesOut(created=len(created), items=created)
