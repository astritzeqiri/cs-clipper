import shutil
import subprocess
from pathlib import Path

import pytest

from clipper import clips
from clipper.config import Settings
from clipper.errors import ClipperError, FfmpegMissingError, PathError
from clipper.models import Highlight

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _hl(segments, name="player1", type_="3k", rnd=14, tags=None) -> Highlight:
    return Highlight(steamid="1", name=name, type=type_, round=rnd, start_tick=0, end_tick=0,
                     start_s=segments[0][0], end_s=segments[-1][1], score=1, description="x",
                     tags=tags or [], segments=segments)


def _make_video(path: Path, seconds: int = 30, audio: bool = True) -> Path:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=30:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "30"]  # 1s keyframes
    cmd += (["-c:a", "aac"] if audio else []) + ["-shortest", str(path)]
    subprocess.run(cmd, check=True)
    return path


def test_timestamps_and_calibration() -> None:
    assert clips.parse_timestamp("2:13.5") == 133.5
    assert clips.parse_timestamp("1:00:00") == 3600
    assert clips.parse_timestamp("42") == 42
    with pytest.raises(ClipperError):
        clips.parse_timestamp("abc")
    # round 1 live at 76.4s in the demo, seen at 2:13.5 in the recording
    assert clips.calibrate_offset(76.4, 133.5) == 57.1


def test_filenames() -> None:
    assert clips.clip_filename(_hl([(0, 5)], name="player1", type_="ace", rnd=14), "de_mirage") \
        == "player1_mirage_r14_ace.mp4"
    assert clips.clip_filename(_hl([(0, 5)], name="Rival- ☆", type_="clutch", rnd=3, tags=["1v3"]), "de_inferno") \
        == "rival_inferno_r3_1v3.mp4"


def test_recording_segments_offset_and_clamp() -> None:
    h = _hl([(10, 15), (40, 45)])
    assert clips.recording_segments(h, offset=-8, duration=35) == [(2, 7), (32, 35)]
    with pytest.raises(ClipperError, match="outside"):
        clips.recording_segments(h, offset=500, duration=35)


def test_missing_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clips.shutil, "which", lambda name: None)
    with pytest.raises(FfmpegMissingError, match="brew install ffmpeg"):
        clips.ffmpeg_bin()


@needs_ffmpeg
@pytest.mark.parametrize("audio", [True, False])
def test_cut_joins_segments(tmp_path: Path, audio: bool) -> None:
    rec = _make_video(tmp_path / "rec.mp4", 30, audio)
    h = _hl([(2, 5), (12, 16)])  # 3s + 4s
    out = clips.cut_highlight(h, rec, offset=1.0, out_dir=tmp_path, map_name="de_mirage")
    assert out.name == "player1_mirage_r14_3k.mp4"
    duration, has_audio = clips.probe(out)
    assert duration == pytest.approx(7.0, abs=0.25)
    assert has_audio == audio
    # same name again -> numbered, never overwritten
    again = clips.cut_highlight(h, rec, offset=1.0, out_dir=tmp_path, map_name="de_mirage")
    assert again.name == "player1_mirage_r14_3k_2.mp4"


@needs_ffmpeg
def test_fast_copy(tmp_path: Path) -> None:
    rec = _make_video(tmp_path / "rec.mp4", 20)
    out = clips.cut_highlight(_hl([(5, 10)]), rec, 0, tmp_path, "de_dust2", fast=True)
    assert clips.probe(out)[0] == pytest.approx(5, abs=1.5)  # keyframe-snapped


@needs_ffmpeg
def test_cut_many_records_and_deletes(home: Path, settings: Settings) -> None:
    rec = _make_video(Path(settings.recordings_dir) / "match.mp4", 20)
    made = clips.cut_many([_hl([(1, 3)]), _hl([(5, 8)], type_="2k")], str(rec), 0, settings, map_name="de_nuke")
    assert [c.filename for c in made] == ["player1_nuke_r14_3k.mp4", "player1_nuke_r14_2k.mp4"]
    assert {c.id for c in clips.list_clips()} == {c.id for c in made}
    assert [r["filename"] for r in clips.list_recordings(settings)] == ["match.mp4"]
    clips.delete_clip(made[0].id, settings)
    assert not Path(made[0].path).exists()
    assert [c.id for c in clips.list_clips()] == [made[1].id]


def test_cut_many_rejects_paths_outside_folders(home: Path, settings: Settings, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"")
    with pytest.raises(PathError):
        clips.cut_many([_hl([(1, 2)])], str(outside), 0, settings)
