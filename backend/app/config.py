from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        protected_namespaces=(),
        populate_by_name=True,
    )

    database_url: str = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/autotest"
    sync_database_url: str = "postgresql+psycopg2://postgres:postgres@127.0.0.1:5432/autotest"
    app_role: str = Field(default="all", validation_alias="APP_ROLE")
    redis_url: str = "redis://:redis@127.0.0.1:6379/0"
    celery_broker_url: str = "amqp://guest:guest@127.0.0.1:5672//"
    online_data_url: str = "https://api.designorder.cn/designBackend/v3/doMistServer/esResource/findByConditionPlus"
    offline_data_url: str = "https://api.private.designorder.cn/designBackend/v3/doMistServer/esResource/findByConditionPlus"
    private_api_connect_ip: str = "10.20.60.100"
    online_data_access_token: str = ""
    offline_data_access_token: str = ""
    online_data_pid: str = "2097523600149839872"
    offline_data_pid: str = "2097595578572677120"
    online_client_task_url: str = Field(default="https://dtf.designorder.cn/api/tasks", validation_alias=AliasChoices("ONLINE_CLIENT_TASK_URL", "ONLINE_3D_TASK_URL"))
    offline_client_task_url: str = Field(default="https://dtf.private.designorder.cn/api/tasks", validation_alias=AliasChoices("OFFLINE_CLIENT_TASK_URL", "OFFLINE_3D_TASK_URL"))
    client_task_page_size: int = Field(default=100000, validation_alias=AliasChoices("CLIENT_TASK_PAGE_SIZE", "THREE_D_TASK_PAGE_SIZE"))
    client_parse_wait_seconds: int = Field(default=1800, ge=5)
    client_parse_poll_seconds: int = Field(default=5, ge=1)
    client_task_ssl_verify: bool = Field(default=False, validation_alias=AliasChoices("CLIENT_TASK_SSL_VERIFY", "THREE_D_TASK_SSL_VERIFY"))
    client_json_local_dir: str = Field(default=str(BACKEND_DIR / "data" / "client-json"), validation_alias=AliasChoices("CLIENT_JSON_LOCAL_DIR", "THREE_D_JSON_LOCAL_DIR"))
    api_test_upload_dir: str = Field(default=str(BACKEND_DIR / "data" / "api-test-uploads"))
    figma_access_token: str = ""
    design_comparison_dir: str = str(BACKEND_DIR / "data" / "design-comparisons")
    benchmark_data_dir: str = str(BACKEND_DIR / "data" / "benchmark-data")
    frame_parse_wait_seconds: int = Field(default=1800, ge=5)
    frame_parse_poll_seconds: int = Field(default=3, ge=1)
    frame_delete_wait_seconds: int = Field(default=300, ge=1)
    online_oss_base: str = "https://designorder.oss-cn-shanghai.aliyuncs.com/"
    offline_oss_base: str = "https://oss.private.designorder.cn/designorder/"
    data_sync_page_size: int = 100000
    catalog_sync_debounce_seconds: int = 15
    catalog_sync_lock_seconds: int = 600
    harness_launch_url: str = Field(default="http://harness:3082/launch", validation_alias="HARNESS_LAUNCH_URL")
    stale_execution_seconds: int = 1800
    run_due_lock_seconds: int = 600
    scheduled_task_expires_seconds: int = 1800
    celery_worker_concurrency: int = 4
    business_ai_queue: str = "celery"
    code_review_image: str = ""
    code_scan_image: str = ""
    code_review_executor: Literal["kubernetes", "docker"] = "kubernetes"
    code_review_queue: str = ""
    code_review_gitlab_default_url: str = "https://git.designorder.cn"
    code_review_gitlab_default_projects: str = "yili.chen/web_auto_platform"
    code_review_namespace: str = "autotest-code-review"
    code_review_timeout_seconds: int = Field(default=600, ge=60, le=7200)
    json_lane_small_bytes: int = 10 * 1024 * 1024
    json_lane_large_bytes: int = 100 * 1024 * 1024
    json_lane_reject_bytes: int = 2 * 1024 * 1024 * 1024
    json_lane_small_concurrency: int = 4
    json_lane_medium_concurrency: int = 2
    json_lane_large_concurrency: int = 1
    http_connect_timeout: int = 15
    http_read_idle_timeout: int = 60
    http_total_timeout: int = 1800
    pair_lock_heartbeat_seconds: int = 60
    execution_json_keep_failed_seconds: int = 86400
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    k6_bin: str = "k6"
    k6_use_docker: bool = True
    k6_docker_image: str = "grafana/k6:latest"
    public_base_url: str = "http://127.0.0.1:5173"
    dingtalk_timeout_seconds: int = 10
    # 会话签名密钥。登录账号在 platform_users，不从环境变量读取。
    auth_secret_key: str = Field(default="", validation_alias="AUTH_SECRET_KEY")
    auth_session_ttl_seconds: int = Field(default=12 * 60 * 60, validation_alias="AUTH_SESSION_TTL_SECONDS")
    auth_cookie_name: str = Field(default="autotest_session", validation_alias="AUTH_COOKIE_NAME")
    auth_cookie_secure: bool = Field(default=False, validation_alias="AUTH_COOKIE_SECURE")
    project_config_encryption_key: str = Field(default="", validation_alias="PROJECT_CONFIG_ENCRYPTION_KEY")
    security_zap_url: str = "http://zap:8080"
    security_zap_api_key: str = ""
    security_zap_script_dir: str = "/opt/autotest-zap"
    security_localhost_host: str = "host.docker.internal"
    browser_localhost_host: str = "host.docker.internal"
    security_scan_timeout_seconds: int = Field(default=7200, ge=60, le=21600)

    @property
    def harness_control_root(self) -> str:
        launch = self.harness_launch_url.rstrip("/")
        suffix = "/launch"
        if launch.endswith(suffix):
            return launch[: -len(suffix)]
        return launch

    @property
    def harness_workspace_url(self) -> str:
        return f"{self.harness_control_root}/workspace"

    @property
    def harness_workspace_session_url(self) -> str:
        return f"{self.harness_control_root}/workspace-session"

    @property
    def auth_enabled(self) -> bool:
        return bool(self.auth_secret_key)

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]


settings = Settings()
