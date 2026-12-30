"""Section-parallel outsider reader + whole-paper editorial consolidation (`rds review --mode reader`).

Replaces single-finding micro-patching with two distinct information conditions:
  1. Stage 1 (Section-Parallel Zero-Lookahead, uncapped): reads Front (Pages 1-2 only) and each main section
     with ONLY prior text as context, interrogating setup/provenance, causal bridges, lab register, framing,
     and section exhibits.
  2. Stage 2 (Whole-Paper Editorial Consolidation): independently audits full main PDF/prose proportions,
     patch-scarring, and venue caliper, then merges Stage 1 + global findings into defect families, a
     section-level batch `rewrite_plan`, and `unresolved_provenance` items.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_issue_ledger  # noqa: E402
import rds_paper_claims  # noqa: E402
import rds_paper_reader_prompts as _prompts  # noqa: E402
import rds_profile  # noqa: E402
import rds_stanford_review  # noqa: E402
import rds_workspace  # noqa: E402
from rds_paper_reader_prompts import (  # noqa: E402, F401
    GLOBAL_FINDING_KINDS,
    READER_AGENTS_MD,
    READER_BODY_CHECKS,
    READER_FRONT_CHECKS,
    SECTION_FINDING_KINDS,
    VALID_ACTIONS,
    _READER_EXEMPT,
    _serialize_local_findings_lossless,
    build_global_editor_prompt,
    build_reader_prompt,
    build_section_reader_prompt,
)

_READER_FRONT_CUT_RE = re.compile(
    r"\\section\*?\{(?:Related|Background|Preliminar|Method|Approach|Problem|Setup)", re.I
)
_READER_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)
_INTRO_TITLE_RE = re.compile(r"^(?:front\s+matter|abstract|intro(?:duction)?)\b|引言|摘要", re.I)
_MAX_BASIS_BYTES = 256 * 1024


def slice_front_door(text: str, *, max_chars: int = 12_000) -> str:
    m = _READER_FRONT_CUT_RE.search(text or "")
    return (text[: m.start()] if (m and m.start() > 400) else (text or "")[:max_chars])[:max_chars].strip()


def slice_main_body(text: str, *, max_chars: int = 55_000) -> str:
    m = _READER_APP_CUT_RE.search(text or "")
    return (text[: m.start()] if (m and m.start() > 2000) else (text or "")[:max_chars])[:max_chars].strip()


def _slug(title: str, idx: int) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (title or "").lower()).strip("_")
    return f"s{idx:02d}_{(s or 'section')[:24]}"


def load_paper_basis(target: Path, rp_mod: Any) -> tuple[dict[str, Any] | None, str]:
    """Load optional `.rds/paper_basis.json` (2-paper Venue Caliper + Constant Provenance Ledger)."""
    resolved = target.expanduser().resolve()
    pdir = resolved if resolved.is_dir() else resolved.parent
    ws = rds_workspace.discover_workspace(pdir)
    proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else pdir
    cands = [pdir / ".rds" / "paper_basis.json", proj / ".rds" / "paper_basis.json"]
    basis_path = next((c for c in cands if c.is_file()), None)
    if basis_path is None:
        return None, ""
    try:
        if basis_path.is_symlink() or basis_path.stat().st_size > _MAX_BASIS_BYTES:
            return None, ""
        obj = json.loads(basis_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None, ""
    if not isinstance(obj, dict):
        return None, ""

    lines = ["--- PAPER BASIS (VENUE CALIPER & CONSTANT PROVENANCE) ---"]
    cal = obj.get("venue_caliper")
    if isinstance(cal, dict):
        anchors = cal.get("anchors") if isinstance(cal.get("anchors"), list) else []
        lines.append(f"Venue caliper ({cal.get('venue', '?')}; reference range only, NOT a rigid quota):")
        for a in anchors[:3]:
            if isinstance(a, dict):
                lines.append(
                    f"  - {a.get('title', '?')} ({a.get('year', '?')}): intro_share={a.get('intro_share', '?')}, "
                    f"first_contrib_page={a.get('first_contrib_page', '?')}, fig_page_share={a.get('fig_page_share', '?')}, "
                    f"setup_style={a.get('setup_style', '?')}"
                )
    prov = obj.get("provenance")
    if isinstance(prov, list) and prov:
        lines.append("Constant / baseline provenance ledger:")
        for item in prov[:30]:
            if isinstance(item, dict):
                lines.append(
                    f"  - [{item.get('status', 'unresolved')}] {item.get('name', '?')}={item.get('value', '?')} "
                    f"({item.get('rationale_kind', 'unresolved')}; source={item.get('source', 'missing')})"
                )
    lines.append("--- END PAPER BASIS ---")
    return obj, "\n".join(lines)[:4_000]


def partition_reader_sections(full_text: str, rp_mod: Any, *, max_body_buckets: int = 5) -> list[dict[str, Any]]:
    """Partition main paper (Appendix excluded) into zero-lookahead Front + ordered main sections."""
    main_text = slice_main_body(full_text, max_chars=180_000)
    raw_chunks = [c for c in rp_mod.split_tex_sections(main_text, max_chunk_chars=24_000) if not c.get("is_appendix")]
    if not raw_chunks:
        return [
            {
                "key": "front",
                "title": "Front (Abstract & Intro)",
                "stage": "front",
                "is_front": True,
                "prior_text": "",
                "current_text": slice_front_door(main_text),
                "chars": len(slice_front_door(main_text)),
            }
        ]

    front_parts: list[str] = []
    body_chunks: list[dict[str, Any]] = []
    in_front = True
    for ch in raw_chunks:
        title = str(ch.get("title") or "").strip()
        txt = str(ch.get("text") or "")
        if in_front and (not front_parts or _INTRO_TITLE_RE.search(title)):
            front_parts.append(txt)
            if re.search(r"intro(?:duction)?|引言", title, re.I):
                in_front = False
        else:
            in_front = False
            body_chunks.append({"title": title or "Body", "text": txt})

    # Merge oversized bucket lists cleanly from the tail so worker count stays bounded (<= 1 front + max_body_buckets).
    merged_body: list[dict[str, Any]] = []
    for bc in body_chunks:
        if merged_body and (
            len(merged_body) >= max_body_buckets
            or (len(bc["text"].strip()) < 700 and len(merged_body[-1]["text"]) + len(bc["text"]) < 24_000)
        ):
            merged_body[-1]["title"] = f"{merged_body[-1]['title']} + {bc['title']}"
            merged_body[-1]["text"] = merged_body[-1]["text"].rstrip() + "\n\n" + bc["text"].lstrip()
        else:
            merged_body.append(dict(bc))

    front_text = "\n\n".join(p.strip() for p in front_parts if p.strip()) or slice_front_door(main_text)
    sections: list[dict[str, Any]] = [
        {
            "key": "front",
            "title": "Front (Abstract & Intro)",
            "stage": "front",
            "is_front": True,
            "prior_text": "",
            "current_text": front_text,
            "chars": len(front_text),
        }
    ]
    accumulated = front_text
    for idx, bc in enumerate(merged_body, 1):
        prior = accumulated
        if len(prior) > 22_000:
            prior = prior[:9_000].rstrip() + "\n\n[... earlier context condensed ...]\n\n" + prior[-11_000:].lstrip()
        sec_txt = bc["text"].strip()
        sections.append(
            {
                "key": _slug(bc["title"], idx),
                "title": bc["title"],
                "stage": "body",
                "is_front": False,
                "prior_text": prior,
                "current_text": sec_txt,
                "chars": len(sec_txt),
            }
        )
        accumulated = accumulated.rstrip() + "\n\n" + sec_txt
    return sections


def validate_reader_payload(parsed: Any, *, stage: str = "front") -> tuple[bool, dict[str, Any], str]:
    st = "body" if str(stage).strip().lower() == "body" else "front"
    vkey, checks = ("body_verdict", READER_BODY_CHECKS) if st == "body" else ("front_door_verdict", READER_FRONT_CHECKS)
    if not isinstance(parsed, dict):
        return False, {}, "reader response is not a valid JSON object"
    vobj = parsed.get(vkey)
    if not isinstance(vobj, dict):
        return False, {}, f"missing or non-object `{vkey}`"
    raw_stalls = parsed.get("stalls")
    if not isinstance(raw_stalls, list):
        return False, {}, "missing or non-list `stalls`"
    stalls: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_stalls, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed stall #{idx}: expected object"
        sev = str(it.get("severity") or "").strip().lower()
        chk = str(it.get("check") or "").strip().lower()
        hq = str(it.get("human_question") or "").strip()
        if sev not in ("blocking", "confusing") or chk not in checks or not hq:
            return False, {}, f"stall #{idx} invalid severity/check/human_question"
        stalls.append(
            {
                "stage": st,
                "order": int(it.get("order") or idx),
                "location": str(it.get("location") or st).strip(),
                "check": chk,
                "severity": sev,
                "quote": str(it.get("quote") or "").strip(),
                "human_question": hq,
                "plain_fix": str(it.get("plain_fix") or "").strip(),
            }
        )
    return True, {"stage": st, "verdict": vobj, "stalls": stalls}, ""


def _norm_impact(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in ("block", "blocking", "high", "critical", "major"):
        return "block"
    if s in ("friction", "confusing", "medium", "minor"):
        return "friction"
    return ""


def _norm_action(raw: Any, default: str = "rewrite_paragraph") -> str:
    s = str(raw or "").strip().lower()
    return s if s in VALID_ACTIONS else default


def validate_section_payload(parsed: Any, *, sec_key: str, sec_title: str, stage: str) -> tuple[bool, dict[str, Any], str]:
    if not isinstance(parsed, dict):
        return False, {}, "section reader response is not a JSON object"
    vobj = parsed.get("verdict")
    if not isinstance(vobj, dict):
        return False, {}, "missing or non-object `verdict`"
    raw_f = parsed.get("findings")
    if not isinstance(raw_f, list):
        return False, {}, "missing or non-list `findings`"
    findings: list[dict[str, Any]] = []
    stalls: list[dict[str, Any]] = []
    prefix = sec_key.upper()[:4]
    for idx, it in enumerate(raw_f, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed finding #{idx}: expected object"
        kind = str(it.get("kind") or "").strip().lower()
        impact = _norm_impact(it.get("impact"))
        rq = str(it.get("reader_question") or "").strip()
        if kind not in SECTION_FINDING_KINDS or not impact or not rq:
            return False, {}, f"finding #{idx} invalid kind/impact/reader_question"
        fid = str(it.get("id") or f"{prefix}-{idx:02d}").strip()
        loc = str(it.get("location") or sec_title).strip()
        anchor = str(it.get("anchor") or "").strip()
        missing = str(it.get("missing") or "").strip()
        act = _norm_action(it.get("action"))
        findings.append(
            {
                "id": fid,
                "section": sec_title,
                "stage": stage,
                "location": loc,
                "kind": kind,
                "impact": impact,
                "anchor": anchor,
                "reader_question": rq,
                "missing": missing,
                "action": act,
            }
        )
        stalls.append(
            {
                "id": fid,
                "stage": stage,
                "section": sec_title,
                "order": idx,
                "location": loc,
                "check": kind,
                "severity": "blocking" if impact == "block" else "confusing",
                "quote": anchor,
                "human_question": rq,
                "plain_fix": missing,
                "action": act,
            }
        )
    return True, {"scope": str(parsed.get("scope") or sec_title), "verdict": vobj, "findings": findings, "stalls": stalls}, ""


def validate_global_editor_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    if not isinstance(parsed, dict):
        return False, {}, "global editor response is not a JSON object"
    gv = parsed.get("global_verdict")
    if not isinstance(gv, dict):
        return False, {}, "missing or non-object `global_verdict`"
    raw_gf = parsed.get("global_findings")
    raw_fam = parsed.get("defect_families")
    raw_plan = parsed.get("rewrite_plan")
    raw_prov = parsed.get("unresolved_provenance", [])
    if not isinstance(raw_gf, list) or not isinstance(raw_fam, list) or not isinstance(raw_plan, list) or not isinstance(raw_prov, list):
        return False, {}, "global_findings, defect_families, rewrite_plan, and unresolved_provenance must be lists"

    g_findings: list[dict[str, Any]] = []
    g_stalls: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_gf, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed global_finding #{idx}"
        kind = str(it.get("kind") or "").strip().lower()
        impact = _norm_impact(it.get("impact"))
        rq = str(it.get("reader_question") or "").strip()
        if kind not in GLOBAL_FINDING_KINDS or not impact or not rq:
            return False, {}, f"global_finding #{idx} invalid kind/impact/reader_question"
        fid = str(it.get("id") or f"G{idx:02d}").strip()
        loc = str(it.get("location") or "Global").strip()
        anchor = str(it.get("anchor") or "").strip()
        missing = str(it.get("missing") or "").strip()
        act = _norm_action(it.get("action"))
        g_findings.append(
            {
                "id": fid,
                "section": "Global",
                "stage": "global",
                "location": loc,
                "kind": kind,
                "impact": impact,
                "anchor": anchor,
                "reader_question": rq,
                "missing": missing,
                "action": act,
            }
        )
        g_stalls.append(
            {
                "id": fid,
                "stage": "global",
                "section": "Global",
                "order": idx,
                "location": loc,
                "check": kind,
                "severity": "blocking" if impact == "block" else "confusing",
                "quote": anchor,
                "human_question": rq,
                "plain_fix": missing,
                "action": act,
            }
        )

    families = [f for f in raw_fam if isinstance(f, dict) and str(f.get("family") or "").strip()]
    plan = [p for p in raw_plan if isinstance(p, dict) and str(p.get("section") or "").strip()]
    unresolved = [u for u in raw_prov if isinstance(u, dict) and str(u.get("item") or "").strip()]
    return (
        True,
        {
            "verdict": gv,
            "global_findings": g_findings,
            "global_stalls": g_stalls,
            "defect_families": families,
            "rewrite_plan": plan,
            "unresolved_provenance": unresolved,
        },
        "",
    )


def _stage_reader_sandbox(
    sdir: Path,
    base_dir: Path,
    *,
    paper_text: str,
    max_pages: int,
    all_pages: list[str],
) -> list[str]:
    shutil.copytree(base_dir, sdir)
    (sdir / "AGENTS.md").write_text(READER_AGENTS_MD, encoding="utf-8")
    for bf in list(sdir.glob("*.bib")):
        bf.unlink(missing_ok=True)
    for tex_p in list(sdir.glob("paper.*")):
        if tex_p.suffix.lower() in (".tex", ".md", ".txt"):
            tex_p.write_text(paper_text, encoding="utf-8")
    page_names = [Path(p).name for p in all_pages]
    pdir = sdir / "pages"
    if pdir.is_dir():
        for extra_name in page_names[max_pages:]:
            (pdir / extra_name).unlink(missing_ok=True)
    return [f"pages/{name}" for name in page_names[:max_pages]]


def _finalize_reader_output(
    res: dict[str, Any], out_dir: Path, *, dry_run: bool = False, raw_text: str = ""
) -> dict[str, Any]:
    if not dry_run:
        res["stanford_report"] = str(rds_stanford_review.write_stanford_report(res, out_dir, raw_text=raw_text))
    (out_dir / "reader_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def _run_coarse_reader(
    rp_mod: Any,
    target: Path,
    *,
    out_dir: Path,
    eff_model: str,
    effort: str,
    focus: str,
    pdf_path: Path | None,
    timeout: int,
    idle_timeout: Any,
    runner: Any,
    dry_run: bool,
    single_file: bool,
    max_main_pages: int,
) -> dict[str, Any]:
    with rp_mod.rds_profile.isolated_temp_dir("rds_iso_reader_") as iso_dir:
        stage_cfg: dict[str, dict[str, Any]] = {}
        man_sha, srcs = "", []
        for st in ("front", "body"):
            sdir = iso_dir / st
            mb = rp_mod.prepare_blank_bundle(
                target, out_dir=sdir, pdf_path=pdf_path, dpi=140, allow_blueprint=False, single_file=single_file
            )
            man_sha, srcs = str(mb["manuscript_sha256"]), list(mb["source_files"])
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
            stage_cfg[st] = {
                "cwd": sdir,
                "chars": len(sliced),
                "pages": len(kept),
                "prompt": build_reader_prompt(sliced, stage=st, page_images=kept, focus=focus),
            }
        base = {
            "mode": "reader",
            "granularity": "coarse",
            "isolated_cwd": True,
            "zero_lookahead_front": True,
            "resolved_target": str(target),
            "manuscript_sha": man_sha,
            "model": eff_model,
            "sources": srcs,
        }
        if dry_run:
            res = {
                **base,
                "dry_run": True,
                "ok": True,
                "complete": True,
                "stall_count": 0,
                "blocking_count": 0,
                **{
                    st: {
                        "ok": True,
                        "chars": stage_cfg[st]["chars"],
                        "pages": stage_cfg[st]["pages"],
                        "prompt_chars": len(stage_cfg[st]["prompt"]),
                    }
                    for st in ("front", "body")
                },
                "stalls": [],
            }
            (out_dir / "reader_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return res

        def _exec_stage(st: str) -> tuple[str, dict[str, Any]]:
            cfg = stage_cfg[st]
            ok, parsed, raw, actual_mdl, diag = rp_mod._call_reviewer_json(
                cfg["prompt"],
                cwd=cfg["cwd"],
                model=eff_model,
                effort=effort,
                out_file=out_dir / f"reader_{st}_raw.json",
                timeout=timeout,
                idle_timeout=idle_timeout,
                runner=runner,
            )
            sok, clean, serr = (
                validate_reader_payload(parsed, stage=st)
                if ok
                else (False, {}, diag or (raw or "reader call failed")[:240])
            )
            if ok and sok:
                return st, {
                    "ok": True,
                    "chars": cfg["chars"],
                    "pages": cfg["pages"],
                    "model_used": actual_mdl,
                    "verdict": clean["verdict"],
                    "stalls": clean["stalls"],
                    **({"diagnostic": diag} if diag else {}),
                }
            return st, {
                "ok": False,
                "chars": cfg["chars"],
                "pages": cfg["pages"],
                "model_used": actual_mdl,
                "error": serr,
                "verdict": {},
                "stalls": [],
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            results = dict(ex.map(_exec_stage, ("front", "body")))

    all_stalls = list(results["front"]["stalls"]) + list(results["body"]["stalls"])
    complete = bool(results["front"]["ok"] and results["body"]["ok"])
    res = {
        **base, "ok": complete, "complete": complete, "stall_count": len(all_stalls),
        "blocking_count": sum(1 for s in all_stalls if s.get("severity") == "blocking"),
        "front": results["front"], "body": results["body"], "stalls": all_stalls,
    }
    return _finalize_reader_output(res, out_dir, dry_run=False, raw_text=full_text)


def run_reader_impl(
    rp_mod: Any, target: Path, *, out_dir: Path, model: str = "", effort: str = "high", focus: str = "",
    pdf_path: Path | None = None, timeout: int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT, runner=None, dry_run: bool = False,
    single_file: bool = False, max_main_pages: int = 9, granularity: str = "section", sync_ledger: bool = True,
) -> dict[str, Any]:
    """Run isolated outsider reader (`section` = section-parallel + global editor; `coarse` = legacy 2-stage)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = rp_mod.resolve_paper_root_target(target, single_file=single_file)
    eff_model = (
        rp_mod.rds_profile.role_model(model, skill="paper-write") if model else (
            rp_mod.rds_profile.role_model("cross-family-reviewer", skill="paper-write")
            or rp_mod.rds_profile.role_model("independent-reviewer", skill="paper-write")
        )
    )
    eff_gran = "coarse" if str(granularity or "section").strip().lower() == "coarse" else "section"
    if eff_gran == "coarse":
        return _run_coarse_reader(
            rp_mod, target, out_dir=out_dir, eff_model=eff_model, effort=effort, focus=focus, pdf_path=pdf_path,
            timeout=timeout, idle_timeout=idle_timeout, runner=runner, dry_run=dry_run, single_file=single_file,
            max_main_pages=max_main_pages,
        )

    basis_obj, basis_text = load_paper_basis(target, rp_mod)
    ledger_obj, ledger_text = rds_issue_ledger.load_ledger_prompt_context(target)
    with rp_mod.rds_profile.isolated_temp_dir("rds_iso_reader_sec_") as iso_dir, rp_mod.rds_profile.isolated_temp_dir("rds_iso_reader_blind_") as sec_root:
        base_dir = iso_dir / "_base"
        mb = rp_mod.prepare_blank_bundle(
            target, out_dir=base_dir, pdf_path=pdf_path, dpi=140, allow_blueprint=False, single_file=single_file
        )
        man_sha, srcs = str(mb["manuscript_sha256"]), list(mb["source_files"])
        full_text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        all_pages = sorted(mb.get("page_images", []))
        main_text = slice_main_body(full_text, max_chars=180_000)
        sections = partition_reader_sections(full_text, rp_mod)

        sec_cfgs: list[dict[str, Any]] = []
        total_main_chars = max(1, len(main_text))
        for sec in sections:
            sdir = sec_root / sec["key"]
            visible_tex = (
                sec["current_text"]
                if sec["is_front"]
                else ((sec["prior_text"] + "\n\n" + sec["current_text"]).strip())
            )
            prop_cap = max(2, int(round(max_main_pages * (len(visible_tex) / total_main_chars) + 0.49)))
            cap = 2 if sec["is_front"] else min(max(1, max_main_pages), prop_cap)
            kept = _stage_reader_sandbox(sdir, base_dir, paper_text=visible_tex, max_pages=cap, all_pages=all_pages)
            sec_cfgs.append(
                {
                    **sec,
                    "cwd": sdir,
                    "pages": len(kept),
                    "kept_pages": kept,
                    "prompt": build_section_reader_prompt(sec, page_images=kept, focus=focus),
                }
            )

        base = {
            "mode": "reader",
            "granularity": "section",
            "isolated_cwd": True,
            "zero_lookahead_front": True,
            "zero_lookahead_sections": True,
            "paper_basis_loaded": basis_obj is not None,
            "issue_ledger_loaded": ledger_obj is not None,
            "resolved_target": str(target),
            "manuscript_sha": man_sha,
            "model": eff_model,
            "sources": srcs,
        }
        if dry_run:
            front_c = sec_cfgs[0]
            body_chars = sum(c["chars"] for c in sec_cfgs[1:]) or len(main_text)
            res = {
                **base,
                "dry_run": True,
                "ok": True,
                "complete": True,
                "stall_count": 0,
                "blocking_count": 0,
                "front": {"ok": True, "chars": front_c["chars"], "pages": front_c["pages"], "prompt_chars": len(front_c["prompt"])},
                "body": {"ok": True, "chars": body_chars, "pages": min(len(all_pages), max_main_pages), "sections": max(0, len(sec_cfgs) - 1)},
                "sections": [
                    {"key": c["key"], "title": c["title"], "stage": c["stage"], "ok": True, "chars": c["chars"], "pages": c["pages"], "prompt_chars": len(c["prompt"])}
                    for c in sec_cfgs
                ],
                "global_editor": {"ok": True, "dry_run": True},
                "defect_families": [],
                "rewrite_plan": [],
                "unresolved_provenance": [],
                "stalls": [],
            }
            (out_dir / "reader_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return res

        def _exec_sec(cfg: dict[str, Any]) -> dict[str, Any]:
            with rp_mod.rds_profile.isolated_temp_dir(f"rds_iso_sec_{cfg['key']}_") as per_sec_cwd:
                for item_p in Path(cfg["cwd"]).iterdir():
                    dst_p = per_sec_cwd / item_p.name
                    if item_p.is_dir():
                        shutil.copytree(item_p, dst_p, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item_p, dst_p)
                ok, parsed, raw, actual_mdl, diag = rp_mod._call_reviewer_json(
                    cfg["prompt"],
                    cwd=per_sec_cwd,
                    model=eff_model,
                    effort=effort,
                    out_file=out_dir / f"reader_{cfg['key']}_raw.json",
                    timeout=timeout,
                    idle_timeout=idle_timeout,
                    runner=runner,
                )
            sok, clean, serr = (
                validate_section_payload(parsed, sec_key=cfg["key"], sec_title=cfg["title"], stage=cfg["stage"])
                if ok
                else (False, {}, diag or (raw or "section reader failed")[:240])
            )
            if ok and sok:
                return {
                    "key": cfg["key"],
                    "title": cfg["title"],
                    "stage": cfg["stage"],
                    "ok": True,
                    "chars": cfg["chars"],
                    "pages": cfg["pages"],
                    "model_used": actual_mdl,
                    "verdict": clean["verdict"],
                    "findings": clean["findings"],
                    "stalls": clean["stalls"],
                    **({"diagnostic": diag} if diag else {}),
                }
            return {
                "key": cfg["key"],
                "title": cfg["title"],
                "stage": cfg["stage"],
                "ok": False,
                "chars": cfg["chars"],
                "pages": cfg["pages"],
                "model_used": actual_mdl,
                "error": serr,
                "verdict": {},
                "findings": [],
                "stalls": [],
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(sec_cfgs)))) as ex:
            sec_results = list(ex.map(_exec_sec, sec_cfgs))

        # Stage 2: Whole-Paper Global Editor (runs strictly after Stage 1)
        gdir = iso_dir / "_global_editor"
        g_pages = _stage_reader_sandbox(gdir, base_dir, paper_text=main_text, max_pages=max(1, max_main_pages), all_pages=all_pages)
        pa_items, pa_text = rds_paper_claims.build_prior_art_dossier(target, main_text)
        if pa_text:
            (gdir / "prior_art_dossier.md").write_text(pa_text + "\n", encoding="utf-8")
        g_prompt = build_global_editor_prompt(
            main_text, sec_results, page_images=g_pages, basis_text=basis_text,
            ledger_text=ledger_text, prior_art_text=pa_text, focus=focus,
        )
        g_ok, g_parsed, g_raw, g_mdl, g_diag = rp_mod._call_reviewer_json(
            g_prompt,
            cwd=gdir,
            model=eff_model,
            effort=effort,
            out_file=out_dir / "reader_global_raw.json",
            timeout=timeout,
            idle_timeout=idle_timeout,
            runner=runner,
        )
        gsok, g_clean, g_err = (
            validate_global_editor_payload(g_parsed)
            if g_ok
            else (False, {}, g_diag or (g_raw or "global editor failed")[:240])
        )
        global_res: dict[str, Any] = (
            {
                "ok": True,
                "model_used": g_mdl,
                "pages": len(g_pages),
                "verdict": g_clean["verdict"],
                "findings": g_clean["global_findings"],
                **({"diagnostic": g_diag} if g_diag else {}),
            }
            if (g_ok and gsok)
            else {"ok": False, "model_used": g_mdl, "pages": len(g_pages), "error": g_err, "verdict": {}, "findings": []}
        )

    ledger_audit = (
        rds_issue_ledger.reconcile_reader_with_ledger(
            target, manuscript_sha=man_sha, main_text=main_text, global_raw=g_parsed,
            defect_families=g_clean.get("defect_families", []), unresolved_provenance=g_clean.get("unresolved_provenance", []),
            sync_ledger=sync_ledger,
        )
        if (g_ok and gsok) else None
    )
    claim_audit = (
        rds_paper_claims.reconcile_claims_with_ledger(
            target, claim_rows=list(g_parsed.get("claim_evidence_matrix") or []) if isinstance(g_parsed, dict) else [],
            main_text=main_text,
        )
        if (g_ok and gsok and ((ledger_obj and ledger_obj.get("claims")) or (isinstance(g_parsed, dict) and g_parsed.get("claim_evidence_matrix")))) else None
    )
    front_r, body_rs = sec_results[0], sec_results[1:]
    all_stalls = [st for sr in sec_results for st in sr["stalls"]] + list(g_clean.get("global_stalls", []) if (g_ok and gsok) else [])
    complete = bool(
        all(sr["ok"] for sr in sec_results) and global_res["ok"]
        and (True if ledger_audit is None else ledger_audit["complete"])
        and (True if claim_audit is None else claim_audit["complete"])
    )
    overall_ok = bool(
        complete and (True if ledger_audit is None else ledger_audit["ok"])
        and (True if claim_audit is None else claim_audit["ok"])
    )
    body_summary = {
        "ok": bool(all(sr["ok"] for sr in body_rs) and global_res["ok"]) if body_rs else bool(global_res["ok"]),
        "chars": sum(sr["chars"] for sr in body_rs), "sections": len(body_rs),
        "verdict": global_res.get("verdict") or {}, "stalls": [st for sr in body_rs for st in sr["stalls"]],
    }
    res = {
        **base, "ok": overall_ok, "complete": complete, "prior_art_count": len(pa_items), "prior_art": pa_items[:6],
        "stall_count": len(all_stalls), "blocking_count": sum(1 for s in all_stalls if s.get("severity") == "blocking"),
        "regressed_count": len(ledger_audit["regressed_ids"]) if ledger_audit else 0,
        "lock_breach_count": len(ledger_audit["violated_lock_ids"]) if ledger_audit else 0,
        "drifted_claim_count": len(claim_audit["drifted_claim_ids"]) if claim_audit else 0,
        "ledger_audit": ledger_audit, "claim_audit": claim_audit, "front": front_r,
        "body": body_summary,
        "sections": sec_results,
        "global_editor": global_res,
        "defect_families": g_clean.get("defect_families", []) if (g_ok and gsok) else [],
        "rewrite_plan": g_clean.get("rewrite_plan", []) if (g_ok and gsok) else [],
        "unresolved_provenance": g_clean.get("unresolved_provenance", []) if (g_ok and gsok) else [],
        "stalls": all_stalls,
    }
    return _finalize_reader_output(res, out_dir, dry_run=False, raw_text=full_text)
