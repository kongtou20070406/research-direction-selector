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
| `symbol_collision_allow` | Allowed intentional symbol reuse | Exempt symbols from automatic cross-file collision checks in `theory_gate.py`. |

- **Tracked draft deferrals (`% gate-sorry`)**: Place `% gate-sorry: <check> — <reason>` on a flagged line (or the line above it; underscored check names such as `single_tex_source` are supported). Draft builds deliver the PDF and list open sorries; `--no-sorry` turns every sorry into a hard failure at freeze.

## 2. Deterministic Gates

- **Milestone batch check**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (optional flags: `--no-sorry`, `--no-compile`, `--no-verify-bib`, `--layout-check`, `--render-pages`). Runs EN/ZH term/acronym/number/ref checks, bilingual narrative-craft checks (`paper_narrative_checks.py`: `narr-4dec`, `narr-abs-ci`, `narr-nested-brackets`, `narr-paren-bomb`, `story-defensive-contrib`, `story-contrib-bloat`, `unescaped-percent`, `story-toc-header`, `story-defensive-accretion`, `limitations-bloat`, `spine-math-first`, `title-guardrail`, `concept-clash`; high-confidence defects warn in draft and block under `--no-sorry`; configurable via `narrative_checks_allow` / `disable_narrative_checks`), delegates layout/page/squeeze-hack and PDF anonymity/Type-3/path-leak hygiene checks to `skills/latex-typeset/scripts/layout_audit.py`, runs `check_sentence_clarity.py` (escalating objective leaks and high-confidence Chinese literal-translationese at `--no-sorry`), surfaces Gate 1 pitch receipt status plus all EN/ZH summaries and warnings even on exit 0, and runs formal and theory checks.
- **Pure-polish diff guard (`polish_diff.py`)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --polish-diff <git_ref>` (or standalone `python skills/paper-write/scripts/polish_diff.py --old <v1> --new <v2>`) blocks accidental changes to table rows, display math, citations, or unexplained new numbers during story/prose polish (while allowing valid rounding and ratio-to-percent summaries such as `0.6214 -> 62%`), and warns on defensive hedge or Limitations bloat.
- **BibTeX verification & DBLP formatting**: `python skills/paper-write/scripts/verify_bib.py references.bib [--format-dblp --out clean.bib] [--expand-arxiv-authors] [--no-verify]` verifies citations against arXiv/Crossref/OpenAlex and optionally normalizes venues, `"First Last"` authors, and braced title acronyms to DBLP style.
- **Formal table & binding verifier**: `python skills/paper-write/scripts/verify_manuscript_formal.py --results-to-tex <RESULTS.json> --out-tex <table.tex> --bindings-out <bindings.json>` renders LaTeX tables and bindings directly from JSON. Full audit (`--draft-dir <dir> --ledger-bindings <json> --require-headline-bindings --require-body-bindings`) verifies decimal precision, paired 95% CI direction, ratio arithmetic, EN/ZH parity, and section order (`04_theory.tex` is optional for empirical papers).
- **Theory & AST gate**: `python skills/paper-write/scripts/theory_gate.py PAPER_ROOT [--no-sorry]` checks cross-file symbol collisions, Lean 4 zero-`sorry` / axiom hygiene, Python `code_ref` AST bindings, and duplicate Setup/Method equations.

## 3. Blind Review, Human Triage & Pairwise Comparison (`review_panel.py`)

`python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --out-dir <out> [--venue ICML] [--mode full|pitch] [--compare <prev_target> --n 1|3] [--cross-family] [--personas calibrated] [--strip-comments] [--no-story-spine] [--prior-panel <json>] [--strict-ratchet] [--dry-run]`

- **Gate 1 (`--mode pitch [--image fig1.png]`)**: Cold-reads only Title + Abstract + Intro + Fig. 1 (`pitch_summary.md`), returning `plain_essence` (to compare against the Lead's 5-sentence plain-language summary in chat), `exhibit_gaps`, `packaging_risk`, and `ready_to_draft`.
- **Gate 2 (`--mode full` + `--blank-bundle`)**: `rds review` enforces a Gate 1 `pitch_summary.json` receipt (or explicit `--skip-pitch` logged in `panel_summary.json`); `rds polish-start` blocks when Gate 2 has open `[EVIDENCE]` blockers (`return_to_experiment_loop`) unless `--allow-with-evidence-blockers` is passed. `--blank-bundle [--out-dir <dir>] [--pdf <paper.pdf>] [--dpi 180]` flattens `\input`/`\include`, strips `%` comments, and renders 180-DPI `pages/page-*.png`. Default full review runs **1 calibrated blind review** on the 1–6 scale and splits blockers in `panel_summary.md` into Bucket A (`[EVIDENCE / CODE / MATH]`) vs. Bucket B (`[STORY / PROSE / VISUAL]`) for explicit human triage before editing. Pass `--cross-family` for dual-lineage calibration.
- **Gate 3 (`--compare <prev_target> [--n 1|3]`)**: Strips comments and presents candidate vs. baseline in random `DRAFT A/B` order (`compare_summary.md`), reporting mapped wins/losses/ties, `soundness_regression` alerts, and side-by-side `plain_essence` for human keep/revert sign-off (never automatic `git reset`).

## Freeze Review and Finding Schema

`python skills/paper-write/scripts/freeze_review.py --draft-dir <dir> --out-dir <out> [--digest <sha256>] [--prior-audit <audit.json>] [--bindings <json>] [--require-cross-lineage] [--single-lineage-fallback] [--dry-run]`

1. Builds a SHA-256-bound incremental brief via `build_review_brief.py` (changed sections only on re-review).
2. Dispatches parallel read-only `independent-reviewer` (math, claims, entailment -> `audit.json`) and `editorial-reviewer` (framing, flow, EN/ZH fidelity -> `editorial.json`), stamps `manuscript_sha256` / `section_sha256`, and validates both reports mechanically.
3. **Finding schema** (shared by `freeze_review.py`, `build_review_brief.py`, and `rebuttal.md`):
   - Required fields: `id`, `severity` (`critical` | `major` | `minor`), `type` (e.g. `unsupported_claim`, `undersold_claim`, `math_error`, `scope_caveat`), `status` (`resolved` | `unresolved`), `evidence`, and `countercheck`.
   - Open `critical` or `major` findings require a `resolution` field and block `PASS`; open `minor` findings are advisory.
   - On re-review (`--prior-audit`), `prior_manuscript_sha256` must match the prior digest, and every previously open finding must reappear with `origin` in `{inherited, revision_regression, previously_undetected, newly_revealed_by_evidence, external_standard_change}`.
