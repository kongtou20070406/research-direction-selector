# GPU Queue, Runner, and Worker Session Operations

Operational quick-reference for `research-gate` scripts (keep `SKILL.md` concise and read exact flags here on demand).

## 1. Unified Local + Colab GPU Hub (`scripts/colab_hub.py`)

Never hand-roll ad-hoc `colab_job_vN.sh` wrappers or edit a running `.sh` script in place. Route all local and Colab GPU launches through `colab_hub.py`:

- **Submit a job**: `python skills/research-gate/scripts/colab_hub.py submit --gpus LOCAL,H100,A100,G4 [--high-mem] --repo-root <repo> --script <rel_or_abs_in_repo.py> --out-dir <dir> [--extra-pack "<abs_or_rel>::<dest>,..."] [--setup-cmd "<remote data prep>"] [--after <dep_job_id>]`
  - `--gpus LOCAL` enforces an exclusive thermal (`<=80°C`) and VRAM safety lock by default; add `--share-local` only when lightweight jobs can share VRAM safely after `proofline` + live `nvidia-smi` checks.
  - `--extra-pack` bundles external directories, `scratch/` probes, or cross-repo modules cleanly into the remote stage; `--setup-cmd` runs remote data downloads/caching into persistent `$COLAB_CACHE_DIR` (`/content/_cache` on warm leases) before training; `--after <job_id>` chains follow-up jobs onto the warm GPU once prerequisites finish.
  - Colab tiers (`H100`, `A100`, `G4`, `L4`, `T4`) route primary-account-first with automatic overflow, anti-ban jittered backoff (`503`/`412` cooldowns, 6 h long-circuit on `400 entitlement`, hourly per-account rate cap `COLAB_HUB_MAX_ALLOC_PER_HOUR=24`, and `120s` assign timeout to avoid orphan billing), and detached daemon management.
  - High-tier leases (`H100`, `A100`, `G4`) keep the VM warm with 8-minute heartbeats and auto-release after 2 idle hours (`--idle-lease-sec 7200`). Pre-warm a high-tier GPU anytime via `colab_hub.py warm --gpus H100,A100,G4 [--high-mem]`.
- **Estimate, install daemon & monitor**:
  - `colab_hub.py estimate --gpu A100 --hours 10 --jobs 2` — instant 0-token CU cost forecast against cached pool balances.
  - `colab_hub.py install-daemon` — registers one machine-wide logon `RDS_ColabHub_Daemon` (auto-reloads on script updates, replacing per-project Task Scheduler wrappers).
  - `colab_hub.py status [--json] [--refresh-usage]` — shows accounts, balances, hub jobs, warm leases, cooldowns, unmanaged active VMs outside the hub, and server-side orphan VMs (reapable via `colab-pool reap <endpoint>`).
  - `colab_hub.py attach --session <name> --account <acct> --gpu <tier> --out-dir <dir>` — adopt an existing remote Colab VM into restart-safe monitoring.
  - `colab_hub.py logs <job_id>` / `cancel <job_id>` / `release <session|--all>`.
- **Runner resilience (`scripts/colab_runner.sh`)**:
  - Runs isolated `$STAGE` `--smoke` with `--expect-ckpt` / `--expect-json` before renting GPU time.
  - Local `TERM`/`HUP` detaches without killing the live remote VM so `colab_hub.py` auto-reattaches via `--reattach` and salvages `_salvaged/` artifacts before cleanup.

## 2. Local Preflight, Guards, and Nightly Sync

- **Local idle wait + smoke**: `python skills/research-gate/scripts/command_center.py --wait-gpu-idle --smoke-script <script.py>`
- **PyTorch & data guards (`scripts/torch_guard.py`)**:
  - `assert_numerical_parity(..., min_signal=1e-3)` for `reference/` vs `engine/` forward+backward parity.
  - `validate_cudagraph_loader` for CUDA Graph dataloader safety.
  - `check_data_shortcuts` / `scripts/data_shortcut_probe.py --train <train.npz> --eval <eval.npz>` to block closed-loop policy-inversion shortcuts and assert `∂ŷ_t / ∂a_{>t} == 0`.
- **0-token cross-project nightly refresh**: `python skills/research-gate/scripts/nightly_vault.py --vault <vault>` rebuilds interactive HTML proposition trees, knowledge browser, and unified command center.

## 3. Worker Dispatch & Multi-Turn Session Guard (`scripts/dispatch_gpt.py`)

- **Bounded single-pass coding**: `python scripts/dispatch_gpt.py --repo <repo> --task-id <id> --allow <paths> --protect reference tests --prompt-file <task.md> --pytest-target tests --ledger <ledger.jsonl>`
- **Iterative multi-turn debugging (`codexhost delegate` or repeated worker turns)**:
  1. Snapshot & build locked prompt: `python scripts/dispatch_gpt.py --session-begin --repo <repo> --task-id <id> --allow <paths> --protect reference tests [--prompt-file <task.md>] [--skill ...] [--ledger <ledger.jsonl>]`
  2. Run as many interactive debugging turns as needed in the child thread.
  3. Run automated acceptance & ledger logging: `python scripts/dispatch_gpt.py --session-accept --task-id <id> [--worker-claim PASS] [--evidence <report.md>]` (keeps session state if rejected so the worker can fix and re-verify; clears state on `ACCEPTED`).
  4. Inspect or discard pending sessions with `--session-list` / `--session-abort --task-id <id>`.
