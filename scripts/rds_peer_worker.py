"""Bounded prompt assembly, strict mode isolation, and async execution worker for RDS peer threads."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_peer_store as _store  # noqa: E402
import rds_profile  # noqa: E402

VALID_PURPOSES = ("discuss", "challenge", "independent")
VALID_MODES = ("pure", "read-only", "independent")

# Conservative UTF-8 byte caps (no external tokenizer dependency; ~4 bytes/token heuristic).
LAYER1_MAX_BYTES = 18_000
LAYER2_MAX_BYTES = 8_000
LAYER3_MAX_BYTES = 24_000
TOTAL_MAX_BYTES = 48_000

_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_CANCEL: dict[tuple[str, str], threading.Event] = {}
_INFLIGHT_THREADS: dict[tuple[str, str], threading.Thread] = {}


def _clip_utf8(text: str, max_bytes: int) -> str:
    raw = (text or "").encode("utf-8")
    if len(raw) <= max_bytes:
        return text or ""
    return raw[: max(64, max_bytes - 32)].decode("utf-8", errors="ignore").rstrip() + "\n[TRUNCATED_TO_BUDGET]"


def _extract_json_reply(raw: str) -> dict[str, Any]:
    s = (raw or "").strip()
    if not s:
        return {}
    for cand in (s, *(m.group(1) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S))):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    a, b = s.find("{"), s.rfind("}")
    if a >= 0 and b > a:
        try:
            obj = json.loads(s[a : b + 1])
            return obj if isinstance(obj, dict) else {}
        except ValueError:
            return {}
    return {}


def _purpose_contract(purpose: str) -> str:
    if purpose == "challenge":
        return (
            "Role: Adversarial Scientific Peer (`challenge`). "
            "Do NOT agree out of politeness or inherit unverified prior consensus. Actively hunt for counterexamples, "
            "hidden assumptions, degenerate/cheat solutions, and the cheapest falsifying experiment."
        )
    if purpose == "independent":
        return (
            "Role: Strictly Independent Peer (`independent`). "
            "You are given ONLY the raw problem statement, fixed constraints, and primary evidence artifacts—all prior "
            "discussion conclusions have been intentionally withheld. Form an independent judgment and strongest counterexample."
        )
    return (
        "Role: Collaborative Research Peer (`discuss`). "
        "Reason rigorously from the provided equations/evidence, separate verified facts from unverified hypotheses, "
        "and highlight any unresolved disagreement or decision-changing test."
    )


def build_bounded_prompt(
    thread: dict[str, Any],
    *,
    question: str,
    purpose: str,
    mode: str,
    artifacts: list[dict[str, Any]],
    prior_turns: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Assemble 3-tier bounded prompt (invariant problem + structured state + active 2-turn window) with 75% compaction."""
    l1_parts = [
        _purpose_contract(purpose),
        "Execution discipline: reason directly from the provided material."
        + (" Do NOT invoke shell or file-browsing commands." if mode in ("pure", "independent") else " Read-only inspection only."),
        f"## Invariant Problem\n{thread.get('question') or ''}",
    ]
    if thread.get("constraints"):
        l1_parts.append("## Fixed Constraints\n" + "\n".join(f"- {c}" for c in thread["constraints"]))
    handoff_shas = set(thread.get("handoff_shas") or [])
    included_arts: list[dict[str, Any]] = []
    art_blocks: list[str] = []
    for art in artifacts:
        is_ho = (art.get("source_kind") == "handoff") or (bool(art.get("_legacy_unscoped")) and art.get("sha256") in handoff_shas)
        if (purpose == "independent" or mode == "independent") and is_ho:
            continue
        blk = f"=== ARTIFACT: {art['name']} (sha256:{art['sha256'][:12]}) ===\n{art['payload_text'].rstrip()}\n=== END ARTIFACT ==="
        art_blocks.append(blk)
        included_arts.append({"name": art["name"], "sha256": art["sha256"][:12], "byte_count": len(blk.encode("utf-8"))})
    raw_l1 = "\n\n".join([*l1_parts, *art_blocks])
    raw_l1_bytes = len(raw_l1.encode("utf-8"))
    l1_overflow = raw_l1_bytes > LAYER1_MAX_BYTES
    layer1 = raw_l1 if not l1_overflow else _clip_utf8(raw_l1, LAYER1_MAX_BYTES)

    # Layer 2 & 3 are strictly withheld in `independent` mode so prior consensus cannot anchor the model.
    layer2 = ""
    layer3 = ""
    compacted = False
    if purpose != "independent" and mode != "independent":
        st = thread.get("structured_state") or _store.empty_structured_state()
        l2_body = json.dumps({
            "verified_facts": st.get("verified_facts") or [],
            "assumptions": st.get("assumptions") or [],
            "rejected_hypotheses": st.get("rejected_hypotheses") or [],
            "counterexamples": st.get("counterexamples") or [],
            "unresolved_disagreements": st.get("unresolved_disagreements") or [],
            "next_decision": st.get("next_decision") or "",
        }, ensure_ascii=False, indent=2)
        layer2 = _clip_utf8(f"## Structured Thread State (rev={thread.get('revision')}, gen={thread.get('generation')})\n{l2_body}", LAYER2_MAX_BYTES)

        completed = [t for t in prior_turns if t.get("state") == "completed"]
        active_window = completed[-2:]
        if active_window:
            w_parts = []
            for idx, t in enumerate(active_window, 1):
                resp_snip = _clip_utf8(str(t.get("reply_text") or ""), 6_000)
                w_parts.append(f"### Recent Turn -{len(active_window) - idx + 1} ({t.get('model_actual') or t.get('model_requested')})\nQ: {t.get('question')}\nA: {resp_snip}")
            layer3 = _clip_utf8("## Active Dialogue Window\n" + "\n\n".join(w_parts), LAYER3_MAX_BYTES)

    schema_tail = (
        "## Required Response Format\n"
        "Respond with a single JSON object (optionally preceded by a brief technical derivation) containing:\n"
        '{"position": "<concise judgment>", "assumptions": ["..."], "strongest_counterexample": "<concrete counterexample or empty>", '
        '"disagreement": ["..."], "evidence_used": ["<artifact/fact ref>"], "decision_changing_test": "<cheapest discriminating check>", '
        '"confidence_basis": "<what evidence supports this and what would falsify it>"}'
    )
    q_block = f"## Current Turn Question\n{question.strip()}"

    def _assemble(l1: str, l2: str, l3: str) -> str:
        return "\n\n".join(p for p in (l1, l2, l3, q_block, schema_tail) if p.strip())

    prompt = _assemble(layer1, layer2, layer3)
    if len(prompt.encode("utf-8")) > int(TOTAL_MAX_BYTES * 0.75) and layer3:
        compacted = True
        layer3 = _clip_utf8(layer3, LAYER3_MAX_BYTES // 3)
        prompt = _assemble(layer1, layer2, layer3)
    total_b = len(prompt.encode("utf-8"))
    over_budget = bool(l1_overflow or total_b > TOTAL_MAX_BYTES)
    meta = {
        "utf8_bytes": raw_l1_bytes if l1_overflow else total_b,
        "estimated_tokens": (raw_l1_bytes if l1_overflow else total_b) // 4,
        "compacted": compacted,
        "over_budget": over_budget,
        "layer1_overflow": l1_overflow,
        "included_artifacts": included_arts,
    }
    return prompt, meta


def merge_structured_state(
    prev_state: dict[str, Any], parsed: dict[str, Any], *, artifacts: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Update structured thread state conservatively: only attached artifact references may enter verified_facts."""
    st = _store.empty_structured_state()
    if isinstance(prev_state, dict):
        for k in st:
            if k in prev_state:
                st[k] = list(prev_state[k]) if isinstance(prev_state[k], list) else prev_state[k]

    def _append_unique(key: str, vals: list[str], cap: int = 12) -> int:
        added = 0
        cur = list(st[key])
        for v in vals:
            sv = str(v or "").strip()[:260]
            if sv and sv not in cur:
                cur.append(sv)
                added += 1
        st[key] = cur[-cap:]
        return added

    pos = str(parsed.get("position") or "").strip()[:320]
    new_assump = _append_unique("assumptions", parsed.get("assumptions") if isinstance(parsed.get("assumptions"), list) else [])
    cx = str(parsed.get("strongest_counterexample") or "").strip()
    new_cx = _append_unique("counterexamples", [cx] if cx and cx.lower() not in ("none", "n/a") else [])
    new_dis = _append_unique("unresolved_disagreements", parsed.get("disagreement") if isinstance(parsed.get("disagreement"), list) else [])
    test = str(parsed.get("decision_changing_test") or "").strip()[:260]
    if test:
        st["next_decision"] = test
    # H2 anti-sycophancy: ONLY promote evidence_used entries that genuinely cite an attached artifact by bounded name or exact >=12-hex SHA prefix.
    art_names = [str(a.get("name") or "").strip().lower() for a in (artifacts or []) if str(a.get("name") or "").strip()]
    art_shas = [str(a.get("sha256") or "").strip().lower() for a in (artifacts or []) if len(str(a.get("sha256") or "").strip()) >= 12]

    def _cites_attached(ev_low: str) -> bool:
        for tok in re.findall(r"(?<![0-9a-f])(?:sha256:)?([0-9a-f]{12,64})(?![0-9a-f])", ev_low):
            if any(sh.startswith(tok) for sh in art_shas):
                return True
        for nm in art_names:
            esc = re.escape(nm)
            if len(nm) >= 4 or (len(nm) >= 3 and any(ch in nm for ch in "._-/")):
                if re.search(rf"(?<![a-z0-9_.-]){esc}(?![a-z0-9_.-])", ev_low):
                    return True
            else:
                if ev_low == nm or re.search(rf"(?:^|\s)(?:(?:artifact|file|ref)\s*:\s*{esc}|{esc}\s*:|`{esc}`|\[{esc}\])(?![a-z0-9_.-])", ev_low):
                    return True
        return False

    ev_used = parsed.get("evidence_used") if isinstance(parsed.get("evidence_used"), list) else []
    for ev in ev_used:
        sev = str(ev or "").strip()[:260].strip()
        if sev and (art_names or art_shas) and _cites_attached(sev.lower()):
            _append_unique("verified_facts", [sev])
    if pos and pos == st.get("last_position") and (new_cx == 0 and new_dis == 0 and new_assump == 0):
        st["stagnant_rounds"] = int(st.get("stagnant_rounds") or 0) + 1
    else:
        st["stagnant_rounds"] = 0
    if pos:
        st["last_position"] = pos
    return st


def execute_turn(
    turn: dict[str, Any],
    *,
    wall_seconds: int = 600,
    db_path: Path | None = None,
    runner=None,
) -> dict[str, Any]:
    """Execute one peer turn under a single wall deadline, strict pure/read-only isolation, and atomic CAS commit."""
    turn_id = turn["turn_id"]
    thread_id = turn["thread_id"]
    req_id = turn["request_id"]
    t0 = time.monotonic()
    deadline = t0 + max(5, int(wall_seconds)) if int(wall_seconds) > 0 else None

    cancel_key = (thread_id, req_id)
    cancel_ev = threading.Event()
    with _INFLIGHT_LOCK:
        _INFLIGHT_CANCEL[cancel_key] = cancel_ev

    try:
        if not _store.mark_turn_running(turn_id, worker_pid=os.getpid(), db_path=db_path):
            return {"ok": False, "state": "cancelled", "error": "turn cancelled before start"}
        thread = _store.get_thread(thread_id, db_path=db_path)
        if thread is None:
            return {"ok": False, "state": "failed", "error": "thread vanished"}
        artifacts = _store.get_thread_artifacts(thread_id, db_path=db_path)
        prior_turns = _store.get_turns(thread_id, generation=int(turn["generation"]), db_path=db_path)
        prior_turns = [t for t in prior_turns if t["turn_id"] != turn_id]
        prompt, pmeta = build_bounded_prompt(
            thread,
            question=turn["question"],
            purpose=turn["purpose"],
            mode=turn["mode"],
            artifacts=artifacts,
            prior_turns=prior_turns,
        )
        if pmeta["over_budget"]:
            lim_msg = (
                f"CONTEXT_LIMIT: attached artifacts ({pmeta['utf8_bytes']}B) exceed Layer-1 cap ({LAYER1_MAX_BYTES}B); split or summarize artifacts"
                if pmeta.get("layer1_overflow")
                else f"CONTEXT_LIMIT: prompt {pmeta['utf8_bytes']}B > {TOTAL_MAX_BYTES}B after compaction"
            )
            _store.commit_turn_result(
                turn_id, thread_id=thread_id, parent_revision=int(turn["parent_revision"]), generation=int(turn["generation"]),
                ok=False, state_label="context_limit", error=lim_msg, db_path=db_path,
            )
            return {"ok": False, "state": "context_limit", "error": lim_msg}

        if cancel_ev.is_set():
            return {"ok": False, "state": "cancelled", "error": "cancelled before dispatch"}

        backend = rds_profile.detect_provider_backend()
        eff_model = rds_profile.role_model(turn["model_requested"]) if turn["model_requested"] else rds_profile.role_model("independent-reviewer")
        strict_pure = turn["mode"] in ("pure", "independent")
        eff_runner = runner if runner is not None else (None if subprocess.run is rds_profile._REAL_SUBPROCESS_RUN else subprocess.run)
        rem_timeout: float | int = max(1.0, deadline - time.monotonic()) if deadline is not None else 0

        with tempfile.TemporaryDirectory(prefix=f"rds_peer_{turn_id[:12]}_") as td:
            out_file = Path(td) / "reply.txt"
            run_cwd = Path(td) / "pure_sandbox" if strict_pure else Path(thread["project_root"])
            if strict_pure:
                run_cwd.mkdir(parents=True, exist_ok=True)
                (run_cwd / "AGENTS.md").write_text(
                    "# Isolated Peer Reasoning Sandbox\nReason strictly from the provided prompt and artifacts. Do NOT run shell or file-browsing commands.\n",
                    encoding="utf-8",
                )
            elif not run_cwd.is_dir():
                run_cwd = Path(td)
            cmd = rds_profile.build_codex_exec_cmd(
                cwd=run_cwd, model=eff_model, effort="high", sandbox="read-only",
                out_file=out_file, ephemeral=True, backend=backend, pure_reasoning=strict_pure,
            )
            win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
            try:
                proc = rds_profile.run_agent_exec(
                    cmd, prompt=prompt, cwd=run_cwd, model=eff_model, effort="high", sandbox="read-only",
                    out_file=out_file, timeout=rem_timeout, idle_timeout=rds_profile.rds_exec.UNSET_IDLE_TIMEOUT,
                    runner=eff_runner, backend=backend, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
                )
            except subprocess.TimeoutExpired as exc:
                _store.commit_turn_result(
                    turn_id, thread_id=thread_id, parent_revision=int(turn["parent_revision"]), generation=int(turn["generation"]),
                    ok=False, state_label="execution_unknown", model_actual=eff_model,
                    model_lineage=rds_profile.model_lineage(eff_model) or "unknown",
                    error=f"timeout ({type(exc).__name__}): remote completion unknown", db_path=db_path,
                )
                return {"ok": False, "state": "execution_unknown", "error": str(exc)}
            except OSError:
                _store.commit_turn_result(
                    turn_id, thread_id=thread_id, parent_revision=int(turn["parent_revision"]), generation=int(turn["generation"]),
                    ok=False, state_label="failed", error="backend execution error", db_path=db_path,
                )
                return {"ok": False, "state": "failed", "error": "backend execution error"}

            actual_mdl = str(getattr(proc, "actual_model", "") or eff_model)
            lineage = rds_profile.model_lineage(actual_mdl) or "unknown"
            if cancel_ev.is_set():
                return {"ok": False, "state": "cancelled", "error": "cancelled while running"}
            if proc.returncode != 0:
                err_txt = f"backend exited with status {proc.returncode}"
                _store.commit_turn_result(
                    turn_id, thread_id=thread_id, parent_revision=int(turn["parent_revision"]), generation=int(turn["generation"]),
                    ok=False, state_label="failed", model_actual=actual_mdl, model_lineage=lineage,
                    error=err_txt, db_path=db_path,
                )
                return {"ok": False, "state": "failed", "error": err_txt}

            raw_reply = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
            raw_reply = raw_reply.strip()
            parsed = _extract_json_reply(raw_reply)
            if not parsed:
                parsed = {
                    "position": raw_reply[:320],
                    "assumptions": [],
                    "strongest_counterexample": "",
                    "disagreement": [],
                    "evidence_used": [],
                    "decision_changing_test": "",
                    "confidence_basis": "free-text peer reply",
                }
            new_state = merge_structured_state(thread.get("structured_state") or {}, parsed, artifacts=artifacts)
            commit_res = _store.commit_turn_result(
                turn_id, thread_id=thread_id, parent_revision=int(turn["parent_revision"]), generation=int(turn["generation"]),
                ok=True, reply_text=raw_reply, response_obj=parsed, updated_structured_state=new_state,
                model_actual=actual_mdl, model_lineage=lineage, db_path=db_path,
            )
            return {"ok": bool(commit_res.get("applied")), "commit": commit_res, "model_actual": actual_mdl, "model_lineage": lineage, "parsed": parsed}
    finally:
        with _INFLIGHT_LOCK:
            _INFLIGHT_CANCEL.pop(cancel_key, None)
            _INFLIGHT_THREADS.pop(cancel_key, None)


def launch_turn_async(
    turn: dict[str, Any], *, wall_seconds: int = 600, db_path: Path | None = None, runner=None, detach_process: bool = False
) -> Any:
    if detach_process and runner is None:
        cmd = [
            sys.executable, "-E", "-s", "-X", "utf8", "-B",
            str(_HERE / "rds_peer.py"), "_run-turn", str(turn["turn_id"]),
            "--wall-seconds", str(int(wall_seconds)),
        ]
        if db_path is not None:
            cmd.extend(["--db", str(Path(db_path).resolve())])
        kw: dict[str, Any] = {
            "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
            "env": dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        }
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        else:
            kw["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kw)
        _store.bind_turn_worker_pid(turn["turn_id"], proc.pid, db_path=db_path)
        return proc
    key = (str(turn["thread_id"]), str(turn["request_id"]))
    th = threading.Thread(
        target=execute_turn,
        args=(turn,),
        kwargs={"wall_seconds": wall_seconds, "db_path": db_path, "runner": runner},
        name=f"rds-peer-{key[1][:8]}",
        daemon=True,
    )
    with _INFLIGHT_LOCK:
        _INFLIGHT_THREADS[key] = th
    th.start()
    return th


def signal_cancel(request_id: str, *, thread_id: str = "") -> bool:
    with _INFLIGHT_LOCK:
        if thread_id:
            ev = _INFLIGHT_CANCEL.get((thread_id, request_id))
            if ev is not None:
                ev.set()
                return True
            return False
        hit = False
        for (tid, rid), ev in _INFLIGHT_CANCEL.items():
            if rid == request_id:
                ev.set()
                hit = True
        return hit
