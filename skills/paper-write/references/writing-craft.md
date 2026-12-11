# Manuscript Writing Craft

Clinical exposition standards for top-venue ML/AI papers (ICML, NeurIPS, ICLR), grounded in Strunk & White (*omit needless words*), George Orwell (*concrete verbs over abstract jargon*), Joshua Schimel (*one coherent scientific arc*), and landmark pre-2023 deep learning papers. Write for a busy human reader, never for an automated checklist.

## 1. Framing by Paper Archetype

Match exposition to the evidence; never penalize a Method paper with Discovery-only heuristics or force a discovery into a synthetic method wrapper (see [method-story-guide.md](method-story-guide.md)):

| Archetype | Opening Premise | Causal Structure | Separation Standard |
| --- | --- | --- | --- |
| Method (`W/T/L/R`) | Domain value + concrete structural failure | Failure -> unified mechanism -> 1-to-1 ablations | Beats tuned baseline at matched budget + ablation |
| Discovery / +Fix | Prevailing belief, anomaly, or tension | Phenomenon -> rival control or fix -> boundary | Exceeds 95% CI & eliminates rival explanation |
| Benchmark / Theory | Measurement gap or open formal question | Gap -> validated metric or bound -> payoff | Construct validity / tight example + checked scope |
| Negative / Systems | Reasonable prior or measured bottleneck | Prior -> powered test or design -> gain | Tight null / end-to-end gain + attribution |

- **Evidence-bound claims (`Claim == Evidence`)**: State motivation before notation; neither overclaim beyond evidence nor dilute verified gains with timid hedging. Report cross-zero 95% CIs plainly as null.
- **Pre-draft pitch (`Gate 1`)**: Run `rds pitch --archetype auto` after the Stage 0 blueprint is approved; resolve missing exhibits before drafting prose.

## 2. Section Exposition & Structural Hygiene

Standard order: `Abstract -> §1 Introduction -> §2 Setup -> §3 Method -> [§4 Theory] -> Experiments -> Related Work -> Limitations -> Conclusion -> Appendix`.

- **Title**: Method papers state the method name and concrete mechanism (`FlashAttention: Fast and Memory-Efficient Exact Attention with IO-Awareness`). Discovery papers state the empirical finding directly (`Vision Transformers Need Registers`). Omit promotional prefixes (`Beyond`, `Towards`, `Rethinking`, `Suffices`).
- **Abstract (150–200 words)**: (1) problem and structural bottleneck, (2) unified mechanism or finding in plain prose, (3) 2–4 rounded headline anchors (`98%`, `+4.2%`, `1.7x lower`). Exclude four-decimal strings, raw CIs, internal workflow labels (`Card N`), and defensive optional-switch lists. Report distinct deltas separately rather than blurring them, and prefer `"1.7x lower"` or `"41% less"` over ambiguous `"1.7 times less"`.
- **Introduction**: Maintain one continuous causal thread: domain value -> concrete failure of prior work -> proposed mechanism or finding -> matched-budget empirical confirmation. Optional contribution bullets (`<= 3`) must open with concrete claims or mechanisms, never empty section labels (`\textbf{Method.}`). Avoid multi-constraint checklist questions (*"Without A, B, and C, can X do Y?"*) and internal research slogans.
- **Method & Optional Theory (Natural Language First)**: Deep learning papers are not mathematics monographs. Across landmark papers, 81%–94% of main-body sentences contain zero inline math (MAE 94%, ViT 92%, ConvNeXt 86%, ResNet 81%). Explain modules, data flow, and intuition in plain sentences; place only **1–3 defining equations** in standalone display blocks without coined titles, and unpack each term underneath in plain words. Do not crowd running prose with inline `$...$` equations or single-use symbols. Keep theoretical sketches to `<= 5` active symbols and `<= 5` steps.
- **Tables, Figures & Captions**: **One question per table** — keep Main Results and Ablations in separate, explicitly titled tables; never merge heterogeneous step counts, variants, and tasks into one mixed column. Report matched **3-seed IEEE FP32** results in the main text with `↑`/`↓` directions, sample sizes, paired 95% CIs, and regimes where baselines win. Keep **captions concise (`<= 60` words, `<= 3` non-panel parentheses)**: one bold summary clause plus one plain description per panel; never recite plotted bar numbers or raw hardware/statistical shorthand (`L4`, `ns`, `+3/-0`). State experimental protocol once in Setup and limitations once in Limitations.

## 3. Prose Clarity, Typography & Standalone Chinese

Write one idea per sentence (12–22 English words; 15–28 Chinese characters) with concrete subjects and active verbs. **Prose-only typography**: never place raw code identifiers or package-version pins (`\texttt{mujoco==3.2.7}`, `block_xy`, `jacrev`) in running prose; write normal technical prose (`MuJoCo 3.2.7`, `block position`, `reverse-mode Jacobian`).

Draft the Chinese edition in Stage 3 independently after the English manuscript freezes. Retain standard ML proper nouns in English (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `teacher forcing`, `RoPE`, `LoRA`) and avoid literal translationese:

| Literal Translation (Avoid) | Standard Academic Chinese (Prefer) |
| --- | --- |
| `神谕` / `令牌` / `教师强制` / `切除实验` | `oracle`（或 `理想参考`）/ `token` / `teacher forcing` / `消融实验` |
| `学得表征` / `学得权重` | `表征` / `训练得到的权重` |
| `零点门控机制` / `用于稳定训练的新颖架构` | `残差为零时停止更新的门控` / `引入……以稳定训练` |
| `在被测试的检查点上展现出具有竞争力的性能` | `该方法在三个基准上均超过强基线（平均 +2.4%）` |
| `这主要归因于其所具备的全局感受野特性` | `这是因为每步都能直接聚合远距离上下文` |

## 4. Revision Examples

- **Abstract compression**: Replace *"We propose DGAN with RMS-Mod and ZeroCancel (optional Auto-Gate, optional whitening). In FP32 (3 seeds), NSE is 0.8142 (95% CI [0.8091, 0.8193]) vs. ConvLSTM 0.7418 at T=128."* with *"Learned flood forecasters drift over multi-week rollouts. We trace this drift to nonzero equilibrium updates and introduce a shared recurrent cell whose update vanishes at zero residual, reducing 128-day error by 44% over ConvLSTM at 10x lower runtime than numerical solvers."*
- **Quarantine caveats**: State headline trade-offs factually in one clause and place detailed scope boundaries once in Limitations; never open a contribution bullet defensively.

## Calm Revision Discipline

- **Amplification before defense**: Promote buried verified evidence (`buried_assets`, `amplify_moves`) before addressing secondary caveats; reject revisions that dilute verified gains.
- **Tiered zero-memory review (max 2 rounds/tier)**: Run cold via `rds review --archetype auto --tier method|novelty|exposition|all` (never reuse a prior reviewer thread). Route findings by tier: Track 1 (method upgrade), Track 2 (Stage 0 refactor), or Track 3 (full-paragraph revision without piecemeal Page-1 patching).
- **Snapshot comparison & release hygiene**: Preserve drafts scoring `>= 4.5 / 6.0` and verify revisions via `rds review --compare <baseline>` (halting on `SCORE_REGRESSION_REVERT`, `REVIEW_ROUND_CAP`, or `revert_contribution_dilution`). Strip internal labels (`Card N`), verify rounded bounds (`0.074` -> `about 0.07 below`, never `within 0.07`), and read rendered pages for 3 minutes before submission.
