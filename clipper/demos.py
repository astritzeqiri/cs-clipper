"""Finding demos on disk, decompressing .zst/.gz archives and indexing them in SQLite."""

from __future__ import annotations

import gzip
import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import zstandard

from . import db
from .config import Settings, safe_path, validate_dir
from .errors import CorruptDemoError, PathError

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"
DEM_MAGIC = b"PBDEMS2\x00"  # CS2 (Source 2) demo
COMPRESSED_SUFFIXES = (".zst", ".gz")


@dataclass
class DemoInfo:
    """A demo found on disk, as shown in the Demos table."""

    id: int
    path: str
    filename: str
    size: int
    map: str | None
    date: str  # ISO 8601, from the file's modification time
    analyzed: bool
    error: str | None


def sniff(path: Path) -> str:
    """Return 'zstd', 'gzip', 'dem' or 'unknown' based on the file's magic bytes."""
    with path.open("rb") as f:
        head = f.read(8)
    if head.startswith(ZSTD_MAGIC):
        return "zstd"
    if head.startswith(GZIP_MAGIC):
        return "gzip"
    if head.startswith(DEM_MAGIC):
        return "dem"
    return "unknown"


def decompressed_name(path: Path) -> Path:
    """`match.dem.zst` -> `match.dem`; `match.zst` -> `match.dem`."""
    stem = path.name
    for suffix in COMPRESSED_SUFFIXES:
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    if not stem.endswith(".dem"):
        stem += ".dem"
    return path.with_name(stem)


def decompress(src: Path, dest: Path | None = None) -> Path:
    """Decompress a .zst or .gz demo next to the original (format detected by magic bytes).

    Writes to a temporary file first so a crash never leaves a half-written .dem behind.
    Raises CorruptDemoError if the archive is invalid or does not contain a CS2 demo.
    """
    dest = dest or decompressed_name(src)
    kind = sniff(src)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with src.open("rb") as fin, tmp.open("wb") as fout:
            if kind == "zstd":
                zstandard.ZstdDecompressor().copy_stream(fin, fout)
            elif kind == "gzip":
                with gzip.GzipFile(fileobj=fin) as gz:
                    shutil.copyfileobj(gz, fout, 1024 * 1024)
            elif kind == "dem":
                shutil.copyfileobj(fin, fout, 1024 * 1024)
            else:
                raise CorruptDemoError(f"{src.name} is not a zstd/gzip archive or a CS2 demo.")
        if sniff(tmp) != "dem":
            raise CorruptDemoError(f"{src.name} decompressed, but the result is not a CS2 demo.")
        os.replace(tmp, dest)
    except (zstandard.ZstdError, OSError, EOFError) as e:
        raise CorruptDemoError(f"Could not decompress {src.name}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def read_header(path: Path) -> dict[str, str]:
    """Read the demo header (map, server) quickly without parsing the whole demo."""
    from demoparser2 import DemoParser  # imported lazily: it's a heavy native module

    try:
        return DemoParser(str(path)).parse_header()
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as e:  # Rust panics surface as pyo3 PanicException (a BaseException)
        raise CorruptDemoError(f"Could not read demo header of {path.name}: {e}") from e


def _row_to_info(row: sqlite3.Row) -> DemoInfo:
    return DemoInfo(
        id=row["id"],
        path=row["path"],
        filename=Path(row["path"]).name,
        size=row["size"],
        map=row["map"],
        date=datetime.fromtimestamp(row["mtime"], tz=timezone.utc).isoformat(),
        analyzed=bool(row["analyzed"]),
        error=row["error"],
    )


def index_demo(conn: sqlite3.Connection, path: Path, source: Path | None = None) -> DemoInfo:
    """Insert or refresh one .dem file in the index; re-reads the header only if the file changed."""
    st = path.stat()
    row = conn.execute("SELECT * FROM demos WHERE path = ?", (str(path),)).fetchone()
    if row and row["size"] == st.st_size and row["mtime"] == st.st_mtime and (row["map"] or row["error"]):
        return _row_to_info(row)

    map_name = server = error = None
    try:
        header = read_header(path)
        map_name, server = header.get("map_name"), header.get("server_name")
    except CorruptDemoError as e:
        error = str(e)

    if row:  # file changed on disk: forget previous analysis
        conn.execute(
            "UPDATE demos SET size=?, mtime=?, map=?, server_name=?, error=?, analyzed=0, analyzed_at=NULL,"
            " source_path=COALESCE(?, source_path) WHERE id=?",
            (st.st_size, st.st_mtime, map_name, server, error, str(source) if source else None, row["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO demos (path, source_path, size, mtime, map, server_name, error) VALUES (?,?,?,?,?,?,?)",
            (str(path), str(source) if source else None, st.st_size, st.st_mtime, map_name, server, error),
        )
    row = conn.execute("SELECT * FROM demos WHERE path = ?", (str(path),)).fetchone()
    return _row_to_info(row)


def scan(
    settings: Settings,
    folder: str | None = None,
    *,
    home: Path | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> list[DemoInfo]:
    """Recursively find demos under `folder` (default: the configured demos folder).

    Compressed demos (.zst/.gz) are decompressed next to the original unless a .dem with
    the same name already exists. Every .dem is indexed in SQLite. Demos that were indexed
    before but are gone from disk are removed from the index.
    """
    folder = folder or settings.demos_dir
    if err := validate_dir(folder, write=True):
        raise PathError(f"Demos folder {folder or '(not set)'}: {err}")
    root = safe_path(folder, settings)

    archives = [p for p in root.rglob("*") if p.is_file() and p.name.endswith(COMPRESSED_SUFFIXES)]
    sources: dict[Path, Path] = {}
    errors: list[tuple[Path, str]] = []
    for archive in archives:
        target = decompressed_name(archive)
        if not target.exists():
            try:
                decompress(archive, target)
            except CorruptDemoError as e:
                errors.append((archive, str(e)))
                continue
        sources[target] = archive

    dems = sorted(p for p in root.rglob("*.dem") if p.is_file())
    results: list[DemoInfo] = []
    with db.connect(home) as conn:
        for i, dem in enumerate(dems, 1):
            if progress:
                progress(i, len(dems), dem.name)
            results.append(index_demo(conn, dem.resolve(), sources.get(dem)))
        # drop index rows for demos under this folder that no longer exist
        for row in conn.execute("SELECT id, path FROM demos").fetchall():
            p = Path(row["path"])
            if p.is_relative_to(root) and not p.exists():
                conn.execute("DELETE FROM demos WHERE id = ?", (row["id"],))
        for archive, msg in errors:  # surface broken archives in the list too
            results.append(
                DemoInfo(id=0, path=str(archive), filename=archive.name, size=archive.stat().st_size,
                         map=None, date=datetime.fromtimestamp(archive.stat().st_mtime, tz=timezone.utc).isoformat(),
                         analyzed=False, error=msg)
            )
    return results


def get_demo(demo: str | int, settings: Settings, home: Path | None = None) -> DemoInfo:
    """Look up a demo by DB id, absolute path, or filename (indexing it first if it's a new path)."""
    with db.connect(home) as conn:
        if isinstance(demo, int) or str(demo).isdigit():
            row = conn.execute("SELECT * FROM demos WHERE id = ?", (int(demo),)).fetchone()
            if row:
                return _row_to_info(row)
        p = Path(str(demo)).expanduser()
        if p.is_absolute():
            path = safe_path(p, settings)
            if not path.exists():
                raise PathError(f"Demo not found: {path}")
            if path.name.endswith(COMPRESSED_SUFFIXES):
                target = decompressed_name(path)
                if not target.exists():
                    decompress(path, target)
                return index_demo(conn, target, path)
            return index_demo(conn, path)
        rows = conn.execute("SELECT * FROM demos WHERE path LIKE ?", (f"%/{p.name}",)).fetchall()
        if len(rows) == 1:
            return _row_to_info(rows[0])
        if len(rows) > 1:
            raise PathError(f"More than one demo is named {p.name}; use the full path or the demo id.")
    raise PathError(f"Unknown demo: {demo}. Run `clipper scan` first, or pass an absolute path.")


def get_sync_offset(demo_id: int, home: Path | None = None) -> float | None:
    """The sync offset last used to cut clips for this demo, if any."""
    with db.connect(home) as conn:
        row = conn.execute("SELECT sync_offset FROM demos WHERE id = ?", (demo_id,)).fetchone()
    return row["sync_offset"] if row else None
