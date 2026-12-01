# Handoff and archive

Two distinct workflows live here: **(1) Session handoff & white-box walkthrough** (continuing work in a fresh conversation window and keeping the full method transparent to the researcher) and **(2) Verifiable archive bundles** (`handoff.py` byte-hashed ZIP packages when moving artifacts across machines, collaborators, or stage milestones).

## Session handoff and white-box walkthrough

Incremental patch reports ("swapped module X, tuned term Y") quickly turn an evolving codebase into an opaque black box. Whenever you change model/training/inference structure, accumulate `>=2` iterative code tweaks before launching a run, or are asked to explain the current method or generate a `handoff` prompt:

1. **Show the complete system (diagram + plain prose, never diffs alone)**: Pair a clean Mermaid `flowchart` (marking exact input/output tensor shapes, shared weights, and frozen/`stopgrad` boundaries) with plain `file:line`-linked prose across all three stages:
   - **Model architecture**: input tensors and shapes, exact forward operations step by step, parameter count, and output tensors.
   - **Training architecture**: sampled trajectory/window format, rollout depth, which steps carry gradients vs. `detach`, and every active loss term with its weight.
   - **Inference architecture**: test-time visible observations, latent/state initialization, iteration update and stopping rule, prediction/planning readout, and every difference from training.
2. **Emit a copy-pasteable Session Handoff Prompt** (do **not** run `handoff.py` ZIP packing when the researcher only asks for a fresh-window handoff prompt): Output one self-contained fenced `markdown` block written in plain technical-documentation prose (zero buzzwords or chatty filler) covering five items:
   - **Goal & current baseline**: problem statement, evaluation split/denominator, primary metric (`↑`/`↓`), and best verified numbers vs. baselines.
   - **Current full method (Model / Training / Inference)**: current end-to-end formulation and exact source `file:line` locations (state how the code works *now*, not chronological patch history).
   - **Ruled-out dead ends & hard constraints**: tested ideas that failed (with numbers) and active project constraints not to violate.
   - **In-flight jobs & artifacts**: any running local/cloud jobs, task names, log paths, and latest result JSON/checkpoint paths.
   - **Next concrete action**: the single highest-priority step to execute or discuss first in the new session.

## Archive bundle rules (`handoff.py`)

Use [handoff.py](../scripts/handoff.py) when archiving a completed stage or transferring files across machines/collaborators: declare the handoff in a plan, freeze the plan with byte hashes, pack exactly that plan, and let the recipient verify the bundle with zero LLM tokens.

1. **The plan is the index; the bytes are the evidence.** A summary, chat log or status note is never evidence. Every claim names the files that support it, and those files are in the plan with their hashes.
2. **Complete or partial, never implied.** A partial handoff states `partial_reason`. A complete handoff leaves no job running.
3. **Refuted claims stay.** Mark a claim `refuted`, keep its original evidence and name the files that refute it in `refuted_by`. Do not delete the record; the next reader needs to know the route was tried.
4. **Generated results are never edited.** Keep outputs byte for byte, including failed and contradictory ones. A correction is a new file that names the original. A successor plan (`previous_plan_sha256`) fails if a `result` file's bytes changed or a claim disappeared.
5. **Failed approaches carry a reason.** One sentence on why it failed, plus evidence when there is any.
6. **Running jobs carry a status file and a stop condition**, so the recipient can tell a live job from a dead one without guessing.
7. **Verification is a readback, not a replay.** `verify` proves the bundle holds the declared bytes. Rerunning the experiments is a separate, authorized step.
8. **Readable summary for the researcher.** Keep JSON, hashes, and logs for receiving agents; when handing off to the researcher, open with 2–3 plain sentences covering current status, verified results, and any decision needed. Keep internal task IDs, raw CLI flags, exit codes, and log dumps out of the opening paragraph, and give at most 1–2 concrete recommendations.
   - *Bad*: `Task WF-2 COMPLETED; exit=0; sha=ac3ec89; --pytest-target passed 228; check logs.`
   - *Good*: `这两项已经做完并推上远端，测试全绿。接下来只剩一个小决定需要你拍板……`

## Steps

```bash
python scripts/handoff.py check  PLAN.json [--previous OLD.frozen.json]
python scripts/handoff.py freeze PLAN.json --out PLAN.frozen.json        # prints PLAN_SHA256
python scripts/handoff.py pack   PLAN.frozen.json --expect-plan <PLAN_SHA256> --out handoff_<date>.zip
python scripts/handoff.py verify handoff_<date>.zip                      # recipient side
```

`freeze` and `pack` are create-only. `pack` rechecks every hash, writes to a temporary file, reads the bundle back and only then publishes it.

## Plan fields

| Field | Content |
|---|---|
| `schema`, `project`, `purpose` | `handoff-plan/v1`; project name; `handoff` or `archive` |
| `scope`, `partial_reason` | `complete` or `partial` (with the reason) |
| `objective` | The claim or weak proposition the work serves |
| `files` | `{relative/path: {role}}`; roles: code, configuration, input, result, ledger, document, checkpoint, optional |
| `claims` | `id`, `statement`, `status` (proposed, executed, verified, refuted, needs_review), `evidence`, `refuted_by` |
| `failed_approaches` | `id`, `what`, `why`, `evidence` |
| `running_jobs` | `name`, `where`, `status_file`, `stop_condition` |
| `next_actions`, `contributors` | First unresolved step; which agent or person produced which record |
| `previous_plan_sha256` | Digest of the previous frozen plan, for an archive series |

An `executed` or `verified` claim needs at least one evidence file with role result, ledger, checkpoint, input or document.
