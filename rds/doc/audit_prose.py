"""Unified prose, archive readability, plain-language, process-leak, and cadence auditor (`rds.doc.audit_prose`).

Zero LLM tokens by default (optional `blind_cloze` or `paper-ai-detector` cadence advisor).
Loads declarative regex patterns and lexicons from `rds/doc/data/prose_rules.json` and
`rds/doc/data/format_profiles.json` via `rds.doc.tex_parse`.
"""

from __future__ import annotations

import collections
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.doc.audit_narrative as audit_narrative
import rds.doc.audit_prefix as audit_prefix
import rds.doc.tex_parse as tex_parse
import rds.kernel.fs as kfs
import rds.kernel.state as kstate
from rds.doc.audit_plain import (
    STAGES,
    _BRACKET_MATH_PD_RE as _BRACKET_MATH_RE,
    _MATH_ENV_PD_RE as _MATH_ENV_RE,
    _TAB_ENV_CAP_RE,
    _blank_keep_newlines,
    _collect_file_map,
    _detect_deleted_sentences,
    _line_of,
    _split_top_level_rows,
    build_text_views,
    check_chat,
    check_prose,
    classify_changed_files,
    find_codename_leaks,
    find_latex_process_leaks,
    find_process_leaks,
    load_text_with_inputs,
    number_explained_by_old,
)

_PR = tex_parse.load_doc_data("prose_rules")
_FP = tex_parse.load_doc_data("format_profiles")

_HS = _PR["human_ai_smell"]
_HSP = _HS["patterns"]
_AR = _PR["archive_readability"]
_ARP = _AR["patterns"]

VALID_GENRES: tuple[str, ...] = tuple(_HS["valid_genres"])
FRONTIER_DEFAULT_GENRES: frozenset[str] = frozenset(_HS["frontier_default_genres"])
_SKIP_SCAN_DIRS: frozenset[str] = frozenset(_HS["skip_scan_dirs"])
_INTERNAL_STATE_DOCS: frozenset[str] = frozenset(_HS["internal_state_docs"])
_INTERNAL_VERIFY_SKIP_NAMES: frozenset[str] = frozenset(_HS["internal_verify_skip_names"])
GENRE_FUNNELS: dict[str, dict[str, Any]] = dict(_FP.get("genres") or {})

# ── Human AI-Smell Regexes ───────────────────────────────────────────────────

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_FENCED_BLOCK_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
_OUTER_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})[ \t]*(?:markdown|md|latex|tex|text|plain)?[ \t]*\n", re.I)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_DISPLAY_MATH_RE = re.compile(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$|\d+\b\s+(?:to|and|or|-)\s+\$)(?:\\.|[^$\\\n])+(?<!\\)\$")
_MD_LINK_URL_RE = re.compile(r"(\]\()([^)\n]+)(\))")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_ANTI_EXAMPLE_LINE_RE = re.compile(_HSP["anti_example"], re.I)
_CHAT_RESIDUE_RE = re.compile(_HSP["chat_residue"], re.I)
_THROAT_CLEARING_RE = re.compile(_HSP["throat_clearing"], re.I)
_BUREAUCRATIC_ZH_RE = re.compile(_HSP["bureaucratic_zh"])
_BUREAUCRATIC_EN_RE = re.compile(_HSP["bureaucratic_en"], re.I)
_TECH_CONTROL_EXEMPT_RE = re.compile(_HSP["tech_control_exempt"], re.I)
_STAGED_CONTRAST_RE = re.compile(_HSP["staged_contrast"])
_QCHAIN_3_RE = re.compile(_HSP["qchain_3"])
_DIAGNOSTIC_FOLLOWUP_RE = re.compile(_HSP["diagnostic_followup"], re.I)
_HOLLOW_ENDING_RE = re.compile(_HSP["hollow_ending"], re.I)
_LONG_PAREN_RE = re.compile(_HSP["long_paren"])
_NESTED_PROSE_PAREN_RE = re.compile(_HSP["nested_prose_paren"])
_README_USAGE_CUE_RE = re.compile(_HSP["readme_usage_cue"], re.I | re.M)
_README_MAINTAINER_FIRST_RE = re.compile(_HSP["readme_maintainer_first"], re.I | re.M)
_CODENAME_SLUG_RE = re.compile(_HSP["codename_slug"], re.I)

# ── Archive Readability Regexes ──────────────────────────────────────────────

_AR_SKIP_DIRS: frozenset[str] = frozenset(_AR["skip_dirs"])
_AR_AI_STATE: frozenset[str] = frozenset(_AR["ai_state_files"])
_RAW_FENCE_LANGS: frozenset[str] = frozenset(_AR["raw_fence_langs"])
_TOP_ART_LANGS: frozenset[str] = frozenset(_AR["top_art_langs"])
_INTERNAL_FLAGS: frozenset[str] = frozenset(_AR["internal_flags"])
_THEORY_FM_RE = re.compile(r"^\s*(?:type|kind|audience)\s*:\s*(?:theory|dual|dual[-_ ]?theory|theorem|proof)\b", re.I | re.M)
_THEORY_SPLIT_HEADING_RE = re.compile(
    r"\b(?:exact\s+skeleton|shared\s+exact|explicit\s+assumptions?|assumptions?\s+table|theorem|proposition|lemma|"
    r"proof\s+(?:chain|sketch|outline)|verification\s+anchors?|continuation\s+anchors?|dead\s+ends?|falsified\s+paths?)\b"
    r"|精确前提|精确骨架|核心算式|定理陈述|证明链|检验脚本|接续锚点|已排除死胡同|负记忆",
    re.I,
)
_SETUP_HEADING_RE = re.compile(
    r"\b(?:setup|install(?:ation)?|usage|cli|commands?|quickstart|reference|onboarding|upgrading|deploy(?:ment)?|runbook)\b|安装|环境配置|命令参考|用法|快速开始|部署|升级", re.I,
)
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.*)$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_YAML_KV_RE = re.compile(r"^\s*(?:[A-Za-z0-9_.-]+\s*:|[-]\s+\S|#)")
_URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_AR_INLINE_MATH_RE = re.compile(r"(?<!\\)\$\$?[^$\n]+(?<!\\)\$\$?")
_EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")
_TIMESTAMP_LOG_RE = re.compile(_ARP["timestamp_log"], re.I)
_TRACEBACK_RE = re.compile(_ARP["traceback"])
_JSON_LINE_RE = re.compile(r'^\s*(?:[\{\}\[\]],?|"[^"\n]{1,64}"\s*:\s*.*)$')
_RAW_KV_RE = re.compile(_ARP["raw_kv"], re.I)
_BARE_PATH_RE = re.compile(_ARP["bare_path"], re.I)
_BLOCK_PROG_RE = re.compile(r"(?:^\s*\d+%\||\bit/s\b|\bloss\s*[=:]\s*\d|\bval_loss\s*[=:]|\bPASSED\b|\bFAILED\b)")
_PCHAR = r"[^\s`\"'<>|()\[\]{},;\u4e00-\u9fff，。；：、（）]+"
_WIN_PATH_RE = re.compile(rf"(?<![A-Za-z0-9_])([A-Za-z]:(?:\\{_PCHAR}){{2,}}|[A-Za-z]:(?:/{_PCHAR}){{2,}})")
_UNIX_PATH_RE = re.compile(rf"(?<![A-Za-z0-9_:/])(/(?:home|Users|root|mnt/[a-z]|private/var|var/folders)/{_PCHAR})")
_SNAKE_TOK_RE = re.compile(r"(?<![A-Za-z0-9_./\\-])([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?![A-Za-z0-9_/-])")
_CODENAME_PFX_RE = re.compile(_ARP["codename_pfx"], re.I)
_SLUG_MARKER_RE = re.compile(_ARP["slug_marker"], re.I)
_GLOSS_TEXT_RE = re.compile(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}|[\u4e00-\u9fff]{3,}")
_GLOSS_AFTER_RE = re.compile(r"^\s*`?\s*(?:[\(（]([^\)）]{3,40})[\)）]|[:=：—–-]\s*([^\n]{4,48}))")
_REPO_EXT_RE = re.compile(r"\.(?:py|md|json|jsonl|tex|pdf|png|svg|ya?ml|toml|sh|ps1|csv|tsv|bib)\b", re.I)
_BENIGN_NUM_RE = re.compile(_ARP["benign_num"], re.I)
_STAT_NUM_RE = re.compile(_ARP["stat_num"])
_LONG_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])(--[a-z][a-z0-9-]{1,})(?:=[^\s`\"']+)?(?![A-Za-z0-9_-])")
_ARCH_RULE_META: dict[str, tuple[str, str]] = {
    "ARCH-NO-VERDICT-TOP": ("long archive opens with raw logs, JSON, or bare paths instead of a plain human verdict",
        "Add a 3-line plain-language Verdict at the top (change, result vs. baseline, next decision) before raw logs/JSON/paths."),
    "ARCH-LOG-DIARY-WALL": ("chronological micro-log dump (>=6 lines) or >=20-line raw log/traceback block in human note",
        "Move raw timestamps, training stdout, tracebacks, and JSON telemetry into `.rds/` and keep a 2-sentence outcome summary."),
    "ARCH-CODENAME-SLUDGE": (">=4 unglossed internal script/run codenames or raw local host paths cluttering prose",
        "Replace unglossed script/run codenames and local host paths with plain human labels and repo-relative links."),
    "ARCH-DENSE-BRICK": ("unbroken prose (>=150 EN words / >=260 CJK chars) packs >=8 metrics inline",
        "Break dense metric paragraphs into a compact <=5-row comparison table (baseline + ↑/↓ direction) plus 2-3 bullets."),
    "ARCH-CLI-NOISE": (">=4 raw internal CLI flags dumped outside setup/code blocks",
        "CLI is for AI, not human readers: strip raw internal CLI flags from prose and keep reproducible commands in `.rds/` receipts or a Setup code block."),
}

# ── Helpers & Layer-1 Entity Projection Leaks ────────────────────────────────

def unwrap_outer_markdown_fence(text: str) -> str:
    """Strip a whole-document LLM Markdown/LaTeX wrapper fence while leaving internal code blocks intact."""
    s = (text or "").strip()
    if not (m := _OUTER_FENCE_OPEN_RE.match(s)):
        return text or ""
    fence = m.group(1)
    fchar, flen = fence[0], len(fence)
    lines = s[m.end() :].splitlines()
    if not lines or not (len(lines[-1].strip()) >= flen and set(lines[-1].strip()) == {fchar}):
        return text or ""
    inner = lines[:-1]
    if any(len(ln.strip()) >= flen and set(ln.strip()) == {fchar} for ln in inner):
        return text or ""
    return "\n".join(inner).strip() + "\n"


def infer_genre(text: str = "", *, name: str = "doc.md", explicit: str = "auto") -> str:
    g = (explicit or "auto").strip().lower()
    if g == "paper":
        return "paper_section"
    if g in VALID_GENRES and g != "auto":
        return g
    low_name = Path(name).name.lower()
    if low_name.startswith("readme"):
        return "readme"
    if low_name.endswith(".tex") or "\\documentclass" in text or "\\section{" in text:
        return "paper_section"
    if "decisions" in low_name or "verdict" in low_name:
        return "decision_memo"
    if "handoff" in low_name or "semantic_ir_pack" in low_name or "start_here" in low_name:
        return "handoff"
    if re.search(r"^\s*(?:type|kind|audience)\s*:\s*(?:theory|dual|theorem|proof)\b", text, re.I | re.M):
        return "theory_note"
    if sum(1 for _ in _CJK_RE.finditer(text)) >= 350 and "$$" not in text:
        return "essay"
    return "general"


def is_auditable_human_relpath(rel_path: str, *, include_tex: bool = True) -> bool:
    """Return True iff `rel_path` is a persisted human-facing `.md`/`.tex` document."""
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if not norm:
        return False
    parts = [pt for pt in norm.split("/") if pt]
    leaf_low = parts[-1].lower()
    allowed_exts = (".md", ".markdown", ".tex") if include_tex else (".md", ".markdown")
    if not leaf_low.endswith(allowed_exts) or leaf_low in _INTERNAL_VERIFY_SKIP_NAMES:
        return False
    skip_dirs = _SKIP_SCAN_DIRS | {"tests", "fixtures"}
    return not any(pt.startswith(".") or pt in skip_dirs for pt in parts[:-1])


def _mask_protected_spans(text: str) -> str:
    """Mask code blocks, inline code, math, link URLs, and anti-pattern quote lines preserving line numbers."""
    s = _HTML_COMMENT_RE.sub(_blank_keep_newlines, text or "")
    s = _FENCED_BLOCK_RE.sub(_blank_keep_newlines, s)
    s = _DISPLAY_MATH_RE.sub(_blank_keep_newlines, s)
    s = audit_prefix._mask_currency_dollars(s)
    s = _INLINE_MATH_RE.sub(_blank_keep_newlines, s)
    s = _INLINE_CODE_RE.sub(_blank_keep_newlines, s)
    s = _MD_LINK_URL_RE.sub(r"\1\3", s)
    return "\n".join("" if _ANTI_EXAMPLE_LINE_RE.match(ln) else ln for ln in s.splitlines())


def _split_prose_units(masked: str) -> list[tuple[int, str, bool]]:
    units: list[tuple[int, str, bool]] = []
    cur_ln, cur_is_struct, buf = 0, False, []
    list_or_head_re = re.compile(r"^\s*(?:#{1,6}\s+|[-*+•]\s+|\d+[.)]\s+|\|)")
    for lineno, raw_ln in enumerate(masked.splitlines(), 1):
        st = raw_ln.strip()
        if not st:
            if buf:
                units.append((cur_ln, " ".join(buf), cur_is_struct))
                cur_ln, cur_is_struct, buf = 0, False, []
        elif list_or_head_re.match(raw_ln):
            if buf:
                units.append((cur_ln, " ".join(buf), cur_is_struct))
            cur_ln, cur_is_struct, buf = lineno, True, [st]
        else:
            if not buf:
                cur_ln, cur_is_struct = lineno, False
            buf.append(st)
    if buf:
        units.append((cur_ln, " ".join(buf), cur_is_struct))
    return units


_CLOZE_HOST_PATH_RE = re.compile(
    r"(?<=[\"'])[A-Za-z]:[/\\][^\r\n\"'`<>|*?]+(?=[\"'])"
    r"|(?<![A-Za-z0-9])[A-Za-z]:[/\\][^\r\n\"'`<>|*?()\s]+"
    r"|\\\\[A-Za-z0-9_.-]+\\[^\r\n\"'`<>|*?\s)]+"
    r"|(?<![A-Za-z0-9:/])/(?:Users|home|mnt|root|opt|tmp|private/tmp|var/folders)/[^\r\n\"'`<>|*?\s)]+"
)
_CLOZE_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{25,})\b"
    r"|\bBearer\s+[A-Za-z0-9._\-]{16,}"
)
_CLOZE_KV_SECRET_RE = re.compile(
    r"((?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|secret[_-]?key|password)\s*[\"']?\s*[:=]\s*[\"']?)[^\"'\r\n\s,;]{8,}([\"']?)",
    re.I,
)


def _scrub_for_outbound_model(text: str) -> str:
    s = _CLOZE_KV_SECRET_RE.sub(r"\1<REDACTED_SECRET>\2", text or "")
    s = _CLOZE_SECRET_RE.sub("<REDACTED_SECRET>", s)
    return _CLOZE_HOST_PATH_RE.sub("<HOST_PATH>", s)


def find_entity_projection_leaks(text: str, state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Reject raw promoted `machine_id`/`run_id`/`aliases` or anonymous probe `run_id` leaked into human-facing views."""
    if not isinstance(state, dict) or not text:
        return []
    leaks: list[dict[str, Any]] = []
    seen_toks: set[str] = set()
    slots = state.get("slots") or {}
    for entry in (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or [])):
        if not isinstance(entry, dict):
            continue
        hname = str(entry.get("human_name") or "")
        raw_ids = [str(entry.get("machine_id") or "").strip(), str(entry.get("run_id") or "").strip(), *(str(a).strip() for a in (entry.get("aliases") or []))]
        for mid in raw_ids:
            if not mid or mid in seen_toks:
                continue
            if m := re.search(rf"(?<![A-Za-z0-9_]){re.escape(mid)}(?![A-Za-z0-9_])", text):
                seen_toks.add(mid)
                leaks.append({
                    "code": "ENTITY_MACHINE_ID_LEAK", "severity": "error", "line": _line_of(text, m.start()),
                    "token": mid, "expected": hname,
                    "detail": f"leaked raw promoted machine_id `{mid}`; project to `{hname}`",
                })
    for probe in state.get("anonymous_probes") or []:
        if isinstance(probe, dict) and (rid := str(probe.get("run_id") or "").strip()) and rid not in seen_toks:
            if m := re.search(rf"(?<![A-Za-z0-9_]){re.escape(rid)}(?![A-Za-z0-9_])", text):
                seen_toks.add(rid)
                leaks.append({
                    "code": "ENTITY_PROBE_ID_LEAK", "severity": "error", "line": _line_of(text, m.start()),
                    "token": rid, "expected": str(probe.get("human_delta_phrase") or ""),
                    "detail": f"leaked raw anonymous probe run_id `{rid}`; project to delta phrase",
                })
    return leaks


# ── Part 1: Human AI-Smell Scanner ───────────────────────────────────────────

def scan_human_ai_smell(text: str, *, genre: str = "auto", name: str = "doc.md") -> dict[str, Any]:
    """Zero-token bilingual AI-smell, chat-leak, compression-bomb & funnel check (0% FP on classics)."""
    unwrapped = unwrap_outer_markdown_fence(text or "")
    eff_genre = infer_genre(unwrapped, name=name, explicit=genre)
    masked = _mask_protected_spans(unwrapped)
    findings: list[dict[str, Any]] = []

    def _add(code: str, line: int, snippet: str, prescription: str, severity: str = "error") -> None:
        findings.append({"code": code, "severity": severity, "line": line, "snippet": " ".join(snippet.split())[:110], "prescription": prescription})

    for m in _CHAT_RESIDUE_RE.finditer(masked):
        _add("DOC_CHAT_OR_TOOL_RESIDUE", _line_of(masked, m.start()), m.group(0), "Strip interactive chat/tool correspondence so the document reads self-contained.")
    head_window = "\n".join(masked.splitlines()[:25])
    if m := _THROAT_CLEARING_RE.search(head_window):
        _add("DOC_EMPTY_THROAT_CLEARING", _line_of(head_window, m.start()), m.group(0), "Open directly with the concrete problem, failure case, or main verdict.")
    for pat in (_BUREAUCRATIC_ZH_RE, _BUREAUCRATIC_EN_RE):
        for m in pat.finditer(masked):
            if not _TECH_CONTROL_EXEMPT_RE.search(masked[max(0, m.start() - 24) : min(len(masked), m.end() + 24)]):
                _add("DOC_BUREAUCRATIC_PACKAGING", _line_of(masked, m.start()), m.group(0), "Replace abstract packaging with concrete operations and measured changes.")
    for m in _STAGED_CONTRAST_RE.finditer(masked):
        _add(
            "DOC_FORMULAIC_CONTRAST_OR_QCHAIN", _line_of(masked, m.start()), m.group(0),
            "State the positive claim or concrete distinction directly instead of staged contrast padding.",
        )
    for m in _QCHAIN_3_RE.finditer(masked):
        if not _DIAGNOSTIC_FOLLOWUP_RE.search(masked[m.end() : min(len(masked), m.end() + 140)]):
            _add(
                "DOC_FORMULAIC_CONTRAST_OR_QCHAIN", _line_of(masked, m.start()), m.group(0),
                "Collapse 3+ rhetorical questions into a diagnostic statement tied to a concrete test.",
            )
    prose_units = _split_prose_units(masked)
    if prose_units and (m := _HOLLOW_ENDING_RE.search(prose_units[-1][1])):
        _add("DOC_HOLLOW_OPTIMISTIC_ENDING", prose_units[-1][0], m.group(0), "Delete empty optimistic slogans; close on a verified result, boundary, or next check.")
    for ln, unit_txt, is_struct in prose_units:
        if not is_struct and (len(_LONG_PAREN_RE.findall(unit_txt)) >= 3 or _NESTED_PROSE_PAREN_RE.search(unit_txt)):
            _add("DOC_COMPRESSION_PAREN_BOMB", ln, unit_txt[:100], "Unpack or relocate defensive parenthetical disclaimers to their proper section.")
    if eff_genre == "readme":
        raw_lines = unwrapped.splitlines()
        if len(raw_lines) >= 55 and (_README_MAINTAINER_FIRST_RE.search("\n".join(raw_lines[:50])) or not _README_USAGE_CUE_RE.search("\n".join(raw_lines[:75]))):
            _add(
                "DOC_README_FUNNEL_INVERSION", 1, raw_lines[0] if raw_lines else "README",
                "Put Name -> 1-liner -> runnable Usage/Quickstart at the top; move maintainer internals down.",
            )
    return {"ok": not findings, "genre": eff_genre, "finding_count": len(findings), "findings": findings}


# ── Part 2: Archive Readability Auditor ──────────────────────────────────────

def _mk_arch(code: str, line: int, count: int, samples: list[dict[str, Any]]) -> dict[str, Any]:
    prefer, rewrite = _ARCH_RULE_META[code]
    return {"code": code, "severity": "warn", "count": count, "line": line, "prefer": prefer, "rewrite": rewrite, "samples": samples[:5]}


def _strip_frontmatter_and_comments(text: str) -> list[tuple[int, str]]:
    raw_lines, idx = (text or "").splitlines(), 0
    if raw_lines and raw_lines[0].strip() == "---":
        for j in range(1, min(len(raw_lines), 45)):
            st = raw_lines[j].strip()
            if st in ("---", "..."):
                idx = j + 1
                break
            if st and not _YAML_KV_RE.match(raw_lines[j]):
                break
    cleaned = _HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), "\n".join(raw_lines[idx:]))
    return [(idx + i + 1, ln) for i, ln in enumerate(cleaned.splitlines())]


def _split_fenced_blocks(numbered: list[tuple[int, str]]) -> tuple[list[tuple[int, str]], list[dict[str, Any]]]:
    outside, blocks, cur, fchar, flen = [], [], None, "", 0
    for lineno, ln in numbered:
        if cur is None:
            if m := _FENCE_OPEN_RE.match(ln):
                fchar, flen = m.group(1)[0], len(m.group(1))
                cur = {"start_line": lineno, "lang": (m.group(2) or "").lower(), "lines": []}
            else:
                outside.append((lineno, ln))
        elif (st := ln.strip()) and len(st) >= flen and set(st) == {fchar}:
            blocks.append(cur)
            cur = None
        else:
            cur["lines"].append((lineno, ln))
    if cur is not None:
        blocks.append(cur)
    return outside, blocks


def audit_archive_markdown(text: str, *, name: str = "note.md") -> dict[str, Any]:
    """Audit one Markdown archive string for 5 computable 'Not-For-Humans' defects (0 LLM tokens)."""
    numbered = _strip_frontmatter_and_comments(text)
    raw_lines, fm_block = (text or "").splitlines(), ""
    if raw_lines and raw_lines[0].strip() == "---":
        for j in range(1, min(len(raw_lines), 45)):
            if raw_lines[j].strip() in ("---", "..."):
                fm_block = "\n".join(raw_lines[1:j])
                break
    split_idx = next((i for i, (_, ln) in enumerate(numbered) if (mh := _HEADING_RE.match(ln)) and _THEORY_SPLIT_HEADING_RE.search(mh.group(1))), -1)
    math_hits = len(_AR_INLINE_MATH_RE.findall(text or "")) + (text or "").count("$$") // 2
    if _THEORY_FM_RE.search(fm_block) or (split_idx >= 0 and math_hits >= 2):
        audience, scoped = "dual_theory", (numbered[:split_idx] if split_idx > 0 else (numbered[:12] if split_idx == 0 else numbered))
    else:
        audience, scoped = "human_note", numbered
    outside, blocks = _split_fenced_blocks(scoped)
    total_en = sum(len(_EN_WORD_RE.findall(ln)) for _, ln in scoped)
    total_cjk = sum(len(_CJK_RE.findall(ln)) for _, ln in scoped)
    findings: list[dict[str, Any]] = []

    if total_en >= 180 or total_cjk >= 260:
        in_fence, fchar, flen, f_art = False, "", 0, False
        art_before = art_total = prose_total = first_art = 0
        first_kind, samples = "", []
        for lineno, st in [(ln, s.strip()) for ln, s in scoped if s.strip()][:12]:
            if in_fence:
                if len(st) >= flen and set(st) == {fchar}:
                    in_fence = False
                elif f_art:
                    art_total, art_before = art_total + 1, art_before + int(prose_total == 0)
                continue
            mf, is_art = _FENCE_OPEN_RE.match(st), False
            if mf:
                in_fence, fchar, flen = True, mf.group(1)[0], len(mf.group(1))
                f_art = is_art = (mf.group(2) or "").lower() in _TOP_ART_LANGS
            elif _HEADING_RE.match(st) or _HR_RE.match(st):
                continue
            else:
                is_art = bool(_TIMESTAMP_LOG_RE.match(st) or _TRACEBACK_RE.match(st) or _JSON_LINE_RE.match(st) or _RAW_KV_RE.match(st) or _BARE_PATH_RE.match(st))
            if is_art:
                first_kind, first_art = first_kind or "artifact", first_art or lineno
                art_total, art_before = art_total + 1, art_before + int(prose_total == 0)
                samples.append({"line": lineno, "snippet": st[:80]})
            elif not mf and not st.startswith(("|", "<")):
                clean = _URL_RE.sub(" ", _MD_LINK_RE.sub(r"\1", st)).lstrip("> -*•\t")
                en_w, cjk_c = len(_EN_WORD_RE.findall(clean)), len(_CJK_RE.findall(clean))
                if (en_w >= 4 or cjk_c >= 6) if st.startswith(">") else (en_w >= 6 or cjk_c >= 10):
                    first_kind, prose_total = first_kind or "prose", prose_total + 1
        if (prose_total == 0 and art_total >= 2) or (first_kind == "artifact" and art_before >= 2):
            findings.append(_mk_arch("ARCH-NO-VERDICT-TOP", first_art or 1, art_total, samples))

    diary = [{"line": ln, "snippet": s.strip()[:80]} for ln, s in outside if s.strip() and not _HEADING_RE.match(s) and (_TIMESTAMP_LOG_RE.match(s) or _TRACEBACK_RE.match(s))]
    blk_hits = []
    for blk in blocks:
        if len(blk["lines"]) < 20:
            continue
        ne = [s.strip() for _, s in blk["lines"] if s.strip()]
        tb_n = sum(1 for s in ne if _TRACEBACK_RE.match(s))
        log_n = sum(1 for s in ne if _TIMESTAMP_LOG_RE.match(s) or _BLOCK_PROG_RE.search(s))
        json_n = sum(1 for s in ne if _JSON_LINE_RE.match(s))
        if tb_n >= 2 or log_n >= 6 or (blk["lang"] in _RAW_FENCE_LANGS and (log_n >= 4 or (ne and json_n / len(ne) >= 0.6))):
            blk_hits.append({"line": blk["start_line"], "snippet": f"fenced {blk['lang'] or 'raw'} block ({len(blk['lines'])} lines)"})
    if len(diary) >= 6 or blk_hits:
        smps = (diary[:3] + blk_hits[:2])[:5]
        findings.append(_mk_arch("ARCH-LOG-DIARY-WALL", min(s["line"] for s in smps), len(diary) + len(blk_hits), smps))

    host_paths, codenames, glossed = {}, {}, set()
    for lineno, ln in outside:
        clean = _URL_RE.sub(" ", ln)
        for pat in (_WIN_PATH_RE, _UNIX_PATH_RE):
            for m in pat.finditer(clean):
                host_paths.setdefault(m.group(1).rstrip(".,;:`"), lineno)
        no_math = _AR_INLINE_MATH_RE.sub(" ", _MD_LINK_RE.sub(r"\1", _UNIX_PATH_RE.sub(" ", _WIN_PATH_RE.sub(" ", clean))))
        for m in _SNAKE_TOK_RE.finditer(no_math):
            tok = m.group(1)
            if tok.isupper() or len(tok) < 5 or _REPO_EXT_RE.match(no_math[m.end() : m.end() + 8]):
                continue
            low = tok.lower()
            us_cnt, has_pfx, has_mark = low.count("_"), bool(_CODENAME_PFX_RE.match(low)), bool(_SLUG_MARKER_RE.search(low))
            if not ((has_pfx and (us_cnt >= 2 or has_mark)) or (us_cnt >= 2 and has_mark)):
                continue
            before, after = no_math[max(0, m.start() - 36) : m.start()], no_math[m.end() : min(len(no_math), m.end() + 42)]
            mg = _GLOSS_AFTER_RE.match(after)
            if (mg and _GLOSS_TEXT_RE.search(mg.group(1) or mg.group(2) or "")) or (re.search(r"[\(（]\s*`?$", before) and _GLOSS_TEXT_RE.search(before[:-1])):
                glossed.add(low)
            else:
                codenames.setdefault(low, lineno)
    unglossed = {k: v for k, v in codenames.items() if k not in glossed}
    if (tot_cn := len(unglossed) + len(host_paths)) >= 4:
        items = sorted([(ln, f"path:{p[:60]}") for p, ln in host_paths.items()] + [(ln, f"codename:{c}") for c, ln in unglossed.items()])
        findings.append(_mk_arch("ARCH-CODENAME-SLUDGE", items[0][0], tot_cn, [{"line": ln, "snippet": sn} for ln, sn in items[:5]]))

    paras, cur_start, cur_buf = [], 0, []
    for lineno, ln in outside:
        st = ln.strip()
        is_break = (not st) or bool(_HEADING_RE.match(st)) or bool(_HR_RE.match(st)) or st.startswith("|")
        if is_break or _LIST_ITEM_RE.match(st):
            if cur_buf:
                paras.append((cur_start, " ".join(cur_buf)))
            cur_start, cur_buf = (0, []) if is_break else (lineno, [st])
        else:
            cur_start, cur_buf = cur_start or lineno, cur_buf + [st]
    if cur_buf:
        paras.append((cur_start, " ".join(cur_buf)))
    brick_hits = [
        {"line": sln, "snippet": f"en={ew}w cjk={cc} metrics={len(nums)}"}
        for sln, para in paras
        if ((ew := len(_EN_WORD_RE.findall(cl := _URL_RE.sub(" ", _MD_LINK_RE.sub(r"\1", para))))) >= 150 or (cc := len(_CJK_RE.findall(cl))) >= 260)
        and len(nums := _STAT_NUM_RE.findall(_BENIGN_NUM_RE.sub(" ", cl))) >= 8
    ]
    if brick_hits:
        findings.append(_mk_arch("ARCH-DENSE-BRICK", brick_hits[0]["line"], len(brick_hits), brick_hits))

    skip_level, cli_hits = 0, []
    for lineno, ln in outside:
        if mh := _HEADING_RE.match(ln):
            lvl = len(ln.lstrip()) - len(ln.lstrip().lstrip("#"))
            skip_level = lvl if _SETUP_HEADING_RE.search(mh.group(1)) else (0 if skip_level and lvl <= skip_level else skip_level)
            continue
        if skip_level:
            continue
        flags = list(_LONG_FLAG_RE.finditer(_URL_RE.sub(" ", ln)))
        cli_hits.extend(
            {"line": lineno, "snippet": m.group(0)[:48]} for m in flags
            if len(flags) >= 2 or "-" in m.group(1)[2:] or "=" in m.group(0) or m.group(1) in _INTERNAL_FLAGS
        )
    if len(cli_hits) >= 4:
        findings.append(_mk_arch("ARCH-CLI-NOISE", cli_hits[0]["line"], len(cli_hits), cli_hits))

    return {
        "mode": "archive", "audience": audience, "name": name, "ok": not findings,
        "status": "PASS" if not findings else "FAIL", "words": total_en, "cjk_chars": total_cjk,
        "finding_count": len(findings), "findings": findings,
        "rewrite_prescriptions": [_ARCH_RULE_META[f["code"]][1] for f in findings if f["code"] in _ARCH_RULE_META],
    }


def audit_archive_path(path: Path) -> dict[str, Any]:
    """Audit a Markdown archive file or directory of `.md` files (0 LLM tokens)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"archive target not found: {p}")
    if p.is_file():
        return {**audit_archive_markdown(p.read_text(encoding="utf-8-sig", errors="replace"), name=p.name), "path": str(p)}
    all_md = sorted(f for f in p.rglob("*.md") if f.is_file() and not any(part in _AR_SKIP_DIRS for part in f.relative_to(p).parts))
    md_files, skipped_ai = [], []
    for f in all_md:
        (skipped_ai if f.name.lower() in _AR_AI_STATE else md_files).append(f.relative_to(p).as_posix() if f.name.lower() in _AR_AI_STATE else f)
    all_findings, file_rows = [], []
    for f in md_files:
        rel = f.relative_to(p).as_posix()
        sub = audit_archive_markdown(f.read_text(encoding="utf-8-sig", errors="replace"), name=rel)
        file_rows.append({"file": rel, "audience": sub["audience"], "ok": sub["ok"], "finding_count": sub["finding_count"], "codes": [i["code"] for i in sub["findings"]]})
        all_findings.extend({**item, "file": rel} for item in sub["findings"])
    seen_codes = list(dict.fromkeys(i["code"] for i in all_findings))
    return {
        "mode": "archive", "name": p.name, "path": str(p), "files_checked": len(md_files), "skipped_ai_state": skipped_ai,
        "ok": not all_findings, "status": "PASS" if not all_findings else "FAIL", "finding_count": len(all_findings),
        "findings": all_findings, "files": file_rows,
        "rewrite_prescriptions": [_ARCH_RULE_META[c][1] for c in seen_codes if c in _ARCH_RULE_META],
    }


def format_archive_report(res: dict[str, Any]) -> str:
    lines = [f"PLAIN_CHECK [archive] status={res['status']} target={res['name']} findings={res['finding_count']}"]
    for f in res.get("findings") or []:
        loc = f"{f['file']}:L{f['line']}" if f.get("file") else f"L{f['line']}"
        lines.append(f"  - [{f['severity'].upper()}][{f['code']}] {loc} ({f['count']}) -> {f['prefer']}")
    if presc := (res.get("rewrite_prescriptions") or []):
        lines.append("Rewrite plan:")
        lines.extend(f"  {idx}. {step}" for idx, step in enumerate(presc, 1))
    return "\n".join(lines)



def check_archive(text: str, *, name: str = "note.md") -> dict[str, Any]:
    return audit_archive_markdown(text, name=name)


# ── Part 6: Unified Human Document Audit & Upstream Repair Plan ──────────────

def build_upstream_repair_plan(
    text: str, *, dag: dict[str, Any], smell: dict[str, Any],
    archive: dict[str, Any] | None = None, cloze: dict[str, Any] | None = None,
    entity_leaks: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Locate the earliest broken reading unit and prescribe upstream-first regeneration."""
    unwrapped = unwrap_outer_markdown_fence(text or "")
    slices = audit_prefix.build_causal_prefix_slices(unwrapped, mode="all_sections")
    total_lines = max(1, len(unwrapped.splitlines()))

    def _sec_idx(line_no: int) -> int:
        if not slices:
            return 1
        target_char = min(1.0, max(0.0, float(line_no) / total_lines)) * max(1, len(slices[-1]["visible_prefix"]))
        return next((idx for idx, sl in enumerate(slices, 1) if len(sl["visible_prefix"]) >= target_char), len(slices))

    sec_faults: dict[int, list[str]] = collections.defaultdict(list)
    earliest_line = total_lines + 1
    for f in dag.get("faults") or []:
        stitle = str(f.get("section") or "")
        s_idx = next((idx for idx, sl in enumerate(slices, 1) if stitle and stitle.lower() in sl["title"].lower()), 1)
        sec_faults[s_idx].append(f"{f['code']}: {f['detail']}")
        earliest_line = min(earliest_line, max(1, int(f.get("paragraph") or 1)))
    for f in smell.get("findings") or []:
        ln = int(f.get("line") or 1)
        sec_faults[_sec_idx(ln)].append(f"{f['code']} (L{ln}): {f['prescription']}")
        earliest_line = min(earliest_line, ln)
    for f in (archive.get("findings") or []) if (archive and not archive.get("ok", True)) else ():
        ln = int(f.get("line") or 1)
        sec_faults[_sec_idx(ln)].append(f"{f['code']} (L{ln}): {f['prefer']}")
        earliest_line = min(earliest_line, ln)
    for f in entity_leaks or ():
        ln = int(f.get("line") or 1)
        sec_faults[_sec_idx(ln)].append(f"{f['code']} (L{ln}): {f['detail']}")
        earliest_line = min(earliest_line, ln)
    if cloze and not cloze.get("ok", True):
        for idx, sl_row in enumerate(cloze.get("slices") or [], 1):
            jumps, stalls = sl_row.get("undefined_jumps") or [], sl_row.get("stranger_stalls") or []
            if jumps or stalls or not sl_row.get("can_follow_linearly", True):
                sec_faults[idx].append(f"BLIND_CLOZE_STALL: undefined forward jumps {[str(j.get('term') or '?') for j in jumps[:4] if isinstance(j, dict)] or len(stalls)}")
    if not sec_faults:
        return None
    k_star = min(sec_faults)
    sec_title = slices[k_star - 1]["title"] if (slices and k_star <= len(slices)) else f"Unit #{k_star}"
    return {
        "earliest_break_section": k_star, "earliest_break_title": sec_title,
        "earliest_line": 1 if earliest_line > total_lines else earliest_line,
        "issues_at_break": sec_faults[k_star][:6],
        "downstream_sections_affected": max(0, len(slices) - k_star + 1) if slices else 1,
        "strategy": "UPSTREAM_REGENERATE_FROM_BREAK",
        "forbidden_bandaids": ["inline_parenthetical_disclaimer_stuffing", "grammatical_subject_deletion_for_brevity", "mechanical_synonym_swap_without_restoring_prerequisite"],
        "instruction": f"Restore missing prerequisite or concrete motivation at `{sec_title}` (unit #{k_star}) and regenerate forward in natural reading order.",
    }


def audit_human_document(
    target_or_text: Path | str, *, name: str = "doc.md", genre: str = "auto",
    state: dict[str, Any] | None = None, blind_cloze: bool = False,
    model: str = "", out_dir: Path | None = None, runner: Any = None,
) -> dict[str, Any]:
    """Run unified Sequential Prefix DAG + AI-Smell + Archive Readability + Entity Leak audit on `.md` or `.tex`."""
    if isinstance(target_or_text, Path):
        kfs.assert_no_symlink_or_reparse(target_or_text)
        p = target_or_text.expanduser().resolve()
        raw_text, eff_name, path_str = p.read_text(encoding="utf-8-sig", errors="replace"), p.name, str(p)
    else:
        raw_text, eff_name, path_str = str(target_or_text or ""), name, None

    text = unwrap_outer_markdown_fence(raw_text)
    dag = audit_prefix.scan_causal_prefix_dag(text, state=state)
    doc_fmt = dag.get("doc_format") or ("latex" if eff_name.lower().endswith(".tex") else "markdown")
    eff_genre = infer_genre(text, name=eff_name, explicit=genre)
    smell = scan_human_ai_smell(text, genre=eff_genre, name=eff_name)
    archive = audit_archive_markdown(text, name=eff_name) if (doc_fmt == "markdown" and eff_genre != "paper_section") else {
        "ok": True, "finding_count": 0, "findings": [], "audience": "manuscript",
    }
    entity_leaks = find_entity_projection_leaks(text, state)

    cloze_res: dict[str, Any] | None = None
    if blind_cloze:
        rp = importlib.import_module("rds.doc.review_prefix")
        c_out = out_dir or Path(tempfile.mkdtemp(prefix="rds_doc_cloze_"))
        c_out.mkdir(parents=True, exist_ok=True)
        cloze_res = rp.run_causal_prefix_cloze(_scrub_for_outbound_model(text), mode="all_sections", out_dir=c_out, model=model, runner=runner)

    blocking: list[str] = [
        *(f"{f['code']}: {f['detail']}" for f in dag["faults"]),
        *(f"{f['code']} L{f['line']}: {f['snippet']}" for f in smell["findings"]),
        *(f"{f['code']} L{f['line']}: {f['prefer']}" for f in archive["findings"]),
        *(f"{f['code']} L{f['line']}: {f['detail']}" for f in entity_leaks),
    ]
    ok = not blocking and (cloze_res is None or bool(cloze_res.get("ok")))
    repair = None if ok else build_upstream_repair_plan(text, dag=dag, smell=smell, archive=archive, cloze=cloze_res, entity_leaks=entity_leaks)
    return {
        "schema": "rds.human_doc_audit.v1", "ok": ok, "name": eff_name, "path": path_str,
        "doc_format": doc_fmt, "genre": eff_genre, "blocking": blocking, "blocking_issues": blocking,
        "sequential_dag": dag, "ai_smell": smell, "entity_leaks": entity_leaks,
        "archive_readability": {"ok": archive["ok"], "audience": archive.get("audience", "human_note"), "finding_count": archive["finding_count"], "findings": archive["findings"]},
        "blind_cloze": cloze_res, "upstream_repair": repair,
    }


def audit_human_doc_path(
    target: Path, *, genre: str = "auto", include_state_docs: bool = False,
    state: dict[str, Any] | None = None, blind_cloze: bool = False, model: str = "",
) -> dict[str, Any]:
    """Audit a single `.md`/`.tex` file or recursively audit all human-facing docs in a directory."""
    kfs.assert_no_symlink_or_reparse(target)
    p = Path(target).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"human document target not found: {p}")
    if p.is_file():
        return audit_human_document(p, genre=genre, state=state, blind_cloze=blind_cloze, model=model)
    files: list[Path] = []
    skipped_state: list[str] = []
    for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
        cur_d = Path(dirpath)
        dirnames[:] = [dn for dn in sorted(dirnames) if dn not in _SKIP_SCAN_DIRS and not dn.startswith(".") and not kfs.is_reparse_or_link(cur_d / dn)]
        for fn in sorted(filenames):
            if not fn.lower().endswith((".md", ".markdown", ".tex")):
                continue
            cand = cur_d / fn
            if kfs.is_reparse_or_link(cand):
                continue
            if not include_state_docs and fn.lower() in _INTERNAL_STATE_DOCS:
                skipped_state.append(cand.relative_to(p).as_posix())
            else:
                files.append(cand)
    rows, failed_files = [], []
    for f in files:
        rel = f.relative_to(p).as_posix()
        sub = audit_human_document(f, name=rel, genre=genre, state=state, blind_cloze=blind_cloze, model=model)
        if not sub["ok"]:
            failed_files.append(rel)
        rows.append({
            "file": rel, "ok": sub["ok"], "genre": sub["genre"],
            "dag_faults": sub["sequential_dag"]["fault_count"],
            "ai_smell_findings": sub["ai_smell"]["finding_count"],
            "archive_findings": sub["archive_readability"]["finding_count"],
            "upstream_repair": sub["upstream_repair"],
        })
    return {
        "schema": "rds.human_doc_dir_audit.v1", "ok": not failed_files, "path": str(p), "files_checked": len(rows),
        "skipped_internal_state_docs": skipped_state, "failed_count": len(failed_files), "failed_files": failed_files, "files": rows,
    }


def format_audit_report(res: dict[str, Any]) -> str:
    if res.get("schema") == "rds.human_doc_dir_audit.v1":
        lines = [f"HUMAN_DOC_AUDIT [{'PASS' if res['ok'] else 'FAIL'}] checked={res['files_checked']} failed={res['failed_count']} path={res['path']}"]
        for row in res.get("files") or []:
            if not row["ok"]:
                lines.append(f"  - FAIL {row['file']} (dag={row['dag_faults']}, smell={row['ai_smell_findings']}, archive={row['archive_findings']})")
        return "\n".join(lines)
    lines = [
        f"HUMAN_DOC_AUDIT [{'PASS' if res['ok'] else 'FAIL'}] target={res['name']} genre={res['genre']} format={res['doc_format']} "
        f"dag={res['sequential_dag']['fault_count']} smell={res['ai_smell']['finding_count']} archive={res['archive_readability']['finding_count']}"
    ]
    lines.extend(f"  - [DAG][{f['code']}] {f['section']}: {f['detail']}" for f in res["sequential_dag"]["faults"])
    lines.extend(f"  - [SMELL][{f['code']}] L{f['line']}: `{f['snippet']}` -> {f['prescription']}" for f in res["ai_smell"]["findings"])
    lines.extend(f"  - [ARCH][{f['code']}] L{f['line']}: {f['prefer']}" for f in res["archive_readability"]["findings"])
    if rep := res.get("upstream_repair"):
        lines.append(f"  UPSTREAM REPAIR: {rep['instruction']}")
    return "\n".join(lines)


def check_handoff_human_readability(current: Any, *, state: dict[str, Any] | None = None) -> tuple[bool, str, str]:
    """Audit Markdown handoff payloads for sequential readability and zero AI smell."""
    if not (isinstance(current, Path) or (isinstance(current, str) and not current.lstrip().startswith("{"))):
        return True, "", ""
    raw_md = current.read_text(encoding="utf-8-sig", errors="replace") if isinstance(current, Path) else current
    h_name = current.name if isinstance(current, Path) else "handoff.md"
    doc_aud = audit_human_document(raw_md, name=h_name, genre="handoff", state=state)
    if doc_aud["ok"]:
        return True, h_name, ""
    codes = [*(f["code"] for f in doc_aud["sequential_dag"]["faults"]), *(f["code"] for f in doc_aud["ai_smell"]["findings"]),
             *(f["code"] for f in doc_aud["archive_readability"]["findings"]), *(f["code"] for f in doc_aud["entity_leaks"])]
    return False, h_name, f"handoff failed sequential/zero-AI-smell audit ({', '.join(codes[:4])}); rewrite cleanly via `rds doc rewrite`"


def _discover_dirty_human_docs(scan_dir: Path) -> list[Path]:
    win_kw = {"creationflags": kfs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            ["git", "-C", str(scan_dir), "status", "--porcelain", "-z", "-uall"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **win_kw,
        )
        top_p = subprocess.run(
            ["git", "-C", str(scan_dir), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **win_kw,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0 or top_p.returncode != 0 or not (top_p.stdout or "").strip():
        return []
    git_top, scan_res, found, seen = Path(top_p.stdout.strip()).resolve(), scan_dir.resolve(), [], set()
    entries, i = (proc.stdout or "").split("\0"), 0
    while i < len(entries):
        if len(ent := entries[i]) >= 4:
            code, rel = ent[:2], ent[3:].replace("\\", "/")
            if ("R" in code or "C" in code) and i + 1 < len(entries) and entries[i + 1]:
                i += 1
            cand = git_top / rel
            if os.path.lexists(str(cand)) and not kfs.is_reparse_or_link(cand):
                try:
                    c_res = cand.resolve()
                    if (
                        c_res.is_file() and c_res.is_relative_to(scan_res)
                        and is_auditable_human_relpath(c_res.relative_to(scan_res).as_posix(), include_tex=False)
                        and c_res not in seen
                    ):
                        seen.add(c_res)
                        found.append(c_res)
                except OSError:
                    pass
        i += 1
    return sorted(found)


def integrate_verify_human_doc(
    target: Path | None, checks_run: list[str], check_statuses: dict[str, str],
    errors: list[str], warnings: list[str], *, root: Path | None = None, state: dict[str, Any] | None = None,
) -> None:
    """Automatic `rds verify` gate for explicit `.md`/`.tex` targets AND newly written/dirty human `.md` deliverables."""
    del warnings
    cands: list[tuple[str, Path]] = []
    if target is not None and target.is_file() and target.suffix.lower() in (".md", ".markdown", ".tex"):
        cands = [(target.name, target)]
    else:
        scan_dir = target if (target is not None and target.is_dir()) else root
        if scan_dir is not None and scan_dir.is_dir():
            cands = [(p.relative_to(scan_dir.resolve()).as_posix(), p) for p in _discover_dirty_human_docs(scan_dir)]
    if not cands:
        return
    checks_run.append("human_doc")
    all_ok = True
    for label, p in cands:
        res = audit_human_document(p, name=label, state=state)
        if not res["ok"]:
            all_ok = False
        pfx = f"human_doc[{label}]" if len(cands) > 1 or (target is None or target.is_dir()) else "human_doc"
        errors.extend(f"{pfx}[{f['code']}]: {f['detail']}" for f in res["sequential_dag"]["faults"])
        errors.extend(f"{pfx}[{f['code']}] L{f['line']}: {f['snippet']}" for f in res["ai_smell"]["findings"])
        errors.extend(f"{pfx}[{f['code']}] L{f['line']}: {f['prefer']}" for f in res["archive_readability"]["findings"])
        errors.extend(f"{pfx}[{f['code']}] L{f['line']}: {f['detail']}" for f in res["entity_leaks"])
    check_statuses["human_doc"] = "PASS" if all_ok else "FAIL"


# ── Stage-Separated Polish Fact-Lock & Silent-Delete Diff Guard ─────────────

_FILE_BOUNDARY = "\n% --- RDS_FILE_BOUNDARY ---\n"
_RULE_ONLY_RE = re.compile(r"^(?:\\[a-z]*rule(?:\[[^\]]*\])?(?:\([^)]*\))?(?:\{[^}]*\})?|\\hline|\\cline\{[^}]*\}|\s)*$")
_LAYOUT_CMD_RE = re.compile(
    r"\\(?:vspace|hspace|vskip|hskip|linespread|arraystretch|scalebox)\*?(?:\[[^\]]*\])?\{[^{}]*\}"
    r"|\\(?:setlength|addtolength|resizebox|fontsize)\{[^{}]*\}\{[^{}]*\}"
    r"|\\renewcommand\*?\{\\arraystretch\}\{[^{}]*\}|\\includegraphics(?:\[[^\]]*\])*\{[^{}]*\}"
    r"|\\(?:tabcolsep|columnsep|textfloatsep|abovecaptionskip|belowcaptionskip)\s*=?\s*[-+]?\d*(?:\.\d+)?\s*(?:pt|em|ex|cm|mm|in)\b", re.I,
)
_TEX_DIM_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?\s*(?:pt|bp|pc|dd|cc|sp|em|ex|cm|mm|in|\\linewidth|\\textwidth|\\columnwidth|\\baselineskip)\b", re.I)
_NON_STAT_DESIG_RE = re.compile(r"\b(?:Top-[15]|[1234]PL|v[0-9]+(?:\.[0-9]+)?|fp(?:8|16|32|64)|bf16|int[48]|float(?:16|32|64)|2D|3D|16-?D|GPT-?[0-9a-zA-Z.]+|Llama-?[0-9.]+|Qwen[0-9.]*|ResNet-?\d+|CIFAR-?\d+|A100|H100|L4|T4|RTX\s*\d+|Stage\s*[0-9]+|Phase\s*[0-9]+|Table\s*\d+|Fig(?:ure)?\.?\s*\d+|Eq\.?\s*\(?\d+\)?|Sec(?:tion)?\.?\s*\d+(?:\.\d+)*|§\s*\d+(?:\.\d+)*)\b", re.I)
_PD_STAT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_\\\-])[+\-\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*\\%|%)?|(?<![A-Za-z0-9_\\\-])[+\-\u2212]?\.\d+(?:\s*\\%|%)?")
_NUM_RANGE_SEP_RE = re.compile(r"(?<=\d)\s*(?:--+|[\u2013\u2014])\s*(?=\d)")
_HEDGE_EN_RE = re.compile(r"\b(?:caveat|to\s+some\s+extent|to\s+a\s+limited\s+extent|within\s+the\s+scope\s+of\s+(?:this|our)|in\s+our\s+(?:tested|experimental)\s+setting|we\s+(?:acknowledge|caution|do\s+not\s+claim)\b|it\s+should\s+be\s+noted\s+that|may\s+not\s+(?:generali[sz]e|hold|transfer)|this\s+does\s+not\s+(?:imply|establish)|for\s+all\s+uniformly\s+Lipschitz|or\s+more\s+generally|under\s+the\s+regularity\s+condition)\b", re.I)
_HEDGE_ZH_RE = re.compile(r"尽管如此|虽然如此|仅在本文(?:设置|实验)下|并不声称|我们不声称|需要指出的是|可能无法泛化|在一定程度上|仅作为初步探索")
_LIMITATIONS_SEC_RE = re.compile(r"\\(?:sub)?section\*?\{[^}]*(?:Limitations?|局限性?)[^}]*\}(.*?)(?=\\(?:section|appendix|bibliography|end\{document\})\b|\Z)", re.S | re.I)


def extract_facts(raw_text: str) -> dict[str, Any]:
    _body = lambda c: (t.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0] if "\\begin{document}" in (t := tex_parse.strip_tex_comments(c)) else t)
    text = "\n\n".join(_body(c) for c in (raw_text.split(_FILE_BOUNDARY) if _FILE_BOUNDARY in raw_text else [raw_text]))
    _nw = lambda s: re.sub(r"\s+", " ", s).strip()
    math_blocks: Counter[str] = Counter(_nw(m.group(2)) for m in _MATH_ENV_RE.finditer(text))
    math_blocks.update(_nw(m.group(1)) for m in _BRACKET_MATH_RE.finditer(text))
    table_rows: Counter[str] = Counter()
    for m in _TAB_ENV_CAP_RE.finditer(text):
        start = tex_parse._skip_options(m.group(2), tex_parse._skip_args(m.group(2), tex_parse._skip_options(m.group(2), 0), 2 if m.group(1) in ("tabular*", "tabularx", "tabulary") else 1))
        for row in _split_top_level_rows(m.group(2)[start:]):
            if (nr := _nw(row)) and not _RULE_ONLY_RE.fullmatch(nr): table_rows[nr] += 1
    no_env = _TAB_ENV_CAP_RE.sub(" ", _BRACKET_MATH_RE.sub(" ", _MATH_ENV_RE.sub(" ", text)))
    prose = re.sub(r"\\(?:[cC]ref|ref|eqref|autoref|label|url|href|input|include)\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", _LAYOUT_CMD_RE.sub(" ", tex_parse.strip_cites(no_env, " ")))
    prose_nums = [m.group(0) for m in _PD_STAT_NUM_RE.finditer(_NUM_RANGE_SEP_RE.sub(" ", re.sub(r"[A-Za-z\\][_^]\{?[0-9]+\}?", " ", _NON_STAT_DESIG_RE.sub(" ", _TEX_DIM_RE.sub(" ", prose)))))]
    table_nums = [m.group(0) for row in table_rows for m in _PD_STAT_NUM_RE.finditer(_NUM_RANGE_SEP_RE.sub(" ", row))]
    p1_math, p1_parens = audit_prefix.page1_density(text, strip_cites_fn=tex_parse.strip_cites)
    abs_g = audit_narrative.measure_abstract(raw_text)
    _units = lambda s: len(re.findall(r"[A-Za-z]{2,}", c := re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", s))) + len(re.findall(r"[\u4e00-\u9fff]", c))
    return {
        "table_rows": table_rows, "math_blocks": math_blocks, "cites": set(tex_parse.cite_keys(text)), "prose_nums": prose_nums,
        "all_nums": set(prose_nums) | set(table_nums), "hedges": len(_HEDGE_EN_RE.findall(prose)) + len(_HEDGE_ZH_RE.findall(prose)),
        "limitations_units": sum(_units(m.group(1)) for m in _LIMITATIONS_SEC_RE.finditer(text)),
        "page1_math": p1_math, "page1_parens": p1_parens,
        "abstract_words": int(abs_g.get("words") or 0), "abstract_chars": int(abs_g.get("arxiv_chars") or 0), "abstract_max_sent": int(abs_g.get("max_sent_words") or 0),
    }


def compare_texts(
    old_text: str, new_text: str, *, stage: str = "language", scope_allowance: int = 0,
    changed_files: list[str] | None = None, allow_cite_changes: bool = False, allow_math_changes: bool = False,
    require_delete_approval: bool = False, max_hedge_delta: int = 2, max_limitations_delta: int = 80,
) -> dict[str, Any]:
    """Compare old vs. new manuscript text under stage-separated edit discipline (science|story|language|visual)."""
    if (eff_stage := (stage or "language").strip().lower()) not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; expected one of {STAGES}")
    old_f, new_f, file_cls = extract_facts(old_text), extract_facts(new_text), classify_changed_files(changed_files)
    evidence_files, errors, warnings = file_cls["results"] + file_cls["code"], [], []
    added_rows, removed_rows = list((new_f["table_rows"] - old_f["table_rows"]).elements()), list((old_f["table_rows"] - new_f["table_rows"]).elements())
    added_m, removed_m = list((new_f["math_blocks"] - old_f["math_blocks"]).elements()), list((old_f["math_blocks"] - new_f["math_blocks"]).elements())
    added_c, removed_c = sorted(new_f["cites"] - old_f["cites"]), sorted(old_f["cites"] - new_f["cites"])
    unexplained = sorted({tok for tok in new_f["prose_nums"] if not number_explained_by_old(tok, old_f["all_nums"])})
    hedge_delta, lim_delta = int(new_f["hedges"]) - int(old_f["hedges"]), int(new_f["limitations_units"]) - int(old_f["limitations_units"])
    table_changed = bool(added_rows or removed_rows)
    if eff_stage == "science":
        if hedge_delta > scope_allowance and not (evidence_files or added_m or table_changed): errors.append(f"SCOPE-SCI-DISCLAIMER: +{hedge_delta} hedge(s) without evidence change")
    elif eff_stage == "story":
        if evidence_files: errors.append(f"SCOPE-STORY-EVIDENCE: touched {', '.join(evidence_files[:4])}")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: {', '.join(unexplained[:10])}")
        if not allow_math_changes and added_m: errors.append(f"MATH_CHANGED: +{len(added_m)} equation(s)")
        if table_changed and unexplained: errors.append("TABLE_ROW_CHANGED: unexplained values")
        if hedge_delta > 0: errors.append(f"SCOPE-STORY-HEDGE: +{hedge_delta}")
        if not allow_cite_changes and (added_c or removed_c): warnings.append("CITE_CHANGED: story edit altered citations")
    elif eff_stage == "visual":
        if evidence_files: errors.append(f"SCOPE-VIS-EVIDENCE: touched {', '.join(evidence_files[:4])}")
        if table_changed: errors.append(f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)}")
        if not allow_math_changes and (added_m or removed_m): errors.append(f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)}")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: {', '.join(unexplained[:10])}")
        if hedge_delta > 0: errors.append(f"SCOPE-VIS-HEDGE: +{hedge_delta}")
    else:
        if evidence_files or file_cls["figures"]: errors.append(f"SCOPE-LANG-FILES: touched {', '.join((evidence_files + file_cls['figures'])[:4])}")
        if table_changed: errors.append(f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)}")
        if not allow_math_changes and (added_m or removed_m): errors.append(f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)}")
        if not allow_cite_changes and (added_c or removed_c): errors.append(f"CITE_CHANGED: added={added_c[:6]}, removed={removed_c[:6]}")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: {', '.join(unexplained[:10])}")
        if hedge_delta > max_hedge_delta: warnings.append(f"HEDGE_INCREASE: +{hedge_delta}")
    if lim_delta > max_limitations_delta: warnings.append(f"LIMITATIONS_BLOAT: +{lim_delta}")
    old_aw, new_aw, old_ac, new_ac, old_ams, new_ams = old_f["abstract_words"], new_f["abstract_words"], old_f["abstract_chars"], new_f["abstract_chars"], old_f["abstract_max_sent"], new_f["abstract_max_sent"]
    if (new_aw > 200 and new_aw > old_aw) or (new_ac > 1_920 and new_ac > old_ac) or (new_ams >= 50 and new_ams > old_ams) or (old_aw >= 180 and new_aw - old_aw >= 15):
        warnings.append(f"ABSTRACT_BLOAT: {old_aw}w/{old_ac}c -> {new_aw}w/{new_ac}c")
    p1_dm, p1_dp = int(new_f["page1_math"]) - int(old_f["page1_math"]), int(new_f["page1_parens"]) - int(old_f["page1_parens"])
    if eff_stage in ("story", "language", "visual") and (p1_dm >= 2 or p1_dp >= 2 or (p1_dm > 0 and p1_dp > 0 and p1_dm + p1_dp >= 3)):
        warnings.append(f"PAGE1-CREEP: +{p1_dm} inline math & +{p1_dp} paren(s)")
    deleted_sents = _detect_deleted_sentences(old_text, new_text) if eff_stage in ("story", "language", "visual") else []
    if deleted_sents:
        (errors if require_delete_approval else warnings).append(f"BEHAV-SENTENCE-DELETED: {len(deleted_sents)} sentence(s) deleted without explicit approval ({deleted_sents[0]['sentence'][:90]!r})")
    return {
        "passed": not errors, "stage": eff_stage, "errors": errors, "warnings": warnings,
        "metrics": {
            "table_rows_old": sum(old_f["table_rows"].values()), "table_rows_new": sum(new_f["table_rows"].values()),
            "math_blocks_old": sum(old_f["math_blocks"].values()), "math_blocks_new": sum(new_f["math_blocks"].values()),
            "cites_old": len(old_f["cites"]), "cites_new": len(new_f["cites"]), "unexplained_new_nums": unexplained,
            "hedge_delta": hedge_delta, "limitations_delta": lim_delta, "page1_math_delta": p1_dm, "page1_parens_delta": p1_dp,
            "abstract_words_old": old_aw, "abstract_words_new": new_aw, "deleted_sentences": deleted_sents,
            "changed_files": {k: v for k, v in file_cls.items() if v},
        },
    }


def compare_git_ref(
    target: Path, since_ref: str, *, head_ref: str | None = None, stage: str = "language", scope_allowance: int = 0,
    allow_cite_changes: bool = False, allow_math_changes: bool = False, require_delete_approval: bool = False,
) -> dict[str, Any]:
    """Compare manuscript `.tex`/`.md` files under `target` against `since_ref`."""
    tgt = target.expanduser().resolve()
    cwd = tgt if tgt.is_dir() else tgt.parent
    win = {"creationflags": kfs.WIN_NO_WINDOW} if os.name == "nt" else {}
    _git = lambda args: subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win)
    rp = _git(["rev-parse", "--show-toplevel"])
    if rp.returncode != 0 or not rp.stdout.strip(): raise RuntimeError(f"not inside a git repository: {cwd}")
    root = Path(rp.stdout.strip()).resolve()
    rel = tgt.relative_to(root).as_posix()
    def _tree(ref: str) -> str:
        ls = subprocess.run(["git", "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", ref, *([] if rel in ("", ".") else ["--", rel])], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win)
        if ls.returncode != 0: raise RuntimeError(f"git ls-tree {ref} failed: {ls.stderr.strip()}")
        chunks = [p.stdout.decode("utf-8-sig", errors="replace") for f in sorted(ln for ln in ls.stdout.splitlines() if ln.lower().endswith((".tex", ".md"))) if (p := subprocess.run(["git", "-c", "core.quotepath=false", "show", f"{ref}:{f}"], cwd=root, capture_output=True, check=False, **win)).returncode == 0]
        return _FILE_BOUNDARY.join(chunks)
    p_diff = subprocess.run(["git", "-c", "core.quotepath=false", "diff", "--name-only", f"{since_ref}..{head_ref}" if head_ref else since_ref], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win)
    changed = [ln.strip() for ln in (p_diff.stdout or "").splitlines() if ln.strip()] if p_diff.returncode == 0 else []
    res = compare_texts(_tree(since_ref), _tree(head_ref) if head_ref else _FILE_BOUNDARY.join(_collect_file_map(tgt).values()), stage=stage, scope_allowance=scope_allowance, changed_files=changed, allow_cite_changes=allow_cite_changes, allow_math_changes=allow_math_changes, require_delete_approval=require_delete_approval)
    res["since"], res["head"] = since_ref, head_ref or "WORKTREE"
    return res
