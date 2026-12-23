"""FACEIT Data API v4 client, match cache, and demo downloads.

- Data API (player lookup, CS2 history, match details) needs a server-side API key,
  sent as `Authorization: Bearer <key>`.
- Demo files are NOT directly downloadable: a match's `demo_url` is a resource URL that
  must be exchanged for a signed link via the Downloads API, which needs a separate
  access token with the Downloads API scope (apply at https://fce.gg/downloads-api-application).
  Without it, download demos by hand from the match room ("Watch demo") into the demos folder.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from . import db
from .config import Settings, safe_path, validate_dir
from .demos import COMPRESSED_SUFFIXES, decompress, decompressed_name
from .errors import ClipperError, DemoExpiredError, FaceitError, PathError

DATA_API = "https://open.faceit.com/data/v4"
DOWNLOAD_API = "https://open.faceit.com/download/v2/demos/download"
GAME = "cs2"
HISTORY_WINDOW_DAYS = 365  # FACEIT's history `from` defaults to one month ago

SCHEMA = """
CREATE TABLE IF NOT EXISTS faceit_matches (
    match_id     TEXT PRIMARY KEY,
    nickname     TEXT NOT NULL,          -- whose history this row came from
    map          TEXT,
    started_at   INTEGER,
    finished_at  INTEGER,
    score        TEXT,                   -- "13 - 11" from the player's side
    result       TEXT,                   -- win / loss / unknown
    demo_url     TEXT,
    faceit_url   TEXT,
    status       TEXT NOT NULL DEFAULT 'new',  -- new / downloaded / expired / error
    error        TEXT,
    fetched_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


@dataclass
class FaceitMatch:
    """One CS2 match from the player's FACEIT history."""

    match_id: str
    map: str | None
    date: str | None  # ISO 8601
    score: str | None
    result: str
    demo_url: str | None
    faceit_url: str | None
    status: str
    local_demo: str | None = None  # path of the matching .dem on disk, if any
    error: str | None = None


class FaceitClient:
    """Small FACEIT API client with retries for 429/5xx and readable errors."""

    def __init__(self, api_key: str, download_token: str = "", *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4) -> None:
        if not api_key:
            raise FaceitError("No FACEIT API key. Add a server-side key in Settings (or FACEIT_API_KEY in .env).")
        self.api_key = api_key
        self.download_token = download_token
        self._http = httpx.Client(transport=transport, timeout=30, follow_redirects=True,
                                  headers={"User-Agent": "clipper/0.1"})
        self._sleep = sleep
        self._max_retries = max_retries

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> FaceitClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------------------------------------------------------- transport

    def _request(self, method: str, url: str, *, token: str, **kw: Any) -> httpx.Response:
        delay = 1.0
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._http.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kw)
            except httpx.TransportError as e:
                if attempt == self._max_retries:
                    raise FaceitError(f"Could not reach FACEIT: {e}") from e
                self._sleep(delay)
                delay *= 2
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < self._max_retries:
                retry_after = resp.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.replace(".", "").isdigit() else delay
                self._sleep(min(wait, 60))
                delay *= 2
                continue
            return resp
        return resp  # pragma: no cover

    def _get(self, path: str, **params: Any) -> dict:
        resp = self._request("GET", f"{DATA_API}{path}", token=self.api_key, params=params)
        if resp.status_code in (401, 403):
            raise FaceitError("FACEIT rejected the API key (HTTP %d). Check it is a valid server-side key."
                              % resp.status_code)
        if resp.status_code == 404:
            raise FaceitError(f"Not found on FACEIT: {path}")
        if resp.status_code == 429:
            raise FaceitError("FACEIT rate limit reached. Wait a minute and try again.")
        if resp.status_code >= 400:
            raise FaceitError(f"FACEIT API error {resp.status_code} on {path}")
        return resp.json()

    # ---------------------------------------------------------------- data API

    def player(self, nickname: str) -> dict:
        """Player by nickname: player_id, nickname, steam_id_64, ..."""
        try:
            return self._get("/players", nickname=nickname, game=GAME)
        except FaceitError as e:
            if "Not found" in str(e):
                raise FaceitError(f"No FACEIT player called '{nickname}' (nicknames are case-sensitive).") from e
            raise

    def history(self, player_id: str, limit: int = 20, offset: int = 0) -> list[dict]:
        """Most recent CS2 matches (history items: match_id, results, teams, ...)."""
        since = int(time.time()) - HISTORY_WINDOW_DAYS * 86400
        data = self._get(f"/players/{player_id}/history", game=GAME, offset=offset, limit=min(limit, 100),
                         **{"from": since})
        return data.get("items", [])

    def match(self, match_id: str) -> dict:
        """Full match details, including map pick and demo_url."""
        return self._get(f"/matches/{match_id}")

    # ---------------------------------------------------------------- downloads API

    def signed_demo_url(self, resource_url: str) -> str:
        """Exchange a demo resource URL for a short-lived signed download URL."""
        if not self.download_token:
            raise FaceitError(
                "Downloading demos needs a FACEIT Downloads API token (a separate approval: "
                "https://fce.gg/downloads-api-application). Until then, open the match room on faceit.com, "
                "click 'Watch demo' and save the file into your demos folder."
            )
        resp = self._request("POST", DOWNLOAD_API, token=self.download_token, json={"resource_url": resource_url})
        if resp.status_code in (401, 403):
            raise FaceitError(f"FACEIT rejected the Downloads API token (HTTP {resp.status_code}).")
        if resp.status_code in (404, 410):
            raise DemoExpiredError("This demo is no longer available on FACEIT (demos expire after a while).")
        if resp.status_code >= 400:
            raise FaceitError(f"Downloads API error {resp.status_code}")
        url = (resp.json().get("payload") or {}).get("download_url")
        if not url:
            raise FaceitError("Downloads API returned no download_url.")
        return url

    def download(self, url: str, dest: Path, progress: Callable[[int, int], None] | None = None) -> Path:
        """Stream a (signed) URL to `dest` via a .part file."""
        tmp = dest.with_name(dest.name + ".part")
        try:
            with self._http.stream("GET", url) as resp:
                if resp.status_code in (403, 404, 410):
                    raise DemoExpiredError("The demo download link has expired or the demo was deleted.")
                if resp.status_code >= 400:
                    raise FaceitError(f"Demo download failed (HTTP {resp.status_code}).")
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                with tmp.open("wb") as f:
                    for chunk in resp.iter_bytes(1024 * 1024):
                        f.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
            tmp.replace(dest)
        except httpx.TransportError as e:
            raise FaceitError(f"Demo download interrupted: {e}") from e
        finally:
            tmp.unlink(missing_ok=True)
        return dest


# --------------------------------------------------------------------------- parsing helpers


def _map_of(details: dict) -> str | None:
    pick = ((details.get("voting") or {}).get("map") or {}).get("pick") or []
    return pick[0] if pick else None


def _faction_of(match: dict, player_id: str) -> str | None:
    for fid, team in (match.get("teams") or {}).items():
        members = team.get("players") or team.get("roster") or []
        if any(m.get("player_id") == player_id for m in members):
            return fid
    return None


def summarize(item: dict, details: dict, player_id: str) -> dict:
    """Combine a history item and match details into one cache row."""
    results = details.get("results") or item.get("results") or {}
    fac = _faction_of(item, player_id) or _faction_of(details, player_id)
    score = results.get("score") or {}
    score_txt = None
    if fac and len(score) == 2:
        other = next(k for k in score if k != fac)
        score_txt = f"{score.get(fac)} - {score.get(other)}"
    winner = results.get("winner")
    result = "unknown" if not (fac and winner) else ("win" if winner == fac else "loss")
    demo = details.get("demo_url") or []
    return {
        "match_id": item.get("match_id") or details.get("match_id"),
        "map": _map_of(details),
        "started_at": item.get("started_at") or details.get("started_at"),
        "finished_at": item.get("finished_at") or details.get("finished_at"),
        "score": score_txt,
        "result": result,
        "demo_url": demo[0] if demo else None,
        "faceit_url": (details.get("faceit_url") or item.get("faceit_url") or "").replace("{lang}", "en") or None,
    }


# --------------------------------------------------------------------------- local linking + cache


def local_demos_by_match(settings: Settings) -> dict[str, Path]:
    """FACEIT demo files are named `<match_id>-<n>-<n>.dem[.zst]`: map match ids to files on disk."""
    if not settings.demos_dir or validate_dir(settings.demos_dir):
        return {}
    out: dict[str, Path] = {}
    for p in Path(settings.demos_dir).rglob("1-*"):
        name = p.name
        if not p.is_file() or not (name.endswith(".dem") or name.endswith(COMPRESSED_SUFFIXES)):
            continue
        # match ids look like 1-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx (6 dash-separated parts)
        parts = name.split("-")
        if len(parts) >= 6:
            mid = "-".join(parts[:6]).lower()
            if mid not in out or name.endswith(".dem"):
                out[mid] = p
    return out


MATCH_ID_RE = re.compile(r"1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def parse_match_id(text: str | None) -> str | None:
    """Find a FACEIT match id in a match id, a match room URL or a demo filename."""
    m = MATCH_ID_RE.search(text or "")
    return m.group(0).lower() if m else None


def match_demo_name(match_id: str) -> str:
    """The filename an uploaded demo gets, so it links to its match like a FACEIT download."""
    return f"{match_id}-1-1.dem"


def ensure_match_row(settings: Settings, match_id: str, home: Path | None = None) -> None:
    """Make sure the match is listed on the FACEIT page (even without an API key) and marked as on disk."""
    with db.connect(home) as conn:
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO faceit_matches (match_id, nickname, faceit_url, status, result) VALUES (?,?,?,?,?)"
            " ON CONFLICT(match_id) DO UPDATE SET status = 'downloaded', error = NULL",
            (match_id, settings.faceit_username, f"https://www.faceit.com/en/cs2/room/{match_id}",
             "downloaded", "unknown"),
        )


def _row_to_match(row: Any, local: dict[str, Path]) -> FaceitMatch:
    ts = row["finished_at"] or row["started_at"]
    lp = local.get(row["match_id"])
    status = "downloaded" if lp else row["status"]
    return FaceitMatch(
        match_id=row["match_id"], map=row["map"],
        date=datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None,
        score=row["score"], result=row["result"], demo_url=row["demo_url"], faceit_url=row["faceit_url"],
        status=status, local_demo=str(lp) if lp else None, error=row["error"],
    )


def cached_matches(settings: Settings, home: Path | None = None, limit: int = 50) -> list[FaceitMatch]:
    """Matches already fetched, newest first, with their local-demo status."""
    local = local_demos_by_match(settings)
    with db.connect(home) as conn:
        conn.executescript(SCHEMA)
        rows = conn.execute(
            # nickname '' = matches added by uploading a demo before FACEIT was configured
            "SELECT * FROM faceit_matches WHERE nickname IN (?, '')"
            " ORDER BY COALESCE(finished_at, started_at, strftime('%s', fetched_at)) DESC LIMIT ?",
            (settings.faceit_username, limit),
        ).fetchall()
    return [_row_to_match(r, local) for r in rows]


def fetch_matches(settings: Settings, limit: int = 20, *, client: FaceitClient | None = None,
                  home: Path | None = None, progress: Callable[[float, str], None] | None = None
                  ) -> list[FaceitMatch]:
    """Refresh the last `limit` CS2 matches for the configured nickname (details fetched once per match)."""
    if not settings.faceit_username:
        raise ClipperError("Set your FACEIT nickname in Settings first.")
    own = client is None
    client = client or FaceitClient(settings.faceit_api_key, settings.faceit_download_token)
    try:
        if progress:
            progress(0.02, f"Looking up {settings.faceit_username}")
        player = client.player(settings.faceit_username)
        pid = player["player_id"]
        items = client.history(pid, limit)
        with db.connect(home) as conn:
            conn.executescript(SCHEMA)
            known = {r["match_id"] for r in conn.execute("SELECT match_id FROM faceit_matches WHERE map IS NOT NULL")}
        for i, item in enumerate(items, 1):
            mid = item.get("match_id")
            if not mid or mid in known:
                continue
            if progress:
                progress(0.05 + 0.9 * i / max(len(items), 1), f"Match {i}/{len(items)}")
            try:
                details = client.match(mid)
            except FaceitError as e:
                details = {}
                err: str | None = str(e)
            else:
                err = None
            row = summarize(item, details, pid)
            with db.connect(home) as conn:
                conn.execute(
                    "INSERT INTO faceit_matches (match_id, nickname, map, started_at, finished_at, score, result,"
                    " demo_url, faceit_url, error) VALUES (?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(match_id) DO UPDATE SET map=excluded.map, score=excluded.score,"
                    " result=excluded.result, demo_url=excluded.demo_url, faceit_url=excluded.faceit_url,"
                    " error=excluded.error",
                    (row["match_id"], settings.faceit_username, row["map"], row["started_at"], row["finished_at"],
                     row["score"], row["result"], row["demo_url"], row["faceit_url"], err),
                )
    finally:
        if own:
            client.close()
    return cached_matches(settings, home, limit)


def download_new(settings: Settings, limit: int = 20, *, match_ids: list[str] | None = None,
                 client: FaceitClient | None = None, home: Path | None = None,
                 progress: Callable[[float, str], None] | None = None) -> list[FaceitMatch]:
    """Download (and decompress) demos for matches not on disk yet. Expired demos are marked, not fatal."""
    if err := validate_dir(settings.demos_dir, write=True):
        raise PathError(f"Demos folder {settings.demos_dir or '(not set)'}: {err}")
    root = safe_path(settings.demos_dir, settings)
    matches = fetch_matches(settings, limit, client=client, home=home)
    todo = [m for m in matches if m.status != "downloaded" and m.demo_url and (not match_ids or m.match_id in match_ids)]
    own = client is None
    client = client or FaceitClient(settings.faceit_api_key, settings.faceit_download_token)
    try:
        for i, m in enumerate(todo):
            label = f"{m.map or 'match'} {m.match_id[:10]}"
            if progress:
                progress(i / max(len(todo), 1), f"Downloading {label}")
            status, error = "downloaded", None
            try:
                url = client.signed_demo_url(m.demo_url)
                name = Path(httpx.URL(m.demo_url).path).name or f"{m.match_id}.dem.zst"
                dest = root / name
                client.download(url, dest, progress=lambda d, t: progress and t and progress(
                    (i + d / t) / max(len(todo), 1), f"Downloading {label} ({d >> 20}/{t >> 20} MB)"))
                if dest.name.endswith(COMPRESSED_SUFFIXES):
                    decompress(dest, decompressed_name(dest))
            except DemoExpiredError as e:
                status, error = "expired", str(e)
            except FaceitError as e:
                if "Downloads API token" in str(e):
                    raise  # same for every match: stop and tell the user
                status, error = "error", str(e)
            except ClipperError as e:
                status, error = "error", str(e)
            with db.connect(home) as conn:
                conn.execute("UPDATE faceit_matches SET status = ?, error = ? WHERE match_id = ?",
                             (status, error, m.match_id))
    finally:
        if own:
            client.close()
    return cached_matches(settings, home, limit)
