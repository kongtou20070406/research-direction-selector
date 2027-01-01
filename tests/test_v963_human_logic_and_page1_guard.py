"""v9.6.3 tests: Human-owned native-language 1-sentence/para plan, Page-1 0-token guards, 0%-FP pre-AI calibration & zero-lookahead front-read."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import audit_behavior as polish_diff  # noqa: E402
import rds_cli  # noqa: E402
from rds.doc import audit_prefix as rds_paper_front_read  # noqa: E402
from rds.doc import review_core as review_format_lib  # noqa: E402
from rds.doc import review_panel as review_panel  # noqa: E402
from rds.doc import review_readers as section_brief  # noqa: E402

GridMix_BAD_ZIP_INTRO = (
    "Breaking this coupling requires two steps. First, we run synchronous $3\\times 3$ updates across the 2D grid. "
    "Second, we pool features before the final step and mix them in $O(m \\log m)$ via 2D-FFT without retraining "
    "for global support. This raises a second challenge: unconstrained affinities amplify high-gain regions across "
    "damping and readout, while hard RMS normalization flattens low-contrast edge detail. GridMix resolves both by "
    "clipping update weights to $\\ell_1 < 1$ and applying SoftNorm (a groupwise variant of Ball\\'e et al., 2016)."
)

GridMix_GOOD_HUMAN_INTRO = (
    "To break this coupling, we separate local spatial propagation from global context exchange. We introduce "
    "Grid-Based State Mixing (GridMix), a scan-free token mixer that operates directly on the 2D grid "
    "(Figure~\\ref{fig:1}b). Instead of serializing pixels into 1D sequences, GridMix runs a short sequence of "
    "synchronous $3\\times 3$ neighborhood updates, letting each pixel exchange information with all eight "
    "immediate neighbors at once. Because a few local steps only cover a small neighborhood, GridMix then pools "
    "the feature map into coarse spatial chunks once before the final update, mixes chunk summaries with "
    "distance-decaying weights, and adds the resulting global context back to the grid. Finally, to keep "
    "multi-step propagation stable across image resolutions without erasing regional contrast, GridMix bounds the "
    "local update weights and applies a lightweight soft group normalization (SoftNorm)."
)


def _load_pre_ai_abstracts() -> dict[str, str]:
    p = ROOT / "tests" / "test_plain_check_calibration.py"
    spec = importlib.util.spec_from_file_location("_cal_pre_ai_v963", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return dict(mod.PRE_AI_ABSTRACTS)


def _mock_proc(cmd: list[str], payload: dict) -> subprocess.CompletedProcess:
    out_f = next(
        (Path(cmd[i + 1]) for i, tok in enumerate(cmd) if tok in ("-o", "--output-last-message") and i + 1 < len(cmd)),
        None,
    )
    if out_f is not None:
        out_f.write_text(json.dumps(payload), encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")


def test_intro_dangling_symbol_and_zip_archive_catch_bad_and_pass_good() -> None:
    bad_tex = (
        "\\begin{abstract}\nWe present a scan-free 2D token mixer.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        f"{GridMix_BAD_ZIP_INTRO}\n\n"
        "\\section{Method}\nWe pool into $m$ coarse regions and compute damping and readout.\n"
    )
    res_bad = pnc.check_narrative_texts([("main.tex", bad_tex)])
    assert any(w.startswith("INTRO-DANGLING-SYMBOL") and "m in $O(m \\log m)$" in w for w in res_bad["warnings"]), res_bad["warnings"]
    assert any(w.startswith("INTRO-ZIP-ARCHIVE") for w in res_bad["warnings"]), res_bad["warnings"]

    good_tex = (
        "\\begin{abstract}\nWe present a scan-free 2D token mixer.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        f"{GridMix_GOOD_HUMAN_INTRO}\n\n"
        "\\section{Method}\nWe pool into $m$ coarse regions and mix them in $O(m \\log m)$ via 2D-FFT.\n"
    )
    res_good = pnc.check_narrative_texts([("main.tex", good_tex)])
    assert not any(w.startswith(("INTRO-DANGLING-SYMBOL", "INTRO-ZIP-ARCHIVE")) for w in res_good["warnings"]), res_good["warnings"]

    # Properly defined variable `m` and implicit sequence-length `N` must NOT trigger INTRO-DANGLING-SYMBOL
    defined_tex = (
        "\\section{Introduction}\n"
        "Standard self-attention scales as $O(N^2)$ in sequence length. "
        "Pooling the feature map into $m$ coarse chunks reduces mixing cost to $O(m \\log m)$.\n"
        "\\section{Method}\nDetails.\n"
    )
    res_def = pnc.check_narrative_texts([("main.tex", defined_tex)])
    assert not any(w.startswith("INTRO-DANGLING-SYMBOL") for w in res_def["warnings"]), res_def["warnings"]


def test_zero_false_positives_across_all_pre_ai_classics() -> None:
    classics = _load_pre_ai_abstracts()
    assert len(classics) >= 10
    for name, body in classics.items():
        tex = (
            f"\\begin{{abstract}}\n{body}\n\\end{{abstract}}\n"
            f"\\section{{Introduction}}\n{body}\n"
            "\\section{Method}\nModel details.\n"
        )
        res = pnc.check_narrative_texts([(f"{name}.tex", tex)])
        bad = [w for w in res["warnings"] if w.startswith(("INTRO-DANGLING-SYMBOL", "INTRO-ZIP-ARCHIVE"))]
        assert bad == [], f"False positive on pre-AI classic {name}: {bad}"


def test_polish_diff_page1_creep_guard_only_flags_front_matter() -> None:
    old_tex = (
        "\\begin{document}\n"
        "\\begin{abstract}\nWe present a scan-free 2D token mixer.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        f"{GridMix_GOOD_HUMAN_INTRO}\n"
        "\\section{Method}\nLocal propagation runs on the 2D grid.\n"
        "\\end{document}\n"
    )
    bad_new = (
        "\\begin{document}\n"
        "\\begin{abstract}\nWe present a scan-free 2D token mixer.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        f"{GridMix_BAD_ZIP_INTRO}\n"
        "\\section{Method}\nLocal propagation runs on the 2D grid.\n"
        "\\end{document}\n"
    )
    r_bad = polish_diff.compare_texts(old_tex, bad_new, stage="language")
    assert any(w.startswith("PAGE1-CREEP") for w in r_bad["warnings"]), r_bad["warnings"]
    assert r_bad["metrics"]["page1_math_delta"] >= 2

    # Adding the exact same math & parentheticals inside Section 2 Method must NOT fire PAGE1-CREEP
    method_new = (
        "\\begin{document}\n"
        "\\begin{abstract}\nWe present a scan-free 2D token mixer.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        f"{GridMix_GOOD_HUMAN_INTRO}\n"
        "\\section{Method}\nWe mix $m$ chunks in $O(m \\log m)$ and clip weights to $\\ell_1 < 1$ "
        "(a groupwise variant of Ball\\'e et al., 2016) (implemented without retraining on target sizes).\n"
        "\\end{document}\n"
    )
    r_method = polish_diff.compare_texts(old_tex, method_new, stage="language")
    assert not any(w.startswith("PAGE1-CREEP") for w in r_method["warnings"]), r_method["warnings"]


def test_outline_parallel_zero_lookahead_front_read_isolation_and_fail_closed(tmp_path: Path, capsys) -> None:
    pdir = tmp_path / "paper"
    pdir.mkdir()
    main_tex = pdir / "main.tex"
    main_tex.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Grid-Based State Mixing}\n"
        "\\begin{abstract}\nWe introduce a scan-free 2D mixer.\n\\end{abstract}\n"
        "\\section{Introduction}\n"
        f"{GridMix_BAD_ZIP_INTRO}\n"
        "\\section{Method}\n"
        "SECRET_METHOD_DEF_TOKEN_XYZ: GridMix runs K=4 steps, pools into m coarse chunks, then applies damping and readout.\n"
        "\\section{Experiments}\nTable 1 compares matched-budget baselines.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    front_only = rds_paper_front_read.slice_front_only(main_tex.read_text(encoding="utf-8"))
    assert "GridMix resolves both" in front_only
    assert "SECRET_METHOD_DEF_TOKEN_XYZ" not in front_only
    assert "\\section{Method}" not in front_only

    seen_front_prompts: list[str] = []

    def _runner(cmd, **kw):
        pin = kw.get("input", "")
        if "ZERO-LOOKAHEAD FRONT-DOOR COLD READ" in pin:
            seen_front_prompts.append(pin)
            assert "SECRET_METHOD_DEF_TOKEN_XYZ" not in pin
            assert "\\section{Method}" not in pin
            return _mock_proc(
                cmd,
                {
                    "front_verdict": {
                        "readable_cold": False,
                        "zip_archive_risk": "high",
                        "top_front_friction": "Intro P1 packs 7 tasks and 6 undefined forward-referenced terms.",
                    },
                    "undefined_forward_refs": [
                        {
                            "location": "Intro P1",
                            "quote": "before the final step",
                            "why_confusing": "No multi-step loop was introduced earlier.",
                            "impact": "block",
                        },
                        {
                            "location": "Intro P1",
                            "quote": "O(m log m)",
                            "why_confusing": "Variable m is never defined before use.",
                            "impact": "block",
                        },
                    ],
                    "page1_evictions": [
                        {
                            "location": "Intro P1",
                            "quote": "via 2D-FFT without retraining",
                            "evict_to": "method",
                            "reason": "Implementation/rebuttal detail belongs in Section 2.",
                        }
                    ],
                    "zip_paragraphs": [
                        {"location": "Intro P1", "job_count": 7, "summary": "Overloaded compressed Method summary."}
                    ],
                },
            )
        return _mock_proc(
            cmd,
            {
                "outline_verdict": {
                    "spine_coherent": True,
                    "top_structural_defect": "none",
                    "laundering_risk": "low",
                    "ready_to_rewrite_prose": True,
                },
                "reverse_outline": [
                    {"section": "Intro", "para": 1, "actual_argument": "Introduces GridMix.", "bridge_to_next": "Method.", "flag": "ok"}
                ],
                "claim_evidence_matrix": [
                    {
                        "claim_id": "NEW-01", "location": "Intro", "proposition": "GridMix avoids 1D scanning",
                        "qualifiers": {}, "evidence_ref": "Table 1", "grounding": "G3", "verdict": "supported", "note": "ok",
                    }
                ],
            },
        )

    # Even when full-paper outline looks green (due to lookahead), zero-lookahead front-read fails closed!
    res = review_panel.run_outline(main_tex, out_dir=tmp_path / "out_outline", runner=_runner)
    assert len(seen_front_prompts) == 1
    assert res["ok"] is False
    assert res["complete"] is True
    assert res["front_blocking_count"] == 3  # 2 blocking undefined refs + 1 high zip_archive_risk
    assert res["front_eviction_count"] == 1
    dig = review_format_lib.format_review_compact(res)
    assert "OUTLINE_DIGEST [FAIL]" in dig
    assert "front_block=3 front_evict=1" in dig
    assert "FRONT_ZIP_RISK=high" in dig
    assert "[FRONT/undef/block]" in dig
    assert "[FRONT/evict->method]" in dig
    assert len(dig.strip().splitlines()) <= 20

    # CLI --no-front-read dry-run opt-out
    assert rds_cli.main(["review", str(pdir), "--mode", "outline", "--no-front-read", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["front_read_enabled"] is False and dry["front_prompt_chars"] == 0


def test_human_owned_zh_logic_protocol_and_charter_caps() -> None:
    sk = (ROOT / "skills" / "paper-write" / "SKILL.md").read_text(encoding="utf-8")
    wc = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_text(encoding="utf-8")
    mg = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8")
    tr = (ROOT / "skills" / "paper-write" / "triggers.json").read_text(encoding="utf-8")
    br = section_brief.format_brief_markdown(section_brief.build_brief("intro", venue="cvpr"))

    assert "native-language 1-sentence" in sk and "Page-1 firewall" in sk
    assert "native-language 1-sentence" in wc and "Page-1 firewall" in wc
    assert "Stage 0.5" in mg and "Native-Language Paragraph Plan" in mg
    assert "native 1-sent/para" in tr
    assert "Page-1 firewall" in br and "1-sentence native-language summary" in br and "LLM Zip-Archive Intro" in br

    for rel in (
        "rds/doc/audit_prefix.py",
        "rds/doc/ledger.py",
        "rds/doc/audit_narrative.py",
        "rds/doc/audit_behavior.py",
        "rds/doc/gate.py",
        "rds/doc/review_panel.py",
        "rds/doc/review_readers.py",
    ):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= 1_000, f"{rel} exceeded 1,000L Charter cap ({len(lines)}L)"
    for rel in ("rds/doc/audit_prefix.py", "rds/doc/ledger.py"):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert [i + 1 for i, ln in enumerate(lines) if len(ln) > 180] == [], f"{rel} has >180-char lines"
