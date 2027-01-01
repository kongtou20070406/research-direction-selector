"""Upstream method-unity & Lakatos theory-elevation blind audits + 0-token drift scanner.

Balances RDS upstream research quality alongside downstream paper expression:
  1. `scan_upstream_drift`: 0-token detector for `PATCHWORK_BLOAT` (flag sprawl in model `forward()`),
     `BAROQUE_THEORY_DRIFT` (consecutive theory/Lean edits without empirical checks), and
     `ZERO_FALSIFICATION_SMELL` (5+ hypotheses with zero falsified entries), plus periodic
     anti-local-minimum reflection nudges (`build_reflection_nudge`).
  2. `rds review --mode method-audit` (`/unify`): isolated blind audit of mechanism unity,
     patchwork tax (cut candidates), structural gaps + 5-min falsification probes, and scale cost.
  3. `rds review --mode theory-audit` (`/lakatos`): isolated blind mathematician audit enforcing
     minimal counterexamples first, higher-order object elevation, ruthless lemma pruning, and
     return to empirical checks.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import hashlib
import importlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_paper_advisor as _rpa  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402
import rds_workspace  # noqa: E402
import rds_zero_to_one as _rz1  # noqa: E402

METHOD_VERDICTS = (
    "CLEAN_CORE",
    "AMPUTATE_PATCHES",
    "ELEVATE_MECHANISM",
    "RUN_DECISIVE_PROBE",
    "FUNDAMENTAL_CEILING",
)
THEORY_VERDICTS = (
    "OBJECT_SOUND",
    "REFINE_HYPOTHESES",
    "ELEVATE_OBJECT_AND_PRUNE",
    "REFUTED_BY_COUNTEREXAMPLE",
)
DECISION_VERDICTS = (
    "AUTONOMOUS_EXECUTE",
    "PROBE_FIRST_THEN_DECIDE",
    "REJECT_POOR_DECISION",
    "ESCALATE_PARETO_FORK",
)

_SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist",
    "archive", "scratch", "tests", ".gate_cache", ".pytest_cache", "reviews", "review_out",
})
_SWITCH_FLAG_RE = re.compile(r"\b(?:use|enable|with|aux|add|disable|use_legacy|patch)_[a-z][a-z0-9_]{1,28}\b")
_THEORY_FILE_RE = re.compile(r"(?:\.lean$|(?:theory|proof|formula|conjecture|theorem|lemma|math_closure).*\.md$)", re.I)
_EMPIRICAL_FILE_RE = re.compile(r"(?:^results\.json$|(?:report|eval|metrics|summary|benchmark|probe).*\.json$)", re.I)
_LEAN_DECL_RE = re.compile(
    r"^\s*(?:private\s+|protected\s+)?(?:theorem|lemma|proposition|def|structure|class|inductive|axiom)\s+[^\n]{1,180}",
    re.M,
)
_FALSIFIED_CUE_RE = re.compile(
    r"\b(?:falsified|refuted|dead\s+end|kill(?:ed)?|failed|negative\s+result|honest\s+boundar(?:y|ies)|limitation)\b|"
    r"证伪|死胡同|诚实边界|失败|否定|止损",
    re.I,
)
_HUMAN_SCHEDULE_EXCUSE_RE = re.compile(
    r"\b(?:phase\s*[12]\s*(?:mvp|shim|only|patch)|(?:for|in|to|next)\s+sprint\s*\d*\b|sprint\s*\d+\s*(?:mvp|backlog|plan|scope)|"
    r"(?:roadmap|schedule|rollout|milestone)\s*[:,-]?\s*(?:week|month)\s*\d+|(?:week|month)\s*\d+\s*[:,-]\s*(?:mvp|shim|patch|ship|defer)|"
    r"defer(?:red|ring)?\s+(?:[\w-]+\s+){0,5}to\s+(?:v2|future\s+work|next\s+(?:week|sprint|month|phase)|phase\s*[23]|(?:week|month)\s*\d+)|"
    r"too\s+(?:much|high|heavy)\s+(?:[\w-]+\s+)?(?:engineering|coding|implementation|refactoring|formalization|rewrite)\s+(?:effort|work|workload|time|cost)|"
    r"human\s+(?:timeline|schedule|calendar|workdays?|man-?(?:days?|weeks?|months?|hours?)))\b|"
    r"(?:(?:第[一二12]周|本期|一期)\s*先(?:做|打|上|交)|(?:下周|下个月|二期|下一?阶段)\s*再(?:补|做|改|推|重构)|分[两三23]期(?:推进|实施|落地)|"
    r"先(?:做|打)(?:过渡版|过渡补丁|临时补丁|简化版)|留(?:作|到|给)(?:后续工作|未来工作|二期|下阶段|下一版)|"
    r"(?:改码|重构|代码|实现|形式化|重写)(?:的)?(?:工程量|工作量|工期)(?:太大|过高|太重)|按?(?:人类|人工)(?:工期|排期|日历|人天|人周))",
    re.I,
)
_MAX_SCAN_FILES = 60
_MAX_BUNDLE_CHARS = 95_000


def _load_pw(stem: str):
    pw_dir = REPO_ROOT / "skills" / "paper-write" / "scripts"
    if str(pw_dir) not in sys.path:
        sys.path.insert(0, str(pw_dir))
    return importlib.import_module(stem)


def _one_line(val: Any, lim: int = 180) -> str:
    s = " ".join(str("" if val is None else val).splitlines()).strip()
    return s if len(s) <= lim else s[: max(1, lim - 1)].rstrip() + "…"


def _strict_str(val: Any, *, lim: int = 600, required: bool = True) -> tuple[bool, str]:
    if val is None and not required:
        return True, ""
    if not isinstance(val, str):
        return False, ""
    s = _one_line(val, lim)
    return (False, "") if (required and not s) else (True, s)


def _iter_safe_files(root: Path, *, max_depth: int = 4, max_files: int = _MAX_SCAN_FILES) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        depth = len(cur.parts) - base_depth
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in _SKIP_DIRS and not d.startswith(".") and depth < max_depth and not _rpa._is_reparse_or_link(cur / d)
        )
        for fn in sorted(filenames):
            p = cur / fn
            if _rpa._is_reparse_or_link(p):
                continue
            out.append(p)
            if len(out) >= max_files:
                return out
    return out


def _count_model_switches(py_path: Path) -> list[str]:
    """Count distinct optional `use_*/enable_*/with_*/aux_*` switches inside model `forward`/`__init__`."""
    try:
        raw = py_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    if len(raw) > 256_000 or ("def forward" not in raw and "nn.Module" not in raw):
        return []
    flags: set[str] = set()
    try:
        tree = ast.parse(raw)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in ("forward", "__init__"):
                seg = ast.get_source_segment(raw, node) or ""
                flags.update(_SWITCH_FLAG_RE.findall(seg))
    except SyntaxError:
        flags.update(_SWITCH_FLAG_RE.findall(raw))
    return sorted(flags)


def scan_upstream_drift(project_root: Path, *, now: float | None = None) -> dict[str, Any]:
    """Zero-token scan for upstream method patchwork, baroque theory drift & zero-falsification smell."""
    root = Path(project_root).resolve()
    now_ts = time.time() if now is None else float(now)
    patchwork_files: list[dict[str, Any]] = []
    recent_theory: list[tuple[float, str]] = []
    latest_emp_mtime: float = 0.0
    latest_emp_path: str = ""

    # 1. Model code patchwork flag sprawl (`reference/`, `models/`, `engine/`, `src/`, `scripts/`)
    code_dirs = [d for name in ("reference", "models", "engine", "src", "scripts") if (d := root / name).is_dir()]
    for sub in sorted(root.iterdir()) if root.is_dir() else []:
        if sub.is_dir() and sub.name not in _SKIP_DIRS and not sub.name.startswith("."):
            for inner in ("reference", "models", "engine"):
                if (cand := sub / inner).is_dir() and cand not in code_dirs:
                    code_dirs.append(cand)
    seen_py: set[Path] = set()
    for cdir in code_dirs[:6]:
        for p in _iter_safe_files(cdir, max_depth=3, max_files=40):
            if p.suffix.lower() != ".py" or p in seen_py:
                continue
            seen_py.add(p)
            sw = _count_model_switches(p)
            if len(sw) >= 6:
                rel = p.relative_to(root).as_posix()
                patchwork_files.append({"file": rel, "flag_count": len(sw), "sample_flags": sw[:6]})

    # 2. Theory vs empirical mtime balance (von Neumann guard)
    scan_roots = [root] + [d for name in ("research_outputs", "experiments", "ledger", "theory", "docs") if (d := root / name).is_dir()]
    seen_all: set[Path] = set()
    for sroot in scan_roots:
        depth = 1 if sroot == root else 3
        for p in _iter_safe_files(sroot, max_depth=depth, max_files=80):
            if p in seen_all:
                continue
            seen_all.add(p)
            try:
                mt = p.stat().st_mtime
            except OSError:
                continue
            rel = p.relative_to(root).as_posix()
            if _THEORY_FILE_RE.search(rel) and (now_ts - mt) <= 72 * 3600:
                recent_theory.append((mt, rel))
            elif _EMPIRICAL_FILE_RE.search(p.name) and mt > latest_emp_mtime:
                latest_emp_mtime = mt
                latest_emp_path = rel

    import rds_toolkits as _rtk
    prof_info = _rtk.infer_project_profile(root)
    recent_theory.sort(reverse=True)
    newer_theory = [rel for mt, rel in recent_theory if mt > latest_emp_mtime]
    baroque_triggered = len(newer_theory) >= 4 and not prof_info.get("exempt_baroque_theory_drift")
    emp_age_h = round((now_ts - latest_emp_mtime) / 3600.0, 1) if latest_emp_mtime > 0 else None

    # 3. Zero-falsification confirmation-bias smell
    zero_falsif = False
    hyp_count = 0
    prog_p = root / "program.json"
    if prog_p.is_file():
        try:
            pobj = json.loads(prog_p.read_text(encoding="utf-8-sig"))
            props = pobj.get("propositions") if isinstance(pobj, dict) else []
            if isinstance(props, list) and len(props) >= 5:
                hyp_count = len(props)
                falsif = sum(1 for pr in props if isinstance(pr, dict) and str(pr.get("status", "")).lower() == "falsified")
                nb_has_falsif = any(
                    (root / fn).is_file() and _FALSIFIED_CUE_RE.search((root / fn).read_text(encoding="utf-8-sig", errors="replace"))
                    for fn in ("NOTEBOOK.md", "BELIEFS.md")
                )
                zero_falsif = (falsif == 0) and not nb_has_falsif
        except (OSError, ValueError):
            pass
    elif (nb_p := root / "NOTEBOOK.md").is_file():
        nb_txt = nb_p.read_text(encoding="utf-8-sig", errors="replace")
        bullets = [ln for ln in nb_txt.splitlines() if ln.strip().startswith("- ")]
        if len(bullets) >= 6 and not _FALSIFIED_CUE_RE.search(nb_txt):
            hyp_count = len(bullets)
            zero_falsif = True

    signals: list[str] = []
    if patchwork_files:
        top = sorted(patchwork_files, key=lambda x: -x["flag_count"])[0]
        signals.append(
            f"[PATCHWORK_BLOAT] {top['file']} packs {top['flag_count']} optional switches "
            f"({', '.join(top['sample_flags'][:4])}); run `/unify` (`rds review --mode method-audit`) to cut non-load-bearing patches"
        )
    if baroque_triggered:
        age_s = f", latest empirical receipt {emp_age_h}h old" if emp_age_h is not None else ", no empirical receipt found"
        signals.append(
            f"[BAROQUE_THEORY_DRIFT] {len(newer_theory)} recent theory/Lean files newer than empirical results{age_s}; "
            "run `/lakatos` (`rds review --mode theory-audit`) or ground with a 5-min numerical counterexample"
        )
    if zero_falsif:
        signals.append(
            f"[ZERO_FALSIFICATION_SMELL] {hyp_count} active hypotheses/items with 0 recorded falsifications or failure boundaries; "
            "run a decisive refutation probe or `/unify`"
        )
    sig_hash = hashlib.sha256("\n".join(signals).encode("utf-8")).hexdigest()[:12] if signals else ""
    return {
        "project_root": str(root),
        "patchwork_files": patchwork_files,
        "baroque_theory_drift": {
            "triggered": baroque_triggered,
            "recent_theory_count": len(newer_theory),
            "latest_empirical_path": latest_emp_path,
            "latest_empirical_age_h": emp_age_h,
            "theory_files": newer_theory[:6],
        },
        "zero_falsification_smell": {"triggered": zero_falsif, "hypothesis_count": hyp_count},
        "signals": signals,
        "drift_sig": sig_hash,
    }


def build_reflection_nudge(
    turn_count: int,
    elapsed_min: float,
    *,
    drift_signals: list[str] | None = None,
    min_turns: int = 12,
    min_elapsed_min: float = 30.0,
) -> str:
    """Emit a 1-line anti-local-minimum pull-back cue after long exploration without blocking momentum."""
    if turn_count < min_turns or elapsed_min < min_elapsed_min:
        return ""
    extra = f" Active drift: {len(drift_signals)}." if drift_signals else ""
    return (
        f"[防局部凹部反思 · {turn_count}轮/{int(elapsed_min)}min]{extra} "
        "停 30 秒自查：当前在解哪条最简统一规律？前置充分性拷问与极值/微反例反杀做过没？"
        "连卡两轮禁叠局部补丁或按人类工期缩手，改做角色解耦/升维换对象；"
        "凡 >=2 个可解耦模块/引理/消融切片，默认开 rds swarm 多代理并发（关键路径 max(t_i)），0-GPU 可逆升维直接执行。"
    )


def evaluate_decision(
    summary: str,
    *,
    chosen_kind: str = "elevate_proof",
    alternative_kind: str = "none",
    elevation_available: bool = False,
    gpu_minutes: float = 0.0,
    cpu_probe_minutes: float = 0.0,
    subtasks: int = 1,
    parallel_workers: int = 1,
    max_subtask_minutes: float = 0.0,
    rationale: str = "",
    human_schedule_deferral: bool = False,
    deadline_freeze: bool = False,
    probed_yet: bool = True,
    reversible: bool = True,
    has_primary_evidence: bool = True,
    falsification_line: str = "",
    ab_poll: bool = False,
    changes_goal_or_sampling: bool = False,
    deletes_prose_or_verified_component: bool = False,
    consecutive_failures: int = 0,
) -> dict[str, Any]:
    """Zero-token 4-gate decision quality & post-human parallel critical-path triage."""
    ck, ak = (chosen_kind or "elevate_proof").strip().lower(), (alternative_kind or "none").strip().lower()
    fline = " ".join((falsification_line or "").split()).strip()
    n_sub, req_workers = max(1, int(subtasks)), max(1, int(parallel_workers))
    eff_workers = min(8, n_sub, req_workers) if (n_sub >= 2 and req_workers >= 2) else min(8, max(n_sub, req_workers))
    gpu_min = float(gpu_minutes) if (0.0 < float(gpu_minutes) < 1e9) else 0.0
    serial_min = float(cpu_probe_minutes) if (0.0 < float(cpu_probe_minutes) < 1e9) else 0.0
    span_floor = float(max_subtask_minutes) if (0.0 < float(max_subtask_minutes) < 1e9) else 0.0
    crit_min = round(max(span_floor, serial_min / eff_workers), 2) if (serial_min > 0.0 or span_floor > 0.0) else 0.0
    recommend_fanout = bool(n_sub >= 2 or (gpu_min == 0.0 and serial_min > 15.0 and req_workers <= 1))
    suggested_workers = eff_workers if eff_workers >= 2 else (min(6, max(2, int(round(serial_min / 12.0)))) if recommend_fanout else 1)
    projected_span_min = round(max(span_floor, serial_min / suggested_workers), 2) if (serial_min > 0.0 or span_floor > 0.0) else 0.0

    pareto_reasons: list[str] = []
    if changes_goal_or_sampling:
        pareto_reasons.append("changes_goal_or_sampling")
    if deletes_prose_or_verified_component:
        pareto_reasons.append("deletes_prose_or_verified_component")
    if gpu_min >= 15.0 or ck == "gpu_training":
        pareto_reasons.append(f"gpu_budget_{gpu_min:g}m")
    if int(consecutive_failures) >= 2:
        pareto_reasons.append(f"consecutive_failures_{int(consecutive_failures)}")
    if ak == "pareto_thesis" or ck == "pareto_choice":
        pareto_reasons.append("non_dominated_thesis_fork")
    if not reversible:
        pareto_reasons.append("irreversible_action")
    is_pareto = bool(pareto_reasons)

    quality_errors: list[str] = []
    has_sched_excuse = bool(human_schedule_deferral or _HUMAN_SCHEDULE_EXCUSE_RE.search(f"{summary or ''} {rationale or ''}"))
    if not deadline_freeze and gpu_min < 15.0 and ck != "gpu_training" and has_sched_excuse:
        quality_errors.append(
            "HUMAN_SCHEDULE_DEFERRAL: never price 0-GPU code/proof work by human calendar (days/weeks/Phase-2 backlog) "
            "or single-agent serial sum; fan out concurrent swarm workers (critical-path max(t_i)) and build the complete solution now"
        )
    cheap_elevation = (not deadline_freeze) and (elevation_available or (gpu_min == 0.0 and 0.0 < crit_min <= 20.0))
    if ck in ("narrow_caveat", "patch_flag") and cheap_elevation:
        quality_errors.append(
            "DOMINATED_BY_ELEVATION: do not pick `narrow` prose caveats or boolean patch flags when a <=20m critical-path 0-GPU proof/probe elevation exists"
        )
    if ab_poll and not is_pareto and (
        ak in ("narrow_caveat", "patch_flag", "idle_wait")
        or ck in ("elevate_proof", "simplify_mechanism", "cpu_probe", "refactor", "candidate_stage")
    ):
        quality_errors.append(
            "STRAWMAN_AB_POLL: 0-GPU reversible upgrade/probe strictly dominates a flawed/hedged/idle alternative; decide & execute directly instead of polling the human"
        )
    needs_probe_first = bool(not is_pareto and 0.0 < crit_min <= 15.0 and not probed_yet)
    if not is_pareto and not needs_probe_first:
        if not has_primary_evidence:
            quality_errors.append(
                "UNGROUNDED_PRIMARY_TRUTH: inspect actual `forward()`, `RESULTS.json`, or run a <=5m counterexample probe before committing"
            )
        if not fline:
            quality_errors.append(
                "MISSING_FALSIFICATION_LINE: attach an explicit verification/rollback criterion to every autonomous decision"
            )

    fanout_suffix = (
        f" Fan out {suggested_workers} concurrent workers via `rds swarm --harness auto` "
        f"(Canonical IR + disjoint write_scope; critical-path ~{projected_span_min:g}m vs {serial_min:g}m serial)."
        if recommend_fanout and suggested_workers >= 2
        else ""
    )
    if quality_errors:
        verdict = "REJECT_POOR_DECISION"
        action = "Upgrade decision quality: drop human-schedule deferral, strawman A/B, or lazy caveat, bind a falsification line, and execute directly." + fanout_suffix
    elif is_pareto:
        verdict = "ESCALATE_PARETO_FORK"
        action = "Present symmetric non-dominated Pareto A/B options (tech lever, parallel critical-path + GPU cost, falsification line) for human choice."
    elif needs_probe_first:
        verdict = "PROBE_FIRST_THEN_DECIDE"
        action = f"Run the ~{crit_min:g}m critical-path 0-GPU probe/counterexample check FIRST, then commit from measured evidence without polling human." + fanout_suffix
    else:
        verdict = "AUTONOMOUS_EXECUTE"
        action = f"Execute directly and verify against `{fline}` (auto-rollback on regression; do not pause for permission)." + fanout_suffix

    return {
        "summary": " ".join((summary or "").split()).strip(),
        "verdict": verdict,
        "quality_ok": not quality_errors,
        "quality_errors": quality_errors,
        "pareto_reasons": pareto_reasons,
        "chosen_kind": ck,
        "alternative_kind": ak,
        "falsification_line": fline,
        "parallel_plan": {
            "subtasks": n_sub, "effective_workers": eff_workers, "suggested_workers": suggested_workers,
            "serial_minutes": serial_min, "critical_path_minutes": crit_min,
            "projected_span_minutes": projected_span_min, "recommend_swarm_fanout": recommend_fanout,
        },
        "zero_to_one_pivot": _rz1.build_stall_pivot_pack(f"consecutive_failures_{int(consecutive_failures)}") if int(consecutive_failures) >= 2 else None,
        "recommended_action": action,
    }


def _read_scrubbed(path: Path, max_chars: int) -> str:
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    clean_b, _ = _rpa.scrub_sensitive_bytes(raw, is_json=(path.suffix.lower() == ".json"))
    txt = clean_b.decode("utf-8-sig", errors="replace")
    if path.suffix.lower() == ".lean" and len(txt) > 6_000:
        decls = _LEAN_DECL_RE.findall(txt)
        if decls:
            txt = f"-- [Lean declarations extracted: {len(decls)}]\n" + "\n".join(decls[:120])
    return txt[:max_chars] + ("\n[TRUNCATED]" if len(txt) > max_chars else "")


def collect_method_bundle(target: Path, *, code_path: Path | None = None) -> tuple[str, dict[str, Any]]:
    """Collect a bounded, secret-scrubbed evidence bundle for upstream method-unity auditing."""
    resolved = target.expanduser().resolve()
    root = rds_workspace.find_project_root(resolved if resolved.is_dir() else resolved.parent)
    drift = scan_upstream_drift(root)
    sections: list[str] = []
    files_used: list[str] = []

    def _add(label: str, p: Path, lim: int) -> None:
        if not p.is_file() or _rpa._is_reparse_or_link(p):
            return
        txt = _read_scrubbed(p, lim)
        if txt.strip():
            sections.append(f"=== {label} ({p.name}) ===\n{txt}")
            files_used.append(p.name)

    for fn, lim in (("GOAL.md", 6_000), ("NOTEBOOK.md", 12_000), ("BELIEFS.md", 8_000), ("STATUS.md", 10_000)):
        _add(fn, root / fn, lim)
    if (root / "program.json").is_file():
        _add("program.json", root / "program.json", 8_000)
    if (root / "RESULTS.json").is_file():
        _add("RESULTS.json", root / "RESULTS.json", 8_000)

    if resolved.is_file() and resolved.name not in files_used:
        _add("TARGET", resolved, 18_000)

    # Core architecture / forward() code files
    code_cands: list[Path] = []
    if code_path is not None:
        cp = code_path.expanduser().resolve()
        code_cands = [cp] if cp.is_file() else [p for p in _iter_safe_files(cp, max_depth=3, max_files=20) if p.suffix == ".py"]
    elif resolved.is_file() and resolved.suffix == ".py":
        code_cands = [resolved]
    else:
        for pf in drift["patchwork_files"][:3]:
            code_cands.append(root / pf["file"])
        for sub in ("reference", "models", "engine", "src"):
            if (d := root / sub).is_dir():
                for p in _iter_safe_files(d, max_depth=2, max_files=12):
                    if p.suffix == ".py" and p not in code_cands:
                        code_cands.append(p)
    for p in code_cands[:4]:
        _add(f"CODE:{p.name}", p, 12_000)

    if drift["signals"]:
        sections.insert(0, "=== 0-TOKEN UPSTREAM DRIFT SIGNALS ===\n" + "\n".join(drift["signals"]))
    bundle = "\n\n".join(sections)[:_MAX_BUNDLE_CHARS]
    return bundle, {"project_root": str(root), "files_used": files_used, "drift": drift}


def collect_theory_bundle(target: Path) -> tuple[str, dict[str, Any]]:
    """Collect a bounded, secret-scrubbed theory bundle (memos, LaTeX, Lean declarations + drift)."""
    resolved = target.expanduser().resolve()
    root = rds_workspace.find_project_root(resolved if resolved.is_dir() else resolved.parent)
    drift = scan_upstream_drift(root)
    sections: list[str] = []
    files_used: list[str] = []

    if resolved.is_file():
        txt = _read_scrubbed(resolved, 48_000)
        if txt.strip():
            sections.append(f"=== TARGET THEORY ({resolved.name}) ===\n{txt}")
            files_used.append(resolved.name)
    elif resolved.is_dir():
        cands = [
            p for p in _iter_safe_files(resolved, max_depth=3, max_files=40)
            if p.suffix.lower() in (".md", ".tex", ".lean")
        ]
        cands.sort(key=lambda p: (0 if p.suffix == ".md" else (1 if p.suffix == ".tex" else 2), p.name))
        for p in cands[:8]:
            txt = _read_scrubbed(p, 12_000)
            if txt.strip():
                sections.append(f"=== {p.relative_to(resolved).as_posix()} ===\n{txt}")
                files_used.append(p.name)

    for fn, lim in (("GOAL.md", 4_000), ("NOTEBOOK.md", 8_000)):
        p = root / fn
        if p.is_file() and p.name not in files_used:
            txt = _read_scrubbed(p, lim)
            if txt.strip():
                sections.append(f"=== CONTEXT:{fn} ===\n{txt}")
                files_used.append(fn)
    if drift["signals"]:
        sections.insert(0, "=== 0-TOKEN UPSTREAM DRIFT SIGNALS ===\n" + "\n".join(drift["signals"]))
    bundle = "\n\n".join(sections)[:_MAX_BUNDLE_CHARS]
    return bundle, {"project_root": str(root), "files_used": files_used, "drift": drift}


def build_method_audit_prompt(bundle: str, *, focus: str = "") -> str:
    """Build isolated blind method-unity & subtraction audit prompt."""
    taste_core = rds_taste.extract_clinical_core(rds_taste.load_taste_text(), max_chars=900)
    fl = f"Extra author focus: {focus}\n" if focus else ""
    return (
        "You are an adversarial Principal ML Research Scientist performing a blind METHOD UNITY & SUBTRACTION AUDIT.\n"
        "Papers are only an expression outlet—ignore prose polish and audit ONLY the method, architecture, training recipe, "
        "and empirical bottlenecks themselves. Be brutally honest (Popper/Feynman/Einstein).\n"
        "Post-human schedule & concurrency rule: NEVER discount a clean unification or full refactor due to human calendar time "
        "('weeks of coding') or single-agent serial effort; assume K-way concurrent coding agents (wall-clock = critical-path max(t_i)) "
        "and judge strictly by mechanism simplicity, physical GPU/VRAM cost, and falsifiable validity.\n"
        f"{taste_core}\n{_rz1.format_audit_rubric('method')}\n\n"
        "Interrogate all 5 axes strictly from the evidence below:\n"
        "1. `patchwork_tax`: List every auxiliary head, gate, optional switch, or special-case stabilizer. Identify which "
        "components look decorative or optimization-only (likely <1% drop on paired 95% CI if cut) and propose concrete cuts.\n"
        "2. `object_level`: Are we patching symptoms at one abstraction level too low instead of unifying the core mechanism?\n"
        "3. `hard_gap_diagnosis`: For every still-lagging benchmark or failure boundary, diagnose recipe noise vs structural "
        "ceiling, and specify ONE <=5-minute falsification probe with an explicit pass/falsify threshold.\n"
        "4. `scale_and_baseline`: Name the cleanest single-change minimal core to keep, and check whether memory/KV/FLOPs "
        "gains survive 5-10x scaling.\n"
        "5. `terminology_rosetta`: Flag any homemade buzzword, coined metaphorical compound noun, or ad-hoc letter/calligraphic "
        "class code whose underlying mechanism already has a canonical textbook name in ML, dynamical systems, control/system-ID, "
        "optimization, or circuit/signal theory, and map each to its standard name + citation in `terminology_replacements` (`[]` if clean).\n"
        f"{fl}Return STRICT JSON only:\n"
        '{"verdict": "CLEAN_CORE|AMPUTATE_PATCHES|ELEVATE_MECHANISM|RUN_DECISIVE_PROBE|FUNDAMENTAL_CEILING", '
        '"summary": "1-2 sentence clinical verdict on the method itself", '
        '"core_mechanism_1sent": "1-sentence irreducible mechanism without buzzwords", '
        '"amputate_candidates": [{"component": "...", "evidence": "...", "expected_loss_if_cut": "...", "ablation_check": "..."}], '
        '"structural_gaps": [{"gap": "...", "diagnosis": "recipe_noise|structural_ceiling|confounded", '
        '"five_min_probe": "...", "falsify_line": "..."}], '
        '"unification_move": "single concrete architectural/algorithmic simplification or empty if none", '
        '"keep_minimal_core": ["essential load-bearing piece"], '
        '"scale_risk": "honest 5-10x hardware/memory/throughput risk", '
        '"terminology_replacements": [{"coined": "...", "canonical": "...", "discipline_citation": "..."}]}\n\n'
        f"--- PROJECT EVIDENCE BUNDLE ---\n{bundle}\n--- END BUNDLE ---"
    )


def build_theory_audit_prompt(bundle: str, *, focus: str = "") -> str:
    """Build isolated blind mathematician Lakatos + Grothendieck + von Neumann audit prompt."""
    fl = f"Extra author focus: {focus}\n" if focus else ""
    return (
        "You are a sharp adversarial Mathematician performing a blind LAKATOS & OBJECT-ELEVATION THEORY AUDIT.\n"
        "Ignore LaTeX formatting and audit ONLY the mathematical object, hypotheses, counterexamples, and scope.\n"
        "Post-human schedule & concurrency rule: NEVER discount an elevated canonical object or full proof rewrite due to human "
        "calendar effort ('weeks of proving/formalization'); assume K-way concurrent proving/Lean agents (critical-path max(t_i)) "
        "and judge strictly by mathematical truth, minimal counterexamples, and simplicity.\n"
        f"{_rz1.format_audit_rubric('theory')}\n"
        "Enforce 5 ruthless standards (Hilbert / Lakatos / Grothendieck / von Neumann / Thurston):\n"
        "1. `counterexamples_first`: Before trusting any proof, try to break each headline claim on a tiny concrete object "
        "(4 points, 2x2 matrix, degenerate case, smooth bump, hidden-coordinate or non-normal counterexample). Distinguish "
        "a `proof_counterexample` (missing hypothesis) from a `claim_counterexample` (statement false).\n"
        "2. `object_elevation`: Check whether the draft mistakes a low-level local computation interface (e.g., first-order "
        "derivatives/triples) for the canonical mathematical object. Propose the higher-order unifying object if 3+ "
        "theorems are actually fragmented views of one structure.\n"
        "3. `surgical_cuts`: List tangential lemmas, extensions, or baroque side branches to delete completely from the "
        "main line (never treat raw Lean theorem count as a proxy for mathematical depth).\n"
        "4. `empirical_return`: Specify the next concrete numerical/checkpoint verification to prevent baroque drift, "
        "and state clearly what the theory does NOT prove.\n"
        "5. `canonical_terminology_rosetta`: Flag EVERY homemade buzzword, coined metaphorical noun (e.g., 'fold wall', "
        "'gauge blindness', 'parasitic latch'), coined operator parenthetical, or ad-hoc calligraphic taxonomy class "
        "(`\\mathcal{U}_0 / \\mathcal{U}_{>0} / \\mathcal{U}_\\infty`) that already has a canonical textbook name in ML, "
        "dynamical systems, control/system identification, optimization, or circuit/signal theory, and map each to its "
        "exact standard term + primary citation in `terminology_replacements` (`[]` if terminology is already canonical).\n"
        f"{fl}Return STRICT JSON only:\n"
        '{"verdict": "OBJECT_SOUND|REFINE_HYPOTHESES|ELEVATE_OBJECT_AND_PRUNE|REFUTED_BY_COUNTEREXAMPLE", '
        '"summary": "1-2 sentence mathematical verdict", '
        '"canonical_object_diagnosis": "is the current mathematical object at the right abstraction level and why", '
        '"higher_order_proposal": "concrete elevated object/unification if needed, or \'current object is canonical\'", '
        '"counterexamples": [{"target_claim": "...", "kind": "proof_counterexample|claim_counterexample|scope_boundary", '
        '"minimal_witness": "...", "impact": "..."}], '
        '"cut_from_main": [{"item": "...", "why_cut": "..."}], '
        '"terminology_replacements": [{"coined": "...", "canonical": "...", "discipline_citation": "..."}], '
        '"next_empirical_check": "cheapest numerical or checkpoint test to validate/refute the core prediction", '
        '"does_not_prove": ["explicit non-claim boundary"]}\n\n'
        f"--- THEORY EVIDENCE BUNDLE ---\n{bundle}\n--- END BUNDLE ---"
    )


def _parse_term_replacements(raw: Any) -> tuple[bool, list[dict[str, str]], str]:
    if raw is None:
        return True, [], ""
    if not isinstance(raw, list):
        return False, [], "`terminology_replacements` must be a list when provided"
    out: list[dict[str, str]] = []
    for idx, it in enumerate(raw[:10], 1):
        if not isinstance(it, dict):
            return False, [], f"malformed `terminology_replacements[{idx}]`"
        ok1, coined = _strict_str(it.get("coined"), lim=160)
        ok2, canon = _strict_str(it.get("canonical"), lim=200)
        ok3, cit = _strict_str(it.get("discipline_citation"), lim=200, required=False)
        if not (ok1 and ok2 and ok3):
            return False, [], f"incomplete `terminology_replacements[{idx}]`"
        out.append({"coined": coined, "canonical": canon, "discipline_citation": cit})
    return True, out, ""


def validate_method_audit_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    """Fail-closed validation for `--mode method-audit` JSON payload."""
    if not isinstance(parsed, dict):
        return False, {}, "method-audit response is not a JSON object"
    raw_v = parsed.get("verdict")
    if not isinstance(raw_v, str) or (verdict := raw_v.strip().upper()) not in METHOD_VERDICTS:
        return False, {}, f"invalid `verdict`: {raw_v!r}"
    ok_s, summary = _strict_str(parsed.get("summary"), lim=800)
    ok_c, core = _strict_str(parsed.get("core_mechanism_1sent"), lim=500)
    ok_u, unify = _strict_str(parsed.get("unification_move"), lim=600, required=False)
    ok_r, srisk = _strict_str(parsed.get("scale_risk"), lim=500)
    if not (ok_s and ok_c and ok_u and ok_r):
        return False, {}, "missing required string field (`summary`, `core_mechanism_1sent`, `scale_risk`)"
    raw_amp, raw_gaps, raw_keep = parsed.get("amputate_candidates"), parsed.get("structural_gaps"), parsed.get("keep_minimal_core")
    if not isinstance(raw_amp, list) or not isinstance(raw_gaps, list) or not isinstance(raw_keep, list):
        return False, {}, "`amputate_candidates`, `structural_gaps`, and `keep_minimal_core` must be lists"
    amps: list[dict[str, str]] = []
    for idx, it in enumerate(raw_amp[:8], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `amputate_candidates[{idx}]`"
        ok1, comp = _strict_str(it.get("component"), lim=200)
        ok2, ev = _strict_str(it.get("evidence"), lim=300)
        ok3, loss = _strict_str(it.get("expected_loss_if_cut"), lim=200)
        ok4, abl = _strict_str(it.get("ablation_check"), lim=260)
        if not (ok1 and ok2 and ok3 and ok4):
            return False, {}, f"incomplete `amputate_candidates[{idx}]`"
        amps.append({"component": comp, "evidence": ev, "expected_loss_if_cut": loss, "ablation_check": abl})
    gaps: list[dict[str, str]] = []
    for idx, it in enumerate(raw_gaps[:8], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `structural_gaps[{idx}]`"
        ok1, gap = _strict_str(it.get("gap"), lim=220)
        diag = str(it.get("diagnosis") or "").strip().lower()
        ok3, prb = _strict_str(it.get("five_min_probe"), lim=300)
        ok4, fl = _strict_str(it.get("falsify_line"), lim=220)
        if not (ok1 and ok3 and ok4) or diag not in ("recipe_noise", "structural_ceiling", "confounded"):
            return False, {}, f"invalid `structural_gaps[{idx}]`"
        gaps.append({"gap": gap, "diagnosis": diag, "five_min_probe": prb, "falsify_line": fl})
    keep = [_one_line(x, 220) for x in raw_keep[:8] if isinstance(x, str) and x.strip()]
    ok_tr, terms, tr_err = _parse_term_replacements(parsed.get("terminology_replacements"))
    if not ok_tr:
        return False, {}, tr_err
    return True, {
        "verdict": verdict, "summary": summary, "core_mechanism_1sent": core,
        "amputate_candidates": amps, "structural_gaps": gaps, "unification_move": unify,
        "keep_minimal_core": keep, "scale_risk": srisk, "terminology_replacements": terms,
    }, ""


def validate_theory_audit_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    """Fail-closed validation for `--mode theory-audit` JSON payload."""
    if not isinstance(parsed, dict):
        return False, {}, "theory-audit response is not a JSON object"
    raw_v = parsed.get("verdict")
    if not isinstance(raw_v, str) or (verdict := raw_v.strip().upper()) not in THEORY_VERDICTS:
        return False, {}, f"invalid `verdict`: {raw_v!r}"
    ok_s, summary = _strict_str(parsed.get("summary"), lim=800)
    ok_d, diag = _strict_str(parsed.get("canonical_object_diagnosis"), lim=600)
    ok_p, prop = _strict_str(parsed.get("higher_order_proposal"), lim=600)
    ok_e, emp = _strict_str(parsed.get("next_empirical_check"), lim=500)
    if not (ok_s and ok_d and ok_p and ok_e):
        return False, {}, "missing required theory-audit string fields"
    raw_ce, raw_cut, raw_np = parsed.get("counterexamples"), parsed.get("cut_from_main"), parsed.get("does_not_prove")
    if not isinstance(raw_ce, list) or not isinstance(raw_cut, list) or not isinstance(raw_np, list):
        return False, {}, "`counterexamples`, `cut_from_main`, and `does_not_prove` must be lists"
    ces: list[dict[str, str]] = []
    for idx, it in enumerate(raw_ce[:8], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `counterexamples[{idx}]`"
        ok1, tc = _strict_str(it.get("target_claim"), lim=220)
        kind = str(it.get("kind") or "").strip().lower()
        ok3, wit = _strict_str(it.get("minimal_witness"), lim=300)
        ok4, imp = _strict_str(it.get("impact"), lim=240)
        if not (ok1 and ok3 and ok4) or kind not in ("proof_counterexample", "claim_counterexample", "scope_boundary"):
            return False, {}, f"invalid `counterexamples[{idx}]`"
        ces.append({"target_claim": tc, "kind": kind, "minimal_witness": wit, "impact": imp})
    cuts: list[dict[str, str]] = []
    for idx, it in enumerate(raw_cut[:10], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `cut_from_main[{idx}]`"
        ok1, item = _strict_str(it.get("item"), lim=200)
        ok2, why = _strict_str(it.get("why_cut"), lim=260)
        if not (ok1 and ok2):
            return False, {}, f"incomplete `cut_from_main[{idx}]`"
        cuts.append({"item": item, "why_cut": why})
    dnp = [_one_line(x, 240) for x in raw_np[:6] if isinstance(x, str) and x.strip()]
    ok_tr, terms, tr_err = _parse_term_replacements(parsed.get("terminology_replacements"))
    if not ok_tr:
        return False, {}, tr_err
    return True, {
        "verdict": verdict, "summary": summary, "canonical_object_diagnosis": diag,
        "higher_order_proposal": prop, "counterexamples": ces, "cut_from_main": cuts,
        "terminology_replacements": terms, "next_empirical_check": emp, "does_not_prove": dnp,
    }, ""


def _run_blind_audit(
    mode: str,
    target: Path,
    *,
    out_dir: Path,
    code_path: Path | None = None,
    model: str = "",
    cross_family: bool = False,
    cross_model: str = "",
    effort: str = "high",
    focus: str = "",
    timeout: int = 300,
    idle_timeout: int = 120,
    dry_run: bool = False,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    rp = _load_pw("review_panel")
    if _rpa._has_reparse_ancestor(out_dir):
        raise ValueError(f"refusing symlink/junction --out-dir: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    is_theory = mode == "theory-audit"
    bundle, meta = collect_theory_bundle(target) if is_theory else collect_method_bundle(target, code_path=code_path)
    prompt = build_theory_audit_prompt(bundle, focus=focus) if is_theory else build_method_audit_prompt(bundle, focus=focus)
    validator = validate_theory_audit_payload if is_theory else validate_method_audit_payload

    primary = rds_profile.role_model(model, skill="research-gate") if model else rds_profile.role_model("cross-family-reviewer", skill="research-gate")
    slots: list[tuple[str, str]] = [("primary", primary)]
    if cross_family:
        cm = cross_model or rds_profile.role_model("independent-reviewer", skill="research-gate")
        slots.append(("cross_family", cm))

    base = {
        "mode": mode, "isolated_cwd": True, "target": str(target.expanduser().resolve()),
        "files_used": meta["files_used"], "drift": meta["drift"], "models": [m for _, m in slots],
    }
    if dry_run:
        res = {**base, "ok": True, "dry_run": True, "prompt_chars": len(prompt), "audit": {}}
        _rpa._atomic_write_json(out_dir / f"{mode.replace('-', '_')}_summary.json", res)
        return res

    with rds_profile.isolated_temp_dir(f"rds_iso_{mode.replace('-', '_')}_") as iso_dir:
        def _run_slot(slot_name: str, mdl: str) -> dict[str, Any]:
            sdir = iso_dir / f"slot_{slot_name}"
            sdir.mkdir(parents=True, exist_ok=True)
            ok, parsed, raw, actual_mdl, diag = rp._call_reviewer_json(
                prompt, cwd=sdir, model=mdl, effort=effort,
                out_file=out_dir / f"{mode.replace('-', '_')}_{slot_name}.json",
                timeout=timeout, idle_timeout=idle_timeout, runner=runner,
            )
            if ok and parsed is not None:
                v_ok, cleaned, v_err = validator(parsed)
                if v_ok:
                    return {"slot": slot_name, "ok": True, "model_used": actual_mdl, "audit": cleaned}
                return {"slot": slot_name, "ok": False, "model_used": actual_mdl, "error": f"schema_error: {v_err}", "raw_excerpt": raw[:240]}
            return {"slot": slot_name, "ok": False, "model_used": actual_mdl, "error": diag or raw[:240]}

        by_slot: dict[str, dict[str, Any]] = {}
        if len(slots) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(slots)) as ex:
                futs = {ex.submit(_run_slot, sn, mdl): sn for sn, mdl in slots}
                for fut in concurrent.futures.as_completed(futs):
                    sn = futs[fut]
                    by_slot[sn] = fut.result()
        else:
            by_slot[slots[0][0]] = _run_slot(*slots[0])
        runs = [by_slot[sn] for sn, _ in slots]

    valid = [r for r in runs if r.get("ok")]
    if not valid:
        err = "; ".join(f"{r['slot']}: {r.get('error', 'failed')}" for r in runs)
        res = {**base, "ok": False, "error": err, "audit": {}, "runs": runs}
    else:
        verdicts = [r["audit"]["verdict"] for r in valid]
        diverged = len(set(verdicts)) > 1
        res = {
            **base, "ok": not (cross_family and len(valid) < len(slots)),
            "verdict": "DIVERGED_NEEDS_HUMAN" if diverged else verdicts[0],
            "diverged": diverged, "audit": valid[0]["audit"], "runs": runs,
        }
    _rpa._atomic_write_json(out_dir / f"{mode.replace('-', '_')}_summary.json", res)
    return res


def is_deadline_freeze(target: Path | None = None, *, cli_deadline: bool = False) -> bool:
    """Return True ONLY when explicitly in deadline-freeze mode; default False (open-research method upgrades ON)."""
    if cli_deadline:
        return True
    if target is None:
        return False
    p = Path(target).expanduser()
    base = p if p.is_dir() else p.parent
    for cand in (base / "paper_gate.json", base.parent / "paper_gate.json"):
        if cand.is_file():
            try:
                cfg = json.loads(cand.read_text(encoding="utf-8-sig"))
                if isinstance(cfg, dict) and cfg.get("deadline_freeze") is True:
                    return True
            except (OSError, ValueError):
                pass
    return False


def extract_method_upgrade_suggestions(payload: dict[str, Any], *, deadline_freeze: bool = False) -> list[dict[str, str]]:
    """Collect concrete method/theory upgrade ideas surfaced during paper revision (unless deadline-frozen)."""
    if deadline_freeze or payload.get("deadline_freeze") is True:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(kind: str, pain: str, suggestion: str, why: str = "", cost: str = "") -> None:
        s_clean = _one_line(suggestion, 240)
        if not s_clean or (key := s_clean.lower()[:80]) in seen:
            return
        seen.add(key)
        out.append({
            "kind": _one_line(kind or "method_upgrade", 28),
            "pain": _one_line(pain or "revision friction", 120),
            "suggestion": s_clean,
            "why": _one_line(why, 180),
            "cost": _one_line(cost, 48),
        })

    sources: list[dict[str, Any]] = [payload]
    for rev in (payload.get("reviews") or []):
        if isinstance(rev, dict):
            sources.append(rev)
    for src in sources:
        for idea in (src.get("method_upgrade_ideas") or []):
            if isinstance(idea, dict):
                _add(
                    str(idea.get("kind") or "method_upgrade"),
                    str(idea.get("pain_in_paper") or idea.get("pain") or ""),
                    str(idea.get("suggestion") or ""),
                    str(idea.get("why_better_than_prose_patch") or idea.get("why") or ""),
                    str(idea.get("cost") or ""),
                )
        if src.get("patchwork_bloat_flag") is True:
            _add(
                "simplify_method",
                "patchwork_bloat_flag in review",
                "Run `/unify` (`rds review --mode method-audit`) to amputate non-load-bearing switches/heads before rewriting prose.",
                "Simplifying the method eliminates defensive caveats.",
            )
        if str(src.get("escalation_needed") or "").strip().lower() == "rollback_to_tier1":
            _add(
                "fix_gap",
                "reviewer requested Tier-1 method rollback",
                str(src.get("escalation_reason") or "Fix underlying method/control flaw before prose polish."),
                "Prose polish cannot repair a method gap.",
            )

    adv = payload.get("advisor") if isinstance(payload.get("advisor"), dict) else {}
    if str(payload.get("consensus_verdict") or adv.get("patch_verdict") or "").upper() == "UPGRADE_METHOD_OR_THEORY_FIRST":
        _add(
            "upgrade_first",
            "Advisor verdict UPGRADE_METHOD_OR_THEORY_FIRST",
            str(adv.get("verdict_reason") or "Upgrade the method or mathematical object before rewriting prose."),
            "Higher ceiling than stacking prose caveats.",
        )
    for bet in (adv.get("high_leverage_bets") or []):
        if isinstance(bet, dict) and bet.get("action"):
            _add(
                "high_leverage_bet",
                str(bet.get("unlocks_claim") or "ceiling upgrade"),
                str(bet["action"]),
                str(bet.get("vs_amputate_tradeoff") or bet.get("ceiling_jump") or ""),
                str(bet.get("compute_cost") or ""),
            )

    triage = payload.get("triage") if isinstance(payload.get("triage"), dict) else {}
    for b in (triage.get("evidence_blockers") or []) + (payload.get("blockers") or []):
        if not isinstance(b, dict):
            continue
        if str(b.get("destination") or "").lower() == "track1_method" or str(b.get("cheapest_fix") or "").lower() == "experiment":
            _add(
                "fix_gap",
                str(b.get("issue") or b.get("threatens") or "evidence gap"),
                str(b.get("fix") or b.get("issue") or ""),
                "Resolves root cause instead of narrowing claim.",
            )
    for u in (payload.get("upstream_suggestions") or []):
        if isinstance(u, dict) and u.get("suggestion"):
            _add(str(u.get("kind") or "upstream"), str(u.get("trigger") or ""), str(u["suggestion"]), str(u.get("why") or ""))
    return out[:6]


def render_method_upgrade_section(payload: dict[str, Any], *, deadline_freeze: bool = False) -> list[str]:
    """Render concise Method & Theory Upgrade block for Stanford review Section 5 (empty when frozen or clean)."""
    ideas = extract_method_upgrade_suggestions(payload, deadline_freeze=deadline_freeze)
    if not ideas:
        return []
    lines = ["### Method & Theory Upgrade Ideas (Open-Research Mode — Before Settling for Prose Patches)"]
    for it in ideas[:4]:
        cost_s = f" [{it['cost']}]" if it["cost"] else ""
        why_s = f" — *Why better than prose patch*: {it['why']}" if it["why"] else ""
        lines.append(f"- **[{it['kind']}]** *(pain: {it['pain']})*{cost_s} {it['suggestion']}{why_s}")
    lines.append(
        "- *Autonomous execution policy*: execute 0-GPU / `<=15m` proof or probe elevations directly (`rds paper decide`, "
        "0 counterexamples + rollback line) instead of polling human with strawman `Elevate vs. Narrow` A/B; pass `--deadline` only to freeze method."
    )
    return lines


def run_method_audit(target: Path, **kw: Any) -> dict[str, Any]:
    return _run_blind_audit("method-audit", target, **kw)


def run_theory_audit(target: Path, **kw: Any) -> dict[str, Any]:
    return _run_blind_audit("theory-audit", target, **kw)


def format_audit_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20-line human-readable digest for method-audit or theory-audit."""
    mode = str(payload.get("mode") or "method-audit")
    ok_lbl = "PASS" if payload.get("ok") else "FAIL"
    aud = payload.get("audit") if isinstance(payload.get("audit"), dict) else {}
    verdict = payload.get("verdict") or aud.get("verdict") or ("DRY_RUN" if payload.get("dry_run") else "ERROR")
    lines = [f"{mode.upper()} [{ok_lbl}] verdict={verdict}"]
    if payload.get("error"):
        lines.append(f"  ERROR: {_one_line(payload['error'], 170)}")
    if sigs := ((payload.get("drift") or {}).get("signals") or []):
        lines.append(f"  DRIFT: {_one_line(sigs[0], 170)}")
    if aud.get("summary"):
        lines.append(f"  SUMMARY: {_one_line(aud['summary'], 170)}")
    if mode == "method-audit":
        if aud.get("core_mechanism_1sent"):
            lines.append(f"  CORE: {_one_line(aud['core_mechanism_1sent'], 170)}")
        for c in (aud.get("amputate_candidates") or [])[:3]:
            lines.append(f"  CUT [{_one_line(c.get('component'), 32)}]: drop={_one_line(c.get('expected_loss_if_cut'), 35)} | {_one_line(c.get('ablation_check'), 90)}")
        for g in (aud.get("structural_gaps") or [])[:2]:
            lines.append(f"  GAP [{_one_line(g.get('diagnosis'), 18)}]: {_one_line(g.get('gap'), 55)} -> probe: {_one_line(g.get('five_min_probe'), 85)}")
        if aud.get("unification_move"):
            lines.append(f"  UNIFY: {_one_line(aud['unification_move'], 170)}")
        if aud.get("scale_risk"):
            lines.append(f"  SCALE: {_one_line(aud['scale_risk'], 170)}")
    else:
        if aud.get("canonical_object_diagnosis"):
            lines.append(f"  OBJECT: {_one_line(aud['canonical_object_diagnosis'], 170)}")
        if aud.get("higher_order_proposal"):
            lines.append(f"  ELEVATE: {_one_line(aud['higher_order_proposal'], 170)}")
        for ce in (aud.get("counterexamples") or [])[:3]:
            lines.append(f"  COUNTEREX [{_one_line(ce.get('kind'), 20)}]: {_one_line(ce.get('target_claim'), 50)} :: {_one_line(ce.get('minimal_witness'), 90)}")
        for cut in (aud.get("cut_from_main") or [])[:3]:
            lines.append(f"  PRUNE [{_one_line(cut.get('item'), 34)}]: {_one_line(cut.get('why_cut'), 120)}")
        if aud.get("next_empirical_check"):
            lines.append(f"  EMPIRICAL: {_one_line(aud['next_empirical_check'], 170)}")
    for tr in (aud.get("terminology_replacements") or [])[:2]:
        cit = f" ({_one_line(tr.get('discipline_citation'), 42)})" if tr.get("discipline_citation") else ""
        lines.append(f"  TERM [{_one_line(tr.get('coined'), 40)} -> {_one_line(tr.get('canonical'), 55)}{cit}]")
    if out_dir is not None:
        lines.append(f"FULL_REPORT: {_one_line(out_dir, 160)}")
    return "\n".join(lines[:20]) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Upstream method-unity & Lakatos theory-elevation blind audits + 0-token drift scanner.")
    ap.add_argument("target", nargs="?", type=Path, default=Path("."))
    ap.add_argument("--mode", choices=("method-audit", "theory-audit"), default="method-audit")
    ap.add_argument("--code", type=Path, default=None, help="Optional model/architecture file or directory for method-audit")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--model", default="")
    ap.add_argument("--cross-family", "--cross", action="store_true", dest="cross_family")
    ap.add_argument("--single-model", action="store_true")
    ap.add_argument("--cross-model", default="")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--focus", default="")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--idle-timeout", type=int, default=120)
    ap.add_argument("--dry-run", "--prepare-only", action="store_true", dest="dry_run")
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--drift-only", action="store_true", help="Run 0-token upstream drift & patchwork scan only")
    args = ap.parse_args(argv)
    if args.drift_only:
        res = scan_upstream_drift(args.target if args.target.is_dir() else args.target.parent)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    root = rds_workspace.find_project_root(args.target if args.target.is_dir() else args.target.parent)
    out_dir = args.out_dir or rds_workspace.make_run_dir(root, args.mode.replace("-", "_"))
    res = _run_blind_audit(
        args.mode, args.target, out_dir=out_dir, code_path=args.code, model=args.model,
        cross_family=bool(args.cross_family and not args.single_model), cross_model=args.cross_model,
        effort=args.effort, focus=args.focus, timeout=args.timeout, idle_timeout=args.idle_timeout, dry_run=args.dry_run,
    )
    if args.compact:
        print(format_audit_compact(res, out_dir=out_dir), end="")
    else:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if (args.dry_run or res.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
