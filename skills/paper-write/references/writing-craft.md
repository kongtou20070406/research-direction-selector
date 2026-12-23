# Manuscript Writing Craft

Clinical ML/AI exposition grounded in landmarks. **Every claim must be supported; every number must earn its place.**

## 1. Three Core Principles

1. **Evidence integrity**: State what is known, where it fails, and the central question; separate contradictions from gaps.
2. **Inspectable reasoning**: Link observations/assumptions to claims via explicit inference (methods: operation & changed quantity; findings: decisive control; theory: assumptions & implication). Never write `motivates` as `supports`.
3. **Narrative economy**: Place data, counterexamples, or proofs where they change what follows; grids in tables/setup; keep reversals/boundaries.

## 2. Academic Voice (Zero Blog Tone)

Express tension via incompatible expectations, constraints, and counterexamples—never theatrical prose.
- **Evidence-calibrated force**: State facts directly and draw the warranted consequence; separate observation, cause, proof; bound nulls by design & uncertainty.
- **No blog/lecture register**: Cut pause/imagine prompts (*"Let's pause"*, *"Have you ever wondered"*), reveals (*"Here's the catch"*), recaps (*"In a nutshell"*), mind-reading, Q&A (`<=1`).
- Use concrete subjects, plain verbs, and field-native terms; cut coined jargon, empty `-ing` tails, repetitive antitheses, and uncited `"commonly assumed"` claims. When a verified fact has a non-obvious consequence, state it explicitly and give the inference that licenses it.
- **Readable technical exposition**: Plain prose before equations; define symbols at first use; version pins/code tokens in setup.

## 3. Venues, Caliper & 3-Layer Abstraction

**2-paper venue caliper** (before drafting/rewrites): Read 2 recent (`<=3y`) venue papers for `blueprint.md` anchors (grounding first, 1-question paragraphs, 1:1 tables; no copied phrasing). **ML** (ICML/NeurIPS/ICLR: gap -> controls) · **Vision** (CVPR/ECCV: failure -> diagnostics) · **Language** (ACL/EMNLP: validity, errors, Limitations) · **Systems** (MLSys/OSDI: bottleneck -> cost) · **Science** (Nature/Science: consequence -> rivals).

| Section | 3-Layer Abstraction & Evidence Placement |
| --- | --- |
| **Title / Abstract** | Plain verbs (no `Beyond`/`Towards`, coined jargon). 4 beats (**Problem -> Observation -> Advance -> Consequence**, 0–3 numbers); no equations/constants/scheduling. |
| **Intro / Related** | Plain-verb gap (no equations/constants/scheduling, checklist questions, `\textbf{Method.}` bullets). Group Related Work by mechanism; compare fairly. |
| **Method** | Plain field-native headings; variables, computation, assumptions; separate Inference/KV Caching subsection; no leaderboards. |
| **Experiments** | Question -> Control -> Finding -> Exception; conclusions & boundaries—zero rebuttal tone, table recitation, or appendix specs (SHA-256/bytes/sweeps). |
| **Limitations / Conclusion** | Failure regimes once (no floats in ACL Limitations). Plain-verb resolution & boundary—**never replays Abstract**. |
| **Appendix** | Proofs, full tables, seeds/hardware/protocol, controls, sweeps. |

## 4. Figures, Tables & Easy-Read ZH PDF

- **Figures**: One role (`motivation|mechanism|evidence|boundary|reference`); captions `<=120w` main / `<=60w` secondary (`<=3` parens), no `BEST`/`=Oracle`.
- **Audit vs. Prose**: 3-seed grids, `↑`/`↓`, `n`, 95% CIs, tallies, worst seeds in Tables/Appendix (1 question/table); prose gives conclusions & boundaries.
- **Easy-Read ZH PDF**: Sole EN `.tex` (`rds bilingual <dir> --export-pending p.md` -> `--apply-zh p.md` -> `rds bilingual <dir>`); keep ML terms EN (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `RoPE`).

## Calm Revision Discipline

- **Table-first remediation & whole-paragraph rewrite (`SNAPSHOT->AUDIT->PLAN->REWRITE->CHECK->DELIVER`)**: Never answer 1 cue with a 1-line patch. Run `rds review <dir> --mode reader --compact` (auto-syncs cumulative `.rds/issue_ledger.json` & locks), check `rds brief --paper` + `unresolved_provenance` first, move grids/CIs to Tables/Appendix, and rewrite affected sections fresh against ALL open/regressed issues (`<=1–2` anchors).
- **Single delivery & final sweep**: Verify via `rds verify`, `rds polish-check`, `rds issues check`, visual PNG audit, and 1 reader regression pass (fails closed on regressions/lock breaches). Run single-section close-read for technical/symbol checks before freeze; drop lone single-subsections & 1–3 word widow lines ([gates-and-freeze.md](gates-and-freeze.md)).
