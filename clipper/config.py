"""Settings: secrets from `.env`, everything else from `config.toml`.

The app home (where `config.toml`, `.env` and the SQLite DB live) defaults to the
project root and can be overridden with the `CLIPPER_HOME` environment variable.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import tomli_w
from dotenv import dotenv_values, set_key
from pydantic import BaseModel, Field

from .errors import PathError

SECRET_KEYS = ("FACEIT_API_KEY", "FACEIT_DOWNLOAD_TOKEN")


def app_home() -> Path:
    """Return the directory that holds config.toml, .env and the database."""
    env = os.environ.get("CLIPPER_HOME")
    return Path(env).expanduser().resolve() if env else Path(__file__).resolve().parent.parent


class Weights(BaseModel):
    """Highlight scoring weights. The same weights apply to every player."""

    kill: float = 1.0
    k2: float = Field(2.0, alias="2k")
    k3: float = Field(4.0, alias="3k")
    k4: float = Field(7.0, alias="4k")
    ace: float = 12.0
    clutch_per_enemy: float = 3.0
    opening_kill: float = 1.5
    awp_kill: float = 0.5
    headshot_streak: float = 1.0
    noscope: float = 2.0
    wallbang: float = 1.5
    through_smoke: float = 1.5

    model_config = {"populate_by_name": True}


class Settings(BaseModel):
    """All user settings. Paths are absolute strings; empty means not configured."""

    demos_dir: str = ""
    recordings_dir: str = ""
    output_dir: str = ""
    faceit_username: str = ""
    my_steam_id: str = ""
    pad_before: float = 3.0
    pad_after: float = 2.0
    merge_gap: float = 8.0  # join kill windows closer than this many seconds into one segment
    tickrate: int = 64
    weights: Weights = Field(default_factory=Weights)
    faceit_api_key: str = ""
    faceit_download_token: str = ""

    def allowed_roots(self) -> list[Path]:
        """The folders the app may read from or write to."""
        return [Path(p).resolve() for p in (self.demos_dir, self.recordings_dir, self.output_dir) if p]


def load_settings(home: Path | None = None) -> Settings:
    """Load settings from `<home>/config.toml` and secrets from `<home>/.env` (or the environment)."""
    home = home or app_home()
    data: dict = {}
    cfg = home / "config.toml"
    if cfg.exists():
        with cfg.open("rb") as f:
            data = tomllib.load(f)
    env = {**dotenv_values(home / ".env"), **{k: os.environ[k] for k in SECRET_KEYS if k in os.environ}}
    data["faceit_api_key"] = env.get("FACEIT_API_KEY") or ""
    data["faceit_download_token"] = env.get("FACEIT_DOWNLOAD_TOKEN") or ""
    return Settings.model_validate(data)


def save_settings(settings: Settings, home: Path | None = None) -> None:
    """Write non-secret settings to config.toml and secrets to .env."""
    home = home or app_home()
    home.mkdir(parents=True, exist_ok=True)
    data = settings.model_dump(by_alias=True, exclude={"faceit_api_key", "faceit_download_token"})
    with (home / "config.toml").open("wb") as f:
        tomli_w.dump(data, f)
    env_path = home / ".env"
    env_path.touch(exist_ok=True)
    set_key(str(env_path), "FACEIT_API_KEY", settings.faceit_api_key, quote_mode="never")
    set_key(str(env_path), "FACEIT_DOWNLOAD_TOKEN", settings.faceit_download_token, quote_mode="never")


def validate_dir(path: str, *, write: bool = False) -> str | None:
    """Check that `path` is an absolute, existing, accessible directory.

    Returns None when valid, otherwise a human-readable error message.
    """
    if not path:
        return "Not set."
    p = Path(path).expanduser()
    if not p.is_absolute():
        return "Must be an absolute path (for example /Users/you/demos)."
    if not p.exists():
        return "Folder does not exist."
    if not p.is_dir():
        return "Path is a file, not a folder."
    if not os.access(p, os.R_OK | os.X_OK):
        return "Folder is not readable."
    if write and not os.access(p, os.W_OK):
        return "Folder is not writable."
    return None


def safe_path(path: str | Path, settings: Settings) -> Path:
    """Resolve `path` and make sure it lies inside one of the configured folders.

    Raises PathError otherwise. Every file access driven by user input goes through this.
    """
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise PathError(f"Path must be absolute: {path}")
    resolved = p.resolve()
    for root in settings.allowed_roots():
        if resolved == root or resolved.is_relative_to(root):
            return resolved
    raise PathError(f"Path is outside the configured demos, recordings and output folders: {path}")
