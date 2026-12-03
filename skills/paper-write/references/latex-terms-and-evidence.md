# Terminology and evidence in LaTeX papers

`paper_gate.json` belongs to the paper. Running `paper_gate.py PAPER_DIR` previews corrections. `--fix` applies registered corrections to the source files and backs up their prior contents. The same terminology check runs with the embedding service offline.

| Entry | Use | Effect |
| --- | --- | --- |
| `terms` | `["old name", "canonical name"]` when both names denote the same thing throughout the manuscript | Prefer the longest complete phrase. Report the change or apply it with `--fix`. |
| `acronyms` | Mapping from an abbreviation to its official expansion | Check the first use in the abstract and the body independently. |
| `term_context` | Mapping from an expression to `{ "canonical": "named concept", "note": "when it applies" }` | Report occurrences with their context and keep the author's wording. Move the entry to `terms` after a decision supporting a manuscript-wide replacement. |
| `semantic.term_ignore` | A phrase, or `["candidate", "canonical"]` for a rejected pairing | A phrase suppresses that candidate everywhere. A pair suppresses only that proposed equivalence. |

Run `--semantic` to find additional candidates with the local embedding service configured in `semantic.url` and `semantic.model`. Each candidate includes an example from the manuscript. Compare the definitions and the scope of the terms before editing the glossary. Technical qualifiers such as `1D`, `2D` and `FP32` are part of the phrase.

When files change, the command immediately emits `PAPER_GATE_AUTOFIX_APPLIED`. Read the linked `.gate_backup/<run>/writer_review.json`. Each edit gives its kind, paper-relative file, final line and column, previous wording, replacement and final sentence context. Check meaning and grammar in those passages and carry the approved names into the next draft. Preview runs and unchanged reruns do not emit another event. Each applied run retains its own receipt with the original files.

`semantic.restate_metric_groups` maps a metric family to its spellings. When both sentences name metrics and the families are disjoint, the gate ranks the pair below the other duplicate candidates. The displayed top pairs share a report limit.

`semantic.evidence.files` lists paper-relative experimental sources. `tasks`, `datasets` and `metrics` inside `semantic.evidence` each map a condition name to alternate spellings. Include vocabulary for claims that would need evidence even when no result exists yet. For an empirical clause, the report looks for the stated conditions together in a measured passage from those files. It shows the candidate passage or warns when none is found. Authors check the value, comparator and interpretation against the source. Purely tabular results without a measured sentence or caption can require manual location.

`semantic.evidence.dataset_tasks` maps a benchmark to its task, for example `{"GoPro": "deblurring"}`. A passage that names the benchmark then also counts as naming the task, so an abstract claim about "GoPro deblurring" matches "On GoPro, Restormer reaches 32.92 dB". A clause that reports several benchmarks ("32.92 dB on GoPro and 30.22 dB on HIDE") is checked once per benchmark. A claim that combines metrics may take each figure from a different sentence of the same study.

The deterministic `scope` check runs without `--semantic` and uses the same `tasks` and `datasets` vocabulary. A task or dataset named in the abstract or conclusion must also appear in one of `semantic.evidence.files`, even as a pending run. Otherwise the gate reports an error, because readers would first meet that experiment in the conclusion. Introduce it in the experiments or remove it from the summary. List deliberate exceptions in `scope_allow`.

## Milestone Gate and Freeze Review Protocol

### Milestone compilation (`paper_gate.py`)
- Finish all planned edits across `latex/sections_en/`, `latex/sections_zh/`, and `paper_gate.json` first, then run `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix` once per milestone. Deliver only when it exits `0`.
- `--milestone` automatically runs `verify_bib.py` (when `.bib` exists) and TeX Live `chktex` (when installed), auto-fixes registered term variants, undefined first-use acronyms, and self-range cross-references, and checks duplicate display equations, figure-only acronyms, number claims against same-named main-table rows, floats placed `>=2` pages late or after the Conclusion, unresolved refs, and abstract/conclusion `scope`.
- `scripts/paper_gate_watch.py` (started at logon) runs the gate without `--fix` 30 s after the last save and notifies on failure. Passing builds copy the PDF to `deliver_as` (one path or a list, e.g. an Obsidian library delivery path).
- When introducing an acronym, coined term, or new module name, register it in `PAPER_DIR/paper_gate.json` in the same edit. Allowed placeholders (`TBD`) are counted rather than failed. A line-scoped `% gate-sorry: <check> — <reason>` (on the flagged line or the line above) turns that error into a counted sorry while still delivering the PDF; markers lacking a reason or matching no error fail. Final submission builds require `--no-sorry`.
- Add `--render-pages` only on venue-wrapper switches, tight page limits, or final freeze; when main context exceeds 150k tokens, delegate intermediate page-image checks to a clean-context `flash` subagent.

### Tier 1 & Tier 2 Freeze Checks (`freeze_review.py`)
1. **Tier 1 (mechanical parity & formal bindings)**: Run `verify_manuscript_formal.py` (with `--require-headline-bindings` and `--require-body-bindings` before freeze), `check_sentence_clarity.py --submission-mode --strict-deai` on both languages, and `paper_gate.py --compile` (plus `--verify-bib` and `--check-bundle <archive>` before submission) on `latex/paper_gate.json` and `latex/paper_gate_zh.json`. For LaTeX, parity checks section names, labels, and decimal/percentage counts per section.
2. **Tier 2 (parallel independent freeze review)**: Complete Revise & de-scar cross-audit first, then run `freeze_review.py`, which stages hashes and dispatches two independent read-only reviews in parallel (neither sees the other's report or the lead's verdict/summary; stop reviewers afterward; changed drafts require fresh reviews):
   - `independent-reviewer` (math, claims, entailment): JSON verdict must be `PASS` and match the staged source hashes (`latex/sections_en/*.tex`, `latex/sections_zh/*.tex`).
   - `editorial-reviewer` (`codex exec -s read-only`): audits framing, flow, and EN/ZH fidelity on the same drafts, bindings, ledger rows, and `run_meta.json`.
3. **Finding schema & incremental re-reviews**: Every audit item records `id`, `severity`, `type`, `status`, `evidence`, and a `countercheck`; an open `critical` or `major` finding requires a resolution condition and cannot coexist with `PASS`. Build review packets with `scripts/build_review_brief.py` (first freeze sends all sections; later freezes send changed section diffs, open findings, and used bindings, stamping `section_sha256`). On re-review pass `--prior-audit-json`: every earlier open finding must reappear with updated status and an `origin` (`inherited`, `revision_regression`, `previously_undetected`, `newly_revealed_by_evidence`, or `external_standard_change`).

