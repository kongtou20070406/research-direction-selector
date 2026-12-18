# Manuscript Writing Craft

Clinical exposition for ML/AI papers, grounded in pre-2023 landmarks. **Every claim must be supported; every number must earn its place.**

## 1. Three Core Principles

1. **Evidence integrity**: State what is known, where it fails or stays open, and the central question; separate contradictions from missing explanations without forcing a paradox.
2. **Inspectable reasoning**: Connect the observation or assumptions to the claim through an explicit inference. For methods, name the operation and changed quantity; for findings, identify the decisive comparison; for theory, state the assumptions and implication. Distinguish a proposed explanation from evidence for it; never write `motivates` as `supports`.
3. **Narrative economy**: Place a measurement, counterexample, or proof step where it changes what follows. Keep full breakdowns in tables or setup, and preserve reversals and boundaries that limit the claim.

## 2. Academic Voice (Zero Blog Tone)

Express tension via incompatible expectations, constraints, and counterexamples—never theatrical prose.
- **Evidence-calibrated force**: State verified facts directly and draw the strongest consequence warranted under tested conditions or stated assumptions; distinguish observation, causal explanation, and proof, and bound null results by design and uncertainty.
- **No blog/lecture register**: Cut pause/imagine prompts (*"Let's pause"*, *"Have you ever wondered"*), staged reveals (*"Here's the catch"*), recaps (*"In a nutshell"*), mind-reading pivots, and Q&A cascades (`<=1` question).
- Use concrete subjects and precise verbs; cut evaluative adjectives, empty participial tails, repetitive antitheses, and uncited `"commonly assumed"`/`"widely believed"` claims. When a verified fact has a non-obvious consequence, state it explicitly and give the inference that licenses it.
- **Readable technical exposition**: Explain operations, findings, and arguments in plain language; display essential equations, define symbols near first use, and keep implementation tokens/version pins in setup unless they change the claim.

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

- **Figures**: One role (`motivation|mechanism|evidence|boundary|reference`); main/hero captions self-contained (`<=120w`, clean prose), secondary `<=60w` (`<=3` parens), no `BEST`/`=Oracle`.
- **Audit vs. Prose**: Put 3-seed FP32 grids, `↑`/`↓`, `n`, 95% CIs, tallies, worst seeds, recipes in Tables/Appendix (1 question/table); prose states conclusions & boundaries.
- **Bilingual HTML**: English `.tex` is sole source (`rds bilingual <dir>`); keep ML terms in English (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `RoPE`).

## Calm Revision Discipline

- **Table-first remediation**: Route review-requested SD/min/CIs/VRAM into Tables/Appendix first and never double-write table cells into prose parens; rewrite clean-room with <=1–2 anchor numbers per point.
- **Preserve evidence**: Keep negative results/boundaries; check `contributions` vs `findings`, fact-lock via `rds polish-check` ([gates-and-freeze.md](gates-and-freeze.md)).
- **Final sweep & 2-round stop**: `rds review --compact` (`<=2` rounds/root, then `--mode freeze` or `--rollback tier1|tier2`; `--compare`); before submit, audit every caption, drop lone single-subsections & 1–3 word widow lines, and strip LaTeX macros from portal abstracts.
