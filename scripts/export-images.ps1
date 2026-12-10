# 从 Docker Desktop 导出全部镜像为 tar（供 WSL Ubuntu 原生 Docker 导入）
# 必须以管理员身份运行；执行期间不要打开 Ubuntu 终端
$ErrorActionPreference = "Continue"
$OUT = "D:\code\weber\.workbuddy\migration\images.tar"
$DD = "C:\Users\17742\AppData\Local\Programs\DockerDesktop\Docker Desktop.exe"
$docker = "C:\Users\17742\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe"

Write-Host "==> 1/5 关闭所有 WSL 发行版（释放数据盘）"
wsl.exe --shutdown 2>&1 | Out-Host
Start-Sleep -Seconds 3
Write-Host "==> 2/5 卸载 WSL 手动挂载的 VHDX（若存在）"
wsl.exe --unmount 2>&1 | Out-Host
Start-Sleep -Seconds 2

Write-Host "==> 3/5 启动 Docker Desktop"
if (-not (Test-Path $DD)) { Write-Error "找不到 Docker Desktop：$DD"; exit 1 }
if (-not (Test-Path $docker)) { Write-Error "找不到 docker.exe：$docker"; exit 1 }
Start-Process -FilePath $DD
$ready = $false
for ($i = 1; $i -le 90; $i++) {
  Start-Sleep -Seconds 2
  & $docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
  if ($LASTEXITCODE -eq 0) {
    $ver = & $docker info --format '{{.ServerVersion}}' 2>$null
    Write-Host "    引擎已就绪：$ver（等待 $($i*2) 秒）"
    $ready = $true
    break
  }
  if ($i % 10 -eq 0) { Write-Host "    等待引擎启动中... $($i*2)s" }
}
if (-not $ready) { Write-Error "Docker Desktop 引擎 180 秒内未就绪，请手动启动后重试"; exit 1 }

Write-Host "==> 4/5 导出镜像到 $OUT"
$imgs = & $docker images --format "{{.Repository}}:{{.Tag}}" 2>$null | Where-Object {
  $_ -and ($_ -notmatch "<none>") -and ($_ -notmatch "sha256")
} | Sort-Object -Unique
Write-Host "    共 $($imgs.Count) 个镜像："
$imgs | ForEach-Object { Write-Host "      $_" }
$imgs | Set-Content -Encoding UTF8 "D:\code\weber\.workbuddy\migration\images-tags.txt"
& $docker save -o $OUT @imgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OUT)) { Write-Error "镜像导出失败"; exit 1 }
$gb = [math]::Round((Get-Item $OUT).Length / 1GB, 2)
Write-Host "    导出完成：$gb GB"

Write-Host "==> 5/5 停止 Docker Desktop（释放端口给 Ubuntu Docker）"
$procs = Get-Process -Name "Docker Desktop","com.docker.backend","com.docker.service","dockerd","vmmemWSL","wslrelay" -ErrorAction SilentlyContinue
if ($procs) { $procs | Stop-Process -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 3
wsl.exe --shutdown 2>&1 | Out-Host
Write-Host ""
Write-Host "✅ 镜像导出完成：$OUT ($gb GB)"
Write-Host "下一步：进入 Ubuntu-22.04，执行 import-and-start.sh"
