"""Non-blocking paragraph-level stylistic cadence advisor backed by optional `paper-ai-detector` (HoloCadence-1D).

Always advisory (exit 0 on diagnostic findings) to prevent Goodhart degradation of scientific prose:
pinpoints uniform-rhythm paragraphs and Human<->LLM splice boundaries so the Lead can refine pacing
locally behind `rds polish-check` fact locks without sacrificing technical precision.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

INSTALL_HINT = "python scripts/bootstrap.py setup --yes --install-companions cadence"
ADVISORY_BOUNDARY = (
    "Advisory diagnostic only (never an Exit-1 gate): use top paragraphs and switch points solely to "
    "tighten repetitive cadence or splice seams while preserving exact claims/math/citations behind `rds polish-check`."
)


def is_cadence_installed() -> bool:
    return bool(shutil.which("paper-ai-detector") or importlib.util.find_spec("paper_ai_detector"))


def summarize_cadence_payload(raw: dict[str, Any], *, top_k: int = 3) -> dict[str, Any]:
    """Extract compact document score, Top-K high-cadence paragraphs, and multi-peak switch points."""
    doc_prob = raw.get("routed_ai_prob")
    if doc_prob is None:
        doc_prob = raw.get("ai_prob") or raw.get("document_ai_prob")
    try:
        doc_prob_f = round(float(doc_prob), 4) if doc_prob is not None else None
    except (TypeError, ValueError):
        doc_prob_f = None

    paras_raw = raw.get("paragraphs") or raw.get("paragraph_scores") or []
    ranked: list[dict[str, Any]] = []
    if isinstance(paras_raw, list):
        for idx, item in enumerate(paras_raw, 1):
            if isinstance(item, dict):
                score = item.get("para_fused_nonhuman_prob", item.get("nonhuman_prob", item.get("score", item.get("ai_prob"))))
                try:
                    sf = round(float(score), 4) if score is not None else None
                except (TypeError, ValueError):
                    sf = None
                if sf is not None:
                    ranked.append({
                        "paragraph": int(item.get("index", item.get("paragraph_index", idx))),
                        "score": sf,
                        "preview": str(item.get("preview") or item.get("text") or "").strip().replace("\n", " ")[:120],
                    })
            elif isinstance(item, (int, float)):
                ranked.append({"paragraph": idx, "score": round(float(item), 4), "preview": ""})
    ranked.sort(key=lambda r: r["score"], reverse=True)

    sp_raw = raw.get("switch_points")
    switches: list[Any] = []
    if isinstance(sp_raw, dict):
        mp = sp_raw.get("multi_peak_nms") or sp_raw.get("peaks") or []
        if isinstance(mp, list):
            switches = mp[:6]
    elif isinstance(sp_raw, list):
        switches = sp_raw[:6]

    return {
        "ok": True,
        "advisory_only": True,
        "installed": True,
        "document_ai_prob": doc_prob_f,
        "top_paragraphs": ranked[: max(1, int(top_k))],
        "switch_points": switches,
        "advisory_note": ADVISORY_BOUNDARY,
    }


def run_cadence_audit(
    target: Path,
    *,
    window_mode: str = "paragraph_adaptive",
    lexical_addon: bool = False,
    top_k: int = 3,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Run optional HoloCadence-1D CPU scan on an English .pdf/.tex/.md manuscript and return advisory summary."""
    t = Path(target).expanduser().resolve()
    if not t.is_file():
        return {"ok": False, "advisory_only": True, "error": f"manuscript file not found: {t}"}
    if not is_cadence_installed() and runner is subprocess.run:
        return {
            "ok": True,
            "advisory_only": True,
            "installed": False,
            "target": str(t),
            "install_hint": INSTALL_HINT,
            "advisory_note": "Optional companion `paper-ai-detector` is not installed; skipping cadence scan.",
        }

    with tempfile.TemporaryDirectory(prefix="rds_cadence_") as tmp:
        out_json = Path(tmp) / "cadence.json"
        cmd = [
            sys.executable, "-B", "-m", "paper_ai_detector", "scan", str(t),
            "--window-mode", window_mode, "--json-out", str(out_json),
        ]
        if lexical_addon:
            cmd.append("--lexical-addon")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", CUDA_VISIBLE_DEVICES="")
        win_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}
        proc = runner(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False, env=env, **win_kw)
        if proc.returncode != 0 or not out_json.is_file():
            return {
                "ok": True,
                "advisory_only": True,
                "installed": True,
                "target": str(t),
                "warning": f"cadence scan exited {proc.returncode}: {(proc.stderr or proc.stdout or '').strip()[:300]}",
                "advisory_note": ADVISORY_BOUNDARY,
            }
        try:
            raw = json.loads(out_json.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            return {"ok": True, "advisory_only": True, "installed": True, "target": str(t), "warning": f"invalid JSON: {exc}"}
        summary = summarize_cadence_payload(raw if isinstance(raw, dict) else {}, top_k=top_k)
        summary["target"] = str(t)
        summary["window_mode"] = window_mode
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
        print(f"  Note: {rep['advisory_note']}")
    return 0 if rep.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
