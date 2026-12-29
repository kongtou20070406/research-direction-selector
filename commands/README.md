# RDS Slash Commands

Human-invoked prompt shortcuts (`disable-model-invocation: true`: zero always-on context cost on Claude Code and Codex CLI; standard 1-line skill-menu metadata in Antigravity `/` autocomplete).
Dispatched on leading `/<name>` by `scripts/skill_router.py` across Antigravity, Claude Code, and Codex CLI, and mirrored to `~/.claude/commands/`, `~/.codex/prompts/`, and `~/.gemini/config/skills/<name>/SKILL.md` (Antigravity `/` menu) by `python scripts/sync_skills.py sync-commands`.

| Command | Purpose |
| :--- | :--- |
| `/abstract` | 4-beat abstract funnel audit/rewrite with EN/ZH diff |
| `/story` | Single-thread narrative spine & field-native terminology alignment |
| `/elevate` | Bird's-eye strategic review (`--mode advisor`): amputate dead scaffolding & elevate core insight |
| `/aicheck` | Strictly read-only AI-flavor & structural prose diagnosis (Pass 1 scripts + 6-axis audit; hands off to `/unslop`) |
| `/unslop` | Cut AI tells, table-recitation number stuffing, defensive parentheses & lab chatter |
| `/closeread` | Hostile whole-repo pre-freeze close-read (symbols, grounding, parity, layering) |
| `/sanity` | Pre-run anti-self-deception check (real graph, 0-train shortcut, isolation, 5-min probe) |
| `/unify` | Upstream method unity & subtraction blind audit (`--mode method-audit`): cut patchwork switches & diagnose structural gaps |
| `/lakatos` | Upstream Lakatos & object-elevation blind theory audit (`--mode theory-audit`): minimal counterexamples, object elevation & lemma pruning |
| `/sharpen` | Push a task, theory, or question deeper (not bigger) via 4 expert prompts |
| `/swarm-it` | Parallel multi-harness coroutines (`--harness auto`) + host subagents with lossless `context_refs` & `verify_cmd` |
| `/handoff` | Single self-contained session handoff code block + plain-language open decisions |
| `/bro` | Plain-human restatement with zero jargon or fluff |
