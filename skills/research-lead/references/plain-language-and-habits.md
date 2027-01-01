# Plain-Language Supervision, Word Discipline & 27 Machine-Draft Habits

> Upstream provenance: Adapted directly from [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit) (`AGENTS.md`, `prose.md`, `concepts.md`, and upstream `check_paper.py`), licensed under the MIT License (Copyright (c) 2026 Leheng Sheng).

Instead of instructing an LLM with subjective style adjectives ("be lively", "sound human"), `ml-paper-audit` enforces plain language through four concrete mechanisms: (1) a fixed no-jargon chat template checked against a blind reader, (2) main-session context isolation from raw tool dumps, (3) explicit obscure-to-plain & sense-clash replacement tables, and (4) 27 empirical machine-draft habit detectors.

---

## 1. Plain-Language Chat Protocol

> Guiding principle: **serve the human researcher rather than the template.** Use structured slots, compact tables, or brief check-ins whenever they clarify judgment; never contort wording or pad sections to satisfy a form.

Used by the main session in chat (never buried in an auxiliary file) at direction lock, milestone close, review round end, or full progress alignment. **Core constraints: avoid private coinages, unexplained jargon, and raw log dumps.**

1. **研究的问题**：学界既有假设为何（或原有评测、证明与方法存在何种缺失），实际症结何在，为何具有研究价值。
2. **我们发现/做了什么**：一句核心结论，配一个具体实例说明。
3. **核心结果**：最具说服力的一至两项实证指标，标注可核验数字、参照基线及提升幅度。
4. **叙事主线**：三步陈述（发现型：现象 → 机制 → 解法与边界；方法型：结构性问题 → 核心改动 → 实证收益）。
5. **逻辑链薄弱处**：当前证据最薄弱的环节及下一步核验计划。

**Blind-reader verification:** compare this summary against a zero-context reviewer's 2–3 sentence retelling. If an independent reader extracts a different main finding, repair the argument structure before polishing prose.

**Main-session isolation (prevents raw log propagation):**
- The main session plans, briefs, verifies ground truth via `rds status --ai`, and communicates with the researcher.
- Subagents execute heavy reading, coding, log analysis, and experiments, returning **a brief summary and file paths (never raw file dumps)**.
- Assign each distinct batch of work to a fresh subagent rather than extending a bloated thread.

**Event-driven cadence & incremental reporting (overrides 60s streaming commentary):**
- **Low-frequency event triggers (no clock heartbeats):** In long-running or streaming-commentary sessions (such as Codex `commentary` / `persistent` mode), never emit routine minute-by-minute progress heartbeats or empty status pings ("still running", "waiting for CPU"). Run 3–5 closely related probes silently and batch them into one coherent update. Emit an intermediate update only when at least one holds: (1) a coherent batch or prior-overturning empirical result lands, (2) a hard blocker or user decision arises, (3) a major milestone closes, or (4) `>= 15-20` minutes have elapsed with substantive new findings.
- **Visual boundaries & clean Markdown:**
  - Separate every qualifying progress update (including event-driven Codex `commentary` updates, standalone turn reports, background-job completions, milestone summaries, or decision requests) with `---` followed by **one** concise header (`### HH:MM · 事项 · 暂无需拍板/需拍板`) so consecutive blocks stay easy to scan.
  - Reserve `>` blockquotes strictly for genuinely prior-overturning findings (never ordinary status transitions).
  - **No mechanical character cap:** do not impose fixed character caps on routine updates. Use 1–2 natural sentences for minor status deltas, and use clean `<= 5`-row tables (human-readable names, no internal script codenames like `v4_ortho`, no three slash-packed metrics in one cell) or short bullets whenever presenting multi-point experimental comparisons—never cram four metrics into one dense sentence.
  - Reserve inline backticks strictly for commands and file paths; write standard metrics, arrows (`↑/↓`), and variables (`k=2`, `n=256`, `x0`, `KV`) as plain text to avoid visual clutter.
  - **Cross-client emphasis:** in UIs supporting inline HTML `<span>` (e.g. Antigravity), color only the few numbers that govern the conclusion (leave neutral numbers uncolored):
    - Green (`<span style="color:#4ade80;font-weight:700">`): threshold met / verified win
    - Amber (`<span style="color:#fbbf24;font-weight:700">`): borderline / warning / within noise / pending
    - Red (`<span style="color:#f87171">`): failed / collapsed / falsified / shortcut detected
    In non-HTML UIs (e.g. Codex Desktop / terminal CLI), bold the 1–2 verdict numbers and rely on clean Markdown tables instead of raw HTML spans.
- **Anti-over-sinicization (keep standard terms verbatim):** Use established ML/math terms directly in English or standard symbols (`T1/T6`, `linear probe`, `affine head`, `loss >= 1.317`, `Coda`, `RoPE`, `KV`, `NLL`, `σ_max`, `x0`, `tok`, `FP32`) instead of awkward literal Chinese translations; ban only private codenames and unexplained jargon, and prefer natural Chinese phrasing (normal colons and direct contrasts are allowed when they clarify the finding).

**Decision-option contract & proactive judgment (no phantom "建议选 A", no sunk-cost hoarding):**
- Lead with your clearest substantive call and rationale before being asked—including recommending deleting an unnecessary component or experiment outright from the paper instead of parking dead tricks in an ablation table. Push back with data when you disagree; never hedge into timid menus waiting for the researcher to make the tough cut.
- Drop empty agreement openers, pitch-deck/marketing copy (e.g., `主视觉 C 位`, `1 秒看懂`, `彻底撑开`), uniform bold-colon bullet templates, and defensive parenthetical glosses at the end of every sentence; state geometry, mechanism, and numbers directly.
- Whenever asking the researcher to decide, list every concrete option (`A:` / `B:`, 1 line each: exact technical lever, compute/time cost, and pass/falsify number or tradeoff) and mark which one you recommend.
- When choosing between unblocking a new route and returning to a legacy one, give both evidence-supported ceilings (or "unknown"), remaining uncertainties, incremental costs, and explicit stopping conditions.
- Bad: `下一步（建议选 A，先加训小模型）` with no `A:` or `B:` listed.
- Good: `下一步二选一（建议选 A）：A：本地 5090 补局部短卷积并把小模型加训到 6000 步（约 6 分钟），看 8/12 跳能否过 85% 且 σ_max > 1.0；B：直接上 50M 跑 L4 对照（约 2 小时），承担底层瓶颈未清的风险。`

**Keep 5 load-bearing technical details (hide noise, never hide auditability):**
Plain language cuts **engineering noise** (terminal logs, retries, path hunting, unchanged job polls), never the concrete facts the researcher needs to audit the AI independently:
1. **Exact mechanism / tensor op changed**: name the actual operation or algorithm in 1 line (e.g. spherical norm + remove parallel input component + Muon on entry matrix), not vague paraphrases ("optimized the update") and not a 10-line derivation wall.
2. **Eval scale, denominator & baseline**: task split, sample count `n`, baseline number, and `↑/↓` direction so noise vs. real signal is immediately visible.
3. **Counter-evidence & uncrossed bars**: weakest link, uncrossed thresholds (e.g. `σ_max = 0.74–0.77 < 1.0`), and competing hypotheses not yet separated.
4. **Explicit A/B technical levers & falsification lines**: each option states what exact technical knob changes, GPU/time cost, and what number confirms or kills it.
5. **Paper-reading cognitive insights**: after reading papers or prior art, surface concrete assumptions/experimental regimes, anti-default findings or failure boundaries, and the specific falsifiable implication for our current track (never generic "paper X is inspiring").

---

## 2. Plain Words, No Coinage & Explain at First Use

**Borrow first, compose second, coin last:**
1. If an established field term exists, use it verbatim rather than inventing a private synonym.
2. Otherwise compose a transparent phrase from ordinary words.
3. Coin a new term only when nothing fits (at most 4 standalone coinages per paper; zero private coinages in routine supervisor chat).

**Explain at first use:**
- A reader opening the message or draft cold must understand every word without looking up private shorthand.
- Never replace one piece of jargon with another (e.g. replacing *importance weights* with *density ratio* instead of *class weights*).
- Keep hyphenated compounds low (`<= 41` per 1,000 words in English drafts; aim `<= 30`). Rewrite one-off compounds (*score-locked*, *label-neutral*, *proxy-only*) as plain phrases.

### Obscure-to-plain replacements

| Avoid | Write instead |
|---|---|
| *X-locked*, *X-locking* | fixed X |
| *X-agnostic* | that ignores X |
| *label-neutral* | leaves the labels unchanged |
| *train-free* | training-free |
| *proxy-only run* | control run |
| *score-shift probe* | short test run |
| *same-order pairs* | pairs with the same ranking |
| affordability | cost |
| undercut | be lower than / match |
| systematize | use (as a standard step) |
| fold into | combine in |
| parity / reach parity | tie / match |
| interior optimum | intermediate optimum |
| regime (for "our setting") | setting |
| reparameterization | mapping |
| displacement | parameter change |
| stratify | group |
| mimic | approximate |

### Sense clashes (words that already mean something else in ML)

| Word | Existing field meaning | Write instead |
|---|---|---|
| probe / probing | linear probe on hidden states, or knowledge probing | test run, diagnostic check, scoring model |
| base (base update / delta) | base model in model merging | name the data the update trained on |
| pre-registered | timestamped protocol sealed before running | fixed in advance (unless timestamped) |
| seed noise | initialization seed variation | run-to-run variation, data-order noise |
| screening | filtering documents | state what is filtered (datasets, candidates) |
| X-aware | awareness (HCI / systems) | state what the step actually does |
| ablation | removing a component | state what was added or varied |

---

## 3. Sentence Shape and Emphasis

- **Default linear shape:** `[short front] + subject + verb early + object`, with subordinate detail hung to the right and the strongest/newest point at the end of the main clause.
- **Rhythm:** follow a long sentence (`>= 35` words) with a short sentence; keep fronts before the main verb `<= 10` words; keep one clear subject per sentence.
- **Emphasis without hype:** put the main result in the main clause, not inside a `Since ...` opener, a parenthesis, or a trailing `, which ...` clause. Avoid cleft filler ("It is important to highlight that ...") and stacked end tails.

---

## 4. Prose Honesty Audit & Machine-Draft Habit Reference (`rds plain`)

`rds plain --mode prose` (`rds/doc/audit_plain.py`) builds 4 line-preserving views (prose, stat, link, sections; auto-detecting LaTeX vs plain/Markdown so plain `%` is never stripped) and checks high-signal **blockers/warnings** (long-sentence runs, unsupported `significantly`, evasive spin, boundary honesty, and ACL ARR `Limitations` & anonymity; AI-slop clichés live in `rds/doc/audit_narrative.py` to avoid duplicate alerts). The 28 empirical habits below (derived in `ml-paper-audit` by diffing a 24,000-word machine-written draft against human ML papers) serve as human editing reference:

| # | Avoid | Use instead |
|---|---|---|
| 1 | `, so` joining two full clauses | `Therefore,` / fronted `Since ..., ...` / `, thereby V-ing` / `As a result,` |
| 2 | `every` as default quantifier | `each` / `for each` |
| 3 | motion verbs for change (`shrinks`, `grows`, `stays`, `beats`, `caps`, `lowers`, `raises`) | `reduces`, `decreases`, `increases`, `remains`, `outperforms`, `is within` |
| 4 | `against` meaning "compared with"; sentence-initial `Against X,` | `compared to` / `compared with` / `with X as ground truth` |
| 5 | coined labels (`headline`, `seed-mean`, `sweep`, `by construction`, `catalogue`, `arm(s)`, `surrogate`, `analogue`, `noise floor`, `stress-test`) | `main result`, `average over seeds`, `baselines`, or a plain description |
| 6 | draft-wide vague labels (`idealized`, `regime`, `resolve/resolvable`, `additive`) | `simplified`, `setting`, `detect/distinguish` |
| 7 | proof register in prose (`recovers`, `reduces to`, `amounts to`, `coincides`, `in place of`, `whenever`, `rests on`) | `is equivalent to`, `corresponds to`, `replacing X with Y`, `relies on`, `when`, `yields` |
| 8 | bare `(Appendix \ref{})` | `(see Appendix \ref{})` / `... can be found in Appendix \ref{}` |
| 9 | `needs` / `extra` for cost | `requires` / `additional` / `without additional` |
| 10 | derivation `gives` / `which gives` | `yields:` |
| 11 | metaphor verbs (`pays`, `buys`, `cuts`, `saves`, `one-time cost`, `trades X against Y`, `carry`) | `requires`, `reduces`, `share the same`, `contains`, `improves`, `affects` |
| 12 | `is expected/predicted to`, `makes no prediction` | `should`, `may`, `is likely to`, `the analysis does not predict` |
| 13 | mid-sentence `therefore` | sentence-initial `Therefore,` |
| 14 | sentence-initial `Its` referring two sentences back | name the referent explicitly |
| 15 | stance predicates (`is standard`, `standard practice`, `we claim`, `not a claimed contribution`) | `is widely adopted`, `..., rather than a contribution of this paper` |
| 16 | table/figure as agent (`Table X lists/compares/measures/gives/scores`) | `We report ... in Table X` / `Table X reports/summarizes/shows` |
| 17 | `the theory` as active subject (`the theory checks/predicts`) | `our analysis ...` / `we do not predict ...` |
| 18 | `does not cover`, `lies outside`, `covers only` | `beyond` / `is (still) limited to` |
| 19 | question-style run-in heads (`What the theory predicts.`) | noun-phrase heads (`Impact of X.`) |
| 20 | `we write X for Y` | `..., where X denotes ...` / `denoted as` / `we define` |
| 21 | `X, not Y` contrast tails | `rather than` |
| 22 | `is/are called` for a decision rule | `is considered X if ...` |
| 23 | mid-sentence `, however,` | sentence-initial `However,` |
| 24 | `the latter` / `the former` | repeat the noun |
| 25 | `next to` for table columns | `together with` |
| 26 | `flag / flagged` for data | `mark(ed)` |
| 27 | `put into context` | `serves as a reference for` |
| 28 | foreign connectives (`Ideally,`, `Nor ...`, `likewise`, `is not free`, `empirical question`, `As a direct corollary`) | `Intuitively`, `It also does not`, `Moreover,`, `requires additional`, `we test whether`, `Based on Proposition ...` |

## 5. Source-Framing & Anti-Flip-Flop Discipline

- **Read exact lead-in before critiquing**: Before recommending a rewrite of any manuscript section, list headline, or experimental conclusion, inspect the exact lead-in sentence and surrounding paragraph on disk (e.g., verify whether an Introduction list is framed as `contributions` vs `findings` / `observations` / `takeaways`).
- **Clinical updates only**: When a user corrects framing or points to missed context, report only the verified delta, the revised judgment, and any residual risk. Do not reverse an evidence-backed technical stance without new data, and do not pad corrections with flattering agreement.

## 6. Clean-Room Sequential Document Pipeline

All persisted human-facing Markdown and LaTeX documents (`README.md`, `README.zh-CN.md`, Obsidian and dual-read theory notes, `DECISIONS.md`, research manuals, handoffs, and PR summaries) are generated and verified **autonomously by AI** via `rds doc` (never ask the researcher to run CLI commands):

1. **Sanitized topological planning (`rds doc plan [target] --toposort`)**: Strip host paths, credentials, and unglossed run slugs into a `TopologicalFactSheet` and verify `Prereq(unit_k) <= Known_{k-1}` before writing.
2. **Context-isolated authoring or naturalization (`rds doc write` / `rds doc rewrite --in-place`)**: Run a zero-insider writer (defaulting to free `stepthesis/step-5` for routine `.md` docs and `frontier` for papers/theory notes) with reversible local-path vaults and token-exact fact, formula, link, negation, and uncertainty parity locks.
3. **Zero-token sequential & AI-smell gate (`rds doc audit` / `rds verify`)**: Check sequential prefix DAGs, bilingual AI-smell patterns, and archive readability; regenerate upstream from the earliest break rather than stuffing parenthetical disclaimers.
