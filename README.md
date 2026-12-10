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

**A lightweight research operating system and 0-token verification gate suite for a one-person AI research fleet.**

</div>

RDS pairs one researcher and a **Lead model** (hypothesis design, mechanism modeling, prose, figure craft) with parallel engineering and read-only review workers across Claude Code, Codex, Antigravity, Cursor, or any CLI agent—backed by deterministic Python checks that catch bugs, numeric drift, and visual defects before you spend GPU hours or submit a paper.

> **Early-bail caveat:** RDS v8 is built for open-ended scientific inquiry, ML architecture/theory iteration, and LaTeX + Python workflows. It is **not** a hands-off hyperparameter sweeper or unattended leaderboard loop—you are expected to co-design falsifiable hypotheses and matched baselines before launching runs.

## What it looks like in practice

You talk to your Lead model in plain language; RDS acts as an **AI-first background tool belt** (`rds` CLI + standard agent skills, zero mandatory hooks). Your agent runs checks silently and surfaces only concise evidence and decision points:

| What you ask in conversation | What runs silently behind the scenes | 0-token deterministic gate |
|---|---|---|
| "Explain our current progress plainly across tracks" | `research-lead` runs `rds status --ai` (with `v8.7` freshness radar) silently and applies `ml-paper-audit`'s 5-slot plain-language chat protocol, explicit A/B decision options, and main-session isolation (no coined names, acronyms, formulas, heading walls, or raw log dumps) | Stale-ledger & sub-line KB radar + `rds plain` (`plain_check.py`: orphan A/B option check, chat constraints & 27 machine-draft habits) |
| "Test this mechanism on a GPU" | `research-gate` runs the 60s anti-reinvention pre-check (`rds frontier check` / `rds frontier scan` + `rds kb` + existing harness reuse); clean PyTorch in `reference/`, optional Proofline floor check, fused kernels in `engine/` | External frontier & KB pre-check + AST purity + forward/backward parity + multi-seed matched baselines |
| "Have an independent reviewer check this proof" | Parallel read-only reviewer sessions returning raw evidence (not verbal verdicts) | Lean 4 / SymPy / Python counterexamples or CPU probes |
| "Draft section 3 / prep for conference freeze" | `paper-write` 3 human gates: Page-1 Pitch -> `[EVIDENCE]`/`[PROSE]` triage -> pure polish (rendered PDF pages + `figures_sha256` staged for blind reviewers; ScientistTwo code-audit parity) | `paper_gate.py --milestone` (`paper_narrative_checks.py` acronym/float/TOST gates, `manuscript_formal.py` `number_provenance.json` + `ci_of`, `polish_diff.py` layout-safe fact lock, `verify_bib.py` arXiv/Crossref/OpenAlex/Semantic Scholar + `CITE-UNCHECKED`) |
| "Design Figure 1" | Lead authors 1:1 `pt` pure-vector HTML/SVG (`templates/html_{macro_micro_mechanism,training_swimlane,composite_payoff}.html`), Ti*k*Z, or Matplotlib bound to `RESULTS.json` | `render_html_svg.py` DOM/SVG probe (`getScreenCTM()` printed font floor, `text_on_mark`, `<pattern>`/`paint-order` bans) + `audit_figure_taste.py --views` (`.html` audit, `squint.png` blur, XY-cut panel crops, PDF Type-3/anonymity) |
| "Fix two-column overflow for ICML" | Snapshots prose tokens with `layout_audit.py --snapshot-prose`, fixes overflows in one batched `.tex` pass, verifies zero wording drift | `layout_audit.py` line-map + PDF collision/orphan check + `--verify-prose` |
| "Run parallel workers without choking my workstation" | `rds resources` enforces CPU/GPU & SSD/HDD storage-tier guardrails; `scripts/quota_router.py` tracks burn rates with automatic `429` failover; `scripts/sessions.py` tracks parallel worktrees | Disjoint scope/GPU conflict guard + OS-drive scratch cap (`<=5 GB`) + verify-and-land before cleanup |

If you prefer calling the tool belt directly from a terminal (or wiring it into CI):

```bash
rds status --ai                                          # 10-second decision pulse from canonical .rds/hub_state.json
rds frontier check --query "recurrent latent reasoning"  # 60s anti-reinvention check (external papers + internal KB + repo scripts)
rds timeline --hours 72                                  # Rolling 72h dual-track timeline (external frontier + internal pivots/results)
rds verify paper/ --stage language --code src/ --with-paper  # One-shot deterministic audit (provenance, narrative, layout, code-audit)
rds fig html fig1.html --out fig1.pdf --venue icml --span full --png
rds fig audit fig1.png --source fig1.html --views views/ # Physical/HTML/PDF gate + 1.2mm squint blur & panel crops
rds hub --vault ~/notes/research                         # Compile .rds/hub_state.json -> Obsidian Markdown (incl. GOAL C0-C3) + HTML cockpit
```

## Quickstart

RDS works out of the box with plain CLI checks and standard agent skills—background hooks are **strictly optional and advisory**.

### Option A: Paste this prompt to your Coding Agent (recommended)

Paste into Claude Code, Codex, Antigravity, Cursor, or Gemini CLI. Your agent probes your hardware first (zero edits), confirms options in one message, and completes setup non-interactively:

```text
Install and configure Research Direction Selector (https://github.com/kongtou20070406/research-direction-selector) in my local tools folder:
1. Clone the repo (if not already cloned) and run `python scripts/bootstrap.py setup --report-json` to auto-probe CPU/RAM/GPU, SSD/HDD storage tiers, Python environment, agent skill folders, model backend, and missing optional packages without changing any files.
2. Summarize what is already present (including recommended CPU/GPU everyday-use guardrails and hot-SSD / cold-HDD storage tiers keeping OS-drive scratch <= 5 GB) and ask me in one short message:
   - Confirm the auto-probed CPU, GPU, and storage-tier guardrails to save in my local profile (or adjust limits)?
   - Which optional Python extras to install: `paper` (PyMuPDF/Matplotlib/Pillow), `formal` (Z3/SymPy/Hypothesis), or `all`?
   - Which optional companions to install: Proofline, Obelisk (Node >=22.13), and/or Cadence (`paper-ai-detector`)?
   - Whether to link an Obsidian/notes folder (`--vault`), initialize my first project (`probe`, `paper`, or `program`), and keep setup hook-free (`standard`) or print optional hook snippets (`full`).
3. After I confirm, run `python scripts/bootstrap.py setup --yes` with my chosen flags (plus `--init-project` if requested), then verify with `python scripts/doctor.py --env --no-tasks`.
```

### Option B: Install from your terminal

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

python scripts/bootstrap.py setup        # Guided setup (detects codex/claude/OpenAI/magpie backend, links skills)
pip install -e ".[all]"                  # Exposes `rds` CLI (`rds status`, `rds verify`, `rds review`, `rds fig`, `rds hub`, ...)
python scripts/bootstrap.py --init-project path/to/your-project --mode probe
```

Full prerequisites, multi-backend routing (`codex` / `claude` / `openai-http` / `magpie`), non-interactive flags, legacy project migration (`rds migrate`), and optional advisory hooks live in [DEPLOY.md](DEPLOY.md).

## Three exploration modes (`probe` / `paper` / `program`)

| Mode | Best for | Setup footprint |
|---|---|---|
| **`probe`** | Fast CPU or native-PyTorch validation of a crisp mechanism hypothesis | Zero glue; single folder |
| **`paper`** | Single-manuscript drafting through camera-ready freeze | `.agents/brief.json` + `paper_gate.json`; `% gate-sorry` tracks pending numbers until `--no-sorry` freeze |
| **`program`** | Open-ended multi-paper inquiry on a hard scientific problem | `program.json` 4-state proposition tree + `GOAL.md` criteria + cross-project Obsidian/HTML hub |

## Core design principles

1. **Lead intellectual independence (anti-sycophancy):** The Lead model forms a mechanism-grounded prior before reading worker outputs, demands verifiable raw evidence (tests, counterexamples, Z3/Lean certificates) instead of worker verdicts, and pushes back when an idea conflicts with proven dead ends or simplicity.
2. **Code purity & parity (`reference/` vs. `engine/`):** Keep core models in minimal native PyTorch under `reference/` (1:1 with paper equations). Isolate `Triton`/`CUDA`/`torch.compile` optimizations in `engine/` behind forward+backward numerical parity gates.
3. **Formal provenance, figure craft & scientific taste:** Numbers bind to `RESULTS.json` / `number_provenance.json`, figures pass deterministic pure-vector & printed-size gates before visual review, and all agents share verbatim primary-source scientific aphorisms (`rds taste`).
4. **Single source of truth for human & AI:** Human-facing state stays in 3 files (`GOAL.md`, `BELIEFS.md`, `RESULTS.json`). `rds hub` compiles one canonical `.rds/hub_state.json` projected cleanly into Obsidian Markdown (`00-科研总览.md`, per-project `00-总览（先看这页）.md`, `GOAL.md` mirrors), the 4-tab HTML cockpit (`00-科研指挥台.html` with live `C0–C3` criteria cards), and `rds status --ai`.

Layer boundaries (`scripts/` vs. `skills/` vs. `extras/`), CI size budgets, and the full CLI surface are specified in [CHARTER.md](CHARTER.md).

## Recommended companion tools

RDS v8 pairs naturally with three dedicated open-source companions (all optional):

- **[Proofline](https://github.com/kongtou20070406/proofline)** — Zero-GPU PyTorch Roofline profiler with machine-checked Z3 + Lean 4 latency-bound certificates. Sits between `reference/` and `engine/` so you only optimize kernels with real headroom.
- **[Obelisk](https://github.com/tommy0103/obelisk)** — Queryable local SQLite memory over past coding-agent sessions and subagents for cross-session and post-compaction evidence recall.
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — Pure-CPU (~0.12 s/paper), 100% content-lexicon-blind 1D wavelet paragraph cadence detector mounted strictly as a non-blocking `rds cadence` advisory behind `rds polish-check` fact locks.

## Upgrading & v6 archive

- **Minor/major RDS upgrades (e.g. `v8.8 -> v8.9`):** safe minor updates auto-apply silently via `post-merge` hooks and `rds sync` (zero custom-config loss, zero chat nagging); only major jumps or missing guardrails prompt once via `bootstrap.py setup --upgrade` (details and legacy `rds migrate` walkthrough in [DEPLOY.md](DEPLOY.md)).
- **Legacy v6 archive:** The earlier `v6.3.0` codebase (`native/`, `rds_models/`, `schemas/`) is preserved intact on the [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) branch.

## Contributing

Contributions, issue reports, and workflow improvements are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under the [Apache License 2.0](LICENSE). Upstream attribution records under `skills/paper-write/references/ars/` remain subject to their upstream [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) non-commercial license; plain-language supervision rules and 27 machine-draft habit checks under `skills/research-lead/` are adapted from [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit) under the MIT License.
