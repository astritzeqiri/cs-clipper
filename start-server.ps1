# Start clipper for this PC, the LAN and your Tailscale devices (via `tailscale serve`).
# Renders (they launch CS2 here) may be started from this PC and from your Tailscale devices, not from plain LAN clients.
#
# Nothing machine-specific is stored here: this PC's Tailscale name/IPs are read from `tailscale status`,
# ffmpeg is found on PATH or in the winget install. Optional overrides go in start-server.local.ps1
# (git-ignored), for example:
#   $env:CLIPPER_ALLOWED_HOSTS = 'mypc.example-tailnet.ts.net,100.x.y.z'
#   $env:CLIPPER_FFMPEG_DIR    = 'C:\path\to\ffmpeg\bin'
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:PYTHONUNBUFFERED = '1'
$env:CLIPPER_ALLOW_TAILSCALE_RENDER = '1'

$local = Join-Path $PSScriptRoot 'start-server.local.ps1'
if (Test-Path $local) { . $local }

if (-not $env:CLIPPER_ALLOWED_HOSTS) {
    $ts = 'C:\Program Files\Tailscale\tailscale.exe'
    if (Test-Path $ts) {
        try {
            $self = (& $ts status --json | ConvertFrom-Json).Self
            $env:CLIPPER_ALLOWED_HOSTS = ((@($self.DNSName.TrimEnd('.')) + $self.TailscaleIPs) | Where-Object { $_ }) -join ','
        } catch { Write-Warning "Could not read Tailscale status: $_" }
    }
}

if ($env:CLIPPER_FFMPEG_DIR) {
    $env:Path = "$env:CLIPPER_FFMPEG_DIR;$env:Path"
} elseif (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    $ff = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe" -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($ff) { $env:Path = "$($ff.DirectoryName);$env:Path" }
}

# uvicorn logs to stderr; with 'Stop', PowerShell 5.1 would turn those lines into terminating errors when redirected.
$ErrorActionPreference = 'Continue'
.\.venv\Scripts\clipper.exe serve --lan --port 8765
