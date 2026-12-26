"""GOAL/proposition splitter, frozen handoff verifier, prior-art check, and CLI for `program.py`."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from _gate_io import normalize_status  # noqa: E402

_PRIOR_ART_RE = re.compile(r"prior\s*art|arXiv:\d{4}\.\d{4,5}|https?://|先行工作|文献|相关工作", re.I)


def _extract_north_star_text(data: dict) -> str:
    raw = data.get("north_star")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, dict):
        cur = str(raw.get("current") or "").strip()
        versions = raw.get("versions") if isinstance(raw.get("versions"), list) else []
        if cur:
            for v in versions:
                if isinstance(v, dict) and str(v.get("id") or "").strip() == cur:
                    stmt = str(v.get("statement") or v.get("summary") or "").strip()
                    if stmt:
                        return f"{cur}: {stmt}"
        if versions and isinstance(versions[-1], dict):
            stmt = str(versions[-1].get("statement") or versions[-1].get("summary") or "").strip()
            vid = str(versions[-1].get("id") or "").strip()
            if stmt:
                return f"{vid}: {stmt}" if vid else stmt
        if cur:
            return cur
    goal = data.get("goal")
    return str(goal).strip() if isinstance(goal, str) and goal.strip() else ""


def _load_rds_script(name: str):
    scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    return __import__(name)


def _run_harness_split(target: Path, *, prop_id: str, out_dir: Path, model: str, runner) -> dict:
    rh = _load_rds_script("rds_harness")
    cwd = target.parent if target.is_file() else target
    snippet = target.read_text(encoding="utf-8-sig", errors="replace")[:14_000] if target.is_file() else ""
    try:
        blk = _load_rds_script("rds_taste").build_taste_block(
            query=prop_id or target.name, project_root=cwd, compact=True
        )
        taste = f"Active Scientific Taste Constitution (apply rigorously):\n{blk}\n\n" if blk else ""
    except Exception:
        taste = ""
    if runner is not None:
        eff_h, eff_m = "pi", model
    else:
        sel = rh.select_harness("auto", role="research", write_enabled=False, model=model)
        eff_h, eff_m = sel.get("harness") or "pi", model or sel.get("model") or ""
    focus = f"Proposition ID: {prop_id}\n" if prop_id else "Cold-start GOAL decomposition into tractable leaves.\n"
    base_ctx = f"Target: {target}\n{focus}\nContent:\n{snippet}\n"
    specs = [
        (
            "mechanism-splitter",
            f"{taste}Decompose the target into minimal load-bearing sub-propositions "
            f"(<=1 equation / <=5-min test each). Keep GOAL pure of workflow gates.\n{base_ctx}",
        ),
        (
            "boundary-auditor",
            f"{taste}Classify sub-problems by error regime (intrinsic_randomness vs "
            f"underdetermined_or_nonsmooth vs depth_limited) and identify confounding metrics/shortcuts.\n{base_ctx}",
        ),
        (
            "rival-decomposer",
            f"{taste}Propose competing hypotheses and simplest matched baselines so each leaf "
            f"has a crisp falsifier and four-state calibration criterion.\n{base_ctx}",
        ),
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        futs = [
            (r, ex.submit(rh.spawn, eff_h, p, cwd=cwd, model=eff_m, role=r, timeout=300, runner=runner))
            for r, p in specs
        ]
        workers = []
        for r, fut in futs:
            try:
                workers.append(fut.result())
            except Exception as exc:
                workers.append({"role": r, "ok": False, "text": "", "error": f"{type(exc).__name__}: {exc}"})
    if any(w.get("ok") for w in workers):
        schema_hint = (
            '{"parent": "<id or null>", "leaves": [{"id": "...", "statement": "...", '
            '"depends_on": [], "status": "open", '
            '"error_regime": "depth_limited|identifiability|randomness", "minimal_falsifier": "..."}]}'
        )
        worker_blocks = "\n\n".join(
            f"### {w['role']} (ok={w['ok']})\n{(w.get('text') or '')[:4000]}" for w in workers
        )
        synth_prompt = (
            f"{taste}Synthesize these 3 decomposition views into JSON with keys "
            f"{schema_hint}. Keep leaves minimal, orthogonal, and free of process gates.\n\n{worker_blocks}"
        )
        try:
            synth = rh.spawn(
                eff_h, synth_prompt, cwd=cwd, model=eff_m, role="synthesizer",
                tools="read", timeout=300, runner=runner,
            )
        except Exception as exc:
            synth = {"role": "synthesizer", "ok": False, "text": "", "error": f"{type(exc).__name__}: {exc}"}
    else:
        synth = {"role": "synthesizer", "ok": False, "text": "", "error": "all specialist split workers failed"}
    proposal = (
        synth.get("json")
        if isinstance(synth.get("json"), dict)
        else {"parent": prop_id or None, "leaves": [], "raw_summary": synth.get("text", "")}
    )
    prop_file, md_file = out_dir / "split_proposal.json", out_dir / "split_summary.md"
    prop_file.write_text(json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    md_file.write_text(synth.get("text") or "", encoding="utf-8", newline="\n")
    res = {
        "flow": "split",
        "harness": eff_h,
        "ok": any(w.get("ok") for w in workers) and bool(synth.get("ok")),
        "workers": workers,
        "synthesis": synth,
        "proposal": proposal,
        "files": [str(prop_file), str(md_file)],
    }
    (out_dir / "split_result.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return res


def split_goal_or_proposition(
    target: Path, *, prop_id: str = "", out_dir: Path, execute_pi: bool = False, model: str = "", runner=None,
) -> dict:
    """Split a GOAL.md (cold start) or stalled proposition in program.json into minimal falsifiable leaves."""
    target = Path(target)
    if not target.is_file():
        raise FileNotFoundError(f"split target not found: {target}")
    is_program = target.suffix.lower() == ".json"
    if is_program:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        if prop_id:
            prop = next(
                (p for p in (data.get("propositions") or []) if isinstance(p, dict) and str(p.get("id")) == prop_id),
                None,
            )
            if prop is None:
                raise ValueError(f"proposition {prop_id!r} not found in {target}")
            target_label = prop_id
            target_stmt = str(prop.get("statement") or prop.get("title") or prop.get("claim") or "")
            target_status = normalize_status(prop.get("status"))
        else:
            target_label, target_stmt, target_status = "NORTH_STAR", _extract_north_star_text(data), "open"
    else:
        raw_goal = target.read_text(encoding="utf-8-sig", errors="replace")
        target_label = prop_id or "GOAL"
        target_stmt = next(
            (ln.strip().lstrip("#>-* ") for ln in raw_goal.splitlines() if len(ln.strip().lstrip("#>-* ")) >= 8),
            target.name,
        )
        target_status = "open"

    out_dir.mkdir(parents=True, exist_ok=True)
    if execute_pi or runner is not None:
        res = _run_harness_split(target, prop_id=prop_id, out_dir=out_dir, model=model, runner=runner)
        return {
            "ok": bool(res.get("ok")),
            "mode": "harness",
            "harness": res.get("harness"),
            "id": target_label,
            "out_dir": str(out_dir),
            "proposal": res.get("proposal"),
            "files": res.get("files", []),
        }

    angles = [
        (
            "01_mechanism.md",
            "Angle 1: Minimal Load-Bearing Mechanism",
            "Strip to 1 scalar / 1 equation; isolate the smallest sub-proposition testable in <=5 min.",
        ),
        (
            "02_boundary.md",
            "Angle 2: Error Regime & Confounder Audit",
            "Separate intrinsic randomness, underdetermined/non-smooth wall, and compute-depth regime; audit leakage/metrics.",
        ),
        (
            "03_alternative.md",
            "Angle 3: Rival Hypothesis & Simplest Baseline",
            "Formulate the strongest competing explanation and matched baseline.",
        ),
    ]
    files = []
    for fn, title, prompt in angles:
        p = out_dir / fn
        p.write_text(
            f"# {title} ({target_label})\n\n"
            f"- Target: {target_stmt}\n"
            f"- Status: {target_status}\n"
            f"- Prompt: {prompt}\n",
            encoding="utf-8",
            newline="\n",
        )
        files.append(str(p))

    prefix = f"{prop_id}." if prop_id else "P"
    proposal = {
        "schema": "rds-split-proposal/v1",
        "source": str(target),
        "parent": prop_id or None,
        "target_statement": target_stmt,
        "leaves": [
            {
                "id": f"{prefix}1",
                "parent": prop_id or None,
                "status": "open",
                "angle": "mechanism",
                "statement": f"Isolate load-bearing mechanism for {target_label}",
                "minimal_falsifier": "<=5-min CPU counterexample or single-variable ablation",
                "error_regime": "depth_limited",
            },
            {
                "id": f"{prefix}2",
                "parent": prop_id or None,
                "status": "open",
                "angle": "boundary",
                "statement": f"Verify identifiability & metric cleanliness for {target_label}",
                "minimal_falsifier": "leakage/randomness/identifiability boundary probe",
                "error_regime": "identifiability_check",
            },
            {
                "id": f"{prefix}3",
                "parent": prop_id or None,
                "status": "open",
                "angle": "rival",
                "statement": f"Crucial contrast against strongest simple baseline for {target_label}",
                "minimal_falsifier": "matched-budget single-pass or zero-knob control",
                "error_regime": "depth_limited",
            },
        ],
    }
    prop_file = out_dir / "split_proposal.json"
    prop_file.write_text(json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    files.append(str(prop_file))
    return {"ok": True, "mode": "packet", "id": target_label, "out_dir": str(out_dir), "files": files, "proposal": proposal}


def decompose_proposition(
    path: Path, prop_id: str, out_dir: Path, *, execute_pi: bool = False, model: str = "", runner=None,
) -> dict:
    """Delegate proposition decomposition to `split_goal_or_proposition`."""
    return split_goal_or_proposition(path, prop_id=prop_id, out_dir=out_dir, execute_pi=execute_pi, model=model, runner=runner)


def _bundle_digest(payload_without_bundle: dict) -> str:
    blob = json.dumps(payload_without_bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def freeze_handoff(plan_path: Path, out_path: Path) -> dict:
    """Freeze a JSON plan/handoff with deterministic SHA-256 checksums of all referenced files."""
    plan_p = Path(plan_path).expanduser().resolve()
    out_p = Path(out_path).expanduser().resolve()
    raw = json.loads(plan_p.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        return {"ok": False, "errors": [f"handoff plan root must be a JSON object: {plan_p}"]}
    base = plan_p.parent
    out_dir = out_p.parent
    checksums: dict[str, str] = {}
    missing: list[str] = []
    for rel in (raw.get("files") or raw.get("artifacts") or []):
        rel_s = str(rel)
        rp = Path(rel_s)
        cand = rp.resolve() if rp.is_absolute() else (base / rp).resolve()
        if not cand.is_file():
            missing.append(rel_s)
            continue
        if rp.is_absolute():
            stored_key = rel_s
        elif out_dir == base:
            stored_key = rel_s
        else:
            try:
                stored_key = Path(os.path.relpath(cand, out_dir)).as_posix()
            except ValueError:
                stored_key = str(cand)
        checksums[stored_key] = hashlib.sha256(cand.read_bytes()).hexdigest()
    if missing:
        return {
            "ok": False,
            "errors": [f"missing handoff file(s): {', '.join(missing)}"],
            "missing": missing,
        }
    base_frozen = {k: v for k, v in raw.items() if k != "_bundle_sha256"}
    base_frozen["_frozen_sha256"] = checksums
    digest = _bundle_digest(base_frozen)
    frozen = {**base_frozen, "_bundle_sha256": digest}
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(frozen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {"ok": True, "out": str(out_p), "files_hashed": len(checksums), "bundle_sha256": digest}


def verify_handoff(frozen_path: Path) -> dict:
    """Verify frozen handoff bundle integrity (`_bundle_sha256`) and every hashed file's SHA-256."""
    fp = Path(frozen_path).expanduser().resolve()
    if not fp.is_file():
        return {"ok": False, "errors": [f"frozen handoff not found: {fp}"]}
    try:
        data = json.loads(fp.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return {"ok": False, "errors": [f"invalid JSON in {fp}: {exc}"]}
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["frozen handoff root must be a JSON object"]}
    errors: list[str] = []
    expected_bundle = data.get("_bundle_sha256")
    if not isinstance(expected_bundle, str) or not expected_bundle.strip():
        errors.append("missing `_bundle_sha256` digest in frozen handoff")
    else:
        body = {k: v for k, v in data.items() if k != "_bundle_sha256"}
        actual_bundle = _bundle_digest(body)
        if actual_bundle != expected_bundle.strip():
            errors.append(f"bundle sha256 mismatch: {actual_bundle} != {expected_bundle.strip()}")
    frozen_map = data.get("_frozen_sha256")
    if not isinstance(frozen_map, dict):
        errors.append("missing or invalid `_frozen_sha256` map in frozen handoff")
        frozen_map = {}
    base = fp.parent
    for rel, expected in frozen_map.items():
        p = Path(rel) if Path(rel).is_absolute() else (base / rel)
        if not p.is_file():
            errors.append(f"missing frozen file: {rel}")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            errors.append(f"sha256 drift in {rel}")
    return {"ok": not errors, "errors": errors}


def check_prior_art(card_path: Path) -> dict:
    """Verify an experiment note or spec records prior-art / literature evidence before burning GPU."""
    if not card_path.is_file():
        return {"ok": False, "errors": [f"file not found: {card_path}"]}
    txt = card_path.read_text(encoding="utf-8-sig", errors="replace")
    hits = _PRIOR_ART_RE.findall(txt)
    ok = len(hits) >= 1 and len(txt.strip()) >= 80
    return {"ok": ok, "hits": len(hits), "errors": [] if ok else [f"No prior-art / citation evidence found in {card_path.name}"]}


def run_cli(prog_mod: Any, argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw:
        if _THIS_DIR not in sys.path:
            sys.path.insert(0, _THIS_DIR)
        if raw[0] == "run":
            import run_fsm
            return run_fsm.main(raw[1:])
        if raw[0] in ("evolve", "handoff-check"):
            import belief_evolution
            return belief_evolution.main(raw)
    ap = argparse.ArgumentParser(
        description="Unified program validator, four-state calibrator, run_spec sealer, and GOAL/proposition splitter.",
        epilog=(
            "Additional subcommands:\n"
            "  run            3-state crash-safe experiment runtime FSM (seal|exec|start|finish|status|reap)\n"
            "  evolve         Non-destructive belief evolution edges (replaces|supplements|confirms|challenges)\n"
            "  handoff-check  4-column anti-fossilization handoff verifier"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_chk = sub.add_parser("check")
    p_chk.add_argument("program", type=Path)
    p_chk.add_argument("--root", type=Path, default=None)
    p_rol = sub.add_parser("rollup")
    p_rol.add_argument("program", type=Path)

    p_spl = sub.add_parser("split")
    p_spl.add_argument("target", type=Path, help="GOAL.md (cold start) or program.json")
    p_spl.add_argument("--id", default="", help="Optional proposition id inside program.json")
    p_spl.add_argument("--out-dir", type=Path, required=True)
    p_spl.add_argument("--execute-pi", action="store_true", help="Run 3-angle parallel harness split")
    p_spl.add_argument("--model", default="")

    p_dec = sub.add_parser("decompose")
    p_dec.add_argument("program", type=Path)
    p_dec.add_argument("--id", required=True)
    p_dec.add_argument("--out-dir", type=Path, required=True)
    p_dec.add_argument("--execute-pi", action="store_true")
    p_dec.add_argument("--model", default="")

    p_seal = sub.add_parser("seal-run")
    for flg, kw in (
        ("--out-dir", {"type": Path, "required": True}),
        ("--run-id", {"required": True}),
        ("--proposition", {"required": True}),
        ("--pass-line", {"required": True}),
        ("--falsify-line", {"required": True}),
        ("--command", {"default": ""}),
        ("--repo-root", {"type": Path, "default": None}),
        ("--proofline-ratio", {"type": float, "default": None}),
        ("--est-total-min", {"type": float, "default": None, "help": "Estimated run duration in minutes (triggers Proofline preflight at >=15m)"}),
        ("--eval-file", {"action": "append", "type": Path, "default": [], "help": "Evaluation script(s) hashed into sealed eval_hash"}),
        ("--goal-link", {"default": "", "help": "GOAL.md criterion/clause this run directly advances"}),
        ("--intent", {"choices": prog_mod.VALID_RUN_INTENTS, "default": "ceiling_lift", "help": "Run intent: ceiling_lift, diagnostic, or defensive_fix"}),
        ("--expected-lift", {"default": "", "help": "What advances GOAL.md if this run passes 100%"}),
        ("--degraded-from", {"default": "", "help": "Intended target/paradigm when run falls back to a legacy boundary"}),
        ("--stage", {"choices": prog_mod.VALID_EVAL_STAGES, "default": "", "help": "Evaluation stage: mechanism_isolation or system_integration"}),
    ):
        p_seal.add_argument(flg, **kw)

    p_align = sub.add_parser("align", help="Check north-star alignment, detect proxy drift, and surface formal Goal Revision Proposals.")
    p_align.add_argument("program", type=Path)
    p_align.add_argument("--goal", type=Path, default=None)
    p_align.add_argument("--runs-dir", type=Path, default=None)
    p_align.add_argument("--drift-window", type=int, default=2)
    p_vrun = sub.add_parser("verify-run")
    p_vrun.add_argument("target", type=Path)

    p_cal = sub.add_parser("calibrate")
    p_cal.add_argument("--met-pass-line", choices=("true", "false", "unknown"), default="unknown")
    cal_bool_flags = (
        "--hit-falsify-line", "--out-of-domain", "--ci-crosses-zero", "--underpowered",
        "--no-causal-probe", "--no-baseline", "--degraded-fallback", "--unmatched-stabilizers",
    )
    for flg in cal_bool_flags:
        p_cal.add_argument(flg, action="store_true")
    p_cal.add_argument("--run-spec", type=Path, default=None, help="Optional sealed run_spec.sealed.json (or run dir)")
    p_cal.add_argument("--degraded-from", default="", help="Intended target/paradigm when execution degraded")
    p_cal.add_argument("--stage", choices=prog_mod.VALID_EVAL_STAGES, default="", help="Evaluation stage: mechanism_isolation or system_integration")

    p_frz = sub.add_parser("freeze")
    p_frz.add_argument("plan", type=Path)
    p_frz.add_argument("--out", type=Path, required=True)
    p_ver = sub.add_parser("verify")
    p_ver.add_argument("frozen", type=Path)
    p_pa = sub.add_parser("prior-art")
    p_pa.add_argument("card", type=Path)

    args = ap.parse_args(raw)
    if args.cmd == "check":
        res = prog_mod.check_program(args.program, root=args.root)
    elif args.cmd == "rollup":
        res = {"ok": True, **prog_mod.rollup_propositions(prog_mod.load(args.program))}
    elif args.cmd == "split":
        res = prog_mod.split_goal_or_proposition(
            args.target, prop_id=args.id, out_dir=args.out_dir, execute_pi=args.execute_pi, model=args.model
        )
    elif args.cmd == "decompose":
        res = prog_mod.decompose_proposition(
            args.program, args.id, args.out_dir, execute_pi=args.execute_pi, model=args.model
        )
    elif args.cmd == "seal-run":
        res = prog_mod.seal_run_spec(
            args.out_dir, run_id=args.run_id, proposition=args.proposition, pass_line=args.pass_line,
            falsify_line=args.falsify_line, command=args.command, repo_root=args.repo_root,
            proofline_ratio=args.proofline_ratio, est_total_min=args.est_total_min, eval_files=args.eval_file or None,
            goal_link=args.goal_link, intent=args.intent, expected_lift=args.expected_lift,
            degraded_from=args.degraded_from, stage=args.stage,
        )
    elif args.cmd == "align":
        res = prog_mod.align_program(args.program, goal_path=args.goal, runs_dir=args.runs_dir, drift_window=args.drift_window)
    elif args.cmd == "verify-run":
        res = prog_mod.verify_run_spec(args.target)
    elif args.cmd == "calibrate":
        mp = None if args.met_pass_line == "unknown" else (args.met_pass_line == "true")
        try:
            res = prog_mod.calibrate_result(
                met_pass_line=mp, hit_falsify_line=args.hit_falsify_line, in_target_domain=not args.out_of_domain,
                ci_crosses_zero=args.ci_crosses_zero, underpowered=args.underpowered,
                causal_probe_ran=not args.no_causal_probe, baseline_compared=not args.no_baseline,
                run_spec=args.run_spec, degraded_fallback=args.degraded_fallback,
                degraded_from=args.degraded_from, unmatched_stabilizers=args.unmatched_stabilizers, stage=args.stage,
            )
        except ValueError as exc:
            res = {"ok": False, "errors": [str(exc)]}
    elif args.cmd == "freeze":
        res = prog_mod.freeze_handoff(args.plan, args.out)
    elif args.cmd == "verify":
        res = prog_mod.verify_handoff(args.frozen)
    else:
        res = prog_mod.check_prior_art(args.card)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1
