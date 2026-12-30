"""Pre-write one-shot Section Craft Cards (`rds brief <section>`) with L5->L1 moves & verified classics (0 LLM tokens)."""

from __future__ import annotations

import argparse, json, sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_REPO_SCRIPTS = str(Path(__file__).resolve().parents[3] / "scripts")
if _REPO_SCRIPTS not in sys.path: sys.path.insert(0, _REPO_SCRIPTS)
import rds_paper_front_read, rds_paper_theory_ml  # noqa: E402

_EXPERIENCE_CONTRACT = (
    "L5->L1 Generative Rhythm & Experience: L5 4-Beat Funnel -> L4 Insight Loop -> "
    "L3 Entity Bridge + Concrete Closure -> L2 Crisp <=16w Anchor + Burstiness -> "
    "L1 Concrete Subject + Active Verb (structural clarity, never blind AI-score chasing)."
)

_VENUE_CUES: dict[str, str] = {
    "icml": "ICML/NeurIPS/ICLR: establish the unresolved learning discrepancy, cleanest competing baseline, and generalization boundary.",
    "neurips": "ICML/NeurIPS/ICLR: establish the unresolved learning discrepancy, cleanest competing baseline, and generalization boundary.",
    "iclr": "ICML/NeurIPS/ICLR: establish the unresolved learning discrepancy, cleanest competing baseline, and generalization boundary.",
    "jmlr": "JMLR: establish the foundational learning mechanism, comprehensive theoretical/empirical guarantees, and clean long-form reproducibility.",
    "colt": "COLT/STOC/FOCS: open with crisp problem contrast, a 1-glance phase/results summary (`1.1`) and 1-paragraph proof-idea reveal (`1.2`), sharp theorem headlines, and minimal counterexamples.",
    "stoc": "COLT/STOC/FOCS: open with crisp problem contrast, a 1-glance phase/results summary (`1.1`) and 1-paragraph proof-idea reveal (`1.2`), sharp theorem headlines, and minimal counterexamples.",
    "focs": "COLT/STOC/FOCS: open with crisp problem contrast, a 1-glance phase/results summary (`1.1`) and 1-paragraph proof-idea reveal (`1.2`), sharp theorem headlines, and minimal counterexamples.",
    "theory": "Math/Theory: state the exact obstruction, sharp theorem/quantifier boundaries, minimal counterexample, and conditional_on dependencies.",
    "acl": "ACL/EMNLP/TACL: foreground the linguistic/computational question, data provenance, error analysis, and a clean dedicated Limitations section.",
    "cvpr": "CVPR/ICCV/ECCV: pair observable visual failure modes with matched-budget controls and explicit qualitative failure cases.",
    "mlsys": "MLSys/Systems: quantify the real hardware bottleneck, matched wall-clock/memory baselines, and regimes where speedup vanishes.",
    "systems": "Systems/Infra: quantify the hardware/OS bottleneck, correctness oracle, tail latency/memory trade-offs, and failure/threat model.",
    "math": "Math/Theory: state the exact obstruction, sharp theorem/quantifier boundaries, minimal counterexample, and conditional_on dependencies.",
    "nature": "Nature/Science: lead with broad scientific consequence independent of model naming, converging independent tests, and explicit scope.",
}

SECTION_CARDS: dict[str, dict[str, Any]] = {
    "abstract": {
        "title": "Abstract One-Shot Card (4-Beat Contract · 130-190w / 4-6 Sentences / <=1,920 arXiv Chars)",
        "moves": [
            "1. Beat 1 — Importance (~15%, 1 sent): state what the domain/problem is and why it matters directly for a zero-background reader (zero 'In recent years'; never open Sentence 1 with parameter count, latency, or score).",
            "2. Beat 2 — Prior Landscape & Causal Motivation (~25-30%, 1-2 sents): state what prior work does and WHY it hits a concrete wall or structural trade-off at the mechanism level.",
            "3. Beat 3 — What We Solve (~30-35%, 2 sents): state the unified top-level mechanism and core property changed in plain English (L1 Concrete Subject + Active Verb); keep hyperparameters, kernel flags, and ablation-control names out of the Abstract.",
            "4. Beat 4 — Compact Results (<=25-30%, 1-2 sents): report only the headline takeaway with 0-3 decisive numbers, anchored by a crisp <=16w sentence (L2), stopping cleanly without ', demonstrating/highlighting...' commentary tails (L3).",
            "5. Layering: keep a single-paragraph 130-190w Abstract (<=200w ceiling, 4-6 sentences, max sentence <=42w, <=1,920 arXiv chars) along the L5 4 outsider beats with 0-3 headline results; never splice `(including ...)` / `---...---` side-extension lists into 50w+ sentences, and relocate sub-extensions, ablations, paired-interval/seed disclaimers, and GPU specs to §1, Setup, Tables, and Limitations.",
        ],
        "good_exemplar": "[He et al., CVPR 2016 (ResNet) — Real Failure-Turn + Mechanism] Deeper neural networks are more difficult to train: degradation is not caused by overfitting, as adding more layers leads to higher training error. We explicitly reformulate the layers as learning residual functions with reference to the layer inputs, instead of learning unreferenced functions. On ImageNet we evaluate residual nets up to 152 layers---8x deeper than VGG yet lower complexity---reaching 3.57% test error.",
        "bad_antipattern": "[LLM Inverted / Mini-Rebuttal Abstract] We present a 3.4M-parameter network running in 18 ms on a single GPU under graph capture. A shuffled-control ablation shows disrupting ordering retains most gains while remaining unresolved on a held-out split with wide paired intervals, whereas under a matched recipe Method A leads Task 1 and Method B leads Task 2, achieving 84.2% F1, 86.1% accuracy, and 1.9x throughput.",
    },
    "intro": {
        "title": "Introduction One-Shot Card (4-Beat Outsider Funnel)",
        "moves": [
            "1. L5 Standard 4-Beat Outsider Funnel & ABT Foil (GOOD — never punish as 'AI template'): walk a zero-background reader cleanly through 1. Importance (why domain/task matters) -> 2. Prior Landscape (what existing work does) -> 3. Concrete Pain Point (pick 1 sharp Opening Foil: Paradox, Wrong-Yardstick, Misattribution, or Folklore-Collapse — never flat And-And-And reporting) -> 4. What We Solve (core mechanism & 3-5 main claims in <=2 plain sentences, zero shopping lists). Cut empty throat-clearing ('In recent years...') and premature insider/zip-archive/lab-report dumps—never the 4-beat funnel itself.",
            "2. L3 Entity Bridge + Literal Stranger Subject Test & L2 Rhythm: ground every symbol/step before use (0-forward-edge DAG), NEVER drop load-bearing grammatical owners to save 4 words (write 'ERFs of matched models trained on Dataset-X', not 'Whole-network ERFs on Dataset-X') or leak orphan internal contrast modifiers ('Whole-network', 'single-route') onto Page 1 before introducing their contrast foil, include a crisp <=16w anchor sentence, and close each paragraph on a concrete claim.",
            "3. Summarize the method in plain operational terms (<= 2 new acronyms total), explicitly cite Figure~\\ref{fig:1} in prose, and replace rigid 'First/Second/Third' contribution templates with 2-3 specific findings or design consequences.",
            "4. Layering: keep the 4-beat outsider funnel and smallest motivating contrast in the Introduction; move full leaderboards, complexity derivations, norm bounds, prior-variant parentheticals, and implementation inventories to Method/Experiments/Setup.",
            "5. Contributions vs findings: read the exact lead-in before the list. Use contribution headlines only for contributions; findings/observations/takeaways may legitimately headline a ranking reversal, failure mode, or operating boundary.",
            "6. Zero-paperwork logic & Page-1 firewall: AI proposes a 1-sentence native-language summary + 'excluded details' list per Intro paragraph for a <=30s human sign-off BEFORE EN LaTeX (humans never fill blueprint/JSON forms); never cram 4+ reviewer defenses or undefined symbols into one Intro paragraph. Over page limits: Relocate -> Cut duplicates -> Merge setup -> Word-squeeze LAST.",
        ],
        "good_exemplar": "[Dao et al., NeurIPS 2022 (FlashAttention) — 4-Beat Outsider Funnel + Handoff] Transformers are slow and memory-hungry on long sequences because self-attention is quadratic in sequence length. Approximate attention methods trade off model quality to reduce FLOPs, yet often fail to achieve wall-clock speedup because they ignore memory reads/writes across GPU HBM and SRAM. We show that making exact attention IO-aware removes that bottleneck while staying exact, speeding up BERT and GPT-2 on long contexts within matched hardware.",
        "bad_antipattern": "[LLM Zip-Archive Intro] Breaking this coupling requires two steps. First, we run synchronous local updates. Second, we pool before the final step in O(m log m) via 2D-FFT without retraining for global support. This raises a second challenge: unconstrained weights amplify across damping and readout while hard RMS flattens contrast. Method-X resolves both via l_1 < 1 clipping and SoftNorm (a variant of Prior et al., 2016).",
    },
    "method": {
        "title": "Method One-Shot Card",
        "moves": [
            "1. L1 Concrete Subject + Single Running Example + C-C-C Closure: introduce ONE hand-calculable running example early and reuse it across problem -> operator -> analysis; walk input-to-output data flow in plain natural language first ('Three projection steps map z onto U_r', not 'Our framework facilitates/leverages...'), placing familiar links in Topic Position and key takeaways in sentence-final Stress Position.",
            "2. Put only 1-3 defining equations in standalone display blocks without coined equation titles, unpacking symbols immediately underneath; adopt canonical cross-discipline textbook terms (ML, dynamical systems, control, signal theory) instead of coining metaphorical compound nouns or \\mathcal{U}_0-style letter classes.",
            "3. State explicit assumptions, preconditions, and the regime where the mechanism is expected to fail; keep final benchmark scorecards out of Method.",
            "4. Layering: keep definitions, assumptions, and data flow in Method; move software pins, GPU SKUs, tensor-shape stacks, and reproducibility details to Setup/Implementation Details/Appendix, and avoid inline-math clutter.",
            "5. Selective Observation -> Inference -> Parameterization: Find the weakest consequential design move. Where its rationale is missing, connect the observation to the inference and then to the parameterization. Apply this selectively, without repeating a motivation template for every component. ResNet example: Observation. In the reported plain-network comparison, the deeper network had higher training error. Inference. If the added layers can realize identity, the deeper model can represent the shallower solution. Representability alone does not ensure that optimization will recover it. Parameterization. For matching dimensions, fixing an identity shortcut and learning an additive correction gives H(x) = x + F(x). Setting F(x) = 0 recovers the identity mapping at the addition. Whether learning this correction is easier remains an empirical question. Use the actual argument and evidence of the manuscript. Do not imply that an observation uniquely determines a design when alternatives remain possible.",
        ],
        "good_exemplar": "[He et al., CVPR 2022 (MAE)] Our MAE approach is simple: we mask random patches of the input image and reconstruct the missing pixels. First, we develop an asymmetric encoder-decoder architecture, with an encoder that operates only on the visible subset of patches (without mask tokens), along with a lightweight decoder that reconstructs the original image from the latent representation and mask tokens.",
        "bad_antipattern": "[LLM Math Soup + Code Tokens] Given x_t \\in \\mathbb{R}^{d} with \\|x_t - \\hat{x}_t\\|_2 \\le \\epsilon, our block computes f(x_t, h_t) via `update_state_step` with `lr=1e-2`, achieving 84.3% accuracy and significantly outperforming prior baselines.",
    },
    "experiments": {
        "title": "Experiments One-Shot Card (ViT^3 Insight-First Inquiry Loop)",
        "moves": [
            "1. L4 Paper vs. Lab Report (ViT^3 Insight-First Inquiry Loop): structure each subsection as Headline Principle -> Hypothesis/Mechanism -> 1-2 Decisive Anchors -> Counterfactual/Control -> Separate Remark (~1-3 prose numbers/100w, as in ViT^3's 1.3/100w vs 24-num/100w lab-report dumps).",
            "2. 3-Min Skim Headings & Topic -> Stress Closure: name subsections by finding or question (never vague 'More Analysis'), open with a crisp <=16w takeaway sentence, vary sentence length across controls, and end paragraphs on an entity-grounded finding or failure boundary in Stress Position—never hollow ', highlighting its effectiveness/potential' or 'paves the way' tails.",
            "3. Let tables carry COMPLETE verified grids (all tasks including negative/failure regimes, 3-seed mean, CI/std, sample size n, per-checkpoint heterogeneity, arrows); prose states ONLY the decisive contrast and explicitly cites Table~\\ref{tab:main}; report negative regimes plainly without spin and pair 'significantly' strictly with p < 0.05 / non-overlapping 95% CI.",
            "4. Layering: keep Audit-Layer trails (complete grids, paired bootstrap 95% CIs, win/loss tallies, worst-case seeds, matched-recipe caveats) in Tables & Appendix first; write Prose-Layer analysis conclusion-first without audit-speak or em-dash caveat dumps.",
        ],
        "good_exemplar": "[Khandelwal et al., ACL 2018 / ViT^3 Inquiry Loop] On Penn Treebank and WikiText-2, the model uses about 200 tokens of context on average, but sharply distinguishes nearby context (recent 50 tokens) from distant history. Shuffling word order within the most recent sentence raises perplexity sharply, whereas shuffling beyond 50 tokens has little effect, indicating that distant history acts mainly as a coarse topic field.",
        "bad_antipattern": "[LLM Lab-Report Table Readback + Spin] As shown in Table 1, our model gets 78.4, 81.2, 76.9, 83.1, and 82.7 across the five datasets, significantly outperforming every baseline. On Dataset D, accuracy is slightly lower yet competitive, demonstrating negligible degradation.",
    },
    "conclusion": {
        "title": "Conclusion & Limitations One-Shot Card",
        "moves": [
            "1. L3 Concrete Closure & L2 Anchor: state in 2-3 plain sentences (with at least one crisp <=16w anchor) what the study resolved and the exact condition under which the mechanism holds—zero 'paving the way for future work' hollow endings.",
            "2. State the primary remaining boundary or failure regime concretely (in ACL ARR, put limitations in a clean dedicated \\section{Limitations} with 0 figures/tables).",
            "3. Never replay the Abstract's scorecard or introduce unverified new decimal numbers.",
        ],
        "good_exemplar": "[Hahn, TACL 2020] Across both soft and hard attention, self-attention cannot model periodic finite-state languages or hierarchical structure unless layers or heads grow with input length. Given its practical success on natural language, these bounds suggest that natural language can be approximated well by models weaker than the formal grammars typically assumed in theoretical linguistics.",
        "bad_antipattern": "[LLM Abstract Replay] In summary, we proposed Method X, which achieves 82.1% accuracy, 84.3% F1, and 1.4x throughput across five datasets, paving the way for future work on broader tasks and larger scales.",
    },
    "figure1": {
        "title": "Figure 1 Aesthetic & Contract One-Shot Card",
        "moves": [
            "1. Agree on a 5-line Conceptual Storyboard in chat FIRST (1-sentence takeaway, dominant geometric Hero >=45-55% area, eye-flow, <=6 text labels using the single canonical method name, explicit omissions).",
            "2. Encode contrast via physical geometry, directional LightSource 3D shading (`shade_surface_3d`), elevation drop-lines, and value-saturation hierarchy (muted cool gray baselines vs 1 focal hue)—delete floating prose callout boxes and BEST/=Oracle stickers.",
            "3. Draft caption <= 120 words main (<= 60w secondary) and <= 3 non-panel parentheses: 1 bold takeaway + minimal panel reading guide; keep grammatical owners explicit ('<property> of <models> trained on <Dataset>') and ban orphan insider contrast modifiers ('Whole-network').",
            "4. If two visual review rounds still fail, stop patching v14->v18 and reset composition or medium.",
        ],
        "good_exemplar": "[AlphaFold 2 (Nature 2021) / NeRF (ECCV 2020)] Real 3D physical object occupies >= 50% of the canvas with continuous color/shading carrying the core scientific variable directly; minimal 2-4 word direct labels replace callout boxes; supporting quantitative proof sits cleanly beside it.",
        "bad_antipattern": "[LLM Flat Dashboard + Sticker Spam] Three equal 33% subplots with tab10 saturated bars, 6 green 'BEST'/'=Oracle' badges, two red floating callout boxes explaining the plot in prose, and a 120-word caption reciting every bar value and GPU model.",
    },
    "theory": rds_paper_theory_ml.THEORY_SECTION_CARD,
}

_load_advisor_spine = rds_paper_front_read.load_advisor_spine
init_paper_basis = rds_paper_front_read.init_paper_basis


def _load_paper_basis(paper_dir: Path | None) -> dict[str, Any] | None:
    if paper_dir is None:
        return None
    pdir = paper_dir.expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    bp = next(
        (c for c in (pdir / ".rds" / "paper_basis.json", pdir.parent / ".rds" / "paper_basis.json") if c.is_file()),
        None,
    )
    if bp is not None and isinstance((raw := json.loads(bp.read_text(encoding="utf-8-sig"))), dict):
        return {"path": str(bp), "loaded": True, **raw}
    return {
        "path": str(pdir / ".rds" / "paper_basis.json"),
        "loaded": False,
        "has_blueprint": (pdir / "blueprint.md").is_file(),
        "has_results": (pdir / "RESULTS.json").is_file() or (pdir.parent / "RESULTS.json").is_file(),
    }


def _load_issue_ledger(paper_dir: Path | None) -> dict[str, Any] | None:
    return None if paper_dir is None else __import__("rds_issue_ledger").load_ledger_brief_payload(paper_dir)


def build_brief(
    section: str, *, venue: str = "icml", advisor_path: Path | None = None, paper_dir: Path | None = None, option_idx: int = 1
) -> dict[str, Any]:
    aliases = {"introduction": "intro", "results": "experiments", "exp": "experiments", "fig1": "figure1", "figure": "figure1", "limitations": "conclusion", "theorem": "theory", "proof": "theory", "analysis": "theory"}
    sec = aliases.get((section or "all").strip().lower(), (section or "all").strip().lower())
    v_key = (venue or "icml").strip().lower()
    v_cue = next((msg for k, msg in _VENUE_CUES.items() if k in v_key), _VENUE_CUES["icml"])
    if sec == "all":
        cards = [dict(SECTION_CARDS[k], section=k) for k in ("abstract", "intro", "method", "theory", "experiments", "conclusion", "figure1")]
    elif sec in SECTION_CARDS:
        cards = [dict(SECTION_CARDS[sec], section=sec)]
    else:
        raise ValueError(f"Unknown section {section!r}; expected one of {', '.join(SECTION_CARDS)} or 'all'")
    out: dict[str, Any] = {"venue": venue, "venue_cue": v_cue, "experience_contract": _EXPERIENCE_CONTRACT, "cards": cards}
    if spine := _load_advisor_spine(advisor_path, option_idx=option_idx):
        out["active_spine_contract"] = spine
    if basis := _load_paper_basis(paper_dir):
        out["paper_basis"] = basis
    if ledger := _load_issue_ledger(paper_dir):
        out["issue_ledger"] = ledger
    return out


def format_brief_markdown(payload: dict[str, Any]) -> str:
    lines = [
        f"# One-Shot Drafting Brief ({payload['venue'].upper()})",
        f"> {payload['venue_cue']}",
        f"> {payload.get('experience_contract') or _EXPERIENCE_CONTRACT}",
        "",
    ]
    if sp := payload.get("active_spine_contract"):
        opt_s = f" ({sp['option_label']})" if sp.get("option_label") else ""
        lines.extend(["## Active Spine Contract (Advisory)", f"- **Verdict**: {sp['verdict']}{opt_s}"])
        for k, lbl in (("proposed_title", "Title"), ("opening_hook_2sent", "Opening Hook"), ("one_line_spine", "Spine"), ("coffee_test", "Coffee Test")):
            if sp.get(k):
                lines.append(f"- **{lbl}**: {sp[k]}")
        if sp.get("preserved_failure_regimes"):
            lines.append(f"- **Preserve failure regimes**: {'; '.join(sp['preserved_failure_regimes'])}")
        if sp.get("safe_cuts"):
            lines.append(f"- **Safe story-stage cuts**: {'; '.join(sp['safe_cuts'])}")
        lines.append("")
    if pb := payload.get("paper_basis"):
        lines.append("## Paper Basis (2-Paper Venue Caliper & Constant Provenance)")
        if not pb.get("loaded"):
            lines.append(
                f"- Not initialized yet (`{pb['path']}`); run `rds brief --init-basis <paper_dir>` silently to record 2 anchor papers & provenance."
            )
        else:
            cal = pb.get("venue_caliper") if isinstance(pb.get("venue_caliper"), dict) else {}
            for a in (cal.get("anchors") or [])[:2]:
                if isinstance(a, dict) and a.get("title"):
                    lines.append(
                        f"- **Caliper** {a['title']} ({a.get('year', '?')}): intro={a.get('intro_share', '?')}, "
                        f"1st_contrib={a.get('first_contrib_page', '?')}, figs={a.get('fig_page_share', '?')}, setup={a.get('setup_style', '?')}"
                    )
            prov = [p for p in (pb.get("provenance") or []) if isinstance(p, dict)]
            if unres := [p for p in prov if str(p.get("status") or "").lower() != "verified"]:
                items_s = ", ".join(f"{p.get('name')}={p.get('value')}" for p in unres[:8])
                lines.append(f"- **UNRESOLVED provenance ({len(unres)} — verify or cut before writing)**: {items_s}")
            for p in prov[:12]:
                lines.append(
                    f"- [{p.get('status', '?')}] `{p.get('name')}={p.get('value')}` "
                    f"({p.get('rationale_kind', '?')}; source={p.get('source') or 'missing'})"
                )
        lines.append("")
    if (il := payload.get("issue_ledger")) and il.get("markdown"):
        lines.extend([str(il["markdown"]).rstrip(), ""])
    for c in payload["cards"]:
        lines.extend([
            f"## {c['title']}",
            *(f"- {m}" for m in c["moves"]),
            f"- **Pre-AI anchor (emulate)**: {c['good_exemplar']}",
            f"- **LLM anti-pattern (avoid)**: {c['bad_antipattern']}",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Emit pre-write One-Shot Section Craft Cards & paper basis (Venue Caliper + Provenance).")
    ap.add_argument("section", nargs="?", default="all")
    ap.add_argument("--venue", default="icml")
    ap.add_argument("--paper", type=Path, default=None, help="Paper directory to load `.rds/paper_basis.json`")
    ap.add_argument("--init-basis", type=Path, default=None, help="Scaffold `.rds/paper_basis.json` in target paper directory")
    ap.add_argument("--force", action="store_true", help="Overwrite existing `.rds/paper_basis.json` with --init-basis")
    ap.add_argument("--advisor", type=Path, default=None, help="Optional advisor_summary.json to pin Active Spine Contract")
    ap.add_argument("--option", type=int, default=1, help="1-based reframe option index from --advisor (default 1)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.init_basis is not None:
            res = init_paper_basis(args.init_basis, venue=args.venue, force=args.force)
            msg = f"PAPER BASIS [{'CREATED' if res['created'] else 'KEPT'}]: {res['path']}"
            print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else msg)
            return 0
        payload = build_brief(
            args.section, venue=args.venue, advisor_path=args.advisor, paper_dir=args.paper, option_idx=args.option
        )
    except (ValueError, OSError) as exc:
        print(f"section_brief: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else format_brief_markdown(payload), end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
