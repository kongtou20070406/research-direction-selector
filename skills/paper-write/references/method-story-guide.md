# Method-First Story, Scope Blueprint & Structural Alignment

On-demand guide for manuscripts presenting a concrete method (architecture, operator, loss, or training signal). Establishes the Stage 0 Scope Blueprint and single-thread narrative discipline prior to LaTeX drafting (pair with [storytelling-playbook.md](storytelling-playbook.md) for `ABT` opening foils, single running examples, and 3-minute skim spines).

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
| **Track 1 · Method Upgrade** | Ad-hoc per-regime switches, legacy experimental tracks, formative method blockers, or `--scored` `subscores.method < 4.5` | Freeze LaTeX (archive baseline); unify algorithm and run decisive controls; clear `rds review --tier method` | Do not polish prose or maintain dual-language layout before the method converges |
| **Track 2 · Structural Refactor** | Method unified, but fragmented arc, mixed-purpose tables, formative structure blockers, or `--scored` `subscores.novelty < 4.5` | Rebuild the Stage 0 blueprint from `RESULTS.json`; prune legacy exhibits and rewrite affected sections; clear `rds review --tier novelty` | Do not stitch local edits onto cluttered tables or legacy section structures |
| **Track 3 · Bounded Polish** | Method & structure clear (or `>= 4.5 / 6.0` via `--scored`) and exposition polish remains | Max 2 rounds of `rds review --tier exposition`; verify against archived high-score PDF via `rds review --compare <baseline>` | Never trigger new experiments or insert defensive switches into Page 1 |

**Using the Blueprint to Improve the Method (Clean Subtraction & Method–Paper Co-Evolution)**:
- Identify the smallest set of ideas needed to establish the contribution. Retain distinctions that change the claim, assumptions, or evidence. Default to **clean subtraction**: if an auxiliary trick or regularizer does not clearly pay its rent on the main question, remove it cleanly from the paper (keep the run in local archive/rebuttal notes rather than giving a dead scratchpad trick a main-text ablation row).
- **Writing as a method diagnostic**: When a sentence requires an unsupported inference, identify the missing scientific link. Check first whether a narrower claim, an existing control, or a corrected derivation resolves it. If the proposed mechanism remains indistinguishable from a simpler explanation, formulate the cheapest valid discriminating probe (recording prediction, competing prediction, controlled variables, and decision line), obtain authorization before changing objectives/sampling/budgets, and update method and manuscript together.

### Five Insight & Method-Diagnostic Probes

| Probe | Intervention | Interpretation of Failure |
| --- | --- | --- |
| **Minimal counterexample** | Construct the smallest admissible case that violates the claimed implication (e.g., matched-init linear map). | Restrict the claim or revise the mechanism explanation. |
| **Mechanism isolation** | Remove or replace the proposed operation while preserving inputs and capacity. | Reconsider whether the operation actually explains the effect; cut dead pieces outright. |
| **Competing explanation** | Match information, resources, and protocol against the strongest simpler account (e.g., 1st-order in same subspace). | Withdraw the unsupported attribution if the accounts remain indistinguishable. |
| **Boundary prediction** | Vary the condition that the mechanism predicts should reverse or alter its effect. | Revise the proposed dependence when the predicted pattern fails; never bury reversals in a one-line caveat. |
| **External validity** | Repeat the decisive comparison under the intended real task conditions (checking synthetic tasks for 0-training CPU shortcuts first). | Restrict transfer claims to the exact conditions supported by evidence. |

**Unified Scoreboard, Hard 2-Round Stop & Controlled Rollback**: Within an approved tier, the workflow tracks one unified manuscript-level `review_round` and 1–6 `scoreboard` (`overall_score_6`, `composite_score_6`, `best_score_6`, plus separated `method` / `novelty` / `exposition` scores) across `~/.rds/review_history/` keyed by canonical paper root. Single-pass review checks `[missing_inference]` and single-canonical-method identity with zero extra LLM calls. Attempting a 3rd `--mode review` round hard-stops pre-call (`exit 2`, 0 tokens) and requires either finalizing via `rds review <target> --mode freeze` or explicitly resetting via `rds review <target> --rollback tier1|tier2`. If Tier 2 or Tier 3 uncovers a deeper structural or methodological flaw (`escalation_needed != none`), pause immediately for author rollback approval.

## Stage 0 Scope Blueprint

Before drafting `.tex` or figures, AI silently prepares a **1-page `blueprint.md`** and `.rds/paper_basis.json` (zero manual human paperwork—humans NEVER fill out blueprints, JSONs, or 25-row spreadsheets) containing:
- **Working Title & 150w Abstract** following the **Standard 4-Beat Outsider Funnel**: `1. Importance (why this domain/task matters) -> 2. Prior Landscape (what existing work does) -> 3. Concrete Pain Point (where prior work hits a wall) -> 4. What We Solve (core mechanism & takeaways in plain words, 0–3 headline numbers)`.
- **5-line Figure 1 Storyboard** (1-sentence takeaway, dominant geometric Hero, eye-flow, `<= 6` labels with single canonical method name, explicit omissions) plus **Conditions, Exclusions & Core Exhibits** (2–3 validity preconditions/failure regimes, cut legacy tracks, and 1-question-per-table exhibits: Table 1 Main Results, Table 2 Ablations mirroring §3 1-to-1).
- Run `rds pitch <dir>` silently (45s Cold-Advisor Read returning `open_problem`, `why_prior_fail`, `one_change`, `lab_bookkeeping`, `ready_to_draft`), pruning secondary/dead variants on verified results and checking at most one missing control.

### Stage 0.5 · Zero-Cognitive-Load Human Framing & Native-Language Paragraph Plan

Never jump straight into multi-page EN LaTeX, never run `Stage 0 -> Stage 3` as an uninterrupted black-box marathon, and never dump internal tooling/tables on the human author. If the author included an open method or proof-elegance question alongside "start writing", **answer that question FIRST in 1 short read-only turn** (simplifying a proof or mechanism changes the whole outline). Then present **ONE `<=30s` framing sign-off** in chat with an **A/B bet** and **Native-Language Paragraph Plan**:
- **Main-Body Claim Budget (`3–5` headline claims/theorems, zero Beat-4 shopping lists)**: Select **3–5 load-bearing claims/theorems** for the main text and show an explicit **`Main Text (3–5) | Appendix | Cut`** routing table for human decision. Keep each §1 beat to `<= 2` plain outsider sentences (never pack 6–12 semicolon-separated sub-results into Beat 4, enforced by `BLUEPRINT-SHOPPING-LIST` / `INTRO-SHOPPING-LIST`), and enforce **1 figure = 1 central visual takeaway** (never cram 3 unrelated theorems into Figure 1).
- **4-Beat Outsider Convention (GOOD, never punish as "AI template")**: Real papers open Abstract & Intro with `1. Importance -> 2. Prior Landscape -> 3. Concrete Pain Point -> 4. What We Solve` so a reader with zero background immediately knows what the paper does. Distinguish this predictable outsider funnel from BAD empty throat-clearing (*"In recent years..."*) or premature insider/zip-archive/lab-report dumps.
- **Wave-Gated Drafting (`Wave-1 Pilot -> Wave-2 Body -> Stage 2 Stop -> Stage 3`, never one-shot 12p `.tex`)**: After the `<=30s` sign-off and `rds review <dir> --mode pitch` (`.rds/pitch_receipt.json`), read **2 section-matched exemplars**, pin an **Identity + Killing-Evidence Lock**, and draft **ONLY Wave 1 (`Abstract + §1 + §2`, `<= 2` `.tex` files/turn to stay `< 60s` below SSE stream limits)** via `rds brief --paper`. Immediately run **`rds verify <dir> --stage wave1`** (hard-blocking on `NARR-ABS-MATH-SOUP`, `INTRO-SHOPPING-LIST`, `NARR-INLINE-MATH-SOUP`, `PAGE1-*`, `CONCEPT-COINED-JARGON`, `CONCEPT-AD-HOC-CLASS-CODE`, `CODE-RUN-CODENAME`, and stale/missing `pitch_receipt.json`) before writing §3+ & Appendix unconstrained in `<= 2`-file waves (presenting **A/B/C page-limit cut options** only after full drafting). Silently run `rds behavior`, `--mode outline|reader`, and advisory `HoloCadence-1D` (`--with-cadence`), emitting **`review_stanford.md`** and **stopping before Stage 3 whenever human decisions or candidate sentence deletions exist** (**before deleting any sentence**, always present Keep / Relocate / Delete options for human approval first).
- **Page-1 Firewall & 4-Step Page-Squeeze Priority**: Route reviewer defenses (complexity proofs, norm bounds, prior-variant citations, sub-step names, ablation foreshadowing) to §2/§4/Tables/Appendix—never Abstract/Intro. When over page limit, compress strictly in order: **`1. Relocate`** secondary moves to Method/Table/Appendix `->` **`2. Cut duplicates`** `->` **`3. Merge setup`** `->` **`4. Word-squeeze LAST`** (never delete definitions/antecedents while dependent expressions survive).

### Single Causal Thread & 1-to-1 Structural Invariant

Landmark method papers extend the **4-Beat Outsider Funnel** into one unbroken causal line: `1. Importance -> 2. Prior Landscape & Concrete Pain Point -> 3. Unified Mechanism -> 4. Coupled Components (Part (ii) only resolves a side-effect of Part (i)) -> 5. Matched Verification (Main Table + Ablation Table)`. Failure labels in §1 must align verbatim with §3 subsection titles and §4 ablation rows (`Failure (i)/(ii) <-> Component (i)/(ii) <-> §3.1/§3.2 <-> Ablation Row (i)/(ii)`).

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
