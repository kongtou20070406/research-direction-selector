# Rebuttal and Revision

Mechanical checks run in [check_rebuttal.py](../scripts/check_rebuttal.py) so reviewers spend tokens only on judgment.

## Folder

```text
rebuttal/
  rebuttal.json     char_limit, forbid (project-forbidden terms), revised_dir
  manifest.json     hashes of the submitted source (snapshot step)
  reviews/          reviews exactly as downloaded
  ledger.json       one entry per reviewer comment, updated in place
  replies/          one file per reviewer, general response, AC note
  bindings.json     every decimal or percentage in the replies -> ledger value
  QA.json           written by check_rebuttal.py
```

Ledger entry: `id` (`R1-C2`, `AC-C1`), `source`, verbatim `quote`, `concern`, `status` (`open`, `planned`, `drafted`, `done`, `blocked`, `accepted_limit`), `action` {`kind`: `edit` | `experiment` | `clarify` | `limitation` | `no_change`, `location` as `path#anchor`, `rationale`}, `evidence`.

## Steps

1. Snapshot the submitted source before touching it: `python skills/paper-write/scripts/check_rebuttal.py snapshot <source> --out rebuttal/manifest.json --allow <files>`.
2. Split every review into ledger entries with a verbatim quote. Keep one canonical ledger. Group concerns that several reviewers share for the general response.
3. Give each entry one action. Use `accepted_limit` to acknowledge a limitation instead of hiding it. New experiments pass research-gate and the project's constraints, and their numbers enter the experiment ledger before any reply cites them.
4. Draft the replies. Start each paragraph with its tag, e.g. `[R1-C2]`. Answer the concern in the first sentence, give evidence second, and state the paper change third. Concede valid points and promise only what the ledger records. The AC note lists changes, the evidence behind them, and any remaining disagreement. Chinese working copies are fine; submitted replies are English.
5. Run `python skills/paper-write/scripts/check_rebuttal.py check rebuttal --forbid <terms>` until it prints PASS. It checks quotes, tag coverage, character limits, promises, `done` locations, experiment evidence, number bindings, forbidden terms, and the source snapshot.
6. Revise the paper and run `python skills/paper-write/scripts/paper_gate.py PAPER_ROOT --milestone --fix`. Build a latexdiff PDF, inspect every changed page, and keep the page count within the venue limit.
7. Send one editorial reviewer `QA.json`, the ledger, the replies, and the reviews (not the whole paper) to judge responsiveness, tone, and missing concessions. Findings follow the schema in [gates-and-freeze.md](gates-and-freeze.md#freeze-review-and-finding-schema).

## Hypothetical or real objection

When a reviewer or collaborator raises a methodological or positioning objection (e.g., questioning receptive field, baseline class, or model category), verify raw evidence before drafting any defense:
1. List the complete metric column from the manuscript's tables, including every baseline that scores higher on that metric.
2. Check whether the evaluation yardstick assumed by the objection holds for this task, citing measured evidence on both sides.
3. Locate the sentence that invited the objection: trim genuine overclaims without weakening valid motivation, verified trade-offs, Abstract closing, or Conclusion opening to placate a hostile critique. Keep protocol specs in Setup, per-sample extremes in Appendix tables, and scope limits in §7 instead of stapling caveats onto headline prose ([writing-craft.md](writing-craft.md#calm-revision-discipline)). Before replying, run a blind read-only check on the question, sections, and tables without passing the lead's draft reply via `python skills/paper-write/scripts/review_panel.py <paper_dir> --out-dir <out> --focus "<objection>"` (or `python skills/paper-write/scripts/freeze_review.py --draft-dir <dir> --out-dir <out>`).

## Writing rules

- Prioritize soundness, novelty, and missing evidence; presentation points come last.
- No defensive framing, flattery, or blaming the reviewer.
- Do not introduce a claim that is not in the ledger or the evidence.
- When declining a request, give the reason and the evidence, and record `no_change` with its rationale.
