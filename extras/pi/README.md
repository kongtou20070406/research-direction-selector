# RDS `pi` Multi-Agent Pack (`extras/pi/`)

Dual-mode multi-agent orchestration built on top of [`@earendil-works/pi-coding-agent`](https://github.com/earendil-works/pi):

1. **Interactive `pi` native subagents (`extensions/subagent/` + `agents/*.md`)**:
   - Bounded `subagent` tool (`single`, `parallel`, `chain` with `{previous}`)
   - Hard per-subagent wall-clock timeout (`timeoutSec`, default 180s, max 600s)
   - Strict per-role isolation (`tools`, `noMcp`, `noSkills`, `noContextFiles`) and compact gist return (`<= 24 KB`/task)
   - Windows-safe subprocess spawning (`stdio: ["ignore", "pipe", "pipe"]`, `shell: false`)
2. **Headless outer workflows (`rds flow <falsify|verify|panel|map>`)**:
   - Runs isolated `pi -p --mode json --no-session` workers from Python (`extras/ops/pi_flow.py`)
   - Deterministic barriers, JSON extraction, code-level test gates, randomized AB/BA slot de-mapping, and resumable run directories (`.gate_cache/pi_flows/<run_id>/`)

## Install into `~/.pi/agent/`

```bash
rds flow install-pi
# or directly:
python extras/ops/pi_flow.py install-pi
```

## Headless Workflow Examples

```bash
# 1. Strong-inference 3-angle falsification (rival-hypothesis + code-auditor + prior-art -> synthesis)
rds flow falsify "Does gating residual updates improve long-horizon stability?" --cwd .

# 2. Implement -> deterministic test gate -> blind adversarial verifier (with 1 fix retry)
rds flow verify --task "Add bounded LRU cache to parser" --cwd . --verify-cmd "pytest -q tests/test_parser.py"

# 3. Blind comment-stripped paper panel (single draft or n=3 random AB/BA compare)
rds flow panel path/to/paper --venue ICML
rds flow panel path/to/new.tex --compare path/to/old.tex --n 3 --venue ICML

# 4. Bounded parallel map-reduce across files
rds flow map --items "scripts/*.py" --prompt "Audit CLI error handling and return JSON findings" --concurrency 3
```
