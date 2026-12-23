"""The recorder must leave the player's CS2 settings exactly as they were (no game is launched here)."""
import os
import time
from pathlib import Path

import pytest

import recorder as r


def _cfg(tmp_path: Path) -> r.RecorderConfig:
    return r.RecorderConfig(hlae_exe="x", cs2_exe="y", output_dir=str(tmp_path / "out"))


@pytest.fixture
def steam(tmp_path, monkeypatch):
    d = tmp_path / "Steam" / "userdata" / "123" / "730" / "local" / "cfg"
    d.mkdir(parents=True)
    (d / "cs2_video.txt").write_text('"setting.fullscreen" "1"\n"setting.defaultres" "1280"')
    (d / "cs2_user_convars_0_slot0.vcfg").write_text('"cl_draw_only_deathnotices" "0"')
    (d / "unrelated.cfg").write_text("keep")
    monkeypatch.setattr(r, "cs2_settings_dirs", lambda cfg: [d])
    monkeypatch.setattr(r, "_cs2_processes", lambda: [])
    return d


def _render_changes(d: Path) -> None:  # what CS2 writes on exit after one of our renders
    (d / "cs2_video.txt").write_text('"setting.fullscreen" "0"\n"setting.defaultres" "1920"')
    (d / "cs2_user_convars_0_slot0.vcfg").write_text('"cl_draw_only_deathnotices" "1"')
    (d / "unrelated.cfg").write_text("changed by player")


def test_restores_after_render(tmp_path, steam):
    g = r.Cs2SettingsGuard(_cfg(tmp_path))
    g.backup()
    _render_changes(steam)
    assert g.restore()
    assert "1280" in (steam / "cs2_video.txt").read_text()
    assert '"0"' in (steam / "cs2_user_convars_0_slot0.vcfg").read_text()
    assert (steam / "unrelated.cfg").read_text() == "changed by player"  # only CS2 settings files
    assert not g.dir.exists()


def test_waits_while_cs2_running(tmp_path, steam, monkeypatch):
    g = r.Cs2SettingsGuard(_cfg(tmp_path))
    g.backup()
    _render_changes(steam)
    monkeypatch.setattr(r, "_cs2_processes", lambda: [{"pid": 1, "cmdline": ""}])
    assert not g.restore(wait_s=0)
    assert "1920" in (steam / "cs2_video.txt").read_text()  # untouched while CS2 is open
    monkeypatch.setattr(r, "_cs2_processes", lambda: [])
    g2 = r.Cs2SettingsGuard(_cfg(tmp_path))
    g2.backup()  # next render: leftover is restored first, then a fresh backup is taken
    assert "1280" in (steam / "cs2_video.txt").read_text()
    assert "1280" in (g2.dir / "123" / "cs2_video.txt").read_text()


def test_stale_leftover_is_not_restored(tmp_path, steam):
    g = r.Cs2SettingsGuard(_cfg(tmp_path))
    g.backup()
    (g.dir / r.SETTINGS_PENDING).write_text(str(time.time() - 10 * 86400))  # interrupted 10 days ago
    (steam / "cs2_video.txt").write_text('"setting.defaultres" "2560"')  # player changed it since
    r.Cs2SettingsGuard(_cfg(tmp_path)).backup()
    assert "2560" in (steam / "cs2_video.txt").read_text()
