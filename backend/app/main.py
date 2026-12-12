from contextlib import asynccontextmanager
import asyncio
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.requests import Request

from sqlalchemy import func, select

from app.auth import current_user
from app.config import settings
from app.database import SessionLocal
from app.db.migrate import run_migrations
from app.models import PlatformUser
from app.services.execution_snapshot import json_root
from app.services.harness_workspace import HarnessWorkspaceError, ensure_user_workspace
from app.services.platform_defaults import ensure_platform_defaults
from app.services.platform_runtime_settings import apply_saved_model_config

logger = logging.getLogger(__name__)

_VALID_ROLES = frozenset({"all", "platform"})


def _app_role() -> str:
    role = (settings.app_role or "all").strip().lower()
    if role not in _VALID_ROLES:
        logger.warning("unknown APP_ROLE=%r, falling back to all", settings.app_role)
        return "all"
    return role


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(run_migrations)
    await ensure_platform_defaults()
    try:
        await asyncio.to_thread(json_root)
    except Exception:
        logger.exception("client json dir init failed")
    try:
        await ensure_user_workspace("admin")
    except HarnessWorkspaceError:
        logger.exception("admin Harness workspace initialization failed")
    asyncio.create_task(apply_saved_model_config())
    yield


def create_app() -> FastAPI:
    role = _app_role()
    title = "智能测试平台"
    application = FastAPI(title=title, lifespan=lifespan)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def platform_auth(request: Request, call_next):
        # Keep health and auth bootstrap public. OPTIONS must pass for CORS
        # preflight; all other platform API requests require the session cookie.
        path = request.url.path
        if settings.auth_enabled and path.startswith("/api/") and path not in {"/api/health"} and not path.startswith("/api/auth/") and request.method != "OPTIONS":
            session = current_user(request)
            account_id = None
            if session is not None:
                async with SessionLocal() as db:
                    account_id = await db.scalar(
                        select(PlatformUser.id).where(
                            func.lower(PlatformUser.username) == str(session["sub"]).lower(),
                            PlatformUser.auth_version == session["ver"],
                        )
                    )
            if account_id is None:
                return JSONResponse({"detail": "未登录或登录已过期"}, status_code=401)
        return await call_next(request)

    from app.routers.apitest import router as apitest_router
    from app.routers.auth import router as auth_router
    from app.routers.dashboard import router as dashboard_router
    from app.routers.design_comparison import router as design_comparison_router
    from app.routers.executions import router as executions_router
    from app.routers.exploratory_testing import router as exploratory_testing_router
    from app.routers.harness import router as harness_router
    from app.routers.interfaces import router as interfaces_router
    from app.routers.integration import router as integration_router
    from app.routers.perftest import router as perftest_router
    from app.routers.project_config import router as project_config_router
    from app.routers.comparison_environments import router as comparison_environments_router
    from app.routers.requirement_reviews import router as requirement_reviews_router
    from app.routers.code_reviews import router as code_reviews_router, settings_router as gitlab_settings_router
    from app.routers.code_scans import router as code_scans_router
    from app.routers.business_automation import router as business_automation_router
    from app.routers.functional_testing import router as functional_testing_router
    from app.routers.schedules import router as schedules_router
    from app.routers.settings import router as settings_router
    from app.routers.sql_generator import router as sql_generator_router
    from app.routers.security_testing import router as security_testing_router
    from app.routers.benchmark_data import router as benchmark_data_router
    from app.routers.benchmark_comparisons import router as benchmark_comparisons_router

    application.include_router(dashboard_router)
    application.include_router(design_comparison_router)
    application.include_router(schedules_router)
    application.include_router(executions_router)
    application.include_router(exploratory_testing_router)
    application.include_router(apitest_router)
    application.include_router(interfaces_router)
    application.include_router(integration_router)
    application.include_router(perftest_router)
    application.include_router(project_config_router)
    application.include_router(sql_generator_router)
    application.include_router(comparison_environments_router)
    application.include_router(requirement_reviews_router)
    application.include_router(code_reviews_router)
    application.include_router(code_scans_router)
    application.include_router(gitlab_settings_router)
    application.include_router(functional_testing_router)
    application.include_router(business_automation_router)
    application.include_router(auth_router)
    application.include_router(settings_router)
    application.include_router(security_testing_router)
    application.include_router(benchmark_data_router)
    application.include_router(benchmark_comparisons_router)
    application.include_router(harness_router)

    @application.get("/api/health")
    async def health():
        return {"ok": True, "role": role}

    logger.info("fastapi app created with APP_ROLE=%s", role)
    return application


app = create_app()
