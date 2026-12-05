# Weber 智能测试平台：Docker / Kubernetes / Jenkins 安装部署手册

本文覆盖仓库里实际用到的所有运行镜像、构建镜像、容器、中间件、Celery 队列、存储卷与 CI/CD 部署方式。命令默认在仓库根目录执行。Windows 本机使用 PowerShell 时，先准备 compose 变量：

```powershell
$composeFiles = @('-f', 'docker-compose.yml', '-f', 'docker-compose.local.yml')
```

Linux / macOS 或 Git Bash 使用：

```bash
COMPOSE_FILES=(-f docker-compose.yml -f docker-compose.local.yml)
```

> 重要现状：仓库当前**没有** `k8s/autotest.yaml`，但 `.gitlab-ci.yml` 和 `Jenkinsfile` 的 deploy 阶段都会执行 `kubectl apply -f k8s/autotest.yaml`。在补齐这份整站清单前，CI 的 k8s 部署会失败。本文在 Kubernetes 章节列出了这份清单必须包含的资源和命名，供补齐或对接现有清单时使用。

---

## 1. 架构与组件总览

### 1.1 请求链路

```text
浏览器
  │
  ├─ 本地开发：http://127.0.0.1:5173  → Vite dev server 代理 /api 和 /dsh
  │
  └─ 生产环境：frontend(Nginx:80)      → backend(FastAPI:8000) 的 /api
                                      → harness 的 /dsh

backend
  ├─ PostgreSQL   业务数据、审查报告、任务状态
  ├─ Redis        缓存、运行状态、锁
  ├─ RabbitMQ     Celery 任务队列
  ├─ Harness      智能测试工作区 /launch、/workspace
  ├─ ZAP          Web 安全扫描
  └─ Celery Workers
        ├─ 普通任务、定时任务、AI 任务
        ├─ 数据准备 / 解析 / 大中小对比任务
        └─ 代码审查与静态扫描（再拉起短生命周期 Job / 容器）
```

### 1.2 部署形态

| 形态 | 入口 | 说明 |
| --- | --- | --- |
| 本地 / 单机 Docker Compose | `docker-compose.yml` + `docker-compose.local.yml` | 开发、联调、单机验收；前端跑 Vite dev server |
| Kubernetes | 需要补齐 `k8s/autotest.yaml` | 生产/测试集群；CI 用 `kubectl set image` 更新工作负载 |
| Jenkins CI/CD | Jenkins pipeline + Kubernetes agent | 构建、推送镜像并部署到 `testauto` 命名空间 |
| GitLab CI/CD | `.gitlab-ci.yml` | 构建、推送镜像并部署到 `testauto` 命名空间 |

---

## 2. 镜像清单

### 2.1 应用运行镜像

| 用途 | 本地镜像标签 | CI 仓库镜像 | Dockerfile | 说明 |
| --- | --- | --- | --- | --- |
| 后端 API 与所有 Celery Worker | `autotest-backend-dev:latest` | `hub.designorder.cn/autotest/backend:<tag>` | `backend/Dockerfile` | FastAPI + Celery；构建时必须已有 `backend/k6.tar.gz`；内置 Playwright Chromium 和 k6 二进制 |
| 前端开发服务 | `autotest-frontend-dev:latest` | 不使用 | `frontend/Dockerfile.dev` | Compose 本地开发用，Vite 监听 5173，支持热更新 |
| 前端生产服务 | 不使用 | `hub.designorder.cn/autotest/frontend:<tag>` | `frontend/Dockerfile` | `npm run build` 后由 Nginx 提供静态页面，监听 80，代理 `/api` 到 `autotest-backend:8000` |
| Harness 智能测试工作区 | `autotest-harness:latest` | `hub.designorder.cn/autotest/harness:<tag>` | `harness/Dockerfile` | DSH 服务；对外 3080，控制接口 3082，内部模型代理 3083 |
| OCR 代码审查执行器 | `weber-code-review-dev:ocr-1.14.6` | `hub.designorder.cn/autotest/code-review:<tag>` | `code-review-runner/Dockerfile` | 短生命周期任务镜像，内含 open-code-review v1.14.6 |
| 代码静态扫描执行器 | `weber-code-scan-dev:1` | `hub.designorder.cn/autotest/code-scan:<tag>` | `code-review-runner/Dockerfile.scan` | 短生命周期任务镜像，内含 Semgrep 1.158.0、Ruff 0.14.10 |

### 2.2 中间件镜像

| 服务 | 镜像 | 来源 | 说明 |
| --- | --- | --- | --- |
| PostgreSQL | `weber-postgres:16-alpine` | 本地标签（源自私有仓库） | 业务主库 |
| Redis | `weber-redis:7-alpine` | 本地标签（源自私有仓库） | 缓存、锁、运行状态 |
| RabbitMQ | `weber-rabbitmq:3-management-alpine` | 本地标签（源自私有仓库） | Celery broker，带管理页 |
| OWASP ZAP | `ghcr.io/zaproxy/zaproxy:stable@sha256:9624669db7...` | GHCR | Compose 中按 digest 固定，安全扫描服务 |

### 2.3 构建阶段与 CI 镜像

这些不需要手工在业务容器里运行，但构建环境必须能拉取到：

| 镜像 | 用途 |
| --- | --- |
| `hub.designorder.cn/autotest/python:3.12-slim` | 后端基础镜像 |
| `python:3.12-slim-trixie` | OCR / 静态扫描执行器基础镜像 |
| `hub.designorder.cn/autotest/node:20-alpine` | 前端构建基础镜像 |
| `hub.designorder.cn/autotest/nginx:1.27-alpine` | 前端生产静态服务基础镜像 |
| `node:24-bookworm-slim` | Harness 基础镜像 |
| `hub.designorder.cn/autotest/docker:24.0.7-cli` | Jenkins agent 的 docker CLI 容器 |
| `hub.designorder.cn/autotest/docker:24.0.7-dind` | Jenkins agent 的 Docker daemon 容器 |
| `hub.designorder.cn/autotest/kubectl:1.28.8` | Jenkins agent 的 kubectl 容器 |

### 2.4 内置二进制

| 组件 | 版本 | 位置 | 说明 |
| --- | --- | --- | --- |
| k6 | v2.3.0 | 后端镜像 `/usr/local/bin/k6` | `backend/k6.tar.gz` 在构建时解压安装。本地 Compose 设置 `K6_USE_DOCKER=false`，所以必须用二进制模式 |
| Playwright Chromium | Playwright 1.58.0，Chromium 修订 `chromium_headless_shell-1208`（Chrome Headless Shell 145.0.7632.6） | 后端镜像 `/root/.cache/ms-playwright/` | 由 `backend/Dockerfile` 的 `python -m playwright install --with-deps chromium` 安装，安全测试的浏览器动态爬取依赖；随镜像构建，不需写入 compose |

---

## 3. 容器、端口、队列和存储清单

### 3.1 Compose 服务

| 服务名 | 容器名 | 端口 / 队列 | 用途 |
| --- | --- | --- | --- |
| `frontend` | `autotest-frontend` | `127.0.0.1:5173` | 前端入口，Vite 代理 `/api`、`/dsh` |
| `backend` | `autotest-backend` | `127.0.0.1:8000` | FastAPI，`/api/health` 健康检查 |
| `postgres` | `autotest-postgres` | `5432` | PostgreSQL |
| `redis` | `autotest-redis` | `6379` | Redis |
| `rabbitmq` | `autotest-rabbitmq` | `5672`、`15672` | AMQP 与管理页 |
| `zap` | `autotest-zap` | 容器内 `8080` | 安全扫描，不映射到宿主机 |
| `harness` | `autotest-harness` | `127.0.0.1:3080` | 智能测试工作区 |
| `worker` | `autotest-worker` | `celery` | 普通 Celery 任务 |
| `worker-scheduled` | `autotest-worker-scheduled` | `scheduled` | 定时任务队列 |
| `worker-ai` | `autotest-worker-ai` | `business_ai` | 需求评审、功能测试、业务自动化 |
| `worker-code-review` | `autotest-worker-code-review` | `code_review` | 代码审查与静态扫描；挂载 Docker socket |
| `worker-prepare` | `autotest-worker-prepare` | `client_json_prepare` | 数据准备 |
| `worker-reparse-parallel` | `autotest-worker-reparse-parallel` | `client_reparse` | 重新解析 |
| `worker-small` | `autotest-worker-small` | `client_json_small` | 小规模对比任务 |
| `worker-medium` | `autotest-worker-medium` | `client_json_medium` | 中规模对比任务 |
| `worker-large` | `autotest-worker-large` | `client_json_large` | 大规模对比任务 |
| `beat` | `autotest-beat` | — | Celery 定时调度 |

### 3.2 持久化卷与绑定挂载

| 路径 / 卷 | 类型 | 用途 |
| --- | --- | --- |
| `autotest-pgdata` | Docker 命名卷 | PostgreSQL 数据 |
| `autotest-rabbitdata` | Docker 命名卷 | RabbitMQ 数据 |
| `frontend_node_modules` | Docker 命名卷 | 前端依赖，避免宿主机覆盖容器内依赖 |
| `harness_home` | Docker 命名卷 | Harness 用户配置与工作区数据 |
| `./backend:/app` | 绑定挂载 | 本地后端源码、上传文件、JSON、报告等共享数据 |
| `./frontend:/app` | 绑定挂载 | 前端源码热更新 |
| `./harness/workspace:/data/workspace` | 绑定挂载 | Harness 工作区种子和用户数据 |
| `/var/run/docker.sock` | 绑定挂载 | `worker-code-review` 用 Docker 执行器拉起任务容器 |
| `/home/zap/.ZAP` | tmpfs | ZAP 临时配置，容器重启后不保留 |

多节点部署时，`/app/data` 对应的目录必须换成所有 API 和 Worker 都能读写的共享存储，例如 RWX PVC 或 NFS。

---

## 4. 部署前准备

### 4.1 主机 / 集群要求

- Docker Engine 或 Docker Desktop，且能运行 Linux 容器。
- `docker compose version` 可用；建议 Compose v2。
- 构建机需要访问：
  - `hub.designorder.cn`
  - Docker Hub
  - GHCR
  - GitHub release（OCR 二进制、k6 发行包）
  - PyPI、npm registry
  - Chromium 下载源
  - Semgrep 规则源 `https://semgrep.dev/c/p/security-audit`
- Kubernetes 部署还需要：
  - 可用 `kubectl` 和 `KUBECONFIG`
  - 集群能拉取 `hub.designorder.cn/autotest/*` 镜像
  - 已存在 `testauto` 命名空间
  - 已准备 PostgreSQL、Redis、RabbitMQ，或另行部署它们
- 运行时需要访问：
  - GitLab：代码审查仓库地址
  - 模型服务：平台「模型配置」里填写的 base URL
  - DesignOrder 线上/私有 API 与 OSS（数据对比、标准数据等功能）
  - DTF 任务接口（相关业务功能）
- 私有仓库需要登录：

```powershell
docker login hub.designorder.cn
```

### 4.2 准备环境变量文件

根目录 `.env` 至少包含：

```dotenv
SECURITY_ZAP_API_KEY=<随机密钥>
CODE_REVIEW_IMAGE=weber-code-review-dev:ocr-1.14.6
CODE_SCAN_IMAGE=weber-code-scan-dev:1
```

可选：

```dotenv
DSH_TRUSTED_HOSTS=
DEEPSEEK_API_KEY=
OPENAI_API_KEY=
```

`backend/.env`：

```powershell
if (!(Test-Path backend/.env)) { Copy-Item backend/.env.example backend/.env }
```

至少修改：

```dotenv
AUTH_SECRET_KEY=<另一枚长随机Secret>
SECURITY_ZAP_API_KEY=<与根目录 .env 相同>
PUBLIC_BASE_URL=http://<对外访问地址>
```

生成随机 Secret：

```powershell
[Guid]::NewGuid().ToString('N') + [Guid]::NewGuid().ToString('N')
```

注意事项：

- `AUTH_SECRET_KEY` 为空时 API 鉴权会被关闭，生产环境必须设置。
- `PROJECT_CONFIG_ENCRYPTION_KEY` 未设置时会回落到 `AUTH_SECRET_KEY`，用于加密保存的项目配置。
- `SECURITY_ZAP_API_KEY` 为空时 ZAP 容器会主动退出。
- `PUBLIC_BASE_URL` 用于钉钉等报告链接，必须填写平台对外地址。
- `backend/.env` 中的数据库/Redis/RabbitMQ 地址是宿主机运行用；Docker Compose 会通过容器网络环境变量覆盖。
- 已有环境升级时保留原有 Secret，否则历史会话和加密配置会失效。

### 4.3 准备 k6 压缩包

`backend/Dockerfile` 会执行 `COPY k6.tar.gz`，所以本地构建和 CI 构建都必须先准备该文件。

```powershell
$k6Arch = docker version --format '{{.Server.Arch}}'
if ($k6Arch -notin @('amd64', 'arm64')) { throw "Unsupported Docker architecture: $k6Arch" }
$k6Archive = "k6-v2.3.0-linux-$k6Arch.tar.gz"
curl.exe --fail --location --retry 3 "https://github.com/grafana/k6/releases/download/v2.3.0/$k6Archive" --output backend/k6.tar.gz
tar -tzf backend/k6.tar.gz
```

当前项目已放置 `backend/k6.tar.gz`，对应 `linux/amd64`，SHA256：

```text
39c3117b6af817592dcd0ce4242105c0a7af10948c2a425306f0be8f7a8a8ab1
```

> 如果 `backend/k6.tar.gz` 不提交到 Git，CI 必须先通过构建前步骤生成或注入它，否则后端镜像构建必然失败。

---

## 5. Docker Compose 从零部署

### 5.1 构建执行器镜像

代码审查和静态扫描镜像不是 Compose 直接构建的，需先手工构建：

```powershell
docker build -t weber-code-review-dev:ocr-1.14.6 code-review-runner
docker build -f code-review-runner/Dockerfile.scan -t weber-code-scan-dev:1 code-review-runner
```

这两个镜像由 `worker-code-review` 在任务触发时拉起。本地 Compose 使用 Docker 执行器，因此 Worker 挂载了 `/var/run/docker.sock`。

### 5.2 校验配置并构建应用镜像

```powershell
$composeFiles = @('-f', 'docker-compose.yml', '-f', 'docker-compose.local.yml')
docker compose @composeFiles config --quiet
docker compose @composeFiles build backend frontend harness
```

镜像用途：

- `backend`：API 和所有 Worker 共用。
- `frontend`：本地开发 Vite 服务。
- `harness`：智能测试工作区。

### 5.3 启动服务

```powershell
docker compose @composeFiles up -d
docker compose @composeFiles ps -a
```

启动顺序由健康检查控制：

1. PostgreSQL、Redis、RabbitMQ 健康。
2. backend 启动并在 lifespan 中执行数据库迁移、初始化管理员、创建目录。
3. backend 健康后，前端、Worker 和 Harness 启动。
4. ZAP 独立启动，API Key 为空会退出。

如果只需要基础中间件：

```powershell
docker compose -f docker-compose.yml up -d postgres redis rabbitmq
```

### 5.4 验收

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health

docker compose @composeFiles exec -T backend alembic current
docker compose @composeFiles exec -T backend alembic heads

docker compose @composeFiles exec -T rabbitmq rabbitmqctl list_queues name consumers

docker image inspect --format '{{index .RepoTags 0}}' `
  weber-code-review-dev:ocr-1.14.6 `
  weber-code-scan-dev:1
```

检查项：

- 前端页面 `http://127.0.0.1:5173` 可打开登录页。
- `/api/health` 返回 `{"ok": true, "role": "all"}` 或 `{"ok": true, "role": "platform"}`。
- `alembic current` 与 `alembic heads` 版本一致。
- 服务表中 `postgres`、`redis`、`rabbitmq`、`backend`、`harness`、`zap` 均为 healthy。
- RabbitMQ 中每个业务队列都有消费者。
- 两个执行器镜像标签能被 Docker 找到。
- 代码审查端到端验收：先在「项目配置 → GitLab 配置」保存具备 `read_api`、`read_repository` 权限的令牌和授权项目，再在「基础设置 → 模型配置」保存支持工具调用的文本模型，然后发起一条 MR 审查并打开报告。

### 5.5 首次登录

新库的初始管理员：

```text
用户名：admin
密码：admin123
```

首次交付前必须修改密码。

### 5.6 日常运维

```powershell
# 查看日志
docker compose @composeFiles logs --tail=100 backend worker-code-review

# 停止服务但保留数据
docker compose @composeFiles stop

# 再次启动
docker compose @composeFiles up -d

# 仅重启某个服务
docker compose @composeFiles restart backend
```

注意：

- 后端容器挂载源码但 uvicorn 没有开启 reload，改后端代码后需要重启 `backend` 和对应 Worker。
- 前端依赖变化后，如果 `/app/node_modules` 仍缺少新包，重启 `autotest-frontend` 触发入口脚本的 `npm ci`。
- 数据库不要使用 `docker compose down -v`，那会删除命名卷。

---

## 6. Kubernetes 部署

### 6.1 当前缺失项

仓库只提供 `k8s/code-review.yaml`（代码审查执行器 RBAC），没有整站清单 `k8s/autotest.yaml`。CI 脚本引用了以下 Deployment，并由 `kubectl set image` 更新：

| Deployment 名称 | 容器名 | 镜像 |
| --- | --- | --- |
| `autotest-backend` | `backend` | backend |
| `autotest-worker` | `worker` | backend |
| `autotest-worker-scheduled` | `worker` | backend |
| `autotest-worker-prepare` | `worker` | backend |
| `autotest-worker-small` | `worker` | backend |
| `autotest-worker-medium` | `worker` | backend |
| `autotest-worker-large` | `worker` | backend |
| `autotest-beat` | `beat` | backend |
| `autotest-frontend` | `frontend` | frontend |
| `autotest-harness` | `harness` | harness（仅 GitLab CI 更新） |

Compose 中还有 `worker-ai`、`worker-code-review`、`worker-reparse-parallel`，但 CI 没有更新它们。如果 k8s 环境需要这些能力，应在 `k8s/autotest.yaml` 中补充对应 Deployment，并同步修改 CI 脚本。

### 6.2 集群准备

```bash
kubectl create namespace testauto --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f k8s/code-review.yaml
```

`k8s/code-review.yaml` 会创建：

- Namespace `autotest-code-review`
- ServiceAccount `autotest-code-review-worker`（在 `testauto`）
- Role（在 `autotest-code-review`）允许：
  - 创建/查询/删除 `jobs`
  - 创建 `secrets`
  - 列出 `pods`
  - 读取 `pods/log`
- RoleBinding：把 `testauto` 中的 ServiceAccount 绑定到上述 Role

把所有运行实际消费 `code_review` 队列的 Worker Deployment 设置为使用该 ServiceAccount：

```yaml
spec:
  template:
    spec:
      serviceAccountName: autotest-code-review-worker
```

代码审查 Worker 通过集群内 ServiceAccount token 调用 `https://kubernetes.default.svc`，不需要额外 kubeconfig。

### 6.3 镜像拉取凭证

如果私有仓库需要认证，在 `testauto` 和 `autotest-code-review` 都创建 imagePullSecret：

```bash
kubectl -n testauto create secret docker-registry nexus-docker \
  --docker-server=hub.designorder.cn \
  --docker-username='<用户名>' \
  --docker-password='<密码>' \
  --docker-email='<邮箱>'

kubectl -n autotest-code-review create secret docker-registry nexus-docker \
  --docker-server=hub.designorder.cn \
  --docker-username='<用户名>' \
  --docker-password='<密码>' \
  --docker-email='<邮箱>'
```

在 ServiceAccount 中引用：

```yaml
imagePullSecrets:
  - name: nexus-docker
```

代码审查生成的 Job 使用 `imagePullPolicy: Always`，任务命名空间必须能直接拉取 `CODE_REVIEW_IMAGE` 和 `CODE_SCAN_IMAGE`。

### 6.4 配置与密钥

生产镜像不依赖 `backend/.env` 文件，建议用 ConfigMap + Secret 注入环境变量。

核心配置示例：

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: autotest-config
  namespace: testauto
data:
  DATABASE_URL: "postgresql+asyncpg://<user>:<password>@<postgres-host>:5432/autotest"
  SYNC_DATABASE_URL: "postgresql+psycopg2://<user>:<password>@<postgres-host>:5432/autotest"
  REDIS_URL: "redis://:<password>@<redis-host>:6379/0"
  CELERY_BROKER_URL: "amqp://<user>:<password>@<rabbitmq-host>:5672//"
  BUSINESS_AI_QUEUE: "business_ai"
  CODE_REVIEW_QUEUE: "code_review"
  CODE_REVIEW_EXECUTOR: "kubernetes"
  CODE_REVIEW_NAMESPACE: "autotest-code-review"
  CODE_REVIEW_IMAGE: "hub.designorder.cn/autotest/code-review:latest"
  CODE_SCAN_IMAGE: "hub.designorder.cn/autotest/code-scan:latest"
  K6_USE_DOCKER: "false"
  PUBLIC_BASE_URL: "https://<平台对外域名>"
  HARNESS_LAUNCH_URL: "http://autotest-harness:3082/launch"
  SECURITY_ZAP_URL: "http://autotest-zap:8080"
  BROWSER_LOCALHOST_HOST: "host.docker.internal"
  AUTH_COOKIE_SECURE: "true"
  CORS_ORIGINS: "https://<平台对外域名>"
```

核心密钥示例：

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: autotest-secrets
  namespace: testauto
type: Opaque
stringData:
  AUTH_SECRET_KEY: "<长随机Secret>"
  PROJECT_CONFIG_ENCRYPTION_KEY: "<另一个长随机Secret，可选>"
  SECURITY_ZAP_API_KEY: "<ZAP API Key>"
  ONLINE_DATA_ACCESS_TOKEN: "<可选>"
  OFFLINE_DATA_ACCESS_TOKEN: "<可选>"
```

在 Deployment 中整体注入：

```yaml
envFrom:
  - configMapRef:
      name: autotest-config
  - secretRef:
      name: autotest-secrets
```

关键差异：

- 本地 Compose 把 `CODE_REVIEW_EXECUTOR` 覆盖为 `docker`；k8s 应保持默认值 `kubernetes`。
- 本地 Compose 把 `K6_USE_DOCKER` 设为 `false`；k8s 也建议保持 `false`，因为后端镜像已经内置 k6 二进制，且无需 Docker socket。
- `harness_launch_url` 必须指向集群内可访问的 Harness 控制端口 3082，不是浏览器访问端口 3080。
- 安全扫描、模型、GitLab 等具体凭据大多在平台页面保存到数据库，Worker 需能访问对应服务。

### 6.5 存储与共享数据

`k8s/autotest.yaml` 至少需要规划：

| 数据 | 建议 |
| --- | --- |
| PostgreSQL | StatefulSet + PVC，或外部托管数据库 |
| RabbitMQ | StatefulSet + PVC，或外部托管 broker |
| Redis | 可独立 Deployment，持久化视需求 |
| Harness home | PVC，挂载 `/data/home` |
| Harness workspace | RWX PVC，挂载 `/data/workspace` |
| 后端共享文件 | RWX PVC，挂载到 `/app/data`，供 API 与所有 Worker 共享 |

如果 API 和 Worker 分布在不同节点且没有共享存储，上传文件、JSON 缓存和报告会出现“某个 Pod 看不到另一个 Pod 生成的文件”的问题。

### 6.6 部署与升级

补齐 `k8s/autotest.yaml` 后，手工部署：

```bash
kubectl apply -f k8s/autotest.yaml
kubectl -n testauto rollout status deploy/autotest-backend --timeout=300s
kubectl -n testauto rollout status deploy/autotest-frontend --timeout=300s
kubectl -n testauto rollout status deploy/autotest-harness --timeout=300s
```

CI 部署等价于：

```bash
kubectl apply -f k8s/autotest.yaml
kubectl -n testauto set image deploy/autotest-backend backend="$BACKEND_IMAGE:$TAG"
kubectl -n testauto set image deploy/autotest-frontend frontend="$FRONTEND_IMAGE:$TAG"
kubectl -n testauto set image deploy/autotest-harness harness="$HARNESS_IMAGE:$TAG"
```

然后逐个 `rollout restart` 和 `rollout status`。

Ingress / Service 需要保证：

- `/api` 转发到 `autotest-backend:8000`
- `/dsh` 转发到 `autotest-harness:3080`
- 静态页面由 `autotest-frontend:80` 提供
- `PUBLIC_BASE_URL` 与 Ingress 对外域名一致

### 6.7 k8s 代码审查任务流程

1. API 保存 GitLab 令牌和模型配置。
2. `worker-code-review` 从 `code_review` 队列取任务。
3. Worker 使用 ServiceAccount token 在 `autotest-code-review` 命名空间创建 Job。
4. Job 使用 `CODE_REVIEW_IMAGE` 或 `CODE_SCAN_IMAGE`，`imagePullPolicy: Always`。
5. Worker 同时创建同名 Secret，包含 `gitlab-token` 和 `model-key`。
6. Job 完成后 300 秒由 `ttlSecondsAfterFinished` 自动清理。
7. Worker 轮询 Pod 日志，解析 `AUTOTEST_CODE_REVIEW ` 前缀的 JSON 事件并写入报告。

常见问题：

- `审查 Worker 未配置 Kubernetes 服务账号`：Worker Pod 没挂载 SA token。
- `审查 Worker 无权操作 Kubernetes Job`：RBAC 未应用或 RoleBinding subject 命名空间不对。
- `无法连接 Kubernetes 审查执行服务`：集群网络或 API Server 不可达。
- `镜像拉取失败`：任务命名空间缺少 imagePullSecret 或镜像标签不存在。

---

## 7. CI/CD 部署

### 7.1 GitLab CI

文件：`.gitlab-ci.yml`

触发条件：

- `master` 分支提交
- Web 手动触发

阶段：

```text
build → deploy
```

构建并推送的镜像：

```text
hub.designorder.cn/autotest/backend:<IMAGE_TAG>
hub.designorder.cn/autotest/frontend:<IMAGE_TAG>
hub.designorder.cn/autotest/harness:<IMAGE_TAG>
hub.designorder.cn/autotest/code-review:<IMAGE_TAG>
hub.designorder.cn/autotest/code-scan:<IMAGE_TAG>
```

需要 CI 变量 / Secret：

| 名称 | 用途 |
| --- | --- |
| `NEXUS_USER` / `NEXUS_PASS` | 登录 `hub.designorder.cn` |
| `KUBECONFIG` | 存在时执行 deploy 阶段 |

部署行为：

- `kubectl apply -f k8s/autotest.yaml`
- 更新 backend、六类 worker、beat、frontend、harness 的镜像
- `rollout restart` 并 `rollout status`
- 命名空间固定为 `testauto`

注意：backend 构建依赖 `backend/k6.tar.gz`；该文件必须在 CI checkout 中存在。

### 7.2 Jenkins

文件：`Jenkinsfile`

 agent 使用 Kubernetes Pod 模板 `jenkins-slave`，包含三个容器：

| 容器 | 镜像 | 用途 |
| --- | --- | --- |
| `docker` | `hub.designorder.cn/autotest/docker:24.0.7-cli` | 执行 docker build / push |
| `docker-daemon` | `hub.designorder.cn/autotest/docker:24.0.7-dind` | privileged DinD |
| `kubectl` | `hub.designorder.cn/autotest/kubectl:1.28.8` | 执行 kubectl |

参数：

| 参数 | 默认值 | 用途 |
| --- | --- | --- |
| `IMAGE_TAG` | `latest` | 镜像标签 |
| `DEPLOY` | `true` | 构建后是否部署 |

Jenkins 凭据：

| Credentials ID | 类型 | 用途 |
| --- | --- | --- |
| `nexus-docker` | username/password | 登录镜像仓库 |
| `k8s-kubeconfig` | secret file | 部署到 k8s |

构建并推送的镜像：

```text
hub.designorder.cn/autotest/backend:<IMAGE_TAG>
hub.designorder.cn/autotest/frontend:<IMAGE_TAG>
hub.designorder.cn/autotest/code-review:<IMAGE_TAG>
hub.designorder.cn/autotest/code-scan:<IMAGE_TAG>
```

Jenkins 与 GitLab CI 的差异：

| 项目 | GitLab CI | Jenkins |
| --- | --- | --- |
| Harness 镜像 | 构建、推送、部署时更新 | 当前 pipeline 不构建、不推送、不更新 |
| 部署命名空间 | `testauto` | `testauto` |
| 整站清单 | `k8s/autotest.yaml` | `k8s/autotest.yaml` |
| 镜像标签 | 默认 `latest` | 参数 `IMAGE_TAG` |
| Worker 更新范围 | backend、6 个 worker、beat | backend、6 个 worker、beat |

如果 Jenkins 环境也需要更新 Harness，需自行补充：

- 构建 `hub.designorder.cn/autotest/harness:<IMAGE_TAG>`
- 推送该镜像
- 增加 `kubectl -n testauto set image deploy/autotest-harness harness="$HARNESS_IMAGE:$GIT_TAG"`

同样，backend 构建依赖 `backend/k6.tar.gz`。

---

## 8. 环境变量速查

### 8.1 必须配置

| 变量 | 示例 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+asyncpg://...@postgres:5432/autotest` | 异步数据库连接 |
| `SYNC_DATABASE_URL` | `postgresql+psycopg2://...@postgres:5432/autotest` | 迁移用同步连接 |
| `REDIS_URL` | `redis://:redis@redis:6379/0` | Redis |
| `CELERY_BROKER_URL` | `amqp://guest:guest@rabbitmq:5672//` | RabbitMQ |
| `AUTH_SECRET_KEY` | 长随机字符串 | 会话签名；为空则关闭鉴权 |
| `SECURITY_ZAP_API_KEY` | 随机字符串 | ZAP API Key；为空 ZAP 启动失败 |
| `PUBLIC_BASE_URL` | `https://example.com` | 报告链接基地址 |
| `HARNESS_LAUNCH_URL` | `http://autotest-harness:3082/launch` | Harness 控制接口 |
| `CODE_REVIEW_EXECUTOR` | `docker` 或 `kubernetes` | 本地用 docker，k8s 用 kubernetes |
| `CODE_REVIEW_IMAGE` | `.../code-review:latest` | 审查执行器镜像 |
| `CODE_SCAN_IMAGE` | `.../code-scan:latest` | 扫描执行器镜像 |

### 8.2 常用可选配置

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `APP_ROLE` | `all` | 可设 `platform` 只提供平台能力 |
| `BUSINESS_AI_QUEUE` | `celery`（代码默认） | Compose 设为 `business_ai` |
| `CODE_REVIEW_QUEUE` | 空 | Compose 设为 `code_review` |
| `CODE_REVIEW_NAMESPACE` | `autotest-code-review` | k8s 任务命名空间 |
| `CODE_REVIEW_TIMEOUT_SECONDS` | `600` | 审查超时，最小 60，最大 7200 |
| `K6_USE_DOCKER` | `true` | Compose 设为 `false`，使用内置 k6 |
| `K6_DOCKER_IMAGE` | `grafana/k6:latest` | docker 模式下的 k6 镜像 |
| `CORS_ORIGINS` | 本地 5173 地址 | 生产需设为对外域名 |
| `AUTH_COOKIE_SECURE` | `false` | HTTPS 环境建议 `true` |
| `AUTH_SESSION_TTL_SECONDS` | `43200` | 会话时长 |
| `BROWSER_LOCALHOST_HOST` | `host.docker.internal` | 容器内访问宿主机 localhost 时使用 |
| `DSH_TRUSTED_HOSTS` | 空 | Harness 信任域名 |
| `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` | 空 | Harness 模型密钥 |
| `ONLINE_DATA_ACCESS_TOKEN` / `OFFLINE_DATA_ACCESS_TOKEN` | 空 | DesignOrder 数据接口令牌 |
| `SECURITY_SCAN_TIMEOUT_SECONDS` | `7200` | 安全扫描超时 |
| `REQUIREMENT_REVIEW_TIMEOUT_SECONDS` | `900` | 需求评审等待 AI 响应的超时（秒），视觉模型生成完整 JSON 报告时建议保留默认值 |
| `FUNCTIONAL_TESTING_TIMEOUT_SECONDS` | `900` | 用例生成/用例评审单次 AI 请求超时（秒） |

> 需求评审、用例生成、用例评审统一使用「基础设置 → 视觉模型」（当前默认 `qwen3-vl-8b-instruct`）。上传 DOCX / PDF / XLSX 时会自动提取内嵌图片（流程图、原型图、截图等），最多 12 张，统一压缩为 JPEG 后与文字一起送入模型；纯文字资料不发送图片。图片型 PDF 无需预先 OCR，但扫描件文字识别效果仍取决于视觉模型本身。视觉模型需要在模型服务中加载并保持 `IDLE`，否则任务会报连接超时。

---

## 9. 故障排查

| 现象 | 常见原因 | 处理 |
| --- | --- | --- |
| 后端镜像构建失败，提示找不到 `k6.tar.gz` | 构建上下文缺少文件 | 按第 4.3 节放置 `backend/k6.tar.gz` |
| ZAP 容器退出 | `SECURITY_ZAP_API_KEY` 为空 | 在根目录 `.env` 设置后重建 ZAP |
| 前端打开但接口 401 | 未登录或 `AUTH_SECRET_KEY` 变化 | 重新登录；保留原 Secret |
| 前端报错但构建正常 | dev 容器依赖卷未更新 | 重启 `autotest-frontend` |
| 后端改代码不生效 | uvicorn 未开启 reload | 重启 `backend` 和相关 Worker |
| 代码审查报“未配置 Kubernetes 服务账号” | Worker 未使用指定 SA | 设置 `serviceAccountName: autotest-code-review-worker` |
| 代码审查报“无权操作 Job” | RBAC 未应用 | 重新执行 `kubectl apply -f k8s/code-review.yaml` |
| 审查 Job ImagePullBackOff | 任务命名空间无拉取凭证 | 在 `autotest-code-review` 创建 imagePullSecret |
| CI deploy 阶段失败 | 缺少 `k8s/autotest.yaml` | 补齐整站清单 |
| 多 Pod 场景文件找不到 | 没有共享存储 | 为 `/app/data` 配置 RWX PVC |
| k6 压测报不可用 | `K6_USE_DOCKER=true` 但无 Docker / 镜像 | 设为 `false`，使用后端镜像内置 k6 |
| 安全测试报 `ZAP 或浏览器执行失败`，ZAP 日志正常 | 后端镜像缺少 Playwright Chromium 或系统库（日志含 `Executable doesn't exist` / `error while loading shared libraries`） | 重建 `autotest-backend-dev:latest` 镜像（Dockerfile 已含 `playwright install --with-deps chromium`）；无法重建时在运行中的 Worker 执行 `python -m playwright install chromium` 与 `python -m playwright install-deps chromium`，再 `docker commit` 固化并重建 backend/worker |
| 需求评审/用例生成报 AI 超时或 HTTP 400 | 视觉/文本模型生成结构化 JSON 较慢，或在生成过程中被卸载/重载；父需求文档图片过多导致上下文过长 | 确认 `lms ps` 中视觉模型（默认 `qwen3-vl-8b-instruct`）为 `IDLE`，调大 `REQUIREMENT_REVIEW_TIMEOUT_SECONDS` / `FUNCTIONAL_TESTING_TIMEOUT_SECONDS`；不要在任务运行中卸载模型，图片超过 12 张时先拆分文档 |
| 流程图、原型图没有参与分析 | 图片为外链、截图粘贴在文档批注中，或模型不支持图片输入 | 将图片真正嵌入 DOCX/PDF/XLSX 正文（上传后文件详情会提示“文档中的图片已提取并作为多模态输入参与评审”）；确认基础设置中的视觉模型支持 `image_url` |
| Worker 报 `PRECONDITION_FAILED - delivery acknowledgement ... timed out` | RabbitMQ 默认 30 分钟 ack 超时，长任务启用 `acks_late` 后被断连 | 已通过 `rabbitmq.conf` 将 `consumer_timeout` 调为 7200000（2 小时）；重建 RabbitMQ 容器使挂载生效 |

---

## 10. 参考文件索引

| 文件 | 用途 |
| --- | --- |
| `docker-compose.yml` | PostgreSQL、Redis、RabbitMQ、ZAP |
| `rabbitmq.conf` | RabbitMQ 消费确认超时（长任务 ack late 场景） |
| `docker-compose.local.yml` | 前后端、Worker、Beat、Harness |
| `backend/Dockerfile` | 后端 API / Worker 镜像，内置 k6 与 Playwright Chromium |
| `frontend/Dockerfile` | 前端生产 Nginx 镜像 |
| `frontend/Dockerfile.dev` | 前端开发 Vite 镜像 |
| `harness/Dockerfile` | Harness 镜像 |
| `code-review-runner/Dockerfile` | OCR 代码审查执行器 |
| `code-review-runner/Dockerfile.scan` | 静态扫描执行器 |
| `k8s/code-review.yaml` | 代码审查执行器 RBAC |
| `k8s/autotest.yaml` | 整站 k8s 清单，**当前仓库缺失** |
| `.gitlab-ci.yml` | GitLab 构建与部署 |
| `Jenkinsfile` | Jenkins 构建与部署 |
| `backend/.env.example` | 后端环境变量示例 |
| `backend/app/config.py` | 全部配置项与默认值 |
| `backend/app/services/code_review_jobs.py` | k8s Job/Secret 生成与轮询逻辑 |
