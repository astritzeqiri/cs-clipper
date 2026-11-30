"""Uploading a demo for a FACEIT match: linking by match id, formats, conflicts, bad files."""

from __future__ import annotations

from pathlib import Path

import zstandard
from fastapi.testclient import TestClient

from clipper import api as faceit
from clipper.config import Settings

from .conftest import FAKE_DEM
from .test_server import _wait, client  # noqa: F401  (client is a fixture; it mocks the demo parser)

MID = "1-6916b5c3-2a4f-48fd-9c5c-c328d45eba20"


def _upload(client: TestClient, data: bytes, **params):  # noqa: F811
    return client.post("/api/faceit/demos/upload", params=params, content=data,
                       headers={"Content-Type": "application/octet-stream"})


def test_parse_match_id() -> None:
    assert faceit.parse_match_id(MID) == MID
    assert faceit.parse_match_id(f"https://www.faceit.com/en/cs2/room/{MID.upper()}/scoreboard") == MID
    assert faceit.parse_match_id(f"{MID}-1-1.dem.zst") == MID
    assert faceit.parse_match_id("match.dem") is None


def test_upload_links_demo_to_match(client: TestClient, settings: Settings) -> None:  # noqa: F811
    r = _upload(client, FAKE_DEM, match=f"https://www.faceit.com/en/cs2/room/{MID}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["match_id"] == MID
    assert body["demo"]["filename"] == f"{MID}-1-1.dem"
    assert body["demo"]["faceit_match_id"] == MID
    assert (Path(settings.demos_dir) / f"{MID}-1-1.dem").read_bytes() == FAKE_DEM
    assert not list(Path(settings.demos_dir).glob(".upload-*"))
    job = _wait(client, body["job"]["id"])  # analysis starts by itself
    assert job["status"] == "done", job
    assert client.get(f"/api/demos/{body['demo']['id']}").json()["analyzed"] is True

    matches = client.get("/api/faceit/matches").json()
    assert [m["match_id"] for m in matches] == [MID]
    assert matches[0]["status"] == "downloaded"
    assert matches[0]["local_demo"].endswith(f"{MID}-1-1.dem")


def test_upload_zst_uses_filename_for_match(client: TestClient, settings: Settings) -> None:  # noqa: F811
    packed = zstandard.ZstdCompressor().compress(FAKE_DEM)
    r = _upload(client, packed, filename=f"{MID}-1-1.dem.zst")
    assert r.status_code == 200, r.text
    assert (Path(settings.demos_dir) / f"{MID}-1-1.dem").read_bytes() == FAKE_DEM
    assert not list(Path(settings.demos_dir).glob("*.zst"))
    _wait(client, r.json()["job"]["id"])


def test_upload_conflict_and_replace(client: TestClient, settings: Settings) -> None:  # noqa: F811
    r = _upload(client, FAKE_DEM, match=MID)
    assert r.status_code == 200
    _wait(client, r.json()["job"]["id"])
    assert _upload(client, FAKE_DEM, match=MID).status_code == 409
    newer = FAKE_DEM + b"\x01" * 10
    r = _upload(client, newer, match=MID, replace=True)
    assert r.status_code == 200, r.text
    _wait(client, r.json()["job"]["id"])
    assert (Path(settings.demos_dir) / f"{MID}-1-1.dem").read_bytes() == newer


def test_upload_rejects_unknown_match_and_non_demo(client: TestClient, settings: Settings) -> None:  # noqa: F811
    assert _upload(client, FAKE_DEM, filename="mydemo.dem").status_code == 400
    assert _upload(client, b"not a demo at all", match=MID).status_code == 400
    assert sorted(p.name for p in Path(settings.demos_dir).iterdir()) == ["m.dem"]  # the fixture's demo only
