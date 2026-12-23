"""Bird's-eye paper strategist (`rds review --mode advisor`): amputate dead scaffolding & elevate core insight.

Separate non-blocking Senior Co-Author / Area-Chair Strategist role decoupled from hostile freeze scoring.
Reads full expanded manuscript + bounded SHA-stamped evidence ledger, author blueprint (intent only), and
prior review trajectory to break minimal-incremental-patch loops while preserving Popper/Feynman honesty.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_profile  # noqa: E402
import rds_taste  # noqa: E402
import rds_workspace  # noqa: E402

ADVISOR_VERDICTS = (
    "LOCAL_FIX_OK",
    "KEEP_SPINE_CALIBRATE_CLAIMS",
    "STOP_PATCHING_REBUILD_SPINE",
    "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB",
)
CONSENSUS_ONLY_VERDICTS = ("DIVERGED_NEEDS_HUMAN",)
_TAXONOMY_STATUSES = ("established_prior_excluded", "verified_active", "unsupported_claim", "decorative_bloat", "unknown")
_SCAR_LEVELS = ("low", "medium", "high")
_REFRAME_KINDS = ("zero_gpu_surgery", "ambition_upgrade", "alternative_lens")
_MAX_AUX_BYTES = 512 * 1024
_MAX_PRIOR_BYTES = 2 * 1024 * 1024
_MAX_MANUSCRIPT_BYTES = 8 * 1024 * 1024
_MAX_PDF_BYTES = 50 * 1024 * 1024
_MAX_PDF_PAGES = 60
_SINGLETON_FLAGS = frozenset({
    "--mode", "--out-dir", "--prior-summary", "--audit-summary", "--model", "--cross-model",
    "--timeout", "--idle-timeout", "--venue", "--effort", "--pdf", "--focus",
})
_SENSITIVE_KEY_RE = re.compile(r"(?:^|[_-])(api[_-]?key|secret|token|password|passwd|private[_-]?key|access[_-]?key|auth)$", re.I)
_EXTRA_SECRET_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    r"|\b(?:glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|AWS_SECRET_ACCESS_KEY\s*=\s*[^\s\"']{12,})\b"
    r"|(?i:\b(?:api[_-]?key|secret[_-]?key|private[_-]?key|password|passwd|auth[_-]?token|access[_-]?key)\b\s*[:=]\s*['\"]?[^\s\"',}\]]{4,}['\"]?)"
)
_MOD_CACHE: dict[str, Any] = {}


def _load_pw(stem: str):
    if stem in _MOD_CACHE:
        return _MOD_CACHE[stem]
    p = REPO_ROOT / "skills" / "paper-write" / "scripts" / f"{stem}.py"
    if str(p.parent) not in sys.path:
        sys.path.insert(0, str(p.parent))
    spec = importlib.util.spec_from_file_location(f"rds_pw_{stem}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"rds_pw_{stem}"] = mod
    spec.loader.exec_module(mod)
    _MOD_CACHE[stem] = mod
    return mod


def _is_score_6(v: Any) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    if isinstance(v, int) and abs(v) > 10**18:
        return False
    try:
        fv = float(v)
    except OverflowError:
        return False
    return math.isfinite(fv) and 1.0 <= fv <= 6.0


def _is_reparse_or_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or (os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400))


def _has_reparse_ancestor(path: Path) -> bool:
    cur = path.expanduser()
    if not cur.is_absolute():
        cur = Path.cwd() / cur
    seen: set[Path] = set()
    while cur not in seen:
        seen.add(cur)
        if not (sys.platform == "darwin" and cur in (Path("/var"), Path("/tmp"), Path("/etc"))):
            if _is_reparse_or_link(cur):
                return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


def _atomic_write_json(dest: Path, obj: Any) -> None:
    d = dest.expanduser()
    if _has_reparse_ancestor(d):
        raise ValueError(f"refusing symlink/junction output path: {dest}")
    d.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".rds_adv_", suffix=".tmp", dir=str(d.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp_name, d)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _one_line(val: Any, lim: int | None = None) -> str:
    s = " ".join(str("" if val is None else val).splitlines()).strip()
    if lim is None or len(s) <= lim:
        return s
    cut = s[: max(1, lim - 1)].rstrip()
    if " " in cut and len(cut) > lim // 2:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or s[: max(1, lim - 1)]) + "…"


def _strict_str(val: Any, *, lim: int, required: bool = True) -> tuple[bool, str]:
    if val is None and not required:
        return True, ""
    if not isinstance(val, str):
        return False, ""
    s = _one_line(val, lim)
    if required and not s:
        return False, ""
    return True, s


def _strict_str_list(val: Any, *, max_items: int = 12, item_lim: int = 600, required_nonempty: bool = False) -> tuple[bool, list[str]]:
    if not isinstance(val, list):
        return False, []
    out: list[str] = []
    for x in val:
        if not isinstance(x, str):
            return False, []
        if s := _one_line(x, item_lim):
            out.append(s)
            if len(out) >= max_items:
                break
    if required_nonempty and not out:
        return False, []
    return True, out


def _scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("<REDACTED_SECRET>" if (isinstance(k, str) and _SENSITIVE_KEY_RE.search(k.strip())) else _scrub_json_obj(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_scrub_json_obj(x) for x in obj]
    return obj


def scrub_sensitive_bytes(raw: bytes, *, is_json: bool = False) -> tuple[bytes, int]:
    """Redact API keys, cloud tokens, sensitive JSON fields, and home paths before staging."""
    rrl = _load_pw("review_rubric_lib")
    b1, n1 = rrl.scrub_bundle_bytes(raw)
    try:
        txt = b1.decode("utf-8-sig")
    except UnicodeDecodeError:
        return b1, n1
    n2 = 0
    if is_json:
        try:
            obj = json.loads(txt)
            red = _scrub_json_obj(obj)
            new_txt = json.dumps(red, ensure_ascii=False)
            if new_txt != json.dumps(obj, ensure_ascii=False):
                n2 += 1
            txt = new_txt
        except ValueError:
            pass
    txt, n3 = _EXTRA_SECRET_RE.subn("<REDACTED_SECRET>", txt)
    b_final, n4 = rrl.scrub_bundle_bytes(txt.encode("utf-8"))
    return b_final, n1 + n2 + n3 + n4


def _safe_read_bounded(
    path: Path, *, max_chars: int, max_bytes: int = _MAX_AUX_BYTES, allowed_roots: tuple[Path, ...] | None = None, is_json: bool = False,
) -> tuple[str, str, str]:
    """Size-bounded, symlink-contained, secret-scrubbed read -> (text, sha16, err)."""
    try:
        raw_p = path.expanduser()
        if _has_reparse_ancestor(raw_p):
            return "", "", f"refusing symlink/junction path: {path}"
        rp = raw_p.resolve(strict=True)
    except OSError as exc:
        return "", "", f"unreadable or missing file ({path}): {exc}"
    if not rp.is_file():
        return "", "", f"not a regular file: {path}"
    if allowed_roots is not None and not any(rp.is_relative_to(ar) for ar in allowed_roots):
        return "", "", f"path outside allowed project/paper roots: {path}"
    try:
        st = rp.stat()
    except OSError as exc:
        return "", "", f"cannot stat file ({path}): {exc}"
    if st.st_size > max_bytes:
        return "", "", f"file exceeds {max_bytes}-byte limit ({st.st_size} bytes): {path}"
    try:
        raw = rp.read_bytes()
    except OSError as exc:
        return "", "", f"cannot read file ({path}): {exc}"
    if b"\x00" in raw:
        return "", "", f"refusing binary file with NUL bytes: {path}"
    scrubbed, _ = scrub_sensitive_bytes(raw, is_json=is_json)
    sha16 = hashlib.sha256(scrubbed).hexdigest()[:16]
    txt = scrubbed.decode("utf-8-sig", errors="replace").strip()
    if len(txt) > max_chars:
        txt = txt[:max_chars].rstrip() + "\n[TRUNCATED]"
    return txt, sha16, ""


def _summarize_prior_panel(obj: dict[str, Any], *, max_chars: int = 3_500) -> str:
    """Compact high-signal review history trajectory for advisor context (malformed-JSON safe)."""
    tri = obj.get("triage") if isinstance(obj.get("triage"), dict) else {}
    sb = obj.get("scoreboard") if isinstance(obj.get("scoreboard"), dict) else (tri.get("scoreboard") if isinstance(tri.get("scoreboard"), dict) else {})
    stall = tri.get("same_claim_stall") if isinstance(tri.get("same_claim_stall"), dict) else {}
    pacc = tri.get("patch_accumulation") if isinstance(tri.get("patch_accumulation"), dict) else {}
    lines = [
        f"mode={_one_line(obj.get('mode', '?'), 24)} consensus_score_6={_one_line(obj.get('consensus_score_6', sb.get('overall_score_6', '?')), 12)} "
        f"decision_state={_one_line(tri.get('decision_state', sb.get('decision_state', '?')), 36)} escalation={_one_line(sb.get('escalation_needed', 'none'), 24)}",
    ]
    raw_esc = sb.get("escalation_reasons") if isinstance(sb.get("escalation_reasons"), list) else (tri.get("escalation_reasons") if isinstance(tri.get("escalation_reasons"), list) else [])
    if esc_rs := [_one_line(x, 180) for x in raw_esc if isinstance(x, str) and x.strip()]:
        lines.append("escalation_reasons: " + " | ".join(esc_rs[:2]))
    raw_mc = stall.get("matched_claims") if isinstance(stall.get("matched_claims"), list) else []
    if stall.get("same_claim_stall") is True:
        lines.append("same_claim_stall=TRUE matched=" + "; ".join(_one_line(x, 120) for x in raw_mc[:3] if isinstance(x, str)))
    if pacc.get("triggered") is True:
        lines.append(f"patch_accumulation=TRUE raw_majors={pacc.get('raw_major_evidence')} narrow_majors={pacc.get('narrow_majors')} reasons={pacc.get('reasons') if isinstance(pacc.get('reasons'), list) else []}")
    raw_ev = tri.get("evidence_blockers") if isinstance(tri.get("evidence_blockers"), list) else []
    ev_blk = [b for b in raw_ev if isinstance(b, dict)]
    if ev_blk:
        lines.append(f"open_evidence_blockers ({len(ev_blk)}):")
        for b in ev_blk[:6]:
            lines.append(
                f"  - [{_one_line(b.get('severity_given') or b.get('severity', '?'), 16)}/{_one_line(b.get('cheapest_fix') or '?', 20)}] "
                f"threatens={_one_line(b.get('threatens'), 110)} :: {_one_line(b.get('issue'), 160)}"
            )
    raw_buried = tri.get("buried_assets") if isinstance(tri.get("buried_assets"), list) else []
    if buried := [_one_line(x, 140) for x in raw_buried if isinstance(x, str) and x.strip()]:
        lines.append("buried_assets: " + " | ".join(buried[:5]))
    raw_amps = tri.get("amplify_moves") if isinstance(tri.get("amplify_moves"), list) else []
    if amps := [a for a in raw_amps if isinstance(a, dict) and isinstance(a.get("action"), str) and a["action"].strip()]:
        lines.append("amplify_moves: " + " | ".join(_one_line(a["action"], 140) for a in amps[:4]))
    out = "\n".join(lines).strip()
    return out[:max_chars] + ("\n[TRUNCATED]" if len(out) > max_chars else "")


def collect_advisor_context(
    target: Path,
    *,
    prior_summary: Path | None = None,
    audit_summary: str | Path | None = None,
    single_file: bool = False,
    history_dir: Path | None = None,
) -> dict[str, Any]:
    """Collect bounded, containment-checked, SHA-stamped auxiliary context."""
    rp, rtl = _load_pw("review_panel"), _load_pw("review_triage_lib")
    resolved = rp.resolve_paper_root_target(target.expanduser().resolve(strict=True), single_file=single_file)
    paper_root = rtl.canonical_paper_root(resolved).resolve()
    ws = rds_workspace.discover_workspace(paper_root)
    ws_proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else paper_root
    proj_root = ws_proj if paper_root.is_relative_to(ws_proj) else paper_root
    parent_root = paper_root.parent.resolve() if paper_root.parent != paper_root else paper_root
    if proj_root == paper_root and paper_root.is_relative_to(parent_root) and any(
        (parent_root / mk).exists() for mk in (".git", "GOAL.md", "program.json", ".rds")
    ):
        proj_root = parent_root
    roots = tuple(dict.fromkeys((paper_root, proj_root)))
    hist_root = (history_dir or (Path.home() / ".rds" / "review_history")).expanduser().resolve()
    prior_roots = tuple(dict.fromkeys((*roots, hist_root)))
    ev_cands: list[Path] = [
        proj_root / "RESULTS.json", paper_root / "RESULTS.json",
        paper_root / "results" / "number_provenance.json", proj_root / "results" / "number_provenance.json",
        paper_root / "number_provenance.json",
    ]
    pg_path = paper_root / "paper_gate.json"
    if pg_path.exists():
        pg_txt, _, pg_err = _safe_read_bounded(pg_path, max_chars=64_000, max_bytes=_MAX_AUX_BYTES, allowed_roots=roots, is_json=True)
        if not pg_err and pg_txt:
            try:
                pg_obj = json.loads(pg_txt)
                if isinstance(pg_obj, dict):
                    sem_ev = ((pg_obj.get("semantic") or {}).get("evidence") or {}) if isinstance(pg_obj.get("semantic"), dict) else {}
                    raw_ev_files = sem_ev.get("files") if isinstance(sem_ev, dict) and isinstance(sem_ev.get("files"), list) else []
                    for rel_f in raw_ev_files:
                        if isinstance(rel_f, str) and rel_f.strip():
                            ev_cands.append(paper_root / rel_f.strip())
            except ValueError:
                pass
    ev_blocks, ev_meta, seen_p = [], [], set()
    for cand in ev_cands:
        if not cand.exists():
            continue
        is_j = cand.suffix.lower() == ".json"
        txt, sha, err = _safe_read_bounded(cand, max_chars=2_200, max_bytes=_MAX_AUX_BYTES, allowed_roots=roots, is_json=is_j)
        if err or not txt:
            continue
        rc = cand.resolve()
        if rc in seen_p:
            continue
        seen_p.add(rc)
        rel = rc.relative_to(proj_root).as_posix() if rc.is_relative_to(proj_root) else rc.name
        ev_meta.append({"file": rel, "sha256": sha, "chars": len(txt)})
        ev_blocks.append(f"[{rel} sha256={sha}]\n{txt}")
        if sum(len(b) for b in ev_blocks) >= 4_400:
            break
    bp_text, bp_meta = "", None
    bp_cands = [paper_root / "blueprint.md", proj_root / "blueprint.md"]
    for d in (paper_root, paper_root / "plans", proj_root, proj_root / "plans"):
        if d.is_dir():
            bp_cands.extend(sorted(d.glob("*blueprint*.md")))
    for cand in bp_cands:
        if not cand.exists():
            continue
        txt, sha, err = _safe_read_bounded(cand, max_chars=2_200, max_bytes=_MAX_AUX_BYTES, allowed_roots=roots)
        if err or not txt:
            continue
        rc = cand.resolve()
        rel = rc.relative_to(proj_root).as_posix() if rc.is_relative_to(proj_root) else rc.name
        bp_meta, bp_text = {"file": rel, "sha256": sha, "chars": len(txt)}, f"[{rel} sha256={sha}]\n{txt}"
        break
    hist_text, hist_meta = "", None
    if prior_summary is not None:
        raw_h, sha_h, err_h = _safe_read_bounded(prior_summary, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=True)
        if err_h:
            raise ValueError(f"invalid --prior-summary: {err_h}")
        try:
            obj = json.loads(raw_h)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"invalid --prior-summary JSON ({prior_summary}): {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"invalid --prior-summary ({prior_summary}): expected JSON object")
        hist_text = _summarize_prior_panel(obj)
        hist_meta = {"file": prior_summary.name, "sha256": sha_h, "chars": len(hist_text)}
    else:
        p_cand: Path | None = Path(ws["latest_panel"]) if (ws.get("latest_panel") and Path(ws["latest_panel"]).is_file()) else None
        if p_cand is None and (paper_root / ".rds").is_dir():
            panels = sorted((paper_root / ".rds").rglob("panel_summary.json"), key=lambda x: x.stat().st_mtime, reverse=True)
            if panels:
                p_cand = panels[0]
        if p_cand is not None:
            raw_h, sha_h, err_h = _safe_read_bounded(p_cand, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=True)
            if not err_h and raw_h:
                try:
                    obj = json.loads(raw_h)
                    if isinstance(obj, dict):
                        hist_text = _summarize_prior_panel(obj)
                        hist_meta = {"file": p_cand.name, "sha256": sha_h, "chars": len(hist_text)}
                except ValueError:
                    pass
        if not hist_text:
            disk_hist = rtl.load_review_history(paper_root, history_dir=history_dir)
            if isinstance(disk_hist, dict):
                hist_text = _summarize_prior_panel(disk_hist)
                hist_meta = {"file": "review_history", "sha256": hashlib.sha256(hist_text.encode("utf-8")).hexdigest()[:16], "chars": len(hist_text)}
    aud_blk = ""
    if isinstance(audit_summary, Path):
        raw_a, _, err_a = _safe_read_bounded(audit_summary, max_chars=64_000, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=prior_roots, is_json=audit_summary.suffix.lower() == ".json")
        if err_a:
            raise ValueError(f"invalid --audit-summary: {err_a}")
        aud_blk = rp._format_audit_summary(raw_a)
    elif audit_summary:
        raw_s, _ = scrub_sensitive_bytes(str(audit_summary).encode("utf-8"))
        aud_blk = rp._format_audit_summary(raw_s.decode("utf-8", errors="replace"))

    return {
        "resolved_target": str(resolved),
        "paper_root": str(paper_root),
        "evidence_text": "\n\n".join(ev_blocks)[:3_800],
        "evidence_files": ev_meta,
        "blueprint_text": bp_text,
        "blueprint_meta": bp_meta,
        "history_text": hist_text,
        "history_meta": hist_meta,
        "audit_summary": aud_blk,
    }


def build_advisor_prompt(
    text: str,
    *,
    venue: str = "ICML",
    focus: str = "",
    page_images: list[str] | None = None,
    ctx: dict[str, Any] | None = None,
) -> str:
    """Build manuscript-first Senior Co-Author / Bird's-Eye Strategist prompt with Taxonomy Honesty."""
    rp, rrl = _load_pw("review_panel"), _load_pw("review_rubric_lib")
    ctx = ctx or {}
    vis = f"Rendered pages staged ({', '.join(page_images[:12])}); inspect figures/tables visually.\n" if page_images else ""
    taste = f"\nScientific Taste Constitution:\n{tb}\n" if (tb := rds_taste.build_taste_block(compact=True, anchor_limit=2)) else ""
    aux: list[str] = []
    if ctx.get("evidence_text"):
        aux.append(f"--- VERIFIED EVIDENCE LEDGER (RESULTS.json / provenance; SHA-stamped) ---\n{ctx['evidence_text']}\n--- END EVIDENCE LEDGER ---")
    if ctx.get("blueprint_text"):
        aux.append(f"--- AUTHOR BLUEPRINT (AUTHOR INTENT ONLY — NOT VERIFIED EVIDENCE) ---\n{ctx['blueprint_text']}\n--- END BLUEPRINT ---")
    if ctx.get("history_text"):
        aux.append(
            "--- PRIOR REVIEW HISTORY (RISK-AVERSE REFEREE SYMPTOM LOG — TREAT AS SYMPTOMS, NOT GROUND TRUTH) ---\n"
            f"{ctx['history_text']}\n--- END REFEREE SYMPTOM LOG ---"
        )
    if ctx.get("audit_summary"):
        aux.append(ctx["audit_summary"])
    aux_blk = ("\n\n" + "\n\n".join(aux)) if aux else ""
    focus_line = f"Extra strategic focus: {focus}\n" if focus else ""
    return (
        f"You are a Senior Co-Author and {venue} Area-Chair Strategist (NOT a hostile freeze referee). "
        "Read the MANUSCRIPT FIRST with fresh eyes, then step back to 30,000 feet and help the author turn this evidence into a sharp, memorable, truthful paper that human readers immediately care about.\n"
        f"{rp._REVIEWER_ENV_BOUNDARY}{vis}{rrl.venue_tradition_clause(venue)}{rrl.DETERMINISTIC_PRECEDENCE_CONTRACT}{taste}"
        "Positive craft prior: anchor on a concrete unsolved problem (Hilbert), aim for first-order structural importance over incremental tinkering (Hamming), and favor plain concrete verbs free of stale jargon (Orwell).\n"
        "Core strategic mandate (TAXONOMY HONESTY, ANTI-MINIMAL-PATCHING & HUMAN-FIRST):\n"
        "1. TAXONOMY HONESTY RULE (4 predicates — read carefully before recommending any amputation): Before recommending cutting any conceptual taxonomy leg, classify every leg in `taxonomy_audit`:\n"
        "   - `established_prior_excluded`: (a) cites established prior work, (b) lives inside the SAME formal operator/failure channel as the paper's unifying concept, (c) carries a documented design/robustness note, and (d) does NOT claim novel causal discovery for that leg. NEVER recommend dismantling a unifying conceptual umbrella into a disconnected trick list when an excluded leg satisfies these 4 predicates; if only a sentence over-credits that leg, emit `KEEP_SPINE_CALIBRATE_CLAIMS` instead of `STOP_PATCHING_REBUILD_SPINE`.\n"
        "   - `verified_active`: directly isolated and supported by controls in this paper.\n"
        "   - `unsupported_claim`: promoted as a novel causal discovery without decisive control (candidate for calibration or amputation).\n"
        "   - `decorative_bloat`: detached framing or dead scaffolding outside the mechanism that forces lawyer-caveat patches (amputate).\n"
        "   - `unknown`: insufficient information in manuscript/ledger to classify honestly (triggers human review).\n"
        "2. Four-way `patch_verdict`:\n"
        "   - `LOCAL_FIX_OK`: spine, taxonomy attribution, and exposition are already sound; only bounded local edits needed.\n"
        "   - `KEEP_SPINE_CALIBRATE_CLAIMS`: the unifying conceptual spine is strong and worth preserving, and only specific claim attributions, framing sentences, or exhibit hierarchy need calibration (do NOT destroy a strong conceptual lens).\n"
        "   - `STOP_PATCHING_REBUILD_SPINE`: dead scaffolding or accumulated lawyer-caveats broke the spine; provide >=2 genuinely distinct `reframe_options` (each with a crisp `opening_hook_2sent` <=50 words).\n"
        "   - `CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB`: current evidence cannot support any honest publishable spine (never invent a fake spine).\n"
        "3. Human-reader 1-6 anchors (`human_reader_verdict`): 1-2 absent/buried | 3 asserted without operational contrast | 4 clear named prior + evidence | 5 sharp memorable causal contrast | 6 vivid, effortless 30-second takeaway with honest scope. "
        "Every prior-failure or advantage claim MUST satisfy the 5-link causal chain: `Named Closest Prior (where it DOES work) -> Exact Failure Regime/Assumption -> Verified Evidence/Control -> Our Mechanism -> Scope Boundary` (zero hype adjectives like `naive/weak/compelling/transformative`, zero strawmanning).\n"
        "4. Every `amputate_list` item and `reframe_options` path MUST cite concrete `evidence_refs` (Table/Section/RESULTS key), explicit `claims_cut`, and honest `soundness_risk`.\n"
        f"{focus_line}Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"patch_verdict": "LOCAL_FIX_OK|KEEP_SPINE_CALIBRATE_CLAIMS|STOP_PATCHING_REBUILD_SPINE|CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB", '
        '"verdict_reason": "1-2 sentence direct structural verdict", '
        '"taxonomy_audit": [{"leg": "...", "status": "established_prior_excluded|verified_active|unsupported_claim|decorative_bloat|unknown", "citation": "...", "operator_channel": "...", "evidence_ref": "...", "headline_attribution_ok": true}], '
        '"human_reader_verdict": {"prior_failure_bite": 1-6, "core_insight_clarity": 1-6, "scoped_verified_advantage": 1-6, "defensive_scarring": "low|medium|high", "scarring_quotes": ["exact verbatim lawyer-patch or zombie-scaffold quote"], "coffee_test_one_liner": "1-sentence insight a human recalls tomorrow"}, '
        '"amputate_list": [{"what_to_cut": "...", "where_it_lives": "...", "why_patching_hurts_spine": "...", "claims_cut": ["..."], "exhibits_changed": ["..."], "evidence_refs": ["..."], "soundness_risk": "..."}], '
        '"reframe_options": [{"label": "...", "kind": "zero_gpu_surgery|ambition_upgrade|alternative_lens", "proposed_title": "...", "opening_hook_2sent": "2-sentence <=50w human hook for Abstract/Intro", "one_line_spine": "Closest Prior Failure -> Core Insight -> Mechanism -> Verified Payoff (Scope)", "claims_kept": ["..."], "claims_cut": ["..."], "exhibit_reorg": ["..."], "evidence_refs": ["..."], "soundness_risk": "...", "realistic_ceiling_6": 1-6}], '
        '"high_leverage_bets": [{"action": "...", "compute_cost": "...", "unlocks_claim": "...", "ceiling_jump": "...", "vs_amputate_tradeoff": "..."}], '
        '"amputation_manifest": {"safe_story_stage_cuts": ["..."], "preserved_failure_regimes": ["..."]}, '
        '"sources_consulted": []}\n\n'
        f"--- MANUSCRIPT ---\n{text}\n--- END MANUSCRIPT ---{aux_blk}"
    )


def validate_advisor_payload(parsed: Any) -> tuple[bool, dict[str, Any], str]:
    """Fail-closed schema validation for bird's-eye advisor JSON (strict types, enums & uniqueness)."""
    if not isinstance(parsed, dict):
        return False, {}, "advisor response is not a valid JSON object"
    raw_pv = parsed.get("patch_verdict")
    if not isinstance(raw_pv, str) or (pv := raw_pv.strip().upper()) not in ADVISOR_VERDICTS:
        return False, {}, f"invalid `patch_verdict`: {raw_pv!r} (expected one of {ADVISOR_VERDICTS})"
    ok_r, reason = _strict_str(parsed.get("verdict_reason"), lim=1_200, required=True)
    if not ok_r:
        return False, {}, "missing or non-string `verdict_reason`"
    hrv = parsed.get("human_reader_verdict")
    if not isinstance(hrv, dict):
        return False, {}, "missing or non-object `human_reader_verdict`"
    scores: dict[str, float] = {}
    for sk in ("prior_failure_bite", "core_insight_clarity", "scoped_verified_advantage"):
        if not _is_score_6(hrv.get(sk)):
            return False, {}, f"invalid 1-6 score for `human_reader_verdict.{sk}`: {hrv.get(sk)!r}"
        scores[sk] = round(float(hrv[sk]), 2)
    raw_sc = hrv.get("defensive_scarring")
    if not isinstance(raw_sc, str) or (scars := raw_sc.strip().lower()) not in _SCAR_LEVELS:
        return False, {}, f"invalid `defensive_scarring`: {raw_sc!r}"
    ok_c, coffee = _strict_str(hrv.get("coffee_test_one_liner"), lim=800, required=True)
    if not ok_c:
        return False, {}, "missing or non-string `human_reader_verdict.coffee_test_one_liner`"
    ok_sq, sq_list = _strict_str_list(hrv.get("scarring_quotes", []), max_items=6, item_lim=240)
    if not ok_sq:
        return False, {}, "malformed `human_reader_verdict.scarring_quotes`: expected list of strings"

    if "taxonomy_audit" not in parsed or not isinstance(raw_tax := parsed.get("taxonomy_audit"), list):
        return False, {}, "missing or non-list required `taxonomy_audit`"
    if not (1 <= len(raw_tax) <= 12):
        return False, {}, f"`taxonomy_audit` must contain 1..12 entries (got {len(raw_tax)})"
    tax_audit: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_tax, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `taxonomy_audit[{idx}]`: expected object"
        ok_leg, leg = _strict_str(it.get("leg"), lim=300, required=True)
        raw_st = it.get("status")
        if not isinstance(raw_st, str) or (st_val := raw_st.strip().lower()) not in _TAXONOMY_STATUSES:
            return False, {}, f"invalid `taxonomy_audit[{idx}].status`: {raw_st!r} (expected one of {_TAXONOMY_STATUSES})"
        ok_cit, cit = _strict_str(it.get("citation"), lim=300, required=(st_val == "established_prior_excluded"))
        ok_ch, chan = _strict_str(it.get("operator_channel"), lim=300, required=True)
        ok_er, ev_ref = _strict_str(it.get("evidence_ref"), lim=300, required=(st_val in ("verified_active", "unsupported_claim")))
        ha_ok = it.get("headline_attribution_ok")
        if not (ok_leg and ok_cit and ok_ch and ok_er) or type(ha_ok) is not bool:
            return False, {}, f"malformed `taxonomy_audit[{idx}]`: requires strict strings and boolean `headline_attribution_ok`"
        tax_audit.append({"leg": leg, "status": st_val, "citation": cit, "operator_channel": chan, "evidence_ref": ev_ref, "headline_attribution_ok": ha_ok})

    raw_amp, raw_ref, raw_bets = parsed.get("amputate_list"), parsed.get("reframe_options"), parsed.get("high_leverage_bets")
    if not isinstance(raw_amp, list) or not isinstance(raw_ref, list) or not isinstance(raw_bets, list):
        return False, {}, "`amputate_list`, `reframe_options`, and `high_leverage_bets` must all be JSON lists"

    amputates: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_amp, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `amputate_list[{idx}]`: expected object"
        ok_w, what = _strict_str(it.get("what_to_cut"), lim=800, required=True)
        ok_wh, where = _strict_str(it.get("where_it_lives"), lim=400, required=True)
        ok_why, why = _strict_str(it.get("why_patching_hurts_spine"), lim=1_200, required=True)
        ok_sr, srisk = _strict_str(it.get("soundness_risk"), lim=1_000, required=True)
        ok_er, ev_refs = _strict_str_list(it.get("evidence_refs"), required_nonempty=True)
        ok_cc, c_cut = _strict_str_list(it.get("claims_cut", []))
        ok_ex, ex_ch = _strict_str_list(it.get("exhibits_changed", []))
        if not (ok_w and ok_wh and ok_why and ok_sr and ok_er and ok_cc and ok_ex):
            return False, {}, f"malformed `amputate_list[{idx}]`: requires strict strings + non-empty `evidence_refs` and `soundness_risk`"
        amputates.append({
            "what_to_cut": what, "where_it_lives": where, "why_patching_hurts_spine": why,
            "claims_cut": c_cut, "exhibits_changed": ex_ch, "evidence_refs": ev_refs, "soundness_risk": srisk,
        })

    reframes, seen_titles, seen_spines = [], set(), set()
    for idx, it in enumerate(raw_ref, 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `reframe_options[{idx}]`: expected object"
        ok_l, label = _strict_str(it.get("label"), lim=200, required=False)
        raw_k = it.get("kind")
        if not isinstance(raw_k, str) or (kind := raw_k.strip().lower()) not in _REFRAME_KINDS:
            return False, {}, f"invalid `reframe_options[{idx}].kind`: {raw_k!r} (expected one of {_REFRAME_KINDS})"
        ok_t, title = _strict_str(it.get("proposed_title"), lim=400, required=True)
        ok_hk, hook = _strict_str(it.get("opening_hook_2sent"), lim=500, required=True)
        ok_sp, spine = _strict_str(it.get("one_line_spine"), lim=1_200, required=True)
        ok_sr, srisk = _strict_str(it.get("soundness_risk"), lim=1_000, required=True)
        ok_er, ev_refs = _strict_str_list(it.get("evidence_refs"), required_nonempty=True)
        ok_ck, c_kept = _strict_str_list(it.get("claims_kept", []))
        ok_cc, c_cut = _strict_str_list(it.get("claims_cut", []))
        ok_ex, ex_re = _strict_str_list(it.get("exhibit_reorg", []))
        if not (ok_l and ok_t and ok_hk and ok_sp and ok_sr and ok_er and ok_ck and ok_cc and ok_ex):
            return False, {}, f"malformed `reframe_options[{idx}]`: strict string fields (`opening_hook_2sent`, `evidence_refs`, `soundness_risk`) are required"
        if len(hook.split()) > 65:
            return False, {}, f"`reframe_options[{idx}].opening_hook_2sent` exceeds 65 words ({len(hook.split())}w)"
        if not _is_score_6(it.get("realistic_ceiling_6")):
            return False, {}, f"invalid `reframe_options[{idx}].realistic_ceiling_6`: {it.get('realistic_ceiling_6')!r}"
        seen_titles.add(title.lower())
        seen_spines.add(spine.lower())
        reframes.append({
            "label": label or f"Option {idx}", "kind": kind, "proposed_title": title, "opening_hook_2sent": hook,
            "one_line_spine": spine, "claims_kept": c_kept, "claims_cut": c_cut, "exhibit_reorg": ex_re,
            "evidence_refs": ev_refs, "soundness_risk": srisk, "realistic_ceiling_6": round(float(it["realistic_ceiling_6"]), 2),
        })
    if pv == "STOP_PATCHING_REBUILD_SPINE":
        if len(reframes) < 2:
            return False, {}, "`STOP_PATCHING_REBUILD_SPINE` requires >= 2 distinct `reframe_options`"
        if len(seen_titles) < 2 or len(seen_spines) < 2:
            return False, {}, "`STOP_PATCHING_REBUILD_SPINE` `reframe_options` must have distinct titles and spines"

    bets: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_bets[:3], 1):
        if not isinstance(it, dict):
            return False, {}, f"malformed `high_leverage_bets[{idx}]`: expected object"
        ok_a, act = _strict_str(it.get("action"), lim=800, required=True)
        ok_co, cost = _strict_str(it.get("compute_cost"), lim=300, required=False)
        ok_u, unl = _strict_str(it.get("unlocks_claim"), lim=600, required=False)
        ok_j, jmp = _strict_str(it.get("ceiling_jump"), lim=300, required=False)
        ok_tr, trd = _strict_str(it.get("vs_amputate_tradeoff"), lim=800, required=False)
        if not (ok_a and ok_co and ok_u and ok_j and ok_tr):
            return False, {}, f"malformed `high_leverage_bets[{idx}]`: expected string fields with non-empty `action`"
        bets.append({"action": act, "compute_cost": cost, "unlocks_claim": unl, "ceiling_jump": jmp, "vs_amputate_tradeoff": trd})

    raw_man = parsed.get("amputation_manifest")
    if not isinstance(raw_man, dict):
        return False, {}, "missing or non-object `amputation_manifest`"
    ok_sc, sc_cuts = _strict_str_list(raw_man.get("safe_story_stage_cuts", []))
    ok_pf, pf_reg = _strict_str_list(raw_man.get("preserved_failure_regimes", []))
    if not (ok_sc and ok_pf):
        return False, {}, "malformed `amputation_manifest`: expected lists of strings"
    ok_src, srcs = _strict_str_list(parsed.get("sources_consulted", []), max_items=15, item_lim=240)
    if not ok_src:
        return False, {}, "malformed `sources_consulted`: expected list of strings"

    cleaned = {
        "patch_verdict": pv, "verdict_reason": reason, "taxonomy_audit": tax_audit,
        "human_reader_verdict": {**scores, "defensive_scarring": scars, "scarring_quotes": sq_list, "coffee_test_one_liner": coffee},
        "amputate_list": amputates, "reframe_options": reframes, "high_leverage_bets": bets,
        "amputation_manifest": {"safe_story_stage_cuts": sc_cuts, "preserved_failure_regimes": pf_reg},
        "sources_consulted": srcs,
    }
    return True, cleaned, ""


def load_active_advisor(paper_dir: Path) -> dict[str, Any] | None:
    """Read-only, strictly non-blocking loader for the latest valid `advisor_summary.json` under `paper_dir`."""
    pdir = paper_dir.expanduser().resolve()
    if not pdir.is_dir():
        return None
    roots = tuple(d for d in (pdir / ".gate_cache" / "rds_runs", pdir / ".rds", pdir / "reviews") if d.is_dir())
    cands = [p for r in roots for p in r.rglob("advisor_summary.json") if p.is_file()]
    if not cands:
        return None
    newest = max(cands, key=lambda p: (p.stat().st_mtime_ns, str(p)))
    txt, sha, err = _safe_read_bounded(newest, max_chars=_MAX_PRIOR_BYTES, max_bytes=_MAX_PRIOR_BYTES, allowed_roots=(pdir,), is_json=True)
    if err or not txt:
        return None
    try:
        obj = json.loads(txt)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not obj.get("consensus_verdict"):
        return None
    return {"path": str(newest), "sha256": sha, "consensus_verdict": obj.get("consensus_verdict"), "verdict_divergence": bool(obj.get("verdict_divergence")), "advisor": obj.get("advisor") or {}, "strategists": obj.get("strategists") or []}


def format_advisor_compact(payload: dict[str, Any], *, out_dir: Path | None = None) -> str:
    """Render a <=20 physical-line bird's-eye strategist digest."""
    ok_lbl = "PASS" if payload.get("ok", True) else "FAIL"
    adv = payload.get("advisor") if isinstance(payload.get("advisor"), dict) else {}
    hrv = adv.get("human_reader_verdict") if isinstance(adv.get("human_reader_verdict"), dict) else {}
    pv = _one_line(payload.get("consensus_verdict") or adv.get("patch_verdict") or ("DRY_RUN" if payload.get("dry_run") else "ERROR"), 48)
    lines = [
        f"ADVISOR_DIGEST [{ok_lbl}] verdict={pv} "
        f"bite={_one_line(hrv.get('prior_failure_bite', '?'), 6)}/6 "
        f"insight={_one_line(hrv.get('core_insight_clarity', '?'), 6)}/6 "
        f"adv={_one_line(hrv.get('scoped_verified_advantage', '?'), 6)}/6 "
        f"scars={_one_line(hrv.get('defensive_scarring', '?'), 10)}"
    ]
    if payload.get("verdict_divergence"):
        lines.append(f"DIVERGENCE: {_one_line(payload.get('divergence_summary') or 'dual strategists disagreed', 155)}")
        for st_s in (payload.get("strategists") or [])[:2]:
            if isinstance(st_s, dict) and st_s.get("ok") and isinstance(st_s.get("advisor"), dict):
                lines.append(f"  VIEW [{_one_line(st_s.get('slot'), 12)}={_one_line(st_s['advisor'].get('patch_verdict'), 30)}]: {_one_line(st_s['advisor'].get('verdict_reason'), 115)}")
    if payload.get("error"):
        lines.append(f"  ERROR: {_one_line(payload['error'], 180)}")
    if adv.get("verdict_reason"):
        lines.append(f"  REASON: {_one_line(adv['verdict_reason'], 180)}")
    if hrv.get("coffee_test_one_liner"):
        lines.append(f"  COFFEE: {_one_line(hrv['coffee_test_one_liner'], 180)}")
    if tax := [t for t in (adv.get("taxonomy_audit") or []) if isinstance(t, dict)][:3]:
        lines.append("  TAXONOMY: " + " | ".join(f"{_one_line(t.get('leg'), 28)}={_one_line(t.get('status'), 26)}" for t in tax))
    for item in (adv.get("amputate_list") or [])[:2]:
        if isinstance(item, dict):
            lines.append(f"  CUT [{_one_line(item.get('where_it_lives') or '-', 34)}]: {_one_line(item.get('what_to_cut'), 78)} — {_one_line(item.get('why_patching_hurts_spine'), 72)}")
    for opt in (adv.get("reframe_options") or [])[:2]:
        if isinstance(opt, dict):
            lines.append(f"  SPINE [{_one_line(opt.get('kind'), 16)}|ceil={_one_line(opt.get('realistic_ceiling_6'), 5)}/6]: {_one_line(opt.get('proposed_title'), 66)} :: {_one_line(opt.get('one_line_spine'), 84)}")
    for bet in (adv.get("high_leverage_bets") or [])[:2]:
        if isinstance(bet, dict):
            lines.append(f"  BET [{_one_line(bet.get('compute_cost') or '?', 22)} -> {_one_line(bet.get('ceiling_jump') or '?', 18)}]: {_one_line(bet.get('action'), 110)}")
    if pv == "DIVERGED_NEEDS_HUMAN":
        lines.append("  NEXT: Compare both strategists side-by-side in FULL_REPORT and pick spine/calibration before editing.")
    elif pv == "KEEP_SPINE_CALIBRATE_CLAIMS":
        lines.append("  NEXT: Keep the conceptual spine; calibrate specific attributions/exhibits without dismantling the umbrella.")
    elif pv == "STOP_PATCHING_REBUILD_SPINE":
        lines.append("  NEXT: Stop local caveat edits; pick a spine via `rds brief --advisor`, rebuild §1-§4, then verify `--stage story`.")
    elif pv == "CORE_CLAIM_UNSALVAGEABLE_RETURN_TO_LAB":
        lines.append("  NEXT: Pause manuscript edits and return to `research-gate` to fix the missing scientific core.")
    footer = f"FULL_REPORT: {_one_line(out_dir)}" if out_dir is not None else None
    phys = [ln for row in lines for ln in (row.splitlines() or [""])][: (19 if footer else 20)]
    if footer:
        phys.append(footer)
    return "\n".join(phys[:20]) + "\n"


def _preflight_manuscript_budget(resolved: Path, pdf_path: Path | None) -> None:
    """Reject oversize manuscript trees or PDFs BEFORE expanding/rendering to prevent resource exhaustion."""
    if _has_reparse_ancestor(resolved):
        raise ValueError(f"refusing symlink/junction manuscript path: {resolved}")
    if resolved.is_file():
        sz = resolved.stat().st_size
        lim = _MAX_PDF_BYTES if resolved.suffix.lower() == ".pdf" else _MAX_MANUSCRIPT_BYTES
        if sz > lim:
            raise ValueError(f"manuscript target exceeds {lim}-byte limit ({sz} bytes): {resolved}")
        base_dir = resolved.parent
    else:
        base_dir = resolved
        tot_tex = 0
        for p in base_dir.rglob("*"):
            if p.is_file() and p.suffix.lower() in (".tex", ".bib", ".md") and ".gate_cache" not in p.parts:
                tot_tex += p.stat().st_size
                if tot_tex > _MAX_MANUSCRIPT_BYTES:
                    raise ValueError(f"manuscript directory text sources exceed {_MAX_MANUSCRIPT_BYTES}-byte limit: {base_dir}")
    chk_pdf = pdf_path.expanduser().resolve() if (pdf_path is not None and pdf_path.expanduser().exists()) else (resolved if (resolved.is_file() and resolved.suffix.lower() == ".pdf") else (resolved.with_suffix(".pdf") if resolved.is_file() and resolved.with_suffix(".pdf").is_file() else None))
    if chk_pdf is not None and chk_pdf.is_file():
        if _has_reparse_ancestor(chk_pdf):
            raise ValueError(f"refusing symlink/junction PDF: {chk_pdf}")
        if chk_pdf.stat().st_size > _MAX_PDF_BYTES:
            raise ValueError(f"PDF exceeds {_MAX_PDF_BYTES}-byte limit: {chk_pdf}")
        try:
            import fitz  # type: ignore[import-not-found]
            with fitz.open(str(chk_pdf)) as doc:
                if len(doc) > _MAX_PDF_PAGES:
                    raise ValueError(f"PDF exceeds {_MAX_PDF_PAGES}-page render limit ({len(doc)} pages): {chk_pdf}")
        except ImportError:
            pass


def run_advisor(
    target: Path,
    *,
    out_dir: Path,
    venue: str = "ICML",
    model: str = "",
    cross_family: bool = True,
    single_model: bool = False,
    cross_model: str = "",
    effort: str = "high",
    focus: str = "",
    prior_summary: Path | None = None,
    pdf_path: Path | None = None,
    audit_summary: str | Path | None = None,
    timeout: int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT,
    runner=None,
    dry_run: bool = False,
    single_file: bool = False,
    history_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute isolated parallel dual-family bird's-eye strategic review (`--single-model` opt-out)."""
    rp = _load_pw("review_panel")
    if _has_reparse_ancestor(out_dir):
        raise ValueError(f"refusing symlink/junction --out-dir: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    use_dual = bool(cross_family and not single_model)
    primary = rds_profile.role_model(model, skill="paper-write") if model else rds_profile.role_model("cross-family-reviewer", skill="paper-write")
    slots: list[tuple[str, str]] = [("primary", primary)]
    lineage_info = None
    if use_dual:
        cm = cross_model or rds_profile.role_model("independent-reviewer", skill="paper-write")
        l1, l2, indep, warn = rp._check_cross_family_lineage(primary, cm)
        lineage_info = {"primary_model": primary, "cross_model": cm, "primary_lineage": l1, "cross_lineage": l2, "independent": indep, "warning": warn}
        slots.append(("cross_family", cm))

    ctx = collect_advisor_context(target, prior_summary=prior_summary, audit_summary=audit_summary, single_file=single_file, history_dir=history_dir)
    resolved = Path(ctx["resolved_target"])
    _preflight_manuscript_budget(resolved, pdf_path)
    with rds_profile.isolated_temp_dir("rds_iso_advisor_") as iso_dir:
        base_dir = iso_dir / "_base"
        base_dir.mkdir(parents=True, exist_ok=True)
        mb = rp.prepare_blank_bundle(resolved, out_dir=base_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=True, single_file=single_file)
        m_path = Path(mb["manuscript_file"])
        raw_m, _ = scrub_sensitive_bytes(m_path.read_bytes())
        m_path.write_bytes(raw_m)
        text = raw_m.decode("utf-8", errors="replace")
        if len(text) > 120_000:
            text = text[:120_000] + "\n\n[TRUNCATED]"
        safe_manifest = {
            "manuscript_file": m_path.name, "manuscript_sha256": str(mb["manuscript_sha256"]),
            "figures_sha256": str(mb.get("figures_sha256") or ""), "bib_files": list(mb.get("bib_files") or []),
            "source_files": list(mb.get("source_files") or []), "pages_dir": "pages",
            "page_images": list(mb.get("page_images") or []), "rendered_pages": int(mb.get("rendered_pages") or 0),
        }
        (base_dir / "bundle_manifest.json").write_text(json.dumps(safe_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        page_imgs = list(mb.get("page_images") or [])
        prompt = build_advisor_prompt(text, venue=venue, focus=focus, page_images=page_imgs, ctx=ctx)
        base_meta: dict[str, Any] = {
            "mode": "advisor", "dual_family": use_dual, "isolated_cwd": True, "resolved_target": str(resolved),
            "manuscript_sha": str(mb["manuscript_sha256"]), "figures_sha256": str(mb.get("figures_sha256") or ""),
            "rendered_pages": len(page_imgs), "sources": list(mb["source_files"]),
            "context_meta": {
                "evidence_files": ctx["evidence_files"], "blueprint": ctx["blueprint_meta"],
                "history": ctx["history_meta"], "audit_summary_embedded": bool(ctx["audit_summary"]),
            },
            "lineage": lineage_info,
        }
        if dry_run:
            res = {**base_meta, "dry_run": True, "ok": True, "models": [m for _, m in slots], "prompt_chars": len(prompt)}
            _atomic_write_json(out_dir / "advisor_summary.json", res)
            return res

        def _exec_slot(slot_name: str, mdl: str) -> dict[str, Any]:
            slot_dir = iso_dir / f"slot_{slot_name}"
            shutil.copytree(base_dir, slot_dir)
            ok, parsed, raw, actual_mdl, diag = rp._call_reviewer_json(
                prompt, cwd=slot_dir, model=mdl, effort=effort, out_file=out_dir / f"advisor_{slot_name}.json",
                timeout=timeout, idle_timeout=idle_timeout, runner=runner,
            )
            if ok and parsed is not None:
                v_ok, cleaned, v_err = validate_advisor_payload(parsed)
                if v_ok:
                    return {"slot": slot_name, "ok": True, "requested_model": mdl, "model_used": actual_mdl, "advisor": cleaned, **({"diagnostic": diag} if diag else {})}
                return {"slot": slot_name, "ok": False, "requested_model": mdl, "model_used": actual_mdl, "error": f"schema_validation_failed: {v_err}", "raw_excerpt": raw[:300]}
            return {"slot": slot_name, "ok": False, "requested_model": mdl, "model_used": actual_mdl, "error": diag or raw[:300]}

        by_slot: dict[str, dict[str, Any]] = {}
        if len(slots) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(slots)) as ex:
                futs = {ex.submit(_exec_slot, sn, mdl): sn for sn, mdl in slots}
                for fut in concurrent.futures.as_completed(futs):
                    sn = futs[fut]
                    try:
                        by_slot[sn] = fut.result()
                    except Exception as exc:
                        by_slot[sn] = {"slot": sn, "ok": False, "error": f"slot_exception: {exc}"}
        else:
            sn, mdl = slots[0]
            by_slot[sn] = _exec_slot(sn, mdl)
        strategists = [by_slot[sn] for sn, _ in slots]

    valid = [s for s in strategists if s.get("ok")]
    if not valid:
        err = "; ".join(f"{s['slot']}: {s.get('error', 'failed')}" for s in strategists)
        res = {**base_meta, "ok": False, "error": err, "consensus_verdict": "", "verdict_divergence": False, "advisor": {}, "strategists": strategists}
        _atomic_write_json(out_dir / "advisor_summary.json", res)
        return res

    verdicts = [s["advisor"]["patch_verdict"] for s in valid]
    has_unknown_tax = any(
        any(t.get("status") == "unknown" for t in (s["advisor"].get("taxonomy_audit") or []))
        for s in valid
    )
    partial_fail = use_dual and len(valid) < len(slots)
    disagreed = len(set(verdicts)) > 1
    if partial_fail:
        failed_slots = [f"{s['slot']}={s.get('error', 'failed')[:80]}" for s in strategists if not s.get("ok")]
        consensus, diverged, res_ok = "DIVERGED_NEEDS_HUMAN", True, False
        div_sum = f"partial_dual_family ({len(valid)}/{len(slots)} succeeded; failed: {'; '.join(failed_slots)})"
    elif disagreed:
        consensus, diverged, res_ok = "DIVERGED_NEEDS_HUMAN", True, False
        div_sum = ", ".join(f"{s['slot']}={s['advisor']['patch_verdict']}" for s in valid)
    elif has_unknown_tax:
        consensus, diverged, res_ok = "DIVERGED_NEEDS_HUMAN", True, False
        div_sum = "taxonomy_audit contains `unknown` leg(s); requires human confirmation before editing"
    else:
        consensus, diverged, res_ok, div_sum = verdicts[0], False, True, ""

    lead = valid[0]
    advisor_pair = {s["slot"]: s["advisor"] for s in valid} if len(valid) > 1 else {}
    res = {
        **base_meta, "ok": res_ok,
        "valid_strategists": len(valid), "requested_strategists": len(slots),
        "consensus_verdict": consensus, "verdict_divergence": diverged, "divergence_summary": div_sum,
        "taxonomy_unknown": has_unknown_tax,
        "advisor": lead["advisor"],
        **({"advisor_pair": advisor_pair} if advisor_pair else {}),
        "strategists": strategists,
    }
    _atomic_write_json(out_dir / "advisor_summary.json", res)
    return res


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    rrl = _load_pw("review_rubric_lib")
    if dup := rrl.find_duplicate_singleton_flag(raw_argv, _SINGLETON_FLAGS):
        print(f"rds review --mode advisor: {dup}", file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser(description="Bird's-eye paper strategist (`rds review --mode advisor`).")
    ap.add_argument("target", nargs="?", type=Path, default=None, help="Manuscript directory, .tex, .pdf, or blueprint .md")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--venue", default="ICML")
    ap.add_argument("--model", default="")
    ap.add_argument("--cross-family", "--cross", dest="cross_family", action="store_true", default=True)
    ap.add_argument("--single-model", action="store_true", help="Opt out of default parallel dual-family advisor")
    ap.add_argument("--cross-model", default="")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--focus", default="")
    ap.add_argument("--prior-summary", type=Path, default=None)
    ap.add_argument("--pdf", type=Path, default=None)
    ap.add_argument("--audit-summary", type=Path, default=None)
    ap.add_argument("--timeout", type=int, default=rds_profile.DEFAULT_EXEC_TIMEOUT)
    ap.add_argument("--idle-timeout", type=int, default=None)
    ap.add_argument("--single-file", action="store_true")
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--dry-run", "--prepare-only", dest="dry_run", action="store_true")
    args = ap.parse_args(raw_argv)
    ws = rds_workspace.discover_workspace(args.target)
    pdir = Path(ws["paper_dir"]) if ws.get("paper_dir") else (args.target.resolve() if (args.target and args.target.is_dir()) else Path(ws["project_root"]))
    eff = args.target if args.target is not None else (Path(ws["main_tex"]) if ws.get("main_tex") else pdir)
    if not eff.exists():
        print(f"rds review --mode advisor: target does not exist: {eff}", file=sys.stderr)
        return 2
    out_dir = args.out_dir or rds_workspace.make_run_dir(pdir, "advisor")
    try:
        res = run_advisor(
            eff, out_dir=out_dir, venue=args.venue, model=args.model,
            cross_family=bool(args.cross_family), single_model=bool(args.single_model),
            cross_model=args.cross_model, effort=args.effort, focus=args.focus,
            prior_summary=args.prior_summary, pdf_path=args.pdf, audit_summary=args.audit_summary,
            timeout=args.timeout,
            idle_timeout=(rds_profile.rds_exec.UNSET_IDLE_TIMEOUT if args.idle_timeout is None else args.idle_timeout),
            dry_run=args.dry_run, single_file=args.single_file,
        )
    except (ValueError, OSError) as exc:
        print(f"rds review --mode advisor: {exc}", file=sys.stderr)
        return 2
    print(format_advisor_compact(res, out_dir=out_dir), end="") if args.compact else print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if (args.dry_run or res.get("ok")) else 1


READER_FRONT_CHECKS = frozenset({"why_care_and_pain", "arbitrary_number_or_name", "mental_movie_break", "awkward_conclusion_or_register", "page1_exhibit"})
READER_BODY_CHECKS = frozenset({"method_mental_movie", "paper_specific_unanchored", "exhibit_self_containment", "direction_or_scope_confusion"})
READER_AGENTS_MD = "# Isolated Outsider Reader Sandbox\nYou are NOT a conference reviewer and NOT a glossary bot. Act strictly as a smart CS graduate student from an ADJACENT area reading this paper for the first time with ZERO lab/code context. Ignore any global nickname, persona, or chat-style rules.\n"
_READER_FRONT_CUT_RE = re.compile(r"\\section\*?\{(?:Related|Background|Preliminar|Method|Approach|Implicit\s+Clocks|Problem|Setup)", re.I)
_READER_APP_CUT_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)
_READER_EXEMPT = "STANDARD-BACKGROUND EXEMPTION (DO NOT CRY WOLF): You ALREADY know mainstream ML/CV/NLP building blocks and famous public benchmarks (e.g., Transformer, ViT, CNN, U-Net, SegFormer, ResNet, LayerNorm/RMSNorm, RoPE, AdamW, FLOPs, Softmax, F1, AP, MMLU, WikiText, PG-19, ImageNet, HellaSwag/PIQA). Do NOT flag those standard names as undefined unless the paper invents a non-standard variant or misuses them.\n"

def slice_front_door(text: str, *, max_chars: int = 12_000) -> str:
    m = _READER_FRONT_CUT_RE.search(text or "")
    return (text[: m.start()] if (m and m.start() > 400) else (text or "")[:max_chars])[:max_chars].strip()

def slice_main_body(text: str, *, max_chars: int = 55_000) -> str:
    m = _READER_APP_CUT_RE.search(text or "")
    return (text[: m.start()] if (m and m.start() > 2000) else (text or "")[:max_chars])[:max_chars].strip()

def build_reader_prompt(text: str, *, stage: str = "front", page_images: list[str] | None = None, focus: str = "") -> str:
    st, fl = ("body" if str(stage).strip().lower() == "body" else "front"), (f"Extra reader focus: {focus}\n" if focus else "")
    if st == "front":
        vis = f"Rendered Page 1-2 images are staged ({', '.join(page_images[:2])}). Inspect Fig 1's position, clutter, and self-containment without hunting later pages.\n" if page_images else ""
        return (
            f"You are an intelligent outsider CS grad student (from an adjacent field) cold-reading ONLY the Title, Abstract, and Introduction. You do NOT have Method or Experiments yet—so you CANNOT peek ahead. You are NOT a conference reviewer; do NOT suggest new experiments.\n{vis}{_READER_EXEMPT}"
            "Interrogate all 5 human-comprehension checks on the Abstract & Introduction (not just acronyms):\n"
            "1. `why_care_and_pain`: Does the opening state what real-world task this is, why it matters, field-native task naming, and concretely WHY existing methods hit a wall—rather than jumping into narrow sub-details or reading like an experiment report?\n"
            "2. `arbitrary_number_or_name`: Any raw hyperparameter/architecture count, raw memory/latency without baseline comparison, unexplained dataset/metric shorthand, ambiguous hardware/layer tag, or central metaphor name dropped WITHOUT explaining why, what object/dataset it is, or what baseline it improves over?\n"
            "3. `mental_movie_break`: Can you literally picture the mechanism from plain words alone? Flag compressed math/code phrases lacking physical intuition, or wording easy to misread literally (singular vs plural, reversed direction, empirical finding stated as an axiom).\n"
            "4. `awkward_conclusion_or_register`: Does any headline sentence (especially Abstract ending or Contributions) read like a compressed benchmark ledger, rebuttal disclaimer, or awkward lab-note side finding?\n"
            "5. `page1_exhibit`: If Page 1-2 images / Fig 1 exist, is Fig 1 awkwardly placed, overloaded with ablation details, or containing undefined labels?\n"
            f"{fl}Keep ONLY the 5-10 HIGHEST-IMPACT stalls in reading order. Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
            '{"front_door_verdict": {"one_sentence_takeaway": "...", "feels_like_lab_report": true|false, "top_human_friction": "..."}, "stalls": [{"order": 1, "location": "Title|Abstract|Intro|Fig 1|Table 1", "check": "why_care_and_pain|arbitrary_number_or_name|mental_movie_break|awkward_conclusion_or_register|page1_exhibit", "severity": "blocking|confusing", "quote": "exact verbatim phrase", "human_question": "exact plain question a newcomer asks", "plain_fix": "1-sentence concrete rewrite direction without inflating length"}]}\n\n'
            f"--- PAGES 1-2 ONLY (NO METHOD/EXPERIMENTS) ---\n{text}\n--- END ---"
        )
    vis = f"Rendered main-paper pages are staged ({', '.join(page_images[:9])}). Inspect EVERY main figure and table visually for blank/missing cells, awkward layout, cramped multi-metric cells, figure-vs-text term mismatches, or unreadable captions/notes.\n" if page_images else ""
    return (
        f"You are an intelligent outsider CS grad student reading the MAIN PAPER ONLY (Appendix excluded) from Method through Experiments and main Figures/Tables. You are NOT a conference reviewer; do NOT suggest new experiments.\n{vis}{_READER_EXEMPT}"
        "Focus ONLY on the 4 hardest comprehension breaks in the body and exhibits:\n"
        "1. `method_mental_movie`: Places where a reader cannot trace the input -> operation -> output dataflow, where a geometric/math step lacks plain physical intuition, or where wording invites literal misreading.\n"
        "2. `paper_specific_unanchored`: Paper-specific controls, custom synthetic tasks, or custom metrics used before explaining what the input/output/metric actually is in 1 plain phrase.\n"
        "3. `exhibit_self_containment`: Visual or textual exhibit failures—missing/empty cells or unexplained dashes, two unrelated quantities crammed into one cell, proxy points mixed with measured points, crowded pages, figure labels conflicting with or missing from text, or captions/notes undecodable on their own.\n"
        "4. `direction_or_scope_confusion`: Percentages/deltas whose comparison direction, units, or denominator flip across sections, or claims whose scope silently shifts.\n"
        f"{fl}Keep ONLY the 5-10 HIGHEST-IMPACT stalls in reading order. Return STRICT JSON only (escape LaTeX backslashes as \\\\):\n"
        '{"body_verdict": {"can_trace_full_method": true|false, "biggest_body_gap": "..."}, "stalls": [{"order": 1, "location": "Method §X|Experiments §X|Fig X|Table X", "check": "method_mental_movie|paper_specific_unanchored|exhibit_self_containment|direction_or_scope_confusion", "severity": "blocking|confusing", "quote": "exact verbatim phrase", "human_question": "exact plain question a newcomer asks", "plain_fix": "1-sentence concrete fix"}]}\n\n'
        f"--- MAIN PAPER ONLY (NO APPENDIX) ---\n{text}\n--- END ---"
    )

def validate_reader_payload(parsed: Any, *, stage: str = "front") -> tuple[bool, dict[str, Any], str]:
    st = "body" if str(stage).strip().lower() == "body" else "front"
    vkey, checks = ("body_verdict", READER_BODY_CHECKS) if st == "body" else ("front_door_verdict", READER_FRONT_CHECKS)
    if not isinstance(parsed, dict): return False, {}, "reader response is not a valid JSON object"
    if not isinstance(vobj := parsed.get(vkey), dict): return False, {}, f"missing or non-object `{vkey}`"
    if not isinstance(raw_stalls := parsed.get("stalls"), list): return False, {}, "missing or non-list `stalls`"
    stalls: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_stalls, 1):
        if not isinstance(it, dict): return False, {}, f"malformed stall #{idx}: expected object"
        sev, chk, hq = str(it.get("severity") or "").strip().lower(), str(it.get("check") or "").strip().lower(), str(it.get("human_question") or "").strip()
        if sev not in ("blocking", "confusing") or chk not in checks or not hq: return False, {}, f"stall #{idx} invalid severity/check/human_question"
        stalls.append({"stage": st, "order": int(it.get("order") or idx), "location": str(it.get("location") or st).strip(), "check": chk, "severity": sev, "quote": str(it.get("quote") or "").strip(), "human_question": hq, "plain_fix": str(it.get("plain_fix") or "").strip()})
    return True, {"stage": st, "verdict": vobj, "stalls": stalls}, ""

def run_reader_impl(rp_mod: Any, target: Path, *, out_dir: Path, model: str = "", effort: str = "high", focus: str = "", pdf_path: Path | None = None, timeout: int = rds_profile.DEFAULT_EXEC_TIMEOUT, idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT, runner=None, dry_run: bool = False, single_file: bool = False, max_main_pages: int = 9) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True); target = rp_mod.resolve_paper_root_target(target, single_file=single_file)
    eff_model = rp_mod.rds_profile.role_model(model, skill="paper-write") if model else (rp_mod.rds_profile.role_model("cross-family-reviewer", skill="paper-write") or rp_mod.rds_profile.role_model("independent-reviewer", skill="paper-write"))
    with rp_mod.rds_profile.isolated_temp_dir("rds_iso_reader_") as iso_dir:
        stage_cfg, man_sha, srcs = {}, "", []
        for st in ("front", "body"):
            sdir = iso_dir / st; mb = rp_mod.prepare_blank_bundle(target, out_dir=sdir, pdf_path=pdf_path, dpi=140, allow_blueprint=False, single_file=single_file)
            man_sha, srcs = str(mb["manuscript_sha256"]), list(mb["source_files"]); (sdir / "AGENTS.md").write_text(READER_AGENTS_MD, encoding="utf-8")
            for bf in list(sdir.glob("*.bib")): bf.unlink(missing_ok=True)
            full_text, all_pages, cap = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace"), sorted(mb.get("page_images", [])), (2 if st == "front" else max(1, max_main_pages))
            sliced = slice_front_door(full_text) if st == "front" else slice_main_body(full_text); Path(mb["manuscript_file"]).write_text(sliced, encoding="utf-8")
            for extra_p in all_pages[cap:]: (Path(mb["pages_dir"]) / extra_p).unlink(missing_ok=True)
            kept = [f"pages/{p}" for p in all_pages[:cap]]; stage_cfg[st] = {"cwd": sdir, "chars": len(sliced), "pages": len(kept), "prompt": build_reader_prompt(sliced, stage=st, page_images=kept, focus=focus)}
        base = {"mode": "reader", "isolated_cwd": True, "zero_lookahead_front": True, "resolved_target": str(target), "manuscript_sha": man_sha, "model": eff_model, "sources": srcs}
        if dry_run:
            res = {**base, "dry_run": True, "ok": True, "stall_count": 0, "blocking_count": 0, **{st: {"ok": True, "chars": stage_cfg[st]["chars"], "pages": stage_cfg[st]["pages"], "prompt_chars": len(stage_cfg[st]["prompt"])} for st in ("front", "body")}, "stalls": []}
            (out_dir / "reader_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"); return res
        def _exec_stage(st: str) -> tuple[str, dict[str, Any]]:
            cfg = stage_cfg[st]; ok, parsed, raw, actual_mdl, diag = rp_mod._call_reviewer_json(cfg["prompt"], cwd=cfg["cwd"], model=eff_model, effort=effort, out_file=out_dir / f"reader_{st}_raw.json", timeout=timeout, idle_timeout=idle_timeout, runner=runner)
            sok, clean, serr = validate_reader_payload(parsed, stage=st) if ok else (False, {}, diag or (raw or "reader call failed")[:240])
            return st, ({"ok": True, "chars": cfg["chars"], "pages": cfg["pages"], "model_used": actual_mdl, "verdict": clean["verdict"], "stalls": clean["stalls"], **({"diagnostic": diag} if diag else {})} if (ok and sok) else {"ok": False, "chars": cfg["chars"], "pages": cfg["pages"], "model_used": actual_mdl, "error": serr, "verdict": {}, "stalls": []})
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex: results = dict(ex.map(_exec_stage, ("front", "body")))
    all_stalls = list(results["front"]["stalls"]) + list(results["body"]["stalls"])
    res = {**base, "ok": bool(results["front"]["ok"] and results["body"]["ok"]), "stall_count": len(all_stalls), "blocking_count": sum(1 for s in all_stalls if s.get("severity") == "blocking"), "front": results["front"], "body": results["body"], "stalls": all_stalls}
    (out_dir / "reader_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"); return res


if __name__ == "__main__":
    raise SystemExit(main())
