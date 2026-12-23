"""Pre-write one-shot Section Craft Cards (`rds brief <section>`) grounded in verified pre-2023 classics (0 LLM tokens).

Injects 1 short pre-AI positive exemplar, 1 concrete LLM anti-pattern, and structural drafting moves
BEFORE drafting or clean-room rewriting each section.
"""

from __future__ import annotations

import argparse, json, sys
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
        "good_exemplar": (
            "[He et al., CVPR 2016 (ResNet) — Real Failure-Turn + Mechanism] Deeper neural networks are more difficult to train: degradation is not caused by overfitting, as adding more layers leads to higher training error. "
            "We explicitly reformulate the layers as learning residual functions with reference to the layer inputs, instead of learning unreferenced functions. "
            "On ImageNet we evaluate residual nets up to 152 layers---8x deeper than VGG yet lower complexity---reaching 3.57% test error."
        ),
        "bad_antipattern": (
            "[LLM Inverted / Mini-Rebuttal Abstract] We present a 3.4M-parameter network running in 18 ms on a single GPU under graph capture. "
            "A shuffled-control ablation shows disrupting ordering retains most gains while remaining unresolved on a held-out split with wide paired intervals, "
            "whereas under a matched recipe Method A leads Task 1 and Method B leads Task 2, achieving 84.2% F1, 86.1% accuracy, and 1.9x throughput."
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
        "good_exemplar": (
            "[Dao et al., NeurIPS 2022 (FlashAttention) — 5-Link Contrast + Paragraph Handoff] Transformers are slow and memory-hungry on long sequences because self-attention is quadratic in sequence length. "
            "Approximate attention methods trade off model quality to reduce FLOPs, yet often fail to achieve wall-clock speedup because they ignore memory reads/writes across GPU HBM and SRAM. "
            "We show that making exact attention IO-aware removes that bottleneck while staying exact, speeding up BERT and GPT-2 on long contexts within matched hardware."
        ),
        "bad_antipattern": (
            "[LLM Template Intro] In recent years, foundation models have played an increasingly vital role across a wide range of tasks. "
            "Let's pause and ask ourselves why they fail. First, we propose ACR. Second, we introduce DMA. Third, extensive experiments confirm our superiority."
        ),
    },
    "method": {
        "title": "Method One-Shot Card",
        "moves": [
            "1. Walk the input-to-output data flow in plain natural language first; use concrete tensor/operator subjects ('Three projection steps map z onto U_r', not 'Our framework facilitates...').",
            "2. Put only 1-3 defining equations in standalone display blocks without coined equation titles, unpacking symbols immediately underneath.",
            "3. State explicit assumptions, preconditions, and the regime where the mechanism is expected to fail; keep final benchmark scorecards out of Method.",
            "4. Layering: keep definitions, assumptions, and data flow in Method; move software pins, GPU SKUs, tensor-shape stacks, and reproducibility details to Setup/Implementation Details/Appendix, and avoid inline-math clutter.",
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
        "good_exemplar": (
            "[He et al., CVPR 2022 (MAE)] Our MAE approach is simple: we mask random patches of the input image and reconstruct the missing pixels. "
            "First, we develop an asymmetric encoder-decoder architecture, with an encoder that operates only on the visible subset of patches (without mask tokens), "
            "along with a lightweight decoder that reconstructs the original image from the latent representation and mask tokens."
        ),
        "bad_antipattern": (
            "[LLM Math Soup + Code Tokens] Given x_t \\in \\mathbb{R}^{d} with \\|x_t - \\hat{x}_t\\|_2 \\le \\epsilon, our block computes f(x_t, h_t) via `update_state_step` "
            "with `lr=1e-2`, achieving 84.3% accuracy and significantly outperforming prior baselines."
        ),
    },
    "experiments": {
        "title": "Experiments One-Shot Card",
        "moves": [
            "1. Organize each subsection around one discriminating question (Question -> Matched Control -> Finding -> Mechanism Interpretation -> Exception/Failure).",
            "2. Let tables carry COMPLETE verified grids (all tasks including negative/failure regimes, 3-seed mean, CI/std, sample size n, per-checkpoint heterogeneity, arrows); prose states ONLY the decisive contrast and explicitly cites Table~\\ref{tab:main} so brevity NEVER drops verifiable numbers.",
            "3. Report negative regimes, baseline wins, and cross-zero CIs plainly without evasive spin ('slightly lower yet competitive'); pair 'significantly' strictly with p < 0.05 / non-overlapping 95% CI.",
            "4. Layering: keep Audit-Layer trails (complete grids, paired bootstrap 95% CIs, win/loss tallies, worst-case seeds, matched-recipe caveats) in Tables & Appendix first; write Prose-Layer analysis conclusion-first without audit-speak or em-dash caveat dumps.",
        ],
        "good_exemplar": (
            "[Khandelwal et al., ACL 2018] On Penn Treebank and WikiText-2, the model uses about 200 tokens of context on average, "
            "but sharply distinguishes nearby context (recent 50 tokens) from distant history. Shuffling word order within the most recent sentence raises perplexity sharply, "
            "whereas shuffling beyond 50 tokens has little effect, indicating that distant history acts mainly as a coarse topic field."
        ),
        "bad_antipattern": (
            "[LLM Table Readback + Spin] As shown in Table 1, our model gets 78.4, 81.2, 76.9, 83.1, and 82.7 across the five datasets, "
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
        "good_exemplar": (
            "[Hahn, TACL 2020] Across both soft and hard attention, self-attention cannot model periodic finite-state languages or hierarchical structure "
            "unless layers or heads grow with input length. Given its practical success on natural language, these bounds suggest that natural language "
            "can be approximated well by models weaker than the formal grammars typically assumed in theoretical linguistics."
        ),
        "bad_antipattern": (
            "[LLM Abstract Replay] In summary, we proposed Method X, which achieves 82.1% accuracy, 84.3% F1, and 1.4x throughput across five datasets, "
            "paving the way for future work on broader tasks and larger scales."
        ),
    },
    "figure1": {
        "title": "Figure 1 Aesthetic & Contract One-Shot Card",
        "moves": [
            "1. Agree on a 5-line Conceptual Storyboard in chat FIRST (1-sentence takeaway, dominant geometric Hero >=45-55% area, eye-flow, <=6 text labels using the single canonical method name, explicit omissions).",
            "2. Encode contrast via physical geometry, directional LightSource 3D shading (`shade_surface_3d`), elevation drop-lines, and value-saturation hierarchy (muted cool gray baselines vs 1 focal hue)—delete floating prose callout boxes and BEST/=Oracle stickers.",
            "3. Draft caption <= 60 words and <= 3 non-panel parentheses: 1 bold takeaway + minimal panel reading guide, zero bar recitation or hardware shorthand.",
            "4. If two visual review rounds still fail, stop patching v14->v18 and reset composition or medium.",
        ],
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


def _load_advisor_spine(advisor_path: Path | None, option_idx: int = 1) -> dict[str, Any] | None:
    if advisor_path is None: return None
    raw = json.loads(advisor_path.expanduser().resolve(strict=True).read_text(encoding="utf-8-sig"))
    adv = raw.get("advisor") if isinstance(raw.get("advisor"), dict) and raw.get("advisor") else raw
    if not isinstance(adv, dict): raise ValueError(f"invalid advisor JSON: {advisor_path}")
    opts = adv.get("reframe_options") if isinstance(adv.get("reframe_options"), list) else []
    picked = opts[max(0, min(option_idx - 1, len(opts) - 1))] if opts else {}
    man = adv.get("amputation_manifest") if isinstance(adv.get("amputation_manifest"), dict) else {}
    return {
        "verdict": str(raw.get("consensus_verdict") or adv.get("patch_verdict") or ""),
        "coffee_test": str((adv.get("human_reader_verdict") or {}).get("coffee_test_one_liner") or ""),
        "option_label": str(picked.get("label") or ""), "proposed_title": str(picked.get("proposed_title") or ""),
        "opening_hook_2sent": str(picked.get("opening_hook_2sent") or ""), "one_line_spine": str(picked.get("one_line_spine") or ""),
        "safe_cuts": list(man.get("safe_story_stage_cuts") or []), "preserved_failure_regimes": list(man.get("preserved_failure_regimes") or []),
    }

def _load_paper_basis(paper_dir: Path | None) -> dict[str, Any] | None:
    if paper_dir is None:
        return None
    pdir = paper_dir.expanduser().resolve()
    if pdir.is_file():
        pdir = pdir.parent
    cands = [pdir / ".rds" / "paper_basis.json", pdir.parent / ".rds" / "paper_basis.json"]
    bp = next((c for c in cands if c.is_file()), None)
    if bp is not None:
        raw = json.loads(bp.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            return {"path": str(bp), "loaded": True, **raw}
    return {
        "path": str(pdir / ".rds" / "paper_basis.json"),
        "loaded": False,
        "has_blueprint": (pdir / "blueprint.md").is_file(),
        "has_results": (pdir / "RESULTS.json").is_file() or (pdir.parent / "RESULTS.json").is_file(),
    }


def init_paper_basis(paper_dir: Path, *, venue: str = "icml", force: bool = False) -> dict[str, Any]:
    """Scaffold `.rds/paper_basis.json` (2-paper Venue Caliper + auto-seeded Constant Provenance Ledger)."""
    pdir = paper_dir.expanduser().resolve()
    if pdir.is_file():
        pdir = pdir.parent
    dest = pdir / ".rds" / "paper_basis.json"
    if dest.exists() and not force:
        return {"ok": True, "created": False, "path": str(dest), "note": "existing paper_basis.json preserved"}

    prov_seed: list[dict[str, str]] = []
    seen_names: set[str] = set()
    for cand in (pdir / "results" / "number_provenance.json", pdir / "number_provenance.json", pdir.parent / "RESULTS.json", pdir / "RESULTS.json"):
        if not cand.is_file():
            continue
        try:
            obj = json.loads(cand.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        rows = obj if isinstance(obj, list) else (obj.get("entries") if isinstance(obj, dict) and isinstance(obj.get("entries"), list) else [])
        for r in rows[:20]:
            if not isinstance(r, dict):
                continue
            nm = str(r.get("metric") or r.get("name") or r.get("id") or "").strip()
            val = str(r.get("value") if r.get("value") is not None else "").strip()
            if nm and nm not in seen_names:
                seen_names.add(nm)
                prov_seed.append(
                    {
                        "name": nm,
                        "value": val,
                        "role": "measured_result",
                        "rationale_kind": "measured",
                        "source": str(r.get("source") or cand.name),
                        "status": "verified",
                    }
                )
    if not prov_seed:
        prov_seed.append(
            {
                "name": "example_design_constant",
                "value": "",
                "role": "architecture_or_budget",
                "rationale_kind": "unresolved",
                "source": "",
                "status": "unresolved",
            }
        )

    payload: dict[str, Any] = {
        "schema": "rds-paper-basis/v1",
        "venue_caliper": {
            "venue": venue.upper(),
            "reference_only_not_hard_quota": True,
            "anchors": [
                {
                    "title": "",
                    "year": "",
                    "source": "",
                    "intro_share": "",
                    "first_contrib_page": "",
                    "method_exp_ratio": "",
                    "fig_page_share": "",
                    "setup_style": "",
                },
                {
                    "title": "",
                    "year": "",
                    "source": "",
                    "intro_share": "",
                    "first_contrib_page": "",
                    "method_exp_ratio": "",
                    "fig_page_share": "",
                    "setup_style": "",
                },
            ],
        },
        "provenance_rule": (
            "Config proves WHAT value was used, not WHY; without an ablation or prior citation, "
            "label as fixed_implementation_setting and never fabricate optimality rationales."
        ),
        "provenance": prov_seed,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "created": True, "path": str(dest), "seeded_provenance": len(prov_seed)}


def build_brief(
    section: str,
    *,
    venue: str = "icml",
    advisor_path: Path | None = None,
    paper_dir: Path | None = None,
    option_idx: int = 1,
) -> dict[str, Any]:
    sec = {"introduction": "intro", "results": "experiments", "exp": "experiments", "fig1": "figure1", "figure": "figure1", "limitations": "conclusion"}.get((section or "all").strip().lower(), (section or "all").strip().lower())
    v_key = (venue or "icml").strip().lower()
    v_cue = next((msg for k, msg in _VENUE_CUES.items() if k in v_key), _VENUE_CUES["icml"])
    if sec == "all": cards = [dict(SECTION_CARDS[k], section=k) for k in ("abstract", "intro", "method", "experiments", "conclusion", "figure1")]
    elif sec in SECTION_CARDS: cards = [dict(SECTION_CARDS[sec], section=sec)]
    else: raise ValueError(f"Unknown section {section!r}; expected one of {', '.join(SECTION_CARDS)} or 'all'")
    out: dict[str, Any] = {"venue": venue, "venue_cue": v_cue, "cards": cards}
    if spine := _load_advisor_spine(advisor_path, option_idx=option_idx): out["active_spine_contract"] = spine
    if basis := _load_paper_basis(paper_dir): out["paper_basis"] = basis
    return out


def format_brief_markdown(payload: dict[str, Any]) -> str:
    lines = [f"# One-Shot Drafting Brief ({payload['venue'].upper()})", f"> {payload['venue_cue']}", ""]
    if sp := payload.get("active_spine_contract"):
        lines.extend(["## Active Spine Contract (Advisory)", f"- **Verdict**: {sp['verdict']}" + (f" ({sp['option_label']})" if sp.get("option_label") else "")])
        for k, lbl in (("proposed_title", "Title"), ("opening_hook_2sent", "Opening Hook"), ("one_line_spine", "Spine"), ("coffee_test", "Coffee Test")):
            if sp.get(k): lines.append(f"- **{lbl}**: {sp[k]}")
        if sp.get("preserved_failure_regimes"): lines.append(f"- **Preserve failure regimes**: {'; '.join(sp['preserved_failure_regimes'])}")
        if sp.get("safe_cuts"): lines.append(f"- **Safe story-stage cuts**: {'; '.join(sp['safe_cuts'])}")
        lines.append("")
    if pb := payload.get("paper_basis"):
        lines.append("## Paper Basis (2-Paper Venue Caliper & Constant Provenance)")
        if not pb.get("loaded"):
            lines.append(f"- Not initialized yet (`{pb['path']}`); run `rds brief --init-basis <paper_dir>` to record 2 anchor papers & provenance.")
        else:
            cal = pb.get("venue_caliper") if isinstance(pb.get("venue_caliper"), dict) else {}
            for a in (cal.get("anchors") or [])[:2]:
                if isinstance(a, dict) and a.get("title"):
                    lines.append(
                        f"- **Caliper** {a['title']} ({a.get('year', '?')}): intro={a.get('intro_share', '?')}, "
                        f"1st_contrib={a.get('first_contrib_page', '?')}, figs={a.get('fig_page_share', '?')}, setup={a.get('setup_style', '?')}"
                    )
            prov = [p for p in (pb.get("provenance") or []) if isinstance(p, dict)]
            unres = [p for p in prov if str(p.get("status") or "").lower() != "verified"]
            if unres:
                lines.append(f"- **UNRESOLVED provenance ({len(unres)} — verify or cut before writing)**: " + ", ".join(f"{p.get('name')}={p.get('value')}" for p in unres[:8]))
            for p in prov[:12]:
                lines.append(f"- [{p.get('status', '?')}] `{p.get('name')}={p.get('value')}` ({p.get('rationale_kind', '?')}; source={p.get('source') or 'missing'})")
        lines.append("")
    for c in payload["cards"]:
        lines.extend([f"## {c['title']}", *(f"- {m}" for m in c["moves"]), f"- **Pre-AI anchor (emulate)**: {c['good_exemplar']}", f"- **LLM anti-pattern (avoid)**: {c['bad_antipattern']}", ""])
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
            print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"PAPER BASIS [{'CREATED' if res['created'] else 'KEPT'}]: {res['path']}")
            return 0
        payload = build_brief(args.section, venue=args.venue, advisor_path=args.advisor, paper_dir=args.paper, option_idx=args.option)
    except (ValueError, OSError) as exc:
        print(f"section_brief: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else format_brief_markdown(payload), end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
