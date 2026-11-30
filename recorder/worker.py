#!/usr/bin/env python3
"""
Pull-based render worker. Runs on the machine that has CS2 + HLAE.

Loop:
  1. Local preflight (recorder.preflight). If it fails - CS2 already running,
     FACEIT running, HLAE missing, ... - do NOT claim; wait and retry. So a
     gaming PC simply pauses rendering while you play.
  2. POST /api/worker/claim. 204 -> sleep poll_interval_s.
  3. Download the demo (cached by name+size), rewrite the job's demo_path.
  4. recorder.HlaeRecorder.record(job, progress) - all VAC safety checks apply.
     Progress is forwarded; a heartbeat thread renews the lease meanwhile.
  5. PUT the mp4 to /api/worker/jobs/{id}/file (marks it done), delete local copy.
     On failure: POST .../fail (the backend requeues up to max_attempts).

    python worker.py --config worker.json            # run forever
    python worker.py --config worker.json --once     # one job then exit
    python worker.py --config worker.json --fake     # FakeRecorder, no CS2

Stdlib only (no pip installs needed on the render machine).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

from clip_service import FakeRecorder
from recorder import (ClipJob, ClipProgress, HlaeRecorder, RecorderConfig, RecordError,
                      SafetyError, preflight)


@dataclass
class WorkerConfig:
    backend_url: str                      # e.g. http://100.64.0.5:8765 (private network)
    token: str = ""                       # or env RECORDER_WORKER_TOKEN (preferred)
    worker_id: str = ""                   # default: hostname
    recorder_config: str = "config.json"  # recorder.py config on this machine
    cache_dir: str = "demo_cache"
    demo_cache_keep: int = 5              # keep N most recent demos
    poll_interval_s: float = 10
    blocked_retry_s: float = 30           # wait when local preflight fails
    heartbeat_s: float = 15
    http_timeout_s: float = 60
    keep_local_clips: bool = False

    @staticmethod
    def load(path: str | Path) -> "WorkerConfig":
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        d = {k: v for k, v in d.items() if not k.startswith("_")}
        unknown = set(d) - {f.name for f in fields(WorkerConfig)}
        if unknown:
            raise ValueError(f"unknown worker config fields: {sorted(unknown)}")
        wc = WorkerConfig(**d)
        wc.token = os.environ.get("RECORDER_WORKER_TOKEN", wc.token)
        wc.worker_id = wc.worker_id or socket.gethostname()
        if not wc.token:
            raise ValueError("no token: set RECORDER_WORKER_TOKEN or 'token' in worker config")
        return wc


class LeaseLostError(Exception):
    pass


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


class Backend:
    def __init__(self, wc: WorkerConfig):
        self.base = wc.backend_url.rstrip("/")
        self.token = wc.token
        self.timeout = wc.http_timeout_s
        self.wid = wc.worker_id

    def _req(self, method: str, path: str, body=None, *, data=None, headers=None,
             query: Optional[dict] = None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        h = {"Authorization": f"Bearer {self.token}"}
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            if e.code == 409:
                raise LeaseLostError(e.read().decode(errors="replace")) from None
            raise

    def claim(self) -> Optional[dict]:
        with self._req("POST", "/api/worker/claim", {"worker_id": self.wid}) as r:
            return None if r.status == 204 else json.load(r)

    def progress(self, cid: str, phase: str, percent: float, message: str = "") -> None:
        with self._req("POST", f"/api/worker/jobs/{cid}/progress",
                       {"worker_id": self.wid, "phase": phase,
                        "percent": max(0.0, min(99.0, percent)), "message": message[:500]}):
            pass

    def fail(self, cid: str, error: str, retryable: bool) -> None:
        with self._req("POST", f"/api/worker/jobs/{cid}/fail",
                       {"worker_id": self.wid, "error": error[:4000], "retryable": retryable}):
            pass

    def download_demo(self, cid: str, url_path: str, dest: Path, on_bytes) -> None:
        part = dest.with_suffix(dest.suffix + ".part")
        with self._req("GET", url_path, query={"worker_id": self.wid}) as r, \
                part.open("wb") as f:
            total = 0
            while chunk := r.read(1024 * 1024):
                f.write(chunk)
                total += len(chunk)
                on_bytes(total)
        part.replace(dest)

    def upload(self, cid: str, path: Path) -> dict:
        size = path.stat().st_size
        with path.open("rb") as f, self._req(
                "PUT", f"/api/worker/jobs/{cid}/file", data=f,
                headers={"Content-Type": "video/mp4", "Content-Length": str(size)},
                query={"worker_id": self.wid}) as r:
            return json.load(r)


class Heartbeat:
    """Forwards progress (throttled) and renews the lease every heartbeat_s."""

    def __init__(self, backend: Backend, cid: str, every: float):
        self.b, self.cid, self.every = backend, cid, every
        self.last = ("claimed", 0.0, "")
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._sent_at = 0.0
        self._sent_phase = ""
        self._lock = threading.Lock()
        self._t = threading.Thread(target=self._loop, daemon=True)

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._t.join(timeout=5)

    def report(self, phase: str, percent: float, message: str = "", force: bool = False):
        with self._lock:
            self.last = (phase, percent, message)
            due = force or phase != self._sent_phase or time.monotonic() - self._sent_at >= 2
        if due:
            self._send()

    def _send(self) -> None:
        if self.lost.is_set():
            return
        with self._lock:
            phase, pct, msg = self.last
            self._sent_at, self._sent_phase = time.monotonic(), phase
        try:
            self.b.progress(self.cid, phase, pct, msg)
        except LeaseLostError:
            log(f"[{self.cid}] lease lost - result will be discarded")
            self.lost.set()
        except Exception as e:  # network blip: next heartbeat retries
            log(f"[{self.cid}] progress post failed: {e}")

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            self._send()


class Worker:
    def __init__(self, wc: WorkerConfig, fake: bool = False):
        self.wc = wc
        self.cfg = RecorderConfig.load(wc.recorder_config)
        self.fake = fake
        self.recorder = (FakeRecorder(Path(self.cfg.output_dir) / "_fake",
                                      ffmpeg_exe=self.cfg.ffmpeg_exe, seconds_per_clip=2)
                         if fake else HlaeRecorder(self.cfg))
        self.backend = Backend(wc)
        self.cache = Path(wc.cache_dir).resolve()
        self.cache.mkdir(parents=True, exist_ok=True)
        self.stop = threading.Event()

    # -- local gate -------------------------------------------------------------
    def blocked_reason(self) -> Optional[str]:
        if self.fake:
            return None
        bad = [c for c in preflight(self.cfg) if c.fatal and not c.ok]
        return "; ".join(f"{c.name} ({c.detail})" if c.detail else c.name for c in bad) or None

    # -- demo cache -------------------------------------------------------------
    def fetch_demo(self, cid: str, demo: dict, hb: Heartbeat) -> Path:
        name = Path(demo["name"]).name  # never trust a path from the server
        if not name.lower().endswith(".dem"):
            raise ValueError(f"refusing non-.dem demo name {name!r}")
        dest = self.cache / f"{demo['size']}_{name}"
        if dest.is_file() and dest.stat().st_size == demo["size"]:
            hb.report("downloading", 5, "demo cached")
            os.utime(dest)
            return dest
        size = max(1, int(demo["size"]))
        log(f"[{cid}] downloading demo {name} ({size / 1e6:.0f} MB)")
        self.backend.download_demo(
            cid, demo["url"], dest,
            lambda n: hb.report("downloading", 1 + 8 * n / size, f"demo {n * 100 // size}%"))
        if dest.stat().st_size != size:
            dest.unlink(missing_ok=True)
            raise RecordError("demo download truncated")
        demos = sorted(self.cache.glob("*.dem"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in demos[self.wc.demo_cache_keep:]:
            old.unlink(missing_ok=True)
        return dest

    # -- one job ----------------------------------------------------------------
    def process(self, claim: dict) -> None:
        cid = claim["clip"]["clip_id"]
        log(f"[{cid}] claimed (attempt {claim['clip']['attempts']})")
        with Heartbeat(self.backend, cid, self.wc.heartbeat_s) as hb:
            try:
                demo_path = self.fetch_demo(cid, claim["demo"], hb)
                job = ClipJob.from_dict({**claim["job"], "demo_path": str(demo_path),
                                         "job_id": cid})

                def on_progress(p: ClipProgress) -> None:
                    # local 0..100 -> backend 10..90 (download before, upload after)
                    hb.report(p.phase, 10 + 0.8 * p.percent, p.message)

                out = self.recorder.record(job, on_progress)
                if hb.lost.is_set():
                    return
                hb.report("uploading", 92, f"uploading {out.stat().st_size / 1e6:.1f} MB",
                          force=True)
                res = self.backend.upload(cid, out)
                log(f"[{cid}] uploaded {res['bytes']} bytes - done")
                if not self.wc.keep_local_clips:
                    shutil.rmtree(out.parent, ignore_errors=True)
            except LeaseLostError:
                log(f"[{cid}] lease lost - dropped")
            except Exception as e:
                retryable = not isinstance(e, ValueError)
                log(f"[{cid}] FAILED ({'retry' if retryable else 'final'}): "
                    f"{type(e).__name__}: {e}")
                try:
                    self.backend.fail(cid, f"{type(e).__name__}: {e}", retryable)
                except Exception as e2:
                    log(f"[{cid}] could not report failure: {e2} (lease will expire)")

    # -- main loop --------------------------------------------------------------
    def run(self, once: bool = False) -> int:
        log(f"worker {self.wc.worker_id} -> {self.backend.base} "
            f"({'FAKE recorder' if self.fake else 'HLAE recorder'})")
        last_block = None
        while not self.stop.is_set():
            reason = self.blocked_reason()
            if reason:
                if reason != last_block:
                    log(f"not claiming jobs: {reason}")
                    last_block = reason
                self.stop.wait(self.wc.blocked_retry_s)
                continue
            if last_block:
                log("preflight OK again - resuming")
                last_block = None
            try:
                claim = self.backend.claim()
            except Exception as e:
                log(f"claim failed: {e}")
                self.stop.wait(self.wc.poll_interval_s)
                continue
            if claim is None:
                if once:
                    log("no jobs")
                    return 0
                self.stop.wait(self.wc.poll_interval_s)
                continue
            self.process(claim)
            if once:
                return 0
        return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CS2 clip render worker (pulls jobs)")
    ap.add_argument("--config", default="worker.json")
    ap.add_argument("--once", action="store_true", help="process at most one job, then exit")
    ap.add_argument("--fake", action="store_true", help="FakeRecorder: never launches CS2")
    a = ap.parse_args(argv)
    w = Worker(WorkerConfig.load(a.config), fake=a.fake)
    signal.signal(signal.SIGINT, lambda *_: w.stop.set())
    return w.run(once=a.once)


if __name__ == "__main__":
    sys.exit(main())
