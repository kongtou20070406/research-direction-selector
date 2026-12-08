# Gates, Configuration, and Freeze Schema

Reference for deterministic checks, blind review, and freeze verification under `skills/paper-write/scripts/`.

## 1. Per-Paper Config (`paper_gate.json`)

`paper_gate.json` lives in the paper root (`paper_gate_zh.json` for Chinese builds). Running `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --fix` applies registered safe fixes and backs up originals under `.gate_backup/`.

| Field | Use | Effect |
| --- | --- | --- |
| `terms` | `["variant", "canonical"]` pairs | Prefer longest phrase; report or auto-replace with `--fix`. |
| `acronyms` | Abbreviation -> official expansion | Check first prose use in Abstract and body independently. |
| `term_context` | Phrase -> `{"canonical": "...", "note": "..."}` | Report occurrences in context without auto-replacing. |
| `semantic.term_ignore` | Phrase or `["candidate", "canonical"]` | Suppress false-positive synonym warnings. |
| `semantic.evidence.files` | Paper-relative result sources + `scope_allow` | Verify Abstract/Conclusion tasks and datasets appear in evidence. |
| `symbol_collision_allow` | Allowed intentional symbol reuse | Exempt symbols from automatic cross-file collision checks in `manuscript_formal.py`. |

- **Tracked draft deferrals (`% gate-sorry`)**: Place `% gate-sorry: <check> — <reason>` on a flagged line (or the line above it; underscored check names such as `single_tex_source` are supported). Draft builds deliver the PDF and list open sorries; `--no-sorry` turns every sorry into a hard failure at freeze.

## 2. Deterministic Gates

- **Milestone batch check**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (optional flags: `--no-sorry`, `--no-compile`, `--no-verify-bib`, `--layout-check`, `--render-pages`). Runs EN/ZH term/acronym/number/ref checks, bilingual narrative-craft checks (`paper_narrative_checks.py`: `narr-4dec`, `narr-abs-ci`, `narr-nested-brackets`, `narr-paren-bomb`, `story-defensive-contrib`, `story-contrib-bloat`, `unescaped-percent`, `story-toc-header`, `story-defensive-accretion`, `limitations-bloat`, `spine-math-first`, `title-guardrail`, `concept-clash`; high-confidence defects warn in draft and block under `--no-sorry`; configurable via `narrative_checks_allow` / `disable_narrative_checks`), delegates layout/page/squeeze-hack and PDF anonymity/Type-3/path-leak hygiene checks to `skills/latex-typeset/scripts/layout_audit.py`, runs `check_sentence_clarity.py` (escalating objective leaks and high-confidence Chinese literal-translationese at `--no-sorry`), surfaces Gate 1 pitch receipt status plus all EN/ZH summaries and warnings even on exit 0, and runs formal and theory checks.
- **Pure-polish diff guard (`polish_diff.py`)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --polish-diff <git_ref>` (or standalone `python skills/paper-write/scripts/polish_diff.py --old <v1> --new <v2>`) blocks accidental changes to table rows, display math, citations, or unexplained new numbers during story/prose polish (while allowing valid rounding and ratio-to-percent summaries such as `0.6214 -> 62%`), and warns on defensive hedge or Limitations bloat.
- **BibTeX verification & DBLP formatting**: `python skills/paper-write/scripts/verify_bib.py references.bib [--format-dblp --out clean.bib] [--expand-arxiv-authors] [--no-verify]` verifies citations against arXiv/Crossref/OpenAlex and optionally normalizes venues, `"First Last"` authors, and braced title acronyms to DBLP style.
- **Formal table, algebraic & theory verifier**: `python skills/paper-write/scripts/manuscript_formal.py --results-to-tex <RESULTS.json> --out-tex <table.tex> --bindings-out <bindings.json>` renders LaTeX tables and bindings directly from JSON. Full audit (`--draft-dir <dir> --ledger-bindings <json> --no-sorry`) verifies paired 95% CI direction, ratio arithmetic, EN/ZH parity, cross-file symbol collisions, Lean 4 `sorry`/axiom hygiene, and Python `code_ref` AST bindings.

## 3. Blind Review, Human Triage & Pairwise Comparison (`review_panel.py`)

`python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --out-dir <out> [--venue ICML] [--mode review|pitch|freeze] [--compare <prev_target> --n 3] [--cross-family] [--blank-bundle] [--dry-run]`

- **Gate 1 (`--mode pitch`)**: Cold-reads only Title + Abstract + Intro, returning `plain_essence`, `exhibit_gaps`, and `ready_to_draft`.
- **Gate 2 (`--mode review` + `--blank-bundle`)**: `rds review` enforces a Gate 1 `pitch_summary.json` receipt (or explicit `--skip-pitch`); `rds polish-start` blocks when Gate 2 has open `[EVIDENCE]` blockers unless `--allow-with-evidence-blockers` is passed. `--blank-bundle` flattens `\input`/`\include`, strips `%` comments, and renders 180-DPI `pages/page-*.png`. Pass `--cross-family` for dual-lineage calibration.
- **Gate 3 (`--compare <prev_target> [--n 3]`)**: Strips comments and presents candidate vs. baseline in random `A/B` order (`compare_summary.json`), triggering `revert_soundness_regression` on soundness drift.

## Freeze Review and Finding Schema

`python skills/paper-write/scripts/review_panel.py <paper_dir> --mode freeze --out-dir <out> [--cross-family] [--dry-run]`

1. Dispatches dual blind reviewers with the active primary-source Scientific Taste Constitution (`rds taste`) and records `manuscript_sha` plus lineage check.
2. **Finding schema**:
   - Required blocker fields: `severity` (`fatal` | `major` | `minor`), `kind` (`evidence` | `presentation`), `location`, `issue`, and `fix`.
   - Open `fatal` or `major` `[EVIDENCE]` blockers return the manuscript to `research-gate` (`return_to_experiment_loop`); `minor` items remain advisory.
