# CS2 clipper – recorder

Renders clips from local CS2 demos (`.dem`, e.g. FACEIT) **offline, frame by frame**, using
[HLAE](https://www.advancedfx.org/) (AfxHookSource2) and ffmpeg. No OBS, no screen capture: HLAE
renders every frame at the configured FPS regardless of how fast your PC is.

```
demo parser ──kill ticks──▶ clip_service.jobs_from_kills ──ClipJob──▶ ClipService (queue)
                                                                         │
                     local mode: in-process thread   │   remote mode: worker.py pulls over HTTP
                                                                         │
                                                         recorder.record(job, progress) -> Path
                                                                         │
                                       HLAE ──launches──▶ cs2.exe -insecure +sv_lan 1 ──▶ clip.mp4
```

Two ways to run it:

- **Local mode:** the API process renders on the same PC.
- **Remote (pull) mode:** the backend only holds the queue. One or more render machines run
  `worker.py`, which polls for jobs, downloads the demo, renders, and uploads the mp4.
  See [Pull mode](#pull-mode-render-workers).

---

## Safety rules (VAC) – enforced in code

These are not configurable:

- CS2 is **only ever started by HLAE** with `-insecure +sv_lan 1`. The launch command is checked
  before starting, and after launch the **real cs2.exe command line is read back from Windows**. If the
  flags are missing, CS2 is killed and the clip fails.
- Refuses to start if `cs2.exe` is **already running**, so it never injects into a running game.
- Refuses to start if any **FACEIT process** (`faceit*`) or the **FACEITService** service is running.
  The check repeats every second while CS2 is open. If FACEIT starts mid-clip, CS2 is killed.
  - The FACEIT AC **boot-time kernel driver** (service `FACEIT`, `FACEIT_AC.sys`) is *allowed*. It
    loads on every boot. It is reported as information in preflight.
- **Local `.dem` playback only.** Demo paths must be absolute, existing `.dem` files.
- Console commands from config that could connect, host or load anything (`connect`, `retry`, `map`,
  `changelevel`, `sv_lan`, `mm_*`, `playcast` and similar) are rejected.
- HLAE comes only from the official release (advancedfx.org → github.com/advancedfx/advancedfx).

Before recording: **close CS2 and fully quit the FACEIT client.**

---

## Setup (already done on this PC)

| Component | Location | Notes |
|---|---|---|
| HLAE 2.193.2 | `C:\HLAE` | Official zip, extracted (not installed). Hook: `C:\HLAE\x64\AfxHookSource2.dll` |
| HLAE's ffmpeg | `C:\HLAE\ffmpeg\ffmpeg.ini` | Points HLAE at the winget ffmpeg (method B in `C:\HLAE\ffmpeg\readme.advancedfx.txt`) |
| ffmpeg / ffprobe 9.1 | winget `Gyan.FFmpeg` | Used by HLAE to encode, and by us to mux audio and verify output |
| Python 3.12 | `%LOCALAPPDATA%\Programs\Python\Python312` | winget `Python.Python.3.12` |
| API deps | `.venv\` | `pip install -r requirements.txt` (fastapi, uvicorn, httpx) |

When HLAE updates (CS2 updates often break the hook), download the new zip from the official release
page, replace `C:\HLAE`, and keep `ffmpeg\ffmpeg.ini`.

---

## Files

| File | What it is |
|---|---|
| `recorder.py` | The recorder: `ClipJob`, `RecorderConfig`, `HlaeRecorder`, `record(job) -> Path`, preflight, CLI |
| `clip_service.py` | Job queue (`ClipService`: local thread or pull leases), `jobs_from_kills()`, `FakeRecorder` (no CS2) |
| `api.py` | FastAPI endpoints over `ClipService` (client + worker endpoints) |
| `worker.py` | Pull-based render worker for render machines (stdlib only) |
| `highlights.py` | Demo → a player's kills → clip jobs file (uses `demoparser2`) |
| `example_worker.json` | Worker config template |
| `test_worker.py` | End-to-end pull-mode test (backend + `worker.py --fake`, never launches CS2) |
| `config.json` | Default config, expects ffmpeg on PATH |
| `example_config.json` / `example_jobs.json` | Templates; put your own demo path in the jobs file before a real run |
| `test_api.py` | Smoke test of service + API using `FakeRecorder` (never launches CS2) |

---

## Usage

### CLI

```powershell
# Preflight + print the HLAE command and every generated cfg/script. Launches nothing, writes nothing.
python recorder.py --config config.json --jobs example_jobs.json --dry-run

# Real run: ONE CS2 launch per demo records all of its clips (batch mode, default)
python recorder.py --config config.json --jobs example_jobs.json

# Old behaviour: one CS2 launch per clip
python recorder.py --config config.json --jobs example_jobs.json --one-by-one
```

Output: `<output_dir>\<job_id>\clip.mp4` (default `C:\Clips\<job_id>\clip.mp4`).

**Batch mode** (`BatchRecorder.record_batch(jobs)`): clips of one demo are sorted by tick; CS2 starts once,
seeks to the first clip, records it, then `demo_gototick`s forward to the next (or simply plays on if it is
less than ~2 s ahead), and quits after the last. Each `mirv_streams record start/end` becomes its own take
folder (`take0000`, `take0001`, …), which is muxed into that clip's `clip.mp4`. The spectate script switches
target per clip by demo tick, so clips of different players can share a launch. Clips that overlap in time
go into an extra launch (playback only moves forward). The demo UI is hidden once (`demoui` is a toggle) and
stays hidden across seeks. If the session fails part-way, clips already recorded are still saved.
Measured on this PC: 3 clips in 76 s in one launch vs ~123 s one-by-one; 3 highlights / 4 segments through
the web app in ~100 s vs ~170 s. Each extra clip costs ~15–25 s instead of ~40 s.

### Highlights for one player (demo → jobs)

```powershell
# Needs the .venv (demoparser2). Lists the player's kills (warmup excluded), groups multi-kills,
# writes jobs_<name>.json with ids like player1_r16_3k_t118533.
.\.venv\Scripts\python.exe highlights.py <demo.dem> <name or SteamID64> [--min-kills 2] [--pad-before 3] [--pad-after 2] [--merge-gap 5]
python recorder.py --config config.json --jobs jobs_<name>.json
```

The CLI renders the whole batch. A failed clip is reported and skipped. A safety failure (CS2 or
FACEIT starting) stops the batch. A summary is printed at the end.

### From Python

```python
from recorder import configure, record, HlaeRecorder, RecorderConfig, ClipJob

configure(HlaeRecorder(RecorderConfig.load("config.json")))   # swap the backend here
path = record(ClipJob(demo_path=r"C:\demos\match.dem", start_tick=12000, end_tick=12640,
                      steamid="76561198000000001"),
              progress=lambda p: print(p.phase, p.percent, p.message))
```

Any object with `.record(job, progress) -> Path` can replace `HlaeRecorder`. This is the seam for
swapping the recording backend later.

### HTTP API

```powershell
.\.venv\Scripts\python.exe -m uvicorn api:app --host 127.0.0.1 --port 8765
```

`RECORDER_MODE` selects the mode:

- **`local`** (default) renders in-process. **Bind to 127.0.0.1 only**, because the API can launch CS2.
- **`fake`** uses `FakeRecorder`, which writes a test-pattern mp4 and never touches CS2. Use it for
  frontend development. `RECORDER_FAKE=1` still works.
- **`remote`** is the pull queue for render workers. See below.

`RECORDER_CONFIG` overrides the config path.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/recorder/preflight` | Safety and install checks (no launch) |
| POST | `/api/clips/from-kills` | Queue clips from demo-parser kill ticks |
| POST | `/api/clips` | Queue explicit jobs `{"jobs": [ClipJob, ...]}` |
| GET | `/api/clips?batch_id=` | List clips |
| GET | `/api/clips/{id}` | State and progress of one clip |
| GET | `/api/clips/{id}/events` | **Server-Sent Events** progress stream (ends at done/error/cancelled) |
| GET | `/api/clips/{id}/file` | Finished mp4 |
| DELETE | `/api/clips/{id}` | Cancel a *queued* clip |

`from-kills` body:

```json
{
  "demo_path": "C:\\demos\\match.dem",
  "steamid": "76561198000000001",
  "kill_ticks": [12010, 12150, 15800],
  "pad_before_s": 3, "pad_after_s": 2, "merge_gap_s": 5, "max_clip_s": 60
}
```

Kills within `merge_gap_s` of each other become one clip, capped at `max_clip_s`. Each clip is padded
by `pad_before_s` / `pad_after_s`. Demo ticks are 64/s.

Clip state (in `GET /api/clips/{id}` and each SSE `data:` event):

```json
{"clip_id": "...", "batch_id": "...", "status": "running", "phase": "recording",
 "percent": 55.0, "message": "tick 12320/12640", "output_path": null, "error": null, "version": 14, ...}
```

`status`: `queued | running | done | error | cancelled`.
`phase`: `preflight → launching → loading → recording → finalizing → done` (or `error`).

React: `new EventSource("http://127.0.0.1:8765/api/clips/<id>/events")`, then
`onmessage = e => JSON.parse(e.data)`. CORS allows any `localhost` / `127.0.0.1` origin.

---

## Pull mode (render workers)

The backend never launches CS2 in this mode. A render machine (a spare PC, a cloud GPU Windows VM,
or this PC) runs `worker.py`, which **pulls** jobs, so the render machine needs no inbound ports.

```
backend (RECORDER_MODE=remote)                      render machine (worker.py)
──────────────────────────────                      ──────────────────────────
queue: queued clips      ◀── POST /api/worker/claim ─── 1. local preflight OK? else wait, don't claim
                         ─── job + demo info ──────▶
demo file                ◀── GET  .../demo ────────── 2. download demo (cached by name+size)
                                                      3. HlaeRecorder.record(job) - all VAC checks
state/progress (SSE)     ◀── POST .../progress ────── 4. progress + heartbeat every 15 s (renews lease)
storage/<id>/clip.mp4    ◀── PUT  .../file ────────── 5. upload mp4 -> clip "done"; delete local copy
requeue (≤ max_attempts) ◀── POST .../fail ───────── on error
```

**Backend:**

```powershell
$env:RECORDER_MODE = "remote"
$env:RECORDER_WORKER_TOKEN = "<long random secret, >= 24 chars>"
$env:RECORDER_STORAGE = "C:\ClipStorage"          # where uploaded clips are stored
.\.venv\Scripts\python.exe -m uvicorn api:app --host 127.0.0.1 --port 8765
```

**Render machine:** it needs Python, HLAE, ffmpeg and CS2 only. `worker.py` uses just the standard
library, so there are no pip installs. Copy these files to it:

- `recorder.py`, `clip_service.py`, `worker.py`
- `config.json`, adjusted for that machine's paths
- `worker.json`, made from `example_worker.json` with `backend_url` set

```powershell
$env:RECORDER_WORKER_TOKEN = "<same secret>"
python worker.py --config worker.json             # runs forever
python worker.py --config worker.json --once      # one job, then exit
python worker.py --config worker.json --fake      # FakeRecorder, never launches CS2
```

**Behaviour:**

- **Local safety gate:** before every claim the worker runs the full preflight. While CS2 is
  already running, FACEIT is running or HLAE is missing, it **doesn't claim anything** and checks
  again every `blocked_retry_s`. On a gaming PC, rendering simply pauses while you play.
- **Leases:** a claim holds a lease (`RECORDER_LEASE_S`, default 120 s), renewed by every
  progress post or heartbeat. If a worker goes silent (crash, network loss, PC off), the clip
  returns to the queue. After `RECORDER_MAX_ATTEMPTS` (default 3) failed attempts it is marked
  `error`.
- **Stale workers:** a worker that lost its lease gets **409** on every call and drops the job, so
  results can't be uploaded twice.
- **Several workers:** each claim goes to exactly one worker (FIFO), so you can run several workers
  against one backend.
- **Demo cache:** demos are cached in `cache_dir`, and the newest `demo_cache_keep` are kept. Clips
  from the same match reuse the download. Only the file name from the server is used, never a path.
- **Upload checks:** the backend accepts uploads only from the lease holder, requires an mp4
  (`ftyp` header), and caps uploads at 4 GB.

**Worker config (`worker.json`):** `backend_url`, `worker_id` (default: hostname),
`recorder_config`, `cache_dir`, `demo_cache_keep`, `poll_interval_s` (10), `blocked_retry_s` (30),
`heartbeat_s` (15), `http_timeout_s` (60), `keep_local_clips` (false). Put the token in the
`RECORDER_WORKER_TOKEN` environment variable rather than in the file.

**Network security:**

- The worker endpoints require the Bearer token. The client endpoints (`/api/clips…`) have **no
  auth yet**.
- Don't expose the backend to the internet. Put the backend and workers on a private network
  (e.g. Tailscale), bind uvicorn to that private interface, and use HTTPS if it ever leaves a trusted
  network.
- On a remote render machine, use a separate Steam account. One account can't run CS2 on two
  machines at once, and this keeps the HLAE/`-insecure` machine apart from your main account.

**Tested** (`test_worker.py`, fake recorder, no CS2):

- worker auth (401);
- two clips claimed, rendered, uploaded and downloadable as valid mp4s;
- the demo downloaded once and reused from the cache;
- the worker exits cleanly when the queue is empty;
- fail → requeue, and a stale worker gets 409;
- lease expiry → requeue → final error after max attempts.

The worker ran on plain Python with no pip packages. **Not yet tested:** a real HLAE render through
`worker.py`, and a worker on a second machine.

---

## Job format (`ClipJob`)

| Field | Meaning |
|---|---|
| `demo_path` | Absolute path to a local `.dem` file |
| `start_tick`, `end_tick` | Demo ticks (the numbers shown in CS2's demo UI and used by `demo_gototick`) |
| `pad_before_ticks`, `pad_after_ticks` | Added around the range. Recording runs `start−pad … end+pad` |
| `steamid` | SteamID64 of the player to follow |
| `player_name` | In-game name (used when `spectate_by` is `name`) |
| `player_slot` | Controller entity index 1–64 (as listed by HLAE's `mirv_script_spec_lock list`) |
| `spectate_by` | `auto` (steamid → slot → name), `steamid`, `name`, `slot`, or `none` |
| `job_id` | Optional. Used as the output folder name. Random if omitted |

### How spectating works

CS2 has no reliable "spectate by SteamID" console command, and `spec_player_by_accountid` is
documented only for CS:GO. Instead the recorder generates a small HLAE script (`clipper_spec.js`,
loaded with `mirv_script_load`). On every frame the script:

1. finds the player controller whose `getSteamId()` (or name, or index) matches;
2. if the camera isn't on them in first person, runs `spec_player <index>` (the same mechanism as
   HLAE's shipped `mirv_script_spec_lock.js`);
3. logs `CLIPPER_SPEC_TARGET <idx> <name>` / `CLIPPER_SPEC_NOTFOUND` and `CLIPPER_TICK <tick>`
   (progress) to the console.

The script only ever executes `spec_player <n>`.

---

## What happens during one clip

1. **Preflight:** safety checks (above), files exist, demo valid, tick range valid.
2. **Generate files:** writes to `<CS2>\game\csgo\cfg\`:
   - `clipper_job.cfg`: setup and schedule;
   - `clipper_seek.cfg`, `clipper_hide_ui.cfg`, `clipper_rec_start.cfg`, `clipper_rec_end.cfg`.

   Also writes `<output>\<job_id>\clipper_spec.js`. All cfg files are deleted afterwards.
3. **Launch:**
   ```
   HLAE.exe -customLoader -noGui -autoStart -hookDllPath C:\HLAE\x64\AfxHookSource2.dll
            -programPath <cs2.exe>
            -cmdLine "-steam -insecure +sv_lan 1 -console -condebug -novid -sw -w 1920 -h 1080 +exec clipper_job"
   ```
4. **Verify:** waits for `cs2.exe`, reads its real command line, and kills it if `-insecure +sv_lan 1`
   is missing.
5. **`clipper_job.cfg`:**
   ```
   mirv_cmd clear / mirv_cmd enabled 1
   mirv_streams record name "<output>\<job_id>\raw"
   mirv_streams record fps 60
   mirv_streams record startMovieWav 1                 # audio -> audio.wav
   mirv_streams add normal clip
   mirv_streams edit clip settings afxFfmpegYuv420p    # HLAE built-in H.264 preset
   cl_draw_only_deathnotices 1                         # HUD: killfeed only
   mirv_script_load "<output>\<job_id>\clipper_spec.js"
   mirv_cmd addAtTick 32          "exec clipper_seek"       # demo_gototick <start-192>; demo_resume
   mirv_cmd addAtTick <start-64>  "exec clipper_hide_ui"    # demoui; hide trueview_row
   mirv_cmd addAtTick <start>     "exec clipper_rec_start"  # mirv_streams record start
   mirv_cmd addAtTick <end>       "exec clipper_rec_end"    # mirv_streams record end
   mirv_cmd addAtTick <end+64>    "quit"
   playdemo "<demo>"
   ```
6. **Monitor:** tails `csgo\console.log` (from `-condebug`) for progress. Detects a stalled recording
   (video file stops growing), a missing first frame, and the overall timeout.
7. **Finish:** CS2 quits itself. If it doesn't within `exit_timeout_s` it is force-closed, and it is
   also killed on any error. The recorder waits for HLAE's ffmpeg to finish writing, muxes
   `video.mp4` + `audio.wav` → `clip.mp4` (AAC 192k, faststart), checks the duration with ffprobe,
   and deletes the raw take (unless `keep_raw`).

A 10 s clip takes about 35 s from launch to finished file on this PC.

---

## Config (`config.json`)

| Key | Default | Meaning |
|---|---|---|
| `hlae_exe`, `cs2_exe`, `output_dir` | – | Paths |
| `width`, `height`, `fps` | 1920, 1080, 60 | Render size and frame rate (`-sw -w -h`, `mirv_streams record fps`) |
| `ffmpeg_preset` | `afxFfmpegYuv420p` | HLAE built-in preset (also: `afxFfmpeg`, `afxFfmpegLosslessFast`, ProRes variants, …) |
| `ffmpeg_custom_options` | `""` | If set, registered as `mirv_streams settings add ffmpeg clipperFfmpeg "<opts>"` (use `{QUOTE}`, `{AFX_STREAM_PATH}`) |
| `record_audio` | true | `mirv_streams record startMovieWav` |
| `ffmpeg_exe`, `ffprobe_exe` | winget paths | Used for muxing and verification |
| `preroll_ticks` | 192 | Seek this far before the clip so spectating settles (3 s) |
| `bootstrap_tick` | 32 | Tick at which the seek is triggered |
| `quit_delay_ticks` | 64 | `quit` this long after recording ends |
| `hide_demo_ui` | true | Run `hide_ui_commands` `hide_ui_lead_ticks` before recording |
| `hide_ui_commands` | `demoui`, `mirv_panorama panelStyle panelId=trueview_row opacity=0` | See limitations |
| `extra_commands` | `cl_draw_only_deathnotices 1` | Extra console commands (safety-filtered) |
| `extra_launch_args` | `[]` | Extra CS2 args, e.g. `-fullscreen` |
| `*_timeout_s` | 90 / 300 / 90 / 1800 / 60 | process start / first frame / stall / whole clip / exit |
| `keep_raw` | false | Keep HLAE's raw take folder |

Keys starting with `_` are ignored (comments). Files may have a UTF-8 BOM.

---

## Verified vs. assumed

**Verified on this PC (real runs, 2026-11-29, HLAE 2.193.2):**
- HLAE CLI flags (also present as strings in `HLAE.exe`), the custom-loader launch, and that the live
  cs2.exe command line contains `-insecure +sv_lan 1`.
- `mirv_cmd addAtTick` uses **the same ticks as the demo UI and `demo_gototick`**. Frames 30/300/570
  showed ticks 12032/12320/12608.
- `mirv_streams` → `raw\take0000\clip\video.mp4` + `audio.wav`. The final mp4 is 1920×1080, 60 fps,
  600 frames per 10 s, AAC audio, and decodes without errors.
- SteamID spectating: `getSteamId()` matched, and the camera stayed first-person on the player.
- Hiding the UI: the playback bar and TrueView text are gone and the killfeed is kept.
- Per-tick progress via `mirv.message`, and CS2 closing itself via the scheduled `quit`.
- `echo` output does **not** reach `console.log`. Use `mirv.message` or the `execing <cfg>` lines.

**From docs / HLAE files, not separately tested:** the custom ffmpeg preset path, `spectate_by`
`name`/`slot`, the stall/timeout paths, mid-clip FACEIT detection, and running several clips in one batch.

---

## Known limitations

- **`demoui` is a toggle.** It works because the demo panel opens automatically on `playdemo`. If a CS2
  update changes that, the bar will appear in clips. Check a frame after CS2 updates.
- A faint **build/date line** remains in the bottom-left corner. Hiding it needs its panel ID, for use
  with `mirv_panorama panelStyle panelId=<id> opacity=0`.
- The player name reads as `null` for the first frames after load. This is cosmetic only.
- One clip at a time. Each clip relaunches CS2 (about 20 s overhead). Batching several clips per
  launch is a possible optimisation.
- A running clip can't be cancelled through the API. Only queued clips can.
- Clip state and the queue are **in memory** and lost when the backend restarts (files on disk
  remain). In pull mode that includes queued jobs. A SQLite-backed queue is the natural next step.
- If a worker loses its lease mid-render, the render still finishes locally and is then discarded.
  The recorder has no mid-clip abort.
- The seek is triggered at demo tick 32. Clips that start within the first ~5 s of a demo skip the seek
  and play from the beginning.

## Troubleshooting

- **Preflight FAIL "FACEIT"** – quit the FACEIT client fully. FACEITService must be stopped (it's on
  manual start).
- **No video / `AFXERROR: Failed writing image`** – HLAE can't find ffmpeg. Check `C:\HLAE\ffmpeg\ffmpeg.ini`.
- **cs2 doesn't start / HLAE error** – usually a CS2 update broke the hook. Update HLAE.
- **Wrong player** – check `CLIPPER_SPEC_*` lines in
  `<CS2>\game\csgo\console.log`. Try `spectate_by: "slot"` with the index from `mirv_script_spec_lock list`.
- **Worker says "not claiming jobs: …"** – that's the local preflight. Fix the reason it prints
  (usually CS2 or FACEIT running) and it resumes by itself.
- **Worker gets 401** – the token differs from the backend's `RECORDER_WORKER_TOKEN`.
- **Tests:** `.venv\Scripts\python.exe test_api.py` and `.venv\Scripts\python.exe test_worker.py`
  (fake backend, never launch CS2).
