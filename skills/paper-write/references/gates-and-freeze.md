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
| `allow_legacy_zh_tex` | Boolean (`true` for legacy dual trees) | Suppress hard `single_tex_source` error while still excluding `sections_zh/` and `*_zh.tex` from EN globs. |

- **Tracked draft deferrals (`% gate-sorry`)**: Place `% gate-sorry: <check> — <reason>` on a flagged line (or the line above it; underscored check names such as `single_tex_source` are supported). Draft builds deliver the PDF and list open sorries; `--no-sorry` turns every sorry into a hard failure at freeze.

## 2. Deterministic Gates

- **Milestone batch check**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (optional flags: `--no-sorry`, `--no-compile`, `--no-verify-bib`, `--layout-check`, `--render-pages`). Enforces `single_tex_source` (hard error when both EN and ZH `.tex` trees coexist; pure-ZH papers are preserved; EN globs exclude `sections_zh/` and `*_zh.tex`), runs term/acronym/ref/cite/unescaped-percent/host-path-leak checks, core narrative checks (`paper_narrative_checks.py`: `LEAK-RUNAWAY-CAPTION`, `CAPTION-UNREADABLE-SOUP`/`DENSE`, `SPINE-FLOAT-UNREFERENCED`/`LATE-REF`/`CONTRIB-NO-EVIDENCE`/`MATH-FIRST`/`CONCLUSION-NEW-NUM`, `CONCEPT-SENSE-CLASH-*`/`FIG-TEXT-DRIFT`/`TITLECASE-COINAGE`, `OVERCLAIM-TOST-FALLACY`/`UNIVERSAL`, `NARR-4DEC-WALL`/`TABLE-RECITATION`/`PROSE-NUM-STUFF`/`ABS-CI`/`ABS-PVAL`/`ABS-4DEC`/`ABSTRACT-OVERLONG`/`NESTED-BRACKETS`/`PAREN-BOMB`/`AI-SLOP-*`/`INLINE-MATH-SOUP`/`CODE-TOKEN-IN-PROSE`, `STORY-TOC-CONTRIB-HEADER`/`LABEL`/`DEFENSIVE-CONTRIB`, `TAB-*`; configurable via `narrative_checks_allow` / `disable_narrative_checks`), delegates layout/page/squeeze-hack and PDF hygiene checks to `skills/latex-typeset/scripts/layout_audit.py`, and runs formal provenance (`number_provenance.json`, `ci_of`) and theory checks.
- **Pure-polish diff guard (`polish_diff.py`)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --polish-diff <git_ref>` (or standalone `python skills/paper-write/scripts/polish_diff.py --old <v1> --new <v2> [--stage story|language]`) blocks accidental changes to table rows, display math, citations (natbib + biblatex), or unexplained new numbers during story/prose/visual passes; use `--stage story` when running `/story` + `/closeread` before locking prose under `language` (ignoring LaTeX layout settings like `width=0.95\linewidth`, `\tabcolsep`, `\vspace`, while allowing valid rounding and ratio-to-percent summaries such as `0.6214 -> 62%`).
- **BibTeX verification & DBLP formatting**: `python skills/paper-write/scripts/verify_bib.py references.bib [--cited-from paper_dir] [--offline] [--format-dblp --out clean.bib] [--expand-arxiv-authors] [--no-verify]` verifies citations against arXiv/Crossref/OpenAlex/Semantic Scholar (network failures return `CITE-UNCHECKED` / exit `3`, never a silent pass; manual checks use `bibcheck = {by hand: ...}`) and optionally normalizes venues, `"First Last"` authors, and braced title acronyms to DBLP style.
- **Formal table, provenance & theory verifier**: `python skills/paper-write/scripts/manuscript_formal.py --results-to-tex <RESULTS.json> --out-tex <table.tex> --bindings-out <bindings.json>` renders LaTeX tables and bindings directly from JSON. Full audit (`--draft-dir <dir> --ledger-bindings <json> --no-sorry`) verifies `results/number_provenance.json` drift (`PROV-DRIFT`), paired 95% CI direction (`ci_of` disambiguation), ratio arithmetic, cross-file symbol collisions, Lean 4 `sorry`/axiom hygiene, and Python `code_ref` AST bindings.

## 3. Blind Review, Human Triage & Hard 2-Round Stop (`review_panel.py`)

`python skills/paper-write/scripts/review_panel.py <paper.pdf|paper_dir> --out-dir <out> [--venue ICML] [--mode review|pitch|freeze] [--compare <prev_target> --n 3] [--cross-family] [--blank-bundle] [--compact] [--dry-run]`

- **Stage 0 Cold-Advisor Pitch (`--mode pitch`)**: Accepts 0-`.tex` Stage 0 directories containing `*blueprint*.md` / `*.md` (as well as `.tex`/`.pdf`), calibrated against 2 recent (`<=3y`) target-venue anchor papers. Runs a single-call 45-second cold read by a venue-calibrated advisor/Area Chair (`pitch_advisor_clause(venue)`: ICML/NeurIPS Mamba/ViT; ACL/EMNLP Transformer/BERT/Llama; plus CVPR/MLSys/Nature/JMLR), returning exact 5 JSON keys: `open_problem`, `why_prior_fail`, `one_change`, `lab_bookkeeping` (flagging coined compound jargon, premature equations/constants, and scheduling clutter), and `ready_to_draft`.
- **Single-Pass Blind Review (`--mode review`)**: Flattens `\input`/`\include`, strips `%` comments, renders page PNGs, and folds the `[missing_inference]` + single-canonical-method check directly into single-pass `REVIEW_RUBRIC` (0 extra LLM calls). `rds polish-start` blocks when open `[EVIDENCE]` blockers exist unless `--allow-with-evidence-blockers` is passed. Pass `--compact` to print a `<=20`-line chief-editor digest (`format_review_compact`) reading real `panel_summary.json` / `pitch_summary.json` fields.
- **Hard 2-Round Stop**: Review history hashes the canonical paper root (`main*.tex`, `paper_gate.json`, or `*blueprint*.md`), unifying `main_en.tex`, exported PDFs, and `sections/*.tex` under one counter. Only `--mode review` with `valid_reviewers >= 1` increments `review_round` (`pitch`, `freeze`, `code-audit`, `dry_run`, and 0-reviewer API failures are exempt). Before calling reviewers on Round 3 (`prev_round >= 2`), `review_panel.py` hard-stops (`exit 2`, 0 tokens) and instructs either `--mode freeze` or explicit reset via `--rollback tier1|tier2`. `--compare` never resets `review_round`.
- **Pairwise A/B Comparison (`--compare <prev_target> [--n 3]`)**: Strips comments and presents candidate vs. baseline in random `A/B` order (`compare_summary.json`), triggering `revert_soundness_regression` on soundness drift.

## Freeze Review and Finding Schema

`python skills/paper-write/scripts/review_panel.py <paper_dir> --mode freeze --out-dir <out> [--cross-family] [--dry-run]`

1. Dispatches dual blind reviewers with the active primary-source Scientific Taste Constitution (`rds taste`) and records `manuscript_sha` plus lineage check.
2. **Finding schema**:
   - Required blocker fields: `severity` (`fatal` | `major` | `minor`), `kind` (`evidence` | `presentation`), `destination` (`table|appendix|setup|limitations|...|in_place`, surfaced in `--compact` as `-> table`), `threatens` (exact invalidated main claim, or `"close-read credibility"` for aggregated 5+ close-read blockers; empty `threatens` demotes `major` to `minor`), `location`, `issue`, and `fix`; `search_quote` (exact verbatim Ctrl+F quote) is prompt-required and tracked in `triage.counts.missing_search_quote` (never demotes real scientific blockers so incomplete outputs cannot bypass freeze).
   - Open `fatal` or `major` `[EVIDENCE]` blockers return the manuscript to `research-gate` (`return_to_experiment_loop`); in `exposition`/`all`/`freeze`, `5+` combined cross-section close-read defects (symbols/indices, first-use grounding or coined headings, claim-exhibit mismatches, ghost claims/hidden confounders, or abstraction-layering leaks) aggregate into 1 `major` `presentation` blocker (`threatens="close-read credibility"`, `destination="in_place"`) blocking `READY_TO_FREEZE`; `minor` items remain advisory.

## 4. Clean-Room Revision & Visual Page-Audit Discipline

- **Single-source EN `.tex` + Easy-Read ZH PDF**: Keep English `.tex` as the sole LaTeX source (`single_tex_source`) and render an easy-read Chinese study PDF on demand via `rds bilingual <dir>` (never maintain parallel `sections_zh/*.tex` trees).
- **Whole-paragraph rewrite (no patch-on-patch grafts)**: Place complete 3-seed grids, 95% CIs, win/loss tallies, worst-case seeds, and protocol details into **Tables and Appendix** first; then rewrite the entire affected paragraph fresh from the One-Shot Card (`rds brief <sec>`) and `panel_summary.json`—banning `search_quote` sentence grafts, semicolon add-ons, or repeated table-note disclaimers for logic/symbol/scope fixes. Verify numeric/table/citation preservation via `rds polish-check` (`polish_diff.py`) and judge crispness by human 60s diff/PDF review or `rds review --compare`.
- **Context hygiene**: Keep full review JSONs on disk (`rds review --compact`), and offload rendered `page-*.png` visual inspection to a read-only `Model="flash"` subagent returning only a compact defect table (`Page | Region | Defect | Fix`).
