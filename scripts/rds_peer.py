"""Multi-turn, project-isolated peer dialogue engine (shared kernel for `rds ask --thread` CLI & `rds-peer` MCP)."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_peer_store as _store  # noqa: E402
import rds_peer_worker as _worker  # noqa: E402
import rds_profile  # noqa: E402

DEFAULT_MAX_TURNS = 4
HARD_MAX_TURNS = 8
DEFAULT_WALL_SECONDS = 600


def _normalize_context(
    context: list[Any] | None, *, project_root: Path
) -> tuple[list[dict[str, Any]], str]:
    """Normalize inline dicts or file paths into deduplicated artifact entries; fail on missing explicit paths."""
    if not context:
        return [], ""
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(context, 1):
        if isinstance(item, dict):
            if "path" in item and not item.get("text"):
                raw_p = Path(str(item["path"]))
                cand = raw_p if raw_p.is_absolute() else (project_root / raw_p)
                if not cand.is_file():
                    return [], f"CONTEXT_NOT_FOUND: {item['path']}"
                out.append({
                    "name": str(item.get("name") or cand.name),
                    "text": cand.read_text(encoding="utf-8-sig", errors="replace"),
                    "source_kind": "file",
                    "media_type": str(item.get("media_type") or "text/plain"),
                })
            else:
                out.append({
                    "name": str(item.get("name") or f"context_{idx}"),
                    "text": str(item.get("text") or ""),
                    "source_kind": str(item.get("source_kind") or "inline"),
                    "media_type": str(item.get("media_type") or "text/plain"),
                })
        elif isinstance(item, (Path, str)):
            raw_p = Path(item)
            cand = raw_p if raw_p.is_absolute() else (project_root / raw_p)
            if not cand.is_file():
                return [], f"CONTEXT_NOT_FOUND: {item}"
            out.append({
                "name": cand.name,
                "text": cand.read_text(encoding="utf-8-sig", errors="replace"),
                "source_kind": "file",
                "media_type": "text/plain",
            })
        else:
            return [], f"INVALID_CONTEXT: unsupported context item type {type(item).__name__}"
    return out, ""


def _validate_purpose_mode(purpose: str, mode: str) -> tuple[str, str, str]:
    p = (purpose or "challenge").strip().lower()
    m = (mode or "pure").strip().lower()
    if p not in _worker.VALID_PURPOSES:
        return "", "", f"INVALID_PURPOSE: {purpose!r} (expected one of {_worker.VALID_PURPOSES})"
    if m == "write":
        return "", "", "UNSUPPORTED_MODE: workspace-write is disallowed in rds-peer v1; use pure, read-only, or independent"
    if m not in _worker.VALID_MODES:
        return "", "", f"INVALID_MODE: {mode!r} (expected one of {_worker.VALID_MODES})"
    if p == "independent":
        m = "independent"
    return p, m, ""


def _check_thread_project(thr: dict[str, Any], project_root: Path | str | None) -> str:
    if project_root is None:
        return ""
    exp_pid, _, _ = _store.project_identity(project_root)
    return "" if thr["project_id"] == exp_pid else exp_pid


def peer_start(
    *,
    project_root: Path | str | None = None,
    question: str,
    model: str = "",
    purpose: str = "challenge",
    mode: str = "pure",
    constraints: list[str] | None = None,
    context: list[Any] | None = None,
    max_turns: int = DEFAULT_MAX_TURNS,
    wall_seconds: int = DEFAULT_WALL_SECONDS,
    request_id: str = "",
    thread_id: str = "",
    db_path: Path | None = None,
    sync: bool = False,
    detach_async: bool = False,
    runner=None,
) -> dict[str, Any]:
    """Create a project-scoped peer thread and dispatch turn 1 (async by default, sync when requested by CLI)."""
    q = (question or "").strip()
    if not q:
        return {"ok": False, "accepted": False, "error_code": "INVALID_INPUT", "error": "non-empty `question` is required"}
    eff_p, eff_m, pm_err = _validate_purpose_mode(purpose, mode)
    if pm_err:
        return {"ok": False, "accepted": False, "error_code": pm_err.split(":")[0], "error": pm_err}
    cap_turns = max(1, min(HARD_MAX_TURNS, int(max_turns or DEFAULT_MAX_TURNS)))
    root_p = Path(project_root or Path.cwd()).expanduser().resolve()
    arts, ctx_err = _normalize_context(context, project_root=root_p)
    if ctx_err:
        return {"ok": False, "accepted": False, "error_code": ctx_err.split(":")[0], "error": ctx_err}

    eff_model = rds_profile.role_model(model) if model else rds_profile.role_model("independent-reviewer")
    thr = _store.create_thread(
        project_root=root_p, question=q, model_requested=eff_model, purpose=eff_p, mode=eff_m,
        max_turns=cap_turns, constraints=constraints or [], artifacts=arts, thread_id=thread_id, db_path=db_path,
    )
    req_id = (request_id or f"req-{uuid.uuid4().hex[:12]}").strip()
    enq = _store.enqueue_turn(
        thr["thread_id"], request_id=req_id, question=q, purpose=eff_p, mode=eff_m,
        model_requested=eff_model, expected_revision=int(thr["revision"]),
        expected_project_id=thr["project_id"], db_path=db_path,
    )
    if not enq.get("ok"):
        return {"ok": False, "accepted": False, **enq}
    turn = enq["turn"]
    if sync:
        exec_res = _worker.execute_turn(turn, wall_seconds=wall_seconds, db_path=db_path, runner=runner)
        st = peer_status(thr["thread_id"], request_id=req_id, db_path=db_path)
        st["accepted"] = True
        st["ok"] = bool(exec_res.get("ok"))
        return st
    _worker.launch_turn_async(turn, wall_seconds=wall_seconds, db_path=db_path, runner=runner, detach_process=detach_async)
    return {
        "ok": True, "accepted": True, "thread_id": thr["thread_id"], "project_id": thr["project_id"],
        "vcs": thr["vcs"], "request_id": req_id, "turn_id": turn["turn_id"], "revision": int(thr["revision"]),
        "generation": int(thr["generation"]), "state": "queued", "purpose": eff_p, "mode": eff_m,
        "model_requested": eff_model,
    }


def peer_reply(
    thread_id: str,
    *,
    question: str,
    project_root: Path | str | None = None,
    expected_revision: int | None = None,
    purpose: str | None = None,
    mode: str | None = None,
    context: list[Any] | None = None,
    wall_seconds: int = DEFAULT_WALL_SECONDS,
    request_id: str = "",
    db_path: Path | None = None,
    sync: bool = False,
    detach_async: bool = False,
    runner=None,
) -> dict[str, Any]:
    """Continue an open peer thread at its current revision (idempotent on `request_id`)."""
    q = (question or "").strip()
    if not q:
        return {"ok": False, "accepted": False, "error_code": "INVALID_INPUT", "error": "non-empty `question` is required"}
    thr = _store.get_thread(thread_id, db_path=db_path)
    if thr is None:
        return {"ok": False, "accepted": False, "error_code": "THREAD_NOT_FOUND", "error": f"thread not found: {thread_id}"}
    if _check_thread_project(thr, project_root):
        return {"ok": False, "accepted": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
    eff_p, eff_m, pm_err = _validate_purpose_mode(purpose or thr["purpose"], mode or thr["mode"])
    if pm_err:
        return {"ok": False, "accepted": False, "error_code": pm_err.split(":")[0], "error": pm_err}
    if (eff_m == "independent" or eff_p == "independent") and thr["mode"] != "independent":
        return {"ok": False, "accepted": False, "error_code": "INDEPENDENT_REQUIRES_FORK", "error": "use peer_handoff(..., independent_fork=True) to isolate state completely"}
    arts, ctx_err = _normalize_context(context, project_root=Path(thr["project_root"]))
    if ctx_err:
        return {"ok": False, "accepted": False, "error_code": ctx_err.split(":")[0], "error": ctx_err}

    req_id = (request_id or f"req-{uuid.uuid4().hex[:12]}").strip()
    exp_pid = _store.project_identity(project_root)[0] if project_root is not None else ""
    enq = _store.enqueue_turn(
        thread_id, request_id=req_id, question=q, purpose=eff_p, mode=eff_m,
        model_requested=thr["model_requested"], expected_revision=expected_revision,
        expected_project_id=exp_pid, extra_artifacts=arts, db_path=db_path,
    )
    if not enq.get("ok"):
        return {"ok": False, "accepted": False, **enq}
    if enq.get("idempotent_replay"):
        st = peer_status(thread_id, request_id=req_id, db_path=db_path)
        st["accepted"] = True
        st["idempotent_replay"] = True
        return st
    turn = enq["turn"]
    if sync:
        exec_res = _worker.execute_turn(turn, wall_seconds=wall_seconds, db_path=db_path, runner=runner)
        st = peer_status(thread_id, request_id=req_id, db_path=db_path)
        st["accepted"] = True
        st["ok"] = bool(exec_res.get("ok"))
        return st
    _worker.launch_turn_async(turn, wall_seconds=wall_seconds, db_path=db_path, runner=runner, detach_process=detach_async)
    return {
        "ok": True, "accepted": True, "thread_id": thread_id, "request_id": req_id,
        "turn_id": turn["turn_id"], "revision": int(enq["revision"]), "generation": int(enq["generation"]),
        "state": "queued", "purpose": eff_p, "mode": eff_m,
    }


def build_handoff_packet(thread: dict[str, Any]) -> dict[str, Any]:
    """Build `rds.peer.handoff.v1` structured packet for cross-family model handoff (no raw chat bloat)."""
    st = thread.get("structured_state") or _store.empty_structured_state()
    core = {
        "schema": "rds.peer.handoff.v1",
        "question": thread.get("question") or "",
        "fixed_constraints": list(thread.get("constraints") or []),
        "verified_facts": list(st.get("verified_facts") or []),
        "evidence_refs": list(thread.get("artifact_shas") or []),
        "rejected_hypotheses": list(st.get("rejected_hypotheses") or []),
        "unresolved_disagreements": list(st.get("unresolved_disagreements") or []),
        "counterexamples": list(st.get("counterexamples") or []),
        "next_decision": str(st.get("next_decision") or ""),
        "source_revision": int(thread.get("revision") or 1),
    }
    core["source_digest"] = hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
    return core


def peer_handoff(
    thread_id: str,
    *,
    target_model: str,
    project_root: Path | str | None = None,
    question: str = "",
    purpose: str = "challenge",
    mode: str = "pure",
    independent_fork: bool = False,
    wall_seconds: int = DEFAULT_WALL_SECONDS,
    request_id: str = "",
    db_path: Path | None = None,
    sync: bool = False,
    detach_async: bool = False,
    runner=None,
) -> dict[str, Any]:
    """Hand off a thread to another model (bumping generation with CAS revision check) or fork an independent branch."""
    thr = _store.get_thread(thread_id, db_path=db_path)
    if thr is None:
        return {"ok": False, "accepted": False, "error_code": "THREAD_NOT_FOUND", "error": f"thread not found: {thread_id}"}
    if _check_thread_project(thr, project_root):
        return {"ok": False, "accepted": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
    eff_p, eff_m, pm_err = _validate_purpose_mode("independent" if independent_fork else purpose, "independent" if independent_fork else mode)
    if pm_err:
        return {"ok": False, "accepted": False, "error_code": pm_err.split(":")[0], "error": pm_err}
    new_model = rds_profile.role_model(target_model) if target_model else rds_profile.role_model("cross-family-reviewer")
    q_eff = (question or "").strip() or (
        thr["question"] if independent_fork else f"Cross-model handoff review: examine prior counterexamples and unresolved disagreements for: {thr['question']}"
    )
    if independent_fork or eff_p == "independent":
        ho_shas = set(thr.get("handoff_shas") or [])
        raw_arts = [
            {"name": a["name"], "text": a["payload_text"], "source_kind": a["source_kind"], "media_type": a["media_type"]}
            for a in _store.get_thread_artifacts(thread_id, db_path=db_path)
            if a.get("source_kind") != "handoff" and not (a.get("_legacy_unscoped") and a.get("sha256") in ho_shas)
        ]
        exp_pid = _store.project_identity(project_root)[0] if project_root is not None else ""
        forked = _store.fork_or_get_independent_thread(
            thread_id, request_id=request_id, expected_project_id=exp_pid,
            project_root=thr["project_root"], question=q_eff, model_requested=new_model,
            max_turns=int(thr.get("max_turns") or DEFAULT_MAX_TURNS),
            constraints=list(thr.get("constraints") or []), artifacts=raw_arts, db_path=db_path,
        )
        if not forked.get("ok"):
            return {"ok": False, "accepted": False, **forked}
        ftid = forked["thread_id"]
        freq = forked["request_id"]
        if forked.get("idempotent_replay"):
            st = peer_status(ftid, request_id=freq, db_path=db_path)
            st["accepted"] = True
            st["idempotent_replay"] = True
            st["forked_from"] = thread_id
            return st
        fturn = forked["turn"]
        if sync:
            exec_res = _worker.execute_turn(fturn, wall_seconds=wall_seconds, db_path=db_path, runner=runner)
            st = peer_status(ftid, request_id=freq, db_path=db_path)
            st["accepted"] = True
            st["ok"] = bool(exec_res.get("ok"))
            st["forked_from"] = thread_id
            return st
        _worker.launch_turn_async(fturn, wall_seconds=wall_seconds, db_path=db_path, runner=runner, detach_process=detach_async)
        return {
            "ok": True, "accepted": True, "thread_id": ftid, "project_id": forked["project_id"],
            "vcs": forked["vcs"], "request_id": freq, "turn_id": fturn["turn_id"], "revision": 1, "generation": 1,
            "state": "queued", "purpose": "independent", "mode": "independent", "model_requested": new_model, "forked_from": thread_id,
        }

    src_rev = int(thr["revision"])
    packet = build_handoff_packet(thr)
    pkt_art = {"name": f"handoff_rev{src_rev}.json", "text": json.dumps(packet, ensure_ascii=False, indent=2), "source_kind": "handoff"}
    req_id = (request_id or f"req-{uuid.uuid4().hex[:12]}").strip()
    exp_pid = _store.project_identity(project_root)[0] if project_root is not None else ""
    enq = _store.enqueue_turn(
        thread_id, request_id=req_id, question=q_eff, purpose=eff_p, mode=eff_m,
        model_requested=new_model, expected_revision=src_rev, expected_project_id=exp_pid,
        extra_artifacts=[pkt_art], bump_generation=True, handoff_packet=packet, db_path=db_path,
    )
    if not enq.get("ok"):
        return {"ok": False, "accepted": False, **enq}
    if enq.get("idempotent_replay"):
        st = peer_status(thread_id, request_id=req_id, db_path=db_path)
        st["accepted"] = True
        st["idempotent_replay"] = True
        st["handoff"] = enq.get("handoff_packet") or packet
        return st
    turn = enq["turn"]
    if sync:
        exec_res = _worker.execute_turn(turn, wall_seconds=wall_seconds, db_path=db_path, runner=runner)
        st = peer_status(thread_id, request_id=req_id, db_path=db_path)
        st["accepted"] = True
        st["ok"] = bool(exec_res.get("ok"))
        st["handoff"] = packet
        return st
    _worker.launch_turn_async(turn, wall_seconds=wall_seconds, db_path=db_path, runner=runner, detach_process=detach_async)
    return {
        "ok": True, "accepted": True, "thread_id": thread_id, "request_id": req_id,
        "turn_id": turn["turn_id"], "revision": int(enq["revision"]), "generation": int(enq["generation"]),
        "state": "queued", "model_requested": new_model, "handoff": packet,
    }


def peer_status(
    thread_id: str, *, request_id: str = "", after_event: int = 0, project_root: Path | str | None = None, db_path: Path | None = None
) -> dict[str, Any]:
    """Non-blocking thread & request status query with dead-worker reaping, incremental events, and stagnation notice."""
    thr = _store.get_thread(thread_id, db_path=db_path)
    if thr is None:
        return {"ok": False, "error_code": "THREAD_NOT_FOUND", "error": f"thread not found: {thread_id}"}
    if _check_thread_project(thr, project_root):
        return {"ok": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
    _store.reap_dead_inflight_turns(thread_id, db_path=db_path)
    turns = _store.get_turns(thread_id, db_path=db_path)
    target_turn = None
    if request_id:
        target_turn = next((t for t in turns if t["request_id"] == request_id), None)
    elif turns:
        target_turn = turns[-1]
    events = _store.get_events(thread_id, after_event=after_event, db_path=db_path)
    st = thr.get("structured_state") or {}
    parsed_resp = {}
    if target_turn and target_turn.get("response_json"):
        try:
            parsed_resp = json.loads(target_turn["response_json"])
        except ValueError:
            parsed_resp = {}
    return {
        "ok": True,
        "thread_id": thread_id,
        "project_id": thr["project_id"],
        "vcs": thr["vcs"],
        "thread_state": thr["state"],
        "state": target_turn["state"] if target_turn else thr["state"],
        "revision": int(thr["revision"]),
        "generation": int(thr["generation"]),
        "round_count": int(thr["round_count"]),
        "max_turns": int(thr["max_turns"]),
        "model_requested": thr["model_requested"],
        "model_last_actual": thr["model_last_actual"],
        "request_id": target_turn["request_id"] if target_turn else "",
        "turn_id": target_turn["turn_id"] if target_turn else "",
        "model_actual": target_turn["model_actual"] if target_turn else "",
        "model_lineage": target_turn["model_lineage"] if target_turn else "",
        "reply": target_turn["reply_text"] if target_turn else "",
        "structured_reply": parsed_resp,
        "error": target_turn["error"] if target_turn else "",
        "structured_state": st,
        "stagnation_warning": int(st.get("stagnant_rounds") or 0) >= 2,
        "events": events,
    }


def peer_cancel(thread_id: str, *, request_id: str = "", project_root: Path | str | None = None, db_path: Path | None = None) -> dict[str, Any]:
    exp_pid = _store.project_identity(project_root)[0] if project_root is not None else ""
    res = _store.cancel_turn_record(thread_id, request_id=request_id, expected_project_id=exp_pid, db_path=db_path)
    if res.get("request_id"):
        _worker.signal_cancel(str(res["request_id"]), thread_id=thread_id)
    return res


def peer_close(thread_id: str, *, project_root: Path | str | None = None, db_path: Path | None = None) -> dict[str, Any]:
    thr_pre = _store.get_thread(thread_id, db_path=db_path)
    if thr_pre is not None and _check_thread_project(thr_pre, project_root):
        return {"ok": False, "error_code": "PROJECT_MISMATCH", "error": "thread belongs to a different project"}
    turns = _store.get_turns(thread_id, db_path=db_path)
    for t in turns:
        if t.get("state") in ("queued", "running"):
            _worker.signal_cancel(str(t["request_id"]), thread_id=thread_id)
    exp_pid = _store.project_identity(project_root)[0] if project_root is not None else ""
    res = _store.close_thread_record(thread_id, expected_project_id=exp_pid, db_path=db_path)
    if not res.get("ok"):
        return res
    thr = res["thread"]
    return {
        "ok": True,
        "thread_id": thread_id,
        "state": "closed",
        "revision": int(thr["revision"]),
        "round_count": int(thr["round_count"]),
        "summary": build_handoff_packet(thr),
    }


def dispatch_ask_thread(
    *,
    thread_id: str,
    project_root: Path,
    question: str,
    model: str = "",
    handoff_model: str = "",
    purpose: str = "challenge",
    pure_mode: bool = False,
    contexts: list[str] | None = None,
    max_turns: int = DEFAULT_MAX_TURNS,
    timeout: int = DEFAULT_WALL_SECONDS,
    is_async: bool = False,
    as_json: bool = False,
    db_path: Path | None = None,
    runner=None,
) -> int:
    """Adapter for `rds ask --thread <id> ...`: auto-creates, replies, or hands off with strict project isolation."""
    mode = "pure" if pure_mode else "read-only"
    thr = _store.get_thread(thread_id, db_path=db_path)
    if thr is not None and _check_thread_project(thr, project_root):
        res = {"ok": False, "accepted": False, "error_code": "PROJECT_MISMATCH", "error": f"thread {thread_id!r} belongs to a different project"}
    elif handoff_model:
        res = peer_handoff(
            thread_id, target_model=handoff_model, project_root=project_root, question=question, purpose=purpose, mode=mode,
            wall_seconds=timeout, db_path=db_path, sync=not is_async, detach_async=is_async, runner=runner,
        )
    elif thr is None:
        res = peer_start(
            project_root=project_root, question=question, model=model, purpose=purpose, mode=mode,
            context=contexts or None, max_turns=max_turns, wall_seconds=timeout, thread_id=thread_id,
            db_path=db_path, sync=not is_async, detach_async=is_async, runner=runner,
        )
    else:
        res = peer_reply(
            thread_id, question=question, project_root=project_root, purpose=purpose, mode=mode, context=contexts or None,
            wall_seconds=timeout, db_path=db_path, sync=not is_async, detach_async=is_async, runner=runner,
        )
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"RDS PEER [{thread_id}] ok={res.get('ok')} state={res.get('state', '')} rev={res.get('revision', '')}")
        if res.get("reply"):
            print(res["reply"])
        elif res.get("error"):
            print(f"  ERROR: {res['error']}", file=sys.stderr)
    return 0 if res.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds peer", description="Project-isolated multi-turn peer dialogue CLI.", allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("start")
    p_st.add_argument("question")
    p_st.add_argument("--project", type=Path, default=None)
    p_st.add_argument("--model", default="")
    p_st.add_argument("--purpose", choices=_worker.VALID_PURPOSES, default="challenge")
    p_st.add_argument("--mode", choices=_worker.VALID_MODES, default="pure")
    p_st.add_argument("--context", action="append", default=[])
    p_st.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS)
    p_st.add_argument("--timeout", type=int, default=DEFAULT_WALL_SECONDS)
    p_st.add_argument("--thread-id", default="")
    p_st.add_argument("--async", dest="is_async", action="store_true")
    p_st.add_argument("--json", dest="as_json", action="store_true")

    p_rp = sub.add_parser("reply")
    p_rp.add_argument("thread_id")
    p_rp.add_argument("question")
    p_rp.add_argument("--project", type=Path, default=None)
    p_rp.add_argument("--revision", type=int, default=None)
    p_rp.add_argument("--purpose", choices=_worker.VALID_PURPOSES, default=None)
    p_rp.add_argument("--context", action="append", default=[])
    p_rp.add_argument("--timeout", type=int, default=DEFAULT_WALL_SECONDS)
    p_rp.add_argument("--async", dest="is_async", action="store_true")
    p_rp.add_argument("--json", dest="as_json", action="store_true")

    p_ho = sub.add_parser("handoff")
    p_ho.add_argument("thread_id")
    p_ho.add_argument("--model", required=True)
    p_ho.add_argument("--project", type=Path, default=None)
    p_ho.add_argument("--question", default="")
    p_ho.add_argument("--independent", action="store_true")
    p_ho.add_argument("--timeout", type=int, default=DEFAULT_WALL_SECONDS)
    p_ho.add_argument("--async", dest="is_async", action="store_true")
    p_ho.add_argument("--json", dest="as_json", action="store_true")

    p_q = sub.add_parser("status")
    p_q.add_argument("thread_id")
    p_q.add_argument("--project", type=Path, default=None)
    p_q.add_argument("--request-id", default="")
    p_q.add_argument("--after-event", type=int, default=0)
    p_q.add_argument("--json", dest="as_json", action="store_true")

    p_c = sub.add_parser("cancel")
    p_c.add_argument("thread_id")
    p_c.add_argument("--project", type=Path, default=None)
    p_c.add_argument("--request-id", default="")

    p_cl = sub.add_parser("close")
    p_cl.add_argument("thread_id")
    p_cl.add_argument("--project", type=Path, default=None)
    p_cl.add_argument("--json", dest="as_json", action="store_true")

    p_ls = sub.add_parser("list")
    p_ls.add_argument("--project", type=Path, default=None)
    p_ls.add_argument("--state", default="")
    p_ls.add_argument("--json", dest="as_json", action="store_true")

    p_ex = sub.add_parser("export")
    p_ex.add_argument("thread_id")
    p_ex.add_argument("--project", type=Path, default=None)

    p_rt = sub.add_parser("_run-turn")
    p_rt.add_argument("turn_id")
    p_rt.add_argument("--db", type=Path, default=None)
    p_rt.add_argument("--wall-seconds", type=int, default=DEFAULT_WALL_SECONDS)

    args = ap.parse_args(argv)
    if args.cmd == "_run-turn":
        turn = _store.get_turn_by_id(args.turn_id, db_path=args.db)
        if turn is None:
            return 1
        out = _worker.execute_turn(turn, wall_seconds=args.wall_seconds, db_path=args.db)
        return 0 if out.get("ok") else 1
    if args.cmd == "start":
        res = peer_start(
            project_root=args.project, question=args.question, model=args.model, purpose=args.purpose,
            mode=args.mode, context=args.context or None, max_turns=args.max_turns,
            wall_seconds=args.timeout, thread_id=args.thread_id, sync=not args.is_async, detach_async=args.is_async,
        )
    elif args.cmd == "reply":
        res = peer_reply(
            args.thread_id, question=args.question, project_root=args.project, expected_revision=args.revision,
            purpose=args.purpose, context=args.context or None, wall_seconds=args.timeout, sync=not args.is_async, detach_async=args.is_async,
        )
    elif args.cmd == "handoff":
        res = peer_handoff(
            args.thread_id, target_model=args.model, project_root=args.project, question=args.question,
            independent_fork=args.independent, wall_seconds=args.timeout, sync=not args.is_async, detach_async=args.is_async,
        )
    elif args.cmd == "status":
        res = peer_status(args.thread_id, project_root=args.project, request_id=args.request_id, after_event=args.after_event)
    elif args.cmd == "cancel":
        res = peer_cancel(args.thread_id, project_root=args.project, request_id=args.request_id)
    elif args.cmd == "close":
        res = peer_close(args.thread_id, project_root=args.project)
    elif args.cmd == "list":
        rows = _store.list_threads(project_root=args.project, state=args.state)
        res = {"ok": True, "threads": rows}
    else:
        thr = _store.get_thread(args.thread_id)
        if thr is not None and _check_thread_project(thr, args.project):
            print("PROJECT_MISMATCH: thread belongs to a different project", file=sys.stderr)
            return 1
        print(_store.export_thread_jsonl(args.thread_id), end="")
        return 0

    if getattr(args, "as_json", False):
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if args.cmd == "list":
            for r in res["threads"]:
                print(f"{r['thread_id']} [{r['state']}] rev={r['revision']} rounds={r['round_count']}/{r['max_turns']} model={r['model_last_actual'] or r['model_requested']}")
        else:
            print(f"RDS PEER [{args.cmd.upper()}] ok={res.get('ok')} thread={res.get('thread_id', '')} state={res.get('state', '')} rev={res.get('revision', '')}")
            if res.get("reply"):
                print(res["reply"])
            elif res.get("error"):
                print(f"  ERROR: {res['error']}", file=sys.stderr)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
