# Firebot R002 REPAIR-SIMULATION-R1 单次全链路模拟统一入口（Windows PowerShell 5.1+）
#
# 顺序：
#   1) 检查 Docker；2) 拉起隔离 Compose project（firebot-r002-repair-r1，HTTP 18182 仅 loopback）；
#   3) 等待 API 健康；4) 在 compose 网络内运行真实 Edge→MQTT→Ingress→DB/Redis→WS 全链路 runner
#      （Fake ROS 注入、真实 MqttClient/Mosquitto/Ingress，禁止直接调用 INGRESS.process）；
#   5) Playwright 浏览器验证（同一 run_id）；6) 只停止本轮 project，不清其他项目资源。
#
# 用法：powershell -ExecutionPolicy Bypass -File scripts/run-r2-repair-sim.ps1 [-RunId r1-xxx] [-Out <dir>]
# 证据：artifacts/REPAIR-SIMULATION-R1/06_full_chain/（edge-runner + browser 日志）
param(
    [string]$RunId = '',
    [string]$Out = ''
)

$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
$Project = 'firebot-r002-repair-r1'
$Port = '18182'
$env:TEST_HTTP_PORT = $Port

$runId = if ($RunId) { $RunId } else { 'r1-' + (Get-Date -Format 'yyyyMMddHHmmss') }
$outRoot = if ($Out) { $Out } else { Join-Path $Repo 'artifacts/REPAIR-SIMULATION-R1/06_full_chain' }
New-Item -ItemType Directory -Force -Path $outRoot | Out-Null
Write-Host "[$runId] R2 repair-sim entry: project=$Project port=$Port out=$outRoot"

# 原生命令 stderr 兼容 PS5.1：$ErrorActionPreference=Stop 会把 stderr 当终止错误，
# 调用期间临时放宽，凭 $LASTEXITCODE 判定。
function Invoke-Native {
    param([scriptblock]$Command)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Command 2>&1 | ForEach-Object { Write-Host $_ } }
    finally { $ErrorActionPreference = $prev }
    return [int]$LASTEXITCODE
}

# 1. Docker 可用
$exitCode = Invoke-Native { docker info }
if ($exitCode -ne 0) { throw 'docker daemon unavailable' }

# 2. 拉起隔离栈（幂等；端口仅 loopback；不触碰其他 compose project）
$exitCode = Invoke-Native { docker compose -p $Project -f compose.test.yml --profile full up -d }
if ($exitCode -ne 0) { throw 'compose up failed' }

# 3. 等待 API 健康（最多 ~3 分钟）
$healthy = $false
for ($i = 0; $i -lt 90; $i++) {
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:$Port/health/live"
        if ($resp.StatusCode -eq 200) { $healthy = $true; break }
    } catch { }
    Start-Sleep -Seconds 2
}
if (-not $healthy) { throw 'API not healthy in time' }
Write-Host "[$runId] API healthy"

# 4. 全链路 runner（真实 Edge runtime，compose 网络内；integration/ 以只读挂载注入镜像）。
# 先停本项目 mock 机器人：它们的 boot/状态写入会污染 runner 的确定性场景
# （浏览器 spec 自己会按需启停 mock-robot-2）。
Invoke-Native { docker compose -p $Project -f compose.test.yml stop mock-robot mock-robot-2 } | Out-Null
$hostMount = Join-Path $Repo 'integration/ros1/vehicle-edge'
$runnerLog = Join-Path $outRoot "edge-runner-$runId.log"
$exitCode = Invoke-Native {
    docker compose -p $Project -f compose.test.yml run --rm `
        -v "${hostMount}:/workspace/integration/ros1/vehicle-edge:ro" `
        -e R2_RUN_ID=$runId `
        mqtt-ingress python /workspace/integration/ros1/vehicle-edge/tests/full_chain_runner.py |
        Tee-Object -FilePath $runnerLog
}
if ($exitCode -ne 0) { throw "full-chain runner failed (log: $runnerLog)" }

# 5. 浏览器验证（同一 run_id）
$browserLog = Join-Path $outRoot "browser-$runId.log"
Push-Location (Join-Path $Repo 'apps/web')
try {
    $env:E2E_BASE_URL = "http://127.0.0.1:$Port"
    # R002-R11 A3：测试凭据不再明文内嵌——由调用方经环境变量提供
    if (-not $env:E2E_ADMIN_PASSWORD) { throw 'E2E_ADMIN_PASSWORD env required (test credential no longer embedded in script)' }
    $env:R2_COMPOSE_PROJECT = $Project
    $env:R2_RUN_ID = $runId
    $env:R2_OUT = Join-Path $Repo 'artifacts/REPAIR-SIMULATION-R1/browser'
    $exitCode = Invoke-Native {
        npx playwright test e2e/web-r2-hardware-ready-02.spec.ts --reporter=list |
        Tee-Object -FilePath $browserLog
    }
}
finally {
    Pop-Location
}

# 6. 只停止本轮 project；不 docker system prune、不清理其他项目 volume
Invoke-Native { docker compose -p $Project -f compose.test.yml --profile full stop } | Out-Null
if ($exitCode -ne 0) { throw "browser spec failed (exit=$exitCode, log=$browserLog)" }

Write-Host "[$runId] R2_REPAIR_SIM PASS (edge runner + browser spec; logs under $outRoot)"
