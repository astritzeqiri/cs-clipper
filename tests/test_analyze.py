from pathlib import Path

import pytest

from clipper import analyze, demos, parse
from clipper.config import Settings, Weights
from clipper.parse import build_match

from . import fakematch as fm
from .conftest import FAKE_DEM


@pytest.fixture
def match():
    return build_match(fm.build())


def _by(highlights, name, rnd):
    return [h for h in highlights if h.name == name and h.round == rnd]


def test_detects_expected_highlights(match) -> None:
    hl = analyze.detect(match, Weights(), pad_before=3, pad_after=2)
    [ace] = _by(hl, "A1", 1)
    assert ace.type == "ace" and "hs_streak" in ace.tags and "opening" in ace.tags
    [opening] = _by(hl, "B1", 2)
    assert opening.type == "kill" and {"opening", "awp", "noscope"} <= set(opening.tags)
    [three] = _by(hl, "B2", 2)
    assert three.type == "3k"
    [lost_clutch] = _by(hl, "A5", 2)
    assert lost_clutch.type == "2k"  # clutch lost: just a multikill
    [four] = _by(hl, "B2", 3)
    assert four.type == "4k"
    [clutch] = _by(hl, "A1", 3)
    assert clutch.type == "clutch" and clutch.tags[0] == "1v5" and "wallbang" in clutch.tags
    assert clutch.description.startswith("1v5 clutch, 3 kills")


def test_scoring_ranks_aces_and_clutches_highest(match) -> None:
    hl = analyze.detect(match, Weights(), 3, 2)
    assert {hl[0].type, hl[1].type} == {"ace", "clutch"}
    assert hl == sorted(hl, key=lambda h: -h.score)


def test_weights_apply_equally(match) -> None:
    w = Weights(ace=100)
    hl = analyze.detect(match, w, 3, 2)
    assert hl[0].type == "ace" and hl[0].score >= 100


def test_padding_and_seconds(match) -> None:
    [ace] = _by(analyze.detect(match, Weights(), pad_before=3, pad_after=2), "A1", 1)
    assert ace.start_tick == 300 - 3 * 64 and ace.end_tick == 500 + 2 * 64
    assert ace.start_s == round(ace.start_tick / 64, 2)
    assert ace.segments == [(round(108 / 64, 2), round(628 / 64, 2))]  # kills close together: one segment
    # clutch won without a wipe (two enemies left): kills, then the round-ending moment
    [clutch] = _by(analyze.detect(match, Weights(), 3, 2), "A1", 3)
    assert clutch.start_tick == 2700 - 192
    assert clutch.end_tick == 3000 + 128


def test_segments_split_and_merge() -> None:
    tr = 64
    # two kills 40s apart -> two short segments instead of one 45s clip
    segs = analyze.segments([0 + 640, 640 + 40 * tr], tr, 3, 2, merge_gap=8)
    assert len(segs) == 2 and all((b - a) == 5 * tr for a, b in segs)
    # kills 10s apart (gap after padding = 5s) -> merged
    assert len(analyze.segments([640, 640 + 10 * tr], tr, 3, 2, merge_gap=8)) == 1


def test_analyze_caches_parse(home: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demos, "read_header", lambda p: {"map_name": "de_mirage"})
    calls = []

    def fake_parse(path, tickrate=64, progress=None):
        calls.append(path)
        return build_match(fm.build())

    monkeypatch.setattr(analyze, "parse_demo", fake_parse)
    (Path(settings.demos_dir) / "m.dem").write_bytes(FAKE_DEM)
    [info] = demos.scan(settings)
    analyze.analyze(info, settings)
    first = analyze.get_highlights(info.id)
    assert first and len(calls) == 1

    settings.weights.clutch_per_enemy = 50  # re-score from cache, no re-parse
    analyze.analyze(info, settings)
    assert len(calls) == 1
    top = analyze.get_highlights(info.id)[0]
    assert top.type == "clutch"

    only_b2 = analyze.get_highlights(info.id, [fm.B[1]])
    assert {h.name for h in only_b2} == {"B2"}
    assert len(analyze.get_players(info.id)) == 10
    assert demos.get_demo(info.id, settings).analyzed
