# clipper

Find the highlights in your FACEIT Counter-Strike 2 demos (aces, clutches, multi-kills, entry frags, AWP and
no-scope kills, wallbangs, smoke kills, headshot streaks) for **any players you choose**, then cut them out of
your match recording as video clips.

- **Python core** (`clipper/`) shared by a **CLI** and a **FastAPI** server, with no duplicated logic
- **React + Vite + Tailwind** dashboard: demos, a player picker per match, highlights, clip cutting, clip gallery
- Each demo is parsed **once** and cached in SQLite; switching players or changing weights never re-parses

> **A demo is not a video.** A `.dem` file is a recording of game *data* (positions, shots, kills), which CS2
> re-renders when you watch it. clipper reads that data to find *when* highlights happen, then cuts the matching
> moments out of a **video recording** of the match (for example OBS). No footage yet? `clipper placeholder`
> renders a stand-in video (match clock, score and kill feed) from the demo, so the whole flow works today.

---

## Setup

Requirements: macOS/Linux/Windows, [uv](https://docs.astral.sh/uv/), Node 20+, ffmpeg.

```bash
# 1. ffmpeg (cuts the clips)
brew install ffmpeg            # macOS
sudo apt install ffmpeg        # Debian/Ubuntu
# Windows: https://ffmpeg.org/download.html, then add ffmpeg/bin to PATH

# 2. dependencies (Python 3.12 is managed by uv)
make install                   # = uv sync && cd web && npm install

# 3. config
cp .env.example .env                  # secrets (optional, FACEIT only)
cp config.example.toml config.toml    # or set everything in the Settings page
```

On Apple Silicon, clipper uses uv's own native Python (`python-preference = "only-managed"`). An Intel Homebrew
Python under Rosetta parses demos about 40x slower.

### Settings

| Setting | Where | Notes |
|---|---|---|
| `demos_dir` | config.toml / Settings | Absolute path. Searched recursively for `.dem`, `.dem.zst`, `.dem.gz` |
| `recordings_dir` | config.toml / Settings | Your OBS recordings (and generated placeholders) |
| `output_dir` | config.toml / Settings | Where clips are written |
| `my_steam_id` | config.toml / Settings | Your SteamID64: you're marked "you" and preselected |
| `faceit_username` | config.toml / Settings | For FACEIT sync |
| `pad_before`, `pad_after`, `merge_gap` | config.toml / Settings | Seconds around each kill; kill windows closer than `merge_gap` are joined |
| `[weights]` | config.toml / Settings | Highlight scoring, identical for every player |
| `FACEIT_API_KEY` | `.env` / Settings | Server-side Data API key |
| `FACEIT_DOWNLOAD_TOKEN` | `.env` / Settings | Optional, Downloads API token (see below) |

The browser can't read files by path, so you type **absolute paths** and the local server reads them. The
server only touches files inside these three folders, binds to `127.0.0.1` only, and rejects requests whose
`Host` isn't `localhost`/`127.0.0.1`.

---

## Getting a FACEIT API key

1. Sign in at <https://developers.faceit.com> and open **App Studio**.
2. Create an app, then go to **API Keys → Create → Server side**.
3. Put it in `.env` as `FACEIT_API_KEY=…` or paste it into Settings. It is stored in `.env` only.

That key lets clipper **list your matches** (map, score, result, date, match room link).

**Downloading demos automatically** needs more. A match's `demo_url` is a resource URL that has to be exchanged
for a signed link through FACEIT's **Downloads API**. That requires a separate access token with the Downloads
API scope, granted after you apply at <https://fce.gg/downloads-api-application> (FACEIT says to expect up to
about 30 days). Until then, open the match room on faceit.com, click **Watch demo**, and save the `.dem.zst` into
your demos folder. clipper recognises FACEIT filenames (`<match_id>-1-1.dem.zst`) and marks the match as "on disk".

FACEIT doesn't publish how long demos are kept; in practice it's a few weeks. Expired demos are marked
`expired` and skipped, not treated as errors. Rate limits (`429`) are retried with backoff.

---

## Using it

### Web app

```bash
make dev        # FastAPI on :8765 (auto-reload) + Vite on :5173; open http://127.0.0.1:5173
make serve      # production: builds the UI, then one server on http://127.0.0.1:8765
```

1. **Settings:** set the three folders (a green tick means OK) and your SteamID64.
2. **Demos:** press *Rescan folder*, tick demos, press *Analyze selected*. The table shows map, score, top fraggers and status.
3. **Match page:** two team columns of player cards (K/D/A, ADR, HS%, highlight count). Click to select any players
   from either team (*Select all*, *Clear*, *Select my team*). Their highlights appear below, sorted by
   score, filterable by type and groupable by player. Tick the ones you want, pick a recording, set the sync, and
   press *Cut selected clips*.
4. **Clips:** watch, download or delete.
5. **FACEIT:** refresh your recent matches; download new demos if you have a Downloads API token, or press
   **Upload demo** on a match to send its `.dem` / `.dem.zst` from any device. It's saved on the PC as
   `<match_id>-1-1.dem`, analyzed automatically, and the row then links to *Highlights & render* and that
   match's clips. The header's **Upload demo** adds a match from the file name (or a pasted match room link),
   so it also works without an API key. API: `POST /api/faceit/demos/upload?match=<id or URL>&filename=…`
   (raw file as the body; `replace=true` overwrites).

### CLI

```bash
uv run clipper config set demos_dir /Users/me/cs/demos
uv run clipper config show
uv run clipper scan                                   # find + decompress + index demos
uv run clipper players 1                              # roster table (id, filename or absolute path)
uv run clipper analyze 1                              # pick players interactively from the roster
uv run clipper analyze 1 -p astr1t -p 76561198011059593
uv run clipper analyze 1 --all
uv run clipper placeholder 1                          # stand-in recording for demo 1 (offset 0)
uv run clipper cut 1 -r /Users/me/Videos/match.mp4 --round1-at 1:46.4 --top 5
uv run clipper cut 1 -r /Users/me/Videos/match.mp4 --offset 29.98 -p astr1t -p chickenguyz
uv run clipper cut 1 -r … --ids 9,10,19 --dry-run
uv run clipper matches --limit 20                     # FACEIT match history
uv run clipper download --limit 20                    # needs FACEIT_DOWNLOAD_TOKEN
uv run clipper serve
```

### Rendering in CS2 (HLAE), no OBS recording needed

On the Windows PC with CS2, the match page's **Make clips → Render in CS2** records each selected highlight
straight from the demo in first person, using the HLAE recorder in this repo's `recorder/` folder (see `recorder/README.md`; override with
`CLIPPER_RECORDER_DIR`; its config is `<recorder>/config.json` or `CLIPPER_RECORDER_CONFIG`). One CS2 launch per
highlight segment, one at a time; multi-part highlights are joined. All of the recorder's safety rules apply
(HLAE + `-insecure +sv_lan 1`, local demo only, refuses while FACEIT or CS2 is running).

- `GET /api/render/status`: recorder checks (never launches the game)
- `POST /api/clips/render` `{demo_id, highlight_ids}`: returns a job; poll `GET /api/jobs/{id}`

### On your local network

```powershell
.\.venv\Scripts\clipper.exe serve --lan          # http://<this PC's IP>:8765 (prints the addresses)
```

`--lan` binds to all interfaces and adds this PC's hostname/IPs to the Host allow-list (extra names, e.g. a
Tailscale IP: `CLIPPER_ALLOWED_HOSTS=100.x.y.z`). Other devices can browse demos, highlights, upload demos and
watch/download clips. **Starting a render** (it launches CS2 on the PC) is allowed from the PC itself and, with
`CLIPPER_ALLOW_TAILSCALE_RENDER=1`, from your Tailscale devices via `tailscale serve` (identified by the
Tailscale-User-Login header plus a 100.64.0.0/10 client address; plain LAN clients can't fake that).
`CLIPPER_ALLOW_REMOTE_RENDER=1` allows everyone. `GET /api/whoami` shows how the server sees a request.
Plain LAN access needs Windows Firewall to allow inbound TCP 8765; `tailscale serve` doesn't.

`start-server.ps1` starts it with this PC's settings (LAN + Tailscale, Tailscale renders allowed).

---

## Syncing a recording to the demo

Highlights are stored in **demo time** (tick ÷ 64). A recording is aligned with one number:

```
recording time = demo time + offset
```

The easy way is to pause your recording at the moment **round 1's freeze time ends** (players can move), then pass
that timestamp as `--round1-at m:ss` (or *Round 1 time* in the UI). clipper calculates the offset and saves it per
demo. Placeholder recordings always use offset `0`.

Cutting re-encodes with x264 by default (frame-accurate, and joins a highlight's segments into one file). `--fast`
stream-copies instead: it's instant, but cuts snap to the nearest keyframe.

---

## How highlights are found

| Type | Rule |
|---|---|
| 2k / 3k / 4k / ace | Enemy kills by one player in one round (teamkills and suicides don't count) |
| clutch (1vX) | The player's team drops to one alive while X enemies live, and that team **wins** the round. A lost clutch is still a multi-kill |
| opening / entry | First enemy kill of the round |
| AWP, no-scope, wallbang, through smoke | Per-kill flags from the demo, which add to the score |
| headshot streak | 3+ consecutive headshot kills by that player across the match |

Single kills only become highlights when they're special (entry, no-scope, wallbang, smoke, HS streak).
Each highlight stores the player, type, round, start/end tick and seconds, score, description and **segments**:
a padded window around each kill, merged when they're close, so a 2k with kills 50s apart becomes ~10s of video,
not 55s.

Demo handling: knife rounds and warmup are dropped (only rounds after the last match start count), halftime and
overtime side swaps are tracked (team A = started CT), bots are kept as `BOT:<name>`, spectators and casters are
ignored, and players who left are kept by SteamID. K/D/A, damage (ADR) and headshots come from the game's own
end-of-match scoreboard.

---

## Project layout

```
clipper/
  config.py       settings (.env + config.toml), path validation, safe_path()
  db.py           SQLite schema + migrations (data/clipper.db)
  demos.py        scanning, zstd/gzip detection by magic bytes, decompression, demo index
  parse.py        the only demoparser2 code: load_raw() → build_match() (pure, unit-tested)
  analyze.py      highlight detection + scoring, parse-once cache
  clips.py        ffmpeg cutting, sync offset, clip records
  placeholder.py  stand-in recording rendered from demo data
  api.py          FACEIT Data/Downloads API client, match cache
  jobs.py         background jobs with progress
  cli.py          typer CLI
  server.py       FastAPI (serves web/dist in production)
web/              React + Vite + Tailwind; src/api/schema.ts is generated (make types)
recorder/         HLAE CS2 renderer (stdlib Python) used by "Render in CS2"; own README, CLI and worker
tests/            pytest: parsing, highlights (mocked event tables), clips (ffmpeg), API (TestClient), FACEIT (mocked HTTP)
```

```bash
make test       # 41 tests; ffmpeg tests are skipped if ffmpeg isn't installed
make types      # regenerate TypeScript types from the FastAPI OpenAPI schema
```

## Errors you might see

| Message | Fix |
|---|---|
| `ffmpeg was not found on PATH` | Install ffmpeg (see Setup) |
| `FACEIT rejected the API key (HTTP 401)` | Use a **server-side** key from App Studio |
| `Downloading demos needs a FACEIT Downloads API token` | Apply for Downloads API access, or save demos by hand |
| `This demo is no longer available on FACEIT` | The demo expired |
| `Could not read demo header` / `demoparser2 failed` | Corrupt or truncated demo; download it again |
| `Path is outside the configured … folders` | Only paths inside your demos/recordings/output folders are allowed |
| `… is outside the recording … Check the sync offset` | Wrong offset or wrong recording |

## Later (designed for, not built)

- **Automated recording from the demo** on a Windows PC with CS2: generate CS Demo Manager / HLAE jobs per highlight
  (jump to tick, spectate the player, record), then cut or import those files here. CS2 has no macOS client.
- **Montage builder:** order selected clips, add transitions and music, and render one video.

Never committed (see `.gitignore`): `.env`, `config.toml`, demos, recordings, clips, `data/` (SQLite).
