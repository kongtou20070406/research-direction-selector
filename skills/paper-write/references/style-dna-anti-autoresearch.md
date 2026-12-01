# Readability, Detail Placement, and Fact-Checked Rewriting

Use this guide when drafting or revising an Abstract, Introduction, Theory narrative, or Conclusion, especially when turning dense log-style notes into readable academic prose.

> **Scope note:** These checks cover readability and detail placement. They do **not** verify scientific positioning, baseline comparability, or theorem-to-code alignment — run the positioning check in `SKILL.md` first.

## 1. Abstract Length and Number Density in Published Papers

Measured from published source text (arXiv HTML / official PDFs) versus an overloaded log-style draft:

| Paper (Venue) | Abstract Words | Decimals in Abstract | Abstract Sentence Lengths (words) | Opening Move (Intro) |
| --- | :---: | :---: | --- | --- |
| **TD-MPC2** (ICLR 2024, `2310.16828`) | 124 | 0 | concise 20–30w range; integers only (`104`, `4`, `317M`, `80`) | Scaling trend → concrete single-task bottleneck |
| **VGGT** (CVPR 2025 Best Paper) | 147 | 0 | `[39, 23, 26, 26, 25, 8]` (8-word closer) | Classical geometry loop → direct prediction question |
| **1000-Layer SSL-RL** (NeurIPS 2025) | 162 | 0 | `[21, 24, 32, 34, 25, 16, 10]` (10-word closer) | Scaling gap between vision/NLP and RL |
| **DEQ** (NeurIPS 2019, `1909.01377`) | 181 | 0 | balanced; 1 integer metric (`88%` memory reduction) | How feedforward layers work → fixed-point observation |
| **Diffusion Policy** (RSS 2023, `2303.04137`) | 191 | 1 (`46.9%`) | clear 20–30w clauses; integers (`12`, `4`) | Supervised regression vs. multimodal robot actions |
| **What If / CWM** (`2611.24778`) | 287 | 0 | integer ranges only (`38–46%` → `86–96%`, `35–69%`) | Concrete boat and hidden-current example |
| *Overloaded Draft Example* | *217* | ***16*** | *`[18, 24, 26, 31, 59, 59]` (two 59w scorecards)* | *Abstract copy-pasted into Intro bullet 3 + `TBD`* |

**Advisory ranges (English):**
- **Abstract length:** 130–185 words (6–8 sentences).
- **Decimals in Abstract:** **0–1 typical, soft cap 3.** Avoid 4-decimal tables in prose (`0.8123 vs. 0.7410`). Round to percentages or clear ratios (`4x fewer rollouts`, `nearly 2x lower wall-clock latency`), or state regime comparisons directly.
- **Noun-stack ceiling:** At most **3 pre-modifiers** before a head noun in narrative prose (unpack 5–7 word stacks into clauses or Theorem blocks).

## 2. Detail Placement by Section

Drafts become hard to read when protocol details and multi-decimal scorecards are packed into the Abstract and Introduction:

| Section | Job | Allowed Evidence Density | Keep Out |
| --- | --- | --- | --- |
| **Abstract** | Concrete problem → core mechanism → 1–2 main outcomes. | 0–1 decimal (cap 3); rounded ratios, qualitative comparisons, key horizon/depth. | `strict IEEE FP32`, `three-seed`, `seed=42`, solver lists, 4-decimal scorecards, `TBD`. |
| **Introduction** | Concrete scenario first (method name later) → why existing approaches fail → main idea → 3 short, non-repetitive contributions (<= 2 lines each). | Conceptual mechanism, benchmark names, at most 1–2 summary stats not repeated verbatim from the Abstract. | Copy-pasting Abstract decimals; stacked parenthetical disclaimers inside contribution bullets; listing 20 baseline names; `TBD`. |
| **Method & Theory** | 1–2 plain intuition sentences first, then concise math. Put exact conditions inside `Theorem` / `Assumption` environments. | Only the equations needed (`<= 5` active symbols per theorem); short proof sketch. | Packing 6-adjective scope caveats into narrative prose (state exact algorithm/covariance assumptions inside the formal statement). |
| **Experiments** | Full quantitative comparisons, ablations, and protocol details. | Exact decimals, precision/seed/budget specs, paired bootstrap CIs, $p$-values, and `TBD` table cells (only if pending). | Long paragraphs that re-read every cell of a table instead of stating what each comparison shows. |
| **Conclusion** | Brief synthesis + concrete scope and limitations. | <= 2 numbers total; observed failure regimes and modeling assumptions. | Repeating the Abstract or re-listing Tables 3 and 4. |

## 3. Nine Readability Checks

1. **Abstract Decimal Cap:** Count `\d+\.\d+` in the Abstract. Aim for `<= 3` (typical `0–1`); avoid 4-decimal numbers (`0.xxxx`).
2. **No Protocol Tags in Abstract:** Keep `FP32`, `IEEE`, `three-seed`, `seed=`, `TBD`, and multi-hyphenated solver tags out of the Abstract.
3. **No Intro–Abstract Copy-Paste:** Do not repeat 4-decimal metrics or baseline lists verbatim between the Abstract and Introduction contributions.
4. **Noun-Stack Limit:** Unpack sequences of `>= 4` stacked modifiers before a noun (e.g., `strict IEEE FP32 three-seed equal-observation evaluation`) into a clause or move them to §5 Experiments.
5. **Concrete Scenario Before Jargon:** Open the Introduction with the problem setting before naming the architecture or parameter count.
6. **Keep Formal Conditions in Formal Blocks:** Avoid crowding a prose sentence with long parenthetical hedges; state the mechanism plainly in prose and put exact formal hypotheses in the Theorem block and §7 Limitations.
7. **No Workflow Leakage:** Never write `TBD`, `rebuttal`, `rerun`, `card`, `stage`, or `verification protocol` in Abstract, Introduction, or Conclusion prose.
8. **Causal Transitions:** Avoid mechanical `First... Second... Third...` lists of disconnected numbers; connect paragraphs through `observation → mechanism → consequence`.
9. **Concise Conclusion:** Keep the Conclusion to `<= 2` numbers and close on the main finding and its limits rather than summarizing every table.

Sentence-length diagnostics live in one place, the paper-write `SKILL.md` Draft rules; this guide adds no second ruler.

## 4. Before vs. After Examples

### Example 1 — Abstract Outcomes
- **Before (protocol and 4-decimal dump):**
  > Under strict IEEE FP32 three-seed evaluation on 4-step ContactPush, ModelX outperforms a 5.2M equal-observation transformer across pre-query ($0.6120$ vs.\ $0.5710$), endpoint ($0.6140$ vs.\ $0.5580$), and dense ($0.6230$ vs.\ $0.5810$) masks, and in real-simulator planning against 20 baselines ranks first on 2D Drift ($0.1960$) while HighDOF ($D=80$) evaluation is **TBD**.
- **After (concise summary, 0 decimals):**
  > On multi-step contact dynamics in ContactPush, ModelX outperforms larger matched-observation transformers across sparse and dense observation masks while remaining stable across extended unrolls. In real-simulator control, eight recurrent refinements match or surpass same-supervision baselines at lower wall-clock CPU latency.

### Example 2 — Theory Narrative Prose
- **Before (assumptions crowded into one sentence):**
  > Proposition 2 contrasts assumed dimension-independent contraction inside a bounded residual band against an $\Omega(D\log(d_0/\varepsilon))$ lower bound for fixed-covariance isotropic unweighted elite-mean samplers.
- **After (intuition in prose, exact assumptions in Proposition 2):**
  > Proposition~\ref{prop:2} characterizes when a contractive learned update reaches tolerance $\varepsilon$ in $O(\log(d_0/\varepsilon))$ steps, and contrasts this regime with the $\Omega(D\log(d_0/\varepsilon))$ sample complexity established for fixed-covariance isotropic elite-mean search (with exact contraction and sampler assumptions stated in §\ref{sec:4}).

## 5. Rewriting from a Fact List

Editing an overloaded draft sentence-by-sentence often preserves a cluttered structure. Instead, rewrite in three steps:
- **Step 1 — Extract verified facts (`FACT_LEDGER.md`):** Collect verified metrics, paired CIs, ablations, exact theorem hypotheses, and pending `TBD` boundaries from authoritative JSONs into a read-only fact list.
- **Step 2 — Draft fresh prose:** Set the old narrative sections (`Abstract`, `Introduction`, `Discussion & Limitations`, and prose paragraphs of `Method`/`Experiments`) aside, and write directly from `FACT_LEDGER.md`, these guidelines, and one exemplar passage.
- **Step 3 — Verify against the fact list and compile:** Check every number, comparison direction, and scope caveat against `FACT_LEDGER.md`, then run `check_sentence_clarity.py --submission-mode --strict-deai` and `paper_gate.py --compile`.

## 6. Chinese Drafting Guidelines

Draft Chinese sections directly from `FACT_LEDGER.md` and the scientific argument rather than translating English sentences clause-by-clause:
1. **Avoid parenthetical number lists:** Keep 4-decimal comparisons in §5 tables and write clear Chinese sentences in the Abstract and Introduction.
2. **Unpack English pre-modifier chains:** Turn stacked English modifiers into natural Chinese verb or clause phrases, and leave `FP32` / seed details in §5 rather than the Abstract.
3. **Natural phrasing without calques:** Write Chinese the way a researcher would explain the argument aloud; break up long `的` chains, and never place `TBD` inside Chinese Abstract, Introduction, or Conclusion sentences.
