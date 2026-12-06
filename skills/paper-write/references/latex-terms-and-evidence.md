# Terminology and evidence in LaTeX papers

`paper_gate.json` belongs to the paper. Running `paper_gate.py PAPER_DIR` previews corrections; `--fix` applies registered corrections and backs up prior files in `.gate_backup/<run>/writer_review.json`.

| Entry | Use | Effect |
| --- | --- | --- |
| `terms` | `["old name", "canonical name"]` for manuscript-wide synonyms | Prefer longest complete phrase; report or apply with `--fix`. |
| `acronyms` | Abbreviation -> official expansion | Check first use in Abstract and body independently. |
| `term_context` | Expression -> `{ "canonical": "named concept", "note": "when it applies" }` | Report occurrences in context without replacing automatically. |
| `semantic.term_ignore` | Phrase or `["candidate", "canonical"]` | Suppress false-positive candidate or proposed equivalence. |

`semantic.evidence.files` lists paper-relative experimental sources, with `tasks`, `datasets`, `metrics`, and `dataset_tasks` mapping condition names to alternate spellings. The deterministic `scope` check verifies that every task or dataset named in the Abstract or Conclusion appears in `semantic.evidence.files` (unless listed in `scope_allow`).

## Milestone Gate and Freeze Review Protocol

- **Batch milestone run**: Register new acronyms/terms in `paper_gate.json` in the same edit, finish EN/ZH section edits, and run `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` (`--no-sorry` at freeze). Line-scoped `% gate-sorry: <check> — <reason>` tracks intentional draft deferrals; `--render-pages` is reserved for venue switches, tight page limits, or freeze.
- **Tier 1 & Tier 2 freeze checks (`freeze_review.py`)**:
  1. *Tier 1*: `verify_manuscript_formal.py --require-headline-bindings --require-body-bindings`, `check_sentence_clarity.py --submission-mode --strict-deai`, and `paper_gate.py --compile --no-sorry` across `paper_gate.json` and `paper_gate_zh.json`.
  2. *Tier 2*: `freeze_review.py` stages SHA-256 source digests and dispatches parallel read-only `independent-reviewer` (math/entailment JSON verdict `PASS` bound to `manuscript_sha256`) and `editorial-reviewer` (framing, flow, EN/ZH fidelity).
  3. *Finding provenance (`build_review_brief.py`)*: Audit items carry `id`, `severity`, `type`, `status`, `evidence`, and `countercheck` (open `critical`/`major` items require `resolution` and block `PASS`). On re-review (`--prior-audit`), every prior open finding must reappear with `origin` in `{inherited, revision_regression, previously_undetected, newly_revealed_by_evidence, external_standard_change}`.
