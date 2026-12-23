#!/usr/bin/env python3
"""
Offline CS2 clip recorder: renders clips from local .dem files with HLAE
(AfxHookSource2, frame-by-frame via mirv_streams) and muxes audio with ffmpeg.

Public interface (backend-agnostic):

    record(job: ClipJob, progress: ProgressCallback | None = None) -> Path

Anything that implements ClipRecorder.record() can replace HlaeRecorder later.

SAFETY (VAC), enforced in code, not configurable:
  * CS2 is only ever started *by HLAE* with "-insecure +sv_lan 1".
  * After launch, the real cs2.exe command line is read back from Windows and
    the clip is aborted (process killed) if those flags are missing.
  * Refuses to start if cs2.exe is already running (never injects into a
    running game) or if any FACEIT process or the FACEITService service is
    running. The FACEIT AC boot-time kernel driver alone is allowed.
  * The FACEIT check is repeated while CS2 is open; if the FACEIT client
    starts mid-clip, CS2 is killed.
  * Only local .dem playback; console commands that connect/join/load maps
    are rejected.

Usage:
    python recorder.py --config config.json --jobs jobs.json --dry-run
    python recorder.py --config config.json --jobs jobs.json

Stdlib only, Python 3.10+.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

STEAMID64_BASE = 76561197960265728  # SteamID64 -> 32-bit account id offset
DEMO_TICKRATE = 64                  # CS2 demos (incl. FACEIT) run at 64 ticks/s

# Non-negotiable CS2 launch flags. Checked in the built command line AND
# against the live cs2.exe process after launch.
REQUIRED_CS2_FLAGS = ("-insecure", "+sv_lan 1")

# First word of console commands that must never appear in user-supplied
# extra commands (anything that could connect to / host a server).
FORBIDDEN_COMMANDS = {
    "connect", "retry", "redirect", "map", "changelevel", "map_workshop",
    "host_workshop_map", "host_workshop_collection", "sv_lan", "playcast",
    "mirv_exec",
}
FORBIDDEN_PREFIXES = ("mm_", "matchmaking", "party_", "lobby_")

# Prefix for generated cfg files (written to <game>\csgo\cfg).
CFG_PREFIX = "clipper_"
CONSOLE_MARK = "CLIPPER"

VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".avi")


class SafetyError(RuntimeError):
    """A VAC/safety precondition failed. Nothing was launched (or it was killed)."""


class RecordError(RuntimeError):
    """Recording failed after launch."""


# --------------------------------------------------------------------------
# Data types
# --------------------------------------------------------------------------

@dataclass
class ClipJob:
    """One clip. Ticks are demo ticks (the same numbers demo_gototick uses).

    Player selection (spectate_by). A small HLAE script (mirv_script_load) is
    generated that finds the player's controller entity each frame and issues
    `spec_player <entity index>` whenever the camera is on someone else - the
    same mechanism as HLAE's own mirv_script_spec_lock snippet.
      "auto"    -> steamid if given, else player_slot, else player_name
      "steamid" -> match controller.getSteamId() against SteamID64
                   (also accepts the 32-bit account id)
      "name"    -> match controller.getSanitizedPlayerName() (case-insensitive)
      "slot"    -> player_slot = controller entity index (1..64), as listed
                   by `mirv_script_spec_lock list`
      "none"    -> don't touch the camera
    """
    demo_path: str
    start_tick: int
    end_tick: int
    steamid: Optional[str] = None          # SteamID64, e.g. "76561198000000000"
    player_name: Optional[str] = None
    player_slot: Optional[int] = None
    spectate_by: str = "auto"
    pad_before_ticks: int = 0              # padding added around [start, end]
    pad_after_ticks: int = 0
    job_id: Optional[str] = None

    @staticmethod
    def from_dict(d: dict) -> "ClipJob":
        known = {f for f in ClipJob.__dataclass_fields__}
        unknown = set(d) - known
        if unknown:
            raise ValueError(f"unknown job fields: {sorted(unknown)}")
        return ClipJob(**d)

    @property
    def rec_start(self) -> int:
        return max(0, int(self.start_tick) - int(self.pad_before_ticks))

    @property
    def rec_end(self) -> int:
        return int(self.end_tick) + int(self.pad_after_ticks)


@dataclass
class ClipProgress:
    job_id: str
    phase: str        # preflight|launching|loading|recording|finalizing|done|error
    percent: float    # 0..100 (recording phase uses demo tick from console log)
    message: str = ""


ProgressCallback = Callable[[ClipProgress], None]


class ClipRecorder(Protocol):
    def record(self, job: ClipJob, progress: Optional[ProgressCallback] = None) -> Path: ...


@dataclass
class RecorderConfig:
    hlae_exe: str                       # ...\HLAE\HLAE.exe
    cs2_exe: str                        # ...\game\bin\win64\cs2.exe
    output_dir: str                     # final clips go to <output_dir>\<job_id>\clip.mp4
    width: int = 1920
    height: int = 1080
    fps: int = 60
    # Built-in HLAE ffmpeg preset, or "" to use ffmpeg_custom_options below.
    ffmpeg_preset: str = "afxFfmpegYuv420p"
    # If set, registered as custom preset "clipperFfmpeg". Use {QUOTE} for
    # quotes; see HLAE wiki "HLAE recording path reference".
    ffmpeg_custom_options: str = ""
    record_audio: bool = True           # mirv_streams record startMovieWav
    ffmpeg_exe: str = "ffmpeg"          # used for muxing audio + verifying output
    ffprobe_exe: str = "ffprobe"
    preroll_ticks: int = 192            # seek this far before rec_start (3 s)
    bootstrap_tick: int = 32            # tick at which the seek is triggered
    quit_delay_ticks: int = 64          # quit this long after record end
    # Hide demo playback UI but keep the killfeed. Runs `hide_ui_lead_ticks`
    # before recording starts. `demoui` is a TOGGLE; the panel is open after
    # playdemo (seen in the first real test), so one toggle closes it.
    hide_demo_ui: bool = True
    hide_ui_lead_ticks: int = 64
    hide_ui_commands: list[str] = field(default_factory=lambda: [
        "demoui",
        # from HLAE's own mirv_panorama help text:
        "mirv_panorama panelStyle panelId=trueview_row opacity=0",
    ])
    extra_commands: list[str] = field(default_factory=lambda: [
        "cl_draw_only_deathnotices 1",
    ])
    extra_launch_args: list[str] = field(default_factory=list)  # e.g. ["-fullscreen"]
    # Timeouts (seconds)
    process_start_timeout_s: float = 90
    first_frame_timeout_s: float = 300  # launch -> video file appears
    stall_timeout_s: float = 90         # video file stops growing while recording
    clip_timeout_s: float = 1800        # whole clip hard cap
    exit_timeout_s: float = 60          # after record end, wait for cs2 to quit
    keep_raw: bool = False              # keep HLAE raw take folder after muxing

    @staticmethod
    def load(path: str | Path) -> "RecorderConfig":
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        d = {k: v for k, v in d.items() if not k.startswith("_")}  # allow _comment keys
        known = set(RecorderConfig.__dataclass_fields__)
        unknown = set(d) - known
        if unknown:
            raise ValueError(f"unknown config fields: {sorted(unknown)}")
        return RecorderConfig(**d)

    # Derived paths
    @property
    def hook_dll(self) -> Path:
        # Verified: HLAE wiki "AfxHookSource2" -> x64 sub-folder.
        return Path(self.hlae_exe).parent / "x64" / "AfxHookSource2.dll"

    @property
    def game_dir(self) -> Path:
        # cs2.exe lives in <...>\game\bin\win64
        return Path(self.cs2_exe).parents[2]

    @property
    def cfg_dir(self) -> Path:
        return self.game_dir / "csgo" / "cfg"

    @property
    def console_log(self) -> Path:
        return self.game_dir / "csgo" / "console.log"  # written because of -condebug


# --------------------------------------------------------------------------
# Windows process helpers (stdlib only)
# --------------------------------------------------------------------------

def _process_names() -> list[str]:
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                         text=True, check=True).stdout
    return [row[0] for row in csv.reader(io.StringIO(out)) if row]


def _service_running(name: str) -> bool:
    r = subprocess.run(["sc", "query", name], capture_output=True, text=True)
    return r.returncode == 0 and "RUNNING" in r.stdout


def _faceit_running() -> list[str]:
    """FACEIT user-mode processes and the FACEITService service block recording.

    The FACEIT AC kernel driver (service "FACEIT", FACEIT_AC.sys) is
    SYSTEM_START and loaded on every boot, so it is deliberately allowed;
    see _faceit_driver_loaded() for the informational check.
    """
    hits = sorted({n for n in _process_names() if "faceit" in n.lower()})
    if _service_running("FACEITService"):
        hits.append("service:FACEITService")
    return hits


def _faceit_driver_loaded() -> bool:
    return _service_running("FACEIT")


def _cs2_processes() -> list[dict]:
    """[{pid, cmdline}] for every running cs2.exe."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='cs2.exe'\" | "
          "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, text=True)
    txt = r.stdout.strip()
    if not txt:
        return []
    data = json.loads(txt)
    if isinstance(data, dict):
        data = [data]
    return [{"pid": int(p["ProcessId"]), "cmdline": p.get("CommandLine") or ""} for p in data]


def _kill(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def _steam_running() -> bool:
    return any(n.lower() == "steam.exe" for n in _process_names())


# --------------------------------------------------------------------------
# Keep the player's CS2 settings
# --------------------------------------------------------------------------
# CS2 saves its video mode on exit (we launch windowed at cfg.width x cfg.height) and every
# console variable our cfgs set (cl_draw_only_deathnotices, ...). These are the player's own
# settings, so they are copied before launch and copied back after CS2 has exited.

SETTINGS_FILES = ("cs2_video.txt", "cs2_machine_convars.vcfg",
                  "cs2_user_convars_*.vcfg", "cs2_user_keys_*.vcfg")
SETTINGS_BACKUP = "_cs2_settings_backup"
SETTINGS_PENDING = "PENDING"  # written once the backup is complete; removed after restoring


def _steam_roots(cfg: "RecorderConfig") -> list[Path]:
    roots = [p for p in Path(cfg.cs2_exe).parents if p.name.lower() == "steamapps"]
    roots = [p.parent for p in roots]
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            roots.append(Path(winreg.QueryValueEx(k, "SteamPath")[0]))
    except (OSError, ImportError):
        pass
    out: list[Path] = []
    for r in roots:
        if r.is_dir() and all(r.resolve() != o.resolve() for o in out):
            out.append(r)
    return out


def cs2_settings_dirs(cfg: "RecorderConfig") -> list[Path]:
    """<steam>/userdata/<account>/730/local/cfg for every Steam account on this PC."""
    return [d for root in _steam_roots(cfg) for d in sorted((root / "userdata").glob("*/730/local/cfg"))
            if d.is_dir()]


class Cs2SettingsGuard:
    """backup() before launching CS2, restore() after it has exited."""

    def __init__(self, cfg: "RecorderConfig"):
        self.cfg = cfg
        self.dir = Path(cfg.output_dir) / SETTINGS_BACKUP

    def _files(self, d: Path) -> list[Path]:
        return sorted({f for pat in SETTINGS_FILES for f in d.glob(pat) if f.is_file()})

    def backup(self) -> None:
        marker = self.dir / SETTINGS_PENDING
        if marker.exists():
            # A previous render was interrupted before restoring. Its backup still holds the
            # player's settings; put them back first, unless CS2 has been played since.
            self._restore_leftover(marker)
        shutil.rmtree(self.dir, ignore_errors=True)
        for d in cs2_settings_dirs(self.cfg):
            dest = self.dir / d.parents[2].name  # account id
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "source.txt").write_text(str(d), encoding="utf-8")
            for f in self._files(d):
                shutil.copy2(f, dest / f.name)
        self.dir.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(time.time()), encoding="utf-8")

    def _restore_leftover(self, marker: Path) -> None:
        try:
            started = float(marker.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            started = marker.stat().st_mtime
        window = self.cfg.clip_timeout_s + self.cfg.exit_timeout_s + 600
        newest = max((f.stat().st_mtime for d in cs2_settings_dirs(self.cfg) for f in self._files(d)),
                     default=0.0)
        if newest <= started + window:  # last written by our render, not by the player
            self.restore()

    def restore(self, wait_s: float = 30) -> bool:
        """Copy the backed-up files back. Returns False if CS2 is still running (nothing done)."""
        marker = self.dir / SETTINGS_PENDING
        if not marker.exists():
            return True
        t0 = time.monotonic()
        while _cs2_processes():  # CS2 writes its settings while exiting
            if time.monotonic() - t0 > wait_s:
                return False
            time.sleep(1)
        for acc in self.dir.iterdir():
            src = acc / "source.txt"
            if not (acc.is_dir() and src.exists()):
                continue
            target = Path(src.read_text(encoding="utf-8").strip())
            if not target.is_dir():
                continue
            for f in acc.iterdir():
                if f.name != "source.txt":
                    # copyfile (not copy2): a fresh mtime so Steam Cloud keeps this version.
                    try:
                        shutil.copyfile(f, target / f.name)
                    except OSError as e:
                        print(f"warning: could not restore {target / f.name}: {e}", file=sys.stderr)
                        return False  # keep the backup; retried before the next render
        shutil.rmtree(self.dir, ignore_errors=True)
        return True


def _has_required_flags(cmdline: str) -> bool:
    norm = " ".join(cmdline.split()).lower()
    return all(f in norm for f in REQUIRED_CS2_FLAGS)


# --------------------------------------------------------------------------
# Command generation
# --------------------------------------------------------------------------

def _clean_arg(s: str) -> str:
    """Strip characters that could break out of a console argument."""
    return re.sub(r'["\';\r\n]', "", str(s)).strip()


def _check_console_commands(cmds: list[str]) -> None:
    for raw in cmds:
        for part in re.split(r"[;\n]", raw):
            words = part.strip().split()
            if not words:
                continue
            w = words[0].lower()
            if w in FORBIDDEN_COMMANDS or w.startswith(FORBIDDEN_PREFIXES):
                raise SafetyError(f"forbidden console command in config: {part.strip()!r}")


def spectate_target(job: ClipJob) -> Optional[dict]:
    """Resolve the job's spectate settings to {mode, value} (or None)."""
    by = job.spectate_by
    if by == "auto":
        by = ("steamid" if job.steamid else
              "slot" if job.player_slot is not None else
              "name" if job.player_name else "none")
    if by == "none":
        return None
    if by in ("steamid", "accountid"):
        if not job.steamid or not str(job.steamid).isdigit():
            raise ValueError("spectate_by=steamid needs a numeric SteamID64")
        sid = int(job.steamid)
        if sid <= STEAMID64_BASE:
            raise ValueError(f"steamid {job.steamid} is not a SteamID64")
        return {"mode": "steamid", "steamid64": str(sid),
                "accountid": str(sid - STEAMID64_BASE)}
    if by == "slot":
        if job.player_slot is None or not 1 <= int(job.player_slot) <= 64:
            raise ValueError("spectate_by=slot needs player_slot 1..64 (entity index)")
        return {"mode": "slot", "index": int(job.player_slot)}
    if by == "name":
        if not job.player_name:
            raise ValueError("spectate_by=name needs player_name")
        return {"mode": "name", "name": _clean_arg(job.player_name).lower()}
    raise ValueError(f"unknown spectate_by: {job.spectate_by!r}")


SPEC_SCRIPT_TEMPLATE = r'''"use strict";
// generated by recorder.py - keeps the demo camera on one player.
// Only ever executes `spec_player <index>`.
{
    const id = 'clipper_spec_lock';
    const TARGET = __TARGET__;
    const OBSERVER_MODE_POV = 2;
    let frame = 0, lastIdx = -1, lastExec = -1000;
    function matches(e) {
        if (TARGET.mode === 'slot') return false;
        if (TARGET.mode === 'name') {
            const n = (e.getSanitizedPlayerName() || '').toLowerCase();
            return n === TARGET.name;
        }
        const s = String(e.getSteamId());
        return s === TARGET.steamid64 || s === TARGET.accountid;
    }
    function findTarget() {
        if (TARGET.mode === 'slot') return TARGET.index;
        for (let i = 1; i <= 64; i++) {
            const e = mirv.getEntityFromIndex(i);
            if (null !== e && e.isPlayerController() && matches(e)) return i;
        }
        return null;
    }
    function observedIdx() {
        const lc = mirv.getEntityFromSplitScreenPlayer(0);
        if (null === lc) return null;
        const pawn = mirv.getEntityFromIndex(mirv.getHandleEntryIndex(lc.getPlayerPawnHandle()));
        if (null === pawn || OBSERVER_MODE_POV !== pawn.getObserverMode()) return null;
        const t = mirv.getEntityFromIndex(mirv.getHandleEntryIndex(pawn.getObserverTargetHandle()));
        if (null === t) return null;
        return mirv.getHandleEntryIndex(t.getPlayerControllerHandle());
    }
    // Progress: `echo` output does not reach console.log, mirv.message does.
    const REPORT_EVERY = 32;
    let lastReported = -1;
    function reportTick() {
        let t;
        try { t = mirv.getDemoTick(); } catch (err) { return; }
        if (typeof t !== 'number' || t < 0) return;
        const bucket = Math.floor(t / REPORT_EVERY);
        if (bucket !== lastReported) {
            lastReported = bucket;
            mirv.message('__MARK___TICK ' + t + '\n');
        }
    }
    mirv.events.clientFrameStageNotify.off(id);
    mirv.events.clientFrameStageNotify.on(id, (e) => {
        if (e.isBefore || !mirv.isPlayingDemo()) return;
        frame++;
        reportTick();
        if (TARGET === null) return;
        const idx = findTarget();
        if (idx === null) {
            if (frame % 600 === 1) mirv.message('__MARK___SPEC_NOTFOUND\n');
            return;
        }
        if (idx !== lastIdx) {
            const c = mirv.getEntityFromIndex(idx);
            const nm = c ? c.getSanitizedPlayerName() : '?';
            mirv.message('__MARK___SPEC_TARGET ' + idx + ' ' + nm + '\n');
            lastIdx = idx;
        }
        if (observedIdx() !== idx && frame - lastExec >= 8) {
            mirv.exec('spec_player ' + idx);
            lastExec = frame;
        }
    });
}
'''


def build_spec_script(job: ClipJob) -> Optional[str]:
    """HLAE script: tick progress reporting + optional spectate lock.
    Always generated (progress needs it); TARGET is null for spectate_by=none."""
    target = spectate_target(job)
    return (SPEC_SCRIPT_TEMPLATE
            .replace("__TARGET__", json.dumps(target))
            .replace("__MARK__", CONSOLE_MARK))


def build_cfgs(cfg: RecorderConfig, job: ClipJob, raw_dir: Path,
               spec_script: Optional[Path] = None) -> dict[str, str]:
    """Return {filename: content} for the cfg files written to <game>\\csgo\\cfg.

    Commands scheduled with mirv_cmd call `exec <file>` so that no nested
    quoting is needed inside mirv_cmd's quoted argument.
    """
    _check_console_commands(cfg.extra_commands)
    start, end = job.rec_start, job.rec_end
    seek = max(0, start - cfg.preroll_ticks)
    p = CFG_PREFIX

    files: dict[str, str] = {}
    files[f"{p}seek.cfg"] = f"demo_gototick {seek}\ndemo_resume\n"
    files[f"{p}rec_start.cfg"] = "mirv_streams record start\n"
    files[f"{p}rec_end.cfg"] = "mirv_streams record end\n"

    raw = str(raw_dir)
    lines = [
        "// generated by recorder.py - local demo playback only",
        "mirv_cmd clear",
        "mirv_cmd enabled 1",
        f'mirv_streams record name "{raw}"',
        f"mirv_streams record fps {int(cfg.fps)}",
        f"mirv_streams record startMovieWav {1 if cfg.record_audio else 0}",
    ]
    if cfg.ffmpeg_custom_options:
        opts = cfg.ffmpeg_custom_options.replace('"', "{QUOTE}")
        lines.append(f'mirv_streams settings add ffmpeg clipperFfmpeg "{opts}"')
        preset = "clipperFfmpeg"
    else:
        preset = cfg.ffmpeg_preset
    lines += [
        "mirv_streams add normal clip",
        f"mirv_streams edit clip settings {preset}",
    ]
    lines += list(cfg.extra_commands)
    if spec_script is not None:
        lines.append(f'mirv_script_load "{spec_script}"')

    def at(tick: int, cmd: str) -> str:
        return f'mirv_cmd addAtTick {int(tick)} "{cmd}"'

    if seek > cfg.bootstrap_tick + DEMO_TICKRATE:
        lines.append(at(cfg.bootstrap_tick, f"exec {p}seek"))
    if cfg.hide_demo_ui and cfg.hide_ui_commands:
        _check_console_commands(cfg.hide_ui_commands)
        files[f"{p}hide_ui.cfg"] = "\n".join(cfg.hide_ui_commands) + "\n"
        lines.append(at(max(seek + 8, start - cfg.hide_ui_lead_ticks), f"exec {p}hide_ui"))
    lines.append(at(start, f"exec {p}rec_start"))
    lines.append(at(end, f"exec {p}rec_end"))
    lines.append(at(end + cfg.quit_delay_ticks, "quit"))
    lines.append(f'playdemo "{Path(job.demo_path)}"')
    files[f"{p}job.cfg"] = "\n".join(lines) + "\n"
    return files


# --------------------------------------------------------------------------
# Batch sessions: many clips from one demo in ONE CS2 launch
# --------------------------------------------------------------------------

# Spectate script variant: one target per clip, picked by the current demo tick.
_SEG_DECL = """const SEGMENTS = __SEGMENTS__;  // [{a, b, target}] in demo ticks, sorted
    let TARGET = null, segIdx = -2;
    function pickSegment(t) {
        for (let i = 0; i < SEGMENTS.length; i++)
            if (t >= SEGMENTS[i].a && t <= SEGMENTS[i].b) return i;
        return -1;
    }"""
_SEG_PICK = """        let nowTick = -1;
        try { nowTick = mirv.getDemoTick(); } catch (err) {}
        const si = pickSegment(nowTick);
        if (si !== segIdx) { segIdx = si; TARGET = si >= 0 ? SEGMENTS[si].target : null; lastIdx = -1; }
"""


def build_batch_spec_script(segments: list[dict]) -> str:
    """Spectate/progress script for a batch: segments = [{a, b, target}] (target as spectate_target())."""
    text = SPEC_SCRIPT_TEMPLATE
    for old, new in (("const TARGET = __TARGET__;", _SEG_DECL),
                     ("        if (TARGET === null) return;\n", _SEG_PICK + "        if (TARGET === null) return;\n")):
        if old not in text:  # template changed: fail loudly rather than record the wrong player
            raise RuntimeError(f"spec script template missing {old.strip()!r}")
        text = text.replace(old, new)
    return text.replace("__SEGMENTS__", json.dumps(segments)).replace("__MARK__", CONSOLE_MARK)


def plan_passes(cfg: RecorderConfig, jobs: list[ClipJob]) -> list[list[int]]:
    """Split jobs (indexes) into passes; each pass is one CS2 launch that only ever moves forward.

    Within a pass clips are sorted by start and don't overlap (a clip must start after the previous
    one ends). Overlapping clips go to a later pass.
    """
    order = sorted(range(len(jobs)), key=lambda i: (jobs[i].rec_start, jobs[i].rec_end))
    passes: list[list[int]] = []
    for i in order:
        for p in passes:
            if jobs[i].rec_start > jobs[p[-1]].rec_end + 16:
                p.append(i)
                break
        else:
            passes.append([i])
    return passes


def build_batch_cfgs(cfg: RecorderConfig, jobs: list[ClipJob], raw_dir: Path,
                     spec_script: Optional[Path] = None) -> tuple[dict[str, str], list[dict]]:
    """cfg files for one pass (jobs sorted, non-overlapping, same demo).

    Timeline: seek to clip 1 -> hide UI once -> for each clip: record start/end at its ticks, then
    jump ahead to the next clip's pre-roll (or just play on if it is close) -> quit after the last.
    Every `mirv_streams record start/end` makes a new take folder (take0000, take0001, ...), one per clip.
    Returns (files, segments for the spectate script).
    """
    _check_console_commands(cfg.extra_commands)
    p = CFG_PREFIX
    files: dict[str, str] = {
        f"{p}rec_start.cfg": "mirv_streams record start\n",
        f"{p}rec_end.cfg": "mirv_streams record end\n",
    }
    lines = [
        "// generated by recorder.py (batch) - local demo playback only",
        "mirv_cmd clear",
        "mirv_cmd enabled 1",
        f'mirv_streams record name "{raw_dir}"',
        f"mirv_streams record fps {int(cfg.fps)}",
        f"mirv_streams record startMovieWav {1 if cfg.record_audio else 0}",
    ]
    if cfg.ffmpeg_custom_options:
        opts = cfg.ffmpeg_custom_options.replace('"', "{QUOTE}")
        lines.append(f'mirv_streams settings add ffmpeg clipperFfmpeg "{opts}"')
        preset = "clipperFfmpeg"
    else:
        preset = cfg.ffmpeg_preset
    lines += ["mirv_streams add normal clip", f"mirv_streams edit clip settings {preset}"]
    lines += list(cfg.extra_commands)
    if spec_script is not None:
        lines.append(f'mirv_script_load "{spec_script}"')

    def at(tick: int, cmd: str) -> str:
        return f'mirv_cmd addAtTick {int(tick)} "{cmd}"'

    segments: list[dict] = []
    prev_end: Optional[int] = None
    for k, job in enumerate(jobs):
        start, end = job.rec_start, job.rec_end
        seek = max(0, start - cfg.preroll_ticks)
        if prev_end is None:
            if seek > cfg.bootstrap_tick + DEMO_TICKRATE:
                files[f"{p}seek{k}.cfg"] = f"demo_gototick {seek}\ndemo_resume\n"
                lines.append(at(cfg.bootstrap_tick, f"exec {p}seek{k}"))
            if cfg.hide_demo_ui and cfg.hide_ui_commands:  # once: `demoui` is a toggle
                _check_console_commands(cfg.hide_ui_commands)
                files[f"{p}hide_ui.cfg"] = "\n".join(cfg.hide_ui_commands) + "\n"
                lines.append(at(max(seek + 8, start - cfg.hide_ui_lead_ticks), f"exec {p}hide_ui"))
            seg_from = seek
        elif seek > prev_end + 2 * DEMO_TICKRATE:  # far ahead: jump (faster than playing the gap)
            files[f"{p}seek{k}.cfg"] = f"demo_gototick {seek}\ndemo_resume\n"
            lines.append(at(prev_end + 4, f"exec {p}seek{k}"))
            seg_from = seek
        else:  # close: keep playing into the next clip
            seg_from = prev_end + 1
        lines.append(at(start, f"exec {p}rec_start"))
        lines.append(at(end, f"exec {p}rec_end"))
        segments.append({"a": seg_from, "b": end, "target": spectate_target(job)})
        prev_end = end
    lines.append(at(prev_end + cfg.quit_delay_ticks, "quit"))
    lines.append(f'playdemo "{Path(jobs[0].demo_path)}"')
    files[f"{p}job.cfg"] = "\n".join(lines) + "\n"
    return files, segments


def build_cs2_cmdline(cfg: RecorderConfig) -> str:
    args = [
        "-steam", "-insecure", "+sv_lan", "1",
        "-console", "-condebug", "-novid",
        "-sw", "-w", str(int(cfg.width)), "-h", str(int(cfg.height)),
        *cfg.extra_launch_args,
        "+exec", f"{CFG_PREFIX}job",
    ]
    cmdline = " ".join(args)
    if not _has_required_flags(cmdline):  # belt and braces
        raise SafetyError("internal error: required -insecure +sv_lan 1 missing")
    _check_console_commands([" ".join(cfg.extra_launch_args).replace("+", ";")])
    return cmdline


def build_hlae_command(cfg: RecorderConfig) -> list[str]:
    # HLAE custom-loader CLI. Fields match the documented Custom Loader dialog
    # (HookDLL / ProgramPath / CommandLine); the flag spellings are the ones
    # HLAE's CLI accepts - verify with the first real launch.
    return [
        str(cfg.hlae_exe),
        "-customLoader", "-noGui", "-autoStart",
        "-hookDllPath", str(cfg.hook_dll),
        "-programPath", str(cfg.cs2_exe),
        "-cmdLine", build_cs2_cmdline(cfg),
    ]


# --------------------------------------------------------------------------
# Preflight
# --------------------------------------------------------------------------

@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fatal: bool = True


def preflight(cfg: RecorderConfig, job: Optional[ClipJob] = None) -> list[Check]:
    c: list[Check] = []
    faceit = _faceit_running()
    c.append(Check("no FACEIT process / FACEITService running", not faceit, ", ".join(faceit)))
    drv = _faceit_driver_loaded()
    c.append(Check("FACEIT AC boot driver (allowed)", True,
                   "loaded (FACEIT_AC.sys) - allowed by policy" if drv else "not loaded",
                   fatal=False))
    cs2 = _cs2_processes()
    c.append(Check("cs2.exe not already running", not cs2,
                   ", ".join(f"pid {p['pid']}" for p in cs2)))
    c.append(Check("HLAE.exe exists", Path(cfg.hlae_exe).is_file(), cfg.hlae_exe))
    c.append(Check("AfxHookSource2.dll exists", cfg.hook_dll.is_file(), str(cfg.hook_dll)))
    # HLAE\ffmpeg\readme.advancedfx.txt: either ffmpeg\bin\ffmpeg.exe or
    # ffmpeg\ffmpeg.ini with [Ffmpeg] Path=...
    ff_dir = Path(cfg.hlae_exe).parent / "ffmpeg"
    ff_ok, ff_detail = (ff_dir / "bin" / "ffmpeg.exe").is_file(), str(ff_dir / "bin" / "ffmpeg.exe")
    ini = ff_dir / "ffmpeg.ini"
    if not ff_ok and ini.is_file():
        m = re.search(r"^\s*Path\s*=\s*(.+?)\s*$", ini.read_text(errors="replace"), re.M)
        ff_detail = f"{ini} -> {m.group(1) if m else '?'}"
        ff_ok = bool(m) and Path(m.group(1)).is_file()
    c.append(Check("HLAE can find ffmpeg (needed by afxFfmpeg* presets)", ff_ok, ff_detail))
    c.append(Check("cs2.exe exists", Path(cfg.cs2_exe).is_file(), cfg.cs2_exe))
    c.append(Check("cs2 cfg dir exists", cfg.cfg_dir.is_dir(), str(cfg.cfg_dir)))
    c.append(Check("ffmpeg on PATH", shutil.which(cfg.ffmpeg_exe) is not None,
                   str(shutil.which(cfg.ffmpeg_exe))))
    c.append(Check("ffprobe on PATH", shutil.which(cfg.ffprobe_exe) is not None,
                   str(shutil.which(cfg.ffprobe_exe)), fatal=False))
    c.append(Check("Steam running (needed for -steam)", _steam_running(), "", fatal=False))
    try:
        _check_console_commands(cfg.extra_commands)
        c.append(Check("extra_commands are safe", True))
    except SafetyError as e:
        c.append(Check("extra_commands are safe", False, str(e)))
    if job is not None:
        dp = Path(job.demo_path)
        c.append(Check("demo is a local .dem file",
                       dp.suffix.lower() == ".dem" and dp.is_file() and dp.is_absolute(),
                       str(dp)))
        c.append(Check("tick range valid", 0 <= job.rec_start < job.rec_end,
                       f"{job.rec_start}..{job.rec_end}"))
        try:
            c.append(Check("spectate target valid", True, json.dumps(spectate_target(job))))
        except ValueError as e:
            c.append(Check("spectate target valid", False, str(e)))
    return c


def _raise_on_failed(checks: list[Check]) -> None:
    bad = [ch for ch in checks if ch.fatal and not ch.ok]
    if bad:
        raise SafetyError("preflight failed: " + "; ".join(
            f"{b.name} ({b.detail})" if b.detail else b.name for b in bad))


# --------------------------------------------------------------------------
# HLAE recorder
# --------------------------------------------------------------------------

def _find_video(raw_dir: Path) -> Optional[Path]:
    vids = [p for p in raw_dir.rglob("*") if p.suffix.lower() in VIDEO_EXTS]
    return max(vids, key=lambda p: p.stat().st_mtime) if vids else None


def _wait_stable(path: Path, seconds: float = 5, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    last, since = -1, time.monotonic()
    while time.monotonic() < deadline:
        size = path.stat().st_size if path.exists() else -1
        if size != last:
            last, since = size, time.monotonic()
        elif time.monotonic() - since >= seconds:
            return
        time.sleep(0.5)
    raise RecordError(f"{path} never stopped changing")


class _ConsoleTail:
    """Reads new lines of csgo\\console.log (from -condebug)."""
    def __init__(self, path: Path):
        self.path = path
        self.pos = path.stat().st_size if path.exists() else 0

    def lines(self) -> list[str]:
        if not self.path.exists():
            return []
        size = self.path.stat().st_size
        if size < self.pos:   # truncated on new launch
            self.pos = 0
        with self.path.open("rb") as f:
            f.seek(self.pos)
            data = f.read()
            self.pos = f.tell()
        return data.decode("utf-8", "replace").splitlines()


class HlaeRecorder:
    def __init__(self, cfg: RecorderConfig):
        self.cfg = cfg

    def record(self, job: ClipJob, progress: Optional[ProgressCallback] = None) -> Path:
        cfg = self.cfg
        job_id = job.job_id or uuid.uuid4().hex[:12]
        emit = (lambda ph, pct, msg="": progress(ClipProgress(job_id, ph, pct, msg))) \
            if progress else (lambda *a, **k: None)

        emit("preflight", 0, "checking safety preconditions")
        _raise_on_failed(preflight(cfg, job))

        job_dir = Path(cfg.output_dir) / job_id
        raw_dir = job_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        final = job_dir / "clip.mp4"

        script_text = build_spec_script(job)
        script_path = job_dir / "clipper_spec.js" if script_text else None
        if script_path:
            script_path.write_text(script_text, encoding="utf-8")
        cfg_files = build_cfgs(cfg, job, raw_dir, script_path)
        for name, text in cfg_files.items():
            (cfg.cfg_dir / name).write_text(text, encoding="utf-8")

        cmd = build_hlae_command(cfg)
        tail = _ConsoleTail(cfg.console_log)
        emit("launching", 5, "starting CS2 through HLAE (-insecure +sv_lan 1)")
        settings = Cs2SettingsGuard(cfg)
        settings.backup()
        hlae = subprocess.Popen(cmd, cwd=str(Path(cfg.hlae_exe).parent))
        t0 = time.monotonic()
        cs2_pid: Optional[int] = None
        try:
            # 1. cs2.exe must appear, and must carry the insecure flags.
            while cs2_pid is None:
                procs = _cs2_processes()
                if procs:
                    for p in procs:
                        if not _has_required_flags(p["cmdline"]):
                            for q in procs:
                                _kill(q["pid"])
                            raise SafetyError(
                                f"cs2.exe started WITHOUT -insecure +sv_lan 1 - killed. "
                                f"cmdline: {p['cmdline']!r}")
                    cs2_pid = procs[0]["pid"]
                    break
                if time.monotonic() - t0 > cfg.process_start_timeout_s:
                    raise RecordError("cs2.exe did not start (check HLAE command line)")
                if hlae.poll() not in (None, 0):
                    raise RecordError(f"HLAE exited with code {hlae.returncode}")
                time.sleep(1)
            emit("loading", 10, f"cs2 pid {cs2_pid} running insecure; loading demo")

            # 2. Wait for recording to produce a file, then for CS2 to quit.
            span = max(1, job.rec_end - job.rec_start)
            video: Optional[Path] = None
            last_size, last_growth = -1, time.monotonic()
            rec_ended = False
            ended_at = 0.0
            while True:
                now = time.monotonic()
                alive = any(p["pid"] == cs2_pid for p in _cs2_processes())
                faceit = _faceit_running()
                if faceit and alive:
                    _kill(cs2_pid)
                    raise SafetyError(f"FACEIT started while CS2 was open ({', '.join(faceit)}) "
                                      "- CS2 killed")
                for line in tail.lines():
                    # Verified in the first real run: "[InputService] execing <cfg>"
                    # and mirv.message() lines reach console.log; `echo` does not.
                    m = re.search(rf"{CONSOLE_MARK}_TICK (\d+)", line)
                    if m:
                        tick = int(m.group(1))
                        if job.rec_start <= tick <= job.rec_end:
                            emit("recording", 20 + 70 * (tick - job.rec_start) / span,
                                 f"tick {tick}/{job.rec_end}")
                    elif f"{CONSOLE_MARK}_SPEC_" in line:
                        emit("loading", 15, line.split(CONSOLE_MARK, 1)[1].strip("_ \r\n"))
                    elif f"execing {CFG_PREFIX}hide_ui" in line:
                        emit("loading", 18, "hiding demo UI")
                    elif f"execing {CFG_PREFIX}seek" in line:
                        emit("loading", 15, "seeking to clip start")
                    elif f"execing {CFG_PREFIX}rec_start" in line:
                        emit("recording", 20, "recording started")
                    elif f"execing {CFG_PREFIX}rec_end" in line:
                        rec_ended, ended_at = True, now
                        emit("finalizing", 90, "recording ended, waiting for CS2 to quit")
                if video is None:
                    video = _find_video(raw_dir)
                    if video is None and now - t0 > cfg.first_frame_timeout_s:
                        raise RecordError("no video output appeared before timeout "
                                          "(demo load / seek / mirv_streams problem)")
                else:
                    size = video.stat().st_size
                    if size != last_size:
                        last_size, last_growth = size, now
                    elif alive and not rec_ended and now - last_growth > cfg.stall_timeout_s:
                        raise RecordError(f"recording stalled ({video} not growing)")
                if not alive:
                    break
                if rec_ended and now - ended_at > cfg.exit_timeout_s:
                    _kill(cs2_pid)  # quit didn't fire; force-close
                    break
                if now - t0 > cfg.clip_timeout_s:
                    raise RecordError("clip timeout")
                time.sleep(1)

            cs2_pid_closed = cs2_pid
            cs2_pid = None  # exited
            if video is None:
                video = _find_video(raw_dir)
            if video is None:
                raise RecordError("CS2 exited but no video was written")

            # 3. Finalize: HLAE's ffmpeg may still be flushing.
            emit("finalizing", 92, f"cs2 pid {cs2_pid_closed} closed; finishing encode")
            _wait_stable(video)
            audio = next(iter(sorted(raw_dir.rglob("audio.wav"))), None)
            _mux(cfg, video, audio, final)
            dur = probe_duration(cfg, final)
            if dur is not None and dur <= 0:
                raise RecordError(f"output has no duration: {final}")
            if not cfg.keep_raw:
                shutil.rmtree(raw_dir, ignore_errors=True)
            emit("done", 100, f"{final} ({dur:.2f}s)" if dur else str(final))
            return final
        except BaseException as e:
            emit("error", 100, str(e))
            raise
        finally:
            if cs2_pid is not None:
                _kill(cs2_pid)
            if hlae.poll() is None:
                hlae.terminate()
            settings.restore()
            for name in cfg_files:
                try:
                    (cfg.cfg_dir / name).unlink()
                except OSError:
                    pass


class BatchRecorder(HlaeRecorder):
    """HlaeRecorder that can also record many clips of one demo per CS2 launch (record_batch)."""

    def record_batch(self, jobs: list[ClipJob],
                     progress: Optional[ProgressCallback] = None) -> list[Path | Exception]:
        """Record clips of ONE demo with as few CS2 launches as possible (see plan_passes).

        Returns one entry per job, in input order: the clip path, or the exception for that clip.
        A SafetyError stops everything and is raised.
        """
        if not jobs:
            return []
        cfg = self.cfg
        demo = Path(jobs[0].demo_path)
        if any(Path(j.demo_path) != demo for j in jobs):
            raise ValueError("record_batch: all jobs must use the same demo")
        for j in jobs:
            j.job_id = j.job_id or uuid.uuid4().hex[:12]
        results: list[Path | Exception | None] = [None] * len(jobs)
        n_total = len(jobs)
        done_before = 0

        def emit_for(i: int, phase: str, pct: float, msg: str = "") -> None:
            if progress:
                progress(ClipProgress(jobs[i].job_id, phase, pct, msg))

        passes = plan_passes(cfg, jobs)
        for pi, idxs in enumerate(passes, 1):
            pass_jobs = [jobs[i] for i in idxs]
            tag = f"launch {pi}/{len(passes)}" if len(passes) > 1 else "one launch"
            try:
                outs = self._record_pass(pass_jobs, lambda k, ph, pct, msg="": emit_for(
                    idxs[k], ph, pct, f"[{tag}, clip {done_before + k + 1}/{n_total}] {msg}"))
            except SafetyError:
                raise
            except Exception as e:  # whole pass failed before any clip could be saved
                outs = [e] * len(idxs)
            for k, i in enumerate(idxs):
                results[i] = outs[k]
                if isinstance(outs[k], Exception):
                    emit_for(i, "error", 100, str(outs[k]))
                else:
                    emit_for(i, "done", 100, str(outs[k]))
            done_before += len(idxs)
        return [r if r is not None else RecordError("not recorded") for r in results]

    def _record_pass(self, jobs: list[ClipJob], emit) -> list[Path | Exception]:
        """One CS2 launch recording `jobs` (sorted, non-overlapping) as consecutive takes."""
        cfg = self.cfg
        n = len(jobs)
        emit(0, "preflight", 0, "checking safety preconditions")
        _raise_on_failed(preflight(cfg, jobs[0]))
        for j in jobs[1:]:
            bad = [c for c in preflight_job(j) if not c.ok]
            if bad:
                raise RecordError("; ".join(f"{c.name} ({c.detail})" for c in bad))

        session = Path(cfg.output_dir) / f"_session_{uuid.uuid4().hex[:8]}"
        raw_dir = session / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        script_path = session / "clipper_spec.js"
        cfg_files, segments = build_batch_cfgs(cfg, jobs, raw_dir, script_path)
        script_path.write_text(build_batch_spec_script(segments), encoding="utf-8")
        for name, text in cfg_files.items():
            (cfg.cfg_dir / name).write_text(text, encoding="utf-8")

        tail = _ConsoleTail(cfg.console_log)
        emit(0, "launching", 2, f"starting CS2 through HLAE (-insecure +sv_lan 1) for {n} clip(s)")
        settings = Cs2SettingsGuard(cfg)
        settings.backup()
        hlae = subprocess.Popen(build_hlae_command(cfg), cwd=str(Path(cfg.hlae_exe).parent))
        t0 = time.monotonic()
        cs2_pid: Optional[int] = None
        started = ended = 0           # rec_start / rec_end execs seen
        recording = False
        last_event = t0
        try:
            # 1. cs2.exe must appear, with the insecure flags.
            while cs2_pid is None:
                procs = _cs2_processes()
                if procs:
                    for p in procs:
                        if not _has_required_flags(p["cmdline"]):
                            for q in procs:
                                _kill(q["pid"])
                            raise SafetyError(f"cs2.exe started WITHOUT -insecure +sv_lan 1 - killed. "
                                              f"cmdline: {p['cmdline']!r}")
                    cs2_pid = procs[0]["pid"]
                    break
                if time.monotonic() - t0 > cfg.process_start_timeout_s:
                    raise RecordError("cs2.exe did not start (check HLAE command line)")
                if hlae.poll() not in (None, 0):
                    raise RecordError(f"HLAE exited with code {hlae.returncode}")
                time.sleep(1)
            emit(0, "loading", 5, f"cs2 pid {cs2_pid} running insecure; loading demo")

            # 2. Follow the session through console.log until CS2 quits.
            hard_cap = max(cfg.clip_timeout_s, 180.0 * n)
            ended_at = 0.0
            last_size, last_growth = -1, t0
            while True:
                now = time.monotonic()
                alive = any(p["pid"] == cs2_pid for p in _cs2_processes())
                faceit = _faceit_running()
                if faceit and alive:
                    _kill(cs2_pid)
                    raise SafetyError(f"FACEIT started while CS2 was open ({', '.join(faceit)}) - CS2 killed")
                for line in tail.lines():
                    cur = min(started, n) - 1 if recording else min(started, n - 1)
                    m = re.search(rf"{CONSOLE_MARK}_TICK (\d+)", line)
                    if m and recording and 0 <= cur < n:
                        j, tick = jobs[cur], int(m.group(1))
                        if j.rec_start <= tick <= j.rec_end:
                            span = max(1, j.rec_end - j.rec_start)
                            emit(cur, "recording", 20 + 70 * (tick - j.rec_start) / span, f"tick {tick}/{j.rec_end}")
                    elif f"{CONSOLE_MARK}_SPEC_" in line:
                        emit(max(cur, 0), "loading", 15, line.split(CONSOLE_MARK, 1)[1].strip("_ \r\n"))
                    elif f"execing {CFG_PREFIX}seek" in line:
                        last_event = now
                        emit(max(cur, 0), "loading", 15, "jumping to clip")
                    elif f"execing {CFG_PREFIX}rec_start" in line:
                        started += 1
                        recording, last_event, last_growth = True, now, now
                        emit(min(started, n) - 1, "recording", 20, "recording started")
                    elif f"execing {CFG_PREFIX}rec_end" in line:
                        ended += 1
                        recording, last_event = False, now
                        emit(min(ended, n) - 1, "finalizing", 90, "clip recorded")
                        if ended >= n:
                            ended_at = now
                if started == 0 and now - t0 > cfg.first_frame_timeout_s:
                    raise RecordError("recording never started (demo load / seek problem)")
                if recording:  # the current take's video must keep growing
                    vids = [v for v in raw_dir.rglob("*") if v.suffix.lower() in VIDEO_EXTS]
                    size = sum(v.stat().st_size for v in vids)
                    if size != last_size:
                        last_size, last_growth = size, now
                    elif now - last_growth > cfg.stall_timeout_s:
                        raise RecordError("recording stalled (video not growing)")
                elif 0 < ended < n and now - last_event > cfg.stall_timeout_s:
                    raise RecordError(f"stuck after clip {ended}/{n} (next clip never started)")
                if not alive:
                    break
                if ended >= n and now - ended_at > cfg.exit_timeout_s:
                    _kill(cs2_pid)  # quit didn't fire; force-close
                    break
                if now - t0 > hard_cap:
                    raise RecordError("session timeout")
                time.sleep(1)
            cs2_pid = None
        except SafetyError:
            raise
        except Exception as e:
            failure: Optional[Exception] = e
        else:
            failure = None
        finally:
            if cs2_pid is not None:
                _kill(cs2_pid)
            if hlae.poll() is None:
                hlae.terminate()
            settings.restore()
            for name in cfg_files:
                try:
                    (cfg.cfg_dir / name).unlink()
                except OSError:
                    pass

        # 3. One take folder per finished clip, in order. Salvage what was recorded even after an error.
        takes = sorted(d for d in raw_dir.iterdir() if d.is_dir() and d.name.lower().startswith("take"))
        outs: list[Path | Exception] = []
        for k, job in enumerate(jobs):
            if k >= ended or k >= len(takes):
                outs.append(failure or RecordError(f"clip {k + 1}/{n} was not recorded"))
                continue
            try:
                video = _find_video(takes[k])
                if video is None:
                    raise RecordError(f"no video in {takes[k]}")
                emit(k, "finalizing", 92, "finishing encode")
                _wait_stable(video, seconds=2)
                final_dir = Path(cfg.output_dir) / job.job_id
                final_dir.mkdir(parents=True, exist_ok=True)
                final = final_dir / "clip.mp4"
                audio = next(iter(sorted(takes[k].rglob("audio.wav"))), None)
                _mux(cfg, video, audio, final)
                dur = probe_duration(cfg, final)
                if dur is not None and dur <= 0:
                    raise RecordError(f"output has no duration: {final}")
                outs.append(final)
            except Exception as e:
                outs.append(e)
        if not cfg.keep_raw:
            for _ in range(10):  # CS2/HLAE can hold the script or raw files for a moment after exit
                shutil.rmtree(session, ignore_errors=True)
                if not session.exists():
                    break
                time.sleep(1)
        return outs


def preflight_job(job: ClipJob) -> list[Check]:
    """Per-job checks (demo, ticks, spectate target) without the system checks."""
    dp = Path(job.demo_path)
    c = [Check("demo is a local .dem file", dp.suffix.lower() == ".dem" and dp.is_file() and dp.is_absolute(),
               str(dp)),
         Check("tick range valid", 0 <= job.rec_start < job.rec_end, f"{job.rec_start}..{job.rec_end}")]
    try:
        c.append(Check("spectate target valid", True, json.dumps(spectate_target(job))))
    except ValueError as e:
        c.append(Check("spectate target valid", False, str(e)))
    return c


def _mux(cfg: RecorderConfig, video: Path, audio: Optional[Path], out: Path) -> None:
    if audio and audio.is_file() and audio.stat().st_size > 44:
        args = [cfg.ffmpeg_exe, "-y", "-i", str(video), "-i", str(audio),
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-shortest",
                "-movflags", "+faststart", str(out)]
    else:
        args = [cfg.ffmpeg_exe, "-y", "-i", str(video), "-c", "copy",
                "-movflags", "+faststart", str(out)]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RecordError(f"ffmpeg mux failed:\n{r.stderr[-2000:]}")


def probe_duration(cfg: RecorderConfig, path: Path) -> Optional[float]:
    if not shutil.which(cfg.ffprobe_exe):
        return None
    r = subprocess.run([cfg.ffprobe_exe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


# --------------------------------------------------------------------------
# Module-level interface
# --------------------------------------------------------------------------

_default_recorder: Optional[ClipRecorder] = None


def configure(recorder: ClipRecorder) -> None:
    """Swap the recording backend (anything with .record(job, progress))."""
    global _default_recorder
    _default_recorder = recorder


def record(job: ClipJob | dict, progress: Optional[ProgressCallback] = None) -> Path:
    if _default_recorder is None:
        raise RuntimeError("call configure(HlaeRecorder(RecorderConfig.load(...))) first")
    if isinstance(job, dict):
        job = ClipJob.from_dict(job)
    return _default_recorder.record(job, progress)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _print_progress(p: ClipProgress) -> None:
    print(f"[{p.job_id}] {p.phase:<10} {p.percent:5.1f}%  {p.message}", flush=True)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", required=True)
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--dry-run", action="store_true",
                    help="run preflight and print commands/cfgs; launch nothing, write nothing")
    ap.add_argument("--one-by-one", action="store_true",
                    help="one CS2 launch per clip (default: one launch per demo, all its clips)")
    a = ap.parse_args(argv)

    cfg = RecorderConfig.load(a.config)
    jobs = [ClipJob.from_dict(d) for d in json.loads(Path(a.jobs).read_text(encoding="utf-8-sig"))]

    if a.dry_run and not a.one_by_one:
        print("=== HLAE command ===")
        print(subprocess.list2cmdline(build_hlae_command(cfg)))
        print("\n=== preflight ===")
        ok_all = True
        for ch in preflight(cfg, jobs[0]) if jobs else []:
            tag = "OK  " if ch.ok else ("FAIL" if ch.fatal else "WARN")
            ok_all &= ch.ok or not ch.fatal
            print(f"  [{tag}] {ch.name}" + (f"  -> {ch.detail}" if ch.detail else ""))
        by_demo: dict[str, list[ClipJob]] = {}
        for j in jobs:
            by_demo.setdefault(str(Path(j.demo_path)), []).append(j)
        for demo, djobs in by_demo.items():
            passes = plan_passes(cfg, djobs)
            print(f"\n=== {Path(demo).name}: {len(djobs)} clip(s) in {len(passes)} CS2 launch(es) ===")
            for pi, idxs in enumerate(passes, 1):
                pj = [djobs[i] for i in idxs]
                files, segs = build_batch_cfgs(cfg, pj, Path(cfg.output_dir) / "_session_dry" / "raw",
                                               Path(cfg.output_dir) / "_session_dry" / "clipper_spec.js")
                build_batch_spec_script(segs)  # validates the template substitution
                print(f"\n--- launch {pi}: " + ", ".join(j.job_id or "?" for j in pj))
                for name, text in files.items():
                    print(f"--- {name} ---\n{text}", end="")
                print(f"--- spectate segments ---\n{json.dumps(segs, indent=1)}")
        print("\nDRY RUN: nothing launched, nothing written.",
              "Preflight OK." if ok_all else "Preflight has FAILURES.")
        return 0 if ok_all else 2

    if not a.one_by_one:
        rec = BatchRecorder(cfg)
        by_demo = {}
        for j in jobs:
            by_demo.setdefault(str(Path(j.demo_path)), []).append(j)
        results = []
        t_start = time.monotonic()
        try:
            for demo, djobs in by_demo.items():
                print(f"=== {Path(demo).name}: {len(djobs)} clip(s) ===", flush=True)
                for j, r in zip(djobs, rec.record_batch(djobs, _print_progress)):
                    results.append((j.job_id, f"OK  {r}" if isinstance(r, Path) else f"FAILED: {r}"))
        except SafetyError as e:
            print(f"SAFETY STOP: {e}", file=sys.stderr, flush=True)
            results.append(("-", f"SAFETY STOP: {e}"))
        print("\n=== summary ===")
        for jid, r in results:
            print(f"  {jid}: {r}")
        ok = sum(r.startswith("OK") for _, r in results)
        print(f"{ok}/{len(jobs)} clips OK in {time.monotonic() - t_start:.0f}s")
        return 0 if ok == len(jobs) else 1

    if a.dry_run:
        print("=== HLAE command ===")
        print(subprocess.list2cmdline(build_hlae_command(cfg)))
        ok_all = True
        for i, job in enumerate(jobs):
            jid = job.job_id or f"job{i}"
            print(f"\n=== preflight: {jid} ===")
            for ch in preflight(cfg, job):
                tag = "OK  " if ch.ok else ("FAIL" if ch.fatal else "WARN")
                ok_all &= ch.ok or not ch.fatal
                print(f"  [{tag}] {ch.name}" + (f"  -> {ch.detail}" if ch.detail else ""))
            raw = Path(cfg.output_dir) / jid / "raw"
            script = build_spec_script(job)
            sp = Path(cfg.output_dir) / jid / "clipper_spec.js" if script else None
            for name, text in build_cfgs(cfg, job, raw, sp).items():
                print(f"\n--- {cfg.cfg_dir / name} ---\n{text}", end="")
            if script:
                print(f"\n--- {sp} ---\n{script}", end="")
        print("\nDRY RUN: nothing launched, nothing written.",
              "Preflight OK." if ok_all else "Preflight has FAILURES.")
        return 0 if ok_all else 2

    configure(HlaeRecorder(cfg))
    results: list[tuple[str, str]] = []
    for i, job in enumerate(jobs, 1):
        jid = job.job_id or f"job{i}"
        print(f"=== clip {i}/{len(jobs)}: {jid} ===", flush=True)
        try:
            out = record(job, _print_progress)
            print(f"OK -> {out}", flush=True)
            results.append((jid, f"OK  {out}"))
        except SafetyError as e:
            # A safety precondition failed (e.g. FACEIT/CS2 started): stop the batch.
            print(f"SAFETY STOP: {e}", file=sys.stderr, flush=True)
            results.append((jid, f"SAFETY STOP: {e}"))
            break
        except RecordError as e:
            print(f"FAILED: {e}", file=sys.stderr, flush=True)
            results.append((jid, f"FAILED: {e}"))
    print("\n=== summary ===")
    for jid, r in results:
        print(f"  {jid}: {r}")
    ok = sum(r.startswith("OK") for _, r in results)
    print(f"{ok}/{len(jobs)} clips OK")
    return 0 if ok == len(jobs) else 1


if __name__ == "__main__":
    sys.exit(main())
