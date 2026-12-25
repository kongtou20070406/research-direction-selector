"""Canonical research domain packs (`ml | math | systems | science | general`, stdlib-only SSOT).

Keeps RDS lightweight and domain-aware without duplicating skills or adding ML-only friction to
mathematics, systems/infrastructure, or natural-science projects. Defaults strictly to `"ml"`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SUPPORTED_DOMAINS: tuple[str, ...] = ("ml", "math", "systems", "science", "general")

DOMAIN_ALIASES: dict[str, str] = {
    "ml": "ml",
    "ai": "ml",
    "dl": "ml",
    "nlp": "ml",
    "cv": "ml",
    "rl": "ml",
    "math": "math",
    "mathematics": "math",
    "pure-math": "math",
    "theory": "math",
    "tcs": "math",
    "formal": "math",
    "systems": "systems",
    "system": "systems",
    "infra": "systems",
    "infrastructure": "systems",
    "sys": "systems",
    "compiler": "systems",
    "compilers": "systems",
    "hardware": "systems",
    "distributed": "systems",
    "kernel": "systems",
    "kernels": "systems",
    "os": "systems",
    "db": "systems",
    "science": "science",
    "physics": "science",
    "chemistry": "science",
    "chem": "science",
    "biology": "science",
    "bio": "science",
    "materials": "science",
    "general": "general",
    "other": "general",
    "misc": "general",
}

DOMAIN_PACKS: dict[str, dict[str, Any]] = {
    "ml": {
        "label": "ML / AI Research",
        "default_venue": "icml",
        "literature_sources": ("arxiv", "openalex"),
        "openalex_query_hint": "",
        "paper_gate_exempt": (),
        "checklists": {
            "probe": "- 灵感探针：用 reference/ 下的极简原生 PyTorch 快速验证关键假说，只报告实际跑过的结果。",
            "paper": "- 专题成文：正文与视觉由主模型负责；日常 arXiv 出 PDF，用 % gate-sorry/TBD 记清待补数，定稿前清零。",
            "program": "- 长期科学探索：开训前定好可证伪假说、干净基线和判错线；探索与修错免卡，发现沉淀入知识库。",
        },
        "notebook": (
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Core Mechanisms\n"
            "- (Record ablation-verified mechanisms and what breaks when removed.)\n\n"
            "## Reusable Code & Eval Entrypoints\n"
            "- (List canonical reference/, engine/, and eval/ paths; grep and reuse before writing new scripts.)\n\n"
            "## Recent Probe Findings & Pitfalls\n"
            "- (Jot down uncarded probe numbers and ruled-out pitfalls immediately.)\n"
        ),
    },
    "math": {
        "label": "Mathematics & Formal Theory",
        "default_venue": "math",
        "literature_sources": ("arxiv", "openalex"),
        "openalex_query_hint": "mathematics proof theorem",
        "paper_gate_exempt": (
            "narr-abs-ci",
            "narr-abs-pval",
            "narr-prose-num-stuff",
            "page1-subject-ellipsis",
            "lab-report-register",
            "tab-no-dedicated-ablation",
        ),
        "checklists": {
            "probe": (
                "- 数学探针：先固定 6 字段目标（statement/domain/quantifier_order/assumptions/"
                "evidence_standard/completion_standard），优先跑小反例与符号验证（SymPy/Z3/Lean），"
                "有限检查绝不等于全称证明。"
            ),
            "paper": (
                "- 数学成文：讲清核心障碍、主定理直觉与最小反例；依赖未证猜想须明写 conditional_on；"
                "定稿前清零 gate-sorry 与未验证引用。"
            ),
            "program": (
                "- 长期数学攻关：严格区分失败的证明与被反驳的命题（failed proof != refuted statement），"
                "保留反例回归与未解引理树。"
            ),
        },
        "notebook": (
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Lemmas & Surviving Invariants\n"
            "- (Record proved lemmas, exact quantifiers, and conditional_on dependencies.)\n\n"
            "## Reusable Symbolic / Formal Scripts\n"
            "- (List SymPy, Z3, Lean 4, or finite-search witness scripts; reuse before writing new scripts.)\n\n"
            "## Counterexamples & Ruled-Out Proof Routes\n"
            "- (Log verified counterexamples and failed proof attempts without conflating them.)\n"
        ),
    },
    "systems": {
        "label": "Systems & Infrastructure",
        "default_venue": "mlsys",
        "literature_sources": ("openalex", "arxiv"),
        "openalex_query_hint": "systems infrastructure latency throughput",
        "paper_gate_exempt": (
            "narr-abs-pval",
            "page1-subject-ellipsis",
        ),
        "checklists": {
            "probe": (
                "- 系统/Infra 探针：先定义正确性预言机（oracle）、真实硬件瓶颈与对比基线，"
                "用隔离基准复现尾延迟/吞吐/内存，退出码 0 不等于正确性证明。"
            ),
            "paper": (
                "- 系统/Infra 成文：写清工作负载、硬件规格、尾延迟/内存开销与故障/威胁模型，"
                "正文聚焦关键对比与失效边界，完整网格放表与附录。"
            ),
            "program": (
                "- 长期系统攻关：先建可复现基准与正确性测试夹具，再做内核/调度/存储优化，"
                "每次提速必须保留语义或数值等价校验。"
            ),
        },
        "notebook": (
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Bottlenecks & Mechanism Gains\n"
            "- (Record hardware/OS bottlenecks, matched baselines, and measured p99/throughput deltas.)\n\n"
            "## Reusable Benchmarks, Oracles & Kernel Paths\n"
            "- (List canonical reference, kernel/engine, correctness oracle, and benchmark scripts.)\n\n"
            "## Hardware Quirks & Ruled-Out Optimizations\n"
            "- (Log regressions, tail-latency cliffs, and ruled-out systems designs immediately.)\n"
        ),
    },
    "science": {
        "label": "Natural & Computational Science",
        "default_venue": "nature",
        "literature_sources": ("openalex", "arxiv"),
        "openalex_query_hint": "",
        "paper_gate_exempt": (
            "page1-subject-ellipsis",
            "tab-no-dedicated-ablation",
        ),
        "checklists": {
            "probe": "- 科学探针：先声明物理/实验假说、控制变量与测量误差界，只报告实际复现结果。",
            "paper": "- 科学成文：突出独立验证的机制结论、误差界与适用范围，定稿前清零占位符与未核对数据。",
            "program": "- 长期科学探索：区分机制孤立实验与真实系统对照，沉淀正负结果与失效边界。",
        },
        "notebook": (
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Mechanisms & Controls\n"
            "- (Record replicated mechanisms, controls, and measurement uncertainty bounds.)\n\n"
            "## Reusable Simulation & Analysis Entrypoints\n"
            "- (List canonical simulation, calibration, and analysis scripts before writing new ones.)\n\n"
            "## Recent Findings & Ruled-Out Hypotheses\n"
            "- (Record negative controls and ruled-out explanations immediately.)\n"
        ),
    },
    "general": {
        "label": "General Research",
        "default_venue": "arxiv",
        "literature_sources": ("openalex", "arxiv"),
        "openalex_query_hint": "",
        "paper_gate_exempt": (
            "page1-subject-ellipsis",
            "tab-no-dedicated-ablation",
        ),
        "checklists": {
            "probe": "- 快速探针：先定清晰问题、最小对照与可证伪标准，只报告实测证据。",
            "paper": "- 专题成文：讲清问题、前人局限与核心证据，定稿前清零占位符与未验证引用。",
            "program": "- 长期研究：维护可证伪假说与正负证据台账，避免重复探索已否决路径。",
        },
        "notebook": (
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Findings & Invariants\n"
            "- (Record verified conclusions and what changes when key assumptions are dropped.)\n\n"
            "## Reusable Code & Analysis Entrypoints\n"
            "- (List canonical scripts and evaluation entrypoints; reuse before writing new scripts.)\n\n"
            "## Recent Probes & Ruled-Out Paths\n"
            "- (Record negative results and dead ends immediately.)\n"
        ),
    },
}


def normalize_domain(raw: str | None, *, default: str = "ml", strict: bool = False) -> str:
    """Normalize a domain or alias (e.g. 'infra' -> 'systems', 'theory' -> 'math')."""
    s = str(raw or "").strip().lower()
    if not s:
        return default
    if s in DOMAIN_ALIASES:
        return DOMAIN_ALIASES[s]
    if strict:
        opts = ", ".join(SUPPORTED_DOMAINS)
        raise ValueError(f"unsupported domain: {raw!r} (expected one of {opts}, or alias like infra/theory)")
    return default


def get_domain_pack(domain: str | None) -> dict[str, Any]:
    return DOMAIN_PACKS[normalize_domain(domain)]


def paper_gate_exempt_checks(domain: str | None) -> tuple[str, ...]:
    return tuple(get_domain_pack(domain)["paper_gate_exempt"])


def checklist_for(mode: str, domain: str | None = "ml") -> str:
    pack = get_domain_pack(domain)
    return str(pack["checklists"].get(mode) or DOMAIN_PACKS["ml"]["checklists"][mode])


def render_notebook_md(domain: str | None = "ml") -> str:
    return str(get_domain_pack(domain)["notebook"])


def render_goal_md(name: str, mode: str, domain: str | None = "ml") -> str:
    dom = normalize_domain(domain)
    if dom == "math":
        return (
            f"# {name} — Research Goal\n\n"
            f"- Mode: `{mode}` | Domain: `math`\n"
            "- Immutable 6-Field Objective:\n"
            "  - `statement`: (Exact theorem, bound, or obstruction statement)\n"
            "  - `domain`: (Objects, ambient spaces, and parameter regimes)\n"
            "  - `quantifier_order`: (Explicit universal/existential order and dependencies)\n"
            "  - `assumptions`: (Minimal hypotheses; note any `conditional_on` conjectures)\n"
            "  - `evidence_standard`: (Finite counterexample / symbolic / Lean / peer proof)\n"
            "  - `completion_standard`: (What establishes proof, refutation, or sharp obstruction)\n"
            "- What this does NOT prove:\n"
            "  - (State explicit non-claim scope upfront.)\n"
        )
    if dom == "systems":
        return (
            f"# {name} — Research Goal\n\n"
            f"- Mode: `{mode}` | Domain: `systems`\n"
            "- Target bottleneck & workload:\n"
            "  - (Specify hardware/OS bottleneck, target workload, and matched baseline.)\n"
            "- Correctness oracle & invariants:\n"
            "  - (Define exact semantic/numerical parity oracle; exit 0 alone is not proof.)\n"
            "- Primary metrics & falsifier:\n"
            "  - (Tail latency p99, throughput, memory/cost targets, and failure/threat model.)\n"
        )
    if dom in ("science", "general"):
        return (
            f"# {name} — Research Goal\n\n"
            f"- Mode: `{mode}` | Domain: `{dom}`\n"
            "- Core problem, controls & falsifiable criterion:\n"
            "  - (Define the scientific claim, control comparison, and what would falsify it.)\n"
        )
    return (
        f"# {name} — Research Goal\n\n- Mode: `{mode}`\n- Core problem & falsifiable criterion:\n"
        "  - (Define what counts as a real advance and what would falsify the current direction.)\n"
    )


def resolve_project_domain(target: Path | None = None, *, gate_cfg: dict[str, Any] | None = None) -> str:
    """Resolve active domain from `paper_gate.json`, nearest `.agents/brief.json`, or default `'ml'`."""
    if isinstance(gate_cfg, dict) and str(gate_cfg.get("domain") or "").strip():
        return normalize_domain(str(gate_cfg["domain"]))
    if target is None:
        return "ml"
    cur = target.expanduser().resolve()
    if cur.is_file():
        cur = cur.parent
    for cand in (cur, *cur.parents[:4]):
        bp = cand / ".agents" / "brief.json"
        if bp.is_file():
            try:
                data = json.loads(bp.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and str(data.get("domain") or "").strip():
                    return normalize_domain(str(data["domain"]))
            except (OSError, ValueError):
                pass
            break
    return "ml"
