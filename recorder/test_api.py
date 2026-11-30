"""Smoke test for clip_service + api using FakeRecorder. Never launches CS2.

    .venv\\Scripts\\python.exe test_api.py
"""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from api import create_app
from clip_service import ClipService, FakeRecorder, jobs_from_kills
from recorder import RecorderConfig

cfg = RecorderConfig.load(Path(__file__).with_name("config.json"))
tmp = Path(tempfile.mkdtemp(prefix="clipper_test_"))
demo = tmp / "fake.dem"
demo.write_bytes(b"PBDEMS2\0")

# --- kills -> jobs grouping -------------------------------------------------
jobs = jobs_from_kills(str(demo), "76561198127132674", [1000, 1200, 1500, 9000],
                       pad_before_s=3, pad_after_s=2, merge_gap_s=5)
assert len(jobs) == 2, jobs
assert (jobs[0].start_tick, jobs[0].end_tick) == (1000, 1500)
assert (jobs[0].rec_start, jobs[0].rec_end) == (1000 - 192, 1500 + 128)
assert (jobs[1].start_tick, jobs[1].end_tick) == (9000, 9000)
print("jobs_from_kills OK:", [(j.rec_start, j.rec_end) for j in jobs])

# --- API with fake backend ----------------------------------------------------
service = ClipService(FakeRecorder(tmp / "out", ffmpeg_exe=cfg.ffmpeg_exe, seconds_per_clip=1.0))
client = TestClient(create_app(service, None))

r = client.post("/api/clips/from-kills", json={
    "demo_path": str(demo), "steamid": "76561198127132674",
    "kill_ticks": [1000, 1200, 9000]})
assert r.status_code == 200, r.text
batch = r.json()
ids = [c["clip_id"] for c in batch["clips"]]
print("queued:", ids)

# bad inputs are rejected before queueing
assert client.post("/api/clips/from-kills", json={
    "demo_path": "C:\\nope.dem", "steamid": "1", "kill_ticks": [1]}).status_code == 400
assert client.post("/api/clips", json={"jobs": [{
    "demo_path": str(demo), "start_tick": 10, "end_tick": 5}]}).status_code == 400

# cancel the second (still queued) clip
assert client.delete(f"/api/clips/{ids[1]}").json()["status"] == "cancelled"

# SSE progress stream for the first clip
events = []
with client.stream("GET", f"/api/clips/{ids[0]}/events") as resp:
    for line in resp.iter_lines():
        if line.startswith("data: "):
            ev = json.loads(line[6:])
            events.append((ev["status"], ev["phase"], ev["percent"]))
            if ev["status"] in ("done", "error", "cancelled"):
                break
print("SSE events:", len(events), "first:", events[0], "last:", events[-1])
assert events[-1][0] == "done", events[-1]
assert any(p == "recording" for _, p, _ in events)

r = client.get(f"/api/clips/{ids[0]}/file")
assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
out = tmp / "downloaded.mp4"
out.write_bytes(r.content)
probe = subprocess.run([cfg.ffprobe_exe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(out)], capture_output=True, text=True)
print("downloaded mp4 duration:", probe.stdout.strip(), "bytes:", len(r.content))
assert float(probe.stdout) > 0

assert client.get(f"/api/clips/{ids[1]}/file").status_code == 409
assert len(client.get(f"/api/clips?batch_id={batch['batch_id']}").json()) == 2
print("ALL OK")
sys.exit(0)
