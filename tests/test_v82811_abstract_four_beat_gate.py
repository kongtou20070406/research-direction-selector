"""Regression & 0%-FP pre-AI calibration tests for v8.28.11 4-beat Abstract gates, ratchet & review anti-incentive."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts", ROOT / "tests"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import paper_narrative_checks as pnc  # noqa: E402
import paper_numeric_profile as pnp  # noqa: E402
import paper_prose_ratchet as ppr  # noqa: E402
import paper_subagent_pack as psp  # noqa: E402
import review_panel as rp  # noqa: E402
import review_rubric_lib as rrl  # noqa: E402
import section_brief as sb  # noqa: E402
from test_plain_check_calibration import PRE_AI_ABSTRACTS  # noqa: E402

_ABSTRACT_CODES = {"NARR-ABSTRACT-LEDGER", "NARR-ABSTRACT-AUDIT-CLUTTER", "NARR-ABSTRACT-STRUCTURE"}


def _wrap_abs(body: str) -> str:
    return (
        "\\documentclass{article}\n\\begin{document}\n"
        f"\\begin{{abstract}}\n{body}\n\\end{{abstract}}\n"
        "\\section{Introduction}\n"
        "High-resolution modeling requires careful local and global context alignment across diverse regimes.\n"
        "\\end{document}\n"
    )


def test_zero_false_positives_on_all_12_complete_pre_ai_classics() -> None:
    assert len(PRE_AI_ABSTRACTS) == 12
    fps = []
    for name, raw in PRE_AI_ABSTRACTS.items():
        tex_abs = re.sub(r"(?<!\\)%", r"\\%", raw)
        res = pnc.check_narrative_texts([("classic.tex", _wrap_abs(tex_abs))])
        for d in res["diagnostics"]:
            if d["code"] in _ABSTRACT_CODES:
                fps.append((name, d["code"], d["observed"]))
    assert fps == [], f"Unexpected Abstract false positives on 12 pre-AI classics: {fps}"


def test_four_beat_abstract_detectors_recall_and_clean_passes() -> None:
    # 1. Inverted result-first opening + dense scorecard + GPU/kernel spec clutter
    inverted = (
        "Deploying crop-trained vision transformers directly on megapixel scans avoids stitching artifacts; "
        "we show a 2.01M model segments 8.2-megapixel scans in one 234\\,ms pass on L4 under FP32. "
        "Eight narrow masks replace compact disks to extend reach $2.44\\times$ with fused Triton kernels. "
        "On dataset A, reach lifts F1 by 0.92 points and coherent masks add 0.19 points to reach 76.56\\%. "
        "On dataset B, latency drops 2.9\\%--5.7\\% and fused kernels beat FlexAttention by 24.2\\%--34.2\\%."
    )
    r_inv = pnc.check_narrative_texts([("inv.tex", _wrap_abs(inverted))])
    c_inv = {d["code"] for d in r_inv["diagnostics"]}
    assert {"NARR-ABSTRACT-LEDGER", "NARR-ABSTRACT-AUDIT-CLUTTER", "NARR-ABSTRACT-STRUCTURE"} <= c_inv, c_inv

    # 2. Mini-rebuttal / ablation-chatter abstract (EN + ZH) with low raw number count
    rebuttal_en = (
        "High-resolution restoration requires local detail and long-range context. "
        "Sequential scans distort 2D locality whereas purely local updates stay myopic. "
        "We introduce a decoupled 2D mixer separating local diffusion from coarse chunk context. "
        "Retrained haze controls favor distance weighting over uniform mixing, with wide paired intervals. "
        "Under the same scaffold, our mixer leads matched-recipe haze recovery while a rival leads deblurring, "
        "running $2.08\\times$ faster in FP32 under CUDA Graph via a fused CUDA kernel."
    )
    r_reb_en = pnc.check_narrative_texts([("reb_en.tex", _wrap_abs(rebuttal_en))])
    assert any(d["code"] == "NARR-ABSTRACT-AUDIT-CLUTTER" for d in r_reb_en["diagnostics"]), r_reb_en["diagnostics"]

    rebuttal_zh = (
        "高分辨率线状结构分割从百万像素图像中提取细长连通网络。"
        "由于全图标注稀缺且稠密注意力呈平方级开销，现有方法依赖裁剪训练与滑窗推理。"
        "为消除滑窗网格依赖，本文结合逐像素归一化与八个固定细长椭圆掩码。"
        "保 297 偏移并集的消融对照表明打破头内连续性仍保留大部分收益且在留出集统计未分胜负，"
        "同配方重训的配对置信区间较宽，在单卡低显存纯 FP32 下以融合 Triton 核完成推理。"
    )
    r_reb_zh = pnc.check_narrative_texts([("reb_zh.tex", _wrap_abs(rebuttal_zh))])
    assert any(d["code"] == "NARR-ABSTRACT-AUDIT-CLUTTER" for d in r_reb_zh["diagnostics"]), r_reb_zh["diagnostics"]

    # 3. Missing causal motivation (topic -> We propose with zero prior-failure/bottleneck cue)
    no_mot = (
        "Image restoration aims to recover clean photographs across diverse weather and camera settings. "
        "We propose a dual-branch network combining multi-scale convolutions with coarse chunk attention. "
        "Our module applies adaptive group normalization to keep feature norms bounded across layers. "
        "Across three benchmarks, the model raises image fidelity while reducing computational cost."
    )
    r_nomot = pnc.check_narrative_texts([("nomot.tex", _wrap_abs(no_mot))])
    assert any(d["code"] == "NARR-ABSTRACT-STRUCTURE" for d in r_nomot["diagnostics"]), r_nomot["diagnostics"]

    # 4. Result-tail bloat with 0 raw numbers (>=4 result sentences consuming >=58% of words)
    tail_bloat = (
        "High-resolution restoration requires local detail and global context. "
        "One-dimensional scan mixers distort 2D locality and introduce directional bias. "
        "We propose a scan-free decoupled local-global mixer. "
        "On haze benchmarks our mixer consistently improves structural fidelity over multi-scan baselines across weather splits. "
        "On motion deblurring our decoupled design expands effective reach while retaining sharp edge responses over local filters. "
        "On real denoising it preserves fine textures across unseen camera resolutions and transfers directly to other backbones. "
        "Across backbone replacements our operator achieves faster runtime and stronger visual consistency across evaluation regimes."
    )
    r_bloat = pnc.check_narrative_texts([("bloat.tex", _wrap_abs(tail_bloat))])
    assert any(d["code"] == "NARR-ABSTRACT-LEDGER" for d in r_bloat["diagnostics"]), r_bloat["diagnostics"]

    # 5. Clean 4-beat EN & Systems abstracts MUST produce 0 abstract warnings
    clean_ml = (
        "High-resolution image restoration requires both fine 2D local interactions and long-range spatial context. "
        "Visual state space models achieve linear complexity by flattening 2D grids into 1D scan sequences, "
        "but forcing a single scan chain to handle both local mixing and global transport breaks 2D locality and introduces directional bias, "
        "while purely local propagation remains spatially myopic. "
        "We propose a scan-free 2D mixer that decouples synchronous gain-bounded neighborhood diffusion from a single coarse, "
        "distance-weighted chunk context exchange, stabilized by shared soft group-RMS normalization with provable resolution-independent bounds. "
        "Across dehazing, deblurring, and denoising on two backbones, this design preserves compact receptive-field cores, "
        "cuts multiply-accumulate cost by 27\\%--33\\% versus four-scan baselines, and speeds up inference by up to $2\\times$."
    )
    clean_sys = (
        "Segmenting thin curvilinear structures from megapixel imagery typically relies on small-crop training and sliding windows. "
        "However, sliding windows induce grid-dependent topology flips beneath flat global F1, while direct full-image inference "
        "strains CNN memory and exposes crop-trained Vision Transformers to dark-border normalization drift and short local reach. "
        "We replace spatial GroupNorm with pixelwise RMS normalization and adopt eight fixed narrow ellipses instead of circular windows "
        "at equal key budget, whose convexity enables exact block pruning during single-pass inference. "
        "Across retinal and aerial road benchmarks, elliptical masks improve segmentation accuracy over disks while segmenting 8.2MP images in 234\\,ms under 3\\,GiB."
    )
    for lbl, body in (("clean_ml.tex", clean_ml), ("clean_sys.tex", clean_sys)):
        res = pnc.check_narrative_texts([(lbl, _wrap_abs(body))])
        bad = [d for d in res["diagnostics"] if d["code"] in _ABSTRACT_CODES]
        assert bad == [], (lbl, bad)

    # All emitted abstract diagnostics carry all 6 guided fields
    for res in (r_inv, r_reb_en, r_nomot, r_bloat):
        for d in res["diagnostics"]:
            if d["code"] in _ABSTRACT_CODES:
                for field in ("code", "severity", "observed", "move_to", "rewrite_move", "guardrail"):
                    assert d.get(field), (field, d)


def test_abstract_ratchet_subagent_packet_brief_and_review_rubric(tmp_path: Path) -> None:
    clean_body = (
        "High-resolution restoration requires local detail and global context. "
        "One-dimensional scans break 2D locality and create directional bias, while local filters remain myopic. "
        "We propose a scan-free 2D mixer that decouples gain-bounded local diffusion from a single coarse chunk context exchange. "
        "Across restoration benchmarks, our mixer cuts compute by 30\\% while preserving sharp local detail."
    )
    regressed_body = (
        "High-resolution restoration requires local detail and global context. "
        "One-dimensional scans break 2D locality and create directional bias. "
        "We propose a scan-free 2D mixer that decouples local diffusion from coarse chunk context. "
        "Retrained controls show wide paired intervals on matched-recipe benchmarks under CUDA Graph FP32, "
        "hitting 31.8 dB, 32.1 dB, 30.9 dB, 34.0 dB, 33.7 dB, and $2.08\\times$ speedup."
    )
    pdir = tmp_path / "paper"
    pdir.mkdir()
    tex = pdir / "main.tex"
    tex.write_text(_wrap_abs(clean_body), encoding="utf-8")
    snap = tmp_path / "ratchet.json"
    saved = ppr.run_ratchet_cli(pdir, save_path=snap)
    assert saved["ok"] and isinstance(saved["profile"].get("abstract"), dict)
    assert saved["profile"]["abstract"]["audit_clutter_count"] == 0

    # Backward compatibility: legacy snapshot without "abstract" key still validates & passes
    legacy = json.loads(snap.read_text(encoding="utf-8"))
    legacy.pop("abstract", None)
    assert ppr._validate_baseline_profile(legacy) is None
    assert ppr.compare_ratchet(legacy, saved["profile"])["ok"] is True

    # Regressing the Abstract MUST trigger RATCHET-ABSTRACT-REGRESSION
    tex.write_text(_wrap_abs(regressed_body), encoding="utf-8")
    failed = ppr.run_ratchet_cli(pdir, baseline_path=snap)
    assert not failed["ok"]
    assert any("RATCHET-ABSTRACT-REGRESSION" in e for e in failed["errors"]), failed["errors"]

    # Subagent section work-packet for Abstract surfaces Abstract metrics + 4-beat card + diagnostics
    pkt = psp.build_section_packet(pdir, "abstract", venue="icml")
    assert pkt["ok"] and "Current Abstract metrics" in pkt["packet_md"]
    assert "Beat 2 — Causal Motivation" in pkt["packet_md"]
    assert "NARR-ABSTRACT-AUDIT-CLUTTER" in pkt["packet_md"]

    # Section brief, blind Stage A, Pitch & Compare anti-perverse-incentive clauses
    brief = sb.build_brief("abstract", venue="icml")["cards"][0]
    assert "4-Beat Contract" in brief["title"] and any("Causal Motivation" in m for m in brief["moves"])
    assert "ABSTRACT_MISSING_MOTIVATION" in rrl.EXPOSITION_ISSUES
    assert "ABSTRACT_REBUTTAL_BLOAT" in rrl.EXPOSITION_ISSUES
    assert "NEVER flag it as `soundness_regression_in`" in rrl.COMPARE_EVIDENCE_PRESERVATION
    assert "Causal Motivation" in rrl.BLIND_READ_PROMPTS[0]
    pitch_p = rp.build_pitch_prompt("Title\nAbstract\nIntro", venue="ICML")
    assert "abstract_four_beats" in pitch_p

    # Line & Charter byte budgets
    for rel in (
        "skills/paper-write/scripts/paper_numeric_profile.py",
        "skills/paper-write/scripts/paper_prose_ratchet.py",
        "skills/paper-write/scripts/review_panel.py",
    ):
        n_lines = len((ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert n_lines <= 1000, f"{rel} grew to {n_lines}L (>1000)"
    must_read_bytes = sum(
        len((ROOT / "skills" / "paper-write" / rel).read_bytes())
        for rel in ("SKILL.md", "references/writing-craft.md")
    )
    assert must_read_bytes <= 12288, f"paper-write must_read grew to {must_read_bytes}B (>12288)"


def test_cold_review_p1_p2_fixes_abbrevs_held_out_method_first_and_input_ratchet(tmp_path: Path) -> None:
    # P1-1 & P1-3: routine "held-out data", "under the same architecture", and "across domains/languages" MUST NOT false-positive
    routine_prose = (
        "Cross-lingual transfer requires shared representations across languages. "
        "Standard encoders struggle when evaluated on held-out data because domain shifts break static alignments. "
        "We propose a lightweight alignment layer that preserves geometric structure across domains and across modalities. "
        "We evaluate under the same architecture as prior work on held-out test splits, e.g. ResNet and ViT, "
        "and observe consistent gains across tasks without extra inference cost."
    )
    r_routine = pnc.check_narrative_texts([("routine.tex", _wrap_abs(routine_prose))])
    bad_routine = [d for d in r_routine["diagnostics"] if d["code"] in _ABSTRACT_CODES]
    assert bad_routine == [], bad_routine

    # P2-4: abbreviation dots (e.g., vs., Fig., et al.) do NOT inflate sentence count
    prof_abbr = pnp.profile_abstract_text(
        "Standard encoders fail on long sequences (e.g. Vaswani et al. vs. RNNs, see Fig. 1). "
        "We propose a tiled attention block that avoids quadratic memory."
    )
    assert prof_abbr["sentences"] == 2, prof_abbr

    # P2-5: method-first ("We propose ..." / "This paper proposes ...") with zero motivation MUST trigger NARR-ABSTRACT-STRUCTURE
    method_first_no_mot = (
        "This paper proposes FooNet for image classification across natural scenes. "
        "Our model stacks lightweight spatial mixing layers with channel normalization. "
        "The architecture uses uniform group projections at every stage. "
        "Experiments show strong accuracy on standard recognition benchmarks."
    )
    r_mf = pnc.check_narrative_texts([("mf.tex", _wrap_abs(method_first_no_mot))])
    assert any(d["code"] == "NARR-ABSTRACT-STRUCTURE" for d in r_mf["diagnostics"]), r_mf["diagnostics"]

    # P1-2 & P2-6 & P2-7: `\input{abstract}` works under run_ratchet_cli, deleting Abstract triggers RATCHET-ABSTRACT-REMOVED,
    # and corrupt `audit_strong_count` fails validation cleanly instead of raising ValueError
    pdir = tmp_path / "inc_paper"
    pdir.mkdir()
    (pdir / "abs.tex").write_text(
        "\\begin{abstract}\n"
        "High-resolution restoration requires local detail and global context. "
        "Sequential scans distort 2D locality while local filters stay myopic. "
        "We propose a decoupled 2D mixer separating local diffusion from coarse context. "
        "It cuts compute by 30\\% while preserving restoration fidelity.\n"
        "\\end{abstract}\n",
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{abs}\n\\section{Introduction}\nClean intro prose.\n\\end{document}\n",
        encoding="utf-8",
    )
    snap = tmp_path / "inc_ratchet.json"
    saved = ppr.run_ratchet_cli(pdir, save_path=snap)
    assert saved["ok"] and isinstance(saved["profile"].get("abstract"), dict)

    # Corrupt audit_strong_count must return validation error cleanly (not crash)
    corrupt = json.loads(snap.read_text(encoding="utf-8"))
    corrupt["abstract"]["audit_strong_count"] = "NaN"
    assert ppr._validate_baseline_profile(corrupt) == "invalid abstract.audit_strong_count"

    # Deleting Abstract must trigger RATCHET-ABSTRACT-REMOVED
    (pdir / "abs.tex").unlink()
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\section{Introduction}\nClean intro prose.\n\\end{document}\n",
        encoding="utf-8",
    )
    removed = ppr.run_ratchet_cli(pdir, baseline_path=snap)
    assert not removed["ok"] and any("RATCHET-ABSTRACT-REMOVED" in e for e in removed["errors"]), removed["errors"]

