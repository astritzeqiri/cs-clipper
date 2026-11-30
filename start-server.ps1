# Start clipper on this PC for the LAN and your Tailscale devices (https://mypc.example-tailnet.ts.net via `tailscale serve`).
# Renders (they launch CS2 here) may be started from this PC and from your Tailscale devices, not from plain LAN clients.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:Path = "C:\Users\astri\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build\bin;$env:Path"
$env:PYTHONUNBUFFERED = '1'
$env:CLIPPER_ALLOWED_HOSTS = 'mypc.example-tailnet.ts.net,100.x.y.z'
$env:CLIPPER_ALLOW_TAILSCALE_RENDER = '1'
.\.venv\Scripts\clipper.exe serve --lan --port 8765
