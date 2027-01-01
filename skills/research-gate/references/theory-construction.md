# Theory Construction & Anti-Degeneration Guide

On-demand strategy reference for inventing mathematical objects, unifying empirical anomalies into a theory, or structuring formal proofs. Treat numeric heuristics below as lightweight defaults—adapt them to the mathematical object rather than enforcing rigid checklists.

## 1. Anchor on One Hard Nail and Minimal Counterexamples

1. **Concrete problem first (Hilbert / Arnold):** Anchor each theory round on 1–2 concrete unresolved empirical or structural bottlenecks. Never smuggle the desired property into the axioms as an assumed premise ("inverted reasoning").
2. **Test naive proxies on small objects first:** When finite or low-dimensional instances exist, try a short concrete counterexample (e.g., 4 points, 2 cuts, or a small matrix/group) showing where existing metrics fail before introducing new machinery. Keep new definitions minimal (typically one object or one natural paired/dual construction per round), forced by an explicit obstruction rather than added for decoration.
3. **Prior-art & canonical-term Rosetta Stone (zero-coinage rule):** Before claiming novelty or naming any operator, bifurcation, attractor, observability space, or stability regime, run `rds frontier check` / `rds frontier align "<phenomenon>"` across ML, dynamical systems, control/system identification, optimization, and circuit/signal literature, and build a 3-column Rosetta table (`Draft Phenomenon | Canonical Textbook Term | Discipline & Primary Citation`, e.g., *Causal DEQ / Skew-Product System*, *Asymptotically Autonomous System*, *Saddle-Node Bifurcation*, *Spurious Attractors / Bistability*, *Off-Trajectory Unidentifiability*, *Kalman Observable Quotient*, *Compact-Support vs. Summable-Tail Operators*, *effective cascade gain*, *initial-state encoding vs. input injection*). Adopt established textbook terminology verbatim; never invent metaphorical compound nouns, parenthetical equation titles, or subscripted calligraphic taxonomy classes (`\mathcal{U}_0 / \mathcal{U}_{>0} / \mathcal{U}_\infty`) when canonical terms exist.

## 2. Lakatos Adversarial Loop (Counterexamples Before Long Proofs)

1. **Short claim before long manuscript:** Draft the candidate definition and conjecture concisely (roughly 10–15 lines) and challenge it with an independent peer (`rds ask --thread --purpose challenge`) to hunt for degenerate bypasses, missing hypotheses, or local counterexamples before writing long proofs or fanning out a swarm.
2. **Lemma-incorporation, not monster-barring:** Identify the failed lemma. Distinguish a counterexample to the proof from a counterexample to the claim. Repair the proof, refine the conjecture, or state independently motivated sufficient conditions that restore the lemma, and retain the counterexample as a regression test.
3. **Three Logical Refutation Laws:** (a) Finitely many checks never prove a universal statement (`finite checks != universal proof`); (b) one verified in-domain counterexample refutes a universal statement—never weaken it for coming from finite search; (c) a failed proof or dead construction does not refute the statement (`failed proof != refuted statement`), and any proof relying on an unproven conjecture must declare `conditional_on`.
4. **Inspect definitions when patches pile up (Grothendieck):** If a basic claim repeatedly demands ad-hoc case splits or exception lists, pause and ask whether the underlying definition discarded essential structure (such as infinitesimal or non-normal components) instead of hammering harder.

## 3. Optional Proof Strategies and Target-First Formalization

1. **Optional proof strategies (use when matched to the problem):**
   - *Perturb one verified identity:* Derive structural bounds by perturbing a concrete, verified identity (or exact empirical invariant) and using conservation/subadditivity to force a contradiction.
   - *Dual-pricing pincher:* Look for a single bridge object admitting two colliding bounds—an upper bound from architectural/local constraints and a lower bound from task/global demands—so the slopes cross as scale or depth grows.
2. **Target-first formalization (when Lean 4 is relevant):** Before spending substantial Lean effort, agree on 1–3 load-bearing `theorem` signatures (`sorry` placeholders) whose truth or falsity changes the next design or probe. Proving many trivial helper lemmas with zero `sorry` does not validate a weakened or drifted headline claim (Thurston: mechanical checking is not understanding).
3. **Explicit non-claim scope:** Place a short **"What this does NOT prove"** note near the top of every theory memo, equal in prominence to the headline claim.
4. **Book-proof compression primitives & Lean 4 anti-self-deception:** When an edge case forces clunky theorem qualifiers, look for a 4–10 line structural identity before adding prose disclaimers:
   - *Hilbert Euclidean variance / Toeplitz telescoping:* $\|\sum_m w_m d_{i-m}\|_2^2 = s\sum_m w_m\|d_{i-m}\|_2^2 - \frac{1}{2}\sum_{m,\ell} w_m w_\ell\|d_{i-m}-d_{i-\ell}\|_2^2$.
   - *Dual pricing & algebraic eliminations:* Legendre–Fenchel variational capacity (guarding modular vs. submodular laws), depth-weighted metrics, monomial integrating factors, Gibbs KL projections, lexicographic potentials, tensor-power defect amplification, and Fredholm/Kronecker fiber elimination.
   - *Lean 4 cone verification:* Use mutual-inductive certificates with bounded fuel (avoid ultralimit rate erasure where quantitative rates matter), lock thin `Challenge.lean` interfaces verified via transitive `audit_lean_cone` / `lake comparator` (`Prop` vs. Data `sorry` split + explicit non-vacuity witness), and quarantine uncompiled external assets as `[UNVERIFIED PROOF / TOOL-ONLY REFERENCE]`.

## 4. Return to Empirical Source and Cumulative Ledger (von Neumann Guard)

1. **Periodic reality check:** In empirical ML/AI theory, avoid running many consecutive ungrounded theory rounds without returning to exact numerical checks, zero-training probes, or real-checkpoint measurements to prune branches before baroque drift sets in. For pure mathematics without computable instances, substitute independent adversarial proof audits or exact symbolic checks.
2. **One-page compounding ledger:** Keep a single concise ledger in the theory directory with three lists: (a) surviving load-bearing theorems and exact hypotheses, (b) falsified conjectures with minimal counterexamples (preventing resurrection), and (c) the single next unresolved problem. Compound new results onto existing invariants rather than inventing parallel vocabularies each round.
3. **Execution anti-self-deception:** `exit 0`, valid JSON, or an empty bounded search never proves absence or mathematical truth; an edited script without a fresh run is not new evidence, and never hand-edit logged outputs to agree with reasoning.

## 5. Dual-Read Theory Note (Human + AI Single Source)

Obsidian and repository theory notes serve **both** the researcher and future AI sessions—structure them in three vertical layers so neither audience loses what it needs:

1. **Top — Human Intuition (half-screen, fast decisions):** Status badge (`Proved` / `Strong Numerical Support` / `Open Conjecture` / `Falsified`), a one-sentence structural/physical picture in plain language (zero undefined symbols), plus one **minimal positive example**, one **minimal counterexample**, and **"What this does NOT prove"**.
2. **Middle — Shared Exact Skeleton (human checks boundaries; AI inherits exact truth):** Pin the **6-field immutable objective** (`statement`, `domain`, `quantifier_order`, `assumptions`, `evidence_standard`, `completion_standard`), explicit assumptions table (dimensions, fixed vs. input-dependent controls, norms, distributions; use `\lvert` instead of bare `|` inside Markdown table math), and 1–2 load-bearing equations or theorem statements with exact quantifiers (no intermediate algebra walls).
3. **Bottom — AI Continuation Anchors (human may skip; AI reads before extending):** Lemma dependency chain, exact verification script / Z3 / Lean paths (and active `sorry` or counterexample witness), plus a 1-line-per-entry **Dead Ends / Falsified Paths** log preventing fresh sessions from repeating disproved routes.
   *(Only the Top human-intuition block is audited by `rds plain --mode archive`; Middle/Bottom exact notation and script anchors are automatically exempt.)*

## 6. Zero-to-One Structural Lifts and Seven Kill Switches

When stuck `>=2` rounds or vetting a hard lemma, run `rds zero-to-one` (pre-flight sufficiency, 7 kill switches, 7 structural lifts, and thin `Comparator` `Spec` separation; full guide: [zero-to-one-lifts.md](zero-to-one-lifts.md)).
