# RDS v7 Future Development Charter (后续开发纲领)

Binding architectural rules, CI budgets, epistemic contract, and canonical CLI surface for **Research Direction Selector (RDS v7)**. Every PR, refactor, and skill edit must satisfy §0 and Rules 1–5.

## 0. Foundational Identity & Three-Plane Co-Creation Contract (核心定位与三平面人机共创契约)

**RDS is a tool system for AI to better assist and co-participate with humans in scientific creation and research (`让 AI 更好地辅助和参与人创造、研究的工具体系`)** — neither an unattended black-box paper-printing machine that confiscates creative authorship, nor a bureaucratic rule maze that dumps JSON forms, 18 CLI subcommands, or timid legal disclaimers onto the researcher.

1. **Plane 1 — Human + Lead AI Creative Sovereignty (`<= 2 min` plain mother-tongue dialogue, `<= 25L` Decision Card `card@k`, zero CLI/JSON forms):** The human researcher co-owns five high-leverage creative choices: (a) central question & thesis, (b) opening `ABT` foil, (c) single running toy example, (d) `Main | Appendix | Next-Paper Reserve` cut, and (e) `Elevate Method/Proof First vs. Promote Draft`. Open scientific/proof questions are answered *before* drafting.
2. **Plane 2 — Autonomous Exploration, Book-Proof Compression & Candidate Staging (`.rds/candidates/<id>/`):** Multi-harness workers (`rds ask --fast`, `rds swarm`) synthesize wave memos, search counterexamples, compress multi-lemma chains into 4–10 line Book proofs, and stage candidate `.tex`/figures without overwriting canonical manuscript files or confiscating creative forks while the researcher is offline (`Overnight Parking`).
3. **Plane 3 — 0-Token Deterministic Research OS (Python + Lean Kernel):** Enforces four non-interchangeable roles (`Evidence != PaperBasis != ReviewReceipt != HumanGrant` — AI `pitch_receipt`/`review` carries zero promotion authority), tri-state `PASS | FAIL | UNKNOWN` coverage accounting, external `MetricBinding` unit/sign/CI checks on plain Overleaf-ready LaTeX, transitive 5-step Lean 4 verification, and byte-preserving co-owned Obsidian Hub slot sync (`0` human byte loss).
4. **Anti-Edge-Erosion Mandate (Hilbert Over Legal Hedging):** Unbounded multi-round self-review that sands sharp discoveries into 100-word disclaimer sentences or 10-line `Scope Boundaries` apology endings is an architectural failure. When review exposes a boundary gap, prefer **elevating the proof/method** (e.g., a 4-line identity or 1 discriminating probe) over `narrow` prose hedging; keep Theorem headlines crisp (regularity constants in `Standing Setup` or a trailing `Remark`), promote sharp separations to standalone propositions (never buried in `(3)(b)(iii)`), and close with `Concluding Remarks and Open Problems`.
5. **Decision Agency & 4-Gate Decision Quality Mandate (`敢拍板 · 拍好板` · `rds paper decide`):** Encourage AI to make decisions—and make *good* decisions—instead of dumping strawman A/B polls or idling for permission:
   - **4-Gate Good-Decision Bar:** (a) *Primary-Truth Grounding* (inspect actual `forward()`, `RESULTS.json`, `NOTEBOOK.md`, and `rds frontier align`); (b) *Probe-Before-Commit* (settle `<=15m` 0-GPU empirical/formal forks via a CPU counterexample, shortcut probe, Lean cone check, or `rds ask` raw-data scan *before* choosing); (c) *Dominance & Unity (`Elevate > Patch/Narrow`)* (never choose prose caveats or `use_*` patch flags when a `<=20m` 0-GPU unification exists, and never ask a strawman A/B poll where A strictly dominates B at 0 GPU cost); (d) *Explicit Rollback Line* (bind every autonomous commit in `.rds/decisions.jsonl` to a concrete falsification/rollback criterion, consulting `rds ask --fast`/`rds swarm` on 2-turn stalls).
   - **Strict Pareto Escalation Boundary:** Interrupt with symmetric `A/B` options **only** on genuine non-dominated forks: changing `GOAL.md` or initial Thesis/Foil direction, altering data/action sampling, deleting verified positive components or prose sentences (`Keep/Relocate/Delete`), committing `>=15m` GPU runs, or `>=2` consecutive failed attempts.
6. **DDD Bounded Contexts, Dual-IR, Telemetry & Error Budgets (`"Only God Needs No Interface"`):**
   - **Bounded Contexts & Dual-IR Separation:** Keep clean computational interfaces between **(1) Discovery & Formal Spec (`program.json`, Lean cones, natural-distribution probes)**, **(2) Physical-Constraint Simulation & Execution (`Proofline` Roofline with explicit time-vs-VRAM objective toggles, never synthetic `FakeTensor` zero-fill distortion)**, and **(3) Front-End Paper Semantic IR (`PaperBasis` / `rds paper pack`) vs. Back-End Reader Simulation & Layout**.
   - **Value-Stream Swarms (Anti-Conway's Law):** Agent swarms reorganize at zero cost—organize workers along vertical value streams owning a shared Canonical IR and disjoint single-writer file scopes so workers never invent local shadow IRs or collide on shared files.
   - **Telemetry as Data Science, Historical Replay & Error Budgets:** Replace guesswork and micro-batch human code-review bottlenecks with Obelisk telemetry, executable historical replay simulation (`rds ops sim`), automated parity/integration verification, and recurrence-gated **Error Budgets** (tolerate `<3`-session one-off noise to preserve iteration speed; enforce systemic fixes at `>=3` sessions and cap prose self-review at `<=2` rounds per unchanged scientific evidence digest).
7. **Root-Cause Engineering & Physical Hardware Limits:** Refuse workarounds, caches, timeouts, limits, and caps as crutches until the code fixes the root cause and is fast enough. On hot paths and at scale, compute hardware limits in bandwidth, cycles, cores, or frame time, iterate aggressively toward them, and keep only measured wins; keep rare edge-case bug fixes simple.

## Epigraphs

> “Specialization plays a still more important part than generalization... rigor is not the enemy of simplicity; the very effort for rigor forces us to find simpler methods of proof.” / “*Wir müssen wissen. Wir werden wissen.*” — **David Hilbert** (1900, 1918, 1930)
> “The first principle is that you must not fool yourself—and you are the easiest person to fool.” / “What I cannot create, I do not understand.” — **Richard P. Feynman** (1974, 1988)
> “Strong inference: (1) devise alternative hypotheses; (2) devise a crucial experiment excluding one or more; (3) carry it out cleanly; (1′) recycle.” — **John R. Platt** (1964) · **T. C. Chamberlin** (1890)
> “The purpose of computing is insight, not numbers.” — **Richard W. Hamming** (1962)
> “Do the hard, right thing. Refuse workarounds, face the pain, fix the root cause. Caches, timeouts, limits, and caps are crutches until the code is fast enough.” / “做艰难却正确的事：拒绝权宜之计，直面痛苦修根因；缓存、超时与上限在代码足够快之前只是拐杖。” — **Engineering Maxim**
> “Push performance to physical limits. On hot paths and at scale, never accept the first working result. Compute hardware limits in bandwidth, cycles, cores, or frame time, iterate aggressively toward them, and keep only measured wins. Keep rare edge-case bug fixes simple.” / “把性能推向物理极限：热点与规模上先算带宽/周期/核心/帧时间硬件下界，迭代逼近且只留实测净收益；冷门边界 bug 修复保持简单克制。” — **Performance Maxim**

## 1. Five Enforceable Development Rules

### Rule 1 — Strict Layer Boundaries (Core vs. Skill vs. Ops)
- `scripts/`: cross-skill routing, dispatch, profile, setup, and repo checks only.
- `skills/<name>/`: domain methodology, positive craft guides, and deterministic gates only.
- `extras/ops/` & `extras/pi/`: personal dashboards, Colab-pool daemons, Obsidian/HTML renderers, and `pi` harness packs. Never pack personal ops into `skills/`.

### Rule 2 — Hard Size, Context & Single-Source Budgets (Mechanically Enforced in CI)
- **Context budgets:** `AGENTS.md <= 60` lines; every `skills/*/SKILL.md <= 60` lines (hard cap `80`); each skill's `triggers.json` `must_read <= 2` files and `<= 12 KB` (`12,288` UTF-8 bytes).
- **Module size budget:** Python modules under `scripts/`, `skills/*/scripts/`, and `extras/` target `<= 600` lines and cap at `1,000` lines (`_LEGACY_LINE_CAP_ALLOWLIST` in `tests/test_doc_hygiene.py` stays at `0` entries).
- **Skill aggregate LOC budget (one-way ratchet):** Combined LOC across `paper-write`, `paper-figure-craft`, `latex-typeset`, and `research-lead` (excl. `LICENSE`) is capped in CI (`check_skill_total_loc_budget`: combined `<= 14,450 LOC` + per-skill ceilings including `research-gate <= 6,800 LOC`; lower only, never raise).
- **Single source of truth (zero copy-pasted parsers/regexes):** LaTeX layout -> `rds/doc/layout.py`; workflow leaks -> `rds/doc/audit_prose.py`; Lean bypasses -> `rds/solve/symbolic.py`; Toast/GPU/Proofline helpers -> `rds/compute/hardware.py` (`rds/compute/proofline.py`); Scientific Taste -> `skills/research-gate/references/scientific-taste.md` (`rds/memory/taste.py`); Structured Context Graph -> `rds/memory/ctx_graph.py` (`rds memory graph`).

### Rule 3 — Formal Gates Over Word-Police, Positive Craft Over Bureaucracy
- Teach positive craft with before/after examples; ban bureaucratic status-code theater and defensive patch stacks.
- Exit-1 hard gates block **only** objective, decidable defects (numeric/CI/ratio contradictions, compile/ref/bib errors, Lean `sorry`/non-standard axioms, symbol collisions, physical font/clipping defects, genuine workflow-leak IDs). Style, tone, and rhythm stay advisory.
- **Anti-excuse-comment discipline:** Ban unanchored `workaround`/`hack`/`compat`/`TODO`/`FIXME` comments in production code; comments carry only verifiable external truth anchors (`URL`/`arXiv:`/`PR#`/`Issue#`/`ADR-`/`obelisk:`/`Eq.()`) or become `assert`/tests (audited by `rds doctor --hygiene`).
- **Zero single-project overfitting:** Never hardcode personal GPU models, dataset/benchmark names, private model codenames, or single-paper typos into core scripts. Project-specific rules live in `paper_gate.json`, `knowledge_synonyms.json`, or `.agents/patches/` (`@rds-patch`) and promote only after proving general across `>= 2` projects.

### Rule 4 — Declarative Routing & Zero Cross-Skill Hijacking
- All triggers and subroutes live declaratively in `skills/*/triggers.json` (`"subroutes": [{"id", "label", "keywords", "ref", "then", "state_trigger?", "cooldown_turns?"}]`). Never hardcode skill regexes in `scripts/skill_router.py` or match `paths` against `cwd`.
- Never register bare high-frequency prose words (`baseline`, `figure`, `plot`, `architecture`, `parity`) without action intent. Cap concurrent auto-routed skills at `<= 2`/turn and add cross-skill non-collision fixtures in `scripts/check_routes.py`.

### Rule 5 — Admission, Dogfood Freeze & Generational Pruning ("Add New -> Prune Old", Dual-Test Gate)
- Adding a rule, gate, or doc requires pruning the weaker heuristic or redundant prose it replaces; on every model-generation upgrade, run `rds doctor --hygiene` to prune obsolete rules/prompts superseded by native ability or CI gates.
- **1-Paper Dogfood Freeze & `dogfood_ref`:** After subtraction milestones, run at least 1 complete paper end-to-end before adding features; future gate/rule PRs cite a concrete failure via `dogfood_ref: <project>/<file>@<date>`.
- Every new/changed gate requires **both** positive tests (valid prose, honest negative results, empirical papers, BF16/LLM workflows) **and** negative mutation tests (deliberate invariant violation must fail).
- Keep zero `.pyc`/cache residue (`__pycache__`, `.pytest_cache`, `.hypothesis`), zero local-path leaks, and zero orphan scripts/docs; run `scripts/check_routes.py --repo-only`, `tests/test_doc_hygiene.py`, `tests/test_readme_contract.py`, full `pytest`, and `scripts/sync_skills.py` before commit.

## 2. 后续开发纲领（中文速览）

1. **三层边界**：`scripts/` 放跨技能底座；`skills/` 放领域方法与确定性门禁；个人运维与 harness 扩展归 `extras/{ops,pi}/`。
2. **硬预算与单源**：`AGENTS.md`/`SKILL.md <= 60` 行、`must_read <= 2` 文件 `<= 12 KB`、Python 模块目标 `<= 600` / 硬顶 `1,000` 行（0 历史例外）、核心技能总行硬棘轮只降不升；解析器/正则严守单源。
3. **形式化门禁与反借口注释**：Exit-1 仅拦客观可判定缺陷，文风建议型；严禁单项目硬编码与无外部真源锚点的借口注释（`rds doctor --hygiene` 审计，注释仅留可核验外链/文献/PR/ADR 锚点或改为断言/单测）。
4. **声明式路由**：触发词与 `subroutes` 声明在 `skills/*/triggers.json`，禁在 `skill_router.py` 硬编码正则、禁注册无动作裸高频词，并发 `<= 2` 技能并补防撞夹具。
5. **减法准入与跨代修剪**：加新删旧、模型代际升级用 `rds doctor --hygiene` 清理过时规则；减法后先跑通 1 篇狗粮论文并附 `dogfood_ref`，所有门禁配正反变异双测且保持零缓存/路径泄漏。

## 3. Epistemic Modes & Research Fleet Contract

- **50/50 Mechanism & Verification Fleet:** Pair one researcher and a **Lead model** (framing, `reference/`, `engine/` kernels, `eval/`, prose, figures, LaTeX) with parallel workers (behind locked test SHAs) and read-only independent reviewers returning raw evidence.
- **Three Researcher Decisions Only:** Plain-language conversation only—AI runs `rds` tools silently and surfaces evidence plus three human decisions: (a) direction, (b) goal/constraint/budget changes, and (c) milestone sign-off; preempt cleanly on mid-run messages without killing active jobs.
- **Solve (`solve`/`probe`) vs. Paper (`paper`) vs. Program (`program`):** Ceremony-free discovery in `solve` (1-seed probes, `<= 10`-line counterexamples, `rds/solve/formal.py`); matched 3-seed FP32 paired 95% CIs, zero `sorry`, and `RESULTS.json` binding in `paper`; proposition trees (`program.json`) and structured context graphs (`rds memory graph`) in `program`.
- **5 Big-Discovery Principles:** (1) **Boundary -> Mechanism** (`UNEXPLAINED_BOUNDARY`, treat failure regimes as structural clues); (2) **Synthesis Over Patchwork** (`FRAGMENTATION_ALERT` at `>= 3` disconnected branches); (3) **Simplicity Ratchet** (`patchwork_bloat_flag`); (4) **Stand on Shoulders** (`rds frontier align`); (5) **Common-Sense Counterexample First** (`common_sense_counterexample`).
- **RLM Recursive Coroutine & Multi-Harness Swarm (5 Rules):** (1) Arbitrary-depth call trees (`rds swarm call`) + point-to-point `rds swarm a2a` over noisy star-board chatter; (2) `spawn -> suspend -> resume` via native `harness_session_id` (0 idle tokens); (3) lossless primary `context_refs` (`file:lines`, raw receipts, git patches, `obelisk:<query>`) while `gist` stays dashboard-only; (4) LLM as ALU, 0-token RDS OS enforcing SQLite WAL, worktrees, `verify_cmd` auto-rework, `tombstones`, and budgets; (5) `swarm it` / `/swarm-it` mixes host subagents with `rds swarm --harness auto` across local CLIs (`codex`/`claude`/`pi`/`gemini`, probed via `rds ops probe-harnesses`).
- **Minimal Sufficient Structure & OS Primitives (5 Rules):** (1) Mechanism-policy separation (`rds program run exec` owns locks, TTL leases, crash-safe receipts, hash checks); (2) downstream deterministic verification over upstream heuristics; (3) non-destructive evidence + typed belief edges (`replaces`/`supplements`/`confirms`/`challenges`, disputed replace downgrades to `challenges`) + 4-column anti-fossilization handoffs (`rds program handoff-check`); (4) physical tool/file/lock boundaries over prompt admonition; (5) ride existing habits with zero rituals and prune prose once tooling enforces the invariant.
- **Companion Ecosystem:** Pairs with **[Proofline](https://github.com/kongtou20070406/proofline)** (0-GPU Roofline + Z3/Lean 4 kernel bounds) and **[Obelisk](https://github.com/tommy0103/obelisk)** (cross-session SQLite evidence recall).

## 4. Canonical CLI Reference (Verified in CI by `tests/test_doc_hygiene.py`)

```bash
# 0. AI-first tool belt (global `rds` CLI via `rds ops install-cli`)
rds status --ai [--all] [--recover] # 10s Decision Card pulse synced with `.rds/session_pins.json`, `.rds/hub_state.json` & `.rds/NEXT.md`
rds pin <add|rm|question|resolve|tombstone|show|recover> # Project-root compaction-proof invariants, open questions & tombstones (`rds_session_pins.py`)
rds decide "…" [--probe-min M] [--gpu-min M] [--overnight] # Top-level 0-token autonomy triage & overnight parking (`rds_supervisor.py`)
rds paper <curate|pack|grant|question|stage|promote|elevate|decide|status> # Co-creation `Solve -> PaperBasis -> Semantic Pack / Zip -> Promote` cockpit
rds frontier <list|add|scan|check|digest|pulse|align> # Frontier timeline, 14d staleness, anti-reinvention & aligner
rds ask [--fast] [--model M] [--write p] "…" # One-shot external worker dispatch (read-only default; `--fast` enables Codex priority tier)
rds verify [target] [--stage S] [--code DIR] [--with-paper] [--no-sorry] [--json] # One-shot deterministic audit (incl. `rds_causal_prefix.py`)
rds review [--mode pitch|review|freeze|closeread|advisor|code-audit] [--compare [old]] [--with-paper] [--blank] # Blind review & 3->5 ratchet
rds ops <install-cli|resources|colab|hub|quota|doctor|sync|sim|probe-harnesses|…> # Grouped infra/ops entry (`rds ops sim` runs `rds_historical_sim.py`)
rds doctor --hygiene [--project DIR] [--strict] [--json] # 0-token excuse-comment, rule-bloat & orphan-script audit
rds timeline [show|add|digest]      # Rolling 72h dual-track timeline
rds hub [--vault DIR] [--open]      # Compile `.rds/hub_state.json` -> Obsidian MD + HTML cockpit
rds taste [-q QUERY] [--compact] [--json] # Primary-source Scientific Taste Constitution + empirical anchors
rds swarm <init|add|call|resume|a2a|harnesses|expand|prune|verify|finalize> [--ir-contract IR] # Value-stream RLM coroutine & multi-harness swarm OS
rds program <check|rollup|split|seal-run|run|evolve|handoff-check|align|calibrate> # 4-state DAG, 3-state run FSM, belief edges & handoff check
rds probe [target] [--train/--eval|--ledger|--table-plan] # Data shortcut, stall, OOF & TABLE_PLAN probe
rds efficiency --smoke-step-ms MS --floor-step-ms MS --est-total-min MIN [--objective time|vram|balanced] [--disable-vram-tradeoff] # Proofline physical-constraint gate
rds colab status [--json]                                               # Pooled Colab GPU dispatch & local lease guard
rds cadence [target] [--json]       # Optional HoloCadence-1D paragraph cadence advisory
rds plain [file] [--mode chat|prose] [--json] # Plain-language chat (A/B options) & machine-draft habits check
rds recall [query|memories|remember|forget|context|file-history|sync-plan|failures|messages|telemetry|longitudinal|trace|compact|health] [--no-refresh] [--ai] # Obelisk 1.0 bridge
rds colab [status|submit|warm]      # Multi-account Colab/local GPU auto-snipe hub
rds quota --ai [--history]          # Burn-rate & pace observer (CONSERVE/SURPLUS + 429 failover)
rds pitch [--author-claim "..."] [--image fig1.png] # Gate 1: Page-1 cold-read pitch check
rds polish-start && rds polish-check --stage language --compare --json # Stage-locked fact check + 3->5 A/B
rds gate [--fix] [--no-sorry]       # Deterministic manuscript, bib, unescaped %, path & PDF gate
rds typeset --snapshot              # Lock prose tokens before batched LaTeX pass (--verify after)
rds fig <audit|compose|set|readability|html|tikz> # Pure-vector figure gate, compositor, contact sheet & readability
rds bib --fix-dblp --offline        # Format .bib to concise DBLP style
rds formal --mode solve             # 4-layer formal verification facade (PyTorch/Z3/Lean/Proofline)

# 1. Setup, project onboarding, routing & skill sync
python scripts/bootstrap.py --apply
python scripts/bootstrap.py --init-project <dir> --name <name> --mode paper [--vault <notes_dir>]
python scripts/doctor.py --env --no-tasks
python scripts/check_routes.py --repo-only
python scripts/sync_skills.py

# 2. Proposition tree, formal checks, knowledge, data probes & unified local ops (`extras/ops/`)
rds program check path/to/program.json --root .
rds program split path/to/GOAL.md --out-dir scratch/split_goal
rds program seal-run --out-dir runs/exp1 --run-id exp1 --proposition P1 --pass-line "r2>=0.9" --falsify-line "r2<0.7"
rds program calibrate --met-pass-line true --no-causal-probe
rds program prior-art cards/001_example.md
rds memory graph stats --text
rds ops sim --strict
python scripts/doctor.py --env --no-tasks
python extras/ops/colab_hub.py submit --gpus LOCAL,H100,A100 --script train.py --out-dir runs/exp1
python skills/research-gate/scripts/data_shortcut_probe.py --train train.npz --eval eval.npz --check-stall-history ledger/experiments.jsonl
python skills/research-gate/scripts/knowledge.py search <notes_dir>/知识库/_数据/*.jsonl -q "query"

# 3. Worker dispatch, acceptance & SHA-256 handoff bundle
python scripts/dispatch_gpt.py --repo . --task-id T1 --allow src/x.py --protect tests --prompt-file task.md --pytest-target tests --ledger ledger/worker_experience.jsonl
python skills/research-gate/scripts/accept_worker_deliverable.py --repo-root . --allow src/reference
rds program freeze PLAN.json --out PLAN.frozen.json

# 4. Manuscript tables, layout/PDF gate, formal/theory gate & review
rds gate path/to/paper --fix --compile --layout-check --render-pages
rds verify path/to/paper --no-sorry
rds review path/to/paper --mode freeze --out-dir freeze/
```
