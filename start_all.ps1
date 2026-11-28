param(
    [switch]$Mock,
    [string]$TwitchChannel = "",
    [string]$GpuFpga = "",          # Basys 3 serial port, e.g. COM5; omit for the GPU emulator
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
Set-Location $RepoRoot

$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    Write-Error "Shared virtual environment not found at $Python. Run: python -m venv .venv && .\.venv\Scripts\pip install -r requirements.txt -r components\memory_spotify\requirements.txt && .\.venv\Scripts\pip install -e components\alu_maps -e components\control_calendar -e components\output_strava"
    exit 1
}

$procs = @()
$prevMockMode = $env:MOCK_MODE
$prevMemLayout = $env:MEMORY_LAYOUT
$prevMemPort = $env:SPOTIFY_MEM_PORT

try {
    $env:MEMORY_LAYOUT = "split"
    $env:SPOTIFY_MEM_PORT = "8003"
    $env:MOCK_MODE = if ($Mock) { "true" } else { "false" }

    $modeLabel = if ($Mock) { "MOCK / OFFLINE" } else { "LIVE" }
    Write-Host ""
    Write-Host "Starting OOS-8 Out-of-Sync Computer [$modeLabel]" -ForegroundColor Green

    $aluArgs = @("-m", "alu_maps", "serve", "--port", "8002")
    if ($Mock) { $aluArgs += "--fake" }
    $procs += Start-Process -FilePath $Python -ArgumentList $aluArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    $memArgs = @("-m", "uvicorn", "spotify_mem:app", "--host", "127.0.0.1", "--port", "8003")
    $procs += Start-Process -FilePath $Python -ArgumentList $memArgs -WorkingDirectory (Join-Path $RepoRoot "components\memory_spotify") -NoNewWindow -PassThru

    $diskArgs = @("-m", "chessdisk", "serve", "--port", "8004")
    if ($Mock) { $diskArgs += "--fake" }
    $procs += Start-Process -FilePath $Python -ArgumentList $diskArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    $inArgs = @("-m", "chatinput", "serve", "--port", "8005")
    if ($Mock) {
        $inArgs += "--fake"
    } elseif ($TwitchChannel) {
        $inArgs += @("--channel", $TwitchChannel)
    }
    $procs += Start-Process -FilePath $Python -ArgumentList $inArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    $outArgs = @("-m", "output_strava", "serve", "--port", "8006")
    if ($Mock) { $outArgs += "--dry-run" }
    $procs += Start-Process -FilePath $Python -ArgumentList $outArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    # GPU: Google Sheets VRAM (GPU_SHEETS_ID + GPU_SHEETS_CREDENTIALS, else an in-memory sheet)
    $gpuArgs = @("components\gpu_sheets\run.py", "--port", "8007")
    if ($Mock) { $gpuArgs += @("--sheet", '""') }
    if ($GpuFpga) { $gpuArgs += @("--fpga", $GpuFpga) }
    $procs += Start-Process -FilePath $Python -ArgumentList $gpuArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    $cuArgs = @("-m", "control_calendar", "serve", "--clock", "wikipedia", "--port", "8000")
    if ($Mock) { $cuArgs += "--fake-calendar" }
    $procs += Start-Process -FilePath $Python -ArgumentList $cuArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    $clkArgs = @("-m", "wikiclock", "--ui", "--port", "8765", "--webhook", "http://127.0.0.1:8000/tick", "--trigger", "rising")
    if ($Mock) { $clkArgs += "--demo" }
    if ($NoBrowser) { $clkArgs += "--no-open" }
    $procs += Start-Process -FilePath $Python -ArgumentList $clkArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    Write-Host "  GCAL_CU    (Dashboard) : http://127.0.0.1:8000/" -ForegroundColor Cyan
    Write-Host "  WIKI_CLK   (Clock UI)  : http://127.0.0.1:8765/" -ForegroundColor Cyan
    Write-Host "  MAPS_ALU               : http://127.0.0.1:8002/" -ForegroundColor Cyan
    Write-Host "  SPOTIFY_MEM (Player)   : http://127.0.0.1:8003/player" -ForegroundColor Cyan
    Write-Host "  LICHESS_HDD            : http://127.0.0.1:8004/health" -ForegroundColor Cyan
    Write-Host "  TWITCH_IN              : http://127.0.0.1:8005/health" -ForegroundColor Cyan
    Write-Host "  STRAVA_GPU (Preview)   : http://127.0.0.1:8006/preview" -ForegroundColor Cyan
    Write-Host "  GPU_SHEETS (Viewer)    : http://127.0.0.1:8007/" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "Press Ctrl+C to stop all 8 services." -ForegroundColor Yellow

    while ($true) {
        Start-Sleep -Seconds 1
    }
}
finally {
    $env:MOCK_MODE = $prevMockMode
    $env:MEMORY_LAYOUT = $prevMemLayout
    $env:SPOTIFY_MEM_PORT = $prevMemPort
    foreach ($p in $procs) {
        if ($p -and -not $p.HasExited) {
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Host "All OOS-8 services stopped." -ForegroundColor Yellow
}
