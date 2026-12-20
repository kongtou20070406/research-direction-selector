# Manuscript Writing Craft

Clinical ML/AI exposition grounded in landmarks. **Every claim must be supported; every number must earn its place.**

## 1. Three Core Principles

1. **Evidence integrity**: State what is known, where it fails, and the central question; separate contradictions from gaps.
2. **Inspectable reasoning**: Link observations/assumptions to claims via explicit inference (methods: operation & changed quantity; findings: decisive control; theory: assumptions & implication). Never write `motivates` as `supports`.
3. **Narrative economy**: Place data, counterexamples, or proofs where they change what follows; keep grids in tables/setup and keep reversals/boundaries.

## 2. Academic Voice (Zero Blog Tone)

Express tension via incompatible expectations, constraints, and counterexamples—never theatrical prose.
- **Evidence-calibrated force**: State facts directly and draw the strongest warranted consequence; separate observation, cause, and proof, bounding nulls by design and uncertainty.
- **No blog/lecture register**: Cut pause/imagine prompts (*"Let's pause"*, *"Have you ever wondered"*), staged reveals (*"Here's the catch"*), recaps (*"In a nutshell"*), mind-reading, and Q&A (`<=1` question).
- Use concrete subjects, plain verbs, and field-native terms; cut coined jargon, empty `-ing` tails, repetitive antitheses, and uncited `"commonly assumed"` claims. When a verified fact has a non-obvious consequence, state it explicitly and give the inference that licenses it.
- **Readable technical exposition**: Explain operations in plain prose before equations; define symbols at first use; keep version pins/code tokens in setup.

## 3. Venues, Caliper & 3-Layer Abstraction

**2-paper venue caliper** (before drafting/rewrites): Read 2 recent (`<=3y`) venue papers for skeleton anchors in `blueprint.md` (grounding first, 1-question paragraphs, 1:1 tables; no copied phrasing). **ML** (ICML/NeurIPS/ICLR: gap -> controls) · **Vision** (CVPR/ECCV: failure -> diagnostics) · **Language** (ACL/EMNLP: validity, errors, Limitations) · **Systems** (MLSys/OSDI: bottleneck -> cost) · **Science** (Nature/Science: consequence -> rivals).

| Section | 3-Layer Abstraction & Evidence Placement |
| --- | --- |
| **Title / Abstract** | Plain verbs (no `Beyond`/`Towards`, coined jargon). 4 beats (**Problem -> Observation -> Advance -> Consequence**, 0–3 numbers); zero equations, constants, or scheduling modes. |
| **Intro / Related** | Plain-verb gap (no equations/constants/scheduling, checklist questions, or `\textbf{Method.}` bullets). Group Related Work by mechanism; compare assumptions fairly. |
| **Method** | Plain field-native headings; variables, computation, assumptions; separate Inference/KV Caching subsection; no leaderboards. |
| **Experiments** | Question -> Control -> Finding -> Exception; conclusions & boundaries—zero rebuttal tone, table recitation, or appendix specs (SHA-256/bytes/sweeps). |
| **Limitations / Conclusion** | Failure regimes once (no floats in ACL Limitations). Plain-verb resolution & boundary—**never replays Abstract**. |
| **Appendix** | Proofs, full tables, seeds/hardware/protocol, controls, sweeps. |

## 4. Figures, Tables & Easy-Read ZH PDF

- **Figures**: One role (`motivation|mechanism|evidence|boundary|reference`); main captions `<=120w`, secondary `<=60w` (`<=3` parens), no `BEST`/`=Oracle`.
- **Audit vs. Prose**: Put 3-seed grids, `↑`/`↓`, `n`, 95% CIs, tallies, worst seeds in Tables/Appendix (1 question/table); prose states conclusions & boundaries.
- **Easy-Read ZH PDF**: English `.tex` is sole source (`rds bilingual <dir>`); keep ML terms in English (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `RoPE`).

## Calm Revision Discipline

- **Table-first remediation & whole-paragraph rewrite**: On `patch_accumulation` / `>=3` blockers, STOP `narrow`—run `/elevate` (`--mode advisor`, `--stage story`). Move grids/CIs to Tables/Appendix; rewrite fresh (`<=1–2` anchors).
- **Pre-freeze close-read & fact-lock**: Run single-section close-read (symbols, grounding, parity, layering) before freeze; keep boundaries, check `contributions` vs `findings`, fact-lock via `rds polish-check` ([gates-and-freeze.md](gates-and-freeze.md)).
- **Final sweep & 2-round stop**: `rds review --compact` (`<=2` rounds/root, then `--mode freeze` or `--rollback tier1|tier2`; `--compare`); audit captions, drop lone single-subsections & 1–3 word widow lines, strip macros from portal abstracts.
