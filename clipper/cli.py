"""Command-line interface. Thin wrapper over the shared core modules."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from . import analyze as analyze_mod
from . import clips as clips_mod
from . import demos as demos_mod
from .config import Settings, load_settings, save_settings, validate_dir
from .errors import ClipperError
from .models import Player

app = typer.Typer(help="Find highlights in FACEIT CS2 demos and cut them into clips.", no_args_is_help=True)
config_app = typer.Typer(help="Show or change settings.", no_args_is_help=True)
app.add_typer(config_app, name="config")
console = Console()

PATH_FIELDS = {"demos_dir": True, "recordings_dir": False, "output_dir": True}  # field -> needs write


def _fail(e: Exception) -> None:
    console.print(f"[bold red]Error:[/] {e}")
    raise typer.Exit(1)


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


@config_app.command("show")
def config_show() -> None:
    """Print current settings (secrets masked) and path validation."""
    s = load_settings()
    table = Table("Setting", "Value", "Status")
    for field, value in s.model_dump(exclude={"weights"}).items():
        shown = ("•" * 8 if value else "") if field in ("faceit_api_key", "faceit_download_token") else str(value)
        status = ""
        if field in PATH_FIELDS:
            err = validate_dir(value, write=PATH_FIELDS[field])
            status = "[green]✓[/]" if err is None else f"[red]{err}[/]"
        table.add_row(field, shown, status)
    console.print(table)


@config_app.command("set")
def config_set(key: str, value: str) -> None:
    """Set a setting, e.g. `clipper config set demos_dir /Users/me/demos`."""
    s = load_settings()
    if key not in Settings.model_fields or key == "weights":
        _fail(ClipperError(f"Unknown setting {key}. Valid: {', '.join(k for k in Settings.model_fields if k != 'weights')}"))
    if key in PATH_FIELDS and (err := validate_dir(value, write=PATH_FIELDS[key])):
        _fail(ClipperError(f"{key}: {err}"))
    data = s.model_dump(by_alias=True)
    data[key] = value
    save_settings(Settings.model_validate(data))
    console.print(f"[green]Saved[/] {key}")


@app.command()
def scan(folder: Optional[str] = typer.Argument(None, help="Absolute folder (default: configured demos_dir)")) -> None:
    """Find demos (and decompress .zst/.gz) in the demos folder."""
    s = load_settings()
    try:
        with console.status("Scanning…") as status:
            found = demos_mod.scan(s, folder, progress=lambda i, n, name: status.update(f"Reading {i}/{n}: {name}"))
    except ClipperError as e:
        _fail(e)
    table = Table("ID", "File", "Map", "Date", "Size", "Status")
    for d in found:
        state = f"[red]{d.error}[/]" if d.error else ("[green]analyzed[/]" if d.analyzed else "new")
        table.add_row(str(d.id or "-"), d.filename, d.map or "?", d.date[:16].replace("T", " "), _human_size(d.size), state)
    console.print(table)
    console.print(f"{len(found)} demo(s)")


def _load(demo: str):
    s = load_settings()
    try:
        info = demos_mod.get_demo(demo, s)
        with console.status(f"Parsing {info.filename}…") as status:
            match = analyze_mod.ensure_parsed(info, s, progress=lambda m: status.update(f"{info.filename}: {m}"))
    except ClipperError as e:
        _fail(e)
    return s, info, match


def _roster(players: list[Player], my_id: str) -> list[Player]:
    """Roster for display: real players with at least one kill, grouped by team."""
    return [p for p in players if p.kills > 0 or p.steamid == my_id]


def _print_roster(players: list[Player], team_names: dict, my_id: str, counts: dict[str, int] | None = None) -> None:
    for team in ("A", "B"):
        members = [p for p in players if p.team == team]
        if not members:
            continue
        title = team_names.get(team) or f"Team {team}"
        table = Table("#", "Player", "SteamID64", "K", "D", "A", "ADR", "HS%", "K/D", *(["HL"] if counts else []),
                      title=f"{title} ({'started CT' if team == 'A' else 'started T'})")
        for p in members:
            idx = players.index(p) + 1
            name = p.name + (" [bold cyan](you)[/]" if p.steamid == my_id else "") + (" [dim](bot)[/]" if p.is_bot else "")
            row = [str(idx), name, p.steamid, str(p.kills), str(p.deaths), str(p.assists), f"{p.adr:.1f}",
                   f"{p.hs_pct:.0f}", f"{p.kd:.2f}"]
            if counts:
                row.append(str(counts.get(p.steamid, 0)))
            table.add_row(*row)
        console.print(table)


def _resolve_players(wanted: list[str], players: list[Player]) -> list[Player]:
    """Match --player values to roster entries by SteamID64, exact name, or unique name substring."""
    chosen: list[Player] = []
    for w in wanted:
        lw = w.lower()
        hits = [p for p in players if p.steamid == w] or [p for p in players if p.name.lower() == lw] \
            or [p for p in players if lw in p.name.lower()]
        if not hits:
            _fail(ClipperError(f"No player matches '{w}'. Run `clipper players <demo>` to see the roster."))
        if len(hits) > 1:
            _fail(ClipperError(f"'{w}' matches several players: {', '.join(p.name for p in hits)}. Use a SteamID64."))
        if hits[0] not in chosen:
            chosen.append(hits[0])
    return chosen


@app.command()
def players(demo: str = typer.Argument(..., help="Demo id, filename, or absolute path")) -> None:
    """Print the roster of a demo with per-player stats."""
    s, info, match = _load(demo)
    console.print(f"[bold]{info.filename}[/] — {match.map or '?'} — {len(match.rounds)} rounds")
    _print_roster(_roster(match.players, s.my_steam_id), match.team_names, s.my_steam_id)


@app.command()
def analyze(
    demo: str = typer.Argument(..., help="Demo id, filename, or absolute path"),
    player: list[str] = typer.Option([], "--player", "-p", help="SteamID64 or name; repeat for more"),
    all_players: bool = typer.Option(False, "--all", help="Show highlights for every player"),
    force: bool = typer.Option(False, "--force", help="Re-parse the demo even if cached"),
) -> None:
    """Find highlights for chosen players (the demo is parsed once and cached)."""
    s = load_settings()
    try:
        info = demos_mod.get_demo(demo, s)
        with console.status(f"Analyzing {info.filename}…") as status:
            match = analyze_mod.analyze(info, s, force=force, progress=lambda m: status.update(f"{info.filename}: {m}"))
    except ClipperError as e:
        _fail(e)
    roster = _roster(match.players, s.my_steam_id)
    if all_players:
        chosen = roster
    elif player:
        chosen = _resolve_players(player, roster)
    else:
        all_hl = analyze_mod.get_highlights(info.id)
        counts: dict[str, int] = {}
        for h in all_hl:
            counts[h.steamid] = counts.get(h.steamid, 0) + 1
        _print_roster(roster, match.team_names, s.my_steam_id, counts)
        default = ",".join(str(roster.index(p) + 1) for p in roster if p.steamid == s.my_steam_id) or None
        answer = typer.prompt("Pick players by # (comma-separated, or 'all')", default=default)
        if answer.strip().lower() == "all":
            chosen = roster
        else:
            try:
                chosen = [roster[int(x) - 1] for x in answer.replace(" ", "").split(",") if x]
            except (ValueError, IndexError):
                _fail(ClipperError(f"Invalid selection: {answer}"))
    hl = analyze_mod.get_highlights(info.id, [p.steamid for p in chosen])
    table = Table("ID", "Player", "Type", "Round", "Time", "Len", "Score", "Description",
                  title=f"Highlights — {info.filename} ({match.map or '?'})")
    for h in hl:
        table.add_row(str(h.id), h.name, h.type, str(h.round), f"{int(h.start_s // 60)}:{int(h.start_s % 60):02d}",
                      f"{h.duration_s:.0f}s", f"{h.score:.1f}", h.description)
    console.print(table)
    console.print(f"{len(hl)} highlight(s) for {', '.join(p.name for p in chosen) or 'nobody'}")


@app.command()
def cut(
    demo: str = typer.Argument(..., help="Demo id, filename, or absolute path"),
    recording: str = typer.Option(..., "--recording", "-r", help="Absolute path of the OBS recording"),
    player: list[str] = typer.Option([], "--player", "-p", help="SteamID64 or name; repeat for more"),
    all_players: bool = typer.Option(False, "--all", help="Highlights of every player"),
    ids: Optional[str] = typer.Option(None, "--ids", help="Comma-separated highlight ids (from `analyze`)"),
    top: Optional[int] = typer.Option(None, "--top", help="Only the N best-scoring highlights"),
    offset: Optional[float] = typer.Option(None, "--offset", help="Seconds: recording time = demo time + offset"),
    round1_at: Optional[str] = typer.Option(
        None, "--round1-at", help="Recording timestamp (m:ss) when round 1 freeze time ends; sets the offset"),
    fast: bool = typer.Option(False, "--fast", help="Stream copy (instant, keyframe-snapped, 1 segment only)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be cut"),
) -> None:
    """Cut highlights from an OBS recording of the match into the output folder."""
    s, info, match = _load(demo)
    roster = _roster(match.players, s.my_steam_id)
    if ids:
        hl = analyze_mod.get_highlights(info.id, ids=[int(x) for x in ids.split(",") if x.strip()])
    else:
        if all_players:
            chosen = roster
        elif player:
            chosen = _resolve_players(player, roster)
        elif s.my_steam_id and any(p.steamid == s.my_steam_id for p in roster):
            chosen = [p for p in roster if p.steamid == s.my_steam_id]
        else:
            _fail(ClipperError("Choose players with --player/--all, highlight --ids, or set my_steam_id."))
        hl = analyze_mod.get_highlights(info.id, [p.steamid for p in chosen])
    if top:
        hl = hl[:top]
    if not hl:
        _fail(ClipperError("No highlights to cut. Run `clipper analyze` to see what's available."))

    if round1_at is not None:
        try:
            offset = clips_mod.calibrate_offset(match.rounds[0].live_tick / match.tickrate,
                                                clips_mod.parse_timestamp(round1_at))
        except ClipperError as e:
            _fail(e)
        console.print(f"Sync offset from round 1: [bold]{offset:+.2f}s[/]")
    if offset is None:
        offset = demos_mod.get_sync_offset(info.id)
        if offset is None:
            _fail(ClipperError("No sync offset. Pass --offset <seconds> or --round1-at <m:ss in the recording>."))
        console.print(f"Using saved sync offset {offset:+.2f}s")

    table = Table("ID", "Player", "Type", "Round", "Recording time", "Len", "File")
    for h in hl:
        a = (h.segments[0][0] if h.segments else h.start_s) + offset
        table.add_row(str(h.id), h.name, h.type, str(h.round), f"{int(a // 60)}:{a % 60:04.1f}",
                      f"{h.duration_s:.0f}s", clips_mod.clip_filename(h, match.map))
    console.print(table)
    if dry_run:
        return
    try:
        with console.status("Cutting…") as status:
            made = clips_mod.cut_many(hl, recording, offset, s, map_name=match.map, fast=fast,
                                      progress=lambda i, n, m: status.update(f"Cutting {min(i + 1, n)}/{n}: {m}"))
    except ClipperError as e:
        _fail(e)
    for c in made:
        console.print(f"[green]✓[/] {c.path}")


@app.command()
def export(
    demo: str = typer.Argument(..., help="Demo id, filename, or absolute path"),
    player: list[str] = typer.Option([], "--player", "-p", help="SteamID64 or name; repeat for more"),
    all_players: bool = typer.Option(False, "--all", help="Highlights of every player"),
    ids: Optional[str] = typer.Option(None, "--ids", help="Comma-separated highlight ids"),
    top: Optional[int] = typer.Option(None, "--top", help="Only the N best-scoring highlights"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Output JSON (default: <output_dir>/<demo>.highlights.json)"),
) -> None:
    """Export chosen highlights (ticks, POV player, segments) as a render job for an external recorder."""
    import json

    s, info, match = _load(demo)
    roster = _roster(match.players, s.my_steam_id)
    if ids:
        hl = analyze_mod.get_highlights(info.id, ids=[int(x) for x in ids.split(",") if x.strip()])
    else:
        chosen = roster if all_players else _resolve_players(player, roster) if player else \
            [p for p in roster if p.steamid == s.my_steam_id]
        if not chosen:
            _fail(ClipperError("Choose players with --player/--all, --ids, or set my_steam_id."))
        hl = analyze_mod.get_highlights(info.id, [p.steamid for p in chosen])
    hl = hl[:top] if top else hl
    if not hl:
        _fail(ClipperError("No highlights to export."))
    if out is None:
        if err := validate_dir(s.output_dir, write=True):
            _fail(ClipperError(f"output_dir: {err} (or pass --out)"))
        out = Path(s.output_dir) / f"{Path(info.filename).stem}.highlights.json"
    out.write_text(json.dumps(clips_mod.export_highlights(info, match, hl), indent=2), encoding="utf-8")
    console.print(f"[green]✓[/] {len(hl)} highlight(s) → {out}")


@app.command()
def placeholder(
    demo: str = typer.Argument(..., help="Demo id, filename, or absolute path"),
) -> None:
    """Render a placeholder 'recording' (clock, score, kill feed) from demo data into the recordings folder.

    Useful before you have real footage: cut clips from it with --offset 0.
    """
    s, info, match = _load(demo)
    if err := validate_dir(s.recordings_dir, write=True):
        _fail(ClipperError(f"recordings_dir {s.recordings_dir or '(not set)'}: {err}"))
    from . import placeholder as ph

    out = Path(s.recordings_dir) / f"placeholder_{Path(info.filename).stem}.mp4"
    try:
        with console.status("Rendering…") as status:
            ph.render(match, out, progress=status.update)
    except ClipperError as e:
        _fail(e)
    console.print(f"[green]✓[/] {out}\nCut from it with: clipper cut {info.id} -r '{out}' --offset 0 --all")


def _print_matches(matches) -> None:
    table = Table("Date", "Map", "Score", "Result", "Demo", "Match ID")
    for m in matches:
        res = {"win": "[green]W[/]", "loss": "[red]L[/]"}.get(m.result, "?")
        demo = {"downloaded": "[green]on disk[/]", "expired": "[yellow]expired[/]", "error": f"[red]{m.error}[/]"}.get(
            m.status, "available" if m.demo_url else "[dim]none[/]")
        table.add_row((m.date or "")[:16].replace("T", " "), (m.map or "?").removeprefix("de_"), m.score or "?",
                      res, demo, m.match_id)
    console.print(table)


@app.command()
def matches(limit: int = typer.Option(20, help="How many recent matches")) -> None:
    """List your recent FACEIT CS2 matches (needs faceit_username and an API key)."""
    from . import api as faceit

    s = load_settings()
    try:
        with console.status("Fetching from FACEIT…"):
            found = faceit.fetch_matches(s, limit)
    except ClipperError as e:
        _fail(e)
    _print_matches(found)


@app.command()
def download(
    limit: int = typer.Option(20, help="Look at this many recent matches"),
    match: list[str] = typer.Option([], "--match", "-m", help="Only these match ids"),
) -> None:
    """Download and decompress demos for recent matches you don't have yet (needs a Downloads API token)."""
    from . import api as faceit

    s = load_settings()
    try:
        with console.status("Downloading…") as status:
            found = faceit.download_new(s, limit, match_ids=match or None,
                                        progress=lambda p, m: status.update(f"{m} ({p:.0%})"))
    except ClipperError as e:
        _fail(e)
    _print_matches(found)
    if any(m.status == "downloaded" for m in found):
        demos_mod.scan(s)
        console.print("New demos indexed. Next: [bold]clipper analyze <demo>[/]")


@app.command()
def serve(
    port: int = typer.Option(8765, help="Port on 127.0.0.1"),
    reload: bool = typer.Option(False, help="Auto-reload on code changes (development)"),
    lan: bool = typer.Option(False, help="Also serve on your local network (http://<this PC's IP>:<port>)"),
) -> None:
    """Start the web app on http://127.0.0.1:<port> (localhost only unless --lan)."""
    import os

    if lan:
        os.environ["CLIPPER_LAN"] = "1"  # must be set before clipper.server is imported (Host allow-list)
    from .server import lan_hosts
    from .server import serve as run_server

    console.print(f"clipper running at [bold]http://127.0.0.1:{port}[/]")
    if lan:
        for h in lan_hosts():
            console.print(f"  on your network: [bold]http://{h}:{port}[/]")
        console.print("  (rendering in CS2 can only be started from this PC)")
    run_server(port, reload, lan)


if __name__ == "__main__":
    app()
