"""FastAPI web server: a thin HTTP layer over the shared core.

Binds to localhost only (see `serve()`), rejects non-local Host headers (DNS-rebinding
protection), and only touches files inside the folders configured in Settings.
In production it also serves the built React app from web/dist.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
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

app = FastAPI(title="clipper", version="0.1.0", description="Find CS2 demo highlights and cut them into clips.")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
jobs = JobRunner()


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
    out = DemoOut(**info.__dict__)
    with db.connect() as conn:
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


@app.put("/api/settings", response_model=SettingsOut, tags=["settings"])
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


@app.get("/api/paths/check", response_model=PathCheck, tags=["settings"])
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
    out = []
    for demo_id in body.demo_ids:
        info = _get_demo(demo_id, s)

        def run(ctx: JobContext, info: demos_mod.DemoInfo = info) -> dict:
            ctx.update(0.05, "Parsing demo")
            steps = iter([0.15, 0.3, 0.45, 0.6, 0.7, 0.8, 0.9])
            match = analyze_mod.analyze(info, s, force=body.force,
                                        progress=lambda m: ctx.update(next(steps, 0.95), m))
            return {"demo_id": info.id, "rounds": len(match.rounds), "players": len(match.players)}

        out.append(jobs.submit("analyze", f"Analyze {info.filename}", run))
    return out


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


def serve(port: int = 8765, reload: bool = False) -> None:
    """Run the server on localhost only."""
    import uvicorn

    uvicorn.run("clipper.server:app", host="127.0.0.1", port=port, reload=reload)
