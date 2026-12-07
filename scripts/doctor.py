"""Check the local research stack without changing files or using an LLM."""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter
from contextlib import redirect_stdout
from functools import cache
from pathlib import Path

sys.dont_write_bytecode = True

if __package__:
    from . import check_routes, experience_brief, rds_profile, sync_skills
else:
    import check_routes
    import experience_brief
    import rds_profile
    import sync_skills

GATE_SCRIPTS = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts"
EXTRAS_OPS = Path(__file__).resolve().parents[1] / "extras/ops"
EXTRAS_COLLAB = Path(__file__).resolve().parents[1] / "extras/collab"
TASKS: tuple[str, ...] = ()
_PARALLEL_WRAPPER_RE = re.compile(
    r"^(?:colab[_-].+|run[_-]colab.*|sniper.*|grab[_-]colab.*)\.sh$",
    re.IGNORECASE,
)
_WRAPPER_IGNORED_DIRS = frozenset({".git", "archive", "_archive", "legacy", "old", "tests", "external", "patches"})
_PATCH_TAG_RE = re.compile(r"@rds-patch\b([^\n]*)")
_PATCH_KV_RE = re.compile(r"\b([a-z_]+)=(\"[^\"]*\"|'[^']*'|[^\s]+)")
_STALE_PATCH_DAYS = 30


def _scan_parallel_wrappers(project: Path) -> list[str]:
    found: list[str] = []
    roots = [project]
    if (project / "scripts").is_dir():
        roots.append(project / "scripts")
    seen: set[str] = set()
    for base in roots:
        it = base.glob("*.sh") if base == project else base.rglob("*.sh")
        for p in it:
            if not p.is_file() or p.name.lower() == "colab_runner.sh":
                continue
            try:
                rel = p.relative_to(project)
            except ValueError:
                continue
            if any(part.lower() in _WRAPPER_IGNORED_DIRS for part in rel.parts[:-1]):
                continue
            if _PARALLEL_WRAPPER_RE.match(p.name):
                posix = rel.as_posix()
                if posix not in seen:
                    seen.add(posix)
                    found.append(posix)
    return sorted(found)


def _scan_project_patches(project: Path, *, ref_today: dt.date) -> tuple[list[str], list[str]]:
    patch_dir = project / ".agents" / "patches"
    if not patch_dir.is_dir():
        return [], []
    labels: list[str] = []
    proposals: list[str] = []
    for p in sorted(patch_dir.iterdir()):
        if not p.is_file() or p.name.startswith(".") or p.name.lower() == "readme.md":
            continue
        head = "\n".join(p.read_text(encoding="utf-8", errors="ignore").splitlines()[:15])
        m = _PATCH_TAG_RE.search(head)
        if not m:
            labels.append(f"{p.name}[untagged]")
            proposals.append(f"tag project patch .agents/patches/{p.name} with @rds-patch (project/id/date/reason/promote_if)")
            continue
        meta = {k: v.strip("\"'") for k, v in _PATCH_KV_RE.findall(m.group(1))}
        pid = meta.get("id") or p.stem
        raw_date = meta.get("date", "")[:10]
        labels.append(f"{pid}[{raw_date or '?'}]")
        if raw_date:
            try:
                age_days = (ref_today - dt.date.fromisoformat(raw_date)).days
                if age_days > _STALE_PATCH_DAYS:
                    proposals.append(f"review stale project patch {pid} ({age_days}d): promote to rds-v7 core or retire")
            except ValueError:
                pass
    return labels, proposals


@cache
def _gate_module(name: str):
    path = GATE_SCRIPTS / f"{name}.py"
    for folder in (EXTRAS_OPS, EXTRAS_COLLAB, GATE_SCRIPTS):
        cand = folder / f"{name}.py"
        if cand.is_file():
            path = cand
            break
    spec = importlib.util.spec_from_file_location(f"doctor_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check_command(main, argv: list[str]) -> tuple[int, list[str]]:
    output = io.StringIO()
    with redirect_stdout(output):
        code = main(argv)
    return code, output.getvalue().splitlines()


def _skills() -> tuple[str, list[str]]:
    code, lines = _check_command(sync_skills.main, [])
    git = next((line for line in lines if line.startswith("git:")), "")
    if code or any(line.startswith(("BAD ", "NOT IN SYNC")) for line in lines):
        return "FAIL", [line for line in lines if line.startswith(("BAD ", "NOT IN SYNC"))] or lines
    if re.search(r"\b(?:[1-9]\d* uncommitted paths|(?:ahead|behind) [1-9]\d*)\b", git):
        return "WARN", [git]
    return "OK", ["installed links and copies match"]


def _routes() -> tuple[str, list[str]]:
    code, lines = _check_command(check_routes.main, ["--repo-only"])
    return ("FAIL", lines) if code else ("OK", ["repo link and path checks passed"])


def _brief(project: Path) -> tuple[str, list[str]]:
    ok, issues = experience_brief.check_config(project)
    return ("OK", [str(experience_brief.find_config(project))]) if ok else ("FAIL", issues)


def _vault_dirs(project: Path | None, explicit: Path | None) -> list[Path]:
    if explicit is not None:
        return [explicit]
    config = experience_brief.find_config(project)
    if config is None:
        return []
    try:
        paths = experience_brief._load_config(config).get("knowledge", [])
    except (OSError, ValueError):
        return []  # The brief check reports the config error.
    if not isinstance(paths, list):
        return []
    return sorted({(config.parent.parent / path).resolve().parent
                   for path in paths if isinstance(path, str) and path.strip()})


def _knowledge(project: Path | None, explicit: Path | None) -> tuple[str, list[str]]:
    directories = _vault_dirs(project, explicit)
    if not directories:
        return "OK", ["skipped (no vault data configured)"]
    vault = _gate_module("knowledge_vault")
    issues = []
    count = 0
    for directory in directories:
        if not directory.is_dir():
            issues.append(f"vault data directory not found: {directory}")
            continue
        for path in sorted(directory.glob("*.jsonl")):
            if path.name in vault.IGNORED_JSONL or not path.is_file():
                continue
            count += 1
            try:
                issues.extend(f"{path}: {issue}" for issue in vault.check_entries(vault.kn.load(path)))
            except (OSError, UnicodeError, SystemExit) as error:
                issues.append(str(error))
    return ("FAIL", issues) if issues else ("OK", [f"{count} registries checked"])


def _projects(vault: Path, data: Path) -> tuple[str, list[str]]:
    registry = data / _gate_module("knowledge_vault").PROJECTS_FILE
    projects = json.loads(registry.read_text(encoding="utf-8-sig"))
    if not isinstance(projects, dict):
        raise ValueError(f"{registry}: expected a JSON object")

    status = "OK"
    details = []
    for name, config in projects.items():
        root = config.get("root") if isinstance(config, dict) else None
        if not isinstance(root, str) or not root.strip():
            continue
        project = vault / root
        if not (project / ".agents/brief.json").is_file():
            continue

        result = _run(_brief, project)
        brief_status = result["status"]
        library = config.get("library")
        pdfs = 0
        if isinstance(library, str) and library.strip():
            drafts = vault / library / "论文草稿"
            pdfs = sum(pdf.is_file() for pdf in drafts.rglob("*.pdf"))
        details.append(f"{name}: brief {brief_status}, {pdfs} PDF(s)")
        if brief_status == "FAIL":
            status = "FAIL"
            details.extend(f"{name}: {issue}" for issue in result["details"])
    return status, details or ["no registered projects with .agents/brief.json"]


def _shared(directory: Path) -> tuple[str, list[str]]:
    share = _gate_module("share")
    publisher = _gate_module("publish_shared")
    issues = share.check_shared(directory) + publisher.check_knowledge_privacy(directory)
    return ("FAIL", issues) if issues else ("OK", ["manifest and knowledge privacy checks passed"])


def _tasks() -> tuple[str, list[str]]:
    raw_tasks = rds_profile.load_profile().get("scheduled_tasks")
    if raw_tasks is not None:
        if not isinstance(raw_tasks, list) or not all(isinstance(x, str) and x.strip() for x in raw_tasks):
            return "FAIL", ["scheduled_tasks in profile must be a list of non-empty strings"]
        tasks = tuple(raw_tasks)
    else:
        tasks = TASKS
    if not tasks:
        return "OK", ["no scheduled tasks configured in profile"]
    invalid = [t for t in tasks if not re.fullmatch(r"[A-Za-z0-9_.\-\\ ]+", t)]
    if invalid:
        return "FAIL", [f"invalid scheduled_task name: {t!r}" for t in invalid]
    names = ", ".join("'" + name.replace("'", "''") + "'" for name in tasks)
    command = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n" + f"""
foreach ($name in @({names})) {{
    try {{
        $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction Stop
        "$name|$($info.LastTaskResult)"
    }} catch {{
        "$name|$($_.Exception.Message)"
    }}
}}
"""
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, **win_kw,
    )
    if result.returncode:
        return "FAIL", [result.stderr.strip() or f"PowerShell exited {result.returncode}"]
    rows = dict(line.split("|", 1) for line in result.stdout.splitlines() if "|" in line)
    issues = [f"{name}: LastTaskResult {rows[name]}" if rows.get(name, "").isdigit()
              else f"{name}: {rows.get(name) or 'no task info returned'}"
              for name in tasks if rows.get(name) not in {"0", "267009", "267011"}]
    return ("FAIL", issues) if issues else ("OK", [f"{len(tasks)} scheduled tasks checked"])


_FORMAL_SCAN_IGNORED_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".hypothesis", ".venv", "venv", "env",
    "node_modules", "external", "archive", "_archive", "legacy", "old",
    "runs", "outputs", "checkpoints", "data", "datasets", "wandb",
})
_HYPOTHESIS_RE = re.compile(r"\b(?:from\s+hypothesis\b|import\s+hypothesis\b|@given\s*\()")
_Z3_SYMPY_RE = re.compile(r"\b(?:from\s+(?:z3|sympy)\b|import\s+(?:z3|sympy)\b|prove_unsat\b)")
_PROOFLINE_RE = re.compile(r"\b(?:proofline|perf_ruler|build_workload_profile)\b", re.I)
_FORMAL_CHECK_RE = re.compile(r"\bformal_check(?:\.py)?\b")
_LEAN_SORRY_RE = re.compile(r"\b(?:sorry|sorryAx|admit)\b")


def _scan_formal_coverage(project: Path) -> dict[str, int | bool]:
    counts = {
        "hypothesis": 0,
        "z3_sympy": 0,
        "lean4": 0,
        "lean_sorry": 0,
        "proofline": 0,
        "formal_specs": 0,
        "has_model_code": False,
    }
    if not project.is_dir():
        return counts
    for cur_root, dirnames, filenames in os.walk(project):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".") and d.lower() not in _FORMAL_SCAN_IGNORED_DIRS
        ]
        rel_parts = Path(cur_root).relative_to(project).parts if Path(cur_root) != project else ()
        in_model_dir = any(p in ("reference", "engine") for p in rel_parts)
        for fname in filenames:
            fpath = Path(cur_root) / fname
            suf = fpath.suffix.lower()
            if suf == ".lean":
                counts["lean4"] += 1
                try:
                    ltxt = fpath.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                stripped = re.sub(r"--[^\n]*", "", re.sub(r"/-.*?-/", " ", ltxt, flags=re.S))
                if _LEAN_SORRY_RE.search(stripped):
                    counts["lean_sorry"] += 1
                continue
            if suf not in {".py", ".json", ".toml", ".yaml", ".yml"}:
                continue
            if suf == ".py" and in_model_dir and fname != "__init__.py":
                counts["has_model_code"] = True
            try:
                if fpath.stat().st_size > 262_144:
                    continue
                txt = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if suf == ".py":
                if _HYPOTHESIS_RE.search(txt):
                    counts["hypothesis"] += 1
                if _Z3_SYMPY_RE.search(txt):
                    counts["z3_sympy"] += 1
            if _PROOFLINE_RE.search(txt):
                counts["proofline"] += 1
            if _FORMAL_CHECK_RE.search(txt):
                counts["formal_specs"] += 1
    return counts


def _retro(project: Path, *, retro_days: int = 14, today: dt.date | None = None) -> tuple[str, list[str]]:
    """0-token workflow formalization & health telemetry: never auto-edits SKILL.md without human sign-off."""
    def load_jsonl(path: Path) -> list[dict]:
        if not path.is_file():
            return []
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]

    ref_today = today or dt.date.today()
    cutoff = (ref_today - dt.timedelta(days=retro_days)) if retro_days > 0 else None

    def in_window(row: dict) -> bool:
        if cutoff is None:
            return True
        raw = str(row.get("date") or "").strip()[:10]
        if not raw:
            return True
        try:
            return dt.date.fromisoformat(raw) >= cutoff
        except ValueError:
            return True

    details, proposals = [], []
    gpt_rows = load_jsonl(project / "ledger" / "gpt_experience.jsonl")
    all_workers = [r for r in gpt_rows if r.get("role", "worker") == "worker"]
    all_redteam = [r for r in gpt_rows if r.get("role") == "redteam"]
    workers = [r for r in all_workers if in_window(r)]
    redteam = [r for r in all_redteam if in_window(r)]
    win_tag = f" [last {retro_days}d]" if cutoff is not None and len(workers) < len(all_workers) else ""
    if workers:
        acc = sum(1 for r in workers if r.get("verdict") == "ACCEPTED")
        fmodes = Counter(m for r in workers for m in r.get("failure_modes", []))
        top_fm = ", ".join(f"{k}={v}" for k, v in fmodes.most_common(3)) or "none"
        details.append(f"workers: {acc}/{len(workers)} ACCEPTED (top failures: {top_fm}){win_tag}")
        if acc * 10 < len(workers) * 7:
            proposals.append(f"calibrate worker dispatch/acceptance ({acc}/{len(workers)} accepted; top: {top_fm})")
    elif all_workers:
        details.append(f"workers: 0 in last {retro_days}d ({len(all_workers)} older)")
    rt_tag = f" [last {retro_days}d]" if cutoff is not None and len(redteam) < len(all_redteam) else ""
    if redteam:
        sup = sum(1 for r in redteam if r.get("verdict") == "SUPPORTED")
        details.append(f"redteam: {sup}/{len(redteam)} SUPPORTED{rt_tag}")
        if sup * 5 < len(redteam):
            proposals.append(f"keep redteam off exploratory single-arm runs ({sup}/{len(redteam)} SUPPORTED)")
    elif all_redteam:
        details.append(f"redteam: 0 in last {retro_days}d ({len(all_redteam)} older)")

    exp_rows = load_jsonl(project / "ledger" / "experiments.jsonl")
    if exp_rows:
        vc = Counter(r.get("verdict", "?") for r in exp_rows)
        details.append("experiments: " + ", ".join(f"{k}={vc[k]}" for k in ("PASS", "PARTIAL", "FAIL") if vc[k]))

    fcov = _scan_formal_coverage(project)
    active_layers = sum(
        int(bool(fcov[k])) for k in ("hypothesis", "z3_sympy", "lean4", "proofline")
    )
    sorry_tag = f" [{fcov['lean_sorry']} with sorry]" if fcov["lean_sorry"] else ""
    spec_tag = f", formal_check={fcov['formal_specs']}" if fcov["formal_specs"] else ""
    details.append(
        f"formal verification: {active_layers}/4 layers "
        f"(hypothesis={fcov['hypothesis']}, z3_sympy={fcov['z3_sympy']}, "
        f"lean4={fcov['lean4']}{sorry_tag}, proofline={fcov['proofline']}{spec_tag})"
    )
    if fcov["has_model_code"] and active_layers == 0 and not fcov["formal_specs"]:
        proposals.append(
            "formalize reference/engine invariants via formal_check.py --mode solve (Hypothesis/Z3/Proofline checks with +/- fixtures)"
        )

    prog_file = project / "program.json"
    if prog_file.is_file():
        prog_mod = _gate_module("program")
        prog_data = prog_mod.load(prog_file)
        p_errors, _ = prog_mod.check(prog_data, project)
        agenda = prog_mod.review(prog_data, ref_today.isoformat())
        p_counts = Counter(p.get("status", "open") for p in prog_data.get("propositions", []))
        too_big = agenda.get("too_big", [])
        resplit = agenda.get("resplit", [])
        ready = agenda.get("ready_leaves", [])
        details.append(
            f"program tree: {len(prog_data.get('propositions', []))} propositions "
            f"(supported={p_counts['supported']}, open={p_counts['open']}, partial={p_counts['partial']}, refuted={p_counts['refuted']}) | "
            f"ready_leaves={len(ready)}, too_big={len(too_big)}, resplit={len(resplit)}"
        )
        bottlenecks = list(dict.fromkeys([*resplit, *too_big]))
        if bottlenecks:
            proposals.append(
                f"decompose non-tractable/stalled proposition(s) {', '.join(bottlenecks[:3])} via program.py decompose"
            )
        if p_errors:
            proposals.append(f"resolve program.json integrity error(s) ({p_errors[0]})")

    py_files = [p for p in (project / "scripts").glob("*.py")] if (project / "scripts").is_dir() else []
    py_lines = sum(len(p.read_text(encoding="utf-8", errors="ignore").splitlines()) for p in py_files)
    if py_files:
        details.append(f"project glue scripts: {len(py_files)} files, {py_lines} lines")

    wrappers = _scan_parallel_wrappers(project)
    if wrappers:
        details.append(f"parallel colab wrappers: {len(wrappers)} ({', '.join(wrappers[:4])})")
        proposals.append(
            f"replace ad-hoc Colab wrappers ({', '.join(wrappers[:3])}) with colab_hub.py submit or tagged .agents/patches/"
        )

    patch_labels, patch_proposals = _scan_project_patches(project, ref_today=ref_today)
    if patch_labels:
        details.append(f"project patches: {len(patch_labels)} ({', '.join(patch_labels[:4])})")
        proposals.extend(patch_proposals)

    cfg_path = experience_brief.find_config(project)
    if cfg_path is not None:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        mem_dir = cfg_path.parent.parent / cfg["memory_dir"] if cfg.get("memory_dir") else None
        if mem_dir and mem_dir.is_dir():
            fbs = sorted(mem_dir.glob("feedback-*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
            if fbs:
                details.append("newest feedback: " + ", ".join(p.stem for p in fbs))

    for p in proposals:
        details.append(f"delta proposal: {p}")
    details.append(
        "policy: convert recurring blind spots into decidable formal gates (Hypothesis/Z3/Lean 4/Proofline) with +/- tests; "
        "never auto-rewrite SKILL.md without human sign-off"
    )
    return ("WARN" if proposals else "OK"), details


def _env_check() -> tuple[str, list[str]]:
    spec = importlib.util.spec_from_file_location("doctor_bootstrap", Path(__file__).resolve().parent / "bootstrap.py")
    boot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boot)
    env = boot.detect_environment()
    py = env["python"]
    details = [
        f"python {py['version']}, backend={env.get('detected_provider', 'codex')}",
        f"companions: proofline={'OK' if env['proofline'] else 'missing'}, obelisk={'OK' if env.get('obelisk') else 'missing'}",
    ]
    if env.get("missing_extras"):
        details.append("optional Python extras not installed: " + ", ".join(env["missing_extras"]))
    proxy_warn = False
    try:
        pspec = importlib.util.spec_from_file_location("doctor_proxy_probe", Path(__file__).resolve().parent / "proxy_probe.py")
        if pspec and pspec.loader:
            pmod = importlib.util.module_from_spec(pspec)
            pspec.loader.exec_module(pmod)
            prep = pmod.build_proxy_report(refresh=False, allow_network=True)
            if prep.get("controller_online"):
                rc = (prep.get("routes") or {}).get("colab") or {}
                rg = (prep.get("routes") or {}).get("github") or {}
                details.append(
                    f"proxy: mode={prep.get('mode')} colab={rc.get('group')}->{rc.get('leaf')}({rc.get('delay_ms')}ms) "
                    f"github={rg.get('group')}->{rg.get('leaf')}({rg.get('delay_ms')}ms)"
                )
            for pw in prep.get("warnings") or []:
                details.append(f"proxy warn: {pw}")
                proxy_warn = True
    except Exception:
        pass
    status = "FAIL" if not (py["ok"] and env["git"]) else ("WARN" if (env.get("missing_extras") or proxy_warn) else "OK")
    return status, details


def _run(check, *args, **kwargs) -> dict:
    try:
        status, details = check(*args, **kwargs)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, SystemExit) as error:
        status, details = "FAIL", [str(error)]
    return {"status": status, "details": details}


def _skip(reason: str) -> dict:
    return {"status": "OK", "details": [f"skipped ({reason})"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--profile", type=Path, help="optional profile JSON path")
    parser.add_argument("--shared", type=Path)
    parser.add_argument("--vault", type=Path, help="check registered projects in this vault")
    parser.add_argument("--vault-data", type=Path)
    parser.add_argument("--no-tasks", action="store_true")
    parser.add_argument("--env", action="store_true", help="include Python extras, model backend, and companion tool checks")
    parser.add_argument("--retro", action="store_true", help="summarize formal verification coverage, proposition tree health & RSI proposals")
    parser.add_argument("--retro-days", type=int, default=14, help="window in days for --retro telemetry (0 = all history)")
    parser.add_argument("--json", action="store_true", help="print machine-readable results")
    args = parser.parse_args(argv)
    if args.profile is not None:
        rds_profile.set_cli_profile(args.profile)
    try:
        vault_data = args.vault / "知识库" / "_数据" if args.vault is not None else None

        checks = {
            "skills": _run(_skills),
            "routes": _run(_routes),
            "brief": _run(_brief, args.project) if args.project else _skip("no project"),
            "knowledge": _run(_knowledge, args.project, args.vault_data or vault_data),
            "shared": _run(_shared, args.shared) if args.shared else _skip("no shared directory"),
            "tasks": _skip("--no-tasks") if args.no_tasks else (
                _run(_tasks) if os.name == "nt" else _skip("Windows only")
            ),
        }
        if vault_data is not None:
            checks["projects"] = _run(_projects, args.vault, vault_data)
        if args.env:
            checks["env"] = _run(_env_check)
        if args.retro:
            checks["retro"] = _run(_retro, args.project, retro_days=args.retro_days) if args.project else _skip("no project")
        ok = all(check["status"] != "FAIL" for check in checks.values())
        if args.json:
            print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False))
        else:
            print(f"{'CHECK':<10} {'STATUS':<6} DETAILS")
            for name, check in checks.items():
                first, *rest = check["details"] or [""]
                print(f"{name:<10} {check['status']:<6} {first}")
                for detail in rest:
                    print(f"{'':<18}{detail}")
        return 0 if ok else 1
    finally:
        if args.profile is not None:
            rds_profile.set_cli_profile(None)


if __name__ == "__main__":
    raise SystemExit(main())
