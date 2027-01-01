"""Deterministic doc-to-code hygiene checks replacing prose reminders in RDS v7."""

from __future__ import annotations

import ast
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE_NAMES = {"__pycache__", ".pytest_cache", ".hypothesis"}
EXEMPT_PROVENANCE_MD = {"notice.md", "vendored.md", "changelog.md"}

CHARTER_SKILL_MD_MAX_LINES = 60
CHARTER_MUST_READ_MAX_FILES = 2
CHARTER_MUST_READ_MAX_BYTES = 12_288
CHARTER_PYTHON_MAX_LINES = 1_000

# v8.28.15 Round 2 UTF-8 byte hard caps per skill (decoded UTF-8 length for JSON strings).
SKILL_LEAN_BYTE_CAPS: dict[str, dict[str, object]] = {
    "research-gate": {
        "skill_md": 3_584,
        "must_read": 3_584,
        "top_then": 256,
        "subroute_then": 221,
        "subroute_orig": {"handoff": 208},
    },
    "research-lead": {
        "skill_md": 3_072,
        "must_read": 3_072,
        "top_then": 256,
        "subroute_then": 148,
        "subroute_orig": {"plain-habits": 170},
    },
    "paper-write": {
        "skill_md": 2_816,
        "must_read": 7_424,
        "must_read_required": ("SKILL.md", "references/writing-craft.md"),
        "file_caps": {"references/writing-craft.md": 4_608},
        "top_then": 192,
        "subroute_then": 192,
        "subroute_orig": {"method-story": 354, "objection": 219, "revise": 475},
    },
    "paper-figure-craft": {
        "skill_md": 2_560,
        "must_read": 2_560,
        "top_then": 256,
        "subroute_then": 256,
        "subroute_orig": {},
    },
    "latex-typeset": {
        "skill_md": 2_816,
        "must_read": 2_816,
        "must_read_forbidden": ("references/venue-recipes.md",),
        "top_then": 256,
        "subroute_then": 256,
        "subroute_orig": {},
    },
}

# Shrinking allowlist of legacy Python modules above CHARTER_PYTHON_MAX_LINES (1,000).
# Rule 2 of CHARTER.md: never add new entries or raise existing ceilings; lower or remove
# entries as legacy monoliths are split into cohesive submodules.
_LEGACY_LINE_CAP_ALLOWLIST: dict[str, int] = {}

# v9.2.2 readability decompression adjusted paper-write aggregate cap after expanding
# 201 semicolon-packed >180-char lines in review_panel/review_rubric_lib into readable submodules
# (every .py module stays strictly <= 1,000L Charter ceiling with 0 legacy allowlist entries).
SKILL_TOTAL_LOC_COMBINED_CAP = 14_450
SKILL_TOTAL_LOC_CAPS: dict[str, int] = {
    "paper-write": 10_000,
    "paper-figure-craft": 2_800,
    "latex-typeset": 1_000,
    "research-lead": 900,
}
RESEARCH_GATE_LOC_CAP = 6_800
_BINARY_ASSET_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".pyc", ".zip", ".gz"}

_SPEC = importlib.util.spec_from_file_location("check_routes", ROOT / "scripts" / "check_routes.py")
check_routes = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_routes)

_SCRIPT_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_/-])((?:scripts|skills/[A-Za-z0-9_-]+/scripts(?:/[A-Za-z0-9_-]+)?|extras/(?:collab|ops))/[A-Za-z0-9_]+\.py)\b"
)
_CLI_INVOCATION_RE = re.compile(
    r"python(?:\s+-[BEsqX]+(?:\s+utf8)?)*\s+(?:<[^>]+>/)?"
    r"((?:scripts|skills/[A-Za-z0-9_-]+/scripts(?:/[A-Za-z0-9_-]+)?|extras/(?:collab|ops))/[A-Za-z0-9_]+\.py)"
    r"([^\n`]*)"
)
_LONG_FLAG_RE = re.compile(r"(--[a-z0-9][a-z0-9-]*)")


def _resolve_doc_script(repo_root: Path, md_path: Path, script_rel: str) -> Path | None:
    direct = repo_root / script_rel
    if direct.is_file():
        return direct
    try:
        rel_parts = md_path.relative_to(repo_root).parts
    except ValueError:
        rel_parts = ()
    if len(rel_parts) >= 2 and rel_parts[0] == "skills" and script_rel.startswith("scripts/"):
        skill_cand = repo_root / "skills" / rel_parts[1] / script_rel
        if skill_cand.is_file():
            return skill_cand
    return None


@functools.cache
def _script_corpus_and_help(script_path: Path) -> str:
    """Fast local text + sibling helper modules, falling back to cached --help when needed."""
    chunks = [script_path.read_text(encoding="utf-8", errors="replace")]
    for sib in sorted(script_path.parent.glob(f"{script_path.stem}_*.py")):
        chunks.append(sib.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


@functools.cache
def _script_cli_help(script_path: Path, subcmd: str = "") -> str:
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(script_path)]
    if subcmd:
        cmd.append(subcmd)
    cmd.append("--help")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=15)
    return (proc.stdout or "") + "\n" + (proc.stderr or "")


def check_cli_invocations(repo_root: Path, md_paths: list[Path]) -> list[str]:
    """Verify every referenced RDS Python script exists and every documented --long-flag is real."""
    errors: list[str] = []
    for md in md_paths:
        rel_doc = md.relative_to(repo_root).as_posix()
        raw_text = md.read_text(encoding="utf-8-sig", errors="replace")
        for sref in sorted(set(_SCRIPT_REF_RE.findall(raw_text))):
            if _resolve_doc_script(repo_root, md, sref) is None:
                errors.append(f"Missing script in {rel_doc}: {sref}")

        joined = re.sub(r"\\\r?\n\s*", " ", raw_text)
        for m in _CLI_INVOCATION_RE.finditer(joined):
            sref, tail = m.group(1), m.group(2)
            spath = _resolve_doc_script(repo_root, md, sref)
            if spath is None:
                continue
            # Stop before shell operators or chained commands (&&, |, ;)
            tail_cmd = re.split(r"\s*(?:&&|\|\||;|\|)\s*", tail, maxsplit=1)[0]
            tokens = tail_cmd.strip().split()
            subcmd = tokens[0] if tokens and re.fullmatch(r"[a-z][a-z0-9_-]*", tokens[0]) else ""
            corpus = _script_corpus_and_help(spath)
            for flag in _LONG_FLAG_RE.findall(tail_cmd):
                if flag in corpus:
                    continue
                help_txt = _script_cli_help(spath, subcmd) + "\n" + _script_cli_help(spath, "")
                if flag not in help_txt:
                    errors.append(f"Unknown CLI flag in {rel_doc} for {sref}: {flag}")
    return errors


def find_orphan_skill_references(repo_root: Path) -> list[str]:
    """Return skills/*/references/**/*.md files unreachable from SKILL.md, triggers, manifests, or code."""
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        return []

    non_ref_sources: list[str] = []
    for cur_root, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [
            d for d in dirnames
            if d not in {".git", "__pycache__", ".pytest_cache", ".hypothesis", "node_modules", ".venv", "papers"}
        ]
        cur_p = Path(cur_root)
        for fn in filenames:
            p = cur_p / fn
            rel = p.relative_to(repo_root).as_posix()
            if rel.startswith("skills/") and "/references/" in rel:
                continue
            if p.suffix.lower() in {".py", ".json", ".md", ".yml", ".yaml"}:
                non_ref_sources.append(p.read_text(encoding="utf-8", errors="replace"))
    external_blob = "\n".join(non_ref_sources)

    all_ref_md: dict[str, Path] = {}
    for sdir in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        rdir = sdir / "references"
        if not rdir.is_dir():
            continue
        for md in sorted(rdir.rglob("*.md")):
            rel = md.relative_to(repo_root).as_posix()
            if "papers" in md.relative_to(rdir).parts:
                continue
            if md.name.lower() in EXEMPT_PROVENANCE_MD or md.name.lower().startswith(("license", "changelog")):
                continue
            all_ref_md[rel] = md

    # Seed reachable set from external code/tests/SKILL.md/triggers.json, then close over Markdown links
    reachable: set[str] = set()
    for rel, md in all_ref_md.items():
        sub_from_skill = md.relative_to(skills_dir / rel.split("/")[1]).as_posix()
        base = md.name
        generic = base.lower() in {"readme.md", "workflow.md", "index.md", "source.md"}
        if rel in external_blob or sub_from_skill in external_blob or (not generic and base in external_blob):
            reachable.add(rel)

    changed = True
    link_re = re.compile(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)")
    while changed:
        changed = False
        for rel in list(reachable):
            md = all_ref_md.get(rel)
            if md is None:
                continue
            txt = md.read_text(encoding="utf-8-sig", errors="replace")
            for target in link_re.findall(txt):
                if re.match(r"^[A-Za-z][\w+.-]*:", target) or target.startswith(("<", "/")):
                    continue
                cand = (md.parent / target).resolve()
                try:
                    cand_rel = cand.relative_to(repo_root.resolve()).as_posix()
                except ValueError:
                    continue
                if cand_rel in all_ref_md and cand_rel not in reachable:
                    reachable.add(cand_rel)
                    changed = True

    return sorted(set(all_ref_md) - reachable)


def extract_figure_accept_threshold(repo_root: Path) -> int | None:
    cand = repo_root / "rds" / "doc" / "fig_audit.py"
    if not cand.is_file():
        cand = repo_root / "skills" / "paper-figure-craft" / "scripts" / "audit_figure_taste.py"
    src = cand.read_text(encoding="utf-8")
    m = re.search(r'"ACCEPT"\s+if\s+total\s*>=\s*(\d+)', src)
    return int(m.group(1)) if m else None


def check_figure_taste_threshold_parity(repo_root: Path) -> list[str]:
    accept_min = extract_figure_accept_threshold(repo_root)
    errors: list[str] = []
    targets = [
        repo_root / "README.md",
        repo_root / "README.zh-CN.md",
        repo_root / "skills" / "paper-figure-craft" / "SKILL.md",
        repo_root / "skills" / "paper-figure-craft" / "references" / "taste-rubric-and-benchmarks.md",
    ]
    pat = re.compile(r"audit_figure_taste\.py[^\n]{0,40}?(?:>=|≥)\s*(\d+)")
    for p in targets:
        if not p.is_file():
            continue
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            for m in pat.finditer(line):
                val = int(m.group(1))
                if accept_min is None:
                    errors.append(
                        f"{p.relative_to(repo_root).as_posix()}:{lineno} cites stale audit_figure_taste threshold {val} (gate now uses PASS/FAIL)"
                    )
                elif val != accept_min:
                    errors.append(
                        f"{p.relative_to(repo_root).as_posix()}:{lineno} cites audit_figure_taste threshold {val} != {accept_min}"
                    )
    return errors


def check_skill_context_budgets(repo_root: Path) -> list[str]:
    """Enforce CHARTER.md Rule 2: SKILL.md <= 60 lines, must_read <= 2 files & <= 12,288 UTF-8 bytes."""
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        return []
    errors: list[str] = []
    for sdir in sorted(p for p in skills_dir.iterdir() if (p / "SKILL.md").is_file()):
        sfile = sdir / "SKILL.md"
        rel_skill = sfile.relative_to(repo_root).as_posix()
        n_lines = len(sfile.read_text(encoding="utf-8-sig").splitlines())
        if n_lines > CHARTER_SKILL_MD_MAX_LINES:
            errors.append(f"Charter SKILL.md line budget exceeded for {rel_skill}: {n_lines} > {CHARTER_SKILL_MD_MAX_LINES}")

        trig = sdir / "triggers.json"
        if not trig.is_file():
            continue
        rel_trig = trig.relative_to(repo_root).as_posix()
        cfg = json.loads(trig.read_text(encoding="utf-8-sig"))
        must_read = cfg.get("must_read", [])
        if not isinstance(must_read, list):
            errors.append(f"Invalid must_read (expected list) in {rel_trig}")
            continue
        if len(must_read) > CHARTER_MUST_READ_MAX_FILES:
            errors.append(
                f"Charter must_read file budget exceeded in {rel_trig}: {len(must_read)} > {CHARTER_MUST_READ_MAX_FILES}"
            )
        total_bytes = 0
        for rel in must_read:
            if not isinstance(rel, str) or not (sdir / rel).is_file():
                errors.append(f"Missing must_read target in {rel_trig}: {rel}")
                continue
            total_bytes += len((sdir / rel).read_text(encoding="utf-8-sig").encode("utf-8"))
        if total_bytes > CHARTER_MUST_READ_MAX_BYTES:
            errors.append(
                f"Charter must_read byte budget exceeded in {rel_trig}: {total_bytes} > {CHARTER_MUST_READ_MAX_BYTES}"
            )
    return errors


def check_skill_lean_byte_caps(repo_root: Path) -> list[str]:
    """Enforce v8.28.15 Round 2 UTF-8 byte caps on SKILL.md, writing-craft.md, must_read totals, and trigger `then`s."""
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        return []
    errors: list[str] = []
    for skill, spec in SKILL_LEAN_BYTE_CAPS.items():
        sdir = skills_dir / skill
        if not sdir.is_dir():
            continue
        sfile = sdir / "SKILL.md"
        if not sfile.is_file():
            errors.append(f"Missing SKILL.md for {skill}")
            continue
        skill_bytes = len(sfile.read_text(encoding="utf-8-sig").encode("utf-8"))
        if skill_bytes > int(spec["skill_md"]):
            errors.append(f"Lean SKILL.md byte cap exceeded for {skill}: {skill_bytes} > {spec['skill_md']}")

        for rel_extra, cap_extra in dict(spec.get("file_caps") or {}).items():
            epath = sdir / rel_extra
            if not epath.is_file():
                errors.append(f"Missing budgeted file {skill}/{rel_extra}")
                continue
            ebytes = len(epath.read_text(encoding="utf-8-sig").encode("utf-8"))
            if ebytes > int(cap_extra):
                errors.append(f"Lean file byte cap exceeded for {skill}/{rel_extra}: {ebytes} > {cap_extra}")

        trig = sdir / "triggers.json"
        if not trig.is_file():
            errors.append(f"Missing triggers.json for {skill}")
            continue
        cfg = json.loads(trig.read_text(encoding="utf-8-sig"))
        must_read = cfg.get("must_read") or []
        for req in spec.get("must_read_required") or ():
            if req not in must_read:
                errors.append(f"Required must_read entry missing in {skill}/triggers.json: {req}")
        for forb in spec.get("must_read_forbidden") or ():
            if forb in must_read:
                errors.append(f"Deferred reference must stay out of {skill} must_read: {forb}")
        mr_total = sum(
            len((sdir / rel).read_text(encoding="utf-8-sig").encode("utf-8"))
            for rel in must_read
            if isinstance(rel, str) and (sdir / rel).is_file()
        )
        if mr_total > int(spec["must_read"]):
            errors.append(f"Lean must_read byte cap exceeded for {skill}: {mr_total} > {spec['must_read']}")

        top_then_bytes = len(str(cfg.get("then") or "").encode("utf-8"))
        if top_then_bytes > int(spec["top_then"]):
            errors.append(f"Lean top-level `then` byte cap exceeded for {skill}: {top_then_bytes} > {spec['top_then']}")

        sub_cap = int(spec["subroute_then"])
        orig_map: dict[str, int] = dict(spec.get("subroute_orig") or {})
        for sr in cfg.get("subroutes") or []:
            if not isinstance(sr, dict):
                continue
            sid = str(sr.get("id") or sr.get("label") or "<unnamed>")
            eff_cap = min(orig_map[sid], sub_cap) if sid in orig_map else sub_cap
            sr_bytes = len(str(sr.get("then") or "").encode("utf-8"))
            if sr_bytes > eff_cap:
                errors.append(
                    f"Lean subroute `then` byte cap exceeded for {skill}:{sid}: {sr_bytes} > {eff_cap}"
                )
    return errors


def check_declarative_subroute_anchors(repo_root: Path) -> list[str]:
    """Validate every skills/*/triggers.json declarative subroutes[] schema, regex, file, and #anchor."""
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        return []
    errors: list[str] = []
    for sdir in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        trig = sdir / "triggers.json"
        if not trig.is_file():
            continue
        cfg = json.loads(trig.read_text(encoding="utf-8-sig"))
        errors += check_routes.validate_trigger_subroutes(sdir, trig, cfg)
    return errors


def check_python_module_line_budget(
    repo_root: Path,
    allowlist: dict[str, int] | None = None,
    max_lines: int = CHARTER_PYTHON_MAX_LINES,
) -> list[str]:
    """Enforce CHARTER.md Rule 2: Python modules under rds/, scripts/, skills/*/scripts/, extras/ <= 1,000 lines."""
    caps = _LEGACY_LINE_CAP_ALLOWLIST if allowlist is None else allowlist
    roots: list[Path] = []
    for top in (repo_root / "rds", repo_root / "scripts", repo_root / "extras"):
        if top.is_dir():
            roots.append(top)
    skills_dir = repo_root / "skills"
    if skills_dir.is_dir():
        for sdir in sorted(p for p in skills_dir.iterdir() if (p / "scripts").is_dir()):
            roots.append(sdir / "scripts")

    errors: list[str] = []
    seen: set[Path] = set()
    line_counts: dict[str, int] = {}
    for base in roots:
        for py in sorted(base.rglob("*.py")):
            if py in seen or any(part in CACHE_NAMES for part in py.parts):
                continue
            seen.add(py)
            rel = py.relative_to(repo_root).as_posix()
            n_lines = len(py.read_text(encoding="utf-8-sig", errors="replace").splitlines())
            line_counts[rel] = n_lines
            if n_lines <= max_lines:
                continue
            if rel not in caps:
                errors.append(f"Charter Python line budget exceeded for {rel}: {n_lines} > {max_lines}")
            elif n_lines > caps[rel]:
                errors.append(f"Legacy Python allowlist ceiling exceeded for {rel}: {n_lines} > {caps[rel]}")
    for rel, cap in sorted(caps.items()):
        actual = line_counts.get(rel)
        if actual is None:
            errors.append(f"Stale legacy Python allowlist entry (file absent): {rel}")
        elif actual <= max_lines:
            errors.append(f"Stale legacy Python allowlist entry (now <= {max_lines} lines): {rel} ({actual}L, cap {cap}L)")
    return errors


def check_skill_total_loc_budget(
    repo_root: Path,
    per_skill_caps: dict[str, int] | None = None,
    combined_cap: int = SKILL_TOTAL_LOC_COMBINED_CAP,
    research_gate_cap: int | None = None,
) -> list[str]:
    """Enforce CHARTER.md Rule 2 one-way aggregate LOC ratchet across governed skills (excl. LICENSE)."""
    caps = SKILL_TOTAL_LOC_CAPS if per_skill_caps is None else per_skill_caps
    eff_rg_cap = RESEARCH_GATE_LOC_CAP if (per_skill_caps is None and research_gate_cap is None) else research_gate_cap
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        return []
    errors: list[str] = []
    combined_loc = 0
    for skill, cap in sorted(caps.items()):
        sdir = skills_dir / skill
        if not sdir.is_dir():
            continue
        loc = 0
        for p in sorted(sdir.rglob("*")):
            if not p.is_file() or p.name.upper() in {"LICENSE", "LICENSE.TXT", "LICENSE.MD"}:
                continue
            if any(part in CACHE_NAMES for part in p.parts) or p.suffix.lower() in _BINARY_ASSET_SUFFIXES:
                continue
            loc += len(p.read_text(encoding="utf-8-sig", errors="replace").splitlines())
        combined_loc += loc
        if loc > cap:
            errors.append(f"Charter skill aggregate LOC cap exceeded for {skill}: {loc} > {cap}")
    if combined_loc > combined_cap:
        errors.append(f"Charter combined governed-skill LOC cap exceeded: {combined_loc} > {combined_cap}")
    if eff_rg_cap is not None and (skills_dir / "research-gate").is_dir():
        rg_loc = 0
        for p in sorted((skills_dir / "research-gate").rglob("*")):
            if not p.is_file() or p.name.upper() in {"LICENSE", "LICENSE.TXT", "LICENSE.MD"}:
                continue
            if any(part in CACHE_NAMES for part in p.parts) or p.suffix.lower() in _BINARY_ASSET_SUFFIXES:
                continue
            rg_loc += len(p.read_text(encoding="utf-8-sig", errors="replace").splitlines())
        if rg_loc > eff_rg_cap:
            errors.append(f"Charter skill aggregate LOC cap exceeded for research-gate: {rg_loc} > {eff_rg_cap}")
    return errors


def test_repo_only_routes_and_skill_contracts_pass_with_negative_mutations(tmp_path):
    # Negative 1: >60-line AGENTS.md, >80-line SKILL.md, >2 must_read, or missing must_read fails
    repo = tmp_path / "r"
    sdir = repo / "skills" / "demo"
    sdir.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("\n".join(["line"] * 61) + "\n", encoding="utf-8")
    (sdir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill. Do NOT use for other.\n---\n" + ("\n".join(["body"] * 80)) + "\n",
        encoding="utf-8",
    )
    (sdir / "triggers.json").write_text(
        json.dumps({"must_read": ["SKILL.md", "references/a.md", "references/missing.md"]}),
        encoding="utf-8",
    )
    errs = check_routes.check_repo_skill_contracts(repo / "skills", repo)
    assert any("AGENTS.md" in e and "> 60" in e for e in errs)
    assert any("SKILL.md" in e and "> 80" in e for e in errs)
    assert any("must_read file budget exceeded" in e and "> 2" in e for e in errs)
    assert any("Missing must_read target" in e for e in errs)

    # Negative 2: broken #heading-slug anchor fails check_markdown_links; valid contract passes
    (repo / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (sdir / "references").mkdir()
    (sdir / "references" / "guide.md").write_text("# Real Section\n\nBody.\n", encoding="utf-8")
    (sdir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo. Do NOT use for x.\n---\n"
        "[good](references/guide.md#real-section) [bad](references/guide.md#nonexistent-anchor)\n",
        encoding="utf-8",
    )
    (sdir / "triggers.json").write_text(
        json.dumps({
            "must_read": ["SKILL.md", "references/guide.md"],
            "subroutes": [{
                "id": "demo-sub",
                "label": "demo subroute",
                "keywords": ["demo"],
                "ref": "references/guide.md#real-section",
                "then": "Follow guide.",
            }],
        }),
        encoding="utf-8",
    )
    assert check_routes.check_repo_skill_contracts(repo / "skills", repo) == []
    link_errs, _ = check_routes.check_markdown_links(repo / "skills")
    assert link_errs == ["Broken anchor in demo/SKILL.md: references/guide.md#nonexistent-anchor"]

    # Live repo check
    assert check_routes.main(["--repo-only"]) == 0


def test_router_subroute_anchors_exist_on_disk():
    router_src = (ROOT / "scripts" / "skill_router.py").read_text(encoding="utf-8")
    canonical = (
        ("paper-write", "references/rebuttal.md", "hypothetical-or-real-objection"),
        ("paper-write", "references/writing-craft.md", "calm-revision-discipline"),
        ("research-gate", "references/handoff-archive.md", "session-handoff-and-white-box-walkthrough"),
    )
    for skill, rel_md, anchor in canonical:
        sdir = ROOT / "skills" / skill
        assert anchor in check_routes._heading_slugs(sdir / rel_md), f"Missing heading #{anchor} in {skill}/{rel_md}"
        trig = json.loads((sdir / "triggers.json").read_text(encoding="utf-8-sig"))
        subroute_refs = [sr.get("ref", "") for sr in trig.get("subroutes", []) if isinstance(sr, dict)]
        expected_ref = f"{rel_md}#{anchor}"
        assert expected_ref in subroute_refs, f"Declarative subroute {expected_ref} missing from {skill}/triggers.json"
        assert f"#{anchor}" not in router_src, f"Hardcoded subroute #{anchor} leaked back into scripts/skill_router.py"


def test_charter_skill_context_budgets(tmp_path):
    # Positive: 60-line SKILL.md and 2 must_read files totaling exactly 12,288 UTF-8 bytes
    fake = tmp_path / "repo"
    sdir = fake / "skills" / "demo"
    (sdir / "references").mkdir(parents=True)
    skill_text = "\n".join(["x"] * 60) + "\n"
    (sdir / "SKILL.md").write_text(skill_text, encoding="utf-8")
    rem = CHARTER_MUST_READ_MAX_BYTES - len(skill_text.encode("utf-8"))
    (sdir / "references" / "guide.md").write_text("a" * rem, encoding="utf-8")
    (sdir / "triggers.json").write_text(
        json.dumps({"must_read": ["SKILL.md", "references/guide.md"]}),
        encoding="utf-8",
    )
    assert check_skill_context_budgets(fake) == []

    # Negative 1: SKILL.md > 60 lines
    (sdir / "SKILL.md").write_text("\n".join(["x"] * 61) + "\n", encoding="utf-8")
    assert any("SKILL.md line budget exceeded" in e for e in check_skill_context_budgets(fake))

    # Negative 2: must_read > 2 files and > 12,288 bytes
    (sdir / "SKILL.md").write_text(skill_text, encoding="utf-8")
    (sdir / "references" / "guide.md").write_text("a" * (rem + 1), encoding="utf-8")
    (sdir / "references" / "extra.md").write_text("b", encoding="utf-8")
    (sdir / "triggers.json").write_text(
        json.dumps({"must_read": ["SKILL.md", "references/guide.md", "references/extra.md"]}),
        encoding="utf-8",
    )
    errs = check_skill_context_budgets(fake)
    assert any("must_read file budget exceeded" in e for e in errs)
    assert any("must_read byte budget exceeded" in e for e in errs)

    # Live repo enforcement
    assert check_skill_context_budgets(ROOT) == []


def test_v82815_skill_lean_byte_caps(tmp_path):
    # Synthetic positive + negative mutation checks on all Round 2 byte caps
    fake = tmp_path / "repo"
    for skill, spec in SKILL_LEAN_BYTE_CAPS.items():
        sdir = fake / "skills" / skill
        (sdir / "references").mkdir(parents=True)
        (sdir / "SKILL.md").write_text("a" * int(spec["skill_md"]), encoding="utf-8")
        mr = ["SKILL.md"]
        for rel_extra, cap_extra in dict(spec.get("file_caps") or {}).items():
            (sdir / rel_extra).write_text("b" * int(cap_extra), encoding="utf-8")
            mr.append(rel_extra)
        subroutes = []
        for sid, orig_b in dict(spec.get("subroute_orig") or {}).items():
            subroutes.append({"id": sid, "then": "c" * min(orig_b, int(spec["subroute_then"]))})
        (sdir / "triggers.json").write_text(
            json.dumps({"must_read": mr, "then": "t" * int(spec["top_then"]), "subroutes": subroutes}),
            encoding="utf-8",
        )
    assert check_skill_lean_byte_caps(fake) == []

    # Negative mutations: SKILL.md +1B, writing-craft.md +1B, top_then +1B, subroute min(orig, cap) +1B,
    # forbidden venue-recipes.md re-added to latex-typeset must_read, new subroute > cap
    (fake / "skills" / "research-gate" / "SKILL.md").write_text("a" * 3_585, encoding="utf-8")
    (fake / "skills" / "paper-write" / "references" / "writing-craft.md").write_text("b" * 4_609, encoding="utf-8")
    rg_trig = fake / "skills" / "research-gate" / "triggers.json"
    rg_cfg = json.loads(rg_trig.read_text(encoding="utf-8"))
    rg_cfg["then"] = "t" * 257
    rg_cfg["subroutes"][0]["then"] = "c" * 209  # exceeds min(208, 221)
    rg_trig.write_text(json.dumps(rg_cfg), encoding="utf-8")
    lt_dir = fake / "skills" / "latex-typeset"
    (lt_dir / "references" / "venue-recipes.md").write_text("v", encoding="utf-8")
    (lt_dir / "triggers.json").write_text(
        json.dumps({
            "must_read": ["SKILL.md", "references/venue-recipes.md"],
            "then": "t",
            "subroutes": [{"id": "new-sub", "then": "x" * 257}],
        }),
        encoding="utf-8",
    )
    errs = check_skill_lean_byte_caps(fake)
    assert any("SKILL.md byte cap exceeded for research-gate" in e for e in errs)
    assert any("paper-write/references/writing-craft.md" in e for e in errs)
    assert any("top-level `then` byte cap exceeded for research-gate" in e for e in errs)
    assert any("research-gate:handoff: 209 > 208" in e for e in errs)
    assert any("stay out of latex-typeset must_read: references/venue-recipes.md" in e for e in errs)
    assert any("latex-typeset:new-sub: 257 > 256" in e for e in errs)

    # Live repo enforcement
    assert check_skill_lean_byte_caps(ROOT) == []


def test_charter_declarative_subroute_anchors(tmp_path):
    fake = tmp_path / "repo"
    sdir = fake / "skills" / "demo"
    (sdir / "references").mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: demo\ndescription: Demo. Do NOT use.\n---\n", encoding="utf-8")
    (sdir / "references" / "guide.md").write_text("# Real Section\n\nBody.\n", encoding="utf-8")

    # Positive: valid declarative subroute with real #anchor and optional fields
    valid_cfg = {
        "must_read": ["SKILL.md"],
        "subroutes": [
            {
                "id": "revise",
                "label": "revise & de-scar",
                "keywords": [r"\brev(ise|ision)\b"],
                "ref": "references/guide.md#real-section",
                "then": "Read guide before revising.",
                "state_trigger": "populated_manuscript",
                "cooldown_turns": 3,
            }
        ],
    }
    (sdir / "triggers.json").write_text(json.dumps(valid_cfg), encoding="utf-8")
    assert check_declarative_subroute_anchors(fake) == []

    # Negative mutations: missing key, invalid regex, missing file, broken anchor, duplicate id, bad cooldown
    bad_cfg = {
        "must_read": ["SKILL.md"],
        "subroutes": [
            {
                "id": "bad1",
                "label": "broken",
                "keywords": ["[unclosed"],
                "ref": "references/guide.md#nonexistent-anchor",
                "cooldown_turns": -1,
            },
            {
                "id": "bad1",
                "label": "dup",
                "keywords": ["ok"],
                "ref": "references/missing.md#sec",
                "then": "Handle.",
            },
        ],
    }
    (sdir / "triggers.json").write_text(json.dumps(bad_cfg), encoding="utf-8")
    errs = check_declarative_subroute_anchors(fake)
    assert any("missing required keys: then" in e for e in errs)
    assert any("invalid regex" in e for e in errs)
    assert any("Broken subroute anchor" in e for e in errs)
    assert any("invalid cooldown_turns" in e for e in errs)
    assert any("Duplicate subroute id" in e for e in errs)
    assert any("Missing subroute ref target" in e for e in errs)

    # Live repo enforcement
    assert check_declarative_subroute_anchors(ROOT) == []


def test_charter_python_module_line_budget(tmp_path):
    fake = tmp_path / "repo"
    (fake / "scripts").mkdir(parents=True)
    (fake / "skills" / "demo" / "scripts").mkdir(parents=True)
    (fake / "extras" / "ops").mkdir(parents=True)

    # Positive: <= 1,000 lines passes; allowlisted legacy file at ceiling passes
    (fake / "scripts" / "clean.py").write_text("x = 1\n" * 600, encoding="utf-8")
    (fake / "extras" / "ops" / "ok_ops.py").write_text("x = 1\n" * 1000, encoding="utf-8")
    (fake / "scripts" / "legacy.py").write_text("x = 1\n" * 1150, encoding="utf-8")
    allow = {"scripts/legacy.py": 1150}
    assert check_python_module_line_budget(fake, allowlist=allow) == []

    # Negative mutations: unlisted >1,000 in rds/, skills/*/scripts, and extras/ops; legacy growth > ceiling; stale entry
    (fake / "rds" / "kernel").mkdir(parents=True)
    (fake / "rds" / "kernel" / "bloat_core.py").write_text("x = 1\n" * 1001, encoding="utf-8")
    (fake / "skills" / "demo" / "scripts" / "bloat.py").write_text("x = 1\n" * 1001, encoding="utf-8")
    (fake / "extras" / "ops" / "bloat_ops.py").write_text("x = 1\n" * 1001, encoding="utf-8")
    (fake / "scripts" / "legacy.py").write_text("x = 1\n" * 1151, encoding="utf-8")
    errs = check_python_module_line_budget(
        fake,
        allowlist={**allow, "scripts/clean.py": 1100, "scripts/deleted.py": 1200},
    )
    assert any("rds/kernel/bloat_core.py" in e for e in errs)
    assert any("skills/demo/scripts/bloat.py" in e for e in errs)
    assert any("extras/ops/bloat_ops.py" in e for e in errs)
    assert any("scripts/legacy.py" in e and "1151 > 1150" in e for e in errs)
    assert any("Stale legacy Python allowlist entry" in e and "scripts/clean.py" in e for e in errs)
    assert any("Stale legacy Python allowlist entry" in e and "scripts/deleted.py" in e for e in errs)

    # Live repo enforcement
    assert check_python_module_line_budget(ROOT) == []


def test_v82820_skill_aggregate_loc_budget(tmp_path):
    fake = tmp_path / "repo"
    caps = {"paper-write": 400, "paper-figure-craft": 300, "latex-typeset": 200, "research-lead": 200}
    for skill, cap in caps.items():
        sdir = fake / "skills" / skill / "scripts"
        sdir.mkdir(parents=True)
        (sdir / "mod.py").write_text("x = 1\n" * (cap - 50), encoding="utf-8")
        # LICENSE files must be excluded from governed LOC accounting
        (fake / "skills" / skill / "LICENSE").write_text("license\n" * 600, encoding="utf-8")
    assert check_skill_total_loc_budget(fake, per_skill_caps=caps, combined_cap=900) == []

    # Negative 1: sibling-proliferation loophole (each file <=1,000L and each skill <=cap, but combined sum > cap)
    (fake / "skills" / "paper-write" / "scripts" / "sibling.py").write_text("y = 2\n" * 40, encoding="utf-8")
    (fake / "skills" / "paper-figure-craft" / "scripts" / "sibling.py").write_text("y = 2\n" * 40, encoding="utf-8")
    errs_sum = check_skill_total_loc_budget(fake, per_skill_caps=caps, combined_cap=950)
    assert any("combined governed-skill LOC cap exceeded" in e for e in errs_sum), errs_sum

    # Negative 2: single skill exceeds its per-skill ceiling (and LICENSE_helpers.py MUST be counted, not exempted!)
    (fake / "skills" / "research-lead" / "scripts" / "LICENSE_helpers.py").write_text("z = 3\n" * 60, encoding="utf-8")
    errs_one = check_skill_total_loc_budget(fake, per_skill_caps=caps, combined_cap=2_000)
    assert any("research-lead: 210 > 200" in e for e in errs_one), errs_one

    # Negative 3: RESEARCH_GATE_LOC_CAP (<= 6,800L) is actively enforced
    rg_scripts = fake / "skills" / "research-gate" / "scripts"
    rg_scripts.mkdir(parents=True)
    (rg_scripts / "big.py").write_text("x = 1\n" * 201, encoding="utf-8")
    errs_rg = check_skill_total_loc_budget(fake, per_skill_caps=caps, combined_cap=2_000, research_gate_cap=200)
    assert any("research-gate: 201 > 200" in e for e in errs_rg), errs_rg

    # Live repo enforcement (combined <= 14,450 LOC and research-gate <= 6,800 LOC)
    assert check_skill_total_loc_budget(ROOT) == []


def test_documented_cli_scripts_and_flags_exist(tmp_path):
    all_maintained_md = [
        p for p in sorted(ROOT.rglob("*.md"))
        if ".git" not in p.parts
        and "references/ars/" not in p.relative_to(ROOT).as_posix()
        and "papers" not in p.parts
    ]
    assert check_cli_invocations(ROOT, all_maintained_md) == []

    # Negative mutation: bogus script and bogus --flag are caught deterministically
    fake = tmp_path / "repo"
    (fake / "scripts").mkdir(parents=True)
    (fake / "scripts" / "real_tool.py").write_text(
        "import argparse\nap = argparse.ArgumentParser()\nap.add_argument('--valid-flag')\n",
        encoding="utf-8",
    )
    doc = fake / "README.md"
    doc.write_text(
        "Run `python scripts/real_tool.py --valid-flag --ghost-flag` and `python scripts/missing.py`.\n",
        encoding="utf-8",
    )
    errs = check_cli_invocations(fake, [doc])
    assert "Missing script in README.md: scripts/missing.py" in errs
    assert "Unknown CLI flag in README.md for scripts/real_tool.py: --ghost-flag" in errs


def test_orphan_reference_and_threshold_parity_detectors(tmp_path):
    # Synthetic orphan detector test (good + bad)
    fake = tmp_path / "repo"
    sdir = fake / "skills" / "alpha"
    (sdir / "references").mkdir(parents=True)
    (sdir / "SKILL.md").write_text("Read [used](references/used.md).\n", encoding="utf-8")
    (sdir / "references" / "used.md").write_text("See [chained](chained.md).\n", encoding="utf-8")
    (sdir / "references" / "chained.md").write_text("# Chained\n", encoding="utf-8")
    (sdir / "references" / "orphan.md").write_text("# Unreferenced Bloat\n", encoding="utf-8")
    (sdir / "references" / "VENDORED.md").write_text("# Provenance\n", encoding="utf-8")
    (sdir / "references" / "changelog.md").write_text("# History\n", encoding="utf-8")
    assert find_orphan_skill_references(fake) == ["skills/alpha/references/orphan.md"]

    # Synthetic figure threshold parity test (good + bad)
    fcraft = fake / "skills" / "paper-figure-craft" / "scripts"
    fcraft.mkdir(parents=True)
    (fcraft / "audit_figure_taste.py").write_text(
        'grade = "ORAL" if total >= 90 else ("ACCEPT" if total >= 82 else "REJECT")\n',
        encoding="utf-8",
    )
    (fake / "README.md").write_text("`audit_figure_taste.py` (`>=82` ACCEPT)\n", encoding="utf-8")
    (fake / "README.zh-CN.md").write_text("`audit_figure_taste.py` 过线（≥85）\n", encoding="utf-8")
    assert check_figure_taste_threshold_parity(fake) == [
        "README.zh-CN.md:1 cites audit_figure_taste threshold 85 != 82"
    ]
    (fake / "README.zh-CN.md").write_text("`audit_figure_taste.py` 过线（≥82）\n", encoding="utf-8")
    assert check_figure_taste_threshold_parity(fake) == []

    # Synthetic PASS/FAIL physical-defect gate catches stale >=82 score citations
    (fcraft / "audit_figure_taste.py").write_text('status = "PASS" if not blocking_issues else "FAIL"\n', encoding="utf-8")
    stale_errs = check_figure_taste_threshold_parity(fake)
    assert len(stale_errs) == 2 and all("stale audit_figure_taste threshold 82" in e for e in stale_errs)
    (fake / "README.md").write_text("`audit_figure_taste.py` (PASS)\n", encoding="utf-8")
    (fake / "README.zh-CN.md").write_text("`audit_figure_taste.py`（PASS）\n", encoding="utf-8")
    assert check_figure_taste_threshold_parity(fake) == []

    # Live repo enforcement: zero orphan skill references and exact figure-taste threshold parity
    assert find_orphan_skill_references(ROOT) == []
    assert check_figure_taste_threshold_parity(ROOT) == []


def find_noop_argparse_flags(script_path: Path) -> list[str]:
    """Detect CLI flags declared via `add_argument('--foo')` whose dest attribute is never read in the module."""
    src = script_path.read_text(encoding="utf-8-sig", errors="replace")
    tree = ast.parse(src, filename=str(script_path))
    declared: dict[str, str] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"):
            continue
        long_flags = [
            a.value for a in node.args
            if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.startswith("--")
        ]
        if not long_flags:
            continue
        dest = ""
        is_help = False
        for kw in node.keywords:
            if kw.arg == "dest" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                dest = kw.value.value
            if kw.arg == "action" and isinstance(kw.value, ast.Constant) and kw.value.value in ("help", "version"):
                is_help = True
        if is_help:
            continue
        if not dest:
            dest = long_flags[-1].lstrip("-").replace("-", "_")
        declared[dest] = long_flags[-1]

    used_attrs: set[str] = set()
    used_strings: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            used_attrs.add(node.attr)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                used_strings.add(node.args[1].value)
    return [
        f"{script_path.name}: dead/no-op argparse flag {flag} (dest `{dest}` never read)"
        for dest, flag in sorted(declared.items())
        if dest not in used_attrs and dest not in used_strings
    ]


def test_no_noop_argparse_flags_in_core_cli(tmp_path):
    # Positive + negative mutation
    good = tmp_path / "good.py"
    good.write_text(
        "import argparse\nap = argparse.ArgumentParser()\nap.add_argument('--live-flag', action='store_true')\n"
        "args = ap.parse_args([])\nprint(args.live_flag)\n",
        encoding="utf-8",
    )
    assert find_noop_argparse_flags(good) == []

    bad = tmp_path / "bad.py"
    bad.write_text(
        "import argparse\nap = argparse.ArgumentParser()\nap.add_argument('--dead-flag', action='store_true')\n"
        "args = ap.parse_args([])\nprint('ok')\n",
        encoding="utf-8",
    )
    errs = find_noop_argparse_flags(bad)
    assert len(errs) == 1 and "--dead-flag" in errs[0]

    # Live repo enforcement on key RDS v8 CLI & gate modules
    targets = [
        ROOT / "rds" / "kernel" / "doctor.py",
        ROOT / "rds" / "compute" / "hardware.py",
        ROOT / "rds" / "kernel" / "status.py",
        ROOT / "rds" / "doc" / "cli.py",
        ROOT / "rds" / "solve" / "formal.py",
        ROOT / "rds" / "solve" / "program.py",
        ROOT / "rds" / "solve" / "symbolic.py",
    ]
    all_dead = [err for p in targets for err in find_noop_argparse_flags(p)]
    assert all_dead == [], f"Dead CLI flags found: {all_dead}"


def test_zero_cache_or_pyc_residue_in_repo():
    tracked_bad: list[str] = []
    if (ROOT / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode == 0:
            for rel in proc.stdout.splitlines():
                parts = Path(rel).parts
                if rel.endswith(".pyc") or any(p in CACHE_NAMES for p in parts):
                    tracked_bad.append(rel)
    assert tracked_bad == [], f"Tracked cache/.pyc files found: {tracked_bad}"

    if not sys.dont_write_bytecode:
        return

    bad: list[str] = []
    for cur_root, dirnames, filenames in os.walk(ROOT):
        if ".git" in Path(cur_root).parts:
            dirnames[:] = []
            continue
        for d in list(dirnames):
            if d in CACHE_NAMES:
                bad.append((Path(cur_root) / d).relative_to(ROOT).as_posix())
        for fn in filenames:
            if fn.endswith(".pyc"):
                bad.append((Path(cur_root) / fn).relative_to(ROOT).as_posix())
    assert bad == [], f"Cache/.pyc residue found: {bad}"
