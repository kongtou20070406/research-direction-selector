"""Unified headless multi-agent workflow orchestrator over `pi -p --mode json` (falsify|split|verify|panel|map|install-pi).

Automatically injects canonical primary-source Scientific Taste (`rds_taste`) + un-truncated
anti-default empirical anchors into every isolated worker, and handles Windows `pi.CMD`
resolution, `stdin=DEVNULL` hang prevention, and >8 KB stdin-EOF piping.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
PW_SCRIPTS = REPO_ROOT / "skills" / "paper-write" / "scripts"
RG_SCRIPTS = REPO_ROOT / "skills" / "research-gate" / "scripts"
for _p in (str(SCRIPTS_DIR), str(PW_SCRIPTS), str(RG_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import rds_profile  # noqa: E402
import rds_taste  # noqa: E402

_LARGE_PROMPT_BYTES = 8_000


def parse_pi_jsonl(raw: str) -> dict:
    """Extract final assistant text, tool call count, and token usage from `pi -p --mode json` JSONL output."""
    texts: list[str] = []
    usage: dict = {}
    tool_calls: list[dict] = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") in ("tool_execution_start", "tool_call"):
            tool_calls.append({"name": str(ev.get("toolName") or ev.get("name") or ""), "args": ev.get("args")})
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else None
        if ev.get("type") == "message_end" and msg and msg.get("role") == "assistant":
            if isinstance(msg.get("usage"), dict):
                usage = msg["usage"]
            content = msg.get("content")
            if isinstance(content, list):
                chunk = "".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                if chunk.strip():
                    texts.append(chunk)
            elif isinstance(content, str) and content.strip():
                texts.append(content)
    final_text = texts[-1].strip() if texts else (raw or "").strip()
    return {"text": final_text, "usage": usage, "tool_calls": tool_calls}


def extract_json(text: str) -> dict | None:
    text = (text or "").strip()
    for cand in (text, *[m.group(1) for m in __import__("re").finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, __import__("re").S)]):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    s, e = text.find("{"), text.rfind("}")
    if s >= 0 and e > s:
        try:
            obj = json.loads(text[s : e + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _taste_system_prefix(query: str = "", project_root: Path | None = None) -> str:
    block = rds_taste.build_taste_block(query=query, project_root=project_root, compact=True, anchor_limit=2)
    return f"Active Scientific Taste Constitution (apply rigorously):\n{block}\n\n" if block else ""


def build_pi_cmd(
    prompt: str, *, model: str = "", tools: str = "read,grep,find,ls", system_prompt: str = ""
) -> tuple[list[str], str, bool]:
    """Construct `pi -p --mode json` argv, resolved model, and whether prompt must pipe over stdin."""
    pi_cmd = rds_profile.pi_executable()
    eff_model = model or rds_profile.role_model("pi-worker")
    cmd = [*pi_cmd, "-p", "--mode", "json", "--no-session", "--no-extensions", "--tools", tools]
    if eff_model and eff_model != "pi-worker":
        cmd.extend(["--model", eff_model])
    if system_prompt:
        cmd.extend(["--append-system-prompt", system_prompt])
    use_stdin = len(prompt.encode("utf-8")) > _LARGE_PROMPT_BYTES
    if not use_stdin:
        cmd.append(prompt)
    return cmd, eff_model, use_stdin


def _terminate_proc_tree(proc: subprocess.Popen) -> None:
    pid = getattr(proc, "pid", None)
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, stdin=subprocess.DEVNULL, shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000), timeout=10, check=False,
            )
        else:
            os.killpg(pid, 15)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run_pi_worker(
    prompt: str,
    *,
    cwd: Path,
    role: str = "worker",
    worker_id: str = "",
    model: str = "",
    tools: str = "read,grep,find,ls",
    system_prompt: str = "",
    timeout: int = 300,
    runner=None,
    on_spawn=None,
) -> dict:
    """Invoke one isolated `pi -p --mode json --no-session` worker cleanly on Windows and POSIX."""
    role = worker_id or role
    t0 = time.perf_counter()
    cmd, eff_model, use_stdin = build_pi_cmd(prompt, model=model, tools=tools, system_prompt=system_prompt)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    try:
        if runner is not None:
            kw = dict(cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, **win_kw)
            proc = runner(cmd, input=prompt, **kw) if use_stdin else runner(cmd, stdin=subprocess.DEVNULL, **kw)
            stdout, stderr, rc = proc.stdout or "", proc.stderr or "", proc.returncode
        else:
            popen_kw = dict(
                cwd=str(cwd),
                stdin=subprocess.PIPE if use_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=env,
                **win_kw,
            )
            if os.name != "nt":
                popen_kw["start_new_session"] = True
            p = subprocess.Popen(cmd, **popen_kw)
            if on_spawn is not None and p.pid:
                try:
                    on_spawn(int(p.pid))
                except Exception:
                    pass
            try:
                stdout, stderr = p.communicate(input=prompt if use_stdin else None, timeout=timeout)
            except subprocess.TimeoutExpired:
                _terminate_proc_tree(p)
                try:
                    p.communicate(timeout=5)
                except Exception:
                    pass
                return {"role": role, "ok": False, "elapsed_sec": round(time.perf_counter() - t0, 2), "error": f"TimeoutExpired: exceeded {timeout}s", "text": ""}
            rc = p.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"role": role, "ok": False, "elapsed_sec": round(time.perf_counter() - t0, 2), "error": f"{type(exc).__name__}: {exc}", "text": ""}

    parsed = parse_pi_jsonl(stdout)
    ok = rc == 0 and bool(parsed["text"])
    return {
        "role": role,
        "ok": ok,
        "returncode": rc,
        "model": eff_model,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "text": parsed["text"],
        "json": extract_json(parsed["text"]),
        "usage": parsed["usage"],
        "stderr": (stderr or "").strip()[:400],
    }


def flow_falsify(
    target: Path, *, question: str = "", out_dir: Path, model: str = "", concurrency: int = 3, timeout: int = 300, runner=None
) -> dict:
    """Parallel 3-angle read-only falsification (rival hypothesis, code audit, prior-art) + synthesis."""
    cwd = target.parent if target.is_file() else target
    snippet = target.read_text(encoding="utf-8-sig", errors="replace")[:12_000] if target.is_file() else ""
    taste = _taste_system_prefix(query=question or target.name, project_root=cwd)
    base_ctx = f"Target: {target}\nQuestion: {question or 'Falsify this claim and design a <=5-min crucial probe.'}\n" + (f"\nContent:\n{snippet}\n" if snippet else "")

    specs = [
        ("rival-hypothesis", f"{taste}You are a Rival-Hypothesis specialist. Propose the strongest competing causal explanation and a <=5-min disproof probe.\n{base_ctx}"),
        ("code-auditor", f"{taste}You are a Read-Only Code Auditor. Inspect forward()/eval/sampling for silent leaks, shortcuts, or mismatched metrics.\n{base_ctx}"),
        ("prior-art", f"{taste}You are a Prior-Art & Scope Critic. Identify closest known baselines, hidden assumptions, and missing ablations.\n{base_ctx}"),
    ]
    workers: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        futs = [ex.submit(run_pi_worker, p, cwd=cwd, role=r, model=model, tools="read,grep,find,ls", timeout=timeout, runner=runner) for r, p in specs]
        workers = [f.result() for f in futs]

    synth_prompt = (
        f"{taste}Synthesize these 3 independent falsification audits into ONE crisp 10-second Decision Card "
        "(1-line verdict, mutually exclusive hypotheses, 1 cheapest 5-min crucial probe).\n\n"
        + "\n\n".join(f"### {w['role']} (ok={w['ok']})\n{w['text'][:4000]}" for w in workers)
    )
    synth = run_pi_worker(synth_prompt, cwd=cwd, role="synthesizer", model=model, tools="read", timeout=timeout, runner=runner)
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {"flow": "falsify", "ok": any(w["ok"] for w in workers) and synth["ok"], "workers": workers, "synthesis": synth}
    (out_dir / "falsify_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "falsify_summary.md").write_text(synth.get("text") or "", encoding="utf-8")
    return res


def flow_split(
    target: Path, *, prop_id: str = "", out_dir: Path, model: str = "", concurrency: int = 3, timeout: int = 300, runner=None
) -> dict:
    """Parallel 3-angle GOAL or stalled-proposition decomposition producing a mergeable `split_proposal.json`."""
    cwd = target.parent if target.is_file() else target
    snippet = target.read_text(encoding="utf-8-sig", errors="replace")[:14_000] if target.is_file() else ""
    taste = _taste_system_prefix(query=prop_id or target.name, project_root=cwd)
    focus = f"Proposition ID: {prop_id}\n" if prop_id else "Cold-start GOAL decomposition into tractable leaves.\n"
    base_ctx = f"Target: {target}\n{focus}\nContent:\n{snippet}\n"

    specs = [
        ("mechanism-splitter", f"{taste}Decompose the target into minimal load-bearing sub-propositions (<=1 equation / <=5-min test each). Keep GOAL pure of workflow gates.\n{base_ctx}"),
        ("boundary-auditor", f"{taste}Classify sub-problems by error regime (intrinsic_randomness vs underdetermined_or_nonsmooth vs depth_limited) and identify confounding metrics/shortcuts.\n{base_ctx}"),
        ("rival-decomposer", f"{taste}Propose competing hypotheses and simplest matched baselines so each leaf has a crisp falsifier and four-state calibration criterion.\n{base_ctx}"),
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        workers = [f.result() for f in [ex.submit(run_pi_worker, p, cwd=cwd, role=r, model=model, tools="read,grep,find,ls", timeout=timeout, runner=runner) for r, p in specs]]

    synth_prompt = (
        f"{taste}Synthesize these 3 decomposition views into JSON with keys "
        '{"parent": "<id or null>", "leaves": [{"id": "...", "statement": "...", "depends_on": [], "status": "open", "error_regime": "depth_limited|identifiability|randomness", "minimal_falsifier": "..."}]}. '
        "Keep leaves minimal, orthogonal, and free of process gates.\n\n"
        + "\n\n".join(f"### {w['role']} (ok={w['ok']})\n{w['text'][:4000]}" for w in workers)
    )
    synth = run_pi_worker(synth_prompt, cwd=cwd, role="synthesizer", model=model, tools="read", timeout=timeout, runner=runner)
    out_dir.mkdir(parents=True, exist_ok=True)
    proposal = synth.get("json") if isinstance(synth.get("json"), dict) else {"parent": prop_id or None, "leaves": [], "raw_summary": synth.get("text", "")}
    prop_file = out_dir / "split_proposal.json"
    md_file = out_dir / "split_summary.md"
    prop_file.write_text(json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_file.write_text(synth.get("text") or "", encoding="utf-8")
    res = {"flow": "split", "ok": any(w["ok"] for w in workers) and synth["ok"], "workers": workers, "synthesis": synth, "proposal": proposal, "files": [str(prop_file), str(md_file)]}
    (out_dir / "split_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def flow_verify(
    repo: Path, *, task: str, allow: list[str], protect: list[str], pytest_target: list[str],
    out_dir: Path, model: str = "", max_rounds: int = 2, timeout: int = 360, runner=None,
) -> dict:
    """Bounded isolated coder -> pytest -> blind adversarial verifier loop with SHA lock."""
    import accept_worker_deliverable as awd

    repo = repo.resolve()
    taste = _taste_system_prefix(query=task, project_root=repo)
    protected_sha = awd.hash_paths(repo, protect) if protect else {}
    rounds: list[dict] = []
    feedback = ""
    passed = False
    for rno in range(1, max(1, max_rounds) + 1):
        coder_prompt = (
            f"{taste}Task: {task}\nAllowed write paths: {allow or 'repo'}\nProtected (DO NOT EDIT): {protect}\n"
            + (f"Previous feedback to fix:\n{feedback}\n" if feedback else "")
            + "Make minimal clean edits and summarize what changed."
        )
        coder = run_pi_worker(coder_prompt, cwd=repo, role=f"coder_r{rno}", model=model, tools="read,edit,write,bash,grep,find,ls", timeout=timeout, runner=runner)
        gate = awd.accept_deliverable(repo, allow=allow or None, protected_before=protected_sha or None, pytest_targets=pytest_target or None)
        diff = subprocess.run(["git", "-C", str(repo), "diff"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False).stdout[:12_000]
        verifier = {"ok": False, "text": "skipped (gate failed)"}
        if gate["ok"]:
            v_prompt = (
                f"{taste}You are a blind Adversarial Verifier. Check ONLY the task & git diff below for subtle bugs, edge cases, or test-gaming.\n"
                f"Return JSON: {{\"verdict\": \"PASS|FAIL\", \"issues\": [...]}}\n\nTask: {task}\n\nDiff:\n{diff}"
            )
            verifier = run_pi_worker(v_prompt, cwd=repo, role=f"verifier_r{rno}", model=model, tools="read,grep,find,ls", timeout=timeout, runner=runner)
            vj = verifier.get("json") or {}
            verdict_ok = verifier["ok"] and str(vj.get("verdict") or "PASS").upper() == "PASS"
        else:
            verdict_ok = False
        rounds.append({"round": rno, "coder": coder, "gate": gate, "verifier": verifier, "passed": verdict_ok})
        if verdict_ok:
            passed = True
            break
        feedback = f"Gate errors: {gate.get('errors')}\nPytest tail: {gate.get('pytest_tail')}\nVerifier: {verifier.get('text', '')[:1000]}"

    out_dir.mkdir(parents=True, exist_ok=True)
    res = {"flow": "verify", "ok": passed, "rounds": rounds}
    (out_dir / "verify_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def flow_panel(
    target: Path, *, compare: Path | None = None, out_dir: Path, venue: str = "ICML",
    model: str = "", rounds: int = 3, seed: int = 42, timeout: int = 300, runner=None,
) -> dict:
    """Headless multi-reviewer blind conference panel or randomized AB/BA comparison over pi."""
    import review_panel

    out_dir.mkdir(parents=True, exist_ok=True)
    taste = _taste_system_prefix(query=target.name)
    if compare is not None:
        cand_txt, cand_sha, _ = review_panel.collect_manuscript(target)
        base_txt, base_sha, _ = review_panel.collect_manuscript(compare)
        rng = random.Random(seed)
        trials, wins_c, wins_b, ties, regs = [], 0, 0, 0, 0
        for idx in range(1, max(1, rounds) + 1):
            swapped = bool(rng.getrandbits(1))
            a_t, b_t = (cand_txt, base_txt) if not swapped else (base_txt, cand_txt)
            prompt = taste + review_panel.build_compare_prompt(a_t, b_t, venue=venue)
            w = run_pi_worker(prompt, cwd=out_dir, role=f"ab_{idx}", model=model, tools="read", timeout=timeout, runner=runner)
            pj = w.get("json") or {}
            def _u(lbl: str) -> str:
                u = str(lbl or "tie").upper()
                return ("candidate" if not swapped else "baseline") if u == "A" else (("baseline" if not swapped else "candidate") if u == "B" else "tie")
            win = _u(pj.get("winner"))
            reg = _u(pj.get("soundness_regression_in")) if str(pj.get("soundness_regression_in", "none")).lower() != "none" else "none"
            wins_c += int(win == "candidate")
            wins_b += int(win == "baseline")
            ties += int(win == "tie")
            regs += int(reg == "candidate")
            trials.append({"round": idx, "ok": w["ok"], "swapped": swapped, "winner": win, "soundness_regression": reg, "elapsed_sec": w["elapsed_sec"]})
        verdict = "revert_soundness_regression" if regs > 0 else ("keep_candidate" if wins_c > wins_b else "keep_baseline")
        res = {"flow": "panel_compare", "ok": any(t["ok"] for t in trials), "verdict": verdict, "candidate_sha": cand_sha, "baseline_sha": base_sha, "counts": {"candidate": wins_c, "baseline": wins_b, "tie": ties, "candidate_soundness_regressions": regs}, "trials": trials}
    else:
        text, sha, srcs = review_panel.collect_manuscript(target)
        specs = [("fair", taste + review_panel.build_prompt(text, venue=venue, persona="fair")), ("calibrated", taste + review_panel.build_prompt(text, venue=venue, persona="calibrated"))]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            raws = [f.result() for f in [ex.submit(run_pi_worker, pr, cwd=out_dir, role=r, model=model, tools="read", timeout=timeout, runner=runner) for r, pr in specs]]
        reviews = []
        for w in raws:
            norm = review_panel._normalize_review(w["json"], w["role"]) if w.get("json") else None
            reviews.append({**norm, "ok": True, "elapsed_sec": w["elapsed_sec"]} if norm else {"persona": w["role"], "ok": False, "error": w.get("error") or w.get("text", "")[:200]})
        scores = [r["score_6"] for r in reviews if r.get("ok")]
        res = {"flow": "panel", "ok": bool(scores), "manuscript_sha": sha, "sources": srcs, "consensus_score_6": round(sum(scores) / len(scores), 2) if scores else None, "triage": review_panel.build_triage(reviews), "reviews": reviews}

    (out_dir / "panel_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def flow_map(
    targets: list[Path], *, prompt: str, out_dir: Path, model: str = "", concurrency: int = 3, timeout: int = 240, runner=None
) -> dict:
    """Bounded read-only fan-out audit over a list of files or directories."""
    taste = _taste_system_prefix(query=prompt)
    out_dir.mkdir(parents=True, exist_ok=True)
    def _one(t: Path) -> dict:
        cwd = t.parent if t.is_file() else t
        body = f"{taste}Target: {t}\nTask: {prompt}\nInspect ONLY this target and return concrete, line-anchored findings."
        w = run_pi_worker(body, cwd=cwd, role=t.name, model=model, tools="read,grep,find,ls", timeout=timeout, runner=runner)
        return {"target": str(t), **w}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        items = list(ex.map(_one, targets))
    res = {"flow": "map", "ok": all(x["ok"] for x in items), "count": len(items), "items": items}
    (out_dir / "map_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def install_pi_pack(dest_root: Path | None = None) -> dict:
    """Install bundled pi subagent extension and role cards into ~/.pi/agent/."""
    src_pi = REPO_ROOT / "extras" / "pi"
    dest = (dest_root or (Path.home() / ".pi" / "agent")).resolve()
    copied: list[str] = []
    for sub in ("extensions/subagent", "extensions/swarm", "agents"):
        sdir = src_pi / sub
        if not sdir.is_dir():
            continue
        ddir = dest / sub
        ddir.mkdir(parents=True, exist_ok=True)
        for f in sorted(sdir.iterdir()):
            if f.is_file():
                shutil.copy2(f, ddir / f.name)
                copied.append(str(ddir / f.name))
    return {"ok": True, "dest": str(dest), "files": copied}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Headless multi-agent orchestrator over pi CLI.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_f = sub.add_parser("falsify")
    p_f.add_argument("target", type=Path)
    p_f.add_argument("--question", default="")
    p_f.add_argument("--out-dir", type=Path, default=None)
    p_f.add_argument("--model", default="")
    p_f.add_argument("--concurrency", type=int, default=3)
    p_f.add_argument("--timeout", type=int, default=300)

    p_s = sub.add_parser("split")
    p_s.add_argument("target", type=Path)
    p_s.add_argument("--id", default="")
    p_s.add_argument("--out-dir", type=Path, default=None)
    p_s.add_argument("--model", default="")
    p_s.add_argument("--concurrency", type=int, default=3)
    p_s.add_argument("--timeout", type=int, default=300)

    p_v = sub.add_parser("verify")
    p_v.add_argument("--repo", type=Path, default=Path("."))
    p_v.add_argument("--task", required=True)
    p_v.add_argument("--allow", action="append", default=[])
    p_v.add_argument("--protect", action="append", default=[])
    p_v.add_argument("--pytest-target", action="append", default=[])
    p_v.add_argument("--out-dir", type=Path, default=None)
    p_v.add_argument("--model", default="")
    p_v.add_argument("--max-rounds", type=int, default=2)
    p_v.add_argument("--timeout", type=int, default=360)

    p_p = sub.add_parser("panel")
    p_p.add_argument("target", type=Path)
    p_p.add_argument("--compare", type=Path, default=None)
    p_p.add_argument("--venue", default="ICML")
    p_p.add_argument("--n", type=int, default=3)
    p_p.add_argument("--seed", type=int, default=42)
    p_p.add_argument("--out-dir", type=Path, default=None)
    p_p.add_argument("--model", default="")
    p_p.add_argument("--timeout", type=int, default=300)

    p_m = sub.add_parser("map")
    p_m.add_argument("targets", nargs="+", type=Path)
    p_m.add_argument("--prompt", required=True)
    p_m.add_argument("--out-dir", type=Path, default=None)
    p_m.add_argument("--model", default="")
    p_m.add_argument("--concurrency", type=int, default=3)
    p_m.add_argument("--timeout", type=int, default=240)

    p_i = sub.add_parser("install-pi")
    p_i.add_argument("--dest", type=Path, default=None)
    args = ap.parse_args(argv)

    if args.cmd == "install-pi":
        res = install_pi_pack(args.dest)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    out_dir = args.out_dir or Path(tempfile.mkdtemp(prefix=f"rds_flow_{args.cmd}_"))
    if args.cmd == "falsify":
        res = flow_falsify(args.target, question=args.question, out_dir=out_dir, model=args.model, concurrency=args.concurrency, timeout=args.timeout)
    elif args.cmd == "split":
        res = flow_split(args.target, prop_id=args.id, out_dir=out_dir, model=args.model, concurrency=args.concurrency, timeout=args.timeout)
    elif args.cmd == "verify":
        res = flow_verify(args.repo, task=args.task, allow=args.allow, protect=args.protect, pytest_target=args.pytest_target, out_dir=out_dir, model=args.model, max_rounds=args.max_rounds, timeout=args.timeout)
    elif args.cmd == "panel":
        res = flow_panel(args.target, compare=args.compare, out_dir=out_dir, venue=args.venue, model=args.model, rounds=args.n, seed=args.seed, timeout=args.timeout)
    else:
        res = flow_map(args.targets, prompt=args.prompt, out_dir=out_dir, model=args.model, concurrency=args.concurrency, timeout=args.timeout)
    print(json.dumps({k: v for k, v in res.items() if k != "workers"}, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


run_falsify = flow_falsify
run_split = flow_split
run_verify = flow_verify
run_panel = flow_panel
run_map = flow_map


if __name__ == "__main__":
    raise SystemExit(main())
