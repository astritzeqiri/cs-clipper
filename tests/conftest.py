"""Shared fixtures: an isolated app home and demos folder per test."""

from __future__ import annotations

from pathlib import Path

import pytest

from clipper.config import Settings

FAKE_DEM = b"PBDEMS2\x00" + b"\x00" * 1024  # valid magic, not a parseable demo


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("CLIPPER_HOME", str(h))
    for key in ("FACEIT_API_KEY", "FACEIT_DOWNLOAD_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    return h


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    dirs = {name: tmp_path / name for name in ("demos", "recordings", "clips")}
    for d in dirs.values():
        d.mkdir()
    return Settings(demos_dir=str(dirs["demos"]), recordings_dir=str(dirs["recordings"]), output_dir=str(dirs["clips"]))
