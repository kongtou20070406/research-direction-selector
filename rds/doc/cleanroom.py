"""Route-B Clean-Room Human Artifact Compiler, Vault Sanitizer & Layer-1 Identity Projection (`rds.doc.cleanroom`).

Unifies:
  1. Reversible placeholder vault & byte scrubbing (`sanitize_with_vault`, `restore_from_vault`,
     `sanitize_text_for_cleanroom`, `scrub_sensitive_bytes`, `scrub_bundle_bytes`).
  2. Layer-1 deterministic slot & anonymous-probe projection (`project_public_identities`) converting raw
     `machine_id` and `run_id` tokens to `<=4` promoted human slot names (`★/☆/△`) or plain TeX names.
  3. TopologicalFactSheet compilation, Kahn toposort, prerequisite DAG validation (`Prereq <= Known`),
     Semantic-Sentinel Fact-Parity locks, and isolated clean-room write/rewrite loops.
  4. White-Box Delivery Card rendering (`render_whitebox_delivery_card`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

import rds.doc.audit_prefix as audit_prefix
import rds.doc.audit_prose as audit_prose
import rds.doc.tex_parse as tex_parse
import rds.kernel.fs as kfs
import rds.kernel.profile as kprofile
import rds.kernel.state as kstate
import rds.kernel.workspace as kws
from rds.doc.audit_prose import (
    FRONTIER_DEFAULT_GENRES,
    GENRE_FUNNELS,
    VALID_GENRES,
    build_upstream_repair_plan,
    infer_genre,
    unwrap_outer_markdown_fence,
)

_HOST_PATH_SANITIZE_RE = re.compile(
    r"(?<=[\"'])[A-Za-z]:[/\\][^\r\n\"'`<>|*?]+(?=[\"'])"
    r"|(?<![A-Za-z0-9])[A-Za-z]:[/\\][^\r\n\"'`<>|*?()\s]+"
    r"|\\\\[A-Za-z0-9_.-]+\\[^\r\n\"'`<>|*?\s)]+"
    r"|(?<![A-Za-z0-9:/])/(?:Users|home|mnt|root|opt|tmp|private/tmp|var/folders)/[^\r\n\"'`<>|*?\s)]+"
)
_INLINE_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{25,})\b"
    r"|\bBearer\s+[A-Za-z0-9._\-]{16,}"
)
_KV_SECRET_RE = re.compile(
    r"((?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|secret[_-]?key|password)\s*[\"']?\s*[:=]\s*[\"']?)[^\"'\r\n\s,;]{8,}([\"']?)",
    re.I,
)
_CODENAME_SLUG_RE = re.compile(
    r"\b(?:exp\d*|run\d*|job\d*|abl(?:ation)?\d*|arm\d*|sweep\d*|trial\d*|ckpt\d*|variant\d*|cand\d*)"
    r"_[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b",
    re.I,
)
_HEADING_NUM_STRIP_RE = re.compile(
    r"(?m)^\s*#{1,6}\s+\d+(?:\.\d+)*\b|^\s*\d+[.)]\s+|\b(?:Section|Sec\.|Table|Tab\.|Figure|Fig\.|Theorem|Lemma|Step|Phase)\s*\d+(?:\.\d+)*\b"
    r"|第\s*\d+\s*(?:节|章|步|表|图|条)",
    re.I,
)
_NUM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])[-+]?(?:\d+\.\d+(?:[eE][-+]?\d+)?%?|\d+[eE][-+]?\d+|\d+\s*(?:%|pp|ms|GB|MB|x|×)|\b(?:n|k|N|T|S)\s*=\s*\d+)(?![A-Za-z0-9_]|\.\d)"
)
_UNCERTAINTY_RE = re.compile(
    r"(?:尚不明确|未必|可能|或许|推测|待证|不一定|\b(?:may|might|plausibly|unclear|unproven|conjecture|tentative)\b)", re.I,
)
_NEGATION_RE = re.compile(
    r"(?:不(?:能|会|再|足|支持|成立|收敛|显著|改善|提高)|未(?:能|见|过|证实)|无法|零增益|无显著|"
    r"\b(?:not|no|never|neither|cannot|without|fails?\s+to|does\s+not|did\s+not)\b)",
    re.I,
)
_CITE_KEY_RE = re.compile(r"\\cite[a-zA-Z*]*\{([^}]+)\}")
_PLACEHOLDER_TOKEN_RE = re.compile(r"<(?:HOST_PATH|PROJECT_ROOT|USER_HOME|REDACTED_SECRET)(?:_\d+)?>")
_FENCED_BLOCK_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$")
_DISPLAY_MATH_RE = re.compile(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$|\d+\b\s+(?:to|and|or|-)\s+\$)(?:\\.|[^$\\\n])+(?<!\\)\$")
_MD_LINK_FULL_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_WIKILINK_RE = re.compile(r"!?\[\[([^\]|\n]+)(?:\|[^\]]*)?\]\]")
_TEX_URL_RE = re.compile(r"\\(?:href|url)\{([^{}\s]+)\}")
_BARE_HTTP_RE = re.compile(r"https?://[^\s)>\]\"'`]+")
_LOCKED_MARKER_RE = re.compile(r"(?m)^---\s*(?:END\s+)?LOCKED\s+VERIFIED\s+PREFIX[^\n]*---\s*$")
_SLOT_GLYPHS_RE = re.compile(r"[★☆△]\s*")


def _norm_concept(tok: str) -> str:
    return re.sub(r"\s+", " ", str(tok or "").strip().lower())


# ── Part 1: Reversible Vault, Byte Scrubbing & Layer-1 Identity Projection ───

def sanitize_with_vault(
    text: str, *, project_root: Path | None = None, glossary: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Replace host paths and secrets with reversible indexed placeholders."""
    out, vault, counter = str(text or ""), {}, 0

    def _stash(tag: str, raw_val: str) -> str:
        nonlocal counter
        for k, v in vault.items():
            if v == raw_val:
                return k
        counter += 1
        tok = f"<{tag}_{counter}>"
        vault[tok] = raw_val
        return tok

    if project_root is not None:
        for root_s in sorted({str(project_root.resolve()), project_root.resolve().as_posix()}, key=len, reverse=True):
            if len(root_s) >= 4 and root_s in out:
                out = out.replace(root_s, _stash("PROJECT_ROOT", root_s))
    home_s = str(Path.home().resolve())
    for hs in sorted({home_s, Path(home_s).as_posix()}, key=len, reverse=True):
        if len(hs) >= 4 and hs in out:
            out = out.replace(hs, _stash("USER_HOME", hs))
    out = _INLINE_SECRET_RE.sub(lambda m: _stash("REDACTED_SECRET", m.group(0)), out)
    out = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{_stash('REDACTED_SECRET', m.group(0)[len(m.group(1)):len(m.group(0))-len(m.group(2))])}{m.group(2)}", out)
    out = _HOST_PATH_SANITIZE_RE.sub(lambda m: _stash("HOST_PATH", m.group(0)), out)
    for slug, plain in (glossary or {}).items():
        if slug and plain:
            out = re.sub(rf"\b{re.escape(slug)}\b", plain, out)
    return out, vault


def restore_from_vault(text: str, vault: dict[str, str]) -> tuple[bool, str, list[str]]:
    """Restore reversible local placeholders after clean-room rewrite; fail closed if any placeholder was lost."""
    out, missing = str(text or ""), []
    for tok, orig_val in vault.items():
        if tok not in out:
            missing.append(tok)
        else:
            out = out.replace(tok, orig_val)
    return not missing, out, missing


def sanitize_text_for_cleanroom(
    text: str, *, project_root: Path | None = None, glossary: dict[str, str] | None = None,
) -> str:
    """One-way clean-room sanitizer stripping host paths, secrets, and glossed slugs."""
    out = str(text or "")
    if project_root is not None:
        for root_s in sorted({str(project_root.resolve()), project_root.resolve().as_posix()}, key=len, reverse=True):
            if len(root_s) >= 4:
                out = out.replace(root_s, "<PROJECT_ROOT>")
    home_s = str(Path.home().resolve())
    for hs in sorted({home_s, Path(home_s).as_posix()}, key=len, reverse=True):
        if len(hs) >= 4:
            out = out.replace(hs, "<USER_HOME>")
    out = _HOST_PATH_SANITIZE_RE.sub("<HOST_PATH>", out)
    out = _INLINE_SECRET_RE.sub("<REDACTED_SECRET>", out)
    out = _KV_SECRET_RE.sub(r"\1<REDACTED_SECRET>\2", out)
    for slug, plain in (glossary or {}).items():
        if slug and plain:
            out = re.sub(rf"\b{re.escape(slug)}\b", plain, out)
    return out


def scrub_sensitive_bytes(data: bytes | str, *, project_root: Path | None = None) -> bytes:
    """Scrub host paths and secrets from UTF-8 text bytes while passing binary payloads safely."""
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    if b"\x00" in raw[:8192]:
        return raw
    try:
        dec = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw
    return sanitize_text_for_cleanroom(dec, project_root=project_root).encode("utf-8")


def scrub_bundle_bytes(data: bytes | str, *, project_root: Path | None = None) -> bytes:
    return scrub_sensitive_bytes(data, project_root=project_root)


def project_public_identities(
    raw_doc: str, *, state: dict[str, Any] | None = None, for_tex: bool = False,
) -> str:
    """Layer-1 deterministic projection: rewrite raw promoted `machine_id` and probe `run_id` into public human labels.

    When `for_tex=False` (Markdown / cards / chat): renders `★ <human_name>`, `☆ <human_name>`, `△ <human_name>`,
    and `<parent_slot> + <human_delta_phrase>` for anonymous probes.
    When `for_tex=True` (LaTeX manuscripts): strips slot glyphs (`★/☆/△`) and renders clean human names / phrases.
    """
    out = str(raw_doc or "")
    if not isinstance(state, dict) or not out:
        return _SLOT_GLYPHS_RE.sub("", out) if for_tex else out

    slots = state.get("slots") if isinstance(state.get("slots"), dict) else {}
    replacements: list[tuple[str, str]] = []
    slot_by_mid: dict[str, str] = {}

    def _register_slot(entry: Any, default_glyph: str) -> None:
        if not isinstance(entry, dict):
            return
        mid = str(entry.get("machine_id") or "").strip()
        hname = str(entry.get("human_name") or "").strip()
        glyph = str(entry.get("slot") or default_glyph).strip() or default_glyph
        if not hname:
            return
        label = hname if for_tex else f"{glyph} {hname}"
        if mid:
            slot_by_mid[mid] = glyph
            replacements.append((mid, label))
        if rid := str(entry.get("run_id") or "").strip():
            replacements.append((rid, label))
        for alias in entry.get("aliases") or []:
            if a_s := str(alias).strip():
                replacements.append((a_s, label))

    _register_slot(slots.get("champion"), "★")
    _register_slot(slots.get("baseline"), "☆")
    for ch in slots.get("challengers") or []:
        _register_slot(ch, "△")

    for probe in state.get("anonymous_probes") or []:
        if not isinstance(probe, dict):
            continue
        rid = str(probe.get("run_id") or "").strip()
        delta = str(probe.get("human_delta_phrase") or "").strip()
        parent_id = str(probe.get("parent_id") or "").strip()
        parent_glyph = slot_by_mid.get(parent_id, "★")
        if rid and delta:
            plabel = delta if for_tex else f"{parent_glyph} + {delta}"
            replacements.append((rid, plabel))

    for token, replacement in sorted(replacements, key=lambda kv: len(kv[0]), reverse=True):
        out = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", lambda _m, r=replacement: r, out)
    if for_tex:
        out = _SLOT_GLYPHS_RE.sub("", out)
    return out


# ── Part 2: TopologicalFactSheet DAG Validation & Fact-Parity Locks ──────────

def canonicalize_fact_sheet(sheet: dict[str, Any]) -> dict[str, Any]:
    """Allowlist strictly canonical `TopologicalFactSheet` fields so unvalidated metadata never leaks."""
    raw_gloss = sheet.get("term_glossary") if isinstance(sheet.get("term_glossary"), dict) else {}
    gloss = {str(k): str(v) for k, v in raw_gloss.items() if str(k).strip() and str(v).strip()}
    units_out: list[dict[str, Any]] = []
    for idx, u in enumerate(sheet.get("units") or []):
        if not isinstance(u, dict):
            continue
        reqs = u.get("requires") if u.get("requires") is not None else (u.get("prereqs") or [])
        provs = u.get("provides") if u.get("provides") is not None else (u.get("introduces") or [])
        units_out.append({
            "id": str(u.get("id") or f"U{idx + 1}"), "heading": str(u.get("heading") or f"Section {idx + 1}"),
            "role": str(u.get("role") or "mechanism"),
            "requires": [str(x) for x in reqs if str(x).strip()],
            "provides": [str(x) for x in provs if str(x).strip()],
            "concrete_anchor": str(u.get("concrete_anchor") or ""),
            "facts": [str(f) for f in (u.get("facts") or []) if str(f).strip()],
        })
    return {
        "schema": "rds.human_doc_factsheet.v1", "genre": infer_genre(explicit=str(sheet.get("genre") or "general")),
        "title": str(sheet.get("title") or "Document"),
        "reader_baseline": [str(x) for x in (sheet.get("reader_baseline") or []) if str(x).strip()],
        "term_glossary": gloss, "units": units_out,
    }


def _check_sensitive_blob(label: str, blob: str, glossed_low: set[str], errors: list[str]) -> None:
    if _HOST_PATH_SANITIZE_RE.search(blob):
        errors.append(f"FACT_SHEET_HOST_PATH_LEAK[{label}]: sanitize local host paths before clean-room writing")
    if _INLINE_SECRET_RE.search(blob) or _KV_SECRET_RE.search(blob):
        errors.append(f"FACT_SHEET_SECRET_LEAK[{label}]: redact credentials/API tokens before clean-room writing")
    for sm in _CODENAME_SLUG_RE.finditer(blob):
        if _norm_concept(sm.group(0)) not in glossed_low:
            errors.append(f"FACT_SHEET_UNGLOSSED_CODENAME[{label}]: internal slug `{sm.group(0)}` must be replaced or mapped in `term_glossary`")


def validate_fact_sheet_dag(
    sheet: dict[str, Any] | list[dict[str, Any]], *, audience_known: set[str] | None = None,
) -> dict[str, Any] | list[str]:
    """Verify `Prereq(U_k) <= reader_baseline U union_{j<k} Provides(U_j)`.

    Accepts either:
      - `list[dict]` (unit list with `prereqs`/`requires` and `introduces`/`provides`) -> returns `list[str]` errors.
      - `dict` (`TopologicalFactSheet` object) -> returns `{"ok": bool, "errors": list[str], "unit_count": int}`.
    """
    if isinstance(sheet, list):
        known = {_norm_concept(x) for x in (audience_known or set()) if str(x).strip()}
        errs: list[str] = []
        for idx, u in enumerate(sheet, 1):
            if not isinstance(u, dict):
                errs.append(f"MALFORMED_UNIT[{idx}]: unit must be an object")
                continue
            uid = str(u.get("id") or f"U{idx}")
            reqs = u.get("prereqs") if u.get("prereqs") is not None else (u.get("requires") or [])
            provs = u.get("introduces") if u.get("introduces") is not None else (u.get("provides") or [])
            missing = [str(r) for r in reqs if (nr := _norm_concept(r)) and nr not in known]
            if missing:
                errs.append(f"TOPOLOGICAL_PREREQ_VIOLATION[{uid}]: undefined prerequisite(s) {missing}")
            known.update(_norm_concept(p) for p in provs if str(p).strip())
        return errs

    errors: list[str] = []
    if not isinstance(sheet, dict):
        return {"ok": False, "errors": ["INVALID_FACT_SHEET: root must be a JSON object"], "unit_count": 0}
    raw_units = sheet.get("units")
    if not isinstance(raw_units, list) or not raw_units:
        return {"ok": False, "errors": ["EMPTY_FACT_SHEET: `units` must be a non-empty ordered list"], "unit_count": 0}
    if sheet.get("toposort_cycle_detected"):
        errors.append("TOPOLOGICAL_DEPENDENCY_CYCLE: circular prerequisite dependencies among units")

    raw_rb = sheet.get("reader_baseline")
    if raw_rb is not None and not isinstance(raw_rb, list):
        errors.append("MALFORMED_LIST_FIELD[reader_baseline]: `reader_baseline` must be a list of strings")
        raw_rb = []
    glossary = sheet.get("term_glossary") if isinstance(sheet.get("term_glossary"), dict) else {}
    glossed_low = {_norm_concept(k) for k in glossary}
    _check_sensitive_blob("META", " ".join([str(sheet.get("title") or ""), *[str(x) for x in (raw_rb or [])], *[str(v) for v in glossary.values()]]), glossed_low, errors)

    baseline = {_norm_concept(x) for x in (raw_rb or []) if str(x).strip()} | {_norm_concept(x) for x in (audience_known or set()) if str(x).strip()}
    all_providers: dict[str, int] = {}
    for idx, u in enumerate(raw_units):
        if not isinstance(u, dict):
            errors.append(f"MALFORMED_UNIT[{idx + 1}]: unit must be an object")
            continue
        uid_i = str(u.get("id") or f"U{idx + 1}")
        for lfield in ("requires", "provides", "facts"):
            if (fval := u.get(lfield)) is not None and not isinstance(fval, list):
                errors.append(f"MALFORMED_LIST_FIELD[{uid_i}.{lfield}]: `{lfield}` must be a list of strings")
        provs_raw = u.get("provides") if isinstance(u.get("provides"), list) else (u.get("introduces") if isinstance(u.get("introduces"), list) else [])
        for p in provs_raw:
            if np := _norm_concept(p):
                all_providers.setdefault(np, idx)

    known = set(baseline)
    for idx, u in enumerate(raw_units):
        if not isinstance(u, dict):
            continue
        uid = str(u.get("id") or f"U{idx + 1}")
        if idx == 0 and not str(u.get("concrete_anchor") or "").strip():
            errors.append(f"MISSING_OPENING_ANCHOR[{uid}]: Unit 1 must declare a `concrete_anchor`")
        reqs_l = u.get("requires") if isinstance(u.get("requires"), list) else (u.get("prereqs") if isinstance(u.get("prereqs"), list) else [])
        provs_l = u.get("provides") if isinstance(u.get("provides"), list) else (u.get("introduces") if isinstance(u.get("introduces"), list) else [])
        facts_l = u.get("facts") if isinstance(u.get("facts"), list) else []
        for req in reqs_l:
            nr = _norm_concept(req)
            if not nr or nr in known:
                continue
            prov_idx = all_providers.get(nr)
            if prov_idx is not None and prov_idx > idx:
                errors.append(f"TOPOLOGICAL_PREREQ_INVERSION[{uid}]: requires `{req}` at unit #{idx + 1}, introduced later at unit #{prov_idx + 1}")
            elif prov_idx == idx:
                errors.append(f"SELF_PREREQ_CYCLE[{uid}]: unit cannot both require and first provide `{req}`")
            else:
                errors.append(f"TOPOLOGICAL_MISSING_PREREQ[{uid}]: requires `{req}` neither in `reader_baseline` nor provided earlier")
        _check_sensitive_blob(uid, " ".join([str(u.get("heading") or ""), str(u.get("concrete_anchor") or ""), *[str(f) for f in facts_l]]), glossed_low, errors)
        known.update(np for p in provs_l if (np := _norm_concept(p)))
    return {"ok": not errors, "errors": errors, "unit_count": len(raw_units)}


def toposort_fact_sheet(sheet: dict[str, Any]) -> dict[str, Any]:
    """Deterministically reorder `sheet['units']` via stable Kahn topological sort; flag cycles explicitly."""
    if not isinstance(sheet, dict) or not isinstance(sheet.get("units"), list) or any(not isinstance(u, dict) for u in sheet["units"]):
        return dict(sheet) if isinstance(sheet, dict) else {}
    units = [dict(u) for u in sheet["units"]]
    if len(units) <= 1:
        return dict(sheet)
    baseline = {_norm_concept(x) for x in (sheet.get("reader_baseline") or []) if str(x).strip()}
    providers: dict[str, int] = {}
    for idx, u in enumerate(units):
        for p in (u.get("provides") or u.get("introduces") or []):
            if (np := _norm_concept(p)) and np not in baseline:
                providers.setdefault(np, idx)
    adj, indeg, has_self = {i: set() for i in range(len(units))}, {i: 0 for i in range(len(units))}, False
    for idx, u in enumerate(units):
        for req in (u.get("requires") or u.get("prereqs") or []):
            p_idx = providers.get(_norm_concept(req))
            if p_idx == idx: has_self = True
            elif p_idx is not None and idx not in adj[p_idx]: adj[p_idx].add(idx); indeg[idx] += 1
    ready, order = sorted(i for i, d in indeg.items() if d == 0), []
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for nxt in sorted(adj[cur]):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt); ready.sort()
    out = dict(sheet)
    if has_self or len(order) != len(units):
        out["toposort_cycle_detected"] = True
        return out
    out.pop("toposort_cycle_detected", None)
    out["units"] = [units[i] for i in order]
    return out


_ENTITY_BIND_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_-]{0,24})(?:\s+(?:scored|achieved|attained|reached|yielded|obtained|gets?|has|had|is|was|at)\s+|\s*[=:]\s*)"
    r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?)",
    re.I,
)
_ENTITY_DIRECT_RE = re.compile(
    r"(?:^|[\s(,;|])([A-Z][A-Za-z0-9_-]{0,24})\s+([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?)(?![A-Za-z0-9_]|\.\d)"
)
_ENTITY_STOPWORDS = frozenset({
    "it", "this", "that", "there", "here", "we", "they", "which", "who", "when", "where", "loss",
    "error", "rate", "score", "value", "step", "steps", "run", "runs", "seed", "seeds", "sample", "samples",
    "table", "tab", "figure", "fig", "section", "sec", "equation", "eq", "theorem", "lemma", "proposition",
    "corollary", "definition", "algorithm", "appendix", "chapter", "part", "phase", "round", "epoch",
    "layer", "stage", "tier", "gate", "wave", "pass", "top", "best", "only", "about", "around", "over",
    "under", "below", "above", "after", "before", "within", "during", "between", "from", "to", "by", "of",
    "in", "on", "for", "with", "at", "per", "all", "both", "each", "every", "some", "any", "no", "not",
    "than", "then", "and", "or", "but", "if", "as", "the", "an", "note", "see", "use", "using", "uses",
    "used", "set", "sets", "add", "keep", "drop", "total", "mean", "max", "min", "avg", "std", "ci",
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
})


def _extract_entity_bindings(text: str) -> dict[str, set[str]]:
    bindings: dict[str, set[str]] = {}
    for clause in re.split(r"(?:(?<!\d)\.(?!\d)|[;!?。！？\n])+", text):
        for m in _ENTITY_BIND_RE.finditer(clause):
            raw_ent = m.group(1).strip()
            ent = raw_ent.lower()
            val = re.sub(r"\s+", "", m.group(2).strip())
            if ent and ent not in _ENTITY_STOPWORDS and not (raw_ent == "a"):
                bindings.setdefault(ent, set()).add(val)
        for seg in re.split(r"[,|]+", clause):
            for m in _ENTITY_DIRECT_RE.finditer(seg):
                raw_ent = m.group(1).strip()
                ent = raw_ent.lower()
                val = re.sub(r"\s+", "", m.group(2).strip())
                tail = seg[m.end() :].lstrip()
                if raw_ent == "A" and re.match(r"^[a-z]{3,}\b", tail):
                    continue
                if ent and ent not in _ENTITY_STOPWORDS:
                    bindings.setdefault(ent, set()).add(val)
    return bindings


def extract_semantic_sentinels(text: str) -> dict[str, Any]:
    """Extract factual token sets (numbers, entity-value bindings, math, links, citations, polarity, modality)."""
    raw = unwrap_outer_markdown_fence(text or "")
    no_code = _FENCED_BLOCK_RE.sub(" ", raw)
    no_sec_nums = _HEADING_NUM_STRIP_RE.sub(" ", _BARE_HTTP_RE.sub(" ", _MD_LINK_FULL_RE.sub(" ", no_code)))
    num_list = [re.sub(r"\s+", "", m.group(0).strip()) for m in _NUM_TOKEN_RE.finditer(no_sec_nums)]
    nums = sorted(set(num_list))
    ent_binds = _extract_entity_bindings(no_sec_nums)
    no_curr = audit_prefix._mask_currency_dollars(no_code)
    maths = sorted({re.sub(r"\s+", "", m.group(0).strip("$")) for m in [*_DISPLAY_MATH_RE.finditer(no_curr), *_INLINE_MATH_RE.finditer(no_curr)] if len(m.group(0).strip("$").strip()) >= 2})
    links = set()
    for pat in (_MD_LINK_FULL_RE, _WIKILINK_RE, _TEX_URL_RE):
        links.update(m.group(1).strip().rstrip(".,;:") for m in pat.finditer(no_code) if m.group(1).strip())
    links.update(m.group(0).rstrip(".,;:)]") for m in _BARE_HTTP_RE.finditer(_MD_LINK_FULL_RE.sub(" ", _TEX_URL_RE.sub(" ", no_code))))
    cites = sorted({c.strip() for m in _CITE_KEY_RE.finditer(no_code) for c in m.group(1).split(",") if c.strip()})
    sents = [s.strip() for s in re.split(r"(?:(?<!\d)\.(?!\d)|[!?。！？\n])+", audit_prose._mask_protected_spans(raw)) if len(s.strip()) >= 12]
    unc_cnt, neg_cnt = len(_UNCERTAINTY_RE.findall(no_code)), len(_NEGATION_RE.findall(no_code))
    return {
        "numbers": nums, "entity_bindings": {k: sorted(v) for k, v in sorted(ent_binds.items())},
        "math_exprs": maths, "links": sorted(links), "citations": cites,
        "uncertainty_count": unc_cnt, "negation_count": neg_cnt, "has_uncertainty": unc_cnt > 0, "clause_count": len(sents),
    }


def verify_fact_parity(source: str | dict[str, Any], candidate_text: str, *, allow_sentence_delete: bool = False) -> dict[str, Any]:
    """Fail-closed parsed-token parity check guarding numbers, entity-value bindings, math, links, citations, negation, and modality."""
    if isinstance(source, dict):
        parts = [str(source.get("title") or "")]
        for u in source.get("units") or []:
            if isinstance(u, dict):
                parts.extend([str(u.get("concrete_anchor") or ""), *(str(f) for f in (u.get("facts") or []))])
        src_sent, is_rewrite = extract_semantic_sentinels("\n".join(parts)), False
    else:
        src_sent, is_rewrite = extract_semantic_sentinels(str(source or "")), True
    cand_sent = extract_semantic_sentinels(unwrap_outer_markdown_fence(candidate_text or ""))
    errors: list[str] = []
    src_num_set, cand_num_set = set(src_sent["numbers"]), set(cand_sent["numbers"])
    if miss_n := [n for n in src_sent["numbers"] if n not in cand_num_set]:
        errors.append(f"FACT_NUMBER_LOST: missing numeric sentinel(s) {', '.join(miss_n[:6])}")
    if src_num_set and (extra_n := [n for n in cand_sent["numbers"] if n not in src_num_set]):
        errors.append(f"FACT_NUMBER_FABRICATED: ungrounded numeric value(s) {', '.join(extra_n[:6])}")
    src_eb, cand_eb = src_sent.get("entity_bindings") or {}, cand_sent.get("entity_bindings") or {}
    for ent, s_vals in src_eb.items():
        c_vals = cand_eb.get(ent)
        if c_vals and set(c_vals) != set(s_vals):
            errors.append(f"FACT_ENTITY_VALUE_SWAP: `{ent}` changed from {s_vals} to {c_vals}")
        elif not c_vals:
            errors.append(f"FACT_ENTITY_LOST: `{ent}` ({s_vals}) missing in candidate")
    if (src_eb or src_num_set) and (new_ents := [f"{e}={cand_eb[e]}" for e in cand_eb if e not in src_eb]):
        errors.append(f"FACT_ENTITY_FABRICATED: ungrounded entity binding(s) {', '.join(new_ents[:4])}")
    if miss_m := [m for m in src_sent["math_exprs"] if m not in set(cand_sent["math_exprs"])]:
        errors.append(f"FACT_MATH_LOST: missing formula sentinel(s) {', '.join(miss_m[:4])}")
    if miss_l := [lk for lk in src_sent["links"] if lk not in set(cand_sent["links"])]:
        errors.append(f"FACT_LINK_LOST: missing link/wikilink target(s) {', '.join(miss_l[:4])}")
    if miss_c := [c for c in src_sent["citations"] if c not in set(cand_sent["citations"])]:
        errors.append(f"FACT_CITATION_LOST: missing citation key(s) {', '.join(miss_c[:4])}")
    if src_sent["uncertainty_count"] > 0 and cand_sent["uncertainty_count"] == 0:
        errors.append("FACT_EPISTEMIC_OVERCLAIM: candidate dropped all uncertainty qualifiers")
    if is_rewrite and src_sent["negation_count"] > 0 and cand_sent["negation_count"] == 0:
        errors.append("FACT_NEGATION_POLARITY_LOST: candidate dropped all negations")
    if is_rewrite and not allow_sentence_delete and src_sent["clause_count"] >= 4 and cand_sent["clause_count"] < int(src_sent["clause_count"] * 0.65):
        errors.append(f"SILENT_CONTENT_DROP: clause count dropped {src_sent['clause_count']} -> {cand_sent['clause_count']}")
    return {"ok": not errors, "errors": errors, "source_sentinels": src_sent, "candidate_sentinels": cand_sent}


# ── Part 3: Clean-Room Compiler, Isolated Write/Rewrite & White-Box Card ─────

def _atomic_write_safe(dest: Path, text: str, *, expected_prev_sha256: str = "") -> None:
    kfs.assert_no_symlink_or_reparse(dest, check_leaf=os.path.lexists(str(dest)))
    out_p = dest.expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    if expected_prev_sha256 and (hashlib.sha256(out_p.read_bytes()).hexdigest() if out_p.is_file() else "") != expected_prev_sha256:
        raise RuntimeError("CONCURRENT_SOURCE_MODIFIED: target file changed on disk during clean-room rewrite")
    fd, tmp_s = tempfile.mkstemp(prefix=f".{out_p.name}.", suffix=".tmp", dir=str(out_p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        if expected_prev_sha256 and (hashlib.sha256(out_p.read_bytes()).hexdigest() if out_p.is_file() else "") != expected_prev_sha256:
            raise RuntimeError("CONCURRENT_SOURCE_MODIFIED: target file changed on disk before commit")
        os.replace(tmp_s, str(out_p))
    except Exception:
        Path(tmp_s).unlink(missing_ok=True)
        raise


def _stitch_locked_prefix(locked_prefix: str, raw_suffix: str) -> tuple[bool, str]:
    clean_suf = _LOCKED_MARKER_RE.sub("", unwrap_outer_markdown_fence(raw_suffix or "").strip()).strip()
    if not locked_prefix.strip():
        return bool(clean_suf), (clean_suf + "\n" if clean_suf else "")
    lp = locked_prefix.strip()
    if clean_suf.startswith(lp):
        clean_suf = clean_suf[len(lp) :].lstrip()
    else:
        lp_first = lp.splitlines()[0].strip()
        if lp_first.startswith("# ") and clean_suf.startswith(lp_first):
            rest_lp = lp[len(lp_first) :].strip()
            after_h1 = clean_suf[len(lp_first) :].lstrip()
            if rest_lp and after_h1.startswith(rest_lp):
                clean_suf = after_h1[len(rest_lp) :].lstrip()
            else:
                return False, ""
    return (True, f"{lp}\n\n{clean_suf}\n") if clean_suf else (False, "")


def select_cleanroom_model(genre: str, *, tier: str = "auto", explicit_model: str = "") -> str:
    if explicit_model.strip():
        return explicit_model.strip()
    eff_tier = (tier or "auto").strip().lower()
    if eff_tier == "frontier" or (eff_tier == "auto" and genre in FRONTIER_DEFAULT_GENRES):
        return kprofile.role_model("cross-family-reviewer", skill="paper-write") or "gpt-6.3-astra"
    return kprofile.role_model("pi-worker", skill="paper-write") or "stepthesis/step-5"


def compile_fact_sheet_from_source(
    target: Path | None = None, *, genre: str = "auto", title: str = "", glossary: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Extract a sanitized `TopologicalFactSheet` from an existing `.md`/`.tex` file or project directory."""
    if target is not None:
        kfs.assert_no_symlink_or_reparse(target)
    ws = kws.discover_workspace(target)
    proj_root = Path(ws["project_root"]).resolve()
    eff_target = target.expanduser().resolve() if target is not None else proj_root

    if eff_target.is_file():
        raw = sanitize_text_for_cleanroom(eff_target.read_text(encoding="utf-8-sig", errors="replace"), project_root=proj_root, glossary=glossary)
        eff_genre = infer_genre(raw, name=eff_target.name, explicit=genre)
        slices = audit_prefix.build_causal_prefix_slices(raw, mode="all_sections")
        units, seen_vars = [], set()
        for idx, sl in enumerate(slices, 1):
            span = sl["focus_span"].strip()
            lines = [ln.strip() for ln in span.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            heading = sl["title"].split(": ", 1)[-1].split(" (0 bytes", 1)[0][:90]
            local_defs = sorted(audit_prefix._extract_vars_outside_spans(span, []))
            used_vars = sorted({m.group(1) for im in _INLINE_MATH_RE.finditer(audit_prefix._mask_currency_dollars(span)) for m in re.finditer(r"\b([a-zA-Z])\b", im.group(0))})
            reqs = [f"var:{v}" for v in used_vars if f"var:{v}" in seen_vars and v not in local_defs]
            provs = [f"sec_{idx}", *(f"var:{v}" for v in local_defs)]
            seen_vars.update(f"var:{v}" for v in local_defs)
            units.append({"id": f"U{idx}", "heading": heading, "role": "problem" if idx == 1 else ("boundary" if idx == len(slices) else "mechanism"),
                          "requires": reqs, "provides": provs, "concrete_anchor": (lines[0][:220] if lines else heading), "facts": lines[:60]})
        if not units:
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            units = [{"id": "U1", "heading": title or eff_target.stem, "role": "problem", "requires": [], "provides": ["opening"], "concrete_anchor": (lines[0][:220] if lines else eff_target.stem), "facts": lines[:60]}]
        return {"schema": "rds.human_doc_factsheet.v1", "genre": eff_genre, "title": title or eff_target.stem, "reader_baseline": ["domain basics"], "term_glossary": dict(glossary or {}), "units": units}

    eff_genre = genre if (genre in VALID_GENRES and genre != "auto") else "handoff"
    goal_p = eff_target / "GOAL.md"
    goal_lines = [ln.strip().lstrip("#-* ").strip() for ln in (goal_p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if goal_p.is_file() else []) if ln.strip()]
    prog = kfs.read_json_safe(eff_target / "program.json") or {}
    _san = lambda s: sanitize_text_for_cleanroom(s, project_root=proj_root, glossary=glossary)
    confirmed = [_san(str(p.get("title") or p.get("id") or "")) for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("status") or "").lower() in ("confirmed", "proved")]
    falsified = [_san(str(p.get("title") or p.get("id") or "")) for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("status") or "").lower() in ("falsified", "refuted")]
    anchor0 = _san(goal_lines[0] if goal_lines else f"{eff_target.name} core problem and verified status")
    return {
        "schema": "rds.human_doc_factsheet.v1", "genre": eff_genre, "title": title or eff_target.name,
        "reader_baseline": [], "term_glossary": dict(glossary or {}),
        "units": [
            {"id": "U1", "heading": "Problem & Core Verdict", "role": "problem", "requires": [], "provides": ["core_problem", "headline_verdict"], "concrete_anchor": anchor0, "facts": [_san(x) for x in (goal_lines[:6] or [anchor0])]},
            {"id": "U2", "heading": "Verified Mechanisms & Evidence", "role": "evidence", "requires": ["core_problem"], "provides": ["verified_mechanisms"], "concrete_anchor": confirmed[0] if confirmed else "Primary verified baseline comparison", "facts": confirmed[:15] or ["No confirmed propositions recorded yet."]},
            {"id": "U3", "heading": "Boundaries, Dead Ends & Next Check", "role": "boundary", "requires": ["verified_mechanisms"], "provides": ["scope_boundaries"], "concrete_anchor": falsified[0] if falsified else "Explicit validity boundary and next falsification test", "facts": falsified[:15] or ["Document explicit failure regime before expanding scope."]},
        ],
    }


def build_cleanroom_writer_prompt(
    sheet: dict[str, Any], *, preserved_prefix: str = "", start_unit_idx: int = 0, repair_note: str = "",
) -> str:
    """Build plain, jargon-free writer prompt exposing ONLY the sanitized fact sheet and genre funnel."""
    genre = infer_genre(explicit=str(sheet.get("genre") or "general"))
    funnel = GENRE_FUNNELS.get(genre) or GENRE_FUNNELS.get("general") or {"label": "Sequential Human Document", "sequence": [], "anti_patterns": ""}
    seq_lines = "\n".join(f"  {ln}" for ln in (funnel.get("sequence") or []))
    prefix_blk = (
        f"\n--- LOCKED VERIFIED PREFIX (READ-ONLY CONTEXT; OUTPUT ONLY THE CONTINUATION STARTING AT UNIT #{start_unit_idx + 1}, DO NOT REPEAT THIS PREFIX) ---\n"
        f"{preserved_prefix.strip()}\n--- END LOCKED VERIFIED PREFIX ---\n"
        if preserved_prefix.strip() else ""
    )
    rep_blk = f"\nUPSTREAM REPAIR REQUIREMENT: {repair_note}\n" if repair_note else ""
    return (
        "You are a technical author writing directly from the attached sanitized fact sheet for a first-time reader.\n"
        "RULES:\n"
        "1. Sequential order: each sentence may rely only on the reader baseline or concepts already introduced in earlier paragraphs. Never jump ahead to later definitions or unglossed shorthands.\n"
        "2. Concrete opening and direct verbs: open with the actual problem, failure case, or measured result. Use ordinary verbs (test, measure, bound, replace); avoid era clichés, abstract packaging, staged triple contrasts, and hollow optimistic endings.\n"
        "3. Exact fact conservation: keep every number, percentage, formula, link, citation, negation, and uncertainty qualifier from the fact sheet unchanged. Do not invent facts.\n"
        "4. Clear layout: use short transitions and <=5-row tables instead of stacking parenthetical caveats in one paragraph.\n"
        f"Target Genre: `{genre}` — {funnel.get('label', genre)}\n{seq_lines}\nAvoid: {funnel.get('anti_patterns', '')}\n"
        f"{rep_blk}{prefix_blk}"
        "Output ONLY the raw Markdown or LaTeX text without outer code fences or chat preambles.\n"
    )


def _default_cleanroom_dispatch(prompt: str, context_name: str, context_body: str, model: str, timeout: int = 240) -> tuple[bool, str]:
    dispatch_fn = kstate.DEFAULT_REGISTRAR.get_hook("dispatch_worker")
    if not callable(dispatch_fn):
        import rds.kernel.cli as _kcli
        reg_fn = getattr(_kcli, "ensure_hooks_registered", None) or getattr(_kcli, "_ensure_default_hooks", None)
        if callable(reg_fn):
            reg_fn()
        dispatch_fn = kstate.DEFAULT_REGISTRAR.get_hook("dispatch_worker")
    if not callable(dispatch_fn):
        raise RuntimeError("UNAVAILABLE_HOOK:dispatch_worker")
    safe_prompt = sanitize_text_for_cleanroom(prompt)
    safe_body = sanitize_text_for_cleanroom(context_body)
    with tempfile.TemporaryDirectory(prefix="rds_cleanroom_doc_") as td:
        iso_dir = Path(td)
        (iso_dir / context_name).write_text(safe_body, encoding="utf-8")
        res = dispatch_fn(
            repo=iso_dir, task_id="cleanroom-doc", prompt=safe_prompt, model=model, sandbox="read-only",
            pure_reasoning=True, strict_context=True, context_files=[context_name], per_file_cap=75_000, total_cap=75_000, timeout=timeout,
        )
    txt = str(res.get("reply") or res.get("stdout") or "").strip()
    return bool(res.get("ok") and txt), txt


def _total_audit_faults(aud: dict[str, Any]) -> int:
    return int(aud["sequential_dag"]["fault_count"]) + int(aud["ai_smell"]["finding_count"]) + int(aud["archive_readability"]["finding_count"]) + int((aud.get("blind_cloze") or {}).get("stall_count") or 0)


def run_cleanroom_write(
    sheet: dict[str, Any], *, out_path: Path | None = None, tier: str = "auto", model: str = "",
    state: dict[str, Any] | None = None, blind_cloze: bool = False, dry_run: bool = False,
    writer_fn: Callable[[str, str, str, str], tuple[bool, str]] | None = None, cloze_runner: Any = None,
) -> dict[str, Any]:
    """Execute clean-room generation: DAG check -> allowlisted sheet -> isolated writer -> audit -> 1 upstream repair."""
    dag_chk = validate_fact_sheet_dag(sheet)
    if isinstance(dag_chk, list):
        dag_chk = {"ok": not dag_chk, "errors": dag_chk, "unit_count": len(sheet)}
    if not dag_chk["ok"]:
        return {"ok": False, "stage": "fact_sheet_dag", "errors": dag_chk["errors"], "fact_sheet_dag": dag_chk}
    if out_path is not None:
        kfs.assert_no_symlink_or_reparse(out_path, check_leaf=os.path.lexists(str(out_path)))

    clean_sheet = canonicalize_fact_sheet(sheet)
    genre = clean_sheet["genre"]
    eff_model = select_cleanroom_model(genre, tier=tier, explicit_model=model)
    prompt = build_cleanroom_writer_prompt(clean_sheet)
    sheet_json = json.dumps(clean_sheet, ensure_ascii=False, indent=2) + "\n"
    if dry_run:
        return {"ok": True, "dry_run": True, "genre": genre, "model": eff_model, "fact_sheet_dag": dag_chk, "prompt_chars": len(prompt)}

    wfn = writer_fn or _default_cleanroom_dispatch
    w_ok, raw_draft = wfn(sanitize_text_for_cleanroom(prompt), "factsheet.json", sanitize_text_for_cleanroom(sheet_json), eff_model)
    draft = unwrap_outer_markdown_fence(raw_draft)
    if not w_ok or not draft.strip():
        return {"ok": False, "stage": "cleanroom_writer", "model": eff_model, "errors": ["CLEANROOM_WRITER_FAILED"]}
    if state is not None:
        draft = project_public_identities(draft, state=state, for_tex=(genre == "paper_section"))

    doc_name = out_path.name if out_path is not None else ("section.tex" if genre == "paper_section" else "doc.md")
    aud1 = audit_prose.audit_human_document(draft, name=doc_name, genre=genre, state=state, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
    par1 = verify_fact_parity(clean_sheet, draft)
    repaired = False

    if not (aud1["ok"] and par1["ok"]):
        rep = aud1["upstream_repair"]
        k_idx = max(0, int(rep["earliest_break_section"]) - 1) if rep else 0
        slices = audit_prefix.build_causal_prefix_slices(draft, mode="all_sections")
        locked_prefix = slices[k_idx - 1]["visible_prefix"] if (k_idx > 0 and slices and k_idx < len(slices)) else ""
        why_note = sanitize_text_for_cleanroom("; ".join((rep["issues_at_break"] if rep else []) + par1["errors"])[:420])
        rep_prompt = sanitize_text_for_cleanroom(build_cleanroom_writer_prompt(clean_sheet, preserved_prefix=sanitize_text_for_cleanroom(locked_prefix), start_unit_idx=k_idx, repair_note=why_note))
        w2_ok, raw_draft2 = wfn(rep_prompt, "factsheet.json", sanitize_text_for_cleanroom(sheet_json), eff_model)
        if w2_ok and raw_draft2.strip():
            s_ok, merged = _stitch_locked_prefix(locked_prefix, raw_draft2)
            if s_ok:
                if state is not None:
                    merged = project_public_identities(merged, state=state, for_tex=(genre == "paper_section"))
                aud2 = audit_prose.audit_human_document(merged, name=doc_name, genre=genre, state=state, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
                par2 = verify_fact_parity(clean_sheet, merged)
                if par2["ok"] and (aud2["ok"] or _total_audit_faults(aud2) < _total_audit_faults(aud1)):
                    draft, aud1, par1, repaired = merged, aud2, par2, True

    leaked_ph = _PLACEHOLDER_TOKEN_RE.findall(draft)
    extra_errs = [f"PLACEHOLDER_LEAK_IN_OUTPUT: {', '.join(sorted(set(leaked_ph)))}"] if leaked_ph else []
    final_ok = bool(aud1["ok"] and par1["ok"] and not extra_errs)
    final_txt = draft.rstrip() + "\n"
    if final_ok and out_path is not None:
        _atomic_write_safe(out_path, final_txt)
    return {
        "ok": final_ok, "genre": genre, "model": eff_model, "repaired_upstream": repaired,
        "out_path": str(out_path.expanduser().resolve()) if (final_ok and out_path is not None) else None,
        "text": final_txt, "audit": aud1, "fact_parity": par1,
        "errors": par1["errors"] + extra_errs + ([] if aud1["ok"] else ["SEQUENTIAL_OR_AI_SMELL_GATE_FAILED"]),
    }


def run_cleanroom_rewrite(
    target: Path, *, out_path: Path | None = None, in_place: bool = False, genre: str = "auto",
    tier: str = "auto", model: str = "", state: dict[str, Any] | None = None, blind_cloze: bool = False,
    allow_sentence_delete: bool = False, dry_run: bool = False,
    writer_fn: Callable[[str, str, str, str], tuple[bool, str]] | None = None, cloze_runner: Any = None,
) -> dict[str, Any]:
    """Two-pass clean-room naturalization with reversible vault, atomic write, and comprehension lock."""
    kfs.assert_no_symlink_or_reparse(target)
    if out_path is not None:
        kfs.assert_no_symlink_or_reparse(out_path, check_leaf=os.path.lexists(str(out_path)))
    p = Path(target).expanduser().resolve()
    orig_bytes = p.read_bytes()
    pre_sha = hashlib.sha256(orig_bytes).hexdigest()
    orig = orig_bytes.decode("utf-8-sig", errors="replace")
    eff_genre = infer_genre(orig, name=p.name, explicit=genre)
    eff_model = select_cleanroom_model(eff_genre, tier=tier, explicit_model=model)
    proj_root = Path(kws.discover_workspace(p)["project_root"]).resolve()
    sanitized_src, vault = sanitize_with_vault(orig, project_root=proj_root)
    before_aud = audit_prose.audit_human_document(sanitized_src, name=p.name, genre=eff_genre, state=state, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
    if dry_run:
        return {"ok": True, "dry_run": True, "genre": eff_genre, "model": eff_model, "before_audit": before_aud}

    fm_prefix, raw_lines = "", orig.splitlines()
    if raw_lines and raw_lines[0].strip() == "---":
        for j in range(1, min(len(raw_lines), 45)):
            if raw_lines[j].strip() in ("---", "..."):
                fm_prefix = "\n".join(raw_lines[: j + 1]) + "\n\n"
                break
    funnel = GENRE_FUNNELS.get(eff_genre) or GENRE_FUNNELS.get("general") or {"label": eff_genre}
    ph_note = " Preserve any `<HOST_PATH_k>` / `<REDACTED_SECRET_k>` tokens verbatim." if vault else ""
    safe_repair = sanitize_text_for_cleanroom(json.dumps(before_aud["upstream_repair"] or {}, ensure_ascii=False), project_root=proj_root)
    prompt = sanitize_text_for_cleanroom(
        "Perform a two-pass rewrite of the attached document for a first-time sequential reader:\n"
        "Pass 1: Restore top-to-bottom prerequisite order from the earliest break, strip chat/tool residue, era openings, "
        "abstract packaging, staged contrasts, hollow endings, and stacked parenthetical caveats.\n"
        "Pass 2: Smooth robotic cadence while preserving 100% of numbers, formulas, links/wikilinks, citations, negations, "
        f"and uncertainty qualifiers.{ph_note}\n"
        f"Target Genre: `{eff_genre}` ({funnel.get('label', eff_genre)}). Diagnosed upstream break: {safe_repair}\n"
        "Return ONLY the raw revised document text without outer fences.\n",
        project_root=proj_root,
    )
    wfn = writer_fn or _default_cleanroom_dispatch
    w_ok, raw_cand = wfn(prompt, p.name, sanitized_src, eff_model)
    cand_sanitized = unwrap_outer_markdown_fence(raw_cand)
    if not w_ok or not cand_sanitized.strip():
        return {"ok": False, "errors": ["CLEANROOM_REWRITE_FAILED"], "before_audit": before_aud}

    vault_ok, cand_restored, missing_ph = restore_from_vault(cand_sanitized, vault)
    if fm_prefix and not cand_restored.lstrip().startswith("---"):
        cand_restored = fm_prefix + cand_restored.lstrip()
    if state is not None:
        cand_restored = project_public_identities(cand_restored, state=state, for_tex=(eff_genre == "paper_section"))
    after_aud = audit_prose.audit_human_document(cand_restored, name=p.name, genre=eff_genre, state=state, blind_cloze=blind_cloze, model=eff_model, runner=cloze_runner)
    parity = verify_fact_parity(orig, cand_restored, allow_sentence_delete=allow_sentence_delete)
    before_seq = before_aud["sequential_dag"]["fault_count"] + int((before_aud.get("blind_cloze") or {}).get("stall_count") or 0)
    after_seq = after_aud["sequential_dag"]["fault_count"] + int((after_aud.get("blind_cloze") or {}).get("stall_count") or 0)
    errors = list(parity["errors"])
    if not vault_ok:
        errors.append(f"PROTECTED_SPAN_PLACEHOLDER_LOST: {', '.join(missing_ph)}")
    if after_seq > before_seq:
        errors.append(f"COMPREHENSION_REGRESSION_REJECTED: sequential faults worsened ({before_seq} -> {after_seq})")
    if not after_aud["ok"]:
        errors.append("POST_REWRITE_HUMAN_READABILITY_UNMET")

    accepted = not errors
    raw_dest = target if in_place else out_path
    final_txt = cand_restored.rstrip() + "\n"
    if accepted and raw_dest is not None:
        _atomic_write_safe(raw_dest, final_txt, expected_prev_sha256=(pre_sha if in_place else ""))
    return {
        "ok": accepted, "accepted": accepted, "genre": eff_genre, "model": eff_model,
        "out_path": str(raw_dest.expanduser().resolve()) if (accepted and raw_dest is not None) else None,
        "before_audit": before_aud, "after_audit": after_aud, "fact_parity": parity, "errors": errors, "text": final_txt,
    }


def render_whitebox_delivery_card(
    state: dict[str, Any], *, title: str = "", metrics: list[dict[str, Any]] | None = None, notes: list[str] | None = None,
) -> str:
    """Render a compact, zero-raw-ID White-Box Delivery Card projecting all promoted slots and anonymous probes."""
    slots = state.get("slots") if isinstance(state.get("slots"), dict) else {}
    hdr = title or f"{state.get('domain_slug', 'project')} · {state.get('mode', 'research')}"
    lines = [f"### Delivery Card · {hdr}", ""]
    slot_rows = []
    for role, glyph in (("champion", "★"), ("baseline", "☆")):
        if isinstance(ent := slots.get(role), dict) and ent.get("human_name"):
            slot_rows.append(f"| {ent.get('slot', glyph)} {ent['human_name']} | {role} | {ent.get('headline_metric', '—')} |")
    for ch in (slots.get("challengers") or [])[:2]:
        if isinstance(ch, dict) and ch.get("human_name"):
            slot_rows.append(f"| {ch.get('slot', '△')} {ch['human_name']} | challenger | {ch.get('headline_metric', '—')} |")
    if slot_rows:
        lines.extend(["| Candidate | Role | Result |", "| :--- | :--- | :--- |", *slot_rows, ""])
    if metrics:
        lines.extend(["| Metric | Value | Note |", "| :--- | :--- | :--- |"])
        for m in metrics[:5]:
            lines.append(f"| {m.get('name', '?')} | {m.get('value', '—')} | {m.get('note', '')} |")
        lines.append("")
    if probes := [p for p in (state.get("anonymous_probes") or []) if isinstance(p, dict) and p.get("human_delta_phrase")]:
        lines.append("- **Recent delta probes**: " + "; ".join(f"★ + {p['human_delta_phrase']}" for p in probes[:3]))
    for n in (notes or [])[:3]:
        lines.append(f"- {n}")
    return project_public_identities("\n".join(lines).rstrip() + "\n", state=state, for_tex=False)


_SAFE_BINARY_ASSET_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".ico"})
_BINARY_BLOAT_EXTS = frozenset({
    ".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".tar", ".gz", ".onnx", ".gguf", ".bin", ".h5", ".zip", ".7z",
})
_SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\..+)?|id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?|\.npmrc|\.pypirc|\.netrc|\.git-credentials|"
    r".*\.(?:pem|key|p12|pfx)|.*(?:secret|credential|api_key|apikey|auth_token|access_token)s?\.(?:json|yaml|yml|toml|ini|cfg|txt))$",
    re.I,
)


def write_cleanroom_zip_from_pack(
    root: Path, pack: dict[str, Any], out_zip: Path, *,
    domain_profile: str = "research", tombstones: list[dict[str, Any]] | None = None,
    state: dict[str, Any] | None = None, audience: str = "peer_review",
    allowlist: list[str] | None = None, max_file_bytes: int = 10 * 1024 * 1024,
) -> dict[str, Any]:
    """Assemble a sanitized, portable `.zip` handoff bundle (zero host paths/secrets/weights/junctions)."""
    allow_set = {a.replace("\\", "/").strip("/") for a in (allowlist or []) if a.strip()}
    aud, out_p, tbs = (audience or "peer_review").strip().lower(), Path(out_zip).expanduser().resolve(), list(tombstones or [])
    _san = lambda txt: (project_public_identities(s, state=state, for_tex=False) if state else s) if (s := sanitize_text_for_cleanroom(txt, project_root=root)) is not None else ""
    readme_lines = [
        f"# Research Handoff Guide — {root.name}", "",
        f"> **Core Takeaway**: {pack['basis'].get('thesis') or 'Self-contained research handoff bundle (see GOAL.md).'}", "",
        "## 1. Cold-Start Reading Order",
        f"- **Domain Profile**: `{domain_profile}` (intended audience: `{aud}`).",
        "- **Included Contents**: `semantic_ir_pack.md`, `manifest.json`, source code, and falsified dead ends.",
        "- **Sanitization**: Host paths, symlinks/junctions, `.git` metadata, secrets, and `>10 MB` weight artifacts have been stripped.",
    ]
    if tbs:
        readme_lines.extend(["", "## 2. Falsified Dead-Ends & Un-Prune Triggers"])
        for tb in tbs[:10]:
            readme_lines.append(
                f"- **`{tb.get('id', '?')}`** `{tb.get('hypothesis') or tb.get('mechanism_class') or ''}` — "
                f"falsified by `{tb.get('falsified_by') or tb.get('evidence_refs') or ''}`; "
                f"un-prune iff `{tb.get('un_prune_trigger') or tb.get('human_summary') or ''}`"
            )
    included: list[str] = []
    excluded: list[dict[str, str]] = []
    skip_names = {".git", "__pycache__", ".pytest_cache", ".rds", "node_modules", ".venv", "venv", ".lake", "runs"}
    fd, tmp_zip_str = tempfile.mkstemp(prefix="rds_cleanroom_", suffix=".zip")
    os.close(fd)
    tmp_zip = Path(tmp_zip_str)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README_START_HERE.md", _san("\n".join(readme_lines) + "\n"))
            zf.writestr("semantic_ir_pack.md", _san(pack["markdown"]))
            included.extend(["README_START_HERE.md", "semantic_ir_pack.md"])
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                cur_d, kept_dirs = Path(dirpath), []
                for dn in sorted(dirnames):
                    dp = cur_d / dn
                    if kfs.is_reparse_or_link(dp) or not dp.resolve().is_relative_to(root):
                        excluded.append({"file": dp.relative_to(root).as_posix(), "reason": "symlink_or_reparse_escape"})
                    elif dn not in skip_names:
                        kept_dirs.append(dn)
                dirnames[:] = kept_dirs
                for fn in sorted(filenames):
                    p = cur_d / fn
                    rel = p.relative_to(root).as_posix()
                    try:
                        fst = os.lstat(p)
                    except OSError:
                        continue
                    if p.is_symlink() or kfs.stat_is_reparse_or_link(fst, str(p)) or not p.resolve().is_relative_to(root):
                        excluded.append({"file": rel, "reason": "symlink_or_reparse_escape"}); continue
                    if p.resolve() in (out_p, tmp_zip.resolve()):
                        continue
                    if fn in skip_names or (set(p.relative_to(root).parts) & {".git", "__pycache__", ".pytest_cache"}):
                        excluded.append({"file": rel, "reason": "vcs_or_cache_metadata"}); continue
                    if _SECRET_FILE_RE.search(rel):
                        excluded.append({"file": rel, "reason": "secret_or_credential"}); continue
                    if (rel not in allow_set and (p.suffix.lower() in _BINARY_BLOAT_EXTS or fst.st_size > max_file_bytes)) or fst.st_size > max_file_bytes:
                        excluded.append({"file": rel, "reason": "weight_or_size_cap"}); continue
                    raw_bytes = p.read_bytes()
                    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
                        try:
                            zf.writestr(rel, _san(raw_bytes.decode("utf-16"))); included.append(rel); continue
                        except UnicodeDecodeError:
                            pass
                    if b"\x00" not in raw_bytes[:8192]:
                        try:
                            zf.writestr(rel, _san(raw_bytes.decode("utf-8-sig"))); included.append(rel); continue
                        except UnicodeDecodeError:
                            pass
                    if rel in allow_set or p.suffix.lower() in _SAFE_BINARY_ASSET_EXTS:
                        zf.writestr(rel, raw_bytes); included.append(rel)
                    else:
                        excluded.append({"file": rel, "reason": "unsanitized_binary_excluded"})
            manifest = {
                "schema": "rds.cleanroom_handoff_manifest.v1", "audience": aud, "domain_profile": domain_profile,
                "basis_sha16": pack["basis_sha16"], "evidence_sha16": pack["evidence_sha16"],
                "manifest_counts": pack["manifest_counts"], "tombstones": tbs, "included_files": included, "excluded_files": excluded,
            }
            zf.writestr("manifest.json", _san(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"))
            included.append("manifest.json")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_zip), str(out_p))
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
    return {"ok": True, "zip_path": str(out_p), "audience": aud, "included_count": len(included), "excluded_count": len(excluded), "included_files": included, "excluded_files": excluded}
