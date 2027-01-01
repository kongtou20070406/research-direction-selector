"""Section-parallel outsider reader, reader prompts & drafting section briefs (`rds.doc.review_readers`).

Unifies `rds_paper_reader.py`, `rds_paper_reader_prompts.py`, and `section_brief.py`.
Static prompts/cards load from `rds/doc/data/review_rubrics.json`. Uses optional `report_fn` callback (zero cycles).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from rds.doc import ledger as _ledger
from rds.doc import review_core as _core
from rds.doc import review_prefix as _prefix
from rds.doc import review_triage as _triage
from rds.doc import tex_parse
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile
from rds.kernel import workspace as _ws

sys.dont_write_bytecode = True

_RUBRICS = tex_parse.load_doc_data("review_rubrics")
_RC = _RUBRICS["reader_constants"]
_SB = _RUBRICS["section_briefs"]

READER_AGENTS_MD: str = str(_RC["agents_md"])
READER_FRONT_CHECKS: frozenset[str] = frozenset(_RC["front_checks"])
READER_BODY_CHECKS: frozenset[str] = frozenset(_RC["body_checks"])
SECTION_FINDING_KINDS: frozenset[str] = frozenset(_RC["section_finding_kinds"])
GLOBAL_FINDING_KINDS: frozenset[str] = frozenset(_RC["global_finding_kinds"])
VALID_ACTIONS: frozenset[str] = frozenset(_RC["valid_actions"])
_EXPERIENCE_CONTRACT: str = str(_SB["experience_contract"])
_VENUE_CUES: dict[str, str] = dict(_SB["venue_cues"])
SECTION_CARDS: dict[str, dict[str, Any]] = dict(_SB["cards"])

_READER_EXEMPT = (
    "STANDARD-BACKGROUND EXEMPTION: You ALREADY know mainstream ML/CV/NLP building blocks and benchmarks "
    "(Transformer, ViT, CNN, U-Net, ResNet, LayerNorm/RMSNorm, RoPE, AdamW, FLOPs, Softmax, F1, AP, MMLU, WikiText, ImageNet). "
    "Do NOT flag those standard names unless the paper invents a non-standard variant.\n"
)
_READER_FRONT_CUT_RE = re.compile(r"\\section\*?\{(?:Related|Background|Preliminar|Method|Approach|Problem|Setup)", re.I)
_INTRO_TITLE_RE = re.compile(r"^(?:front\s+matter|abstract|intro(?:duction)?)\b|引言|摘要", re.I)
_MAX_BASIS_BYTES = 256 * 1024

slice_main_body = _prefix.slice_main_body


def slice_front_door(text: str, *, max_chars: int = 12_000) -> str:
    m = _READER_FRONT_CUT_RE.search(text or "")
    return (text[: m.start()] if (m and m.start() > 400) else (text or "")[:max_chars])[:max_chars].strip()


def _slug(title: str, idx: int) -> str:
    return f"s{idx:02d}_{(re.sub(r'[^a-z0-9]+', '_', (title or '').lower()).strip('_') or 'section')[:24]}"


def build_reader_prompt(text: str, *, stage: str = "front", page_images: list[str] | None = None, focus: str = "") -> str:
    st = "body" if str(stage).strip().lower() == "body" else "front"
    fl = f"Extra reader focus: {focus}\n" if focus else ""
    if st == "front":
        vis = f"Rendered Page 1-2 images staged ({', '.join(page_images[:2])}).\n" if page_images else ""
        return (
            "You are an intelligent outsider CS grad student cold-reading ONLY Title, Abstract, and Introduction (no Method/Experiments). "
            "You are NOT a conference reviewer; do NOT suggest new experiments.\n"
            f"{vis}{_READER_EXEMPT}Check: `why_care_and_pain`, `arbitrary_number_or_name`, "
            "`mental_movie_break` (flag missing grammatical owners and orphan contrast modifiers), "
            "`awkward_conclusion_or_register` (flag homemade coined metaphors), `page1_exhibit`.\n"
            f"{fl}Return STRICT JSON only:\n"
            '{"front_door_verdict": {"one_sentence_takeaway": "...", "feels_like_lab_report": true|false, "top_human_friction": "..."}, '
            '"stalls": [{"order": 1, "location": "...", "check": "why_care_and_pain|arbitrary_number_or_name|mental_movie_break|awkward_conclusion_or_register|page1_exhibit", '
            '"severity": "blocking|confusing", "quote": "...", "human_question": "...", "plain_fix": "..."}]}\n\n'
            f"--- PAGES 1-2 ONLY ---\n{text}\n--- END ---"
        )
    vis = f"Rendered main-paper pages staged ({', '.join(page_images[:9])}).\n" if page_images else ""
    return (
        "You are an intelligent outsider CS grad student reading the MAIN PAPER ONLY (Appendix excluded). "
        "You are NOT a conference reviewer; do NOT suggest new experiments.\n"
        f"{vis}{_READER_EXEMPT}Check: `method_mental_movie` (flag inverted theory order before intuition), "
        "`paper_specific_unanchored` (flag homemade coined metaphors and undefined codenames like "
        "`SoftmaxCoreBlock`), `exhibit_self_containment`, `direction_or_scope_confusion`.\n"
        f"{fl}Return STRICT JSON only:\n"
        '{"body_verdict": {"can_trace_full_method": true|false, "biggest_body_gap": "..."}, '
        '"stalls": [{"order": 1, "location": "...", "check": "method_mental_movie|paper_specific_unanchored|exhibit_self_containment|direction_or_scope_confusion", '
        '"severity": "blocking|confusing", "quote": "...", "human_question": "...", "plain_fix": "..."}]}\n\n'
        f"--- MAIN PAPER ONLY ---\n{text}\n--- END ---"
    )


def build_section_reader_prompt(section: dict[str, Any], *, page_images: list[str] | None = None, focus: str = "") -> str:
    title, is_front = section["title"], bool(section.get("is_front"))
    pages_txt = f"Staged rendered pages ({', '.join(page_images[:2 if is_front else 9])}).\n" if page_images else ""
    cue_blk = f"Priority family-sweep cue: {focus}\n" if focus else ""
    scope_rule = "ONLY Title, Abstract, and Introduction (zero lookahead)." if is_front else "ONLY already-read prior sections plus THIS section (zero lookahead)."
    prior_blk = f"--- ALREADY-READ PRIOR CONTEXT ---\n{section['prior_text']}\n--- END PRIOR CONTEXT ---\n\n" if section.get("prior_text") else ""
    safe_title = title.replace('"', "'")
    return (
        f"You are a sharp CS grad student reading `{title}` for the first time. {scope_rule}\n"
        f"{pages_txt}{_READER_EXEMPT}{cue_blk}"
        "Diagnose ONLY: `setup`, `bridge`, `register`, `framing`, `exhibit` (no item cap; consolidate repeated mentions).\n"
        "Flag inverted theory order before intuition (require intuition/minimal object before theorem), "
        "undefined codenames (like `SoftmaxCoreBlock` or `Warm-Fixed`), and homemade coined metaphors.\n"
        f'Return STRICT JSON only:\n{{"scope": "{safe_title}", '
        '"verdict": {"summary": "...", "feels_like_lab_report": true|false, "can_follow_without_peeking": true|false}, '
        '"findings": [{"id": "S01", "location": "...", "kind": "setup|bridge|register|framing|exhibit", "impact": "block|friction", '
        '"anchor": "...", "reader_question": "...", "missing": "...", "action": "verify_source|rewrite_paragraph|rewrite_section|fix_exhibit"}]}\n\n'
        f"{prior_blk}--- CURRENT SECTION TO AUDIT: {title} ---\n{section['current_text']}\n--- END CURRENT SECTION ---"
    )


def serialize_local_findings_lossless(local_sections: list[dict[str, Any]], *, max_chars: int = 80_000) -> str:
    compact = [
        {"section": s["title"], "ok": s["ok"], "verdict": s.get("verdict") or {}, "findings": [
            {"id": f.get("id", ""), "loc": str(f.get("location") or "")[:64], "kind": f.get("kind", ""), "impact": f.get("impact", ""),
             "anchor": str(f.get("anchor") or "")[:96], "q": str(f.get("reader_question") or "")[:140], "missing": str(f.get("missing") or "")[:160], "action": f.get("action", "")}
            for f in (s.get("findings") or []) if isinstance(f, dict)
        ]} for s in local_sections
    ]
    raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(raw) <= max_chars:
        return raw
    slim = [
        {
            "section": s["section"], "ok": s["ok"],
            "findings": [
                {"id": f["id"], "kind": f["kind"], "impact": f["impact"], "loc": f["loc"], "q": f["q"][:90]}
                for f in s["findings"]
            ],
        }
        for s in compact
    ]
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":"))


_serialize_local_findings_lossless = serialize_local_findings_lossless


def build_global_editor_prompt(
    main_text: str, local_sections: list[dict[str, Any]], *, page_images: list[str] | None = None,
    basis_text: str = "", ledger_text: str = "", prior_art_text: str = "", focus: str = "",
) -> str:
    vis = f"Rendered main-paper pages staged ({', '.join(page_images[:9])}).\n" if page_images else ""
    cue_blk = f"Author priority focus: {focus}\n" if focus else ""
    ctx_blk = "\n\n".join(b for b in (basis_text, prior_art_text, ledger_text) if b)
    ctx_prefix = f"{ctx_blk}\n\n" if ctx_blk else ""
    local_json = serialize_local_findings_lossless(local_sections)
    return (
        "You are a Senior Developmental Editor performing a WHOLE-PAPER editorial audit & consolidation pass.\n"
        "STEP A: Independent global read (`coherence`, `proportion`, `patch_scar`, `exhibit`).\n"
        "STEP B: Merge Stage 1 findings into `defect_families`, `rewrite_plan`, and `unresolved_provenance`.\n"
        f"{vis}{cue_blk}Return STRICT JSON only:\n"
        '{"global_verdict": {"narrative_spine": "...", "patch_scar_level": "low|medium|high", "proportion_note": "...", "ready_for_human": true|false}, '
        '"global_findings": [{"id": "G01", "location": "...", "kind": "coherence|proportion|patch_scar|exhibit|setup|bridge|register|framing", '
        '"impact": "block|friction", "anchor": "...", "reader_question": "...", "missing": "...", "action": "verify_source|rewrite_paragraph|rewrite_section|fix_exhibit"}], '
        '"defect_families": [{"family": "...", "kind": "...", "impact": "block|friction", "summary": "...", "finding_ids": ["S01"], "sections": ["Method"], "action": "..."}], '
        '"rewrite_plan": [{"section": "Method", "finding_count": 1, "families": ["..."], "action": "rewrite_section", "target_scope": "...", "guidance": "..."}], '
        '"unresolved_provenance": [{"item": "...", "location": "...", "needed": "..."}]}\n\n'
        f"{ctx_prefix}--- FULL MAIN PAPER ---\n{main_text[:65_000]}\n--- END ---\n\n"
        f"--- STAGE 1 LOCAL SECTION FINDINGS (CONSOLIDATE IN STEP B) ---\n{local_json}\n--- END LOCAL FINDINGS ---"
    )


def load_paper_basis(target: Path) -> tuple[dict[str, Any] | None, str]:
    resolved = target.expanduser().resolve()
    pdir = resolved if resolved.is_dir() else resolved.parent
    ws = _ws.discover_workspace(pdir, include_git=False)
    proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else pdir
    bp = next((c for c in (pdir / ".rds" / "paper_basis.json", proj / ".rds" / "paper_basis.json") if c.is_file()), None)
    obj = _fs.safe_read_json(bp, max_bytes=_MAX_BASIS_BYTES) if bp is not None else None
    if not isinstance(obj, dict):
        return None, ""
    lines = ["--- PAPER BASIS (VENUE CALIPER & CONSTANT PROVENANCE) ---"]
    if isinstance(cal := obj.get("venue_caliper"), dict):
        lines.append(f"Venue caliper ({cal.get('venue', '?')}):")
        for a in (cal.get("anchors") or [])[:3]:
            if isinstance(a, dict):
                lines.append(f"  - {a.get('title', '?')} ({a.get('year', '?')}): intro_share={a.get('intro_share', '?')}, fig_page_share={a.get('fig_page_share', '?')}")
    if isinstance(prov := obj.get("provenance"), list) and prov:
        lines.append("Constant / baseline provenance ledger:")
        for item in prov[:30]:
            if isinstance(item, dict):
                lines.append(f"  - [{item.get('status', 'unresolved')}] {item.get('name', '?')}={item.get('value', '?')} (source={item.get('source', 'missing')})")
    lines.append("--- END PAPER BASIS ---")
    return obj, "\n".join(lines)[:4_000]


def partition_reader_sections(full_text: str, _panel: Any = None, *, max_body_buckets: int = 5) -> list[dict[str, Any]]:
    main_text = slice_main_body(full_text, max_chars=180_000)
    raw_chunks = [c for c in _core.split_tex_sections(main_text, max_chunk_chars=24_000) if not c.get("is_appendix")]
    if not raw_chunks:
        ft = slice_front_door(main_text)
        return [{"key": "front", "title": "Front (Abstract & Intro)", "stage": "front", "is_front": True, "prior_text": "", "current_text": ft, "chars": len(ft)}]
    front_parts, body_chunks, in_front = [], [], True
    for ch in raw_chunks:
        title, txt = str(ch.get("title") or "").strip(), str(ch.get("text") or "")
        if in_front and (not front_parts or _INTRO_TITLE_RE.search(title)):
            front_parts.append(txt)
            if re.search(r"intro(?:duction)?|引言", title, re.I):
                in_front = False
        else:
            in_front = False
            body_chunks.append({"title": title or "Body", "text": txt})
    merged_body: list[dict[str, Any]] = []
    for bc in body_chunks:
        if merged_body and (len(merged_body) >= max_body_buckets or (len(bc["text"].strip()) < 700 and len(merged_body[-1]["text"]) + len(bc["text"]) < 24_000)):
            merged_body[-1]["title"] = f"{merged_body[-1]['title']} + {bc['title']}"
            merged_body[-1]["text"] = merged_body[-1]["text"].rstrip() + "\n\n" + bc["text"].lstrip()
        else:
            merged_body.append(dict(bc))
    front_text = "\n\n".join(p.strip() for p in front_parts if p.strip()) or slice_front_door(main_text)
    sections = [{"key": "front", "title": "Front (Abstract & Intro)", "stage": "front", "is_front": True, "prior_text": "", "current_text": front_text, "chars": len(front_text)}]
    accumulated = front_text
    for idx, bc in enumerate(merged_body, 1):
        prior = accumulated if len(accumulated) <= 22_000 else (accumulated[:9_000].rstrip() + "\n\n[... earlier context condensed ...]\n\n" + accumulated[-11_000:].lstrip())
        sec_txt = bc["text"].strip()
        sections.append({
            "key": _slug(bc["title"], idx), "title": bc["title"], "stage": "body",
            "is_front": False, "prior_text": prior, "current_text": sec_txt, "chars": len(sec_txt),
        })
        accumulated = accumulated.rstrip() + "\n\n" + sec_txt
    return sections


def _norm_impact(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    return "block" if s in ("block", "blocking", "high", "critical", "major") else ("friction" if s in ("friction", "confusing", "medium", "minor") else "")


def validate_reader_payload(parsed: Any, *, stage: str = "front") -> tuple[bool, dict[str, Any], str]:
    st = "body" if str(stage).strip().lower() == "body" else "front"
    ok_d, err_d = _core.validate_payload(f"reader_{st}", parsed)
    if not ok_d:
        return False, {}, err_d
    vkey, checks = ("body_verdict", READER_BODY_CHECKS) if st == "body" else ("front_door_verdict", READER_FRONT_CHECKS)
    stalls = []
    for idx, it in enumerate(parsed["stalls"], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed stall #{idx}"
        sev, chk, hq = str(it.get("severity") or "").strip().lower(), str(it.get("check") or "").strip().lower(), str(it.get("human_question") or "").strip()
        if sev not in ("blocking", "confusing") or chk not in checks or not hq:
            return False, {}, f"stall #{idx} invalid severity/check/human_question"
        stalls.append({
            "stage": st, "order": int(it.get("order") or idx),
            "location": str(it.get("location") or st).strip(), "check": chk, "severity": sev,
            "quote": str(it.get("quote") or "").strip(), "human_question": hq,
            "plain_fix": str(it.get("plain_fix") or "").strip(),
        })
    return True, {"stage": st, "verdict": parsed[vkey], "stalls": stalls}, ""


def validate_section_payload(parsed: Any, *, sec_key: str, sec_title: str, stage: str) -> tuple[bool, dict[str, Any], str]:
    ok_d, err_d = _core.validate_payload("section_reader", parsed)
    if not ok_d:
        return False, {}, err_d
    findings, stalls, prefix = [], [], sec_key.upper()[:4]
    for idx, it in enumerate(parsed["findings"], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed finding #{idx}"
        kind, impact, rq = str(it.get("kind") or "").strip().lower(), _norm_impact(it.get("impact")), str(it.get("reader_question") or "").strip()
        if kind not in SECTION_FINDING_KINDS or not impact or not rq:
            return False, {}, f"finding #{idx} invalid kind/impact/reader_question"
        fid = str(it.get("id") or f"{prefix}-{idx:02d}").strip()
        loc = str(it.get("location") or sec_title).strip()
        anchor = str(it.get("anchor") or "").strip()
        missing = str(it.get("missing") or "").strip()
        act = a if (a := str(it.get("action") or "").strip().lower()) in VALID_ACTIONS else "rewrite_paragraph"
        findings.append({
            "id": fid, "section": sec_title, "stage": stage, "location": loc,
            "kind": kind, "impact": impact, "anchor": anchor,
            "reader_question": rq, "missing": missing, "action": act,
        })
        stalls.append({
            "id": fid, "stage": stage, "section": sec_title, "order": idx,
            "location": loc, "check": kind, "severity": "blocking" if impact == "block" else "confusing",
            "quote": anchor, "human_question": rq, "plain_fix": missing, "action": act,
        })
    return True, {"scope": str(parsed.get("scope") or sec_title), "verdict": parsed["verdict"], "findings": findings, "stalls": stalls}, ""


def validate_global_editor_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    ok_d, err_d = _core.validate_payload("global_editor", parsed)
    if not ok_d:
        return False, {}, err_d
    raw_prov = parsed.get("unresolved_provenance", [])
    if not isinstance(raw_prov, list):
        return False, {}, "unresolved_provenance must be a list"
    g_findings, g_stalls = [], []
    for idx, it in enumerate(parsed["global_findings"], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed global_finding #{idx}"
        kind, impact, rq = str(it.get("kind") or "").strip().lower(), _norm_impact(it.get("impact")), str(it.get("reader_question") or "").strip()
        if kind not in GLOBAL_FINDING_KINDS or not impact or not rq:
            return False, {}, f"global_finding #{idx} invalid kind/impact/reader_question"
        fid = str(it.get("id") or f"G{idx:02d}").strip()
        loc = str(it.get("location") or "Global").strip()
        anchor = str(it.get("anchor") or "").strip()
        missing = str(it.get("missing") or "").strip()
        act = a if (a := str(it.get("action") or "").strip().lower()) in VALID_ACTIONS else "rewrite_paragraph"
        g_findings.append({
            "id": fid, "section": "Global", "stage": "global", "location": loc,
            "kind": kind, "impact": impact, "anchor": anchor,
            "reader_question": rq, "missing": missing, "action": act,
        })
        g_stalls.append({
            "id": fid, "stage": "global", "section": "Global", "order": idx,
            "location": loc, "check": kind, "severity": "blocking" if impact == "block" else "confusing",
            "quote": anchor, "human_question": rq, "plain_fix": missing, "action": act,
        })
    return True, {
        "verdict": parsed["global_verdict"], "global_findings": g_findings, "global_stalls": g_stalls,
        "defect_families": [f for f in parsed["defect_families"] if isinstance(f, dict) and str(f.get("family") or "").strip()],
        "rewrite_plan": [p for p in parsed["rewrite_plan"] if isinstance(p, dict) and str(p.get("section") or "").strip()],
        "unresolved_provenance": [u for u in raw_prov if isinstance(u, dict) and str(u.get("item") or "").strip()],
    }, ""


def _stage_reader_sandbox(sdir: Path, base_dir: Path, *, paper_text: str, max_pages: int, all_pages: list[str]) -> list[str]:
    shutil.copytree(base_dir, sdir)
    (sdir / "AGENTS.md").write_text(READER_AGENTS_MD, encoding="utf-8")
    for bf in list(sdir.glob("*.bib")):
        bf.unlink(missing_ok=True)
    for tex_p in list(sdir.glob("paper.*")):
        if tex_p.suffix.lower() in (".tex", ".md", ".txt"):
            tex_p.write_text(paper_text, encoding="utf-8")
    page_names = [Path(p).name for p in all_pages]
    if (pdir := sdir / "pages").is_dir():
        for extra_name in page_names[max_pages:]:
            (pdir / extra_name).unlink(missing_ok=True)
    return [f"pages/{name}" for name in page_names[:max_pages]]


def _finalize_reader_output(res: dict[str, Any], out_dir: Path, *, dry_run: bool = False, raw_text: str = "", report_fn: Callable[..., Path] | None = None) -> dict[str, Any]:
    if not dry_run and report_fn is not None:
        res["stanford_report"] = str(report_fn(res, out_dir, raw_text=raw_text))
    _fs.atomic_write_json(out_dir / "reader_summary.json", res)
    return res


def _run_coarse_reader(
    target: Path, *, out_dir: Path, eff_model: str, effort: str, focus: str, pdf_path: Path | None,
    timeout: int, idle_timeout: Any, runner: Any, dry_run: bool, single_file: bool, max_main_pages: int,
    report_fn: Callable[..., Path] | None, history_dir: Path | None,
) -> dict[str, Any]:
    b_tok, b_sha = "", ""
    try:
        with _core.isolated_temp_dir("rds_iso_reader_") as iso_dir:
            stage_cfg, man_sha, full_sha, srcs, full_text = {}, "", "", [], ""
            for st in ("front", "body"):
                sdir = iso_dir / st
                mb = _core.prepare_blank_bundle(target, out_dir=sdir, pdf_path=pdf_path, dpi=140, allow_blueprint=False, single_file=single_file)
                man_sha, full_sha, srcs = str(mb["manuscript_sha256"]), str(mb["manuscript_sha256_full"]), list(mb["source_files"])
                (sdir / "AGENTS.md").write_text(READER_AGENTS_MD, encoding="utf-8")
                for bf in list(sdir.glob("*.bib")):
                    bf.unlink(missing_ok=True)
                full_text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
                page_names = [Path(p).name for p in sorted(mb.get("page_images", []))]
                cap = 2 if st == "front" else max(1, max_main_pages)
                sliced = slice_front_door(full_text) if st == "front" else slice_main_body(full_text)
                Path(mb["manuscript_file"]).write_text(sliced, encoding="utf-8")
                for extra_name in page_names[cap:]:
                    (Path(mb["pages_dir"]) / extra_name).unlink(missing_ok=True)
                kept = [f"pages/{name}" for name in page_names[:cap]]
                stage_cfg[st] = {"cwd": sdir, "chars": len(sliced), "pages": len(kept), "prompt": build_reader_prompt(sliced, stage=st, page_images=kept, focus=focus)}
            base = {
                "mode": "reader", "granularity": "coarse", "isolated_cwd": True,
                "zero_lookahead_front": True, "resolved_target": str(target),
                "manuscript_sha": man_sha, "model": eff_model, "sources": srcs,
            }
            if dry_run:
                st_dry = {
                    st: {
                        "ok": True, "chars": stage_cfg[st]["chars"],
                        "pages": stage_cfg[st]["pages"],
                        "prompt_chars": len(stage_cfg[st]["prompt"]),
                    }
                    for st in ("front", "body")
                }
                res = {
                    **base, "dry_run": True, "ok": True, "complete": True,
                    "stall_count": 0, "blocking_count": 0, **st_dry, "stalls": [],
                }
                _fs.atomic_write_json(out_dir / "reader_summary.json", res)
                return res
            b_sha = _triage.resolve_budget_evidence_sha(target, full_sha)
            bgt = _triage.reserve_shared_review_budget(target, b_sha, mode="reader", history_dir=history_dir)
            if not bgt["allowed"]:
                res_stop = {
                    **base, "ok": False, "complete": False, "hard_stop": bgt["code"],
                    "message": bgt.get("message", ""), "stall_count": 0,
                    "blocking_count": 0, "stalls": [],
                }
                _fs.atomic_write_json(out_dir / "reader_summary.json", res_stop)
                return res_stop
            b_tok = str(bgt.get("token") or "")

            def _exec_stage(st: str) -> tuple[str, dict[str, Any]]:
                cfg = stage_cfg[st]
                ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(
                    cfg["prompt"], cwd=cfg["cwd"], model=eff_model, effort=effort,
                    out_file=out_dir / f"reader_{st}_raw.json",
                    timeout=timeout, idle_timeout=idle_timeout, runner=runner,
                )
                sok, clean, serr = validate_reader_payload(parsed, stage=st) if ok else (False, {}, diag or (raw or "reader call failed")[:240])
                if ok and sok:
                    diag_kw = {"diagnostic": diag} if diag else {}
                    return st, {
                        "ok": True, "chars": cfg["chars"], "pages": cfg["pages"],
                        "model_used": actual_mdl, "verdict": clean["verdict"],
                        "stalls": clean["stalls"], **diag_kw,
                    }
                return st, {"ok": False, "chars": cfg["chars"], "pages": cfg["pages"], "model_used": actual_mdl, "error": serr, "verdict": {}, "stalls": []}

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                results = dict(ex.map(_exec_stage, ("front", "body")))
        all_stalls = list(results["front"]["stalls"]) + list(results["body"]["stalls"])
        complete = bool(results["front"]["ok"] and results["body"]["ok"])
        if b_tok and complete:
            _triage.commit_shared_review_budget(target, b_sha, b_tok, mode="reader", history_dir=history_dir)
            b_tok = ""
        res = {
            **base, "ok": complete, "complete": complete,
            "stall_count": len(all_stalls),
            "blocking_count": sum(1 for s in all_stalls if s.get("severity") == "blocking"),
            "front": results["front"], "body": results["body"], "stalls": all_stalls,
        }
        return _finalize_reader_output(res, out_dir, dry_run=False, raw_text=full_text, report_fn=report_fn)
    finally:
        if b_tok:
            _triage.release_shared_review_budget(target, b_sha, b_tok, history_dir=history_dir)


def run_reader_impl(
    target: Path, *, out_dir: Path, model: str = "", effort: str = "high", focus: str = "",
    pdf_path: Path | None = None, timeout: int = _core.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = _core.UNSET_IDLE_TIMEOUT, runner: Any = None, dry_run: bool = False,
    single_file: bool = False, max_main_pages: int = 9, granularity: str = "section",
    sync_ledger: bool = True, report_fn: Callable[..., Path] | None = None, history_dir: Path | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = _core.resolve_paper_root_target(target, single_file=single_file)
    if model:
        eff_model = _profile.role_model(model, skill="paper-write")
    else:
        eff_model = (
            _profile.role_model("cross-family-reviewer", skill="paper-write")
            or _profile.role_model("independent-reviewer", skill="paper-write")
        )
    if str(granularity or "section").strip().lower() == "coarse":
        return _run_coarse_reader(
            target, out_dir=out_dir, eff_model=eff_model, effort=effort, focus=focus,
            pdf_path=pdf_path, timeout=timeout, idle_timeout=idle_timeout, runner=runner,
            dry_run=dry_run, single_file=single_file, max_main_pages=max_main_pages,
            report_fn=report_fn, history_dir=history_dir,
        )

    basis_obj, basis_text = load_paper_basis(target)
    ledger_obj, ledger_text = _ledger.load_ledger_prompt_context(target)
    b_tok, b_sha = "", ""
    try:
        with _core.isolated_temp_dir("rds_iso_reader_sec_") as iso_dir, _core.isolated_temp_dir("rds_iso_reader_blind_") as sec_root:
            base_dir = iso_dir / "_base"
            mb = _core.prepare_blank_bundle(target, out_dir=base_dir, pdf_path=pdf_path, dpi=140, allow_blueprint=False, single_file=single_file)
            man_sha, srcs = str(mb["manuscript_sha256"]), list(mb["source_files"])
            b_sha = _triage.resolve_budget_evidence_sha(target, str(mb["manuscript_sha256_full"]))
            if not dry_run:
                bgt = _triage.reserve_shared_review_budget(target, b_sha, mode="reader", history_dir=history_dir)
                if not bgt["allowed"]:
                    res_stop = {
                        "mode": "reader", "granularity": "section", "ok": False, "complete": False,
                        "hard_stop": bgt["code"], "message": bgt.get("message", ""),
                        "manuscript_sha": man_sha, "resolved_target": str(target), "stalls": [],
                    }
                    _fs.atomic_write_json(out_dir / "reader_summary.json", res_stop)
                    return res_stop
                b_tok = str(bgt.get("token") or "")
            full_text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
            all_pages = sorted(mb.get("page_images", []))
            main_text = slice_main_body(full_text, max_chars=180_000)
            sections = partition_reader_sections(full_text)
            total_main_chars = max(1, len(main_text))
            sec_cfgs = []
            for sec in sections:
                sdir = sec_root / sec["key"]
                vis_tex = sec["current_text"] if sec["is_front"] else f"{sec['prior_text']}\n\n{sec['current_text']}".strip()
                cap = 2 if sec["is_front"] else min(max(1, max_main_pages), max(2, int(round(max_main_pages * (len(vis_tex) / total_main_chars) + 0.49))))
                kept = _stage_reader_sandbox(sdir, base_dir, paper_text=vis_tex, max_pages=cap, all_pages=all_pages)
                sec_cfgs.append({**sec, "cwd": sdir, "pages": len(kept), "kept_pages": kept, "prompt": build_section_reader_prompt(sec, page_images=kept, focus=focus)})
            base = {
                "mode": "reader", "granularity": "section", "isolated_cwd": True,
                "zero_lookahead_front": True, "zero_lookahead_sections": True,
                "paper_basis_loaded": basis_obj is not None,
                "issue_ledger_loaded": ledger_obj is not None,
                "resolved_target": str(target), "manuscript_sha": man_sha,
                "model": eff_model, "sources": srcs,
            }
            if dry_run:
                fc = sec_cfgs[0]
                sec_dry = [
                    {
                        "key": c["key"], "title": c["title"], "stage": c["stage"], "ok": True,
                        "chars": c["chars"], "pages": c["pages"], "prompt_chars": len(c["prompt"]),
                    }
                    for c in sec_cfgs
                ]
                res = {
                    **base, "dry_run": True, "ok": True, "complete": True,
                    "stall_count": 0, "blocking_count": 0,
                    "front": {"ok": True, "chars": fc["chars"], "pages": fc["pages"], "prompt_chars": len(fc["prompt"])},
                    "body": {
                        "ok": True,
                        "chars": sum(c["chars"] for c in sec_cfgs[1:]) or len(main_text),
                        "pages": min(len(all_pages), max_main_pages),
                        "sections": max(0, len(sec_cfgs) - 1),
                    },
                    "sections": sec_dry, "global_editor": {"ok": True, "dry_run": True},
                    "defect_families": [], "rewrite_plan": [], "unresolved_provenance": [], "stalls": [],
                }
                _fs.atomic_write_json(out_dir / "reader_summary.json", res)
                return res

            def _exec_sec(cfg: dict[str, Any]) -> dict[str, Any]:
                with _core.isolated_temp_dir(f"rds_iso_sec_{cfg['key']}_") as per_sec_cwd:
                    for item_p in Path(cfg["cwd"]).iterdir():
                        dst_p = per_sec_cwd / item_p.name
                        shutil.copytree(item_p, dst_p, dirs_exist_ok=True) if item_p.is_dir() else shutil.copy2(item_p, dst_p)
                    ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(
                        cfg["prompt"], cwd=per_sec_cwd, model=eff_model, effort=effort,
                        out_file=out_dir / f"reader_{cfg['key']}_raw.json",
                        timeout=timeout, idle_timeout=idle_timeout, runner=runner,
                    )
                if ok:
                    sok, clean, serr = validate_section_payload(
                        parsed, sec_key=cfg["key"], sec_title=cfg["title"], stage=cfg["stage"],
                    )
                else:
                    sok, clean, serr = False, {}, diag or (raw or "section reader failed")[:240]
                if ok and sok:
                    diag_kw = {"diagnostic": diag} if diag else {}
                    return {
                        "key": cfg["key"], "title": cfg["title"], "stage": cfg["stage"], "ok": True,
                        "chars": cfg["chars"], "pages": cfg["pages"], "model_used": actual_mdl,
                        "verdict": clean["verdict"], "findings": clean["findings"],
                        "stalls": clean["stalls"], **diag_kw,
                    }
                return {
                    "key": cfg["key"], "title": cfg["title"], "stage": cfg["stage"], "ok": False,
                    "chars": cfg["chars"], "pages": cfg["pages"], "model_used": actual_mdl,
                    "error": serr, "verdict": {}, "findings": [], "stalls": [],
                }

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(sec_cfgs)))) as ex:
                sec_results = list(ex.map(_exec_sec, sec_cfgs))
            gdir = iso_dir / "_global_editor"
            g_pages = _stage_reader_sandbox(gdir, base_dir, paper_text=main_text, max_pages=max(1, max_main_pages), all_pages=all_pages)
            pa_items, pa_text = _ledger.build_prior_art_dossier(target, main_text)
            if pa_text:
                (gdir / "prior_art_dossier.md").write_text(pa_text + "\n", encoding="utf-8")
            g_prompt = build_global_editor_prompt(
                main_text, sec_results, page_images=g_pages,
                basis_text=basis_text, ledger_text=ledger_text, prior_art_text=pa_text, focus=focus,
            )
            g_ok, g_parsed, g_raw, g_mdl, g_diag = _core.call_reviewer_json(
                g_prompt, cwd=gdir, model=eff_model, effort=effort,
                out_file=out_dir / "reader_global_raw.json",
                timeout=timeout, idle_timeout=idle_timeout, runner=runner,
            )
            gsok, g_clean, g_err = validate_global_editor_payload(g_parsed) if g_ok else (False, {}, g_diag or (g_raw or "global editor failed")[:240])
            if g_ok and gsok:
                g_diag_kw = {"diagnostic": g_diag} if g_diag else {}
                global_res = {
                    "ok": True, "model_used": g_mdl, "pages": len(g_pages),
                    "verdict": g_clean["verdict"], "findings": g_clean["global_findings"],
                    **g_diag_kw,
                }
            else:
                global_res = {
                    "ok": False, "model_used": g_mdl, "pages": len(g_pages),
                    "error": g_err, "verdict": {}, "findings": [],
                }
        if g_ok and gsok:
            ledger_audit = _ledger.reconcile_reader_with_ledger(
                target, manuscript_sha=man_sha, main_text=main_text, global_raw=g_parsed,
                defect_families=g_clean.get("defect_families", []),
                unresolved_provenance=g_clean.get("unresolved_provenance", []),
                sync_ledger=sync_ledger,
            )
            has_claims_ctx = bool(
                (ledger_obj and ledger_obj.get("claims"))
                or (isinstance(g_parsed, dict) and g_parsed.get("claim_evidence_matrix"))
            )
            c_rows = list(g_parsed.get("claim_evidence_matrix") or []) if isinstance(g_parsed, dict) else []
            claim_audit = _ledger.reconcile_claims_with_ledger(target, claim_rows=c_rows, main_text=main_text) if has_claims_ctx else None
        else:
            ledger_audit, claim_audit = None, None
        front_r, body_rs = sec_results[0], sec_results[1:]
        all_stalls = [st for sr in sec_results for st in sr["stalls"]] + list(g_clean.get("global_stalls", []) if (g_ok and gsok) else [])
        complete = bool(
            all(sr["ok"] for sr in sec_results)
            and global_res["ok"]
            and (True if ledger_audit is None else ledger_audit["complete"])
            and (True if claim_audit is None else claim_audit["complete"])
        )
        if b_tok and complete:
            _triage.commit_shared_review_budget(target, b_sha, b_tok, mode="reader", history_dir=history_dir)
            b_tok = ""
        overall_ok = bool(complete and (True if ledger_audit is None else ledger_audit["ok"]) and (True if claim_audit is None else claim_audit["ok"]))
        res = {
            **base, "ok": overall_ok, "complete": complete, "prior_art_count": len(pa_items), "prior_art": pa_items[:6],
            "stall_count": len(all_stalls), "blocking_count": sum(1 for s in all_stalls if s.get("severity") == "blocking"),
            "regressed_count": len(ledger_audit["regressed_ids"]) if ledger_audit else 0,
            "lock_breach_count": len(ledger_audit["violated_lock_ids"]) if ledger_audit else 0,
            "drifted_claim_count": len(claim_audit["drifted_claim_ids"]) if claim_audit else 0,
            "ledger_audit": ledger_audit, "claim_audit": claim_audit, "front": front_r,
            "body": {
                "ok": bool(all(sr["ok"] for sr in body_rs) and global_res["ok"]) if body_rs else bool(global_res["ok"]),
                "chars": sum(sr["chars"] for sr in body_rs), "sections": len(body_rs),
                "verdict": global_res.get("verdict") or {},
                "stalls": [st for sr in body_rs for st in sr["stalls"]],
            },
            "sections": sec_results, "global_editor": global_res,
            "defect_families": g_clean.get("defect_families", []) if (g_ok and gsok) else [],
            "rewrite_plan": g_clean.get("rewrite_plan", []) if (g_ok and gsok) else [],
            "unresolved_provenance": g_clean.get("unresolved_provenance", []) if (g_ok and gsok) else [],
            "stalls": all_stalls,
        }
        return _finalize_reader_output(res, out_dir, dry_run=False, raw_text=full_text, report_fn=report_fn)
    finally:
        if b_tok:
            _triage.release_shared_review_budget(target, b_sha, b_tok, history_dir=history_dir)


# ---------------------------------------------------------------------------
# Pre-write One-Shot Section Craft Cards (`section_brief.py`)
# ---------------------------------------------------------------------------

def load_advisor_spine(advisor_path: Path | None, *, option_idx: int = 1) -> dict[str, Any] | None:
    if advisor_path is None or not advisor_path.is_file():
        return None
    obj = _fs.safe_read_json(advisor_path, max_bytes=2 * 1024 * 1024)
    adv = obj.get("advisor") if isinstance(obj, dict) else None
    if not isinstance(adv, dict):
        return None
    opts = [o for o in (adv.get("reframe_options") or []) if isinstance(o, dict)]
    picked = opts[min(max(0, option_idx - 1), len(opts) - 1)] if opts else {}
    man = adv.get("amputation_manifest") if isinstance(adv.get("amputation_manifest"), dict) else {}
    hrv = adv.get("human_reader_verdict") if isinstance(adv.get("human_reader_verdict"), dict) else {}
    return {
        "verdict": str(obj.get("consensus_verdict") or adv.get("patch_verdict") or ""),
        "option_label": str(picked.get("label") or ""), "proposed_title": str(picked.get("proposed_title") or ""),
        "opening_hook_2sent": str(picked.get("opening_hook_2sent") or ""), "one_line_spine": str(picked.get("one_line_spine") or ""),
        "coffee_test": str(hrv.get("coffee_test_one_liner") or ""),
        "preserved_failure_regimes": [str(x) for x in (man.get("preserved_failure_regimes") or []) if str(x).strip()],
        "safe_cuts": [str(x) for x in (man.get("safe_story_stage_cuts") or []) if str(x).strip()],
    }


def init_paper_basis(paper_dir: Path, *, venue: str = "icml", force: bool = False) -> dict[str, Any]:
    try:
        import importlib
        pb = importlib.import_module("rds.doc.paper_basis")
        if hasattr(pb, "init_paper_basis"):
            return dict(pb.init_paper_basis(paper_dir, venue=venue, force=force))
    except ImportError:
        pass
    pdir = paper_dir.expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    dest = pdir / ".rds" / "paper_basis.json"
    if dest.exists() and not force:
        return {"created": False, "path": str(dest)}
    _fs.atomic_write_json(dest, {"schema": "rds.paper_basis.v1", "venue_caliper": {"venue": venue, "anchors": []}, "provenance": [], "critique_passes": []})
    return {"created": True, "path": str(dest)}


def _load_paper_basis_summary(paper_dir: Path | None) -> dict[str, Any] | None:
    if paper_dir is None:
        return None
    pdir = paper_dir.expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    bp = next((c for c in (pdir / ".rds" / "paper_basis.json", pdir.parent / ".rds" / "paper_basis.json") if c.is_file()), None)
    if bp is not None and isinstance(raw := _fs.safe_read_json(bp, max_bytes=_MAX_BASIS_BYTES), dict):
        return {"path": str(bp), "loaded": True, **raw}
    return {
        "path": str(pdir / ".rds" / "paper_basis.json"), "loaded": False,
        "has_blueprint": (pdir / "blueprint.md").is_file(),
        "has_results": (pdir / "RESULTS.json").is_file() or (pdir.parent / "RESULTS.json").is_file(),
    }


def build_brief(section: str, *, venue: str = "icml", advisor_path: Path | None = None, paper_dir: Path | None = None, option_idx: int = 1) -> dict[str, Any]:
    aliases = {
        "introduction": "intro", "results": "experiments", "exp": "experiments",
        "fig1": "figure1", "figure": "figure1", "limitations": "conclusion",
        "theorem": "theory", "proof": "theory", "analysis": "theory",
    }
    sec = aliases.get((section or "all").strip().lower(), (section or "all").strip().lower())
    v_key = (venue or "icml").strip().lower()
    v_cue = next((msg for k, msg in _VENUE_CUES.items() if k in v_key), _VENUE_CUES["icml"])
    if sec == "all":
        cards = [dict(SECTION_CARDS[k], section=k) for k in ("abstract", "intro", "method", "theory", "experiments", "conclusion", "figure1")]
    elif sec in SECTION_CARDS:
        cards = [dict(SECTION_CARDS[sec], section=sec)]
    else:
        raise ValueError(f"Unknown section {section!r}; expected one of {', '.join(SECTION_CARDS)} or 'all'")
    out: dict[str, Any] = {"venue": venue, "venue_cue": v_cue, "experience_contract": _EXPERIENCE_CONTRACT, "cards": cards}
    if spine := load_advisor_spine(advisor_path, option_idx=option_idx):
        out["active_spine_contract"] = spine
    if basis := _load_paper_basis_summary(paper_dir):
        out["paper_basis"] = basis
    if paper_dir is not None and (ldg := _ledger.load_ledger_brief_payload(paper_dir)):
        out["issue_ledger"] = ldg
    return out


def format_brief_markdown(payload: dict[str, Any]) -> str:
    lines = [f"# One-Shot Drafting Brief ({payload['venue'].upper()})", f"> {payload['venue_cue']}", f"> {payload.get('experience_contract') or _EXPERIENCE_CONTRACT}", ""]
    if sp := payload.get("active_spine_contract"):
        opt_s = f" ({sp['option_label']})" if sp.get("option_label") else ""
        lines.extend(["## Active Spine Contract (Advisory)", f"- **Verdict**: {sp['verdict']}{opt_s}"])
        for k, lbl in (("proposed_title", "Title"), ("opening_hook_2sent", "Opening Hook"), ("one_line_spine", "Spine"), ("coffee_test", "Coffee Test")):
            if sp.get(k):
                lines.append(f"- **{lbl}**: {sp[k]}")
        lines.append("")
    if pb := payload.get("paper_basis"):
        lines.append("## Paper Basis (2-Paper Venue Caliper & Constant Provenance)")
        if not pb.get("loaded"):
            lines.append(f"- Not initialized yet (`{pb['path']}`); run `rds brief --init-basis <paper_dir>` silently to record 2 anchor papers & provenance.")
        else:
            cal = pb.get("venue_caliper") if isinstance(pb.get("venue_caliper"), dict) else {}
            for a in (cal.get("anchors") or [])[:2]:
                if isinstance(a, dict) and a.get("title"):
                    lines.append(
                        f"- **Caliper** {a['title']} ({a.get('year', '?')}): "
                        f"intro={a.get('intro_share', '?')}, 1st_contrib={a.get('first_contrib_page', '?')}, "
                        f"figs={a.get('fig_page_share', '?')}, setup={a.get('setup_style', '?')}"
                    )
            prov = [p for p in (pb.get("provenance") or []) if isinstance(p, dict)]
            if unres := [p for p in prov if str(p.get("status") or "").lower() not in ("verified", "template")]:
                items_s = ", ".join(f"{p.get('name')}={p.get('value')}" for p in unres[:8])
                lines.append(f"- **UNRESOLVED provenance ({len(unres)} — verify or cut before writing)**: {items_s}")
            for p in prov[:12]:
                lines.append(f"- [{p.get('status', '?')}] `{p.get('name')}={p.get('value')}` ({p.get('rationale_kind', '?')}; source={p.get('source') or 'missing'})")
        lines.append("")
    if (il := payload.get("issue_ledger")) and il.get("markdown"):
        lines.extend([str(il["markdown"]).rstrip(), ""])
    for c in payload["cards"]:
        lines.extend([
            f"## {c['title']}", *(f"- {m}" for m in c["moves"]),
            f"- **Pre-AI anchor (emulate)**: {c['good_exemplar']}",
            f"- **LLM anti-pattern (avoid)**: {c['bad_antipattern']}", "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def main_brief(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Emit pre-write One-Shot Section Craft Cards & paper basis.")
    ap.add_argument("section", nargs="?", default="all")
    ap.add_argument("--venue", default="icml")
    ap.add_argument("--paper", type=Path, default=None)
    ap.add_argument("--init-basis", type=Path, default=None)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--advisor", type=Path, default=None)
    ap.add_argument("--option", type=int, default=1)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.init_basis is not None:
            res = init_paper_basis(args.init_basis, venue=args.venue, force=args.force)
            print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"PAPER BASIS [{'CREATED' if res['created'] else 'KEPT'}]: {res['path']}")
            return 0
        payload = build_brief(args.section, venue=args.venue, advisor_path=args.advisor, paper_dir=args.paper, option_idx=args.option)
    except (ValueError, OSError) as exc:
        print(f"section_brief: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else format_brief_markdown(payload), end="" if not args.json else "\n")
    return 0
