"""v8.28.16 tests: Paper Scientific Context extraction, Abstract anti-circularity, Stage C missing_inference loop, and writing craft upgrades."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PW_SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
if str(PW_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(PW_SCRIPTS))

import paper_subagent_pack as psp  # noqa: E402
import review_rubric_lib as rrl  # noqa: E402
import section_brief as sb  # noqa: E402


def _make_paper(base: Path, *, title: str = "Residual Depth Study", abstract: str = "", extra_method: str = "") -> Path:
    pdir = base / "paper"
    (pdir / "sections").mkdir(parents=True, exist_ok=True)
    abs_txt = abstract or (
        "Deep plain networks exhibit higher training error than shallower counterparts. "
        "Adding an identity shortcut allows the deeper model to recover the shallower map at zero residual."
    )
    (pdir / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\nDepth optimization diverges from pure capacity bounds in plain stacks.\n",
        encoding="utf-8",
    )
    (pdir / "sections" / "method.tex").write_text(
        "\\section{Method}\n\\subsection{Residual Block}\n"
        "For matching tensor shapes we compute an additive block output $H(x) = x + F(x)$.\n" + extra_method,
        encoding="utf-8",
    )
    (pdir / "sections" / "experiments.tex").write_text(
        "\\section{Experiments}\nMatched-depth comparisons evaluate plain and residual stacks on ImageNet.\n",
        encoding="utf-8",
    )
    (pdir / "sections" / "conclusion.tex").write_text(
        "\\section{Conclusion}\nIdentity shortcuts preserve expressivity under matched dimensions.\n",
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\n"
        f"\\title{{{title}}}\n"
        "\\begin{document}\n"
        f"\\begin{{abstract}}\n{abs_txt}\n\\end{{abstract}}\n"
        "\\input{sections/intro}\n"
        "\\input{sections/method}\n"
        "\\input{sections/experiments}\n"
        "\\input{sections/conclusion}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    return pdir


def test_four_archetypes_scientific_context_and_doc_upgrades(tmp_path: Path) -> None:
    archetypes = {
        "method": (
            "How can deep recurrent blocks remain stable at 256 rollout steps without extra parameters?",
            "Unconstrained residual updates accumulate off-manifold drift when state error is zero.",
            "A zero-residual cancellation update enforces an exact fixed point under identity input.",
            "Stability holds across five benchmarks without degrading one-step accuracy.",
            "Requires smooth dynamics and bounded step sizes; degrades under discontinuous jumps.",
        ),
        "discovery": (
            "Which context span actually drives perplexity in autoregressive language models?",
            "Shuffling word order beyond 50 tokens barely alters perplexity whereas local shuffling spikes it.",
            "Distant history acts primarily as a coarse topic field rather than exact syntactic memory.",
            "Revises the default assumption that long-window gains reflect fine-grained distant syntax.",
            "Tested on English literary corpora under standard transformer decoders.",
        ),
        "negative": (
            "Does latent chain supervision perform multi-step computation during inference?",
            "Deleting or replacing intermediate latent tokens leaves held-out accuracy nearly unchanged.",
            "Rules out multi-step causal computation as the driver of the reported benchmark gains.",
            "Bounds the causal contribution of latent chains to under 0.4 percentage points at 95% confidence.",
            "Applies to fixed-length latent supervision on arithmetic and parity probes.",
        ),
        "theory": (
            "Can bounded-depth soft self-attention recognize periodic finite-state languages?",
            "As sequence length grows, fixed-width attention weights concentrate away from parity flips.",
            "Proves an impossibility bound unless depth or head count grows with input length.",
            "Establishes a separation between bounded-depth transformers and regular language recognizers.",
            "Holds under Lipschitz activations and bounded precision weights.",
        ),
    }

    for idx, (arch, (q, obs, adv, cons, scope)) in enumerate(archetypes.items()):
        proj = tmp_path / f"proj_{arch}"
        pdir = _make_paper(proj)
        (pdir / "plans").mkdir()
        (pdir / "plans" / "scope.md").write_text(
            f"# Stage 0 Scope Blueprint — {arch.title()} Study\n\n"
            "## 0. Four Questions for the Abstract / 摘要论证四问\n"
            f"- **Beat 1 · Open question**: 中文问题 | {q}\n"
            f"- **Beat 2 · Key observation**: 中文观察 | {obs}\n"
            f"- **Beat 3 · Intellectual advance**: 中文推进 | {adv}\n"
            f"- **Beat 4 · Established consequence**: 中文结论 | {cons}\n\n"
            "## 2. Conditions & Limits / 成立条件与适用边界\n"
            f"- **EN**: {scope}\n"
            "- **ZH**: 中文适用边界。\n",
            encoding="utf-8",
        )
        pkt = psp.build_section_packet(pdir, "method", project_root=proj)
        assert pkt["ok"], f"{arch}: {pkt}"
        md = pkt["packet_md"]
        assert "## Paper Scientific Context" in md
        assert "[Blueprint | plans/scope.md#L" in md
        assert f"Open question — {q}" in md
        assert f"Key observation — {obs}" in md
        assert f"Intellectual advance — {adv}" in md
        assert f"Established consequence — {cons}" in md
        assert f"Scope — {scope}" in md
        # Bilingual blueprint must pick English only (never duplicate ZH alongside EN)
        assert "中文问题" not in md and "中文适用边界" not in md

    # Bilingual Han-density disambiguation: EN half containing a Chinese term must still select single language
    mixed_beat = "深层网络训练误差更高 | Deeper plain networks (如残差前的 VGG) show higher training error."
    assert psp._pick_bilingual(mixed_beat, "en") == "Deeper plain networks (如残差前的 VGG) show higher training error."
    assert psp._pick_bilingual(mixed_beat, "zh") == "深层网络训练误差更高"
    # Pure English prose containing a pipe stays intact
    en_pipe = "Condition A holds | Condition B holds under matched compute."
    assert psp._pick_bilingual(en_pipe, "en") == en_pipe

    # Verify v8.28.16 doc upgrades in method-story-guide.md and writing-craft.md
    msg_txt = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8")
    assert "## 0. Four Questions for the Abstract / 摘要论证四问" in msg_txt
    assert "## 1. Central Claim & Reasoning / 核心主张与推理依据" in msg_txt
    assert "## 2. Conditions & Limits / 成立条件与适用边界" in msg_txt
    assert "Identify the smallest set of ideas needed to establish the contribution." in msg_txt
    assert "switch-free" not in msg_txt

    wc_path = ROOT / "skills" / "paper-write" / "references" / "writing-craft.md"
    wc_bytes = wc_path.read_text(encoding="utf-8-sig").encode("utf-8")
    wc_txt = wc_bytes.decode("utf-8")
    assert len(wc_bytes) <= 4_608, f"writing-craft.md exceeded 4,608B cap: {len(wc_bytes)}B"
    for phrase in (
        "Inspectable reasoning",
        "Narrative economy",
        "Evidence-calibrated force",
        "Readable technical exposition",
        "When a verified fact has a non-obvious consequence, state it explicitly and give the inference that licenses it.",
    ):
        assert phrase in wc_txt, phrase
    assert "stop after verified facts" not in wc_txt.lower()
    assert "H(x) = x + F(x)" not in wc_txt and "ResNet" not in wc_txt


def test_priority_ordering_non_splicing_legacy_motivation_and_draft_fallback(tmp_path: Path) -> None:
    proj = tmp_path / "prio_proj"
    pdir = _make_paper(proj, title="Adaptive Mixing Geometry")
    sec_method = psp.discover_manuscript_sections(pdir)["sections"][2]  # method
    draft = (pdir / "main.tex").read_text(encoding="utf-8")

    # 1. Corrupt pitch + template-only blueprint + fenced-block fake beats + HTML comments -> safely fall through to Draft!
    (pdir / "plans").mkdir()
    (pdir / "plans" / "template_only.md").write_text(
        "# Stage 0 Scope Blueprint\n"
        "<!--\n- **Beat 1 · Open question**: Hidden comment beat should never appear.\n-->\n"
        "```markdown\n- **Beat 1 · Open question**: Fenced code beat should never appear.\n```\n"
        "- **Beat 1 · Open question**: <ZH> | <EN>\n"
        "- **Beat 2 · Key observation**: TODO\n",
        encoding="utf-8",
    )
    (pdir / "pitch_bad.json").write_text("{not valid json", encoding="utf-8")
    ctx_draft = psp._extract_scientific_context(pdir, proj, sec_method, draft)
    assert "[Draft Text — NOT independent author intent]" in ctx_draft
    assert "Title — Adaptive Mixing Geometry" in ctx_draft
    assert "Hidden comment beat" not in ctx_draft and "Fenced code beat" not in ctx_draft

    # 2. GOAL.md & BELIEFS.md (Priority 3 & 4) outrank Draft (Priority 5) and keep original labels
    (proj / "GOAL.md").write_text("# Research Goal\n\nUnderstand why deep plain stacks fail to fit identity maps.\n", encoding="utf-8")
    (proj / "BELIEFS.md").write_text("# Hypotheses\n\nAdditive shortcuts ease optimization only when zero residual is exact.\n", encoding="utf-8")
    ctx_gb = psp._extract_scientific_context(pdir, proj, sec_method, draft)
    assert "[GOAL | GOAL.md#L3-L3]" in ctx_gb
    assert "Research Goal / Open Question — Understand why deep plain stacks fail" in ctx_gb
    assert "Working Hypotheses — Additive shortcuts ease optimization" in ctx_gb
    assert "[Draft Text — NOT independent author intent]" not in ctx_gb

    # 3. Priority 2 Pitch JSON beats GOAL/BELIEFS as primary (reading whitelisted strings only, ignoring non-strings)
    (pdir / "pitches").mkdir()
    (pdir / "pitches" / "pitch_v1.json").write_text(
        json.dumps({
            "open_question": "Pitch question about scaling limits.",
            "key_observation": "Pitch observation from depth sweeps.",
            "intellectual_advance": "Pitch additive parameterization.",
            "results": "Pitch 3.57% error under matched FLOPs.",
            "scope": "Pitch holds for matched tensor shapes.",
            "secret_prompt_blob": "MUST NEVER BE EXTRACTED",
            "exhibit_gaps": ["non-string list ignored"],
        }),
        encoding="utf-8",
    )
    ctx_pitch = psp._extract_scientific_context(pdir, proj, sec_method, draft)
    assert "[Pitch | pitches/pitch_v1.json (" in ctx_pitch
    assert "Pitch question about scaling limits." in ctx_pitch
    assert "MUST NEVER BE EXTRACTED" not in ctx_pitch

    # 4. Priority 1 Blueprint beats Pitch WITHOUT splicing Pitch's conflicting Beat 4 / Scope into Blueprint!
    #    Also test legacy Beat 2 · Causal Motivation staying labeled "Motivation" (NEVER "Key observation")!
    bp_old = pdir / "plans" / "a_legacy.md"
    bp_old.write_text(
        "# Stage 0 Scope Blueprint\n"
        "- **Beat 1 · Problem**: Legacy problem statement about deep networks.\n"
        "- **Beat 2 · Causal Motivation**: Gradient attenuation explains plain stack degradation.\n"
        "- **Beat 3 · Method**: Additive identity skip connection.\n",
        encoding="utf-8",
    )
    ctx_legacy = psp._extract_scientific_context(pdir, proj, sec_method, draft)
    assert "[Blueprint | plans/a_legacy.md#L" in ctx_legacy
    assert "Motivation — Gradient attenuation explains plain stack degradation." in ctx_legacy
    assert "Key observation —" not in ctx_legacy
    # Non-splicing: Pitch's Beat 4 ("Pitch 3.57% error") and Scope ("Pitch holds") MUST NOT be spliced into Blueprint!
    assert "Pitch 3.57% error" not in ctx_legacy and "Pitch holds" not in ctx_legacy

    # 5. Same-priority tiebreak: newer mtime wins; on equal mtime, lexicographically smaller relpath wins
    bp_new = pdir / "plans" / "z_newer.md"
    bp_new.write_text(
        "# Stage 0 Scope Blueprint\n"
        "- **Beat 1 · Open question**: Newer blueprint question takes precedence.\n",
        encoding="utf-8",
    )
    t_old = 1_700_000_000
    os.utime(bp_old, (t_old, t_old))
    os.utime(bp_new, (t_old + 60, t_old + 60))
    ctx_newer = psp._extract_scientific_context(pdir, proj, sec_method, draft)
    assert "[Blueprint | plans/z_newer.md#L" in ctx_newer
    assert "Newer blueprint question takes precedence." in ctx_newer
    # Equal mtime -> plans/a_legacy.md < plans/z_newer.md
    os.utime(bp_new, (t_old, t_old))
    ctx_tie = psp._extract_scientific_context(pdir, proj, sec_method, draft)
    assert "[Blueprint | plans/a_legacy.md#L" in ctx_tie


def test_scientific_context_1200b_budget_scope_priority_and_sentence_boundary(tmp_path: Path) -> None:
    proj = tmp_path / "budget_proj"
    pdir = _make_paper(proj)
    (pdir / "plans").mkdir()
    # Long multi-sentence beats (>2,000B total) + Scope with critical negation/condition sentence.
    long_beat = " ".join(
        f"Sentence {i} quantifies how deeper plain architectures lose optimization stability across matched budgets."
        for i in range(1, 7)
    )
    scope_sent1 = "Holds strictly under matched tensor dimensions and smooth Lipschitz blocks."
    scope_sent2 = "Does not improve throughput unless the batch size exceeds 32 on bandwidth-bound accelerators."
    (pdir / "plans" / "scope.md").write_text(
        "# Stage 0 Scope Blueprint\n"
        f"- **Beat 1 · Open question**: {long_beat}\n"
        f"- **Beat 2 · Key observation**: {long_beat}\n"
        f"- **Beat 3 · Intellectual advance**: {long_beat}\n"
        f"- **Beat 4 · Established consequence**: {long_beat}\n"
        "## 2. Conditions & Limits\n"
        f"- **EN**: {scope_sent1} {scope_sent2}\n",
        encoding="utf-8",
    )
    sec_method = psp.discover_manuscript_sections(pdir)["sections"][2]
    ctx = psp._extract_scientific_context(pdir, proj, sec_method, "")
    assert ctx.startswith("## Paper Scientific Context\n[Blueprint | plans/scope.md#L")
    assert len(ctx.encode("utf-8")) <= 1200
    # Scope and its negation/condition sentence survive intact even when Beats 1-4 exceed 1200B!
    assert scope_sent1 in ctx and scope_sent2 in ctx
    # Every emitted content line ends cleanly at a sentence boundary (never sliced mid-sentence)
    for ln in ctx.splitlines()[2:]:
        assert ln.endswith((".", "!", "?", "。", "！", "？")), f"Mid-sentence truncation detected: {ln!r}"

    # Packet stays strictly within default 16 KB cap and omits context cleanly when custom max_chars is tiny
    pkt_default = psp.build_section_packet(pdir, "method", project_root=proj)
    assert pkt_default["ok"] and pkt_default["packet_bytes"] <= 16000
    assert "## Paper Scientific Context" in pkt_default["packet_md"]

    pkt_tiny = psp.build_section_packet(pdir, "method", project_root=proj, max_chars=2600)
    assert pkt_tiny["ok"] and pkt_tiny["packet_bytes"] <= 2600
    assert "## Paper Scientific Context" not in pkt_tiny["packet_md"]


def test_abstract_anti_circularity_non_abstract_key_copy_skip_and_write_exclusion(tmp_path: Path) -> None:
    proj = tmp_path / "abs_guard"
    abs_text = (
        "Separating coarse routing from local filtering stabilizes 4K restoration without extra compute. "
        "Matched evaluations cut latency by 30 percent across five image datasets."
    )
    pdir = _make_paper(proj, abstract=abs_text)
    (proj / "BELIEFS.md").write_text("# Beliefs\n\nWorking hypothesis that must NEVER leak into Abstract context.\n", encoding="utf-8")

    # 1. sec["key"] == "abstract" with ONLY BELIEFS.md + Draft -> MUST return empty context (anti-circular!)
    sec_abs = psp.discover_manuscript_sections(pdir)["sections"][0]
    assert sec_abs["key"] == "abstract"
    draft = (pdir / "main.tex").read_text(encoding="utf-8")
    assert psp._extract_scientific_context(pdir, proj, sec_abs, draft) == ""
    pkt_abs_empty = psp.build_section_packet(pdir, "abstract", project_root=proj)
    assert pkt_abs_empty["ok"] and "## Paper Scientific Context" not in pkt_abs_empty["packet_md"]

    # 2. Non-abstract section key whose target file contains \begin{Abstract} (case-insensitive) -> SAME restriction!
    front_file = pdir / "front_matter.tex"
    front_file.write_text(f"\\section{{Front Matter}}\n\\begin{{Abstract}}\n{abs_text}\n\\end{{Abstract}}\n", encoding="utf-8")
    sec_front = {
        "key": "front_matter",
        "title": "Front Matter",
        "file": "front_matter.tex",
        "write_files": ["front_matter.tex"],
        "raw_tex": "\\section{Front Matter}\nSee preamble.",
    }
    assert psp._extract_scientific_context(pdir, proj, sec_front, draft) == ""

    # 3. Verbatim copy detection (NFKC + whitespace folding): Blueprint copying current Abstract is skipped,
    #    while an independent sentence or GOAL.md survives!
    (pdir / "plans").mkdir()
    (pdir / "plans" / "copied_bp.md").write_text(
        "# Stage 0 Scope Blueprint\n"
        # Fullwidth spaces & mixed case verbatim copy of Abstract sentences:
        "- **Beat 3 · Intellectual advance**: SEPARATING\u3000coarse   routing from local filtering stabilizes 4K restoration without extra compute.\n"
        "- **Beat 4 · Established consequence**: Matched evaluations cut latency by 30 percent across five image datasets.\n",
        encoding="utf-8",
    )
    assert psp._extract_scientific_context(pdir, proj, sec_abs, draft) == ""

    # Pitch with one copied sentence + one independent author sentence -> strips copied, keeps independent!
    (pdir / "pitch.json").write_text(
        json.dumps({
            "open_question": "Why do global mixers blur high-frequency edges under tight memory budgets?",
            "intellectual_advance": (
                "Separating coarse routing from local filtering stabilizes 4K restoration without extra compute. "
                "Decouple frequency bands before spatial mixing."
            ),
        }),
        encoding="utf-8",
    )
    ctx_indep = psp._extract_scientific_context(pdir, proj, sec_abs, draft)
    assert "[Pitch | pitch.json (" in ctx_indep
    assert "Decouple frequency bands before spatial mixing." in ctx_indep
    assert "stabilizes 4K restoration without extra compute" not in ctx_indep
    assert "Working hypothesis that must NEVER leak" not in ctx_indep

    # 4. Candidate file in write_files OR generated work-packet out_path is strictly excluded!
    (pdir / "pitch.json").unlink()
    bp_write = pdir / "scope_target.md"
    bp_write.write_text(
        "# Stage 0 Scope Blueprint\n- **Beat 1 · Open question**: Independent question inside write_files must be excluded.\n",
        encoding="utf-8",
    )
    sec_w = dict(sec_abs, write_files=[*sec_abs["write_files"], "scope_target.md"])
    assert psp._extract_scientific_context(pdir, proj, sec_w, draft) == ""
    assert psp._extract_scientific_context(pdir, proj, sec_abs, draft, excluded_paths={bp_write}) == ""


def test_stage_ab_blindness_stage_c_missing_inference_and_blocker_merge(tmp_path: Path) -> None:
    proj = tmp_path / "blind_loop"
    pdir = _make_paper(proj)
    (pdir / "plans").mkdir()
    (pdir / "plans" / "scope.md").write_text(
        "# Stage 0 Scope Blueprint\n"
        "- **Beat 1 · Open question**: SECRET_AUTHOR_INTENT_ONLY_FOR_PACKETS.\n",
        encoding="utf-8",
    )
    manuscript_txt = (
        "\\title{Residual Depth Study}\n"
        "\\begin{abstract}Short abstract text.\\end{abstract}\n"
        "\\section{Introduction}\nIntro text.\n"
        "\\section{Method}\nMethod text.\n"
        "\\section{Experiments}\nExperiment results.\n"
    )

    # 1. Stage A & B blind prompts contain Astra Round 2 §4.2 additions AND NEVER inject Scientific Context!
    prompts = rrl.build_blind_reconstruction_prompts(manuscript_txt, venue="ICML")
    assert prompts["blind_status"] == "isolated"
    assert "open question, key observation, intellectual advance, and established consequence" in prompts["stage_a"]
    assert "Do not infer author intent or supply a missing contribution." in prompts["stage_a"]
    assert "Identify the earliest materially missing step" in prompts["stage_b"]
    assert "Do not invent an intended argument." in prompts["stage_b"]
    assert "emit at most ONE item in major_issues." in prompts["stage_c"]
    assert "[missing_inference] Missing step:" in prompts["stage_c"]
    assert "SECRET_AUTHOR_INTENT_ONLY_FOR_PACKETS" not in prompts["stage_a"]
    assert "SECRET_AUTHOR_INTENT_ONLY_FOR_PACKETS" not in prompts["stage_b"]
    assert "## Paper Scientific Context" not in prompts["stage_a"]
    assert "## Paper Scientific Context" not in prompts["stage_b"]

    # 2. Stage C returns Method §3.2 [missing_inference]: appears ONCE in Method packet, 0 times in other sections!
    rev_c = tmp_path / "panel_summary_c.json"
    rev_c.write_text(
        json.dumps({
            "major_issues": [
                {
                    "severity": "major",
                    "location": "Method §3.2",
                    "issue": "[missing_inference] Missing step: explain why an identity shortcut makes zero residual sufficient to preserve the input. Blind recovery: the reader recovers an alternative parameterization but no optimization rationale.",
                    "fix": "State the identity-preserving case and distinguish its representational guarantee from the empirical optimization hypothesis.",
                },
                # Duplicate with lower severity vs blockers entry below to test dedupe + max severity retention
                {
                    "severity": "minor",
                    "location": "Method §3.2",
                    "issue": "Symbol gamma undefined before Eq. 2",
                    "fix": "",
                },
            ],
            "blockers": [
                {
                    "severity": "fatal",
                    "location": "Method §3.2",
                    "issue": "Symbol gamma undefined before Eq. 2",
                    "fix": "Define gamma immediately after Eq. 1",
                },
                {
                    "severity": "major",
                    "location": "Method §3.1",
                    "issue": "Existing method blocker must not be masked by major_issues",
                    "fix": "Clarify normalization domain",
                },
            ],
            "findings": [
                {"severity": "minor", "location": "Method §3.1", "issue": "Low-priority finding ignored when primary present"},
            ],
        }),
        encoding="utf-8",
    )
    pkt_method = psp.build_section_packet(pdir, "method", review_summary=rev_c, project_root=proj)
    assert pkt_method["ok"]
    md_m = pkt_method["packet_md"]
    assert md_m.count("[missing_inference]") == 1
    assert "Existing method blocker must not be masked by major_issues" in md_m
    # Deduplicated with highest severity ("fatal") and non-empty fix preserved!
    assert md_m.count("Symbol gamma undefined before Eq. 2") == 1
    assert "[fatal] Method §3.2: Symbol gamma undefined before Eq. 2 -> Define gamma immediately after Eq. 1" in md_m
    assert "Low-priority finding ignored when primary present" not in md_m

    for other_sec in ("abstract", "intro", "experiments", "conclusion"):
        pkt_o = psp.build_section_packet(pdir, other_sec, review_summary=rev_c, project_root=proj)
        assert pkt_o["ok"] and "[missing_inference]" not in pkt_o["packet_md"], other_sec

    # 3. Unconfirmed Stage A/B finding (NOT in Stage C major_issues/blockers/findings) NEVER enters packets!
    rev_unconfirmed = tmp_path / "panel_unconfirmed.json"
    rev_unconfirmed.write_text(
        json.dumps({
            "major_issues": [],
            "blockers": [],
            "blind_reconstruction": {
                "stage_a": "Suspected unconfirmed gap in Method §3.2",
                "stage_b": "Unadjudicated Stage B note on Method §3.2: [missing_inference] unconfirmed",
                "focus_addon": "Method §3.2 unconfirmed finding",
            },
        }),
        encoding="utf-8",
    )
    pkt_unconf = psp.build_section_packet(pdir, "method", review_summary=rev_unconfirmed, project_root=proj)
    assert pkt_unconf["ok"]
    assert "Unadjudicated Stage B note" not in pkt_unconf["packet_md"]
    assert "[missing_inference]" not in pkt_unconf["packet_md"]
    assert pkt_unconf["review_hit_count"] == 0

    # 4. Fallback to findings ONLY when both major_issues and blockers are empty
    rev_find = tmp_path / "panel_findings_only.json"
    rev_find.write_text(
        json.dumps({"major_issues": [], "blockers": [], "findings": [{"severity": "minor", "location": "Method §3.2", "issue": "Fallback finding active"}]}),
        encoding="utf-8",
    )
    pkt_f = psp.build_section_packet(pdir, "method", review_summary=rev_find, project_root=proj)
    assert "Fallback finding active" in pkt_f["packet_md"]


def test_resnet_anchor_method_only_line_budgets_and_zero_panel_triage_diff() -> None:
    # 1. ResNet Observation -> Inference -> Parameterization anchor appears ONLY in section_brief("method")
    method_card = sb.build_brief("method")["cards"][0]
    method_text = "\n".join(method_card["moves"])
    assert "ResNet example:" in method_text
    assert "H(x) = x + F(x)" in method_text
    assert "Whether learning this correction is easier remains an empirical question." in method_text
    assert "Do not imply that an observation uniquely determines a design" in method_text

    for other in ("abstract", "intro", "experiments", "conclusion", "figure1"):
        c = sb.build_brief(other)["cards"][0]
        blob = "\n".join([c["ceilings"], *c["moves"], c["bad_antipattern"]])
        assert "H(x) = x + F(x)" not in blob, other
        assert "ResNet example:" not in blob, other

    # 2. All modified Python modules strictly <= 1,000 lines
    for rel in (
        "skills/paper-write/scripts/paper_subagent_pack.py",
        "skills/paper-write/scripts/review_rubric_lib.py",
        "skills/paper-write/scripts/section_brief.py",
    ):
        n_lines = len((ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert n_lines <= 1000, f"{rel} has {n_lines}L > 1000L"

    # 3. 0 diff on review_panel.py and review_triage_lib.py vs main
    if (ROOT / ".git").exists():
        proc = subprocess.run(
            [
                "git", "-C", str(ROOT), "diff", "main", "--",
                "skills/paper-write/scripts/review_panel.py",
                "skills/paper-write/scripts/review_triage_lib.py",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode == 0:
            assert proc.stdout.strip() == "", f"review_panel/triage_lib must stay 0-diff vs main:\n{proc.stdout}"
