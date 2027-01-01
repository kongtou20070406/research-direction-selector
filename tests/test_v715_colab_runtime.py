"""Positive and negative tests for colab_runtime direct HTTPS data plane and colab_hub Layer 1-3 fixes."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from extras.ops.colab import cli as _colab_cli  # noqa: E402
from extras.ops.colab import jobs as _colab_jobs  # noqa: E402
from extras.ops.colab import plan as _colab_plan  # noqa: E402
from extras.ops.colab import runtime as colab_runtime  # noqa: E402
from extras.ops.colab import state as _colab_state  # noqa: E402


def _make_mock_runtime_server():
    """Spin up an in-process mock Jupyter Contents + Kernel REST server for deterministic HTTP testing."""
    store: dict[str, bytes] = {}
    dirs: set[str] = {"content"}
    state = {"put_calls": 0, "fail_first_put": False, "token": "tok-live-123", "kernel_alive": True}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def _check_auth(self) -> bool:
            if f"colab-runtime-proxy-token={state['token']}" not in self.path:
                self.send_response(401)
                self.end_headers()
                return False
            return True

        def do_GET(self):
            if not self._check_auth():
                return
            path_only = self.path.split("?", 1)[0]
            if path_only in ("/api/status",) or path_only.startswith("/api/kernels/"):
                if state["kernel_alive"]:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"id":"k1","execution_state":"idle"}')
                else:
                    self.send_response(404)
                    self.end_headers()
                return
            if path_only.startswith("/api/contents/"):
                rel = path_only[len("/api/contents/"):].strip("/")
                if rel in dirs:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"type": "directory", "name": rel.split("/")[-1]}).encode("utf-8"))
                    return
                if rel in store:
                    raw = store[rel]
                    body = {"type": "file", "name": rel.split("/")[-1], "size": len(raw)}
                    if "content=1" in self.path:
                        body["format"] = "base64"
                        body["content"] = base64.b64encode(raw).decode("ascii")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(body).encode("utf-8"))
                    return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self):
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            path_only = self.path.split("?", 1)[0]
            rel = path_only[len("/api/contents/"):].strip("/")
            if payload.get("type") == "directory":
                dirs.add(rel)
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"type":"directory"}')
                return
            state["put_calls"] += 1
            if state["fail_first_put"] and state["put_calls"] == 1:
                self.send_response(503)
                self.end_headers()
                return
            store[rel] = base64.b64decode(payload["content"])
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"type": "file", "path": rel}).encode("utf-8"))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, store, state


def _write_pool_dir(tmp_path: Path, url: str, *, token: str = "tok-live-123", expires_in_sec: int = 3600) -> Path:
    pdir = tmp_path / "pool_cfg"
    st_dir = pdir / "pool-state"
    st_dir.mkdir(parents=True)
    exp = (datetime.now(timezone.utc) + timedelta(seconds=expires_in_sec)).isoformat()
    (pdir / "pool.json").write_text(
        json.dumps({"sessions": {"sess_a": {"account": "acct_a", "hardware": "a100"}}}),
        encoding="utf-8",
    )
    (st_dir / "acct_a.json").write_text(
        json.dumps({
            "sess_a": {
                "name": "sess_a",
                "url": url,
                "token": token,
                "token_expires_at": exp,
                "kernel_id": "k1",
                "accelerator": "A100",
            }
        }),
        encoding="utf-8",
    )
    return pdir


def test_direct_runtime_ping_upload_dedup_retry_and_download(tmp_path):
    server, store, state = _make_mock_runtime_server()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        pdir = _write_pool_dir(tmp_path, base_url)

        # 1. Fast ping returns True when kernel alive, False on 404, None on expired token
        assert colab_runtime.ping_session("sess_a", pool_dir=pdir, proxy_url="") is True
        state["kernel_alive"] = False
        assert colab_runtime.ping_session("sess_a", pool_dir=pdir, proxy_url="") is False
        state["kernel_alive"] = True

        expired_dir = _write_pool_dir(tmp_path / "exp", base_url, expires_in_sec=30)
        assert colab_runtime.ping_session("sess_a", pool_dir=expired_dir, proxy_url="") is None

        # 2. Resilient upload retries transient 503 and populates remote SHA cache
        src = tmp_path / "bundle.tar.gz"
        payload = b"hello-direct-colab-runtime-payload" * 20
        src.write_bytes(payload)
        state["fail_first_put"] = True
        r1 = colab_runtime.upload_file(
            "sess_a", src, "/content/sess_a_bundle.tar.gz",
            cache_sha="deadbeef1234", pool_dir=pdir, proxy_url="", retries=3,
        )
        assert r1["ok"] is True and r1["cached"] is False
        assert r1["remote_path"] == "/content/_cache/bundle_deadbeef1234.tar.gz"
        assert state["put_calls"] == 2  # 1st 503 + 2nd success

        # 3. Second upload with same SHA is a 0-byte remote cache hit
        r2 = colab_runtime.upload_file(
            "sess_a", src, "/content/sess_a_bundle.tar.gz",
            cache_sha="deadbeef1234", pool_dir=pdir, proxy_url="", retries=3,
        )
        assert r2["ok"] is True and r2["cached"] is True and r2["bytes"] == 0
        assert state["put_calls"] == 2

        # 4. Direct download retrieves exact bytes atomically
        dst = tmp_path / "downloaded.tar.gz"
        d1 = colab_runtime.download_file(
            "sess_a", r1["remote_path"], dst, pool_dir=pdir, proxy_url="", retries=2,
        )
        assert d1["ok"] is True and dst.read_bytes() == payload

        # 5. Auth rejection (401) signals clean fallback instead of hard crash
        bad_dir = _write_pool_dir(tmp_path / "badtok", base_url, token="wrong-tok")
        u_bad = colab_runtime.upload_file(
            "sess_a", src, "/content/x.tar.gz", pool_dir=bad_dir, proxy_url="", retries=2,
        )
        assert u_bad["ok"] is False and u_bad["fallback"] is True
    finally:
        server.shutdown()


def test_lease_tier_no_downgrade_and_fail_closed_dead_probe(tmp_path, monkeypatch):
    # Positive + negative tier checks
    assert _colab_plan.lease_tier_admits("A100", ["L4", "T4"], pack_high_gpu=True) is True
    assert _colab_plan.lease_tier_admits("H100", ["A100"], pack_high_gpu=True) is True
    assert _colab_plan.lease_tier_admits("G4", ["H100", "A100"], pack_high_gpu=True) is False
    assert _colab_plan.lease_tier_admits("G4", ["H100", "G4", "A100"], pack_high_gpu=True) is True

    # Fail-closed when live GPU probe returns None + auto-retire dead idle lease
    hub_dir = tmp_path / "hub"
    recent_idle = time.time() - 10.0
    with _colab_state._db(hub_dir) as db:
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat, ephemeral) "
            "VALUES ('dead_a100', 'acct_a', 'A100', 7200, '2026-12-08 01:00:00', ?, ?, 0)",
            (recent_idle, recent_idle),
        )
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat, ephemeral) "
            "VALUES ('warm_g4', 'acct_a', 'G4', 7200, '2026-12-08 01:00:00', ?, ?, 0)",
            (recent_idle, recent_idle),
        )
        monkeypatch.setattr(_colab_state, "probe_remote_gpu", lambda s: None if s == "dead_a100" else {"gpu_util": 0.0, "mem_util": 0.0, "free_mib": 40000.0})
        monkeypatch.setattr(_colab_state, "probe_session_alive", lambda s, *_: False if s == "dead_a100" else True)
        fake_job = {"gpus": "H100,A100", "keep_session": -1, "exclusive": 0, "workload_json": json.dumps({"vram_gb": 8.0, "pack_high_gpu": True})}
        lease, _ = _colab_state._find_lease(db, fake_job, {"acct_a": {"primary": True}})
        # Must reject dead_a100 (probe=None fail-closed) AND must reject warm_g4 (no downgrade from H100,A100 -> G4)!
        assert lease is None
        row = db.execute("SELECT idle_since FROM leases WHERE session='dead_a100'").fetchone()
        assert row["idle_since"] == _colab_state.RETIRING_LEASE


def test_probe_remote_gpu_prints_check_output(monkeypatch):
    seen: list[str] = []

    def fake_pool(cmd: str):
        seen.append(cmd)
        return subprocess.CompletedProcess(["bash"], 0, "12, 8, 38500\n", "")

    monkeypatch.setattr(_colab_state, "_pool_command", fake_pool)
    metrics = _colab_state.probe_remote_gpu("sess_x")
    assert metrics == {"gpu_util": 12.0, "mem_util": 8.0, "free_mib": 38500.0}
    assert seen and "check_output" in seen[0] and "print(" in seen[0]


def test_high_vram_local_gpu_admits_desktop_overhead_and_blocks_busy():
    # 32 GiB GPU with 4.7 GiB OS/browser desktop VRAM and 27.9 GiB free must be admitted
    ok, note = _colab_plan.evaluate_local_admission(
        [],
        {"vram_gb": 8.0},
        {"gpu_util": 5.0, "mem_util": 15.0, "mem_used_mib": 4812.0, "free_mib": 27795.0, "mem_total_mib": 32607.0, "temp_c": 46.0},
    )
    assert ok is True, note

    # External training process (high VRAM > 25% cap OR high util) must still be blocked
    busy_mem, _ = _colab_plan.evaluate_local_admission(
        [],
        {"vram_gb": 8.0},
        {"gpu_util": 5.0, "mem_util": 35.0, "mem_used_mib": 11500.0, "free_mib": 21000.0, "mem_total_mib": 32607.0, "temp_c": 52.0},
    )
    assert busy_mem is False
    busy_util, _ = _colab_plan.evaluate_local_admission(
        [],
        {"vram_gb": 8.0},
        {"gpu_util": 45.0, "mem_util": 15.0, "mem_used_mib": 4812.0, "free_mib": 27795.0, "mem_total_mib": 32607.0, "temp_c": 52.0},
    )
    assert busy_util is False


def test_prelaunch_rc74_requeues_without_cascade_kill_and_after_any(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "train.py").write_text("print('ok')\n", encoding="utf-8")

    assert _colab_cli.main([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "out1"),
        "--name", "parent_job", "--gpus", "A100", "--no-smoke", "--no-dispatch", "--no-daemon",
    ]) == 0
    with _colab_state._db(hub_dir) as db:
        parent_id = db.execute("SELECT id FROM jobs WHERE name='parent_job'").fetchone()["id"]

    assert _colab_cli.main([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "out2"),
        "--name", "strict_child", "--gpus", "A100", "--after", parent_id,
        "--no-smoke", "--no-dispatch", "--no-daemon",
    ]) == 0
    assert _colab_cli.main([
        "submit", "--hub-dir", str(hub_dir), "--repo-root", str(repo),
        "--script", "train.py", "--out-dir", str(tmp_path / "out3"),
        "--name", "loose_child", "--gpus", "A100", "--after-any", parent_id,
        "--no-smoke", "--no-dispatch", "--no-daemon",
    ]) == 0

    # Simulate parent_job running with runner_pid=4242 and failing pre-launch upload with rc=74
    stopped: list[str] = []
    monkeypatch.setattr(_colab_state, "_stop_session", lambda s: stopped.append(s) or True)
    monkeypatch.setattr(_colab_jobs, "_stop_session", lambda s: stopped.append(s) or True)
    with _colab_state._db(hub_dir) as db:
        db.execute(
            "UPDATE jobs SET status='running', session='sess_bad', account='acct_a', allocated_gpu='A100', "
            "attempts=1, runner_pid=4242 WHERE id=?",
            (parent_id,),
        )
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat) "
            "VALUES ('sess_bad', 'acct_a', 'A100', 7200, '2026-12-08 01:00:00', 100.0)"
        )
        job_row = db.execute("SELECT * FROM jobs WHERE id=?", (parent_id,)).fetchone()

    rc = _colab_jobs._finalize_remote_watcher(hub_dir, None, job_row, 4242, 74, "upload timeout", leased=True)
    assert rc == 74
    with _colab_state._db(hub_dir) as db:
        p = db.execute("SELECT status, session, runner_pid, last_note FROM jobs WHERE id=?", (parent_id,)).fetchone()
        assert p["status"] == "queued" and p["session"] is None and p["runner_pid"] is None
        assert "auto-requeued" in p["last_note"]
        lease = db.execute("SELECT idle_since FROM leases WHERE session='sess_bad'").fetchone()
        assert lease["idle_since"] == _colab_state.RETIRING_LEASE
        # Strict child MUST remain queued (waiting), NOT cascade-killed!
        strict = db.execute("SELECT * FROM jobs WHERE name='strict_child'").fetchone()
        assert _colab_jobs._dependency_state(db, strict)[0] == "wait"

        # If parent permanently fails, strict_child blocks while --after-any loose_child becomes ready!
        db.execute("UPDATE jobs SET status='failed' WHERE id=?", (parent_id,))
        loose = db.execute("SELECT * FROM jobs WHERE name='loose_child'").fetchone()
        assert _colab_jobs._dependency_state(db, strict)[0] == "blocked"
        assert _colab_jobs._dependency_state(db, loose)[0] == "ready"


def test_proxy_preflight_and_transport_timeout_separation(tmp_path, monkeypatch):
    hub_dir = tmp_path / "hub"
    calls: list[str] = []
    monkeypatch.setattr(_colab_state, "_pool_command", lambda cmd: calls.append(cmd) or (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 60)))

    # 1. Unhealthy proxy skips alloc completely and writes ZERO gpu_cooldowns
    monkeypatch.setattr(_colab_state.colab_runtime, "check_colab_proxy_health", lambda **_: {"ok": False, "error": "URLError: proxy down"})
    with _colab_state._db(hub_dir) as db:
        acct, gpu, note = _colab_state._allocate({"gpus": "H100,A100", "high_mem": 0}, ["acct_a", "acct_b"], "s1", db=db)
        assert acct is None and "proxy unhealthy" in note
        assert calls == []
        assert db.execute("SELECT count(*) FROM gpu_cooldowns").fetchone()[0] == 0

    # 2. Healthy proxy + 2 consecutive TimeoutExpired aborts early with short transport cooldown (<=300s, not 1800s)
    monkeypatch.setattr(_colab_state.colab_runtime, "check_colab_proxy_health", lambda **_: {"ok": True, "latency_ms": 120.0})
    now = 10000.0
    with _colab_state._db(hub_dir) as db:
        acct, gpu, note = _colab_state._allocate({"gpus": "H100,A100", "high_mem": 0}, ["acct_a", "acct_b"], "s1", db=db, now_ts=now)
        assert acct is None and "transport/proxy stalled" in note
        assert len(calls) == 2  # Stopped after 2 timeouts instead of burning all 4 tier x account combinations
        rows = db.execute("SELECT cooldown_until, last_error FROM gpu_cooldowns").fetchall()
        assert len(rows) == 2
        for r in rows:
            assert r["last_error"] == "transport-timeout"
            assert (r["cooldown_until"] - now) <= 120.0


def test_extract_error_from_log_strips_colab_update_and_pool_banners(tmp_path):
    log = tmp_path / "job.log"
    log.write_text(
        "[colab] A new version of Colab CLI is available: 0.8.1 (current: 0.8.0)\n"
        "[colab] Run 'colab update' to update.\n"
        "[colab] To silence this check, set \"enable_update_check\": false in ~/.config/colab-cli/settings.json\n"
        "[pool] Switched Colab account acct_primary -> acct_backup\n"
        "RuntimeError: real upload socket reset\n"
        "[colab] To silence this check, set \"enable_update_check\": false in ~/.config/colab-cli/settings.json\n",
        encoding="utf-8",
    )
    note = _colab_plan._extract_error_from_log(log, 124)
    assert "real upload socket reset" in note
    assert "enable_update_check" not in note
