# GPU Queue, Runner, and Worker Session Operations

Operational quick-reference for `research-gate` scripts (keep `SKILL.md` concise and read exact flags here on demand).

## 1. Unified Local + Colab GPU Hub (`scripts/colab_hub.py`)

Never hand-roll ad-hoc `colab_job_vN.sh` wrappers or edit a running `.sh` script in place. Route all local and Colab GPU launches through `colab_hub.py`:

- **Submit a job**: `python skills/research-gate/scripts/colab_hub.py submit --gpus LOCAL,H100,A100,G4 [--high-mem] --repo-root <repo> --script <rel_or_abs_in_repo.py> --out-dir <dir> [--stage explore|stage1|stage2] [--table-plan <file>] [--extra-pack "<abs_or_rel>::<dest>,..."] [--setup-cmd "<remote data prep>"] [--after <dep_job_id>] [--then-eval <eval.py> --then-eval-args "..."]`
  - `--gpus LOCAL` enforces an exclusive thermal (`<=80°C`) and VRAM safety lock by default; add `--share-local` only when lightweight jobs can share VRAM safely after `proofline` + live `nvidia-smi` checks.
  - `--stage stage2` (multi-seed main-table runs) or `--table-plan <file>` enforces `data_shortcut_probe.py --check-table-plan` before queueing (`explore`/`stage1` exempt); `--extra-pack` bundles external files/dirs into both smoke and remote runs; `--setup-cmd` caches data in `$COLAB_CACHE_DIR`; `--after` chains on `done` jobs; `--then-eval` chains eval on the warm VM and auto-releases ephemeral L4/T4 leases when finished (repeat identical crashes trip the submit breaker; `--force` overrides).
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
  - All background daemons and watchers suppress Windows console flashes (`CREATE_NO_WINDOW`) and keep Toast notifications silent by default (set `RDS_TOAST_NOTIFY=1` only if desktop banners are explicitly wanted).

### 1.1 Private Dataset Cache Template (`rclone` + `$COLAB_CACHE_DIR`)

For 2–10 GB private datasets that cannot use public HuggingFace CDN mirrors, keep credentials outside git and pull once into the warm-lease persistent cache (`/content/_cache`, exported as `$COLAB_CACHE_DIR`):

1. **One-time local setup** (outside any repo): install `rclone` (`winget install Rclone.Rclone` or Linux package manager), run `rclone config` to create a named remote (e.g. `gdrive`), and upload archives to `gdrive:rds_datasets/<dataset>.zip`.
2. **Pass a read-only config at submit time** via `--extra-pack` + idempotent `--setup-cmd` (skips download when `.ready` already exists on a reused warm VM):
   ```bash
   python skills/research-gate/scripts/colab_hub.py submit --gpus A100,G4 \
     --repo-root <repo> --script <train.py> --out-dir <out> \
     --extra-pack "<local_rclone_conf>::.rclone.conf" \
     --setup-cmd 'if [ ! -f "$COLAB_CACHE_DIR/ds.ready" ]; then command -v rclone >/dev/null || (curl -fsSL https://rclone.org/install.sh | bash); rclone --config .rclone.conf copy gdrive:rds_datasets/ds.zip "$COLAB_CACHE_DIR/" && unzip -qo "$COLAB_CACHE_DIR/ds.zip" -d "$COLAB_CACHE_DIR/ds" && touch "$COLAB_CACHE_DIR/ds.ready"; fi'
   ```
   Never commit `.rclone.conf` or tokens to git; keep them under `~/.config/rclone/` and pass read-only via `--extra-pack` only when a job needs private remote storage.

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

## 4. Parallel Session Write-Scope Board (`scripts/sessions.py`)

When multiple tabs work in the same repo, claim the write scope before editing shared directories (`dispatch_gpt.py` claims and releases worker scopes automatically):

- Claim: `python scripts/sessions.py claim <session_or_task_id> --project <repo> --task "<short summary>" --scope <dir_or_file ...>`
- Check / list / release: `python scripts/sessions.py list --project <repo>` · `python scripts/sessions.py release <id> --project <repo>`
- Active claims and overlap warnings surface automatically in the next turn's project brief (`experience_brief.py`).
