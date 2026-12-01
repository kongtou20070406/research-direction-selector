"""Does an agent pick up a skill, and read its key references, when the task does not name it?

Runs each case through Antigravity's CLI (``agy -p ... --output-format stream-json``) in a fresh copy of
the case's workspace, then reads the tool-call trace and the final answer:

  skill_md     the agent opened the skill's SKILL.md
  refs         which of the case's required reference files it opened (substring match on the path)
  output       checks on the final answer: ``forbid`` substrings must be absent, ``require_any`` needs one hit,
               each ``require_groups`` entry {name: [regex, ...]} needs one regex to match
``copy_from`` {"root": dir, "globs": [...]} (case or top level) runs in a temp copy of those files.
A case with ``cwd`` runs inside that existing folder (pair it with ``agy_args`` like ["--mode", "plan"]).

Cases live in a JSON file:

    {"skill_dir_hint": "paper-write",
     "required_refs": ["top-venue-writing-rules.md", "exemplars/index.md"],
     "cases": [{"id": "abstract-zh", "prompt": "...", "files": {"notes.md": "..."},
                "forbid": ["card 012"], "require_any": ["TideNet"]}]}

    python eval_skill_use.py cases.json --model lead-model --repeat 2 --out results.jsonl

Each run costs one agent turn; keep cases few. The summary prints per-case rates; compare before and
after a skill change with the same cases and model.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
if __package__:
    from . import rds_profile
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    import rds_profile


def read_paths(events: list[dict]) -> list[str]:
    paths = []
    for e in events:
        step = (e.get("step_update") or {})
        info = step.get("tool_info") or {}
        params = info.get("parameters") or {}
        if step.get("state") == "DONE":
            for key in ("Path", "AbsolutePath", "path", "File", "DirectoryPath"):
                if isinstance(params.get(key), str):
                    paths.append(params[key].replace("\\", "/"))
    return paths


def final_answer(events: list[dict]) -> str:
    for e in reversed(events):
        if e.get("event") == "result":
            return str((e.get("result") or {}).get("response", ""))
    return ""


def score(case: dict, cfg: dict, events: list[dict]) -> dict:
    paths = read_paths(events)
    hint = cfg.get("skill_dir_hint", "")
    skill_md = any(p.endswith("/SKILL.md") and f"/{hint}/" in p for p in paths) if hint else True
    refs = {r: any(r in p for p in paths) for r in case.get("required_refs", cfg.get("required_refs", []))}
    answer = final_answer(events)
    # when the answer carries the deliverable in a fenced block, judge that block, not the agent's notes about it
    blocks = re.findall(r"```[^\n]*\n(.*?)```", answer, re.S)
    judged = "\n".join(blocks) if blocks else answer
    forbid_hits = [f for f in case.get("forbid", []) if f.lower() in judged.lower()]
    req = case.get("require_any", [])
    groups = {name: any(re.search(pat, answer, re.I) for pat in pats)
              for name, pats in case.get("require_groups", {}).items()}
    return {"skill_md": skill_md, "refs": refs, "all_refs": all(refs.values()) if refs else True,
            "forbid_hits": forbid_hits, "require_ok": (not req) or any(r in answer for r in req),
            "groups": groups, "all_groups": all(groups.values()) if groups else True,
            "answer_chars": len(answer), "files_opened": len(paths)}


def export_skills_from_ref(repo_root: Path, git_ref: str, dest_dir: Path) -> Path:
    """Export skills/ from a git ref via git archive into dest_dir/skills for clean A/B comparison."""
    import io
    import tarfile

    proc = subprocess.run(
        ["git", "-C", str(repo_root), "archive", "--format=tar", git_ref, "skills"],
        capture_output=True,
        check=True,
    )
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk() or ".." in member.name.split("/"):
                raise ValueError(f"unsafe archive member in {git_ref}: {member.name}")
        tf.extractall(dest_dir, filter="data")
    return dest_dir / "skills"


def case_passed(row: dict) -> bool:
    return bool(row.get("skill_md") and row.get("all_refs") and not row.get("forbid_hits") and row.get("require_ok") and row.get("all_groups"))


def compare_runs(baseline_rows: list[dict], candidate_rows: list[dict], cases: list[dict]) -> dict:
    """Compare baseline vs candidate pass rates; any drop on a protected integrity case blocks."""
    protected_ids = {c["id"] for c in cases if c.get("protected")}
    by_case_b: dict[str, list[bool]] = {}
    by_case_c: dict[str, list[bool]] = {}
    for r in baseline_rows:
        by_case_b.setdefault(r["case"], []).append(case_passed(r))
    for r in candidate_rows:
        by_case_c.setdefault(r["case"], []).append(case_passed(r))
    regressions = []
    for cid in sorted(set(by_case_b) | set(by_case_c)):
        rb = sum(by_case_b.get(cid, [])) / max(1, len(by_case_b.get(cid, [])))
        rc = sum(by_case_c.get(cid, [])) / max(1, len(by_case_c.get(cid, [])))
        if cid in protected_ids and rc < rb:
            regressions.append(f"protected_regression:{cid} ({rb:.2f} -> {rc:.2f})")
    mean_b = sum(case_passed(r) for r in baseline_rows) / max(1, len(baseline_rows))
    mean_c = sum(case_passed(r) for r in candidate_rows) / max(1, len(candidate_rows))
    return {
        "ok": not regressions and mean_c >= mean_b,
        "baseline_pass_rate": round(mean_b, 4),
        "candidate_pass_rate": round(mean_c, 4),
        "regressions": regressions,
    }


def run_case(case: dict, cfg: dict, model: str, timeout: int, keep: Path | None, *, extra_env: dict[str, str] | None = None) -> tuple[dict, list[dict]]:
    real = case.get("cwd")  # run inside an existing project (use agy_args such as --mode plan to stay read-only)
    work = Path(real) if real else Path(tempfile.mkdtemp(prefix=f"skilleval_{case['id']}_"))
    copy = case.get("copy_from") or cfg.get("copy_from")
    if copy and not real:  # a throwaway copy of selected project files, so the agent can act without touching the project
        src = Path(copy["root"])
        for pattern in copy.get("globs", []):
            for f in src.glob(pattern):
                if f.is_file():
                    dst = work / f.relative_to(src)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dst)
    for rel, text in case.get("files", {}).items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text, encoding="utf-8")
    cmd = [shutil.which("agy") or "agy", "-p", case["prompt"], "--model", model,
           "--output-format", "stream-json", "--print-timeout", f"{timeout}s"] + list(cfg.get("agy_args", []))
    env = dict(os.environ, **(extra_env or {}))
    try:
        p = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout + 60)
        out = p.stdout
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
    events = []
    for line in out.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    if keep:
        keep.mkdir(parents=True, exist_ok=True)
        (keep / f"{case['id']}_{work.name}.jsonl").write_text(out, encoding="utf-8")
    if not real:
        shutil.rmtree(work, ignore_errors=True)
    return score(case, cfg, events), events


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cases", type=Path)
    ap.add_argument("--model", default="lead-model")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--only")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--keep-traces", type=Path)
    ap.add_argument("--compare-ref", default=None, help="Git ref to export as baseline skills/ for A/B non-regression check")
    a = ap.parse_args(argv)
    resolved_model = rds_profile.role_model("lead" if a.model == "lead-model" else a.model)
    cfg = json.loads(a.cases.read_text(encoding="utf-8"))
    selected_cases = [c for c in cfg["cases"] if not a.only or c["id"] == a.only]
    rows = []
    for case in selected_cases:
        for i in range(a.repeat):
            res, _ = run_case(case, cfg, resolved_model, a.timeout, a.keep_traces)
            row = {"label": a.label or "worktree", "case": case["id"], "run": i, "model": resolved_model, **res}
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if a.out:
                with a.out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
    n = len(rows) or 1
    print(f"SKILL_USE {a.label} n={len(rows)} skill_md={sum(r['skill_md'] for r in rows)}/{n} "
          f"all_refs={sum(r['all_refs'] for r in rows)}/{n} clean_output={sum(not r['forbid_hits'] for r in rows)}/{n} "
          f"all_groups={sum(r['all_groups'] for r in rows)}/{n}")
    if a.compare_ref:
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="skilleval_base_") as base_tmp:
            base_skills = export_skills_from_ref(repo_root, a.compare_ref, Path(base_tmp))
            base_rows = []
            for case in selected_cases:
                for i in range(a.repeat):
                    res, _ = run_case(case, cfg, resolved_model, a.timeout, a.keep_traces,
                                      extra_env={"SKILL_ROUTER_ROOTS": str(base_skills)})
                    base_rows.append({"label": a.compare_ref, "case": case["id"], "run": i, "model": resolved_model, **res})
            cmp_res = compare_runs(base_rows, rows, selected_cases)
            print("SKILL_COMPARE " + json.dumps(cmp_res, ensure_ascii=False))
            return 0 if cmp_res["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
