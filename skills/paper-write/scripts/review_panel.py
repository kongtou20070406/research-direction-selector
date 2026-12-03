"""Run an independent parallel dual-persona reviewer stress-test (fair / hostile).

Replaces ad-hoc scratch reviewer prompts across paper projects with a single reproducible CLI:

    python skills/paper-write/scripts/review_panel.py <paper_dir_or_file> --out-dir <out> \
        [--personas fair,hostile] [--venue ICML] [--model independent-reviewer] [--dry-run]

Each persona runs in an isolated read-only reviewer session without seeing the other reviewers'
reports or any author verdict, returns structured JSON + evidence, and is aggregated into
``panel_summary.md`` and ``panel_summary.json`` prioritizing fatal rejection risks and low-cost defenses.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True

ROOT_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(ROOT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ROOT_SCRIPTS))
import rds_profile  # noqa: E402

PERSONAS: dict[str, dict[str, str]] = {
    "friendly": {
        "label": "Friendly Champion Reviewer",
        "stance": (
            "You are a constructive, receptive senior reviewer who wants to champion a solid paper "
            "at {venue}. Identify what genuinely stands out, check whether the key narrative and Fig. 1 "
            "make the contribution unmistakable, and list the smallest targeted clarifications or "
            "ablations that would move this paper from Weak Accept to Strong Accept."
        ),
    },
    "fair": {
        "label": "Calibrated Area-Chair / Borderline Reviewer",
        "stance": (
            "You are a strict, calibrated {venue} reviewer who scores solely on verified evidence. "
            "Check baseline fairness (matched supervision, equal compute/wall-clock, zero-action/trivial controls), "
            "seed counts and CIs, theorem-to-code premise alignment, and whether claims match the tables without overstatement. "
            "Symmetrically flag over-defense and narrative dilution: warn if the Abstract ending or Conclusion opening "
            "advertises a rival baseline or caveat instead of the core contribution, if Intro/Method piles up 'zero X / no Y' "
            "non-feature lists, or if theorem prose is needlessly dense or opaque."
        ),
    },
    "hostile": {
        "label": "Adversarial Hostile Reviewer (Reject-Seeking)",
        "stance": (
            "You are a skeptical, adversarial {venue} reviewer actively looking for fatal flaws that justify "
            "Reject / Strong Reject. Hunt relentlessly for data/eval shortcuts, unfair or missing strong baselines, "
            "unstated theorem assumptions, weak novelty / incremental engineering dressed as theory, worst-case "
            "failure slices, and audit-scar or overclaiming prose. For every fatal objection, specify the exact "
            "cheapest <=2h experiment or text cut that would neutralize it."
        ),
    },
}

DEFAULT_PERSONAS = ("fair", "hostile")
MAX_BUNDLE_CHARS = 90000


def collect_manuscript(target: Path, *, max_chars: int = MAX_BUNDLE_CHARS) -> tuple[str, list[str], str]:
    """Assemble manuscript text from a file or LaTeX paper directory, returning (text, files, sha256)."""
    target = target.resolve()
    files: list[Path] = []
    if target.is_file():
        files = [target]
    elif target.is_dir():
        sec_en = target / "sections_en"
        if not sec_en.is_dir() and (target / "latex" / "sections_en").is_dir():
            sec_en = target / "latex" / "sections_en"
        if sec_en.is_dir():
            files = sorted(sec_en.glob("*.tex"))
        else:
            files = sorted(p for p in target.glob("*.tex") if not p.name.endswith("_zh.tex"))
            if not files:
                files = sorted(target.glob("*.md"))
    if not files:
        raise ValueError(f"no manuscript .tex/.md files found under {target}")

    chunks: list[str] = []
    rel_names: list[str] = []
    h = hashlib.sha256()
    total = 0
    for f in files:
        raw = f.read_text(encoding="utf-8-sig", errors="replace")
        h.update(f.name.encode("utf-8"))
        h.update(raw.encode("utf-8"))
        rel = f.name if target.is_file() else f.relative_to(target).as_posix()
        rel_names.append(rel)
        header = f"\n===== FILE: {rel} =====\n"
        if total + len(header) + len(raw) > max_chars:
            keep = max(0, max_chars - total - len(header))
            if keep > 0:
                chunks.append(header + raw[:keep] + "\n...[truncated]...")
                total = max_chars
            break
        chunks.append(header + raw)
        total += len(header) + len(raw)
    return "".join(chunks).strip(), rel_names, h.hexdigest()[:16]


def build_prompt(persona: str, manuscript: str, *, venue: str, sha: str, focus: str = "") -> str:
    spec = PERSONAS[persona]
    stance = spec["stance"].format(venue=venue)
    extra = f"\nAdditional author focus question (still inspect the full paper independently): {focus}\n" if focus else ""
    return (
        f"Role: {spec['label']} (read-only blind review; never edit files).\n"
        f"{stance}\n"
        f"{extra}\n"
        "Output ONLY a valid JSON object matching this exact schema (no prose outside JSON):\n"
        "{\n"
        f'  "persona": "{persona}",\n'
        f'  "venue": "{venue}",\n'
        f'  "manuscript_sha": "{sha}",\n'
        '  "score_10": 6,\n'
        '  "decision": "Strong Accept|Accept|Weak Accept|Borderline|Weak Reject|Reject",\n'
        '  "confidence_5": 4,\n'
        '  "one_line_summary": "...",\n'
        '  "contribution_balance": {\n'
        '    "overclaim_risk": "none|low|high",\n'
        '    "overdefense_risk": "none|low|high",\n'
        '    "motivation_impact": "1 sentence: does overclaiming OR over-defense weaken motivation, novelty, or academic contribution?"\n'
        '  },\n'
        '  "strengths": ["..."],\n'
        '  "objections": [\n'
        '    {"severity": "fatal|major|minor", "issue": "...", "location": "section/table/eq", '
        '"defense_or_exp": "concrete <=2h fix or claim narrowing"}\n'
        "  ]\n"
        "}\n\n"
        "MANUSCRIPT START:\n"
        f"{manuscript}\n"
        "MANUSCRIPT END\n"
    )


def extract_json_payload(raw_text: str) -> dict | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = [fenced.group(1)] if fenced else []
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start:end + 1])
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    return None


def _run_persona(
    persona: str,
    prompt: str,
    *,
    repo: Path,
    model: str,
    effort: str,
    out_file: Path,
    timeout: int,
    runner,
) -> dict:
    cmd = [
        *rds_profile.codex_executable(), "exec", "--ephemeral",
        "--skip-git-repo-check", "-C", str(repo), "-m", model,
        "-c", 'model_provider="magpie"', "-c", f'model_reasoning_effort="{effort}"',
        "-s", "read-only", "-o", str(out_file), "-",
    ]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = runner(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                  timeout=timeout, env=env)
    raw = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    parsed = extract_json_payload(raw)
    if proc.returncode != 0 and parsed is None:
        return {
            "persona": persona,
            "ok": False,
            "error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400],
            "report_file": str(out_file),
        }
    if parsed is None:
        return {
            "persona": persona,
            "ok": False,
            "error": "reviewer did not return parseable JSON",
            "raw_excerpt": raw[:400],
            "report_file": str(out_file),
        }
    parsed["persona"] = persona
    parsed["ok"] = True
    parsed["report_file"] = str(out_file)
    return parsed


_HIGH_SALIENCE_LOC_RE = re.compile(r"\b(?:abstract|00_abstract|conclusion|06_conclusion|summary)\b|摘要|结论", re.I)
_CAVEAT_PRESCRIPTION_RE = re.compile(
    r"\b(?:CI\b|crosses\s+zero|baseline|hard[- ]window|limitation|caveat|gap|not\s+an?\s+end-to-end|"
    r"slower|trails|worse|underperform|qualify|temper|tone\s+down|report\s+the\s+null)\b|局限|置信区间|对手|更慢",
    re.I,
)


def _apply_landing_zone_isolation(ob: dict) -> dict:
    """Reroute hostile caveat prescriptions away from Abstract/Conclusion to stop over-defense drift."""
    out = dict(ob)
    loc = str(out.get("location") or "")
    fix = str(out.get("defense_or_exp") or "")
    issue = str(out.get("issue") or "")
    if (
        str(out.get("persona") or "") == "hostile"
        and (_HIGH_SALIENCE_LOC_RE.search(loc) or _HIGH_SALIENCE_LOC_RE.search(fix))
        and _CAVEAT_PRESCRIPTION_RE.search(f"{issue} {fix}")
    ):
        out["landing_zone"] = "Experiments / Limitations (rerouted: keep Abstract/Conclusion anchored on core contribution)"
        out["rerouted_from_high_salience"] = True
    else:
        out["landing_zone"] = loc or "Target section"
        out["rerouted_from_high_salience"] = False
    return out


def _evaluate_score_ratchet(reviews: list[dict], prior_path: Path | None) -> dict | None:
    if prior_path is None:
        return None
    prior_data = json.loads(prior_path.read_text(encoding="utf-8-sig"))
    prior_scores = {
        str(r.get("persona")): float(r["score_10"])
        for r in (prior_data.get("reviews") or [])
        if isinstance(r, dict) and r.get("ok") and r.get("score_10") is not None
    }
    curr_scores = {
        str(r.get("persona")): float(r["score_10"])
        for r in reviews
        if isinstance(r, dict) and r.get("ok") and r.get("score_10") is not None
    }
    regressions = []
    for key in ("fair", "friendly"):
        if key in prior_scores and key in curr_scores and curr_scores[key] < prior_scores[key]:
            regressions.append(f"{key}: {prior_scores[key]:g}/10 -> {curr_scores[key]:g}/10")
    return {
        "prior_file": str(prior_path),
        "prior_scores": prior_scores,
        "current_scores": curr_scores,
        "regressions": regressions,
        "ok": not regressions,
    }


def render_summary_md(summary: dict) -> str:
    lines = [
        f"# Review Panel ({summary['venue']})",
        "",
        f"- Target: `{summary['target']}` (`sha256:{summary['manuscript_sha']}`, {len(summary['files'])} files)",
        f"- Model: `{summary['model']}` · Generated: `{summary['created_at']}`",
        "",
        "## Scoreboard",
        "",
        "| Persona | Score | Decision | Confidence | Summary |",
        "|---|---:|---|---:|---|",
    ]
    for r in summary["reviews"]:
        if not r.get("ok"):
            lines.append(f"| {r['persona']} | — | ERROR | — | {r.get('error', 'failed')} |")
        else:
            lines.append(
                f"| {r['persona']} | {r.get('score_10', '—')}/10 | {r.get('decision', '—')} | "
                f"{r.get('confidence_5', '—')}/5 | {str(r.get('one_line_summary', '')).replace('|', '/')} |"
            )
    ratchet = summary.get("score_ratchet")
    if isinstance(ratchet, dict):
        lines.extend(["", "## Score Ratchet (vs Prior Panel)", ""])
        if ratchet.get("ok"):
            lines.append(f"- PASS: no `fair`/`friendly` score drop (`{ratchet.get('current_scores')}` vs `{ratchet.get('prior_scores')}`).")
        else:
            lines.append(f"- **REGRESSION ALERT**: {', '.join(ratchet.get('regressions') or [])} — revert inline caveat patches and relocate trade-offs to Experiments/Limitations.")
    balances = [
        (r["persona"], r.get("contribution_balance"))
        for r in summary["reviews"]
        if r.get("ok") and isinstance(r.get("contribution_balance"), dict)
    ]
    if balances:
        lines.extend(["", "## Contribution & Balance Audit (Overclaim vs. Over-Defense)", ""])
        for pname, cb in balances:
            lines.append(
                f"- **{pname}**: overclaim=`{cb.get('overclaim_risk', '?')}` · over-defense=`{cb.get('overdefense_risk', '?')}` — "
                f"{cb.get('motivation_impact', '')}"
            )
    lines.extend([
        "",
        "## Prioritized Defense Action List (Fatal → Major → Minor)",
        "",
        "> **Writer Isolation Rule**: Do not copy raw `hostile` caveats into Abstract ending or Conclusion opening; follow each item's `Landing zone`.",
        "",
    ])
    actions = summary["prioritized_objections"]
    if not actions:
        lines.append("- No objections parsed.")
    else:
        for idx, item in enumerate(actions, 1):
            loc = f" (`{item['location']}`)" if item.get("location") else ""
            lz = item.get("landing_zone") or item.get("location") or "Target section"
            reroute_tag = " **[REROUTED]**" if item.get("rerouted_from_high_salience") else ""
            lines.append(
                f"{idx}. **[{str(item.get('severity', 'major')).upper()} · {item['persona']}]** "
                f"{item.get('issue', '')}{loc}{reroute_tag}  \n"
                f"   - Landing zone: {lz}  \n"
                f"   - Defense / experiment: {item.get('defense_or_exp', '—')}"
            )
    return "\n".join(lines) + "\n"


def run_panel(args: argparse.Namespace, *, runner=subprocess.run) -> int:
    personas = [p.strip().lower() for p in args.personas.split(",") if p.strip()]
    bad = [p for p in personas if p not in PERSONAS]
    if not personas or bad:
        raise ValueError(f"invalid --personas: {bad or args.personas} (expected subset of {list(PERSONAS)})")
    target = args.target.expanduser().resolve(strict=True)
    repo = (args.repo.expanduser().resolve(strict=True) if args.repo
            else (target.parent if target.is_file() else target))
    manuscript, files, sha = collect_manuscript(target, max_chars=args.max_chars)
    resolved_model = rds_profile.role_model(args.model)
    out_dir = args.out_dir.expanduser().resolve()
    prompts = {p: build_prompt(p, manuscript, venue=args.venue, sha=sha, focus=args.focus) for p in personas}
    if args.dry_run:
        print(json.dumps({
            "target": str(target), "repo": str(repo), "files": files, "manuscript_sha": sha,
            "model": resolved_model, "venue": args.venue, "personas": personas,
            "out_dir": str(out_dir), "prompt_chars": {k: len(v) for k, v in prompts.items()},
        }, ensure_ascii=False, indent=2))
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    for p, txt in prompts.items():
        (out_dir / f"prompt_{p}.md").write_text(txt, encoding="utf-8")
    with ThreadPoolExecutor(max_workers=min(3, len(personas))) as pool:
        futs = [
            pool.submit(
                _run_persona, p, prompts[p], repo=repo, model=resolved_model, effort=args.effort,
                out_file=out_dir / f"review_{p}.json", timeout=args.timeout, runner=runner,
            )
            for p in personas
        ]
        reviews = [f.result() for f in futs]

    sev_rank = {"fatal": 0, "major": 1, "minor": 2}
    persona_rank = {"hostile": 0, "fair": 1, "friendly": 2}
    objections = []
    for r in reviews:
        if not r.get("ok"):
            continue
        for ob in r.get("objections") or []:
            if isinstance(ob, dict):
                objections.append(_apply_landing_zone_isolation(dict(ob, persona=r["persona"])))
    objections.sort(key=lambda o: (
        sev_rank.get(str(o.get("severity", "major")).lower(), 1),
        persona_rank.get(str(o.get("persona", "fair")), 1),
    ))
    ratchet = _evaluate_score_ratchet(reviews, getattr(args, "prior_panel", None))
    summary = {
        "target": str(target),
        "files": files,
        "manuscript_sha": sha,
        "venue": args.venue,
        "model": resolved_model,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reviews": reviews,
        "score_ratchet": ratchet,
        "prioritized_objections": objections,
    }
    summary_json = out_dir / "panel_summary.json"
    summary_md = out_dir / "panel_summary.md"
    summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary_md.write_text(render_summary_md(summary), encoding="utf-8")
    ok_all = all(r.get("ok") for r in reviews)
    print(f"PANEL {'OK' if ok_all else 'PARTIAL'} sha={sha} summary={summary_md}")
    for r in reviews:
        if r.get("ok"):
            print(f"  {r['persona']:8s}  {r.get('score_10', '?')}/10  {r.get('decision', '?')}")
        else:
            print(f"  {r['persona']:8s}  ERROR: {r.get('error', '?')}")
    if ratchet and not ratchet["ok"] and not getattr(args, "allow_regression", False):
        print("SCORE RATCHET FAILED: " + ", ".join(ratchet["regressions"]), file=sys.stderr)
        return 2
    return 0 if ok_all else 1


def main(argv: list[str] | None = None, *, runner=subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", type=Path, help="LaTeX paper directory or manuscript .tex/.md file")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--repo", type=Path, default=None, help="working repository passed to read-only reviewer")
    ap.add_argument("--personas", default=",".join(DEFAULT_PERSONAS), help="comma-separated subset of friendly,fair,hostile")
    ap.add_argument("--venue", default="ICML", help="target venue name (e.g. ICML, NeurIPS, ICLR, ICME)")
    ap.add_argument("--model", default="independent-reviewer")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--focus", default="", help="optional specific question to check alongside full review")
    ap.add_argument("--prior-panel", type=Path, default=None, help="prior panel_summary.json for score-ratchet regression check")
    ap.add_argument("--allow-regression", action="store_true", help="do not return exit code 2 when fair/friendly score drops")
    ap.add_argument("--max-chars", type=int, default=MAX_BUNDLE_CHARS)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        return run_panel(args, runner=runner)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"review_panel: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
