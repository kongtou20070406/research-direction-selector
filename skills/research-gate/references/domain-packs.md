# Research Domain Packs (`rds init --domain <domain>`)

RDS defaults to `ml` (100% backward compatible) and provides lightweight domain packs in `scripts/rds_domains.py` so Mathematics, Systems/Infrastructure, Natural Science, and General Research projects inherit the right templates, literature sources, and manuscript gates without duplicating skills.

## Supported Domains & Aliases

| Canonical `domain` | Aliases | Default Venue | Literature Sources | Auto-Exempt ML-Only Paper Checks |
|---|---|---|---|---|
| `ml` (default) | `ai`, `dl`, `nlp`, `cv`, `rl` | `icml` | arXiv + OpenAlex | None (full empirical ML checks) |
| `math` | `mathematics`, `pure-math`, `theory`, `tcs`, `formal` | `math` | arXiv + OpenAlex | `NARR-ABS-CI`, `NARR-ABS-PVAL`, `NARR-PROSE-NUM-STUFF`, `PAGE1-SUBJECT-ELLIPSIS`, `LAB-REPORT-REGISTER`, `TAB-NO-DEDICATED-ABLATION` |
| `systems` | `system`, `infra`, `infrastructure`, `sys`, `compiler`, `hardware`, `distributed`, `kernel`, `os`, `db` | `mlsys` | OpenAlex + arXiv | `NARR-ABS-PVAL`, `PAGE1-SUBJECT-ELLIPSIS` |
| `science` | `physics`, `chemistry`, `chem`, `biology`, `bio`, `materials` | `nature` | OpenAlex + arXiv | `PAGE1-SUBJECT-ELLIPSIS`, `TAB-NO-DEDICATED-ABLATION` |
| `general` | `other`, `misc` | `arxiv` | OpenAlex + arXiv | `PAGE1-SUBJECT-ELLIPSIS`, `TAB-NO-DEDICATED-ABLATION` |

## Math Pack (`--domain math`)

- **Goal & Belief Discipline:** `rds init <dir> --mode program --domain math` scaffolds `GOAL.md` with the 6-field immutable objective (`statement`, `domain`, `quantifier_order`, `assumptions`, `evidence_standard`, `completion_standard`) and an explicit `What this does NOT prove` block.
- **Refutation & Proof Laws:** Follow `references/theory-construction.md`: finite checks never prove a universal claim; one verified in-domain counterexample refutes a universal claim; a failed proof does not refute the statement (`failed proof != refuted statement`); declare `conditional_on` whenever a proof relies on an unproven conjecture.
- **Verification:** Prefer exact symbolic/SMT/formal checks (SymPy, Z3, Lean 4) plus minimal counterexample regressions; remember `exit 0` or an empty bounded search never proves absence or mathematical truth.
- **Manuscript Gates:** Preserves compile, references, citations, provenance, `INTRO-DANGLING-SYMBOL`, `PAGE1-ORPHAN-CONTRAST`, and AI-slop rhythm checks while automatically disabling empirical-ML-only CI/p-value/ablation alerts.

## Systems / Infrastructure Pack (`--domain systems` or `--domain infra`)

- **Goal & Correctness Oracle:** `rds init <dir> --mode probe --domain infra` scaffolds `GOAL.md` around target hardware/OS bottlenecks, matched baselines, a strict semantic/numerical correctness oracle, tail latency (`p99`), throughput, memory/cost targets, and failure/threat models.
- **Literature Retrieval:** Prioritizes stdlib OpenAlex alongside arXiv so systems venues (`OSDI`, `SOSP`, `ASPLOS`, `VLDB`, `MLSys`, `EuroSys`) are retrieved even when absent from arXiv.
- **Verification:** Separate clean reference behavior from optimized kernels/schedulers/allocators behind deterministic oracle parity tests; `exit 0` without oracle verification is never valid evidence.

## How Domain Is Resolved

1. Explicit `domain` in `paper_gate.json` (or `--domain` CLI flag on `rds frontier scan/align`) takes highest precedence.
2. Otherwise RDS reads `domain` from the nearest `.agents/brief.json` (set by `rds init --domain <d>`).
3. If unset, RDS defaults silently to `ml`. To re-enable a domain-exempted paper check on a specific manuscript, list its code under `narrative_checks_enable` in `paper_gate.json`.
