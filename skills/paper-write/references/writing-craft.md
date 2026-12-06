# Manuscript Writing Craft

Craft guide for ICML/NeurIPS/ICLR papers in standalone English and Chinese.

## 1. Pre-Writing Check

- **Lock one central question**: State the single question the paper resolves. Abstract and the 3 Introduction contributions must form one 3-step causal chain (*1. why standard metrics/splits mislead -> 2. what the corrected test/mechanism reveals -> 3. where it holds and how to close the gap*) — never three disconnected drawers.
- **Stakes before math**: Open with why existing methods or metrics fail before introducing symbols or equations.
- **Finding vs. Method**: Match framing to substance. When the value is a counterintuitive empirical finding (e.g., a simple model beating specialized architectures once leakage is removed), frame it as a finding rather than forcing a `"We propose Method-X"` wrapper.
- **Accurate pitch (`Claim == Evidence`)**: State verified strength without inflating (`Claim > Evidence`) or underselling (`Claim < Evidence`, e.g., calling 3-seed wins *"exploratory"* or an *"implementation trick"*). State cross-zero 95% CIs plainly without directional win claims.

## 2. Section-by-Section Craft

Order: `Abstract -> §1 Introduction -> §2 Setup -> §3 Method -> [§4 Theory] -> Experiments -> Related Work -> Discussion & Limitations -> Conclusion -> Appendix`.

- **Abstract (~150–200 words)**: (1) problem & bottleneck, (2) plain-language mechanism or discovery (concrete inputs/outputs, not internal module names), (3) 2–3 headline wins vs. strongest matched baseline with round anchors (`>90%`, `62%`, `4x`, `+2.1 pp`). Zero 4-decimal walls, nested parentheticals, or workflow labels (`Card N`, `Arm N`, `will be rerun`, `locally archived`). Close on your contribution, never a rival ad.
- **Introduction**: Failure -> structural cause -> plain-language mechanism before equations -> **3 falsifiable What-contributions** (`<= 2` sentences each, round anchors only). Keep 4-decimal tables, 95% CIs, and subset splits in Experiments.
- **Setup & Method**: One symbol per meaning across main text and Appendix; define steps in prose before equations and separate intermediate features from outputs. Keep only **1–2 numbered equations**, with no coined parenthetical titles. Specify shapes, init, update rule, and loss.
- **Optional Theory**: 1–2 sentences of intuition, formal statement (`<= 5` active symbols, linked to a prior bound), and `<= 5`-step proof sketch; move dense algebra to Appendix. Omit for purely empirical papers.
- **Experiments**: Matched **3-seed IEEE FP32** runs in Main Text (1-seed screens in Appendix). Mark metrics `↑`/`↓` in tables and first mention; report denominators, paired 95% CIs, and baseline wins honestly. Cite external numbers by tier (exact match `†`; different protocol as background only, never bolded head-to-head; retrain headline rivals locally). State protocol specs (`IEEE FP32`, seeds, solvers) **once** in Setup.
- **Limitations & Conclusion**: Put operating boundaries and failure modes in **one home** (§7 Limitations) — never scatter caveats into Abstract, Conclusion, or Fig. 1 captions. Keep Conclusion brief with round anchors.

## 3. Direct Sentences & Independent Chinese Prose

- One idea per sentence (12–22 EN words / 15–28 Han chars; `<= 3` pre-modifiers), subject and verb upfront, no backticks around numbers, hyperparameters, or model names.
- Draft `latex/sections_en/` and `latex/sections_zh/` **independently** from verified facts:

| Translationese / Calque (Avoid) | Natural Academic Chinese (Write) |
| --- | --- |
| `学得表征` / `学得权重` | `表征` / `训练得到的权重` |
| `零点门控机制` / `一个用于稳定训练的新颖架构` | `残差为零时停止更新的门控` / `引入……以稳定训练` |
| `为了在保持精度的同时降低长程误差，我们提出了……` | `我们提出……，在保持精度的同时抑制长程误差。` |
| `在被测试的检查点上，该方法展现出具有竞争力的性能` | `该方法在三个基准上均超过强基线（平均 +2.4%）` |
| `这主要归因于其所具备的全局感受野特性` | `这是因为每步都能直接聚合远距离上下文` |

## 4. Before / After Examples

**A. Abstract De-Stuffing (4-decimal wall -> stakes + magnitude anchors)**
- *Before*:
  > To address long-horizon drift, we propose DualGate-AlignNet (DGAN) combining RMS-Mod, OrthoProj, and ZeroCancel. In pure IEEE FP32 across 3 seeds, DGAN reaches NSE 0.8142 (95% CI [0.8091, 0.8193]) vs ConvLSTM 0.7418 (95% CI [0.7340, 0.7496]) on Basin-A and 0.7831 vs 0.6104 at T=128 (trailing Solver-X by 0.0112 on short-horizon Basin-B, locally archived).
- *After*:
  > Learned flood forecasters degrade over multi-week rollouts as small per-step errors compound under sparse observations. We trace this drift to nonzero residual updates at equilibrium and introduce a shared recurrent cell whose updates vanish at zero residual. Across three river basins, this constraint cuts 128-day error by 44% over ConvLSTM and matches physics solvers at 10x lower runtime.

**B. Finding vs. Forced Method Wrapper & 3-Step Causal Chain**
- *Before*:
  > We propose CleanMLP, a simple architecture that outperforms complex graph models. Our contributions are: (1) a new split protocol, (2) CleanMLP, and (3) a list of failure cases.
- *After*:
  > Standard temporal benchmarks leak future covariates across splits, inflating graph models. Once leakage is removed, a two-layer MLP matches or beats four specialized graph architectures across five datasets. We (1) diagnose why standard splits reward shortcuts, (2) show on clean splits that simple mixing captures >90% of achievable accuracy at 4x lower cost, and (3) identify the high-order regime where message passing still helps.

**C. Neutral Trade-Off vs. Apologetic Hedging**
- *Before*:
  > Although our exploratory prototype trails Baseline-B by 0.074 dB on single-frame denoising (and requires full-frame inputs, see §7), it achieves competitive efficiency in our tested checkpoints.
- *After*:
  > Across three seeds, the model uses 49% fewer MACs at 256x256 while remaining about 0.07 dB below Baseline-B (Table 2; input-size requirements in §7).

**D. Intuition Before Equation & Natural Flow (EN + ZH)**
- *Before (EN)*:
  > We define the Equilibrium-Preserving Update Equation (Eq. 1): $h_{k+1} = h_k + \gamma (g(h_k, r_k) - g(h_k, 0))$.
- *After (EN)*:
  > Repeated updates drift whenever the transition map is nonzero at equilibrium. Subtracting the zero-residual offset fixes every converged state: $h_{k+1} = h_k + \gamma\,[g(h_k, r_k) - g(h_k, 0)]$.
- *Before (ZH calque)*:
  > 为了避免已收敛状态在重复更新中产生漂移，我们定义平衡保持更新方程如下，通过减去零残差偏置来确保其不动点性质。
- *After (Natural ZH)*:
  > 只要转移映射在零残差处非零，多步迭代就会把已收敛状态推离不动点。为此，每步先减去零残差偏置：$h_{k+1} = h_k + \gamma\,[g(h_k, r_k) - g(h_k, 0)]$。

## Calm Revision Discipline

- **Cap at 2 review rounds** (`Draft -> Round 1 -> Round 2 -> Freeze`). Fix factual/math errors, missing evidence, and clarity blockers; ignore nitpicks that shrink verified claims below tables.
- **Delete audit scars**: Cut bookkeeping phrases (`locally archived`, `Card N`, `will be rerun`), state protocol specs once in Setup, put per-sample outliers in Appendix, and keep scope limits in §7 Limitations.
- **Keep load-bearing anchors**: Keep speed/accuracy trade-offs together, retain resolution qualifiers (`at 256x256`), and check rounded prose against exact table cells (`0.074` -> `about 0.07 below`, never `within 0.07`).
- **Sync EN + ZH in one pass**, then run a **30-second cold-read** on Pages 1–2:
  1. Can a hurried reviewer state the central question and core finding/mechanism in one sentence after Page 1?
  2. Do Abstract and 3 Intro contributions form one causal chain free of 4-decimal walls and nested parentheticals?
  3. Does every headline claim match tables and theorems (`Claim == Evidence`)?
  4. Are protocol specs once in Setup and scope limits once in Limitations, with zero workflow leakage?
