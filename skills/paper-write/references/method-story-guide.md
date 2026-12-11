# Method-First Story & Narrative Rope Guide

On-demand craft guide for papers where you already have a working method (architecture, operator, loss, or training signal) and need to build a clinical, cohesive top-venue manuscript. Synthesizes landmark ML/NLP method papers and `ml-paper-audit` story-first discipline.

## Precedence: Reader Need Over Template

Every craft rule carries an explicit scope — never let a Discovery rule penalize a Method paper:
- **`[all]` (cross-archetype)**: Start from a real problem or prior tension (never a strawman), state exact mechanisms before algebra, match claims to evidence (`Claim == Evidence`), and isolate the causal role of each component.
- **`[method]` (method papers only)**: Put the **method name** in a plain, clinical title (`Name: Mechanism for Domain`), open with paradigm value + concrete structural failure (not a forced "central question"), carry headline wins in matched-budget tables + 2–4 round Abstract anchors, and tie every design choice 1-to-1 to the diagnosed bottleneck.
- **`[discovery]` (discovery papers only)**: Empirical-law framing, 0-number abstracts, "figures >= tables", and rival-hypothesis probes apply to Discovery papers — do **not** force them onto a Method paper.
- **Scholarly voice vs. internal lab notes**: Never leak internal research slogans or defensive self-commentary (*"no longer four patches, a single mirroring axiom"*, *"zero-A, zero-B, zero-C"*) into paper prose. Show unity through clean 1-to-1 structure, not by announcing that your method is unified.

## Method-First Story and Rope

Before writing LaTeX, build a 3-step **STORY** worksheet from your verified results (adapted from `ml-paper-audit`):

1. **Plain Result Inventory**: List what you actually measured under matched compute/parameters — main tables, ablations, scaling/OOD curves, failure boundaries. Strip hype and internal code names.
2. **Deletion Test**: Cross out every secondary result that does not support one structural root cause + one method flip. Keep only the load-bearing spine in the main text; move side checks to the Appendix in one clause.
3. **Minimal Exhibit Gap List**: Ask *what single missing control or ablation would let a fair reviewer verify the mechanism?* Tighten the story around the existing method rather than rewriting a Method paper into a Discovery lecture.

### The One-Rope Chain (`% CHAIN` — "一股绳")

Every landmark method paper runs a single tight causal rope from sentence 1 of the Introduction to the last ablation row:

```text
1. Paradigm value      : Why the model family / setting matters in practice.
2. Concrete failure    : What specific structural mechanism breaks in prior methods (verifiable, not a strawman).
3. Named method flip   : Introduce Method-X as the direct structural flip of that failure.
4. Coupled components  : Component (i) solves the core failure; if (i) creates a secondary cost or trade-off,
                         Component (ii) resolves that exact side-effect (no disconnected bag of tricks).
5. Matched evidence    : Main matched-budget table + per-component ablation mirroring (i) and (ii) verbatim.
```

**1-to-1 Mapping Invariant**: The exact drawback labels introduced in §1 must reappear verbatim as the Method subsection titles in §3 and the ablation / RQ rows in §4 (`Drawback (i)/(ii) <-> Component (i)/(ii) <-> Subsection 3.1/3.2 <-> Ablation row (i)/(ii)`). Repeat one fixed factual descriptor (e.g., *"IO-aware exact attention"* or *"selective state-space recurrence"*) in the same axis order across Abstract, Intro, §3 opener, and Conclusion.

### Two Hard Bans in Method Openings

1. **Ban checklist central questions**: Never stuff `>= 3` negative or zero-constraint clauses into a wooden `"Without A, B, and C, can X achieve Y?"` question. Landmark method papers state the structural failure directly and introduce the mechanism.
2. **Ban internal-insight lecturing & novelty boasting**: Never write `"our design is not a collection of tricks, but a unified axiom"` or `"for the first time / novel framework"` in Abstract, Intro, or Conclusion. Establish novelty by crisp contrast against a named prior assumption, credit borrowed building blocks in the same sentence (*"following ..."*), and attribute empirical gains to the named mechanism (*"We attribute this gain to ..."*).
3. **Natural-language Method first (no pseudo-math inline soup)**: We write deep learning papers, not math monographs. Across landmark DL papers, 81%–94% of main-body sentences contain **zero** inline math (MAE 94.1%, ViT 92.4%, ConvNeXt 86.2%, ResNet 80.7%). Write design choices, tensor flow, and intuition in plain words; lift ONLY the **1–3 defining update/loss equations** into standalone display blocks (`equation`/`align`) and unpack them calmly underneath. Never cram `>= 5` inline `$...$` fragments or multi-operator equations (`=`, `\sum`, `\frac`, `\arg\min`) inside running prose, and never invent single-use symbols for concepts that plain words name better.

### Landmark Method Opening Blueprints (Verified Published Patterns)

| Paper | Title Pattern | Opening -> Mechanism Move | Why It Reads Cleanly |
| --- | --- | --- | --- |
| **ResNet** (He et al.) | Plain domain + mechanism | *"Deeper neural networks are more difficult to train."* -> Degradation paradox (not overfitting) -> residual reformulation $\mathcal{F}(x)+x$ | Zero hype; 1-sentence problem, concrete paradox, direct fix |
| **Transformer** (Vaswani et al.) | Crisp thesis title | Sequential RNN bottleneck -> *"We propose a new simple network architecture, the Transformer, based solely on attention..."* | Direct mechanism + matched compute/BLEU anchors |
| **LoRA** (Hu et al.) | `Name: Mechanism for Task` | Full fine-tuning deployment cost (GPT-3 175B example) -> freeze weights + low-rank updates -> 10,000x fewer params, 0 latency | Concrete number grounds bottleneck before naming LoRA |
| **FlashAttention** (Dao et al.) | `Name: Properties via Principle` | Quadratic cost; prior approximations trade quality yet miss wall-clock speedup -> missing principle: IO-awareness -> tiling | Diagnoses *why* prior fixes failed before introducing the fix |
| **Mamba** (Gu & Dao) | `Name: Property with Mechanism` | Subquadratic models trail attention on text -> root cause: time-invariant params cannot do content selection -> (i) input-dependent SSM + (ii) hardware-aware scan fixing (i)'s loss of convolution | Textbook coupled 2-move rope: Move 2 exists solely because of Move 1 |

## Four Method Sub-Type Scaffolds

Pick the sub-type that matches what you actually built (adapted from `ml-paper-audit`):

| Sub-Type | When to Use | Intro P2–P4 Flow | Method §3 Structure | Required Verification |
| --- | --- | --- | --- | --- |
| **W · Architecture / Workflow** | New module, layer, or coupled training/inference blocks | Paradigm -> concrete structural failure -> `We introduce X` with 1-to-1 coupled components | §3 opens with diagnosis before Eq. 1 -> one subsection per component (`<Goal> via <Mechanism>`) | Matched-budget main table + drop-each-component ablation |
| **T · Closed-Form / Training-Free Operator** | Inference-time or closed-form operator balancing two objectives | Concrete trade-off + two prior families sharing one flaw -> closed-form formula with one role per objective | §3.1 two objectives -> §3.2/§3.3 derivation + cited lemma -> §3.4 final operator (algorithm/complexity in Appendix) | Multi-family baselines + budget-knob sweep + wall-clock |
| **L · Training Loss with Theory** | Smooth/principled loss derived from an idealized criterion | Exact target metric -> why it is non-differentiable/misaligned -> surrogate derivation + two properties | §3.1 target criterion -> §3.2 derivation -> §3.3 restatable theorem + brief proof sketch (full proof in Appendix) | Baseline families + knob sensitivity + scaling stability |
| **R · Reward / Supervision Design** | Dense reward or supervision signal for RL / iterative training | Sparse/noisy reward failure + hacking risk -> enabling tools -> shaped signal + safeguard formula | §3.1 key idea -> §3.2 signal construction -> §3.3 anti-hacking safeguard -> §3.4 full update | Reward-hacking check (true vs. shaped) + shuffled-signal control |

## Contribution Framing & Paragraph Closers

- **Contribution list is optional**: Many landmark method papers close §1 with a crisp prose summary or an experiment-ordered roadmap rather than bullets. If you use a bullet list, keep `<= 3` items and open each with a **claim or mechanism + concrete anchor** (`\item \textbf{Selective state transitions.} ... (Sec. 3.1)`), **never** zero-information TOC labels (`\textbf{Method.}`, `\textbf{Experiments.}`, `\textbf{Analysis.}`).
- **Reservations as premises, never closers**: Never end the Abstract, Introduction, or Method overview with `"However, ... remains unclear"`. State a limitation once in Limitations (scope + cost), and frame open empirical questions as premises (`"Because X holds only to first order, we test whether ..."`).
- **Conclusion = past-tense Abstract**: 3–4 sentences mirroring the Abstract's exact order and qualifier strength — zero newly introduced numbers and zero dropped qualifiers.
