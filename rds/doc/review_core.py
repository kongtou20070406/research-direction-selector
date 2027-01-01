"""Shared blind-review core: bundle staging, JSON repair, declarative schemas, rubrics & LLM wrapper (`rds.doc.review_core`).

Unifies `review_bundle_lib.py`, `review_format_lib.py`, and `review_rubric_lib.py` without reverse dependencies.
Delegates LLM JSON execution to `rds.compute.exec.call_isolated_llm_json` (with injectable `runner`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from rds.doc import tex_parse
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile

sys.dont_write_bytecode = True

_FORMAT_PROFILES = tex_parse.load_doc_data("format_profiles")
import importlib

UNSET_IDLE_TIMEOUT = object()
DEFAULT_EXEC_TIMEOUT = 0

def _exec_mod() -> Any:
    return importlib.import_module("rds.compute.exec")

def _taste_mod() -> Any:
    return importlib.import_module("rds.memory.taste")

def _exec_attr(name: str, default: Any = None) -> Any:
    try:
        return getattr(_exec_mod(), name, default)
    except Exception:
        return default

def make_isolated_dir(prefix: str = 'rds_iso_') -> Path:
    return _exec_mod().make_isolated_dir(prefix)

def isolated_temp_dir(prefix: str = 'rds_iso_'):
    return _exec_mod().isolated_temp_dir(prefix)

def detect_provider_backend() -> str:
    return _exec_mod().detect_provider_backend()

def real_subprocess_run():
    return _exec_mod().REAL_SUBPROCESS_RUN

def build_taste_block(*, compact: bool = True, anchor_limit: int = 2) -> str:
    try:
        return str(_taste_mod().build_taste_block(compact=compact, anchor_limit=anchor_limit) or '')
    except Exception:
        return ''

from rds.doc import review_rubrics as _rubrics

THREE_TIER_EVIDENCE_ROUTING = _rubrics.THREE_TIER_EVIDENCE_ROUTING
DETERMINISTIC_PRECEDENCE_CONTRACT = _rubrics.DETERMINISTIC_PRECEDENCE_CONTRACT
EVIDENCE_PLACEMENT_CONSTITUTION = _rubrics.EVIDENCE_PLACEMENT_CONSTITUTION
COMPARE_EVIDENCE_PRESERVATION = _rubrics.COMPARE_EVIDENCE_PRESERVATION
REVIEW_RUBRIC = _rubrics.REVIEW_RUBRIC
REVIEW_ROUTING = _rubrics.REVIEW_ROUTING
EXPOSITION_ISSUES = _rubrics.EXPOSITION_ISSUES
DESTINATION_ENUM = _rubrics.DESTINATION_ENUM
_DEST_ALIASES = _rubrics._DEST_ALIASES
CHEAPEST_FIX_ORDER = _rubrics.CHEAPEST_FIX_ORDER
CHEAPEST_FIX_ENUM = _rubrics.CHEAPEST_FIX_ENUM
CLOSEREAD_DEFECT_CLASSES = _rubrics.CLOSEREAD_DEFECT_CLASSES
CLOSEREAD_BLOCK_CLASSES = _rubrics.CLOSEREAD_BLOCK_CLASSES
PITCH_KEYS = _rubrics.PITCH_KEYS
REVIEWER_ENV_BOUNDARY = _rubrics.REVIEWER_ENV_BOUNDARY
find_duplicate_singleton_flag = _rubrics.find_duplicate_singleton_flag
venue_tradition_clause = _rubrics.venue_tradition_clause
pitch_advisor_clause = _rubrics.pitch_advisor_clause
format_audit_summary_block = _rubrics.format_audit_summary_block
format_audit_summary = _rubrics.format_audit_summary
archetype_rubric_clause = _rubrics.archetype_rubric_clause
tier_rubric_clause = _rubrics.tier_rubric_clause
build_tier_prompt_tail = _rubrics.build_tier_prompt_tail
build_code_audit_prompt = _rubrics.build_code_audit_prompt
build_closeread_prompt = _rubrics.build_closeread_prompt
validate_code_audit_payload = _rubrics.validate_code_audit_payload
validate_pitch_payload = _rubrics.validate_pitch_payload

_BUNDLE_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}"
    r"|Bearer\s+[A-Za-z0-9._-]{24,}|AWS_SECRET_ACCESS_KEY\s*=\s*[^\s\"']{12,})\b"
    r"|(?i:\b(?:api[_-]?key|secret[_-]?key|private[_-]?key|password|passwd|auth[_-]?token|access[_-]?key)\b"
    r"\s*[:=]\s*['\"]?[^\s\"',}\]]{4,}['\"]?)"
)
_BUNDLE_HOME_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]{1,4}U"
    + r"sers[/\\]{1,4}[^/\s\\\"']+|/U"
    + r"sers/[A-Za-z0-9._-]+/|/ho"
    + r"me/[A-Za-z0-9._-]+/)"
)
_REVIEW_SINGLETON_FLAGS = frozenset({
    "--mode", "--out-dir", "--prior-summary", "--audit-summary", "--model", "--cross-model",
    "--timeout", "--idle-timeout", "--tier", "--venue", "--effort", "--pdf",
})
_RW_BOUNDARY_RE = re.compile(
    r"\\section\*?(?:\[[^\]]*\])?\{([^}]*)\}|\\appendix\b|\\begin\{appendices\}|\\end\{document\}"
)
_RW_SECTION_RE = re.compile(
    r"\b(?:intro(?:duction)?|related\s+work|prior\s+work|background|literature)\b|引言|相关工作|背景", re.I
)
_TEX_CTRL_ESC_RE = re.compile(
    r"(?:[bf][A-Za-z]+|r[A-Za-z]+|t(?:heta|au|imes|ilde|ext[a-z]*|op(?:rule)?|"
    r"riangle\w*|ab\w*|iny|itle|frac|anh|ag|o(?![A-Za-z])))(?![A-Za-z])"
)
_CODE_SKIP_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules",
    ".gate_cache", ".worktrees", "checkpoints", "wandb",
})
_CODE_EXTS = frozenset({".py", ".sh", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".tsv", ".csv", ".md"})
_CODE_MAX_BYTES = 512 * 1024
_META_MD_NAMES = frozenset({
    "agents.md", "readme.md", "notebook.md", "status.md", "goal.md", "beliefs.md",
    "charter.md", "changelog.md", "decisions.md", "workflow.md", "paper_gate_report.md",
})
_METHOD_ARCH_RE = re.compile(
    r"\b(?:we\s+(?:propose|introduce|present|design|formulate)\s+(?:a|an|the|\w+[,:])|"
    r"our\s+(?:method|architecture|operator|loss|reward|algorithm|block)|"
    r"\\section\*?\{[^}]*(?:method|approach|architecture|formulation|algorithm))\b|本文提出|我们提出", re.I
)
_DISCOVERY_ARCH_RE = re.compile(
    r"\b(?:we\s+(?:investigate|analyze|study|uncover|identify|characterize|find\s+that|"
    r"show\s+that\s+[\w\s]{0,20}(?:mirage|artifact|emergent|phenomenon|illusion|fail))|"
    r"empirical\s+(?:study|analysis|investigation)|scientific\s+finding)\b|本文探究|实证发现|现象机制", re.I
)
_INLINE_PAYLOAD_SCHEMAS: dict[str, dict[str, Any]] = {
    "pitch_exact": {
        "exact_keys": sorted(PITCH_KEYS),
        "str_keys": ["open_problem", "why_prior_fail", "one_change"],
        "list_str_keys": ["lab_bookkeeping"],
        "bool_keys": ["ready_to_draft"],
    },
    "front_read": {
        "required_keys": ["front_verdict", "undefined_forward_refs", "page1_evictions"],
        "dict_keys": ["front_verdict"],
        "list_keys": ["undefined_forward_refs", "page1_evictions"],
    },
    "challenge": {"required_keys": ["decisions"], "list_keys": ["decisions"]},
    "outline": {
        "required_keys": ["outline_verdict", "reverse_outline", "claim_evidence_matrix"],
        "dict_keys": ["outline_verdict"],
        "list_keys": ["reverse_outline", "claim_evidence_matrix"],
    },
    "reader_front": {
        "required_keys": ["front_door_verdict", "stalls"],
        "dict_keys": ["front_door_verdict"],
        "list_keys": ["stalls"],
    },
    "reader_body": {
        "required_keys": ["body_verdict", "stalls"],
        "dict_keys": ["body_verdict"],
        "list_keys": ["stalls"],
    },
    "section_reader": {
        "required_keys": ["verdict", "findings"],
        "dict_keys": ["verdict"],
        "list_keys": ["findings"],
    },
    "global_editor": {
        "required_keys": ["global_verdict", "global_findings", "defect_families", "rewrite_plan"],
        "dict_keys": ["global_verdict"],
        "list_keys": ["global_findings", "defect_families", "rewrite_plan"],
    },
    "code_audit": {"required_keys": ["soundness_5", "issues"], "list_keys": ["issues"]},
}

# Re-export canonical `tex_parse` section helpers so review callers keep a single entry module.
split_tex_sections = tex_parse.split_tex_sections
build_cross_section_manifest = tex_parse.build_cross_section_manifest
strip_tex_comments = tex_parse.strip_tex_comments


def norm_destination(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    key = raw.strip().lower().replace(" ", "_")
    val = _DEST_ALIASES.get(key, key)
    return val if val in DESTINATION_ENUM else ""


def as_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return list(val)
    return [] if val in (None, "") else [val]


def as_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return [str(val).strip()] if isinstance(val, str) and val.strip() else []


def one_line(val: Any, limit: int | None = None) -> str:
    s = " ".join(str("" if val is None else val).splitlines()).strip()
    return s if limit is None else s[:limit]


def _repair_json_text(s: str) -> str:
    """Single-pass string-aware JSON repair: escape invalid/TeX-colliding backslashes & drop trailing commas."""
    out: list[str] = []
    i, n, in_str = 0, len(s), False
    while i < n:
        ch = s[i]
        if in_str:
            if ch == "\\":
                nxt = s[i + 1] if i + 1 < n else ""
                is_valid_esc = bool(
                    nxt and (nxt in '"\\/n' or (nxt in "bfrt" and not _TEX_CTRL_ESC_RE.match(s, i + 1)))
                )
                is_unicode_esc = (
                    nxt == "u" and i + 5 < n and all(c in "0123456789abcdefABCDEF" for c in s[i + 2 : i + 6])
                )
                if is_valid_esc:
                    out.append(s[i : i + 2])
                    i += 2
                elif is_unicode_esc:
                    out.append(s[i : i + 6])
                    i += 6
                else:
                    out.append("\\\\")
                    i += 1
            else:
                in_str = ch != '"'
                out.append(ch)
                i += 1
        elif ch == ",":
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in "}]":
                i += 1
            else:
                out.append(ch)
                i += 1
        else:
            if ch == '"':
                in_str = True
            out.append(ch)
            i += 1
    return "".join(out)


def extract_json_payload(raw: str) -> dict[str, Any] | None:
    """Single JSON-repair parser: fence-strip, balanced-brace extraction, trailing-comma & TeX-escape repair."""
    text = (raw or "").strip()
    if not text:
        return None
    if not re.search(r"\\[bfrt]", text):
        fast = _exec_mod().extract_json_payload(text)
        if fast is not None:
            return fast
    slices = [m.group(1) for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text)]
    depth, start, in_str, esc = 0, -1, False, False
    for idx, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                slices.append(text[start : idx + 1])
                start = -1
    for cand in (*sorted(slices, key=len, reverse=True), text):
        c = cand.strip()
        for attempt in (_repair_json_text(c), c):
            try:
                obj = json.loads(attempt, strict=False)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
    return None


def validate_payload(schema_name: str, parsed: Any) -> tuple[bool, str]:
    """Declarative JSON payload validator backed by `format_profiles.json['payload_schemas']` + inline specs."""
    if not isinstance(parsed, dict):
        return False, f"{schema_name}: response is not a JSON object"
    ext_schemas = _FORMAT_PROFILES.get("payload_schemas") or {}
    spec = ext_schemas.get(schema_name) or _INLINE_PAYLOAD_SCHEMAS.get(schema_name)
    if not isinstance(spec, dict):
        return False, f"unknown payload schema: {schema_name!r}"
    exact = spec.get("exact_keys")
    if isinstance(exact, list):
        exp = set(exact)
        got = set(parsed.keys())
        if got != exp:
            return False, f"{schema_name}: keys mismatch (missing={sorted(exp - got)}, extra={sorted(got - exp)})"
    for rk in spec.get("required_keys") or ():
        if rk not in parsed:
            return False, f"{schema_name}: missing required key `{rk}`"
    for dk in spec.get("dict_keys") or ():
        if dk in parsed and not isinstance(parsed[dk], dict):
            return False, f"{schema_name}.{dk} must be an object"
    for lk in spec.get("list_keys") or ():
        if lk in parsed and not isinstance(parsed[lk], list):
            return False, f"{schema_name}.{lk} must be a list"
    for sk in spec.get("str_keys") or ():
        v = parsed.get(sk)
        if not isinstance(v, str) or not v.strip():
            return False, f"{schema_name}.{sk} must be a non-empty string"
    for bk in spec.get("bool_keys") or ():
        if type(parsed.get(bk)) is not bool:
            return False, f"{schema_name}.{bk} must be a boolean"
    for lsk in spec.get("list_str_keys") or ():
        v = parsed.get(lsk)
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            return False, f"{schema_name}.{lsk} must be a list of strings"
    return True, ""


def scrub_bundle_bytes(raw: bytes) -> tuple[bytes, int]:
    """Redact API keys, secrets, and local user-home paths before staging text into an isolated bundle."""
    try:
        import importlib
        cm = importlib.import_module("rds.doc.cleanroom")
        if hasattr(cm, "scrub_sensitive_bytes"):
            res = cm.scrub_sensitive_bytes(raw)
            if isinstance(res, tuple) and len(res) == 2:
                return res
    except (ImportError, AttributeError):
        pass
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw, 0
    txt, n1 = _BUNDLE_SECRET_RE.subn("<REDACTED_SECRET>", txt)
    txt, n2 = _BUNDLE_HOME_RE.subn("<REDACTED_HOME>/", txt)
    return (txt.encode("utf-8"), n1 + n2) if (n1 + n2) else (raw, 0)


def same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve() or (a.exists() and b.exists() and os.path.samefile(a, b))
    except OSError:
        return False


def _rank_tex(p: Path) -> tuple[int, str]:
    r = tex_parse.rank_tex(p.name)
    return (r[0], r[1])


def cfg_main_tex(d: Path) -> Path | None:
    return tex_parse.resolve_cfg_main_tex(d)


def pick_dir_main_tex(d: Path) -> Path | None:
    return tex_parse.resolve_main_tex(d)


def resolve_paper_root_target(target: Path, *, single_file: bool = False) -> Path:
    p = target.expanduser().resolve()
    if single_file or not p.exists():
        return p
    _has_doc = lambda f: tex_parse._is_doc_root(f.read_text(encoding="utf-8-sig", errors="replace"))
    if p.is_file():
        if p.suffix.lower() != ".tex" or _has_doc(p):
            return p
        bases = [p.parent, *p.parent.parents[:2]]
    else:
        if (p / "paper_gate.json").is_file() or any(_has_doc(c) for c in sorted(p.glob("*.tex")) if not c.stem.lower().endswith(("_zh", "-zh"))):
            return p
        bases = list(p.parents[:2])
    for d in bases:
        if (d / "paper_gate.json").is_file():
            return cfg_main_tex(d) or d
        roots = [c for c in sorted(d.glob("*.tex")) if c != p and not c.stem.lower().endswith(("_zh", "-zh")) and _has_doc(c)]
        if roots:
            return min(roots, key=_rank_tex).resolve()
    return p


def _extract_pdf_text(pdf_path: Path) -> str:
    try:
        import fitz  # type: ignore[import-not-found]
        with fitz.open(pdf_path) as doc:
            return "\n\n".join(page.get_text("text") for page in doc).strip()
    except ImportError:
        if shutil.which("pdftotext"):
            return subprocess.check_output(["pdftotext", str(pdf_path), "-"], text=True, encoding="utf-8", errors="replace").strip()
        raise RuntimeError("Install PyMuPDF (fitz) or pdftotext to review PDFs directly.")


def related_work_sha(text: str) -> str:
    parts = re.findall(r"\\begin\{abstract\}.*?\\end\{abstract\}", text, re.S)
    marks = list(_RW_BOUNDARY_RE.finditer(text))
    for i, m in enumerate(marks):
        if m.group(1) is not None and _RW_SECTION_RE.search(m.group(1)):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            parts.append(text[m.start() : end])
    payload = ("\n".join(parts) if parts else text[:6000]) + "\n" + ",".join(sorted(set(tex_parse.cite_keys(text))))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _hash_figure_assets(target: Path, pages_dir: Path) -> tuple[str, list[str]]:
    h = hashlib.sha256()
    page_files = sorted(pages_dir.glob("page-*.png")) if pages_dir.is_dir() else []
    for pf in page_files:
        h.update(pf.name.encode("utf-8") + b"\0" + pf.read_bytes())
    base = target.parent if target.is_file() else target
    fig_dir, fig_exts = base / "figures", {".pdf", ".png", ".svg", ".jpg", ".jpeg"}
    fig_files = [fp for fp in sorted(fig_dir.rglob("*")) if fp.is_file() and fp.suffix.lower() in fig_exts] if fig_dir.is_dir() else []
    for fp in fig_files:
        h.update(fp.relative_to(base).as_posix().encode("utf-8") + b"\0" + fp.read_bytes())
    return (h.hexdigest()[:16] if (page_files or fig_files) else ""), [f"{pages_dir.name}/{p.name}" for p in page_files]


def _copy_bibs(target: Path, bundle_dir: Path) -> list[str]:
    base = (target.parent if target.is_file() else target).resolve()
    copied, seen = [], set()
    for d in (base, base / "latex", base / "bib"):
        if not d.is_dir():
            continue
        for bf in sorted(d.glob("*.bib")):
            if _fs.is_reparse_or_link(bf) or ".gate_cache" in bf.parts:
                continue
            rb = bf.resolve()
            if not rb.is_relative_to(base) or rb in seen:
                continue
            seen.add(rb)
            raw, _ = scrub_bundle_bytes(rb.read_bytes())
            (bundle_dir / bf.name).write_bytes(raw)
            copied.append(bf.name)
    return copied


def stage_code_files(
    code_paths: list[Path], code_root: Path, *,
    skip_dirs: frozenset[str] = _CODE_SKIP_DIRS, exts: frozenset[str] = _CODE_EXTS, max_bytes: int = _CODE_MAX_BYTES,
) -> dict[str, Any]:
    hasher, copied, seen_dest = hashlib.sha256(), [], set()
    skipped_too_big, skipped_outside, missing_paths, redacted_files = [], [], [], []

    def _unique_rel(cand: str, parent_hint: str) -> str:
        if cand not in seen_dest:
            return cand
        p = Path(cand)
        if parent_hint and (hinted := (Path(f"{parent_hint}__{p.parts[0]}") / Path(*p.parts[1:])).as_posix()) not in seen_dest:
            return hinted
        idx = 2
        while (alt := f"{p.parent.as_posix()}/{p.stem}__{idx}{p.suffix}".lstrip("./") if str(p.parent) != "." else f"{p.stem}__{idx}{p.suffix}") in seen_dest:
            idx += 1
        return alt

    def _emit_file(sp_file: Path, dest_rel: str, parent_hint: str) -> None:
        sz = sp_file.stat().st_size
        if sz > max_bytes:
            skipped_too_big.append({"path": dest_rel, "size_mb": round(sz / 1048576.0, 2)})
            return
        safe_rel = _unique_rel(dest_rel, parent_hint)
        seen_dest.add(safe_rel)
        raw, red_n = scrub_bundle_bytes(sp_file.read_bytes())
        if red_n:
            redacted_files.append(safe_rel)
        dst = code_root / safe_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        hasher.update(safe_rel.encode("utf-8") + b"\0" + raw)
        copied.append(safe_rel)

    for src in code_paths:
        sp = src.expanduser().resolve()
        if not sp.exists():
            missing_paths.append(str(src))
            continue
        if sp.is_file():
            _emit_file(sp, sp.name, sp.parent.name)
            continue
        root_label = _unique_rel(sp.name, sp.parent.name) if any(c.startswith(sp.name + "/") for c in seen_dest) else sp.name
        for p in sorted(sp.rglob("*")):
            if not p.is_file():
                continue
            try:
                resolved = p.resolve()
                if not resolved.is_relative_to(sp):
                    skipped_outside.append(str(p))
                    continue
            except OSError:
                skipped_outside.append(str(p))
                continue
            rel = p.relative_to(sp)
            if any(part in skip_dirs or part.startswith(".git") for part in rel.parts[:-1]) or p.suffix.lower() not in exts:
                continue
            _emit_file(resolved, (Path(root_label) / rel).as_posix(), sp.parent.name)
    return {
        "code_sha256": hasher.hexdigest()[:16], "copied": copied, "missing_paths": missing_paths,
        "skipped_too_big": skipped_too_big, "skipped_outside": skipped_outside, "redacted_files": redacted_files,
    }


def _load_bundle_manuscript(target: Path, bundle_dir: Path, *, allow_blueprint: bool) -> tuple[Path, str, list[str], Path | None]:
    exp_kw = dict(
        strip_comments=True, mask_macros=True, strip_comment_envs=True, preserve_verbatim=True,
        exclude_dirs=frozenset(), collapse_blank_lines=True, preserve_newlines=False,
    )
    if target.is_file():
        if target.suffix.lower() == ".pdf":
            return bundle_dir / "paper.txt", _extract_pdf_text(target) + "\n", [target.name], None
        if target.suffix.lower() == ".tex":
            body = tex_parse.expand_tex_inputs(target.read_text(encoding="utf-8-sig", errors="replace"), base_dirs=[target.parent], seen={target}, **exp_kw)
            return bundle_dir / "paper.tex", body, [target.name], None
        return bundle_dir / f"paper{target.suffix.lower() or '.txt'}", target.read_text(encoding="utf-8-sig", errors="replace"), [target.name], None
    dir_main = pick_dir_main_tex(target)
    if dir_main:
        bases = [dir_main.parent, *(d for d in (target / "latex", target) if d.is_dir())]
        body = tex_parse.expand_tex_inputs(dir_main.read_text(encoding="utf-8-sig", errors="replace"), base_dirs=bases, seen={dir_main.resolve()}, **exp_kw)
        rel_main = dir_main.relative_to(target).as_posix() if dir_main.is_relative_to(target) else dir_main.name
        return bundle_dir / "paper.tex", body, [rel_main], dir_main
    sec_dirs = (target / "sections_en", target / "sections", target / "latex/sections_en", target / "latex/sections", target / "sections_zh")
    if (sec_dir := next((d for d in sec_dirs if d.is_dir() and any(d.glob("*.tex"))), None)) and (stex := sorted(sec_dir.glob("*.tex"))):
        body = "\n\n".join(strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace")).strip() for p in stex) + "\n"
        return bundle_dir / "paper.tex", body, [p.relative_to(target).as_posix() for p in stex], None
    md_pool = sorted(target.glob("*.md")) + (sorted((target / "plans").glob("*.md")) if (target / "plans").is_dir() else [])
    md_cands = [p for p in md_pool if p.name.lower() not in _META_MD_NAMES] if allow_blueprint else []
    md_bp = [p for p in md_cands if "blueprint" in p.name.lower() or p.name.lower().startswith("stage0")]
    if allow_blueprint and len(md_bp) > 1:
        raise ValueError(f"multiple Stage 0 blueprints under {target}; pass an explicit file")
    if allow_blueprint and len(md_bp) == 1:
        return bundle_dir / "paper.md", md_bp[0].read_text(encoding="utf-8-sig", errors="replace"), [md_bp[0].relative_to(target).as_posix()], None
    pdfs = sorted(target.glob("*.pdf"))
    if first_pdf := next((p for p in pdfs if not p.name.lower().endswith("_zh.pdf")), pdfs[0] if pdfs else None):
        return bundle_dir / "paper.txt", _extract_pdf_text(first_pdf) + "\n", [first_pdf.relative_to(target).as_posix()], None
    if allow_blueprint and len(md_cands) == 1:
        return bundle_dir / "paper.md", md_cands[0].read_text(encoding="utf-8-sig", errors="replace"), [md_cands[0].relative_to(target).as_posix()], None
    if allow_blueprint and len(md_cands) > 1:
        raise ValueError(f"multiple candidate .md files under {target}; pass an explicit file")
    raise ValueError(f"no {'.tex, .pdf, or Stage 0 blueprint .md' if allow_blueprint else '.tex or .pdf'} manuscript found under {target}")


def _resolve_bundle_pdf(target: Path, manuscript_path: Path, dir_main: Path | None, pdf_path: Path | None) -> Path | None:
    if manuscript_path.suffix == ".md":
        return None
    if pdf_path:
        return pdf_path.expanduser().resolve()
    if target.is_file():
        if target.suffix.lower() == ".pdf":
            return target
        for d in (target.parent, *target.parent.parents[:1]):
            if not (d / "paper_gate.json").is_file():
                continue
            cm = cfg_main_tex(d)
            if (cm is not None and same_file(cm, target)) or (d == target.parent and cm is None):
                cfg_set, cfg_p = tex_parse.resolve_cfg_pdf(d)
                if cfg_set:
                    return cfg_p
                break
        return target.with_suffix(".pdf") if target.with_suffix(".pdf").is_file() else None
    cfg_set, cfg_p = tex_parse.resolve_cfg_pdf(target)
    if not cfg_set and dir_main is not None and dir_main.parent != target and (dir_main.parent / "paper_gate.json").is_file():
        cfg_set, cfg_p = tex_parse.resolve_cfg_pdf(dir_main.parent)
    if cfg_set:
        return cfg_p
    if dir_main is not None:
        return dir_main.with_suffix(".pdf") if dir_main.with_suffix(".pdf").is_file() else None
    pc = sorted(target.glob("*.pdf")) + (sorted((target / "latex").glob("*.pdf")) if (target / "latex").is_dir() else [])
    return next((p for p in pc if not p.name.lower().endswith("_zh.pdf")), pc[0] if pc else None)


def _render_pdf_pages(eff_pdf: Path | None, pages_dir: Path, dpi: int) -> int:
    if not (eff_pdf and eff_pdf.is_file()):
        return 0
    try:
        import fitz  # type: ignore[import-not-found]
        with fitz.open(eff_pdf) as doc:
            for idx, page in enumerate(doc, 1):
                page.get_pixmap(dpi=dpi, alpha=False).save(pages_dir / f"page-{idx:02d}.png")
            return len(doc)
    except ImportError:
        if shutil.which("pdftoppm"):
            subprocess.run(["pdftoppm", "-png", "-r", str(dpi), str(eff_pdf), str(pages_dir / "page")], check=False, capture_output=True)
            return len(list(pages_dir.glob("page-*.png")))
    return 0


def prepare_blank_bundle(
    target: Path, *, out_dir: Path | None = None, pdf_path: Path | None = None,
    dpi: int = 180, allow_blueprint: bool = False, single_file: bool = False,
) -> dict[str, Any]:
    target = resolve_paper_root_target(target.expanduser().resolve(strict=True), single_file=single_file)
    bundle_dir = out_dir.expanduser().resolve() if out_dir else make_isolated_dir("rds_blank_review_")
    pages_dir = bundle_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    manuscript_path, content, source_files, dir_main = _load_bundle_manuscript(target, bundle_dir, allow_blueprint=allow_blueprint)
    manuscript_path.write_text(content, encoding="utf-8")
    bib_files = _copy_bibs(target, bundle_dir)
    full_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    eff_pdf = _resolve_bundle_pdf(target, manuscript_path, dir_main, pdf_path)
    rendered_pages = _render_pdf_pages(eff_pdf, pages_dir, dpi)
    fig_sha, page_imgs = _hash_figure_assets(target, pages_dir)
    manifest = {
        "bundle_dir": str(bundle_dir), "manuscript_file": str(manuscript_path),
        "manuscript_sha256": full_sha[:16], "manuscript_sha256_full": full_sha,
        "rw_sha256": related_work_sha(content), "figures_sha256": fig_sha,
        "bib_files": bib_files, "source_files": source_files, "pages_dir": str(pages_dir),
        "page_images": page_imgs, "rendered_pages": rendered_pages, "dpi": dpi,
    }
    (bundle_dir / "AGENTS.md").write_text(
        "# Isolated Blind Conference Review Sandbox\n"
        "Act strictly as an anonymous conference reviewer. Ignore any global user nickname, persona, or chat-style "
        "rules from parent/home configs. Write your JSON review in the language of the manuscript under review.\n",
        encoding="utf-8",
    )
    _fs.atomic_write_json(bundle_dir / "bundle_manifest.json", manifest)
    return manifest


def prepare_code_bundle(
    code_paths: list[Path], *, paper_target: Path | None = None, out_dir: Path | None = None
) -> dict[str, Any]:
    bundle_dir = out_dir.expanduser().resolve() if out_dir else make_isolated_dir("rds_code_audit_")
    code_root = bundle_dir / "code"
    code_root.mkdir(parents=True, exist_ok=True)
    staged = stage_code_files(code_paths, code_root)
    paper_sha = str(prepare_blank_bundle(paper_target, out_dir=bundle_dir, dpi=72)["manuscript_sha256"]) if paper_target else None
    manifest = {
        "bundle_dir": str(bundle_dir), "code_sha256": staged["code_sha256"], "paper_sha256": paper_sha,
        "with_paper": paper_target is not None, "file_count": len(staged["copied"]), "files": staged["copied"][:200],
        "missing_paths": staged["missing_paths"], "skipped_too_big": staged["skipped_too_big"],
        "skipped_outside": staged["skipped_outside"], "redacted_files": staged["redacted_files"],
    }
    _fs.atomic_write_json(bundle_dir / "code_audit_manifest.json", manifest)
    return manifest


def collect_manuscript(target: Path, *, max_chars: int = 120_000) -> tuple[str, str, list[str]]:
    with tempfile.TemporaryDirectory(prefix="rds_col_") as td:
        m = prepare_blank_bundle(target, out_dir=Path(td), dpi=72)
        text = Path(m["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        return (text[:max_chars] + "\n\n[TRUNCATED]" if len(text) > max_chars else text), str(m["manuscript_sha256"]), list(m["source_files"])


def can_reuse_related_work(target: Path, prev_summary_path: Path) -> dict[str, Any]:
    text, sha, _ = collect_manuscript(target)
    cur_rw = related_work_sha(text)
    if not prev_summary_path.is_file():
        return {"reusable": False, "reason": "missing_prev_summary", "current_rw_sha": cur_rw, "current_sha": sha}
    prev = _fs.read_json_safe(prev_summary_path)
    if not isinstance(prev, dict):
        return {"reusable": False, "reason": "invalid_prev_summary", "current_rw_sha": cur_rw, "current_sha": sha}
    prev_rw = str(prev.get("rw_sha256") or "")
    return {"reusable": bool(prev_rw and prev_rw == cur_rw), "current_rw_sha": cur_rw, "prev_rw_sha": prev_rw, "current_sha": sha}


def extract_pitch_excerpt(text: str, *, max_chars: int = 9000) -> str:
    m = re.search(r"\\section\*?\{(?:Related|Background|Preliminar|Method|Setup|Approach)", text, re.I)
    return (text[: m.start()] if (m and m.start() > 600) else text[:max_chars])[:max_chars].strip()


def infer_archetype(text: str) -> str:
    head = (text or "")[:10000]
    m_hits, d_hits = len(_METHOD_ARCH_RE.findall(head)), len(_DISCOVERY_ARCH_RE.findall(head))
    return "method" if m_hits > d_hits else ("discovery" if d_hits > m_hits else "hybrid")


def check_cross_family_lineage(primary_model: str, cross_model: str) -> tuple[str, str, bool, str | None]:
    l1 = _profile.model_lineage(primary_model, skill="paper-write")
    l2 = _profile.model_lineage(cross_model, skill="paper-write")
    indep = bool(l1 and l2 and l1 != l2)
    warn = None if indep else f"WARNING: cross-family lineage ({primary_model}:{l1 or 'unknown'} vs {cross_model}:{l2 or 'unknown'}) not confirmed distinct."
    return l1, l2, indep, warn


def call_reviewer_text(
    prompt: str, *, cwd: Path, model: str, effort: str = "high", out_file: Path,
    timeout: int = DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = UNSET_IDLE_TIMEOUT,
    runner: Any = None, pure_reasoning: bool = False,
) -> tuple[bool, str, str]:
    eff_runner = subprocess.run if runner is None else runner
    backend = detect_provider_backend()
    try:
        out_file.unlink(missing_ok=True)
    except OSError as exc:
        return False, f"cannot clear stale output file {out_file.name}: {exc}", model
    if backend == "openai-http" and (cwd / "pages").is_dir() and any((cwd / "pages").glob("page-*.png")):
        print("WARNING: openai-http backend is text-only; staged page PNGs were NOT visually inspected.", file=sys.stderr)
    cmd = _exec_mod().build_codex_exec_cmd(
        cwd=cwd, model=model, effort=effort, sandbox="read-only", out_file=out_file,
        ephemeral=True, backend=backend, pure_reasoning=pure_reasoning,
    )
    win_kw = {"creationflags": _fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = _exec_mod().run_agent_exec(
            cmd, prompt=prompt, cwd=cwd, model=model, effort=effort, sandbox="read-only",
            out_file=out_file, timeout=timeout, idle_timeout=(_exec_mod().UNSET_IDLE_TIMEOUT if idle_timeout is UNSET_IDLE_TIMEOUT else idle_timeout), runner=eff_runner,
            backend=backend, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), **win_kw,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}", model
    actual_mdl = str(getattr(proc, "actual_model", "") or model)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400], actual_mdl
    txt = out_file.read_text(encoding="utf-8-sig", errors="replace") if out_file.is_file() else (proc.stdout or "")
    return True, txt, actual_mdl


def call_reviewer_json(
    prompt: str, *, cwd: Path, model: str, effort: str = "high", out_file: Path,
    timeout: int = DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = UNSET_IDLE_TIMEOUT,
    retries: int = 1, pure_reasoning: bool = False, runner: Any = None,
    llm_caller: Callable[..., tuple[bool, dict[str, Any] | None, str, str, str]] | None = None,
    validator: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
) -> tuple[bool, dict[str, Any] | None, str, str, str]:
    """Single JSON-calling gateway backed by `rds.compute.exec.call_isolated_llm_json` + TeX-aware repair."""
    eff_idle = _exec_mod().UNSET_IDLE_TIMEOUT if idle_timeout is UNSET_IDLE_TIMEOUT else idle_timeout
    if llm_caller is not None:
        return llm_caller(
            prompt, cwd=cwd, model=model, effort=effort, out_file=out_file, timeout=timeout,
            idle_timeout=eff_idle, retries=retries, pure_reasoning=pure_reasoning,
            runner=runner, validator=validator,
        )
    ok, parsed, raw, actual_mdl, diag = _exec_mod().call_isolated_llm_json(
        prompt, cwd=cwd, model=model, effort=effort, out_file=out_file, timeout=timeout,
        idle_timeout=eff_idle, retries=retries, pure_reasoning=pure_reasoning,
        runner=runner, validator=validator,
    )
    if not ok and raw:
        repaired = extract_json_payload(raw)
        if repaired is not None:
            if validator is None:
                return True, repaired, raw, actual_mdl, "recovered_via_tex_json_repair"
            v_ok, _ = validator(repaired)
            if v_ok:
                return True, repaired, raw, actual_mdl, "recovered_via_tex_json_repair"
    if ok and isinstance(diag, str) and diag.startswith("recovered_on_retry("):
        diag = "recovered_on_retry"
    return ok, parsed, raw, actual_mdl, diag


def format_outline_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    comp_s = "" if payload.get("complete", payload.get("ok", True)) else " INCOMPLETE"
    ro, cm = payload.get("reverse_outline") or [], payload.get("claim_evidence_matrix") or []
    ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
    fr = payload.get("front_read") if isinstance(payload.get("front_read"), dict) else {}
    f_blk, f_ev = int(payload.get("front_blocking_count") or 0), int(payload.get("front_eviction_count") or 0)
    ch_drop = int((fr.get("challenge") or {}).get("dropped_count") or 0) if isinstance(fr.get("challenge"), dict) else 0
    f_hdr = f" front_block={f_blk} front_evict={f_ev}" + (f" chal_drop={ch_drop}" if ch_drop else "") if fr else ""
    lines = [
        f"OUTLINE_DIGEST [{ok_lbl}{comp_s}] paras={len(ro)} flagged={payload.get('flagged_paragraphs', 0)} "
        f"claims={len(cm)} drifted={payload.get('drifted_claim_count', 0)} "
        f"unsupported={payload.get('unsupported_claim_count', 0)} prior_art={payload.get('prior_art_count', 0)}{f_hdr}"
    ]
    if ca.get("drifted_claim_ids"):
        lines.append(f"  CLAIM_DRIFT: {ca['drifted_claim_ids']}")
    if ca.get("missing_claim_ids"):
        lines.append(f"  CLAIMS_OMITTED: {ca['missing_claim_ids']}")
    if int(payload.get("lock_breach_count") or 0) > 0:
        lines.append(f"  LOCK_BREACH={int(payload['lock_breach_count'])}")
    ov = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else {}
    if ov.get("top_structural_defect"):
        lines.append(f"  TOP_DEFECT: {str(ov['top_structural_defect'])[:150]}")
    if ov.get("laundering_risk") in ("medium", "high"):
        lines.append(f"  LAUNDERING_RISK={ov['laundering_risk']} (polished text hides evidence/qualifier gap)")
    fv = fr.get("verdict") if isinstance(fr.get("verdict"), dict) else {}
    if fv.get("zip_archive_risk") in ("medium", "high"):
        lines.append(f"  FRONT_ZIP_RISK={fv['zip_archive_risk']}: {str(fv.get('top_front_friction') or '')[:120]}")
    for u in (fr.get("undefined_forward_refs") or [])[:2]:
        lines.append(f"  [FRONT/undef/{u.get('impact', 'block')}] {u.get('location', '?')}: {u.get('quote', '')[:50]} — {u.get('why_confusing', '')[:65]}")
    for e in (fr.get("page1_evictions") or [])[:2]:
        lines.append(f"  [FRONT/evict->{e.get('evict_to', 'method')}] {e.get('location', '?')}: {e.get('quote', '')[:60]}")
    for row in [r for r in ro if isinstance(r, dict) and r.get("flag") != "ok"][:4]:
        lines.append(f"  [OUTLINE/{row['flag']}] {row['section']}§P{row['para']}: {row['actual_argument'][:90]} -> {row['bridge_to_next'][:40]}")
    for crow in (ca.get("unsupported_claims") or [])[:3]:
        lines.append(f"  [CLAIM/{crow['verdict']}/{crow['grounding']}] {crow['claim_id']} ({crow['location']}): {crow['proposition'][:90]}")
    footer = f"FULL_REPORT: {out_dir}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"


def format_review_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    mode = one_line(payload.get("mode") or ("compare" if payload.get("verdict") else "review"), 32)
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    if mode == "outline":
        return format_outline_compact(payload, out_dir=out_dir)
    if mode == "pitch":
        p = payload.get("pitch") if isinstance(payload.get("pitch"), dict) else {}
        lines = [f"PITCH_DIGEST [{ok_lbl}] ready_to_draft={one_line(p.get('ready_to_draft', 'dry_run' if payload.get('dry_run') else '?'), 16)}"]
        if payload.get("schema_error"):
            lines.append(f"  schema_error: {one_line(payload['schema_error'], 160)}")
        for k in ("open_problem", "why_prior_fail", "one_change"):
            if p.get(k):
                lines.append(f"  {k}: {one_line(p[k], 140)}")
        lines.extend(f"  [bookkeeping] {one_line(x, 130)}" for x in as_list(p.get("lab_bookkeeping"))[:5])
    elif mode == "reader":
        st_f, st_b = payload.get("front") or {}, payload.get("body") or {}
        fams, rplan, uprov = as_list(payload.get("defect_families")), as_list(payload.get("rewrite_plan")), as_list(payload.get("unresolved_provenance"))
        lines = [
            f"READER_DIGEST [{ok_lbl}{'' if payload.get('complete', payload.get('ok', True)) else ' INCOMPLETE'}] "
            f"model={one_line(payload.get('model') or '?', 28)} blocking={one_line(payload.get('blocking_count', 0), 8)} "
            f"stalls={one_line(payload.get('stall_count', 0), 8)}{f' families={len(fams)}' if fams else ''} "
            f"(front={'ok' if st_f.get('ok') else 'err'} body={'ok' if st_b.get('ok') else 'err'})"
        ]
        la = payload.get("ledger_audit") if isinstance(payload.get("ledger_audit"), dict) else {}
        if int(payload.get("regressed_count") or 0) > 0:
            lines.append(f"  REGRESSIONS={int(payload['regressed_count'])} {la.get('regressed_ids') or []}")
        if int(payload.get("lock_breach_count") or 0) > 0:
            lines.append(f"  LOCK_BREACH={int(payload['lock_breach_count'])} {la.get('violated_lock_ids') or []}")
        if la.get("missing_ledger_ids") or la.get("missing_lock_ids"):
            lines.append(f"  LEDGER_OMITTED: issues={la.get('missing_ledger_ids') or []} locks={la.get('missing_lock_ids') or []}")
        ca = payload.get("claim_audit") if isinstance(payload.get("claim_audit"), dict) else {}
        if int(payload.get("drifted_claim_count") or 0) > 0:
            lines.append(f"  CLAIM_DRIFT={int(payload['drifted_claim_count'])} {ca.get('drifted_claim_ids') or []}")
        gv = (payload.get("global_editor") or {}).get("verdict") if isinstance(payload.get("global_editor"), dict) else {}
        if isinstance(gv, dict) and gv.get("patch_scar_level") in ("medium", "high"):
            lines.append(f"  PATCH_SCARS={gv['patch_scar_level']} | {one_line(gv.get('proportion_note') or gv.get('narrative_spine') or '', 140)}")
        fv = st_f.get("verdict") if isinstance(st_f.get("verdict"), dict) else {}
        if fv.get("feels_like_lab_report"):
            lines.append("  ALERT: feels_like_lab_report=True — rewrite Abstract/Intro around plain human tension")
        if fv.get("top_human_friction"):
            lines.append(f"  FRONT_GAP: {one_line(fv['top_human_friction'], 180)}")
        bv = st_b.get("verdict") if isinstance(st_b.get("verdict"), dict) else {}
        if bv.get("biggest_body_gap"):
            lines.append(f"  BODY_GAP: {one_line(bv['biggest_body_gap'], 180)}")
        for item in [x for x in rplan[:6] if isinstance(x, dict)]:
            sec_s, f_lbl = one_line(item.get("section") or "?", 26), ", ".join(one_line(x, 32) for x in as_list(item.get("families"))[:3])
            tgt_s = one_line(item.get("target_scope") or "", 30)
            cnt_s = one_line(item.get("finding_count", "?"), 4)
            act_s = one_line(item.get("action") or "rewrite_paragraph", 18)
            sfx = f" ({tgt_s})" if tgt_s else ""
            lines.append(f"  [{sec_s:22s}] {cnt_s} -> {f_lbl or 'findings'} -> {act_s}{sfx}")
        if not rplan:
            ordered = sorted(
                [x for x in as_list(payload.get("stalls")) if isinstance(x, dict)],
                key=lambda x: (
                    0 if x.get("severity") == "blocking" else 1,
                    0 if x.get("stage") == "front" else 1,
                    int(x.get("order") or 99),
                ),
            )
            for st in ordered[:6]:
                tag = (
                    f"{one_line(st.get('severity') or 'confusing', 10)}/"
                    f"{one_line(st.get('stage') or '?', 6)}/"
                    f"{one_line(st.get('check') or '?', 22)}"
                )
                loc_s = one_line(st.get("location") or "-", 28)
                lines.append(f"  [{tag}] {loc_s}: {one_line(st.get('human_question') or '', 120)}")
        if uprov:
            lines.append(f"  UNRESOLVED_PROVENANCE ({len(uprov)}): " + ", ".join(one_line(u.get("item") or "?", 42) for u in uprov[:4] if isinstance(u, dict)))
    else:
        sb = payload.get("scoreboard") if isinstance(payload.get("scoreboard"), dict) else {}
        tri = payload.get("triage") if isinstance(payload.get("triage"), dict) else {}
        subs = payload["subscores"] if isinstance(payload.get("subscores"), dict) else {k: sb[k] for k in ("method", "novelty", "exposition") if k in sb}
        overall = payload.get("consensus_score_6", sb.get("overall_score_6", payload.get("overall_score_6", "?")))
        hstop = one_line(payload.get("hard_stop"), 32) if payload.get("hard_stop") else ""
        hdr = f"REVIEW_DIGEST [{'STOP' if hstop else ok_lbl}] mode={mode} tier={one_line(payload.get('tier') or sb.get('current_tier') or 'all', 24)}"
        if payload.get("review_round") is not None:
            hdr += f" round={one_line(payload['review_round'], 12)}"
        if hstop:
            hdr += f" hard_stop={hstop}"
        elif mode in ("review", "freeze"):
            if payload.get("scoring_mode") == "formative":
                hdr += f" (formative/no-score) prior_art={one_line(payload.get('prior_art_count', 0), 6)}"
            else:
                m_s = one_line(subs.get("method", "?"), 12)
                n_s = one_line(subs.get("novelty", "?"), 12)
                e_s = one_line(subs.get("exposition", "?"), 12)
                hdr += f" overall={one_line(overall, 12)}/6 (method={m_s} novelty={n_s} exposition={e_s})"
        elif mode == "compare":
            hdr += f" verdict={one_line(payload.get('verdict', '?'), 40)}"
        elif "code-audit" in mode:
            hdr += f" clean={one_line(payload.get('clean', '?'), 12)} blocking={one_line(payload.get('blocking_count', 0), 12)}"
        elif mode == "closeread":
            frz = "dry_run" if payload.get("dry_run") else payload.get("freeze_allowed", "?")
            sa = one_line(payload.get("sections_audited", "?"), 8)
            ts = one_line(payload.get("total_sections", "?"), 8)
            md = one_line(payload.get("total_micro_defects", 0), 8)
            hdr += f" sections={sa}/{ts} micro_defects={md} freeze={one_line(frz, 8)}"
        lines = [hdr]
        pacc = tri.get("patch_accumulation") if isinstance(tri.get("patch_accumulation"), dict) else {}
        stall = tri.get("same_claim_stall") if isinstance(tri.get("same_claim_stall"), dict) else {}
        meta = [f"{k}={one_line(v, 48)}" for k, v in (
            ("hard_stop", hstop or None), ("recommended_track", payload.get("recommended_track") or tri.get("recommended_track")),
            ("ai_slop_risk", tri.get("ai_slop_risk") or payload.get("ai_slop_risk")),
            ("escalation", sb.get("escalation_needed") if sb.get("escalation_needed") not in (None, "", "none") else None),
            ("patch_alert", "STOP_PATCHING" if pacc.get("triggered") else None),
        ) if v not in (None, "")]
        if meta:
            lines.append("GATES " + " ".join(meta))
        if payload.get("message"):
            lines.append(f"  ACTION: {one_line(payload['message'], 220)}")
        if pacc.get("triggered") or stall.get("same_claim_stall"):
            lines.append(f"  STRATEGIC STOP: {one_line(pacc.get('advice') or stall.get('advice') or 'run rds review --mode advisor', 180)}")
        esc_r = as_list(sb.get("escalation_reasons")) or as_list(tri.get("escalation_reasons"))
        if esc_r:
            lines.append(f"  ESCALATION: {one_line(esc_r[0], 180)}")
        for am in as_list(tri.get("amplify_moves"))[:2]:
            if isinstance(am, dict) and am.get("action"):
                lines.append(f"  ELEVATE [{one_line(am.get('lever') or 'move', 16)}]: {one_line(am.get('action'), 140)}")
        raw_blk = (
            as_list(tri.get("evidence_blockers")) + as_list(tri.get("prose_blockers"))
            or as_list(payload.get("issues"))
            or as_list(payload.get("defects"))
            or as_list(payload.get("blockers"))
        )
        for it in raw_blk[:5]:
            if isinstance(it, dict):
                dst = norm_destination(it.get("destination"))
                raw_sq = it.get("search_quote")
                sq = max((ln.strip() for ln in raw_sq.splitlines() if ln.strip()), key=len, default="")[:56] if isinstance(raw_sq, str) else ""
                dst_s = f" -> {dst}" if dst else ""
                sq_s = f' [Search: "{sq}"]' if sq else ""
                sev_s = one_line(it.get("severity") or "major", 16)
                knd_s = one_line(it.get("kind") or it.get("fix_type") or "review", 20)
                loc_s = one_line(it.get("location") or it.get("where") or "-", 48)
                iss_s = one_line(it.get("issue") or it.get("summary") or "", 95)
                lines.append(f"  [{sev_s}/{knd_s}{dst_s}] {loc_s}: {iss_s}{sq_s}")
            else:
                lines.append(f"  - {one_line(it, 130)}")
        if len(raw_blk) > 5:
            lines.append(f"  ... +{len(raw_blk) - 5} more item(s) in full report")
    footer = f"FULL_REPORT: {one_line(out_dir)}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"
