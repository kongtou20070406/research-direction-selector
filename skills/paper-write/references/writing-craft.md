# Manuscript Writing Craft

Clinical exposition for ML/AI papers, grounded in pre-2023 landmarks. **Every claim must be supported; every number must earn its place.**

## 1. Three Core Principles

1. **Evidence integrity**: State what is known, where it fails or stays open, and the central question; separate contradictions from missing explanations without forcing a paradox.
2. **Inspectable reasoning**: Connect the observation or assumptions to the claim through an explicit inference. For methods, name the operation and changed quantity; for findings, identify the decisive comparison; for theory, state the assumptions and implication. Distinguish a proposed explanation from evidence for it; never write `motivates` as `supports`.
3. **Narrative economy**: Place a measurement, counterexample, or proof step where it changes what follows. Keep full breakdowns in tables or setup, and preserve reversals and boundaries that limit the claim.

## 2. Academic Voice (Zero Blog Tone)

Express tension via incompatible expectations, constraints, and counterexamples—never theatrical prose.
- **Evidence-calibrated force**: State verified facts directly and draw the strongest consequence they warrant within the tested conditions or stated assumptions. Make the decisive inference explicit and qualify the uncertain link precisely. Distinguish observation, causal explanation, and proof; a null result bounds an effect only to the extent justified by the design and uncertainty.
- **No blog/lecture register**: Cut pause/imagine prompts (*"Let's pause"*, *"Have you ever wondered"*), staged reveals (*"Here's the catch"*), recaps (*"In a nutshell"*), mind-reading pivots (*"You might think... But"*), and Q&A cascades (`<=1` organizing question).
- Use concrete subjects and precise verbs; remove evaluative adjectives, empty participial conclusions, and repetitive antitheses. When a verified fact has a non-obvious consequence, state it explicitly and give the inference that licenses it.
- **Readable technical exposition**: Explain the operation, finding, or argument in plain language. Display equations that carry essential definitions or reasoning and define symbols near first use. Let mathematical density follow the contribution; keep implementation tokens and version pins in setup unless they change the scientific claim.

## 3. Venues & Section Placement

**ML** (ICML/NeurIPS/ICLR: gap -> controls) · **Vision** (CVPR/ECCV: failure -> diagnostics) · **Language** (ACL/EMNLP: validity, errors, Limitations) · **Systems** (MLSys/OSDI: bottleneck -> cost bounds) · **Science** (Nature/Science: consequence -> rivals).

| Section | Evidence Placement |
| --- | --- |
| **Title / Abstract** | Concrete mechanism/finding (no `Beyond`/`Towards`). Answer the 4 questions (**Open question -> Key observation -> Intellectual advance -> Established consequence**, 0–3 numbers); move ablations/CIs/specs to Results/Limitations. |
| **Intro / Related** | Smallest contrast for gap; no checklist questions or empty `\textbf{Method.}` bullets; compare prior assumptions fairly. |
| **Method** | Variables, computation, assumptions, testable consequences; no leaderboards. |
| **Experiments** | Question -> Control -> Finding -> Interpretation -> Exception; never recite tables. |
| **Limitations / Conclusion** | State failure regimes once (no floats in ACL Limitations). Conclusion gives resolution & boundary—**never replays Abstract**. |
| **Appendix** | Proofs, full tables, seeds/hardware/protocol, controls. |

## 4. Figures, Tables & Bilingual HTML

- **Figures**: One role (`motivation|mechanism|evidence|boundary|reference`); captions `<=60w` (`<=3` non-panel parens), no `BEST`/`=Oracle`.
- **Audit vs. Prose**: Put 3-seed FP32 grids, `↑`/`↓`, `n`, 95% CIs, tallies, worst seeds, recipes in Tables/Appendix (1 question/table); prose states conclusions & boundaries.
- **Bilingual HTML**: English `.tex` is sole source (`rds bilingual <dir>`); keep ML terms in English (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `RoPE`).

## Calm Revision Discipline

- **Fix science first**: Put CIs/tallies/recipes in Tables/Appendix first; rewrite conclusion-first instead of patching parens or `Appendix~\ref`.
- **Preserve evidence & ratchet**: Keep negative results/boundaries; check `contributions` vs `findings`, parens `<15/1k`, `rds verify --ratchet` ([gates-and-freeze.md](gates-and-freeze.md)).
- **Tiered review**: `rds review --tier method|novelty|exposition|all` (`<=2` rounds/tier, blind freeze, `>=4.5/6.0`, `--compare`) + inspect pages.
