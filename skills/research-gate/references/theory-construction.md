# Theory Construction & Anti-Degeneration Guide

On-demand strategy reference for inventing mathematical objects, unifying empirical anomalies into a theory, or structuring formal proofs. Treat numeric heuristics below as lightweight defaults—adapt them to the mathematical object rather than enforcing rigid checklists.

## 1. Anchor on One Hard Nail and Minimal Counterexamples

1. **Concrete problem first (Hilbert / Arnold):** Anchor each theory round on 1–2 concrete unresolved empirical or structural bottlenecks. Never smuggle the desired property into the axioms as an assumed premise ("inverted reasoning").
2. **Test naive proxies on small objects first:** When finite or low-dimensional instances exist, try a short concrete counterexample (e.g., 4 points, 2 cuts, or a small matrix/group) showing where existing metrics fail before introducing new machinery. Keep new definitions minimal (typically one object or one natural paired/dual construction per round), forced by an explicit obstruction rather than added for decoration.
3. **Prior-art dictionary (Weil Rosetta Stone):** Before claiming novelty, map the candidate object against 1–2 closest classical constructions (`Target Problem | Closest Classical Operator | Exact Delta`) and run `rds frontier check` / `rds frontier align` to catch non-normal, spectral, or graph-propagation precedents.

## 2. Lakatos Adversarial Loop (Counterexamples Before Long Proofs)

1. **Short claim before long manuscript:** Draft the candidate definition and conjecture concisely (roughly 10–15 lines) and challenge it with an independent peer (`rds ask --thread --purpose challenge`) to hunt for degenerate bypasses, missing hypotheses, or local counterexamples before writing long proofs or fanning out a swarm.
2. **Lemma-incorporation, not monster-barring:** Identify the failed lemma. Distinguish a counterexample to the proof from a counterexample to the claim. Repair the proof, refine the conjecture, or state independently motivated sufficient conditions that restore the lemma, and retain the counterexample as a regression test.
3. **Inspect definitions when patches pile up (Grothendieck):** If a basic claim repeatedly demands ad-hoc case splits or exception lists, pause and ask whether the underlying definition discarded essential structure (such as infinitesimal or non-normal components) instead of hammering harder.

## 3. Optional Proof Strategies and Target-First Formalization

1. **Optional proof strategies (use when matched to the problem):**
   - *Perturb one verified identity:* Derive structural bounds by perturbing a concrete, verified identity (or exact empirical invariant) and using conservation/subadditivity to force a contradiction.
   - *Dual-pricing pincher:* Look for a single bridge object admitting two colliding bounds—an upper bound from architectural/local constraints and a lower bound from task/global demands—so the slopes cross as scale or depth grows.
2. **Target-first formalization (when Lean 4 is relevant):** Before spending substantial Lean effort, agree on 1–3 load-bearing `theorem` signatures (`sorry` placeholders) whose truth or falsity changes the next design or probe. Proving many trivial helper lemmas with zero `sorry` does not validate a weakened or drifted headline claim (Thurston: mechanical checking is not understanding).
3. **Explicit non-claim scope:** Place a short **"What this does NOT prove"** note near the top of every theory memo, equal in prominence to the headline claim.

## 4. Return to Empirical Source and Cumulative Ledger (von Neumann Guard)

1. **Periodic reality check:** In empirical ML/AI theory, avoid running many consecutive ungrounded theory rounds without returning to exact numerical checks, zero-training probes, or real-checkpoint measurements to prune branches before baroque drift sets in. For pure mathematics without computable instances, substitute independent adversarial proof audits or exact symbolic checks.
2. **One-page compounding ledger:** Keep a single concise ledger in the theory directory with three lists: (a) surviving load-bearing theorems and exact hypotheses, (b) falsified conjectures with minimal counterexamples (preventing resurrection), and (c) the single next unresolved problem. Compound new results onto existing invariants rather than inventing parallel vocabularies each round.
