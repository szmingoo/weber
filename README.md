# Weber 智能测试平台

一个覆盖「设计数据对比、接口与性能测试、安全测试、业务测试、代码审查与扫描」的一体化 Web 测试平台。平台把测试任务、执行记录、报告和基础配置集中到同一工作台，支持本地 Docker Compose 部署。

## 平台功能

| 模块 | 入口 | 能力 |
| --- | --- | --- |
| 运行总览 | `/dashboard` | 汇总当前和历史测试任务数量、运行中/完成/失败状态、接口与用例数量、趋势数据和即将执行的定时任务 |
| 数据对比 | `/tasks` | 预留模块，功能暂未开放 |
| 定时任务 | `/schedules` | 配置周期执行的接口自动化测试任务，查看接口自动化定时报告 |
| 接口测试 | `/apitest` | 单接口测试、接口用例管理、Swagger 导入、前后置操作、动态参数、批量执行、自动化测试 |
| 性能测试 | `/performancetest` | 基于 k6 的固定并发和阶梯加压测试，支持实时指标、压测过程展示、停止任务和保存报告 |
| 智能测试 | `/smart-test` | 集成 Harness 智能测试基座，提供智能体工作区和模型会话能力 |
| 安全测试 | `/security-test` | 基于 OWASP ZAP 的全站安全扫描，支持认证 Header、扫描状态跟踪、风险分级和报告查看/下载 |
| 代码扫描 | `/code-scans` | 代码安全检查、性能检查，使用 Semgrep、Ruff 等工具执行静态扫描 |
| 代码审查 | `/code-reviews` | 对 GitLab MR 或 commit 发起 AI 代码审查，展示审查进度、缺陷列表、严重度、变更影响，支持停止、再次审查、查看审查目标和下载 Word 报告 |
| 基准测试 | `/benchmark` | 维护基准数据，对测试结果与基准数据执行对比分析 |
| 业务测试 | `/business-tests` | 需求评审、用例生成、用例评审 |
| 弱网测试 | `/business-tests/weak-network` | 用弱网配置回放 UI 用例并下载报告 |
| UI对比测试 | `/design-comparison` | 准备对比任务、获取页面截图、执行像素/DOM/动态区域分析，查看证据和下载报告 |
| 探索性测试 | `/exploratory-tests` | TESTAR WebDriver 自动探索站点，支持登录后探索和下载报告 |
| SQL 生成器 | `/sql-generator` | 选择已配置的数据库，用自然语言描述需求并生成 SQL |
| UI自动化测试 | `/business-tests/automation` | 录制浏览器操作、生成自动化脚本、回放用例，查看步骤级执行结果和截图 |
| 执行记录 | `/reports` | 统一查看任务执行历史和报告详情 |
| 项目配置 | `/project-config` | 管理数据库连接、GitLab 访问配置 |
| 基础设置 | `/settings` | 用户模块权限、文本/视觉模型配置、Figma 配置、通知配置 |

## 能力说明

### 1. 测试执行与报告

- 支持接口、性能、安全、UI、业务自动化、代码审查和静态扫描等多种测试类型。
- 长任务通过 Celery 队列分发，按任务类型拆分为独立 Worker，避免互相抢占。
- 性能测试支持固定并发与阶梯加压，结合 SSE 实时查看指标。
- 所有任务都有执行状态、历史记录和报告入口，便于追溯和复测。

### 2. 数据对比

- 数据对比模块为预留入口，功能暂未开放。

### 3. AI 能力

- 需求评审：对需求内容进行分析与评审。
- 用例生成与评审：基于需求或上下文辅助生成、检查测试用例。
- 智能测试：通过 Harness 基座提供智能体会话和测试辅助能力。
- 代码审查：基于可配置模型对 GitLab 变更进行审查，输出结构化缺陷、严重度和变更影响分析。
- 在基础设置中测试模型连接，通过后自动保存并应用。纯文本请求优先使用文本模型，也可以使用单独配置的多模态模型。带图请求使用多模态模型，包括需求文档中的流程图、原型图和截图（最多 12 张，自动压缩）。

### 4. 代码质量与安全

- 代码审查支持 `commit` 和 `MR` 两种目标，支持查看目标信息、停止审查、重新审查和 Word 报告下载。
- 安全检查使用 Semgrep 规则集识别代码安全问题。
- 性能检查使用项目内规则识别代码性能问题。
- Web 安全测试基于 OWASP ZAP 执行全站扫描，按高风险、中风险、低风险和提示分级展示结果。

### 5. 平台管理

- 按用户配置可见模块，不同角色只能看到被授权的功能。
- 集中管理数据库连接、对比环境、GitLab 配置和通知配置。
- 后端启动时自动执行数据库迁移和初始管理员初始化。
- 支持定时任务和巡检报告，便于常态化质量检查。

## 技术组成

- 前端：React、TypeScript、Ant Design、Vite
- 后端：FastAPI、SQLAlchemy、Alembic、Celery
- 数据与中间件：PostgreSQL、Redis、RabbitMQ
- 测试执行：k6、OWASP ZAP、Playwright、TESTAR WebDriver、Semgrep、Ruff、Harness、OCR 代码审查执行器
- 部署：Docker Compose

## 部署与运维

完整的镜像、容器、服务、环境变量和 Docker Compose 部署说明见：

- [安装部署手册](DEPLOYMENT.md)

## 默认账号

全新数据库初始化后：

```text
用户名：admin
密码：admin123
```

首次交付使用前请立即修改默认密码。

## 弱网测试

从左侧栏进入「弱网测试」，选择已录制的 UI 自动化用例和网络环境。运行完成后可以查看步骤结果并下载 HTML 报告。启用鉴权时，通过模块权限为角色开放「弱网测试」。

本地使用 `docker-compose.yml` 和 `docker-compose.local.yml` 构建应用镜像并启动服务。后端启动时自动执行数据库迁移，Compose 会启动专用的 `worker-weak-network` 服务。

Kubernetes 使用 [弱网 worker 部署清单](deploy/weak-network-worker.yaml)。将镜像改为已发布的 Weber 后端镜像，将 Secret 改为与后端共用的数据库、Redis 和 Celery broker 配置，并先在后端执行 `alembic upgrade head`。该 Pod 应只运行弱网 worker，保持 `hostNetwork: false`，网络接口默认是 `eth0`。节点内核需支持 `netem`、ingress qdisc、`matchall` 和流量 policing。集群安全策略需允许该容器使用 `NET_ADMIN`。若 CNI 已占用目标接口的根队列或 ingress 队列，测试会失败并展示原因，应为专用 worker 配置可调控的接口。

上行使用 `tc netem` 模拟带宽、延迟和随机丢包，下行使用 ingress policing 丢弃超过设定速率的流量。配置只作用于弱网 worker 的网络接口，worker 串行执行并在用例结束后移除规则。用例需要通过该接口访问目标服务，容器内回环流量不经过弱网规则。

## 探索性测试

从左侧栏进入「探索性测试」。执行器使用 TESTAR 2.8.20 和容器内的 Chromium。启用平台鉴权时，在「用户配置」中为角色开放该模块。

### 发起任务与下载报告

1. 填写起始网址，设置最大操作步数（默认 30 步，范围 1–100 步）和探索时长上限（默认 60 秒，范围 10–300 秒）。在本地 Docker Compose 中，`localhost` 和 `127.0.0.1` 会映射到 Docker 宿主机。
2. 公开页面可将登录账号、密码和登录页网址都留空。需要登录时，同时填写测试站点的账号和密码。起始页会自动跳转到登录页时，可留空登录页网址。手动填写时，登录页与起始网址须使用相同的协议、主机和端口。
3. 点击「开始探索」。填写账号和密码时，执行器会先提交登录表单，确认登录成功后在同一个浏览器会话中开始探索。只填账号或密码时会提示补齐。登录失败时任务结束，可在运行记录查看原因。账号和密码仅用于本次任务。
4. 完成后在「运行记录」下载 ZIP。解压后可查看 TESTAR 生成的 HTML 报告、截图、操作序列和执行日志。

### 自定义规则

自定义业务规则可在 TESTAR 的 Java 协议中实现。用 `deriveActions()` 按页面状态提供可执行操作，用 `getVerdicts()` 检查页面是否符合预期并记录异常。Weber 的登录协议扩展见 [Protocol_weber_login.java](testar-runner/Protocol_weber_login.java)。

### 本地 Docker Compose

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

Compose 会启动 `testar` 执行器和 `worker-exploratory`。首次构建会下载 TESTAR 和 Chromium。平台启动后可打开 [探索性测试](http://127.0.0.1:5173/exploratory-tests)。如果页面显示执行器未就绪，可用以下命令查看服务状态。

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml ps testar worker-exploratory
```
