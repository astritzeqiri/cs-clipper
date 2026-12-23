"""Render highlights in CS2 itself, using the HLAE recorder (the separate `recorder` project).

Instead of cutting a highlight out of an OBS recording, each highlight segment is recorded
from the demo in first person (HLAE, frame by frame) by `recorder.HlaeRecorder`, and the
segments are joined into one clip in the output folder.

The recorder lives in this repo's `recorder/` folder (falls back to a sibling `../recorder`); override with
CLIPPER_RECORDER_DIR. Its config is `<recorder>/config.json` (CLIPPER_RECORDER_CONFIG).
All CS2 safety rules (HLAE + -insecure + sv_lan 1, no FACEIT, no running CS2) are enforced
by the recorder itself, before and during every render.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import ModuleType
from typing import Callable

from .clips import Clip, _unique, clip_filename, record_clip
from .config import Settings, app_home, safe_path, validate_dir
from .errors import ClipperError, PathError
from .models import Highlight

_lock = threading.Lock()  # one CS2 at a time
_mod: ModuleType | None = None


def recorder_dir() -> Path:
    """CLIPPER_RECORDER_DIR, else the in-repo `recorder/` folder, else a sibling `../recorder` checkout."""
    env = os.environ.get("CLIPPER_RECORDER_DIR")
    if env:
        return Path(env).expanduser().resolve()
    repo = Path(__file__).resolve().parent.parent
    for candidate in (repo / "recorder", app_home() / "recorder", repo.parent / "recorder"):
        if (candidate / "recorder.py").is_file():
            return candidate
    return repo / "recorder"


def recorder_config_path() -> Path:
    env = os.environ.get("CLIPPER_RECORDER_CONFIG")
    return Path(env).expanduser().resolve() if env else recorder_dir() / "config.json"


def _load() -> ModuleType:
    global _mod
    if _mod is None:
        path = recorder_dir() / "recorder.py"
        if not path.is_file():
            raise ClipperError(f"HLAE recorder not found at {path} (set CLIPPER_RECORDER_DIR).")
        spec = importlib.util.spec_from_file_location("hlae_recorder", path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hlae_recorder"] = mod  # dataclasses look the module up by name
        spec.loader.exec_module(mod)
        _mod = mod
    return _mod


def _config():
    mod = _load()
    path = recorder_config_path()
    if not path.is_file():
        raise ClipperError(f"Recorder config not found: {path} (set CLIPPER_RECORDER_CONFIG).")
    return mod.RecorderConfig.load(str(path))


def busy() -> bool:
    return _lock.locked()


def _on_windows() -> bool:
    return os.name == "nt"


def status() -> dict:
    """Is in-game rendering possible right now? Runs the recorder's preflight (no game launch)."""
    if not _on_windows():
        return {"available": False, "ok": False, "busy": False, "checks": [],
                "error": "Rendering in CS2 needs a Windows PC with CS2 and HLAE. Cut from a recording instead."}
    try:
        mod, cfg = _load(), _config()
    except ClipperError as e:
        return {"available": False, "ok": False, "busy": busy(), "error": str(e), "checks": []}
    checks = mod.preflight(cfg)
    return {
        "available": True,
        "ok": all(c.ok or not c.fatal for c in checks),
        "busy": busy(),
        "error": None,
        "checks": [{"name": c.name, "ok": c.ok, "fatal": c.fatal, "detail": c.detail} for c in checks],
    }


def _concat(ffmpeg: str, parts: list[Path], out: Path) -> None:
    """Join segments that came out of the same encoder (stream copy, no re-encode)."""
    lst = out.with_suffix(".concat.txt")
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    try:
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                        "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(tmp)],
                       capture_output=True, text=True, check=True)
        tmp.replace(out)
    except subprocess.CalledProcessError as e:
        raise ClipperError(f"ffmpeg could not join the segments of {out.name}: {e.stderr.strip()[-500:]}") from e
    finally:
        lst.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)


def _cleanup_parts(parts: list[Path], recorder_root: Path) -> None:
    """Delete the recorder's per-segment files (`<recorder output>/<job_id>/clip.mp4`) and their folders.

    By then each part was either moved to the final clip name or joined into it.
    """
    for p in parts:
        if p.name == "clip.mp4" and p.parent.name.startswith("clipper_h"):
            p.unlink(missing_ok=True)
        _drop_job_dir(p, recorder_root)


def _drop_job_dir(path: Path, root: Path) -> None:
    """Remove the recorder's per-job folder once its clip has been moved out (only if empty)."""
    d = path.parent
    try:
        if d.resolve() != root.resolve() and d.resolve().is_relative_to(root.resolve()):
            d.rmdir()
    except OSError:
        pass


def _segment_jobs(mod: ModuleType, h: Highlight, demo_path: str, tr: int) -> list:
    """One recorder ClipJob per segment of a highlight (bots are followed by name)."""
    is_human = h.steamid.isdigit()
    return [
        mod.ClipJob(
            demo_path=demo_path, start_tick=int(round(a * tr)), end_tick=int(round(b * tr)),
            steamid=h.steamid if is_human else None,
            player_name=h.name if is_human else h.name.removeprefix("BOT:"),
            spectate_by="steamid" if is_human else "name",
            job_id=f"clipper_h{h.id}_s{k}",
        )
        for k, (a, b) in enumerate(h.segments or [(h.start_s, h.end_s)], 1)
    ]


def _render_batch(mod: ModuleType, cfg, highlights: list[Highlight], demo_path: str, out_dir: Path,
                  map_name: str | None, tr: int, total: int, report) -> dict:
    """All segments of all highlights in as few CS2 launches as possible (recorder.BatchRecorder)."""
    plan = [(h, _segment_jobs(mod, h, demo_path, tr)) for h in highlights]
    jobs = [j for _, js in plan for j in js]
    label = {j.job_id: f"{h.name} R{h.round} {h.type}" for h, js in plan for j in js}
    pct: dict[str, float] = {}  # per segment, only ever increases

    def cb(p) -> None:
        if p.phase not in ("preflight", "launching", "loading") or p.job_id in pct:
            pct[p.job_id] = max(pct.get(p.job_id, 0.0), max(0.0, min(p.percent, 100.0)) / 100)
        report(sum(pct.values()), total, f"{label.get(p.job_id, '')}: {p.message or p.phase}")

    try:
        results = mod.BatchRecorder(cfg).record_batch(jobs, cb)
    except mod.SafetyError as e:
        raise ClipperError(f"Safety check stopped rendering: {e}") from e
    by_id = dict(zip((j.job_id for j in jobs), results))

    clips: list[Clip] = []
    errors: list[str] = []
    for h, js in plan:
        name = f"{h.name} R{h.round} {h.type}"
        parts = [by_id[j.job_id] for j in js]
        bad = [r for r in parts if not isinstance(r, Path)]
        try:
            if bad:
                raise ClipperError(str(bad[0]))
            out = _unique(out_dir / clip_filename(h, map_name))
            if len(parts) == 1:
                shutil.move(str(parts[0]), out)
            else:
                _concat(cfg.ffmpeg_exe, parts, out)
            clips.append(record_clip(h, out))
        except (ClipperError, OSError) as e:
            errors.append(f"{name}: {e}")
        finally:
            _cleanup_parts([p for p in parts if isinstance(p, Path)], Path(cfg.output_dir))
    report(total, total, "done")
    if errors and not clips:
        raise ClipperError("No clips rendered. " + " | ".join(errors))
    return {"clip_ids": [c.id for c in clips], "errors": errors}


def render_many(highlights: list[Highlight], demo_path: str, settings: Settings, *,
                map_name: str | None = None,
                progress: Callable[[float, int, str], None] | None = None) -> dict:
    """Record each highlight in CS2 (one game launch per segment) and register the clips.

    A failed highlight is skipped; a safety stop (FACEIT running, CS2 already open, ...)
    ends the whole batch. Returns {"clip_ids": [...], "errors": [...]}.
    """
    mod, cfg = _load(), _config()
    if err := validate_dir(settings.output_dir, write=True):
        raise PathError(f"Output folder {settings.output_dir or '(not set)'}: {err}")
    out_dir = safe_path(settings.output_dir, settings)
    tr = settings.tickrate
    total = sum(len(h.segments) or 1 for h in highlights)
    report = progress or (lambda *_: None)

    if not _lock.acquire(blocking=False):
        report(0, total, "Waiting for the render that is already running")
        _lock.acquire()
    try:
        if hasattr(mod, "BatchRecorder") and os.environ.get("CLIPPER_RENDER_ONE_BY_ONE") != "1":
            return _render_batch(mod, cfg, highlights, demo_path, out_dir, map_name, tr, total, report)
        recorder = mod.HlaeRecorder(cfg)
        clips: list[Clip] = []
        errors: list[str] = []
        done = 0
        for h in highlights:
            label = f"{h.name} R{h.round} {h.type}"
            segs = h.segments or [(h.start_s, h.end_s)]
            is_human = h.steamid.isdigit()
            parts: list[Path] = []
            try:
                for k, (a, b) in enumerate(segs, 1):
                    job = mod.ClipJob(
                        demo_path=demo_path, start_tick=int(round(a * tr)), end_tick=int(round(b * tr)),
                        steamid=h.steamid if is_human else None,
                        player_name=h.name.removeprefix("BOT:") if not is_human else h.name,
                        spectate_by="steamid" if is_human else "name",
                        job_id=f"clipper_h{h.id}_s{k}",
                    )
                    base = done
                    seg = f" (part {k}/{len(segs)})" if len(segs) > 1 else ""

                    def cb(p, base=base, seg=seg) -> None:
                        report(base + max(0.0, min(p.percent, 100.0)) / 100, total,
                               f"{label}{seg}: {p.phase} {p.percent:.0f}%")

                    parts.append(Path(recorder.record(job, cb)))
                    done += 1
                out = _unique(out_dir / clip_filename(h, map_name))
                if len(parts) == 1:
                    shutil.move(str(parts[0]), out)
                else:
                    _concat(cfg.ffmpeg_exe, parts, out)
                clips.append(record_clip(h, out))
            except mod.SafetyError as e:
                raise ClipperError(f"Safety check stopped rendering at {label}: {e}") from e
            except (mod.RecordError, ClipperError, OSError) as e:
                errors.append(f"{label}: {e}")
                done = max(done, sum(len(x.segments) or 1 for x in highlights[: highlights.index(h) + 1]))
            finally:
                _cleanup_parts(parts, Path(cfg.output_dir))
        report(total, total, "done")
        if errors and not clips:
            raise ClipperError("No clips rendered. " + " | ".join(errors))
        return {"clip_ids": [c.id for c in clips], "errors": errors}
    finally:
        _lock.release()
