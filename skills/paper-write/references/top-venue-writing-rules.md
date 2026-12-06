# Manuscript Writing Guidelines

Practical writing guidelines for ML conference manuscripts (ICML, NeurIPS, ICLR).

## Clear, Direct Sentences

Keep prose direct and scannable (checked mechanically by `scripts/check_sentence_clarity.py`):

- **One idea per sentence**: Aim for 12–22 English words (soft 25, max 35) and 15–28 Han characters (soft 42, max 60); cap pre-modifiers before a head noun at `<= 3` words (unpack 4+ modifier stacks into clauses or formal blocks).
- **Subject and verb upfront**: Avoid long front-loaded clauses (*"In order to..., while avoiding..., our method..."*). State what happens first; put numbers or caveats in the next sentence.
- **No rhetorical questions or jargon inflation**: Motivate directly from *Problem -> Existing Methods & Trade-Off -> Proposed Method -> Takeaway*. Never attach coined parenthetical titles to ordinary equations.
- **Standalone modular EN + ZH drafts**: Write `latex/sections_en/00..08.tex` and `latex/sections_zh/00..08.tex` independently from verified facts (natural academic Chinese, avoiding calques such as `学得表征`, `零点门控机制`, `学得X`), included by `main_en.tex` and `main_zh.tex`.
- **Typography and metric arrows**: Never wrap plain numbers, hyperparameters, or model names in Markdown backticks in manuscript prose. Mark every metric in tables and on first prose mention with `↑` or `↓`.

## Zero Workflow Leakage & Single Canonical Homes

- **Write as if every reported run is finished**: Never write internal schedules, stage labels, or self-deprecating tags (*"will be rerun"*, *"early exploratory runs"*, *"exploratory ranking"*, *"单种子探索性实验"*). Report measured results in present or past tense; leave missing cells `TBD`.
- **Keep internal project labels out**: Never write proposition codes (`H1`, `P4`), card IDs (`Card 004`), arm names (`Arm 3`), audit verdicts (`PASS`, `PARTIAL`, `locally archived`), or repo paths (`experiments/...`).
- **Place protocol details once**: Keep `IEEE FP32`, `three-seed`, `seed=`, solver lists, and 4-decimal scorecards in Setup (`§5`), per-sample extremes in Appendix, and operating boundaries in Limitations (`§7`)—never in the Abstract, Introduction bullets, Conclusion opening, or Fig. 1 caption.

## Abstract & Introduction Structure

Open the Abstract (~150–200 words; typically `0–2` rounded numbers/ratios) directly in active voice:
1. **Problem and bottleneck (1 sentence)**: Why the problem matters and what stops existing methods.
2. **Method and capability (1–2 sentences)**: Name the method and state **What** capability it provides (keep internal module lists for Method).
3. **Mechanism or formal property (1 sentence, optional)**: Include a formal guarantee only when backed by a verified theorem.
4. **Main result and scope (1–2 sentences)**: Give the headline matched comparison up to the full verified ceiling (`Claim == Evidence`); state cross-zero 95% CIs plainly without directional win claims, and close on your contribution rather than advertising a baseline.

In the **Introduction**: (1) open with a concrete problem setting before symbols or parameter counts, (2) give empirical/geometric evidence that prior failure is structural, (3) explain the mechanism in plain terms before equations, and (4) list 3 concise, falsifiable **What**-oriented contributions without copy-pasting Abstract decimals.

## Section Order, Method, Theory, and Experiments

Follow standard conference order: `Abstract -> §1 Introduction -> §2 Setup -> §3 Method -> [Optional §4 Theory] -> Experiments -> Related Work -> Discussion & Limitations -> Appendix`.

1. **Notation (`§2`) & Method (`§3`)**: Assign one symbol per meaning across all sections. Specify tensor shapes, initialization, core update, and training loss using **only the numbered equations actually needed** (1–2 equations beat 4; `theory_gate.py` enforces `<= 4` as a ceiling, not a quota).
2. **Theorems (when included)**: Give 1–2 sentences of intuition, a clean formal statement (`<= 5` active symbols), and a `<= 5`-step proof sketch; move dense algebra and auxiliary constants to the Appendix.
3. **Experiments & Limitations**:
   - *External citation tiers*: **Tier 1** (identical split/window/metric) cited directly with `†`; **Tier 2** (same env, different protocol) background reference only, never bolded head-to-head; **Tier 3** (headline comparison) retrained locally across 3 seeds in IEEE FP32.
   - Keep **3-seed FP32 matched runs in Main Text** and **1-seed screens in Appendix**, reporting denominators, paired 95% CIs, and any metric where a baseline wins without cherry-picking. State concrete failure boundaries in Limitations (`§7`).
4. **Rewriting overloaded drafts**: Extract verified metrics, CIs, and theorem premises from `RESULTS.json` into a read-only fact list, draft fresh prose alongside at most 1 card from [exemplars/](exemplars/index.md), and run `verify_manuscript_formal.py`, `check_sentence_clarity.py --submission-mode --strict-deai`, and `paper_gate.py --milestone --fix`.
