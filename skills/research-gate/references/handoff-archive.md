# Handoff and archive

Two workflows live here: **(1) Session handoff & white-box walkthrough** (continuing in a fresh window while keeping the system transparent) and **(2) Verifiable archive bundles** (`handoff.py` SHA-256 ZIP packages across machines, collaborators, or milestones).

## Session handoff and white-box walkthrough

Whenever you change model/training/inference structure, accumulate `>=2` iterative tweaks before launching a run, or are asked to explain the method or emit a `handoff` prompt:

1. **Show the complete system (Mermaid + `file:line` prose, never diffs alone)**: Pair a Mermaid `flowchart` (exact tensor shapes, shared weights, and `stopgrad` boundaries) with plain prose covering:
   - **Model architecture**: input shapes, step-by-step forward ops, parameter count, and outputs.
   - **Training architecture**: window format, rollout depth, gradient vs. `detach` steps, and active loss terms/weights.
   - **Inference architecture**: visible observations, state init, iteration/stopping rule, readout, and train-vs-test differences.
2. **Emit a self-contained Session Handoff Prompt** (do **not** run `handoff.py` ZIP packing for a chat handoff): Output one fenced `markdown` block covering (a) goal, split/denominator, primary metric (`↑`/`↓`), and best verified numbers vs. baselines; (b) current Model/Training/Inference formulation with `file:line` pointers; (c) ruled-out dead ends & hard constraints; (d) live jobs, logs, and checkpoints; and (e) the single next action.

## Archive bundle rules (`handoff.py`)

Use [handoff.py](../scripts/handoff.py) (`schema: "handoff-plan/v1"`) when archiving a stage or transferring artifacts:

1. **Bytes are the evidence**: Every `executed`/`verified` claim names hash-verified `result`/`ledger`/`checkpoint`/`input`/`document` files in `PLAN.json`; keep `refuted` claims with `refuted_by` and `failed_approaches` with reasons.
2. **Immutable results & explicit scope**: Never edit generated result bytes (`previous_plan_sha256` rejects mutated results or dropped claims). Declare `complete` (zero `running_jobs`) or `partial` (`partial_reason` + `running_jobs` status/stop files).
3. **Plain researcher summary**: Open researcher handoffs with 2–3 plain sentences on status, verified results, and 1–2 concrete decisions—no raw task IDs, CLI flags, or exit codes.

```bash
python skills/research-gate/scripts/handoff.py check  PLAN.json [--previous OLD.frozen.json]
python skills/research-gate/scripts/handoff.py freeze PLAN.json --out PLAN.frozen.json
python skills/research-gate/scripts/handoff.py pack   PLAN.frozen.json --expect-plan <PLAN_SHA256> --out handoff_<date>.zip
python skills/research-gate/scripts/handoff.py verify handoff_<date>.zip
```
