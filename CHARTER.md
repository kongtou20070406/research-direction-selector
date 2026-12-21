# RDS v7 Future Development Charter (后续开发纲领)

This charter defines the binding architectural rules, CI-enforced budgets, epistemic contract, and canonical CLI surface for **Research Direction Selector (RDS v7)**. Every PR, refactor, and skill edit must satisfy Rules 1–5.

## Epigraphs

> “Specialization plays a still more important part than generalization... rigor is not the enemy of simplicity; the very effort for rigor forces us to find simpler methods of proof.” / “*Wir müssen wissen. Wir werden wissen.*” — **David Hilbert** (1900, 1918, 1930)
>
> “The first principle is that you must not fool yourself—and you are the easiest person to fool.” / “What I cannot create, I do not understand.” — **Richard P. Feynman** (1974, 1988)
>
> “Strong inference: (1) devise alternative hypotheses; (2) devise a crucial experiment excluding one or more; (3) carry it out cleanly; (1′) recycle.” — **John R. Platt** (1964) · **T. C. Chamberlin** (1890)
>
> “The purpose of computing is insight, not numbers.” — **Richard W. Hamming** (1962)

---

## 1. Five Enforceable Development Rules

### Rule 1 — Strict Layer Boundaries (Core vs. Skill vs. Ops)
- `scripts/`: cross-skill routing, dispatch, profile, setup, and repo verification checks only.
- `skills/<name>/`: domain methodology, positive craft guides, and deterministic domain gates only.
- `extras/ops/` & `extras/collab/`: personal dashboards, Colab-pool daemons, Obsidian/HTML renderers, and multi-researcher sharing utilities. Never pack personal ops into `skills/`.

### Rule 2 — Hard Size, Context & Single-Source Budgets (Mechanically Enforced in CI)
- **Context budgets:** `AGENTS.md <= 60` lines; every `skills/*/SKILL.md <= 60` lines (hard cap `80`); each skill's `triggers.json` `must_read <= 2` files and total UTF-8 size `<= 12 KB` (`12,288` bytes).
- **Module size budget:** New or refactored Python modules under `scripts/`, `skills/*/scripts/`, and `extras/` target `<= 600` lines and must not exceed `1,000` lines without splitting into cohesive submodules. `_LEGACY_LINE_CAP_ALLOWLIST` in `tests/test_doc_hygiene.py` is `0` entries — never re-add legacy exceptions.
- **Skill aggregate LOC budget (one-way ratchet):** Combined LOC across the 4 governed writing/figure/typeset/lead skills (`paper-write`, `paper-figure-craft`, `latex-typeset`, `research-lead`, excluding `LICENSE`) is capped in CI (`check_skill_total_loc_budget` in `tests/test_doc_hygiene.py`: combined `<= 12,500 LOC` plus per-skill ceilings) to close the `<= 1,000`-line sibling-proliferation loophole. Ceilings may only be lowered, never raised.
- **Single source of truth (zero copy-pasted parsers or regexes):**
  - LaTeX layout & prose preservation -> `skills/latex-typeset/scripts/layout_audit.py`
  - Process/workflow leak scanning -> `skills/paper-write/scripts/process_leak.py`
  - Lean comment/string/bypass scanning -> `skills/research-gate/scripts/symbolic_checks.py`
  - Windows Toast / local GPU / Proofline loader -> `extras/ops/ops_common.py`
  - Primary-source Scientific Taste Constitution -> `skills/research-gate/references/scientific-taste.md` (`scripts/rds_taste.py`)
  - All-in-one local Research Hub webpage -> `extras/ops/research_hub.py` (`rds hub`)

### Rule 3 — Formal Gates Over Word-Police, Positive Craft Over Bureaucracy
- Skill docs teach positive craft with concrete before/after examples; ban invented bureaucratic status-code theater and defensive patch stacks.
- Exit-1 hard gates block **only** objective, decidable defects: numeric/CI/ratio contradictions, compile/ref/bib errors, Lean `sorry`/non-standard axioms, symbol collisions, physical font/clipping defects, and genuine workflow-leak IDs. Style, tone, and rhythm remain advisory.
- **Zero single-project overfitting:** Never hardcode personal GPU models, dataset/benchmark names, private model codenames, or single-paper typos into core scripts. Project-specific rules live in per-project config (`paper_gate.json`, `knowledge_synonyms.json`, or `.agents/patches/` with `@rds-patch` headers) and promote to core only after proving general across `>= 2` projects.

### Rule 4 — Declarative Routing & Zero Cross-Skill Hijacking
- All triggers and subroutes live declaratively in `skills/*/triggers.json` using `"subroutes": [{"id", "label", "keywords", "ref", "then", "state_trigger?", "cooldown_turns?"}]`. Never hardcode skill-specific regexes in `scripts/skill_router.py` or match `paths` against `cwd`.
- Never register bare high-frequency prose words (`baseline`, `figure`, `plot`, `architecture`, `parity`) without explicit action intent. Cap concurrent auto-routed skills at `<= 2` per turn. Every trigger edit requires cross-skill non-collision fixtures in `scripts/check_routes.py`.

### Rule 5 — Admission, Dogfood Freeze & Pruning Protocol ("Add New -> Prune Old", Dual-Test Gate)
- Adding a rule, gate, or doc requires pruning the weaker heuristic or redundant prose it replaces.
- **1-Paper Dogfood Freeze & `dogfood_ref` discipline:** After subtraction milestones, freeze new workflow features until at least 1 complete paper runs end-to-end; every future gate/rule PR must cite a concrete real-paper failure via a 3-line PR note (`dogfood_ref: <project>/<file>@<date>`).
- Every new or changed gate requires **both** positive tests (covering valid academic prose, honest negative results, empirical/no-theory papers, and BF16/LLM workflows) **and** negative mutation tests (a deliberate invariant violation must fail).
- Maintain zero `.pyc`/cache residue (`__pycache__`, `.pytest_cache`, `.hypothesis`), zero personal path leaks, and zero orphan scripts/docs. Before every commit, run `scripts/check_routes.py --repo-only`, `tests/test_doc_hygiene.py`, `tests/test_readme_contract.py`, full `pytest`, and `scripts/sync_skills.py`.

---

## 2. 后续开发纲领（中文速览）

1. **严守三层边界**：`scripts/` 仅放跨技能路由/派单/配置/仓库校验；`skills/<name>/` 仅放领域方法、正向范例与确定性门禁；个人运维/看板/Colab 热池/Obsidian 渲染与多人协作统一归入 `extras/ops/` 与 `extras/collab/`。
2. **硬体积、总行上限与单源预算（CI 机械拦截）**：`AGENTS.md <= 60` 行、`SKILL.md <= 60` 行（硬顶 80）、`must_read <= 2` 文件且总量 `<= 12 KB`；新建/重构 Python 模块目标 `<= 600` 行且硬顶 `1,000` 行（历史例外只减不增）；4 个核心写作/作图/排版/主管技能总行数（不含 `LICENSE`）受 `check_skill_total_loc_budget` 单向棘轮锁死 `<= 12,500` 行（只降不升），堵死同目录拆多文件膨胀漏洞；LaTeX 排版、过程词泄漏、Lean 绕过扫描与运维公共工具各守唯一真源，禁复制粘贴解析器。
3. **形式化门禁优先于词表巡逻**：技能文档用正反示例教好做法，禁用自造流程代号与补丁叠床；Exit-1 仅拦截客观可判定硬缺陷（数值/CI 矛盾、编译/引用错、Lean `sorry`/非标公理、符号冲突、物理字号/裁切缺陷、真实过程泄漏），文风一律建议型；严禁把单项目 GPU/数据集/私有代号硬编码进核心脚本，须经 `>= 2` 项目复现方由 `@rds-patch` 升格。
4. **声明式路由与零误抢**：所有触发词与子路由声明在 `skills/*/triggers.json`（含 `subroutes` 架构），严禁在 `scripts/skill_router.py` 硬编码技能正则或拿 `cwd` 匹配 `paths`；禁注册无动作意图的裸高频词，单轮并发注入 `<= 2` 技能，改动须补齐跨技能防撞夹具。
5. **准入、狗粮期冻结与修剪闭环（加新删旧 + 正反双测）**：完成减法后须先跑通至少 1 篇完整论文狗粮再增新特性，后续任何新增门禁须在 PR 说明附 3 行真实案例引用（`dogfood_ref: <project>/<file>@<date>`）；每条新增/修改门禁必配正例（含规范学术写法、诚实阴性结果、纯实证无定理稿与 BF16/LLM 流程）及反例变异测试；提交前保证零缓存残留、零本地路径泄漏、零孤儿文档并跑通全部 CI 校验与技能同步。

---

## 3. Epistemic Modes & Research Fleet Contract

- **50/50 Mechanism & Verification Fleet:** Pair one researcher and a **Lead model** (framing, `reference/`, per-device `engine/` kernels, `eval/`, prose, figures, LaTeX) with parallel engineering workers (behind locked test SHAs) and read-only independent reviewers returning raw evidence.
- **Three Researcher Decisions Only (Conversation-Only Interface):** The researcher talks in plain language and never needs to type CLI commands — every `rds` tool serves the AI silently so the AI surfaces only evidence and three human decisions: (a) research direction, (b) goal/constraint/budget boundary changes, and (c) milestone sign-off; preempt cleanly on mid-run messages without killing active jobs.
- **Solve (`solve`/`probe`) vs. Paper (`paper`) vs. Program (`program`):** Keep internal discovery ceremony-free (1-seed causal probes, `<= 10`-line counterexamples, `formal_check.py --mode solve`); require matched 3-seed FP32 paired 95% CIs (or explicitly declared precision/seed plans), zero `sorry`, and algebraic `RESULTS.json` binding in `paper`; track proposition trees (`program.json`) and registries (`knowledge.py`) in `program`.
- **Advance the Frontier, Never Produce Slop (5 Big-Discovery Principles):** (1) **Boundary -> Mechanism** — treat failure regimes as clues to the deeper structural mechanism and complementary-regime method, never passive Limitation text (`UNEXPLAINED_BOUNDARY`); (2) **Synthesis Over Patchwork** — pause when `>= 3` disconnected confirmed branches accumulate and refactor toward one sharper unifying discovery (`FRAGMENTATION_ALERT`); (3) **Simplicity Ratchet** — prove a minimal 1–2 step primitive falls short before stacking modules (`patchwork_bloat_flag`); (4) **Stand on Shoulders & Beat Prior Weaknesses** — dissect recent papers' structural limitations and build visibly past them rather than working in isolation or self-shrinking (`rds frontier align`); (5) **Common-Sense Counterexample First** — try to break every central claim or invariance with a 2-point numerical counterexample before drafting (`common_sense_counterexample`).
- **RLM Recursive Coroutine & Multi-Harness Swarm Principles (5 Orchestration Rules):**
  1. **Recursive Tree + Point-to-Point A2A (No Star Blackboard Chatter):** Expand work as an arbitrary-depth call tree (`rds swarm call`) with explicit peer `rds swarm a2a` deliveries; never broadcast summaries across a single noisy shared board.
  2. **Coroutine Lifecycle (`spawn -> suspend -> resume`):** Persist native `harness_session_id` + raw turn receipts and park idle workers in `suspended` (0 idle tokens); wake in-place via `rds swarm resume` for rework or next-stage iteration.
  3. **Lossless Context References + Code-as-Query:** `gist` is strictly a human dashboard preview—pass raw pointers (`context_refs`: file+line ranges, JSON receipts, git patches, `obelisk:<query>` / `rds recall`) so downstream nodes read primary truth directly.
  4. **LLM as ALU, RDS Control Plane as OS:** Models focus on reasoning and edits; SQLite WAL state, Git worktree isolation/rollback, deterministic `verify_cmd` (with bounded auto-rework), negative-memory `tombstones`, and `max_depth`/`token_budget` limits execute deterministically at 0 tokens.
  5. **`swarm it` Multi-Harness Auto-Routing:** Decouple scheduling from any single CLI; on `swarm it` / `/swarm-it`, run host-native subagents concurrently with `rds swarm --harness auto` across locally installed CLIs (`codex` for coding/tests, `claude` for architecture/review/refactor, `pi`/`gemini` for parallel probes/maps, quota-aware fallback via `rds ops probe-harnesses`).
- **Minimal Sufficient Structure & OS-Primitive Principles (5 Runtime Rules):**
  1. **Mechanism-Policy Separation:** Intelligence does not belong in hardcoded pipelines; the runtime owns locks, TTL leases, crash-safe receipts, and integrity checks (`rds program run exec`), while models own reasoning and scientific policy.
  2. **Downstream Deterministic Verification Over Upstream Heuristics:** Verify objective evidence pointers, sealed SHA-256 hashes, and legal state transitions downstream rather than building brittle upstream heuristic detectors.
  3. **Non-Destructive Evidence & Anti-Fossilization:** Preserve raw evidence alongside typed belief-evolution edges (`replaces`/`supplements`/`confirms`/`challenges`, with disputed replacement auto-downgrading to `challenges`) and enforce 4-column anti-fossilization handoffs (`rds program handoff-check`).
  4. **Physical Permission & Tool Boundaries Over Prompt Admonition:** Enforce invariants through tool, filesystem, lock, and hash boundaries rather than repeating prompt reminders.
  5. **Ride Existing Habits — Zero New Rituals:** Attach OS primitives to existing execution entries and prune prompt prose once tooling deterministically enforces the invariant.
- **Companion Ecosystem:** Pairs with **[Proofline](https://github.com/kongtou20070406/proofline)** (0-GPU Roofline + Z3/Lean 4 kernel bounds) and **[Obelisk](https://github.com/tommy0103/obelisk)** (cross-session SQLite evidence recall).

---

## 4. Canonical CLI Reference (Verified in CI by `tests/test_doc_hygiene.py`)

```bash
# 0. AI-first tool belt (global `rds` CLI via `rds ops install-cli` — Core 6 Obelisk-style verbs first; all specialist verbs directly callable)
rds status --ai [--all]             # 10-second Decision Card pulse synced with `.rds/hub_state.json` (same source as HTML/MD)
rds frontier <list|add|scan|check|digest|pulse|align> # External frontier timeline, 14d staleness, anti-reinvention check, async digest, pulse & standing-on-shoulders aligner
rds ask [--model M] [--write p] "…" # One-shot external worker dispatch (wraps dispatch_gpt; read-only default)
rds verify [target] [--stage S] [--code DIR] [--with-paper] [--no-sorry] [--json] # One-shot deterministic audit
rds review [--mode pitch|review|freeze|code-audit] [--compare [old]] [--with-paper] [--blank] # True-isolated blind review & 3->5 ratchet
rds ops <install-cli|resources|colab|hub|quota|proxy|doctor|sync|…> # Grouped infra/ops entry (global PATH shim + ops routing; all direct aliases stay 100% compatible)
rds timeline [show|add|digest]      # Rolling 72h dual-track timeline (external frontier + internal pivots, artifacts, Colab & async digest)
rds eta <set|done|status> [args...] # First-ETA milestone slip ledger (flags SLIP >10% vs first ETA & OVERDUE)
rds hub [--vault DIR] [--open]      # Compile canonical `.rds/hub_state.json` -> pure-overwrite Obsidian MD (`00-科研总览.md`, per-project `00-总览`) + HTML cockpit
rds taste [-q QUERY] [--compact]    # Show primary-source Scientific Taste Constitution + un-truncated empirical anchors
rds flow <falsify|split|verify|panel|map> # Headless multi-agent workflows over pi CLI (isolated, bounded & resumable)
rds swarm <init|add|call|resume|a2a|harnesses|expand|prune|verify|finalize> # RLM recursive coroutine & multi-harness (`--harness auto`) swarm OS
rds ops probe-harnesses [--json]    # Probe local CLI harnesses (`pi`/`codex`/`claude`/`gemini`), versions & latencies
rds program <check|rollup|split|seal-run|run|evolve|handoff-check|align|calibrate> # 4-state DAG, 3-state crash-safe run FSM, belief edges, 4-column handoff check, north-star align & calibrate
rds probe [--train/--eval|--check-stall-history] # Data shortcut, tuning-stall, OOF & TABLE_PLAN probe
rds efficiency --smoke-step-ms MS --floor-step-ms MS --est-total-min MIN # Proofline 3x pre-run efficiency loop
rds resources [fleet|preflight|queue|leases|release] [--bench] [--json] # Local + remote SSH hardware/TFLOP/s probe & FIFO conflict-free GPU lease preflight
rds cadence [target] [--json]       # Optional HoloCadence-1D non-blocking paragraph cadence advisory
rds plain [file] [--mode chat|prose] [--json] # 0-token plain-language chat (A/B options) & 27 machine-draft habits checker
rds migrate [dir] [--report-json|--apply] # Inspect or safely migrate a legacy project to RDS v8.2
rds share [args...]                 # Export/verify lightweight collaborator share repo
rds recall [query|memories|remember|forget|context|file-history|sync-plan] [--ai] # Upstream Obelisk CLI bridge (sessions, native memories/--attune, causal context & read-only cognitive-MD sync plan)
rds colab [status|submit|warm]      # Multi-account Colab/local GPU auto-snipe hub (wraps colab_hub.py; 503/412 fallback)
rds quota --ai [--history]          # Burn-rate & pace observer (CONSERVE/SURPLUS alerts, advisory default + 429 failover)
rds proxy [list|switch|heal] [--ai] # Clash/Mihomo per-domain route tracer & opt-in Selector node switcher/healer (`extras/ops/proxy_probe.py`)
rds pitch [--author-claim "..."] [--image fig1.png] # Gate 1: Page-1 cold-read pitch alignment check
rds polish-start && rds polish-check --stage language --compare --json # Stage-locked fact check + 3->5 blind A/B compare
rds gate [--fix] [--no-sorry]       # Deterministic manuscript, bib, unescaped %, host-path & PDF hygiene gate
rds typeset --snapshot              # Lock prose tokens before batched LaTeX layout pass (--verify after)
rds fig <audit|compose|set|readability|html|tikz> # Pure-vector figure gate, 2-pass hybrid compositor, contact sheet & compiled PDF readability
rds bib --fix-dblp --offline        # Format .bib to concise DBLP style (drop --offline to verify DOIs)
rds formal --mode solve             # 4-layer formal verification facade (PyTorch/Z3/Lean/Proofline)

# 1. Setup, project onboarding, routing & skill sync
python scripts/bootstrap.py setup --report-json
python scripts/bootstrap.py setup --yes --extras paper,formal --install-companions proofline,obelisk
python scripts/bootstrap.py --init-project <dir> --name <name> --mode paper [--vault <notes_dir>]
python scripts/doctor.py --env --no-tasks
python scripts/check_routes.py --repo-only
python scripts/sync_skills.py

# 2. Proposition tree, formal checks, knowledge, data probes & unified local ops (`extras/ops/`)
python skills/research-gate/scripts/program.py check path/to/program.json --root .
python skills/research-gate/scripts/program.py split path/to/GOAL.md --out-dir scratch/split_goal
python skills/research-gate/scripts/program.py seal-run --out-dir runs/exp1 --run-id exp1 --proposition P1 --pass-line "r2>=0.9" --falsify-line "r2<0.7"
python skills/research-gate/scripts/program.py calibrate --met-pass-line true --no-causal-probe
python skills/research-gate/scripts/program.py prior-art cards/001_example.md
python skills/research-gate/scripts/formal_check.py --mode solve --py-module src/reference/model.py --z3-check proofs/bounds.py --smoke-step-ms 12.0 --floor-step-ms 3.0 --est-total-min 30
python scripts/rds_resources.py --json
python skills/paper-write/scripts/cadence_audit.py path/to/paper.pdf --json
python scripts/doctor.py --project path/to/project --retro --no-tasks
python extras/ops/research_hub.py --vault <notes_dir>
python extras/ops/colab_hub.py submit --gpus LOCAL,H100,A100 --script train.py --out-dir runs/exp1
python skills/research-gate/scripts/data_shortcut_probe.py --train train.npz --eval eval.npz --check-stall-history ledger/experiments.jsonl
python skills/research-gate/scripts/knowledge.py search <notes_dir>/知识库/_数据/*.jsonl -q "query"

# 3. Worker dispatch, acceptance & SHA-256 handoff bundle
python scripts/dispatch_gpt.py --repo . --task-id T1 --allow src/x.py --protect tests \
    --prompt-file task.md --pytest-target tests --ledger ledger/worker_experience.jsonl
python skills/research-gate/scripts/accept_worker_deliverable.py --repo-root . --allow src/reference
python skills/research-gate/scripts/program.py freeze PLAN.json --out PLAN.frozen.json

# 4. Manuscript tables, layout/PDF gate, formal/theory gate & review
python skills/paper-write/scripts/manuscript_formal.py --results-to-tex RESULTS.json --out-tex tables/auto_t1.tex
python skills/paper-write/scripts/paper_gate.py path/to/paper --fix --compile --layout-check --render-pages
python skills/paper-write/scripts/manuscript_formal.py path/to/paper --no-sorry
python skills/paper-write/scripts/review_panel.py path/to/paper --mode freeze --out-dir freeze/
```
