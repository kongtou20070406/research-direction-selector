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
import math
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from figure_eye_flow import check_manifest_eye_flow  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_GATEWAY_URL = "http://127.0.0.1:3425/v1/chat/completions"
DEFAULT_CAPTION_MAX_WORDS = 60
SELF_EXPLANATORY_FLOOR = 80
_CAPTION_RE = re.compile(r"\\caption(?:\[[^\]]*\])?\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", re.S)

JOINT_SYSTEM = """You are a senior conference Area Chair performing a CONTEXT-COUPLED Joint Figure-Narrative Audit.
You are given the paper's Abstract/Introduction prose (plus optional caption) AND the figure image.
First play a busy reviewer who read the Abstract and jumped straight to this figure:
- Rate `self_explanatory` (0-100): the share understood from the figure and a short caption alone WITHOUT hunting the body text (<80 is a blocking defect; fix it inside the figure via direct labels/title-as-finding/annotations, never by writing a 150-word caption).
- Decide `action`: `"patch"` (local fix: label, tick, arrow, font) OR `"redraw"` (structural failure: wrong message, chart type, encoding, comparison, or panel split—rebuild from scratch instead of patching).
Audit 8 objective visual-readability, narrative & craft defect flags:
1. HOOK_WASTE: true ONLY if the paper's sharpest counter-intuitive discovery/contrast from Abstract/Intro is absent from Figure 1.
2. WEIGHT_MISMATCH: true ONLY if a secondary detail given <=1-2 sentences in Abstract/Intro hogs >=30% of Figure 1's visual area.
3. NAMELESS_METRIC: true ONLY if headline numerical values inside the figure lack an explicit metric name or unit on their panel/axis.
4. MISSING_CAUSAL_HINT: true ONLY if Abstract/Intro attributes the main effect to a concrete visualizable cause/mechanism yet the figure omits any visual pointer, arrow, or structural contrast to that cause.
5. CAPTION_UNREADABLE: true ONLY if the rendered caption visible on the page is an unreadable wall of text (>6 full-width lines, >=6 non-panel parens, or reciting every plotted bar number/hardware shorthand such as L4/ns/+3/-0).
6. FACT_OR_AXIS_CONFLICT: true ONLY if any plotted axis label, bar value, unit, or significance star (`*` vs `ns`) conflicts with the text or mixes incompatible metrics on the same axis.
7. BADGE_OR_VISUAL_CLUTTER: true ONLY if the figure is crowded with redundant callout stickers (`BEST`, `=Oracle` spam), overlapping text labels, unreadable tiny typography, or 3D occlusion where foreground trajectories/markers/labels are half-buried behind a 3D surface.
8. VISUAL_FLATNESS_OR_AI_SLOP: true ONLY if the figure collapses a spatial/3D/physical hero into a flat 2D box-and-arrow textbook diagram or equal-weight cramped dashboard (no dominant hero >=45% visual mass), uses saturated default tab10/neon colors, or relies on floating prose callout boxes instead of direct geometric/elevation/color-temperature contrast.

Also rate `visual_craft_0_100` (independent of defect-free legibility: editorial composition, dominant visual hero, figure-ground value-saturation hierarchy, line-weight craft, materiality/depth, and whitespace balance).
Be strictly calibrated: do NOT raise false alarms when a panel is a legitimate graphical abstract matching Intro emphasis.
Return STRICT JSON ONLY:
{
  "score_0_100": 0-100,
  "self_explanatory": 0-100,
  "visual_craft_0_100": 0-100,
  "action": "patch" | "redraw",
  "verdict": "PASS" | "REVISE",
  "could_not_work_out": ["list any symbol/axis/comparison unclear without body text; empty if self-explanatory"],
  "flags": {
    "HOOK_WASTE": true/false,
    "WEIGHT_MISMATCH": true/false,
    "NAMELESS_METRIC": true/false,
    "MISSING_CAUSAL_HINT": true/false,
    "CAPTION_UNREADABLE": true/false,
    "FACT_OR_AXIS_CONFLICT": true/false,
    "BADGE_OR_VISUAL_CLUTTER": true/false,
    "VISUAL_FLATNESS_OR_AI_SLOP": true/false
  },
  "findings": ["2-4 concise findings citing BOTH image elements and Abstract/Intro text"],
  "minimal_fix": "If REVISE, 1-2 concrete sentences on what to patch or redraw; if PASS, 'None needed.'"
}"""

FIGURE_SET_SYSTEM = """You are a senior conference Area Chair reviewing the COMPLETE SET of main-body figures on a single contact sheet alongside the paper's Abstract and ordered captions.
Evaluate cross-figure coherence:
1. Can you retell the paper's story arc from the figures alone?
2. Are role colors (Ours vs Baseline), typography, and panel lettering consistent across figures?
3. List any figure whose `self_explanatory` is below 80 and propose concrete `plan_changes` (`merge` | `split` | `drop` | `add` | `reorder`) ONLY if the figure set has redundancy or a missing decisive exhibit.
Return STRICT JSON ONLY:
{
  "story_retelling": "2-3 sentence retelling derived from the figures alone",
  "style_consistent": true/false,
  "style_issues": ["concise cross-figure color/font/lettering mismatches, if any"],
  "below_self_explanatory": ["Fig N: short reason"],
  "plan_changes": [{"op": "merge|split|drop|add|reorder", "target": "Fig N", "reason": "story reason"}],
  "verdict": "PASS" | "REVISE"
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


def _load_latex_text():
    pw = str(Path(__file__).resolve().parents[2] / "paper-write" / "scripts")
    if pw not in sys.path:
        sys.path.insert(0, pw)
    import latex_text

    return latex_text


_METRIC_STOPWORDS = {"pct", "rate", "score", "val", "value", "num", "ms", "sec", "gb", "mb", "pt", "px"}
VALID_FIGURE_ROLES = frozenset({"motivation", "mechanism", "evidence", "boundary", "reference"})
VALID_HERO_MEDIA = frozenset({"3d_manifold", "spatial_scene", "real_rgb", "vector_mechanism", "comparative_field", "2d_curves", "box_flowchart", "flat_schematic"})
_RICH_HERO_MEDIA = frozenset({"3d_manifold", "spatial_scene", "real_rgb", "comparative_field"})
_FLAT_HERO_MEDIA = frozenset({"2d_curves", "box_flowchart", "flat_schematic"})
_EVAL_BADGE_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_-])(?:BEST|SOTA|WINNER|CHAMPION)(?![A-Za-z0-9_-])"
    r"|(?i:\b(?:ours\s+is\s+(?:best|better|superior)|superior\s+(?:method|performance)|powerful\s+method)\b|=\s*Oracle\b))"
)


def check_caption_prose_echo(prose: str) -> list[dict[str, Any]]:
    """Detect large verbatim caption-vs-running-prose echo with >=3 shared result numbers (excludes separate tables)."""
    if not prose:
        return []
    caps = list(_CAPTION_RE.finditer(prose))
    if not caps:
        return []
    body_only = _CAPTION_RE.sub(" ", prose)
    body_only = re.sub(r"\\begin\{(?:table\*?|tabular\*?|tabularx|longtable)\}.*?\\end\{(?:table\*?|tabular\*?|tabularx|longtable)\}", " ", body_only, flags=re.S | re.I)
    body_low = re.sub(r"\s+", " ", body_only.lower())
    hits: list[dict[str, Any]] = []
    for idx, m in enumerate(caps, 1):
        cap_txt = re.sub(r"\\[a-zA-Z]+\*?\{([^{}]*)\}", r"\1", m.group(1))
        cap_words = re.findall(r"[a-z0-9.%+-]+", cap_txt.lower())
        if len(cap_words) < 12:
            continue
        shared_chunk = ""
        for i in range(0, len(cap_words) - 9):
            chunk = " ".join(cap_words[i : i + 10])
            if chunk in body_low:
                shared_chunk = chunk
                break
        cap_nums = set(re.findall(r"\d+\.\d+%?", cap_txt))
        body_nums = set(re.findall(r"\d+\.\d+%?", body_only))
        if shared_chunk and len(cap_nums & body_nums) >= 3:
            hits.append({
                "code": "FIG-CAPTION-ECHO",
                "severity": "warning",
                "observed": f"caption #{idx} repeats body wording ('{shared_chunk[:70]}...') with {len(cap_nums & body_nums)} identical values",
                "move_to": "in_place",
                "rewrite_move": "Keep standalone figure-reading conditions in the caption and use surrounding prose to explain the scientific inference.",
                "guardrail": "Preserve units, conditions, and comparison scope required for standalone figure reading.",
            })
    return hits


def check_manifest_prose_sync(
    manifest: dict[str, Any],
    prose: str,
    *,
    prev_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """0-token deterministic check: verify figure_manifest.json against Abstract/Intro prose."""
    errors: list[str] = []
    warnings: list[str] = []
    norm_prose = prose.replace(r"\%", "%")
    low_prose = norm_prose.lower()
    lt = _load_latex_text()

    # 1. Headline numbers & explicit metric names (Decimal token equality + metric token check)
    missing_nums: list[str] = []
    nameless_metrics: list[str] = []
    metric_drifts: list[str] = []
    for item in manifest.get("headline_numbers") or []:
        if not isinstance(item, dict):
            errors.append(f"MANIFEST_BAD_SCHEMA: headline_numbers entry must be object, got {type(item).__name__}")
            continue
        raw_val = item.get("value")
        val = "" if raw_val is None else str(raw_val).strip()
        label = str(item.get("label") or val or "?").strip()
        metric = str(item.get("metric") or "").strip()
        if not metric:
            nameless_metrics.append(label)
        if val != "":
            if not norm_prose.strip():
                missing_nums.append(f"{label}={val}")
            else:
                if not lt.match_numeric_token_in_text(val, norm_prose):
                    missing_nums.append(f"{label}={val}")
                elif metric:
                    m_toks = [t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9_]*", metric) if len(t) >= 2 and t.lower() not in _METRIC_STOPWORDS]
                    if m_toks:
                        clauses = [c for c in re.split(r"(?:(?<!\bvs)\.(?!\d)|[;!?\n。！？；,]|\\\\|\b(?:and|while|whereas)\b|(?<![A-Za-z0-9_])(?=[A-Za-z][A-Za-z0-9_]{1,20}\s*(?:=|:|\bis\b\s*[-+]?\d)))", norm_prose, flags=re.I) if c.strip()]
                        paired = any(
                            lt.match_numeric_token_in_text(val, cl)
                            and any(re.search(rf"(?<![a-z0-9_]){re.escape(t)}(?![a-z0-9_])", cl.lower()) for t in m_toks)
                            for cl in clauses
                        )
                        if not paired:
                            metric_drifts.append(f"{label}:{metric}={val}")
    if nameless_metrics:
        errors.append(f"MANIFEST_NAMELESS_METRIC: headline_numbers missing explicit metric name -> {nameless_metrics}")
    if missing_nums:
        errors.append(f"MANIFEST_NUMBER_DRIFT: figure numbers absent from prose -> {missing_nums}")
    if metric_drifts:
        errors.append(f"MANIFEST_METRIC_DRIFT: metric name(s) absent from prose -> {metric_drifts}")

    # 2. Required figure symbols defined in prose
    missing_syms: list[str] = []
    if prose:
        for sym in manifest.get("symbols") or []:
            s = str(sym).strip()
            if s and s not in prose and s.replace("\\", "") not in prose:
                missing_syms.append(s)
    if missing_syms:
        warnings.append(f"MANIFEST_SYMBOL_DRIFT: figure symbols absent from prose -> {missing_syms}")

    # 3. Figure-1 hook contract & optional narrative role + evaluative badge audit
    diagnostics: list[dict[str, Any]] = []
    for ef_diag in check_manifest_eye_flow(manifest):
        warnings.append(f"{ef_diag['code']}: {ef_diag['observed']} -> {ef_diag['rewrite_move']}")
        diagnostics.append(ef_diag)
    role = str(manifest.get("role") or "").strip().lower()
    if role and role not in VALID_FIGURE_ROLES:
        msg = f"MANIFEST_INVALID_ROLE: role={role!r} not in {sorted(VALID_FIGURE_ROLES)}"
        warnings.append(msg)
        diagnostics.append({
            "code": "MANIFEST_INVALID_ROLE", "severity": "warning", "observed": msg,
            "move_to": "in_place", "rewrite_move": f"Set manifest role to one of {sorted(VALID_FIGURE_ROLES)}.",
            "guardrail": "Match the role to the single primary inference the figure establishes.",
        })
    fig_id = str(manifest.get("figure_id") or "").lower()
    if fig_id in ("fig1", "figure1", "fig_1"):
        hook = manifest.get("hook")
        if not isinstance(hook, dict) or not str(hook.get("statement") or "").strip():
            warnings.append("MANIFEST_MISSING_HOOK: fig1 manifest has no hook.statement tying figure to paper's core contrast")
    eval_labels: list[str] = []
    for key in ("labels", "badges", "annotations", "callouts"):
        for val in (manifest.get(key) or []):
            s = str(val or "").strip()
            if s and _EVAL_BADGE_RE.search(s):
                eval_labels.append(s)
    if eval_labels:
        msg = f"FIG-EVALUATIVE-LABEL: promotional/unjustified visual badge(s) {eval_labels[:4]}; replace with operational labels, units, or controlled deltas"
        warnings.append(msg)
        diagnostics.append({
            "code": "FIG-EVALUATIVE-LABEL", "severity": "warning", "observed": ", ".join(eval_labels[:4]),
            "move_to": "in_place", "rewrite_move": "Replace evaluative stickers (BEST/SOTA/=Oracle) with direct measurements, axis labels, and uncertainty.",
            "guardrail": "Retain legitimate baseline names (e.g. 'Oracle') and verified equivalence bounds.",
        })
    for echo in check_caption_prose_echo(prose):
        warnings.append(f"{echo['code']}: {echo['observed']} -> {echo['rewrite_move']}")
        diagnostics.append(echo)

    # 4. Panel visual area vs Intro emphasis weight mismatch & Figure-1 hero anchor dominance
    panels = [p for p in (manifest.get("panels") or []) if isinstance(p, dict)]
    if panels:
        tot_lines = sum(max(1, int(p.get("intro_lines", 1))) for p in panels) or 1
        areas = [float(p.get("area_share") or 0.0) for p in panels]
        for p, area in zip(panels, areas):
            prose_share = max(1, int(p.get("intro_lines", 1))) / tot_lines
            if area >= 0.30 and prose_share <= 0.12:
                errors.append(
                    f"MANIFEST_WEIGHT_MISMATCH: panel ({p.get('id', '?')}) takes {area:.0%} area vs {prose_share:.0%} Intro emphasis"
                )
        if fig_id in ("fig1", "figure1", "fig_1") and len(panels) >= 3 and max(areas, default=0.0) > 0.0 and max(areas) < 0.42:
            msg = f"FIG-NO-HERO-ANCHOR: Figure 1 splits {len(panels)} panels evenly (max area {max(areas):.0%} < 42%); assign >=45-55% mass to one dominant hero panel"
            warnings.append(msg)
            diagnostics.append({
                "code": "FIG-NO-HERO-ANCHOR", "severity": "warning", "observed": msg,
                "move_to": "in_place", "rewrite_move": "Use an asymmetric split (e.g., 55% Hero geometry left + 45% stacked quantitative panels right) instead of equal-weight dashboard tiles.",
                "guardrail": "Keep supporting controls legible at >=7 pt without shrinking axis units.",
            })

    # 5. Cross-version hero medium preservation lock (blocks silent 3D/spatial -> flat 2D textbook downgrade)
    cur_med = str(manifest.get("hero_medium") or "").strip().lower()
    prev_med = str(prev_manifest.get("hero_medium") or "").strip().lower() if isinstance(prev_manifest, dict) else ""
    prev_lock = str(prev_manifest.get("locked_hero_medium") or "").strip().lower() if isinstance(prev_manifest, dict) else ""
    cand_locks = [
        prev_med,
        prev_lock,
        str(manifest.get("locked_hero_medium") or "").strip().lower(),
        str(manifest.get("expected_hero_medium") or "").strip().lower(),
    ]
    locked_med = next((m for m in cand_locks if m in _RICH_HERO_MEDIA), next((m for m in cand_locks if m), ""))
    if cur_med and cur_med not in VALID_HERO_MEDIA:
        msg = f"MANIFEST_INVALID_HERO_MEDIUM: hero_medium={cur_med!r} not in {sorted(VALID_HERO_MEDIA)}"
        warnings.append(msg)
        diagnostics.append({
            "code": "MANIFEST_INVALID_HERO_MEDIUM", "severity": "warning", "observed": msg,
            "move_to": "in_place", "rewrite_move": f"Set hero_medium to one of {sorted(VALID_HERO_MEDIA)}.",
            "guardrail": "Declare the actual primary visual medium accurately.",
        })
    if locked_med in _RICH_HERO_MEDIA and (cur_med in _FLAT_HERO_MEDIA or (cur_med and cur_med != locked_med and cur_med not in _RICH_HERO_MEDIA) or not cur_med):
        msg = f"FIG-HERO-MEDIUM-DOWNGRADE: locked hero_medium={locked_med!r} was downgraded to {cur_med or 'unspecified'!r}; preserve the rich spatial/3D hero instead of flattening to 2D textbook plots"
        errors.append(msg)
        diagnostics.append({
            "code": "FIG-HERO-MEDIUM-DOWNGRADE", "severity": "error", "observed": msg,
            "move_to": "in_place", "rewrite_move": f"Restore hero_medium={locked_med!r} (e.g. directional-lit 3D manifold or real spatial scene) and fix label overlaps/stickers in place instead of flattening.",
            "guardrail": "Keep axes legible at >=7 pt and remove promotional badges without dropping the physical visual anchor.",
        })

    return {"ok": not errors, "errors": errors, "warnings": warnings, "diagnostics": diagnostics}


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
        prev_by_id: dict[str, dict[str, Any]] = {}
        prev_p = mp.with_name(mp.stem + ".prev.json")
        if prev_p.is_file():
            try:
                pobj = json.loads(prev_p.read_text(encoding="utf-8-sig"))
                for pe in (pobj if isinstance(pobj, list) else [pobj]):
                    if isinstance(pe, dict) and pe.get("figure_id"):
                        prev_by_id[str(pe["figure_id"])] = pe
            except (OSError, ValueError):
                pass
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                all_err.append(f"{mp.name}: malformed manifest entry #{idx} (expected object, got {type(entry).__name__})")
                continue
            res = check_manifest_prose_sync(entry, prose, prev_manifest=prev_by_id.get(str(entry.get("figure_id") or "")))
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


def _open_url_json(req: urllib.request.Request, *, url: str, timeout_sec: int) -> dict[str, Any]:
    if getattr(urllib.request.urlopen, "__module__", "") == "urllib.request" and ("127.0.0.1" in url or "localhost" in url):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
            eff_model = str(
                models.get("vision-reviewer")
                or models.get("cross-family-reviewer")
                or models.get("reviewer")
                or models.get("default")
                or ""
            ).strip()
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
    if isinstance(manifest, dict) and isinstance(manifest.get("hook"), dict):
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
    body = _open_url_json(req, url=url, timeout_sec=timeout_sec)
    raw = (body["choices"][0]["message"].get("content") or "").strip()
    parsed = _parse_json_obj(raw)
    parsed["model"] = eff_model
    return parsed


def check_caption_budget(text: str, *, max_words: int = DEFAULT_CAPTION_MAX_WORDS) -> list[str]:
    """0-token guard against bloated captions compensating for unreadable figures."""
    warnings: list[str] = []
    caps = _CAPTION_RE.findall(text)
    if not caps and text.strip() and "\\begin{" not in text and "\\section" not in text:
        caps = [text.strip()]
    for idx, raw_cap in enumerate(caps, 1):
        plain = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", raw_cap)
        plain = re.sub(r"[{}$]", " ", plain)
        words = [w for w in re.split(r"\s+", plain.strip()) if w]
        if len(words) > max_words:
            warnings.append(
                f"CAPTION_TOO_LONG: caption #{idx} has {len(words)} words (>{max_words}); move explanations into the figure instead of padding the caption"
            )
    return warnings


def build_contact_sheet(images: list[Path], out_png: Path, *, cols: int = 2, thumb_w: int = 900) -> Path:
    """Assemble main-body figure PNGs onto one labeled white contact sheet for cross-figure set review."""
    from PIL import Image, ImageDraw

    if not images:
        raise ValueError("build_contact_sheet requires at least one image")
    loaded: list[tuple[str, Any]] = []
    for idx, p in enumerate(images, 1):
        with Image.open(p) as im:
            rgb = im.convert("RGB")
            scale = thumb_w / max(1, rgb.width)
            nh = max(1, int(round(rgb.height * scale)))
            loaded.append((f"Fig {idx}: {p.name}", rgb.resize((thumb_w, nh))))
    eff_cols = max(1, min(cols, len(loaded)))
    rows = math.ceil(len(loaded) / eff_cols)
    pad, hdr = 28, 30
    row_h = [max(loaded[r * eff_cols + c][1].height for c in range(eff_cols) if r * eff_cols + c < len(loaded)) for r in range(rows)]
    total_w = eff_cols * thumb_w + (eff_cols + 1) * pad
    total_h = sum(h + hdr for h in row_h) + (rows + 1) * pad
    canvas = Image.new("RGB", (total_w, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    y = pad
    for r in range(rows):
        x = pad
        for c in range(eff_cols):
            idx = r * eff_cols + c
            if idx >= len(loaded):
                break
            label, thumb = loaded[idx]
            draw.text((x, y), label, fill=(0, 0, 0))
            canvas.paste(thumb, (x, y + hdr))
            draw.rectangle([x - 1, y + hdr - 1, x + thumb.width, y + hdr + thumb.height], outline=(200, 204, 210), width=1)
            x += thumb_w + pad
        y += row_h[r] + hdr + pad
    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png, format="PNG")
    return out_png


def run_figure_set_audit(
    images: list[Path],
    prose: str,
    contact_sheet_path: Path,
    *,
    model: str | None = None,
    base_url: str | None = None,
    timeout_sec: int = 90,
) -> dict[str, Any]:
    """Run vision-backed whole-figure-set consistency & story audit on a contact sheet + Abstract."""
    sheet = build_contact_sheet(images, contact_sheet_path)
    url, api_key, eff_model = _resolve_vision_endpoint(model, base_url)
    b64 = base64.b64encode(sheet.read_bytes()).decode("ascii")
    fig_list = "\n".join(f"- Fig {i}: {p.name}" for i, p in enumerate(images, 1))
    user_text = (
        f"Paper Abstract & Captions:\n{prose[:14000]}\n\nOrdered Main-Body Figures:\n{fig_list}\n\n"
        "Review the complete figure set on the attached contact sheet."
    )
    payload = {
        "model": eff_model,
        "messages": [
            {"role": "system", "content": FIGURE_SET_SYSTEM},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            },
        ],
        "temperature": 0.0,
        "max_tokens": 1000,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    body = _open_url_json(req, url=url, timeout_sec=timeout_sec)
    raw = (body["choices"][0]["message"].get("content") or "").strip()
    parsed = _parse_json_obj(raw)
    parsed["model"] = eff_model
    parsed["contact_sheet"] = str(sheet)
    return parsed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="joint_figure_audit.py",
        description="Context-coupled Figure-Narrative audit (0-token manifest/caption sync + optional vision check with self_explanatory >= 80, patch|redraw, and figure-set contact sheet).",
    )
    ap.add_argument("--paper", type=Path, required=True, help="Paper directory or Abstract/Intro .tex/.md file.")
    ap.add_argument("--image", type=Path, default=None, help="Rendered figure PNG/JPG for context-coupled vision audit.")
    ap.add_argument("--pdf", type=Path, default=None, help="Compiled PDF manuscript: runs L1 PDF readability check and renders --page for L2 page-level vision audit.")
    ap.add_argument("--page", type=int, default=1, help="1-based page number to render from --pdf for L2 vision audit (default 1).")
    ap.add_argument("--images", nargs="+", type=Path, default=None, help="Ordered main-body figure PNGs for whole-set contact-sheet review.")
    ap.add_argument("--contact-sheet", type=Path, default=None, help="Output PNG path for generated contact sheet (defaults beside first image).")
    ap.add_argument("--caption", type=str, default=None, help="Optional caption file or raw caption text for 0-token word-budget check.")
    ap.add_argument("--max-caption-words", type=int, default=DEFAULT_CAPTION_MAX_WORDS, help="Warn when caption exceeds this many words (default 60).")
    ap.add_argument("--manifest", type=Path, default=None, help="Optional figure_manifest.json for 0-token sync check.")
    ap.add_argument("--offline", action="store_true", help="Run 0-token sync/caption/contact-sheet checks only (no vision LLM call).")
    ap.add_argument("--model", default=None, help="Override OpenAI-compatible vision model ID.")
    ap.add_argument("--base-url", default=None, help="Override OpenAI-compatible chat/completions endpoint URL.")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = ap.parse_args(argv)

    prose = _read_prose_bundle(args.paper)
    manifest_obj = None
    manifest_missing_err = ""
    if args.manifest is not None:
        if not args.manifest.is_file():
            manifest_missing_err = f"MANIFEST_NOT_FOUND: explicit manifest does not exist: {args.manifest}"
        else:
            manifest_obj = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    if manifest_missing_err:
        sync_res = {"ok": False, "errors": [manifest_missing_err], "warnings": []}
        vision_manifest = None
    elif isinstance(manifest_obj, list):
        all_e, all_w = [], []
        for idx, ent in enumerate(manifest_obj):
            if not isinstance(ent, dict):
                all_e.append(f"MANIFEST_BAD_SCHEMA: list entry #{idx} must be object, got {type(ent).__name__}")
                continue
            r = check_manifest_prose_sync(ent, prose)
            all_e.extend(r["errors"])
            all_w.extend(r["warnings"])
        sync_res = {"ok": not all_e, "errors": all_e, "warnings": all_w}
        vision_manifest = next((e for e in manifest_obj if isinstance(e, dict)), None)
    elif isinstance(manifest_obj, dict):
        sync_res = check_manifest_prose_sync(manifest_obj, prose)
        vision_manifest = manifest_obj
    elif manifest_obj is not None:
        sync_res = {"ok": False, "errors": [f"MANIFEST_BAD_SCHEMA: expected object/list, got {type(manifest_obj).__name__}"], "warnings": []}
        vision_manifest = None
    else:
        sync_res = check_paper_manifests(args.paper) if args.paper.is_dir() else {"ok": True, "errors": [], "warnings": []}
        vision_manifest = None

    cap_src = prose
    if args.caption:
        cp = Path(args.caption)
        cap_src = cp.read_text(encoding="utf-8-sig", errors="replace") if cp.is_file() else args.caption
    cap_warnings = check_caption_budget(cap_src, max_words=args.max_caption_words)
    sync_res.setdefault("warnings", []).extend(cap_warnings)

    pdf_res: dict[str, Any] | None = None
    eff_image = args.image
    tmp_page_png: Path | None = None
    if args.pdf is not None:
        if not args.pdf.is_file():
            pdf_res = {"ok": False, "errors": [f"PDF_NOT_FOUND: explicit PDF does not exist: {args.pdf}"], "warnings": []}
        else:
            here_s = str(Path(__file__).resolve().parent)
            if here_s not in sys.path:
                sys.path.insert(0, here_s)
            import pdf_visual_readability as pvr

            pdf_res = pvr.check_pdf_readability(args.pdf)
            if eff_image is None and not args.offline:
                import tempfile
                tmp_page_png = Path(tempfile.mkdtemp(prefix="rds_page_vis_")) / f"page-{args.page:02d}.png"
                eff_image = pvr.render_pdf_page(args.pdf, args.page, tmp_page_png, dpi=150)

    vision_res: dict[str, Any] | None = None
    if eff_image and not args.offline:
        vision_res = run_joint_vision_audit(
            eff_image, prose, manifest=vision_manifest, model=args.model, base_url=args.base_url
        )
    if tmp_page_png is not None:
        import shutil
        shutil.rmtree(tmp_page_png.parent, ignore_errors=True)

    set_res: dict[str, Any] | None = None
    if args.images:
        sheet_out = args.contact_sheet or (args.images[0].parent / "contact_sheet.png")
        if args.offline:
            sheet_p = build_contact_sheet(args.images, sheet_out)
            set_res = {"contact_sheet": str(sheet_p), "figure_count": len(args.images), "verdict": "PASS", "offline": True}
        else:
            set_res = run_figure_set_audit(args.images, prose, sheet_out, model=args.model, base_url=args.base_url)

    import math
    flags = (vision_res or {}).get("flags") or {}
    any_flag = any(bool(v) for v in flags.values())
    self_exp = (vision_res or {}).get("self_explanatory")
    vision_ok = True
    low_self_exp = False
    if vision_res is not None:
        v_verdict = str(vision_res.get("verdict") or "").strip().upper()
        if v_verdict not in ("PASS", "REVISE", "FAIL"):
            vision_ok = False
        elif v_verdict != "PASS":
            vision_ok = False
        if self_exp is not None:
            try:
                se_num = float(self_exp) if not isinstance(self_exp, bool) else float("nan")
                if not math.isfinite(se_num):
                    vision_ok = False
                elif se_num < SELF_EXPLANATORY_FLOOR:
                    low_self_exp = True
            except (TypeError, ValueError):
                vision_ok = False
        elif v_verdict == "PASS":
            vision_ok = False
    need_redraw = str((vision_res or {}).get("action") or "").lower() == "redraw"
    set_ok = True if set_res is None else (str(set_res.get("verdict") or "").strip().upper() == "PASS")
    ok = (
        bool(sync_res.get("ok", True))
        and bool((pdf_res or {}).get("ok", True))
        and not any_flag
        and not low_self_exp
        and not need_redraw
        and vision_ok
        and set_ok
    )
    payload = {"ok": ok, "manifest_sync": sync_res, "pdf_readability": pdf_res, "vision_audit": vision_res, "figure_set_audit": set_res}

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if ok else "REVISE"
        score = f" score={vision_res.get('score_0_100')}" if isinstance(vision_res, dict) else ""
        se = f" self_exp={self_exp}" if self_exp is not None else ""
        act = f" action={vision_res.get('action')}" if isinstance(vision_res, dict) and vision_res.get("action") else ""
        print(f"JOINT FIGURE AUDIT [{status}]{score}{se}{act} sync_errors={len(sync_res.get('errors', []))} flags={[k for k, v in flags.items() if v]}")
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
        if isinstance(set_res, dict):
            print(f"  SET  : verdict={set_res.get('verdict')} sheet={set_res.get('contact_sheet')}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
