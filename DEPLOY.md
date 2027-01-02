# Deployment & Setup Guide

RDS works standalone out of the box with zero mandatory background hooks. Use this guide when setting up a new machine, upgrading across RDS versions, onboarding a project, or enabling optional advisory hooks.

---

## 1. Prerequisites & Optional Tiers

| Component | Requirement | Purpose |
| :--- | :--- | :--- |
| Python | 3.11+ | Core scripts and deterministic gates (pure stdlib; `pytest` for test suite) |
| Agent / Model backend | `codex` CLI, `claude` CLI, `OPENAI_API_KEY`, or `magpie` | Auto-detected by `rds_profile.py` for worker dispatch and blind review panels |
| `paper` Python extras (optional) | `pymupdf`, `matplotlib`, `pillow` | `paper_gate.py --layout-check --render-pages`, `layout_audit.py`, and `audit_figure_taste.py` |
| `formal` Python extras (optional) | `z3-solver`, `sympy`, `hypothesis`, `numpy` | `rds/solve/formal.py`, `rds/doc/audit_claims.py`, and `rds/solve/symbolic.py` |
| TeX Live / XeLaTeX (optional) | `xelatex`, `latexmk`, `pdftoppm` | Full LaTeX PDF compilation and page PNG rendering |
| Companion tools (optional) | [Proofline](https://github.com/kongtou20070406/proofline) (`pip`), [Obelisk](https://github.com/tommy0103/obelisk) (`@obelisk-apps/cli` on Node >=22.13), [HoloCadence-1D](https://github.com/chengqing198-lang/paper-ai-detector) (`pip`) | Zero-GPU Roofline+Z3+Lean4 bounds, cross-session SQLite recall, and pure-CPU non-blocking paragraph cadence advisory |

---

## 2. Agent-Guided & Terminal First-Time Setup

> **For Coding Agents (Claude Code, Codex, Antigravity, Cursor, Gemini CLI):** Never block on interactive `stdin` prompts when installing RDS for a user. Follow this 3-step non-interactive flow:
> 1. Run `python scripts/doctor.py --env --no-tasks` to inspect Python, agent tools, and companion availability without modifying the machine.
> 2. Ask the user **once** for any optional `--vault` or `--init-project` path.
> 3. Execute `rds ops install-cli` and `rds sync --install-hooks`, then verify with `python scripts/doctor.py --env --no-tasks`.

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git <path/to/rds>
cd <path/to/rds>

# Expose the global `rds` CLI shim, link agent skills, and install client hooks
rds ops install-cli
rds sync --install-hooks

# Optional editable install
pip install -e ".[all]"
```

### Multi-Backend Worker & Reviewer Routing

`rds/kernel/profile.py` resolves external worker (`scripts/dispatch_gpt.py`) and blind-reviewer (`rds review`) backends automatically without hardcoding a single router:
1. Explicit override via `RDS_PROVIDER_BACKEND` or `"provider_backend"` in `~/.config/rds/profile.json` (`magpie`, `codex`, `claude`, or `openai-http`).
2. `magpie` when `[model_providers.magpie]` is present in `~/.codex/config.toml`.
3. Native `codex` CLI (`codex exec`) using your configured Codex login and default model whenever role aliases (`engineering-worker`, `independent-reviewer`, etc.) are unmapped.
4. Headless `claude` CLI (`claude -p`) when `claude` is installed and `codex` is absent.
5. Zero-dependency `openai-http` (`/v1/chat/completions` via `OPENAI_API_KEY` and optional `OPENAI_BASE_URL` / `OPENAI_MODEL` in environment or `~/.env`) for read-only review and audit gates.

`rds sync --install-hooks` links agent skills and installs client hooks cleanly. Run `python scripts/doctor.py --env --no-tasks` anytime to verify your stack.

---

## 3. Onboarding a Research Project

```bash
# Standalone local project (no Obsidian vault required)
python <path/to/rds>/scripts/bootstrap.py --init-project <path/to/project> --mode probe

# Full project attached to a notes vault (generates offline HTML command center + knowledge browser)
python <path/to/rds>/scripts/bootstrap.py --init-project <path/to/project> --name my_study --mode program --vault <path/to/notes>
```

Static prose and atomic knowledge entries stay in Markdown; dynamic tables and live status panels render as offline single-file HTML (`00-科研指挥台.html` and `知识库/00-知识库浏览器.html`) compatible with any browser or Obsidian's `html-viewer` plugin. Set `"dashboard_format": "html"` in `~/.config/rds/profile.json` (or pass `--html-only`) to skip legacy Markdown summary tables.

Edit `<path/to/project>/.agents/brief.json` to set:
- `"mode"`: `"probe"`, `"paper"`, or `"program"`.
- `"focus"` (optional): a short string or `{"program": "program.json"}` to surface the active focal note at the top of project briefs.

Validate anytime with:

```bash
python <path/to/rds>/scripts/experience_brief.py --cwd <path/to/project>
python <path/to/rds>/scripts/doctor.py --env --no-tasks
python -B tests/sim/replay_harness.py
python -B -m pytest -p no:cacheprovider -q tests
```

---

## 4. Upgrading RDS

Safe same-major minor updates auto-apply silently via `post-merge` hooks, `rds sync`, and `rds status` (preserving all custom profile settings with zero human nagging). Only major version jumps or legacy profiles missing hardware/storage guardrails prompt once via `upgrade_reinit.requires_human`. To refresh manually:

```bash
git pull --ff-only
pip install --no-deps --no-build-isolation -e .
rds sync
```

To audit an existing project's `program.json`, `GOAL.md`, and workspace hygiene after an upgrade, run `rds program check` and `rds doctor --project <path/to/project> --retro --no-tasks`.

---

## 5. Optional Advisory Hooks

RDS never forces background hooks. If you want lightweight, advisory skill hints (`[RDS Context Hint]`) and project briefs (`[Project Context Brief]`) injected on turn start, point your agent's `UserPromptSubmit` / `PreInvocation` hook to:
- `python <path/to/rds>/scripts/skill_router.py claude` (or `agy`)
- `python <path/to/rds>/scripts/experience_brief.py --cwd <project>`

Both exit silently with empty output when no trigger or `.agents/brief.json` matches.
