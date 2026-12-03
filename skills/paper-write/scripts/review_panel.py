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


_TEX_INPUT_RE = re.compile(r"(?<!\\)%[^\n]*|\\input\{([^}]+)\}")


def _expand_tex_inputs(text: str, *, base_dirs: list[Path], seen: set[Path], depth: int = 0) -> str:
    if depth >= 3:
        return text

    def _repl(m: re.Match) -> str:
        rel = m.group(1)
        if not rel:
            return m.group(0)
        rel_clean = rel.strip()
        if not rel_clean:
            return m.group(0)
        cand_names = [rel_clean] if rel_clean.endswith(".tex") else [f"{rel_clean}.tex", rel_clean]
        for base in base_dirs:
            for name in cand_names:
                cand = (base / name).resolve()
                if cand.is_file() and cand not in seen:
                    inc = cand.read_text(encoding="utf-8-sig", errors="replace")
                    expanded = _expand_tex_inputs(
                        inc,
                        base_dirs=[cand.parent, *base_dirs],
                        seen=seen | {cand},
                        depth=depth + 1,
                    )
                    return f"\n% --- BEGIN \\input{{{rel_clean}}} ---\n{expanded.rstrip()}\n% --- END \\input{{{rel_clean}}} ---\n"
        return m.group(0)

    return _TEX_INPUT_RE.sub(_repl, text)


def collect_manuscript(target: Path, *, max_chars: int = MAX_BUNDLE_CHARS) -> tuple[str, list[str], str]:
    """Assemble manuscript text from a file or LaTeX paper directory, returning (text, files, sha256)."""
    target = target.resolve()
    files: list[Path] = []
    if target.is_file():
        files = [target]
    elif target.is_dir():
        sec_dir = None
        for cand_dir in (
            target / "sections_en",
            target / "latex" / "sections_en",
            target / "sections_zh",
            target / "latex" / "sections_zh",
        ):
            if cand_dir.is_dir() and (any(cand_dir.glob("*.tex")) or any(cand_dir.glob("*.md"))):
                sec_dir = cand_dir
                break
        if sec_dir is not None:
            files = sorted(sec_dir.glob("*.tex")) or sorted(sec_dir.glob("*.md"))
        else:
            all_tex = sorted(target.glob("*.tex"))
            files = [p for p in all_tex if not p.name.endswith("_zh.tex")] or all_tex
            if not files:
                files = sorted(target.glob("*.md"))
    if not files:
        raise ValueError(f"no manuscript .tex/.md files found under {target}")

    base_dirs = [target.parent] if target.is_file() else [d for d in (target / "latex", target) if d.is_dir()]
    chunks: list[str] = []
    rel_names: list[str] = []
    h = hashlib.sha256()
    total = 0
    for f in files:
        raw = f.read_text(encoding="utf-8-sig", errors="replace")
        if f.suffix.lower() == ".tex":
            raw = _expand_tex_inputs(raw, base_dirs=[f.parent, *base_dirs], seen={f.resolve()})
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
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    for cand in reversed(fenced):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    dec = json.JSONDecoder()
    found: list[dict] = []
    pos = 0
    while (idx := text.find("{", pos)) >= 0:
        try:
            obj, end = dec.raw_decode(text, idx)
            if isinstance(obj, dict):
                found.append(obj)
                pos = end
                continue
        except ValueError:
            pass
        pos = idx + 1
    for obj in reversed(found):
        if any(k in obj for k in ("score_10", "decision", "objections", "persona")):
            return obj
    return found[-1] if found else None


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
    manuscript_sha: str = "",
) -> dict:
    # Remove any stale report from an earlier run before invoking the subprocess so a crash never reuses old output.
    prior_backup: bytes | None = None
    if out_file.is_file():
        try:
            prior_backup = out_file.read_bytes()
            out_file.unlink()
        except OSError:
            prior_backup = None
    cmd = [
        *rds_profile.codex_executable(), "exec", "--ephemeral",
        "--skip-git-repo-check", "-C", str(repo), "-m", model,
        "-c", 'model_provider="magpie"', "-c", f'model_reasoning_effort="{effort}"',
        "-s", "read-only", "-o", str(out_file), "-",
    ]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
    proc = runner(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                  timeout=timeout, env=env, **win_kw)
    if proc.returncode != 0:
        if prior_backup is not None and not out_file.is_file():
            out_file.with_suffix(".prev.json").write_bytes(prior_backup)
        return {
            "persona": persona,
            "ok": False,
            "error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400],
            "report_file": str(out_file),
        }
    raw = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    parsed = extract_json_payload(raw)
    if parsed is None:
        return {
            "persona": persona,
            "ok": False,
            "error": "reviewer did not return parseable JSON",
            "raw_excerpt": raw[:400],
            "report_file": str(out_file),
        }
    score_val = _parse_score(parsed.get("score_10"))
    has_summary = bool(str(parsed.get("decision") or "").strip() or str(parsed.get("one_line_summary") or "").strip())
    if score_val is None or not has_summary:
        return {
            "persona": persona,
            "ok": False,
            "error": "reviewer returned incomplete JSON (requires valid score_10 and decision/one_line_summary)",
            "raw_excerpt": raw[:400],
            "report_file": str(out_file),
        }
    parsed["persona"] = persona
    if manuscript_sha:
        parsed["manuscript_sha"] = manuscript_sha
    parsed["ok"] = True
    parsed["report_file"] = str(out_file)
    return parsed


_HIGH_SALIENCE_LOC_RE = re.compile(
    r"(?:^|[\s/\\_\-.:(\[])(?:abstract|conclusions?|summary)(?:$|[\s/\\_\-.:)\],;])|"
    r"\b\d{1,2}_(?:abstract|conclusions?)(?:\.tex|\.md)?\b|摘要|结论",
    re.I,
)
_CAVEAT_PRESCRIPTION_RE = re.compile(
    r"\b(?:CI\b|crosses\s+zero|baselines?|hard[- ]window|limitations?|caveats?|gaps?|"
    r"not\s+an?\s+end-to-end|slower|trails?|worse|underperforms?|qualify|temper|"
    r"tone\s+down|report\s+the\s+null|lags?\s+behind|falls?\s+short)\b|"
    r"局限|置信区间|对手|更慢|落后|弱于",
    re.I,
)
_OVERCLAIM_OR_FACTUAL_RE = re.compile(
    r"\b(?:overclaim\w*|overstat\w*|exaggerat\w*|contradict\w*|inconsistent|mismatch\w*|"
    r"disagree\w*|does\s+not\s+match|false(?:ly)?|inaccurate|incorrect|misstat\w*|"
    r"mislead\w*|unsupported|unsubstantiated|wrong\s+number|fabricat\w*|"
    r"claims?\s+[^.]{0,60}\b(?:but|yet|while|whereas|contrary)|"
    r"(?:correct|fix|retract|remove)\s+(?:the\s+)?(?:abstract|conclusion|speed|accuracy|performance|false|unsupported)?\s*claims?)\b|"
    r"夸大|过度宣称|与表[^\n]{0,12}(?:不符|矛盾)|数值不符|失实|无依据|错误宣称",
    re.I,
)


def _apply_landing_zone_isolation(ob: dict) -> dict:
    """Reroute hostile caveat prescriptions away from Abstract/Conclusion while keeping fatal overclaims in place."""
    out = dict(ob)
    loc = str(out.get("location") or "")
    fix = str(out.get("defense_or_exp") or "")
    issue = str(out.get("issue") or "")
    severity = str(out.get("severity") or "").strip().lower()
    combined = f"{issue} {fix}"
    is_fatal_overclaim = severity == "fatal" and bool(_OVERCLAIM_OR_FACTUAL_RE.search(combined))
    if (
        str(out.get("persona") or "") == "hostile"
        and not is_fatal_overclaim
        and (_HIGH_SALIENCE_LOC_RE.search(loc) or _HIGH_SALIENCE_LOC_RE.search(fix))
        and _CAVEAT_PRESCRIPTION_RE.search(combined)
    ):
        out["landing_zone"] = "Experiments / Limitations (rerouted: keep Abstract/Conclusion anchored on core contribution)"
        out["rerouted_from_high_salience"] = True
    else:
        out["landing_zone"] = loc or "Target section"
        out["rerouted_from_high_salience"] = False
    return out


def _parse_score(val: object) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", val)
        if m:
            return float(m.group(1))
    return None


def _validate_prior_panel(prior_path: Path) -> dict:
    if not prior_path.is_file():
        raise ValueError(f"--prior-panel file not found: {prior_path}")
    try:
        data = json.loads(prior_path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"--prior-panel is not valid JSON ({prior_path}): {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("reviews"), list):
        raise ValueError(f"--prior-panel must be a JSON object with a 'reviews' list: {prior_path}")
    return data


def _norm_target(raw: object) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        return os.path.normcase(str(Path(s).expanduser().resolve()))
    except OSError:
        return os.path.normcase(s)


def _discover_prior_panel(
    out_dir: Path, *, target: Path | None = None, venue: str = "", model: str = ""
) -> Path | None:
    parent = out_dir.parent
    if not parent.is_dir():
        return None
    out_res = out_dir.resolve()
    want_target = _norm_target(target) if target is not None else ""
    want_venue = venue.strip().lower()
    want_model = model.strip().lower()
    cands: list[tuple[str, int, Path]] = []
    for p in parent.glob("*/panel_summary.json"):
        if p.parent.resolve() == out_res or not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("reviews"), list):
            continue
        if want_target:
            rec_target = _norm_target(data.get("target"))
            if not rec_target or rec_target != want_target:
                continue
        if want_venue:
            rec_venue = str(data.get("venue") or "").strip().lower()
            if rec_venue and rec_venue != want_venue:
                continue
        if want_model:
            rec_model = str(data.get("model") or "").strip().lower()
            if rec_model and rec_model != want_model:
                continue
        created = str(data.get("created_at") or "")
        cands.append((created, p.stat().st_mtime_ns, p))
    if not cands:
        return None
    cands.sort(key=lambda item: (item[0], item[1], str(item[2])))
    return cands[-1][2]


def _evaluate_score_ratchet(reviews: list[dict], prior_path: Path | None, prior_data: dict | None = None) -> dict | None:
    if prior_path is None:
        return None
    if prior_data is None:
        prior_data = _validate_prior_panel(prior_path)
    prior_scores: dict[str, float] = {}
    for r in (prior_data.get("reviews") or []):
        if isinstance(r, dict) and r.get("ok"):
            sc = _parse_score(r.get("score_10"))
            if sc is not None:
                prior_scores[str(r.get("persona"))] = sc
    curr_scores: dict[str, float] = {}
    for r in reviews:
        if isinstance(r, dict) and r.get("ok"):
            sc = _parse_score(r.get("score_10"))
            if sc is not None:
                curr_scores[str(r.get("persona"))] = sc
    requested_personas = {str(r.get("persona")) for r in reviews if isinstance(r, dict)}
    regressions = []
    missing = []
    for key in ("fair", "friendly"):
        if key in prior_scores:
            if key not in curr_scores:
                missing.append(key)
            elif curr_scores[key] < prior_scores[key]:
                regressions.append(f"{key}: {prior_scores[key]:g}/10 -> {curr_scores[key]:g}/10")
        elif key == "fair" and key in requested_personas and key not in curr_scores:
            missing.append(key)
    status = "FAIL" if regressions else ("INCOMPLETE" if missing else "PASS")
    return {
        "prior_file": str(prior_path),
        "prior_scores": prior_scores,
        "current_scores": curr_scores,
        "regressions": regressions,
        "missing": missing,
        "status": status,
        "ok": status == "PASS",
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
        status = ratchet.get("status") or ("PASS" if ratchet.get("ok") else "FAIL")
        if status == "PASS":
            lines.append(f"- PASS: no `fair`/`friendly` score drop (`{ratchet.get('current_scores')}` vs `{ratchet.get('prior_scores')}`).")
        elif status == "INCOMPLETE":
            missing_str = ", ".join(ratchet.get("missing") or ["fair"])
            lines.append(f"- **INCOMPLETE**: missing current score for `{missing_str}` (`{ratchet.get('current_scores')}` vs `{ratchet.get('prior_scores')}`); cannot confirm non-regression.")
        else:
            lines.append(f"- **REGRESSION ALERT**: {', '.join(ratchet.get('regressions') or [ratchet.get('error', 'ratchet failed')])} — revert inline caveat patches and relocate trade-offs to Experiments/Limitations.")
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
    boost = rds_profile.active_gpt_boost()
    default_personas = "friendly,fair,hostile" if boost.get("full_review_panel") else ",".join(DEFAULT_PERSONAS)
    raw_personas = args.personas if args.personas is not None else default_personas
    effective_effort = args.effort or boost.get("effort", "high")
    personas = [p.strip().lower() for p in raw_personas.split(",") if p.strip()]
    bad = [p for p in personas if p not in PERSONAS]
    if not personas or bad:
        raise ValueError(f"invalid --personas: {bad or raw_personas} (expected subset of {list(PERSONAS)})")
    target = args.target.expanduser().resolve(strict=True)
    repo = (args.repo.expanduser().resolve(strict=True) if args.repo
            else (target.parent if target.is_file() else target))
    manuscript, files, sha = collect_manuscript(target, max_chars=args.max_chars)
    resolved_model = rds_profile.role_model(args.model)
    out_dir = args.out_dir.expanduser().resolve()
    no_ratchet = bool(getattr(args, "no_ratchet", False))
    raw_prior = getattr(args, "prior_panel", None)
    prior_path: Path | None = None
    prior_data: dict | None = None
    if not no_ratchet:
        if raw_prior is not None:
            prior_path = raw_prior.expanduser().resolve()
            prior_data = _validate_prior_panel(prior_path)
        else:
            prior_path = _discover_prior_panel(out_dir, target=target, venue=args.venue, model=resolved_model)
            if prior_path is not None:
                prior_data = _validate_prior_panel(prior_path)
    prompts = {p: build_prompt(p, manuscript, venue=args.venue, sha=sha, focus=args.focus) for p in personas}
    if args.dry_run:
        print(json.dumps({
            "target": str(target), "repo": str(repo), "files": files, "manuscript_sha": sha,
            "model": resolved_model, "venue": args.venue, "personas": personas, "effort": effective_effort,
            "out_dir": str(out_dir), "prior_panel": str(prior_path) if prior_path else None,
            "prompt_chars": {k: len(v) for k, v in prompts.items()},
        }, ensure_ascii=False, indent=2))
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    for p, txt in prompts.items():
        (out_dir / f"prompt_{p}.md").write_text(txt, encoding="utf-8")
    with ThreadPoolExecutor(max_workers=min(3, len(personas))) as pool:
        futs = [
            pool.submit(
                _run_persona, p, prompts[p], repo=repo, model=resolved_model, effort=effective_effort,
                out_file=out_dir / f"review_{p}.json", timeout=args.timeout, runner=runner,
                manuscript_sha=sha,
            )
            for p in personas
        ]
        reviews = [f.result() for f in futs]

    sev_rank = {"fatal": 0, "major": 1, "minor": 2}
    persona_rank = {"fair": 0, "hostile": 1, "friendly": 2}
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
    summary = {
        "target": str(target),
        "files": files,
        "manuscript_sha": sha,
        "venue": args.venue,
        "model": resolved_model,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reviews": reviews,
        "score_ratchet": None,
        "prioritized_objections": objections,
    }
    summary_json = out_dir / "panel_summary.json"
    summary_md = out_dir / "panel_summary.md"
    # Always persist paid LLM review outputs before running score ratchet evaluation.
    summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary_md.write_text(render_summary_md(summary), encoding="utf-8")

    ratchet: dict | None = None
    if prior_path is not None:
        try:
            ratchet = _evaluate_score_ratchet(reviews, prior_path, prior_data=prior_data)
        except Exception as exc:
            ratchet = {
                "prior_file": str(prior_path),
                "prior_scores": {},
                "current_scores": {},
                "regressions": [],
                "missing": [],
                "status": "ERROR",
                "error": str(exc),
                "ok": False,
            }
        summary["score_ratchet"] = ratchet
        summary_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary_md.write_text(render_summary_md(summary), encoding="utf-8")
    ok_all = all(r.get("ok") for r in reviews)
    print(f"PANEL {'OK' if ok_all else 'PARTIAL'} sha={sha} summary={summary_md}")
    for r in reviews:
        if r.get("ok"):
            print(f"  {r['persona']:8s}  {r.get('score_10', '?')}/10  {r.get('decision', '?')}")
        else:
            print(f"  {r['persona']:8s}  ERROR: {r.get('error', '?')}")
    if ratchet and ratchet.get("regressions") and not getattr(args, "allow_regression", False):
        print("SCORE RATCHET FAILED: " + ", ".join(ratchet["regressions"]), file=sys.stderr)
        return 2
    if ratchet and ratchet.get("status") in ("INCOMPLETE", "ERROR") and not getattr(args, "allow_regression", False):
        detail = ", ".join(ratchet.get("missing") or []) or str(ratchet.get("error") or ratchet.get("status"))
        print(f"SCORE RATCHET {ratchet['status']}: {detail}", file=sys.stderr)
        return 1
    return 0 if ok_all else 1


def main(argv: list[str] | None = None, *, runner=subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", type=Path, help="LaTeX paper directory or manuscript .tex/.md file")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--repo", type=Path, default=None, help="working repository passed to read-only reviewer")
    ap.add_argument("--personas", default=None, help="comma-separated subset of friendly,fair,hostile")
    ap.add_argument("--venue", default="ICML", help="target venue name (e.g. ICML, NeurIPS, ICLR, ICME)")
    ap.add_argument("--model", default="independent-reviewer")
    ap.add_argument("--effort", default=None)
    ap.add_argument("--focus", default="", help="optional specific question to check alongside full review")
    ap.add_argument("--prior-panel", type=Path, default=None, help="prior panel_summary.json for score-ratchet regression check (auto-discovered if omitted)")
    ap.add_argument("--no-ratchet", action="store_true", help="skip automatic score-ratchet comparison against prior panels")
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
