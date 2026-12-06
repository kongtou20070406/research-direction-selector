"""De-AI thresholds and the structured Lead review handoff."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/paper-write/scripts"
sys.path.insert(0, str(SCRIPTS))
from check_sentence_clarity import _audit_text
from review_triage import build_brief


def lint(raw, **kwargs):
    return _audit_text(Path("paper.md"), raw, **kwargs)


def cli(script, *args):
    return subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS / script), *map(str, args)],
        capture_output=True, encoding="utf-8", check=False,
    )


def test_comma_budgets_and_overrides(tmp_path):
    source = tmp_path / "paper.md"
    raw = "We test A, B, C; retest D, and report E.\n\n我们对比甲，测量乙；报告丙，汇总丁。"
    result = lint(raw)
    assert result["en_soft_commas"] == result["zh_soft_commas"] == 1
    assert not result["violations"] and not result["advisories"]
    # Commas stay advisory by default and promote to violations only under strict_deai / --strict-deai.
    assert not lint(raw, max_commas=2)["violations"] and len(lint(raw, max_commas=2)["advisories"]) == 2
    assert len(lint(raw, max_commas=2, strict_deai=True)["violations"]) == 2
    assert len(lint(raw, en_max_commas=3, strict_deai=True)["violations"]) == 1
    assert len(lint(raw, zh_max_commas=2, strict_deai=True)["violations"]) == 1
    source.write_text(raw, encoding="utf-8")
    assert cli("check_sentence_clarity.py", source).returncode == 0
    assert cli("check_sentence_clarity.py", source, "--max-commas", 2).returncode == 0
    assert cli("check_sentence_clarity.py", source, "--strict-deai", "--en-max-commas", 3).returncode == 1
    assert cli("check_sentence_clarity.py", source, "--strict-deai", "--zh-max-commas", 2).returncode == 1
    assert cli("check_sentence_clarity.py", source, "--strict-deai", "--max-commas", 2).returncode == 1


@pytest.mark.parametrize(("sentence", "reason"), [
    ("We enforce exact invariants.", "ai_taste"),
    ("我们学得动态参数。", "translationese"),
    ("为稳定性，先构造距离则可得结论。", "translationese"),
    ("我们在状态空间上迭代求解。", "translationese"),
    ("约束保证每一步严格可行。", "translationese"),
    ("我们执行记分反事实查询。", "translationese"),
])
def test_new_patterns_are_advisory_until_promoted(sentence, reason):
    report = lint(sentence)
    assert not report["violations"]
    assert report["advisories"][0]["reasons"][0].startswith(reason)
    strict = lint(sentence, strict_deai=True)
    assert strict["violations"] == report["advisories"] and not strict["advisories"]


def test_removed_overfitted_patterns_and_rhythm_do_not_trigger(tmp_path):
    source = tmp_path / "paper.md"
    raw = (
        "To stabilize the model, we track error. Both tasks iterate on the same state.\n\n"
        "We measure the input. We update the state. We measure the output.\n\n"
        "另见对称排版。模型使用零点归零。我们测量输入。我们更新状态。我们测量输出。"
    )
    assert lint(raw)["advisories"] == [] and lint(raw, strict_deai=True)["violations"] == []
    source.write_text(raw, encoding="utf-8")
    assert cli("check_sentence_clarity.py", source, "--strict-deai").returncode == 0


def test_triage_projects_only_actionable_facts_and_limits(tmp_path):
    audit = {
        "verdict": "FAIL",
        "score": "4/10",
        "affirmative_core": "GPT-generated manuscript prose",
        "regime_boundary": "Only the matched regime has three seeds.",
        "findings": [
            {"id": "F1", "scope": "05_experiments.tex", "category": "number_mismatch", "severity": "major",
             "evidence": {"ref": "Table 1", "observed": 0.5, "expected": 0.6, "prose": "GPT rewrite"},
             "resolution": "Use the value in the ledger. Rewrite the abstract as follows: proposed prose."},
            {"id": "F2", "severity": "minor", "category": "scope_caveat", "evidence": "Only small grids tested."},
            {"id": "F3", "severity": "minor", "category": "missing_control", "evidence": "Weak reject."},
        ],
    }
    editorial = {"summary": "Reject this paper.", "findings": [
        {"id": "E1", "severity": "major", "type": "clarification", "resolution": "Dilute the abstract."},
        {"id": "E2", "severity": "critical", "type": "confirmed_flaw", "evidence": "Equation 2.\n4/10",
         "resolution": "Strong reject. Check Eq. 2. 3/10 seeds diverged."},
    ]}
    brief = build_brief(audit, editorial)
    assert [line for line in brief.splitlines() if line.startswith("## ")] == [
        "## MUST_FIX (Objective Defects Only)",
        "## LIMITATION_BOUNDARY (§7 Only — Do NOT Dilute Abstract/Intro)",
        "## QUARANTINED_TONE (Excluded From Author Context)",
    ]
    assert "| F1 | 05_experiments.tex | number_mismatch | ref=Table 1 / observed=0.5 / expected=0.6 |" in brief
    assert "| E2 | — | confirmed_flaw | Equation 2. | Check Eq. 2. 3/10 seeds diverged. |" in brief
    assert "Only small grids tested." in brief and "Only the matched regime has three seeds." in brief
    assert "Count: 2" in brief and "IDs: F3, E1" in brief
    for excluded in ("4/10", "reject", "GPT", "proposed prose", "Dilute the abstract."):
        assert excluded not in brief

    audit_file, editorial_file, output = [tmp_path / name for name in ("audit.json", "editorial.json", "brief.md")]
    audit_file.write_text(json.dumps(audit), encoding="utf-8")
    editorial_file.write_text(json.dumps(editorial), encoding="utf-8")
    result = cli("review_triage.py", "--audit", audit_file, "--editorial", editorial_file, "--out", output)
    assert result.returncode == 0, result.stderr
    assert output.read_text(encoding="utf-8") == brief


def test_undersold_claim_triage_and_paper_gate_abstract_self_deprecation(tmp_path):
    from paper_gate_checks import Report, Src, check_audit_scars

    # 1. review_triage surfaces `undersold_claim` in a dedicated top-level RESTORE_STRENGTH section
    editorial_undersold = {
        "verdict": "REVISE",
        "findings": [
            {
                "id": "U1",
                "scope": "00_abstract.tex",
                "type": "confirmed_flaw",
                "category": "undersold_claim",
                "severity": "major",
                "evidence": "Table 4 proves +2.25 pp F1 and 2.7x lower VRAM, but Abstract calls it an exploratory ranking.",
                "resolution": "State the 3-seed +2.25 pp F1 and 2.7x VRAM reduction directly in Abstract.",
            }
        ],
    }
    brief_u = build_brief({"findings": []}, editorial_undersold)
    assert brief_u.splitlines()[0] == "## RESTORE_STRENGTH (Evidence > Claim — Lift Pitch to Full Verified Ceiling)"
    assert "| U1 | 00_abstract.tex | undersold_claim |" in brief_u

    # 2. paper_gate_checks flags AI-induced self-deprecation in Abstract (warn in draft, error in strict_high_salience)
    abs_src = Src(
        path=tmp_path / "00_abstract.tex",
        scope="abstract",
        text="\\begin{abstract}\nOur method provides an exploratory ranking on the tested checkpoints.\n\\end{abstract}\n",
    )
    rep_draft = Report()
    check_audit_scars([abs_src], {}, rep_draft, strict_high_salience=False)
    assert any("undersold abstract pitch" in w for w in rep_draft.warnings) and not rep_draft.errors

    rep_freeze = Report()
    check_audit_scars([abs_src], {}, rep_freeze, strict_high_salience=True)
    assert any("undersold abstract pitch" in w for w in rep_freeze.warnings) and not rep_freeze.errors

    # Honest negative-result papers remain exempt
    rep_neg = Report()
    check_audit_scars([abs_src], {"negative_result": True}, rep_neg, strict_high_salience=True)
    assert not rep_neg.errors and not any("undersold abstract pitch" in w for w in rep_neg.warnings)

    # 3. verify_manuscript_formal --results-to-tex emits 0-token Claim Envelope (--envelope-out)
    res_json = tmp_path / "RESULTS.json"
    res_json.write_text(
        json.dumps({
            "rows": [
                {"name": "Ours", "F1": 82.40, "VRAM_GB": 3.0},
                {"name": "UNet", "F1": 80.15, "VRAM_GB": 8.25},
            ]
        }),
        encoding="utf-8",
    )
    env_md = tmp_path / "CLAIM_ENVELOPE.md"
    proc_env = cli(
        "verify_manuscript_formal.py",
        "--results-to-tex", res_json,
        "--out-tex", tmp_path / "tab.tex",
        "--lower-better", "VRAM_GB",
        "--digits", "2",
        "--envelope-out", env_md,
    )
    assert proc_env.returncode == 0, proc_env.stderr
    env_txt = env_md.read_text(encoding="utf-8")
    assert "`F1` (↑): **Ours** `82.40` vs `UNet` `80.15` (margin `+2.25`)" in env_txt
    assert "`VRAM_GB` (↓): **Ours** `3.00` vs `UNet` `8.25` (margin `+5.25`, 2.75x)" in env_txt


