# Deployment & Setup Guide

RDS v8 works standalone out of the box with zero mandatory background hooks. Use this guide when setting up a new machine, upgrading across RDS minor/major versions, migrating legacy projects, or enabling optional advisory hooks.

---

## 1. Prerequisites & Optional Tiers

| Component | Requirement | Purpose |
| :--- | :--- | :--- |
| Python | 3.11+ | Core scripts and deterministic gates (pure stdlib; `pytest` for test suite) |
| Agent / Model backend | `codex` CLI, `claude` CLI, `OPENAI_API_KEY`, or `magpie` | Auto-detected by `rds_profile.py` for worker dispatch and blind review panels |
| `paper` Python extras (optional) | `pymupdf`, `matplotlib`, `pillow` | `paper_gate.py --layout-check --render-pages`, `layout_audit.py`, and `audit_figure_taste.py` |
| `formal` Python extras (optional) | `z3-solver`, `sympy`, `hypothesis`, `numpy` | `formal_check.py`, `manuscript_formal.py`, and `data_shortcut_probe.py` |
| TeX Live / XeLaTeX (optional) | `xelatex`, `latexmk`, `pdftoppm` | Full LaTeX PDF compilation and page PNG rendering |
| Companion tools (optional) | [Proofline](https://github.com/kongtou20070406/proofline) (`pip`), [Obelisk](https://github.com/tommy0103/obelisk) (`@obelisk-apps/cli` on Node >=22.13), [HoloCadence-1D](https://github.com/chengqing198-lang/paper-ai-detector) (`pip`) | Zero-GPU Roofline+Z3+Lean4 bounds, cross-session SQLite recall, and pure-CPU non-blocking paragraph cadence advisory |

---

## 2. Agent-Guided & Terminal First-Time Setup

> **For Coding Agents (Claude Code, Codex, Antigravity, Cursor, Gemini CLI):** Never block on interactive `stdin` prompts when installing RDS for a user. Follow this 3-step non-interactive flow:
> 1. Run `python scripts/bootstrap.py setup --report-json` to inspect `detected_provider`, `missing_extras`, `missing_companions`, and `agent_dirs` without modifying the machine.
> 2. Ask the user **once** which missing Python extras (`paper`, `formal`, `all`) and companion tools (`proofline`, `obelisk`, `all`) they want installed, plus any optional `--vault` or `--init-project` path.
> 3. Execute `python scripts/bootstrap.py setup --yes [--extras ...] [--install-companions ...] [--provider ...] [--vault ...]` and verify with `python scripts/doctor.py --env --no-tasks`.

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git <path/to/rds>
cd <path/to/rds>

# Interactive terminal wizard (asks preset, missing extras/companions, optional vault & worker model)
python scripts/bootstrap.py setup

# Non-interactive setup with Python extras + companion packages
python scripts/bootstrap.py setup --yes --extras paper,formal --install-companions proofline,obelisk

# Optional editable install to expose the `rds` CLI (`rds setup`, `rds env`, `rds init`, `rds doctor`, `rds check`)
pip install -e ".[all]"
```

### Multi-Backend Worker & Reviewer Routing

`scripts/rds_profile.py` resolves external worker (`scripts/dispatch_gpt.py`) and blind-reviewer (`skills/paper-write/scripts/review_panel.py`) backends automatically without hardcoding a single router:
1. Explicit override via `RDS_PROVIDER_BACKEND` or `"provider_backend"` in `~/.config/rds/profile.json` (`magpie`, `codex`, `claude`, or `openai-http`).
2. `magpie` when `[model_providers.magpie]` is present in `~/.codex/config.toml`.
3. Native `codex` CLI (`codex exec`) using your configured Codex login and default model whenever role aliases (`engineering-worker`, `independent-reviewer`, etc.) are unmapped.
4. Headless `claude` CLI (`claude -p`) when `claude` is installed and `codex` is absent.
5. Zero-dependency `openai-http` (`/v1/chat/completions` via `OPENAI_API_KEY` and optional `OPENAI_BASE_URL` / `OPENAI_MODEL` in environment or `~/.env`) for read-only review and audit gates.

`bootstrap.py setup` writes `~/.config/rds/profile.json` + `~/.config/rds/profile_path` without overwriting an existing profile (pass `--force-profile` to replace). Run `python scripts/doctor.py --env --no-tasks` anytime to verify your stack.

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
python <path/to/rds>/scripts/rds_migrate.py <path/to/project> --report-json
python <path/to/rds>/scripts/doctor.py --project <path/to/project> --retro --no-tasks
python -B -m pytest -p no:cacheprovider -q tests
```

---

## 4. Upgrading RDS & Migrating Legacy Projects

### Upgrading an existing RDS installation (`v8.x -> v8.y`)

Safe same-major minor updates auto-apply silently via `post-merge` hooks, `rds sync`, and `rds status` (preserving all custom profile settings with zero human nagging). Only major version jumps (`8.x -> 9.0`) or legacy profiles missing hardware/storage guardrails prompt once via `upgrade_reinit.requires_human`. To refresh manually:

```bash
git pull --ff-only
pip install --no-deps --no-build-isolation -e .
rds sync
```

### Migrating an older project autonomously (paste to your Coding Agent)

For legacy projects with old `proved`/`partial` statuses, workflow gates mixed into `GOAL.md`, or manual `cards/` markdown templates:

```text
Upgrade my existing research project at <path/to/project> to the latest RDS workflow (v8.9) safely:
1. Run `rds migrate <path/to/project> --report-json` (read-only) to inspect legacy `program.json` statuses, `.agents/brief.json`, legacy `cards/`, and any workflow-gate lines mixed into `GOAL.md`.
2. Summarize the findings in 3 short bullets and ask me once to confirm:
   - Normalize legacy `program.json` statuses into strict four-state (`confirmed / falsified / unproven / out_of_domain`, mapping `partial -> unproven`) and enable the Proofline 3x pre-run efficiency loop (`>=15 min` runs)?
   - Retire manual markdown experiment cards for new runs in favor of automatic SHA-256 `run_spec.sealed.json` (`rds program seal-run`), keeping existing `cards/` untouched as read-only history?
   - If `GOAL.md` mixes process gates with the scientific north star, review those specific lines with me before editing `GOAL.md` (never auto-edit `GOAL.md`).
3. After I confirm, run `rds migrate <path/to/project> --apply` (creates timestamped backups under `.agents/migration_backup/`), then verify with `rds doctor --project <path/to/project> --retro --no-tasks` and `rds status <path/to/project> --ai`.
```

---

## 5. Optional Advisory Hooks

RDS never forces background hooks. If you want lightweight, advisory skill hints (`[RDS Context Hint]`) and project briefs (`[Project Context Brief]`) injected on turn start, point your agent's `UserPromptSubmit` / `PreInvocation` hook to:
- `python <path/to/rds>/scripts/skill_router.py claude` (or `agy`)
- `python <path/to/rds>/scripts/experience_brief.py --cwd <project>`

Both exit silently with empty output when no trigger or `.agents/brief.json` matches.
