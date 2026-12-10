"""Context-Coupled Figure-Narrative Bridge & Joint Visual Audit (`rds fig joint` / `rds verify`).

Closes the disconnect between `paper-figure-craft` and `paper-write`:
1. 0-token deterministic manifest-prose sync (`check_manifest_prose_sync` / `check_paper_manifests`):
   verifies headline numbers, symbols, explicit metric names, Figure-1 hook presence, and panel
   area-vs-Intro weight balance between `figure_manifest.json` and Abstract/Intro `.tex`/`.md`.
2. Optional vision-backed Context-Coupled Joint Audit (`run_joint_vision_audit`): inspects BOTH
   Abstract/Intro prose AND the rendered figure PNG together to catch `HOOK_WASTE`, `WEIGHT_MISMATCH`,
   `NAMELESS_METRIC`, and `MISSING_CAUSAL_HINT` without context-blind false alarms.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_GATEWAY_URL = "http://127.0.0.1:3425/v1/chat/completions"

JOINT_SYSTEM = """You are a senior conference Area Chair performing a CONTEXT-COUPLED Joint Figure-Narrative Audit.
You are given BOTH the paper's Abstract/Introduction prose AND the figure image.
Audit how faithfully and effectively the figure serves the paper's narrative spine on 4 objective defect flags:
1. HOOK_WASTE: true ONLY if the paper's sharpest counter-intuitive discovery/contrast from Abstract/Intro is absent from Figure 1 (e.g., degenerates into a passive module checklist).
2. WEIGHT_MISMATCH: true ONLY if a secondary detail given <=1-2 sentences in Abstract/Intro hogs a large share (>=30%) of Figure 1's visual area, starving core claims.
3. NAMELESS_METRIC: true ONLY if headline numerical values inside the figure lack an explicit metric name or unit on their panel/axis.
4. MISSING_CAUSAL_HINT: true ONLY if Abstract/Intro attributes the main effect to a concrete visualizable cause/mechanism yet the figure omits any visual pointer, arrow, or structural contrast to that cause.

Be strictly calibrated: do NOT raise false alarms when a panel is a legitimate graphical abstract matching Intro emphasis.
Return STRICT JSON ONLY:
{
  "score_0_100": 0-100,
  "verdict": "PASS" | "REVISE",
  "flags": {
    "HOOK_WASTE": true/false,
    "WEIGHT_MISMATCH": true/false,
    "NAMELESS_METRIC": true/false,
    "MISSING_CAUSAL_HINT": true/false
  },
  "findings": ["2-4 concise findings citing BOTH image elements and Abstract/Intro text"],
  "minimal_fix": "If REVISE, 1-2 concrete sentences on what to redraw; if PASS, 'None needed.'"
}"""


def _read_prose_bundle(paper_path: Path) -> str:
    """Read Abstract/Intro prose from a single file or discover key `.tex`/`.md` files in a paper dir."""
    if paper_path.is_file():
        return paper_path.read_text(encoding="utf-8-sig", errors="replace")
    if not paper_path.is_dir():
        return ""
    picks: list[Path] = []
    for pat in ("*abstract*.tex", "*intro*.tex", "main.tex", "paper.tex", "*.tex", "*.md"):
        for cand in sorted(paper_path.rglob(pat)):
            if any(part.startswith(".") or part in ("build", "scratch") for part in cand.parts):
                continue
            if cand not in picks:
                picks.append(cand)
        if len(picks) >= 4:
            break
    chunks = []
    for p in picks[:6]:
        txt = p.read_text(encoding="utf-8-sig", errors="replace").strip()
        if txt:
            chunks.append(f"% --- {p.name} ---\n{txt[:12000]}")
    return "\n\n".join(chunks)


def check_manifest_prose_sync(manifest: dict[str, Any], prose: str) -> dict[str, Any]:
    """0-token deterministic check: verify figure_manifest.json against Abstract/Intro prose."""
    errors: list[str] = []
    warnings: list[str] = []
    norm_prose = prose.replace(r"\%", "%")

    # 1. Headline numbers & explicit metric names
    missing_nums: list[str] = []
    nameless_metrics: list[str] = []
    for item in manifest.get("headline_numbers") or []:
        if not isinstance(item, dict):
            continue
        val = str(item.get("value") or "").strip()
        label = str(item.get("label") or val or "?").strip()
        metric = str(item.get("metric") or "").strip()
        if not metric:
            nameless_metrics.append(label)
        if val and norm_prose and val not in norm_prose:
            missing_nums.append(f"{label}={val}")
    if nameless_metrics:
        errors.append(f"MANIFEST_NAMELESS_METRIC: headline_numbers missing explicit metric name -> {nameless_metrics}")
    if missing_nums:
        errors.append(f"MANIFEST_NUMBER_DRIFT: figure numbers absent from prose -> {missing_nums}")

    # 2. Required figure symbols defined in prose
    missing_syms: list[str] = []
    if prose:
        for sym in manifest.get("symbols") or []:
            s = str(sym).strip()
            if s and s not in prose and s.replace("\\", "") not in prose:
                missing_syms.append(s)
    if missing_syms:
        warnings.append(f"MANIFEST_SYMBOL_DRIFT: figure symbols absent from prose -> {missing_syms}")

    # 3. Figure-1 hook contract
    fig_id = str(manifest.get("figure_id") or "").lower()
    if fig_id in ("fig1", "figure1", "fig_1"):
        hook = manifest.get("hook")
        if not isinstance(hook, dict) or not str(hook.get("statement") or "").strip():
            warnings.append("MANIFEST_MISSING_HOOK: fig1 manifest has no hook.statement tying figure to paper's core contrast")

    # 4. Panel visual area vs Intro emphasis weight mismatch
    panels = [p for p in (manifest.get("panels") or []) if isinstance(p, dict)]
    if panels:
        tot_lines = sum(max(1, int(p.get("intro_lines", 1))) for p in panels) or 1
        for p in panels:
            area = float(p.get("area_share") or 0.0)
            prose_share = max(1, int(p.get("intro_lines", 1))) / tot_lines
            if area >= 0.30 and prose_share <= 0.12:
                errors.append(
                    f"MANIFEST_WEIGHT_MISMATCH: panel ({p.get('id', '?')}) takes {area:.0%} area vs {prose_share:.0%} Intro emphasis"
                )

    return {"ok": not errors, "errors": errors, "warnings": warnings}


def discover_manifests(paper_dir: Path) -> list[Path]:
    """Find figure_manifest*.json files under a paper directory or its figures/ subdir."""
    if not paper_dir.is_dir():
        return []
    found: list[Path] = []
    for base in (paper_dir, paper_dir / "figures", paper_dir / "figs"):
        if not base.is_dir():
            continue
        for cand in sorted(base.glob("*figure_manifest*.json")):
            if cand.is_file() and cand not in found:
                found.append(cand)
    return found


def check_paper_manifests(paper_dir: Path) -> dict[str, Any]:
    """0-token entry called by `rds verify` whenever a paper directory includes figure_manifest*.json."""
    manifests = discover_manifests(paper_dir)
    if not manifests:
        return {"found": 0, "ok": True, "errors": [], "warnings": []}
    prose = _read_prose_bundle(paper_dir)
    all_err: list[str] = []
    all_warn: list[str] = []
    for mp in manifests:
        try:
            obj = json.loads(mp.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            all_err.append(f"{mp.name}: invalid JSON ({exc})")
            continue
        entries = obj if isinstance(obj, list) else [obj]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            res = check_manifest_prose_sync(entry, prose)
            tag = str(entry.get("figure_id") or mp.stem)
            all_err.extend(f"{tag}: {e}" for e in res["errors"])
            all_warn.extend(f"{tag}: {w}" for w in res["warnings"])
    return {"found": len(manifests), "ok": not all_err, "errors": all_err, "warnings": all_warn}


def _parse_json_obj(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e != -1 and e > s:
        text = text[s : e + 1]
    return json.loads(text)


def _resolve_vision_endpoint(model: str | None, base_url: str | None) -> tuple[str, str, str]:
    """Resolve OpenAI-compatible vision endpoint from CLI flags, profile, or environment (zero vendor lock-in)."""
    eff_url = base_url or os.environ.get("RDS_VISION_BASE_URL") or DEFAULT_GATEWAY_URL
    eff_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("RDS_VISION_API_KEY") or "local"
    eff_model = model or os.environ.get("RDS_VISION_MODEL") or ""
    if not eff_model:
        try:
            sdir = str(REPO_ROOT / "scripts")
            if sdir not in sys.path:
                sys.path.insert(0, sdir)
            import rds_profile

            prof = rds_profile.load_profile() or {}
            models = prof.get("models") if isinstance(prof.get("models"), dict) else {}
            eff_model = str(models.get("vision-reviewer") or models.get("reviewer") or models.get("default") or "").strip()
        except Exception:
            eff_model = ""
    if not eff_model:
        eff_model = os.environ.get("OPENAI_MODEL") or "gpt-4o"
    return eff_url, eff_key, eff_model


def run_joint_vision_audit(
    image_path: Path,
    prose: str,
    *,
    manifest: dict[str, Any] | None = None,
    model: str | None = None,
    base_url: str | None = None,
    timeout_sec: int = 90,
) -> dict[str, Any]:
    """Run context-coupled vision audit sending Abstract/Intro prose + figure PNG together."""
    url, api_key, eff_model = _resolve_vision_endpoint(model, base_url)
    mime = "image/jpeg" if image_path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    manifest_note = ""
    if manifest and isinstance(manifest.get("hook"), dict):
        manifest_note = f"\nDeclared Figure Hook: {manifest['hook'].get('statement', '')}\n"
    user_text = (
        f"Paper Abstract & Introduction:\n{prose[:16000]}\n{manifest_note}\n"
        "Perform the Context-Coupled Joint Figure-Narrative Audit on the attached figure."
    )
    payload = {
        "model": eff_model,
        "messages": [
            {"role": "system", "content": JOINT_SYSTEM},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            },
        ],
        "temperature": 0.0,
        "max_tokens": 900,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    raw = (body["choices"][0]["message"].get("content") or "").strip()
    parsed = _parse_json_obj(raw)
    parsed["model"] = eff_model
    return parsed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="joint_figure_audit.py",
        description="Context-coupled Figure-Narrative audit (0-token figure_manifest.json sync + optional vision check with Abstract/Intro).",
    )
    ap.add_argument("--paper", type=Path, required=True, help="Paper directory or Abstract/Intro .tex/.md file.")
    ap.add_argument("--image", type=Path, default=None, help="Rendered figure PNG/JPG for context-coupled vision audit.")
    ap.add_argument("--manifest", type=Path, default=None, help="Optional figure_manifest.json for 0-token sync check.")
    ap.add_argument("--offline", action="store_true", help="Run 0-token manifest-prose sync checks only (no vision LLM call).")
    ap.add_argument("--model", default=None, help="Override OpenAI-compatible vision model ID.")
    ap.add_argument("--base-url", default=None, help="Override OpenAI-compatible chat/completions endpoint URL.")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = ap.parse_args(argv)

    prose = _read_prose_bundle(args.paper)
    manifest_obj = json.loads(args.manifest.read_text(encoding="utf-8-sig")) if (args.manifest and args.manifest.is_file()) else None
    sync_res = (
        check_manifest_prose_sync(manifest_obj, prose)
        if isinstance(manifest_obj, dict)
        else (check_paper_manifests(args.paper) if args.paper.is_dir() else {"ok": True, "errors": [], "warnings": []})
    )

    vision_res: dict[str, Any] | None = None
    if args.image and not args.offline:
        vision_res = run_joint_vision_audit(
            args.image, prose, manifest=manifest_obj, model=args.model, base_url=args.base_url
        )

    flags = (vision_res or {}).get("flags") or {}
    any_flag = any(bool(v) for v in flags.values())
    ok = bool(sync_res.get("ok", True)) and not any_flag and ((vision_res or {}).get("verdict", "PASS") == "PASS")
    payload = {"ok": ok, "manifest_sync": sync_res, "vision_audit": vision_res}

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if ok else "REVISE"
        score = f" score={vision_res.get('score_0_100')}" if isinstance(vision_res, dict) else ""
        print(f"JOINT FIGURE AUDIT [{status}]{score} sync_errors={len(sync_res.get('errors', []))} flags={[k for k, v in flags.items() if v]}")
        for e in sync_res.get("errors", []):
            print(f"  ERROR: {e}")
        for w in sync_res.get("warnings", []):
            print(f"  WARN : {w}")
        if isinstance(vision_res, dict):
            for f in vision_res.get("findings") or []:
                print(f"  NOTE : {f}")
            fix = str(vision_res.get("minimal_fix") or "").strip()
            if fix and fix.lower() != "none needed.":
                print(f"  FIX  : {fix}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
