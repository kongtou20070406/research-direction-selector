# Handoff and archive

Two workflows live here: **(1) Session handoff & white-box walkthrough** (continuing in a fresh window without epistemic fossilization) and **(2) Verifiable archive bundles** (`rds handoff freeze/verify` SHA-256 checkpoints across machines, collaborators, or milestones).

## Session handoff and white-box walkthrough

Whenever you change model/training/inference structure, accumulate `>=2` iterative tweaks before launching a run, or are asked to explain the method or emit a `handoff` prompt:

1. **Show the complete system (Mermaid + `file:line` prose, never diffs alone)**: Pair a Mermaid `flowchart` (exact tensor shapes, shared weights, and `stopgrad` boundaries) with plain prose covering:
   - **Model architecture**: input shapes, step-by-step forward ops, parameter count, and outputs.
   - **Training architecture**: window format, rollout depth, gradient vs. `detach` steps, and active loss terms/weights.
   - **Inference architecture**: visible observations, state init, iteration/stopping rule, readout, and train-vs-test differences.
2. **Emit a 4-Column Anti-Fossilization Session Handoff** (do **not** pack an archive bundle for a chat handoff): Output one fenced `markdown` block split into 4 explicit sections so guesses never harden into facts across rollovers:
   - **`Verified Facts`**: Directly observed numbers (`n`, baseline, `↑`/`↓`), current Model/Training/Inference formulation, live jobs, and ruled-out dead ends — **each item MUST carry a raw pointer** (`file:line`, `run_id`/receipt, `RESULTS.json`, `obelisk:`/`session:`, or URL/arXiv). Never label `LOCKED`/`LOCKED DESIGN` without a raw pointer.
   - **`Agent Inferences`**: Working hypotheses, untested causal explanations, and provisional plans — **never promoted to `Verified Facts` by repetition** across handoffs without new evidence.
   - **`Open Conflicts`**: Unresolved contradictions, competing explanations, or active `challenges` edges in `program.json`.
   - **`Unverified Criteria` + `Exact Next Step`**: Unrun acceptance/falsification criteria, followed by the single concrete next action.
3. **Downstream deterministic verification**: Verify checkpoint integrity and graph staleness with `rds handoff verify [--root .] [--checkpoint-id <id>] [--branch <branch>]` and check prose hygiene with `rds doc audit <handoff.md>`.

## Archive bundle rules (`rds handoff`)

Use `rds handoff pack/verify/freeze/status` (backed by `ctx_bus` checkpoints and `ctx_graph` SHA-256 verification) when archiving a stage or transferring artifacts:

1. **Bytes are the evidence**: Every verified claim links to hash-verified nodes/blobs in `.rds/context_graph/`; keep `refuted` claims and `dead_end` nodes with explicit failure boundaries.
2. **Immutable results & explicit scope**: Never edit generated result bytes (`verify` rejects tampered graph/blob digests or stale pinned premises).
3. **Plain researcher summary**: Open researcher handoffs with 2–3 plain sentences on status, verified results, and 1–2 concrete decisions—no raw task IDs, CLI flags, or exit codes.

```bash
rds handoff pack --root . --goal "<goal>"
rds handoff verify --root .
```
