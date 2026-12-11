English · [简体中文](README.zh-CN.md)

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/rds-hero-dark.svg">
  <img src=".github/assets/rds-hero-light.svg" alt="Research Direction Selector" width="100%">
</picture>

# Research Direction Selector (RDS)

[![license](https://img.shields.io/badge/license-Apache%202.0-blue.svg?style=flat-square)](LICENSE)
[![tests](https://github.com/kongtou20070406/research-direction-selector/actions/workflows/test.yml/badge.svg?branch=main&event=push)](https://github.com/kongtou20070406/research-direction-selector/actions/workflows/test.yml)
[![stars](https://img.shields.io/github/stars/kongtou20070406/research-direction-selector?style=flat-square)](https://github.com/kongtou20070406/research-direction-selector/stargazers)
[![v6-legacy](https://img.shields.io/badge/v6%20archive-legacy%2Fv6-lightgrey.svg?style=flat-square)](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6)

**A low-friction research workflow and 0-token verification tool belt that offloads engineering plumbing, literature tracking, and blind-spot auditing—leaving researchers free to focus on hypotheses, mechanisms, and experiments.**

</div>

RDS pairs one researcher and a **Lead model** (hypothesis design, mechanism modeling, prose, figures) with parallel engineering workers, a live literature aligner, and a zero-context Cold-Read reviewer across Claude Code, Codex, Antigravity, Cursor, or any CLI agent.

> **Scope & non-goals (30-second fit check):** RDS is **not** an unattended AutoResearch loop that mutates hyperparameters overnight and auto-generates papers. Direction, problem selection, and assumption-breaking stay with the researcher; RDS handles isolation, literature alignment, compute safety, and deterministic verification.

## What RDS handles for you

1. **Offload engineering & operational overhead:** Human-facing project state stays in 3 files (`GOAL.md`, `BELIEFS.md`, `RESULTS.json`). Worker isolation behind locked test hashes, conflict-free local/SSH GPU leases, and OS-drive scratch caps (`<= 5 GB`) run silently in the background.
2. **Zero-context Cold-Read thinking prompts:** Long sessions lock executing agents into sunk-cost inertia. RDS scans project state and the agent's latest report (0 tokens, `<5 ms`) for 4 structural failure modes—*fragmented patchwork*, *unexplained failure boundaries*, *stacking on a plateau*, and *upstream-vs-downstream metric splits*—and optionally spawns a zero-history Cold-Read worker (`rds review --mode challenge`) that surfaces 1–2 concise angles for both the Lead model and the researcher.
3. **Grounded literature alignment (`rds frontier align`):** Before introducing a new loss or module, RDS cross-expands queries, retrieves recent papers with strict ID allowlist checks, extracts prior limitations, and identifies reusable primitives and known dead ends.
4. **0-token verification prior to compute or submission:** Numeric provenance, pure-vector printed-size figure gates, prose-locked LaTeX layout audits, and claim-before-code checks execute deterministically before GPU hours or review tokens are spent.

## What it looks like in practice

You interact with your Lead model in plain language; RDS exposes **6 Core CLI Verbs** (`status`, `frontier`, `ask`, `verify`, `review`, `ops`, with all specialist aliases preserved):

| Research task | Background execution | Deterministic check |
|---|---|---|
| Review cross-track status | `rds status --ai` compiles one canonical state pulse with staleness alerts and A/B decision options | Stale-ledger radar + A/B & machine-draft habit checks (`rds plain`) |
| Counter sunk-cost drift | 0-token trap scan + optional zero-context Cold-Read worker (`rds review --mode challenge`) | Deduplicated 1–2 thinking prompts to both Lead model and researcher |
| Vet a new mechanism or loss | `rds frontier align` retrieves recent papers, dissects prior weaknesses, and queries local notes | Candidate-ID anti-hallucination filter + anti-reinvention pre-check |
| Delegate code or launch GPU runs | `rds ask` isolates workers behind test hashes; `rds resources preflight` coordinates local/SSH GPUs | Conflict-free `(host, gpu)` FIFO lease + scratch cap (`<= 5 GB`) + idle watchdog |
| Draft, polish, or freeze a manuscript | Three human gates: Page-1 Pitch -> Evidence/Amplification Triage -> Blind A/B Compare (`rds review`) | `rds verify` (citations, numeric provenance, prose-locked fact diff, layout) |
| Produce publication figures | 2-pass auto-cell HTML/SVG + Matplotlib compositor (`rds fig compose`) + joint audit (`rds fig joint`) | Pure-vector DOM/PDF printed font floor, anonymity, and manifest-prose sync |

Direct CLI or CI invocation (globally available after `rds setup`):

```bash
rds status --ai                                              # 10-second state pulse + thinking prompts when traps fire
rds frontier align "recurrent latent reasoning"              # Live paper alignment, reusable primitives & prior weaknesses
rds review --mode challenge                                  # Zero-context Cold-Read review of hidden assumptions
rds verify paper/ --stage language --code src/ --with-paper  # One-shot deterministic audit (numbers, narrative, layout, code)
rds fig compose fig1.html --charts chart_gen.py --out fig1.pdf
rds ops install-cli                                          # Install/refresh portable global `rds` shim in ~/.local/bin
```

## Quickstart

RDS runs out of the box with the global `rds` CLI and standard agent skills; background hooks are **optional**.

### Option A: Paste this prompt to your Coding Agent (recommended)

Paste into Claude Code, Codex, Antigravity, Cursor, or Gemini CLI. The agent probes the environment first (zero edits), confirms options in one message, and completes setup non-interactively:

```text
Install and configure Research Direction Selector (https://github.com/kongtou20070406/research-direction-selector) in my local tools folder:
1. Clone the repo (if not already cloned) and run `python scripts/bootstrap.py setup --report-json` to auto-probe CPU/RAM/GPU, SSD/HDD storage tiers, Python environment, agent skill folders, model backend, and missing optional packages without changing any files.
2. Summarize what is already present (including recommended CPU/GPU everyday-use guardrails and hot-SSD / cold-HDD storage tiers keeping OS-drive scratch <= 5 GB) and ask me in one short message:
   - Confirm the auto-probed CPU/GPU/storage guardrails and which optional Python extras to install (`paper`, `formal`, or `all`)?
   - Which optional companions to install: Proofline, Obelisk (Node >=22.13), and/or Cadence (`paper-ai-detector`)?
   - Whether to link an Obsidian/notes folder (`--vault`), enable the automatic External Frontier Brain (`--enable-frontier-brain`), and initialize my first project (`probe`, `paper`, or `program`).
3. After I confirm, run `python scripts/bootstrap.py setup --yes` with my chosen flags (which also installs the global `rds` CLI shim into `~/.local/bin`), then verify with `rds doctor --env --no-tasks`.
```

### Option B: Install from your terminal

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

python scripts/bootstrap.py setup        # Detects backend, links skills, and installs global `~/.local/bin/rds`
pip install -e ".[all]"                  # Optional: installs paper/formal Python extras
rds init path/to/your-project --mode probe   # Modes: probe | paper | program
rds doctor --env --no-tasks
```

Prerequisites, multi-backend routing (`codex` / `claude` / `openai-http` / `magpie`), legacy migration (`rds migrate`), and optional hook snippets are documented in [DEPLOY.md](DEPLOY.md).

## Core design principles

1. **Independent verification & zero-context review:** The Lead model forms a mechanism-grounded prior before inspecting worker outputs, requires reproducible raw evidence (tests, counterexamples, Z3/Lean certificates), and pairs with a zero-context Cold-Read reviewer to counter sunk-cost drift.
2. **Reference vs. engine separation:** Core models remain in minimal native PyTorch under `reference/` (1:1 with paper equations); `Triton`/`CUDA`/`torch.compile` kernels live in `engine/` behind forward+backward numerical parity gates.
3. **Provenance, vector figure gates & clinical epistemology:** Reported numbers bind to `RESULTS.json` / `number_provenance.json`, figures pass pure-vector printed-size gates before visual review, and agents share the 3-anchor Clinical Epistemic Core (Popper, Campbell & Stanley, Feynman) via `rds taste`.
4. **Single source of truth:** Human-facing state stays in `GOAL.md`, `BELIEFS.md`, and `RESULTS.json`. `rds hub` compiles one canonical `.rds/hub_state.json` into Obsidian Markdown, the 6-tab HTML dashboard, and `rds status --ai`.

Layer boundaries (`scripts/` vs. `skills/` vs. `extras/`), CI module budgets (`<= 1,000` lines, 0 legacy exceptions), and the full CLI surface are specified in [CHARTER.md](CHARTER.md).

## Recommended companion tools

RDS integrates with three optional open-source companions:

- **[Proofline](https://github.com/kongtou20070406/proofline)** — Zero-GPU PyTorch Roofline profiler with machine-checked Z3 + Lean 4 latency-bound certificates between `reference/` and `engine/`.
- **[Obelisk](https://github.com/tommy0103/obelisk)** — Queryable local SQLite index over past coding-agent sessions and subagents for cross-session and post-compaction evidence recall.
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — Pure-CPU (~0.12 s/paper), lexicon-blind 1D wavelet paragraph cadence analyzer mounted non-blockingly as `rds cadence`.

## Upgrading & v6 archive

- **Upgrades:** Safe minor updates auto-apply via `post-merge` hooks and `rds sync` without overwriting custom settings; major version jumps or new guardrails prompt once via `rds setup --upgrade` (see [DEPLOY.md](DEPLOY.md)).
- **Legacy v6 archive:** The `v6.3.0` codebase (`native/`, `rds_models/`, `schemas/`) is preserved on [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6).

## Contributing

Contributions, issue reports, and workflow improvements are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under the [Apache License 2.0](LICENSE). Upstream attribution records under `skills/paper-write/references/ars/` remain subject to their upstream [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) non-commercial license; plain-language supervision rules and 27 machine-draft habit checks under `skills/research-lead/` are adapted from [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit) under the MIT License.
