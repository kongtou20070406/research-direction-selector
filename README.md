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

**A human-AI research co-creation tool system for coding agents: keep creative authorship, thesis selection, and scientific judgment with you while offloading repetitive plumbing, literature checks, and 0-token verification.**

</div>

RDS sits quietly behind Claude Code, Codex, Antigravity, Cursor, or any CLI agent. You co-create the scientific question, core mechanism, and `Main | Appendix | Next-Paper` curation cut in plain language; RDS handles worker isolation (`rds ask --fast` / `rds swarm`), GPU/storage safety, recent-paper alignment, candidate staging, and 0-token verification before you burn compute or freeze a manuscript.

> **Scope (30-second fit check):** RDS is **not** an unattended AutoResearch bot that sweeps hyperparameters overnight and dumps unreviewed 12-page papers. It is a co-creation tool system that amplifies researcher agency while eliminating engineering and verification toil.

## Why use RDS

1. **Low friction by default:** Talk to your agent normally—human-facing project state stays in 3 plain files (`GOAL.md`, `BELIEFS.md`, `RESULTS.json`), and the global `rds` CLI boils down to 6 core verbs (`status`, `frontier`, `ask`, `verify`, `review`, `ops`). Background hooks are optional.
2. **Less operational babysitting:** Locks test files before delegating code edits, checks local/SSH GPUs with FIFO leases so runs do not collide, and keeps OS-drive scratch under 5 GB.
3. **Less reinvention & fewer blind spots:** `rds frontier align` pulls recent papers with strict ID checks before you build a new module, and isolated blind reviews (`rds review`) or independent critiques (`rds ask`) challenge your framing without carrying chat history.
4. **0-token verification before compute or submission:** Plain Python scripts catch numeric drift, broken citations, vector figure font defects, and LaTeX overflow before you spend GPU hours or review quota.

## What it looks like in practice

Most of the time you do not type commands—your agent calls `rds` behind the scenes and shows you results and decision options:

| What you are doing | What runs quietly | 0-token check |
|---|---|---|
| Checking progress across tasks | `rds status --ai` reads one state file and flags stale notes or stalled runs | Ledger staleness + plain-language A/B checks (`rds plain`) |
| Vetting a new idea or loss | `rds frontier align` fetches recent papers, lists prior limitations, and checks local notes | Strict paper-ID allowlist + duplicate-work check |
| Delegating code or launching GPU runs | `rds ask` isolates workers behind test hashes; `rds resources preflight` coordinates local/SSH GPUs | Conflict-free `(host, gpu)` lease + scratch cap (`<= 5 GB`) + idle watchdog |
| Drafting, revising, or freezing a paper | Page-1 pitch check, evidence-vs-prose triage, and blind A/B compare (`rds review`) | `rds verify` (citations, numeric provenance, prose-locked diff, layout) |
| Making conference figures | Hybrid HTML/SVG + Matplotlib compositor (`rds fig compose`) and vector/visual checks (`rds fig audit`, `rds fig readability`) | Pure-vector printed font floor, anonymity, and caption/ink readability |

When you want to run commands directly from a terminal or CI (available globally after `rds setup`). Commands are labeled by resource tier (`[0-token]`, `[network]`, `[model]`):

```bash
rds status --ai                                              # [0-token] 10-second project pulse
rds frontier align "recurrent latent reasoning"              # [network+model] Check recent papers & prior limitations
rds verify paper/ --stage language --no-sorry                # [0-token] Deterministic manuscript, provenance, bib & PDF checks
rds verify paper/ --code src/ --with-paper                   # [model] Isolated model-assisted experiment code audit
rds doctor --hygiene                                         # [0-token] Context-hygiene, rule-bloat & orphan-script audit
rds fig compose fig1.html --charts chart_gen.py --out fig1.pdf  # [0-token] Hybrid HTML/SVG + Matplotlib vector compositor
rds quota --sync-models                                      # [0-token] Preview model-family freshness upgrades (--apply to save)
rds ops update --check                                       # [0-token] Distributed status check for RDS + companions (`--apply` to fast-forward & sync)
rds ops install-cli                                          # [0-token] Install or refresh ~/.local/bin/rds
```

## Quickstart

### Option A: Paste this prompt to your Coding Agent (recommended)

Paste into Claude Code, Codex, Antigravity, Cursor, or Gemini CLI. The agent checks your machine first without changing files, confirms choices in one short message, and finishes setup:

```text
Install and configure Research Direction Selector (https://github.com/kongtou20070406/research-direction-selector) in my local tools folder:
1. Clone the repo (if not already cloned) and run `python scripts/bootstrap.py setup --report-json` to inspect CPU/RAM/GPU, SSD/HDD storage tiers, Python environment, agent skill folders, model backend, and missing optional packages without changing any files.
2. Summarize what is already present (including recommended CPU/GPU guardrails and hot-SSD / cold-HDD storage tiers keeping OS-drive scratch <= 5 GB) and ask me in one short message:
   - Confirm the auto-probed CPU/GPU/storage guardrails and which optional Python extras to install (`paper`, `formal`, or `all`)?
   - Which optional companions to install: Proofline, Obelisk (Node >=22.13), and/or Cadence (`paper-ai-detector`)?
   - Whether to link an Obsidian/notes folder (`--vault`), enable the automatic External Frontier Brain (`--enable-frontier-brain`), and initialize my first project (`probe`, `paper`, or `program`).
3. After I confirm, run `python scripts/bootstrap.py setup --yes` with my chosen flags (which also installs `~/.local/bin/rds`), then verify with `rds doctor --env --no-tasks`.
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

Prerequisites, multi-backend routing (`codex` / `claude` / `openai-http` / `magpie`), upgrades, and optional hooks are in [DEPLOY.md](DEPLOY.md).

## Core design principles

1. **Evidence over verbal verdicts:** The Lead model forms its own mechanism prior first, requires verifiable outputs (tests, counterexamples, Z3/Lean certificates) from workers, and keeps human judgment in charge.
2. **Clean `reference/` vs. fast `engine/`:** Core models stay in minimal native PyTorch under `reference/` (1:1 with paper equations); `Triton`/`CUDA`/`torch.compile` kernels live in `engine/` behind forward+backward numerical parity tests.
3. **Deterministic gates before review:** Reported numbers bind to `RESULTS.json` / `number_provenance.json`, figures pass pure-vector printed-size checks before visual review, and agents share concise scientific taste rules (`rds taste`).
4. **One source of truth:** Human-facing state stays in `GOAL.md`, `BELIEFS.md`, and `RESULTS.json`. `rds hub` projects `.rds/hub_state.json` cleanly to Obsidian Markdown, the 6-tab HTML dashboard, and `rds status --ai`.

Layer boundaries (`scripts/` vs. `skills/` vs. `extras/`), CI module budgets (`<= 1,000` lines, 0 legacy exceptions), and the full CLI surface live in [CHARTER.md](CHARTER.md).

## Recommended companion tools

- **[Proofline](https://github.com/kongtou20070406/proofline)** — C++23 / zero-GPU PyTorch Roofline profiler, editable source exporter, and optimization planner (`proofline skill` ships its own skill; managed declaratively via `companions.json` and `rds ops update`).
- **[Obelisk](https://github.com/tommy0103/obelisk)** — Local SQLite index over past coding-agent sessions for cross-session and post-compaction evidence recall.
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — Pure-CPU (~0.12 s/paper), lexicon-blind 1D wavelet paragraph cadence analyzer mounted non-blockingly as `rds cadence`.

## Upgrading & v6 archive

- **Upgrades:** Safe minor updates auto-apply via `post-merge` hooks and `rds sync` without overwriting custom settings; major version jumps or new guardrails prompt once via `rds setup --upgrade` (see [DEPLOY.md](DEPLOY.md)).
- **Legacy v6 archive:** The `v6.3.0` codebase (`native/`, `rds_models/`, `schemas/`) stays on [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6).

## Contributing

Contributions, issue reports, and workflow improvements are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under the [Apache License 2.0](LICENSE). Upstream attribution records under `skills/paper-write/references/ars/` remain subject to their upstream [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) non-commercial license; plain-language supervision rules and 27 machine-draft habit checks under `skills/research-lead/` are adapted from [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit) under the MIT License.
