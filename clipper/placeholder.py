"""Placeholder "recording" rendered from demo data, for when no real footage exists.

The video is a dark background with the match clock, round, score and a kill feed
burned in (via an ASS subtitle track), aligned 1:1 with demo time (sync offset 0).
It lets the whole clip pipeline and the dashboard be used before real footage exists;
swap in an OBS recording later and nothing else changes.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

from .analyze import weapon_name
from .clips import ffmpeg_bin
from .errors import ClipperError
from .models import ParsedMatch

W, H, FPS = 960, 540, 24
KILL_FEED_S = 5.0


def _ts(seconds: float) -> str:
    """ASS timestamp H:MM:SS.cc"""
    seconds = max(0.0, seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def build_ass(match: ParsedMatch, duration: float) -> str:
    """Subtitle script: header, clock, round/score banner and a per-kill feed."""
    tr = match.tickrate
    names = {p.steamid: p.name for p in match.players}
    team_name = {t: (n or f"Team {t}").removeprefix("team_") for t, n in match.team_names.items()}
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic,"
        " Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL,"
        " MarginR, MarginV, Encoding",
        "Style: Clock,Menlo,96,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1",
        "Style: Banner,Helvetica,30,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,0,0,8,0,0,40,1",
        "Style: Note,Helvetica,18,&H0099A3AD,&H0099A3AD,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,0,0,24,1",
        "Style: Feed,Helvetica,22,&H00FFFFFF,&H00FFFFFF,&H00202020,&HA0000000,1,0,0,0,100,100,0,0,3,6,0,9,0,24,24,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    ev = lines.append
    ev(f"Dialogue: 0,{_ts(0)},{_ts(duration)},Note,,0,0,0,,PLACEHOLDER RECORDING — "
       f"{_esc(match.map or 'unknown map')} — rendered from demo data, not gameplay footage")
    for s in range(int(duration) + 1):  # big match clock (demo time)
        ev(f"Dialogue: 0,{_ts(s)},{_ts(s + 1)},Clock,,0,0,0,,{s // 60:02d}:{s % 60:02d}")

    score = {"A": 0, "B": 0}
    for i, r in enumerate(match.rounds):
        start = r.start_tick / tr
        end = match.rounds[i + 1].start_tick / tr if i + 1 < len(match.rounds) else duration
        ev(f"Dialogue: 0,{_ts(start)},{_ts(end)},Banner,,0,0,0,,Round {r.number}   "
           f"{_esc(team_name['A'])} {score['A']} : {score['B']} {_esc(team_name['B'])}")
        if r.winner_team:
            score[r.winner_team] += 1

    for k in match.kills:
        t = k.tick / tr
        att = names.get(k.attacker, "world") if k.attacker else "world"
        a_col = "&H00F2B34F&" if k.attacker_team == "A" else "&H004FB3F2&"
        v_col = "&H00F2B34F&" if k.victim_team == "A" else "&H004FB3F2&"
        marks = "".join(m for flag, m in ((k.noscope, " noscope"), (k.wallbang, " wallbang"),
                                          (k.thrusmoke, " smoke"), (k.headshot, " HS")) if flag)
        ev(f"Dialogue: 0,{_ts(t)},{_ts(t + KILL_FEED_S)},Feed,,0,0,0,,{{\\c{a_col}}}{_esc(att)}{{\\c&HFFFFFF&}}"
           f"  [{_esc(weapon_name(k.weapon))}{marks}]  {{\\c{v_col}}}{_esc(names.get(k.victim, k.victim))}")
    return "\n".join(lines) + "\n"


def render(match: ParsedMatch, out: Path, progress: Callable[[str], None] | None = None) -> Path:
    """Render a placeholder recording covering the whole demo. Recording time == demo time."""
    last = max([r.end_tick for r in match.rounds] + [k.tick for k in match.kills], default=0)
    duration = last / match.tickrate + 10
    ass = out.with_suffix(".ass")
    ass.write_text(build_ass(match, duration), encoding="utf-8")
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=0x15171c:s={W}x{H}:r={FPS}:d={duration:.2f}",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-vf", f"ass=filename={ass.as_posix()}",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-g", str(FPS * 2), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k", "-t", f"{duration:.2f}", "-movflags", "+faststart", str(tmp),
    ]
    if progress:
        progress(f"Rendering {duration / 60:.0f} min placeholder video")
    try:
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        tmp.replace(out)
    except subprocess.CalledProcessError as e:
        raise ClipperError(f"ffmpeg failed rendering placeholder: {e.stderr.strip()[-500:]}") from e
    finally:
        tmp.unlink(missing_ok=True)
        ass.unlink(missing_ok=True)
    return out
