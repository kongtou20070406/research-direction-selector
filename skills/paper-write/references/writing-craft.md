# Manuscript Writing Craft

Clinical exposition for top-venue ML/AI papers, grounded in pre-2023 landmarks. **Every claim must be supported; every number must earn its place.**

## 1. Three Core Principles

1. **Evidence integrity**: State what is known, where it fails or stays open, and the central question; separate contradictions from missing explanations without forcing a paradox.
2. **Inspectable mechanism**: Name the operation, changed quantity, and expected consequence; separate math, implementation, and observation; give rivals a testable prediction; never write `motivates` as `supports`.
3. **Narrative economy**: Place a measurement where it changes an inference; keep breakdowns in tables/Setup and retain negative findings or reversals that bound the claim.

## 2. Academic Voice (Zero Blog Tone)

Express tension via incompatible expectations, constraints, and counterexamples—never theatrical prose.
- Use declarative sentences for verified observations and conditional language for untested explanations; state expected behavior before a departure.
- **No blog/lecture register**: Cut pause/imagine prompts (*"Let's pause"*, *"Have you ever wondered"*), staged reveals (*"Here's the catch"*), casual recaps (*"In a nutshell"*), mind-reading pivots (*"You might think... But"*), and Q&A cascades (`<=1` organizing question).
- Replace evaluative adjectives with concrete properties; use physical/tensor subjects, stop after verified facts without participial tails (`, demonstrating/highlighting that...`), and avoid antithesis chains (`Rather than/While/Not only`).
- **Natural-language Method first**: Pre-2023 DL papers keep 81%–94% of prose math-free. Explain data flow in plain language, lift **1–3 defining equations** (no coined titles), define symbols below, and omit code tokens/version pins.

## 3. Venue Traditions & Section Placement

Route by contribution (check venue rules separately): **ML** (ICML/NeurIPS/ICLR: learning gap -> discriminating controls); **Vision** (CVPR/ICCV/ECCV: failure regime -> matched diagnostics); **Language** (ACL/EMNLP/TACL: construct validity, error analysis, Limitations); **Systems** (MLSys/OSDI/SOSP: bottleneck -> end-to-end cost bounds); **Science** (Nature/Science: consequence & uncertainty -> independent evidence & rivals).

| Section | Evidence Placement |
| --- | --- |
| **Title / Abstract** | Concrete mechanism/finding (no `Beyond`/`Towards`). 4 beats (**Problem ~15% -> Motivation ~25-30% -> Method ~30-35% -> Results <=30%**, 0–3 numbers); move ablations, CIs, hardware specs to Results/Limitations. |
| **Intro / Related** | Smallest contrast for the gap; no checklist questions or empty `\textbf{Method.}` bullets; compare prior assumptions fairly. |
| **Method** | Variables, computation, assumptions, testable consequences; no test leaderboards. |
| **Experiments** | Question -> Control -> Finding -> Interpretation -> Exception; never recite tables. |
| **Limitations / Conclusion** | State failure regimes once (no floats in ACL Limitations). Conclusion states resolution & boundary—**never replays the abstract**. |
| **Appendix** | Proofs, full tables, seeds/hardware/protocol, extra controls. |

## 4. Figures, Tables & Bilingual HTML

- **Figures**: One role per figure (`motivation | mechanism | evidence | boundary | reference`); captions `<=60` words (`<=3` non-panel parens), no `BEST`/`=Oracle` badges.
- **Audit vs. Prose Layer**: Put 3-seed FP32 grids, `↑`/`↓`, `n`, 95% CIs, tallies, worst seeds, and recipes in Tables/Appendix (1 question/table); prose states conclusions and boundaries.
- **Rewrites**: *"The key insight is surprisingly simple"* -> *"An identity skip preserves the input when the residual is zero."* *"clearly demonstrates superiority"* -> *"isolates the update rule under fixed init"*.
- **Bilingual HTML**: English `.tex` is sole source (`rds bilingual <dir>`); keep ML terms in English (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `RoPE`, `LoRA`).

## Calm Revision Discipline

- **Fix science first**: Put CIs, tallies, and recipes in Tables/Appendix first; rewrite prose conclusion-first instead of patching parens or `Appendix~\ref` stacks.
- **Preserve evidence & ratchet**: Keep negative results/boundaries; verify `contributions` vs `findings` lead-ins, parens `<15/1k`, and `rds verify --ratchet` ([gates-and-freeze.md](gates-and-freeze.md)).
- **Tiered review**: Run `rds review --tier method|novelty|exposition|all` (max 2 rounds/tier, blind reconstructions frozen, `>=4.5/6.0`, `--compare`) and check compiled pages.
