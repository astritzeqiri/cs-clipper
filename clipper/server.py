"""FastAPI web server: a thin HTTP layer over the shared core.

Binds to localhost only (see `serve()`), rejects non-local Host headers (DNS-rebinding
protection), and only touches files inside the folders configured in Settings.
In production it also serves the built React app from web/dist.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import sqlite3
from datetime import datetime, timezone
from collections import Counter
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import analyze as analyze_mod
from . import clips as clips_mod
from . import db
from . import demos as demos_mod
from .config import Settings, Weights, app_home, load_settings, safe_path, save_settings, validate_dir
from .errors import ClipperError, FfmpegMissingError, PathError
from .jobs import Job, JobContext, JobRunner
from .models import Highlight, Player

WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
PATH_FIELDS = {"demos_dir": True, "recordings_dir": False, "output_dir": True}  # field -> needs write

LOCAL_HOSTS = ["127.0.0.1", "localhost", "testserver"]
TAILNET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale's address range


def lan_hosts() -> list[str]:
    """This PC's hostname and IPv4 addresses, for Host-header checks when serving on the LAN."""
    names = {socket.gethostname(), socket.gethostname().lower()}
    try:
        names |= {ai[4][0] for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        pass
    return sorted(names)


def allowed_hosts() -> list[str]:
    """Host headers we answer to. Localhost only, unless CLIPPER_LAN=1 (adds this PC's LAN names/IPs)
    or CLIPPER_ALLOWED_HOSTS lists extra names. Keeps DNS-rebinding protection either way."""
    hosts = list(LOCAL_HOSTS)
    if os.environ.get("CLIPPER_LAN") == "1":
        hosts += lan_hosts()
    hosts += [h.strip() for h in os.environ.get("CLIPPER_ALLOWED_HOSTS", "").split(",") if h.strip()]
    return hosts


app = FastAPI(title="clipper", version="0.2.0", description="Find CS2 demo highlights and cut them into clips.")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts())
jobs = JobRunner()


def is_local_request(request: Request) -> bool:
    """True when the request comes from this PC (loopback). Used to keep game launches local.

    Requests relayed by a local proxy (e.g. `tailscale serve`) also arrive from 127.0.0.1, so
    anything carrying proxy headers counts as remote.
    """
    proxied = ("x-forwarded-for", "forwarded", "x-real-ip", "tailscale-user-login", "tailscale-user-name")
    if any(h in request.headers for h in proxied):
        return False
    host = request.client.host if request.client else ""
    if host == "testclient":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    # loopback, or this PC talking to itself through its own LAN address (http://<LAN IP>:8765 / http://<PC name>:8765)
    return ip.is_loopback or host in own_ips()


def own_ips() -> set[str]:
    """This PC's own IP addresses (a TCP connection can't come from one of these unless it's from this PC)."""
    out: set[str] = set()
    for h in lan_hosts():
        try:
            ipaddress.ip_address(h)
            out.add(h)
        except ValueError:
            pass
    return out


def is_tailscale_request(request: Request) -> bool:
    """Relayed by `tailscale serve` on this PC from one of your tailnet devices.

    tailscaled connects from loopback with X-Forwarded-For = the device's tailnet IP (100.64.0.0/10)
    and Tailscale-User-Login = the signed-in user. uvicorn only honours X-Forwarded-For from loopback,
    so the client address below is the tailnet IP; a LAN client faking the headers keeps its LAN IP.
    """
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip in TAILNET and bool(request.headers.get("tailscale-user-login"))


def render_allowed(request: Request) -> bool:
    """Rendering launches CS2 on this PC. Allowed from this PC itself; from your Tailscale devices when
    CLIPPER_ALLOW_TAILSCALE_RENDER=1; from anywhere on the network only with CLIPPER_ALLOW_REMOTE_RENDER=1."""
    if is_local_request(request) or os.environ.get("CLIPPER_ALLOW_REMOTE_RENDER") == "1":
        return True
    return os.environ.get("CLIPPER_ALLOW_TAILSCALE_RENDER") == "1" and is_tailscale_request(request)


def require_owner(request: Request) -> None:
    """Settings hold folder paths and FACEIT keys, so they follow the same rule as renders: this PC, or
    remote devices you explicitly enabled. Other devices on the network can still browse, upload and watch."""
    if not render_allowed(request):
        raise HTTPException(403, "Settings can only be changed from the PC running clipper"
                                 " (or your Tailscale devices, if enabled).")


@app.middleware("http")
async def block_cross_site_writes(request: Request, call_next):
    """Other websites open in the same browser must not be able to change anything here."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "Cross-site requests are not allowed."}, status_code=403)
    return await call_next(request)


@app.exception_handler(ClipperError)
async def _clipper_error(_: Request, exc: ClipperError) -> JSONResponse:
    status = 404 if isinstance(exc, PathError) and "not found" in str(exc).lower() else 400
    if isinstance(exc, FfmpegMissingError):
        status = 503
    return JSONResponse({"detail": str(exc)}, status_code=status)


# --------------------------------------------------------------------------- schemas


class SettingsOut(BaseModel):
    demos_dir: str
    recordings_dir: str
    output_dir: str
    faceit_username: str
    my_steam_id: str
    pad_before: float
    pad_after: float
    merge_gap: float
    tickrate: int
    weights: dict[str, float]
    has_api_key: bool
    has_download_token: bool
    path_errors: dict[str, str | None] = Field(description="Validation result per path field; null = OK")


class SettingsIn(BaseModel):
    """Partial update: omitted (null) fields keep their value. Secrets: '' clears, null keeps."""

    demos_dir: str | None = None
    recordings_dir: str | None = None
    output_dir: str | None = None
    faceit_username: str | None = None
    my_steam_id: str | None = None
    pad_before: float | None = Field(None, ge=0, le=30)
    pad_after: float | None = Field(None, ge=0, le=30)
    merge_gap: float | None = Field(None, ge=0, le=60)
    weights: dict[str, float] | None = None
    faceit_api_key: str | None = None
    faceit_download_token: str | None = None


class PathCheck(BaseModel):
    ok: bool
    error: str | None = None


class TopFragger(BaseModel):
    name: str
    kills: int


class DemoOut(BaseModel):
    id: int
    path: str
    filename: str
    size: int
    map: str | None
    date: str
    analyzed: bool
    error: str | None
    score: dict[str, int] | None = None
    team_names: dict[str, str | None] | None = None
    rounds: int | None = None
    top_fraggers: list[TopFragger] = []
    highlight_count: int = 0
    sync_offset: float | None = None
    recording_path: str | None = None
    faceit_match_id: str | None = Field(None, description="FACEIT match id, from the demo's filename")
    match_date: str | None = Field(None, description="When the FACEIT match was played (ISO 8601), if synced")


class PlayerOut(Player):
    highlight_count: int = 0
    is_me: bool = False


class TeamOut(BaseModel):
    team: Literal["A", "B"]
    name: str
    score: int
    players: list[PlayerOut]


class RosterOut(BaseModel):
    demo_id: int
    map: str | None
    teams: list[TeamOut]


class AnalyzeIn(BaseModel):
    demo_ids: list[int]
    force: bool = False


class CutIn(BaseModel):
    demo_id: int
    highlight_ids: list[int] = Field(min_length=1)
    recording: str
    offset: float | None = Field(None, description="Seconds: recording time = demo time + offset")
    round1_at: str | None = Field(None, description="Recording timestamp (m:ss) when round 1 goes live")
    fast: bool = False


class RenderIn(BaseModel):
    demo_id: int
    highlight_ids: list[int] = Field(min_length=1)


class RenderCheck(BaseModel):
    name: str
    ok: bool
    fatal: bool
    detail: str


class RenderStatus(BaseModel):
    available: bool = Field(description="The HLAE recorder is installed and configured")
    ok: bool = Field(description="All safety/install checks pass right now (e.g. CS2 and FACEIT not running)")
    busy: bool = Field(description="A render is running")
    allowed_here: bool = Field(description="This device may start renders (renders launch CS2 on the server PC)")
    error: str | None = None
    checks: list[RenderCheck] = []


class Recording(BaseModel):
    path: str
    filename: str
    size: int
    mtime: float


class ClipOut(BaseModel):
    id: int
    demo_id: int | None
    highlight_id: int | None
    filename: str
    player: str
    type: str
    round: int
    duration_s: float
    size: int
    created_at: str
    url: str


# --------------------------------------------------------------------------- helpers


def _settings() -> Settings:
    return load_settings()


def _settings_out(s: Settings) -> SettingsOut:
    return SettingsOut(
        demos_dir=s.demos_dir, recordings_dir=s.recordings_dir, output_dir=s.output_dir,
        faceit_username=s.faceit_username, my_steam_id=s.my_steam_id, pad_before=s.pad_before,
        pad_after=s.pad_after, merge_gap=s.merge_gap, tickrate=s.tickrate,
        weights=s.weights.model_dump(by_alias=True), has_api_key=bool(s.faceit_api_key),
        has_download_token=bool(s.faceit_download_token),
        path_errors={f: (validate_dir(getattr(s, f), write=w) if getattr(s, f) else "Not set.")
                     for f, w in PATH_FIELDS.items()},
    )


def _demo_out(info: demos_mod.DemoInfo) -> DemoOut:
    from .api import parse_match_id

    out = DemoOut(**info.__dict__, faceit_match_id=parse_match_id(info.filename))
    with db.connect() as conn:
        if out.faceit_match_id:
            try:
                fm = conn.execute("SELECT COALESCE(finished_at, started_at) AS ts FROM faceit_matches WHERE match_id = ?",
                                  (out.faceit_match_id,)).fetchone()
            except sqlite3.OperationalError:  # FACEIT table not created yet
                fm = None
            if fm and fm["ts"]:
                out.match_date = datetime.fromtimestamp(fm["ts"], tz=timezone.utc).isoformat()
        row = conn.execute("SELECT sync_offset, recording_path FROM demos WHERE id = ?", (info.id,)).fetchone()
        if row:
            out.sync_offset, out.recording_path = row["sync_offset"], row["recording_path"]
        rounds = conn.execute("SELECT winner_team FROM rounds WHERE demo_id = ?", (info.id,)).fetchall()
        if rounds:
            wins = Counter(r["winner_team"] for r in rounds)
            out.score = {"A": wins.get("A", 0), "B": wins.get("B", 0)}
            out.rounds = len(rounds)
            out.top_fraggers = [TopFragger(name=r["name"], kills=r["kills"]) for r in conn.execute(
                "SELECT name, kills FROM players WHERE demo_id = ? ORDER BY kills DESC LIMIT 3", (info.id,))]
            out.team_names = {r["team"]: r["team_name"] for r in conn.execute(
                "SELECT DISTINCT team, team_name FROM players WHERE demo_id = ?", (info.id,))}
            out.highlight_count = conn.execute(
                "SELECT COUNT(*) FROM highlights WHERE demo_id = ?", (info.id,)).fetchone()[0]
    return out


def _get_demo(demo_id: int, s: Settings) -> demos_mod.DemoInfo:
    try:
        return demos_mod.get_demo(demo_id, s)
    except PathError as e:
        raise HTTPException(404, str(e)) from e


def _clip_out(c: clips_mod.Clip) -> ClipOut:
    return ClipOut(**{k: v for k, v in c.__dict__.items() if k in ClipOut.model_fields},
                   url=f"/api/clips/{c.id}/file")


# --------------------------------------------------------------------------- settings


@app.get("/api/settings", response_model=SettingsOut, tags=["settings"])
def get_settings() -> SettingsOut:
    return _settings_out(_settings())


@app.put("/api/settings", response_model=SettingsOut, tags=["settings"],
         dependencies=[Depends(require_owner)])
def put_settings(body: SettingsIn) -> SettingsOut:
    """Update settings. Path fields must be absolute, existing folders with the right access."""
    s = _settings()
    data = s.model_dump(by_alias=True)
    errors: dict[str, str] = {}
    for f, write in PATH_FIELDS.items():
        value = getattr(body, f)
        if value is not None:
            value = value.strip()
            if value and (err := validate_dir(value, write=write)):
                errors[f] = err
            data[f] = str(Path(value).expanduser()) if value else ""
    if errors:
        raise HTTPException(422, detail={"path_errors": errors})
    for f in ("faceit_username", "my_steam_id", "pad_before", "pad_after", "merge_gap",
              "faceit_api_key", "faceit_download_token"):
        value = getattr(body, f)
        if value is not None:
            data[f] = value.strip() if isinstance(value, str) else value
    if body.weights is not None:
        data["weights"] = Weights.model_validate({**data["weights"], **body.weights}).model_dump(by_alias=True)
    s = Settings.model_validate(data)
    save_settings(s)
    return _settings_out(s)


@app.get("/api/paths/check", response_model=PathCheck, tags=["settings"],
         dependencies=[Depends(require_owner)])
def check_path(path: str, write: bool = False) -> PathCheck:
    """Live validation for the Settings page."""
    err = validate_dir(path, write=write)
    return PathCheck(ok=err is None, error=err)


# --------------------------------------------------------------------------- demos


@app.get("/api/demos", response_model=list[DemoOut], tags=["demos"])
def list_demos() -> list[DemoOut]:
    """Demos already in the index (use POST /api/demos/scan to refresh from disk)."""
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM demos ORDER BY mtime DESC")]
    s = _settings()
    return [_demo_out(demos_mod.get_demo(i, s)) for i in ids]


@app.post("/api/demos/scan", response_model=list[DemoOut], tags=["demos"])
def scan_demos() -> list[DemoOut]:
    """Scan the demos folder recursively, decompressing .zst/.gz files."""
    found = demos_mod.scan(_settings())
    return [_demo_out(d) if d.id else DemoOut(**d.__dict__) for d in found]


@app.get("/api/demos/{demo_id}", response_model=DemoOut, tags=["demos"])
def get_demo(demo_id: int) -> DemoOut:
    return _demo_out(_get_demo(demo_id, _settings()))


@app.get("/api/demos/{demo_id}/players", response_model=RosterOut, tags=["demos"])
def get_players(demo_id: int) -> RosterOut:
    """Roster grouped by team. Players with no kills (and not you) are left out."""
    s = _settings()
    info = _get_demo(demo_id, s)
    with db.connect() as conn:
        match = analyze_mod.load_match(conn, info.id, s.tickrate)
    if match is None:
        raise HTTPException(409, "Demo not analyzed yet. Run POST /api/demos/analyze first.")
    counts = Counter(h.steamid for h in analyze_mod.get_highlights(info.id))
    wins = Counter(r.winner_team for r in match.rounds)
    teams = []
    for t in ("A", "B"):
        players = [PlayerOut(**p.model_dump(exclude={"adr", "hs_pct", "kd"}), highlight_count=counts[p.steamid],
                             is_me=p.steamid == s.my_steam_id)
                   for p in match.players if p.team == t and (p.kills > 0 or p.steamid == s.my_steam_id)]
        players.sort(key=lambda p: (-p.kills, p.name.lower()))
        name = (match.team_names.get(t) or f"Team {t}")
        teams.append(TeamOut(team=t, name=name, score=wins.get(t, 0), players=players))
    return RosterOut(demo_id=info.id, map=match.map, teams=teams)


@app.post("/api/demos/analyze", response_model=list[Job], tags=["demos"])
def analyze_demos(body: AnalyzeIn) -> list[Job]:
    """Parse (once, cached) and find highlights; one background job per demo."""
    s = _settings()
    return [_start_analysis(_get_demo(demo_id, s), s, body.force) for demo_id in body.demo_ids]


@app.post("/api/demos/{demo_id}/placeholder", response_model=Job, tags=["demos"])
def make_placeholder(demo_id: int) -> Job:
    """Render a placeholder recording (clock, score, kill feed) into the recordings folder."""
    s = _settings()
    info = _get_demo(demo_id, s)
    if err := validate_dir(s.recordings_dir, write=True):
        raise ClipperError(f"Recordings folder {s.recordings_dir or '(not set)'}: {err}")

    def run(ctx: JobContext) -> dict:
        from . import placeholder as ph

        match = analyze_mod.ensure_parsed(info, s)
        out = Path(s.recordings_dir) / f"placeholder_{Path(info.filename).stem}.mp4"
        ctx.update(0.1, "Rendering placeholder video")
        ph.render(match, out)
        return {"path": str(out)}

    return jobs.submit("placeholder", f"Placeholder for {info.filename}", run)


@app.get("/api/matches/{demo_id}/highlights", response_model=list[Highlight], tags=["highlights"])
def get_highlights(demo_id: int, players: str | None = Query(None, description="Comma-separated SteamID64s")
                   ) -> list[Highlight]:
    """Highlights for the selected players, best first. No `players` = everyone."""
    steamids = [p for p in (players or "").split(",") if p]
    return analyze_mod.get_highlights(demo_id, steamids or None)


# --------------------------------------------------------------------------- clips


@app.get("/api/recordings", response_model=list[Recording], tags=["clips"])
def list_recordings() -> list[Recording]:
    return [Recording(**r) for r in clips_mod.list_recordings(_settings())]


@app.post("/api/clips/cut", response_model=Job, tags=["clips"])
def cut_clips(body: CutIn) -> Job:
    """Cut highlights (from any players) out of a recording. Returns a job."""
    s = _settings()
    info = _get_demo(body.demo_id, s)
    clips_mod.ffmpeg_bin()  # fail fast with a clear message
    rec = safe_path(body.recording, s)
    if not rec.is_file():
        raise PathError(f"Recording not found: {rec}")
    hl = analyze_mod.get_highlights(info.id, ids=body.highlight_ids)
    if not hl:
        raise ClipperError("None of those highlights exist (re-analysis changes highlight ids; reload the page).")
    offset = body.offset
    if body.round1_at:
        with db.connect() as conn:
            row = conn.execute("SELECT live_tick FROM rounds WHERE demo_id = ? AND number = 1", (info.id,)).fetchone()
        if not row:
            raise ClipperError("Demo has no round 1; analyze it first.")
        offset = clips_mod.calibrate_offset(row["live_tick"] / s.tickrate, clips_mod.parse_timestamp(body.round1_at))
    if offset is None:
        offset = demos_mod.get_sync_offset(info.id)
    if offset is None:
        raise ClipperError("Set a sync offset or the round 1 timestamp in the recording.")

    def run(ctx: JobContext) -> dict:
        made = clips_mod.cut_many(hl, str(rec), offset, s, map_name=info.map, fast=body.fast,
                                  progress=lambda i, n, m: ctx.update(i / n, m))
        return {"clip_ids": [c.id for c in made], "offset": offset}

    return jobs.submit("cut", f"Cut {len(hl)} clip(s) from {rec.name}", run)


@app.get("/api/render/status", response_model=RenderStatus, tags=["clips"])
def render_status(request: Request) -> RenderStatus:
    """Can highlights be rendered in CS2 (HLAE) right now? Runs the recorder's checks; never starts the game."""
    from . import render as render_mod

    return RenderStatus(**render_mod.status(), allowed_here=render_allowed(request))


@app.post("/api/clips/render", response_model=Job, tags=["clips"])
def render_clips(body: RenderIn, request: Request) -> Job:
    """Record highlights from the demo in CS2 via HLAE (first person, no OBS recording needed).

    Launches CS2 on the server PC (one launch per segment, one at a time), so only requests from that
    PC are accepted unless CLIPPER_ALLOW_REMOTE_RENDER=1.
    """
    from . import render as render_mod

    if not render_allowed(request):
        raise HTTPException(403, "Rendering starts CS2 on the server PC, so it can only be started from that PC"
                                 " (or your Tailscale devices, if enabled).")
    s = _settings()
    info = _get_demo(body.demo_id, s)
    if not info.path.lower().endswith(".dem"):
        raise ClipperError(f"{info.filename} is not a decompressed .dem file yet; rescan the demos folder.")
    hl = analyze_mod.get_highlights(info.id, ids=body.highlight_ids)
    if not hl:
        raise ClipperError("None of those highlights exist (re-analysis changes highlight ids; reload the page).")
    st = render_mod.status()
    if not st["available"]:
        raise ClipperError(st["error"])
    if not st["ok"] and not st["busy"]:
        failed = "; ".join(f"{c['name']}: {c['detail']}" for c in st["checks"] if not c["ok"] and c["fatal"])
        raise ClipperError(f"Can't render right now: {failed}")

    def run(ctx: JobContext) -> dict:
        return render_mod.render_many(hl, info.path, s, map_name=info.map,
                                      progress=lambda i, n, m: ctx.update(i / n if n else 1.0, m))

    return jobs.submit("render", f"Render {len(hl)} highlight(s) in CS2", run)


@app.get("/api/clips", response_model=list[ClipOut], tags=["clips"])
def list_clips() -> list[ClipOut]:
    return [_clip_out(c) for c in clips_mod.list_clips()]


@app.get("/api/clips/{clip_id}/file", tags=["clips"], response_class=FileResponse)
def clip_file(clip_id: int, download: bool = False) -> FileResponse:
    """The clip video (supports Range requests for seeking). `download=true` sets attachment."""
    clip = next((c for c in clips_mod.list_clips() if c.id == clip_id), None)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    path = safe_path(clip.path, _settings())
    return FileResponse(path, media_type="video/mp4", filename=path.name if download else None,
                        content_disposition_type="attachment" if download else "inline")


@app.delete("/api/clips/{clip_id}", status_code=204, tags=["clips"])
def delete_clip(clip_id: int) -> None:
    clips_mod.delete_clip(clip_id, _settings())


# --------------------------------------------------------------------------- FACEIT


class FaceitMatchOut(BaseModel):
    match_id: str
    map: str | None
    date: str | None
    score: str | None
    result: str
    demo_url: str | None
    faceit_url: str | None
    status: str
    local_demo: str | None = None
    error: str | None = None


class SyncIn(BaseModel):
    limit: int = Field(20, ge=1, le=100)
    download: bool = False
    match_ids: list[str] | None = None


MAX_DEMO_UPLOAD = 3 * 1024**3  # 3 GB: an uncompressed CS2 demo is ~100-500 MB


class DemoUploadOut(BaseModel):
    match_id: str
    demo: DemoOut
    job: Job = Field(description="Analysis job started for the uploaded demo")


def _start_analysis(info: demos_mod.DemoInfo, s: Settings, force: bool = False) -> Job:
    def run(ctx: JobContext) -> dict:
        ctx.update(0.05, "Parsing demo")
        steps = iter([0.15, 0.3, 0.45, 0.6, 0.7, 0.8, 0.9])
        match = analyze_mod.analyze(info, s, force=force, progress=lambda m: ctx.update(next(steps, 0.95), m))
        return {"demo_id": info.id, "rounds": len(match.rounds), "players": len(match.players)}

    return jobs.submit("analyze", f"Analyze {info.filename}", run)


@app.post("/api/faceit/demos/upload", response_model=DemoUploadOut, tags=["faceit"],
          openapi_extra={"requestBody": {"required": True, "content": {
              "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
async def upload_demo(request: Request, match: str | None = None, filename: str | None = None,
                      replace: bool = False) -> DemoUploadOut:
    """Upload a match's demo (raw request body: .dem, .dem.zst or .dem.gz) and link it to the FACEIT match.

    `match` is a match id or match room URL; if omitted it is read from `filename` (FACEIT demo files are
    named `<match_id>-1-1.dem.zst`). The demo is saved in the demos folder as `<match_id>-1-1.dem`,
    indexed, and analysis starts right away. An existing demo for the match needs `replace=true`.
    """
    from starlette.concurrency import run_in_threadpool

    from . import api as faceit

    mid = faceit.parse_match_id(match) or faceit.parse_match_id(filename)
    if not mid:
        raise HTTPException(400, "Which match is this? Pass the match id or match room URL "
                                 "(or keep FACEIT's original filename, which contains it).")
    s = _settings()
    if err := validate_dir(s.demos_dir, write=True):
        raise ClipperError(f"Demos folder {s.demos_dir or '(not set)'}: {err}")
    root = safe_path(s.demos_dir, s)
    existing = faceit.local_demos_by_match(s).get(mid)
    if existing and not replace:
        raise HTTPException(409, f"Match {mid} already has a demo on disk ({existing.name}). Use replace to overwrite.")

    part = root / f".upload-{mid}.part"
    size, head = 0, b""
    try:
        with part.open("wb") as f:
            async for chunk in request.stream():
                if len(head) < 8:
                    head = (head + chunk)[:8]
                size += len(chunk)
                if size > MAX_DEMO_UPLOAD:
                    raise HTTPException(413, "Demo is larger than 3 GB.")
                f.write(chunk)
        kind = ("zstd" if head.startswith(demos_mod.ZSTD_MAGIC) else "gzip" if head.startswith(demos_mod.GZIP_MAGIC)
                else "dem" if head.startswith(demos_mod.DEM_MAGIC) else None)
        if kind is None:
            raise HTTPException(400, "That file is not a CS2 demo (.dem) or a compressed demo (.dem.zst / .dem.gz).")

        dest = root / faceit.match_demo_name(mid)
        if existing:  # replace: drop the old demo (and its archive) for this match
            for old in {existing, demos_mod.decompressed_name(existing), dest}:
                if old.exists() and old.resolve().is_relative_to(root):
                    old.unlink()
            for arch in root.glob(f"{mid}*"):
                if arch.name.endswith(demos_mod.COMPRESSED_SUFFIXES) and arch.is_file():
                    arch.unlink()
        if kind == "dem":
            part.replace(dest)
        else:
            await run_in_threadpool(demos_mod.decompress, part, dest)  # validates the result is a CS2 demo
    finally:
        part.unlink(missing_ok=True)

    def index() -> demos_mod.DemoInfo:
        with db.connect() as conn:
            info = demos_mod.index_demo(conn, dest.resolve())
        faceit.ensure_match_row(s, mid)
        return info

    info = await run_in_threadpool(index)
    if info.error:
        dest.unlink(missing_ok=True)
        raise ClipperError(f"Uploaded demo can't be read: {info.error}")
    job = _start_analysis(info, s, force=bool(existing))
    return DemoUploadOut(match_id=mid, demo=_demo_out(info), job=job)


@app.get("/api/faceit/matches", response_model=list[FaceitMatchOut], tags=["faceit"])
def faceit_matches(limit: int = 50) -> list[FaceitMatchOut]:
    """Matches fetched by the last sync (no network call)."""
    from . import api as faceit

    return [FaceitMatchOut(**m.__dict__) for m in faceit.cached_matches(_settings(), limit=limit)]


@app.post("/api/faceit/sync", response_model=Job, tags=["faceit"])
def faceit_sync(body: SyncIn) -> Job:
    """Refresh recent matches from FACEIT; with `download`, also fetch demos you don't have yet."""
    from . import api as faceit

    s = _settings()
    if not s.faceit_username:
        raise ClipperError("Set your FACEIT nickname in Settings first.")
    if not s.faceit_api_key:
        raise ClipperError("Add your FACEIT API key in Settings first.")
    if body.download and not s.faceit_download_token:
        raise ClipperError(
            "Downloading needs a FACEIT Downloads API token (separate approval at "
            "https://fce.gg/downloads-api-application). Until then, use 'Watch demo' in the match room and "
            "save the file into your demos folder.")

    def run(ctx: JobContext) -> dict:
        if body.download:
            found = faceit.download_new(s, body.limit, match_ids=body.match_ids,
                                        progress=lambda p, m: ctx.update(p, m))
            demos_mod.scan(s)
        else:
            found = faceit.fetch_matches(s, body.limit, progress=lambda p, m: ctx.update(p, m))
        return {"matches": len(found), "downloaded": sum(m.status == "downloaded" for m in found)}

    return jobs.submit("faceit", "FACEIT download" if body.download else "FACEIT sync", run)


# --------------------------------------------------------------------------- jobs


@app.get("/api/jobs", response_model=list[Job], tags=["jobs"])
def list_jobs() -> list[Job]:
    return jobs.list()


@app.get("/api/jobs/{job_id}", response_model=Job, tags=["jobs"])
def get_job(job_id: str) -> Job:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Job not found (jobs are kept in memory until the server restarts)")
    return job


@app.get("/api/whoami", tags=["meta"])
def whoami(request: Request) -> dict:
    """How the server sees this request (used to decide who may start renders)."""
    return {
        "client": request.client.host if request.client else None,
        "local": is_local_request(request),
        "tailscale": is_tailscale_request(request),
        "tailscale_user": request.headers.get("tailscale-user-login"),
        "forwarded_for": request.headers.get("x-forwarded-for"),
        "render_allowed": render_allowed(request),
    }


@app.get("/api/health", tags=["meta"])
def health() -> dict:
    return {"ok": True, "home": str(app_home())}


# --------------------------------------------------------------------------- built frontend

if WEB_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(404)
        candidate = (WEB_DIST / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(WEB_DIST):
            return FileResponse(candidate)
        return FileResponse(WEB_DIST / "index.html")


def serve(port: int = 8765, reload: bool = False, lan: bool = False) -> None:
    """Run the server on localhost, or with `lan` on all interfaces (this PC's LAN names/IPs allowed)."""
    import uvicorn

    if lan:
        os.environ["CLIPPER_LAN"] = "1"  # read by allowed_hosts() when the app module loads
    uvicorn.run("clipper.server:app", host="0.0.0.0" if lan else "127.0.0.1", port=port, reload=reload)
