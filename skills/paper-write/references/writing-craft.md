# Manuscript Writing Craft

Clinical exposition standards for top-venue ML/AI conferences and journals, grounded in verified pre-2023 papers. **Every claim must be supported; every number must earn its place in the prose.**

## 1. Three Core Principles

1. **Evidence integrity**: State what is known, where it fails or remains open, and the central question; distinguish empirical contradictions from missing explanations without forcing a paradox.
2. **Inspectable mechanism**: Name the operation, changed quantity, and expected consequence; separate math, implementation, and empirical observation; give the rival an identifiable prediction; never write `motivates` as `supports`.
3. **Narrative economy**: Place a measurement where it changes a preceding inference; keep full breakdowns in tables/Setup and retain negative findings or reversals that bound the claim.

## 2. Academic Voice (Structural Tension, Zero Blog Tone)

Express tension through incompatible expectations, operational constraints, and counterexamples—never theatrical prose.
- Use declarative sentences for verified observations and conditional language for untested explanations; state expected behavior before a departure from it.
- **Exclude blog/lecture register**: Remove prompts to pause/imagine/guess (*"Let's pause"*, *"Have you ever wondered"*), staged reveals (*"Here's the catch"*, *"hiding in plain sight"*), casual recaps (*"In a nutshell"*), mind-reading pivots (*"You might think... But"*), and staged Q&A cascades. Keep one direct question only if it organizes the paper.
- Replace evaluative adjectives with concrete properties. Use physical/tensor subjects (`Three steps project...`, not `Our framework facilitates...`), stop after verified facts without trailing participial tails (`, demonstrating/highlighting/underscoring that...`), and avoid metronome antithesis chains (`Rather than/While/Not only`).
- **Natural-language Method first**: Pre-2023 DL landmarks keep 81%–94% of body sentences free of inline math. Explain data flow in plain prose; lift only **1–3 defining equations** to display blocks (no coined titles) and unpack symbols below. Keep code tokens and version pins out of prose.

## 3. Venue Traditions & Section Evidence Placement

Route by central contribution (e.g., an IO-aware attention paper at NeurIPS follows Systems reasoning); check official submission rules separately.

| Tradition | Venues | Establish Early | Prioritize |
| --- | --- | --- | --- |
| General ML | ICML, NeurIPS, ICLR, JMLR | Learning gap & assumptions | Discriminating controls & generalization |
| Computer Vision | CVPR, ICCV, ECCV, TPAMI | Observable failure & task regime | Matched comparisons & failure diagnostics |
| Language | ACL, EMNLP, TACL | Linguistic/computational question | Provenance, construct validity, error analysis, Limitations |
| Systems | MLSys, OSDI, SOSP | Resource bottleneck & workload | Matched end-to-end cost & degradation bounds |
| General Science | Nature, Science, NMI | Scientific consequence & uncertainty | Independent evidence, rival accounts, clear scope |

| Section | Reader Inference | Evidence Placement |
| --- | --- | --- |
| **Title / Abstract** | Problem, motivation, method, outcome? | Concrete mechanism/finding (no `Beyond`/`Towards`). Follow 4 beats (**Problem ~15% -> Causal Motivation ~25-30% -> Method ~30-35% -> Compact Results <=30%**, 0-3 numbers); keep ablations, paired CIs, and GPU/kernel specs in Results/Limitations. |
| **Intro / Related** | Why is the question open & closest prior? | Smallest contrast establishing the gap; avoid checklist questions and empty `\textbf{Method.}` bullets; compare prior assumptions fairly. |
| **Method** | What operation produces the effect? | Define variables, computation, assumptions, and testable consequences; omit final test leaderboards. |
| **Experiments** | Which explanation survives controls? | Organize by question (Question -> Control -> Finding -> Interpretation -> Exception); never recite table rows. |
| **Limitations / Conclusion** | What holds & where does it stop? | State failure regimes once (no new figures/tables in ACL Limitations). Conclusion states resolution & residual boundary—**never replays the abstract**. |
| **Appendix** | What must stay inspectable? | Proofs, full tables, seeds/hardware/protocol, and extra controls. |

## 4. Figures, Tables & Revision Examples

- Assign each major figure one primary role (`motivation | mechanism | evidence | boundary | reference`). Visuals carry contrast, units, and operational labels (omit `BEST`/`SOTA`/`=Oracle` spam); captions (`<= 60` words, `<= 3` non-panel parens) stay self-explanatory without reciting bars or shorthand (`L4`, `ns`, `+3/-0`); prose states the supported inference.
- **One question per table (Audit-Layer vs Prose-Layer)**: Tables/Appendix hold full audit trails (3-seed IEEE FP32 grids, `↑`/`↓`, sample sizes, 95% CIs, win tallies, worst seeds, recipes); prose states conclusions and key boundaries without audit-speak or table-row recitation.
- **Rewrites (no fabricated outcomes)**: *"The key insight is surprisingly simple"* -> *"An identity skip preserves the input when the residual branch is zero."* *"You might think deeper helps. Here's the catch..."* -> *"Identity construction shows representability but leaves optimization unresolved."* *"clearly demonstrates superiority"* -> *"isolates the update rule under fixed initialization"* (when controlled).

## 5. Single-Source Bilingual HTML (Default; No Standalone ZH PDF)

Keep English `.tex` as sole source and build `paper_bilingual_zh_en.html` via `rds bilingual <paper_dir>` (SHA-1 `zh_cache.json`, collapsible EN `<details>`, `.bib`, booktabs, figures, KaTeX). Skip standalone ZH PDF unless targeting a Chinese venue. Keep ML terms in English (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `RoPE`, `LoRA`); avoid `神谕`/`令牌`/`教师强制`/`切除实验`/`学得表征`.

## Calm Revision Discipline

- **Fix science first & Two-Step Revision**: Resolve factual errors and missing controls before tuning rhythm. Put full CIs, tallies, and recipes into Tables/Appendix first, then rewrite affected prose conclusion-first rather than patching parens, em-dashes, or `Appendix~\ref` stacks onto existing sentences.
- **Preserve evidence & lock ratchet**: Keep negative results and failure boundaries intact; never turn `motivates` into `supports`. Check exact lead-ins (`contributions` vs `findings`), move spec clutter to Setup/Appendix, keep body parens `< 15/1k`, and run `rds verify --save-ratchet` / `--ratchet` ([gates-and-freeze.md](gates-and-freeze.md)).
- **Tiered cold review (max 2 rounds/tier)**: Run `rds review --archetype auto --tier method|novelty|exposition|all` with blind reconstructions frozen first. Keep drafts `>= 4.5/6.0`, verify via `--compare <baseline>` (halt on `SCORE_REGRESSION_REVERT`/`REVIEW_ROUND_CAP`; use `--rollback`), and inspect compiled pages.
