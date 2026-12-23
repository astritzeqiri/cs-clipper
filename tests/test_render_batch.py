"""render.py batch path with a stub recorder module (no CS2): mapping results back to highlights."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from clipper import render
from clipper.config import Settings
from clipper.models import Highlight


@dataclass
class _Job:
    demo_path: str
    start_tick: int
    end_tick: int
    steamid: str | None = None
    player_name: str | None = None
    spectate_by: str = "auto"
    job_id: str | None = None


def _stub(rec_root: Path, fail_ids: set[str]):
    calls: list[list[_Job]] = []

    class Batch:
        def __init__(self, cfg): ...

        def record_batch(self, jobs, progress):
            calls.append(list(jobs))
            out = []
            for j in jobs:
                if j.job_id in fail_ids:
                    out.append(RuntimeError("boom"))
                    continue
                d = rec_root / j.job_id
                d.mkdir(parents=True)
                (d / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100)
                out.append(d / "clip.mp4")
            return out

    mod = SimpleNamespace(ClipJob=_Job, BatchRecorder=Batch, SafetyError=type("SafetyError", (Exception,), {}))
    return mod, calls


def _hl(i: int, steamid: str = "76561198000000001") -> Highlight:
    return Highlight(id=i, demo_id=1, steamid=steamid, name="player1", type="2k", round=i, start_tick=0, end_tick=64,
                     start_s=10.0 * i, end_s=10.0 * i + 5, score=1, description="", segments=[(10.0 * i, 10.0 * i + 5)])


def test_one_batch_call_and_results_mapped(home: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    out_dir = Path(settings.output_dir)
    mod, calls = _stub(out_dir, fail_ids={"clipper_h2_s1"})
    monkeypatch.setattr(render, "_load", lambda: mod)
    monkeypatch.setattr(render, "_config", lambda: SimpleNamespace(output_dir=str(out_dir), ffmpeg_exe="ffmpeg"))
    made = iter(range(1, 100))
    monkeypatch.setattr(render, "record_clip", lambda h, path: SimpleNamespace(id=next(made), path=path))
    res =render.render_many([_hl(1), _hl(2), _hl(3, steamid="BOT:Marley")], "C:/d.dem", settings, map_name="de_mirage")

    assert len(calls) == 1 and [j.job_id for j in calls[0]] == ["clipper_h1_s1", "clipper_h2_s1", "clipper_h3_s1"]
    assert calls[0][2].spectate_by == "name" and calls[0][2].steamid is None  # bots are followed by name
    assert len(res["clip_ids"]) == 2 and len(res["errors"]) == 1 and "boom" in res["errors"][0]
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == ["player1_mirage_r1_2k.mp4", "player1_mirage_r3_2k.mp4"]  # temp job folders cleaned up
