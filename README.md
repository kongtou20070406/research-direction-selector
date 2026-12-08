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

**A lightweight research operating system for a one-person AI research fleet.**

</div>

RDS pairs one human researcher and a **Lead model** (planning, mechanism design, prose, visual craft) with parallel engineering and independent-review workers (Claude Code, Codex, Antigravity, or any CLI agent) behind deterministic, 0-token verification gates.

> **Scope & early-bail caveat:** RDS v8 is built for open-ended scientific inquiry, ML architecture/theory iteration, and LaTeX + Python workflows. It is **not** a hands-off hyperparameter sweeper or leaderboard-grinding autoresearch loop—you are expected to co-design falsifiable hypotheses before running experiments.

## Quickstart (zero background hooks required)

RDS works out of the box with plain CLI checks and standard agent skills—background hooks are **strictly optional and advisory**.

### Option A: Paste this prompt to your Coding Agent (recommended)

Copy the block below into Claude Code, Codex, Antigravity, Cursor, or Gemini CLI—your agent will inspect your machine first, ask which companions you want, and finish setup non-interactively:

```text
Install and configure Research Direction Selector (https://github.com/kongtou20070406/research-direction-selector) in my local tools folder:
1. Clone the repo (if not already cloned) and run `python scripts/bootstrap.py setup --report-json` to auto-probe my device's CPU/RAM/GPU hardware, Python environment, agent skill folders, model backend, and missing optional packages without changing any files.
2. Summarize what is already present (including the auto-probed CPU/RAM/GPU and recommended everyday-use CPU & GPU guardrails: CPU thread cap + below-normal priority + GPU VRAM cap leaving >=4–6 GB free against Windows WDDM desktop stalls) and ask me in one short message:
   - Confirm the auto-probed CPU & GPU everyday-use guardrails to save in my local profile (or specify custom limits)?
   - Which optional Python extras to install: `paper` (PyMuPDF/Matplotlib/Pillow for PDF layout & figure gates), `formal` (Z3/SymPy/Hypothesis for formal & theory checks), or `all`?
   - Which optional companion tools to install: Proofline (zero-GPU PyTorch Roofline + Z3/Lean 4 kernel bounds), Obelisk (cross-session SQLite transcript recall, requires Node >=22.13), and/or Cadence (`paper-ai-detector` / HoloCadence-1D pure-CPU lexicon-blind paragraph cadence advisory)?
   - Whether to link an optional notes/Obsidian folder (`--vault`) and initialize my first research project (`probe`, `paper`, or `program`), and whether to keep setup hook-free (`standard`) or print optional hook snippets (`full`).
3. After I confirm, run `python scripts/bootstrap.py setup --yes` with my chosen `--extras` / `--install-companions` / `--preset` / `--vault` flags (plus `--init-project` if requested), then verify with `python scripts/doctor.py --env --no-tasks`.
```

### Option B: Run from your terminal

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

# 1. Guided interactive setup (auto-detects codex/claude/OpenAI backend, prompts for extras & companions, links skills)
python scripts/bootstrap.py setup

# 2. Or non-interactive one-liner with Python extras + companion tools + zero-config `rds` cockpit CLI
python scripts/bootstrap.py setup --yes --extras paper,formal --install-companions proofline,obelisk
pip install -e ".[all]"   # exposes Core 5 AI verbs (`rds status`, `rds verify`, `rds review`, `rds program`, `rds ask`/`flow`) + all specialist tools

# 3. Initialize a project (probe / paper / program; --vault is optional)
python scripts/bootstrap.py --init-project path/to/your-project --mode probe
```

### Option C: Upgrade an existing / legacy project autonomously (paste to your Agent)

If you already have an older RDS project (with legacy `proved`/`partial` statuses, workflow gates inside `GOAL.md`, or manual `cards/` markdown templates), paste the prompt below—your agent will inspect it read-only first, confirm changes in one turn, and upgrade cleanly without touching `GOAL.md` or deleting historical cards:

```text
Upgrade my existing research project at <path/to/project> to the latest RDS workflow (v8.3) safely:
1. Run `rds migrate <path/to/project> --report-json` (read-only) to inspect legacy `program.json` statuses, `.agents/brief.json`, legacy `cards/`, and any workflow-gate lines mixed into `GOAL.md`.
2. Summarize the findings in 3 short bullets and ask me once to confirm:
   - Normalize legacy `program.json` statuses into strict four-state (`confirmed / falsified / unproven / out_of_domain`, mapping `partial -> unproven` without falsely marking anything falsified) and enable the Proofline 3x pre-run efficiency loop (`>=15 min` runs)?
   - Retire manual markdown experiment cards for NEW runs in favor of automatic SHA-256 `run_spec.sealed.json` (`rds program seal-run`), while keeping existing `cards/` untouched as read-only history?
   - If `GOAL.md` mixes process gates with the scientific north star, review those specific lines with me before editing `GOAL.md` (never auto-edit `GOAL.md`).
3. After I confirm, run `rds migrate <path/to/project> --apply` (creates timestamped backups under `.agents/migration_backup/`), then verify with `rds doctor --project <path/to/project> --retro --no-tasks` and `rds status <path/to/project> --ai`.
```

In day-to-day work, you **never need to type CLI commands**—you simply talk to your Lead model in plain language. Every `rds` tool is an **AI-first tool belt** that your AI invokes silently in the background (with automatic paper-gate state injection and structured `--ai` / `--json` verdicts) and translates back into concise findings and decision points:

| What you ask in conversation | What runs behind the scenes | What verifies the output |
|---|---|---|
| "Test this mechanism on a GPU" | `research-gate` dead-end check; clean PyTorch in `reference/`, optional Proofline floor check, fused kernels in `engine/` | AST purity + numerical parity + multi-seed matched baselines |
| "Have an independent reviewer check this proof" | Parallel read-only reviewer sessions returning raw evidence (not verdicts) | Lean 4 / SymPy / Python counterexamples or CPU probes |
| "Draft section X / switch to conference format" | `paper-write` 3 human gates: Pitch check -> `[EVIDENCE]`/`[PROSE]` triage -> pure polish (`% gate-sorry` / `TBD` tracked for pending numbers) | `paper_gate --polish-diff` fact lock, `review_panel --compare` A/B check, `manuscript_formal`, `--layout-check --render-pages` |
| "Design Figure 1" | Lead designs and writes Matplotlib/TikZ/HTML+SVG figure code directly, binding numbers from `RESULTS.json` | `save_clean_pdf()` / `render_html_svg.py` DOM probe + `audit_figure_taste.py` (`PASS`, incl. PDF Type 3/anonymity) + Lead PNG sign-off |
| "Fix two-column overflow and fit the ICML page limit" | Lead snapshots prose tokens with `layout_audit.py --snapshot-prose`, fixes all overflows in one batched `.tex` pass, and verifies zero wording drift | `layout_audit.py` line-map + PDF collision/orphan check + `--verify-prose` |
| "Run a swarm here while a second chat drafts the paper" | `scripts/quota_router.py` observes subscription burn rates (`CONSERVE`/`SURPLUS`, advisory by default so quality-floor models stay locked) with automatic `429` failover and opt-in `auto:<tier>` overflow (native `/swarm <= 1–2` brains); `scripts/sessions.py` tracks parallel chats & worktrees | Disjoint scope/GPU conflict guard + verify-and-land before cleanup |

## Three exploration modes (`probe` / `paper` / `program`)

- **`probe` (Idea Probe):** Zero-config, fast CPU or native-PyTorch validation of a crisp intuition before committing to a full line of work.
- **`paper` (Focused Paper):** Zero-glue single-manuscript setup (`.agents/brief.json` + `paper_gate.json`), daily arXiv PDFs tracking pending figures with `% gate-sorry` / `TBD`, cleared cleanly at `--no-sorry` freeze.
- **`program` (Open-Ended Scientific Exploration):** Sustained inquiry into a hard open problem via a `program.json` proposition tree, dual-lens focus switching (`mode` + `focus.note`), shared knowledge base, and nightly sync—papers emerge naturally as milestones along the quest.

## Core design principles

1. **Lead intellectual independence (anti-sycophancy):** The Lead model forms a mechanism-grounded prior before reading worker outputs or agreeing with leading prompts, demands raw verifiable evidence (tests, counterexamples, Z3/Lean certificates) instead of worker verdicts, and pushes back candidly when an idea conflicts with proven dead ends or simplicity.
2. **Code purity & parity (`reference/` vs. `engine/`):** Keep core models in minimal, readable native PyTorch under `reference/` (1:1 with paper equations). Isolate hardware-specific `Triton`/`CUDA`/`torch.compile` optimizations in `engine/` behind forward+backward numerical parity gates.
3. **Theory, prose & primary-source taste discipline:** Every main-text theorem carries plain intuition, algebraic `RESULTS.json` bindings, and `code_ref` checks via `manuscript_formal.py`; all reviewers and workers share verbatim primary-source scientific aphorisms (`rds taste`) and un-truncated empirical counter-intuition anchors.
4. **Low cognitive load & human-AI single source of truth:** Human-facing project state stays in 3 files (`GOAL.md`, `BELIEFS.md`, `RESULTS.json`), and `rds hub` compiles one canonical `.rds/hub_state.json` projected cleanly (pure overwrite, zero stale drift) into Obsidian Markdown (`00-科研总览.md`, `00-知识与反默认索引.md`, per-project `00-总览（先看这页）.md`), the 4-tab HTML cockpit (`00-科研指挥台.html`), and AI `rds status --ai [--all]`.

Development Charter (layer boundaries: core `scripts/`, domain `skills/`, optional personal ops/collab in `extras/ops/` & `extras/collab/`, CI size budgets, and CLI reference) lives in [CHARTER.md](CHARTER.md).

## Recommended companion tools

RDS v8 focuses on research direction, workflows, and verification gates, and pairs naturally with two dedicated open-source companions:

- **[Proofline](https://github.com/kongtou20070406/proofline)** — *Zero-GPU PyTorch Roofline profiler with machine-checked latency-bound certificates (Z3 + Lean 4) under an explicit idealized scheduling model.* Sits right between `reference/` and `engine/`: compute theoretical `compute`/`memory`/`serial` floors on CPU before writing a single line of Triton or CUDA, so you only optimize kernels that actually have headroom.
- **[Obelisk](https://github.com/tommy0103/obelisk)** — *Queryable SQLite memory over your past coding-agent sessions, subagents, and workflows.* Serves as the cross-session and post-compaction evidence recall layer alongside RDS's per-turn `experience_brief` and `program.py freeze` packages.
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — *Pure-CPU (~0.12 s/paper), 100% content-lexicon-blind 1D wavelet paragraph cadence & splice-boundary detector.* Mounted purely as a non-blocking `rds cadence` advisory tool behind `rds polish-check` fact locks so the Lead can tighten uniform AI phrasing locally without Goodhart distortion.

## Setup & deployment

Full prerequisites, multi-backend routing (`codex` / `claude` / OpenAI-compatible HTTP / `magpie`), optional hook wiring, and collaborator onboarding live in [DEPLOY.md](DEPLOY.md):

```bash
python scripts/bootstrap.py setup --report-json   # 0-token JSON environment & companion capability snapshot
python scripts/bootstrap.py setup --yes           # non-interactive defaults (use --preset minimal to link skills only)
python scripts/doctor.py --env --no-tasks         # verify skills, routes, backend, and companions anytime
```

## Upgrading from v6

If you are looking for the earlier RDS v6 codebase (`v6.3.0`, including `native/`, `rds_models/`, and `schemas/`), it is preserved intact on the [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) branch. RDS v7 replaces the heavy wrapper layers with the lean, battle-tested skill + deterministic-gate architecture documented above.

## Contributing

Contributions, issue reports, and workflow improvements are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under the [Apache License 2.0](LICENSE). Note: upstream attribution and changelog records under `skills/paper-write/references/ars/` remain subject to their upstream [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) non-commercial license.
