param(
    [switch]$Mock,
    [int]$Port = 8003,
    [string]$BindHost = "0.0.0.0"
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$activateScript = Join-Path $PSScriptRoot ".venv\Scripts\Activate.ps1"
if (-not (Test-Path $activateScript)) {
    Write-Error "Virtual environment not found at $activateScript. Create it and run: pip install -r requirements.txt"
    exit 1
}

. $activateScript

$env:MOCK_MODE = if ($Mock) { "true" } else { "false" }
$env:SPOTIFY_MEM_PORT = "$Port"

$displayHost = if ($BindHost -eq "0.0.0.0") { "127.0.0.1" } else { $BindHost }
Write-Host ""
Write-Host "Starting OOS-8 Spotify Memory Service (MOCK_MODE=$($env:MOCK_MODE))" -ForegroundColor Green
Write-Host "  Live RAM Visualizer : http://${displayHost}:${Port}/player" -ForegroundColor Cyan
Write-Host "  Swagger API Docs    : http://${displayHost}:${Port}/docs" -ForegroundColor Cyan
Write-Host "  Health Endpoint     : http://${displayHost}:${Port}/health" -ForegroundColor Cyan
Write-Host ""

python -m uvicorn spotify_mem:app --host $BindHost --port $Port
