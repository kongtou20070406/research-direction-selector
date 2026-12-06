# Revision, De-Scarring, and Symmetric Claim Calibration (`Claim == Evidence`)

Multi-round revision (`1 -> N`) must avoid **three** failure modes simultaneously:
1. **Overclaiming (`Claim > Evidence`)**: contradicting table cells, splicing incompatible rows, or omitting math premises.
2. **Underselling / Over-Shrinking (`Claim < Evidence` — One-Vote Veto)**: letting hostile AI rounds downgrade a proved mechanism to an `"implementation lemma/trick"`, call multi-seed wins `"exploratory / in tested checkpoints"`, or bury headline multi-metric wins behind minor toggle caveats.
3. **Audit-scar accumulation**: stapling bookkeeping words, repeated protocol tags, or inline single-sample outliers onto high-salience sentences.

## 1. Three-Bucket Scar Audit & Single Canonical Homes

| Bucket | Symptoms | Required Action |
| :--- | :--- | :--- |
| **1. Internal audit scars (Delete)** | `locally archived`, `audit verdict`, Page-1 caption `Eq. (1)` disclaimers before Method, apologetic verbs (`trailing BaselineB`), piled `zero X / zero Y / zero Z` lists. | Replace with plain positive prose; explain Fig. 1 geometrically; state trade-offs neutrally (`"0.07 dB below BaselineB with 49.0% fewer MACs at 256^2"`). |
| **2. Repeated tags (State once)** | `pure IEEE FP32`, `complete-model`, `(G4 vs L4)`, or key counts repeated across Abstract, Intro, and 5+ captions. | State protocol conventions **once** in Setup (`§3.1`/`§5.1`), full outlier columns in Appendix tables, and regime boundaries **once** in Limitations (`§7`). |
| **3. Load-bearing anchors (Keep)** | Same-paragraph training speedup + inference slowdown symmetry, `at 256^2` on superlinear $O(m^2)$ ops, exact unrounded deltas, local vs. global contraction scope. | **Never delete.** Verify wording against unrounded cells (`0.074` -> `about 0.07 below`, never `within 0.07`). |

## 2. Two-Round Anti-Oscillation Revision Workflow

1. **Lock Story Spine & Claim Envelope**: Before revising, lock 3 sentences in `NOTEBOOK.md` (core mechanism, 3 strongest verified numbers from `verify_manuscript_formal.py --results-to-tex --envelope-out`, and 1 honest boundary).
2. **Run Single-Pass 6-Point De-Packaged Review (1 LLM Call Default; Max 2 Rounds: `V1 -> V2 -> Freeze`)**:
   - Run `review_panel.py <paper.pdf|paper_dir> --out-dir <out> --venue <VENUE>` (defaults to `--personas calibrated`: plain essence -> strip packaging -> 1–6 vote -> `<=3` macro ceiling blockers + `Top 1 Focus Edit`; pass `--personas fair,hostile` only when explicit adversarial stress-testing is needed).
   - **Never touch raw `review_*.json` lists**—implement ONLY `Top 1 Focus Edit` (subtraction) + `Approved Surgical Action List` (`<= 5` items):
     - **`RESTORE_STRENGTH`** (`UNDERSOLD_RESTORE_STRENGTH` blocks freeze): lift Title/Abstract/Intro claims up to the full verified table/theorem ceiling (`Claim == Evidence`).
     - **`REAL_DEFECT`**: surgical number/premise/verb fix or `<=30 min` zero-retraining inference probe.
     - **`CLARITY_SHIELD`**: tighten **1** sentence in `Method`/`Setup`/`Experiments` with **`net_word_delta <= 0`** (forbidden in Abstract closing, Conclusion opening, Intro bullets, or Fig. 1 caption).
   - Refuse all `HUMAN_TOXIC_NITPICK` / `VETO_UNDERSHRINK` items. Stop immediately when `gate=CONVERGED_STOP_REVISING` (or trim repeated disclaimers only on `gate=DESCAR_ONLY`).
3. **Sync EN + ZH, Gate & 90-Second Human Pitch Check**: Apply edits across `sections_{en,zh}` in one pass, run `paper_gate.py PAPER_ROOT --milestone --fix` (`--no-sorry` + `freeze_review.py` at freeze), and inspect compiled PDF Pages 1–2 cold for 90 seconds—confirming an AC can state the paper's strongest verified win in one crisp sentence.
