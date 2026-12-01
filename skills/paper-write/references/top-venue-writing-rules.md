# Manuscript Writing Guidelines

Practical writing guidelines for ML conference manuscripts (ICML, NeurIPS, ICLR), grounded in published papers such as *Counterfactual World Models*, *LeWorldModel*, *Huginn*, and *TinyRecursiveModels*.

## Clear, Direct Sentences

Long, nested sentences slow readers down in the opening pages. Keep prose direct and easy to scan (checked mechanically by `scripts/check_sentence_clarity.py`):

- **One idea per sentence (advisory readability guide).** Aim for 12–22 English words (soft 25, max 35) and 15–28 Han characters (soft 42, max 60). Count commas and semicolons together (EN soft 3, ZH soft 2). Readable prose never substitutes for scientific positioning or baseline comparability.
- **Subject and verb upfront**: avoid long front-loaded clauses (*"In order to..., while avoiding..., our method..."*). State what happens first; put numbers or caveats in the next sentence.
- **No rhetorical questions; no jargon inflation**: motivate directly from *Problem -> Existing Methods & Trade-Off -> Proposed Method -> Takeaway*. Do not dress up an implementation detail as a new paradigm or attach coined titles to ordinary equations; state plainly what capability, accuracy-cost trade-off, or empirical finding is shown.
- **Standalone modular EN + ZH drafts**: write `latex/sections_en/00..08.tex` and `latex/sections_zh/00..08.tex` (natural academic Chinese, without translationese) separately, included by `main_en.tex` and `main_zh.tex`; never interleave EN and ZH in one file. Both must pass `check_sentence_clarity.py --submission-mode` (`violations=0`) and `paper_gate.py --compile`. Legacy Markdown drafts are read-only.
- **Typography and metric arrows**: do not wrap plain numbers, hyperparameters, or model names in Markdown backticks in manuscript prose (reserve backticks for file paths and CLI/code). Mark every metric in tables and on first prose mention with `↑` or `↓`.

## Keep Internal Workflow Terms Out of the Manuscript

A submission draft should read cleanly to an external reviewer who has never seen the repository.

- **Write as if every reported run is finished**: never describe internal schedules or stages in the paper (*"the main table will be rerun with the finalized model"*, *"early exploratory runs are used only for diagnosis"*, *"runs complete before the submission freeze"*, *"单种子探索性实验"*). Report what was measured, under which protocol, in present or past tense; leave unfinished numbers as `TBD` cells in tables. The clarity check and `paper_gate` flag these sentences as `process` leaks.
- **Keep internal project labels out of manuscript sections**: never write internal proposition codes (`W1`, `W2a`, `W7`), experiment card IDs (`Card 004`, `Card 010`), internal run arm names (`Arm 3`, `Arm 6`), verdict badges (`PASS`, `PARTIAL`, `audit verdict`), or file paths (`experiments/...`). Keep traceability pointers in internal notes rather than the manuscript body.
- **Use standard domain terms instead of internal shorthand**:
  - `自然 C3 更新比` $\rightarrow$ *error-conditioned adaptation selectivity* (high- vs. low-initial-error state update ratio)
  - `Boat 前缀朝向直泄` $\rightarrow$ *observation-prefix confounding* / *kinematic heading shortcut*
  - `T0 尺子` $\rightarrow$ *iteration-resolved diagnostic profile* (tracking transitions across inference depths $T$)
  - `两段式脚手架` $\rightarrow$ *explicit two-stage extract-execute decoupling*
  - `不越线/红线约束` $\rightarrow$ *strict factual-only protocol* / *zero step-index conditioning*

## Abstract Structure (~160–220 Words)

Open directly in active voice without indirect framing (avoid starting with *"We ask what conditions..."* or *"本文研究……如何……"*):

1. **Problem and bottleneck (1 sentence)**: Explain why the problem matters in practice and what limitation stops existing approaches from solving it.
2. **Method and capability (1–2 sentences)**: Name the method and state **What** capability it provides, rather than listing internal modules. Claim "unification" only if equal-budget split-vs-shared ablations show a joint gain beyond parameter sharing.
3. **Mechanism or formal property (1–2 sentences, optional)**: Include a formal guarantee only when backed by a verified theorem or proposition; for empirical papers, state the core mechanism or omit this part rather than forcing weak theory.
4. **Main result and scope (2 sentences)**: Give the main matched comparison and name the measured setting where it holds. Put scope boundaries from the review brief in §7 Limitations.

## Introduction Structure

Explain why the problem matters and how the mechanism works before introducing notation:

1. **Context and bottleneck**: Explain in 3–4 plain sentences why the problem matters in practice and where existing approaches fall short before introducing technical symbols.
2. **Concrete evidence of the failure mode**: Give empirical or geometric evidence that prior failure is structural rather than a matter of parameter count or tuning. One clear quantitative comparison is stronger than adjectives.
3. **Mechanism before equations**: Explain the architectural or analytical mechanism in plain physical or dynamical terms *before* introducing symbols, and contrast directly with the closest prior work (*LeWorldModel*, *CWM*, *LoopFormer*, *Huginn*).
4. **Falsifiable contributions**: State each contribution in terms of **What** problem is solved or what property is established—rather than a list of internal modules or implementation steps—paired with its verified quantitative scope.

## Section Order, Notation, Method, and Theory

Follow standard conference section order: `Abstract -> §1 Introduction -> §2 Setup -> §3 Method -> [Optional §4 Theory] -> Experiments -> Related Work -> Discussion & Limitations -> Appendix` (`Related Work` follows `Experiments`; swap `Method` and `Theory` only for pure theory, and omit `Theory` cleanly if the paper is empirical).

1. **Consistent notation (`§2`)**: Assign one symbol per meaning across all sections; define dimensions, sets, and operators on first use.
2. **Theorem presentation (when theorems are included)**: State formal results clearly without dense symbol walls, and do not pad empirical observations into forced theorems:
   - *Intuition*: 1–2 sentences explaining why the claim holds.
   - *Statement*: state the exact condition and conclusion; move secondary constants and long subscript chains out of the main statement.
   - *Proof sketch*: `<= 5` short steps, pairing 1 plain causal sentence with 1 compact equation line per step. Move dense algebra, auxiliary constants, and edge-case counterexamples to the Appendix.
3. **Method section (`§3`)**: Tie each design element directly to the motivating bottleneck (and to `§4` when theorems exist):
   - Include a concise mapping table from bottleneck or theorem to method component when helpful.
   - Specify tensor dimensions, state initialization, core update, and training objective using **only the numbered equations actually needed**—if 1–2 equations express the mechanism cleanly, do not split simple projections, norms, or readouts into extra numbered equations to reach 4, and do not attach coined parenthetical titles to equations. Include self-contained Algorithm 1 pseudocode and complexity notes when helpful.

## Experiments and Limitations

1. **Tables matched to evidence**: Design tables around what the experiments actually test (typically a main matched-supervision and wall-clock comparison plus single-variable ablations, and optional mechanism probes). Do not force extra tables or a fixed table count when the evidence does not call for them.
2. **External citations and seed split**:
   - *Tier 1* (identical protocol/split/metric): cite official table numbers directly with `†`. *Tier 2* (same env, different protocol): contextual reference only, without bold superiority claims. *Tier 3* (controlled main comparison): retrain 3 seeds locally under matched recipes.
   - Keep **3-seed FP32 recipe-aligned results in Main Text** and **single-seed exploratory runs in Appendix**. Report denominators, paired 95% CIs, and any raw metric where a baseline wins without cherry-picking.
3. **Concrete failure boundaries in Limitations (`§7`)**: Group observed failure modes into clear operating boundaries (*out-of-radius initialization*, *residual-gate vs. ClampRMS gap*, *adaptive-covariance black-box search scope*) paired with testable follow-ups.

## Pre-Submission Checklist

- [ ] Do Abstract Sentence 1 and §1 Paragraph 1 tell a general ML reader why the problem matters, do Sentences 2–3 name the method directly, and are contributions stated as **What** rather than **How** (no module lists)?
- [ ] Do both `latex/sections_en/*.tex` and `latex/sections_zh/*.tex` contain zero plans, reruns, or stage words, zero internal tracking labels (`Card`, `Arm`, `W1–W7`, `PARTIAL`, repo paths), zero stray backticks on numbers/models, and pass `--submission-mode` with `0` violations?
- [ ] Does every theorem include brief intuition, a concise statement, and a `<=5`-step proof sketch with consistent notation, and does `§3 Method` use only the numbered equations needed without coined equation titles?
- [ ] Does every metric table and first prose mention carry `↑` / `↓`, with 3-seed Main Text evidence separated from single-seed Appendix exploration and subspace probes accompanied by random-direction references?
- [ ] Are negative or null comparisons and baseline advantages reported plainly with exact denominators?

## Prose and Translation Rules

1. Keep internal module lists out of the Abstract. Name the method and the supported capability there, and introduce individual gates or modules in Method.
2. Build causal flow through each paragraph. Read it aloud and revise runs of similarly short sentences and repeated openings.
3. Write Chinese drafts directly in natural academic phrasing from the claim and its evidence, then check the two drafts for claim parity. Avoid calques such as `记分反事实查询`, `对称排版`, `零点归零门控`, and `学得X`.

**Paragraph planning.** Before drafting, map the problem, the evidence for the bottleneck, the mechanism, and the supported result. For each paragraph, decide which claim it establishes, what evidence it needs, and how it leads to the next paragraph.

**Clarity check before compiling.** Run `check_sentence_clarity.py --submission-mode --strict-deai --draft-dir <paper-dir>`. Read each flagged passage in context and resolve violations before compilation. In default mode, the De-AI patterns and rhythm checks are advisories.

## Lead Writer and Reviewer Roles

The lead model owns the argument, framing, and manuscript prose, grounded in a matching [exemplars/](exemplars/index.md) card and its original passage. Workers handle counterexamples, Lean↔LaTeX checks, and bounded engineering or typesetting tasks with verifiable outputs. The lead model reads `lead_action_brief.md` for objective defects and §7 scope boundaries; raw worker commentary, scores, and prose suggestions stay outside the drafting context.

## Bilingual mechanical checklist

Enable `theory_gate` in each language's `paper_gate.json` for the structural checks, and run `paper_gate.py --compile` in the normal build.

- [ ] Keep the Abstract within 220 English words or 380 Han characters and at most six decimal or percentage values. Keep the exact Abstract–Introduction overlap below four distinct values with three or more decimal places.
- [ ] Give each configured `title_pillars` entry its required number of captioned Experiments tables.
- [ ] Remove harness-split and meta-outline wording. Limit each main-text table to 48 numeric cells and define shorthand such as `mode A1` near use.
- [ ] Keep Method-only symbols out of Setup. Refer to a displayed equation when both sections need it.
- [ ] Write only the numbered equations Method actually needs (1–2 is better than 4; `theory_gate` requires at least 1 and caps Method at 4 as an upper bound, never a target quota to fill), and put a math expression in every theorem, proposition, and lemma body. Register aliases and reserved roles. Typeset algorithm pseudocode in LaTeX.
- [ ] Maintain one active LaTeX source tree. Use `allowed_tex_trees` for intentionally retained trees and `single_tex_source: true` to check inside a paper directory.
