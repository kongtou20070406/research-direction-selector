"""Composable research capability toolkits (`math | ml | systems`, stdlib-only SSOT).

Projects stay undivided (real research crosses disciplines inside one repo). Toolkits are modular,
overlayable capability packs activated per task or auto-inferred per manuscript artifact.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

SUPPORTED_TOOLKITS: tuple[str, ...] = ("math", "ml", "systems")

TOOLKIT_ALIASES: dict[str, str] = {
    "math": "math",
    "mathematics": "math",
    "pure-math": "math",
    "theory": "math",
    "tcs": "math",
    "formal": "math",
    "ml": "ml",
    "ai": "ml",
    "dl": "ml",
    "nlp": "ml",
    "cv": "ml",
    "rl": "ml",
    "empirical": "ml",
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
}

TOOLKITS: dict[str, dict[str, Any]] = {
    "math": {
        "label": "Mathematics & Formal Proofs",
        "reference": "skills/research-gate/references/theory-construction.md",
        "optional_extra": "formal",
        "default_venue": "math",
        "literature_sources": ("arxiv", "openalex"),
        "solo_paper_gate_exempt": (
            "narr-abs-ci",
            "narr-abs-pval",
            "narr-prose-num-stuff",
            "page1-subject-ellipsis",
            "lab-report-register",
            "tab-no-dedicated-ablation",
        ),
    },
    "ml": {
        "label": "ML & Empirical Experiments",
        "reference": "skills/research-gate/references/formal-verification-pyramid.md",
        "optional_extra": "paper",
        "default_venue": "icml",
        "literature_sources": ("arxiv", "openalex"),
        "solo_paper_gate_exempt": (),
    },
    "systems": {
        "label": "Systems & Hardware Infrastructure",
        "reference": "skills/research-gate/references/systems-toolkit.md",
        "optional_extra": "companions",
        "default_venue": "mlsys",
        "literature_sources": ("openalex", "arxiv"),
        "solo_paper_gate_exempt": (
            "narr-abs-pval",
            "page1-subject-ellipsis",
            "caption-dense",
        ),
    },
}

PROJECT_PROFILES: tuple[str, ...] = (
    "empirical_ml",
    "pure_math_lean",
    "systems_compiler",
    "exploratory_solve",
    "knowledge_synthesis",
)

PROFILE_SPECS: dict[str, dict[str, Any]] = {
    "empirical_ml": {
        "toolkits": ("ml",),
        "default_venue": "icml",
        "requires_random_seeds": True,
        "exempt_baroque_theory_drift": False,
        "exempt_helper_lemma_count": False,
        "exempt_hardware_caption_shorthand": False,
    },
    "pure_math_lean": {
        "toolkits": ("math",),
        "default_venue": "math",
        "requires_random_seeds": False,
        "exempt_baroque_theory_drift": True,
        "exempt_helper_lemma_count": True,
        "exempt_hardware_caption_shorthand": False,
    },
    "systems_compiler": {
        "toolkits": ("systems",),
        "default_venue": "mlsys",
        "requires_random_seeds": False,
        "exempt_baroque_theory_drift": True,
        "exempt_helper_lemma_count": False,
        "exempt_hardware_caption_shorthand": True,
    },
    "exploratory_solve": {
        "toolkits": ("ml",),
        "default_venue": "",
        "requires_random_seeds": False,
        "exempt_baroque_theory_drift": False,
        "exempt_helper_lemma_count": True,
        "exempt_hardware_caption_shorthand": True,
    },
    "knowledge_synthesis": {
        "toolkits": ("math",),
        "default_venue": "",
        "requires_random_seeds": False,
        "exempt_baroque_theory_drift": True,
        "exempt_helper_lemma_count": True,
        "exempt_hardware_caption_shorthand": True,
    },
}

_TEX_COMMENT_RE = re.compile(r"(?<!\\)%[^\n]*")
_THEOREM_ENV_RE = re.compile(
    r"\\begin\{(?:theorem|lemma|proposition|corollary|proof|conjecture)\*?\}",
    re.I,
)
_TABLE_ENV_RE = re.compile(r"\\begin\{(?:table|tabular|tabularx|tabulary|longtable)\*?\}", re.I)
_ML_EMPIRICAL_RE = re.compile(
    r"\b(?:neural\s+networks?|transformers?|attention\s+(?:maps?|heads?|weights?)|"
    r"effective\s+receptive\s+fields?|receptive\s+fields?|ERFs?|backbones?|pretrain(?:ed|ing)?|"
    r"fine-?tun(?:ed|ing)?|perplexity|BPB|PSNR|SSIM|FID|BLEU|ROUGE|F1\s+score|"
    r"ablation|hyperparameters?|checkpoints?|training\s+loss|validation\s+loss|"
    r"datasets?|benchmarks?|ImageNet|CIFAR|WikiText|FineWeb|GSM8K)\b",
    re.I,
)
_SYSTEMS_SIGNAL_RE = re.compile(
    r"\b(?:tail\s+latency|p99(?:\.9)?|throughput|memory\s+(?:allocator|bandwidth|footprint)|"
    r"kernel\s+(?:launch|fusion)|CUDA\s+kernel|Triton\s+kernel|compiler\s+pass|"
    r"scheduler|lock-?free|syscall|page\s+fault|cache\s+miss|HBM|SRAM|IOPS|QPS|"
    r"consensus\s+protocol|distributed\s+(?:storage|runtime|system)|"
    r"file\s+system|roofline|OSDI|SOSP|ASPLOS|EuroSys|VLDB|MLSys)\b",
    re.I,
)


def normalize_toolkits(
    raw: str | Sequence[str] | None,
    *,
    strict: bool = False,
) -> tuple[str, ...]:
    """Normalize toolkit name(s) or aliases into canonical ordered tuple `(math, ml, systems)`."""
    if raw is None:
        return ()
    tokens: list[str] = []
    if isinstance(raw, str):
        tokens = [p.strip().lower() for p in re.split(r"[,;\s+]+", raw) if p.strip()]
    else:
        for item in raw:
            if isinstance(item, str):
                tokens.extend(p.strip().lower() for p in re.split(r"[,;\s+]+", item) if p.strip())
    found: set[str] = set()
    unknown: list[str] = []
    for tok in tokens:
        if tok in TOOLKIT_ALIASES:
            found.add(TOOLKIT_ALIASES[tok])
        elif tok in ("all", "cross", "cross-disciplinary", "general", "science"):
            continue
        else:
            unknown.append(tok)
    if unknown and strict:
        opts = ", ".join(SUPPORTED_TOOLKITS)
        raise ValueError(f"unsupported toolkit(s): {', '.join(unknown)} (expected {opts}, or aliases like infra/theory)")
    return tuple(tk for tk in SUPPORTED_TOOLKITS if tk in found)


def literature_source_order(toolkits: Sequence[str] | None = None) -> tuple[str, ...]:
    """Return cross-disciplinary source priority (OpenAlex-first only when systems is isolated)."""
    norm = normalize_toolkits(toolkits)
    if norm == ("systems",):
        return ("openalex", "arxiv")
    return ("arxiv", "openalex")


def paper_gate_exempt_checks(toolkits: Sequence[str] | None) -> tuple[str, ...]:
    """Return manuscript check exemptions via strict intersection across active toolkits.

    Hybrid manuscripts (e.g. `math + ml` or `math + ml + systems`) intersect with `ml`'s empty
    exemption set, ensuring empirical checks are NEVER silently disabled on hybrid papers.
    """
    norm = normalize_toolkits(toolkits)
    if not norm:
        return ()
    sets = [set(TOOLKITS[tk]["solo_paper_gate_exempt"]) for tk in norm]
    common = set.intersection(*sets) if sets else set()
    return tuple(sorted(common))


def infer_manuscript_toolkits(file_texts: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """Zero-token artifact-level toolkit classifier for a LaTeX manuscript (no project tags needed)."""
    cleaned = "\n\n".join(_TEX_COMMENT_RE.sub("", txt or "") for _, txt in file_texts)
    theorem_count = len(_THEOREM_ENV_RE.findall(cleaned))
    table_count = len(_TABLE_ENV_RE.findall(cleaned))
    ml_hits = sorted({m.group(0).lower() for m in _ML_EMPIRICAL_RE.finditer(cleaned)})
    sys_hits = sorted({m.group(0).lower() for m in _SYSTEMS_SIGNAL_RE.finditer(cleaned)})

    active: list[str] = []
    has_math = theorem_count >= 2
    has_sys = len(sys_hits) >= 2
    has_ml = bool(ml_hits) or (table_count > 0 and not has_sys)

    if has_math:
        active.append("math")
    if has_ml:
        active.append("ml")
    if has_sys:
        active.append("systems")

    if not active:
        active = ["ml"]

    return {
        "toolkits": tuple(tk for tk in SUPPORTED_TOOLKITS if tk in active),
        "signals": {
            "theorem_envs": theorem_count,
            "tables": table_count,
            "ml_terms": ml_hits[:8],
            "systems_terms": sys_hits[:8],
        },
    }


def resolve_manuscript_toolkits(
    file_texts: Sequence[tuple[str, str]],
    *,
    cfg: dict[str, Any] | None = None,
) -> tuple[str, ...]:
    """Use explicit per-manuscript `paper_gate.json` `toolkits` if set, else auto-infer from `.tex`."""
    conf = cfg if isinstance(cfg, dict) else {}
    if conf.get("toolkits"):
        explicit = normalize_toolkits(conf["toolkits"])
        if explicit:
            return explicit
    if conf.get("domain"):
        explicit = normalize_toolkits(str(conf["domain"]))
        if explicit:
            return explicit
    return infer_manuscript_toolkits(file_texts)["toolkits"]


def format_toolkit_hint(toolkits: Sequence[str] | None) -> str:
    """Format cross-disciplinary expansion hint for `rds frontier align`."""
    norm = normalize_toolkits(toolkits)
    if not norm:
        return (
            "Cross-disciplinary (bridge ML, mathematics/theory, dynamical systems, "
            "information theory, and systems/hardware terminology)"
        )
    labels = ", ".join(f"{TOOLKITS[tk]['label']} ({tk})" for tk in norm)
    return f"Active toolkits: {labels}; also bridge adjacent mathematical, ML, and systems subfields"


def infer_project_profile(project_root: Path | None, *, explicit: str = "") -> dict[str, Any]:
    """Zero-token project-level domain profile detector (`empirical_ml | pure_math_lean | systems_compiler | exploratory_solve`)."""
    exp = (explicit or "").strip().lower()
    if exp in PROFILE_SPECS:
        return {"profile": exp, "source": "explicit", **PROFILE_SPECS[exp]}
    if project_root is None or not Path(project_root).is_dir():
        return {"profile": "empirical_ml", "source": "default", **PROFILE_SPECS["empirical_ml"]}
    root = Path(project_root).resolve()
    pins_p = root / ".rds" / "session_pins.json"
    if pins_p.is_file():
        try:
            import json
            p_obj = json.loads(pins_p.read_text(encoding="utf-8-sig"))
            dp = str((p_obj or {}).get("domain_profile") or "").strip().lower()
            if dp in PROFILE_SPECS:
                return {"profile": dp, "source": "session_pins", **PROFILE_SPECS[dp]}
        except (OSError, ValueError):
            pass

    has_paper = (root / "paper").is_dir() or (root / "papers").is_dir() or any(root.glob("*.tex"))
    lean_cnt = len(list(root.glob("*.lean"))) + sum(
        len(list((root / d).rglob("*.lean"))) for d in ("proofs", "lean") if (root / d).is_dir()
    )
    has_lean = (root / "lakefile.lean").is_file() or (root / "lakefile.toml").is_file() or lean_cnt > 0
    sys_dirs = ("src", "csrc", "kernels", "include")
    cpp_cnt = len(list(root.glob("*.cu"))) + len(list(root.glob("*.cpp"))) + sum(
        len(list((root / d).glob("*.cpp"))) + len(list((root / d).glob("*.cu"))) + len(list((root / d).glob("*.rs")))
        for d in sys_dirs
        if (root / d).is_dir()
    )
    py_sys_cue = any(root.glob("*profiler*.py")) or any(root.glob("*roofline*.py")) or any(root.glob("*kernel*.py"))
    if not py_sys_cue and (root / "pyproject.toml").is_file():
        ptxt = (root / "pyproject.toml").read_text(encoding="utf-8-sig", errors="replace").lower()
        py_sys_cue = any(k in ptxt for k in ("roofline", "compiler", "triton", "cuda-kernel", "proofline"))
    has_sys = (root / "CMakeLists.txt").is_file() or (root / "Cargo.toml").is_file() or cpp_cnt > 0 or py_sys_cue
    has_ml_train = (
        any(root.glob("train*.py"))
        or (root / "cards").is_dir()
        or (root / "ledger" / "experiments.jsonl").is_file()
        or any((root / d).is_dir() and any((root / d).glob("train*.py")) for d in ("scripts", "src", "experiments"))
    )
    has_kb = (root / ".obsidian").is_dir() or (root / "知识库").is_dir() or (
        not has_ml_train and not has_lean and not has_sys and not has_paper
        and len(list(root.glob("*.md"))) >= 2 and not any(root.glob("*.py"))
        and not (root / "GOAL.md").is_file()
    )

    if has_kb and not has_ml_train and not has_lean and not has_sys:
        prof = "knowledge_synthesis"
    elif has_lean and not has_ml_train and (not has_sys or lean_cnt > cpp_cnt):
        prof = "pure_math_lean"
    elif has_sys and not has_ml_train:
        prof = "systems_compiler"
    elif not has_paper and not (root / "program.json").is_file() and not has_ml_train:
        prof = "exploratory_solve"
    else:
        prof = "empirical_ml"
    return {"profile": prof, "source": "inferred", **PROFILE_SPECS[prof]}
