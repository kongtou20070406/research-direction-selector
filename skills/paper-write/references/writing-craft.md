# Manuscript Writing Craft

Craft guide for ICML/NeurIPS/ICLR papers in standalone English and Chinese.

## 1. Paper Shapes, Openings & Pre-Writing Pitch

Match framing to evidence — **reader need beats template, and Discovery rules never penalize Method papers**. Never wrap an empirical finding in a fake `"We propose Method-X"` shell, and never force a Discovery "empirical law" or wooden checklist question onto a Method paper (for method-first papers, also read [method-story-guide.md](method-story-guide.md)):

| Paper Shape | Real Opening (no strawman) | Core Causal Rope | What Counts as Separated |
| --- | --- | --- | --- |
| Method (`W/T/L/R`) | Paradigm value + concrete prior failure | Root cause -> named method flip -> 1-to-1 ablations | Beats tuned baseline at matched budget + component ablation |
| Discovery / +Fix | Quoted belief, anomaly, or tension | Phenomenon -> rival control / fix -> boundary | Exceeds 95% CI & rules out rival explanation |
| Benchmark / Theory | Measurement gap or open question | Gap / question -> validated metric or bound -> payoff | Construct validity / tight example + checked assumptions |
| Negative / Systems | Reasonable prior or measured bottleneck | Prior / bottleneck -> powered test or design -> gain | Tight null / end-to-end gain + component attribution |

- **Accurate pitch (`Claim == Evidence`)**: State stakes before math; neither inflate (`Claim > Evidence`) nor undersell verified wins (`Claim < Evidence`). State cross-zero 95% CIs plainly as null.
- **Gate 1 (Pitch)**: Run `rds pitch --archetype auto [--author-claim "..."] [--image fig1.png]` in an isolated temp dir before drafting the body; close `exhibit_gaps` first.

## 2. Section-by-Section Craft

Order: `Abstract -> §1 Introduction -> §2 Setup -> §3 Method -> [§4 Theory] -> Experiments -> Related Work -> Discussion & Limitations -> Conclusion -> Appendix`.

- **Abstract (~150–200w)**: (1) problem & bottleneck, (2) plain-language mechanism/discovery, (3) 2–4 crisp headline anchors (`98%`, `+4.2%`, `1.7x lower`). Zero 4-decimal walls, raw CIs, or workflow labels (`Card N`). Never blur distinct baseline deltas into one rounded guess (`+4.2%` and `+3.7%` -> state both, not `"about 4% over both"`), and never write ambiguous `"1.7 times less"` (write `"1.7x lower"` or `"41% less"`).
- **Title (Clinical Guardrail)**: **Method** papers put the method name upfront with plain mechanism nouns (`FlashAttention: Fast and Memory-Efficient Exact Attention with IO-Awareness`, `Mamba: Linear-Time Sequence Modeling with Selective State Spaces`). **Discovery** papers state the finding/tension directly (`Vision Transformers Need Registers`). Ban hype (`Beyond`, `Towards`, `Rethinking`, `Suffices`) in both.
- **Introduction**: **Method** papers run one tight rope (paradigm value -> concrete prior structural failure -> `We introduce <Name>` as the literal flip -> 1-to-1 coupled components -> matched-budget wins; contribution bullets are optional and must use claim/mechanism headers, never `\textbf{Method.}` / `\textbf{Experiments.}`). **Discovery** papers run belief/anomaly -> operational measure -> causal control -> boundary. **Hard bans**: never stuff `>= 3` negative/zero constraints into a wooden checklist central question (*"Without A, B, and C, can X do Y?"*), and never leak internal lab slogans (*"no longer four patches, a mirroring axiom"*) into prose. Keep 4-decimal tables and 95% CIs in Experiments.
- **Setup, Method & Optional Theory**: One symbol per meaning; diagnose why prior designs fail before Eq. 1; keep **1–2 numbered equations** without coined parenthetical titles. Theory: 1–2 sentences of intuition, `<= 5` active symbols, `<= 5`-step sketch.
- **Experiments, Captions & Limitations**: Matched **3-seed IEEE FP32** in Main Text; mark `↑`/`↓`, denominators, paired 95% CIs, and honest baseline wins. **Captions (`<= 60`w, `<= 3` non-panel parens)**: 1 bold takeaway + 1 plain clause per panel; never recite plotted bar numbers or dump hardware/stat shorthand (`L4`, `ns`, `+3/-0`, `0.022->0.006`). State protocol **once** in Setup and limits **once** in Limitations.

## 3. Direct Sentences & Independent Chinese Prose

One idea per sentence (12–22 EN words / 15–28 Han chars), subject & verb upfront, no backticks around numbers or model names. Draft `sections_en/` and `sections_zh/` **independently**, and **keep standard ML proper terms in English** (`oracle`, `token`, `logits`, `backbone`, `rollout`, `KV cache`, `teacher forcing`, `RoPE`, `LoRA`) — never literal-translate them:

| Translationese (Avoid) | Natural Academic Chinese (Write) |
| --- | --- |
| `神谕` / `令牌` / `教师强制` / `切除实验` | `oracle`（或 `理想参考`）/ `token` / `teacher forcing` / `消融实验` |
| `学得表征` / `学得权重` | `表征` / `训练得到的权重` |
| `零点门控机制` / `用于稳定训练的新颖架构` | `残差为零时停止更新的门控` / `引入……以稳定训练` |
| `在被测试的检查点上展现出具有竞争力的性能` | `该方法在三个基准上均超过强基线（平均 +2.4%）` |
| `这主要归因于其所具备的全局感受野特性` | `这是因为每步都能直接聚合远距离上下文` |

## 4. Before / After Examples

**A. Abstract De-Stuffing**:
- *Before*: `We propose DGAN with RMS-Mod and ZeroCancel. In pure FP32 (3 seeds), DGAN hits NSE 0.8142 (95% CI [0.8091, 0.8193]) vs ConvLSTM 0.7418 at T=128 (locally archived).`
- *After*: `Learned flood forecasters drift over multi-week rollouts. We trace this drift to nonzero equilibrium updates and introduce a shared cell whose updates vanish at zero residual, cutting 128-day error by 44% over ConvLSTM at 10x lower runtime than physics solvers.`

**B. Finding vs. Forced Wrapper & Intuition Before Math**:
- *Before*: `We propose CleanMLP. Contributions: (1) split, (2) CleanMLP. Eq. 1 (Equilibrium Update): $h_{k+1} = h_k + \gamma(g(h_k,r_k)-g(h_k,0))$.`
- *After*: `Standard splits leak future covariates; once cleaned, a two-layer MLP recovers >90% of accuracy at 4x lower cost. Subtracting the zero-residual offset fixes every converged state: $h_{k+1} = h_k + \gamma[g(h_k,r_k)-g(h_k,0)]$.`

**C. Neutral Trade-Off & Amplify-First (vs. Defensive Dilution)**:
- *Before*: `Restricted to synthetic chains (see §7), our exploratory tweak trails Baseline-B by 0.074 dB while beating baselines (Appendix Table 4).`
- *After*: `Residual loops freeze beyond depth 4; removing input-echo lifts unseen 10-hop accuracy from 9.4% to 100% across 3 seeds while cutting MACs by 49% (Table 1; ~0.07 dB below Baseline-B; limits in §7).`

**D. Method Opening: Checklist Question + Internal Slogan -> Landmark One-Rope Flow**:
- *Before*: `This paper asks one central question: without step clocks, routers, or CoT labels, while keeping O(L) cache, can a recurrent LM reason? Rather than four patches, our framework is a mirroring axiom.`
- *After*: `Recurrent LMs can scale test-time compute at fixed parameters, yet step-dependent clocks collapse them into fixed-depth circuits that fail past training depth. We introduce <Name>, a time-homogeneous recurrent block whose fixed evidence cache separates lookup from iterative state transition, raising unseen 10-hop accuracy from 9% to 98% at matched parameters.`

## Calm Revision Discipline

- **Amplify-First (`拉长板先于消短板`)**: Promote `buried_assets` (Appendix -> Fig. 1/Table 1), sharpen causal contrast, and block defensive dilution (quarantine limits in §7; Gate 3 rejects watered-down drafts).
- **Three Human Gates (max 2 rounds, zero-memory only)**: Pitch (`rds pitch --archetype auto`) -> Code audit + fresh cold review (`rds review --archetype auto`, never reuse a prior reviewer subagent via `send_message`, triaging `amplify_moves` before blockers) -> Stage lock + 3->5 pairwise compare (`rds review --compare [old]`; human decides).
- **Selection & anchor hygiene**: Prune ablations only by paired 95% CIs; confirm swept headlines once on held-out seeds; delete audit scars (`Card N`); check rounded prose (`0.074` -> `about 0.07 below`, never `within 0.07`); sync EN + ZH and run a 30s Page 1–2 cold-read.
