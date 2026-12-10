#Requires -RunAsAdministrator
<#
  卸载 Docker Desktop（镜像/容器已迁移到 Ubuntu-22.04 的原生 Docker）
  用法：
    powershell.exe -ExecutionPolicy Bypass -File "D:\code\weber\scripts\uninstall-docker-desktop.ps1"
  可选：连旧数据盘一起删（103GB，不可恢复）：
    powershell.exe -ExecutionPolicy Bypass -File "...\uninstall-docker-desktop.ps1" -RemoveData
#>
param(
  [switch]$RemoveData
)

$ErrorActionPreference = 'Continue'

Write-Host "==> 1/6 停止 Docker Desktop 进程"
$names = @('Docker Desktop', 'com.docker.backend', 'com.docker.service', 'dockerd', 'wslrelay')
for ($i = 1; $i -le 8; $i++) {
  $procs = Get-Process -Name $names -ErrorAction SilentlyContinue
  if (-not $procs) { break }
  Write-Host "  第 $i 轮：结束 $($procs.Count) 个进程..."
  $procs | Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 1
}

Write-Host "==> 2/6 关闭 WSL（释放旧数据盘独占）"
wsl.exe --shutdown 2>&1 | Out-Host

Write-Host "==> 3/6 注销 docker-desktop WSL 发行版"
wsl.exe --unregister docker-desktop 2>&1 | Out-Host

Write-Host "==> 4/6 卸载 Docker Desktop 应用"
$installer = 'C:\Users\17742\AppData\Local\Programs\DockerDesktop\Docker Desktop Installer.exe'
if (Test-Path -LiteralPath $installer) {
  & $installer uninstall 2>&1 | Out-Host
} else {
  $reg = Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -like '*Docker Desktop*' } | Select-Object -First 1
  if ($reg -and $reg.UninstallString) {
    Write-Host "  使用注册表卸载入口: $($reg.UninstallString)"
    Invoke-Expression $reg.UninstallString
  } else {
    Write-Host "  ⚠ 未找到卸载程序，请到 设置 → 应用 → 安装的应用 中手动卸载"
  }
}

Write-Host "==> 5/6 可选：删除旧数据盘"
if ($RemoveData) {
  if (Test-Path -LiteralPath 'D:\dockerdata') {
    $size = (Get-ChildItem 'D:\dockerdata' -Recurse -File -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
    Write-Host "  删除 D:\dockerdata ($([math]::Round($size/1GB,1)) GB，不可恢复)..."
    Remove-Item -LiteralPath 'D:\dockerdata' -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "  结果: $(Test-Path -LiteralPath 'D:\dockerdata')"
  } else {
    Write-Host "  D:\dockerdata 不存在，跳过"
  }
} else {
  Write-Host "  已保留 D:\dockerdata（103GB 旧数据盘作回滚保险）"
  Write-Host "  确认新环境稳定后，可手动删除或用 -RemoveData 参数重跑"
}

Write-Host "==> 6/6 验证"
Write-Host "--- WSL 发行版（应只剩 Ubuntu-22.04） ---"
wsl.exe -l -v 2>&1 | Out-Host
Write-Host "--- 残留 Docker Desktop 进程 ---"
$left = Get-Process -Name $names -ErrorAction SilentlyContinue
if ($left) { $left | Select-Object ProcessName, Id | Format-Table -AutoSize } else { Write-Host "  无 ✅" }
Write-Host "--- 端口占用（应为空） ---"
Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
  Where-Object { $_.LocalPort -in 5173, 8000, 3080, 5432, 6379, 5672, 15672 } |
  Select-Object LocalPort, OwningProcess | Format-Table -AutoSize

Write-Host ""
Write-Host "✅ Docker Desktop 卸载流程完成。"
Write-Host "重启电脑后，运行桌面脚本启动全部容器："
Write-Host '  powershell.exe -ExecutionPolicy Bypass -File "C:\Users\17742\Desktop\weber-start.ps1"'
