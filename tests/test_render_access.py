"""Who may start a CS2 render: this PC, Tailscale devices (opt-in), never plain LAN clients by default."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from clipper.server import render_allowed


def _req(client: str, headers: dict[str, str] | None = None) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": raw, "client": (client, 50000)})


# Behind `tailscale serve`, uvicorn rewrites the client to X-Forwarded-For (the device's tailnet IP).
TS_IP = "100.100.1.2"
TS = {"Tailscale-User-Login": "me@example.com", "X-Forwarded-For": TS_IP}


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLIPPER_ALLOW_REMOTE_RENDER", raising=False)
    monkeypatch.delenv("CLIPPER_ALLOW_TAILSCALE_RENDER", raising=False)


def test_default_only_this_pc() -> None:
    assert render_allowed(_req("127.0.0.1"))
    assert not render_allowed(_req(TS_IP, TS))  # via tailscale serve
    assert not render_allowed(_req("192.168.1.50"))  # LAN


def test_this_pc_via_its_lan_address(monkeypatch: pytest.MonkeyPatch) -> None:
    import clipper.server as server

    monkeypatch.setattr(server, "lan_hosts", lambda: ["192.168.1.20", "MYPC"])
    assert render_allowed(_req("192.168.1.20"))  # browser on the PC opened http://192.168.1.20:8765
    assert not render_allowed(_req("192.168.1.50"))  # another device on the LAN


def test_tailscale_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLIPPER_ALLOW_TAILSCALE_RENDER", "1")
    assert render_allowed(_req(TS_IP, TS))
    assert not render_allowed(_req("192.168.1.50"))
    assert not render_allowed(_req("192.168.1.50", TS))  # LAN client faking the headers
    assert not render_allowed(_req(TS_IP, {"X-Forwarded-For": TS_IP}))  # no Tailscale identity
    assert not render_allowed(_req("1.2.3.4", {"Tailscale-User-Login": "x"}))  # not a tailnet address


def test_lan_devices_cannot_change_settings(home) -> None:
    from fastapi.testclient import TestClient

    from clipper.server import app

    lan = TestClient(app, client=("192.168.1.50", 50000))
    assert lan.get("/api/demos").status_code == 200  # browsing still works
    assert lan.put("/api/settings", json={"faceit_api_key": "x"}).status_code == 403
    assert lan.get("/api/paths/check", params={"path": "/"}).status_code == 403
    assert not (home / ".env").exists()
    assert TestClient(app).put("/api/settings", json={"faceit_username": "player1"}).status_code == 200


def test_other_websites_cannot_write(home) -> None:
    from fastapi.testclient import TestClient

    from clipper.server import app

    pc = TestClient(app)
    assert pc.post("/api/demos/scan", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    body = {"faceit_username": "player1"}
    assert pc.put("/api/settings", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert pc.put("/api/settings", json=body, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_render_status_without_windows(home, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from clipper import render
    from clipper.server import app

    monkeypatch.setattr(render, "_on_windows", lambda: False)
    r = TestClient(app).get("/api/render/status")
    assert r.status_code == 200
    assert not r.json()["available"] and "Windows" in r.json()["error"]
