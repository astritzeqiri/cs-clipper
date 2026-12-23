import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clipper import analyze, demos
from clipper.config import Settings, save_settings
from clipper.parse import build_match

from . import fakematch as fm
from .conftest import FAKE_DEM
from .test_clips import _make_video


@pytest.fixture
def client(home: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    settings.my_steam_id = fm.A[0]
    save_settings(settings)
    monkeypatch.setattr(demos, "read_header", lambda p: {"map_name": "de_mirage"})
    monkeypatch.setattr(analyze, "parse_demo", lambda path, tickrate=64, progress=None: build_match(fm.build()))
    (Path(settings.demos_dir) / "m.dem").write_bytes(FAKE_DEM)
    from clipper.server import app

    return TestClient(app)


def _wait(client: TestClient, job_id: str) -> dict:
    for _ in range(300):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _analyzed(client: TestClient) -> int:
    [demo] = client.post("/api/demos/scan").json()
    [job] = client.post("/api/demos/analyze", json={"demo_ids": [demo["id"]]}).json()
    assert _wait(client, job["id"])["status"] == "done"
    return demo["id"]


def test_settings_validation(client: TestClient, settings: Settings, tmp_path: Path) -> None:
    s = client.get("/api/settings").json()
    assert s["path_errors"] == {"demos_dir": None, "recordings_dir": None, "output_dir": None}
    assert s["has_api_key"] is False and "faceit_api_key" not in s

    bad = client.put("/api/settings", json={"demos_dir": str(tmp_path / "nope")})
    assert bad.status_code == 422 and bad.json()["detail"]["path_errors"]["demos_dir"] == "Folder does not exist."

    ok = client.put("/api/settings", json={"pad_before": 4, "weights": {"ace": 20}, "faceit_api_key": "k"}).json()
    assert ok["pad_before"] == 4 and ok["weights"]["ace"] == 20 and ok["has_api_key"]
    assert client.get("/api/paths/check", params={"path": "relative"}).json()["ok"] is False


def test_demos_players_highlights(client: TestClient) -> None:
    demo_id = _analyzed(client)
    demo = client.get(f"/api/demos/{demo_id}").json()
    assert demo["analyzed"] and demo["score"] == {"A": 2, "B": 1} and demo["top_fraggers"][0]["name"] == "A1"

    roster = client.get(f"/api/demos/{demo_id}/players").json()
    a, b = roster["teams"]
    assert (a["name"], a["score"], b["score"]) == ("team_A1", 2, 1)
    me = next(p for p in a["players"] if p["is_me"])
    assert me["name"] == "A1" and me["highlight_count"] == 2 and me["kd"] == 8.0

    only_b2 = client.get(f"/api/matches/{demo_id}/highlights", params={"players": fm.B[1]}).json()
    assert {h["name"] for h in only_b2} == {"B2"} and only_b2[0]["duration_s"] > 0
    both = client.get(f"/api/matches/{demo_id}/highlights", params={"players": f"{fm.A[0]},{fm.B[1]}"}).json()
    assert {h["name"] for h in both} == {"A1", "B2"}
    assert [h["score"] for h in both] == sorted((h["score"] for h in both), reverse=True)


def test_players_before_analysis_is_409(client: TestClient) -> None:
    [demo] = client.post("/api/demos/scan").json()
    assert client.get(f"/api/demos/{demo['id']}/players").status_code == 409
    assert client.get("/api/demos/999").status_code == 404


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_cut_list_serve_delete(client: TestClient, settings: Settings) -> None:
    demo_id = _analyzed(client)
    rec = _make_video(Path(settings.recordings_dir) / "rec.mp4", 60)
    assert client.get("/api/recordings").json()[0]["filename"] == "rec.mp4"
    ids = [h["id"] for h in client.get(f"/api/matches/{demo_id}/highlights").json()[:2]]

    missing = client.post("/api/clips/cut", json={"demo_id": demo_id, "highlight_ids": ids, "recording": str(rec)})
    assert missing.status_code == 400 and "offset" in missing.json()["detail"]

    job = client.post("/api/clips/cut", json={"demo_id": demo_id, "highlight_ids": ids, "recording": str(rec),
                                              "offset": 0}).json()
    done = _wait(client, job["id"])
    assert done["status"] == "done", done["error"]
    clips = client.get("/api/clips").json()
    assert len(clips) == 2
    video = client.get(clips[0]["url"], headers={"Range": "bytes=0-9"})
    assert video.status_code == 206 and len(video.content) == 10
    assert client.get(clips[0]["url"], params={"download": True}).headers["content-disposition"].startswith("attachment")
    assert client.delete(f"/api/clips/{clips[0]['id']}").status_code == 204
    assert len(client.get("/api/clips").json()) == 1


def test_rejects_recording_outside_folders(client: TestClient, tmp_path: Path) -> None:
    demo_id = _analyzed(client)
    outside = tmp_path / "x.mp4"
    outside.write_bytes(b"")
    r = client.post("/api/clips/cut", json={"demo_id": demo_id, "highlight_ids": [1], "recording": str(outside),
                                            "offset": 0})
    assert r.status_code == 400 and "outside" in r.json()["detail"]


def test_rejects_foreign_host(client: TestClient) -> None:
    assert client.get("/api/settings", headers={"Host": "attacker.example"}).status_code == 400
