<#
.SYNOPSIS
    weber 平台本地 Docker 一键部署脚本（Windows Docker Desktop / WSL 集成 / 原生 Linux Docker 均适用）

.DESCRIPTION
    1. 检查 Docker 引擎、Compose 插件、环境变量文件与 k6 安装包
    2. 构建代码审查 / 代码扫描执行器镜像（这两个镜像不由 compose 管理）
    3. 用 docker-compose.yml + docker-compose.local.yml 构建并启动全部服务
    4. 等待后端 /api/health 健康检查通过
    5. 验证关键端口并打印访问入口

    数据安全说明：
    - 本脚本只执行 up，不会执行 down -v，不会删除任何数据卷。
    - admin 账号由其自身逻辑用 on_conflict_do_nothing 初始化，已存在的账号密码不会被覆盖。
    - 数据对比环境的 host 配置保存在 platform_app_settings 表中，随 pgdata 卷保留。

.PARAMETER SkipExecutorBuild
    跳过代码审查 / 代码扫描执行器镜像的构建（镜像已存在时可加快速度）。

.PARAMETER NoBuild
    不重新构建应用镜像，仅按现有镜像启动容器。

.PARAMETER HealthTimeoutSec
    等待后端健康检查的超时秒数，默认 180 秒。

.EXAMPLE
    powershell.exe -ExecutionPolicy Bypass -File .\scripts\deploy-local.ps1

.EXAMPLE
    powershell.exe -ExecutionPolicy Bypass -File .\scripts\deploy-local.ps1 -SkipExecutorBuild -NoBuild
#>

[CmdletBinding()]
param(
    [switch]$SkipExecutorBuild,
    [switch]$NoBuild,
    [int]$HealthTimeoutSec = 180
)

$ErrorActionPreference = "Continue"

function Write-Step { param([string]$Message) Write-Host "`n==> $Message" -ForegroundColor Cyan }
function Write-Ok    { param([string]$Message) Write-Host "    [OK] $Message" -ForegroundColor Green }
function Write-Warn2 { param([string]$Message) Write-Host "    [WARN] $Message" -ForegroundColor Yellow }
function Write-Err   { param([string]$Message) Write-Host "    [ERROR] $Message" -ForegroundColor Red }

function Invoke-Docker {
    # 统一执行 docker 命令：把 stderr 合入 stdout，并即时打印
    & docker @args 2>&1 | ForEach-Object { Write-Host $_ }
    return $LASTEXITCODE
}

try {
    # ---------- 1. 定位项目根目录 ----------
    $ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    $RootDir   = Split-Path -Parent $ScriptDir
    Set-Location -LiteralPath $RootDir
    Write-Host "项目根目录：$RootDir" -ForegroundColor White

    # ---------- 2. 前置检查 ----------
    Write-Step "检查部署前置条件"

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "未找到 docker 命令，请先安装 Docker Desktop 并加入 PATH。"
    }

    $serverVersion = & docker version --format '{{.Server.Version}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($serverVersion)) {
        throw "Docker 引擎未运行，请先启动 Docker Desktop（或 WSL 中的 dockerd）。"
    }
    Write-Ok "Docker 引擎版本：$serverVersion"

    $composeVersion = & docker compose version --short 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "未检测到 docker compose 插件，请升级 Docker Desktop / Docker Compose v2。"
    }
    Write-Ok "Docker Compose 版本：$composeVersion"

    $required = @(
        "docker-compose.yml",
        "docker-compose.local.yml",
        ".env",
        "backend\Dockerfile",
        "backend\k6.tar.gz",
        "backend\.env",
        "frontend\Dockerfile.dev",
        "harness\Dockerfile"
    )
    $missing = @($required | Where-Object { -not (Test-Path -LiteralPath $_) })
    if ($missing.Count -gt 0) {
        throw "缺少部署所需文件：$($missing -join ', ')"
    }
    Write-Ok "compose 文件、环境变量、k6 安装包齐全"

    # SECURITY_ZAP_API_KEY 为空时 ZAP 容器会主动退出
    $envContent = Get-Content -LiteralPath ".env" -Raw
    if ($envContent -notmatch '(?m)^\s*SECURITY_ZAP_API_KEY\s*=\s*\S+') {
        Write-Warn2 ".env 中 SECURITY_ZAP_API_KEY 为空，ZAP 服务将无法启动；请补上后重试。"
    }

    # ---------- 3. 构建执行器镜像 ----------
    if ($SkipExecutorBuild) {
        Write-Step "跳过执行器镜像构建（-SkipExecutorBuild）"
    } else {
        Write-Step "构建代码审查 / 代码扫描执行器镜像"

        $executors = @(
            @{ Name = "代码审查"; Tag = "weber-code-review-dev:ocr-1.14.6"; Dockerfile = "code-review-runner\Dockerfile"; Context = "code-review-runner" },
            @{ Name = "代码扫描"; Tag = "weber-code-scan-dev:1";             Dockerfile = "code-review-runner\Dockerfile.scan"; Context = "code-review-runner" }
        )
        foreach ($item in $executors) {
            if (-not (Test-Path -LiteralPath $item.Dockerfile)) {
                Write-Warn2 "$($item.Name) 的 Dockerfile 不存在，跳过：$($item.Dockerfile)"
                continue
            }
            Write-Host "    构建 $($item.Name) 镜像 $($item.Tag) ..." -ForegroundColor White
            $code = Invoke-Docker build -f $item.Dockerfile -t $item.Tag $item.Context
            if ($code -eq 0) {
                Write-Ok "$($item.Name) 镜像构建完成"
            } else {
                # 执行器镜像只在跑代码审查/扫描任务时才用到，不影响平台主流程
                Write-Warn2 "$($item.Name) 镜像构建失败，平台仍可启动；相关任务执行前请手动构建。"
            }
        }
    }

    # ---------- 4. 启动全部服务 ----------
    Write-Step "构建并启动平台全部服务（首次部署耗时较长）"
    $composeArgs = @("compose", "-f", "docker-compose.yml", "-f", "docker-compose.local.yml", "up", "-d", "--remove-orphans")
    if (-not $NoBuild) { $composeArgs += "--build" }
    $composeArgs += "--wait"

    $code = Invoke-Docker @composeArgs
    if ($code -ne 0) {
        Write-Err "容器启动失败，请查看日志：docker compose -f docker-compose.yml -f docker-compose.local.yml logs --tail=100"
        throw "docker compose up 执行失败（退出码 $code）。"
    }
    Write-Ok "全部容器已启动"

    # ---------- 5. 后端健康检查 ----------
    Write-Step "等待后端 /api/health 就绪（最多 $HealthTimeoutSec 秒）"
    $deadline = (Get-Date).AddSeconds($HealthTimeoutSec)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
            if ($resp.StatusCode -eq 200) { $ready = $true; break }
        } catch {
            # 后端尚在启动，继续等待
        }
        Start-Sleep -Seconds 3
    }
    if (-not $ready) {
        Write-Err "后端 $HealthTimeoutSec 秒内未就绪，请查看日志：docker compose -f docker-compose.yml -f docker-compose.local.yml logs backend"
        throw "后端健康检查超时。"
    }
    Write-Ok "后端已就绪：http://127.0.0.1:8000/api/health"

    # ---------- 6. 状态与端口验证 ----------
    Write-Step "容器状态"
    $null = Invoke-Docker compose -f docker-compose.yml -f docker-compose.local.yml ps

    Write-Step "关键端口验证"
    $ports = @(
        @{ Port = 5173;  Name = "前端" },
        @{ Port = 8000;  Name = "后端 API" },
        @{ Port = 3080;  Name = "Harness" },
        @{ Port = 5432;  Name = "PostgreSQL" },
        @{ Port = 6379;  Name = "Redis" },
        @{ Port = 5672;  Name = "RabbitMQ AMQP" },
        @{ Port = 15672; Name = "RabbitMQ 管理台" }
    )
    foreach ($p in $ports) {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $iar = $client.BeginConnect("127.0.0.1", $p.Port, $null, $null)
            $ok = $iar.AsyncWaitHandle.WaitOne(1500, $false)
            if ($ok -and $client.Connected) {
                Write-Ok "$($p.Name) 127.0.0.1:$($p.Port) 可连通"
            } else {
                Write-Warn2 "$($p.Name) 127.0.0.1:$($p.Port) 不通"
            }
        } catch {
            Write-Warn2 "$($p.Name) 127.0.0.1:$($p.Port) 不通"
        } finally {
            $client.Close()
        }
    }

    Write-Host "`n" -NoNewline
    Write-Host "========== 部署完成 ==========" -ForegroundColor Green
    Write-Host "平台入口      ：http://127.0.0.1:5173"
    Write-Host "后端 API      ：http://127.0.0.1:8000/api/health"
    Write-Host "Harness       ：http://127.0.0.1:3080"
    Write-Host "RabbitMQ 管理 ：http://127.0.0.1:15672 （guest / guest）"
    Write-Host "管理员账号    ：admin（密码保持现状，脚本不会覆盖；新库默认为 admin123）"
    Write-Host "数据说明      ：本脚本不会删除数据卷，数据对比环境 host 配置原样保留。"
    Write-Host ""
} catch {
    Write-Host "`n[部署失败] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
