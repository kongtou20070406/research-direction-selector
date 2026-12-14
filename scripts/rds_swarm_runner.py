"""Detached worker supervisor entrypoint for RDS Swarm (`rds_swarm_runner.py`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
_OPS_DIR = _REPO_ROOT / "extras" / "ops"
for _p in (str(_HERE), str(_OPS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pi_flow  # noqa: E402
import rds_swarm_runtime as rt  # noqa: E402
import rds_swarm_store as store  # noqa: E402


def run_worker_once(
    db_path: Path,
    swarm_id: str,
    worker_name: str,
    launch_id: str,
    *,
    write_enabled: bool = False,
    runner=None,
    verifier_fn=None,
) -> int:
    """Claim one waiting worker, run isolated pi worker + optional verifier, and commit structured result."""
    conn = store.connect(db_path)
    try:
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        swarm = store.get_swarm(conn, swarm_id)
        worker = store.get_worker(conn, swarm_id, worker_name)
        if not swarm or not worker:
            conn.execute("ROLLBACK")
            return 1
        if worker["state"] != "waiting" or (launch_id and worker.get("launch_id") != launch_id):
            conn.execute("ROLLBACK")
            return 0
        tombstones = store.list_tombstones(conn, swarm_id, active_only=True)
        tomb_ids = [int(t["id"]) for t in tombstones]
        parent_names = json.loads(worker.get("parent_workers") or "[]")
        parent_rows = [p for nm in parent_names if (p := store.get_worker(conn, swarm_id, nm)) is not None]
        pending_mentions = json.loads(worker.get("pending_mentions") or "[]")
        conn.execute(
            "UPDATE workers SET state = 'working', pid = ?, started_at = ?, tombstone_ids = ?, "
            "pending_mentions = '[]', updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
            (os.getpid(), now, json.dumps(tomb_ids), now, swarm_id, worker_name),
        )
        conn.execute("COMMIT")

        workdir = Path(worker["workdir"])
        patch_dir = workdir / ".rds-swarm" / "parents"
        patch_paths = [str(p) for p in sorted(patch_dir.glob("*.patch"))] if patch_dir.is_dir() else []
        prompt = rt.build_worker_prompt(
            swarm=swarm,
            worker=worker,
            parent_rows=parent_rows,
            tombstones=tombstones,
            pending_mentions=pending_mentions,
            patch_paths=patch_paths,
        )

        def _on_spawn(child_pid: int) -> None:
            try:
                c2 = store.connect(db_path)
                try:
                    c2.execute("BEGIN IMMEDIATE")
                    c2.execute(
                        "UPDATE workers SET child_pid = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ? AND launch_id = ?",
                        (int(child_pid), time.time(), swarm_id, worker_name, launch_id),
                    )
                    c2.execute("COMMIT")
                finally:
                    c2.close()
            except Exception:
                pass

        eff_write = bool(write_enabled or int(worker.get("write_enabled") or 0))
        tools = rt.WRITE_TOOLS if eff_write else rt.READONLY_TOOLS
        timeout_sec = int(worker.get("timeout_sec") or swarm["timeout_sec"])
        res = pi_flow.run_pi_worker(
            prompt,
            cwd=workdir,
            role=worker_name,
            model=worker["model"],
            tools=tools,
            timeout=timeout_sec,
            runner=runner,
            on_spawn=_on_spawn,
        )

        parsed = rt.parse_worker_protocol(res.get("text") or "", res.get("json"))
        verify_cmd = (worker.get("verify_cmd") or swarm.get("verify_cmd") or "").strip()
        ver: dict[str, Any] = {"status": "skipped", "returncode": None, "metrics": {}}
        if res.get("ok") and verify_cmd:
            vfn = verifier_fn or rt.run_verifier
            ver = vfn(verify_cmd, workdir, timeout_sec=min(timeout_sec, 180))

        end_ts = time.time()
        conn.execute("BEGIN IMMEDIATE")
        cur = store.get_worker(conn, swarm_id, worker_name)
        if not cur or cur["state"] in ("pruned", "killed"):
            conn.execute("ROLLBACK")
            return 0
        cancelled = bool(int(cur.get("cancel_requested") or 0))
        final_state = "killed" if cancelled else ("done" if res.get("ok") else "failed")
        err_msg = None
        if final_state == "killed":
            err_msg = "CANCELLED"
        elif final_state == "failed":
            err_msg = str(res.get("error") or res.get("stderr") or f"rc={res.get('returncode')}")[:240]
        total_elapsed = round(float(cur.get("elapsed_sec") or 0.0) + float(res.get("elapsed_sec") or max(0.0, end_ts - now)), 3)
        merged_metrics = dict(parsed["metrics"])
        if isinstance(ver.get("metrics"), dict):
            merged_metrics.update(ver["metrics"])
        conn.execute(
            "UPDATE workers SET state = ?, pid = NULL, child_pid = NULL, gist = ?, artifact_paths = ?, "
            "verifier_status = ?, verifier_returncode = ?, verifier_metric_json = ?, elapsed_sec = ?, "
            "returncode = ?, error = ?, finished_at = ?, updated_at = ? "
            "WHERE swarm_id = ? AND worker_name = ?",
            (
                final_state,
                parsed["gist"],
                json.dumps(parsed["artifact_paths"], ensure_ascii=False),
                ver["status"],
                ver.get("returncode"),
                json.dumps(merged_metrics, ensure_ascii=False),
                total_elapsed,
                res.get("returncode"),
                err_msg,
                end_ts,
                end_ts,
                swarm_id,
                worker_name,
            ),
        )
        store.record_board_post(
            conn,
            swarm_id,
            worker_name=worker_name,
            author=worker_name,
            kind="gist" if final_state == "done" else "status",
            body=parsed["gist"] or f"{worker_name} -> {final_state}: {err_msg or ''}".strip(),
            mentions=parsed["mentions"],
            artifact_paths=parsed["artifact_paths"],
            now=end_ts,
        )
        if ver["status"] in ("passed", "failed"):
            m_txt = json.dumps(ver.get("metrics") or {}, ensure_ascii=False)
            store.record_board_post(
                conn,
                swarm_id,
                worker_name=worker_name,
                author="verifier",
                kind="verifier",
                body=f"{worker_name} verifier={ver['status']} rc={ver.get('returncode')} metrics={m_txt}",
                now=end_ts,
            )
        store.bump_revision(conn, swarm_id, now=end_ts)
        conn.execute("COMMIT")
        return 0 if final_state == "done" else 1
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Detached supervisor runner for one RDS Swarm worker.")
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--swarm-id", required=True)
    ap.add_argument("--worker-name", required=True)
    ap.add_argument("--launch-id", default="")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    return run_worker_once(args.db, args.swarm_id, args.worker_name, args.launch_id, write_enabled=args.write)


if __name__ == "__main__":
    raise SystemExit(main())
