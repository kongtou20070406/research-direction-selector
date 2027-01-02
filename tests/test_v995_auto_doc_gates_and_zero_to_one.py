"""Tests for Autonomous AI `rds doc` Enforcement Gates & 0-to-1 Structural Lift / Kill-Switch Engine."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
GATE_SCRIPTS = ROOT / "skills" / "research-gate" / "scripts"
TESTS = ROOT / "tests"
for _p in (SCRIPTS, GATE_SCRIPTS, TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import accept_worker_deliverable as awd  # noqa: E402
import rds_cli  # noqa: E402
from rds.solve import audit as rra  # noqa: E402  # noqa: E402
from rds.kernel import status as rds_status  # noqa: E402  # noqa: E402
from rds.solve import zero_to_one as rz1  # noqa: E402  # noqa: E402
import skill_router  # noqa: E402
import test_doc_hygiene  # noqa: E402


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)


def test_preinvocation_router_auto_injects_cleanroom_doc_and_zero_to_one() -> None:
    # 1. Human document authoring/revision prompts automatically trigger `research-lead:cleanroom-doc`
    m_manual = skill_router.match_skills("把这组推理轨迹整理成研究手册，保证顺序阅读并去除AI味")
    assert any(m["skill"] == "research-lead" and any(sr["id"] == "cleanroom-doc" for sr in m["subroutes"]) for m in m_manual)

    m_readme = skill_router.match_skills("把README润色一下，顺一下措辞")
    fired_readme = {m["skill"] for m in m_readme}
    assert "research-lead" in fired_readme
    assert not (fired_readme & {"paper-write", "research-gate", "latex-typeset", "paper-figure-craft"})

    # 2. Stuck / anti-patching / 0-to-1 prompts automatically trigger `research-gate:zero-to-one`
    m_z01 = skill_router.match_skills("我们已经连卡两轮了，别再打补丁，按从0到1做前置充分性拷问、角色解耦与极值反杀")
    assert any(m["skill"] == "research-gate" and any(sr["id"] == "zero-to-one" for sr in m["subroutes"]) for m in m_z01)


def test_worker_acceptance_and_directory_verify_auto_enforce_human_docs(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "proj"
    _init_git_repo(repo)
    (repo / "GOAL.md").write_text("# Goal\nTest autonomous doc enforcement.\n", encoding="utf-8")
    (repo / "program.json").write_text(
        json.dumps({"goal": "test", "propositions": [{"id": "P1", "claim": "c1", "status": "unproven"}]}),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "GOAL.md", "program.json"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    # Worker writes an internal scratchpad (`NOTEBOOK.md`) + a broken human research manual (`research_outputs/manual.md`)
    (repo / "NOTEBOOK.md").write_text("- exp1_v2_seed42 internal note allowed in AI scratchpad\n", encoding="utf-8")
    out_dir = repo / "research_outputs"
    out_dir.mkdir()
    bad_manual = out_dir / "manual.md"
    bad_manual.write_text(
        "# Spatial Operator Manual\n\n"
        "In exp1_v2_seed42 we still have TODO placeholders before release.\n",
        encoding="utf-8",
    )

    # Gate A: `accept_worker_deliverable` automatically catches `manual.md` while skipping `NOTEBOOK.md`
    acc_bad = awd.accept_deliverable(repo, allow=["NOTEBOOK.md", "research_outputs"])
    assert acc_bad["ok"] is False
    assert acc_bad["human_docs_checked"] == ["research_outputs/manual.md"]
    assert any("human_doc_gate failed on research_outputs/manual.md" in e for e in acc_bad["errors"])

    # Gate B: Directory-level `rds verify <repo>` (without naming `manual.md`) ALSO automatically catches dirty human `.md`!
    capsys.readouterr()
    rc_vbad = rds_cli.main(["verify", str(repo), "--json"])
    vbad = json.loads(capsys.readouterr().out)
    assert rc_vbad == 1 and vbad["ok"] is False
    assert "doc_hygiene" in vbad["checks_run"] and vbad["check_statuses"]["doc_hygiene"] == "FAIL"

    # Counterfactual: Once worker fixes `manual.md` into sequential, zero-AI-smell prose, BOTH gates pass automatically!
    bad_manual.write_text(
        "# Spatial Operator Manual\n\n"
        "Given an initial radius $r_0 = 4$ on a 2D feature grid, each update step runs in $O(r_0)$ time.\n\n"
        "## 1. Core Analysis\n"
        "Consider a 4-cell ring where local weights sum to less than 1, damping perturbations at every step.\n\n"
        "**Theorem 1.** Every trajectory on a contractive ring converges to a unique fixed point.\n",
        encoding="utf-8",
    )
    acc_good = awd.accept_deliverable(repo, allow=["NOTEBOOK.md", "research_outputs"])
    assert acc_good["ok"] is True, acc_good["errors"]

    rc_vgood = rds_cli.main(["verify", str(repo), "--json"])
    vgood = json.loads(capsys.readouterr().out)
    assert rc_vgood == 0 and vgood["ok"] is True and vgood["check_statuses"]["doc_hygiene"] == "PASS"


def test_zero_to_one_engine_status_pivot_audits_and_comparator_specs(tmp_path: Path, capsys) -> None:
    # 1. `audit_comparator_spec_separation`: thin clean Spec + Proof passes (incl. "sorry" in strings & escaped quotes);
    #    smuggled `sorryAx`/`axiom`/unclosed `/-` fails closed.
    lean_dir = tmp_path / "lean_pkg"
    (lean_dir / "Specs").mkdir(parents=True)
    (lean_dir / "Proofs").mkdir(parents=True)
    spec_f = lean_dir / "Specs" / "Spec.lean"
    proof_f = lean_dir / "Proofs" / "Proof_Main.lean"
    spec_f.write_text(
        '-- comment mentioning sorry and axiom is ignored\n'
        '/- nested /- sorry -/ block -/\n'
        'def msg : String := "escaped backslash \\\\ and word sorry inside string"\n'
        'def TargetProp : Prop := True\n',
        encoding="utf-8",
    )
    proof_f.write_text("import Specs.Spec\ntheorem main_holds : TargetProp := trivial\n", encoding="utf-8")
    chk_ok = rz1.audit_comparator_spec_separation(lean_dir)
    assert chk_ok["ok"] is True and chk_ok["separated"] is True and chk_ok["proof_imports_spec"] is True
    assert rz1.audit_comparator_spec_separation(spec_f)["ok"] is True
    assert rz1.audit_comparator_spec_separation(tmp_path / "empty_no_lean")["ok"] is False

    spec_f.write_text('@[implemented_by fake]\ndef bad : Nat := sorryAx Nat False\n/- unclosed block', encoding="utf-8")
    chk_bad = rz1.audit_comparator_spec_separation(lean_dir)
    assert chk_bad["ok"] is False
    esc = set(chk_bad["spec_escapes"][0]["escapes"])
    assert "sorryAx" in esc and "unclosed_block_comment" in esc

    # Git rename (`git mv`) in directory-level `rds verify` inspects NEW destination path, not deleted old path
    mv_repo = tmp_path / "mv_repo"
    _init_git_repo(mv_repo)
    (mv_repo / "GOAL.md").write_text("# Goal\nRename check.\n", encoding="utf-8")
    (mv_repo / "program.json").write_text(json.dumps({"goal": "g", "propositions": [{"id": "P1", "claim": "c", "status": "unproven"}]}), encoding="utf-8")
    (mv_repo / "old_note.md").write_text("# Note\n\nClean initial note.\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=mv_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=mv_repo, check=True)
    subprocess.run(["git", "mv", "old_note.md", "new_note.md"], cwd=mv_repo, check=True)
    (mv_repo / "new_note.md").write_text("# Note\n\nInternal slug exp1_v2_seed42 with TODO pending.\n", encoding="utf-8")
    capsys.readouterr()
    assert rds_cli.main(["verify", str(mv_repo), "--json"]) == 1
    mv_out = json.loads(capsys.readouterr().out)
    assert any("new_note.md" in e for e in mv_out["errors"])

    # 4. CLI `rds zero-to-one` & `rds ops zero-to-one` + zero noop argparse flags
    capsys.readouterr()
    assert rds_cli.main(["zero-to-one", "--mode", "stall", "--json"]) == 0
    assert rds_cli.main(["ops", "zero-to-one", "--check-specs", str(lean_dir)]) == 1
    capsys.readouterr()
    assert test_doc_hygiene.find_noop_argparse_flags(ROOT / "rds" / "solve" / "zero_to_one.py") == []
    assert test_doc_hygiene.find_noop_argparse_flags(GATE_SCRIPTS / "accept_worker_deliverable.py") == []
