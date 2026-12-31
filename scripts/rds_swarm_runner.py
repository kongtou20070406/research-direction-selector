"""Detached coroutine supervisor entrypoint for RDS Swarm (`rds_swarm_runner.py`, multi-harness + auto-rework)."""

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
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_fs_util  # noqa: E402
import rds_harness  # noqa: E402
import rds_swarm_runtime as rt  # noqa: E402
import rds_swarm_store as store  # noqa: E402
import rds_tier_scaffold as _tier  # noqa: E402


def _write_turn_receipt(
    ws_root: Path,
    *,
    worker_name: str,
    turn_idx: int,
    harness: str,
    model: str,
    res: dict[str, Any],
    parsed: dict[str, Any],
    verifier: dict[str, Any],
    budget_exceeded: bool = False,
    overage_tokens: int = 0,
    usage_meter: dict[str, Any] | None = None,
    usage_meter_line: str = "",
    transcript_sync: dict[str, Any] | None = None,
) -> str | None:
    """Persist lossless raw turn output & metadata on disk so downstream coroutines can read primary truth."""
    try:
        rdir = ws_root / "receipts"
        rdir.mkdir(parents=True, exist_ok=True)
        rpath = rdir / f"{worker_name}_turn{turn_idx}.json"
        payload = {
            "worker_name": worker_name,
            "turn": turn_idx,
            "harness": harness,
            "model": model,
            "model_tier": (usage_meter or {}).get("model_tier") or _tier.classify_model_tier(model),
            "ok": bool(res.get("ok")),
            "returncode": res.get("returncode"),
            "session_id": res.get("session_id"),
            "token_usage": res.get("token_usage") or {},
            "tokens_used": int(res.get("tokens_used") or 0),
            "usage_meter": usage_meter or {},
            "usage_meter_line": usage_meter_line,
            "transcript_sync": transcript_sync or {},
            "budget_exceeded": bool(budget_exceeded),
            "overage_tokens": max(0, int(overage_tokens)),
            "attempts": res.get("attempts") or [],
            "tool_calls": res.get("tool_calls") or [],
            "raw_text": res.get("text") or "",
            "parsed_json": res.get("json"),
            "artifact_paths": parsed.get("artifact_paths") or [],
            "context_refs": parsed.get("context_refs") or [],
            "metrics": parsed.get("metrics") or {},
            "verifier": verifier,
            "error": res.get("error"),
            "stderr": res.get("stderr") or "",
            "saved_at": time.time(),
        }
        rds_fs_util.atomic_write_json(rpath, payload, indent=2)
        return str(rpath)
    except OSError:
        return None


def _run_worker_turn(
    conn,
    db_path: Path,
    swarm_id: str,
    worker_name: str,
    launch_id: str,
    *,
    write_enabled: bool = False,
    runner=None,
    verifier_fn=None,
    allow_drain: bool = True,
) -> tuple[int, str | None]:
    """Execute one claimed turn; returns `(exit_code, next_launch_id_or_none)`."""
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    swarm = store.get_swarm(conn, swarm_id)
    worker = store.get_worker(conn, swarm_id, worker_name)
    if not swarm or not worker:
        conn.execute("ROLLBACK")
        return 1, None
    if worker["state"] != "waiting" or (launch_id and worker.get("launch_id") != launch_id):
        conn.execute("ROLLBACK")
        return 0, None

    token_budget = int(worker.get("token_budget") or 0)
    prev_tokens = int(worker.get("tokens_used") or 0)
    if token_budget > 0 and prev_tokens >= token_budget:
        conn.execute(
            "UPDATE workers SET state = 'failed', pid = NULL, child_pid = NULL, error = ?, "
            "finished_at = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
            (f"BUDGET_EXCEEDED ({prev_tokens}/{token_budget})", now, now, swarm_id, worker_name),
        )
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        return 1, None

    gb = store.check_swarm_budget(conn, swarm_id)
    if gb["exceeded"]:
        conn.execute(
            "UPDATE workers SET state = 'failed', pid = NULL, child_pid = NULL, error = ?, "
            "finished_at = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
            (
                f"SWARM_BUDGET_EXCEEDED ({gb['tokens_used']}/{gb['global_token_budget']})",
                now, now, swarm_id, worker_name,
            ),
        )
        store.bump_revision(conn, swarm_id, now=now)
        conn.execute("COMMIT")
        return 1, None

    tombstones = store.list_tombstones(conn, swarm_id, active_only=True)
    tomb_ids = [int(t["id"]) for t in tombstones]
    parent_names = json.loads(worker.get("parent_workers") or "[]")
    parent_rows = [p for nm in parent_names if (p := store.get_worker(conn, swarm_id, nm)) is not None]
    pending_mentions = json.loads(worker.get("pending_mentions") or "[]")
    claim_tok = launch_id or f"claim_{worker_name}_{int(now * 1000)}"
    a2a_candidates = store.list_a2a_messages(conn, swarm_id, to_worker=worker_name, pending_only=True, unclaimed_only=True, limit=50)
    claimed_ids = set(store.claim_a2a_messages(conn, swarm_id, [int(m["id"]) for m in a2a_candidates], claim_id=claim_tok, now=now))
    a2a_pending = [m for m in a2a_candidates if int(m["id"]) in claimed_ids]

    conn.execute(
        "UPDATE workers SET state = 'working', pid = ?, started_at = ?, last_heartbeat_at = ?, "
        "tombstone_ids = ?, pending_mentions = '[]', updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
        (os.getpid(), now, now, json.dumps(tomb_ids), now, swarm_id, worker_name),
    )
    conn.execute("COMMIT")

    workdir = Path(worker["workdir"])
    ws_root = Path(swarm["workspace_root"])
    session_dir = ws_root / ".sessions"
    patch_dir = workdir / ".rds-swarm" / "parents"
    patch_paths = [str(p) for p in sorted(patch_dir.glob("*.patch"))] if patch_dir.is_dir() else []

    def _abort_claimed_turn(err_label: str) -> tuple[int, str | None]:
        ts_err = time.time()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur_w = store.get_worker(conn, swarm_id, worker_name)
            store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
            if cur_w and (not launch_id or cur_w.get("launch_id") == launch_id) and cur_w["state"] == "working":
                restored_m = [*pending_mentions, *json.loads(cur_w.get("pending_mentions") or "[]")]
                conn.execute(
                    "UPDATE workers SET state = 'failed', pid = NULL, child_pid = NULL, error = ?, "
                    "pending_mentions = ?, finished_at = ?, updated_at = ? WHERE swarm_id = ? AND worker_name = ?",
                    (err_label[:240], json.dumps(restored_m, ensure_ascii=False), ts_err, ts_err, swarm_id, worker_name),
                )
                store.bump_revision(conn, swarm_id, now=ts_err)
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        return 1, None

    def _on_spawn(child_pid: int) -> None:
        try:
            c2 = store.connect(db_path)
            try:
                ts = time.time()
                c2.execute("BEGIN IMMEDIATE")
                c2.execute(
                    "UPDATE workers SET child_pid = ?, last_heartbeat_at = ?, updated_at = ? "
                    "WHERE swarm_id = ? AND worker_name = ? AND launch_id = ?",
                    (int(child_pid), ts, ts, swarm_id, worker_name, launch_id),
                )
                c2.execute("COMMIT")
            finally:
                c2.close()
        except Exception:
            pass

    def _on_activity(last_line: str) -> None:
        try:
            c2 = store.connect(db_path)
            try:
                ts = time.time()
                c2.execute("BEGIN IMMEDIATE")
                if last_line:
                    c2.execute(
                        "UPDATE workers SET last_heartbeat_at = ?, last_line = ?, updated_at = ? "
                        "WHERE swarm_id = ? AND worker_name = ? AND launch_id = ? AND state = 'working'",
                        (ts, last_line[:160], ts, swarm_id, worker_name, launch_id),
                    )
                else:
                    c2.execute(
                        "UPDATE workers SET last_heartbeat_at = ?, updated_at = ? "
                        "WHERE swarm_id = ? AND worker_name = ? AND launch_id = ? AND state = 'working'",
                        (ts, ts, swarm_id, worker_name, launch_id),
                    )
                c2.execute("COMMIT")
            finally:
                c2.close()
        except Exception:
            pass

    eff_write = bool(write_enabled or int(worker.get("write_enabled") or 0))
    tools = rt.WRITE_TOOLS if eff_write else rt.READONLY_TOOLS
    timeout_sec = int(worker.get("timeout_sec") or swarm["timeout_sec"])
    worker_idle = rds_harness.rds_profile.rds_exec.UNSET_IDLE_TIMEOUT if timeout_sec == 300 else timeout_sec
    req_harness = str(worker.get("harness") or swarm.get("default_harness") or "pi").strip().lower()
    fallback_chain: list[str] = []
    fallback_pairs: list[tuple[str, str]] = []
    eff_model = str(worker.get("model") or "").strip()
    if eff_model.lower() == "auto":
        eff_model = ""
    if req_harness == "auto":
        sel = rds_harness.select_harness("auto", role=worker_name, write_enabled=eff_write, model=eff_model)
        eff_harness = sel["harness"]
        eff_model = sel["model"] or eff_model
        fallback_chain = list(sel["fallback_chain"])
        fallback_pairs = list(sel.get("fallback_pairs") or [])
    else:
        eff_harness = req_harness
        if not eff_model:
            eff_model = rds_harness._default_model_for_harness(eff_harness, write_enabled=eff_write)

    raw_fast = worker.get("fast_mode")
    if raw_fast is None:
        raw_fast = swarm.get("default_fast")
    eff_fast = None if raw_fast is None else bool(int(raw_fast))
    eff_effort = str(worker.get("effort") or swarm.get("default_effort") or "").strip()

    existing_sid = rds_harness.validate_session_id(worker.get("harness_session_id"))
    verify_cmd = (worker.get("verify_cmd") or swarm.get("verify_cmd") or "").strip()
    model_tier = _tier.classify_model_tier(eff_model)
    try:
        tstore = _tier.TranscriptStore(
            session_dir, swarm_id=swarm_id, worker_name=worker_name, model_tier=model_tier,
            workdir=workdir, project_root=Path(swarm["project_root"]),
        )
        t_init = tstore.init_or_load(
            task_contract=f"worker={worker_name} | verify={verify_cmd or 'none'}\n{worker['brief'][:2000]}"
        )
    except Exception as exc:
        return _abort_claimed_turn(f"TRANSCRIPT_INIT_ERROR: {type(exc).__name__}: {exc}")
    prev_cost_raw = t_init["doc"].get("cumulative_cost_usd")
    prev_cost_usd: float | None = float(prev_cost_raw) if isinstance(prev_cost_raw, (int, float)) else 0.0
    prev_has_unk = bool(t_init["doc"].get("has_unknown_cost", False))
    prior_rollback_err = tstore.read_last_error(consume=True)
    reseed_claim = tstore.claim_reseed_pending(claim_tok)
    reseed_after_prune = reseed_claim is not None
    is_native_resume = bool(existing_sid and int(worker.get("resume_count") or 0) > 0 and not reseed_after_prune)
    worker_with_model = dict(worker, model=eff_model)
    pre_meter = _tier.compute_usage_meter(
        eff_model, None, elapsed_sec=float(worker.get("elapsed_sec") or 0.0),
        token_budget=token_budget, cumulative_tokens=prev_tokens, prev_tokens=prev_tokens,
        prev_cost_usd=prev_cost_usd, prev_has_unknown_cost=prev_has_unk,
        turn=int(worker.get("resume_count") or 0) + 1,
    )
    pre_meter_line = _tier.format_usage_meter_line(pre_meter)
    t_notice = f"[transcript-rollback] invalid edit reverted to last_good: {prior_rollback_err}" if prior_rollback_err else ""
    delta_summary = "; ".join([*[f"A2A({m['from_worker']}): {m['message']}" for m in a2a_pending], *pending_mentions])[:2000]

    if is_native_resume:
        incoming_refs: list[Any] = []
        for am in a2a_pending:
            try:
                incoming_refs.extend(json.loads(am.get("context_refs_json") or "[]"))
            except ValueError:
                pass
        try:
            incoming_refs.extend(json.loads(worker.get("context_refs_json") or "[]"))
        except ValueError:
            pass
        prompt = rt.build_resume_prompt(
            swarm=swarm,
            worker=worker_with_model,
            follow_ups=pending_mentions,
            a2a_messages=a2a_pending,
            new_context_refs=rt.normalize_context_refs(incoming_refs),
            tombstones=tombstones,
            usage_meter_line=pre_meter_line,
            transcript_path=t_init["path"],
            transcript_notice=t_notice,
        )
        res = rds_harness.resume(
            eff_harness,
            str(existing_sid),
            prompt,
            cwd=workdir,
            model=eff_model,
            tools=tools,
            write_enabled=eff_write,
            timeout=0,
            idle_timeout=worker_idle,
            session_dir=session_dir,
            role=worker_name,
            fast=eff_fast,
            effort=eff_effort,
            on_spawn=_on_spawn,
            on_activity=_on_activity,
            runner=runner,
        )
    else:
        compacted_ctx = tstore.render_compacted_context() if reseed_after_prune else ""
        prompt = rt.build_worker_prompt(
            swarm=swarm,
            worker=worker_with_model,
            parent_rows=parent_rows,
            tombstones=tombstones,
            pending_mentions=pending_mentions,
            patch_paths=patch_paths,
            a2a_messages=a2a_pending,
            usage_meter_line=pre_meter_line,
            transcript_path=t_init["path"],
            compacted_transcript=compacted_ctx,
        )
        res = rds_harness.spawn(
            eff_harness,
            prompt,
            cwd=workdir,
            model=eff_model,
            tools=tools,
            write_enabled=eff_write,
            timeout=0,
            idle_timeout=worker_idle,
            session_dir=session_dir,
            fast=eff_fast,
            effort=eff_effort,
            role=worker_name,
            on_spawn=_on_spawn,
            on_activity=_on_activity,
            runner=runner,
            fallback_harnesses=fallback_chain,
            fallback_pairs=fallback_pairs,
        )
        if reseed_claim is not None:
            tstore.commit_reseed_claim(reseed_claim, ok=bool(res.get("ok")))

    actual_harness = str(res.get("harness") or eff_harness)
    actual_model = str(res.get("model") or eff_model)
    eff_sid = rds_harness.validate_session_id(res.get("session_id")) or (None if reseed_after_prune else existing_sid)
    total_tokens = prev_tokens + int(res.get("tokens_used") or 0)
    total_turn_elapsed = float(res.get("elapsed_sec") or 0.0)
    parsed = rt.parse_worker_protocol(res.get("text") or "", res.get("json"))

    ver: dict[str, Any] = {"status": "skipped", "returncode": None, "metrics": {}, "stderr_tail": "", "stdout_tail": ""}
    if res.get("ok") and verify_cmd:
        import rds_supervisor as _rsv
        sh_hyg = _rsv.check_shell_command_hygiene(verify_cmd)
        if not sh_hyg["ok"]:
            ver = {"status": "failed", "returncode": 2, "metrics": {}, "stderr_tail": f"{sh_hyg['code']}: {sh_hyg['fix']}", "stdout_tail": ""}
        else:
            vfn = verifier_fn or rt.run_verifier
            ver = vfn(verify_cmd, workdir, timeout_sec=min(timeout_sec, 180))
    try:
        import rds_supervisor as _rsv
        eff_ev_rc = int(res.get("returncode") or 0) or (int(ver.get("returncode") or 1) if ver.get("status") == "failed" else 0)
        _rsv.record_runtime_event(
            ws_root, cmd_family="swarm_worker", exit_code=eff_ev_rc,
            stdout_text=str(res.get("text") or "")[:1500], stderr_text=str(ver.get("stderr_tail") or ""),
            provider=actual_harness, worker_id=worker_name, duration_ms=int(total_turn_elapsed * 1000),
            agent_tokens=int(res.get("tokens_used") or 0),
        )
    except Exception:
        pass

    turn_idx = int(worker.get("resume_count") or 0) + 1
    budget_exceeded = bool(token_budget > 0 and total_tokens > token_budget)
    res_m = res.get("usage_meter") or {}
    meter = _tier.compute_usage_meter(
        actual_model, res.get("token_usage"), elapsed_sec=float(worker.get("elapsed_sec") or 0.0) + total_turn_elapsed,
        token_budget=token_budget, cumulative_tokens=total_tokens, prev_tokens=prev_tokens,
        prev_cost_usd=prev_cost_usd, prev_has_unknown_cost=prev_has_unk,
        precomputed_turn_cost_usd=res_m.get("turn_cost_usd"),
        precomputed_turn_cost_unknown=bool(res_m.get("turn_cost_unknown")),
        turn=turn_idx, estimated_prompt_chars=len(prompt), estimated_reply_chars=len(res.get("text") or ""),
    )
    meter_line = _tier.format_usage_meter_line(meter)
    prev_cost_usd = meter.get("cumulative_cost_usd")
    prev_has_unk = bool(meter.get("has_unknown_cost"))
    prev_meter_tokens = int(meter.get("cumulative_tokens") or total_tokens)
    tsync = tstore.reconcile_after_turn(
        pre_sha256=t_init["pre_sha256"], turn=turn_idx, prompt_sent=prompt,
        assistant_summary=parsed["gist"], raw_response=res.get("text") or "",
        meter=meter, meter_line=meter_line, verifier_status=ver["status"],
        user_delta=delta_summary, verifier_error=(ver.get("stderr_tail") or "") if ver["status"] == "failed" else "",
    )
    receipt_path = _write_turn_receipt(
        ws_root, worker_name=worker_name, turn_idx=turn_idx, harness=actual_harness,
        model=actual_model, res=res, parsed=parsed, verifier=ver,
        budget_exceeded=budget_exceeded, overage_tokens=(total_tokens - token_budget) if budget_exceeded else 0,
        usage_meter=meter, usage_meter_line=meter_line, transcript_sync=tsync,
    )
    rework_max = min(10, max(0, int(worker.get("auto_rework_max") or 0)))
    rework_count = int(worker.get("auto_rework_count") or 0)
    extra_resumes = 0
    auto_tombstone: tuple[str, str] | None = None
    if res.get("ok") and verify_cmd and ver.get("status") == "failed" and rework_max > 0:
        vfn = verifier_fn or rt.run_verifier
        while ver.get("status") == "failed" and rework_count < rework_max:
            if token_budget > 0 and total_tokens >= token_budget:
                auto_tombstone = (
                    "TOKEN_BUDGET_EXHAUSTED",
                    f"tokens_used={total_tokens} >= token_budget={token_budget}; rc={ver.get('returncode')} {str(ver.get('stderr_tail') or '')[:220]}",
                )
                break
            gb_cap = int(swarm.get("global_token_budget") or 0)
            if gb_cap > 0 and (store.swarm_tokens_used(conn, swarm_id) - prev_tokens + total_tokens) >= gb_cap:
                auto_tombstone = (
                    "SWARM_BUDGET_EXCEEDED",
                    f"swarm tokens reached global_token_budget={gb_cap}; rc={ver.get('returncode')}",
                )
                break
            rw_claim = tstore.claim_reseed_pending(f"{claim_tok}_rw{rework_count + 1}")
            pruned_reseed = rw_claim is not None
            if not eff_sid and not pruned_reseed:
                break
            rework_count += 1
            extra_resumes += 1
            rw_worker = dict(worker_with_model, model=actual_model, resume_count=int(worker.get("resume_count") or 0) + extra_resumes)
            rw_notice = (
                f"[transcript-rollback] invalid edit reverted to last_good: {tsync['rollback_error']}"
                if tsync.get("rolled_back")
                else (f"[transcript-pruned] adopted {tsync['pruned_items']} pruned item(s)" if tsync.get("adopted") else "")
            )
            pre_rw_sha = tstore.current_sha256()
            v_fb = {
                "cmd": verify_cmd, "returncode": ver.get("returncode"),
                "stderr_tail": ver.get("stderr_tail") or "", "stdout_tail": ver.get("stdout_tail") or "",
            }
            rw_follow = f"Auto-rework attempt {rework_count}/{rework_max}: fix the failing verification command and re-verify."
            if pruned_reseed:
                rw_delta = rt.build_resume_prompt(
                    swarm=swarm, worker=rw_worker,
                    follow_ups=[rw_follow],
                    new_context_refs=([{"kind": "json_receipt", "path": receipt_path}] if receipt_path else []),
                    tombstones=tombstones, verifier_feedback=v_fb, usage_meter_line=meter_line,
                    transcript_path=t_init["path"], transcript_notice=rw_notice,
                )
                rw_prompt = rt.build_worker_prompt(
                    swarm=swarm, worker=rw_worker, parent_rows=parent_rows, tombstones=tombstones,
                    pending_mentions=[rw_delta], patch_paths=patch_paths, usage_meter_line=meter_line,
                    transcript_path=t_init["path"], compacted_transcript=tstore.render_compacted_context(),
                )
                res2 = rds_harness.spawn(
                    actual_harness, rw_prompt, cwd=workdir, model=actual_model, tools=tools,
                    write_enabled=eff_write, timeout=0, idle_timeout=worker_idle, session_dir=session_dir,
                    fast=eff_fast, effort=eff_effort, role=worker_name, on_spawn=_on_spawn,
                    on_activity=_on_activity, runner=runner,
                )
                tstore.commit_reseed_claim(rw_claim, ok=bool(res2.get("ok")))
            else:
                rw_prompt = rt.build_resume_prompt(
                    swarm=swarm, worker=rw_worker,
                    follow_ups=[rw_follow],
                    new_context_refs=([{"kind": "json_receipt", "path": receipt_path}] if receipt_path else []),
                    tombstones=tombstones, verifier_feedback=v_fb, usage_meter_line=meter_line,
                    transcript_path=t_init["path"], transcript_notice=rw_notice,
                )
                res2 = rds_harness.resume(
                    actual_harness, str(eff_sid), rw_prompt, cwd=workdir, model=actual_model, tools=tools,
                    write_enabled=eff_write, timeout=0, idle_timeout=worker_idle, session_dir=session_dir,
                    fast=eff_fast, effort=eff_effort, role=worker_name, on_spawn=_on_spawn,
                    on_activity=_on_activity, runner=runner,
                )
            res = res2
            eff_sid = rds_harness.validate_session_id(res2.get("session_id")) or (None if pruned_reseed else eff_sid)
            total_tokens += int(res2.get("tokens_used") or 0)
            total_turn_elapsed += float(res2.get("elapsed_sec") or 0.0)
            parsed = rt.parse_worker_protocol(res.get("text") or "", res.get("json"))
            budget_exceeded = bool(token_budget > 0 and total_tokens > token_budget)
            if res.get("ok"):
                ver = vfn(verify_cmd, workdir, timeout_sec=min(timeout_sec, 180))
            turn_idx += 1
            res2_m = res.get("usage_meter") or {}
            meter = _tier.compute_usage_meter(
                actual_model, res.get("token_usage"), elapsed_sec=float(worker.get("elapsed_sec") or 0.0) + total_turn_elapsed,
                token_budget=token_budget, cumulative_tokens=total_tokens, prev_tokens=prev_meter_tokens,
                prev_cost_usd=prev_cost_usd, prev_has_unknown_cost=prev_has_unk,
                precomputed_turn_cost_usd=res2_m.get("turn_cost_usd"),
                precomputed_turn_cost_unknown=bool(res2_m.get("turn_cost_unknown")),
                turn=turn_idx, estimated_prompt_chars=len(rw_prompt), estimated_reply_chars=len(res.get("text") or ""),
            )
            meter_line = _tier.format_usage_meter_line(meter)
            prev_cost_usd = meter.get("cumulative_cost_usd")
            prev_has_unk = bool(meter.get("has_unknown_cost"))
            prev_meter_tokens = int(meter.get("cumulative_tokens") or total_tokens)
            tsync = tstore.reconcile_after_turn(
                pre_sha256=pre_rw_sha, turn=turn_idx, prompt_sent=rw_prompt,
                assistant_summary=parsed["gist"], raw_response=res.get("text") or "",
                meter=meter, meter_line=meter_line, verifier_status=ver["status"],
                user_delta=rw_follow, verifier_error=(ver.get("stderr_tail") or "") if ver["status"] == "failed" else "",
            )
            receipt_path = _write_turn_receipt(
                ws_root, worker_name=worker_name, turn_idx=turn_idx, harness=actual_harness,
                model=actual_model, res=res, parsed=parsed, verifier=ver,
                budget_exceeded=budget_exceeded, overage_tokens=(total_tokens - token_budget) if budget_exceeded else 0,
                usage_meter=meter, usage_meter_line=meter_line, transcript_sync=tsync,
            )
            if not res.get("ok"):
                break
        if res.get("ok") and ver.get("status") == "failed" and auto_tombstone is None:
            auto_tombstone = (
                "VERIFY_REWORK_EXHAUSTED",
                f"rework {rework_count}/{rework_max} failed rc={ver.get('returncode')} {str(ver.get('stderr_tail') or '')[:240]}",
            )

    budget_exceeded = bool(token_budget > 0 and total_tokens > token_budget)
    end_ts = time.time()
    conn.execute("BEGIN IMMEDIATE")
    cur = store.get_worker(conn, swarm_id, worker_name)
    if not cur or cur["state"] in ("pruned", "killed") or (launch_id and cur.get("launch_id") != launch_id):
        store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
        conn.execute("COMMIT")
        return 0, None
    cancelled = bool(int(cur.get("cancel_requested") or 0))
    want_suspend = bool(int(cur.get("suspend_on_finish") or 0))
    if cancelled:
        final_state = "killed"
    elif not res.get("ok"):
        final_state = "failed"
    elif auto_tombstone is not None:
        final_state = "pruned"
    elif budget_exceeded:
        final_state = "failed"
    elif want_suspend:
        final_state = "suspended"
    else:
        final_state = "done"

    err_msg = None
    if final_state == "killed":
        err_msg = "CANCELLED"
    elif final_state == "pruned" and auto_tombstone is not None:
        err_msg = f"PRUNED: {auto_tombstone[0]}"
    elif budget_exceeded and final_state == "failed":
        err_msg = f"BUDGET_EXCEEDED ({total_tokens}/{token_budget})"
    elif final_state == "failed":
        err_msg = str(res.get("error") or res.get("stderr") or f"rc={res.get('returncode')}")[:240]

    total_elapsed = round(float(cur.get("elapsed_sec") or 0.0) + max(total_turn_elapsed, max(0.0, end_ts - now)), 3)
    merged_metrics = dict(parsed["metrics"])
    if isinstance(ver.get("metrics"), dict):
        merged_metrics.update(ver["metrics"])

    existing_refs = json.loads(cur.get("context_refs_json") or "[]")
    new_refs = list(parsed.get("context_refs") or [])
    if receipt_path:
        new_refs.append({"kind": "json_receipt", "path": receipt_path, "note": f"turn {turn_idx} raw receipt"})
    overflow_p = ws_root / "receipts" / f"{worker_name}_refs_index.json"
    merged_refs = rt.merge_context_refs(existing_refs, new_refs, overflow_index_path=overflow_p)
    eff_resume_count = int(cur.get("resume_count") or 0) + extra_resumes

    if final_state in ("done", "suspended") or (res.get("ok") and final_state == "pruned"):
        store.confirm_a2a_delivered(conn, swarm_id, claim_id=claim_tok)
        final_pending_mentions = json.loads(cur.get("pending_mentions") or "[]")
    else:
        store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
        final_pending_mentions = [*pending_mentions, *json.loads(cur.get("pending_mentions") or "[]")]

    upd_cur = conn.execute(
        "UPDATE workers SET state = ?, harness = ?, model = ?, harness_session_id = ?, pid = NULL, child_pid = NULL, "
        "gist = ?, artifact_paths = ?, context_refs_json = ?, last_output_path = ?, "
        "verifier_status = ?, verifier_returncode = ?, verifier_metric_json = ?, last_verifier_stderr = ?, "
        "tokens_used = ?, resume_count = ?, auto_rework_count = ?, elapsed_sec = ?, "
        "returncode = ?, error = ?, pending_mentions = ?, last_heartbeat_at = ?, finished_at = ?, updated_at = ? "
        "WHERE swarm_id = ? AND worker_name = ? AND (? = '' OR launch_id = ?)",
        (
            final_state,
            actual_harness,
            actual_model,
            eff_sid,
            parsed["gist"],
            json.dumps(parsed["artifact_paths"], ensure_ascii=False),
            json.dumps(merged_refs, ensure_ascii=False),
            receipt_path or cur.get("last_output_path"),
            ver["status"],
            ver.get("returncode"),
            json.dumps(merged_metrics, ensure_ascii=False),
            (ver.get("stderr_tail") or "")[:1600] or None,
            total_tokens,
            eff_resume_count,
            rework_count,
            total_elapsed,
            res.get("returncode"),
            err_msg,
            json.dumps(final_pending_mentions, ensure_ascii=False),
            end_ts,
            end_ts,
            end_ts,
            swarm_id,
            worker_name,
            launch_id or "",
            launch_id or "",
        ),
    )
    if upd_cur.rowcount == 0:
        store.release_a2a_claims(conn, swarm_id, claim_id=claim_tok)
        conn.execute("COMMIT")
        return 0, None

    post_budget = store.check_swarm_budget(conn, swarm_id)
    if post_budget["exceeded"]:
        cur_trip = conn.execute(
            "UPDATE workers SET cancel_requested = 1, updated_at = ? "
            "WHERE swarm_id = ? AND state IN ('working', 'waiting') AND cancel_requested = 0",
            (end_ts, swarm_id),
        )
        if cur_trip.rowcount:
            store.record_board_post(
                conn, swarm_id, author="system", kind="system",
                body=(
                    f"SWARM_BUDGET_EXCEEDED ({post_budget['tokens_used']}/{post_budget['global_token_budget']}): "
                    f"flagged {cur_trip.rowcount} active worker(s) for cancellation"
                ),
                now=end_ts,
            )
    if auto_tombstone is not None:
        branch_key = str(cur.get("branch") or worker_name)
        store.record_tombstone(
            conn, swarm_id, branch=branch_key, reason=auto_tombstone[0], evidence=auto_tombstone[1],
            do_not_retry=True, created_by="verifier", now=end_ts,
        )
    store.record_board_post(
        conn,
        swarm_id,
        worker_name=worker_name,
        author=worker_name,
        kind="gist" if final_state in ("done", "suspended") else "status",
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
            body=f"{worker_name} verifier={ver['status']} rc={ver.get('returncode')} rework={rework_count}/{rework_max} metrics={m_txt}",
            now=end_ts,
        )

    next_launch_id: str | None = None
    queued_mentions = json.loads(cur.get("pending_mentions") or "[]")
    sw_now = store.get_swarm(conn, swarm_id)
    if (
        allow_drain
        and final_state in ("done", "suspended")
        and queued_mentions
        and sw_now is not None
        and sw_now.get("status") == "active"
        and not post_budget["exceeded"]
        and not (token_budget > 0 and total_tokens >= token_budget)
    ):
        next_launch_id = store.new_launch_id()
        conn.execute(
            "UPDATE workers SET state = 'waiting', cancel_requested = 0, launch_id = ?, "
            "resume_count = resume_count + 1, updated_at = ? "
            "WHERE swarm_id = ? AND worker_name = ? AND state IN ('done', 'suspended')",
            (next_launch_id, end_ts, swarm_id, worker_name),
        )

    store.bump_revision(conn, swarm_id, now=end_ts)
    conn.execute("COMMIT")
    return (0 if final_state in ("done", "suspended") else 1), next_launch_id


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
    """Claim one waiting coroutine, run spawn/resume + verifier/auto-rework, and drain queued mentions."""
    conn = store.connect(db_path)
    try:
        cur_lid = launch_id
        max_drain_turns = 16
        rc = 0
        for turn in range(max_drain_turns + 1):
            rc, next_lid = _run_worker_turn(
                conn,
                db_path,
                swarm_id,
                worker_name,
                cur_lid,
                write_enabled=write_enabled,
                runner=runner,
                verifier_fn=verifier_fn,
                allow_drain=(turn < max_drain_turns),
            )
            if not next_lid:
                return rc
            cur_lid = next_lid
        return rc
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Detached coroutine supervisor runner for one RDS Swarm worker.")
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--swarm-id", required=True)
    ap.add_argument("--worker-name", required=True)
    ap.add_argument("--launch-id", default="")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    return run_worker_once(args.db, args.swarm_id, args.worker_name, args.launch_id, write_enabled=args.write)


if __name__ == "__main__":
    raise SystemExit(main())
