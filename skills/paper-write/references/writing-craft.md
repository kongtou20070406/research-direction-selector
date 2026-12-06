# Manuscript Writing Craft

Practical craft guide for top-venue ML/AI papers (ICML, NeurIPS, ICLR) in standalone English and Chinese.

## 1. Pre-Writing Check

- **Lock one central question**: Before drafting, write down the single question the paper resolves. The Abstract and the Introduction's 3 contributions must form one 3-step causal chain answering it (e.g., *1. why standard metrics or splits mislead -> 2. what the corrected test or mechanism reveals -> 3. where it holds and how to close the gap*) — never three disconnected drawers (one metric, one method, one pile of caveats).
- **Stakes before math**: Open with the concrete scientific or practical consequence — why existing metrics or methods fail — before introducing symbols, operators, or equations.
- **Finding vs. Method**: Match framing to substance. When the core value is a counterintuitive empirical finding (e.g., a simple model outperforming specialized architectures once evaluation leakage is removed), frame it as a finding instead of forcing a `"We propose Method-X"` wrapper that shrinks the insight.
- **Accurate pitch (`Claim == Evidence`)**: State the full verified strength of tables and theorems without inflating (`Claim > Evidence`) and without apologetic underselling (`Claim < Evidence`, e.g., calling 3-seed matched wins *"exploratory"* or downgrading a proven mechanism to an *"implementation trick"*). State cross-zero 95% CIs plainly without directional win claims.

## 2. Section-by-Section Craft

Follow standard venue order: `Abstract -> §1 Introduction -> §2 Setup -> §3 Method -> [Optional §4 Theory] -> Experiments -> Related Work -> Discussion & Limitations -> Conclusion -> Appendix`.

- **Abstract (~150–200 words)**: State (1) concrete problem and structural bottleneck, (2) plain-language mechanism or core discovery (name concrete inputs and outputs rather than listing internal module names), and (3) 2–3 headline comparisons against the strongest matched baseline using memorable magnitude anchors (`>90%`, `62%`, `4x`, `+2.1 pp`). Zero 4-decimal walls, nested parentheticals, or internal workflow labels (`Card N`, `Arm N`, `will be rerun`, `locally archived`). Close on your contribution, never a rival advertisement.
- **Introduction**: Concrete failure -> structural reason (trace a computational dependency directly to its consequence) -> plain-language mechanism before equations -> **3 falsifiable What-contributions**, each `<= 2` sentences with round magnitude anchors only. Leave 4-decimal tables, 95% CIs, and per-subset breakdowns to Experiments.
- **Setup & Method**: Assign one symbol per meaning across main text and Appendix; define each operation in prose before equations and keep intermediate features distinct from final outputs. Use only the **1–2 numbered equations** actually needed, and never attach coined parenthetical titles to ordinary equations. Specify tensor shapes, initialization, update rule, and training loss cleanly.
- **Optional Theory**: Give 1–2 sentences of intuition, a clean formal statement (`<= 5` active symbols, explaining which prior bound makes it consequential), and a `<= 5`-step proof sketch; move dense algebra to the Appendix. Omit this section for purely empirical papers.
- **Experiments**: Keep matched **3-seed IEEE FP32** runs in Main Text and 1-seed screens in Appendix. Mark every metric with `↑`/`↓` in tables and on first prose mention; report denominators, paired 95% CIs, and metrics where a baseline wins without cherry-picking. Cite external results cleanly by protocol tier (exact matched protocol with `†`; different protocol as background only, never bolded head-to-head; headline comparisons retrained locally). State protocol specs (`IEEE FP32`, seeds, solver list) **once** in Setup; avoid self-coined protocol jargon.
- **Limitations & Conclusion**: Give operating boundaries, failure modes, and scope caveats **one canonical home** in Limitations (§7) — never scatter disclaimers into Abstract closings, Conclusion openings, or Fig. 1 captions. Keep Conclusion short, using round magnitude anchors rather than re-pasting 4-decimal tables.

## 3. Direct Sentences & Independent Chinese Prose

- Keep one idea per sentence (target 12–22 EN words / 15–28 Han characters; `<= 3` pre-modifiers before a head noun), put subject and main verb upfront, and never wrap numbers, hyperparameters, or model names in backticks.
- Draft `latex/sections_en/` and `latex/sections_zh/` **independently** from verified facts so Chinese reads like native academic prose rather than calqued English:

| Translationese / Calque (Avoid) | Natural Academic Chinese (Write) |
| --- | --- |
| `学得表征` / `学得权重` | `表征` / `训练得到的权重` |
| `零点门控机制` / `一个用于稳定训练的新颖架构` | `残差为零时停止更新的门控` / `引入……以稳定训练` |
| `为了在保持精度的同时降低长程误差，我们提出了……` | `我们提出……，在保持精度的同时抑制长程误差。` |
| `在被测试的检查点上，该方法展现出具有竞争力的性能` | `该方法在三个基准上均超过强基线（平均 +2.4%）` |
| `这主要归因于其所具备的全局感受野特性` | `这是因为每步都能直接聚合远距离上下文` |

## 4. Before / After Examples

**A. Abstract De-Stuffing (4-decimal wall & module dump -> stakes + magnitude anchors)**
- *Before*:
  > To address long-horizon drift, we propose DualGate-AlignNet (DGAN) combining RMS-Mod, OrthoProj, and ZeroCancel. In pure IEEE FP32 across 3 seeds, DGAN reaches NSE 0.8142 (95% CI [0.8091, 0.8193]) vs ConvLSTM 0.7418 (95% CI [0.7340, 0.7496]) on Basin-A and 0.7831 vs 0.6104 at T=128 (trailing Solver-X by 0.0112 on short-horizon Basin-B, locally archived).
- *After*:
  > Learned flood forecasters degrade sharply over multi-week rollouts because small per-step errors compound under sparse observations. We trace this drift to nonzero residual updates at equilibrium and introduce a shared recurrent cell whose updates vanish at zero residual. Across three river basins, this single constraint cuts 128-day rollout error by 44% over ConvLSTM and matches physics-based solvers at 10x lower runtime.

**B. Finding vs. Forced Method Wrapper & 3-Step Causal Chain**
- *Before*:
  > We propose CleanMLP, a simple architecture that outperforms complex graph models. Our contributions are: (1) a new split protocol, (2) CleanMLP, and (3) a list of failure cases.
- *After*:
  > Standard temporal benchmarks leak future covariates across splits, inflating complex graph models. Once leakage is removed, a two-layer MLP matches or outperforms four specialized graph architectures across five datasets. We (1) diagnose why standard splits reward shortcut features, (2) show on leakage-free splits that simple feature mixing captures >90% of achievable accuracy at 4x lower cost, and (3) identify the high-order interaction regime where message passing still helps.

**C. Neutral Trade-Off vs. Apologetic Hedging**
- *Before*:
  > Although our exploratory prototype trails Baseline-B by 0.074 dB on single-frame denoising (and requires full-frame inputs, see §7), it achieves competitive efficiency in our tested checkpoints.
- *After*:
  > Across three seeds, the model uses 49% fewer MACs at 256x256 while remaining about 0.07 dB below Baseline-B (Table 2; input-size requirements are discussed in §7).

**D. Intuition Before Equation & Natural Causal Flow (EN + ZH)**
- *Before (EN)*:
  > We define the Equilibrium-Preserving Update Equation (Eq. 1): $h_{k+1} = h_k + \gamma (g(h_k, r_k) - g(h_k, 0))$.
- *After (EN)*:
  > Repeated updates drift whenever the transition map is nonzero at equilibrium. Subtracting the zero-residual offset fixes every converged state before applying the step: $h_{k+1} = h_k + \gamma\,[g(h_k, r_k) - g(h_k, 0)]$.
- *Before (ZH calque)*:
  > 为了避免已收敛状态在重复更新中产生漂移，我们定义平衡保持更新方程如下，通过减去零残差偏置来确保其不动点性质。
- *After (Natural ZH)*:
  > 只要转移映射在零残差处非零，多步迭代就会把已收敛状态推离不动点。为此，每步更新先减去零残差偏置：$h_{k+1} = h_k + \gamma\,[g(h_k, r_k) - g(h_k, 0)]$。

## Calm Revision Discipline

- **Cap at 2 review rounds** (`Draft -> Round 1 -> Round 2 -> Freeze`). Fix factual or math errors, missing evidence, and real clarity blockers; ignore nitpicks that shrink verified claims below the tables.
- **Delete audit scars instead of stapling caveats**: Remove bookkeeping phrases (`locally archived`, `Card N`, `will be rerun`), state protocol specs once in Setup, move per-sample outliers to Appendix tables, and keep operating boundaries in §7 Limitations.
- **Keep load-bearing anchors**: Keep speed/accuracy trade-offs in the same paragraph, keep resolution qualifiers on superlinear ops (`at 256x256`), and check rounded prose against exact table cells (`0.074` -> `about 0.07 below`, never `within 0.07`).
- **Sync EN + ZH in one pass**, then run a **30-second human cold-read** on compiled Pages 1–2:
  1. Can a hurried reviewer state the single central question and core finding/mechanism in one sentence after Page 1?
  2. Do the Abstract and 3 Intro contributions form one causal chain free of 4-decimal walls and nested parentheticals?
  3. Does every headline claim match the tables and theorems (`Claim == Evidence`)?
  4. Are protocol specs stated once in Setup and scope limits once in Limitations, with zero internal workflow leakage?
