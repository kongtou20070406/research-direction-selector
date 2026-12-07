# Manuscript Writing Craft

Craft guide for ICML/NeurIPS/ICLR papers in standalone English and Chinese.

## 1. Paper Shapes, Openings & Pre-Writing Pitch

Match framing to evidence — never force a `"We propose Method-X"` wrapper onto an empirical finding or invent a strawman opponent (when nobody stated a widespread belief, cite a verifiable count of current practice):

| Paper Shape | Real Opening (no strawman) | 3-Step Causal Chain | What Counts as Separated |
| --- | --- | --- | --- |
| Discovery | Quoted belief, anomaly, or tension | Phenomenon -> causal control -> boundary | Exceeds 95% CI & beats rival control |
| Discovery + Fix | Broken setup / anomaly | Phenomenon -> mechanism -> fix testing cause | Fix removes effect on same models |
| Method | Tension or shared prior root cause | Failure case -> key idea -> matched-budget win | Beats tuned baseline + component ablation |
| Benchmark / Dataset | What current metrics miss | Measurement gap -> validated metric -> new ranking | Construct validity & model spread |
| Theory | Open question or tension | Precise question -> bound & tightness -> consequence | Tight example + checked assumptions |
| Negative Result | Who expects the effect | Reasonable prior -> powered estimate -> ruled-out region | Equivalence bound / tight null |
| Systems | Bottleneck on realistic workload | Measured bottleneck -> design -> end-to-end gain | Speed/cost gain + component attribution |

- **One question, accurate pitch (`Claim == Evidence`)**: State stakes before math; neither inflate (`Claim > Evidence`) nor undersell 3-seed wins (`Claim < Evidence`). State cross-zero 95% CIs plainly as null.
- **Gate 1 (2-min Human Pitch Check)**: Before drafting the full body, run `rds pitch [--image fig1.png]` (`review_panel.py --mode pitch`) on Title + Abstract + Fig. 1 and compare the Lead's 5-sentence plain-language summary in chat against the reviewer's `plain_essence`. If they describe different findings or flag `exhibit_gaps`, fix experiments/spine first.

## 2. Section-by-Section Craft

Order: `Abstract -> §1 Introduction -> §2 Setup -> §3 Method -> [§4 Theory] -> Experiments -> Related Work -> Discussion & Limitations -> Conclusion -> Appendix`.

- **Abstract (~150–200w)**: (1) problem & bottleneck, (2) plain-language mechanism/discovery, (3) 2–3 round headline anchors (`>90%`, `62%`, `4x`). Zero 4-decimal walls, nested brackets, or workflow labels (`Card N`, `locally archived`). Close on your contribution.
- **Title (Clinical Guardrail)**: Use plain, clinical nouns naming the load-bearing objects and domain anchor (e.g., *Shared Drift and One-Step Forward Calibration in Counterfactual World Models*); avoid promotional or overbroad framing (`Beyond`, `Towards`, `Rethinking`, `Suffices`) that creates a promise-vs-evidence gap.
- **Introduction**: Real opening -> structural cause -> mechanism before math -> **3 falsifiable contributions chained as a 3-step causal answer to one question** (`<= 2` sentences each, round anchors only): open each bullet with the concrete decision/domain consequence (*"So what?" before algebra*, never a bare math operation name), never list 3 disconnected drawers, and keep 4-decimal tables and 95% CIs in Experiments.
- **Setup, Method & Optional Theory**: One symbol per meaning; prose before equations; keep **1–2 numbered equations** without coined parenthetical titles. Theory: 1–2 sentences of intuition, `<= 5` active symbols, `<= 5`-step sketch (omit for purely empirical papers).
- **Experiments & Limitations**: Matched **3-seed IEEE FP32** in Main Text; mark `↑`/`↓`, denominators, paired 95% CIs, and honest baseline wins. State protocol specs **once** in Setup and scope limits **once** in §7 Limitations — never scatter caveats into Abstract, Conclusion, or captions.

## 3. Direct Sentences & Independent Chinese Prose

One idea per sentence (12–22 EN words / 15–28 Han chars), subject & verb upfront, no backticks around numbers or model names. Draft `sections_en/` and `sections_zh/` **independently**:

| Translationese (Avoid) | Natural Academic Chinese (Write) |
| --- | --- |
| `学得表征` / `学得权重` | `表征` / `训练得到的权重` |
| `零点门控机制` / `用于稳定训练的新颖架构` | `残差为零时停止更新的门控` / `引入……以稳定训练` |
| `在被测试的检查点上展现出具有竞争力的性能` | `该方法在三个基准上均超过强基线（平均 +2.4%）` |
| `这主要归因于其所具备的全局感受野特性` | `这是因为每步都能直接聚合远距离上下文` |

## 4. Before / After Examples

**A. Abstract De-Stuffing (4-decimal wall -> stakes + magnitude anchors)**
- *Before*: `We propose DGAN combining RMS-Mod, OrthoProj, and ZeroCancel. In pure FP32 across 3 seeds, DGAN reaches NSE 0.8142 (95% CI [0.8091, 0.8193]) vs ConvLSTM 0.7418 at T=128 (trailing Solver-X by 0.0112, locally archived).`
- *After*: `Learned flood forecasters drift over multi-week rollouts as per-step errors compound. We trace this drift to nonzero equilibrium updates and introduce a shared cell whose updates vanish at zero residual. Across three basins, this cuts 128-day error by 44% over ConvLSTM and matches physics solvers at 10x lower runtime.`

**B. Finding vs. Forced Wrapper & Intuition Before Math**
- *Before*: `We propose CleanMLP. Contributions: (1) split, (2) CleanMLP, (3) failures. We define Eq. 1 (Equilibrium Update): $h_{k+1} = h_k + \gamma (g(h_k, r_k) - g(h_k, 0))$.`
- *After*: `Standard splits leak future covariates, inflating graph models; once cleaned, a two-layer MLP captures >90% of achievable accuracy at 4x lower cost. Subtracting the zero-residual offset fixes every converged state: $h_{k+1} = h_k + \gamma\,[g(h_k, r_k) - g(h_k, 0)]$.`

**C. Neutral Trade-Off vs. Apologetic Hedging**
- *Before*: `Although our exploratory prototype trails Baseline-B by 0.074 dB on single-frame denoising (requiring full frames, see §7), it stays competitive.`
- *After*: `Across three seeds, the model uses 49% fewer MACs at 256x256 while remaining about 0.07 dB below Baseline-B (Table 2; input limits in §7).`

## Calm Revision Discipline

- **Three Human-in-the-Loop Gates (max 2 review rounds)**:
  1. **Gate 1 (Pitch)**: `review_panel.py --mode pitch` + Lead vs. reviewer `plain_essence` check before drafting full body.
  2. **Gate 2 (Evidence vs. Prose Triage)**: After `review_panel.py`, human decides which Bucket A (`[EVIDENCE]`) items return to `research-gate` (freeze prose while running experiments) vs. which Bucket B (`[STORY/PROSE]`) items proceed to polish. Never answer missing controls by stapling caveats.
  3. **Gate 3 (Polish Lock & Pairwise Check)**: After pure polish, run `paper_gate.py --polish-diff <git_ref>` (0 drift in tables/math/cites/unexplained numbers) and `review_panel.py --compare <old>` (random `DRAFT A/B` + `soundness_regression`); human decides keep, partial revert, or freeze (never auto `git reset`).
- **Delete audit scars & keep load-bearing anchors**: Cut `locally archived` / `Card N`; verify rounded prose vs. tables (`0.074` -> `about 0.07 below`, never `within 0.07`); sync EN + ZH, then run a **30-second Page 1–2 cold-read** (central question, 3-step chain, `Claim == Evidence`, zero workflow leaks).
