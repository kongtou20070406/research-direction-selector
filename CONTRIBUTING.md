# Contributing to Research Direction Selector (RDS)

Thank you for contributing to **Research Direction Selector (RDS)**. Every PR is judged against [CHARTER.md](CHARTER.md) and our **Inverted Trust Pyramid** engineering discipline: put 99% of guardrails in deterministic checks (tests, AST gates, schemas, runtime verification) and keep prompts/skills razor-thin.

---

## 1. Architecture & Hard Budgets (CI-Enforced)

| Layer | Directory | Allowed Content |
| :--- | :--- | :--- |
| **Core CLI & Routing** | `scripts/` | Cross-skill CLI (`rds_cli.py`), declarative router, profile, compute fleet, ETA/frontier/taste utilities |
| **Domain Skills** | `skills/<name>/` | Methodology (`SKILL.md`), positive craft references, and deterministic domain gates |
| **Ops & Collab** | `extras/ops/`, `extras/collab/` | Dashboards (`research_hub.py`), Colab hub, multi-researcher sharing (never leak personal ops into `skills/`) |

**Hard CI limits (`tests/test_doc_hygiene.py` & `tests/test_workflow_wiring_and_dead_branches.py`):**
- `AGENTS.md <= 60` lines; every `skills/*/SKILL.md <= 60` lines (hard cap `80`).
- Each skill's `triggers.json` `must_read <= 2` files and total UTF-8 size `<= 12 KB` (`12,288` bytes).
- Every Python module `<= 1,000` lines (target `<= 600` lines); split cohesive helpers instead of bloating existing files.
- Zero dead production modules, zero orphan `skills/*/references/*.md`, every `rds` CLI verb must handle `--help` with exit `0` and zero side effects.
- **Zero personal or single-project leaks** (`tests/test_readme_contract.py`): never commit local filesystem paths, private model codenames, personal GPU models, or single-project benchmark names into core scripts.
- **Cross-platform & opt-in hooks**: keep `scripts/` and `skills/` Python 3.11+ cross-platform (Windows/macOS/Linux), keep hooks advisory and opt-in by default, and preserve existing `SKILL.md` frontmatter `description` fields unless intentionally updating triggers.

---

## 2. Engineering Principles for PRs

1. **Subtract Before You Add**: Clean up dead code, legacy wrappers, or redundant prompt lines before adding new features. When a new API replaces an old one, migrate all callers and delete the legacy API in the same PR.
2. **Encode Lessons in Structure, Then Delete the Prose Rule**: If a bug or mistake could happen twice, add a deterministic check or unit test—and delete the redundant prose warning from `SKILL.md` or references.
3. **Isolated Validation Before Merging Prompt/Workflow Changes**: For non-trivial epistemic or review-prompt changes, run an isolated A/B or mutation benchmark with a pre-registered pass/fail bar before editing live skills.
4. **Dual Positive + Negative Mutation Tests**: Every new gate or script must include both:
   - **Positive tests** (valid academic manuscripts, honest negative results, empirical/no-theory papers, BF16/LLM workflows), and
   - **Negative mutation tests** (a deliberate violation that MUST trigger the gate).
5. **Runtime Proof & Scope Discipline**:
   - Inspect `git diff --stat` before committing to ensure zero out-of-scope edits.
   - Suspect state before code when debugging (`locks/cache -> env -> config -> persistent files -> code`).
   - Never rely on "it compiles" or self-reported claims—run the real CLI commands and paste verifiable test output in your PR description.
   - When reviewing complex architectural PRs with AI reviewers, prefer **cross-model adversarial review** (distinct model families; declare author intent first, then triage findings as `Act / Consider / Noted / Dismissed`).

---

## 3. Local Setup & Pre-PR Verification Checklist

Always run Python with `-B` and `PYTHONDONTWRITEBYTECODE=1` so the repository stays at **zero `.pyc` / cache residue**:

```bash
# Editable install (no bytecode)
PYTHONDONTWRITEBYTECODE=1 python -B -m pip install --no-deps --no-build-isolation -e .

# 1. Route, link & cross-skill collision checks
PYTHONDONTWRITEBYTECODE=1 python -B tests/helpers/routes_check.py --repo-only

# 2. Fast charter, leak & dead-branch gates
PYTHONDONTWRITEBYTECODE=1 python -B -m pytest -p no:cacheprovider -q \
  tests/test_doc_hygiene.py \
  tests/test_readme_contract.py \
  tests/test_workflow_wiring_and_dead_branches.py

# 3. Full test suite (Windows & Linux CI parity)
PYTHONDONTWRITEBYTECODE=1 python -B -m pytest -p no:cacheprovider -q

# 4. Confirm clean tree and zero cache artifacts
git diff --stat
```

## 4. Submitting a PR

1. Branch off `main` with a descriptive prefix (`feat/...`, `fix/...`, `docs/...`).
2. Keep each PR focused on one coherent change; update `workflow_updates.jsonl` when adding a user-visible workflow capability or gate.
3. Open a PR stating: **Problem -> Root Cause / Mechanism -> Verification Commands & Results -> What Usually Lies (known edge cases)**.
4. Wait for all GitHub Actions matrix checks (`ubuntu-latest` & `windows-latest`, Python 3.11 & 3.13) to turn green before merging.
