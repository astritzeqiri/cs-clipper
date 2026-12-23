"""FACEIT client and sync against a fake FACEIT server (httpx.MockTransport)."""

from pathlib import Path

import httpx
import pytest
import zstandard

from clipper import api as faceit
from clipper.config import Settings
from clipper.errors import DemoExpiredError, FaceitError

from .conftest import FAKE_DEM

PID = "player-uuid"
M1, M2, M3 = (f"1-0000000{i}-aaaa-bbbb-cccc-dddddddddddd" for i in (1, 2, 3))


def history_item(mid: str, winner: str) -> dict:
    return {
        "match_id": mid, "started_at": 1_790_000_000, "finished_at": 1_790_002_000,
        "teams": {"faction1": {"players": [{"player_id": PID}]}, "faction2": {"players": [{"player_id": "x"}]}},
        "results": {"winner": winner, "score": {"faction1": 13, "faction2": 9}},
    }


class FakeFaceit:
    """Routes requests like the FACEIT APIs; records calls for assertions."""

    def __init__(self, *, rate_limit_once: bool = False, bad_key: bool = False) -> None:
        self.calls: list[str] = []
        self.rate_limited = not rate_limit_once
        self.bad_key = bad_key

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append(f"{req.method} {path}")
        if self.bad_key and "data/v4" in path:
            return httpx.Response(401, json={"errors": []})
        if not self.rate_limited:
            self.rate_limited = True
            return httpx.Response(429, headers={"Retry-After": "1"})
        if path == "/data/v4/players":
            assert req.headers["Authorization"] == "Bearer key"
            assert req.url.params["nickname"] == "player1" and req.url.params["game"] == "cs2"
            return httpx.Response(200, json={"player_id": PID, "nickname": "player1", "steam_id_64": "765"})
        if path == f"/data/v4/players/{PID}/history":
            return httpx.Response(200, json={"items": [history_item(M1, "faction1"), history_item(M2, "faction2"),
                                                       history_item(M3, "faction1")]})
        if path.startswith("/data/v4/matches/"):
            mid = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={
                "match_id": mid, "voting": {"map": {"pick": ["de_inferno"]}},
                "demo_url": [f"https://demos.faceit.com/cs2/{mid}-1-1.dem.zst"],
                "faceit_url": f"https://www.faceit.com/{{lang}}/cs2/room/{mid}",
            })
        if path == "/download/v2/demos/download":
            assert req.headers["Authorization"] == "Bearer dl-token"
            resource = httpx.Request("GET", "x", content=req.content).read()
            if M2.encode() in resource:
                return httpx.Response(404)
            return httpx.Response(200, json={"payload": {"download_url": "https://cdn.example/signed?sig=1"}})
        if path == "/signed":
            return httpx.Response(200, content=zstandard.ZstdCompressor().compress(FAKE_DEM))
        return httpx.Response(404)


def client(fake: FakeFaceit, token: str = "dl-token") -> faceit.FaceitClient:
    return faceit.FaceitClient("key", token, transport=httpx.MockTransport(fake), sleep=lambda s: None)


@pytest.fixture
def cfg(home: Path, settings: Settings) -> Settings:
    settings.faceit_username = "player1"
    settings.faceit_api_key = "key"
    return settings


def test_fetch_matches_summarizes_and_caches(cfg: Settings) -> None:
    fake = FakeFaceit(rate_limit_once=True)
    matches = faceit.fetch_matches(cfg, 3, client=client(fake))
    assert fake.calls[0] == fake.calls[1] == "GET /data/v4/players"  # 429 then retry
    assert {m.match_id for m in matches} == {M1, M2, M3}
    m1 = next(m for m in matches if m.match_id == M1)
    assert (m1.map, m1.score, m1.result) == ("de_inferno", "13 - 9", "win")
    assert next(m for m in matches if m.match_id == M2).result == "loss"
    assert m1.faceit_url == f"https://www.faceit.com/en/cs2/room/{M1}"

    # second sync: details are cached, only lookup + history are requested
    fake2 = FakeFaceit()
    faceit.fetch_matches(cfg, 3, client=client(fake2))
    assert not any("/matches/" in c for c in fake2.calls)


def test_bad_key_message(cfg: Settings) -> None:
    with pytest.raises(FaceitError, match="rejected the API key"):
        faceit.fetch_matches(cfg, 3, client=client(FakeFaceit(bad_key=True)))


def test_missing_key_and_nickname(cfg: Settings) -> None:
    with pytest.raises(FaceitError, match="No FACEIT API key"):
        faceit.FaceitClient("")
    cfg.faceit_username = ""
    with pytest.raises(Exception, match="nickname"):
        faceit.fetch_matches(cfg, 3, client=client(FakeFaceit()))


def test_download_new_handles_expired_and_skips_local(cfg: Settings) -> None:
    root = Path(cfg.demos_dir)
    (root / f"{M3}-1-1.dem").write_bytes(FAKE_DEM)  # already downloaded by hand
    fake = FakeFaceit()
    result = {m.match_id: m for m in faceit.download_new(cfg, 3, client=client(fake))}

    assert result[M1].status == "downloaded" and (root / f"{M1}-1-1.dem").read_bytes() == FAKE_DEM
    assert result[M2].status == "expired" and "no longer available" in result[M2].error
    assert result[M3].status == "downloaded" and result[M3].local_demo.endswith(f"{M3}-1-1.dem")
    downloads = [c for c in fake.calls if c.startswith("POST")]
    assert len(downloads) == 2  # M3 was skipped


def test_download_without_token_explains_manual_route(cfg: Settings) -> None:
    with pytest.raises(FaceitError, match="Watch demo"):
        faceit.download_new(cfg, 3, client=client(FakeFaceit(), token=""))


def test_signed_url_expired() -> None:
    with pytest.raises(DemoExpiredError):
        client(FakeFaceit()).signed_demo_url(f"https://demos.faceit.com/cs2/{M2}-1-1.dem.zst")
