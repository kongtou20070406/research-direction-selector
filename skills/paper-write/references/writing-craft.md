# Manuscript Writing Craft

Clinical exposition standards for top-venue ML/AI conferences and journals, grounded in verified pre-2023 papers. **Every claim must be supported; every number must earn its place in the prose.**

## 1. Three Core Principles

1. **Evidence integrity**: State what is known, where it fails or remains unresolved, and the central question. Distinguish empirical contradictions from missing explanations; if no paradox exists, state the narrower question directly.
2. **Inspectable mechanism**: Name the operation, the quantity it changes, and its expected consequence. Separate mathematical implication, implementation behavior, and empirical observation; give the strongest plausible alternative an identifiable prediction; never write `motivates` as `supports`.
3. **Narrative economy**: Place a measurement where it changes a preceding inference; keep full breakdowns in tables/Setup and retain negative findings or reversals that restrict the central explanation.

## 2. Academic Voice (Structural Tension, Zero Blog Tone)

Express tension through incompatible expectations, operational constraints, and counterexamples—never theatrical prose.
- Use declarative sentences for verified observations and conditional language for untested explanations; state expected behavior before a departure from it.
- **Exclude blog/lecture register**: Remove prompts to pause/imagine/guess (*"Let's pause"*, *"Have you ever wondered"*), staged reveals (*"Here's the catch"*, *"hiding in plain sight"*), casual recaps (*"In a nutshell"*), mind-reading pivots (*"You might think... But"*), and staged Q&A cascades. Keep a single direct question only when it organizes the paper.
- Replace evaluative adjectives with concrete properties or conditions. Use physical/tensor subjects (`Three steps project...`, not `Our framework facilitates...`), stop after verified facts without trailing participial commentary (`, demonstrating/highlighting/underscoring that...`), and avoid metronome antithesis chains (`Rather than/While/Not only`). Use first person when clarifying responsibility.
- **Natural-language Method first**: Landmark pre-2023 DL papers keep 81%–94% of body sentences free of inline math. Explain data flow in plain prose; place only **1–3 defining equations** in standalone display blocks without coined titles, and unpack symbols underneath. Exclude code tokens and package pins (`\texttt{mujoco==3.2.7}`, `block_xy`) from running prose.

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
| **Title / Abstract** | What changed & under what conditions? | State concrete mechanism/finding (omit `Beyond`/`Towards`). Abstract selects only essential answers (**no numeric quota**; pre-AI ICML median = 0). |
| **Intro / Related** | Why is the question open & closest prior? | Smallest contrast establishing the gap; avoid checklist questions and empty `\textbf{Method.}` bullets; compare prior assumptions fairly. |
| **Method** | What operation produces the effect? | Define variables, computation, assumptions, and testable consequences; omit final test leaderboards. |
| **Experiments** | Which explanation survives controls? | Organize by question (Question -> Control -> Finding -> Interpretation -> Exception); never recite table rows. |
| **Limitations / Conclusion** | What holds & where does it stop? | State failure regimes once (no new figures/tables in ACL Limitations). Conclusion states resolution & residual boundary—**never replays the abstract**. |
| **Appendix** | What must stay inspectable? | Proofs, full tables, seeds/hardware/protocol, and extra controls. |

## 4. Figures, Tables & Revision Examples

- Assign each major figure one primary role (`motivation | mechanism | evidence | boundary | reference`). Visuals carry contrast, units, and operational labels (omit `BEST`/`SOTA`/`=Oracle` spam); captions (`<= 60` words, `<= 3` non-panel parens) stay self-explanatory without reciting bars or shorthand (`L4`, `ns`, `+3/-0`); prose states the supported inference.
- **One question per table**: Separate Main Results from Ablations; report 3-seed IEEE FP32 results, `↑`/`↓`, sample sizes, paired 95% CIs, and baseline wins without duplicating cells in prose.
- **Rewrites (no fabricated outcomes)**: *"The key insight is surprisingly simple"* -> *"An identity skip preserves the input when the residual branch is zero."* *"You might think deeper helps. Here's the catch..."* -> *"Identity construction shows representability but leaves optimization unresolved."* *"clearly demonstrates superiority"* -> *"isolates the update rule under fixed initialization"* (only when controlled).

## 5. Single-Source Bilingual HTML (Default; No Standalone ZH PDF)

Keep English `.tex` as the sole authoritative source and build `paper_bilingual_zh_en.html` at any stage via `rds bilingual <paper_dir>` (SHA-1 hash-bound `zh_cache.json` + collapsible `<details>` EN originals, `.bib` author-year citations, booktabs tables, embedded figures, KaTeX). Skip standalone Chinese PDF unless submitting to a Chinese venue. Keep ML nouns in English (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `RoPE`, `LoRA`); avoid `神谕`/`令牌`/`教师强制`/`切除实验`/`学得表征`.

## Calm Revision Discipline

- **Fix science before style**: Resolve factual errors, missing controls, and unsupported causal leaps before tuning rhythm. Route reviewer issues to their proper destination (Tables, Setup, Limitations, Appendix, or Track 1) instead of stacking caveats onto Page 1.
- **Preserve evidence**: Keep qualifications, negative results, and cross-zero CIs intact when tightening prose; never convert `motivates` into `supports`.
- **Tiered cold review & snapshot compare (max 2 rounds/tier)**: Run `rds review --archetype auto --tier method|novelty|exposition|all` with independent blind reconstructions frozen before author-intent comparison. Keep drafts `>= 4.5 / 6.0` and verify revisions via `rds review --compare <baseline>` (halting on `SCORE_REGRESSION_REVERT` or `REVIEW_ROUND_CAP`; use `--rollback` on regressions). Inspect rendered pages at publication size after every substantive edit.
