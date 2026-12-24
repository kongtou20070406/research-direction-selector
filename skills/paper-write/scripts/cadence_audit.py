"""Non-blocking stylistic cadence advisor backed by optional `paper-ai-detector` (HoloCadence-1D).
Always advisory (exit 0 on findings) so pacing/splice fixes stay claim-locked behind `rds polish-check`."""

from __future__ import annotations

import argparse, importlib.util, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
INSTALL_HINT = "python scripts/bootstrap.py setup --yes --install-companions cadence"
ADVISORY_BOUNDARY = (
    "Advisory diagnostic only (never an Exit-1 gate): use top paragraphs and switch points solely to "
    "tighten repetitive cadence or splice seams while preserving exact claims/math/citations behind `rds polish-check`."
)
_L1_CHANNELS = frozenset({"nominalization_suffix_rate", "passive_aux_participle_rate", "quant_citation_density"})
_L3_CHANNELS = frozenset({"bare_demonstrative_opener", "discourse_connective_opener", "sentence_tail_closure_phase"})
_LVL_FALLBACK_FIX = {
    "L1": "Replace abstract nominal/passive chains with concrete domain subjects and active verbs.",
    "L2": "Break uniform 20-32w runs with a crisp <=16w anchor paired with an evidence sentence.",
    "L3": "Replace generic openers or closers with domain-entity bridges and concrete endings.",
}

def is_cadence_installed() -> bool:
    return bool(shutil.which("paper-ai-detector") or importlib.util.find_spec("paper_ai_detector"))

def _first_num(cast: Any, default: Any, *vals: Any) -> Any:
    for v in vals:
        if v is not None and not isinstance(v, bool):
            try:
                return cast(v)
            except (TypeError, ValueError):
                pass
    return default

def _first_float(*vals: Any) -> float | None:
    return _first_num(lambda x: round(float(x), 4), None, *vals)

def _first_int(default: int, *vals: Any) -> int:
    return _first_num(int, default, *vals)

def _clean_preview(val: Any, limit: int = 120) -> str:
    return str(val or "").strip().replace("\n", " ")[:limit]

def _build_prescriptions(drivers: list[dict[str, Any]], rhythm: dict[str, Any], switches: list[Any], splice: bool) -> list[str]:
    out: list[str] = []
    for d in drivers[:4]:
        ch = d["channel"]
        lvl = "L1" if ch in _L1_CHANNELS else ("L3" if ch in _L3_CHANNELS else "L2")
        coord = f"P{d['paragraph']}/S{d['sentence']}" if d["paragraph"] > 0 else f"S{d['sentence']}"
        out.append(f"[{lvl} {coord} · {ch}] {d['advice'] or _LVL_FALLBACK_FIX[lvl]}")
    if (mr := rhythm.get("monotone_run3_rate")) is not None and mr >= 0.35:
        out.append(f"[L2 · monotone_run3={mr}] Break 3+ medium-sentence runs with a crisp <=16w claim anchor.")
    if (he := rhythm.get("hollow_ending_rate")) is not None and he > 0:
        out.append(f"[L3 · hollow_ending={he}] Close paragraphs on a concrete measured entity, mechanism, or boundary.")
    if (sg := rhythm.get("paragraph_dag_sink_grounding")) is not None and sg < 0.50:
        out.append(f"[L3 · sink_grounding={sg}] Ground paragraph endings in entities or metrics introduced earlier.")
    if switches or splice:
        sw_s = ", ".join(str(x.get("sentence_idx", x) if isinstance(x, dict) else x) for x in switches[:4]) or "detected"
        out.append(f"[L3 · splice_seam] Smooth abrupt cadence transition near {sw_s} while preserving exact claims.")
    return list(dict.fromkeys(out))[:6]

def summarize_cadence_payload(raw: dict[str, Any], *, top_k: int = 3) -> dict[str, Any]:
    """Extract document score, Top-K paragraphs, sections, switches, rhythm, IG drivers, and L3-L1 prescriptions."""
    doc = raw.get("document_level") if isinstance(raw.get("document_level"), dict) else {}
    loc = raw.get("segment_localization") if isinstance(raw.get("segment_localization"), dict) else {}
    doc_prob_f = _first_float(doc.get("routed_ai_prob"), raw.get("routed_ai_prob"), raw.get("ai_prob"), raw.get("document_ai_prob"))
    splice_alert = bool(doc.get("hybrid_splice_alert", raw.get("hybrid_splice_alert", False)))
    sents_raw = loc.get("sentences") if isinstance(loc.get("sentences"), list) else []
    sent_prev: dict[tuple[str, int], str] = {}
    for s in sents_raw:
        if isinstance(s, dict) and (p_id := _first_int(-1, s.get("paragraph_idx"), s.get("paragraph_index"))) >= 0:
            if txt := _clean_preview(s.get("text") or s.get("preview")):
                sent_prev.setdefault((str(s.get("section") or ""), p_id), txt)
    paras_raw = raw.get("paragraphs") or raw.get("paragraph_scores") or loc.get("paragraphs") or []
    ranked: list[dict[str, Any]] = []
    if isinstance(paras_raw, list):
        for idx, item in enumerate(paras_raw, 1):
            if isinstance(item, dict):
                sf = _first_float(*(item.get(k) for k in ("para_fused_nonhuman_prob", "fused_nonhuman_prob", "nonhuman_prob", "score", "ai_prob", "routed_ai_prob")))
                if sf is not None:
                    p_num = _first_int(idx, *(item.get(k) for k in ("index", "paragraph_index", "paragraph_order", "paragraph_idx")))
                    p_key = (str(item.get("section") or ""), _first_int(p_num, item.get("paragraph_idx")))
                    ranked.append({"paragraph": p_num, "score": sf, "preview": _clean_preview(item.get("preview") or item.get("text") or sent_prev.get(p_key, ""))})
            elif isinstance(item, (int, float)) and not isinstance(item, bool):
                ranked.append({"paragraph": idx, "score": round(float(item), 4), "preview": ""})
    if not ranked and sents_raw:
        s_keys = ("para_fused_nonhuman_prob", "v30_peak_prob", "peak_ai_prob", "mean_ai_prob", "nonhuman_prob", "score", "ai_prob")
        buckets: dict[tuple[str, int], tuple[list[float], str]] = {}
        for idx, s in enumerate(sents_raw, 1):
            if isinstance(s, dict) and (sf := _first_float(*(s.get(k) for k in s_keys))) is not None:
                pid = _first_int(idx, s.get("paragraph_idx"), s.get("paragraph_index"))
                bkey = (str(s.get("section") or ""), pid)
                sc, pr = buckets.setdefault(bkey, ([], ""))
                sc.append(sf)
                if not pr:
                    buckets[bkey] = (sc, _clean_preview(s.get("text") or s.get("preview")))
        ranked = [{"paragraph": pid, "score": round(sum(sc) / len(sc), 4), "preview": pr} for (_, pid), (sc, pr) in buckets.items()]
    ranked.sort(key=lambda r: r["score"], reverse=True)
    sec_scores = [
        {"section": str(it.get("section") or ""), "score": sf, "risk_tier": it.get("risk_tier")}
        for it in (loc.get("section_scores") or raw.get("section_scores") or [])
        if isinstance(it, dict) and (sf := _first_float(it.get("routed_ai_prob"), it.get("v30_section_prob"), it.get("score"))) is not None
    ]
    sp_raw = raw.get("switch_points") if raw.get("switch_points") is not None else loc.get("switch_points")
    mp = (sp_raw.get("multi_peak_nms") or sp_raw.get("peaks") or []) if isinstance(sp_raw, dict) else sp_raw
    switches = list(mp[:6]) if isinstance(mp, list) else []
    rhy_raw = next((d for d in (doc.get("rhythm_profile"), raw.get("rhythm_profile"), loc.get("paragraph_metrics"), raw.get("paragraph_metrics")) if isinstance(d, dict)), {})
    rhythm = {
        "monotone_run3_rate": _first_float(rhy_raw.get("monotone_run3_rate")),
        "hollow_ending_rate": _first_float(rhy_raw.get("hollow_ending_rate")),
        "paragraph_dag_sink_grounding": _first_float(rhy_raw.get("paragraph_dag_sink_grounding"), rhy_raw.get("dag_sink_grounding")),
    }
    ig_raw = loc.get("integrated_gradients_top5") or raw.get("integrated_gradients_top5") or []
    drivers = [
        {"sentence": _first_int(i, r.get("sentence_idx"), r.get("sentence")), "paragraph": _first_int(0, r.get("paragraph_idx"), r.get("paragraph")),
         "channel": str(r.get("dominant_channel") or r.get("channel") or ""),
         "magnitude": (mag := _first_float(r.get("magnitude"), r.get("attribution"), r.get("score"))), "attribution": mag,
         "advice": _clean_preview(r.get("explanation") or r.get("advice"), 160)}
        for i, r in enumerate(ig_raw[:5] if isinstance(ig_raw, list) else (), 1)
        if isinstance(r, dict) and (r.get("dominant_channel") or r.get("channel"))
    ]
    return {
        "ok": True, "advisory_only": True, "installed": True, "document_ai_prob": doc_prob_f, "hybrid_splice_alert": splice_alert,
        "top_paragraphs": ranked[: max(1, int(top_k))], "section_scores": sec_scores, "switch_points": switches,
        "rhythm_profile": rhythm, "top_channel_drivers": drivers,
        "rewrite_prescriptions": _build_prescriptions(drivers, rhythm, switches, splice_alert), "advisory_note": ADVISORY_BOUNDARY,
    }

def run_cadence_audit(target: Path, *, window_mode: str = "paragraph_adaptive", lexical_addon: bool = False, top_k: int = 3, runner=subprocess.run) -> dict[str, Any]:
    """Run optional HoloCadence-1D CPU scan on an English .pdf/.tex/.md manuscript and return advisory summary."""
    t = Path(target).expanduser().resolve()
    if not t.is_file():
        return {"ok": False, "advisory_only": True, "error": f"manuscript file not found: {t}"}
    if not is_cadence_installed() and runner is subprocess.run:
        return {"ok": True, "advisory_only": True, "installed": False, "target": str(t), "install_hint": INSTALL_HINT,
                "advisory_note": "Optional companion `paper-ai-detector` is not installed; skipping cadence scan."}
    with tempfile.TemporaryDirectory(prefix="rds_cadence_") as tmp:
        out_json = Path(tmp) / "cadence.json"
        cmd = [sys.executable, "-B", "-m", "paper_ai_detector", "scan", str(t), "--window-mode", window_mode, "--json-out", str(out_json)]
        if lexical_addon:
            cmd.append("--lexical-addon")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", CUDA_VISIBLE_DEVICES="")
        win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
        proc = runner(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False, env=env, **win_kw)
        if proc.returncode != 0 or not out_json.is_file():
            err_txt = (proc.stderr or proc.stdout or "").strip()
            warn = f"cadence scan exited {proc.returncode}: {err_txt[:300]}"
            if "artifact checksum mismatch" in err_txt.lower():
                warn += (" [remediation: Windows CRLF line endings in site-packages `paper_ai_detector/artifacts/` "
                         "break SHA-256 checks; normalize to LF or reinstall cleanly without bypassing verification]")
            return {"ok": True, "advisory_only": True, "installed": True, "target": str(t), "warning": warn, "advisory_note": ADVISORY_BOUNDARY}
        try:
            raw = json.loads(out_json.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            return {"ok": True, "advisory_only": True, "installed": True, "target": str(t), "warning": f"invalid JSON: {exc}"}
        summary = summarize_cadence_payload(raw if isinstance(raw, dict) else {}, top_k=top_k)
        summary["target"], summary["window_mode"] = str(t), window_mode
        return summary

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Non-blocking paragraph cadence advisory via optional paper-ai-detector (HoloCadence-1D).")
    ap.add_argument("target", type=Path, help="English manuscript .pdf, .tex, or .md file")
    ap.add_argument("--window-mode", choices=("paragraph_adaptive", "min_reliable", "section"), default="paragraph_adaptive")
    ap.add_argument("--lexical-addon", action="store_true", help="Mount optional 3-tier lexical watchlist alongside lexicon-blind core")
    ap.add_argument("--top-k", type=int, default=3, help="Number of highest-cadence paragraphs to surface")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    rep = run_cadence_audit(args.target, window_mode=args.window_mode, lexical_addon=args.lexical_addon, top_k=args.top_k)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    elif not rep.get("ok"):
        print(f"CADENCE ERROR: {rep.get('error')}", file=sys.stderr)
        return 2
    elif not rep.get("installed"):
        print(f"CADENCE [SKIPPED] companion not installed. Install with: {rep['install_hint']}")
    elif rep.get("warning"):
        print(f"CADENCE [WARN] {rep['warning']}")
    else:
        print(f"CADENCE [ADVISORY] doc_ai_prob={rep.get('document_ai_prob')} switches={len(rep.get('switch_points') or [])}")
        for p in rep.get("top_paragraphs") or []:
            print(f"  - P{p['paragraph']} score={p['score']}: {p['preview']}")
        for rx in (rep.get("rewrite_prescriptions") or [])[:3]:
            print(f"  RX: {rx}")
        print(f"  Note: {rep['advisory_note']}")
    return 0 if rep.get("ok") else 2

if __name__ == "__main__":
    raise SystemExit(main())
