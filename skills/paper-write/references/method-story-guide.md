# Method-First Story, Scope Blueprint & Structural Alignment

On-demand guide for manuscripts presenting a concrete method (architecture, operator, loss, or training signal). Establishes the Stage 0 Scope Blueprint and single-thread narrative discipline prior to LaTeX drafting.

## 1. Archetype Precedence

Every exposition rule carries an explicit scope so discovery-oriented criteria never distort a method paper:
- **`[all]` (universal)**: Open from a concrete technical bottleneck (never a strawman), explain mechanisms in plain prose before equations, match claims strictly to verified evidence (`Claim == Evidence`), and isolate each component's causal role.
- **`[method]` (method papers)**: Place the method name in a concise clinical title (`Name: Mechanism for Domain`), open with paradigm value and a verifiable structural failure, select only the abstract evidence needed to establish the central answer (no numeric quota), and map every component 1-to-1 to the diagnosed failure.
- **`[discovery]` (discovery papers)**: Empirical-law framing, number-free abstracts, and rival-hypothesis controls govern discovery papers and must not be imposed on method papers.
- **Scholarly register**: Exclude internal laboratory slogans, colloquialisms, and defensive self-commentary (*"not a collection of patches, but a unified axiom"*, *"zero-A, zero-B, zero-C"*). Demonstrate unity through clean structure and unified notation rather than meta-commentary.

## 2. Existing-Manuscript Three-Track Protocol & Tiered Review Loop

When revising an existing manuscript rather than drafting from scratch, never apply piecemeal patches inside a fragmented bilingual draft. Classify the primary bottleneck first (or follow `recommended_track` from `rds review --tier all`) and isolate review dimensions so method, novelty, and prose never conflate:

| Track | Diagnostic Trigger | Action & Review Tier | Strict Boundary |
| --- | --- | --- | --- |
| **Track 1 · Method Upgrade** | Ad-hoc per-regime switches, legacy experimental tracks, or `subscores.method < 4.5` | Freeze LaTeX (archive baseline); unify algorithm and run decisive controls; clear `rds review --tier method` | Do not polish prose or maintain dual-language layout before the method converges |
| **Track 2 · Structural Refactor** | Method unified, but fragmented arc, mixed-purpose tables, or `subscores.novelty < 4.5` | Rebuild the Stage 0 blueprint from `RESULTS.json`; prune legacy exhibits and rewrite affected sections; clear `rds review --tier novelty` | Do not stitch local edits onto cluttered tables or legacy section structures |
| **Track 3 · Bounded Polish** | Method & structure locked (`>= 4.5 / 6.0` baseline) and `subscores.exposition < 4.5` | Max 2 rounds of `rds review --tier exposition`; verify against archived high-score PDF via `rds review --compare <baseline>` | Never trigger new experiments or insert defensive switches into Page 1 |

**Using the Blueprint to Improve the Method (Clean Subtraction & Method–Paper Co-Evolution)**:
- Compressing the method into `<= 4` switch-free sentences and a 1-question-per-table exhibit skeleton exposes design bloat immediately. Default to **clean subtraction**: if an auxiliary trick or regularizer does not clearly pay its rent on the main question, remove it cleanly from the paper (keep the run in local archive/rebuttal notes rather than giving a dead scratchpad trick a main-text ablation row).
- **Writing as a method diagnostic**: When a sentence requires an unsupported inference, identify the missing scientific link. Check first whether a narrower claim, an existing control, or a corrected derivation resolves it. If the proposed mechanism remains indistinguishable from a simpler explanation, formulate the cheapest valid discriminating probe (recording prediction, competing prediction, controlled variables, and decision line), obtain authorization before changing objectives/sampling/budgets, and update method and manuscript together.

### Five Insight & Method-Diagnostic Probes

| Probe | Intervention | Interpretation of Failure |
| --- | --- | --- |
| **Minimal counterexample** | Construct the smallest admissible case that violates the claimed implication (e.g., matched-init linear map). | Restrict the claim or revise the mechanism explanation. |
| **Mechanism isolation** | Remove or replace the proposed operation while preserving inputs and capacity. | Reconsider whether the operation actually explains the effect; cut dead pieces outright. |
| **Competing explanation** | Match information, resources, and protocol against the strongest simpler account (e.g., 1st-order in same subspace). | Withdraw the unsupported attribution if the accounts remain indistinguishable. |
| **Boundary prediction** | Vary the condition that the mechanism predicts should reverse or alter its effect. | Revise the proposed dependence when the predicted pattern fails; never bury reversals in a one-line caveat. |
| **External validity** | Repeat the decisive comparison under the intended real task conditions (checking synthetic tasks for 0-training CPU shortcuts first). | Restrict transfer claims to the exact conditions supported by evidence. |

**Automated Progression, Unified Scoreboard & Controlled Rollback**: Within an approved tier, the workflow advances automatically (`revise -> verify -> page self-audit -> cold review -> compare`) and tracks a unified 1–6 `scoreboard` (`overall_score_6`, `composite_score_6`, `best_score_6`, plus separated `method` / `novelty` / `exposition` scores) across `~/.rds/review_history/`. Clearing `>= 4.5` with zero major blockers advances automatically (`method -> novelty -> exposition -> stage3_final`). If Tier 2 or Tier 3 uncovers a deeper structural or methodological flaw (`escalation_needed != none`), the loop pauses immediately (`pause_for_human_rollback`) so the author can keep the current tier or roll back explicitly (`rds review <target> --rollback tier1|tier2`).

## Stage 0 Scope Blueprint

Before writing LaTeX or generating figures, prepare a single **bilingual (Chinese + English) Markdown blueprint** in one document so the author can audit logic rapidly in Chinese while locking exact English terminology and exhibit headers upfront:

```markdown
# Stage 0 Scope Blueprint / 范围蓝图 — <Working Title / 暂定题目>

## 0. Four-Beat Abstract Skeleton / 摘要四拍骨架（先锁逻辑再写正文）
- **Beat 1 · Problem (~15%, 1 sent) / 这个问题是什么**: <ZH> | <EN>
- **Beat 2 · Causal Motivation (~25–30%, 1–2 sents) / 为什么现有方法在根因上行不通**: <ZH> | <EN>
- **Beat 3 · Method (~30–35%, 2 sents) / 我们做了什么（顶层核心机制，不堆超参/核函数/消融控件）**: <ZH> | <EN>
- **Beat 4 · Compact Results (<=25–30%, 1–2 sents, 0–3 nums) / 实验结果怎么样（精炼主线结论，次要消融与统计区间留正文/局限）**: <ZH> | <EN>

## 1. Core Essence & Unified Method / 核心本质与统一方法
- **ZH**: <不超过 2 句自然语言，说明方法实际执行的运算与统一机制，不含特设开关>
- **EN**: <= 2 plain sentences stating what the method actually does; zero optional switches or auxiliary modes.

## 2. Preconditions & Failure Scope / 生效前提与失效边界
- **ZH**: <2–3 条成立条件 + 明确失效场景>
- **EN**: 2–3 concrete conditions required for the method to hold, plus the exact failure regime.

## 3. Exclusion List / 删减清单
- **ZH**: <明确从正文移除或移入附录的旧实验、历史支线与次要变体>
- **EN**: Superseded baselines, legacy tracks, and optional add-ons removed from main text or moved to Appendix.

## 4. Exhibit Skeleton / 图表骨架（一表一题，外部基线均标出处）
- **Figure 1**: <ZH 说明> | <EN mechanism / primary visual contrast>
- **Table 1 (Main Results / 主结果表)**: <columns, cited baselines, & datasets>
- **Table 2 (Ablations & Controls / 消融与机制对照)**: <rows mirroring §3 components 1-to-1>
- **Table 3 (Scaling / Efficiency / OOD, optional / 可选)**: <columns & budgets>

## 5. Section Theses / 各节主题句
- **§1 Intro / 引言**: <ZH> | <EN>
- **§2 Setup / 设定**: <ZH> | <EN>
- **§3 Method / 方法**: <ZH> | <EN>
- **§4 Experiments / 实验**: <ZH> | <EN>
- **§5 Limitations / 局限性**: <ZH> | <EN>
```

Before populating the blueprint, execute three editorial steps on the verified result inventory:
1. **Plain inventory**: List verified matched-budget main results, ablations, scaling/OOD curves, and observed failure regimes without internal script identifiers.
2. **Pruning pass**: Strike every secondary experiment or optional variant that does not directly support the single central failure and unified mechanism.
3. **Minimal gap check**: Identify at most one missing control or ablation strictly required for a fair reviewer to verify the mechanism.

### Single Causal Thread (Problem-to-Ablation Alignment)

Landmark method papers trace one unbroken causal line from the opening paragraph to the final ablation row:

```text
1. Domain significance : Why the setting or model class matters in practice.
2. Structural failure  : The concrete, verifiable mechanism that fails in prior approaches.
3. Unified mechanism   : Introduce Method-X as the direct structural resolution of that failure.
4. Coupled components  : Component (i) addresses the primary failure; Component (ii), if present,
                         exists solely to resolve a concrete side-effect of (i).
5. Matched verification: One dedicated Main Results table + one Ablation table mirroring (i) and (ii).
```

**1-to-1 Structural Invariant**: Failure labels introduced in §1 must align verbatim with §3 subsection titles and §4 ablation rows (`Failure (i)/(ii) <-> Component (i)/(ii) <-> §3.1/§3.2 <-> Ablation Row (i)/(ii)`).

### Three Hard Constraints in Method Exposition

1. **No multi-constraint checklist questions**: Do not compress three or more negative constraints into a single artificial question (*"Without A, B, and C, can X achieve Y?"*). State the structural bottleneck directly.
2. **No promotional novelty claims**: Avoid *"novel framework"*, *"for the first time"*, and *"extensive experiments demonstrate"*. Establish originality by explicit contrast with a named prior assumption, credit borrowed primitives inline (*"following ..."*), and attribute empirical gains to the named mechanism.
3. **Natural-language Method first (no inline-math clutter)**: Deep learning papers are not mathematical monographs. Across landmark papers, 81%–94% of main-body sentences contain zero inline math (MAE 94.1%, ViT 92.4%, ConvNeXt 86.2%, ResNet 80.7%). Describe architecture, data flow, and intuition in plain prose; lift only the **1–3 defining update or loss equations** into standalone display blocks (`equation`/`align`) and explain each symbol calmly underneath. Never pack five or more `$...$` fragments or multi-operator equations (`=`, `\sum`, `\frac`, `\arg\min`) inside running prose, and never assign single-use symbols to concepts better named in words.

### Reference Blueprints from Landmark Method Papers

| Paper | Title Form | Opening-to-Mechanism Progression | Distinguishing Craft |
| --- | --- | --- | --- |
| **ResNet** (He et al.) | Plain domain + mechanism | Deeper networks degrade (not overfitting) -> residual mapping $\mathcal{F}(x)+x$ | Zero promotion; paradox stated in one line, two defining equations |
| **Transformer** (Vaswani et al.) | Concise thesis title | Sequential RNN bottleneck -> attention-only encoder-decoder | Plain mechanism paired with matched compute/BLEU anchors |
| **LoRA** (Hu et al.) | `Name: Mechanism for Task` | Full fine-tuning storage cost (GPT-3 175B) -> frozen weights + low-rank updates | Concrete quantitative bottleneck precedes method introduction |
| **FlashAttention** (Dao et al.) | `Name: Properties via Principle` | Prior approximations reduce FLOPs yet miss wall-clock speedup -> IO-aware tiling | Explains why existing fixes fail before proposing the principle |
| **Mamba** (Gu & Dao) | `Name: Property with Mechanism` | Time-invariant SSMs cannot perform content selection -> input-dependent SSM + hardware-aware scan | Coupled two-part design where Part 2 resolves Part 1's cost |

## 3. Four Method Sub-Type Scaffolds

| Sub-Type | Applicability | Intro Progression | Method §3 Layout | Essential Verification |
| --- | --- | --- | --- | --- |
| **W · Architecture / Workflow** | New module, operator, or training/inference pipeline | Domain -> structural failure -> unified method with coupled components | Diagnosis before Eq. 1 -> one subsection per component (`Goal via Mechanism`) | Matched-budget Main Table + drop-component Ablation Table |
| **T · Closed-Form / Training-Free** | Inference-time or closed-form operator | Concrete trade-off shared by prior families -> closed-form update | §3.1 objectives -> §3.2 derivation -> §3.3 final operator (complexity in Appendix) | Multi-family baselines + budget sweep + wall-clock latency |
| **L · Principled Training Loss** | Smooth surrogate derived from a target criterion | Non-differentiable or misaligned objective -> surrogate properties | §3.1 target criterion -> §3.2 derivation -> §3.3 theorem + concise sketch | Baseline families + hyperparameter sensitivity + stability |
| **R · Reward / Supervision Signal** | Dense reward or supervision for RL / iterative models | Sparse/noisy signal and reward-hacking risk -> shaped signal + safeguard | §3.1 core idea -> §3.2 construction -> §3.3 safeguard -> §3.4 full update | True-vs.-shaped hacking audit + shuffled-signal control |

## 4. Contributions, Limitations & Conclusions

- **Optional contribution list**: A concise prose summary at the end of §1 is often cleaner than bullet items. When bullets are used, keep `<= 3` items opening with concrete claims or mechanisms (`\item \textbf{Selective state transitions.} ... (Sec. 3.1)`), never empty structural labels (`\textbf{Method.}`, `\textbf{Experiments.}`).
- **Quarantine caveats**: Do not end the Abstract, Introduction, or Method overview with defensive disclaimers (*"However, ... remains unclear"*). State scope boundaries once in Limitations; frame open empirical questions as explicit hypotheses.
- **Conclusion synthesizes resolution and boundary (never replays Abstract)**: State what the work resolves, the conditions under which that resolution holds, and any material remaining uncertainty or open question—do not replay the abstract's result inventory or introduce untested explanations.
