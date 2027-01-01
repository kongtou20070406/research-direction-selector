"""Tests for v8.28.22 surgical upgrades (ZLab 3-layout picker, Ctrl+F search_quote, writing/caption hygiene)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
if str(PW_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(PW_SCRIPTS))

from rds.doc import audit_narrative as pnc  # noqa: E402
from rds.doc import review_rubrics as rrl  # noqa: E402
from rds.doc import review_triage as rtl  # noqa: E402


def test_figure_and_writing_craft_upgrades_preserve_human_locks_and_budgets() -> None:
    fig_skill = (ROOT / "skills" / "paper-figure-craft" / "SKILL.md").read_bytes()
    assert len(fig_skill) <= 2_560, f"paper-figure-craft/SKILL.md exceeded 2,560B: {len(fig_skill)}B"
    fig_txt = fig_skill.decode("utf-8")
    assert "3 rough layouts in one HTML page" in fig_txt
    assert "Quick brief before plotting" in fig_txt
    assert "Fix only the flagged panel in place" in fig_txt

    wf_txt = (ROOT / "skills" / "paper-figure-craft" / "references" / "narrative-and-show-workflow.md").read_text(encoding="utf-8")
    assert "30s chat approval" in wf_txt
    assert "wait for human selection before polishing" in wf_txt

    pal_txt = (ROOT / "skills" / "paper-figure-craft" / "references" / "palettes-and-typography.md").read_text(encoding="utf-8")
    assert "round Y-axis ticks" in pal_txt
    assert "category-wide bolding" in pal_txt
    assert "visual gutter" in pal_txt

    wc_raw = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_bytes()
    assert len(wc_raw) <= 4_608, f"writing-craft.md exceeded 4,608B: {len(wc_raw)}B"
    wc_txt = wc_raw.decode("utf-8")
    assert "commonly assumed" in wc_txt
    assert "<=120w" in wc_txt and "<=60w" in wc_txt
    assert "lone single-subsections" in wc_txt
    assert "1–3 word widow lines" in wc_txt
    assert "## Calm Revision Discipline" in wc_txt


def test_review_prompts_require_search_quote_across_all_tiers() -> None:
    for tier in ("method", "novelty", "exposition", "all"):
        tail = rrl.build_tier_prompt_tail(tier)
        assert '"search_quote":' in tail, f"tier={tier} missing search_quote in blocker schema"
        assert "Ctrl+F" in tail, f"tier={tier} missing Ctrl+F verbatim quote rule"


def test_normalize_triage_and_compact_digest_preserve_verbatim_ctrl_f_and_track_missing(tmp_path: Path) -> None:
    src_tex = (
        "Our ablations show that\n"
        "substantially more signal is recoverable than commonly assumed\n"
        "across held-out regimes. Moreover \\citep{tong2024} proves convergence.\n"
    )
    multiline_quote = "Our ablations show that\nsubstantially more signal is recoverable than commonly assumed"
    assert multiline_quote in src_tex

    raw = {
        "score_6": 4.2,
        "confidence": 4,
        "subscores": {"method": 4.5, "novelty": 4.2, "exposition": 4.0},
        "summary": "Needs tighter locator.",
        "blockers": [
            {
                "severity": "major",
                "kind": "evidence",
                "location": "Section 1",
                "search_quote": f"  {multiline_quote}  ",
                "threatens": "Motivation premise",
                "cheapest_fix": "narrow",
                "issue": "Uncited assumption claim",
                "fix": "Cite prior work or rephrase",
            },
            {
                "severity": "fatal",
                "kind": "evidence",
                "location": "Section 3",
                "search_quote": "",
                "threatens": "Main empirical claim",
                "cheapest_fix": "reaggregate",
                "issue": "Missing locator on real fatal science blocker must NOT be demoted",
                "fix": "Verify Table 1 split",
            },
            {
                "severity": "minor",
                "kind": "presentation",
                "location": "Section 4",
                "search_quote": "   ",
                "search": r"\citep{tong2024}",
                "issue": "Used as sentence subject",
                "fix": "Change to citet",
            },
            {
                "severity": "minor",
                "kind": "presentation",
                "location": "Section 5",
                "search_quote": ["hostile", "list"],
                "issue": "Hostile non-string search_quote",
                "fix": "Ignore safely",
            },
        ],
    }
    norm = rtl.normalize_review(raw, "calibrated", enforce_threatens=True)
    assert norm is not None
    b0, b1, b2, b3 = norm["blockers"]
    # Exact verbatim multiline substring preserved (NOT broken by newline-to-space joining)
    assert b0["search_quote"] == multiline_quote
    assert b0["search_quote"] in src_tex
    # Real fatal evidence blocker with blank search_quote stays fatal (never silently demoted)
    assert b1["severity"] == "fatal" and b1["search_quote"] == ""
    assert b2["search_quote"] == r"\citep{tong2024}" and b2["search_quote"] in src_tex
    assert b3["search_quote"] == ""

    norm["ok"] = True
    triage = rtl.build_triage([norm], cur_score=4.2, tier="all")
    assert triage["evidence_blockers"][0]["search_quote"] == multiline_quote
    assert triage["counts"]["missing_search_quote"] == 1
    assert triage["counts"]["fatal_or_major_evidence"] == 2

    payload = {
        "ok": True,
        "mode": "review",
        "tier": "all",
        "review_round": 1,
        "consensus_score_6": 4.2,
        "scoreboard": triage["scoreboard"],
        "triage": triage,
    }
    digest = rrl.format_review_compact(payload, out_dir=tmp_path / "out")
    lines = digest.splitlines()
    assert len(lines) <= 20
    # Compact digest picks the longest contiguous verbatim single line (still a literal substring of src_tex!)
    expected_compact = "substantially more signal is recoverable than commonly assumed"[:56]
    assert expected_compact in src_tex
    assert f'[Search: "{expected_compact}"]' in digest
    assert r'[Search: "\citep{tong2024}"]' in digest

    # Negative: empty / hostile search_quote in compact digest emits no empty `[Search: ""]` and never crashes
    hostile_payload = {
        "ok": True,
        "mode": "review",
        "blockers": [
            {"severity": "major", "kind": "presentation", "location": "Sec 2", "search_quote": {"bad": 1}, "issue": "Check"},
            {"severity": "minor", "kind": "presentation", "location": "Sec 3", "search_quote": "   ", "issue": "Blank"},
        ],
    }
    h_digest = rrl.format_review_compact(hostile_payload, out_dir=tmp_path / "h_out")
    assert "[Search:" not in h_digest
    assert len(h_digest.splitlines()) <= 20


def test_caption_narrative_gate_thresholds_95w_clean_vs_125w_warn_vs_140w_error() -> None:
    def _wrap(words: list[str], lbl: str) -> str:
        return rf"\begin{{figure}}\caption{{{' '.join(words)}}}\label{{fig:{lbl}}}\end{{figure}} See Fig.~\ref{{fig:{lbl}}}."

    base_words = (
        "Overview of our decoupled spatial mixer across restoration backbones. "
        "Left illustrates how multi-directional state scans couple coarse context with serial latency across channel groups. "
        "Middle depicts our bounded real-scalar update that separates coarse receptive-field expansion from local texture filtering without extra gating branches. "
        "Right summarizes matched-budget fidelity and inference runtime across diverse image restoration benchmarks, demonstrating that coarse isotropic coverage accounts for the main quality improvement while keeping latency low across both tested vision architectures and evaluation resolutions under identical training schedules."
    ).split()
    # Explicitly verify word counts on the exact regex used by paper_narrative_checks
    w95 = base_words[:80] + ["Clean", "additional", "context", "explains", "every", "visual", "element", "directly", "for", "first-time", "readers", "without", "jargon", "or", "noise."]
    assert 90 <= len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", " ".join(w95))) <= 115
    res_95 = pnc.check_narrative_texts([("hero95.tex", _wrap(w95, "h95"))])
    assert res_95["errors"] == []
    assert res_95["warnings"] == []

    # 125-word clean caption crosses >120w advisory boundary -> CAPTION-DENSE warning, 0 errors
    w125 = w95 + ["extra", "descriptive", "sentence", "words"] * 8
    cnt125 = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", " ".join(w125)))
    assert 121 <= cnt125 <= 134, f"expected 121..134w, got {cnt125}"
    res_125 = pnc.check_narrative_texts([("hero125.tex", _wrap(w125, "h125"))])
    assert res_125["errors"] == []
    assert any(w.startswith("CAPTION-DENSE") for w in res_125["warnings"])

    # 142-word caption crosses >135w hard ceiling -> CAPTION-UNREADABLE-SOUP error
    w142 = w125 + ["overflow", "caption", "prose", "tokens"] * 5
    cnt142 = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", " ".join(w142)))
    assert cnt142 > 135
    res_142 = pnc.check_narrative_texts([("hero142.tex", _wrap(w142, "h142"))])
    assert any(e.startswith("CAPTION-UNREADABLE-SOUP") and "<=120w" in e for e in res_142["errors"])
