"""
FastAPI layer over ClipService.

Modes (env RECORDER_MODE):
    local   (default) render in this process with HLAE. Launches CS2, so bind to
            127.0.0.1 only.
    fake    in-process FakeRecorder (no CS2) for frontend development.
    remote  never renders here. Render machines run worker.py and pull jobs via
            the /api/worker/* endpoints, authenticated with
            RECORDER_WORKER_TOKEN (Bearer). Uploaded clips are stored in
            RECORDER_STORAGE (default ./storage).

    python -m uvicorn api:app --host 127.0.0.1 --port 8765

Other env: RECORDER_CONFIG (config.json path, used in local/fake mode),
RECORDER_LEASE_S (default 120), RECORDER_MAX_ATTEMPTS (default 3).

Client endpoints:
    GET    /api/recorder/preflight        safety/install checks (local mode)
    POST   /api/clips                     queue explicit jobs
    POST   /api/clips/from-kills          queue clips from demo-parser kill ticks
    GET    /api/clips[?batch_id=]         list clips
    GET    /api/clips/{id}                one clip's state/progress
    GET    /api/clips/{id}/events         Server-Sent Events progress stream
    GET    /api/clips/{id}/file           the finished mp4
    DELETE /api/clips/{id}                cancel a queued clip

Worker endpoints (remote mode, Bearer token):
    POST   /api/worker/claim              {worker_id} -> 200 job | 204 nothing to do
    GET    /api/worker/jobs/{id}/demo     download the demo for a claimed job
    POST   /api/worker/jobs/{id}/progress {worker_id, phase, percent, message} (renews lease)
    PUT    /api/worker/jobs/{id}/file     raw mp4 body -> marks the clip done
    POST   /api/worker/jobs/{id}/fail     {worker_id, error, retryable}
    409 from any of these = lease lost; the worker must drop the job.
"""
from __future__ import annotations

import json
import os
import secrets
import uuid
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from clip_service import TERMINAL, ClipService, FakeRecorder, LeaseLost, jobs_from_kills
from recorder import ClipJob, HlaeRecorder, RecorderConfig, preflight

MAX_UPLOAD_BYTES = 4 * 1024**3   # 4 GB


class JobIn(BaseModel):
    demo_path: str
    start_tick: int = Field(ge=0)
    end_tick: int = Field(ge=0)
    steamid: Optional[str] = None
    player_name: Optional[str] = None
    player_slot: Optional[int] = None
    spectate_by: str = "auto"
    pad_before_ticks: int = Field(0, ge=0)
    pad_after_ticks: int = Field(0, ge=0)


class JobsIn(BaseModel):
    jobs: list[JobIn]


class KillsIn(BaseModel):
    demo_path: str
    steamid: str
    player_name: Optional[str] = None
    kill_ticks: list[int] = Field(min_length=1)
    pad_before_s: float = Field(3.0, ge=0, le=30)
    pad_after_s: float = Field(2.0, ge=0, le=30)
    merge_gap_s: float = Field(5.0, ge=0, le=60)
    max_clip_s: float = Field(60.0, gt=0, le=300)


class ClaimIn(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)


class ProgressIn(BaseModel):
    worker_id: str
    phase: str = Field(max_length=32)
    percent: float = Field(ge=0, le=100)
    message: str = Field("", max_length=500)


class FailIn(BaseModel):
    worker_id: str
    error: str = Field(max_length=4000)
    retryable: bool = True


def _validate_demo(path: str) -> None:
    p = Path(path)
    if not (p.is_absolute() and p.suffix.lower() == ".dem" and p.is_file()):
        raise HTTPException(400, f"demo_path must be an existing local .dem file: {path}")


def create_app(service: ClipService, cfg: Optional[RecorderConfig] = None, *,
               worker_token: Optional[str] = None,
               storage_dir: Optional[Path] = None) -> FastAPI:
    app = FastAPI(title="CS2 clipper")
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"], allow_headers=["*"],
    )

    # ---------------- client endpoints ----------------

    @app.get("/api/recorder/preflight")
    def get_preflight():
        if cfg is None:
            return {"backend": "remote" if service.remote else "fake", "ok": True, "checks": []}
        checks = preflight(cfg)
        return {
            "backend": "hlae",
            "ok": all(c.ok or not c.fatal for c in checks),
            "checks": [{"name": c.name, "ok": c.ok, "fatal": c.fatal, "detail": c.detail}
                       for c in checks],
        }

    @app.post("/api/clips")
    def post_clips(body: JobsIn):
        jobs = []
        for j in body.jobs:
            _validate_demo(j.demo_path)
            if j.end_tick <= j.start_tick:
                raise HTTPException(400, "end_tick must be > start_tick")
            jobs.append(ClipJob(**j.model_dump()))
        batch = uuid.uuid4().hex[:8]
        ids = service.submit(jobs, batch_id=batch)
        return {"batch_id": batch, "clips": [service.get(i) for i in ids]}

    @app.post("/api/clips/from-kills")
    def post_from_kills(body: KillsIn):
        _validate_demo(body.demo_path)
        if not body.steamid.isdigit():
            raise HTTPException(400, "steamid must be a SteamID64")
        jobs = jobs_from_kills(
            body.demo_path, body.steamid, body.kill_ticks, player_name=body.player_name,
            pad_before_s=body.pad_before_s, pad_after_s=body.pad_after_s,
            merge_gap_s=body.merge_gap_s, max_clip_s=body.max_clip_s)
        batch = uuid.uuid4().hex[:8]
        ids = service.submit(jobs, batch_id=batch)
        return {"batch_id": batch, "clips": [service.get(i) for i in ids]}

    @app.get("/api/clips")
    def list_clips(batch_id: Optional[str] = None):
        return service.list(batch_id)

    @app.get("/api/clips/{clip_id}")
    def get_clip(clip_id: str):
        s = service.get(clip_id)
        if s is None:
            raise HTTPException(404, "no such clip")
        return s

    @app.get("/api/clips/{clip_id}/events")
    async def clip_events(clip_id: str):
        if service.get(clip_id) is None:
            raise HTTPException(404, "no such clip")

        async def stream():
            version = -1
            while True:
                s = await run_in_threadpool(service.wait_for_update, clip_id, version, 15.0)
                if s is None:
                    return
                if s["version"] == version:
                    yield ": keepalive\n\n"
                    continue
                version = s["version"]
                yield f"data: {json.dumps(s)}\n\n"
                if s["status"] in TERMINAL:
                    return

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.get("/api/clips/{clip_id}/file")
    def clip_file(clip_id: str):
        s = service.get(clip_id)
        if s is None:
            raise HTTPException(404, "no such clip")
        if s["status"] != "done" or not s["output_path"]:
            raise HTTPException(409, f"clip not finished (status={s['status']})")
        return FileResponse(s["output_path"], media_type="video/mp4",
                            filename=f"{clip_id}.mp4")

    @app.delete("/api/clips/{clip_id}")
    def cancel_clip(clip_id: str):
        if service.get(clip_id) is None:
            raise HTTPException(404, "no such clip")
        if not service.cancel(clip_id):
            raise HTTPException(409, "only queued clips can be cancelled")
        return service.get(clip_id)

    # ---------------- worker endpoints (pull mode) ----------------

    if not (service.remote and worker_token):
        return app
    assert storage_dir is not None
    storage_dir.mkdir(parents=True, exist_ok=True)

    def auth(authorization: str = Header("")) -> None:
        scheme, _, tok = authorization.partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(tok, worker_token):
            raise HTTPException(401, "bad worker token")

    def lease_guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except LeaseLost:
            raise HTTPException(409, "lease lost - drop this job")

    @app.post("/api/worker/claim", dependencies=[Depends(auth)])
    def worker_claim(body: ClaimIn):
        got = service.claim(body.worker_id)
        if got is None:
            return Response(status_code=204)
        state, job = got
        demo = Path(job.demo_path)
        return {
            "clip": state,
            "job": state["job"],
            "demo": {"name": demo.name, "size": demo.stat().st_size,
                     "url": f"/api/worker/jobs/{state['clip_id']}/demo"},
            "lease_s": service.lease_s,
        }

    @app.get("/api/worker/jobs/{clip_id}/demo", dependencies=[Depends(auth)])
    def worker_demo(clip_id: str, worker_id: str):
        lease_guard(service.progress, clip_id, worker_id, "downloading", 1, "downloading demo")
        job = service.job(clip_id)
        return FileResponse(job.demo_path, media_type="application/octet-stream",
                            filename=Path(job.demo_path).name)

    @app.post("/api/worker/jobs/{clip_id}/progress", dependencies=[Depends(auth)])
    def worker_progress(clip_id: str, body: ProgressIn):
        s = lease_guard(service.progress, clip_id, body.worker_id, body.phase,
                        min(body.percent, 99.0), body.message)
        return {"ok": True, "lease_until": s["lease_until"]}

    @app.put("/api/worker/jobs/{clip_id}/file", dependencies=[Depends(auth)])
    async def worker_upload(clip_id: str, worker_id: str, request: Request):
        await run_in_threadpool(lease_guard, service.progress, clip_id, worker_id,
                                "uploading", 95, "receiving upload")
        out_dir = storage_dir / clip_id
        out_dir.mkdir(parents=True, exist_ok=True)
        part, final = out_dir / "clip.mp4.part", out_dir / "clip.mp4"
        size = 0
        with part.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    f.close()
                    part.unlink(missing_ok=True)
                    raise HTTPException(413, "upload too large")
                f.write(chunk)
        with part.open("rb") as f:
            head = f.read(12)
        if size < 1024 or head[4:8] != b"ftyp":
            part.unlink(missing_ok=True)
            raise HTTPException(400, f"not an mp4 ({size} bytes)")
        part.replace(final)
        s = await run_in_threadpool(lease_guard, service.complete, clip_id, worker_id, str(final))
        return {"ok": True, "bytes": size, "clip": s}

    @app.post("/api/worker/jobs/{clip_id}/fail", dependencies=[Depends(auth)])
    def worker_fail(clip_id: str, body: FailIn):
        return lease_guard(service.fail, clip_id, body.worker_id, body.error, body.retryable)

    return app


def _default_app() -> FastAPI:
    mode = os.environ.get("RECORDER_MODE", "fake" if os.environ.get("RECORDER_FAKE") == "1"
                          else "local")
    lease_s = float(os.environ.get("RECORDER_LEASE_S", "120"))
    attempts = int(os.environ.get("RECORDER_MAX_ATTEMPTS", "3"))
    if mode == "remote":
        token = os.environ.get("RECORDER_WORKER_TOKEN", "")
        if len(token) < 24:
            raise RuntimeError("RECORDER_MODE=remote needs RECORDER_WORKER_TOKEN (>= 24 chars)")
        storage = Path(os.environ.get("RECORDER_STORAGE", "storage")).resolve()
        return create_app(ClipService(None, lease_s=lease_s, max_attempts=attempts), None,
                          worker_token=token, storage_dir=storage)
    cfg = RecorderConfig.load(os.environ.get("RECORDER_CONFIG", "config.json"))
    if mode == "fake":
        rec = FakeRecorder(Path(cfg.output_dir) / "_fake", ffmpeg_exe=cfg.ffmpeg_exe)
        return create_app(ClipService(rec), None)
    if mode == "local":
        return create_app(ClipService(HlaeRecorder(cfg)), cfg)
    raise RuntimeError(f"unknown RECORDER_MODE {mode!r}")


app = _default_app()
