from pathlib import Path

import pytest

from clipper.config import Settings, load_settings, safe_path, save_settings, validate_dir
from clipper.errors import PathError


def test_validate_dir(tmp_path: Path) -> None:
    assert validate_dir("") == "Not set."
    assert "absolute" in validate_dir("relative/path")
    assert validate_dir(str(tmp_path / "missing")) == "Folder does not exist."
    f = tmp_path / "file.txt"
    f.write_text("x")
    assert "file" in validate_dir(str(f))
    assert validate_dir(str(tmp_path), write=True) is None


def test_safe_path_allows_only_configured_roots(settings: Settings, tmp_path: Path) -> None:
    inside = Path(settings.demos_dir) / "sub" / "a.dem"
    assert safe_path(inside, settings) == inside.resolve()
    with pytest.raises(PathError):
        safe_path(tmp_path / "elsewhere.dem", settings)
    with pytest.raises(PathError):  # traversal out of the root
        safe_path(Path(settings.demos_dir) / ".." / "x.dem", settings)
    with pytest.raises(PathError):
        safe_path("relative.dem", settings)


def test_settings_round_trip_keeps_secrets_in_env(home: Path, settings: Settings) -> None:
    settings.faceit_api_key = "secret-key"
    settings.weights.ace = 20
    save_settings(settings)
    assert "secret-key" not in (home / "config.toml").read_text()
    assert "FACEIT_API_KEY=secret-key" in (home / ".env").read_text()
    loaded = load_settings()
    assert loaded.faceit_api_key == "secret-key"
    assert loaded.weights.ace == 20
    assert loaded.demos_dir == settings.demos_dir
