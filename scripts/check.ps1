$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (!(Test-Path $venvPython)) {
    throw "Virtual environment not found at $venvPython."
}

Write-Host "==> Syntax check (compileall)"
& $venvPython -m compileall -q "$repoRoot\packages\common\agentforge_common" "$repoRoot\apps\api\app" "$repoRoot\services\ai-engine\app"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Running common package tests"
& $venvPython -m pytest -q "$repoRoot\packages\common\tests"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Running Control Plane API tests"
Push-Location "$repoRoot\apps\api"
& $venvPython -m pytest -q tests
$apiExit = $LASTEXITCODE
Pop-Location
if ($apiExit -ne 0) { exit $apiExit }

Write-Host "==> Running AI Engine tests"
Push-Location "$repoRoot\services\ai-engine"
& $venvPython -m pytest -q tests
$engExit = $LASTEXITCODE
Pop-Location
if ($engExit -ne 0) { exit $engExit }

Write-Host "==> All foundation checks passed."
