"""Mechanical clean-room sanitizer, leak detector, and human-document hygiene gate (`rds.doc.hygiene`)."""
from __future__ import annotations
import argparse, json, re, sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence
sys.dont_write_bytecode = True
from rds.doc import tex_parse
from rds.kernel import profile as _profile, state as _state
VALID_GENRES: tuple[str, ...] = ("paper_section", "paper_abstract", "readme", "obsidian_note", "handoff", "decision_log", "pr_note", "general")
FRONTIER_DEFAULT_GENRES: frozenset[str] = frozenset({"paper_section", "paper_abstract", "readme", "obsidian_note"})
_SKIP_SCAN_DIRS = frozenset({".git", ".rds", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules", "build", "dist", "reviews", "review_out", ".gate_cache"})
_INTERNAL_STATE_DOCS = frozenset({"goal.md", "roadmap.md", "status.md", "notebook.md", "workflow.md", "agents.md", "claude.md", "next.md"})
_HOST_PATH_PAT = (
    r"(?<=[\"'])[A-Za-z]:[/\\][^\r\n\"'`<>|*?]+(?=[\"'])|(?<![A-Za-z0-9])[A-Za-z]:[/\\][^\r\n\"'`<>|*?()\s]+"
    r"|\\\\[A-Za-z0-9_.-]+\\[^\r\n\"'`<>|*?\s)]+|(?<![A-Za-z0-9:/])/(?:Users|home|mnt|root|opt|tmp|private/tmp|var/folders)/[^\r\n\"'`<>|*?\s)]+"
)
_INLINE_SEC_PAT = (
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{25,})\b"
    r"|\bBearer\s+[A-Za-z0-9._\-]{16,}"
)
_KV_SEC_PAT = r"((?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|secret[_-]?key|password)\s*[\"']?\s*[:=]\s*[\"']?)[^\"'\r\n\s,;]{8,}([\"']?)"
_HOST_PATH_RE, _INLINE_SECRET_RE, _KV_SECRET_RE = re.compile(_HOST_PATH_PAT), re.compile(_INLINE_SEC_PAT), re.compile(_KV_SEC_PAT, re.I)
_B_HOST_PATH_RE, _B_INLINE_SEC_RE, _B_KV_SEC_RE = (
    re.compile(_HOST_PATH_PAT.encode("ascii")), re.compile(_INLINE_SEC_PAT.encode("ascii")), re.compile(_KV_SEC_PAT.encode("ascii"), re.I),
)
_BIN_MAGICS = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"%PDF-", b"PK\x03\x04", b"\x1f\x8b", b"\x93NUMPY", b"GIF8")
_CODENAME_SLUG_RE = re.compile(
    r"\b(?:exp\d*|run\d*|job\d*|abl(?:ation)?\d*|arm\d*|sweep\d*|trial\d*|ckpt\d*|variant\d*|cand\d*)_[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b", re.I,
)
_PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD|FIXME|XXX)\b|\?\?\?|待补|待填|占位符")
_UNESCAPED_PCT_RE = re.compile(r"(?<!\\)(?:\\\\)*\b\d+(?:\.\d+)?%")
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_FENCED_BLOCK_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
_OUTER_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})[ \t]*(?:markdown|md|latex|tex|text|plain)?[ \t]*\n", re.I)
_SLOT_GLYPHS_RE = re.compile(r"[★☆△]\s*")
_ABS_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_TABLE_SPAN_RE = re.compile(r"\\begin\{(table\*?|sidewaystable\*?|longtable)\}([\s\S]*?)\\end\{\1\}", re.S)
_FLOAT_ALL_RE = re.compile(
    r"\\begin\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}.*?\\end\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}", re.S,
)
_APPENDIX_SPLIT_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_PROSE_DEC_RE = re.compile(r"(?<![A-Za-z0-9_.-])(-?\d+\.\d+)(?!(?:[A-Za-z0-9_]|\.\d))")
_INTERNAL_PROCESS_RE = re.compile(r"\b(?:rds\s+(?:doc|paper|review|solve|memory|verify|gate)|paper_basis\.json|issue_ledger\.json|human_grant\.json|cleanroom)\b", re.I)
_clip = lambda text, limit: " ".join(str(text or "").split())[0:limit]
_line_of = lambda text, pos: text.count("\n", 0, pos) + 1
_strip_fenced = lambda text: _FENCED_BLOCK_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
def unwrap_outer_markdown_fence(text: str) -> str:
    s = (text or "").strip()
    if not (m := _OUTER_FENCE_OPEN_RE.match(s)):
        return text or ""
    fchar, flen, lines = m.group(1)[0], len(m.group(1)), s[m.end() :].splitlines()
    if not lines or len(lines[-1].strip()) < flen or set(lines[-1].strip()) != {fchar} or any(len(ln.strip()) >= flen and set(ln.strip()) == {fchar} for ln in lines[:-1]):
        return text or ""
    return "\n".join(lines[:-1]).strip() + "\n"
def infer_genre(text: str = "", *, name: str = "doc.md", explicit: str = "auto") -> str:
    g = (explicit or "auto").strip().lower()
    if g == "paper":
        return "paper_section"
    if g in VALID_GENRES:
        return g
    low_name = Path(name).name.lower()
    if low_name.startswith("readme"):
        return "readme"
    if low_name.endswith(".tex") or "\\documentclass" in text or "\\section{" in text:
        return "paper_abstract" if ("\\begin{abstract}" in text and "\\section" not in text) else "paper_section"
    if "decision" in low_name:
        return "decision_log"
    if "handoff" in low_name:
        return "handoff"
    return "obsidian_note" if low_name.endswith((".md", ".markdown")) else "general"
def is_auditable_human_relpath(rel_path: str | Path) -> bool:
    p = Path(str(rel_path).replace("\\", "/"))
    return not any(pt.lower() in _SKIP_SCAN_DIRS for pt in p.parts[:-1]) and p.suffix.lower() in (".md", ".markdown", ".tex") and p.name.lower() not in _INTERNAL_STATE_DOCS
def sanitize_with_vault(text: str, *, project_root: Path | None = None, glossary: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    out, vault, counter, pfx = str(text or ""), {}, 0, ""
    if re.search(r"<(?:PROJECT_ROOT|USER_HOME|REDACTED_SECRET|HOST_PATH)_\d+>", out):
        n = 0
        while f"<RDSV{n}_" in out:
            n += 1
        pfx = f"RDSV{n}_"
    def _stash(tag: str, raw_val: str) -> str:
        nonlocal counter
        if raw_val in vault:
            return raw_val
        if hit := next((k for k, v in vault.items() if v == raw_val), ""):
            return hit
        counter += 1
        tok = f"<{pfx}{tag}_{counter}>"
        vault[tok] = raw_val
        return tok
    home_s = str(Path.home().resolve())
    for tag, vals in (
        ("PROJECT_ROOT", {str(project_root.resolve()), project_root.resolve().as_posix()} if project_root is not None else ()),
        ("USER_HOME", {home_s, Path(home_s).as_posix()}),
    ):
        for s in sorted(vals, key=len, reverse=True):
            if len(s) >= 4 and s in out:
                out = out.replace(s, _stash(tag, s))
    out = _INLINE_SECRET_RE.sub(lambda m: _stash("REDACTED_SECRET", m.group(0)), out)
    def _kv_repl(m: re.Match[str]) -> str:
        val = m.group(0)[len(m.group(1)) : len(m.group(0)) - len(m.group(2))]
        return m.group(0) if val in vault else f"{m.group(1)}{_stash('REDACTED_SECRET', val)}{m.group(2)}"
    out = _HOST_PATH_RE.sub(lambda m: _stash("HOST_PATH", m.group(0)), _KV_SECRET_RE.sub(_kv_repl, out))
    for slug, plain in (glossary or {}).items():
        if slug and plain:
            out = re.sub(rf"\b{re.escape(slug)}\b", plain, out)
    return out, vault
def restore_from_vault(text: str, vault: dict[str, str]) -> tuple[bool, str, list[str]]:
    out, missing = str(text or ""), []
    for tok, orig_val in reversed(list(vault.items())):
        if tok not in out:
            missing.append(tok)
        else:
            out = out.replace(tok, orig_val)
    return not missing, out, missing
def sanitize_text_for_cleanroom(text: str, *, project_root: Path | None = None, glossary: dict[str, str] | None = None) -> str:
    out, home_s = str(text or ""), str(Path.home().resolve())
    for tag, vals in (
        ("<PROJECT_ROOT>", {str(project_root.resolve()), project_root.resolve().as_posix()} if project_root is not None else ()),
        ("<USER_HOME>", {home_s, Path(home_s).as_posix()}),
    ):
        for s in sorted(vals, key=len, reverse=True):
            if len(s) >= 4:
                out = out.replace(s, tag)
    out = _KV_SECRET_RE.sub(r"\1<REDACTED_SECRET>\2", _INLINE_SECRET_RE.sub("<REDACTED_SECRET>", _HOST_PATH_RE.sub("<HOST_PATH>", out)))
    for slug, plain in (glossary or {}).items():
        if slug and plain:
            out = re.sub(rf"\b{re.escape(slug)}\b", plain, out)
    return out
def scrub_sensitive_bytes(data: bytes | str, *, project_root: Path | None = None) -> bytes:
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    if any(raw.startswith(mg) for mg in _BIN_MAGICS):
        return raw
    if b"\x00" not in raw[0:8192]:
        try:
            return sanitize_text_for_cleanroom(raw.decode("utf-8-sig"), project_root=project_root).encode("utf-8")
        except UnicodeDecodeError:
            pass
    out, home_s = raw, str(Path.home().resolve())
    for tag, vals in (
        (b"<PROJECT_ROOT>", {str(project_root.resolve()), project_root.resolve().as_posix()} if project_root is not None else ()),
        (b"<USER_HOME>", {home_s, Path(home_s).as_posix()}),
    ):
        for s in sorted(vals, key=len, reverse=True):
            if len(s) >= 4:
                out = out.replace(s.encode("utf-8"), tag)
    return _B_KV_SEC_RE.sub(rb"\1<REDACTED_SECRET>\2", _B_INLINE_SEC_RE.sub(b"<REDACTED_SECRET>", _B_HOST_PATH_RE.sub(b"<HOST_PATH>", out)))
def scrub_bundle_bytes(data: bytes | str, *, project_root: Path | None = None) -> tuple[bytes, int]:
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    cleaned = scrub_sensitive_bytes(raw, project_root=project_root)
    return cleaned, (0 if cleaned == raw else 1)
def project_public_identities(raw_doc: str, *, state: dict[str, Any] | None = None, for_tex: bool = False) -> str:
    out = str(raw_doc or "")
    if not isinstance(state, dict) or not out:
        return _SLOT_GLYPHS_RE.sub("", out) if for_tex else out
    slots, repls, slot_by_mid = (state.get("slots") if isinstance(state.get("slots"), dict) else {}), [], {}
    for ent, dflt in ((slots.get("champion"), "★"), (slots.get("baseline"), "☆"), *((c, "△") for c in (slots.get("challengers") or []))):
        if not isinstance(ent, dict) or not (hname := str(ent.get("human_name") or "").strip()):
            continue
        glyph = str(ent.get("slot") or dflt).strip() or dflt
        label = hname if for_tex else f"{glyph} {hname}"
        if mid := str(ent.get("machine_id") or "").strip():
            slot_by_mid[mid] = glyph
            repls.append((mid, label))
        repls.extend((ts, label) for tok in (ent.get("run_id"), *(ent.get("aliases") or [])) if (ts := str(tok or "").strip()))
    for pr in state.get("anonymous_probes") or []:
        if isinstance(pr, dict) and (rid := str(pr.get("run_id") or "").strip()) and (delta := str(pr.get("human_delta_phrase") or "").strip()):
            repls.append((rid, delta if for_tex else f"{slot_by_mid.get(str(pr.get('parent_id') or '').strip(), '★')} + {delta}"))
    for token, repl in sorted(repls, key=lambda kv: len(kv[0]), reverse=True):
        out = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", lambda _m, r=repl: r, out)
    return _SLOT_GLYPHS_RE.sub("", out) if for_tex else out
def find_codename_leaks(text: str) -> list[dict[str, Any]]:
    scan = _strip_fenced(text)
    return [
        {"code": "CODENAME_LEAK", "line": _line_of(scan, m.start()), "token": m.group(0), "message": f"Internal codename leaked: {m.group(0)}"}
        for m in _CODENAME_SLUG_RE.finditer(scan)
    ]
def find_process_leaks(text: str, *, line_offset: int = 0) -> list[dict[str, Any]]:
    raw_scan, prose_scan, hits = str(text or ""), _strip_fenced(str(text or "")), []
    checks = (
        ("HOST_PATH_LEAK", _HOST_PATH_RE, "Host filesystem path leaked", raw_scan),
        ("SECRET_LEAK", _INLINE_SECRET_RE, "Inline credential leaked", raw_scan),
        ("SECRET_LEAK", _KV_SECRET_RE, "Key-value credential leaked", raw_scan),
        ("CODENAME_LEAK", _CODENAME_SLUG_RE, "Internal codename leaked", prose_scan),
        ("PROCESS_LEAK", _INTERNAL_PROCESS_RE, "Internal harness/state artifact leaked", prose_scan),
        ("PLACEHOLDER_LEAK", _PLACEHOLDER_RE, "Unresolved placeholder marker", prose_scan),
    )
    for code, rx, label, hay in checks:
        for m in rx.finditer(hay):
            tok = "<REDACTED>" if code == "SECRET_LEAK" else _clip(m.group(0), 80)
            hits.append({"code": code, "line": line_offset + _line_of(hay, m.start()), "token": tok, "message": f"{label}: {tok}"})
    return hits
def find_latex_process_leaks(text: str) -> list[dict[str, Any]]:
    return find_process_leaks(tex_parse.strip_tex_comments(tex_parse.strip_comment_and_verbatim_envs(text, preserve_newlines=True)))
def find_entity_projection_leaks(text: str, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if not isinstance(state, dict) or not text:
        return []
    slots, tokens, scan = (state.get("slots") if isinstance(state.get("slots"), dict) else {}), [], _strip_fenced(text)
    for ent in (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or [])):
        if isinstance(ent, dict) and (hname := str(ent.get("human_name") or "").strip()):
            tokens.extend((tok, hname) for k in ("machine_id", "run_id") if (tok := str(ent.get(k) or "").strip()))
    return [
        {"code": "ENTITY_PROJECTION_LEAK", "line": _line_of(scan, m.start()), "token": tok, "message": f"Raw id `{tok}` leaked; project to `{hname}`"}
        for tok, hname in tokens for m in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(tok)}(?![A-Za-z0-9_])", scan)
    ]
def measure_abstract(expanded_tex: str) -> dict[str, Any]:
    if not (m := _ABS_RE.search(tex_parse.strip_tex_comments(expanded_tex or ""))):
        return {"present": False, "words": 0, "chars": 0, "band": "absent", "gauge": "no abstract"}
    plain = tex_parse.latex_to_text(m.group(1))
    words, chars = len(re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", plain)), len(" ".join(plain.split()))
    band = "overlong" if (words > 260 or chars > 2400) else ("warn" if (words > 200 or chars > 1920) else "ok")
    return {"present": True, "words": words, "chars": chars, "band": band, "gauge": f"{words} words / {chars} chars ({band})"}
def check_prose_table_parity(file_texts: Sequence[tuple[str, str]]) -> tuple[list[str], list[str]]:
    main_tex = _APPENDIX_SPLIT_RE.split("\n\n".join(tex_parse.strip_tex_comments(raw) for _, raw in file_texts), maxsplit=1)[0]
    if not (tables := [m.group(0) for m in _TABLE_SPAN_RE.finditer(main_tex)]):
        return [], []
    tab_nums: set[Decimal] = {d for tb in tables for d, _ in tex_parse.extract_numeric_tokens(tb)}
    prose = tex_parse.latex_to_text(_FLOAT_ALL_RE.sub(" ", main_tex))
    missing = [tok for m in _PROSE_DEC_RE.finditer(prose) if abs(dv := Decimal(tok := m.group(1))) >= Decimal("1.0") and dv not in tab_nums and -dv not in tab_nums]
    uniq, lim = list(dict.fromkeys(missing)), 8
    return [], ([f"PROSE-TABLE-PARITY: main prose decimal(s) absent from main tables: {', '.join(uniq[0:lim])}"] if uniq else [])
def check_mechanical_hygiene(
    text: str, *, name: str = "doc.md", genre: str = "auto", state: dict[str, Any] | None = None, root: Path | None = None, fragment: bool = False
) -> list[dict[str, Any]]:
    is_tex = Path(name).suffix.lower() == ".tex" or ("\\begin{document}" in text or "\\section{" in text)
    raw_tex_no_env = tex_parse.strip_comment_and_verbatim_envs(text, preserve_newlines=True) if is_tex else text
    scan_text = tex_parse.strip_tex_comments(raw_tex_no_env) if is_tex else text
    findings = find_process_leaks(scan_text) + find_entity_projection_leaks(scan_text, state=state)
    if is_tex:
        if not fragment:
            labels = set(tex_parse.extract_labels(scan_text))
            findings.extend(
                {"code": "BROKEN_REF", "line": 1, "token": rk, "message": f"Undefined LaTeX \\ref{{{rk}}}"}
                for rk in sorted(set(tex_parse.extract_refs(scan_text)) - labels)
            )
            if root is not None and (cites := sorted(set(tex_parse.cite_keys(scan_text)))):
                bibs = [bf for bf in Path(root).rglob("*.bib") if not (tex_parse.EXCLUDED_TEX_DIRS & set(bf.relative_to(root).parts[:-1]))]
                if bibs:
                    bkeys = {m.group(1).strip() for bf in bibs for m in re.finditer(r"@\w+\s*\{\s*([^,\s]+)\s*,", bf.read_text(encoding="utf-8-sig", errors="replace"))}
                    findings.extend({"code": "MISSING_CITE", "line": 1, "token": ck, "message": f"Undefined LaTeX \\cite{{{ck}}}"} for ck in cites if ck not in bkeys)
        for lno, raw_ln in enumerate(raw_tex_no_env.splitlines(), 1):
            if (cm := re.search(r"(?<!\\)(?:\\\\)*%", raw_ln)) and (pm := _UNESCAPED_PCT_RE.search(raw_ln[: cm.end()])):
                findings.append({"code": "UNESCAPED_PERCENT", "line": lno, "token": pm.group(0), "message": f"Unescaped % in TeX: {pm.group(0)}"})
    elif root is not None:
        base_dir, no_fence = Path(root).resolve(), _strip_fenced(scan_text)
        for m in _MD_LINK_RE.finditer(no_fence):
            href = m.group(1).strip().strip("<>")
            if href and not href.startswith(("#", "http://", "https://", "mailto:", "file://", "data:")):
                if (rel_part := href.split("#", 1)[0].split("?", 1)[0]) and not (base_dir / rel_part).exists():
                    findings.append({"code": "BROKEN_MD_LINK", "line": _line_of(no_fence, m.start()), "token": rel_part, "message": f"Broken relative link: {rel_part}"})
    return findings
def _parse_deep_json(raw: str) -> dict[str, Any] | None:
    s = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", (raw or "").strip(), flags=re.I)
    for cand in (s, s[s.find("{") : s.rfind("}") + 1] if "{" in s and "}" in s else ""):
        if cand:
            try:
                if isinstance(obj := json.loads(cand), dict):
                    return obj
            except ValueError:
                continue
    return None
def run_deep_cold_read(text: str, *, name: str = "doc.md", genre: str = "auto", model: str = "", effort: str = "high") -> dict[str, Any]:
    if (hook := _state.DEFAULT_REGISTRAR.get_hook("dispatch_worker")) is None:
        return {"ok": False, "error": "dispatch_worker hook unavailable for --deep cold-read", "blockers": []}
    eff_model = _profile.role_model(model, skill="paper-write") if model else _profile.role_model("independent-reviewer", skill="paper-write")
    prompt = (
        f"Cold-read `{name}` (genre={genre}) and report ONLY comprehension blockers or factual leaps. "
        'Return strict JSON: {"ok": bool, "summary": str, "blockers": [{"location": str, "issue": str}]}.\n\n'
        f"{sanitize_text_for_cleanroom(text)}"
    )
    res = hook(repo=Path.cwd(), task_id="doc_hygiene_deep", prompt=prompt, model=eff_model, effort=effort, sandbox="read-only", pure_reasoning=True)
    raw = str(res.get("output") or res.get("response") or "")
    parsed = _parse_deep_json(raw)
    if not res.get("ok") or parsed is None or not isinstance(parsed.get("ok"), bool) or not isinstance(parsed.get("blockers", []), list):
        return {"ok": False, "model": res.get("model") or eff_model, "error": str(res.get("error") or "invalid_deep_review_json"), "blockers": [], "output": raw}
    blockers = [b for b in (parsed.get("blockers") or []) if isinstance(b, dict)]
    return {"ok": bool(parsed["ok"]) and not blockers, "model": res.get("model") or eff_model, "summary": str(parsed.get("summary") or ""), "blockers": blockers, "output": raw}
def audit_human_document(
    source: str | Path, *, name: str = "doc.md", genre: str = "auto", state: dict[str, Any] | None = None,
    root: Path | None = None, deep: bool = False, model: str = "", effort: str = "high",
) -> dict[str, Any]:
    if isinstance(source, Path):
        p = source.expanduser().resolve()
        raw_text, eff_name, eff_root = p.read_text(encoding="utf-8-sig", errors="replace"), p.name, (root or p.parent)
    else:
        raw_text, eff_name, eff_root = str(source or ""), name, root
    eff_genre = infer_genre(raw_text, name=eff_name, explicit=genre)
    findings = check_mechanical_hygiene(raw_text, name=eff_name, genre=eff_genre, state=state, root=eff_root)
    blocking = [f"{f['code']} (L{f['line']}): {f['message']}" for f in findings]
    deep_res = run_deep_cold_read(raw_text, name=eff_name, genre=eff_genre, model=model, effort=effort) if deep else None
    if deep_res is not None:
        deep_blks = [b for b in (deep_res.get("blockers") or deep_res.get("findings") or []) if isinstance(b, dict)]
        if not deep_res.get("ok") or deep_blks:
            blocking.extend(f"DEEP_BLOCKER ({b.get('location', '?')}): {b.get('issue') or b.get('message') or b}" for b in deep_blks)
            if not deep_blks:
                blocking.append(f"DEEP_REVIEW_FAILED: {deep_res.get('error') or 'deep cold-read failed'}")
        seq_dag = {"ok": bool(deep_res.get("ok")) and not deep_blks, "verified": bool(deep_res.get("ok")), "faults": deep_blks}
    else:
        seq_dag = {"ok": None, "verified": False, "status": "unverified", "faults": []}
    return {
        "ok": not blocking, "name": eff_name, "genre": eff_genre, "blocking": blocking, "findings": findings,
        "sequential_dag": seq_dag, "ai_smell": {"ok": not findings, "findings": findings},
        **({"deep_review": deep_res} if deep_res is not None else {}),
    }
def audit_human_doc_path(path: Path, *, genre: str = "auto", state: dict[str, Any] | None = None, deep: bool = False, model: str = "", effort: str = "high") -> dict[str, Any]:
    return audit_human_document(Path(path), genre=genre, state=state, deep=deep, model=model, effort=effort)
def format_audit_report(report: dict[str, Any]) -> str:
    st = "PASS" if report.get("ok") else "FAIL"
    lines = [f"DOC_AUDIT [{st}] name={report.get('name', '?')} genre={report.get('genre', '?')} blocking={len(report.get('blocking') or [])}"]
    return "\n".join([*lines, *(f"  - {msg}" for msg in (report.get("blocking") or []))]) + "\n"
def integrate_verify_human_doc(
    root: Path, *, files: Sequence[Path] | None = None, state: dict[str, Any] | None = None,
    deep: bool = False, model: str = "", effort: str = "high",
) -> tuple[list[str], list[str], list[str]]:
    base = Path(root).expanduser().resolve()
    targets = list(files) if files is not None else [p for p in sorted(base.rglob("*")) if p.is_file() and is_auditable_human_relpath(p.relative_to(base))]
    errors, warnings, audited = [], [], []
    for p in targets:
        rel = p.relative_to(base).as_posix() if p.is_relative_to(base) else p.name
        audited.append(rel)
        errors.extend(f"{rel}: {b}" for b in audit_human_document(p, root=base, state=state, deep=deep, model=model, effort=effort)["blocking"])
    return errors, warnings, audited
check_prose = lambda text, *, name="doc.md": audit_human_document(text, name=name)
check_chat = lambda text: audit_human_document(text, name="chat.md", genre="general")
def check_plain(target: str | Path, *, mode: str = "prose", deep: bool = False) -> dict[str, Any]:
    if isinstance(target, Path) or (isinstance(target, str) and Path(target).is_file()):
        return audit_human_document(Path(target), deep=deep)
    return audit_human_document(str(target), name="stdin.md", genre=("general" if mode == "chat" else "auto"), deep=deep)
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds doc audit", description="Mechanical clean-room and document hygiene check.")
    ap.add_argument("target", nargs="?", default="-")
    ap.add_argument("--genre", default="auto", choices=("auto", *VALID_GENRES))
    ap.add_argument("--deep", action="store_true")
    for flg, df in (("--model", ""), ("--effort", "high")):
        ap.add_argument(flg, default=df)
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args(argv)
    if args.target == "-":
        rep = audit_human_document(sys.stdin.read(), name="stdin.md", genre=args.genre, deep=args.deep, model=args.model, effort=args.effort)
    elif (p := Path(args.target).expanduser().resolve()).is_dir():
        errs, warns, audited = integrate_verify_human_doc(p, deep=args.deep, model=args.model, effort=args.effort)
        rep = {"ok": not errs, "name": p.name, "genre": "directory", "audited": audited, "blocking": errs, "warnings": warns}
    else:
        rep = audit_human_doc_path(p, genre=args.genre, deep=args.deep, model=args.model, effort=args.effort)
    print(json.dumps(rep, ensure_ascii=False, indent=2) if args.as_json else format_audit_report(rep), end="\n" if args.as_json else "")
    return 0 if rep.get("ok") else 1
