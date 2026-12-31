<#
.SYNOPSIS
    Starts the complete AgentForge development stack without requiring Docker.
.DESCRIPTION
    - Checks Python .venv and Node.js/npm dependencies.
    - Leaves already-healthy services untouched (safe port checking).
    - Migrates local SQLite dev DB when DATABASE_URL is unset.
    - Starts AI Engine (:8001), Control Plane API (:8000), and Vite React Frontend (:5173).
    - Waits for HTTP 200 readiness on each service and prints all verified URLs.
#>
param(
    [int]$FrontendPort = 5173,
    [int]$ApiPort = 8000,
    [int]$EnginePort = 8001,
    [int]$WaitTimeoutSeconds = 45,
    [switch]$KeepAlive
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
$webDir = Join-Path $repoRoot "apps\web"
$dataDir = Join-Path $repoRoot "data"

function Test-HttpOk([string]$Url) {
    try {
        $resp = Invoke-WebRequest -Uri $Url -Method Get -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 300)
    } catch {
        return $false
    }
}

function Wait-ForHttp([string]$Name, [string]$Url, [int]$TimeoutSeconds) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-HttpOk $Url) {
            Write-Host "[OK] $Name is ready at $Url" -ForegroundColor Green
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "[FAIL] Timed out waiting for $Name at $Url" -ForegroundColor Red
    return $false
}

function Test-PortInUse([int]$Port) {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return ($null -ne $conn)
}

function Find-NodeExe {
    $cmd = Get-Command node -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($candidate in @(
        (Join-Path $dataDir "tools\node\node.exe"),
        "$env:ProgramFiles\nodejs\node.exe",
        "${env:ProgramFiles(x86)}\nodejs\node.exe",
        "$env:LOCALAPPDATA\Programs\nodejs\node.exe"
    )) {
        if (Test-Path $candidate) { return $candidate }
    }
    return $null
}

function New-RandomSecret {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return [Convert]::ToBase64String($bytes)
}

if (!(Test-Path $venvPython)) {
    throw "Python virtualenv not found at $venvPython. See docs/DEVELOPMENT_SETUP.md."
}

New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $dataDir "logs") | Out-Null

# Load .env only if present (never create/overwrite .env).
$envFile = Join-Path $repoRoot ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $parts = $line.Split("=", 2)
            $key = $parts[0].Trim()
            $val = $parts[1].Trim()
            if (-not [Environment]::GetEnvironmentVariable($key, "Process")) {
                [Environment]::SetEnvironmentVariable($key, $val, "Process")
            }
        }
    }
}

# Safe dev defaults when .env is absent
if (-not $env:APP_ENV) { $env:APP_ENV = "development" }
if (-not $env:LOG_JSON) { $env:LOG_JSON = "false" }
if (-not $env:CACHE_USE_REDIS) { $env:CACHE_USE_REDIS = "false" }
if (-not $env:INTERNAL_SERVICE_SECRET) { $env:INTERNAL_SERVICE_SECRET = New-RandomSecret }
if (-not $env:JWT_SECRET) { $env:JWT_SECRET = New-RandomSecret }
if (-not $env:FIELD_ENCRYPTION_KEY) { $env:FIELD_ENCRYPTION_KEY = New-RandomSecret }
if (-not $env:RAG_PERSIST_DIR) { $env:RAG_PERSIST_DIR = Join-Path $dataDir "rag_store" }
if (-not $env:CHECKPOINT_SQLITE_PATH) { $env:CHECKPOINT_SQLITE_PATH = Join-Path $dataDir "checkpoints.db" }
if (-not $env:AI_ENGINE_URL) { $env:AI_ENGINE_URL = "http://127.0.0.1:$EnginePort" }
if (-not $env:OLLAMA_BASE_URL) { $env:OLLAMA_BASE_URL = "http://127.0.0.1:11434" }
if (-not $env:SERVICE_REQUEST_TIMEOUT_SECONDS) { $env:SERVICE_REQUEST_TIMEOUT_SECONDS = "30" }

if (-not $env:DATABASE_URL) {
    $sqlitePath = (Join-Path $dataDir "agentforge_dev.db") -replace "\\", "/"
    $env:DATABASE_URL = "sqlite+aiosqlite:///$sqlitePath"
}

# 1. Database migrations (safe/idempotent)
if ($env:DATABASE_URL -like "sqlite*") {
    Write-Host "[DB] Running Alembic migrations on local SQLite dev database..."
    Push-Location (Join-Path $repoRoot "apps\api")
    try {
        & $venvPython -m alembic upgrade head
        if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed." }
    } finally {
        Pop-Location
    }
}

$started = @()
$engineHealthUrl = "http://127.0.0.1:$EnginePort/healthz"
$apiHealthUrl = "http://127.0.0.1:$ApiPort/healthz"
$apiReadyUrl = "http://127.0.0.1:$ApiPort/readyz"
$webUrl = "http://localhost:$FrontendPort"
$ollamaLive = Test-HttpOk "$($env:OLLAMA_BASE_URL.TrimEnd('/'))/api/tags"

# 2. Start AI Execution Engine if not already healthy
if (Test-HttpOk $engineHealthUrl) {
    Write-Host "[SKIP] AI Engine already running and healthy on port $EnginePort." -ForegroundColor Yellow
} elseif (Test-PortInUse $EnginePort) {
    Write-Host "[WARN] Port $EnginePort is occupied by an unhealthy/unknown process; not terminating it." -ForegroundColor Yellow
    throw "Port conflict on $EnginePort."
} else {
    Write-Host "[START] Starting AI Execution Engine on http://127.0.0.1:$EnginePort ..."
    $engOut = Join-Path $dataDir "logs\ai-engine.out.log"
    $engErr = Join-Path $dataDir "logs\ai-engine.err.log"
    $p = Start-Process -FilePath $venvPython `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--app-dir", "$repoRoot\services\ai-engine", "--host", "127.0.0.1", "--port", "$EnginePort") `
        -RedirectStandardOutput $engOut -RedirectStandardError $engErr `
        -PassThru -WindowStyle Hidden
    $started += @{ Name = "AI Engine"; Proc = $p }
}

# 3. Start Control Plane API if not already healthy
if (Test-HttpOk $apiHealthUrl) {
    Write-Host "[SKIP] Backend API already running and healthy on port $ApiPort." -ForegroundColor Yellow
} elseif (Test-PortInUse $ApiPort) {
    Write-Host "[WARN] Port $ApiPort is occupied by an unhealthy/unknown process; not terminating it." -ForegroundColor Yellow
    throw "Port conflict on $ApiPort."
} else {
    Write-Host "[START] Starting Control Plane API on http://127.0.0.1:$ApiPort ..."
    $apiOut = Join-Path $dataDir "logs\api.out.log"
    $apiErr = Join-Path $dataDir "logs\api.err.log"
    $p = Start-Process -FilePath $venvPython `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--app-dir", "$repoRoot\apps\api", "--host", "127.0.0.1", "--port", "$ApiPort") `
        -RedirectStandardOutput $apiOut -RedirectStandardError $apiErr `
        -PassThru -WindowStyle Hidden
    $started += @{ Name = "Backend API"; Proc = $p }
}

# 4. Check Node/npm & start Frontend
$nodeExe = Find-NodeExe
$frontendReady = $false
if (Test-HttpOk $webUrl) {
    Write-Host "[SKIP] Frontend already running and healthy on $webUrl." -ForegroundColor Yellow
    $frontendReady = $true
} elseif (-not $nodeExe) {
    Write-Host "[ERROR] Node.js / npm is NOT installed. Cannot start Vite frontend ($webUrl)." -ForegroundColor Red
    Write-Host "        Install Node.js 22 LTS: winget install OpenJS.NodeJS.LTS" -ForegroundColor Cyan
} else {
    $nodeDir = Split-Path -Parent $nodeExe
    if ($env:PATH -notlike "*$nodeDir*") { $env:PATH = "$nodeDir;$env:PATH" }
    $npmCmd = Join-Path $nodeDir "npm.cmd"
    if (!(Test-Path $npmCmd)) { $npmCmd = "npm" }

    if (!(Test-Path (Join-Path $webDir "node_modules"))) {
        Write-Host "[NPM] Installing frontend dependencies in $webDir ..."
        Push-Location $webDir
        try {
            & $npmCmd install --no-fund --no-audit
            if ($LASTEXITCODE -ne 0) { throw "npm install failed." }
        } finally {
            Pop-Location
        }
    }

    if (Test-PortInUse $FrontendPort) {
        Write-Host "[WARN] Port $FrontendPort is occupied by an unhealthy/unknown process; not terminating it." -ForegroundColor Yellow
        throw "Port conflict on $FrontendPort."
    }

    Write-Host "[START] Starting React + Vite frontend on $webUrl ..."
    $env:VITE_API_PROXY_TARGET = "http://127.0.0.1:$ApiPort"
    $webOut = Join-Path $dataDir "logs\web.out.log"
    $webErr = Join-Path $dataDir "logs\web.err.log"
    $p = Start-Process -FilePath $npmCmd `
        -ArgumentList @("run", "dev", "--", "--port", "$FrontendPort") `
        -WorkingDirectory $webDir `
        -RedirectStandardOutput $webOut -RedirectStandardError $webErr `
        -PassThru -WindowStyle Hidden
    $started += @{ Name = "Frontend"; Proc = $p }
}

# 5. Wait for readiness
$engOk = Wait-ForHttp "AI Engine" $engineHealthUrl $WaitTimeoutSeconds
$apiOk = Wait-ForHttp "Backend API" $apiHealthUrl $WaitTimeoutSeconds
$readyOk = Wait-ForHttp "Backend Readiness" $apiReadyUrl $WaitTimeoutSeconds
if ($nodeExe -and -not $frontendReady) {
    $frontendReady = Wait-ForHttp "Frontend" $webUrl $WaitTimeoutSeconds
}

Write-Host ""
Write-Host "================ AgentForge Status ================" -ForegroundColor Cyan
Write-Host ("Frontend URL : " + $(if ($frontendReady) { $webUrl } else { "NOT RUNNING (Node.js/npm missing or failed)" }))
Write-Host ("Backend API  : http://127.0.0.1:$ApiPort  (ok=$apiOk, ready=$readyOk)")
Write-Host ("Swagger Docs : http://127.0.0.1:$ApiPort/docs")
Write-Host ("AI Engine    : http://127.0.0.1:$EnginePort  (ok=$engOk)")
Write-Host ("Ollama       : " + $(if ($ollamaLive) { $env:OLLAMA_BASE_URL } else { "Not reachable" }))
Write-Host ("Logs Dir     : " + (Join-Path $dataDir "logs"))
Write-Host "===================================================" -ForegroundColor Cyan

if (-not ($engOk -and $apiOk -and $frontendReady)) {
    exit 1
}

if ($KeepAlive -and $started.Count -gt 0) {
    Write-Host "[KEEPALIVE] Services running in background. Press Ctrl+C to stop." -ForegroundColor Green
    $pids = $started | ForEach-Object { $_.Proc.Id }
    try {
        while ($true) {
            Start-Sleep -Seconds 5
            $alive = $pids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }
            if (-not $alive) { break }
        }
    } finally {
        foreach ($procId in $pids) {
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
}
