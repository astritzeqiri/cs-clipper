"""In-process background jobs with progress, for long work started from the web UI.

Jobs live in memory (they're tied to the server process). The UI polls GET /api/jobs/{id}.
"""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Literal

from pydantic import BaseModel

from .errors import ClipperError

JobStatus = Literal["queued", "running", "done", "error"]


class Job(BaseModel):
    """Public state of a background job."""

    id: str
    kind: str
    title: str
    status: JobStatus = "queued"
    progress: float = 0.0  # 0..1
    message: str = ""
    error: str | None = None
    result: Any = None
    created_at: float
    finished_at: float | None = None


class JobContext:
    """Handed to job functions so they can report progress."""

    def __init__(self, job: Job) -> None:
        self._job = job

    def update(self, progress: float | None = None, message: str | None = None) -> None:
        if progress is not None:
            self._job.progress = max(0.0, min(1.0, progress))
        if message is not None:
            self._job.message = message


class JobRunner:
    """Runs jobs on a small thread pool and keeps the most recent ones for polling."""

    def __init__(self, workers: int = 2, keep: int = 200) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="clipper-job")
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._keep = keep

    def submit(self, kind: str, title: str, fn: Callable[[JobContext], Any]) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, title=title, created_at=time.time())
        with self._lock:
            self._jobs[job.id] = job
            if len(self._jobs) > self._keep:
                for old in sorted(self._jobs.values(), key=lambda j: j.created_at)[: len(self._jobs) - self._keep]:
                    if old.status in ("done", "error"):
                        self._jobs.pop(old.id, None)
        self._pool.submit(self._run, job, fn)
        return job

    def _run(self, job: Job, fn: Callable[[JobContext], Any]) -> None:
        job.status = "running"
        try:
            job.result = fn(JobContext(job))
            job.progress, job.status = 1.0, "done"
        except ClipperError as e:
            job.status, job.error = "error", str(e)
        except Exception as e:  # unexpected: keep the message short, log the trace
            traceback.print_exc()
            job.status, job.error = "error", f"Unexpected error: {e}"
        finally:
            job.finished_at = time.time()

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
