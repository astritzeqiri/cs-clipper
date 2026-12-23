"""End-to-end test of pull mode: backend (RECORDER_MODE=remote) + worker.py --fake.
Never launches CS2.

    .venv\\Scripts\\python.exe test_worker.py
"""
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from clip_service import ClipService
from recorder import ClipJob, RecorderConfig

HERE = Path(__file__).resolve().parent
VENV_PY = sys.executable
# The worker must run on plain Python (stdlib only) - use the base interpreter.
SYS_PY = str(Path(sys.base_prefix) / "python.exe") if os.name == "nt" else sys.executable
PORT = 8766
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = secrets.token_urlsafe(32)
cfg = RecorderConfig.load(HERE / "config.json")

# ---------------------------------------------------------------- unit: leases
svc = ClipService(None, lease_s=0.3, max_attempts=2)
demo_dummy = "C:\\x.dem"
[cid] = svc.submit([ClipJob(demo_path=demo_dummy, start_tick=1, end_tick=2)])
assert svc.claim("w1")[0]["attempts"] == 1
time.sleep(0.4)
assert svc.get(cid)["status"] == "queued", "expired lease must requeue"
assert svc.claim("w2")[0]["worker_id"] == "w2"
try:
    svc.progress(cid, "w1", "x", 1)
    raise AssertionError("old worker must lose the lease")
except Exception as e:
    assert type(e).__name__ == "LeaseLost"
svc.fail(cid, "w2", "boom", retryable=True)          # attempt 2 of 2 -> final
assert svc.get(cid)["status"] == "error", svc.get(cid)
print("lease/retry unit OK")

# ---------------------------------------------------------------- e2e
tmp = Path(tempfile.mkdtemp(prefix="clipper_pull_"))
demo = tmp / "match.dem"
demo.write_bytes(b"PBDEMS2\0" + os.urandom(3_000_000))   # 3 MB fake demo
rcfg = tmp / "config.json"                                # same config, but keep output in the temp folder
rcfg.write_text(json.dumps({**json.loads((HERE / "config.json").read_text(encoding="utf-8-sig")),
                            "output_dir": str(tmp / "out")}))
wcfg = tmp / "worker.json"
wcfg.write_text(json.dumps({
    "backend_url": BASE, "worker_id": "test-worker",
    "recorder_config": str(rcfg),
    "cache_dir": str(tmp / "cache"), "poll_interval_s": 1, "heartbeat_s": 1,
}))

env = {**os.environ, "RECORDER_MODE": "remote", "RECORDER_WORKER_TOKEN": TOKEN,
       "RECORDER_STORAGE": str(tmp / "storage"), "RECORDER_LEASE_S": "10"}
server = subprocess.Popen([VENV_PY, "-m", "uvicorn", "api:app", "--host", "127.0.0.1",
                           "--port", str(PORT), "--log-level", "warning"], cwd=HERE, env=env)


def call(method, path, body=None, token=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw and r.headers.get_content_type()
                              == "application/json" else raw)
    except urllib.error.HTTPError as e:
        return e.code, e.read()


try:
    for _ in range(60):
        try:
            if call("GET", "/api/clips")[0] == 200:
                break
        except OSError:
            time.sleep(0.5)
    else:
        raise RuntimeError("server did not start")

    # auth
    assert call("POST", "/api/worker/claim", {"worker_id": "x"})[0] == 401
    assert call("POST", "/api/worker/claim", {"worker_id": "x"}, token="wrong")[0] == 401
    print("worker auth OK")

    st, batch = call("POST", "/api/clips/from-kills", {
        "demo_path": str(demo), "steamid": "76561198000000001",
        "kill_ticks": [1000, 1100, 5000]})
    assert st == 200, batch
    ids = [c["clip_id"] for c in batch["clips"]]
    print("queued", ids)

    wenv = {**os.environ, "RECORDER_WORKER_TOKEN": TOKEN}
    for i in range(2):
        r = subprocess.run([SYS_PY, "-s", str(HERE / "worker.py"), "--config", str(wcfg),
                            "--once", "--fake"], cwd=HERE, env=wenv,
                           capture_output=True, text=True, timeout=120)
        print(f"--- worker run {i + 1} (exit {r.returncode}) ---")
        print(r.stdout.strip() or r.stderr.strip())
        assert r.returncode == 0, r.stderr

    for cid in ids:
        st, s = call("GET", f"/api/clips/{cid}")
        assert s["status"] == "done", s
        assert s["worker_id"] == "test-worker"
        st, mp4 = call("GET", f"/api/clips/{cid}/file")
        assert st == 200 and mp4[4:8] == b"ftyp", (st, mp4[:20])
        out = tmp / f"{cid}.mp4"
        out.write_bytes(mp4)
        dur = subprocess.run([cfg.ffprobe_exe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(out)],
                             capture_output=True, text=True).stdout.strip()
        print(f"clip {cid}: done, {len(mp4)} bytes, {dur}s")
        assert float(dur) > 0

    cached = list((tmp / "cache").glob("*.dem"))
    assert len(cached) == 1, cached        # second job reused the cached demo
    print("demo cache OK:", cached[0].name)

    # third run: queue empty -> worker exits cleanly with "no jobs"
    r = subprocess.run([SYS_PY, "-s", str(HERE / "worker.py"), "--config", str(wcfg),
                        "--once", "--fake"], cwd=HERE, env=wenv,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "no jobs" in r.stdout, r.stdout + r.stderr

    # fail -> requeue via HTTP
    st, b2 = call("POST", "/api/clips/from-kills", {
        "demo_path": str(demo), "steamid": "76561198000000001", "kill_ticks": [9000]})
    st, claim = call("POST", "/api/worker/claim", {"worker_id": "manual"}, token=TOKEN)
    cid = claim["clip"]["clip_id"]
    st, s = call("POST", f"/api/worker/jobs/{cid}/fail",
                 {"worker_id": "manual", "error": "test", "retryable": True}, token=TOKEN)
    assert st == 200 and s["status"] == "queued" and s["attempts"] == 1, s
    st, _ = call("POST", f"/api/worker/jobs/{cid}/progress",
                 {"worker_id": "manual", "phase": "x", "percent": 1}, token=TOKEN)
    assert st == 409, "stale worker must get 409"
    st, _ = call("PUT", f"/api/worker/jobs/{cid}/file?worker_id=manual", token=TOKEN)
    assert st == 409
    print("fail/requeue + stale-worker 409 OK")
    print("ALL OK")
finally:
    server.terminate()
    server.wait(10)
