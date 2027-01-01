#!/usr/bin/env python3
"""Dual positive & negative regression suite for `rds revision-pdf` annotated revision-comparison PDF builder."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import fitz  # type: ignore[import-not-found]
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import rds_cli  # noqa: E402
from rds.kernel import commands as rds_commands  # noqa: E402
from rds.doc import revision_pdf as rrp  # noqa: E402


def _make_sample_pdf(path: Path, pages: list[str], *, toc: list[list] | None = None) -> None:
    doc = fitz.open()
    for idx, body in enumerate(pages, 1):
        p = doc.new_page(width=595, height=842)
        p.insert_text((50, 72), f"Page {idx} Header", fontsize=12)
        p.insert_textbox(fitz.Rect(50, 96, 545, 760), body, fontsize=10)
    if toc:
        doc.set_toc(toc)
    doc.save(str(path))
    doc.close()


def _sample_spec(*, with_review_page: bool = True) -> dict:
    spec: dict = {
        "paper_name": "DEMO",
        "version_label": "2026.12.19 -> 2026.12.20",
        "headline": "DEMO 本轮补了哪些关键证据？",
        "overview_items": [
            {"title": "补齐入口归一化拆解对照", "page": 1, "summary": "拆开 RMSNorm 与尺度因子的独立作用，尾部漂移从 6.30% 降至 0.16%。"},
            {"title": "新增 Table 2 交叉消融与边界说明", "page": 2, "summary": "在同一 50M 骨干上交叉切换归一化与动态缓存，明确长度反转边界。"},
        ],
        "unchanged_summary": ["核心公式、主训练预算与 350M 主基准分数均沿用旧稿。"],
        "page_banners": [{"page": 2, "summary": "Table 2 交叉消融与长度反转说明"}],
        "highlights": [
            {"page": 1, "quote": "tail drift drops to 0.16%", "category": "added_evidence", "note": "新增 RMSNorm 独立消融数据。"},
            {"page": 1, "quote": "design choice grounded in prior work", "category": "argument_shift", "note": "将步骤索引排除归入既有设计选择。"},
            {"page": 2, "quote": "Table 2: Factorial ablation", "category": "needs_check", "note": "单种子结果，建议正文注明跨种子复核边界。"},
        ],
    }
    if with_review_page:
        spec["review_page"] = {
            "title": "固定轮数下，序列拉长后表现如何变化？",
            "subtitle": "训练长度上限为 8；数据取自新版第 2 页 Table 2。",
            "header_tag": "50M / Table 2",
            "table": {
                "title": "四组消融的最终状态准确率",
                "source_label": "原表 2",
                "source_page": 2,
                "meta": "50M 参数，单一种子 42，每组 256 题。",
                "headers": ["KV 缓存", "入口归一化", "Task A L=16", "Task B L=16"],
                "rows": [
                    ["动态", "启用", "75.4%", "48.8%"],
                    ["动态", "移除", "37.1%", "55.5%"],
                    ["冻结", "启用", "20.3%", "7.4%"],
                ],
                "highlight_row": 0,
            },
            "delta_bars": {
                "title": "动态 KV 下启用归一化带来的变化",
                "unit": "百分点",
                "items": [
                    {"label": "Task A L=16", "value": 38.3},
                    {"label": "Task B L=16", "value": -6.7},
                    {"label": "Task B L=24", "value": 15.2},
                ],
                "note": "Task B 在较短长度出现 -6.7 pp 反转，拉长至 L=24 转为 +15.2 pp。",
            },
            "feedback_items": [
                {
                    "title": "将 16 倍漂移结论限定在动态 KV 组",
                    "pages": [1, 2],
                    "body": "冻结 KV 组基线漂移为 0.0000，宜报告绝对差而非倍率。",
                    "suggested_text": "Under live dual-bank KV, removing entry norm inflates drift 16x.",
                    "links": [{"label": "Prior Paper §4.2", "url": "https://aclanthology.org/2021.emnlp-main.49.pdf#page=7"}],
                }
            ],
            "footnote": {"label": "读表提示", "text": "表内百分比均四舍五入至小数点后一位。"},
        }
    return spec


def test_revision_pdf_full_two_front_pages_links_annots_toc_and_cli(tmp_path: Path) -> None:
    old_pdf = tmp_path / "old.pdf"
    new_pdf = tmp_path / "new.pdf"
    _make_sample_pdf(old_pdf, ["Figure 1: Old architecture overview.", "Table 1: Old baseline results."])
    _make_sample_pdf(
        new_pdf,
        [
            "Figure 1: New architecture.\nAcross steps 4 to 16, tail drift drops to 0.16% under entry norm.\nWe treat omitting step index as a design choice grounded in prior work.",
            "Table 1: Baseline results.\nTable 2: Factorial ablation on unseen lengths showing reversal at L=16 and gain at L=24.",
        ],
        toc=[[1, "1 Introduction", 1], [1, "2 Experiments", 2]],
    )
    spec_p = tmp_path / "rev_spec.json"
    out_pdf = tmp_path / "DEMO_revision_diff.pdf"
    spec_p.write_text(json.dumps(_sample_spec(with_review_page=True), ensure_ascii=False, indent=2), encoding="utf-8")

    # End-to-end via unified `rds revision-pdf` CLI
    rc = rds_cli.main(["revision-pdf", str(new_pdf), "--spec", str(spec_p), "--old", str(old_pdf), "-o", str(out_pdf), "--json"])
    assert rc == 0 and out_pdf.is_file()

    doc = fitz.open(str(out_pdf))
    try:
        assert len(doc) == 4  # Page A + Page B + 2 original manuscript pages
        # Page A has GoTo links to manuscript pages (indices 2, 3) and Page B (index 1)
        p0_pages = {lk.get("page") for lk in doc[0].get_links() if lk.get("kind") == fitz.LINK_GOTO}
        assert {1, 2, 3}.issubset(p0_pages)
        assert "沿用旧稿的部分" in doc[0].get_text("text")
        assert "表格从 1 张变为 2 张" in doc[0].get_text("text")

        # Page B has GoTo links back to Page A (0), original Table 2 (3), and safe HTTPS URI link
        p1_links = doc[1].get_links()
        assert any(lk.get("kind") == fitz.LINK_GOTO and lk.get("page") == 0 for lk in p1_links)
        assert any(lk.get("kind") == fitz.LINK_GOTO and lk.get("page") == 3 for lk in p1_links)
        assert any(lk.get("kind") == fitz.LINK_URI and "aclanthology.org" in str(lk.get("uri")) for lk in p1_links)

        # Original pages (2 & 3) carry 3 native Highlight annotations with semantic subjects & nav links back to A/B
        annots_p1 = list(doc[2].annots() or [])
        annots_p2 = list(doc[3].annots() or [])
        assert len(annots_p1) == 2 and len(annots_p2) == 1
        subjects = {a.info.get("subject") for a in annots_p1 + annots_p2}
        assert subjects == {"新增证据", "论证调整", "建议复核"}
        assert any("RMSNorm" in (a.info.get("content") or "") for a in annots_p1)
        p2_nav = {lk.get("page") for lk in doc[2].get_links() if lk.get("kind") == fitz.LINK_GOTO}
        assert {0, 1}.issubset(p2_nav)

        # Merged TOC includes A, B, 重点对照, and shifted original TOC
        toc = doc.get_toc()
        assert toc[0][1].startswith("A") and toc[0][2] == 1
        assert toc[1][1].startswith("B") and toc[1][2] == 2
        assert any("1 Introduction" in item[1] and item[2] == 3 for item in toc)
        assert any("2 Experiments" in item[1] and item[2] == 4 for item in toc)
    finally:
        doc.close()

    # 1-front-page build (review_page omitted)
    out_1p = tmp_path / "one_front.pdf"
    res_1p = rrp.build_revision_pdf(new_pdf, _sample_spec(with_review_page=False), out_pdf=out_1p)
    assert res_1p["front_pages"] == 1 and res_1p["total_pages"] == 3 and out_1p.is_file()

    # Zero-LLM starter spec scaffolder detects changed pages
    init_p = tmp_path / "starter.json"
    assert __import__('rds.doc.cli', fromlist=['main_revision_pdf']).main_revision_pdf([str(new_pdf), "--old", str(old_pdf), "--init-spec", str(init_p), "--paper-name", "DEMO"]) == 0
    starter = json.loads(init_p.read_text(encoding="utf-8"))
    assert starter["paper_name"] == "DEMO" and starter["changed_pages_detected"] == [1, 2]


def test_revision_pdf_fail_closed_security_quote_checks_and_caps(tmp_path: Path) -> None:
    pdf = tmp_path / "paper.pdf"
    _make_sample_pdf(pdf, ["Our fixed-\nevidence mechanism holds under tight bounds."])
    spec = _sample_spec(with_review_page=False)
    spec["overview_items"] = [{"title": "Only page 1", "page": 1, "summary": "Summary."}]
    spec["page_banners"] = []

    # 1. Normalized fallback matches hyphenated line-wrap ("fixed-evidence mechanism holds"), while rejecting cross-word false positive ("micro scope" != "microscope")
    assert rrp._norm_tok("\ufb01xed-evidence") == "fixed-evidence"
    spec["highlights"] = [{"page": 1, "quote": "fixed-evidence mechanism holds", "category": "added_evidence", "note": "Wrap match."}]
    res_lig = rrp.build_revision_pdf(pdf, spec, out_pdf=tmp_path / "lig.pdf", dry_run=True)
    assert res_lig["highlights_matched"] == 1 and not (tmp_path / "lig.pdf").exists()

    cw_pdf = tmp_path / "crossword.pdf"
    _make_sample_pdf(cw_pdf, ["We use micro scope tests here."])
    cw_spec = dict(spec, highlights=[{"page": 1, "quote": "microscope", "category": "needs_check", "note": "Cross-word false positive must fail."}])
    with pytest.raises(ValueError, match="not found"):
        rrp.build_revision_pdf(cw_pdf, cw_spec, out_pdf=tmp_path / "cw_out.pdf", strict_quotes=True)

    # Deeply nested JSON fails closed with exit 2 (no unhandled RecursionError traceback)
    deep_spec = tmp_path / "deep.json"
    deep_spec.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
    assert __import__('rds.doc.cli', fromlist=['main_revision_pdf']).main_revision_pdf([str(pdf), "--spec", str(deep_spec), "--dry-run"]) == 2

    # 2. Strict quote verification fails closed on unmatched quote; --allow-unmatched-quotes degrades cleanly
    bad_q = dict(spec, highlights=[{"page": 1, "quote": "nonexistent phantom sentence", "category": "needs_check", "note": "Missing."}])
    with pytest.raises(ValueError, match="not found"):
        rrp.build_revision_pdf(pdf, bad_q, out_pdf=tmp_path / "fail.pdf", strict_quotes=True)
    res_allow = rrp.build_revision_pdf(pdf, bad_q, out_pdf=tmp_path / "allow.pdf", strict_quotes=False, dry_run=True)
    assert res_allow["highlights_matched"] == 0 and len(res_allow["highlights_unmatched"]) == 1

    # 3. Security fail-closed guards: input overwrite refusal, unsafe URL scheme, out-of-range page, bool-as-int
    with pytest.raises(ValueError, match="overwrite input PDF"):
        rrp.build_revision_pdf(pdf, spec, out_pdf=pdf)

    bad_url = _sample_spec(with_review_page=True)
    bad_url["overview_items"] = [{"title": "P1", "page": 1, "summary": "S."}]
    bad_url["page_banners"] = []
    bad_url["highlights"] = []
    bad_url["review_page"]["table"]["source_page"] = 1
    bad_url["review_page"]["feedback_items"][0]["pages"] = [1]
    bad_url["review_page"]["feedback_items"][0]["links"] = [{"label": "Evil", "url": "javascript:alert(1)"}]
    assert rrp.validate_revision_spec(bad_url, page_count=1)[0] is False

    bad_pg = dict(spec, overview_items=[{"title": "OOB", "page": 99, "summary": "S."}])
    assert rrp.validate_revision_spec(bad_pg, page_count=1)[0] is False

    bad_bool = dict(spec, overview_items=[{"title": "Bool", "page": True, "summary": "S."}])
    assert rrp.validate_revision_spec(bad_bool, page_count=1)[0] is False

    # Non-finite / huge delta bar values, out-of-range highlight_row, and out-of-range occurrence fail closed
    bad_nan = _sample_spec(with_review_page=True)
    bad_nan["overview_items"] = [{"title": "P1", "page": 1, "summary": "S."}]
    bad_nan["page_banners"] = []
    bad_nan["highlights"] = []
    bad_nan["review_page"]["table"]["source_page"] = 1
    bad_nan["review_page"]["feedback_items"] = []
    bad_nan["review_page"]["delta_bars"]["items"][0]["value"] = float("nan")
    assert rrp.validate_revision_spec(bad_nan, page_count=1)[0] is False
    bad_nan["review_page"]["delta_bars"]["items"][0]["value"] = 10**10000
    assert rrp.validate_revision_spec(bad_nan, page_count=1)[0] is False
    bad_nan["review_page"]["delta_bars"]["items"][0]["value"] = 1.5
    bad_nan["review_page"]["table"]["highlight_row"] = 99
    assert rrp.validate_revision_spec(bad_nan, page_count=1)[0] is False
    bad_occ = dict(spec, highlights=[{"page": 1, "quote": "fixed-evidence", "occurrence": 5, "category": "added_evidence", "note": "Too high occ."}])
    with pytest.raises(ValueError, match="not found"):
        rrp.build_revision_pdf(pdf, bad_occ, out_pdf=tmp_path / "occ.pdf", strict_quotes=True)

    # 4. Command budgets stay strictly green (per-module line caps enforced centrally by test_doc_hygiene)
    assert rds_commands.validate_commands(ROOT) == []
