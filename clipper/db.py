"""SQLite storage: demo index, parsed match data, highlights, clips and FACEIT cache.

Each call opens a short-lived connection so the module is safe to use from the
CLI, FastAPI request handlers and background job threads alike.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import app_home

SCHEMA = """
CREATE TABLE IF NOT EXISTS demos (
    id            INTEGER PRIMARY KEY,
    path          TEXT NOT NULL UNIQUE,      -- absolute path of the .dem file
    source_path   TEXT,                      -- original .zst/.gz if it was decompressed
    size          INTEGER NOT NULL,
    mtime         REAL NOT NULL,
    map           TEXT,
    server_name   TEXT,
    analyzed      INTEGER NOT NULL DEFAULT 0,
    analyzed_at   TEXT,
    error         TEXT,
    faceit_match_id TEXT,
    added_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One row per real player in a parsed demo. team is 'A' (started CT) or 'B' (started T).
CREATE TABLE IF NOT EXISTS players (
    demo_id    INTEGER NOT NULL REFERENCES demos(id) ON DELETE CASCADE,
    steamid    TEXT NOT NULL,          -- SteamID64, or 'BOT:<name>' for bots
    name       TEXT NOT NULL,
    team       TEXT NOT NULL,
    team_name  TEXT,
    is_bot     INTEGER NOT NULL DEFAULT 0,
    kills      INTEGER NOT NULL,
    deaths     INTEGER NOT NULL,
    assists    INTEGER NOT NULL,
    damage     INTEGER NOT NULL,
    hs_kills   INTEGER NOT NULL,
    rounds     INTEGER NOT NULL,       -- rounds the player was present for (for ADR)
    PRIMARY KEY (demo_id, steamid)
);

CREATE TABLE IF NOT EXISTS rounds (
    demo_id     INTEGER NOT NULL REFERENCES demos(id) ON DELETE CASCADE,
    number      INTEGER NOT NULL,
    start_tick  INTEGER NOT NULL,      -- round_start (window start)
    live_tick   INTEGER NOT NULL,      -- freeze time over
    end_tick    INTEGER NOT NULL,      -- round_end
    winner_team TEXT,                  -- 'A' / 'B' / NULL (draw or unknown)
    ct_team     TEXT NOT NULL,         -- which team played CT this round
    alive_json  TEXT NOT NULL,         -- {"A": [steamid...], "B": [...]} alive at live_tick
    PRIMARY KEY (demo_id, number)
);

CREATE TABLE IF NOT EXISTS kills (
    demo_id        INTEGER NOT NULL REFERENCES demos(id) ON DELETE CASCADE,
    tick           INTEGER NOT NULL,
    round          INTEGER NOT NULL,
    attacker       TEXT,               -- NULL for world / bomb / fall damage
    attacker_team  TEXT,
    victim         TEXT NOT NULL,
    victim_team    TEXT,
    assister       TEXT,
    weapon         TEXT,
    headshot       INTEGER NOT NULL DEFAULT 0,
    noscope        INTEGER NOT NULL DEFAULT 0,
    thrusmoke      INTEGER NOT NULL DEFAULT 0,
    wallbang       INTEGER NOT NULL DEFAULT 0,
    attackerblind  INTEGER NOT NULL DEFAULT 0,
    flash_assist   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS kills_demo ON kills(demo_id, round, tick);

CREATE TABLE IF NOT EXISTS highlights (
    id          INTEGER PRIMARY KEY,
    demo_id     INTEGER NOT NULL REFERENCES demos(id) ON DELETE CASCADE,
    steamid     TEXT NOT NULL,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL,         -- ace, 4k, 3k, 2k, kill, clutch
    round       INTEGER NOT NULL,
    start_tick  INTEGER NOT NULL,
    end_tick    INTEGER NOT NULL,
    start_s     REAL NOT NULL,
    end_s       REAL NOT NULL,
    score       REAL NOT NULL,
    description TEXT NOT NULL,
    tags_json   TEXT NOT NULL DEFAULT '[]',
    segments_json TEXT NOT NULL DEFAULT '[]'  -- [[start_s, end_s], ...] clip parts, demo time
);
CREATE INDEX IF NOT EXISTS highlights_demo ON highlights(demo_id, steamid);

CREATE TABLE IF NOT EXISTS clips (
    id           INTEGER PRIMARY KEY,
    demo_id      INTEGER REFERENCES demos(id) ON DELETE SET NULL,
    highlight_id INTEGER,                -- may point at a re-scored (deleted) highlight
    path         TEXT NOT NULL,
    player       TEXT NOT NULL,
    type         TEXT NOT NULL,
    round        INTEGER NOT NULL,
    duration_s   REAL NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


# Columns added after a table first shipped: (table, column, definition)
MIGRATIONS = [
    ("highlights", "segments_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("demos", "recording_path", "TEXT"),
    ("demos", "sync_offset", "REAL"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that older databases are missing."""
    for table, column, definition in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def db_path(home: Path | None = None) -> Path:
    """Location of the SQLite database file."""
    return (home or app_home()) / "data" / "clipper.db"


@contextmanager
def connect(home: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Open the database (creating it and its schema if needed) and commit on success."""
    path = db_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
