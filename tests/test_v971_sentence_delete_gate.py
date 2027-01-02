"""v9.7.1 tests: Human-approval gate before deleting manuscript sentences via `rds.doc.audit_prose.compare_texts`."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.doc import audit_prose as polish_diff  # noqa: E402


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
    res_del = polish_diff.compare_texts(old_tex, del_tex, stage="language", require_delete_approval=True)
    assert res_del["passed"] is False
    assert any("BEHAV-SENTENCE-DELETED" in e for e in res_del["errors"])
    assert len(res_del["metrics"]["deleted_sentences"]) == 1
    assert "gradient explosion" in res_del["metrics"]["deleted_sentences"][0]["sentence"]

    # 2. Counterfactual A (Relocation): moving that sentence to Appendix MUST NOT flag deletion!
    reloc_tex = del_tex.replace(
        "\\end{document}",
        "\\appendix\n\\section{Stability Notes}\n"
        "Deep inner networks further suffer from gradient explosion under tiny batch sizes on aerial radar imagery.\n"
        "\\end{document}",
    )
    res_reloc = polish_diff.compare_texts(old_tex, reloc_tex, stage="language", require_delete_approval=True)
    assert res_reloc["metrics"]["deleted_sentences"] == []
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
    res_split = polish_diff.compare_texts(old_tex, split_tex, stage="language", require_delete_approval=True)
    assert res_split["metrics"]["deleted_sentences"] == []
