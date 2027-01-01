"""LLM prefix-blind auditors: Pages 1-2 cold-read, challenger, outline & causal cloze (`rds.doc.review_prefix`).

Hosts the LLM-calling functions extracted from `rds_paper_front_read.py`, `rds_paper_claims.py::run_outline_impl`,
and `rds_causal_prefix.py`. Delegates 0-token slicers/DAG checks to `rds.doc.audit_prefix` when present, with safe
standalone `tex_parse` fallbacks. Uses optional `report_fn` callback so there is zero cycle back to `review_panel`.
"""

from __future__ import annotations

import concurrent.futures
import importlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Callable

from rds.doc import ledger as _ledger
from rds.doc import review_core as _core
from rds.doc import review_triage as _triage
from rds.doc import tex_parse
from rds.kernel import fs as _fs
from rds.kernel import profile as _profile
from rds.kernel import workspace as _ws

OUTLINE_FLAGS = frozenset({"ok", "missing_bridge", "redundant", "misplaced", "multi_job"})
CLAIM_VERDICTS = frozenset({"supported", "qualifier_drifted", "partial_evidence", "unsupported"})
GROUNDING_ORDER = ("G0", "G1", "G2", "G3", "G4")
GROUNDING_RANK = {g: i for i, g in enumerate(GROUNDING_ORDER)}
_FRONT_IMPACTS = frozenset({"block", "friction"})
_EVICT_TARGETS = frozenset({"method", "ablation", "setup", "limitations", "appendix"})
_ZIP_RISKS = frozenset({"low", "medium", "high"})
_FOUR_BEATS = ("importance", "prior_landscape", "pain_point", "solution")
_CAUSAL_KINDS = frozenset({"symbol", "process", "relation", "contrast"})
_CAUSAL_STATUSES = frozenset({"resolved", "deferred", "blocking"})
_RHETORICAL_MOVES = frozenset({"importance", "prior_landscape", "pain_point", "solution", "method_preview", "results_preview", "other"})
CHALLENGE_GROUNDS = frozenset({"defined_earlier", "standard_background", "standard_4beat_convention", "legitimate_deferred_preview", "claim_distortion_risk"})
_CHALLENGE_VERDICTS = frozenset({"confirm", "refute"})

_SEC_HEAD_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_INTRO_NAME_RE = re.compile(r"^(?:intro(?:duction)?|overview|引言|导言)\b", re.I)
_BODY_STOP_RE = re.compile(
    r"\\section\*?(?:\[[^\]]*\])?\{(?:Related|Background|Preliminar|Method|Approach|Model|Architecture|"
    r"Formulation|Problem|Setup|Experiments|Evaluation|Theory|Analysis|方法|相关工作|实验)",
    re.I,
)
_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)
_ABS_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_SCORE10_RE = re.compile(r"(?:可读性裁决|score)\s*[:：]\s*(\d+(?:\.\d+)?)\s*/\s*10|(\d+(?:\.\d+)?)\s*/\s*10\s*分", re.I)


def _opt_mod(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def slice_main_body(text: str, *, max_chars: int = 55_000) -> str:
    m = _APP_CUT_RE.search(text or "")
    return (text[: m.start()] if (m and m.start() > 2000) else (text or "")[:max_chars])[:max_chars].strip()


def slice_front_only(full_text: str, *, max_chars: int = 12_000) -> str:
    ap = _opt_mod("rds.doc.audit_prefix")
    if ap is not None and hasattr(ap, "slice_front_only"):
        return str(ap.slice_front_only(full_text, max_chars=max_chars))
    txt = full_text or ""
    secs = list(_SEC_HEAD_RE.finditer(txt))
    for idx, m in enumerate(secs):
        if _INTRO_NAME_RE.search(m.group(1).strip()):
            return (txt[: secs[idx + 1].start()] if idx + 1 < len(secs) else txt)[:max_chars].strip()
    stop = _BODY_STOP_RE.search(txt)
    return (txt[: stop.start()] if (stop and stop.start() > 300) else txt)[:max_chars].strip()


def scan_causal_prefix_dag(full_tex: str) -> dict[str, Any]:
    ap = _opt_mod("rds.doc.audit_prefix")
    if ap is not None and hasattr(ap, "scan_causal_prefix_dag"):
        return dict(ap.scan_causal_prefix_dag(full_tex))
    is_md = not ("\\section" in (full_tex or "") or "\\begin{document}" in (full_tex or ""))
    return {"ok": True, "fault_count": 0, "faults": [], "doc_format": "markdown" if is_md else "latex"}


def build_causal_prefix_slices(full_tex: str, *, mode: str = "front2", total_main_pages: int = 9) -> list[dict[str, Any]]:
    ap = _opt_mod("rds.doc.audit_prefix")
    if ap is not None and hasattr(ap, "build_causal_prefix_slices"):
        return list(ap.build_causal_prefix_slices(full_tex, mode=mode, total_main_pages=total_main_pages))
    main = slice_main_body(full_tex, max_chars=180_000)
    abs_m = _ABS_RE.search(main)
    sec_matches = list(_SEC_HEAD_RE.finditer(main))
    p1_txt = (main[: sec_matches[0].start()] if sec_matches else (abs_m.group(0) if abs_m else main[:3500])).strip()
    slices: list[dict[str, Any]] = [{
        "key": "p01_abstract", "title": "Gate A: Title + Abstract ONLY (0 bytes of §1+)",
        "visible_prefix": p1_txt, "focus_span": p1_txt,
        "max_pdf_pages": 1, "includes_paper_basis": False,
    }]
    if sec_matches:
        end0 = sec_matches[1].start() if len(sec_matches) > 1 else len(main)
        sec0_title = sec_matches[0].group(1).strip()
        slices.append({
            "key": "p02_intro",
            "title": f"Gate B: Title + Abstract + {sec0_title} (0 bytes of §2+)",
            "visible_prefix": main[:end0].strip(),
            "focus_span": main[sec_matches[0].start() : end0].strip(),
            "max_pdf_pages": min(max(1, total_main_pages), 2),
            "includes_paper_basis": False,
        })
        if str(mode).strip().lower() == "all_sections":
            tot = max(1, len(main))
            for idx in range(1, len(sec_matches)):
                ek = sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(main)
                pref = main[:ek].strip()
                pg = min(max(1, total_main_pages), max(2, int(math.ceil(total_main_pages * len(pref) / tot))))
                slices.append({
                    "key": f"p{idx + 1:02d}_sec_{idx + 1}",
                    "title": f"Prefix §1..§{idx + 1}: {sec_matches[idx].group(1).strip()}",
                    "visible_prefix": pref,
                    "focus_span": main[sec_matches[idx].start() : ek].strip(),
                    "max_pdf_pages": pg, "includes_paper_basis": False,
                })
    return slices


def build_front_read_prompt(front_text: str, *, focus: str = "") -> str:
    cue = f"Author priority focus: {focus}\n" if focus else ""
    return (
        "ZERO-LOOKAHEAD FRONT-DOOR COLD READ (PAGES 1-2 ONLY — NO METHOD/EXPERIMENTS ACCESS).\n"
        "You are an intelligent outsider researcher reading ONLY Title, Abstract, and Section 1 linearly with ZERO lookahead.\n"
        "STANDARD-BACKGROUND EXEMPTION: Do NOT flag mainstream concepts (Transformer, ViT, CNN, ResNet, RoPE, Softmax, AdamW, FLOPs, F1, ImageNet, MMLU).\n"
        "4-BEAT OUTSIDER CONVENTION (GOOD — NEVER PUNISH): Importance -> Prior Landscape -> Pain Point -> What We Solve.\n"
        "Audit: (1) `undefined_forward_refs` (unbound symbols, subject ellipsis, owner ellipsis, orphan contrast modifiers), "
        "(2) `page1_evictions` (premature Method/Ablation/rebuttal patches), (3) `zip_paragraphs` (>2 conceptual jobs packed), "
        "(4) `four_beat_funnel`, (5) `causal_nodes`, (6) `rhetorical_moves` & `open_question_peak`, (7) `lab_report_tells`.\n"
        f"{cue}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"front_verdict": {"readable_cold": true|false, "zip_archive_risk": "low|medium|high", "top_front_friction": "..."}, '
        '"four_beat_funnel": {"importance_clear": true|false, "prior_landscape_clear": true|false, '
        '"pain_point_clear": true|false, "solution_clear": true|false, "missing_beats": []}, '
        '"undefined_forward_refs": [{"location": "...", "quote": "...", "why_confusing": "...", "impact": "block|friction"}], '
        '"page1_evictions": [{"location": "...", "quote": "...", "evict_to": "method|ablation|setup|limitations|appendix", "reason": "..."}], '
        '"zip_paragraphs": [{"location": "...", "job_count": 3, "summary": "..."}], '
        '"causal_nodes": [{"location": "...", "kind": "symbol|process|relation|contrast", "quote": "...", "status": "resolved|deferred|blocking", "reader_question": "..."}], '
        '"rhetorical_moves": [{"location": "...", "move": "importance|prior_landscape|pain_point|solution|method_preview|results_preview|other", "summary": "..."}], '
        '"open_question_peak": "...", "lab_report_tells": [{"location": "...", "quote": "...", "why_lab_report": "..."}]}\n\n'
        f"--- PAGES 1-2 ONLY ---\n{front_text}\n--- END PAGES 1-2 ---"
    )


def validate_front_read_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    ok_d, err_d = _core.validate_payload("front_read", parsed)
    if not ok_d:
        return False, {}, err_d
    fv, raw_z = parsed["front_verdict"], parsed.get("zip_paragraphs") or []
    if not isinstance(raw_z, list):
        return False, {}, "zip_paragraphs must be a list"
    risk = str(fv.get("zip_archive_risk") or "low").strip().lower()
    verdict = {
        "readable_cold": bool(fv.get("readable_cold", True)),
        "zip_archive_risk": risk if risk in _ZIP_RISKS else "low",
        "top_front_friction": str(fv.get("top_front_friction") or "").strip()[:180],
    }
    undefs: list[dict[str, Any]] = []
    for idx, it in enumerate(parsed["undefined_forward_refs"], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed undefined_forward_refs row #{idx}"
        if q := str(it.get("quote") or "").strip():
            imp = str(it.get("impact") or "friction").strip().lower()
            undefs.append({
                "location": str(it.get("location") or "Intro").strip()[:48],
                "quote": q[:120],
                "why_confusing": str(it.get("why_confusing") or "").strip()[:160],
                "impact": imp if imp in _FRONT_IMPACTS else "friction",
            })
    evicts: list[dict[str, Any]] = []
    for idx, it in enumerate(parsed["page1_evictions"], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed page1_evictions row #{idx}"
        if q := str(it.get("quote") or "").strip():
            dest = str(it.get("evict_to") or "method").strip().lower()
            evicts.append({
                "location": str(it.get("location") or "Intro").strip()[:48],
                "quote": q[:120],
                "evict_to": dest if dest in _EVICT_TARGETS else "method",
                "reason": str(it.get("reason") or "").strip()[:160],
            })
    zips = [
        {
            "location": str(it.get("location") or "Intro").strip()[:48],
            "job_count": max(1, int(it["job_count"])) if str(it.get("job_count", "")).isdigit() else 3,
            "summary": str(it.get("summary") or "").strip()[:160],
        }
        for it in raw_z if isinstance(it, dict)
    ]
    four_beat: dict[str, Any] = {}
    if isinstance(raw_fb := parsed.get("four_beat_funnel"), dict):
        mb = [str(x).strip()[:40] for x in (raw_fb.get("missing_beats") or []) if str(x).strip()] if isinstance(raw_fb.get("missing_beats"), list) else []
        mb_low = {x.lower() for x in mb}
        four_beat = {f"{b}_clear": bool(raw_fb[f"{b}_clear"]) if f"{b}_clear" in raw_fb else (b not in mb_low) for b in _FOUR_BEATS}
        for b in _FOUR_BEATS:
            if not four_beat[f"{b}_clear"] and b not in mb_low:
                mb.append(b)
                mb_low.add(b)
        four_beat["missing_beats"] = mb
    causal_nodes = [
        {
            "location": str(it.get("location") or "Intro").strip()[:48],
            "kind": k if (k := str(it.get("kind") or "process").lower()) in _CAUSAL_KINDS else "process",
            "quote": str(it["quote"]).strip()[:120],
            "status": st if (st := str(it.get("status") or "deferred").lower()) in _CAUSAL_STATUSES else "deferred",
            "reader_question": str(it.get("reader_question") or "").strip()[:160],
        }
        for it in (parsed.get("causal_nodes") or []) if isinstance(it, dict) and str(it.get("quote") or "").strip()
    ]
    rhet_moves = [
        {
            "location": str(it.get("location") or "Intro").strip()[:48],
            "move": mv if (mv := str(it.get("move") or "other").lower()) in _RHETORICAL_MOVES else "other",
            "summary": str(it.get("summary") or "").strip()[:140],
        }
        if isinstance(it, dict) else {"location": "Intro", "move": "other", "summary": str(it).strip()[:140]}
        for it in (parsed.get("rhetorical_moves") or []) if (isinstance(it, dict) or str(it).strip())
    ]
    lab_tells = [
        {"location": str(it.get("location") or "Intro").strip()[:48], "quote": str(it["quote"]).strip()[:120], "why_lab_report": str(it.get("why_lab_report") or "").strip()[:160]}
        for it in (parsed.get("lab_report_tells") or []) if isinstance(it, dict) and str(it.get("quote") or "").strip()
    ]
    return True, {
        "verdict": verdict, "four_beat_funnel": four_beat, "undefined_forward_refs": undefs,
        "page1_evictions": evicts, "zip_paragraphs": zips, "causal_nodes": causal_nodes,
        "rhetorical_moves": rhet_moves, "open_question_peak": str(parsed.get("open_question_peak") or "").strip()[:220], "lab_report_tells": lab_tells,
    }, ""


def build_front_challenge_prompt(full_text: str, pass1: dict[str, Any], *, focus: str = "") -> str:
    cands = []
    item_specs = (
        ("undefined_forward_refs", "U", "undefined_forward_ref", "quote"),
        ("page1_evictions", "E", "page1_eviction", "quote"),
        ("zip_paragraphs", "Z", "zip_paragraph", "summary"),
        ("lab_report_tells", "L", "lab_report_tell", "quote"),
    )
    for key, pfx, cat, qk in item_specs:
        for idx, row in enumerate(pass1.get(key) or [], 1):
            cands.append({"id": f"{pfx}{idx}", "category": cat, "location": row.get("location", "Intro"), "quote": row.get(qk, "")})
    cue = f"Author priority focus: {focus}\n" if focus else ""
    return (
        "ADVERSARIAL FRONT-READ CHALLENGER (PASS 2 — FULL-PAPER REFUTATION AUDIT).\n"
        "Refute false positives ONLY with one of 5 grounds: `defined_earlier`, `standard_background`, "
        "`standard_4beat_convention`, `legitimate_deferred_preview` (CRITICAL NON-EXCUSE: never refute a missing grammatical subject, "
        "owner ellipsis, or orphan contrast modifier), "
        "`claim_distortion_risk`. Set `requires_human_commitment=true` only when changing scientific claims/scope.\n"
        f"{cue}Return STRICT JSON only:\n"
        '{"challenge_verdict": {"false_positives_found": 0, "zip_archive_risk_override": "keep|low|medium|high", "summary": "..."}, '
        '"decisions": [{"id": "U1", "quote": "...", "verdict": "confirm|refute", '
        '"ground": "defined_earlier|standard_background|standard_4beat_convention|'
        'legitimate_deferred_preview|claim_distortion_risk|none", '
        '"requires_human_commitment": false, "reason": "..."}]}\n\n'
        f"--- CANDIDATES ---\n{json.dumps(cands, ensure_ascii=False, indent=2)}\n--- END ---\n\n"
        f"--- FULL MAIN PAPER ---\n{(full_text or '')[:65_000]}\n--- END ---"
    )


def validate_challenge_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    ok_d, err_d = _core.validate_payload("challenge", parsed)
    if not ok_d:
        return False, {}, err_d
    cv = parsed.get("challenge_verdict") if isinstance(parsed.get("challenge_verdict"), dict) else {}
    ovr = o if (o := str(cv.get("zip_archive_risk_override") or "keep").strip().lower()) in ("keep", "low", "medium", "high") else "keep"
    decisions: list[dict[str, Any]] = []
    for idx, it in enumerate(parsed["decisions"], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed challenge decision #{idx}"
        vd = str(it.get("verdict") or "").strip().lower()
        cid, quote = str(it.get("id") or "").strip().upper(), str(it.get("quote") or "").strip()[:120]
        if vd not in _CHALLENGE_VERDICTS or not (cid or quote):
            return False, {}, f"challenge decision #{idx} invalid verdict/id/quote"
        gnd = str(it.get("ground") or "none").strip().lower()
        if vd == "refute" and gnd not in CHALLENGE_GROUNDS:
            vd, gnd = "confirm", "none"
        decisions.append({
            "id": cid, "quote": quote, "verdict": vd,
            "ground": gnd if gnd in CHALLENGE_GROUNDS else "none",
            "requires_human_commitment": bool(it.get("requires_human_commitment", False)),
            "reason": str(it.get("reason") or "").strip()[:180],
        })
    verdict_out = {
        "zip_archive_risk_override": ovr,
        "summary": str(cv.get("summary") or "").strip()[:200],
        "false_positives_found": sum(1 for d in decisions if d["verdict"] == "refute"),
    }
    return True, {"verdict": verdict_out, "decisions": decisions}, ""


def _apply_challenge_decisions(pass1: dict[str, Any], ch_clean: dict[str, Any]) -> dict[str, Any]:
    decs = ch_clean["decisions"]
    by_id = {d["id"]: d for d in decs if d["id"]}
    by_quote = {" ".join(d["quote"].lower().split()): d for d in decs if d["quote"]}
    dropped, confirmed_cnt = [], 0

    def _filt(rows: list[dict[str, Any]], pfx: str, cat: str, qk: str = "quote") -> list[dict[str, Any]]:
        nonlocal confirmed_cnt
        kept = []
        for idx, row in enumerate(rows, 1):
            cid, qv = f"{pfx}{idx}", str(row.get(qk) or "")
            dec = by_id.get(cid) or by_quote.get(" ".join(qv.lower().split()))
            if dec and dec["verdict"] == "refute" and dec["ground"] in CHALLENGE_GROUNDS:
                dropped.append({"id": cid, "category": cat, "location": str(row.get("location") or "Intro"), "quote": qv[:120], "ground": dec["ground"], "reason": dec["reason"]})
                continue
            item = dict(row)
            if dec:
                confirmed_cnt += 1
                item.update(requires_human_commitment=bool(dec["requires_human_commitment"]), challenge_status="confirmed", challenge_reason=dec["reason"])
            else:
                item.setdefault("requires_human_commitment", False)
            kept.append(item)
        return kept

    orig_zips = list(pass1.get("zip_paragraphs") or [])
    undefs = _filt(list(pass1.get("undefined_forward_refs") or []), "U", "undefined_forward_ref")
    evicts = _filt(list(pass1.get("page1_evictions") or []), "E", "page1_eviction")
    zips = _filt(orig_zips, "Z", "zip_paragraph", qk="summary")
    labs = _filt(list(pass1.get("lab_report_tells") or []), "L", "lab_report_tell")
    verdict = dict(pass1.get("verdict") or {})
    if (ovr := ch_clean["verdict"]["zip_archive_risk_override"]) in _ZIP_RISKS:
        verdict["zip_archive_risk"] = ovr
    elif orig_zips and not zips and verdict.get("zip_archive_risk") in ("medium", "high"):
        verdict["zip_archive_risk"] = "low"
    blk = sum(1 for u in undefs if u.get("impact") == "block") + (1 if verdict.get("zip_archive_risk") == "high" else 0)
    if blk == 0 and dropped:
        verdict["readable_cold"] = True
    return {
        "verdict": verdict, "undefined_forward_refs": undefs, "page1_evictions": evicts,
        "zip_paragraphs": zips, "lab_report_tells": labs, "dropped_false_positives": dropped,
        "dropped_count": len(dropped), "confirmed_count": confirmed_cnt,
        "blocking_count": blk, "eviction_count": len(evicts),
    }


def _sanitize_for_prompt(text: str, project_root: Path | None = None) -> str:
    cr = _opt_mod("rds.doc.cleanroom")
    if cr is not None and hasattr(cr, "sanitize_with_vault"):
        san, _ = cr.sanitize_with_vault(str(text or ""), project_root=project_root)
        return str(san)
    raw_b = _core.scrub_bundle_bytes(str(text or "").encode("utf-8"))
    return (raw_b[0] if isinstance(raw_b, tuple) else raw_b).decode("utf-8", errors="replace")


def _default_causal_dispatch() -> Callable[..., dict[str, Any]] | None:
    dmod = _opt_mod("rds.compute.dispatch")
    fn = getattr(dmod, "dispatch_worker", None) if dmod is not None else None
    return fn if callable(fn) else None


def run_front_challenge_call(
    full_text: str, pass1: dict[str, Any], *, out_dir: Path, model: str, effort: str = "high",
    focus: str = "", timeout: int = _core.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _core.UNSET_IDLE_TIMEOUT, runner: Any = None,
) -> dict[str, Any]:
    safe_full = _sanitize_for_prompt(full_text)
    with _core.isolated_temp_dir("rds_iso_front_chal_") as chal_cwd:
        ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(
            build_front_challenge_prompt(safe_full, pass1, focus=focus), cwd=chal_cwd, model=model, effort=effort,
            out_file=out_dir / "front_challenge_raw.json", timeout=timeout, idle_timeout=idle_timeout, runner=runner,
        )
    vok, ch_clean, verr = validate_challenge_payload(parsed) if ok else (False, {}, diag or (raw or "front challenge failed")[:240])
    if not (ok and vok):
        return {
            "challenged": False, "status": "skipped", "error": verr, "model_used": actual_mdl,
            "dropped_count": 0, "confirmed_count": 0, "dropped_false_positives": [], "summary": "",
        }
    return {"challenged": True, "status": "completed", "model_used": actual_mdl, "summary": ch_clean["verdict"]["summary"], **_apply_challenge_decisions(pass1, ch_clean)}


def run_front_read_call(
    front_text: str, *, out_dir: Path, model: str, effort: str = "high", focus: str = "",
    timeout: int = _core.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _core.UNSET_IDLE_TIMEOUT,
    runner: Any = None, full_text: str = "", enable_challenge: bool = True,
) -> dict[str, Any]:
    safe_front = _sanitize_for_prompt(front_text)
    with _core.isolated_temp_dir("rds_iso_front_only_") as front_cwd:
        ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(
            build_front_read_prompt(safe_front, focus=focus), cwd=front_cwd, model=model, effort=effort,
            out_file=out_dir / "front_read_raw.json", timeout=timeout, idle_timeout=idle_timeout, runner=runner,
        )
    vok, clean, verr = validate_front_read_payload(parsed) if ok else (False, {}, diag or (raw or "front cold-read failed")[:240])
    if not (ok and vok):
        return {
            "ok": False, "error": verr, "model_used": actual_mdl, "front_chars": len(front_text),
            "verdict": {}, "four_beat_funnel": {}, "undefined_forward_refs": [],
            "page1_evictions": [], "zip_paragraphs": [], "causal_nodes": [],
            "rhetorical_moves": [], "open_question_peak": "", "lab_report_tells": [],
            "dropped_false_positives": [],
            "challenge": {"challenged": False, "status": "skipped", "dropped_count": 0},
            "blocking_count": 0, "eviction_count": 0,
        }
    verdict = clean["verdict"]
    undefs = clean["undefined_forward_refs"]
    evicts = clean["page1_evictions"]
    zips = clean["zip_paragraphs"]
    labs = clean["lab_report_tells"]
    blk = sum(1 for u in undefs if u["impact"] == "block") + (1 if verdict["zip_archive_risk"] == "high" else 0)
    ev_cnt, dropped_fps = len(evicts), []
    needs_chal = blk > 0 or verdict["zip_archive_risk"] in ("medium", "high") or bool(labs)
    if not enable_challenge:
        chal_meta: dict[str, Any] = {"challenged": False, "status": "disabled", "dropped_count": 0}
    elif not needs_chal:
        chal_meta = {"challenged": False, "status": "not_needed", "dropped_count": 0}
    elif not (full_text or "").strip():
        chal_meta = {"challenged": False, "status": "skipped", "dropped_count": 0}
    else:
        ch_res = run_front_challenge_call(
            full_text, clean, out_dir=out_dir, model=model, effort=effort,
            focus=focus, timeout=timeout, idle_timeout=idle_timeout, runner=runner,
        )
        if ch_res.get("challenged"):
            verdict = ch_res["verdict"]
            undefs = ch_res["undefined_forward_refs"]
            evicts = ch_res["page1_evictions"]
            zips = ch_res["zip_paragraphs"]
            labs = ch_res["lab_report_tells"]
            dropped_fps = ch_res["dropped_false_positives"]
            blk, ev_cnt = int(ch_res["blocking_count"]), int(ch_res["eviction_count"])
            chal_meta = {
                "challenged": True, "status": "completed",
                "model_used": ch_res.get("model_used", ""),
                "dropped_count": len(dropped_fps),
                "confirmed_count": int(ch_res.get("confirmed_count") or 0),
                "summary": str(ch_res.get("summary") or ""),
            }
        else:
            extra_err = {"error": ch_res["error"]} if ch_res.get("error") else {}
            chal_meta = {"challenged": False, "status": "skipped", "dropped_count": 0, **extra_err}
    return {
        "ok": True, "model_used": actual_mdl, "front_chars": len(front_text),
        "verdict": verdict, "four_beat_funnel": clean["four_beat_funnel"],
        "undefined_forward_refs": undefs, "page1_evictions": evicts,
        "zip_paragraphs": zips, "causal_nodes": clean["causal_nodes"],
        "rhetorical_moves": clean["rhetorical_moves"],
        "open_question_peak": clean["open_question_peak"], "lab_report_tells": labs,
        "dropped_false_positives": dropped_fps, "challenge": chal_meta,
        "blocking_count": blk, "eviction_count": ev_cnt,
    }


def _norm_grounding(raw: Any, default: str = "G2") -> str:
    s = str(raw or "").strip().upper()
    return s if s in GROUNDING_RANK else default


def build_outline_prompt(main_text: str, *, ledger_text: str = "", claims_text: str = "", prior_art_text: str = "", focus: str = "") -> str:
    cue = f"Author priority focus: {focus}\n" if focus else ""
    extra = "\n\n".join(b for b in (prior_art_text, ledger_text, claims_text) if b)
    extra_blk = f"{extra}\n\n" if extra else ""
    return (
        "You are a Developmental Editor building a 30-second structural X-ray BEFORE prose is rewritten.\n"
        "Judge structural flow, missing causal bridges, claim-evidence grounding (G0..G4), and qualifier preservation.\n"
        "Produce TWO tables in STRICT JSON: `reverse_outline` (one row per paragraph, <=25 rows) and `claim_evidence_matrix`.\n"
        f"{cue}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"outline_verdict": {"spine_coherent": true|false, "top_structural_defect": "...", "laundering_risk": "low|medium|high", "ready_to_rewrite_prose": true|false}, '
        '"reverse_outline": [{"section": "Intro", "para": 1, "actual_argument": "...", '
        '"bridge_to_next": "... or MISSING", "flag": "ok|missing_bridge|redundant|misplaced|multi_job"}], '
        '"claim_evidence_matrix": [{"claim_id": "CLM-001 or NEW-01", "location": "...", "proposition": "...", '
        '"qualifiers": {"scope": "...", "quantity": "...", "comparison_baseline": "...", "condition": "..."}, '
        '"evidence_ref": "...", "grounding": "G0|G1|G2|G3|G4", "verdict": "supported|qualifier_drifted|partial_evidence|unsupported", "note": "..."}]}\n\n'
        f"{extra_blk}--- FULL MAIN PAPER ---\n{main_text[:65_000]}\n--- END MAIN PAPER ---"
    )


def validate_outline_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    ok_d, err_d = _core.validate_payload("outline", parsed)
    if not ok_d:
        return False, {}, err_d
    ro_rows: list[dict[str, Any]] = []
    for idx, r in enumerate(parsed["reverse_outline"], 1):
        if not isinstance(r, dict) or not (arg := str(r.get("actual_argument") or "").strip()):
            return False, {}, f"malformed reverse_outline row #{idx}"
        flg = str(r.get("flag") or "ok").strip().lower()
        ro_rows.append({
            "section": str(r.get("section") or "?").strip(),
            "para": int(r.get("para") or idx),
            "actual_argument": arg[:180],
            "bridge_to_next": str(r.get("bridge_to_next") or "").strip()[:140],
            "flag": flg if flg in OUTLINE_FLAGS else "ok",
        })
    cm_rows: list[dict[str, Any]] = []
    for idx, c in enumerate(parsed["claim_evidence_matrix"], 1):
        if not isinstance(c, dict):
            return False, {}, f"malformed claim_evidence_matrix row #{idx}"
        prop, vd = str(c.get("proposition") or "").strip(), str(c.get("verdict") or "").strip().lower()
        if not prop or vd not in CLAIM_VERDICTS:
            return False, {}, f"claim_evidence_matrix row #{idx} invalid proposition or verdict"
        qd = c.get("qualifiers") if isinstance(c.get("qualifiers"), dict) else {}
        cm_rows.append({
            "claim_id": str(c.get("claim_id") or f"NEW-{idx:02d}").strip(),
            "location": str(c.get("location") or "?").strip(),
            "proposition": prop[:220],
            "qualifiers": {
                k: str(qd.get(k) or "").strip()
                for k in ("scope", "quantity", "comparison_baseline", "condition")
            },
            "evidence_ref": str(c.get("evidence_ref") or "MISSING").strip()[:120],
            "grounding": _norm_grounding(c.get("grounding"), "G0"),
            "verdict": vd, "note": str(c.get("note") or "").strip()[:200],
        })
    return True, {"verdict": parsed["outline_verdict"], "reverse_outline": ro_rows, "claim_evidence_matrix": cm_rows}, ""


def run_outline_impl(
    target: Path, *, out_dir: Path, model: str = "", effort: str = "high", focus: str = "",
    pdf_path: Path | None = None, timeout: int = _core.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = _core.UNSET_IDLE_TIMEOUT, runner: Any = None, dry_run: bool = False,
    single_file: bool = False, with_prior_art: bool = True, live_prior_art: bool = False,
    with_front_read: bool = True, with_challenge: bool = True,
    report_fn: Callable[..., Path] | None = None, history_dir: Path | None = None,
    prompt_builder: Callable[..., str] | None = None,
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
    ledger_obj, ledger_text = _ledger.load_ledger_prompt_context(target)
    has_claims = bool(ledger_text and "FROZEN CLAIM-EVIDENCE CONTRACTS" in ledger_text)
    claims_text = "" if has_claims else (_ledger.format_claims_for_prompt(ledger_obj) if ledger_obj else "")
    b_tok, b_sha = "", ""
    try:
        with _core.isolated_temp_dir("rds_iso_outline_") as iso_dir:
            mb = _core.prepare_blank_bundle(target, out_dir=iso_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=False, single_file=single_file)
            man_sha = str(mb["manuscript_sha256"])
            b_sha = _triage.resolve_budget_evidence_sha(target, str(mb["manuscript_sha256_full"]))
            if not dry_run:
                bgt = _triage.reserve_shared_review_budget(target, b_sha, mode="outline", history_dir=history_dir)
                if not bgt["allowed"]:
                    res_stop = {
                        "mode": "outline", "ok": False, "complete": False,
                        "hard_stop": bgt["code"], "message": bgt.get("message", ""),
                        "manuscript_sha": man_sha, "resolved_target": str(target),
                        "reverse_outline": [], "claim_evidence_matrix": [], "claim_audit": None,
                    }
                    _fs.atomic_write_json(out_dir / "outline_summary.json", res_stop)
                    return res_stop
                b_tok = str(bgt.get("token") or "")
            full_text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
            main_text = slice_main_body(full_text, max_chars=180_000)
            front_text = slice_front_only(main_text)
            pa_items, pa_text = _ledger.build_prior_art_dossier(target, main_text, live_arxiv=live_prior_art) if with_prior_art else ([], "")
            if pa_text:
                (iso_dir / "prior_art_dossier.md").write_text(pa_text + "\n", encoding="utf-8")
            pb_fn = prompt_builder if callable(prompt_builder) else build_outline_prompt
            prompt = pb_fn(main_text, ledger_text=ledger_text, claims_text=claims_text, prior_art_text=pa_text, focus=focus)
            base = {
                "mode": "outline", "isolated_cwd": True, "resolved_target": str(target),
                "manuscript_sha": man_sha, "model": eff_model, "sources": list(mb["source_files"]),
                "prior_art_count": len(pa_items), "prior_art": pa_items[:6],
                "claims_loaded": bool(claims_text or has_claims),
                "front_read_enabled": bool(with_front_read),
                "challenge_enabled": bool(with_front_read and with_challenge),
            }
            if dry_run:
                front_p = build_front_read_prompt(front_text, focus=focus) if with_front_read else ""
                res = {
                    **base, "dry_run": True, "ok": True, "complete": True,
                    "prompt_chars": len(prompt), "front_prompt_chars": len(front_p),
                    "reverse_outline": [], "claim_evidence_matrix": [],
                    "flagged_paragraphs": 0, "drifted_claim_count": 0,
                    "unsupported_claim_count": 0, "front_blocking_count": 0,
                    "front_eviction_count": 0, "claim_audit": None,
                }
                _fs.atomic_write_json(out_dir / "outline_summary.json", res)
                return res
            front_res: dict[str, Any] = {}
            if with_front_read:
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    fut_o = pool.submit(
                        _core.call_reviewer_json, prompt, cwd=iso_dir, model=eff_model,
                        effort=effort, out_file=out_dir / "outline_raw.json",
                        timeout=timeout, idle_timeout=idle_timeout, runner=runner,
                    )
                    fut_f = pool.submit(
                        run_front_read_call, front_text, out_dir=out_dir, model=eff_model,
                        effort=effort, focus=focus, timeout=timeout, idle_timeout=idle_timeout,
                        runner=runner, full_text=main_text, enable_challenge=with_challenge,
                    )
                    ok, parsed, raw, actual_mdl, diag = fut_o.result()
                    front_res = fut_f.result()
            else:
                ok, parsed, raw, actual_mdl, diag = _core.call_reviewer_json(
                    prompt, cwd=iso_dir, model=eff_model, effort=effort,
                    out_file=out_dir / "outline_raw.json", timeout=timeout,
                    idle_timeout=idle_timeout, runner=runner,
                )
            vok, clean, verr = validate_outline_payload(parsed) if ok else (False, {}, diag or (raw or "outline call failed")[:240])
        if not (ok and vok):
            res = {
                **base, "ok": False, "complete": False, "model_used": actual_mdl,
                "error": verr, "verdict": {}, "reverse_outline": [],
                "claim_evidence_matrix": [], "flagged_paragraphs": 0,
                "drifted_claim_count": 0, "unsupported_claim_count": 0,
                "front_read": front_res,
                "front_blocking_count": int(front_res.get("blocking_count") or 0),
                "front_eviction_count": int(front_res.get("eviction_count") or 0),
                "claim_audit": None,
            }
        else:
            claim_audit = _ledger.reconcile_claims_with_ledger(target, claim_rows=clean["claim_evidence_matrix"], main_text=main_text)
            det_chk = _ledger.check_ledger_deterministic(target, main_text=main_text)
            ro = clean["reverse_outline"]
            f_blk, f_ev = int(front_res.get("blocking_count") or 0), int(front_res.get("eviction_count") or 0)
            front_complete = (not with_front_read) or bool(front_res.get("ok"))
            front_ok = front_complete and f_blk == 0 and str((front_res.get("verdict") or {}).get("zip_archive_risk") or "low") != "high"
            complete = bool(claim_audit["complete"] and front_complete)
            if b_tok and ok and vok and front_complete:
                _triage.commit_shared_review_budget(target, b_sha, b_tok, mode="outline", history_dir=history_dir)
                b_tok = ""
            res = {
                **base,
                "ok": bool(complete and claim_audit["ok"] and det_chk["clean_for_regression"] and front_ok),
                "complete": complete, "model_used": actual_mdl,
                "verdict": clean["verdict"], "reverse_outline": ro,
                "claim_evidence_matrix": clean["claim_evidence_matrix"],
                "flagged_paragraphs": sum(1 for r in ro if r.get("flag") != "ok"),
                "drifted_claim_count": len(claim_audit["drifted_claim_ids"]),
                "unsupported_claim_count": len(claim_audit["unsupported_claims"]),
                "lock_breach_count": len(det_chk["lock_breaches"]),
                "front_read": front_res, "front_blocking_count": f_blk,
                "front_eviction_count": f_ev, "claim_audit": claim_audit,
                "deterministic_check": det_chk,
            }
        if report_fn is not None:
            res["stanford_report"] = str(report_fn(res, out_dir, raw_text=main_text))
        _fs.atomic_write_json(out_dir / "outline_summary.json", res)
        return res
    finally:
        if b_tok:
            _triage.release_shared_review_budget(target, b_sha, b_tok, history_dir=history_dir)


def build_blind_cloze_prompt(slice_obj: dict[str, Any], *, project_root: Path | None = None) -> str:
    safe_title = _sanitize_for_prompt(str(slice_obj.get("title") or ""), project_root=project_root)
    safe_key = _sanitize_for_prompt(str(slice_obj.get("key") or ""), project_root=project_root)
    safe_pref = _sanitize_for_prompt(str(slice_obj.get("visible_prefix") or ""), project_root=project_root)
    safe_focus = _sanitize_for_prompt(str(slice_obj.get("focus_span") or ""), project_root=project_root)
    return (
        f"You are a first-time linear reader at `{safe_title}`.\n"
        "All later sections, Appendix, and author blueprints are physically deleted. Do NOT guess ahead.\n"
        "Complete: (1) `referent_cloze`, (2) `reconstructed_dataflow`, (3) `stranger_stalls`.\n"
        'Return STRICT JSON only:\n{"slice": "' + safe_key + '", "can_follow_linearly": true|false, '
        '"referent_cloze": [{"term": "...", "status": "DEFINED_IN_PREFIX|UNDEFINED_FORWARD_JUMP", "detail": "..."}], '
        '"reconstructed_dataflow": "...", "stranger_stalls": [{"quote": "...", "why_linear_reader_stops": "..."}]}\n\n'
        f"--- VISIBLE CUMULATIVE PREFIX ---\n{safe_pref}\n--- END ---\n\n"
        f"--- FOCUS SPAN ---\n{safe_focus}\n--- END ---"
    )


def run_causal_prefix_cloze(
    full_tex: str, *, mode: str = "front2", out_dir: Path, model: str = "", effort: str = "high",
    timeout: int = _core.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = _core.UNSET_IDLE_TIMEOUT,
    runner: Any = None, total_main_pages: int = 9,
) -> dict[str, Any]:
    dag = scan_causal_prefix_dag(full_tex)
    eff_mode = str(mode or "front2").strip().lower()
    if eff_mode == "off":
        return {"ok": dag["ok"], "mode": "off", "dag": dag, "slices": [], "stall_count": 0}
    slices = build_causal_prefix_slices(full_tex, mode=eff_mode, total_main_pages=total_main_pages)
    eff_mdl = model or _profile.role_model("pi-worker", skill="paper-write") or _profile.role_model("independent-reviewer", skill="paper-write") or "stepthesis/step-5"

    def _run_one(sl: dict[str, Any]) -> dict[str, Any]:
        with _core.isolated_temp_dir(f"rds_iso_cloze_{sl['key']}_") as cdir:
            ok, parsed, raw, used_mdl, diag = _core.call_reviewer_json(
                build_blind_cloze_prompt(sl), cwd=cdir, model=eff_mdl, effort=effort,
                out_file=out_dir / f"cloze_{sl['key']}.json",
                timeout=timeout, idle_timeout=idle_timeout, runner=runner,
            )
        valid = bool(ok and isinstance(parsed, dict))
        stalls = list(parsed.get("stranger_stalls") or []) if valid else []
        jumps = (
            [
                r for r in (parsed.get("referent_cloze") or [])
                if isinstance(r, dict) and str(r.get("status") or "").upper() == "UNDEFINED_FORWARD_JUMP"
            ]
            if valid else []
        )
        err_kw = {"error": (diag or raw or "cloze failed")[:200]} if not valid else {}
        return {
            "key": sl["key"], "title": sl["title"], "ok": valid, "model_used": used_mdl,
            "can_follow_linearly": (parsed.get("can_follow_linearly") is True) if valid else False,
            "undefined_jumps": jumps, "stranger_stalls": stalls, **err_kw,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(slices)))) as ex:
        rows = list(ex.map(_run_one, slices)) if slices else []
    stall_cnt = sum(len(r["undefined_jumps"]) + len(r["stranger_stalls"]) for r in rows)
    all_ok = dag["ok"] and stall_cnt == 0 and bool(rows) and all(r["ok"] and r["can_follow_linearly"] for r in rows)
    return {"ok": all_ok, "mode": eff_mode, "dag": dag, "slices": rows, "stall_count": stall_cnt}


def slice_exemplar_sections(exemplar_path: Path | None) -> dict[str, str]:
    if exemplar_path is None or not exemplar_path.is_file():
        return {}
    raw = _core._extract_pdf_text(exemplar_path) if exemplar_path.suffix.lower() == ".pdf" else exemplar_path.read_text(encoding="utf-8-sig", errors="replace")
    cut = re.search(r"\n\s*(?:References|Bibliography|Appendix\s+A)\s*\n", raw)
    txt = raw[: cut.start()] if (cut and cut.start() > 1500) else raw
    if "\\section" in txt:
        secs, abs_m = list(_SEC_HEAD_RE.finditer(txt)), _ABS_RE.search(txt)
        out = {"P1": (abs_m.group(0) if abs_m else (txt[: secs[0].start()] if secs else txt[:2500])).strip()[:6000]}
        for i, sm in enumerate(secs):
            out[f"P{i + 2}"] = txt[sm.start() : (secs[i + 1].start() if i + 1 < len(secs) else len(txt))].strip()[:12000]
        return out
    matches = [m for m in re.finditer(r"(?:^|\n)\s*(\d+)\s*(?:[.\n])\s*([A-Z][A-Za-z0-9 ,:\-]{2,70})\n", txt) if 1 <= int(m.group(1)) <= 12]
    if not matches:
        return {"P1": txt[:3500].strip()}
    out = {"P1": txt[: matches[0].start()].strip()[:5000]}
    for i, m in enumerate(matches):
        out[f"P{i + 2}"] = txt[m.start() : (matches[i + 1].start() if i + 1 < len(matches) else len(txt))].strip()[:12000]
    return out


def generate_causal_packets(
    full_tex: str, out_dir: Path, *, waves: str = "all",
    exemplar_path: Path | None = None, exemplar_label: str = "Target-Venue Exemplar",
) -> list[dict[str, Any]]:
    pkt_dir = out_dir / "packets"
    pkt_dir.mkdir(parents=True, exist_ok=True)
    slices = build_causal_prefix_slices(full_tex, mode="all_sections")
    ex_map = slice_exemplar_sections(exemplar_path)
    w_mode, packets = str(waves or "all").strip().lower(), []
    for idx, sl in enumerate(slices, 1):
        if (w_mode == "wave1" and idx > 3) or (w_mode == "wave2" and idx <= 3):
            continue
        pid, is_p1 = f"P{idx}", idx == 1
        prior_txt = sl["visible_prefix"][: max(0, len(sl["visible_prefix"]) - len(sl["focus_span"]))].strip() if not is_p1 else ""
        ex_sec = ex_map.get(pid) or (ex_map.get(f"P{min(idx, max(1, len(ex_map)))}") if ex_map else "")
        if ex_sec:
            ex_blk = f"## BENCHMARK EXEMPLAR ({exemplar_label}) — Matched {pid}\n{ex_sec}\n\n"
        else:
            ex_blk = (
                "## EXEMPLAR STRUCTURAL CALIPER\n"
                "- Abstract: 160-210 words, <=3 symbols, 0 defensive parentheticals.\n"
                "- Body: 3-8 line atomic Definition/Lemma/Theorem blocks with plain intuition.\n\n"
            )
        hdr = f"# CAUSAL MASKING LEVEL {idx} ({pid}): {sl['title']} (Later Sections Masked)\n\n"
        if is_p1:
            body = f"{hdr}{ex_blk}## TARGET — {pid}\n{sl['visible_prefix']}\n"
        else:
            body = (
                f"{hdr}{ex_blk}## PRIOR PREFIX\n{prior_txt}\n\n"
                f"## TARGET SECTION — {pid}\n{sl['focus_span']}\n"
            )
        pfile = pkt_dir / f"{pid}_{sl['key']}.md"
        pfile.write_text(body, encoding="utf-8")
        desc = "Title+Abstract ONLY" if is_p1 else f"Prefix -> {sl['title']}"
        packets.append({"id": pid, "key": sl["key"], "title": sl["title"], "is_p1": is_p1, "desc": desc, "packet_path": pfile})
    return packets


def build_causal_masked_prompt(pid: str, desc: str, *, is_p1: bool, exemplar_label: str = "标杆论文", doc_format: str = "latex") -> str:
    if doc_format == "markdown":
        return f"严格物理因果遮挡（Causal Masking）顺序阅读审计：{desc}。\n首行给出 `可读性裁决：X/10`，列出前向跳步、未铺垫术语与 AI 腔，并从最早断裂处示范顺流重铸。\n"
    return f"严格物理因果遮挡（Causal Masking）顶会审计（对照 {exemplar_label}）：{desc}。\n首行给出 `可读性裁决：X/10`，列出指标对照小表、违规清单、结构诊断与{'P1 英文精简摘要重写示范' if is_p1 else '逐段因果重构处方'}（800-1200 字）。\n"


def parse_causal_score_10(text: str) -> float | None:
    if not (m := _SCORE10_RE.search(text or "")):
        return None
    try:
        val = float(m.group(1) or m.group(2))
        return val if 0.0 <= val <= 10.0 else None
    except ValueError:
        return None


def run_causal_masked_audit(
    target: Path, *, out_dir: Path, waves: str = "all", exemplar: Path | None = None,
    models: list[str] | None = None, dual_family: bool = False, min_score_10: float = 7.0,
    timeout: int = 300, dry_run: bool = False, dispatch_fn: Any = None, history_dir: Path | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ws = _ws.discover_workspace(target, include_git=False)
    proj_root = Path(ws["project_root"]).resolve()
    is_md = bool(target.is_file() and target.suffix.lower() in (".md", ".markdown", ".txt"))
    pdir = (target.parent if is_md else (Path(ws["paper_dir"]) if ws.get("paper_dir") else (target if target.is_dir() else target.parent))).resolve()
    if target.is_file() and target.suffix.lower() in (".tex", ".md", ".markdown", ".txt"):
        full_tex = target.read_text(encoding="utf-8-sig", errors="replace")
    else:
        full_tex = _core.collect_manuscript(pdir, max_chars=240_000)[0]
    b_sha = _triage.resolve_budget_evidence_sha(pdir, _fs.sha256_bytes(full_tex.encode("utf-8")))
    b_tok = ""
    if waves == "all" and not dry_run and not is_md:
        bgt = _triage.reserve_shared_review_budget(pdir, b_sha, mode="causal", history_dir=history_dir)
        if not bgt["allowed"]:
            return {
                "mode": "causal", "ok": False, "complete": False,
                "hard_stop": bgt["code"], "error": bgt.get("message", ""),
                "dag": {"ok": True, "fault_count": 0, "faults": []}, "slices": [],
            }
        b_tok = str(bgt.get("token") or "")
    try:
        ex_path = exemplar.resolve() if (exemplar and exemplar.is_file() and not _fs.is_reparse_or_link(exemplar)) else None
        ex_label = ex_path.stem if ex_path else "Venue Gold Exemplar"
        dag = scan_causal_prefix_dag(full_tex)
        sanitized_tex = _sanitize_for_prompt(full_tex, project_root=proj_root)
        packets = generate_causal_packets(sanitized_tex, out_dir, waves=waves, exemplar_path=ex_path, exemplar_label=ex_label)
        if models:
            eff_models = [m.strip() for m in models if m.strip()]
        elif dual_family:
            m1 = _profile.role_model("pi-worker", skill="paper-write") or "stepthesis/step-5"
            m2 = _profile.role_model("cross-family-reviewer", skill="paper-write") or "gpt-6.3-astra"
            eff_models = [m1, ("gpt-6.3-astra" if "step-5" in m1 else "stepthesis/step-5") if m2.split("/")[-1] == m1.split("/")[-1] else m2]
        else:
            eff_models = [_profile.role_model("pi-worker", skill="paper-write") or "stepthesis/step-5"]
        if dry_run:
            summary = {
                "mode": "causal", "dry_run": True, "ok": dag["ok"], "waves": waves,
                "exemplar": str(ex_path) if ex_path else None, "models": eff_models, "dag": dag,
                "packets": [
                    {"id": p["id"], "title": p["title"], "path": str(p["packet_path"])}
                    for p in packets
                ],
            }
            _fs.atomic_write_json(out_dir / "causal_summary.json", summary)
            return summary
        eff_dispatch = dispatch_fn if dispatch_fn is not None else _default_causal_dispatch()
        if eff_dispatch is None:
            return {"mode": "causal", "ok": False, "complete": False, "error": "dispatch_fn required for live causal audit", "dag": dag, "slices": []}
        jobs = [(mdl, re.sub(r"[^a-zA-Z0-9]+", "_", mdl.split("/")[-1]).strip("_").lower()[:16], pkt) for pkt in packets for mdl in eff_models]

        def _exec_job(job: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
            mdl, tag, pkt = job
            raw_p = build_causal_masked_prompt(
                pkt["id"], pkt["desc"], is_p1=pkt["is_p1"],
                exemplar_label=ex_label, doc_format=dag.get("doc_format", "latex"),
            )
            prompt = _sanitize_for_prompt(raw_p, project_root=proj_root)
            with _core.isolated_temp_dir(f"rds_causal_{tag}_{pkt['id']}_") as iso_repo:
                iso_pkt = iso_repo / pkt["packet_path"].name
                pkt_txt = pkt["packet_path"].read_text(encoding="utf-8", errors="replace")
                iso_pkt.write_text(_sanitize_for_prompt(pkt_txt, project_root=proj_root), encoding="utf-8")
                res = eff_dispatch(
                    repo=iso_repo, task_id=f"causal-{tag}-{pkt['id']}", prompt=prompt,
                    model=mdl, sandbox="read-only", pure_reasoning=True, strict_context=True,
                    context_files=[iso_pkt.name], per_file_cap=75_000, total_cap=75_000, timeout=timeout,
                )
            reply = str(res.get("reply") or res.get("stdout") or res.get("error") or "").strip()
            md_out = out_dir / f"{tag}_{pkt['id']}.md"
            md_out.write_text(f"<!-- model={mdl} slice={pkt['id']} ok={res.get('ok')} -->\n{reply}\n", encoding="utf-8")
            return {
                "slice": pkt["id"], "title": pkt["title"], "model": mdl, "tag": tag,
                "ok": bool(res.get("ok")), "score_10": parse_causal_score_10(reply),
                "report_path": str(md_out), "excerpt": " ".join(reply.splitlines()[:4])[:220],
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(jobs)))) as ex:
            raw_rows = list(ex.map(_exec_job, jobs)) if jobs else []
        complete = bool(raw_rows and all(r["ok"] for r in raw_rows))
        if b_tok and complete:
            _triage.commit_shared_review_budget(pdir, b_sha, b_tok, mode="causal", history_dir=history_dir)
            b_tok = ""
        scores_all = [r["score_10"] for r in raw_rows if isinstance(r.get("score_10"), (int, float))]
        by_slice = []
        for pkt in packets:
            srows = [r for r in raw_rows if r["slice"] == pkt["id"]]
            svals = [r["score_10"] for r in srows if r.get("ok") and isinstance(r.get("score_10"), (int, float))]
            min_s = min(svals) if svals else None
            passes = (
                len(svals) == len(eff_models) and all(r["ok"] for r in srows)
                and min_s is not None and min_s >= min_score_10
            )
            by_slice.append({
                "id": pkt["id"], "title": pkt["title"], "packet_path": str(pkt["packet_path"]),
                "min_score_10": min_s, "passes_bar": bool(passes), "reviews": srows,
            })
        summary = {
            "schema": "rds.causal_masked_audit.v1", "mode": "causal",
            "ok": bool(complete and all(s["passes_bar"] for s in by_slice) and dag["ok"]),
            "complete": complete, "waves": waves,
            "exemplar": str(ex_path) if ex_path else None,
            "models": eff_models, "min_score_bar": min_score_10,
            "mean_score_10": round(sum(scores_all) / len(scores_all), 2) if scores_all else None,
            "dag": dag, "slices": by_slice, "report_markdown_path": str(out_dir / "causal_report.md"),
        }
        lines = [f"# 因果遮挡前缀盲评总表 (`waves={waves}`, `bar={min_score_10}/10`)", "", "| 切片 | 最低分 | 状态 |", "| :--- | :---: | :---: |"]
        lines.extend(
            f"| **{s['id']}** · {s['title'][:44]} | "
            f"{s['min_score_10'] if s['min_score_10'] is not None else '?'} | "
            f"{'PASS' if s['passes_bar'] else 'BLOCK'} |"
            for s in by_slice
        )
        (out_dir / "causal_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        _fs.atomic_write_json(out_dir / "causal_summary.json", summary)
        return summary
    finally:
        if b_tok:
            _triage.release_shared_review_budget(pdir, b_sha, b_tok, history_dir=history_dir)


def __getattr__(name: str) -> Any:
    if name in ("build_reader_prompt", "build_section_reader_prompt", "build_global_editor_prompt"):
        return getattr(importlib.import_module("rds.doc.review_readers"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
