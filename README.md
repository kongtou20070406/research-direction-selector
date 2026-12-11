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

**A low-friction research exoskeleton and 0-token verification suite for a one-person AI research fleet — built to advance the scientific frontier, not mass-produce AutoResearch slop.**

</div>

RDS pairs one human researcher and a **Lead model** (hypothesis design, mechanism modeling, prose, figure craft) with parallel engineering workers, an external frontier aligner, and an automatic zero-context Cold-Read PI across Claude Code, Codex, Antigravity, Cursor, or any CLI agent.

> **Early-bail caveat:** RDS is **not** an unattended AutoResearch bot that mutates hyperparameters overnight and auto-generates plausible papers. You keep scientific direction, taste, and assumption-breaking; RDS automates anti-silo literature alignment, sunk-cost blind-spot detection, GPU/storage safety, and deterministic publication gates.

## What RDS champions

1. **Human Exoskeleton, Not AutoResearch Slop:** Humans decide what problem matters and when to throw away a flawed assumption; AI handles mechanical verification, parallel engineering, and evidence gathering behind locked test SHAs.
2. **Automatic Zero-Context Cold-Read PI (Breaks Sunk-Cost Tunnel Vision):** Long executing sessions lock AI assistants into patching what they just built. RDS automatically inspects project state and the AI's latest report (0 tokens, `<5 ms`) for 4 real traps — *fragmented patchwork*, *unexplained failure boundaries*, *stacking/tuning stalls*, and *upstream-vs-downstream metric splits* — and spawns a detached zero-history Cold-Read PI (`rds review --mode challenge`) that hands **both the main AI and the researcher** 1–2 sharp PI questions without the user needing to think of them first.
3. **Stand on the Shoulders of Giants (`rds frontier align`):** Before proposing a new mechanism or loss, RDS cross-expands queries, retrieves live recent papers (arXiv/OpenAlex/S2) with strict ID anti-hallucination checks, dissects prior weaknesses, and surfaces borrowable primitives and traps to skip.
4. **0-Token Deterministic Gates Before GPU Hours or Submission:** Numeric provenance (`RESULTS.json` / `number_provenance.json`), pure-vector printed-font figure gates, prose-locked LaTeX typesetting, claim-before-code audits, and conflict-free local/SSH GPU leases run deterministically before compute or review tokens are spent.

## Pick your footprint (low-friction start)

Start with the lightest track that fits your week — every other module stays invisible until you need it:

| Footprint | Best for | What you actually use (global `rds` CLI) |
|---|---|---|
| **1. Paper & Figures Only** | Drafting, blind review, pure-vector figures, and LaTeX layout | `rds verify`, `rds review`, `rds fig <compose\|audit\|joint>`, `rds typeset` (zero hooks, zero vault) |
| **2. Active Experiment Loop (`probe` / `paper`)** | Hypothesis testing, anti-reinvention, and breaking local stalls | Add `rds status`, `rds frontier align`, `rds ask`, auto Cold-Read PI, and `rds resources preflight` |
| **3. Multi-Project Fleet (`program`)** | Long-horizon multi-paper inquiry with local + remote GPUs | Add `program.json` 4-state DAG, 6-tab HTML/Obsidian cockpit (`rds hub`), and optional hooks |

## What it looks like in practice

You talk to your Lead model in plain language. RDS works silently through **6 Core Obelisk-style CLI Verbs** (`status`, `frontier`, `ask`, `verify`, `review`, `ops` — all 40 specialist aliases stay 100% callable):

| What happens in your workflow | What runs silently behind the scenes | 0-token deterministic gate |
|---|---|---|
| You ask for progress or a decision | `rds status --ai` syncs `.rds/hub_state.json`, freshness radar, and `research-lead` plain-language A/B cards | Stale-ledger radar + `rds plain` (A/B options & 27 machine-draft habits) |
| AI drifts into patchwork, stalls, or wraps a failure | `rds_cold_read.py` inspects state + the AI's latest report automatically and spawns a zero-context Cold-Read PI | Dual-channel alert (`additionalContext` + user banner) with 1–2 sharp PI questions |
| You propose a new mechanism or loss | `rds frontier align` expands queries, fetches live papers, and maps borrowable primitives & prior weaknesses | Anti-hallucination ID allowlist + local KB anti-reinvention check |
| You launch GPU runs or parallel workers | `rds resources preflight` probes local/SSH GPUs with FIFO queue mutex; `rds ask` isolates workers behind test SHAs | Conflict-free `(host, gpu)` lease + OS-drive scratch cap (`<= 5 GB`) + streaming idle watchdog |
| You draft, polish, or freeze a paper | `rds review` (Gate 1 Pitch -> Gate 2 Evidence/Amplify Triage -> Gate 3 Blind A/B) + claim-before-code audit | `rds verify` (`paper_gate`, `manuscript_formal`, `polish_diff` fact lock, `verify_bib`, `layout_audit`) |
| You build publication figures | 2-pass auto-cell hybrid HTML/SVG + Matplotlib compositor (`rds fig compose`) + context-coupled narrative audit (`rds fig joint`) | Pure-vector DOM/PDF gate (`getScreenCTM()` printed font floor, Type-3/anonymity, manifest-prose sync) |

Direct terminal or CI usage (available globally from any directory after `rds setup`):

```bash
rds status --ai                                          # 10-second decision pulse + automatic PI trap questions
rds frontier align "recurrent latent reasoning"          # Standing-on-shoulders live paper alignment + prior weaknesses
rds review --mode challenge                              # Zero-context Cold-Read PI against sunk-cost blind spots
rds verify paper/ --stage language --code src/ --with-paper  # One-shot deterministic audit (provenance, narrative, layout, code)
rds fig compose fig1.html --charts chart_gen.py --out fig1.pdf # 2-pass auto-cell pure-vector hybrid compositor
rds ops install-cli                                      # Install/refresh portable global `rds` shim in ~/.local/bin
```

## Quickstart

RDS works out of the box with global CLI checks and standard agent skills — background hooks are **optional and non-intrusive**.

### Option A: Paste this prompt to your Coding Agent (recommended)

Paste into Claude Code, Codex, Antigravity, Cursor, or Gemini CLI. Your agent probes your hardware first (zero edits), confirms options in one message, and completes setup non-interactively:

```text
Install and configure Research Direction Selector (https://github.com/kongtou20070406/research-direction-selector) in my local tools folder:
1. Clone the repo (if not already cloned) and run `python scripts/bootstrap.py setup --report-json` to auto-probe CPU/RAM/GPU, SSD/HDD storage tiers, Python environment, agent skill folders, model backend, and missing optional packages without changing any files.
2. Summarize what is already present (including recommended CPU/GPU everyday-use guardrails and hot-SSD / cold-HDD storage tiers keeping OS-drive scratch <= 5 GB) and ask me in one short message:
   - Which footprint I want: Paper/Figures only (`minimal`), Active Experiment Loop (`standard`), or Full Multi-Project Cockpit (`full`)?
   - Confirm auto-probed CPU/GPU/storage guardrails and optional Python extras (`paper`, `formal`, or `all`)?
   - Which optional companions to install: Proofline, Obelisk (Node >=22.13), and/or Cadence (`paper-ai-detector`)?
   - Whether to link an Obsidian/notes folder (`--vault`), enable the automatic External Frontier Brain (`--enable-frontier-brain`), and initialize my first project (`probe`, `paper`, or `program`).
3. After I confirm, run `python scripts/bootstrap.py setup --yes` with my chosen flags (which also installs the global `rds` CLI shim into `~/.local/bin`), then verify with `rds doctor --env --no-tasks`.
```

### Option B: Install from your terminal

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

python scripts/bootstrap.py setup        # Detects backend, links skills, and installs global `~/.local/bin/rds` shim
pip install -e ".[all]"                  # Optional: installs paper/formal Python extras
rds init path/to/your-project --mode probe
rds doctor --env --no-tasks
```

Full prerequisites, multi-backend routing (`codex` / `claude` / `openai-http` / `magpie`), non-interactive flags, legacy project migration (`rds migrate`), and optional hooks live in [DEPLOY.md](DEPLOY.md).

## Core design principles

1. **Lead intellectual independence & Cold-Read anti-sycophancy:** The Lead model forms a mechanism-grounded prior before reading worker outputs, demands raw verifiable evidence (tests, counterexamples, Z3/Lean certificates), and receives zero-context Cold-Read PI challenges whenever tunnel-vision traps appear.
2. **Code purity & parity (`reference/` vs. `engine/`):** Keep core models in minimal native PyTorch under `reference/` (1:1 with paper equations). Isolate `Triton`/`CUDA`/`torch.compile` optimizations in `engine/` behind forward+backward numerical parity gates.
3. **Formal provenance, figure craft & clinical taste:** Numbers bind to `RESULTS.json` / `number_provenance.json`, figures pass pure-vector & printed-size gates before visual review, and all agents share the 3-anchor Clinical Epistemic Core (Popper, Campbell & Stanley, Feynman) via `rds taste`.
4. **Single source of truth for human & AI:** Human-facing project state stays in 3 files (`GOAL.md`, `BELIEFS.md`, `RESULTS.json`). `rds hub` compiles one canonical `.rds/hub_state.json` into Obsidian Markdown, the 6-tab HTML cockpit (`00-科研指挥台.html`), and `rds status --ai`.

Layer boundaries (`scripts/` vs. `skills/` vs. `extras/`), CI module-size budgets (`<= 1,000` lines, 0 legacy exceptions), and the full CLI surface are specified in [CHARTER.md](CHARTER.md).

## Recommended companion tools

RDS pairs naturally with three dedicated open-source companions (all optional):

- **[Proofline](https://github.com/kongtou20070406/proofline)** — Zero-GPU PyTorch Roofline profiler with machine-checked Z3 + Lean 4 latency-bound certificates between `reference/` and `engine/`.
- **[Obelisk](https://github.com/tommy0103/obelisk)** — Queryable local SQLite memory over past coding-agent sessions and subagents for cross-session and post-compaction evidence recall.
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — Pure-CPU (~0.12 s/paper), content-lexicon-blind 1D wavelet paragraph cadence advisor mounted non-blockingly as `rds cadence`.

## Upgrading & v6 archive

- **Seamless upgrades:** Safe minor updates auto-apply via `post-merge` hooks and `rds sync` (zero custom-config loss, zero chat nagging); only major jumps or missing guardrails prompt once via `rds setup --upgrade` (see [DEPLOY.md](DEPLOY.md)).
- **Legacy v6 archive:** The earlier `v6.3.0` codebase (`native/`, `rds_models/`, `schemas/`) is preserved intact on the [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) branch.

## Contributing

Contributions, issue reports, and workflow improvements are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under the [Apache License 2.0](LICENSE). Upstream attribution records under `skills/paper-write/references/ars/` remain subject to their upstream [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) non-commercial license; plain-language supervision rules and 27 machine-draft habit checks under `skills/research-lead/` are adapted from [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit) under the MIT License.
