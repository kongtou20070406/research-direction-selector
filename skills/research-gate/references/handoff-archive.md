# Handoff and archive

Two workflows live here: **(1) Session handoff & white-box walkthrough** (continuing in a fresh window without epistemic fossilization) and **(2) Verifiable archive bundles** (`program.py freeze/verify` SHA-256 packages across machines, collaborators, or milestones).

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
3. **Downstream deterministic verification**: Check every handoff block with `rds program handoff-check <handoff.md> [--prev <prev_handoff.md>] [--root .] [--program program.json]` (Exit-1 on `UNGROUNDED_VERIFIED_FACT`, `DANGLING_EVIDENCE_POINTER`, `INFERENCE_FOSSILIZED`, or `UNGROUNDED_LOCKED_CLAIM`).

## Archive bundle rules (`program.py freeze/verify`)

Use [program.py](../scripts/program.py) when archiving a stage or transferring artifacts:

1. **Bytes are the evidence**: Every `executed`/`verified` claim names hash-verified `files`/`artifacts` in `PLAN.json`; keep `refuted` claims and `failed_approaches` with reasons.
2. **Immutable results & explicit scope**: Never edit generated result bytes (`verify` rejects mutated files).
3. **Plain researcher summary**: Open researcher handoffs with 2–3 plain sentences on status, verified results, and 1–2 concrete decisions—no raw task IDs, CLI flags, or exit codes.

```bash
python skills/research-gate/scripts/program.py freeze PLAN.json --out PLAN.frozen.json
python skills/research-gate/scripts/program.py verify PLAN.frozen.json
```

## Upstream Obelisk memory & evidence bridge (`rds recall`)

`rds recall` (`rds/memory/obelisk.py`) bridges local cognitive Markdown files (project `GOAL/BELIEFS/NOTEBOOK/DECISIONS` and Vault notes) directly to upstream `@obelisk-apps/cli` (`--search`, `--query`, `--attune`) without opening SQLite directly or maintaining a second database:

- **Read-only retrieval & evidence provenance**: `rds recall [query]` (sessions), `rds recall memories [english query]` (`memories()` FTS5 over English `summary` + `path`), `rds recall context <uuid>` (`context()` + optional `--raw-offset`), and `rds recall file-history <path>`.
- **Controlled `--attune` writes (dry-run by default)**: `rds recall remember <file.md> --summary "<pure English summary>" [--anchor A ...] [--apply]` and `rds recall forget <id> --reason "<why>" [--apply]`. Always validates file existence and pure-English `summary` (upstream Obelisk rejects CJK in `summary`; place CJK/ID tokens in `--anchor`) and never mutates without explicit `--apply`.
- **Read-only reconciliation**: `rds recall sync-plan [--vault DIR] [--json]` partitions local cognitive Markdown files into `synced`, `unregistered`, and `stale_memories` (missing on disk) with zero writes.
