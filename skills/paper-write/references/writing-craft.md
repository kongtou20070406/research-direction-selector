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
- **Gate 1 (Pitch)**: Run `rds pitch [--author-claim "..."] [--image fig1.png]` inside an isolated temp dir before drafting the body; if `claim_alignment_warning` fires or `exhibit_gaps` remain, fix experiments/spine first.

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

**D. Amplify-First vs. Defensive Dilution**
- *Before*: `We present a lightweight recurrent tweak. Restricted to synthetic chains (see §7), preliminary 3-seed checks beat baselines (Appendix Table 4).`
- *After*: `Residual loops freeze beyond depth 4; removing input-echo lifts unseen 10-hop accuracy from 9.4% to 100% across 3 seeds (Fig. 1, Table 1; limits in §7).`

## Calm Revision Discipline

- **Amplify-First (`拉长板先于消短板`)**: Before patching minor defects, (1) promote `buried_assets` (Appendix -> Fig. 1/Table 1), (2) sharpen causal contrast against prior failures, and (3) block defensive dilution (quarantine limits in §7; Gate 3 `revert_contribution_dilution` rejects watered-down drafts).
- **Three Human Gates (max 2 rounds)**: (1) **Pitch**: `rds pitch --author-claim "..."` (`memorable_hook`/`strongest_angle`); (2) **Review & Code Audit**: `rds review --mode code-audit --code <dir> --with-paper` before freezing `RESULTS.json`, then `rds review` (`rw_sha256`), triaging `amplify_moves` + `[EVIDENCE]` vs. `[STORY/PROSE]` (`--stage science` blocks unbacked caveats); (3) **Stage Lock & 3->5 Ratchet**: `rds verify --stage language` + `rds review --compare [old]` (`wins - losses >= 2`, blocks soundness/dilution regressions, salience/simplicity tie-break at 5; human decides).
- **Statistical selection hygiene**: Delete knobs/ablations only by paired-difference 95% CIs (same items & seeds), and confirm any swept headline once on held-out data or fresh seeds before freezing tables.
- **Delete audit scars & keep load-bearing anchors**: Cut `locally archived` / `Card N`; verify rounded prose vs. tables (`0.074` -> `about 0.07 below`, never `within 0.07`); sync EN + ZH, then run a **30-second Page 1–2 cold-read** (central question, 3-step chain, `Claim == Evidence`, zero workflow leaks).
