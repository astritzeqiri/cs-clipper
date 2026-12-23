# Prompt: CS2 highlight recorder for Windows (paste into Claude Code on the Windows PC)

Copy these to the Windows PC first, all into one folder (for example `C:\clipper-recorder\inbox\`):

- this file
- `sample.highlights.json` (exported on the Mac with `clipper export`)
- the matching demo: `1-00000000-0000-4000-8000-000000000001-1-1.dem`

Then open Claude Code in `C:\clipper-recorder\` and paste everything below the line.

---

## Goal

Build **clipper-recorder**: a small Windows tool that takes a *render job* (a JSON file listing CS2 demo
highlights with exact ticks and a point-of-view player) and produces **one MP4 per highlight**, recorded in-game
from that player's first-person view. The finished videos go back to my Mac, where another app (clipper) shows
them in a gallery. That app already finds the highlights. This machine only does the rendering.

Example inputs are in `.\inbox\`: a render job `sample.highlights.json` and its demo
`1-00000000-0000-4000-8000-000000000001-1-1.dem` (de_mirage, 64 tick).

## Render job format (version 1). Treat this as a contract, don't change it

```json
{
  "version": 1,
  "demo": { "filename": "1-…-1-1.dem", "faceit_match_id": "1-…", "map": "de_mirage",
            "tickrate": 64, "size": 289431886, "rounds": 24, "round1_live_tick": 4891 },
  "players": [ { "steamid": "76561198000000001", "name": "player1", "team": "A", "team_name": "team_nova" } ],
  "highlights": [
    {
      "id": 9,
      "pov_steamid": "76561198000000001",
      "pov_name": "player1",
      "type": "clutch", "label": "1v1", "round": 9, "score": 5.0,
      "description": "1v1 clutch, 2 kills with AK-47 (1 HS)",
      "output_name": "player1_mirage_r9_1v1.mp4",
      "segments": [
        { "start_tick": 66390, "end_tick": 66710, "start_s": 1037.34, "end_s": 1042.34 },
        { "start_tick": 68698, "end_tick": 69448, "start_s": 1073.41, "end_s": 1085.12 }
      ]
    }
  ]
}
```

- Ticks are demo ticks; seconds = tick / tickrate.
- A highlight with several `segments` becomes **one** video: render each segment, then join them in order.
- `pov_steamid` is the player to spectate in first person. Prefer it over `pov_name`, because names can repeat or contain odd characters.

## Output contract

For each job, write into `.\output\<demo filename without .dem>\`:

- `<output_name>` for each highlight: MP4, H.264 + AAC, 1920×1080 (or the native resolution), 60 fps
- `manifest.json`: `{ "version": 1, "demo": <same demo object>, "clips": [ { "id", "output_name", "duration_s", "segments_rendered", "status": "ok" | "failed", "error": null | "…" } ] }`

A failed highlight must not stop the batch: record the error in the manifest and continue.

## How to render: research first, then pick

1. **Check what's installed.** Look for Steam and the CS2 install path (read Steam's `libraryfolders.vdf`; CS2
   lives under `steamapps\common\Counter-Strike Global Offensive`), CS Demo Manager, HLAE, OBS Studio, FFmpeg,
   Python/uv. Report what you find before installing anything.
2. **Preferred engine: CS Demo Manager (CSDM)**, <https://cs-demo-manager.com>, source at
   <https://github.com/akiver/cs-demo-manager>. Read its current docs and source to find out whether it can be
   driven **non-interactively**: a CLI command, an import format for "sequences" (start tick, end tick, POV
   player), or its local database/config. If yes, generate CSDM sequences from the render job, one sequence per
   segment with the POV player set by SteamID, and let CSDM (HLAE + FFmpeg) render them. That gives frame-perfect
   output without screen capture. Verify against the actual docs/source. Don't guess commands or file formats.
3. **Fallback engine: CS2 + OBS automation**, if CSDM can't be scripted:
   - Launch CS2 with `-insecure` (playback only, so VAC is never involved) and a remote console, e.g.
     `-netconport <port>`. **Verify** that CS2 still supports netcon and find the exact current flags.
   - Send console commands over that connection: `playdemo <path>`, then for each segment seek a little *before*
     `start_tick` (a pre-roll of about 2s so the camera settles), spectate the POV player in first person, set
     `demo_timescale 1`, and start recording when the demo reaches `start_tick`. **Verify** every CS2 command
     name and its arguments (CS:GO-era commands differ). Spectating by SteamID / account ID is preferable to
     spectating by name.
   - Control recording with **OBS WebSocket v5** (built into OBS 28+): start and stop recording per segment, or
     record continuously and cut with FFmpeg using timestamps. A dedicated OBS scene with a Game Capture of CS2,
     1080p60, x264/NVENC, is fine.
   - Hide clutter: keep the kill feed, hide the demo UI and other HUD noise where possible (verify the cvars).
4. **Join segments** with FFmpeg into `output_name`. Re-encode if segments came from different sessions.

## Build it as

- A Python project (uv) named `clipper-recorder` with a CLI:
  - `recorder doctor`: checks everything (CS2 path, demo found, engine available, OBS WebSocket reachable if used, FFmpeg) and explains how to fix each problem.
  - `recorder render <job.json> [--only <id,…>] [--engine csdm|obs] [--dry-run]`: `--dry-run` prints the plan (segments, ticks, timings) without launching the game.
  - `recorder watch <folder>`: renders every new `*.highlights.json` dropped into the folder (optional; do it last).
- Settings in a `config.toml`: CS2 path, demos folder, output folder, OBS WebSocket host/port/password (password
  from an env var or `.env`, never committed), pre-roll seconds, resolution, fps.
- Copy or reference the demo from the job's `demo.filename` (look in the job's folder, then the configured
  demos folder). Never modify files inside the CS2 install other than copying a demo where the game can load it.
- A README with setup steps and the exact OBS settings to use.

## Safety rules

- **Ask me before installing** anything (winget, Steam workshop, mods) and before changing OBS or CS2 settings.
- HLAE and any injection only ever with `-insecure`. **Never** start a CS2 session with these tools that could
  connect to official or VAC-secured servers.
- Don't log in to Steam or FACEIT for me, and don't touch my credentials.
- Don't record anything except the demo being played back.

## Definition of done

1. `recorder doctor` passes on this PC.
2. `recorder render .\inbox\sample.highlights.json --only 9` produces `player1_mirage_r9_1v1.mp4`:
   player1's first-person view of round 9, both segments joined, about 17 seconds long. Check the duration with
   ffprobe, and grab a frame from each segment to confirm it shows player1's POV and the right moment (the kill
   feed should show player1's kills).
3. The whole sample job (8 highlights) renders unattended, with a correct `manifest.json`.
4. Tell me exactly how to copy `.\output\…` back to the Mac (I'll put the files into clipper's clips folder), and
   list anything you could not verify.
