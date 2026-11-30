"""Cutting highlights out of an OBS recording with ffmpeg.

Time model: every highlight segment is in *demo seconds* (tick / tickrate). The recording
is aligned with one number, the sync offset:

    recording_time = demo_time + offset

`calibrate_offset()` derives it from the moment round 1 goes live in the recording.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import db
from .config import Settings, safe_path, validate_dir
from .errors import ClipperError, FfmpegMissingError, PathError
from .models import Highlight

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".flv", ".ts", ".webm"}


@dataclass
class Clip:
    """A cut clip on disk."""

    id: int
    demo_id: int | None
    highlight_id: int | None
    path: str
    filename: str
    player: str
    type: str
    round: int
    duration_s: float
    size: int
    created_at: str


def ffmpeg_bin(name: str = "ffmpeg") -> str:
    """Absolute path of ffmpeg/ffprobe, or a clear error telling the user how to install it."""
    path = shutil.which(name)
    if not path:
        raise FfmpegMissingError(
            f"{name} was not found on PATH. Install it with `brew install ffmpeg` (macOS), "
            "`sudo apt install ffmpeg` (Debian/Ubuntu) or from https://ffmpeg.org/download.html."
        )
    return path


def probe(recording: Path) -> tuple[float, bool]:
    """Return (duration in seconds, has_audio) for a video file."""
    try:
        out = subprocess.run(
            [ffmpeg_bin("ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type",
             "-of", "json", str(recording)],
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout
    except subprocess.CalledProcessError as e:
        raise ClipperError(f"Could not read recording {recording.name}: {e.stderr.strip() or e}") from e
    info = json.loads(out)
    duration = float(info.get("format", {}).get("duration") or 0)
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    if duration <= 0:
        raise ClipperError(f"{recording.name} has no readable duration; is it a finished recording?")
    return duration, has_audio


def parse_timestamp(value: str) -> float:
    """'1:02:03.5', '2:13', '133.5' -> seconds."""
    parts = value.strip().split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError as e:
        raise ClipperError(f"Not a timestamp: {value!r} (use seconds, m:ss or h:mm:ss)") from e
    secs = 0.0
    for n in nums:
        secs = secs * 60 + n
    return secs


def calibrate_offset(round1_live_demo_s: float, round1_live_recording_s: float) -> float:
    """Offset so that round 1 going live in the demo lines up with the same moment in the recording."""
    return round(round1_live_recording_s - round1_live_demo_s, 3)


def _slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text or "player"


def clip_filename(h: Highlight, map_name: str | None) -> str:
    """`playername_map_r14_ace.mp4` (map prefix 'de_' dropped)."""
    mp = _slug((map_name or "map").removeprefix("de_"))
    kind = h.tags[0] if h.type == "clutch" and h.tags else h.type  # e.g. 1v3
    return f"{_slug(h.name)}_{mp}_r{h.round}_{_slug(kind)}.mp4"


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(2, 1000):
        candidate = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise ClipperError(f"Too many clips named {path.name}")


def recording_segments(h: Highlight, offset: float, duration: float) -> list[tuple[float, float]]:
    """Map a highlight's demo-time segments into the recording, clamped to its length."""
    segs = h.segments or [(h.start_s, h.end_s)]
    out = []
    for a, b in segs:
        ra, rb = max(0.0, a + offset), min(duration, b + offset)
        if rb - ra >= 0.5:
            out.append((round(ra, 3), round(rb, 3)))
    if not out:
        first = segs[0][0] + offset
        raise ClipperError(
            f"Round {h.round} {h.type} ({h.name}) is at {first:.0f}s in the recording, which is outside its "
            f"0–{duration:.0f}s. Check the sync offset."
        )
    return out


def build_ffmpeg_cmd(recording: Path, segments: list[tuple[float, float]], out: Path, has_audio: bool,
                     fast: bool = False) -> list[str]:
    """ffmpeg command that cuts (and joins) segments into one file.

    Default: re-encode (frame-accurate, joins cleanly). `fast`: stream copy of a single
    segment, which is instant but snaps to keyframes.
    """
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y"]
    if fast and len(segments) == 1:
        a, b = segments[0]
        return cmd + ["-ss", f"{a}", "-t", f"{b - a:.3f}", "-i", str(recording), "-c", "copy",
                      "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out)]
    for a, b in segments:  # one input per segment, each fast-seeked (accurate when re-encoding)
        cmd += ["-ss", f"{a}", "-t", f"{b - a:.3f}", "-i", str(recording)]
    n = len(segments)
    streams = "".join(f"[{i}:v:0]" + (f"[{i}:a:0]" if has_audio else "") for i in range(n))
    graph = f"{streams}concat=n={n}:v=1:a={1 if has_audio else 0}[v]" + ("[a]" if has_audio else "")
    cmd += ["-filter_complex", graph, "-map", "[v]"]
    if has_audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out)]
    return cmd


def cut_highlight(h: Highlight, recording: Path, offset: float, out_dir: Path, map_name: str | None,
                  *, fast: bool = False, probe_info: tuple[float, bool] | None = None) -> Path:
    """Cut one highlight from the recording into out_dir. Returns the new file's path."""
    duration, has_audio = probe_info or probe(recording)
    segs = recording_segments(h, offset, duration)
    out = _unique(out_dir / clip_filename(h, map_name))
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    cmd = build_ffmpeg_cmd(recording, segs, tmp, has_audio, fast)
    try:
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        tmp.replace(out)
    except subprocess.CalledProcessError as e:
        raise ClipperError(f"ffmpeg failed on {out.name}: {e.stderr.strip()[-500:]}") from e
    finally:
        tmp.unlink(missing_ok=True)
    return out


def cut_many(highlights: list[Highlight], recording: str, offset: float, settings: Settings, *,
             map_name: str | None = None, fast: bool = False, home: Path | None = None,
             progress: Callable[[int, int, str], None] | None = None) -> list[Clip]:
    """Cut several highlights (any players) from one recording; records each clip in the DB."""
    if err := validate_dir(settings.output_dir, write=True):
        raise PathError(f"Output folder {settings.output_dir or '(not set)'}: {err}")
    rec = safe_path(recording, settings)
    if not rec.is_file():
        raise PathError(f"Recording not found: {rec}")
    out_dir = safe_path(settings.output_dir, settings)
    info = probe(rec)
    clips: list[Clip] = []
    for i, h in enumerate(highlights, 1):
        if progress:
            progress(i - 1, len(highlights), f"{h.name} R{h.round} {h.type}")
        path = cut_highlight(h, rec, offset, out_dir, map_name, fast=fast, probe_info=info)
        clips.append(record_clip(h, path, home))
    if progress:
        progress(len(highlights), len(highlights), "done")
    with db.connect(home) as conn:
        if highlights and highlights[0].demo_id:
            conn.execute("UPDATE demos SET recording_path = ?, sync_offset = ? WHERE id = ?",
                         (str(rec), offset, highlights[0].demo_id))
    return clips


def record_clip(h: Highlight, path: Path, home: Path | None = None) -> Clip:
    with db.connect(home) as conn:
        cur = conn.execute(
            "INSERT INTO clips (demo_id, highlight_id, path, player, type, round, duration_s) VALUES (?,?,?,?,?,?,?)",
            (h.demo_id, h.id, str(path), h.name, h.type, h.round, h.duration_s),
        )
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _clip(row)


def _clip(row) -> Clip:
    p = Path(row["path"])
    return Clip(id=row["id"], demo_id=row["demo_id"], highlight_id=row["highlight_id"], path=str(p),
                filename=p.name, player=row["player"], type=row["type"], round=row["round"],
                duration_s=row["duration_s"], size=p.stat().st_size if p.exists() else 0,
                created_at=row["created_at"])


def list_clips(home: Path | None = None) -> list[Clip]:
    """All recorded clips that still exist on disk (rows for deleted files are dropped)."""
    with db.connect(home) as conn:
        rows = conn.execute("SELECT * FROM clips ORDER BY created_at DESC, id DESC").fetchall()
        gone = [r["id"] for r in rows if not Path(r["path"]).exists()]
        for cid in gone:
            conn.execute("DELETE FROM clips WHERE id = ?", (cid,))
    return [_clip(r) for r in rows if r["id"] not in gone]


def delete_clip(clip_id: int, settings: Settings, home: Path | None = None) -> None:
    """Delete a clip file (only inside the output folder) and its DB row."""
    with db.connect(home) as conn:
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        if not row:
            raise ClipperError(f"Unknown clip {clip_id}")
        path = safe_path(row["path"], settings)
        path.unlink(missing_ok=True)
        conn.execute("DELETE FROM clips WHERE id = ?", (clip_id,))


EXPORT_VERSION = 1


def export_highlights(info, match, highlights: list[Highlight]) -> dict:
    """Render-job handoff for an external recorder (e.g. a Windows PC with CS2 + CS Demo Manager).

    Everything is in demo ticks so the recorder can seek with demo_gototick and spectate
    `pov_steamid`. Each highlight renders to one file named `output_name`.
    """
    tr = match.tickrate
    name = Path(info.filename).name
    parts = name.split("-")
    match_id = "-".join(parts[:6]) if name.startswith("1-") and len(parts) >= 6 else None
    return {
        "version": EXPORT_VERSION,
        "demo": {
            "filename": name,
            "faceit_match_id": match_id,
            "map": match.map,
            "tickrate": tr,
            "size": info.size,
            "rounds": len(match.rounds),
            "round1_live_tick": match.rounds[0].live_tick if match.rounds else None,
        },
        "players": [{"steamid": p.steamid, "name": p.name, "team": p.team, "team_name": p.team_name}
                    for p in match.players],
        "highlights": [
            {
                "id": h.id,
                "pov_steamid": h.steamid,
                "pov_name": h.name,
                "type": h.type,
                "label": h.tags[0] if h.type == "clutch" and h.tags else h.type,
                "round": h.round,
                "score": h.score,
                "description": h.description,
                "tags": h.tags,
                "output_name": clip_filename(h, match.map),
                "segments": [
                    {"start_tick": int(round(a * tr)), "end_tick": int(round(b * tr)), "start_s": a, "end_s": b}
                    for a, b in (h.segments or [(h.start_s, h.end_s)])
                ],
            }
            for h in highlights
        ],
    }


def list_recordings(settings: Settings) -> list[dict]:
    """Video files in the recordings folder, newest first."""
    if not settings.recordings_dir or validate_dir(settings.recordings_dir):
        return []
    root = safe_path(settings.recordings_dir, settings)
    files = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"path": str(p), "filename": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime}
            for p in files]
