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

- **Milestone batch check**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (optional flags: `--no-sorry`, `--no-compile`, `--no-verify-bib`, `--layout-check`, `--render-pages`). Runs EN/ZH term/acronym/number/ref/biblatex-cite checks, deterministic narrative, concept-hygiene, overclaim & structural-spine checks (`paper_narrative_checks.py`: `LEAK-RUNAWAY-CAPTION`, `SPINE-FLOAT-UNREFERENCED`/`LATE-REF`/`CONTRIB-NO-EVIDENCE`/`MATH-FIRST`, `CONCEPT-SENSE-CLASH-*`/`FIG-TEXT-DRIFT`/`TITLECASE-COINAGE`, `OVERCLAIM-TOST-FALLACY`/`UNIVERSAL`, `NARR-4DEC-WALL`/`ABS-CI`/`NESTED-BRACKETS`/`PAREN-BOMB`, `STORY-TOC-CONTRIB-HEADER`/`DEFENSIVE-CONTRIB`; configurable via `narrative_checks_allow` / `disable_narrative_checks`), delegates layout/page/squeeze-hack and PDF anonymity/Type-3/path-leak hygiene checks to `skills/latex-typeset/scripts/layout_audit.py`, and runs formal provenance (`number_provenance.json`, `ci_of`) and theory checks.
- **Pure-polish diff guard (`polish_diff.py`)**: `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --polish-diff <git_ref>` (or standalone `python skills/paper-write/scripts/polish_diff.py --old <v1> --new <v2>`) blocks accidental changes to table rows, display math, citations (natbib + biblatex), or unexplained new numbers during story/prose/visual passes (ignoring LaTeX layout settings like `width=0.95\linewidth`, `\tabcolsep`, `\vspace`, while allowing valid rounding and ratio-to-percent summaries such as `0.6214 -> 62%`).
- **BibTeX verification & DBLP formatting**: `python skills/paper-write/scripts/verify_bib.py references.bib [--cited-from paper_dir] [--offline] [--format-dblp --out clean.bib] [--expand-arxiv-authors] [--no-verify]` verifies citations against arXiv/Crossref/OpenAlex/Semantic Scholar (network failures return `CITE-UNCHECKED` / exit `3`, never a silent pass; manual checks use `bibcheck = {by hand: ...}`) and optionally normalizes venues, `"First Last"` authors, and braced title acronyms to DBLP style.
- **Formal table, provenance & theory verifier**: `python skills/paper-write/scripts/manuscript_formal.py --results-to-tex <RESULTS.json> --out-tex <table.tex> --bindings-out <bindings.json>` renders LaTeX tables and bindings directly from JSON. Full audit (`--draft-dir <dir> --ledger-bindings <json> --no-sorry`) verifies `results/number_provenance.json` drift (`PROV-DRIFT`), paired 95% CI direction (`ci_of` disambiguation), ratio arithmetic, EN/ZH parity, cross-file symbol collisions, Lean 4 `sorry`/axiom hygiene, and Python `code_ref` AST bindings.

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

## 4. Body Parenthetical Hygiene, Spec Layering & Findings Framing (`paper_body_hygiene.py`)

- **Body parenthetical gates (`warn`)**: `NARR-PAREN-SEMICOLON-STUFF` (>=3 semicolon clauses or >=2 clauses totaling >=75 chars), `NARR-PAREN-PARA-STACK` (>=4 explanatory parens in one main-body paragraph), and `NARR-PAREN-DENSE-BODY` (>=8 hits and >=15.0/1k word-units document-wide; full profile always saved in `parse_coverage["body_parenthetical_profile"]`). Balanced outer-span scanning excludes Abstract, floats/captions, tables, theorem/proof/algorithm/code environments, Appendix, math, acronyms, crossrefs, multi-citations, and concise statistical shorthands `(n=..., p<..., 95% CI ...)`.
- **Main-body vs Appendix layering (`NARR-PROSE-SPEC-CLUTTER`)**: Flags >=2 engineering specification items (software version pins, GPU SKUs with hardware-context guard on `L4`, tensor-shape stacks, per-run win/loss tallies) in main-body prose outside Experimental Setup, Implementation Details, Reproducibility, Appendix, tables, and code blocks. Never flags or strips sample size n, key 95% CIs, negative results, or failure boundaries.
- **Contributions vs Findings framing (`NARR-CONTRIB-BOUNDARY-HEADLINE`)**: Inspects the exact lead-in sentence immediately before an Introduction list. Flags boundary/reversal/limitation headlines only under a `contributions` lead-in; hard-exempts `findings` / `observations` / `takeaways` lead-ins and positive domain-level phrases (e.g., boundary-preserving restoration). Always read exact source framing on disk before critiquing and never flip an evidence-backed judgment without new data.

## 5. Anti-Regression Prose Locks & Monotonic Ratchet (`paper_prose_ratchet.py`)

Prevents post-revision prose regression and whack-a-mole caveat transfer across rounds:

- **All-section visibility & clean scan boundary**: `paper_narrative_checks.py` and `paper_prose_ratchet.py` scan every main-body `\section` (including `Analysis`, `Ablation`, `Mechanism`, `Discussion`, and `Trade-Off` sections previously invisible to Experiments-only regexes) while excluding `.gate_backup/`, `reviews/`, `review_out/`, `archive/`, and standalone `\begin{tikzpicture}` files and respecting `paper_gate.json` `main_tex`.
- **4 Anti-whack-a-mole detectors (`warn`, 6-field guided diagnostics)**:
  - `NARR-PROSE-NUM-WALL`: Main-body section (outside Setup/Theory) exceeding `45.0` result numbers/1k words (with `>= 20` result numbers in `>= 150w`) or any single sentence packing `>= 6` result numbers.
  - `NARR-AUDIT-SPEAK-IN-PROSE`: Internal audit/rebuttal register leaked into main-body prose (`X/Y clips/scenes/seeds`, `paired bootstrap 95% CI`, `worst scene/seed`, `minimum margin`, `CI spans zero`, `within noise`, `across recipes`; `>= 3` in one section or `>= 5` body-wide). Keep full verification trails in Tables and Appendix; state scientific conclusions in prose.
  - `NARR-WHACKAMOLE-DEFENSE`: Clearing parentheses by shifting caveats into `>= 5` `Appendix~\ref{...}` pointers or `>= 5` em-dashes (`>= 5.0/1k`) inside one section.
  - `NARR-SECTION-MATH-DENSITY`: Non-theory main-body prose exceeding `55.0` inline math spans/1k words (`>= 35` spans in `>= 200w`, excluding theory/stability subsections and theorem/proof/equation blocks).
- **Monotonic readability ratchet (hard blocker, exit 1)**: Save a 6-axis baseline (`rds verify <paper_dir> --save-ratchet <snap.json>`) before any revision pass and enforce it after editing (`rds verify <paper_dir> --ratchet <snap.json>`). Hard-blocks `RATCHET-SCOPE-SHRINK` (audited main body `< 70%` of baseline), `RATCHET-WHACKAMOLE-TRANSFER` (parens drop `>= 2/1k` while em-dashes/Appendix refs/audit-speak spike), `RATCHET-REGRESSION`, and per-section `RATCHET-SECTION-REGRESSION`.
- **4-Beat Abstract discipline & anti-regression ratchet (`paper_numeric_profile.py`, `paper_prose_ratchet.py`)**:
  - `NARR-ABSTRACT-LEDGER`: Fires on dense result scorecards (`>= 8` result numbers, or `>= 5` at `>= 34/1k` words or `<= 5` sentences) OR pure result-tail bloat (`>= 4` post-method result sentences consuming `>= 58%` of Abstract words). Calibrated to **0/12 FP** on 12 complete verbatim pre-AI arXiv abstracts (`ResNet`, `Transformer`, `ViT`, `MAE`, `ConvNeXt`, `FlashAttention`, `Khandelwal`, `Weiss`, `Hahn`, `Merrill`, `Sukhbaatar`, `UMAP`).
  - `NARR-ABSTRACT-AUDIT-CLUTTER`: Flags ablation control names, paired-interval / multi-seed / matched-recipe rebuttal disclaimers (`>= 1` strong hit), or low-level GPU/kernel/precision specs (`>= 2` hits) leaked into the Abstract; directs them to Experiments, Setup, or Limitations without deleting evidence from the manuscript.
  - `NARR-ABSTRACT-STRUCTURE`: Flags inverted result-first Sentence 1 openings (dumping model size/latency/benchmark numbers before setting up the problem) or missing causal motivation (`>= 4`-sentence non-thesis-first Abstract jumping from topic to `We propose...` with zero prior-failure/limitation cue).
  - `RATCHET-ABSTRACT-REGRESSION`: Included in `rds verify --save-ratchet` / `--ratchet` (backward-compatible with snapshots lacking `abstract`) to block post-review re-injection of result scorecards, audit/ablation chatter, or result-tail bloat into the Abstract, and surfaced directly inside `rds brief abstract --paper <dir>` work-packets.
- **Two-Step Anti-Patch Revision Protocol**: When addressing reviewer/audit feedback on an existing draft, (1) put complete CIs, win/loss tallies, worst-case seeds, and recipe details into **Tables and Appendix** first; (2) rewrite the affected prose paragraph/section as a fresh conclusion-first narrative rather than grafting parenthetical or em-dash caveats onto existing sentences, then verify with `--ratchet`.

## 6. Subagent-Isolated Revision & Context-Slimming Protocol (`paper_subagent_pack.py`)

Prevents main-conversation context bloat and vision-token cache cliffs during multi-round manuscript editing while preserving frontier writing quality:

- **Chief-Editor vs Subagent Split**:
  - **Main session (Chief Editor)**: Reads only <=25-line `--compact` digest envelopes (`rds verify <dir> --compact`, `rds review <dir> --compact`), <=250-word section receipts, and <=300-word visual defect tables; holds scientific judgment and user sign-off.
  - **Section Revision Subagents (`TypeName="self"`, `Model="inherit"`)**: Run the **same frontier model** in an isolated context fed strictly by a <=16 KB disk work-packet (`rds brief <sec> --paper <dir> --out <dir>/.rds/packets/<sec>.md`, or batch-pack all dirty sections via `rds brief --paper <dir> --all-dirty`). Never downgrade prose authoring to a small/flash model.
  - **Write-Lock Parallelism**: `paper_subagent_pack.py` maps each section to its physical `.tex` source. Disjoint section files (`parallel_safe=true`, e.g., `sections/method.tex`, `sections/experiments.tex`, `sections/analysis.tex`) may fan out to parallel `self` subagents; sections sharing a single `.tex` file (`parallel_safe=false`) MUST run serially. Shared Tables/Appendix additions during parallel fan-out are reported in receipts and applied once by the Chief Editor.
  - **Visual Page-Audit Offload (`TypeName="research"`, `Model="flash"`, read-only)**: Inspects all rendered `page-*.png` previews in isolation so zero bulk images enter the main session; returns only a compact text table (`Page | Region | Defect | Fix`).
- **Cross-Window Handoff**: Run `rds brief --handoff <paper_dir> [--ratchet <snap.json>] [--review-summary <panel_summary.json>]` to emit a <=40-line self-contained state card for instant fresh-window continuation.
