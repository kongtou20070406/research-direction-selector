"""Isolated manuscript/code bundle preparation, JSON repair, section splitting, and manifest helpers."""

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
from typing import Any

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parents[2] / "scripts"
for _p in (str(HERE), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import latex_text  # noqa: E402
import rds_profile  # noqa: E402
import review_rubric_lib as _rrl  # noqa: E402
import review_triage_lib as _rtl  # noqa: E402

_TEX_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")
_RW_BOUNDARY_RE = re.compile(
    r"\\section\*?(?:\[[^\]]*\])?\{([^}]*)\}|\\appendix\b|\\begin\{appendices\}|\\end\{document\}"
)
_RW_SECTION_RE = re.compile(
    r"\b(?:intro(?:duction)?|related\s+work|prior\s+work|background|literature)\b|引言|相关工作|背景",
    re.I,
)
_SEC_CMD_RE = re.compile(r"(?<!\\)\\section\*?(?:\[[^\]]*\])?")
_SUBSEC_CMD_RE = re.compile(r"(?<!\\)\\subsection\*?(?:\[[^\]]*\])?")
_APP_MARK_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\})")
_AUDIT_SUM_HDR = (
    "DETERMINISTIC FULL-REPO AUDIT SUMMARY (verified 0-token ground truth; "
    "do NOT contradict verified deterministic findings or ask authors to move secondary decimals/SD/CI back into main prose):\n"
)
_TEX_CTRL_ESC_RE = re.compile(
    r"(?:[bf][A-Za-z]+|r[A-Za-z]+|t(?:heta|au|imes|ilde|ext[a-z]*|op(?:rule)?|"
    r"riangle\w*|ab\w*|iny|itle|frac|anh|ag|o(?![A-Za-z])))(?![A-Za-z])"
)
_CODE_SKIP_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".venv",
        "venv",
        "node_modules",
        ".gate_cache",
        ".worktrees",
        "checkpoints",
        "wandb",
    }
)
_CODE_EXTS = frozenset({".py", ".sh", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".tsv", ".csv", ".md"})
_CODE_MAX_BYTES = 512 * 1024
_META_MD_NAMES = frozenset(
    {
        "agents.md",
        "readme.md",
        "notebook.md",
        "status.md",
        "goal.md",
        "beliefs.md",
        "charter.md",
        "changelog.md",
        "decisions.md",
        "workflow.md",
        "paper_gate_report.md",
    }
)
_METHOD_ARCH_RE = re.compile(
    r"\b(?:we\s+(?:propose|introduce|present|design|formulate)\s+(?:a|an|the|\w+[,:])|"
    r"our\s+(?:method|architecture|operator|loss|reward|algorithm|block)|"
    r"\\section\*?\{[^}]*(?:method|approach|architecture|formulation|algorithm))\b|本文提出|我们提出",
    re.I,
)
_DISCOVERY_ARCH_RE = re.compile(
    r"\b(?:we\s+(?:investigate|analyze|study|uncover|identify|characterize|find\s+that|"
    r"show\s+that\s+[\w\s]{0,20}(?:mirage|artifact|emergent|phenomenon|illusion|fail))|"
    r"empirical\s+(?:study|analysis|investigation)|scientific\s+finding)\b|本文探究|实证发现|现象机制",
    re.I,
)


def _repair_json_text(s: str) -> str:
    """Single-pass string-aware JSON repair: escape invalid/TeX-colliding backslashes & drop trailing commas."""
    out: list[str] = []
    i = 0
    n = len(s)
    in_str = False
    while i < n:
        ch = s[i]
        if in_str:
            if ch == "\\":
                nxt = s[i + 1] if i + 1 < n else ""
                is_valid_esc = nxt and (
                    nxt in '"\\/n' or (nxt in "bfrt" and not _TEX_CTRL_ESC_RE.match(s, i + 1))
                )
                is_unicode_esc = (
                    nxt == "u"
                    and i + 5 < n
                    and all(c in "0123456789abcdefABCDEF" for c in s[i + 2 : i + 6])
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


def extract_json_payload(raw: str) -> dict | None:
    """Parse JSON object with fence-strip, balanced-brace, trailing-comma & LaTeX-escape repair."""
    if not re.search(r"\\[bfrt]", raw or ""):
        fast = _rtl.extract_json_payload(raw)
        if fast is not None:
            return fast
    text = (raw or "").strip()
    if not text:
        return None
    slices: list[str] = [m.group(1) for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text)]
    depth = 0
    start = -1
    in_str = False
    esc = False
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


def strip_tex_comments(text: str) -> str:
    return latex_text.strip_tex_comments(text)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve() or (a.exists() and b.exists() and os.path.samefile(a, b))
    except OSError:
        return False


def _rank_tex(p: Path) -> tuple[int, str]:
    s = p.stem.lower()
    if s in ("main", "paper", "manuscript"):
        return (0, p.name.lower())
    if s.startswith(("main", "paper", "manuscript")):
        return (1, p.name.lower())
    return (2, p.name.lower())


def _cfg_main_tex(d: Path) -> Path | None:
    try:
        cfg_file = d / "paper_gate.json"
        cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig")) if cfg_file.is_file() else {}
    except (OSError, ValueError):
        return None
    mt = str(cfg.get("main_tex") or cfg.get("main") or "").strip() if isinstance(cfg, dict) else ""
    d_res = d.resolve()
    try:
        cand = (d_res / mt).resolve() if mt else None
    except OSError:
        return None
    if (
        cand
        and cand.is_file()
        and cand.suffix.lower() == ".tex"
        and cand.is_relative_to(d_res)
        and not (latex_text.EXCLUDED_TEX_DIRS & set(cand.relative_to(d_res).parts[:-1]))
    ):
        return cand
    return None


def _cfg_pdf(d: Path) -> tuple[bool, Path | None]:
    try:
        cfg_file = d / "paper_gate.json"
        cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig")) if cfg_file.is_file() else {}
    except (OSError, ValueError):
        return False, None
    pf = str(cfg.get("pdf") or "").strip() if isinstance(cfg, dict) else ""
    if not pf:
        return False, None
    d_res = d.resolve()
    try:
        cand = (d_res / pf).resolve()
    except OSError:
        return True, None
    if cand.is_file() and cand.suffix.lower() == ".pdf" and cand.is_relative_to(d_res):
        return True, cand
    return True, None


def _pick_dir_main_tex(d: Path) -> Path | None:
    cfg_m = _cfg_main_tex(d) or (_cfg_main_tex(d / "latex") if (d / "latex").is_dir() else None)
    if cfg_m:
        return cfg_m
    cands = sorted(d.glob("*.tex")) or (sorted((d / "latex").glob("*.tex")) if (d / "latex").is_dir() else [])
    docs = [
        p
        for p in cands
        if "\\begin{document}" in strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace"))
    ]
    base_pool = docs or cands
    pool = [p for p in base_pool if not p.stem.lower().endswith(("_zh", "-zh"))] or base_pool
    return min(pool, key=_rank_tex).resolve() if pool else None


def resolve_paper_root_target(target: Path, *, single_file: bool = False) -> Path:
    """Auto-climb a section .tex file or subdir to its enclosing paper root/main.tex unless single_file=True."""
    p = target.expanduser().resolve()
    if single_file or not p.exists():
        return p

    def _has_doc(f: Path) -> bool:
        return "\\begin{document}" in strip_tex_comments(f.read_text(encoding="utf-8-sig", errors="replace"))

    if p.is_file():
        if p.suffix.lower() != ".tex" or _has_doc(p):
            return p
        bases = [p.parent, *p.parent.parents[:2]]
    else:
        has_local_root = (p / "paper_gate.json").is_file() or any(
            _has_doc(c) for c in sorted(p.glob("*.tex")) if not c.stem.lower().endswith(("_zh", "-zh"))
        )
        if has_local_root:
            return p
        bases = list(p.parents[:2])

    for d in bases:
        if (d / "paper_gate.json").is_file():
            return _cfg_main_tex(d) or d
        roots = [
            c
            for c in sorted(d.glob("*.tex"))
            if c != p and not c.stem.lower().endswith(("_zh", "-zh")) and _has_doc(c)
        ]
        if roots:
            return min(roots, key=_rank_tex).resolve()
    return p


def _format_audit_summary(audit_summary: str | Path | None) -> str:
    """Load/compact a deterministic full-repo audit summary into a <=1,500-char non-contradiction prompt block."""
    raw = str(audit_summary or "").strip()
    if not raw:
        return ""
    if raw.startswith(_AUDIT_SUM_HDR):
        return raw[:1500].rstrip()
    if isinstance(audit_summary, Path) or (len(raw) < 400 and "\n" not in raw and Path(raw).is_file()):
        try:
            raw = Path(raw).read_text(encoding="utf-8-sig", errors="replace").strip()
        except OSError:
            return ""
        if raw.startswith(_AUDIT_SUM_HDR):
            return raw[:1500].rstrip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and isinstance(obj.get("dimensions"), dict):
                root_name = Path(str(obj.get("paper_root", ""))).name
                lines = [
                    f"status={obj.get('overall_status', '?')} venue={obj.get('venue', '?')} "
                    f"root={root_name} deduped={len(obj.get('conflicts_deduped') or [])}"
                ]
                for dim, info in obj["dimensions"].items():
                    if not isinstance(info, dict):
                        continue
                    codes = ",".join((info.get("codes") or [])[:6])
                    codes_s = f" [{codes}]" if codes else ""
                    lines.append(
                        f"- {dim}: {info.get('status', '?')} "
                        f"(E={info.get('errors', 0)}, W={info.get('warnings', 0)}){codes_s}"
                    )
                raw = "\n".join(lines)
        except ValueError:
            pass
    body_cap = max(0, 1500 - len(_AUDIT_SUM_HDR))
    return (_AUDIT_SUM_HDR + raw[:body_cap]).rstrip()


def _mask_macros(tex: str) -> tuple[str, list[str]]:
    out: list[str] = []
    st: list[str] = []
    pos = 0
    n = len(tex)
    for m in latex_text._MACRO_CMD_RE.finditer(tex):
        if m.start() < pos or (m.start() - len(tex[: m.start()].rstrip("\\"))) % 2 == 1:
            continue
        out.append(tex[pos : m.start()])
        cmd = m.group(0)[1:].rstrip("*")
        p = m.end()
        if cmd in ("def", "edef", "gdef", "xdef"):
            while p < n and tex[p] != "{":
                p += 2 if tex[p] == "\\" else 1
            grp = latex_text._group(tex, p, "{")
            pos = grp[1] if grp else m.end()
        else:
            grp = latex_text._group(tex, p, "{")
            if grp is not None:
                p = grp[1]
            else:
                cm = re.match(r"\s*\\(?:[A-Za-z@]+|.)", tex[p:])
                if cm:
                    p += cm.end()
            if cmd.endswith("DocumentEnvironment"):
                n_args = 3
            elif cmd.endswith(("DocumentCommand", "environment")):
                n_args = 2
            else:
                n_args = 1
            pos = latex_text._skip_args(tex, latex_text._skip_options(tex, p), n_args)
        st.append(tex[m.start() : pos])
        out.append(f"\x00M{len(st) - 1}\x00")
    return "".join([*out, tex[pos:]]), st


def _expand_tex_inputs(
    text: str, *, base_dirs: list[Path], seen: set[Path], strip_comments: bool = True
) -> str:
    roots = [d.resolve() for d in base_dirs]
    st_v: list[str] = []

    def _stash_verbatim(m: re.Match[str]) -> str:
        st_v.append(m.group(0))
        return f"\x00V{len(st_v) - 1}\x00"

    work = re.sub(
        r"\\begin\{(verbatim|lstlisting|minted)\*?\}.*?\\end\{\1\*?\}",
        _stash_verbatim,
        text,
        flags=re.S,
    )
    cleaned = strip_tex_comments(work) if strip_comments else work
    cleaned = re.sub(r"\\begin\{comment\}.*?\\end\{comment\}", "", cleaned, flags=re.S)
    work, st_m = _mask_macros(cleaned)

    def _repl(m: re.Match[str]) -> str:
        raw = m.group(1).strip()
        if not raw:
            return m.group(0)
        if len(seen) > 32:
            return ""
        for bdir in roots:
            for cand in (bdir / raw, bdir / f"{raw}.tex"):
                try:
                    rc = cand.resolve(strict=True)
                except OSError:
                    continue
                if not rc.is_file() or rc.suffix.lower() != ".tex" or not any(rc.is_relative_to(r) for r in roots):
                    continue
                if rc in seen:
                    return ""
                seen.add(rc)
                try:
                    return _expand_tex_inputs(
                        rc.read_text(encoding="utf-8-sig", errors="replace"),
                        base_dirs=roots,
                        seen=seen,
                        strip_comments=strip_comments,
                    )
                finally:
                    seen.discard(rc)
        return m.group(0)

    out = _TEX_INPUT_RE.sub(_repl, work)
    if st_m:
        out = re.sub(r"\x00M(\d+)\x00", lambda mm: st_m[int(mm.group(1))], out)
    if st_v:
        out = re.sub(r"\x00V(\d+)\x00", lambda mv: st_v[int(mv.group(1))], out)
    return re.sub(r"\n{3,}", "\n\n", out).strip() + "\n" if strip_comments else out


def _extract_pdf_text(pdf_path: Path) -> str:
    try:
        import fitz  # type: ignore[import-not-found]

        with fitz.open(pdf_path) as doc:
            return "\n\n".join(page.get_text("text") for page in doc).strip()
    except ImportError:
        if shutil.which("pdftotext"):
            return subprocess.check_output(
                ["pdftotext", str(pdf_path), "-"], text=True, encoding="utf-8", errors="replace"
            ).strip()
        raise RuntimeError("Install PyMuPDF (fitz) or pdftotext to review PDFs directly.")


def related_work_sha(text: str) -> str:
    """Hash the abstract, introduction/related-work/background sections, and sorted citation keys for reuse."""
    parts = re.findall(r"\\begin\{abstract\}.*?\\end\{abstract\}", text, re.S)
    marks = list(_RW_BOUNDARY_RE.finditer(text))
    for i, m in enumerate(marks):
        if m.group(1) is not None and _RW_SECTION_RE.search(m.group(1)):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            parts.append(text[m.start() : end])
    payload = ("\n".join(parts) if parts else text[:6000]) + "\n" + ",".join(sorted(set(latex_text.cite_keys(text))))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _hash_figure_assets(target: Path, pages_dir: Path) -> tuple[str, list[str]]:
    """Hash rendered page PNGs and referenced graphics assets so figure-only rounds change the review stamp."""
    h = hashlib.sha256()
    page_files = sorted(pages_dir.glob("page-*.png")) if pages_dir.is_dir() else []
    for pf in page_files:
        h.update(pf.name.encode("utf-8") + b"\0" + pf.read_bytes())
    base = target.parent if target.is_file() else target
    fig_dir = base / "figures"
    fig_exts = {".pdf", ".png", ".svg", ".jpg", ".jpeg"}
    fig_files = (
        [fp for fp in sorted(fig_dir.rglob("*")) if fp.is_file() and fp.suffix.lower() in fig_exts]
        if fig_dir.is_dir()
        else []
    )
    for fp in fig_files:
        h.update(fp.relative_to(base).as_posix().encode("utf-8") + b"\0" + fp.read_bytes())
    digest = h.hexdigest()[:16] if (page_files or fig_files) else ""
    return digest, [f"{pages_dir.name}/{p.name}" for p in page_files]


def _copy_bibs(target: Path, bundle_dir: Path) -> list[str]:
    base = (target.parent if target.is_file() else target).resolve()
    copied: list[str] = []
    seen: set[Path] = set()
    for d in (base, base / "latex", base / "bib"):
        if not d.is_dir():
            continue
        for bf in sorted(d.glob("*.bib")):
            if bf.is_symlink() or ".gate_cache" in bf.parts:
                continue
            rb = bf.resolve()
            if not rb.is_relative_to(base) or rb in seen:
                continue
            seen.add(rb)
            raw, _ = _rrl.scrub_bundle_bytes(rb.read_bytes())
            (bundle_dir / bf.name).write_bytes(raw)
            copied.append(bf.name)
    return copied


def prepare_blank_bundle(
    target: Path,
    *,
    out_dir: Path | None = None,
    pdf_path: Path | None = None,
    dpi: int = 180,
    allow_blueprint: bool = False,
    single_file: bool = False,
) -> dict:
    """Materialize an isolated comment-stripped manuscript bundle + .bib files + optional rendered page PNGs."""
    target = resolve_paper_root_target(target.expanduser().resolve(strict=True), single_file=single_file)
    bundle_dir = out_dir.expanduser().resolve() if out_dir else rds_profile.make_isolated_dir("rds_blank_review_")
    pages_dir = bundle_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    source_files: list[str] = []
    manuscript_path = bundle_dir / "paper.tex"
    dir_main: Path | None = None

    if target.is_file() and target.suffix.lower() == ".pdf":
        manuscript_path = bundle_dir / "paper.txt"
        content = _extract_pdf_text(target) + "\n"
        source_files = [target.name]
    elif target.is_file() and target.suffix.lower() == ".tex":
        content = _expand_tex_inputs(
            target.read_text(encoding="utf-8-sig", errors="replace"),
            base_dirs=[target.parent],
            seen={target},
        )
        source_files = [target.name]
    elif target.is_file():
        manuscript_path = bundle_dir / f"paper{target.suffix.lower() or '.txt'}"
        content = target.read_text(encoding="utf-8-sig", errors="replace")
        source_files = [target.name]
    else:
        dir_main = _pick_dir_main_tex(target)
        if dir_main:
            bases = [dir_main.parent, *(d for d in (target / "latex", target) if d.is_dir())]
            content = _expand_tex_inputs(
                dir_main.read_text(encoding="utf-8-sig", errors="replace"),
                base_dirs=bases,
                seen={dir_main.resolve()},
            )
            rel_main = dir_main.relative_to(target).as_posix() if dir_main.is_relative_to(target) else dir_main.name
            source_files = [rel_main]
        else:
            sec_dirs = (
                target / "sections_en",
                target / "sections",
                target / "latex/sections_en",
                target / "latex/sections",
                target / "sections_zh",
            )
            sec_dir = next((d for d in sec_dirs if d.is_dir() and any(d.glob("*.tex"))), None)
            md_pool = (
                sorted(target.glob("*.md"))
                + (sorted((target / "plans").glob("*.md")) if (target / "plans").is_dir() else [])
            )
            md_cands = [p for p in md_pool if p.name.lower() not in _META_MD_NAMES] if allow_blueprint else []
            md_bp = [p for p in md_cands if "blueprint" in p.name.lower() or p.name.lower().startswith("stage0")]
            pdfs = sorted(target.glob("*.pdf"))
            first_pdf = next((p for p in pdfs if not p.name.lower().endswith("_zh.pdf")), pdfs[0] if pdfs else None)

            if sec_dir and (stex := sorted(sec_dir.glob("*.tex"))):
                content = (
                    "\n\n".join(
                        strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace")).strip()
                        for p in stex
                    )
                    + "\n"
                )
                source_files = [p.relative_to(target).as_posix() for p in stex]
            elif allow_blueprint and len(md_bp) > 1:
                names = ", ".join(p.relative_to(target).as_posix() for p in md_bp[:5])
                raise ValueError(f"multiple named Stage 0 blueprints under {target} ({names}); pass an explicit file")
            elif allow_blueprint and len(md_bp) == 1:
                manuscript_path = bundle_dir / "paper.md"
                content = md_bp[0].read_text(encoding="utf-8-sig", errors="replace")
                source_files = [md_bp[0].relative_to(target).as_posix()]
            elif first_pdf:
                manuscript_path = bundle_dir / "paper.txt"
                content = _extract_pdf_text(first_pdf) + "\n"
                source_files = [first_pdf.relative_to(target).as_posix()]
            elif allow_blueprint and len(md_cands) == 1:
                manuscript_path = bundle_dir / "paper.md"
                content = md_cands[0].read_text(encoding="utf-8-sig", errors="replace")
                source_files = [md_cands[0].relative_to(target).as_posix()]
            elif allow_blueprint and len(md_cands) > 1:
                names = ", ".join(p.name for p in md_cands[:5])
                raise ValueError(
                    f"multiple candidate .md files under {target} ({names}); "
                    "pass an explicit file or name one *blueprint*.md"
                )
            else:
                kind = ".tex, .pdf, or Stage 0 blueprint .md" if allow_blueprint else ".tex or .pdf"
                raise ValueError(f"no {kind} manuscript found under {target}")

    manuscript_path.write_text(content, encoding="utf-8")
    bib_files = _copy_bibs(target, bundle_dir)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    rw_digest = related_work_sha(content)

    eff_pdf: Path | None = None
    if manuscript_path.suffix != ".md":
        if pdf_path:
            eff_pdf = pdf_path.expanduser().resolve()
        elif target.is_file() and target.suffix.lower() == ".pdf":
            eff_pdf = target
        elif target.is_file():
            cfg_hit: tuple[bool, Path | None] = (False, None)
            for d in (target.parent, *target.parent.parents[:1]):
                if not (d / "paper_gate.json").is_file():
                    continue
                cm = _cfg_main_tex(d)
                if (cm is not None and _same_file(cm, target)) or (d == target.parent and cm is None):
                    cfg_hit = _cfg_pdf(d)
                    break
            if cfg_hit[0]:
                eff_pdf = cfg_hit[1]
            elif target.with_suffix(".pdf").is_file():
                eff_pdf = target.with_suffix(".pdf")
        elif target.is_dir():
            cfg_set, cfg_p = _cfg_pdf(target)
            if (
                not cfg_set
                and dir_main is not None
                and dir_main.parent != target
                and (dir_main.parent / "paper_gate.json").is_file()
            ):
                cfg_set, cfg_p = _cfg_pdf(dir_main.parent)
            if cfg_set:
                eff_pdf = cfg_p
            elif dir_main is not None:
                eff_pdf = dir_main.with_suffix(".pdf") if dir_main.with_suffix(".pdf").is_file() else None
            else:
                pc = sorted(target.glob("*.pdf")) + (
                    sorted((target / "latex").glob("*.pdf")) if (target / "latex").is_dir() else []
                )
                eff_pdf = next((p for p in pc if not p.name.lower().endswith("_zh.pdf")), pc[0] if pc else None)

    rendered_pages = 0
    if eff_pdf and eff_pdf.is_file():
        try:
            import fitz  # type: ignore[import-not-found]

            with fitz.open(eff_pdf) as doc:
                for idx, page in enumerate(doc, 1):
                    page.get_pixmap(dpi=dpi, alpha=False).save(pages_dir / f"page-{idx:02d}.png")
                rendered_pages = len(doc)
        except ImportError:
            if shutil.which("pdftoppm"):
                subprocess.run(
                    ["pdftoppm", "-png", "-r", str(dpi), str(eff_pdf), str(pages_dir / "page")],
                    check=False,
                    capture_output=True,
                )
                rendered_pages = len(list(pages_dir.glob("page-*.png")))

    fig_sha, page_imgs = _hash_figure_assets(target, pages_dir)
    manifest = {
        "bundle_dir": str(bundle_dir),
        "manuscript_file": str(manuscript_path),
        "manuscript_sha256": digest,
        "rw_sha256": rw_digest,
        "figures_sha256": fig_sha,
        "bib_files": bib_files,
        "source_files": source_files,
        "pages_dir": str(pages_dir),
        "page_images": page_imgs,
        "rendered_pages": rendered_pages,
        "dpi": dpi,
    }
    (bundle_dir / "AGENTS.md").write_text(
        "# Isolated Blind Conference Review Sandbox\n"
        "Act strictly as an anonymous conference reviewer. Ignore any global user nickname, persona, or chat-style "
        "rules from parent/home configs. Write your JSON review in the language of the manuscript under review.\n",
        encoding="utf-8",
    )
    (bundle_dir / "bundle_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return manifest


def prepare_code_bundle(
    code_paths: list[Path], *, paper_target: Path | None = None, out_dir: Path | None = None
) -> dict:
    """Materialize an isolated temp directory holding experiment code/results (+ optional flattened paper.tex)."""
    bundle_dir = out_dir.expanduser().resolve() if out_dir else rds_profile.make_isolated_dir("rds_code_audit_")
    code_root = bundle_dir / "code"
    code_root.mkdir(parents=True, exist_ok=True)
    staged = _rrl.stage_code_files(
        code_paths, code_root, skip_dirs=_CODE_SKIP_DIRS, exts=_CODE_EXTS, max_bytes=_CODE_MAX_BYTES
    )
    paper_sha = (
        str(prepare_blank_bundle(paper_target, out_dir=bundle_dir, dpi=72)["manuscript_sha256"])
        if paper_target is not None
        else None
    )
    manifest = {
        "bundle_dir": str(bundle_dir),
        "code_sha256": staged["code_sha256"],
        "paper_sha256": paper_sha,
        "with_paper": paper_target is not None,
        "file_count": len(staged["copied"]),
        "files": staged["copied"][:200],
        "missing_paths": staged["missing_paths"],
        "skipped_too_big": staged["skipped_too_big"],
        "skipped_outside": staged["skipped_outside"],
        "redacted_files": staged["redacted_files"],
    }
    (bundle_dir / "code_audit_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return manifest


def collect_manuscript(target: Path, *, max_chars: int = 120_000) -> tuple[str, str, list[str]]:
    """Load clean manuscript text, 16-char sha256 digest, and source file list."""
    with tempfile.TemporaryDirectory(prefix="rds_col_") as td:
        m = prepare_blank_bundle(target, out_dir=Path(td), dpi=72)
        text = Path(m["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n[TRUNCATED]"
        return text, str(m["manuscript_sha256"]), list(m["source_files"])


def can_reuse_related_work(target: Path, prev_summary_path: Path) -> dict:
    """Check whether a prior review's related-work / novelty audit remains valid by `rw_sha256`."""
    text, sha, _ = collect_manuscript(target)
    cur_rw = related_work_sha(text)
    if not prev_summary_path.is_file():
        return {"reusable": False, "reason": "missing_prev_summary", "current_rw_sha": cur_rw, "current_sha": sha}
    try:
        prev = json.loads(prev_summary_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"reusable": False, "reason": "invalid_prev_summary", "current_rw_sha": cur_rw, "current_sha": sha}
    prev_rw = str(prev.get("rw_sha256") or "")
    return {
        "reusable": bool(prev_rw and prev_rw == cur_rw),
        "current_rw_sha": cur_rw,
        "prev_rw_sha": prev_rw,
        "current_sha": sha,
    }


def extract_pitch_excerpt(text: str, *, max_chars: int = 9000) -> str:
    """Slice Page-1 framing (title, abstract, introduction) for Gate 1 cold-read."""
    m = re.search(r"\\section\*?\{(?:Related|Background|Preliminar|Method|Setup|Approach)", text, re.I)
    sliced = text[: m.start()] if (m and m.start() > 600) else text[:max_chars]
    return sliced[:max_chars].strip()


def infer_archetype(text: str) -> str:
    head = (text or "")[:10000]
    m_hits = len(_METHOD_ARCH_RE.findall(head))
    d_hits = len(_DISCOVERY_ARCH_RE.findall(head))
    if m_hits > d_hits:
        return "method"
    if d_hits > m_hits:
        return "discovery"
    return "hybrid"


def split_tex_sections(text: str, *, max_chunk_chars: int = 40_000) -> list[dict[str, Any]]:
    """Split expanded .tex into zero-truncation section/appendix chunks (sub-splitting oversized chunks cleanly)."""
    if max_chunk_chars < 256:
        raise ValueError(f"max_chunk_chars must be >= 256 (got {max_chunk_chars})")
    scan_from = max(0, text.find("\\begin{document}"))
    app_m = _APP_MARK_RE.search(text, scan_from)
    app_pos = app_m.start() if app_m else len(text)
    markers = [
        (m.start(), " ".join(g[0].split()))
        for m in _SEC_CMD_RE.finditer(text, scan_from)
        if (g := latex_text._group(text, m.end(), "{"))
    ]
    if app_pos < len(text) and not any(0 <= p - app_pos <= 160 for p, _ in markers):
        markers = sorted([*markers, (app_pos, "Appendix")], key=lambda x: x[0])

    raw_secs: list[tuple[str, bool, str]] = []
    if markers:
        lead = text[: markers[0][0]]
        if markers[0][0] > 0 and ("\\begin{abstract}" in lead or len(latex_text.latex_to_text(lead).strip()) >= 80):
            lead_title = "Abstract & Front Matter" if "\\begin{abstract}" in lead else "Front Matter"
            raw_secs.append((lead_title, False, lead))
        elif markers[0][0] > 0:
            markers[0] = (0, markers[0][1])
        for i, (pos, title) in enumerate(markers):
            end = markers[i + 1][0] if i + 1 < len(markers) else len(text)
            if pos < app_pos < end:
                raw_secs.append((title, False, text[pos:app_pos]))
                if len(text[app_pos:end].strip()) > 120 or i + 1 == len(markers):
                    raw_secs.append(("Appendix", True, text[app_pos:end]))
                else:
                    markers[i + 1] = (app_pos, markers[i + 1][1])
                continue
            is_app = pos >= app_pos
            lbl = f"Appendix: {title}" if (is_app and not title.lower().startswith("appendix")) else title
            raw_secs.append((lbl, is_app, text[pos:end]))
    elif md_ms := list(re.finditer(r"(?m)^#{1,2}\s+(.+)$", text)):
        if md_ms[0].start() > 0 and text[: md_ms[0].start()].strip():
            raw_secs.append(("Front Matter", False, text[: md_ms[0].start()]))
        for i, m in enumerate(md_ms):
            end = md_ms[i + 1].start() if i + 1 < len(md_ms) else len(text)
            title = m.group(1).strip()
            raw_secs.append((title, "appendix" in title.lower(), text[m.start() : end]))
    else:
        raw_secs.append(("Full Manuscript", False, text))

    out: list[dict[str, Any]] = []
    for title, is_app, seg in raw_secs:
        sec_lim = max_chunk_chars - 2 * len(title) - 40
        if sec_lim < 64:
            raise ValueError(f"max_chunk_chars={max_chunk_chars} too small for section title ({len(title)} chars)")
        subs = (
            [
                (m.start(), " ".join(g[0].split()))
                for m in _SUBSEC_CMD_RE.finditer(seg)
                if (g := latex_text._group(seg, m.end(), "{"))
            ]
            if len(seg) > sec_lim
            else []
        )
        if len(subs) >= 2:
            pieces: list[tuple[str, str]] = []
            if subs[0][0] > 0:
                pieces.append((f"{title} (lead)", seg[: subs[0][0]]))
            for j, (sp, st) in enumerate(subs):
                end_p = subs[j + 1][0] if j + 1 < len(subs) else len(seg)
                pieces.append((f"{title} / {st}", seg[sp:end_p]))
        else:
            pieces = [(title, seg)]

        for pt, pseg in pieces:
            lim = max_chunk_chars - 2 * len(pt) - 40
            if lim < 64:
                raise ValueError(f"max_chunk_chars={max_chunk_chars} too small for section title ({len(pt)} chars)")
            if len(pseg) <= lim:
                out.append({"index": 0, "title": pt, "is_appendix": is_app, "char_count": len(pseg), "text": pseg})
                continue
            cur = ""
            parts: list[str] = []
            for blk in re.split(r"(\n\n+)", pseg):
                if cur and len(cur) + len(blk) > lim:
                    parts.append(cur)
                    cur = ""
                while len(blk) > lim:
                    parts.append(blk[:lim])
                    blk = blk[lim:]
                cur += blk
            if cur:
                parts.append(cur)
            base = len(out)
            for k, sp in enumerate(parts, 1):
                out.append(
                    {
                        "index": base + k,
                        "title": f"{pt} (part {k}/{len(parts)})",
                        "is_appendix": is_app,
                        "char_count": len(sp),
                        "text": sp,
                    }
                )
    for idx, chunk in enumerate(out, 1):
        chunk["index"] = idx
    return out


def build_cross_section_manifest(text: str, *, max_chars: int = 4_000) -> str:
    """Build a compact <=4k-char 0-token Cross-Section Symbol & Exhibit Manifest for isolated section close-reads."""
    app_m = _APP_MARK_RE.search(text)
    app_pos = app_m.start() if app_m else len(text)

    def _clean(s: str, lim: int = 80) -> str:
        s = re.sub(
            r"\\(?:textbf|textit|emph|textsc|mathrm|mathbf|operatorname|shortstack|makecell|texttt)\{([^{}]*)\}",
            r"\1",
            s,
        )
        s = re.sub(
            r"\\(?:toprule|midrule|bottomrule|hline|cmidrule(?:\([^)]*\))?\{[^}]*\}|"
            r"cline\{[^}]*\}|vspace\{[^}]*\}|centering|small|footnotesize|scriptsize|tiny)",
            " ",
            s,
        )
        return " ".join(s.split())[:lim]

    def _cap(block: str, lim: int = 45) -> str:
        m = re.search(r"\\caption\*?(?:\[[^\]]*\])?", block)
        if m and (g := latex_text._group(block, m.end(), "{")):
            return _clean(g[0], lim)
        return ""

    def _tab_hdr(block: str) -> str:
        tm = re.search(r"\\begin\{tabular[x*]?\}(?:\[[^\]]*\])?", block)
        if not tm:
            return ""
        start = latex_text._skip_args(block, tm.end(), 2 if "tabularx" in tm.group(0) else 1)
        body = block[start:].split("\\end{tabular", 1)[0]
        body = body.split("\\midrule", 1)[0] if "\\midrule" in body else body.split("\\\\", 1)[0]
        row = re.sub(r"\\(?:textbf|textit|emph|textsc|texttt)\{([^{}]*)\}", r"\1", body)
        row = re.sub(r"\\(?:multicolumn|multirow)\{[^}]*\}\{[^}]*\}\{((?:[^{}]|\{[^{}]*\})*)\}", r"\1", row)
        cols = [c for c in (_clean(x, 22) for x in re.split(r"&|\\\\", row)) if c]
        return " | ".join(dict.fromkeys(cols))[:95]

    lbl_re = re.compile(r"\\label\{([^}]+)\}")

    def _lbl(s: str, default: str = "unlabeled") -> str:
        m = lbl_re.search(s)
        return m.group(1) if m else default

    secs = [f"{'[App] ' if c['is_appendix'] else ''}{c['index']}. {_clean(c['title'], 44)}" for c in split_tex_sections(text)]
    mac_hits = re.findall(
        r"\\(?:new|renew|provide)command\*?\{(\\[A-Za-z@]+)\}|\\DeclareMathOperator\*?\{(\\[A-Za-z@]+)\}",
        text,
    )
    mac_s = ", ".join(sorted({a or b for a, b in mac_hits}))[:160]
    eq_re = re.compile(r"\\begin\{(equation|align|proposition|theorem|lemma|corollary)\*?\}([\s\S]*?)\\end\{\1\*?\}")
    eqs = [f"{_lbl(em.group(2), em.group(1))}: {_clean(lbl_re.sub('', em.group(2)), 52)}" for em in eq_re.finditer(text)]
    eqs.sort(key=lambda x: x.startswith(("equation:", "align:")))
    idx_s = ", ".join(sorted(set(re.findall(r"\b[tkij]\s*(?:=\s*[01]\b|\{\s*=\s*\}\s*[01]\b|=[01]\.\.)", text)))[:10])
    sym_hits = re.findall(r"(?<![\\A-Za-z])([A-Za-z])_\{([A-Za-z0-9\\|+-]{1,12})\}", text)
    sym_s = ", ".join(f"{a}_{{{b}}}" for a, b in sorted(set(sym_hits))[:18])

    main_tabs: list[str] = []
    app_tabs: list[str] = []
    app_lbls: list[str] = []
    for tm in re.finditer(r"\\begin\{table\*?\}([\s\S]*?)\\end\{table\*?\}", text):
        blk = tm.group(1)
        lbl = _lbl(blk)
        cap = _cap(blk, 36)
        ent = f"{lbl} [{_tab_hdr(blk)}]" + (f" :: {cap}" if cap else "")
        if tm.start() >= app_pos:
            app_tabs.append(ent)
            app_lbls.append(lbl)
        else:
            main_tabs.append(ent)

    figs = [
        f"{'[App] ' if fm.start() >= app_pos else ''}{_lbl(fm.group(1))}: {_cap(fm.group(1), 50)}"
        for fm in re.finditer(r"\\begin\{figure\*?\}([\s\S]*?)\\end\{figure\*?\}", text)
    ]

    def _pack(hdr: str, items: list[str], budget: int, overflow_lbls: list[str] | None = None) -> str:
        if not items or budget <= len(hdr) + 4:
            return ""
        more_res = 220 if (overflow_lbls and len(overflow_lbls) > 6) else 0
        out_l = [hdr]
        used = len(hdr) + 1
        shown = 0
        for it in items:
            if used + len(it) + 3 > max(len(hdr) + 20, budget - more_res):
                break
            out_l.append(f"- {it}")
            used += len(it) + 3
            shown += 1
        if overflow_lbls and shown < len(overflow_lbls):
            more = ("- More: " + ", ".join(overflow_lbls[shown:]))[: max(0, budget - used - 1)]
            if len(more) > 10:
                out_l.append(more)
        return "\n".join(out_l)

    eq_items = (
        ([f"Macros: {mac_s}"] if mac_s else [])
        + ([f"Indices: {idx_s}"] if idx_s else [])
        + ([f"Subscripts: {sym_s}"] if sym_s else [])
        + eqs
    )
    b_sec = _pack("SECTIONS:", secs, int(max_chars * 0.14))
    b_eq = _pack("EQUATIONS & SYMBOLS:", eq_items, int(max_chars * 0.18))
    b_fig = _pack("FIGURES (label: caption):", figs, int(max_chars * 0.10))
    rem = max(400, max_chars - sum(len(x) + 1 for x in (b_sec, b_eq, b_fig) if x))
    b_mt = _pack("MAIN TABLES (label [headers] :: caption):", main_tabs, int(rem * 0.46))
    b_at = _pack("APPENDIX TABLES (label [headers] :: caption):", app_tabs, max(200, rem - len(b_mt) - 1), app_lbls)
    return "\n".join(b for b in (b_sec, b_eq, b_mt, b_at, b_fig) if b)[:max_chars]
