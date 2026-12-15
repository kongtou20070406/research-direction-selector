"""Subagent-isolated section work-packets, compact digest envelopes & cross-window handoff cards (0 LLM tokens).

Keeps the lead (chief-editor) conversation context lean during manuscript revision:
1. Maps every main-body section to its exact physical `.tex` source file & line range and computes a write-lock
   parallelism plan (disjoint section files may fan out to parallel same-tier subagents; shared files run serially).
2. Packs ONLY one target section + its cited table/figure captions + its scoped diagnostics + One-Shot Craft Card
   into a <=16 KB disk work-packet so an isolated `self` (inherit) subagent can rewrite it cleanly and return a
   <=250-word Change Receipt.
3. Formats <=25-line `--compact` digest envelopes for `rds verify` and `rds review` while persisting full JSON on disk.
4. Emits a <=40-line cross-window Manuscript Handoff Card (`rds brief --handoff <paper_dir>`).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import latex_text  # noqa: E402
import paper_narrative_checks as pnc  # noqa: E402
import paper_prose_ratchet as ppr  # noqa: E402

_SECTION_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_INPUT_RE = re.compile(r"\\(?:input|include)\{([^}]+)\}")
_REF_RE = re.compile(r"\\(?:c|C|auto|eq)?ref\{([^}]+)\}")
_FLOAT_BLOCK_RE = re.compile(r"\\begin\{(table\*?|figure\*?)\}(.*?)\\end\{\1\}", re.S)
_LABEL_RE = re.compile(r"\\label\{([^}]+)\}")
_CAPTION_RE = re.compile(r"\\caption(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}", re.S)
_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_APPENDIX_RE = re.compile(r"(?m)^\s*\\appendix\b")

_CANONICAL_ALIASES: dict[str, tuple[str, ...]] = {
    "abstract": ("abstract",),
    "intro": ("intro", "introduction", "引言"),
    "method": ("method", "approach", "model", "architecture", "framework", "formulation", "方法"),
    "experiments": ("experiment", "result", "evaluation", "empirical", "实验", "结果"),
    "analysis": ("analysis", "ablation", "mechanism", "discussion", "diagnostic", "trade_off", "tradeoff", "study", "分析", "消融", "机理", "讨论"),
    "conclusion": ("conclusion", "concluding", "limitation", "summary", "结论", "局限", "总结"),
}


def _load_cfg(paper_dir: Path, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    if cfg is not None:
        return cfg
    return ppr._load_paper_gate_cfg(paper_dir)


def _resolve_root_tex(paper_dir: Path, cfg: dict[str, Any]) -> Path | None:
    cfg_main = str(cfg.get("main_tex") or "").strip()
    if cfg_main and (paper_dir / cfg_main).is_file():
        return (paper_dir / cfg_main).resolve()
    for allow_zh in (False, True):
        cands: list[tuple[int, int, str, Path]] = []
        for p in sorted(paper_dir.glob("*.tex")):
            if not allow_zh and p.name.endswith("_zh.tex"):
                continue
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
            if pnc._is_standalone_tikz(txt):
                continue
            has_doc = "\\begin{document}" in txt
            has_inp = bool(_INPUT_RE.search(txt))
            if not (has_doc or has_inp):
                continue
            pref = 0 if p.stem.lower() in {"main", "paper", "manuscript"} else 1
            cands.append((0 if has_doc else 1, pref, p.name, p.resolve()))
        if cands:
            cands.sort()
            return cands[0][3]
    texs = sorted(p.resolve() for p in paper_dir.glob("*.tex") if not p.name.endswith("_zh.tex"))
    return texs[0] if texs else None


def _strip_inactive_for_scan(raw: str) -> str:
    """Mask verbatim, strip comment environments and TeX comments while preserving line counts."""
    verbs: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        verbs.append(m.group(0))
        return "\n" * m.group(0).count("\n")

    s = pnc._VERBATIM_MASK_RE.sub(_stash, raw)
    s = pnc._COMMENT_ENV_RE.sub(lambda m: "\n" * m.group(0).count("\n"), s)
    return latex_text.strip_tex_comments(s)


def _resolve_input_target(rel: str, rp: Path, base_root: Path) -> Path | None:
    r"""Resolve TeX `\input`/`\include` target against build root first, then including file's parent."""
    for cand in (base_root / rel, base_root / f"{rel}.tex", rp.parent / rel, rp.parent / f"{rel}.tex"):
        if not cand.is_file():
            continue
        cr = cand.resolve()
        try:
            rel_parts = cr.relative_to(base_root).parts
        except ValueError:
            continue
        if pnc._EXCLUDED_SCAN_DIRS & set(rel_parts):
            continue
        return cr
    return None


def _walk_active_sources(root: Path, paper_dir: Path, *, main_only: bool = False) -> list[tuple[Path, str]]:
    r"""Return ordered active `(abs_path, raw_text)` list following active `\input`/`\include` directives."""
    base_root = paper_dir.resolve()
    visited: set[Path] = set()
    ordered: list[tuple[Path, str]] = []
    state = {"in_appendix": False}

    def _visit(path: Path) -> None:
        if main_only and state["in_appendix"]:
            return
        rp = path.resolve()
        if rp in visited or not rp.is_file():
            return
        visited.add(rp)
        raw = rp.read_text(encoding="utf-8-sig", errors="replace")
        ordered.append((rp, raw))
        active = _strip_inactive_for_scan(raw)
        hit_app = False
        if main_only:
            app_m = _APPENDIX_RE.search(active)
            if app_m:
                active = active[: app_m.start()]
                hit_app = True
        for m in _INPUT_RE.finditer(active):
            if main_only and state["in_appendix"]:
                break
            cr = _resolve_input_target(m.group(1).strip(), rp, base_root)
            if cr is not None:
                _visit(cr)
        if hit_app:
            state["in_appendix"] = True

    _visit(root)
    return ordered


def _collect_nested_section_children(
    span_active: str, parent_abs: Path, base_root: Path
) -> list[tuple[str, str, str]]:
    r"""Collect transitive child `\input` fragments (without their own `\section`) owned by a section span."""
    out: list[tuple[str, str, str]] = []
    seen: set[Path] = {parent_abs.resolve()}

    def _walk(active_txt: str, cur_abs: Path) -> None:
        for m in _INPUT_RE.finditer(active_txt):
            cr = _resolve_input_target(m.group(1).strip(), cur_abs, base_root)
            if cr is None or cr in seen:
                continue
            raw = cr.read_text(encoding="utf-8-sig", errors="replace")
            act = _strip_inactive_for_scan(raw)
            app_m = _APPENDIX_RE.search(act)
            if app_m:
                act = act[: app_m.start()]
                app_ln = act.count("\n")
                raw = "\n".join(raw.splitlines()[:app_ln]) if app_ln > 0 else ""
            if _SECTION_RE.search(act):
                continue
            seen.add(cr)
            rel_p = cr.relative_to(base_root).as_posix()
            out.append((rel_p, raw, act))
            _walk(act, cr)

    _walk(span_active, parent_abs)
    return out


def _extract_exhibit_captions(sources: list[tuple[Path, str]]) -> dict[str, dict[str, str]]:
    r"""Map `\label{...}` inside table/figure floats to `{kind, caption}`."""
    exhibits: dict[str, dict[str, str]] = {}
    for _, raw in sources:
        active = _strip_inactive_for_scan(raw)
        for fm in _FLOAT_BLOCK_RE.finditer(active):
            kind = "table" if fm.group(1).startswith("table") else "figure"
            body = fm.group(2)
            lbl_m = _LABEL_RE.search(body)
            if not lbl_m:
                continue
            cap_m = _CAPTION_RE.search(body)
            cap = latex_text.latex_to_text(cap_m.group(1)).strip() if cap_m else "(no caption)"
            cap = re.sub(r"\s+", " ", cap)[:220]
            exhibits[lbl_m.group(1).strip()] = {"kind": kind, "caption": cap}
    return exhibits


def discover_manuscript_sections(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Map every main-body section (plus Abstract) to physical file, line range, and parallel write-lock plan."""
    eff_cfg = _load_cfg(paper_dir, cfg)
    root = _resolve_root_tex(paper_dir, eff_cfg)
    if root is None:
        return {"root_tex": None, "sections": [], "exhibits": {}, "file_groups": {}}

    all_sources = _walk_active_sources(root, paper_dir, main_only=False)
    main_sources = _walk_active_sources(root, paper_dir, main_only=True)
    exhibits = _extract_exhibit_captions(all_sources)
    sections: list[dict[str, Any]] = []
    seen_keys: dict[str, int] = {}

    for abs_p, raw in main_sources:
        rel_p = abs_p.relative_to(paper_dir.resolve()).as_posix()
        active = _strip_inactive_for_scan(raw)
        app_m = _APPENDIX_RE.search(active)
        active_main = active[: app_m.start()] if app_m else active

        # Detect Abstract block
        abs_m = _ABSTRACT_RE.search(active_main)
        if abs_m and "abstract" not in seen_keys:
            seen_keys["abstract"] = 1
            start_ln = active_main[: abs_m.start()].count("\n") + 1
            end_ln = active_main[: abs_m.end()].count("\n") + 1
            raw_lines = raw.splitlines()
            snippet = "\n".join(raw_lines[start_ln - 1 : end_ln])
            sections.append({
                "key": "abstract",
                "title": "Abstract",
                "file": rel_p,
                "write_files": [rel_p],
                "child_sources": [],
                "start_line": start_ln,
                "end_line": end_ln,
                "raw_tex": snippet,
                "refs": sorted(set(_REF_RE.findall(active_main[abs_m.start() : abs_m.end()]))),
            })

        # Detect \section{...} spans inside this physical file
        sec_matches = list(_SECTION_RE.finditer(active_main))
        raw_lines = raw.splitlines()
        if app_m:
            app_line = active[: app_m.start()].count("\n") + 1
            end_limit_ln = max(1, app_line - 1)
        else:
            end_limit_ln = len(raw_lines)
        for idx, sm in enumerate(sec_matches):
            title = latex_text.latex_to_text(sm.group(1)).strip() or f"Section {idx + 1}"
            base_key = ppr._norm_sec_key(title)
            seen_keys[base_key] = seen_keys.get(base_key, 0) + 1
            key = base_key if seen_keys[base_key] == 1 else f"{base_key}_{seen_keys[base_key]}"
            start_ln = active_main[: sm.start()].count("\n") + 1
            if idx + 1 < len(sec_matches):
                end_ln = active_main[: sec_matches[idx + 1].start()].count("\n")
            else:
                end_ln = end_limit_ln
            end_ln = max(start_ln, min(len(raw_lines), end_ln))
            snippet = "\n".join(raw_lines[start_ln - 1 : end_ln])
            span_active = active_main[sm.start() : (sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(active_main))]
            children = _collect_nested_section_children(span_active, abs_p, paper_dir.resolve())
            wfiles = [rel_p, *[c[0] for c in children]]
            all_refs = set(_REF_RE.findall(span_active))
            for _, _, c_act in children:
                all_refs.update(_REF_RE.findall(c_act))
            sections.append({
                "key": key,
                "title": title,
                "file": rel_p,
                "write_files": wfiles,
                "child_sources": [(c[0], c[1]) for c in children],
                "start_line": start_ln,
                "end_line": end_ln,
                "raw_tex": snippet,
                "refs": sorted(all_refs),
            })

    file_groups: dict[str, list[str]] = {}
    for sec in sections:
        for wf in sec["write_files"]:
            lst = file_groups.setdefault(wf, [])
            if sec["key"] not in lst:
                lst.append(sec["key"])
    for sec in sections:
        peers = sorted({k for wf in sec["write_files"] for k in file_groups[wf] if k != sec["key"]})
        sec["parallel_safe"] = len(peers) == 0
        sec["shared_file_peers"] = peers

    return {
        "root_tex": root.relative_to(paper_dir.resolve()).as_posix(),
        "sections": sections,
        "exhibits": exhibits,
        "file_groups": file_groups,
    }


def _match_section(sections: list[dict[str, Any]], query: str) -> dict[str, Any] | None:
    q = (query or "").strip().lower()
    if not q:
        return None
    for sec in sections:
        if sec["key"].lower() == q:
            return sec
    # Map canonical aliases (prefer conclusion over analysis when title contains both)
    alias_tokens = _CANONICAL_ALIASES.get(q, (q,))
    for sec in sections:
        hay = f"{sec['key']} {sec['title']}".lower()
        if q == "analysis" and any(k in hay for k in ("conclusion", "结论")):
            continue
        if any(tok in hay for tok in alias_tokens):
            return sec
    for sec in sections:
        if q in sec["file"].lower():
            return sec
    return None


def _canonical_section_role(sec_key: str, title: str) -> str | None:
    hay = f"{sec_key} {title}".lower()
    if "abstract" in hay:
        return "abstract"
    if any(k in hay for k in ("related work", "related_work", "impact statement", "reproducib", "acknowledg", "disclosure", "ethics")):
        return None
    if any(k in hay for k in ("intro", "引言")):
        return "introduction"
    if any(k in hay for k in ("conclusion", "concluding", "limitation", "summary", "结论", "局限", "总结")):
        return "conclusion"
    if any(k in hay for k in ("method", "approach", "model", "framework", "architecture", "formulation", "方法")):
        return "method"
    if any(k in hay for k in ("experiment", "result", "evaluation", "empirical", "实验", "结果")):
        return "experiments"
    if any(k in hay for k in _CANONICAL_ALIASES["analysis"]):
        return "analysis"
    return None


def _brief_card_key(sec_key: str, title: str) -> str:
    role = _canonical_section_role(sec_key, title)
    if role == "introduction":
        return "intro"
    if role in ("abstract", "method", "experiments", "conclusion"):
        return role
    return "experiments"


def _diag_belongs_to_section(diag: dict[str, Any], sec: dict[str, Any]) -> bool:
    loc = str(diag.get("location") or "").lower()
    key = sec["key"].lower()
    title = sec["title"].lower()
    file_l = sec["file"].lower()
    if loc == f"section:{key}" or loc == key:
        return True
    if sec["key"] == "abstract" and "abstract" in loc:
        return True
    if loc in ("introduction", "method", "experiments", "analysis", "conclusion"):
        return _canonical_section_role(key, title) == loc
    if file_l in loc:
        lm = re.search(r":(\d+)", loc)
        if not lm:
            return True
        ln = int(lm.group(1))
        return sec["start_line"] <= ln <= sec["end_line"]
    return False


def _load_review_blockers(review_summary: Path | None, sec: dict[str, Any]) -> list[str]:
    if review_summary is None or not review_summary.is_file():
        return []
    try:
        data = json.loads(review_summary.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    tokens = {
        sec["key"].lower(),
        *[w for w in re.findall(r"[a-z]{4,}", sec["title"].lower())],
        *[Path(wf).stem.lower() for wf in (sec.get("write_files") or [sec["file"]])],
    }
    tok_pats = [re.compile(rf"(?<![a-z0-9_]){re.escape(t)}(?![a-z0-9_])") for t in tokens if t]
    out: list[str] = []
    for item in (data.get("major_issues") or data.get("blockers") or data.get("findings") or []):
        if isinstance(item, dict):
            loc_fields = " ".join(str(item.get(k) or "") for k in ("location", "section", "file")).lower().strip()
            target_text = loc_fields if loc_fields else " ".join(str(item.get(k) or "") for k in ("issue", "summary")).lower()
            if any(p.search(target_text) for p in tok_pats):
                sev = item.get("severity") or "major"
                loc = item.get("location") or ""
                iss = str(item.get("issue") or item.get("summary") or "")[:160]
                fix = str(item.get("fix") or "")[:120]
                out.append(f"[{sev}] {loc}: {iss}" + (f" -> {fix}" if fix else ""))
        elif isinstance(item, str) and any(p.search(item.lower()) for p in tok_pats):
            out.append(item[:200])
    return out[:6]


def _number_blocks_utf8(blocks: list[tuple[str, str, int]], byte_budget: int) -> tuple[str, bool]:
    """Format `(label, raw_tex, start_line)` blocks within an exact UTF-8 byte budget (including truncation marker)."""
    marker = "... [TRUNCATED; read remaining lines directly from source file if needed]"
    marker_bytes = len(marker.encode("utf-8")) + 1
    if byte_budget <= marker_bytes:
        return marker[: max(0, byte_budget)], True
    buf: list[str] = []
    used = 0
    truncated = False
    for b_idx, (label, raw_tex, start_line) in enumerate(blocks):
        if b_idx > 0:
            hdr = f"%%% INCLUDED FILE: {label} (L1-{max(1, len(raw_tex.splitlines()))}) %%%"
            hb = len(hdr.encode("utf-8")) + 1
            if used + hb + marker_bytes > byte_budget:
                truncated = True
                buf.append(marker)
                break
            buf.append(hdr)
            used += hb
        for offset, line in enumerate(raw_tex.splitlines()):
            numbered = f"{start_line + offset:4d}: {line}"
            nb = len(numbered.encode("utf-8")) + 1
            if used + nb + marker_bytes > byte_budget:
                truncated = True
                buf.append(marker)
                return "\n".join(buf), True
            buf.append(numbered)
            used += nb
    return "\n".join(buf), truncated


def build_section_packet(
    paper_dir: Path,
    section: str,
    *,
    venue: str = "icml",
    ratchet_path: Path | None = None,
    review_summary: Path | None = None,
    out_path: Path | None = None,
    max_chars: int = 16000,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a self-contained <=16KB section work-packet for an isolated same-tier (`self`/`inherit`) subagent."""
    import section_brief as sb

    paper_dir = paper_dir.resolve()
    eff_cfg = _load_cfg(paper_dir, cfg)
    disc = discover_manuscript_sections(paper_dir, cfg=eff_cfg)
    sec = _match_section(disc["sections"], section)
    if sec is None:
        avail = [s["key"] for s in disc["sections"]]
        return {"ok": False, "error": f"section {section!r} not found (available: {', '.join(avail) or 'none'})"}

    narr = pnc.check_paper_dir(paper_dir, cfg=eff_cfg)
    ratchet_prof = narr["parse_coverage"]["prose_ratchet_profile"]
    sec_metrics = (ratchet_prof.get("sections") or {}).get(sec["key"]) or {}
    scoped_diags = [d for d in (narr.get("diagnostics") or []) if _diag_belongs_to_section(d, sec)]
    review_hits = _load_review_blockers(review_summary, sec)

    card_key = _brief_card_key(sec["key"], sec["title"])
    card = sb.build_brief(card_key, venue=venue)["cards"][0]
    cited_exhibits = [
        f"- `{lbl}` ({disc['exhibits'][lbl]['kind']}): {disc['exhibits'][lbl]['caption']}"
        for lbl in sec["refs"]
        if lbl in disc["exhibits"]
    ]

    write_mode = "PARALLEL_SAFE (disjoint file)" if sec["parallel_safe"] else f"SERIAL_ONLY (shared file with {', '.join(sec['shared_file_peers'])})"
    ratchet_cmd = (
        f"rds verify \"{paper_dir}\" --ratchet \"{ratchet_path}\" --compact"
        if ratchet_path is not None
        else f"rds verify \"{paper_dir}\" --compact"
    )

    allowed_desc = ", ".join(f"`{wf}`" for wf in sec["write_files"])
    lines: list[str] = [
        f"# Subagent Revision Work-Packet — `{sec['key']}` ({sec['title']})",
        "",
        "## 1. Scope, Model & Write-Lock Contract",
        f"- **Subagent tier**: Same-tier frontier subagent (`TypeName=\"self\"`, `Model=\"inherit\"`) — NEVER downgrade prose authoring to a small/flash model.",
        f"- **Target source**: `{sec['file']}` (L{sec['start_line']}-L{sec['end_line']}) | **Write mode**: `{write_mode}`",
        f"- **Allowed edits**: Edit ONLY {allowed_desc} (within L{sec['start_line']}-L{sec['end_line']} for `{sec['file']}`). Never edit other sections. If full CIs/tallies/recipes belong in a shared Table/Appendix file during parallel fan-out, list exact additions in your receipt instead of racing on shared files.",
        f"- **Self-verification**: Before returning, run `{ratchet_cmd}`.",
        "",
        f"## 2. One-Shot Craft Card ({card['title']})",
        f"- **Hard ceilings**: {card['ceilings']}",
        *[f"- {m}" for m in card["moves"]],
        f"- **Pre-AI anchor**: {card['good_exemplar']}",
        f"- **Avoid**: {card['bad_antipattern']}",
        "",
        "## 3. Section Diagnostics & Prose-Ratchet Baseline",
    ]
    if sec["key"] == "abstract" and isinstance(ratchet_prof.get("abstract"), dict):
        am = ratchet_prof["abstract"]
        lines.append(
            f"- **Current Abstract metrics**: words={am.get('words')} | sents={am.get('sentences')} | "
            f"result_nums={am.get('result_count')} ({am.get('result_per_1k')}/1k, target 0-3, hard cap <5) | "
            f"result_word_share={int(round(float(am.get('result_word_share') or 0.0) * 100))}% (target <=30%, cap <58%) | "
            f"audit_clutter={am.get('audit_clutter_count')} (cap 0)"
        )
    elif sec_metrics:
        lines.append(
            f"- **Current metrics**: words={sec_metrics.get('words')} | "
            f"result_nums={sec_metrics.get('result_num_per_1k')}/1k (cap <=45, max/sent={sec_metrics.get('max_sent_result_nums')} <6) | "
            f"inline_math={sec_metrics.get('inline_math_per_1k')}/1k (cap <=55) | "
            f"emdash={sec_metrics.get('emdash_count')} ({sec_metrics.get('emdash_per_1k')}/1k) | "
            f"audit_speak={sec_metrics.get('audit_speak_count')} (cap <3) | "
            f"appendix_refs={sec_metrics.get('appendix_ref_count')} (cap <5)"
        )
    if scoped_diags:
        for d in scoped_diags[:10]:
            lines.append(f"- **[{d['code']}]** {d['observed']} | **Move to**: `{d['move_to']}` | **Rewrite**: {d['rewrite_move']} | **Guardrail**: {d['guardrail']}")
    else:
        lines.append("- Deterministic diagnostics on this section: 0 warnings.")
    if review_hits:
        lines.append("- **Scoped blind-review items**:")
        lines.extend(f"  - {h}" for h in review_hits)

    if cited_exhibits:
        lines.extend(["", "## 4. Referenced Exhibits (Read-Only Anchors; Do Not Recite Cells)", *cited_exhibits])

    header_md = "\n".join(lines) + "\n\n## 5. Target Section Source\n```latex\n"
    footer_md = (
        "\n```\n\n"
        "## 6. Mandatory Two-Step Revision & <=250-Word Return Receipt\n"
        "1. **Step A (Audit Layer)**: Ensure full grids, paired 95% CIs, win/loss tallies, worst seeds, and recipes live in Tables/Appendix.\n"
        "2. **Step B (Prose Layer)**: Rewrite the flagged paragraphs conclusion-first (no parenthetical/em-dash/`Appendix~\\ref` patching).\n"
        "3. **Return ONLY a <=250-word Receipt** containing: `files_edited`, `moved_to_table_or_appendix`, `ratchet_before_after`, and `open_scientific_choices`.\n"
    )
    blocks = [(sec["file"], sec["raw_tex"], sec["start_line"]), *[(cf, cr, 1) for cf, cr in sec.get("child_sources") or []]]
    overhead_bytes = len(header_md.encode("utf-8")) + len(footer_md.encode("utf-8"))
    byte_cap = max(256, int(max_chars))
    if overhead_bytes + 64 > byte_cap:
        # Hard UTF-8 byte ceiling even on tiny custom caps
        raw_full = (header_md + sec["raw_tex"] + footer_md).encode("utf-8")
        trunc_note = b"\n... [TRUNCATED]\n"
        packet_md = raw_full[: max(0, byte_cap - len(trunc_note))].decode("utf-8", errors="ignore") + trunc_note.decode("utf-8")
        truncated = True
    else:
        numbered_src, truncated = _number_blocks_utf8(blocks, byte_cap - overhead_bytes)
        packet_md = header_md + numbered_src + footer_md

    saved_path = None
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(packet_md, encoding="utf-8")
        saved_path = str(out_path)

    return {
        "ok": True,
        "section": sec["key"],
        "title": sec["title"],
        "file": sec["file"],
        "write_files": list(sec["write_files"]),
        "line_range": [sec["start_line"], sec["end_line"]],
        "parallel_safe": sec["parallel_safe"],
        "shared_file_peers": sec["shared_file_peers"],
        "diagnostic_count": len(scoped_diags),
        "review_hit_count": len(review_hits),
        "packet_chars": len(packet_md),
        "packet_bytes": len(packet_md.encode("utf-8")),
        "truncated": truncated,
        "out_path": saved_path,
        "packet_md": packet_md,
    }


def list_dirty_sections(paper_dir: Path, *, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Identify all sections with active warnings/diagnostics and compute parallel-safe dispatch batches."""
    paper_dir = paper_dir.resolve()
    eff_cfg = _load_cfg(paper_dir, cfg)
    disc = discover_manuscript_sections(paper_dir, cfg=eff_cfg)
    narr = pnc.check_paper_dir(paper_dir, cfg=eff_cfg)
    diags = narr.get("diagnostics") or []
    dirty: list[dict[str, Any]] = []
    for sec in disc["sections"]:
        hits = [d["code"] for d in diags if _diag_belongs_to_section(d, sec)]
        if hits:
            dirty.append({
                "key": sec["key"],
                "title": sec["title"],
                "file": sec["file"],
                "line_range": [sec["start_line"], sec["end_line"]],
                "parallel_safe": sec["parallel_safe"],
                "codes": sorted(set(hits)),
                "hit_count": len(hits),
            })
    parallel_batch = [d["key"] for d in dirty if d["parallel_safe"]]
    serial_queue = [d["key"] for d in dirty if not d["parallel_safe"]]
    return {
        "root_tex": disc["root_tex"],
        "total_sections": len(disc["sections"]),
        "dirty_sections": dirty,
        "parallel_batch": parallel_batch,
        "serial_queue": serial_queue,
        "ratchet_profile": narr["parse_coverage"]["prose_ratchet_profile"],
    }


def format_verify_compact(payload: dict[str, Any], *, full_report_path: Path | None = None, paper_dir: Path | None = None) -> str:
    """Render a <=25-line chief-editor digest envelope for `rds verify --compact`."""
    errs = list(payload.get("errors") or [])
    warns = list(payload.get("warnings") or [])
    checks = ",".join(payload.get("checks_run") or []) or "none"
    lines = [
        f"VERIFY_DIGEST [{'PASS' if payload.get('ok') else 'FAIL'}] checks={checks} errors={len(errs)} warnings={len(warns)}",
    ]
    if paper_dir is not None and paper_dir.is_dir():
        try:
            dirty_info = list_dirty_sections(paper_dir)
            prof = dirty_info["ratchet_profile"]
            t = prof["totals"]
            lines.append(
                f"RATCHET words={prof['main_word_units']} clutter={prof['composite_clutter_index']} "
                f"num={t['result_num_per_1k']}/1k math={t['inline_math_per_1k']}/1k paren={t['paren_per_1k']}/1k "
                f"emdash={t['emdash_per_1k']}/1k audit={t['audit_speak_count']} app_ref={t['appendix_ref_count']}"
            )
            if dirty_info["dirty_sections"]:
                par = ",".join(dirty_info["parallel_batch"]) or "-"
                ser = ",".join(dirty_info["serial_queue"]) or "-"
                lines.append(f"DISPATCH parallel=[{par}] serial=[{ser}]")
                for ds in dirty_info["dirty_sections"][:5]:
                    lines.append(f"  SEC {ds['key']} ({ds['file']}:L{ds['line_range'][0]}-{ds['line_range'][1]}): {', '.join(ds['codes'][:4])}")
        except Exception:
            pass
    for e in errs[:5]:
        lines.append(f"  ERR : {str(e).replace(chr(10), ' ')[:130]}")
    if len(errs) > 5:
        lines.append(f"  ... +{len(errs) - 5} more error(s) in full report")
    for w in warns[:5]:
        lines.append(f"  WARN: {str(w).replace(chr(10), ' ')[:130]}")
    if len(warns) > 5:
        lines.append(f"  ... +{len(warns) - 5} more warning(s) in full report")
    if full_report_path is not None:
        lines.append(f"FULL_REPORT: {full_report_path}")
    return "\n".join(lines[:25]) + "\n"


def emit_verify_compact(
    payload: dict[str, Any], *, paper_dir: Path | None = None, root: Path | None = None, want_json: bool = False
) -> Path | None:
    """Persist full verify payload to `.rds/verify_latest.json` and print a <=25-line digest envelope."""
    base = paper_dir if (paper_dir is not None and paper_dir.is_dir()) else root
    full_path: Path | None = None
    if base is not None and base.is_dir():
        try:
            rds_dir = base / ".rds"
            rds_dir.mkdir(parents=True, exist_ok=True)
            full_path = rds_dir / "verify_latest.json"
            full_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError:
            full_path = None
    if want_json:
        errs = list(payload.get("errors") or [])
        warns = list(payload.get("warnings") or [])
        compact_obj: dict[str, Any] = {
            "ok": bool(payload.get("ok")),
            "checks_run": payload.get("checks_run") or [],
            "error_count": len(errs),
            "warning_count": len(warns),
            "errors": [str(e)[:160] for e in errs[:5]],
            "warnings": [str(w)[:160] for w in warns[:5]],
            "full_report": str(full_path) if full_path else None,
        }
        if paper_dir is not None and paper_dir.is_dir():
            try:
                di = list_dirty_sections(paper_dir)
                compact_obj["ratchet_totals"] = di["ratchet_profile"]["totals"]
                compact_obj["parallel_batch"] = di["parallel_batch"]
                compact_obj["serial_queue"] = di["serial_queue"]
            except Exception:
                pass
        print(json.dumps(compact_obj, ensure_ascii=False, separators=(",", ":")))
    else:
        print(format_verify_compact(payload, full_report_path=full_path, paper_dir=paper_dir), end="")
    return full_path


def format_review_compact(res: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20-line chief-editor digest envelope for `rds review --compact`."""
    sb = res.get("scoreboard") if isinstance(res.get("scoreboard"), dict) else {}
    subs = sb.get("subscores") if isinstance(sb.get("subscores"), dict) else {}
    overall = sb.get("overall_score_6", res.get("overall_score_6", "?"))
    mode = res.get("mode") or ("compare" if res.get("verdict") else "review")
    tier = res.get("tier") or "all"
    ok_lbl = "PASS" if res.get("ok", True) else "FAIL"
    lines = [
        f"REVIEW_DIGEST [{ok_lbl}] mode={mode} tier={tier} overall={overall}/6 "
        f"(method={subs.get('method', '?')} novelty={subs.get('novelty', '?')} exposition={subs.get('exposition', '?')})",
    ]
    meta_bits = []
    for k in ("recommended_track", "ai_slop_risk", "escalation_needed", "verdict", "ready_to_draft"):
        if k in res and res.get(k) not in (None, ""):
            meta_bits.append(f"{k}={res[k]}")
    if meta_bits:
        lines.append("GATES " + " ".join(meta_bits))
    blockers = res.get("major_issues") or res.get("blockers") or res.get("exhibit_gaps") or []
    for item in blockers[:5]:
        if isinstance(item, dict):
            sev = item.get("severity") or "major"
            kind = item.get("kind") or "review"
            loc = item.get("location") or "-"
            iss = str(item.get("issue") or item.get("summary") or "")[:95]
            lines.append(f"  [{sev}/{kind}] {loc}: {iss}")
        else:
            lines.append(f"  - {str(item)[:130]}")
    if len(blockers) > 5:
        lines.append(f"  ... +{len(blockers) - 5} more item(s) in full report")
    if out_dir is not None:
        lines.append(f"FULL_REPORT: {out_dir}")
    return "\n".join(lines[:20]) + "\n"


def build_handoff_card(
    paper_dir: Path,
    *,
    ratchet_path: Path | None = None,
    review_summary: Path | None = None,
    out_path: Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit a <=40-line cross-window Manuscript Handoff Card so a fresh session resumes with zero history replay."""
    paper_dir = paper_dir.resolve()
    info = list_dirty_sections(paper_dir, cfg=cfg)
    prof = info["ratchet_profile"]
    t = prof["totals"]
    lines = [
        f"# Manuscript Handoff Card — `{paper_dir.name}` (`{info['root_tex'] or 'unknown'}`)",
        f"- **Prose Ratchet**: words={prof['main_word_units']} | clutter={prof['composite_clutter_index']} | "
        f"num={t['result_num_per_1k']}/1k | math={t['inline_math_per_1k']}/1k | paren={t['paren_per_1k']}/1k | "
        f"emdash={t['emdash_per_1k']}/1k | audit={t['audit_speak_count']} | app_ref={t['appendix_ref_count']}",
        f"- **Sections**: {info['total_sections']} total, {len(info['dirty_sections'])} dirty | "
        f"parallel-safe=[{', '.join(info['parallel_batch']) or 'none'}] | serial=[{', '.join(info['serial_queue']) or 'none'}]",
    ]
    if ratchet_path is not None:
        lines.append(f"- **Ratchet baseline**: `{ratchet_path}`")
    if review_summary is not None and review_summary.is_file():
        try:
            rs = json.loads(review_summary.read_text(encoding="utf-8-sig"))
            if isinstance(rs, dict):
                lines.append(f"- **Latest review**: {format_review_compact(rs).splitlines()[0]}")
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass
    if info["dirty_sections"]:
        extra_flags = ""
        if ratchet_path is not None:
            extra_flags += f' --ratchet "{ratchet_path}"'
        if review_summary is not None:
            extra_flags += f' --review-summary "{review_summary}"'
        lines.append("- **Next subagent packets (run with `self`/`inherit` for prose; `flash` read-only for page PNGs)**:")
        for ds in info["dirty_sections"][:6]:
            mode = "parallel" if ds["parallel_safe"] else "serial"
            lines.append(
                f"  - `{ds['key']}` ({mode}, `{ds['file']}:L{ds['line_range'][0]}-{ds['line_range'][1]}`): "
                f"{', '.join(ds['codes'][:4])} -> `rds brief {ds['key']} --paper \"{paper_dir}\"{extra_flags} --out \"{paper_dir / '.rds' / 'packets' / (ds['key'] + '.md')}\"`"
            )
    else:
        lines.append("- **Status**: 0 dirty sections; ready for compiled PNG inspection (`Model=\"flash\"` subagent) + `rds review --compact`.")
    lines.append("- **Chief-Editor rule**: Keep full reports on disk; inspect only <=25-line `--compact` envelopes, <=250-word section receipts, and <=300-word flash visual defect tables.")
    card_md = "\n".join(lines[:40]) + "\n"
    saved = None
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(card_md, encoding="utf-8")
        saved = str(out_path)
    return {"ok": True, "card_md": card_md, "saved": saved, "dirty_count": len(info["dirty_sections"]), "info": info}
