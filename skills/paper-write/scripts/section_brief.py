"""Pre-write one-shot Section Craft Cards (`rds brief <section>`) grounded in verified pre-2023 classics (0 LLM tokens).

Injects 1 short pre-AI positive exemplar, 1 concrete LLM anti-pattern, 3 structural drafting moves,
and hard numeric ceilings BEFORE drafting each section so generation shifts upstream rather than
relying purely on post-hoc linter patches.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_VENUE_CUES: dict[str, str] = {
    "icml": "ICML/NeurIPS/ICLR: establish the unresolved learning discrepancy, cleanest competing baseline, and generalization boundary.",
    "neurips": "ICML/NeurIPS/ICLR: establish the unresolved learning discrepancy, cleanest competing baseline, and generalization boundary.",
    "iclr": "ICML/NeurIPS/ICLR: establish the unresolved learning discrepancy, cleanest competing baseline, and generalization boundary.",
    "acl": "ACL/EMNLP/TACL: foreground the linguistic/computational question, data provenance, error analysis, and a clean dedicated Limitations section.",
    "cvpr": "CVPR/ICCV/ECCV: pair observable visual failure modes with matched-budget controls and explicit qualitative failure cases.",
    "mlsys": "MLSys/Systems: quantify the real hardware bottleneck, matched wall-clock/memory baselines, and regimes where speedup vanishes.",
    "nature": "Nature/Science: lead with broad scientific consequence independent of model naming, converging independent tests, and explicit scope.",
}

SECTION_CARDS: dict[str, dict[str, Any]] = {
    "abstract": {
        "title": "Abstract One-Shot Card (4-Beat Contract)",
        "moves": [
            "1. Beat 1 — Problem (~15%, 1 sent): state what the problem/task is and why it matters directly (zero 'In recent years'; never open Sentence 1 with your model's parameter count, latency, or score).",
            "2. Beat 2 — Causal Motivation (~25-30%, 1-2 sents): explain WHY existing approaches fail or hit a structural trade-off at the mechanism level—not just a symptom label.",
            "3. Beat 3 — What You Do (~30-35%, 2 sents): state the unified top-level mechanism and the core property it changes in plain English; keep hyperparameters, kernel flags, and ablation-control names out of the Abstract.",
            "4. Beat 4 — Compact Results (<=25-30%, 1-2 sents): report only the headline takeaway with 0-3 decisive numbers and stop cleanly without ', demonstrating/highlighting...' commentary tails.",
            "5. Layering: keep problem, causal motivation, mechanism, and 0-3 headline results in the Abstract; move secondary ablations, paired-interval/seed disclaimers, cross-task sub-splits, version pins, and GPU/kernel specs to Experiments, Setup, Tables, and Limitations.",
        ],
        "ceilings": "120-210 words | 4 beats (Problem -> Causal Motivation -> Method -> Compact Results <=30% words) | 0-3 decisive result numbers | 0 ablation/paired-interval/GPU-spec clutter | 0 blog prompts or participial tails.",
        "good_exemplar": (
            "[He et al., CVPR 2016 (ResNet)] Deeper neural networks are more difficult to train. "
            "We present a residual learning framework to ease the training of networks that are substantially deeper than those used previously. "
            "We explicitly reformulate the layers as learning residual functions with reference to the layer inputs, instead of learning unreferenced functions. "
            "On the ImageNet dataset we evaluate residual nets with a depth of up to 152 layers---8x deeper than VGG nets but still having lower complexity. "
            "An ensemble of these residual nets achieves 3.57% error on the ImageNet test set."
        ),
        "bad_antipattern": (
            "[LLM Inverted / Mini-Rebuttal Abstract] We show a 2.01M model segments 8.2MP images in 234 ms on L4 under CUDA Graph. "
            "A 297-offset shell-shuffled control shows disrupting continuity retains most gains and remains unresolved on held-out DRIVE with wide paired intervals, "
            "while under the same scaffold matched-recipe Method A leads Task 1 and Method B leads Task 2, achieving 31.8 dB, 32.1 dB, 0.942 SSIM, and 2.08x speedup."
        ),
    },
    "intro": {
        "title": "Introduction One-Shot Card",
        "moves": [
            "1. Open with a concrete phenomenon or sharp contradiction between two expectations—never generic field history.",
            "2. Show the smallest controlled contrast establishing why existing approaches fail before naming your method.",
            "3. Summarize the method in plain operational terms (<= 2 new acronyms total), explicitly cite Figure~\\ref{fig:1} in prose, and replace rigid 'First/Second/Third' contribution templates with 2-3 specific findings or design consequences.",
            "4. Layering: keep the unresolved discrepancy and smallest motivating contrast in the Introduction; move full leaderboards and implementation inventories to Experiments/Setup.",
            "5. Contributions vs findings: read the exact lead-in before the list. Use contribution headlines only for contributions; findings/observations/takeaways may legitimately headline a ranking reversal, failure mode, or operating boundary.",
        ],
        "ceilings": "<= 2 newly coined acronyms | 0 'In recent years' clichés | 0 full test leaderboards | 0 staged blog questions | 0 meta-audit jargon ('falsifiable boundary', 'discriminating control') in prose.",
        "good_exemplar": (
            "[Dao et al., NeurIPS 2022 (FlashAttention)] Transformers are slow and memory-hungry on long sequences, since the time and memory complexity "
            "of self-attention are quadratic in sequence length. Approximate attention methods have attempted to address this problem by trading off model quality "
            "to reduce the compute complexity, but often do not achieve wall-clock speedup. We argue that a missing principle is making attention algorithms IO-aware."
        ),
        "bad_antipattern": (
            "[LLM Template Intro] In recent years, foundation models have played an increasingly vital role across a wide range of tasks. "
            "Let's pause and ask ourselves why they fail. First, we propose ACR. Second, we introduce DMA. Third, extensive experiments confirm our superiority."
        ),
    },
    "method": {
        "title": "Method One-Shot Card",
        "moves": [
            "1. Walk the input-to-output data flow in plain natural language first; use concrete tensor/operator subjects ('Three Gauss-Newton steps project z onto U_r', not 'Our framework facilitates...').",
            "2. Put only 1-3 defining equations in standalone display blocks without coined equation titles, unpacking symbols immediately underneath.",
            "3. State explicit assumptions, preconditions, and the regime where the mechanism is expected to fail; keep final benchmark scorecards out of Method.",
            "4. Layering: keep definitions, assumptions, and data flow in Method; move software pins, GPU SKUs, tensor-shape stacks, and reproducibility details to Setup/Implementation Details/Appendix, and avoid stacking Appendix~\\ref escape pointers or inline math soup (>55 spans/1k outside theory subsections).",
            (
                "5. Selective Observation -> Inference -> Parameterization: Find the weakest consequential design move. "
                "Where its rationale is missing, connect the observation to the inference and then to the parameterization. "
                "Apply this selectively, without repeating a motivation template for every component. "
                "ResNet example: "
                "Observation. In the reported plain-network comparison, the deeper network had higher training error. "
                "Inference. If the added layers can realize identity, the deeper model can represent the shallower solution. "
                "Representability alone does not ensure that optimization will recover it. "
                "Parameterization. For matching dimensions, fixing an identity shortcut and learning an additive correction "
                "gives H(x) = x + F(x). Setting F(x) = 0 recovers the identity mapping at the addition. Whether learning "
                "this correction is easier remains an empirical question. "
                "Use the actual argument and evidence of the manuscript. Do not imply that an observation uniquely determines "
                "a design when alternatives remain possible."
            ),
        ],
        "ceilings": ">= 80% of sentences free of inline math (<= 55 inline $ spans/1k outside theory) | 1-3 standalone display equations | < 5 Appendix~\\ref pointers | 0 raw code tokens.",
        "good_exemplar": (
            "[He et al., CVPR 2022 (MAE)] Our MAE approach is simple: we mask random patches of the input image and reconstruct the missing pixels. "
            "First, we develop an asymmetric encoder-decoder architecture, with an encoder that operates only on the visible subset of patches (without mask tokens), "
            "along with a lightweight decoder that reconstructs the original image from the latent representation and mask tokens."
        ),
        "bad_antipattern": (
            "[LLM Math Soup + Code Tokens] Given z_0 \\in \\mathbb{R}^{d} with \\|z_0^\\perp\\|_2 \\le \\epsilon, our block computes g(c_k,e_k) via `sub_fd_gn_step` "
            "with `lr=1e-2`, achieving 85.3% SR@10 and significantly outperforming prior baselines."
        ),
    },
    "experiments": {
        "title": "Experiments One-Shot Card",
        "moves": [
            "1. Organize each subsection around one discriminating question (Question -> Matched Control -> Finding -> Mechanism Interpretation -> Exception/Failure).",
            "2. Let tables carry COMPLETE verified grids (all tasks including negative/failure regimes, 3-seed mean, CI/std, sample size n, per-checkpoint heterogeneity, arrows); prose states ONLY the decisive contrast and explicitly cites Table~\\ref{tab:main} so brevity NEVER drops verifiable numbers.",
            "3. Report negative regimes, baseline wins, and cross-zero CIs plainly without evasive spin ('slightly lower yet competitive'); pair 'significantly' strictly with p < 0.05 / non-overlapping 95% CI.",
            "4. Layering: keep Audit-Layer trails (complete grids, paired bootstrap 95% CIs, win/loss tallies, worst-case seeds, matched-recipe caveats) in Tables & Appendix first; write Prose-Layer analysis conclusion-first (<= 45 result numbers/1k words, < 6 numbers/sentence, no audit-speak or em-dash caveat dumps).",
        ],
        "ceilings": "<= 45 result numbers/1k words | < 6 numbers/sentence | Never recite >= 4 cells from the same table row | 0 audit-speak dumps or unsupported 'significantly' | separate Main Results from Ablations.",
        "good_exemplar": (
            "[Khandelwal et al., ACL 2018] On Penn Treebank and WikiText-2, the model uses about 200 tokens of context on average, "
            "but sharply distinguishes nearby context (recent 50 tokens) from distant history. Shuffling word order within the most recent sentence raises perplexity sharply, "
            "whereas shuffling beyond 50 tokens has little effect, indicating that distant history acts mainly as a coarse topic field."
        ),
        "bad_antipattern": (
            "[LLM Table Readback + Spin] As shown in Table 1, our model gets 31.84, 32.15, 30.92, 34.01, and 33.74 across the five datasets, "
            "significantly outperforming every baseline. On Dataset D, accuracy is slightly lower yet competitive, demonstrating negligible degradation."
        ),
    },
    "conclusion": {
        "title": "Conclusion & Limitations One-Shot Card",
        "moves": [
            "1. State in 2-3 sentences what the study resolved and the exact condition under which the mechanism holds.",
            "2. State the primary remaining boundary or failure regime concretely (in ACL ARR, put limitations in a clean dedicated \\section{Limitations} with 0 figures/tables).",
            "3. Never replay the Abstract's scorecard or introduce unverified new decimal numbers.",
        ],
        "ceilings": "0 Abstract number replays | 0 new decimal numbers absent from body | 0 generic future-work filler ('explore scaling to more modalities').",
        "good_exemplar": (
            "[Hahn, TACL 2020] Across both soft and hard attention, self-attention cannot model periodic finite-state languages or hierarchical structure "
            "unless layers or heads grow with input length. Given its practical success on natural language, these bounds suggest that natural language "
            "can be approximated well by models weaker than the formal grammars typically assumed in theoretical linguistics."
        ),
        "bad_antipattern": (
            "[LLM Abstract Replay] In summary, we proposed Method X, which achieves 31.84 dB, 32.15 dB, 30.92 dB, and 3.88x reach across five datasets, "
            "paving the way for future work on broader tasks and larger scales."
        ),
    },
    "figure1": {
        "title": "Figure 1 Aesthetic & Contract One-Shot Card",
        "moves": [
            "1. Lock `figure_manifest.json` FIRST: set `role` strictly to one of `motivation | mechanism | evidence | boundary | reference`, assign 1 dominant visual Hero (`>= 45-55%` area, e.g., left 55% 3D manifold / spatial scene + right 45% two stacked quantitative controls), and lock `hero_medium` (`3d_manifold | spatial_scene | real_rgb | comparative_field`).",
            "2. Encode contrast via physical geometry, directional LightSource 3D shading (`shade_surface_3d`), elevation drop-lines, and value-saturation hierarchy (muted cool gray baselines vs 1 focal hue)—delete floating prose callout boxes and BEST/=Oracle stickers.",
            "3. Draft caption <= 60 words and <= 3 non-panel parentheses: 1 bold takeaway + minimal panel reading guide, zero bar recitation or hardware shorthand.",
            "4. Eye-flow: declare `eye_flow` (`ltr | ttb | z_pattern | hero_left_stack_right`) and `reading_path` (`entry -> mechanism -> payoff`) in `figure_manifest.json` before drawing so panel labels, centers, and primary arrows match.",
        ],
        "ceilings": "Hero area >= 45% | locked `hero_medium` | caption <= 60w, <= 3 parens | 0 BEST/SOTA/=Oracle spam | font >= 7.0 pt | 3-tier stroke ladder.",
        "good_exemplar": (
            "[AlphaFold 2 (Nature 2021) / NeRF (ECCV 2020)] Real 3D physical object occupies >= 50% of the canvas with continuous color/shading carrying "
            "the core scientific variable directly; minimal 2-4 word direct labels replace callout boxes; supporting quantitative proof sits cleanly beside it."
        ),
        "bad_antipattern": (
            "[LLM Flat Dashboard + Sticker Spam] Three equal 33% subplots with tab10 saturated bars, 6 green 'BEST'/'=Oracle' badges, "
            "two red floating callout boxes explaining the plot in prose, and a 120-word caption reciting every bar value and GPU model."
        ),
    },
}


def build_brief(section: str, *, venue: str = "icml") -> dict[str, Any]:
    sec = (section or "all").strip().lower()
    alias = {"introduction": "intro", "results": "experiments", "exp": "experiments", "fig1": "figure1", "figure": "figure1", "limitations": "conclusion"}
    sec = alias.get(sec, sec)
    v_key = (venue or "icml").strip().lower()
    v_cue = next((msg for k, msg in _VENUE_CUES.items() if k in v_key), _VENUE_CUES["icml"])
    if sec == "all":
        cards = [dict(SECTION_CARDS[k], section=k) for k in ("abstract", "intro", "method", "experiments", "conclusion", "figure1")]
    elif sec in SECTION_CARDS:
        cards = [dict(SECTION_CARDS[sec], section=sec)]
    else:
        raise ValueError(f"Unknown section {section!r}; expected one of {', '.join(SECTION_CARDS)} or 'all'")
    return {"venue": venue, "venue_cue": v_cue, "cards": cards}


def format_brief_markdown(payload: dict[str, Any]) -> str:
    lines = [f"# One-Shot Drafting Brief ({payload['venue'].upper()})", f"> {payload['venue_cue']}", ""]
    for c in payload["cards"]:
        lines.append(f"## {c['title']}")
        lines.append(f"- **Hard ceilings**: {c['ceilings']}")
        for m in c["moves"]:
            lines.append(f"- {m}")
        lines.append(f"- **Pre-AI anchor (emulate)**: {c['good_exemplar']}")
        lines.append(f"- **LLM anti-pattern (avoid)**: {c['bad_antipattern']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Emit pre-write One-Shot Section Cards, subagent section work-packets, or cross-window handoff cards.")
    ap.add_argument("section", nargs="?", default="all", help="Section: abstract|intro|method|experiments|analysis|conclusion|figure1|all|<slug>")
    ap.add_argument("--venue", default="icml", help="Target venue tradition (icml|neurips|iclr|acl|cvpr|mlsys|nature)")
    ap.add_argument("--paper", type=Path, default=None, help="Manuscript directory to pack a self-contained subagent section work-packet")
    ap.add_argument("--all-dirty", action="store_true", help="With --paper, pack one work-packet per dirty section into --out dir (default <paper>/.rds/packets)")
    ap.add_argument("--handoff", type=Path, default=None, help="Emit a <=40-line cross-window Manuscript Handoff Card for <paper_dir>")
    ap.add_argument("--ratchet", type=Path, default=None, help="Optional prose_ratchet baseline JSON path to embed in packet/handoff")
    ap.add_argument("--review-summary", type=Path, default=None, help="Optional panel_summary.json path to scope review blockers into packet/handoff")
    ap.add_argument("--out", type=Path, default=None, help="Output file path (or directory for --all-dirty)")
    ap.add_argument("--max-chars", type=int, default=16000, help="Hard character cap for generated section work-packet (default 16000)")
    ap.add_argument("--json", action="store_true", help="Emit JSON payload")
    args = ap.parse_args(argv)
    if args.handoff is not None:
        import paper_subagent_pack as psp
        res = psp.build_handoff_card(args.handoff, ratchet_path=args.ratchet, review_summary=args.review_summary, out_path=args.out)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else res["card_md"], end="" if not args.json else "\n")
        return 0 if res.get("ok") else 1
    if args.paper is not None:
        import paper_subagent_pack as psp
        if args.all_dirty:
            info = psp.list_dirty_sections(args.paper)
            out_dir = args.out or (args.paper.resolve() / ".rds" / "packets")
            packed = []
            for ds in info["dirty_sections"]:
                r = psp.build_section_packet(
                    args.paper, ds["key"], venue=args.venue, ratchet_path=args.ratchet,
                    review_summary=args.review_summary, out_path=out_dir / f"{ds['key']}.md", max_chars=args.max_chars,
                )
                packed.append({k: v for k, v in r.items() if k != "packet_md"})
            summary = {"ok": True, "paper_dir": str(args.paper.resolve()), "parallel_batch": info["parallel_batch"], "serial_queue": info["serial_queue"], "packets": packed}
            if args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                print(f"PACKED {len(packed)} dirty section(s) -> {out_dir} | parallel=[{','.join(info['parallel_batch']) or '-'}] serial=[{','.join(info['serial_queue']) or '-'}]")
                for p in packed:
                    print(f"  - {p['section']} ({p['file']}:L{p['line_range'][0]}-{p['line_range'][1]}, {p['packet_chars']} chars, diags={p['diagnostic_count']}) -> {p['out_path']}")
            return 0
        res = psp.build_section_packet(
            args.paper, args.section, venue=args.venue, ratchet_path=args.ratchet,
            review_summary=args.review_summary, out_path=args.out, max_chars=args.max_chars,
        )
        if not res.get("ok"):
            print(f"section_brief: {res.get('error')}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({k: v for k, v in res.items() if (args.out is None or k != "packet_md")}, ensure_ascii=False, indent=2))
        elif args.out is not None:
            print(f"PACKET_WRITTEN section={res['section']} file={res['file']}:L{res['line_range'][0]}-{res['line_range'][1]} parallel_safe={res['parallel_safe']} chars={res['packet_chars']} diags={res['diagnostic_count']} -> {res['out_path']}")
        else:
            print(res["packet_md"], end="")
        return 0
    try:
        payload = build_brief(args.section, venue=args.venue)
    except ValueError as exc:
        print(f"section_brief: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_brief_markdown(payload), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
