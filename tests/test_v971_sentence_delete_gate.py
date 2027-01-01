"""v9.7.1 tests: Human-approval gate before deleting manuscript sentences (0-token + Stanford review + polish-check)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_behavior as polish_diff  # noqa: E402
import rds_cli  # noqa: E402
from rds.doc import audit_behavior as rds_paper_behavior  # noqa: E402
from rds.doc import review_panel as rds_stanford_review  # noqa: E402


def test_detect_deleted_sentences_positive_and_zero_fp_counterfactuals() -> None:
    old_tex = (
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "Vision Transformers scale poorly on high-resolution images because attention costs grow quadratically. "
        "Deep inner networks further suffer from gradient explosion under tiny batch sizes on aerial radar imagery. "
        "We address this bottleneck with a single full-batch inner step.\n"
        "\\section{Method}\n"
        "Our update rule operates directly on visual tokens.\n"
        "\\end{document}\n"
    )
    # 1. Positive: deleting the middle sentence MUST fire BEHAV-SENTENCE-DELETED
    del_tex = (
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "Vision Transformers scale poorly on high-resolution images because attention costs grow quadratically. "
        "We address this bottleneck with a single full-batch inner step.\n"
        "\\section{Method}\n"
        "Our update rule operates directly on visual tokens.\n"
        "\\end{document}\n"
    )
    res_del = rds_paper_behavior.analyze_edit_pair(old_tex, del_tex)
    assert len(res_del["deleted_sentences"]) == 1
    assert "gradient explosion" in res_del["deleted_sentences"][0]["sentence"]
    assert any("BEHAV-SENTENCE-DELETED" in w for w in res_del["warnings"])

    # 2. Counterfactual A (Relocation): moving that sentence to Appendix MUST NOT flag deletion!
    reloc_tex = del_tex.replace(
        "\\end{document}",
        "\\appendix\n\\section{Stability Notes}\n"
        "Deep inner networks further suffer from gradient explosion under tiny batch sizes on aerial radar imagery.\n"
        "\\end{document}",
    )
    res_reloc = rds_paper_behavior.analyze_edit_pair(old_tex, reloc_tex)
    assert res_reloc["deleted_sentences"] == []
    assert not any("BEHAV-SENTENCE-DELETED" in w for w in res_reloc["warnings"])

    # 3. Counterfactual B (Splitting / Polishing in place): rephrasing + splitting MUST NOT flag deletion!
    split_tex = (
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "Vision Transformers scale poorly on high-resolution images because attention costs grow quadratically. "
        "Deep inner networks suffer from gradient explosion on aerial radar imagery. "
        "Tiny batch sizes make this explosion worse. "
        "We address this bottleneck with a single full-batch inner step.\n"
        "\\section{Method}\n"
        "Our update rule operates directly on visual tokens.\n"
        "\\end{document}\n"
    )
    res_split = rds_paper_behavior.analyze_edit_pair(old_tex, split_tex)
    assert res_split["deleted_sentences"] == []


def test_polish_diff_cli_and_stanford_review_route_deletions_to_human_decision(tmp_path: Path, capsys) -> None:
    pdir = tmp_path / "paper"
    pdir.mkdir()
    main = pdir / "main.tex"
    orig = (
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "Standard attention scales quadratically on long visual sequences. "
        "Unconstrained recurrent layers also exhibit severe boundary artifacts across multi-scale weather maps. "
        "We propose a simple bounded local update.\n"
        "\\end{document}\n"
    )
    edited = (
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "Standard attention scales quadratically on long visual sequences. "
        "We propose a simple bounded local update.\n"
        "\\end{document}\n"
    )
    main.write_text(orig, encoding="utf-8")

    # Strict --no-silent-delete blocks deletion as an error; default keeps backward-compatible warning + metrics
    strict_res = polish_diff.compare_texts(orig, edited, stage="language", require_delete_approval=True)
    assert strict_res["passed"] is False
    assert any("BEHAV-SENTENCE-DELETED" in e for e in strict_res["errors"])
    assert len(strict_res["metrics"]["deleted_sentences"]) == 1

    # End-to-end polish-start -> edit -> polish-check --json flips requires_human=True with Keep/Relocate/Delete prompt
    assert rds_cli.main(["polish-start", str(pdir)]) == 0
    capsys.readouterr()
    main.write_text(edited, encoding="utf-8")
    assert rds_cli.main(["polish-check", str(pdir), "--json"]) == 0
    chk = json.loads(capsys.readouterr().out)
    assert chk["requires_human"] is True
    assert len(chk["deleted_sentences"]) == 1
    assert "Keep / Relocate / Delete" in (chk.get("human_prompt") or "")

    # Stanford review MUST route delete proposals & deleted_sentences to Human Decisions Needed (NEVER AI Auto-Fix!)
    payload = {
        "mode": "review",
        "ok": True,
        "triage": {
            "prose_blockers": [
                {
                    "location": "Intro P2",
                    "cheapest_fix": "delete",
                    "destination": "introduction",
                    "issue": "Redundant side motivation sentence",
                    "fix": "Delete the redundant sentence in Intro P2.",
                },
                {
                    "location": "Intro P3",
                    "cheapest_fix": "reword-definition",
                    "destination": "method",
                    "issue": "Move complexity proof to Method",
                    "fix": "Relocate complexity bound to Method.",
                },
            ],
        },
        "reviews": [{"ok": True, "persona": "fair", "summary": "Clear method."}],
    }
    beh = rds_paper_behavior.analyze_edit_pair(orig, edited)
    md = rds_stanford_review.format_stanford_review(payload, behavior=beh)
    auto_blk = md.split("### AI Auto-Fix Queue", 1)[1].split("### Human Decisions Needed", 1)[0]
    human_blk = md.split("### Human Decisions Needed", 1)[1]
    assert "Delete the redundant sentence" not in auto_blk
    assert "Relocate complexity bound" in auto_blk
    assert "[Delete Decision: Keep / Relocate / Delete]" in human_blk
    assert "boundary artifacts" in human_blk
    assert "Delete the redundant sentence" in human_blk

    # Governing docs explicitly encode the human sentence-deletion rule
    sk = (ROOT / "skills" / "paper-write" / "SKILL.md").read_text(encoding="utf-8-sig")
    wc = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_text(encoding="utf-8-sig")
    mg = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8-sig")
    assert "never silently delete sentences" in sk.lower()
    assert "never silently delete sentences" in wc.lower()
    assert "before deleting any sentence" in mg.lower()
