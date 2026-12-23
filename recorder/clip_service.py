"""
Clip job queue on top of the recorder interface.

Two modes:

* local  - ClipService(recorder): an in-process worker thread renders clips
           one at a time with `recorder.record(job, progress) -> Path`.
* remote - ClipService(None): no local rendering. Render machines run
           worker.py, which *pulls* jobs: claim() -> progress() -> complete()
           (upload) or fail(). Each claim holds a lease that progress reports
           renew; if a worker goes silent past the lease the clip is requeued
           (up to max_attempts).

Framework-agnostic (api.py is a thin FastAPI layer over this).
"""
from __future__ import annotations

import queue
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Iterable, Optional

from recorder import DEMO_TICKRATE, ClipJob, ClipProgress, ClipRecorder

TERMINAL = {"done", "error", "cancelled"}


# --------------------------------------------------------------------------
# Demo-parser output -> clip jobs
# --------------------------------------------------------------------------

def jobs_from_kills(
    demo_path: str,
    steamid: str,
    kill_ticks: Iterable[int],
    *,
    player_name: Optional[str] = None,
    pad_before_s: float = 3.0,
    pad_after_s: float = 2.0,
    merge_gap_s: float = 5.0,
    max_clip_s: float = 60.0,
    tickrate: int = DEMO_TICKRATE,
) -> list[ClipJob]:
    """Group kill ticks into clips (multi-kills within `merge_gap_s` become one
    clip, capped at `max_clip_s`) and pad each clip before/after."""
    ticks = sorted({int(t) for t in kill_ticks})
    groups: list[list[int]] = []
    for t in ticks:
        if (groups and t - groups[-1][-1] <= merge_gap_s * tickrate
                and t - groups[-1][0] <= max_clip_s * tickrate):
            groups[-1].append(t)
        else:
            groups.append([t])
    return [
        ClipJob(
            demo_path=demo_path,
            start_tick=g[0],
            end_tick=g[-1],
            steamid=str(steamid),
            player_name=player_name,
            spectate_by="auto",
            pad_before_ticks=int(round(pad_before_s * tickrate)),
            pad_after_ticks=int(round(pad_after_s * tickrate)),
        )
        for g in groups
    ]


# --------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------

@dataclass
class ClipState:
    clip_id: str
    batch_id: Optional[str]
    job: dict
    status: str = "queued"          # queued|running|done|error|cancelled
    phase: str = "queued"
    percent: float = 0.0
    message: str = ""
    output_path: Optional[str] = None
    error: Optional[str] = None
    worker_id: Optional[str] = None
    attempts: int = 0
    lease_until: Optional[float] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    version: int = 0

    def public(self) -> dict:
        return asdict(self)


class LeaseLost(Exception):
    """The worker no longer owns this clip (lease expired, cancelled, or reassigned)."""


class ClipService:
    def __init__(self, recorder: Optional[ClipRecorder], *, lease_s: float = 120.0,
                 max_attempts: int = 3):
        self._recorder = recorder
        self.remote = recorder is None
        self.lease_s = lease_s
        self.max_attempts = max_attempts
        self._q: "queue.Queue[str]" = queue.Queue()
        self._states: dict[str, ClipState] = {}
        self._jobs: dict[str, ClipJob] = {}
        self._cond = threading.Condition()
        if not self.remote:
            threading.Thread(target=self._run, name="clip-worker", daemon=True).start()

    # ---- client API -------------------------------------------------------

    def submit(self, jobs: Iterable[ClipJob], batch_id: Optional[str] = None) -> list[str]:
        ids = []
        with self._cond:
            for job in jobs:
                cid = job.job_id or uuid.uuid4().hex[:12]
                if cid in self._states:
                    raise ValueError(f"clip id already exists: {cid}")
                job = replace(job, job_id=cid)
                self._jobs[cid] = job
                self._states[cid] = ClipState(clip_id=cid, batch_id=batch_id, job=asdict(job))
                ids.append(cid)
            self._cond.notify_all()
        if not self.remote:
            for cid in ids:
                self._q.put(cid)
        return ids

    def get(self, clip_id: str) -> Optional[dict]:
        with self._cond:
            self._expire_leases()
            s = self._states.get(clip_id)
            return s.public() if s else None

    def list(self, batch_id: Optional[str] = None) -> list[dict]:
        with self._cond:
            self._expire_leases()
            return [s.public() for s in self._states.values()
                    if batch_id is None or s.batch_id == batch_id]

    def job(self, clip_id: str) -> Optional[ClipJob]:
        return self._jobs.get(clip_id)

    def cancel(self, clip_id: str) -> bool:
        """Cancel a queued clip. A running clip can't be cancelled mid-render."""
        with self._cond:
            s = self._states.get(clip_id)
            if not s or s.status != "queued":
                return False
            self._update(s, status="cancelled", phase="cancelled", message="cancelled")
            return True

    def wait_for_update(self, clip_id: str, after_version: int, timeout: float) -> Optional[dict]:
        """Block until the clip's version > after_version (or timeout). For SSE."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                self._expire_leases()
                s = self._states.get(clip_id)
                if s is None:
                    return None
                if s.version > after_version:
                    return s.public()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return s.public()
                self._cond.wait(min(remaining, 5.0))

    # ---- worker (pull) API --------------------------------------------------

    def claim(self, worker_id: str) -> Optional[tuple[dict, ClipJob]]:
        """Give the oldest queued clip to `worker_id` with a fresh lease."""
        with self._cond:
            self._expire_leases()
            for s in self._states.values():            # insertion order = FIFO
                if s.status == "queued":
                    self._update(s, status="running", phase="claimed", percent=0.0,
                                 message=f"claimed by {worker_id}", worker_id=worker_id,
                                 attempts=s.attempts + 1, error=None,
                                 lease_until=time.time() + self.lease_s)
                    return s.public(), self._jobs[s.clip_id]
            return None

    def _owned(self, clip_id: str, worker_id: str) -> ClipState:
        # caller holds self._cond
        self._expire_leases()
        s = self._states.get(clip_id)
        if s is None or s.status != "running" or s.worker_id != worker_id:
            raise LeaseLost(clip_id)
        return s

    def progress(self, clip_id: str, worker_id: str, phase: str, percent: float,
                 message: str = "") -> dict:
        """Progress report from a worker. Also renews the lease."""
        with self._cond:
            s = self._owned(clip_id, worker_id)
            self._update(s, phase=phase, percent=round(float(percent), 1), message=message,
                         lease_until=time.time() + self.lease_s)
            return s.public()

    def complete(self, clip_id: str, worker_id: str, output_path: str) -> dict:
        with self._cond:
            s = self._owned(clip_id, worker_id)
            self._update(s, status="done", phase="done", percent=100.0,
                         output_path=str(output_path), lease_until=None, message="")
            return s.public()

    def fail(self, clip_id: str, worker_id: str, error: str, retryable: bool = True) -> dict:
        with self._cond:
            s = self._owned(clip_id, worker_id)
            self._finish_attempt(s, f"{worker_id}: {error}", retryable)
            return s.public()

    # ---- internals ----------------------------------------------------------

    def _finish_attempt(self, s: ClipState, error: str, retryable: bool) -> None:
        # caller holds self._cond
        if retryable and s.attempts < self.max_attempts:
            self._update(s, status="queued", phase="queued", percent=0.0, worker_id=None,
                         lease_until=None, error=error,
                         message=f"requeued after attempt {s.attempts}/{self.max_attempts}")
        else:
            self._update(s, status="error", phase="error", worker_id=None,
                         lease_until=None, error=error)

    def _expire_leases(self) -> None:
        # caller holds self._cond
        if not self.remote:
            return
        now = time.time()
        for s in self._states.values():
            if s.status == "running" and s.lease_until is not None and s.lease_until < now:
                self._finish_attempt(s, f"{s.worker_id}: lease expired (worker silent)", True)

    def _update(self, s: ClipState, **kw) -> None:
        # caller holds self._cond
        for k, v in kw.items():
            setattr(s, k, v)
        s.updated_at = time.time()
        s.version += 1
        self._cond.notify_all()

    def _run(self) -> None:
        while True:
            cid = self._q.get()
            with self._cond:
                s = self._states[cid]
                if s.status != "queued":
                    continue
                self._update(s, status="running", phase="starting", percent=0.0,
                             worker_id="local", attempts=s.attempts + 1)
            job = self._jobs[cid]

            def on_progress(p: ClipProgress, _s=s) -> None:
                with self._cond:
                    self._update(_s, phase=p.phase, percent=round(p.percent, 1), message=p.message)

            try:
                out = self._recorder.record(job, on_progress)
                with self._cond:
                    self._update(s, status="done", phase="done", percent=100.0,
                                 output_path=str(out))
            except Exception as e:  # report every failure on the clip
                with self._cond:
                    self._update(s, status="error", phase="error", error=f"{type(e).__name__}: {e}")


# --------------------------------------------------------------------------
# Fake backend (no CS2) for tests and frontend development
# --------------------------------------------------------------------------

class FakeRecorder:
    """Implements ClipRecorder without launching anything. Emits the same
    progress phases and writes a real playable test-pattern mp4 via ffmpeg."""

    def __init__(self, output_dir: str | Path, ffmpeg_exe: str = "ffmpeg",
                 seconds_per_clip: float = 2.0):
        self.output_dir = Path(output_dir)
        self.ffmpeg = ffmpeg_exe
        self.delay = seconds_per_clip

    def record(self, job: ClipJob, progress=None) -> Path:
        cid = job.job_id or uuid.uuid4().hex[:12]
        emit = (lambda ph, pct, msg="": progress(ClipProgress(cid, ph, pct, msg))) \
            if progress else (lambda *a, **k: None)
        emit("preflight", 0, "fake")
        if not Path(job.demo_path).is_file():
            raise FileNotFoundError(job.demo_path)
        emit("loading", 10, "fake load")
        steps = 10
        for i in range(steps):
            time.sleep(self.delay / steps)
            tick = job.rec_start + (job.rec_end - job.rec_start) * (i + 1) // steps
            emit("recording", 20 + 70 * (i + 1) / steps, f"tick {tick}/{job.rec_end}")
        out_dir = self.output_dir / cid
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "clip.mp4"
        dur = max(0.5, (job.rec_end - job.rec_start) / DEMO_TICKRATE)
        if shutil.which(self.ffmpeg) or Path(self.ffmpeg).is_file():
            subprocess.run([self.ffmpeg, "-v", "error", "-y", "-f", "lavfi",
                            "-i", f"testsrc2=size=640x360:rate=30:duration={dur:.2f}",
                            "-pix_fmt", "yuv420p", str(out)], check=True)
        else:
            out.write_bytes(b"")
        emit("done", 100, str(out))
        return out
