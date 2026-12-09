# Plain-Language Supervision, Word Discipline & 27 Machine-Draft Habits

> Upstream provenance: Adapted directly from [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit) (`AGENTS.md`, `prose.md`, `concepts.md`, and upstream `check_paper.py`), licensed under the MIT License (Copyright (c) 2026 Leheng Sheng).

Instead of instructing an LLM with subjective style adjectives ("be lively", "sound human"), `ml-paper-audit` enforces plain language through four concrete mechanisms: (1) a fixed no-jargon chat template checked against a blind reader, (2) main-session context isolation from raw tool dumps, (3) explicit obscure-to-plain & sense-clash replacement tables, and (4) 27 empirical machine-draft habit detectors.

---

## 1. Plain-Language Chat Protocol (Explain It Plainly / 大白话)

> Guiding rule: **serve the human researcher, not the template** (一切为了更好地为人服务，不拘泥于形式). Use the 5 slots, compact tables, or 3-line check-ins whenever they speed up human judgment—never contort clear wording or pad sections just to fill a form.

Used by the main session in chat (never buried in a side file) at direction lock, milestone close, review round end, or full progress alignment. **Hard rules: no coined names, no unexplained private jargon, no raw log dumps.**

1. **研究的问题**：原来大家以为什么（或者原来测不了、证不了、做不到什么）？实际哪里不对或缺了什么？为什么值得关心？
2. **我们发现/做了什么**：一句话的核心结论，再用一个具体例子说明。
3. **亮点**：最强的一两个结果，各用一个读者记得住的数字，并说明比谁好、好多少。
4. **故事线**：三步，每步一句话（发现型：现象 → 机制 → 解法/边界；方法型：问题痛点 → 核心改动 → 实证收益）。
5. **逻辑链薄弱处**：哪一步证据最弱，打算怎么补。

**Blind-reader verification:** compare the plain-language explanation against a blank-context reviewer's 2–3 sentence summary. If the independent reader retells a different main finding, the story itself is not landing—fix the core argument before polishing sentences.

**Main-session isolation (prevents log-dump prose):**
- Main session plans, briefs, decides, verifies ground truth via `rds status --ai`, and speaks to the researcher.
- Subagents do heavy reading, coding, log inspection, and experiments, and return only **a short summary plus file paths (never raw file dumps)**.
- Each new batch of work goes to a fresh subagent rather than bloating one long thread.

**Concise in-flight density, counter-intuitive-first delta & smart Markdown:**
- **Counter-intuitive & delta-only (`重点讲反我们认知的 + 只讲增量`):** put findings that contradict our prior belief, hypothesis, or default intuition first (highlight with `>` blockquote or `**bold**`); mention already-built pipelines or shared protocols in at most one phrase (or omit them) instead of lecturing like a textbook.
- **Visual card boundaries & clean Markdown (no "麻子脸" pill-spam):**
  - When autonomous updates stack vertically in chat UIs, start each standalone update with `---` followed by **one** concise header (`### HH:MM · 事项 · 暂无需拍板/需拍板`) so consecutive updates stay visually separated.
  - Put the counter-intuitive finding in a top `>` blockquote, use clean `<= 5`-row tables with plain human labels (never internal script variable names like `v4_ortho` or 3 slash-packed metrics in one cell), and follow with 2–3 short bullets (never two glued 5-line paragraphs).
  - Reserve inline backticks strictly for commands/file paths—never wrap plain metrics, arrows (`↑/↓`), or variables (`k=2`, `n=256`, `x0`, `KV`) in backticks, which render as noisy gray pills across dark UIs.
  - **Fixed 3-color semantic highlighting (in UIs supporting inline HTML `<span>`, e.g. Antigravity):** highlight only the few numbers that decide the verdict (never paint the whole table); keep neutral numbers plain:
    - Green (`<span style="color:#4ade80;font-weight:700">`): passed bar / clear win / breakthrough
    - Amber (`<span style="color:#fbbf24;font-weight:700">`): borderline / warning / noise / pending
    - Red (`<span style="color:#f87171">`): failed / collapsed / falsified / shortcut caught
- When no human decision is needed (`暂无需拍板`), compress the update to **3–5 lines (`<= 180` chars)**: 1-line conclusion + core numbers + what is running and when it reports back.
- Use standard ML vocabulary (`RoPE`, `KV`, `NLL`, `σ_max`, `x0`, `tok`, `FP32`) directly instead of verbose 10-char Chinese translations; ban only private codenames and unexplained jargon.

**Decision-option contract (no phantom "建议选 A"):**
- Whenever asking the researcher to decide, list every concrete option (`A:` / `B:`, 1 line each: exact technical lever, compute/time cost, and pass/falsify number or tradeoff) and mark which one you recommend.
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

## 4. Machine-Draft Habits to Avoid

Derived in `ml-paper-audit` by diffing a 24,000-word machine-written draft against human ML papers, and checked mechanically by `scripts/plain_check.py --mode prose`:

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
| + | foreign connectives (`Ideally,`, `Nor ...`, `likewise`, `is not free`, `empirical question`, `As a direct corollary`) | `Intuitively`, `It also does not`, `Moreover,`, `requires additional`, `we test whether`, `Based on Proposition ...` |
