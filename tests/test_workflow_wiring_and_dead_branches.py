#!/usr/bin/env python3
"""v8.12.0 Full-Workflow Wiring & Dead-Branch CI Gate.

Mechanically prevents dead CLI branches, unreferenced production modules, orphan
skill reference docs, and broken cross-module integrations:
1. Exhaustive `--help` dispatch smoke across EVERY verb in `scripts/rds_cli.py` (AST-extracted)
   + `USAGE` <-> `main()` symmetry check + unknown-verb negative check.
2. AST/static dead-module & orphan-skill-reference scanner (with positive & negative mutation tests).
3. Direct unit tests for core glue modules (`obelisk_bridge`, `rds_workspace`, `ops_common`, `research_hub_view`).
4. End-to-end project lifecycle CLI integration (`init -> status -> frontier -> timeline -> plain -> verify -> doctor`).
"""
from __future__ import annotations

import ast
import contextlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
for sub in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "extras" / "ops"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

from rds.memory import obelisk as obelisk_bridge  # noqa: E402  # noqa: E402
from rds.compute import hardware as ops_common  # noqa: E402  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
from rds.kernel import workspace as rds_workspace  # noqa: E402  # noqa: E402
from extras.ops.hub import collector as research_hub_view  # noqa: E402  # noqa: E402

# Standalone CLI/daemon entrypoints invoked directly by OS/pip/scheduled tasks rather than imported.
_STANDALONE_ENTRYPOINTS_ALLOWLIST = frozenset({
    "scripts/rds_cli.py",
})


def _extract_cli_verbs(cli_path: Path) -> list[str]:
    tree = ast.parse(cli_path.read_text(encoding="utf-8-sig"))
    verbs: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "_ROUTES" for t in targets) and isinstance(node.value, ast.Dict):
                for k in node.value.keys:
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        verbs.append(k.value)
    if verbs:
        return verbs
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            for n in ast.walk(node):
                if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "cmd":
                    for c in n.comparators:
                        if isinstance(c, ast.Constant) and isinstance(c.value, str):
                            verbs.append(c.value)
    return verbs


def _scan_dead_modules(root: Path, *, allowlist: frozenset[str] = _STANDALONE_ENTRYPOINTS_ALLOWLIST) -> list[str]:
    """Return production `.py` files under rds/, scripts/, skills/, extras/ with zero references outside themselves."""
    prod_pys: list[Path] = []
    for base in ("rds", "scripts", "skills", "extras"):
        bdir = root / base
        if not bdir.is_dir():
            continue
        for p in sorted(bdir.rglob("*.py")):
            if "__pycache__" in p.parts or p.stem == "__init__":
                continue
            prod_pys.append(p)
    texts = {p: p.read_text(encoding="utf-8-sig", errors="replace") for p in prod_pys}
    docs_blob = "\n".join(
        p.read_text(encoding="utf-8-sig", errors="replace")
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in (".md", ".json", ".toml") and ".git" not in p.parts and "tests" not in p.parts
    )
    dead: list[str] = []
    for p in prod_pys:
        rel = p.relative_to(root).as_posix()
        if rel in allowlist:
            continue
        stem = p.stem
        pat = re.compile(rf"\b{re.escape(stem)}\b")
        other_prod = "\n".join(txt for q, txt in texts.items() if q != p)
        if not pat.search(other_prod) and not pat.search(docs_blob):
            dead.append(rel)
    return dead


def test_all_rds_cli_verbs_wired_and_help_safe() -> None:
    """Every verb in `rds.kernel.cli.main()` must dispatch `--help` with exit 0 and zero side effects."""
    verbs = _extract_cli_verbs(REPO_ROOT / "rds" / "kernel" / "cli.py")
    assert len(verbs) >= 35
    # Symmetry: every main() verb must be documented in USAGE
    missing_in_usage = [v for v in verbs if v not in rds_cli.USAGE]
    assert missing_in_usage == [], f"CLI verbs missing from USAGE: {missing_in_usage}"

    failures: list[str] = []
    for verb in verbs:
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = rds_cli.main([verb, "--help"])
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 0
        except Exception as exc:
            failures.append(f"{verb}: {type(exc).__name__}: {exc}")
            continue
        if rc != 0:
            failures.append(f"{verb}: rc={rc} err={err.getvalue()[:100]!r}")
    assert failures == [], "CLI --help failures:\n" + "\n".join(failures)

    # Negative: unknown verb exits with code 2 cleanly
    err_buf = io.StringIO()
    with contextlib.redirect_stderr(err_buf):
        assert rds_cli.main(["__definitely_nonexistent_verb__"]) == 2
    assert "unknown command" in err_buf.getvalue().lower()


def test_zero_dead_production_modules_and_orphan_skill_refs(tmp_path: Path) -> None:
    """Block unreferenced dead production modules and orphan skill reference docs (with negative mutation)."""
    dead = _scan_dead_modules(REPO_ROOT)
    assert dead == [], f"Unreferenced dead production modules found: {dead}"

    # Every skills/*/references/*.md must be referenced by a SKILL.md, triggers.json, or script
    all_docs = "\n".join(
        p.read_text(encoding="utf-8-sig", errors="replace")
        for p in REPO_ROOT.rglob("*")
        if p.is_file() and p.suffix.lower() in (".md", ".json", ".py") and ".git" not in p.parts and "tests" not in p.parts
    )
    orphan_refs: list[str] = []
    for ref in sorted((REPO_ROOT / "skills").rglob("references/*.md")):
        self_txt = ref.read_text(encoding="utf-8-sig", errors="replace")
        if ref.name not in all_docs.replace(self_txt, "", 1):
            orphan_refs.append(ref.relative_to(REPO_ROOT).as_posix())
    assert orphan_refs == [], f"Orphan skill reference docs: {orphan_refs}"

    # Negative mutation test: synthetic dead module in scripts/ or rds/ MUST be caught by _scan_dead_modules
    fake_repo = tmp_path / "repo"
    (fake_repo / "scripts").mkdir(parents=True)
    (fake_repo / "rds" / "kernel").mkdir(parents=True)
    (fake_repo / "scripts" / "live_mod.py").write_text("import helper_mod\n", encoding="utf-8")
    (fake_repo / "scripts" / "helper_mod.py").write_text("X = 1\n", encoding="utf-8")
    (fake_repo / "scripts" / "dead_orphan_mod.py").write_text("Y = 2\n", encoding="utf-8")
    (fake_repo / "rds" / "kernel" / "dead_rds_mod.py").write_text("Z = 3\n", encoding="utf-8")
    caught = _scan_dead_modules(fake_repo, allowlist=frozenset({"scripts/live_mod.py"}))
    assert caught == ["rds/kernel/dead_rds_mod.py", "scripts/dead_orphan_mod.py"]


def test_core_glue_modules_obelisk_workspace_ops_and_hub_view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Direct positive + negative coverage for obelisk_bridge, rds_workspace, ops_common, and research_hub_view."""
    # 1. obelisk_bridge positive (mocked CLI JSON) + negative (missing binary)
    monkeypatch.setattr(obelisk_bridge, "resolve_obelisk_cmd", lambda: ["fake-obelisk"])

    def fake_runner(cmd, **kw):
        payload = {"hits": [{"session_id": "s1", "title": "Recurrence Audit", "snippet": "conv_k=6 hits 100%", "timestamp": "2026-12-10T02:00:00Z"}]}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    res = obelisk_bridge.recall_search("conv_k", project_path=str(tmp_path), runner=fake_runner)
    assert res["ok"] is True and res["count"] == 1 and "conv_k=6" in res["hits"][0]["snippet"]

    monkeypatch.setattr(obelisk_bridge, "resolve_obelisk_cmd", lambda: None)
    miss = obelisk_bridge.recall_search("conv_k")
    assert miss["available"] is False and miss["ok"] is False and miss["hits"] == []

    # 2. rds_workspace positive (nested paper_gate.json + main.tex + refs.bib) + negative (empty dir)
    proj = tmp_path / "proj"
    pdir = proj / "latex"
    pdir.mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nTest workspace.\n", encoding="utf-8")
    (pdir / "paper_gate.json").write_text(json.dumps({"main_tex": "main.tex"}), encoding="utf-8")
    (pdir / "main.tex").write_text("\\bibliography{refs}\n", encoding="utf-8")
    (pdir / "refs.bib").write_text("@article{a,title={A}}\n", encoding="utf-8")
    ws = rds_workspace.discover_workspace(pdir)
    assert Path(ws["project_root"]).resolve() == proj.resolve()
    assert Path(ws["main_tex"]).name == "main.tex"
    assert Path(ws["bib"]).name == "refs.bib"

    empty = tmp_path / "empty_dir"
    empty.mkdir()
    ws_empty = rds_workspace.discover_workspace(empty)
    assert ws_empty["main_tex"] is None and ws_empty["paper_dir"] is None

    # 3. rds.compute.hardware & extras.ops.hub.collector (incl. Frontier Timeline & Async Digest panel) sanity
    assert isinstance(ops_common.WIN_NO_WINDOW, dict)
    assert (REPO_ROOT / "extras" / "ops" / "research_hub.py").is_file()
    html = research_hub_view.render_hub_html({
        "generated_at": "2026-12-10",
        "projects": [],
        "colab": {},
        "ai_quota": {},
        "knowledge": [],
        "programs": [],
        "frontier": {
            "frontier_freshness": {"total": 1, "stale": False, "age_days": 0},
            "external_entries": [{"id": "arXiv:2612.13385", "title": "MiMiMo", "impact": "threat", "finding": "2-step MoE"}],
            "digest": {"worker_model": "mock/worker", "generated_at": "2026-12-10 10:45", "digest": {"headline": "Deep recurrence pivot", "counter_intuitive": ["c1"], "collisions": ["k1"], "next_checks": ["n1"]}},
            "events": [{"ts": "2026-12-10 10:00", "source": "timeline", "track": "demo", "summary": "Smoke passed"}],
        },
    })
    assert "<!doctype html>" in html.lower() and "pane-frontier" in html and "pane-compute" in html and "arXiv:2612.13385" in html and "Deep recurrence pivot" in html


def test_end_to_end_project_lifecycle_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Exercise the real cross-command RDS lifecycle via `rds_cli.main()` on a clean temp project."""
    proj = tmp_path / "e2e_proj"
    monkeypatch.setattr(rds_profile, "load_profile", lambda *a, **k: {"vault": None})

    # 1. init -> status --ai
    assert rds_cli.main(["init", str(proj), "--name", "e2e_proj", "--mode", "program"]) == 0
    assert (proj / ".agents" / "brief.json").is_file()
    capsys.readouterr()
    assert rds_cli.main(["status", str(proj), "--ai"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert Path(st["project_root"]).resolve() == proj.resolve()

    # 2. frontier add -> frontier check -> timeline add -> timeline show --json
    assert rds_cli.main([
        "frontier", "add", "--id", "arXiv:2612.90001", "--title", "E2E Loop Paper",
        "--finding", "Avoids collapse on long chains.", "--mechanism", "soft trust region",
        "--scope", "project", "--root", str(proj),
    ]) == 0
    capsys.readouterr()
    assert rds_cli.main(["frontier", "check", "--query", "soft trust region", "--root", str(proj), "--json"]) == 0
    chk = json.loads(capsys.readouterr().out)
    assert len(chk["external_matches"]) == 1

    assert rds_cli.main(["timeline", "add", "E2E smoke passed", "--track", "e2e", "--scope", "project", "--root", str(proj)]) == 0
    capsys.readouterr()
    assert rds_cli.main(["timeline", "show", "--root", str(proj), "--json"]) == 0
    tl = json.loads(capsys.readouterr().out)
    assert any("E2E smoke passed" in e["summary"] for e in tl["events"])

    # 3. plain chat checker + verify --json (rejects empty project, passes once program.json exists) + doctor --json
    chat_f = tmp_path / "reply.md"
    chat_f.write_text("结论：已通过验证，继续执行。\n", encoding="utf-8")
    assert rds_cli.main(["plain", str(chat_f), "--mode", "chat", "--json"]) == 0
    capsys.readouterr()
    assert rds_cli.main(["verify", str(proj), "--json"]) == 1
    ver_empty = json.loads(capsys.readouterr().out)
    assert ver_empty["ok"] is False and ver_empty["checks_run"] == []
    (proj / "program.json").write_text(json.dumps({"goal": "e2e", "propositions": [{"id": "P1", "claim": "smoke", "status": "unproven"}]}), encoding="utf-8")
    assert rds_cli.main(["verify", str(proj), "--json"]) == 0
    ver = json.loads(capsys.readouterr().out)
    assert ver["ok"] is True and "program" in ver["checks_run"]
    assert rds_cli.main(["doctor", "--env", "--no-tasks", "--json"]) in (0, 1)
    doc_rows = json.loads(capsys.readouterr().out)
    assert isinstance(doc_rows, list) and any(r["check"] == "routes" for r in doc_rows)
