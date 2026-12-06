"""Deterministic doc-to-code hygiene checks replacing prose reminders in RDS v7."""

from __future__ import annotations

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

_SPEC = importlib.util.spec_from_file_location("check_routes", ROOT / "scripts" / "check_routes.py")
check_routes = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_routes)

_SCRIPT_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_/-])((?:scripts|skills/[A-Za-z0-9_-]+/scripts|extras/collab)/[A-Za-z0-9_]+\.py)\b"
)
_CLI_INVOCATION_RE = re.compile(
    r"python(?:\s+-[BEsqX]+(?:\s+utf8)?)*\s+(?:<[^>]+>/)?"
    r"((?:scripts|skills/[A-Za-z0-9_-]+/scripts|extras/collab)/[A-Za-z0-9_]+\.py)"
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

    exemplar_cards: set[str] = set()
    papers_json = skills_dir / "paper-write" / "references" / "exemplars" / "papers.json"
    if papers_json.is_file():
        for entry in json.loads(papers_json.read_text(encoding="utf-8")):
            if isinstance(entry, dict) and entry.get("card"):
                exemplar_cards.add(f"skills/paper-write/references/exemplars/cards/{entry['card']}.md")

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

    # Seed reachable set from external code/tests/SKILL.md/triggers.json/papers.json, then close over Markdown links
    reachable: set[str] = set()
    for rel, md in all_ref_md.items():
        if rel in exemplar_cards:
            reachable.add(rel)
            continue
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


def extract_figure_accept_threshold(repo_root: Path) -> int:
    src = (repo_root / "skills" / "paper-figure-craft" / "scripts" / "audit_figure_taste.py").read_text(encoding="utf-8")
    m = re.search(r'"ACCEPT"\s+if\s+total\s*>=\s*(\d+)', src)
    assert m, "Could not locate ACCEPT threshold in audit_figure_taste.py"
    return int(m.group(1))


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
                if val != accept_min:
                    errors.append(
                        f"{p.relative_to(repo_root).as_posix()}:{lineno} cites audit_figure_taste threshold {val} != {accept_min}"
                    )
    return errors


def test_repo_only_routes_and_skill_contracts_pass_with_negative_mutations(tmp_path):
    assert check_routes.main(["--repo-only"]) == 0

    # Negative 1: >60-line AGENTS.md or >80-line SKILL.md fails check_repo_skill_contracts
    repo = tmp_path / "r"
    sdir = repo / "skills" / "demo"
    sdir.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("\n".join(["line"] * 61) + "\n", encoding="utf-8")
    (sdir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill. Do NOT use for other.\n---\n" + ("\n".join(["body"] * 80)) + "\n",
        encoding="utf-8",
    )
    (sdir / "triggers.json").write_text(json.dumps({"must_read": ["SKILL.md", "references/missing.md"]}), encoding="utf-8")
    errs = check_routes.check_repo_skill_contracts(repo / "skills", repo)
    assert any("AGENTS.md" in e and "> 60" in e for e in errs)
    assert any("SKILL.md" in e and "> 80" in e for e in errs)
    assert any("Missing must_read target" in e for e in errs)

    # Negative 2: broken #heading-slug anchor fails check_markdown_links
    (sdir / "references").mkdir()
    (sdir / "references" / "guide.md").write_text("# Real Section\n\nBody.\n", encoding="utf-8")
    (sdir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo. Do NOT use for x.\n---\n"
        "[good](references/guide.md#real-section) [bad](references/guide.md#nonexistent-anchor)\n",
        encoding="utf-8",
    )
    link_errs, _ = check_routes.check_markdown_links(repo / "skills")
    assert link_errs == ["Broken anchor in demo/SKILL.md: references/guide.md#nonexistent-anchor"]


def test_router_subroute_anchors_exist_on_disk():
    router_src = (ROOT / "scripts" / "skill_router.py").read_text(encoding="utf-8")
    # Extract references/<file>.md#<anchor> pairs constructed in skill_router.py
    rebuttal_md = ROOT / "skills" / "paper-write" / "references" / "rebuttal.md"
    handoff_md = ROOT / "skills" / "research-gate" / "references" / "handoff-archive.md"
    assert "#hypothetical-or-real-objection" in router_src
    assert "hypothetical-or-real-objection" in check_routes._heading_slugs(rebuttal_md)
    assert "#session-handoff-and-white-box-walkthrough" in router_src
    assert "session-handoff-and-white-box-walkthrough" in check_routes._heading_slugs(handoff_md)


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

    # Live repo enforcement: zero orphan skill references and exact figure-taste threshold parity
    assert find_orphan_skill_references(ROOT) == []
    assert check_figure_taste_threshold_parity(ROOT) == []


def test_zero_cache_or_pyc_residue_in_repo():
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
