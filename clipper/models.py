"""Shared data models used by the core, the CLI and the FastAPI layer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, computed_field

Team = Literal["A", "B"]  # A = started the match on CT, B = started on T


class Player(BaseModel):
    """A player's identity and scoreboard for one demo."""

    steamid: str
    name: str
    team: Team
    team_name: str | None = None
    is_bot: bool = False
    kills: int = 0
    deaths: int = 0
    assists: int = 0
    damage: int = 0
    hs_kills: int = 0
    rounds: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def adr(self) -> float:
        return round(self.damage / self.rounds, 1) if self.rounds else 0.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def hs_pct(self) -> float:
        return round(100 * self.hs_kills / self.kills, 1) if self.kills else 0.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def kd(self) -> float:
        return round(self.kills / self.deaths, 2) if self.deaths else float(self.kills)


class Round(BaseModel):
    """One played round (warmup and pre-restart rounds excluded)."""

    number: int
    start_tick: int
    live_tick: int
    end_tick: int
    winner_team: Team | None = None
    ct_team: Team
    alive: dict[str, list[str]] = Field(default_factory=dict)  # team -> steamids alive when freeze time ended


class Kill(BaseModel):
    """One player_death event, normalised. attacker is None for world/bomb/fall deaths."""

    tick: int
    round: int
    attacker: str | None
    attacker_team: Team | None
    victim: str
    victim_team: Team | None
    assister: str | None = None
    weapon: str = ""
    headshot: bool = False
    noscope: bool = False
    thrusmoke: bool = False
    wallbang: bool = False
    attackerblind: bool = False
    flash_assist: bool = False

    @property
    def is_enemy_kill(self) -> bool:
        return bool(self.attacker) and self.attacker != self.victim and self.attacker_team != self.victim_team


class ParsedMatch(BaseModel):
    """Everything extracted from one demo; cached in SQLite so we never re-parse."""

    map: str | None
    tickrate: int
    team_names: dict[str, str | None]
    players: list[Player]
    rounds: list[Round]
    kills: list[Kill]


class Highlight(BaseModel):
    """A clip-worthy moment for one player."""

    id: int | None = None
    demo_id: int | None = None
    steamid: str
    name: str
    type: str
    round: int
    start_tick: int
    end_tick: int
    start_s: float
    end_s: float
    score: float
    description: str
    tags: list[str] = Field(default_factory=list)
    segments: list[tuple[float, float]] = Field(default_factory=list)  # clip parts in demo seconds

    @computed_field  # type: ignore[prop-decorator]
    @property
    def duration_s(self) -> float:
        """Length of the finished clip (sum of its segments)."""
        if self.segments:
            return round(sum(b - a for a, b in self.segments), 1)
        return round(self.end_s - self.start_s, 1)
