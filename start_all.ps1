param(
    [switch]$Mock,                  # every service offline (fakes / dry runs, in-memory GPU sheet)
    [switch]$SpotifyBackup,         # Spotify memory in its offline backup mode, the rest live
    [string]$TwitchChannel = "",    # input from Twitch chat instead of the Reels + Discord joystick
    [string]$GpuFpga = "",          # Basys 3 serial port, e.g. COM5; omit for the GPU emulator
    [string]$ReelsBox = "",         # the Reels window: left,top,width,height (default: right half of the screen)
    [ValidateSet("wikipedia", "manual")]
    [string]$Clock = "wikipedia",   # manual: no Wikipedia clock, the dashboard's Run free-runs
    [switch]$FastAlu,               # Maps ALU ops ASYNC (~0.6 s), redone in SYNC when flagged stale
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
Set-Location $RepoRoot

$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    Write-Error "Shared virtual environment not found at $Python. Run: python -m venv .venv && .\.venv\Scripts\pip install -r requirements.txt -r components\memory_spotify\requirements.txt -r components\input_swipe\requirements.txt && .\.venv\Scripts\pip install -e components\alu_maps -e components\control_calendar -e components\output_strava"
    exit 1
}

# Repo-root .env (GPU_SHEETS_*, DISCORD_*, tokens): fills in variables not already set
# (unset again on exit, so an edited .env takes effect on the next run in the same terminal)
$envFile = Join-Path $RepoRoot ".env"
$fromEnvFile = @()
if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$' -and -not (Test-Path "Env:$($Matches[1])")) {
            Set-Item "Env:$($Matches[1])" $Matches[2].Trim().Trim('"').Trim("'")
            $fromEnvFile += $Matches[1]
        }
    }
}

$procs = @()
$prevMockMode = $env:MOCK_MODE
$prevMemLayout = $env:MEMORY_LAYOUT
$prevMemPort = $env:SPOTIFY_MEM_PORT
$prevSheet = $env:GPU_SHEETS_ID

try {
    $env:MEMORY_LAYOUT = "split"
    $env:SPOTIFY_MEM_PORT = "8003"
    $env:MOCK_MODE = if ($Mock -or $SpotifyBackup) { "true" } else { "false" }   # read only by the Spotify memory

    $modeLabel = if ($Mock) { "MOCK / OFFLINE" } elseif ($SpotifyBackup) { "LIVE, Spotify backup" } else { "LIVE" }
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

    if ($TwitchChannel -and -not $Mock) {
        $inArgs = @("-m", "chatinput", "serve", "--port", "8005", "--channel", $TwitchChannel)
        $inLabel = "  TWITCH_IN              : http://127.0.0.1:8005/health"
    } else {
        # the Snake joystick: Instagram Reels up/down, Discord buttons left/right (tile16 = GPU snake)
        $inArgs = @("-m", "components.input_swipe", "--port", "8005", "--encoding", "tile16")
        if ($Mock) { $inArgs += @("--headless", "--no-discord") }
        if ($ReelsBox) { $inArgs += @("--bbox", $ReelsBox) }
        $inLabel = "  SWIPE_INPUT (Joystick) : http://127.0.0.1:8005/preview"
    }
    $procs += Start-Process -FilePath $Python -ArgumentList $inArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    $outArgs = @("-m", "output_strava", "serve", "--port", "8006")
    if ($Mock) { $outArgs += "--dry-run" }
    $procs += Start-Process -FilePath $Python -ArgumentList $outArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    # GPU: Google Sheets mirror (GPU_SHEETS_ID + GPU_SHEETS_CREDENTIALS, else an in-memory sheet)
    if ($Mock) { Remove-Item Env:GPU_SHEETS_ID -ErrorAction SilentlyContinue }
    $gpuArgs = @("components\gpu_sheets\run.py", "--port", "8007")
    if ($GpuFpga) { $gpuArgs += @("--fpga", $GpuFpga) }
    $procs += Start-Process -FilePath $Python -ArgumentList $gpuArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    $cuArgs = @("-m", "control_calendar", "serve", "--clock", $Clock, "--port", "8000")
    if ($Mock) { $cuArgs += "--fake-calendar" }
    if ($FastAlu) { $cuArgs += "--alu-fast" }
    $procs += Start-Process -FilePath $Python -ArgumentList $cuArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru

    if ($Clock -eq "wikipedia") {
        $clkArgs = @("-m", "wikiclock", "--ui", "--port", "8765", "--webhook", "http://127.0.0.1:8000/tick", "--trigger", "rising")
        if ($Mock) { $clkArgs += "--demo" }
        if ($NoBrowser) { $clkArgs += "--no-open" }
        $procs += Start-Process -FilePath $Python -ArgumentList $clkArgs -WorkingDirectory $RepoRoot -NoNewWindow -PassThru
    }

    Write-Host "  GCAL_CU    (Dashboard) : http://127.0.0.1:8000/" -ForegroundColor Cyan
    if ($Clock -eq "wikipedia") { Write-Host "  WIKI_CLK   (Clock UI)  : http://127.0.0.1:8765/" -ForegroundColor Cyan }
    Write-Host "  MAPS_ALU               : http://127.0.0.1:8002/" -ForegroundColor Cyan
    Write-Host "  SPOTIFY_MEM (Player)   : http://127.0.0.1:8003/player" -ForegroundColor Cyan
    Write-Host "  LICHESS_HDD            : http://127.0.0.1:8004/health" -ForegroundColor Cyan
    Write-Host $inLabel -ForegroundColor Cyan
    Write-Host "  STRAVA_GPU (Preview)   : http://127.0.0.1:8006/preview" -ForegroundColor Cyan
    Write-Host "  GPU_SHEETS (Viewer)    : http://127.0.0.1:8007/" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "Press Ctrl+C to stop all $($procs.Count) services." -ForegroundColor Yellow

    while ($true) {
        Start-Sleep -Seconds 1
    }
}
finally {
    $env:MOCK_MODE = $prevMockMode
    $env:MEMORY_LAYOUT = $prevMemLayout
    $env:SPOTIFY_MEM_PORT = $prevMemPort
    $env:GPU_SHEETS_ID = $prevSheet
    foreach ($name in $fromEnvFile) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
    foreach ($p in $procs) {
        if ($p -and -not $p.HasExited) {
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Host "All OOS-8 services stopped." -ForegroundColor Yellow
}
