$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (!(Test-Path $venvPython)) {
    throw "Virtual environment not found at $venvPython. See docs/DEVELOPMENT_SETUP.md."
}

$envFile = Join-Path $repoRoot ".env"
if (!(Test-Path $envFile)) {
    Write-Warning ".env not found. Using process environment and defaults (see .env.example)."
}

Write-Host "Starting AI Execution Engine on http://127.0.0.1:8001 ..."
$engine = Start-Process -FilePath $venvPython `
    -ArgumentList "-m", "uvicorn", "app.main:app", "--app-dir", "$repoRoot\services\ai-engine", "--host", "127.0.0.1", "--port", "8001" `
    -PassThru -NoNewWindow

Write-Host "Starting Control Plane API on http://127.0.0.1:8000 ..."
$api = Start-Process -FilePath $venvPython `
    -ArgumentList "-m", "uvicorn", "app.main:app", "--app-dir", "$repoRoot\apps\api", "--host", "127.0.0.1", "--port", "8000" `
    -PassThru -NoNewWindow

Write-Host "Press Ctrl+C to stop both services."
try {
    Wait-Process -Id $engine.Id, $api.Id
} finally {
    if (!$engine.HasExited) { Stop-Process -Id $engine.Id -Force -ErrorAction SilentlyContinue }
    if (!$api.HasExited) { Stop-Process -Id $api.Id -Force -ErrorAction SilentlyContinue }
}
