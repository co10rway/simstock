<#
.SYNOPSIS
    simstock 一键部署（Windows / PowerShell）。
.DESCRIPTION
    对应 macOS/Linux 的 scripts/deploy.sh：探测 Python → 装依赖 → 落地文件
    → 注册计划任务（只注册看门狗，三个子服务由看门狗拉起）→ 健康检查。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts/deploy.ps1
    powershell -ExecutionPolicy Bypass -File scripts/deploy.ps1 -Home "D:\simstock" -Port 8132
.NOTES
    Windows 适配为实验性支持：核心逻辑已跨平台（compat.py），
    但计划任务与锁行为尚未在真实 Windows 机器上长期验证。
#>
[CmdletBinding()]
param(
    [string]$Home   = (Join-Path $env:USERPROFILE "simstock"),
    [int]   $Port   = 8131,
    [string]$Python = "",
    [double]$Capital = 1000000,
    [switch]$NoService,
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root      = Split-Path -Parent $ScriptDir

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Die($msg) { Write-Host "部署失败：$msg" -ForegroundColor Red; exit 1 }

if (-not $Yes) {
    Write-Host "将部署到：$Home"
    Write-Host "看板端口：$Port（仅监听 127.0.0.1）"
    Write-Host "初始资金：$Capital"
    $ans = Read-Host "继续？[y/N]"
    if ($ans -notmatch '^[yY]') { Die "用户取消" }
}

# ---------- 1. 探测 Python
Write-Step "探测 Python"
$candidates = @($Python, "python", "py -3") | Where-Object { $_ }
$pyExe = $null
foreach ($c in $candidates) {
    $parts = $c -split ' '
    $exe   = $parts[0]
    $rest  = if ($parts.Count -gt 1) { $parts[1..($parts.Count-1)] } else { @() }
    try {
        $ver = & $exe @rest -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
        if ($ver -and [version]$ver -ge [version]"3.9") { $pyExe = $c; break }
    } catch { }
}
if (-not $pyExe) { Die "找不到 Python 3.9+，请安装后重跑：https://www.python.org/downloads/" }
Write-Host "    使用 $pyExe"

$pyParts = $pyExe -split ' '
$pyBin   = $pyParts[0]
$pyArgs  = if ($pyParts.Count -gt 1) { $pyParts[1..($pyParts.Count-1)] } else { @() }
function Py { & $pyBin @pyArgs @args }

# ---------- 1.5 TLS 预检（Windows 上 git 走 schannel 常见 SEC_E_NO_CREDENTIALS）
# 公开仓库 clone 不需要凭据，出现该报错说明进程建不出 SSPI 凭证句柄，
# 换 OpenSSL 后端即可绕开，与 GitHub 认证无关。
$sslBackend = (& git config --global --get http.sslBackend) 2>$null
$sslCert    = (& git config --global --get http.sslCert) 2>$null
if ($sslCert) {
    Write-Host "    检测到 http.sslCert=$sslCert，若证书已失效会导致 schannel 握手失败" -ForegroundColor Yellow
}
if (-not $sslBackend) {
    Write-Host "    未设置 http.sslBackend，Windows 默认 schannel；如遇 SEC_E_NO_CREDENTIALS 执行：" -ForegroundColor Yellow
    Write-Host "      git config --global http.sslBackend openssl" -ForegroundColor Yellow
}

# ---------- 2. 依赖
Write-Step "安装依赖 requests"
& $pyBin @pyArgs -m pip install --quiet --upgrade requests
if ($LASTEXITCODE -ne 0) { Die "requests 安装失败，检查网络或 pip 源" }

# ---------- 3. 落地文件
Write-Step "部署文件到 $Home"
New-Item -ItemType Directory -Force -Path $Home | Out-Null
$skip = @("data", "reports", ".git", "__pycache__", ".github", "docs")
Get-ChildItem -Path $Root -Force | Where-Object { $skip -notcontains $_.Name } | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination $Home -Recurse -Force
}
foreach ($d in @("data", "reports")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $Home $d) | Out-Null
}

# ---------- 4. 配置
Write-Step "写入配置"
$cfgPath = Join-Path $Home "config.json"
$cfg = @{ port = $Port; initial_capital = $Capital; timezone = "Asia/Shanghai" }
$cfg | ConvertTo-Json | Set-Content -Path $cfgPath -Encoding UTF8

# ---------- 5. 初始化账本
Write-Step "初始化账本"
Push-Location $Home
try {
    Py scripts\bootstrap.py --capital $Capital 2>$null
    if ($LASTEXITCODE -ne 0) { Write-Host "    bootstrap 跳过（可能已初始化）" -ForegroundColor Yellow }
} finally { Pop-Location }

# ---------- 6. 计划任务（只注册看门狗）
if (-not $NoService) {
    Write-Step "注册计划任务 simstock-watchdog"
    $taskName = "simstock-watchdog"
    $wd = Join-Path $Home "simstock_watchdog.py"
    $action  = New-ScheduledTaskAction -Execute $pyBin -Argument "$($pyArgs -join ' ') `"$wd`"" -WorkingDirectory $Home
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                                             -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
                                             -ExecutionTimeLimit ([TimeSpan]::Zero)
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
                           -Description "simstock 看门狗（拉起看板/实时监控/盘中保险）" | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Write-Host "    已注册并启动计划任务 $taskName"
} else {
    Write-Host "    跳过计划任务（-NoService）" -ForegroundColor Yellow
}

# ---------- 7. 健康检查
Write-Step "健康检查"
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 2
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/dashboard.html" -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
}
if ($ok) {
    Write-Host "    看板 OK：http://127.0.0.1:$Port/dashboard.html" -ForegroundColor Green
} else {
    Write-Host "    看板未就绪，查日志：$Home\data\watchdog.out.log" -ForegroundColor Yellow
}

Push-Location $Home
try { Py health_check.py } finally { Pop-Location }

Write-Host ""
Write-Host "部署完成。" -ForegroundColor Green
Write-Host "定时任务：让 agent 读 tasks.json 的 rrule 创建（8 条）；或手动建 Windows 计划任务。"
Write-Host "看板仅监听 127.0.0.1，不要做任何公网映射。"
