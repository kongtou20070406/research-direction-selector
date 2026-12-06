# Deployment & Setup Guide

RDS v7 works standalone out of the box with zero mandatory background hooks. Use this guide when setting up a new machine, onboarding a project, or enabling optional advisory hooks.

---

## 1. Prerequisites

| Component | Requirement | Purpose |
| :--- | :--- | :--- |
| Python | 3.11+ | Core scripts, gates, and `pytest` suite |
| Git & GitHub CLI (`gh`) | Recent release | Version control, shared repos, and CI checks |
| TeX Live / XeLaTeX (optional) | `xelatex`, `latexmk`, `pdftoppm` | `paper_gate.py` PDF builds and page rendering |
| Companion tools (optional) | [Proofline](https://github.com/kongtou20070406/proofline), [Obelisk](https://github.com/tommy0103/obelisk) | Zero-GPU Roofline+Z3+Lean4 bounds and cross-session recall |

---

## 2. First-Time Setup (One Command)

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git <path/to/rds>
cd <path/to/rds>
python scripts/bootstrap.py setup
```

`bootstrap.py setup` inspects your machine (Python, Git, agent skill folders, optional XeLaTeX / Proofline / WSL), asks at most three questions (`minimal` / `standard` / `full` preset, optional notes vault, optional worker model), writes `~/.config/rds/profile.json` + `~/.config/rds/profile_path` without overwriting an existing profile, links skills, and runs repo checks. Pass `--yes` for non-interactive defaults or run `python scripts/doctor.py` anytime to verify your stack.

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
python <path/to/rds>/scripts/experience_brief.py --check <path/to/project>
python -B -m pytest -p no:cacheprovider -q tests skills/paper-write/tests
```

---

## 4. Optional Advisory Hooks

RDS never forces background hooks. If you want lightweight, advisory skill hints (`[RDS Context Hint]`) and project briefs (`[Project Context Brief]`) injected on turn start, point your agent's `UserPromptSubmit` / `PreInvocation` hook to:
- `python <path/to/rds>/scripts/skill_router.py claude` (or `agy`)
- `python <path/to/rds>/scripts/experience_brief.py --cwd <project>`

Both exit silently with empty output when no trigger or `.agents/brief.json` matches.
