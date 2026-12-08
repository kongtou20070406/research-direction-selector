"""Headless multi-agent workflow orchestrator built over `pi -p --mode json` (`rds flow`).

Workflows:
  - `falsify`: 3-angle strong-inference fan-out (rival-hypothesis + code-auditor + prior-art -> synthesis)
  - `verify`:  coder -> deterministic check command -> blind adversarial verifier (with bounded fix retry)
  - `panel`:   comment-stripped blank-bundle blind paper review (single or n=3 random AB/BA compare)
  - `map`:     bounded parallel map-reduce across files/globs/lists
  - `install-pi`: install/sync RDS bounded subagent extension + 5 role cards into ~/.pi/agent/
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time
from typing import Any

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
PAPER_SCRIPTS = REPO_ROOT / "skills" / "paper-write" / "scripts"
for _p in (HERE, PAPER_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import ops_common  # noqa: E402
from pi_flow_core import (  # noqa: E402
    DEFAULT_TIMEOUT_SEC,
    _WIN_KW,
    build_pi_cmd,
    cached_unit,
    extract_json_object,
    init_run_dir,
    install_pi_pack,
    parse_pi_jsonl,
    resolve_pi_model,
    run_pi_worker,
    save_state,
)
import pi_flow_prompts as prompts  # noqa: E402
import review_panel  # noqa: E402
import review_panel_prompts  # noqa: E402

DEFAULT_CONCURRENCY = 3
MAX_MAP_ITEMS = 20
MAX_MANUSCRIPT_CHARS = 90_000


def run_falsify(
    target: str,
    *,
    cwd: Path,
    focus: str = "",
    model: str = "",
    thinking: str = "",
    allow_web: bool = False,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    out_dir: str = "",
    resume: str = "",
    runner=subprocess.run,
) -> dict[str, Any]:
    """Flow 1: 3-angle strong-inference fan-out -> deterministic synthesis barrier."""
    t0 = time.monotonic()
    run_dir, state = init_run_dir(cwd, "falsify", out_dir=out_dir, resume=resume)
    eff_model = resolve_pi_model(model)
    roles = ("rival-hypothesis", "code-auditor", "prior-art")
    worker_results: dict[str, dict[str, Any]] = {}

    def _run_role(role: str) -> tuple[str, dict[str, Any]]:
        if (hit := cached_unit(state, role)) is not None:
            return role, hit
        res = run_pi_worker(
            worker_id=role,
            prompt=prompts.build_falsify_worker_prompt(role, target, focus=focus),
            system_prompt=prompts.load_role_prompt(role),
            cwd=cwd, run_dir=run_dir, model=eff_model, thinking=thinking,
            tools=["read", "grep", "find", "ls"], allow_mcp=(allow_web and role == "prior-art"),
            timeout_sec=timeout_sec, runner=runner,
        )
        return role, res

    with ThreadPoolExecutor(max_workers=3) as pool:
        for fut in as_completed([pool.submit(_run_role, r) for r in roles]):
            role, res = fut.result()
            worker_results[role] = res
            state["units"][role] = res
            save_state(run_dir, state)

    ok_payloads = {r: worker_results[r]["parsed"] for r in roles if worker_results[r].get("ok")}
    if ok_payloads:
        syn_res = cached_unit(state, "synthesizer")
        if syn_res is None:
            syn_res = run_pi_worker(
                worker_id="synthesizer",
                prompt=prompts.build_falsify_synth_prompt(target, ok_payloads),
                cwd=cwd, run_dir=run_dir, model=eff_model, thinking=thinking,
                no_tools=True, allow_mcp=False, timeout_sec=min(timeout_sec, 120), runner=runner,
            )
            state["units"]["synthesizer"] = syn_res
            save_state(run_dir, state)
    else:
        syn_res = {"ok": False, "parsed": None, "error": "all 3 falsification workers failed"}

    summary = {
        "flow": "falsify",
        "run_id": state["run_id"],
        "run_dir": str(run_dir),
        "target": target,
        "ok": bool(syn_res.get("ok")),
        "workers_ok": sum(1 for r in roles if worker_results[r].get("ok")),
        "workers_total": len(roles),
        "workers": {
            r: {
                "ok": worker_results[r]["ok"], "reused": worker_results[r]["reused"],
                "wall_sec": worker_results[r]["wall_sec"], "tool_calls": worker_results[r]["tool_calls"],
                "error": worker_results[r]["error"], "parsed": worker_results[r]["parsed"],
            }
            for r in roles
        },
        "synthesis": syn_res.get("parsed"),
        "synthesis_error": syn_res.get("error", ""),
        "wall_sec": round(time.monotonic() - t0, 2),
    }
    ops_common.write_atomic(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    ops_common.write_atomic(run_dir / "summary.md", prompts.render_falsify_md(summary))
    return summary


def _capture_workspace_diff(cwd: Path) -> str:
    """Capture git diff (staged + unstaged + untracked preview) for blind verification."""
    try:
        inside = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=5, check=False, **_WIN_KW)
        if inside.returncode == 0 and inside.stdout.strip() == "true":
            diff = subprocess.run(["git", "-C", str(cwd), "diff", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False, **_WIN_KW).stdout
            status = subprocess.run(["git", "-C", str(cwd), "status", "--short"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False, **_WIN_KW).stdout
            untracked: list[str] = []
            for ln in status.splitlines():
                if ln.startswith("?? "):
                    rel = ln[3:].strip()
                    p = cwd / rel
                    if p.is_file() and p.stat().st_size <= 64_000:
                        untracked.append(f"=== NEW FILE: {rel} ===\n{p.read_text(encoding='utf-8', errors='replace')}\n")
            return (f"GIT STATUS:\n{status}\n\nGIT DIFF:\n{diff}\n" + "\n".join(untracked)).strip() or "(no git changes detected)"
    except (OSError, subprocess.TimeoutExpired):
        pass
    files = sorted(str(p.relative_to(cwd)) for p in cwd.rglob("*") if p.is_file() and ".git" not in p.parts)[:40]
    return "Workspace files (non-git):\n" + "\n".join(files)


def _run_verify_cmd(cmd_str: str, cwd: Path, timeout_sec: int = 120) -> dict[str, Any]:
    if not cmd_str.strip():
        return {"ran": False, "ok": True, "exit_code": 0, "tail": ""}
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd_str, shell=True, cwd=str(cwd), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_sec, check=False, **_WIN_KW,
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return {"ran": True, "ok": proc.returncode == 0, "exit_code": int(proc.returncode), "wall_sec": round(time.monotonic() - t0, 2), "tail": out[-3000:]}
    except subprocess.TimeoutExpired:
        return {"ran": True, "ok": False, "exit_code": 124, "wall_sec": round(time.monotonic() - t0, 2), "tail": f"verify-cmd timed out after {timeout_sec}s"}


def run_verify(
    task: str,
    *,
    cwd: Path,
    verify_cmd: str = "",
    max_rounds: int = 2,
    model: str = "",
    thinking: str = "",
    timeout_sec: int = 240,
    out_dir: str = "",
    runner=subprocess.run,
    verify_runner=None,
) -> dict[str, Any]:
    """Flow 2: coder -> deterministic verify command -> blind adversarial verifier (with bounded fix retry)."""
    t0 = time.monotonic()
    run_dir, state = init_run_dir(cwd, "verify", out_dir=out_dir)
    eff_model = resolve_pi_model(model)
    rounds: list[dict[str, Any]] = []
    feedback, passed = "", False
    v_exec = verify_runner or _run_verify_cmd

    for r_idx in range(1, max(1, int(max_rounds)) + 1):
        coder = run_pi_worker(
            worker_id=f"coder_r{r_idx}",
            prompt=prompts.build_verify_coder_prompt(task, feedback=feedback, verify_cmd=verify_cmd),
            cwd=cwd, run_dir=run_dir, model=eff_model, thinking=thinking,
            tools=["read", "bash", "edit", "write", "grep", "find", "ls"],
            allow_mcp=False, timeout_sec=timeout_sec, expect_json=False, runner=runner,
        )
        v_res = v_exec(verify_cmd, cwd, min(timeout_sec, 120)) if verify_cmd else {"ran": False, "ok": True, "exit_code": 0, "tail": ""}
        verifier = run_pi_worker(
            worker_id=f"verifier_r{r_idx}",
            prompt=prompts.build_verify_blind_prompt(task, _capture_workspace_diff(cwd), v_res),
            system_prompt=prompts.load_role_prompt("adversarial-verifier"),
            cwd=cwd, run_dir=run_dir, model=eff_model, thinking=thinking,
            tools=["read", "grep", "find", "ls"], allow_mcp=False, allow_skills=False, allow_context_files=False,
            timeout_sec=min(timeout_sec, 180), expect_json=True, runner=runner,
        )
        v_obj = verifier.get("parsed") or {}
        verdict = str(v_obj.get("verdict") or "REJECT").upper()
        blockers = v_obj.get("blockers") or []
        major_blockers = [b for b in blockers if str(b.get("severity", "")).lower() in {"fatal", "major"}]
        round_ok = bool(coder.get("ok")) and bool(v_res.get("ok")) and bool(verifier.get("ok")) and (verdict == "PASS" or not major_blockers)
        rounds.append({
            "round": r_idx, "coder_ok": coder["ok"], "coder_wall_sec": coder["wall_sec"],
            "verify_cmd": v_res, "verifier_ok": verifier["ok"], "verdict": verdict,
            "blockers": blockers, "summary": v_obj.get("summary") or verifier.get("error", ""), "round_ok": round_ok,
        })
        state["units"][f"round_{r_idx}"] = rounds[-1]
        save_state(run_dir, state)
        if round_ok:
            passed = True
            break
        fb_parts: list[str] = []
        if not v_res.get("ok"):
            fb_parts.append(f"Deterministic check `{verify_cmd}` failed (rc={v_res.get('exit_code')}):\n{v_res.get('tail', '')[-1500:]}")
        if major_blockers:
            fb_parts.append("Blind verifier blockers:\n" + json.dumps(major_blockers, ensure_ascii=False, indent=2))
        elif verifier.get("error"):
            fb_parts.append(f"Verifier error: {verifier['error']}")
        feedback = "\n\n".join(fb_parts) or "Previous round did not pass verification."

    summary = {
        "flow": "verify", "run_id": state["run_id"], "run_dir": str(run_dir), "task": task,
        "ok": passed, "rounds_run": len(rounds), "rounds": rounds, "wall_sec": round(time.monotonic() - t0, 2),
    }
    ops_common.write_atomic(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return summary


def run_panel(
    target: Path,
    *,
    compare_baseline: Path | None = None,
    venue: str = "ICML",
    n_judges: int = 3,
    seed: int = 42,
    focus: str = "",
    model: str = "",
    thinking: str = "",
    timeout_sec: int = 240,
    out_dir: str = "",
    resume: str = "",
    runner=subprocess.run,
) -> dict[str, Any]:
    """Flow 3: comment-stripped blank-bundle blind paper review (single panel or randomized AB/BA compare)."""
    t0 = time.monotonic()
    cwd = target.parent if target.is_file() else target
    run_dir, state = init_run_dir(cwd, "panel", out_dir=out_dir, resume=resume)
    eff_model = resolve_pi_model(model)
    sys_prompt = prompts.load_role_prompt("paper-critic")

    bundle = review_panel.prepare_blank_bundle(target, out_dir=run_dir / "blank_candidate")
    cand_text = Path(bundle["manuscript_file"]).read_text(encoding="utf-8", errors="replace")[:MAX_MANUSCRIPT_CHARS]
    sha = bundle["manuscript_sha256"]

    if compare_baseline is not None:
        base_bundle = review_panel.prepare_blank_bundle(compare_baseline, out_dir=run_dir / "blank_baseline")
        base_text = Path(base_bundle["manuscript_file"]).read_text(encoding="utf-8", errors="replace")[:MAX_MANUSCRIPT_CHARS]
        rng = random.Random(int(seed))
        orders = ["candidate" if i % 2 == 0 else "baseline" for i in range(max(1, int(n_judges)))]
        rng.shuffle(orders)

        def _run_judge(idx: int, slot_a: str) -> dict[str, Any]:
            uid = f"judge_{idx}"
            if (hit := cached_unit(state, uid)) is not None:
                return hit
            draft_a, draft_b = (cand_text, base_text) if slot_a == "candidate" else (base_text, cand_text)
            res = run_pi_worker(
                worker_id=uid, prompt=prompts.build_panel_compare_prompt(draft_a, draft_b, venue=venue, focus=focus),
                system_prompt=sys_prompt, cwd=run_dir, run_dir=run_dir, model=eff_model, thinking=thinking,
                no_tools=True, allow_mcp=False, allow_skills=False, allow_context_files=False,
                timeout_sec=timeout_sec, runner=runner,
            )
            slot_b = "baseline" if slot_a == "candidate" else "candidate"
            p = res.get("parsed") or {}
            pref = str(p.get("preferred") or "").strip().upper()
            reg = str(p.get("soundness_regression") or "none").strip().upper()
            mapped_pref = slot_a if pref == "A" else (slot_b if pref == "B" else ("tie" if pref == "TIE" else "error"))
            mapped_reg = slot_a if reg == "A" else (slot_b if reg == "B" else "none")
            return {
                "judge_id": uid, "ok": res["ok"] and mapped_pref != "error", "slot_a": slot_a,
                "raw_preferred": pref, "mapped_preferred": mapped_pref, "mapped_regression": mapped_reg,
                "confidence_5": p.get("confidence_5"), "reasons": p.get("reasons") or [],
                "human_decision_note": p.get("human_decision_note") or "", "wall_sec": res["wall_sec"],
                "error": res["error"], "reused": False,
            }

        judges: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=min(4, len(orders))) as pool:
            for fut in as_completed([pool.submit(_run_judge, i + 1, slot_a) for i, slot_a in enumerate(orders)]):
                j = fut.result()
                judges.append(j)
                state["units"][j["judge_id"]] = j
                save_state(run_dir, state)
        judges.sort(key=lambda x: x["judge_id"])
        votes = {"candidate": 0, "baseline": 0, "tie": 0, "error": 0}
        cand_reg = 0
        for j in judges:
            if not j.get("ok"):
                votes["error"] += 1
            else:
                votes[j["mapped_preferred"]] = votes.get(j["mapped_preferred"], 0) + 1
                if j.get("mapped_regression") == "candidate":
                    cand_reg += 1
        action = (
            "revert_soundness_regression" if cand_reg > 0
            else ("keep_candidate" if votes["candidate"] > votes["baseline"]
                  else ("revert_to_baseline" if votes["baseline"] > votes["candidate"] else "tie_human_decides"))
        )
        summary = {
            "flow": "panel", "mode": "compare", "run_id": state["run_id"], "run_dir": str(run_dir),
            "venue": venue, "candidate": str(target), "baseline": str(compare_baseline),
            "n_judges": len(judges), "votes": votes, "candidate_soundness_regressions": cand_reg,
            "recommended_action": action, "judges": judges, "ok": votes["error"] < len(judges),
            "wall_sec": round(time.monotonic() - t0, 2),
        }
        ops_common.write_atomic(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        ops_common.write_atomic(run_dir / "summary.md", prompts.render_panel_md(summary))
        return summary

    personas = ("fair", "calibrated")
    reviews: list[dict[str, Any]] = []

    def _run_persona(persona: str) -> dict[str, Any]:
        uid = f"reviewer_{persona}"
        if (hit := cached_unit(state, uid)) is not None:
            return hit
        res = run_pi_worker(
            worker_id=uid, prompt=prompts.build_panel_single_prompt(persona, cand_text, venue=venue, sha=sha, focus=focus),
            system_prompt=sys_prompt, cwd=run_dir, run_dir=run_dir, model=eff_model, thinking=thinking,
            no_tools=True, allow_mcp=False, allow_skills=False, allow_context_files=False,
            timeout_sec=timeout_sec, runner=runner,
        )
        p = dict(res.get("parsed") or {})
        p["persona"] = persona
        p["ok"] = bool(res["ok"] and isinstance(p.get("score_6"), (int, float)))
        p["wall_sec"] = res["wall_sec"]
        p["error"] = res["error"] or ("" if p["ok"] else "missing score_6")
        p["reused"] = False
        return p

    with ThreadPoolExecutor(max_workers=2) as pool:
        for fut in as_completed([pool.submit(_run_persona, p) for p in personas]):
            rev = fut.result()
            reviews.append(rev)
            state["units"][f"reviewer_{rev['persona']}"] = rev
            save_state(run_dir, state)
    reviews.sort(key=lambda r: personas.index(r["persona"]) if r["persona"] in personas else 99)
    triage = review_panel_prompts.build_triage(reviews)
    ok_scores = [float(r["score_6"]) for r in reviews if r.get("ok") and r.get("score_6") is not None]
    summary = {
        "flow": "panel", "mode": "single", "run_id": state["run_id"], "run_dir": str(run_dir),
        "venue": venue, "target": str(target), "manuscript_sha": sha, "ok": bool(ok_scores),
        "consensus_score_6": round(sum(ok_scores) / len(ok_scores), 2) if ok_scores else None,
        "triage": triage, "reviews": reviews, "wall_sec": round(time.monotonic() - t0, 2),
    }
    ops_common.write_atomic(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    ops_common.write_atomic(run_dir / "summary.md", prompts.render_panel_md(summary))
    return summary


def _expand_items(raw_items: str, cwd: Path, max_items: int) -> list[str]:
    spec = (raw_items or "").strip()
    if not spec:
        return []
    if spec.startswith("@"):
        list_path = Path(spec[1:]).expanduser()
        if not list_path.is_absolute():
            list_path = cwd / list_path
        tokens = [ln.strip() for ln in list_path.read_text(encoding="utf-8-sig").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    else:
        tokens = [t.strip() for t in spec.split(",") if t.strip()]
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if any(ch in tok for ch in "*?["):
            for m in sorted(glob.glob(str(cwd / tok), recursive=True)):
                rel = os.path.relpath(m, cwd).replace("\\", "/")
                if rel not in seen:
                    seen.add(rel)
                    out.append(rel)
        elif tok not in seen:
            seen.add(tok)
            out.append(tok)
    if len(out) > max_items:
        raise ValueError(f"map expanded to {len(out)} items > --max-items {max_items}; narrow --items or raise --max-items")
    return out


def run_map(
    items_spec: str,
    instruction: str,
    *,
    cwd: Path,
    concurrency: int = DEFAULT_CONCURRENCY,
    max_items: int = MAX_MAP_ITEMS,
    reduce_prompt: str = "",
    model: str = "",
    thinking: str = "",
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    out_dir: str = "",
    resume: str = "",
    runner=subprocess.run,
) -> dict[str, Any]:
    """Flow 4: bounded parallel read-only map-reduce across files/items with resumable checkpoints."""
    t0 = time.monotonic()
    items = _expand_items(items_spec, cwd, max_items=max_items)
    if not items:
        raise ValueError(f"no items matched --items {items_spec!r}")
    run_dir, state = init_run_dir(cwd, "map", out_dir=out_dir, resume=resume)
    eff_model = resolve_pi_model(model)

    def _run_one(item: str) -> dict[str, Any]:
        uid = "item_" + hashlib.sha256(item.encode("utf-8")).hexdigest()[:10]
        if (hit := cached_unit(state, uid)) is not None:
            return hit
        res = run_pi_worker(
            worker_id=uid, prompt=prompts.build_map_item_prompt(item, instruction),
            cwd=cwd, run_dir=run_dir, model=eff_model, thinking=thinking,
            tools=["read", "grep", "find", "ls"], allow_mcp=False, timeout_sec=timeout_sec, runner=runner,
        )
        res["item"] = item
        return res

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(int(concurrency), len(items), 6))) as pool:
        for fut in as_completed([pool.submit(_run_one, it) for it in items]):
            r = fut.result()
            results.append(r)
            state["units"][r["worker_id"]] = r
            save_state(run_dir, state)
    order_map = {it: i for i, it in enumerate(items)}
    results.sort(key=lambda r: order_map.get(r.get("item", ""), 999))

    reduced = None
    if reduce_prompt.strip() and any(r.get("ok") for r in results):
        red = cached_unit(state, "reducer")
        if red is None:
            red = run_pi_worker(
                worker_id="reducer", prompt=prompts.build_map_reduce_prompt(reduce_prompt, results),
                cwd=cwd, run_dir=run_dir, model=eff_model, thinking=thinking,
                no_tools=True, allow_mcp=False, timeout_sec=min(timeout_sec, 120), runner=runner,
            )
            state["units"]["reducer"] = red
            save_state(run_dir, state)
        reduced = red.get("parsed")

    ok_count = sum(1 for r in results if r.get("ok"))
    summary = {
        "flow": "map", "run_id": state["run_id"], "run_dir": str(run_dir), "ok": ok_count == len(results),
        "succeeded": ok_count, "total": len(results),
        "items": [{"item": r["item"], "ok": r["ok"], "reused": r["reused"], "wall_sec": r["wall_sec"], "parsed": r["parsed"], "error": r["error"]} for r in results],
        "reduced": reduced, "wall_sec": round(time.monotonic() - t0, 2),
    }
    ops_common.write_atomic(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return summary


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rds flow", description=__doc__)
    sub = p.add_subparsers(dest="flow", required=True)

    def _add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--cwd", type=Path, default=Path.cwd())
        sp.add_argument("--model", default="")
        sp.add_argument("--thinking", default="")
        sp.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC)
        sp.add_argument("--out-dir", default="")
        sp.add_argument("--resume", default="")
        sp.add_argument("--json", action="store_true")

    pf = sub.add_parser("falsify", help="3-angle strong-inference falsification + synthesis")
    pf.add_argument("target", help="Claim, hypothesis, or path/question to falsify")
    pf.add_argument("--focus", default="")
    pf.add_argument("--web", action="store_true", help="Enable MCP web tools on the prior-art worker")
    _add_common(pf)

    pv = sub.add_parser("verify", help="Coder -> deterministic check -> blind adversarial verifier")
    pv.add_argument("--task", required=True, help="Implementation task specification")
    pv.add_argument("--verify-cmd", default="", help="Deterministic test/check command")
    pv.add_argument("--max-rounds", type=int, default=2)
    _add_common(pv)

    pp = sub.add_parser("panel", help="Comment-stripped blank-bundle blind paper review / AB compare")
    pp.add_argument("target", type=Path, help="Manuscript .tex, .pdf, or paper directory")
    pp.add_argument("--compare", type=Path, default=None, help="Baseline draft for n-judge random AB/BA compare")
    pp.add_argument("--n", type=int, default=3, help="Number of blind judges in --compare mode")
    pp.add_argument("--seed", type=int, default=42)
    pp.add_argument("--venue", default="ICML")
    pp.add_argument("--focus", default="")
    _add_common(pp)

    pm = sub.add_parser("map", help="Bounded parallel map-reduce across files or items")
    pm.add_argument("--items", required=True, help="Glob pattern, comma-separated list, or @file.txt")
    pm.add_argument("--prompt", required=True, help="Per-item inspection instruction")
    pm.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    pm.add_argument("--max-items", type=int, default=MAX_MAP_ITEMS)
    pm.add_argument("--reduce-prompt", default="", help="Optional LLM reduce synthesis prompt")
    _add_common(pm)

    pi_inst = sub.add_parser("install-pi", help="Install bounded subagent extension and 5 role cards into ~/.pi/agent/")
    pi_inst.add_argument("--target-dir", type=Path, default=None)
    pi_inst.add_argument("--dry-run", action="store_true")
    pi_inst.add_argument("--json", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.flow == "install-pi":
        res = install_pi_pack(pi_agent_dir=args.target_dir, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"INSTALLED {len(res['files'])} files -> {res['target_dir']}")
        return 0
    cwd = args.cwd.expanduser().resolve()
    if args.flow == "falsify":
        res = run_falsify(args.target, cwd=cwd, focus=args.focus, model=args.model, thinking=args.thinking, allow_web=args.web, timeout_sec=args.timeout, out_dir=args.out_dir, resume=args.resume)
    elif args.flow == "verify":
        res = run_verify(args.task, cwd=cwd, verify_cmd=args.verify_cmd, max_rounds=args.max_rounds, model=args.model, thinking=args.thinking, timeout_sec=args.timeout, out_dir=args.out_dir)
    elif args.flow == "panel":
        res = run_panel(args.target, compare_baseline=args.compare, venue=args.venue, n_judges=args.n, seed=args.seed, focus=args.focus, model=args.model, thinking=args.thinking, timeout_sec=args.timeout, out_dir=args.out_dir, resume=args.resume)
    elif args.flow == "map":
        res = run_map(args.items, args.prompt, cwd=cwd, concurrency=args.concurrency, max_items=args.max_items, reduce_prompt=args.reduce_prompt, model=args.model, thinking=args.thinking, timeout_sec=args.timeout, out_dir=args.out_dir, resume=args.resume)
    else:
        return 2
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"RDS FLOW [{args.flow}] ok={res.get('ok')} wall={res.get('wall_sec')}s -> {res.get('run_dir')}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
