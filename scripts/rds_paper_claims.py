"""Freeze-the-Claim ledger contracts, 30s Reverse Outline + Claim-Evidence audit, Prior-Art Dossier, and Voice Anchors.

Grounded in 2025-2026 empirical peer-review findings:
  - Verification-Target Drift / Freeze-the-Claim (arXiv:2612.09804): immutable `CLM-NNN` IDs + explicit qualifiers.
  - Evidence Grounding Levels G0-G4 (arXiv:2612.09958): fail-closed if a rewrite drops support level.
  - Paper Laundering & Claim-Selection Failure (arXiv:2605.03202, arXiv:2611.17052): AAAI-26 score-free formative
    diagnostics + exhaustive Claim-Evidence Matrix + grounded Prior-Art Dossier from `rds_frontier`.
"""

from __future__ import annotations

import concurrent.futures
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_frontier  # noqa: E402
import rds_issue_ledger  # noqa: E402
import rds_paper_front_read  # noqa: E402
import rds_profile  # noqa: E402
import rds_stanford_review  # noqa: E402
import rds_workspace  # noqa: E402

format_outline_compact = rds_paper_front_read.format_outline_compact
build_outline_prompt = rds_paper_front_read.build_outline_prompt
validate_outline_payload = rds_paper_front_read.validate_outline_payload

GROUNDING_ORDER = ("G0", "G1", "G2", "G3", "G4")
GROUNDING_RANK = {g: i for i, g in enumerate(GROUNDING_ORDER)}
CLAIM_STATUSES = frozenset({"active", "amended", "retracted"})
CLAIM_VERDICTS = frozenset({"supported", "qualifier_drifted", "partial_evidence", "unsupported"})
OUTLINE_FLAGS = frozenset({"ok", "missing_bridge", "redundant", "misplaced", "multi_job"})
EVIDENCE_KINDS = frozenset({"table", "figure", "theorem", "experiment", "citation", "ablation", "other"})
MAX_VOICE_ANCHORS = 6
_STOP_WORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "over", "under", "using", "based",
        "method", "model", "models", "paper", "approach", "learning", "neural", "network", "networks",
        "data", "results", "show", "shows", "across", "without", "towards", "via", "our", "are", "was",
    }
)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
_TITLE_RE = re.compile(r"\\title(?:\[[^\]]*\])?\{([^}]{4,240})\}", re.S)

FORMATIVE_REVIEW_CLAUSE = (
    "AAAI-26 NO-SCORE FORMATIVE DIAGNOSTIC MODE (ANTI-PAPER-LAUNDERING):\n"
    "- Do NOT output numerical acceptance scores or 1-6 ratings (`score_6: null`, `subscores: {}`). "
    "Evaluate strictly via claim-evidence coverage, qualifier preservation, prior-art contrast, and concrete Major/Minor blockers.\n"
    "- ANTI-LAUNDERING RULE: Fluent, polished prose NEVER compensates for missing controls, unverified constants, "
    "broken causal bridges, or dropped scope qualifiers. Check every central claim against its cited table/proof.\n"
    "- Emit `claim_evidence_matrix`: list EVERY load-bearing claim from Abstract/Intro/Method/Experiments/Conclusion "
    "with `{claim_id, location, proposition, qualifiers, evidence_ref, grounding (G0-G4), verdict "
    "(supported|qualifier_drifted|partial_evidence|unsupported), note}`.\n"
)


def _norm_grounding(raw: Any, default: str = "G2") -> str:
    s = str(raw or "").strip().upper()
    return s if s in GROUNDING_RANK else default


def _norm_qualifiers(raw: Any) -> dict[str, str]:
    d = raw if isinstance(raw, dict) else {}
    return {
        "scope": str(d.get("scope") or "").strip(),
        "quantity": str(d.get("quantity") or "").strip(),
        "comparison_baseline": str(d.get("comparison_baseline") or "").strip(),
        "condition": str(d.get("condition") or "").strip(),
    }


def add_claim(
    target: Path | None,
    *,
    proposition: str,
    scope: str = "",
    quantity: str = "",
    comparison_baseline: str = "",
    condition: str = "",
    evidence_ref: str = "",
    evidence_kind: str = "experiment",
    grounding: str = "G2",
    required_patterns: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Append an immutable Freeze-the-Claim contract (`CLM-NNN`) to `.rds/issue_ledger.json`."""
    prop = str(proposition or "").strip()
    if not prop:
        raise ValueError("Claim proposition must not be empty")
    g_lvl = str(grounding or "G2").strip().upper()
    if g_lvl not in GROUNDING_RANK:
        raise ValueError(f"Invalid grounding level {grounding!r}; expected one of {GROUNDING_ORDER}")
    ek = str(evidence_kind or "experiment").strip().lower()
    if ek not in EVIDENCE_KINDS:
        ek = "other"
    req = rds_issue_ledger._validate_patterns(required_patterns)

    ledger, lpath, _ = rds_issue_ledger.load_ledger(target)
    claims = ledger.setdefault("claims", [])
    now = rds_issue_ledger._utc_now()
    item: dict[str, Any] = {
        "id": rds_issue_ledger._next_id(claims, "CLM"),
        "proposition": prop,
        "qualifiers": {
            "scope": str(scope or "").strip(),
            "quantity": str(quantity or "").strip(),
            "comparison_baseline": str(comparison_baseline or "").strip(),
            "condition": str(condition or "").strip(),
        },
        "evidence_ref": str(evidence_ref or "").strip(),
        "evidence_kind": ek,
        "grounding": g_lvl,
        "required_patterns": req,
        "status": "active",
        "created_at": now,
        "updated_at": now,
        "amendments": [],
    }
    claims.append(item)
    rds_issue_ledger.save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "claim": item}


def amend_claim(
    target: Path | None,
    claim_id: str,
    *,
    reason: str,
    proposition: str | None = None,
    scope: str | None = None,
    quantity: str | None = None,
    comparison_baseline: str | None = None,
    condition: str | None = None,
    evidence_ref: str | None = None,
    grounding: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Record an explicit, auditable amendment diff to a frozen claim (never silently mutates qualifiers)."""
    why = str(reason or "").strip()
    if not why:
        raise ValueError("Claim amendment requires a non-empty --reason")
    ledger, lpath, existed = rds_issue_ledger.load_ledger(target)
    if not existed:
        raise ValueError(f"No issue ledger found at {lpath}")
    want = str(claim_id or "").strip().upper()
    claims = ledger.setdefault("claims", [])
    hit = next((c for c in claims if str(c.get("id") or "").upper() == want), None)
    if hit is None:
        raise ValueError(f"Unknown claim ID {claim_id!r} in {lpath}")

    diff: dict[str, dict[str, str]] = {}
    if proposition is not None and proposition.strip() and proposition.strip() != hit.get("proposition"):
        diff["proposition"] = {"old": str(hit.get("proposition") or ""), "new": proposition.strip()}
        hit["proposition"] = proposition.strip()
    quals = _norm_qualifiers(hit.get("qualifiers"))
    for k, val in (
        ("scope", scope),
        ("quantity", quantity),
        ("comparison_baseline", comparison_baseline),
        ("condition", condition),
    ):
        if val is not None and val.strip() != quals.get(k, ""):
            diff[f"qualifiers.{k}"] = {"old": quals.get(k, ""), "new": val.strip()}
            quals[k] = val.strip()
    hit["qualifiers"] = quals
    if evidence_ref is not None and evidence_ref.strip() != str(hit.get("evidence_ref") or ""):
        diff["evidence_ref"] = {"old": str(hit.get("evidence_ref") or ""), "new": evidence_ref.strip()}
        hit["evidence_ref"] = evidence_ref.strip()
    if grounding is not None:
        g_lvl = grounding.strip().upper()
        if g_lvl not in GROUNDING_RANK:
            raise ValueError(f"Invalid grounding level {grounding!r}; expected one of {GROUNDING_ORDER}")
        if g_lvl != hit.get("grounding"):
            diff["grounding"] = {"old": str(hit.get("grounding") or "G0"), "new": g_lvl}
            hit["grounding"] = g_lvl
    if status is not None:
        st = status.strip().lower()
        if st not in CLAIM_STATUSES:
            raise ValueError(f"Invalid claim status {status!r}; expected one of {sorted(CLAIM_STATUSES)}")
        if st != hit.get("status"):
            diff["status"] = {"old": str(hit.get("status") or "active"), "new": st}
            hit["status"] = st
    elif diff and hit.get("status") == "active":
        hit["status"] = "amended"

    now = rds_issue_ledger._utc_now()
    hit["updated_at"] = now
    hit.setdefault("amendments", []).append({"at": now, "reason": why[:200], "diff": diff})
    rds_issue_ledger.save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "claim": hit}


def add_voice_anchor(
    target: Path | None,
    *,
    before: str,
    after: str,
    note: str = "",
    scope: str = "global",
) -> dict[str, Any]:
    """Store an approved author rewrite anchor (`Before -> Approved After`) inside `.rds/issue_ledger.json`."""
    b_txt = str(before or "").strip()
    a_txt = str(after or "").strip()
    if not b_txt or not a_txt:
        raise ValueError("Voice anchor requires both non-empty --before and --after text")
    ledger, lpath, _ = rds_issue_ledger.load_ledger(target)
    anchors = ledger.setdefault("voice_anchors", [])
    now = rds_issue_ledger._utc_now()
    item = {
        "id": rds_issue_ledger._next_id(anchors, "VA"),
        "scope": str(scope or "global").strip() or "global",
        "before": b_txt[:360],
        "after": a_txt[:360],
        "note": str(note or "").strip()[:180],
        "created_at": now,
    }
    anchors.append(item)
    if len(anchors) > MAX_VOICE_ANCHORS:
        ledger["voice_anchors"] = anchors[-MAX_VOICE_ANCHORS:]
    rds_issue_ledger.save_ledger_atomic(lpath, ledger)
    return {"ok": True, "created": True, "path": str(lpath), "voice_anchor": item}


def check_claims_deterministic(ledger: dict[str, Any], text: str, norm_text: str) -> tuple[int, list[dict[str, Any]]]:
    """Check required regex patterns of active/amended claims at 0 tokens."""
    checked = 0
    breaches: list[dict[str, Any]] = []
    for clm in ledger.get("claims") or []:
        if not isinstance(clm, dict) or clm.get("status") == "retracted":
            continue
        req = clm.get("required_patterns") or []
        if not req:
            continue
        checked += 1
        hits = rds_issue_ledger._check_patterns_on_text(text, norm_text, required_patterns=req)
        if hits:
            breaches.append(
                {
                    "id": str(clm.get("id") or "?"),
                    "proposition": str(clm.get("proposition") or "")[:140],
                    "hits": hits,
                }
            )
    return checked, breaches


def format_claims_and_voice_for_brief(ledger: dict[str, Any]) -> str:
    """Format frozen claims + author voice anchors for `rds brief --paper`."""
    claims = [c for c in (ledger.get("claims") or []) if isinstance(c, dict) and c.get("status") != "retracted"]
    anchors = [v for v in (ledger.get("voice_anchors") or []) if isinstance(v, dict)]
    lines: list[str] = []
    if claims:
        lines.append(f"### Frozen Claim-Evidence Contracts ({len(claims)} — DO NOT DRIFT QUALIFIERS OR DROP GROUNDING)")
        for c in claims[:20]:
            q = _norm_qualifiers(c.get("qualifiers"))
            q_parts = [f"{k}={v}" for k, v in q.items() if v]
            q_s = f" | Qualifiers: {', '.join(q_parts)}" if q_parts else ""
            ev_s = f" | Evidence: {c.get('evidence_ref') or 'unset'} [{c.get('grounding', 'G2')}]"
            lines.append(f"- **{c['id']}**: {c.get('proposition', '')}{q_s}{ev_s}")
    if anchors:
        lines.append(f"### Author Voice & Framing Anchors ({len(anchors)} — EMULATE THIS REGISTER)")
        for v in anchors[-MAX_VOICE_ANCHORS:]:
            note_s = f" ({v['note']})" if v.get("note") else ""
            lines.append(f"- **{v['id']}** [{v.get('scope', 'global')}]{note_s}:")
            lines.append(f'  - Avoid : "{v.get("before", "")}"')
            lines.append(f'  - Prefer: "{v.get("after", "")}"')
    return "\n".join(lines) + ("\n" if lines else "")


def select_claims_for_prompt(
    ledger: dict[str, Any], *, max_claims: int = 30, max_chars: int = 5_000
) -> tuple[str, list[str]]:
    """Build mandatory Freeze-the-Claim prompt block and exact included `CLM-NNN` IDs without mid-line slicing."""
    claims = [c for c in (ledger.get("claims") or []) if isinstance(c, dict) and c.get("status") != "retracted"]
    if not claims:
        return "", []
    header = [
        "--- FROZEN CLAIM-EVIDENCE CONTRACTS (CHECK EVERY ID FOR VERIFICATION-TARGET DRIFT) ---",
        "Verify EVERY active `CLM-NNN` below in `claim_evidence_matrix`. Flag `qualifier_drifted` if any "
        "scope/quantity/baseline/condition qualifier was silently dropped or weakened, or if evidence grounding "
        "fell below the recorded floor (`G0 < G1 < G2 < G3 < G4`).",
    ]
    footer = "--- END FROZEN CLAIMS ---"
    lines = list(header)
    cur_len = sum(len(x) + 1 for x in lines) + len(footer)
    included_ids: list[str] = []
    for c in claims[:max_claims]:
        q = _norm_qualifiers(c.get("qualifiers"))
        q_s = ", ".join(f"{k}={v}" for k, v in q.items() if v) or "none"
        line = (
            f"  - {c['id']} [floor={c.get('grounding', 'G2')} ev={c.get('evidence_ref') or 'unset'} | "
            f"qualifiers: {q_s}]: {str(c.get('proposition') or '')[:160]}"
        )
        if cur_len + len(line) + 1 > max_chars:
            break
        lines.append(line)
        cur_len += len(line) + 1
        included_ids.append(str(c["id"]))
    lines.append(footer)
    return "\n".join(lines), included_ids


def format_claims_for_prompt(ledger: dict[str, Any]) -> str:
    """Format mandatory Freeze-the-Claim verification block for outline/reader/review prompts."""
    return select_claims_for_prompt(ledger)[0]


def _extract_query_terms(manuscript_text: str, *, max_terms: int = 10) -> tuple[str, list[str]]:
    m = _TITLE_RE.search(manuscript_text or "")
    title = re.sub(r"\s+", " ", re.sub(r"\\[a-zA-Z]+\{([^}]*)\}", r"\1", m.group(1))).strip() if m else ""
    sample = f"{title} {(manuscript_text or '')[:3500]}"
    counts: dict[str, int] = {}
    for tok in _WORD_RE.findall(sample):
        low = tok.lower()
        if low in _STOP_WORDS or len(low) < 4:
            continue
        counts[low] = counts.get(low, 0) + (3 if low in title.lower() else 1)
    top = [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:max_terms]]
    return title, top


def build_prior_art_dossier(
    target: Path,
    manuscript_text: str,
    *,
    max_items: int = 6,
    live_arxiv: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Pull up to `max_items` relevant published prior-art cards from local `rds_frontier` (optional live arXiv)."""
    resolved = target.expanduser().resolve()
    pdir = resolved if resolved.is_dir() else resolved.parent
    ws = rds_workspace.discover_workspace(pdir)
    proj = Path(ws["project_root"]).resolve() if ws.get("project_root") else pdir

    title, terms = _extract_query_terms(manuscript_text)
    if not terms:
        return [], ""
    query_str = " ".join(terms[:6])

    entries: list[dict[str, Any]] = []
    seen_entry_keys: set[str] = set()
    for root_cand in dict.fromkeys((pdir, pdir.parent, proj)):
        for row in rds_frontier.load_frontier(root_cand):
            ek = rds_frontier.normalize_paper_id(str(row.get("id") or row.get("title") or ""))
            if ek and ek not in seen_entry_keys:
                seen_entry_keys.add(ek)
                entries.append(row)
    scored: list[tuple[int, dict[str, Any]]] = []
    for row in entries:
        blob = f"{row.get('title', '')} {row.get('finding', '')} {row.get('mechanism', '')} {row.get('tags', '')}"
        sc = rds_frontier._score_tokens(query_str, blob)
        if sc > 0:
            scored.append((sc, row))
    scored.sort(key=lambda x: (x[0], str(x[1].get("date") or ""), str(x[1].get("title") or "")), reverse=True)
    picks: list[dict[str, Any]] = [
        {
            "id": str(r.get("id") or ""),
            "title": str(r.get("title") or "").strip()[:140],
            "date": str(r.get("date") or ""),
            "finding": str(r.get("finding") or r.get("mechanism") or "").strip()[:220],
            "source": "frontier_local",
        }
        for _, r in scored[:max_items]
    ]

    if live_arxiv and len(picks) < max_items:
        seen_ids = {rds_frontier.normalize_paper_id(p["id"] or p["title"]) for p in picks}
        try:
            fetched = rds_frontier.fetch_arxiv_recent(title or query_str, days=365, max_results=max_items, timeout=12)
        except Exception:
            fetched = []
        for fr in fetched:
            key = rds_frontier.normalize_paper_id(str(fr.get("id") or fr.get("title") or ""))
            if not key or key in seen_ids:
                continue
            seen_ids.add(key)
            picks.append(
                {
                    "id": str(fr.get("id") or ""),
                    "title": str(fr.get("title") or "").strip()[:140],
                    "date": str(fr.get("date") or ""),
                    "finding": str(fr.get("summary") or fr.get("finding") or "").strip()[:220],
                    "source": "arxiv_live",
                }
            )
            if len(picks) >= max_items:
                break

    if not picks:
        return [], ""
    lines = [
        "--- GROUNDED PRIOR-ART DOSSIER (EXTERNAL PUBLISHED WORK ONLY) ---",
        "Use these verified published papers to check baseline fairness, novelty framing, and field conventions "
        "(do NOT fabricate unseen field norms; flag strawman baselines if a cited prior already uses a stronger setup):",
    ]
    for p in picks:
        dt_s = f" ({p['date'][:10]})" if p.get("date") else ""
        id_s = f"[{p['id']}] " if p.get("id") else ""
        lines.append(f"  - {id_s}{p['title']}{dt_s}: {p['finding']}")
    lines.append("--- END PRIOR-ART DOSSIER ---")
    return picks, "\n".join(lines)[:3_500]


def reconcile_claims_with_ledger(
    target: Path,
    *,
    claim_rows: list[dict[str, Any]],
    main_text: str,
    audited_claim_ids: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Fail-closed reconciliation of `claim_evidence_matrix` against frozen `CLM-NNN` contracts."""
    ledger, lpath, existed = rds_issue_ledger.load_ledger(target)
    active_claims = [c for c in (ledger.get("claims") or []) if isinstance(c, dict) and c.get("status") != "retracted"]
    det_checked, det_breaches = check_claims_deterministic(ledger, main_text, rds_issue_ledger._norm_ws(main_text))
    det_breach_ids = {b["id"].upper() for b in det_breaches}

    row_by_id: dict[str, dict[str, Any]] = {}
    for row in claim_rows:
        if isinstance(row, dict) and row.get("claim_id"):
            row_by_id[str(row["claim_id"]).strip().upper()] = row

    if audited_claim_ids is not None:
        expected_ids = {str(cid).strip().upper() for cid in audited_claim_ids}
    else:
        _, prompt_ids = select_claims_for_prompt(ledger)
        expected_ids = {cid.strip().upper() for cid in prompt_ids}

    missing_claim_ids: list[str] = []
    omitted_claim_ids: list[str] = []
    drifted_claim_ids: list[str] = []
    grounding_downgrades: list[dict[str, str]] = []

    for clm in active_claims:
        cid = str(clm["id"]).strip().upper()
        obs = row_by_id.get(cid)
        if obs is None:
            if cid in expected_ids:
                missing_claim_ids.append(str(clm["id"]))
            else:
                omitted_claim_ids.append(str(clm["id"]))
                if cid in det_breach_ids:
                    drifted_claim_ids.append(str(clm["id"]))
            continue
        obs_v = str(obs.get("verdict") or "").strip().lower()
        floor_g = _norm_grounding(clm.get("grounding"), "G2")
        obs_g = _norm_grounding(obs.get("grounding"), "G0")
        dropped_g = GROUNDING_RANK[obs_g] < GROUNDING_RANK[floor_g]
        if dropped_g:
            grounding_downgrades.append({"id": str(clm["id"]), "floor": floor_g, "observed": obs_g})
        if obs_v in ("qualifier_drifted", "unsupported", "partial_evidence") or dropped_g or cid in det_breach_ids:
            drifted_claim_ids.append(str(clm["id"]))

    unsupported_claims = [
        {
            "claim_id": str(r.get("claim_id") or "?"),
            "location": str(r.get("location") or "?"),
            "verdict": str(r.get("verdict") or ""),
            "grounding": str(r.get("grounding") or "G0"),
            "proposition": str(r.get("proposition") or "")[:140],
        }
        for r in claim_rows
        if isinstance(r, dict)
        and (
            str(r.get("verdict") or "").lower() in ("unsupported", "qualifier_drifted")
            or _norm_grounding(r.get("grounding"), "G0") == "G0"
        )
    ]

    complete = len(missing_claim_ids) == 0
    ok = complete and len(drifted_claim_ids) == 0 and len(det_breaches) == 0
    return {
        "ok": ok,
        "complete": complete,
        "ledger_exists": existed,
        "ledger_path": str(lpath),
        "audited_claims": len(active_claims) - len(omitted_claim_ids),
        "total_active_claims": len(active_claims),
        "omitted_claim_ids": omitted_claim_ids,
        "det_checked_claims": det_checked,
        "det_claim_breaches": det_breaches,
        "missing_claim_ids": missing_claim_ids,
        "drifted_claim_ids": drifted_claim_ids,
        "grounding_downgrades": grounding_downgrades,
        "unsupported_claims": unsupported_claims,
    }


def run_outline_impl(
    rp_mod: Any,
    target: Path,
    *,
    out_dir: Path,
    model: str = "",
    effort: str = "high",
    focus: str = "",
    pdf_path: Path | None = None,
    timeout: int = rds_profile.DEFAULT_EXEC_TIMEOUT,
    idle_timeout: Any = rds_profile.rds_exec.UNSET_IDLE_TIMEOUT,
    runner=None,
    dry_run: bool = False,
    single_file: bool = False,
    with_prior_art: bool = True,
    live_prior_art: bool = False,
    with_front_read: bool = True,
    with_challenge: bool = True,
) -> dict[str, Any]:
    """Run 30-second Reverse Outline + Freeze-the-Claim Matrix + parallel Zero-Lookahead Pages 1-2 Cold-Read."""
    import rds_paper_reader  # local import to avoid cycle

    out_dir.mkdir(parents=True, exist_ok=True)
    target = rp_mod.resolve_paper_root_target(target, single_file=single_file)
    eff_model = (
        rp_mod.rds_profile.role_model(model, skill="paper-write")
        if model
        else (
            rp_mod.rds_profile.role_model("cross-family-reviewer", skill="paper-write")
            or rp_mod.rds_profile.role_model("independent-reviewer", skill="paper-write")
        )
    )
    ledger_obj, ledger_text = rds_issue_ledger.load_ledger_prompt_context(target)
    has_claims_in_ledger = bool(ledger_text and "FROZEN CLAIM-EVIDENCE CONTRACTS" in ledger_text)
    claims_text = "" if has_claims_in_ledger else (format_claims_for_prompt(ledger_obj) if ledger_obj else "")

    with rp_mod.rds_profile.isolated_temp_dir("rds_iso_outline_") as iso_dir:
        mb = rp_mod.prepare_blank_bundle(
            target, out_dir=iso_dir, pdf_path=pdf_path, dpi=120, allow_blueprint=False, single_file=single_file
        )
        man_sha, srcs = str(mb["manuscript_sha256"]), list(mb["source_files"])
        full_text = Path(mb["manuscript_file"]).read_text(encoding="utf-8", errors="replace")
        main_text = rds_paper_reader.slice_main_body(full_text, max_chars=180_000)
        front_text = rds_paper_front_read.slice_front_only(main_text)
        pa_items, pa_text = (
            build_prior_art_dossier(target, main_text, live_arxiv=live_prior_art) if with_prior_art else ([], "")
        )
        if pa_text:
            (iso_dir / "prior_art_dossier.md").write_text(pa_text + "\n", encoding="utf-8")
        prompt = build_outline_prompt(
            main_text, ledger_text=ledger_text, claims_text=claims_text, prior_art_text=pa_text, focus=focus
        )
        base = {
            "mode": "outline",
            "isolated_cwd": True,
            "resolved_target": str(target),
            "manuscript_sha": man_sha,
            "model": eff_model,
            "sources": srcs,
            "prior_art_count": len(pa_items),
            "prior_art": pa_items,
            "claims_loaded": bool(claims_text or has_claims_in_ledger),
            "front_read_enabled": bool(with_front_read),
            "challenge_enabled": bool(with_front_read and with_challenge),
        }
        if dry_run:
            front_p = rds_paper_front_read.build_front_read_prompt(front_text, focus=focus) if with_front_read else ""
            res = {
                **base,
                "dry_run": True,
                "ok": True,
                "complete": True,
                "prompt_chars": len(prompt),
                "front_prompt_chars": len(front_p),
                "reverse_outline": [],
                "claim_evidence_matrix": [],
                "flagged_paragraphs": 0,
                "drifted_claim_count": 0,
                "unsupported_claim_count": 0,
                "front_blocking_count": 0,
                "front_eviction_count": 0,
            }
            (out_dir / "outline_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return res

        front_res: dict[str, Any] = {}
        if with_front_read:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fut_o = pool.submit(
                    rp_mod._call_reviewer_json,
                    prompt,
                    cwd=iso_dir,
                    model=eff_model,
                    effort=effort,
                    out_file=out_dir / "outline_raw.json",
                    timeout=timeout,
                    idle_timeout=idle_timeout,
                    runner=runner,
                )
                fut_f = pool.submit(
                    rds_paper_front_read.run_front_read_call,
                    rp_mod,
                    front_text,
                    iso_dir=iso_dir,
                    out_dir=out_dir,
                    model=eff_model,
                    effort=effort,
                    focus=focus,
                    timeout=timeout,
                    idle_timeout=idle_timeout,
                    runner=runner,
                    full_text=main_text,
                    enable_challenge=with_challenge,
                )
                ok, parsed, raw, actual_mdl, diag = fut_o.result()
                front_res = fut_f.result()
        else:
            ok, parsed, raw, actual_mdl, diag = rp_mod._call_reviewer_json(
                prompt,
                cwd=iso_dir,
                model=eff_model,
                effort=effort,
                out_file=out_dir / "outline_raw.json",
                timeout=timeout,
                idle_timeout=idle_timeout,
                runner=runner,
            )
        vok, clean, verr = (
            validate_outline_payload(parsed) if ok else (False, {}, diag or (raw or "outline call failed")[:240])
        )

    if not (ok and vok):
        res = {
            **base,
            "ok": False,
            "complete": False,
            "model_used": actual_mdl,
            "error": verr,
            "verdict": {},
            "reverse_outline": [],
            "claim_evidence_matrix": [],
            "flagged_paragraphs": 0,
            "drifted_claim_count": 0,
            "unsupported_claim_count": 0,
            "front_read": front_res,
        "prior_art": pa_items[:6],
            "front_blocking_count": int(front_res.get("blocking_count") or 0),
            "front_eviction_count": int(front_res.get("eviction_count") or 0),
        }
        res["stanford_report"] = str(rds_stanford_review.write_stanford_report(res, out_dir, raw_text=main_text))
        (out_dir / "outline_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return res

    claim_audit = reconcile_claims_with_ledger(target, claim_rows=clean["claim_evidence_matrix"], main_text=main_text)
    det_chk = rds_issue_ledger.check_ledger_deterministic(target, main_text=main_text)
    ro = clean["reverse_outline"]
    flagged = [r for r in ro if r.get("flag") != "ok"]
    f_blk = int(front_res.get("blocking_count") or 0)
    f_ev = int(front_res.get("eviction_count") or 0)
    f_zip_high = str((front_res.get("verdict") or {}).get("zip_archive_risk") or "low") == "high"
    front_complete = (not with_front_read) or bool(front_res.get("ok"))
    front_ok = front_complete and f_blk == 0 and not f_zip_high
    complete = bool(claim_audit["complete"] and front_complete)
    overall_ok = bool(complete and claim_audit["ok"] and det_chk["clean_for_regression"] and front_ok)
    res = {
        **base,
        "ok": overall_ok,
        "complete": complete,
        "model_used": actual_mdl,
        "verdict": clean["verdict"],
        "reverse_outline": ro,
        "claim_evidence_matrix": clean["claim_evidence_matrix"],
        "flagged_paragraphs": len(flagged),
        "drifted_claim_count": len(claim_audit["drifted_claim_ids"]),
        "unsupported_claim_count": len(claim_audit["unsupported_claims"]),
        "lock_breach_count": len(det_chk["lock_breaches"]),
        "front_read": front_res,
        "prior_art": pa_items[:6],
        "front_blocking_count": f_blk,
        "front_eviction_count": f_ev,
        "claim_audit": claim_audit,
        "deterministic_check": det_chk,
    }
    res["stanford_report"] = str(rds_stanford_review.write_stanford_report(res, out_dir, raw_text=main_text))
    (out_dir / "outline_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def prepare_review_context(
    target: Path,
    text: str,
    *,
    iso_dir: Path,
    with_prior_art: bool = True,
    live_prior_art: bool = False,
) -> tuple[list[dict[str, Any]], str, dict[str, Any], str]:
    """Build optional Prior-Art Dossier + load Frozen Claims context for isolated review sandboxes."""
    pa_items, pa_text = build_prior_art_dossier(target, text, live_arxiv=live_prior_art) if with_prior_art else ([], "")
    if pa_text:
        (iso_dir / "prior_art_dossier.md").write_text(pa_text + "\n", encoding="utf-8")
    ledger_obj, _, _ = rds_issue_ledger.load_ledger(target)
    return pa_items, pa_text, ledger_obj, format_claims_for_prompt(ledger_obj)


def _require_obj(raw: Any, label: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"Each {label} entry must be a JSON object")
    return raw


def ingest_batch(target: Path | None, payload: Any) -> dict[str, Any]:
    """Atomically ingest a single-shot AI turn batch (locks/issues/claims/amendments/voice_anchors/marks)."""
    if not isinstance(payload, dict):
        raise ValueError("Ingest payload must be a JSON object")
    sections = ("locks", "issues", "claims", "amendments", "voice_anchors", "marks")
    unknown = sorted(set(payload.keys()) - set(sections))
    if unknown:
        raise ValueError(f"Unknown ingest key(s): {', '.join(unknown)}")
    for k in sections:
        if k in payload and not isinstance(payload[k], list):
            raise ValueError(f"Ingest field `{k}` must be a list")
    if not any(payload.get(k) for k in sections):
        raise ValueError("Ingest payload contains no entries")

    orig_ledger, lpath, _ = rds_issue_ledger.load_ledger(target)
    ledger = copy.deepcopy(orig_ledger)
    for k in ("locks", "issues", "claims", "voice_anchors"):
        ledger.setdefault(k, [])
    now, nw, vp = rds_issue_ledger._utc_now(), rds_issue_ledger._norm_ws, rds_issue_ledger._validate_patterns
    added: dict[str, list[str]] = {"locks": [], "issues": [], "claims": [], "voice_anchors": []}
    updated: dict[str, list[str]] = {"issues": [], "amendments": [], "marks": []}
    skipped = 0

    for raw in payload.get("locks") or []:
        r = _require_obj(raw, "lock")
        rule, exact = str(r.get("rule") or "").strip(), str(r.get("exact") or "").strip()
        t_kind = str(r.get("target") or "other").strip().lower()
        if not rule or t_kind not in rds_issue_ledger.LOCK_TARGETS:
            raise ValueError(f"Lock entry requires non-empty `rule` and valid `target` (got {t_kind!r})")
        forb = vp(r.get("forbidden_patterns") or r.get("forbid") or [])
        req = vp(r.get("required_patterns") or r.get("require") or [])
        is_dup = any(
            lk.get("active", True) and lk.get("target") == t_kind
            and nw(str(lk.get("rule") or "")) == nw(rule) and nw(str(lk.get("exact") or "")) == nw(exact)
            for lk in ledger["locks"]
        )
        if is_dup:
            skipped += 1
            continue
        lid = rds_issue_ledger._next_id(ledger["locks"], "LOCK")
        ledger["locks"].append({
            "id": lid, "target": t_kind, "rule": rule, "exact": exact, "forbidden_patterns": forb,
            "required_patterns": req, "source": str(r.get("source") or "human").strip().lower(),
            "active": True, "created_at": now, "updated_at": now,
            "history": [{"at": now, "event": "locked", "note": rule[:180]}],
        })
        added["locks"].append(lid)

    for raw in payload.get("issues") or []:
        r = _require_obj(raw, "issue")
        summary = str(r.get("summary") or "").strip()
        if not summary:
            raise ValueError("Issue entry requires non-empty `summary`")
        kind = k if (k := str(r.get("kind") or "other").strip().lower()) in rds_issue_ledger.ISSUE_KINDS else "other"
        src = s if (s := str(r.get("source") or "human").strip().lower()) in rds_issue_ledger.ISSUE_SOURCES else "human"
        forb = vp(r.get("forbidden_patterns") or r.get("forbid") or [])
        req = vp(r.get("required_patterns") or r.get("require") or [])
        fkey = rds_issue_ledger._slug_key(str(r.get("family_key") or r.get("family") or ""))
        rule = str(r.get("rule") or "").strip()
        hit = next(
            (e for e in ledger["issues"] if fkey and rds_issue_ledger._slug_key(str(e.get("family_key") or "")) == fkey and e.get("status") != "wontfix"),
            None,
        )
        if hit is not None:
            hit["updated_at"], hit["rule"] = now, hit.get("rule") or rule
            hit["forbidden_patterns"] = vp(list(hit.get("forbidden_patterns") or []) + forb)
            hit["required_patterns"] = vp(list(hit.get("required_patterns") or []) + req)
            if hit.get("status") in rds_issue_ledger._CLOSED_STATUSES:
                hit["status"], hit["recurrence_count"] = "regressed", int(hit.get("recurrence_count") or 0) + 1
                hit.setdefault("history", []).append({"at": now, "status": "regressed", "source": src, "note": summary[:180]})
            updated["issues"].append(str(hit["id"]))
            continue
        if any(nw(str(e.get("summary") or "")).lower() == nw(summary).lower() and e.get("status") != "wontfix" for e in ledger["issues"]):
            skipped += 1
            continue
        iid = rds_issue_ledger._next_id(ledger["issues"], "ISS")
        ledger["issues"].append({
            "id": iid, "family_key": fkey, "source": src, "kind": kind, "scope": str(r.get("scope") or "global").strip() or "global",
            "summary": summary, "rule": rule, "status": "open", "recurrence_count": 0, "forbidden_patterns": forb, "required_patterns": req,
            "first_seen_sha": "", "last_seen_sha": "", "created_at": now, "updated_at": now,
            "history": [{"at": now, "status": "open", "source": src, "note": summary[:180]}],
        })
        added["issues"].append(iid)

    for raw in payload.get("claims") or []:
        r = _require_obj(raw, "claim")
        prop = str(r.get("proposition") or r.get("prop") or "").strip()
        g_lvl = str(r.get("grounding") or "G2").strip().upper()
        if not prop or g_lvl not in GROUNDING_RANK:
            raise ValueError(f"Claim requires non-empty `proposition` and valid `grounding` (got {g_lvl!r})")
        req = vp(r.get("required_patterns") or r.get("require") or [])
        if any(c.get("status") != "retracted" and nw(str(c.get("proposition") or "")).lower() == nw(prop).lower() for c in ledger["claims"]):
            skipped += 1
            continue
        q_in = r.get("qualifiers") if isinstance(r.get("qualifiers"), dict) else r
        ek = e if (e := str(r.get("evidence_kind") or "experiment").strip().lower()) in EVIDENCE_KINDS else "other"
        cid = rds_issue_ledger._next_id(ledger["claims"], "CLM")
        ledger["claims"].append({
            "id": cid, "proposition": prop,
            "qualifiers": {
                "scope": str(q_in.get("scope") or "").strip(), "quantity": str(q_in.get("quantity") or "").strip(),
                "comparison_baseline": str(q_in.get("comparison_baseline") or q_in.get("baseline") or "").strip(),
                "condition": str(q_in.get("condition") or "").strip(),
            },
            "evidence_ref": str(r.get("evidence_ref") or r.get("evidence") or "").strip(),
            "evidence_kind": ek, "grounding": g_lvl, "required_patterns": req,
            "status": "active", "created_at": now, "updated_at": now, "amendments": [],
        })
        added["claims"].append(cid)

    for raw in payload.get("amendments") or []:
        r = _require_obj(raw, "amendment")
        cid, why = str(r.get("id") or "").strip().upper(), str(r.get("reason") or "").strip()
        if not cid or not why:
            raise ValueError("Amendment entry requires non-empty `id` and `reason`")
        hit = next((c for c in ledger["claims"] if str(c.get("id") or "").upper() == cid), None)
        if hit is None:
            raise ValueError(f"Unknown claim ID {cid!r} in amendments")
        diff: dict[str, dict[str, str]] = {}
        new_prop = r.get("proposition") or r.get("prop")
        if new_prop is not None and str(new_prop).strip() and str(new_prop).strip() != hit.get("proposition"):
            diff["proposition"] = {"old": str(hit.get("proposition") or ""), "new": str(new_prop).strip()}
            hit["proposition"] = str(new_prop).strip()
        quals = _norm_qualifiers(hit.get("qualifiers"))
        for k, alias in (("scope", "scope"), ("quantity", "quantity"), ("comparison_baseline", "baseline"), ("condition", "condition")):
            val = r.get(k) if k in r else r.get(alias)
            if val is not None and str(val).strip() != quals.get(k, ""):
                diff[f"qualifiers.{k}"] = {"old": quals.get(k, ""), "new": str(val).strip()}
                quals[k] = str(val).strip()
        hit["qualifiers"] = quals
        ev_new = r.get("evidence_ref") if "evidence_ref" in r else r.get("evidence")
        if ev_new is not None and str(ev_new).strip() != str(hit.get("evidence_ref") or ""):
            diff["evidence_ref"] = {"old": str(hit.get("evidence_ref") or ""), "new": str(ev_new).strip()}
            hit["evidence_ref"] = str(ev_new).strip()
        if r.get("grounding") is not None:
            g_lvl = str(r["grounding"]).strip().upper()
            if g_lvl not in GROUNDING_RANK:
                raise ValueError(f"Invalid grounding level {g_lvl!r}")
            if g_lvl != hit.get("grounding"):
                diff["grounding"], hit["grounding"] = {"old": str(hit.get("grounding") or "G0"), "new": g_lvl}, g_lvl
        if r.get("status") is not None:
            st = str(r["status"]).strip().lower()
            if st not in CLAIM_STATUSES:
                raise ValueError(f"Invalid claim status {st!r}")
            if st != hit.get("status"):
                diff["status"] = {"old": str(hit.get("status") or "active"), "new": st}
                hit["status"] = st
        elif diff and hit.get("status") == "active":
            hit["status"] = "amended"
        hit["updated_at"] = now
        hit.setdefault("amendments", []).append({"at": now, "reason": why[:200], "diff": diff})
        updated["amendments"].append(str(hit["id"]))

    for raw in payload.get("voice_anchors") or []:
        r = _require_obj(raw, "voice_anchor")
        b_txt, a_txt = str(r.get("before") or "").strip(), str(r.get("after") or "").strip()
        if not b_txt or not a_txt:
            raise ValueError("Voice anchor requires non-empty `before` and `after`")
        if any(nw(str(v.get("before") or "")) == nw(b_txt) and nw(str(v.get("after") or "")) == nw(a_txt) for v in ledger["voice_anchors"]):
            skipped += 1
            continue
        vid = rds_issue_ledger._next_id(ledger["voice_anchors"], "VA")
        ledger["voice_anchors"].append({
            "id": vid, "scope": str(r.get("scope") or "global").strip() or "global",
            "before": b_txt[:360], "after": a_txt[:360], "note": str(r.get("note") or "").strip()[:180], "created_at": now,
        })
        added["voice_anchors"].append(vid)
    ledger["voice_anchors"] = ledger["voice_anchors"][-MAX_VOICE_ANCHORS:]

    for raw in payload.get("marks") or []:
        r = _require_obj(raw, "mark")
        iid, st = str(r.get("id") or "").strip().upper(), str(r.get("status") or "").strip().lower()
        if st not in rds_issue_ledger.ISSUE_STATUSES:
            raise ValueError(f"Invalid mark status {st!r}")
        hit = next((it for it in ledger["issues"] if str(it.get("id") or "").upper() == iid), None)
        if hit is None:
            raise ValueError(f"Unknown issue ID {iid!r} in marks")
        prev = str(hit.get("status") or "open")
        hit["status"], hit["updated_at"] = st, now
        if st == "regressed" and prev != "regressed":
            hit["recurrence_count"] = int(hit.get("recurrence_count") or 0) + 1
        hit.setdefault("history", []).append({"at": now, "from": prev, "status": st, "source": "human", "note": str(r.get("note") or "").strip()[:180]})
        updated["marks"].append(str(hit["id"]))

    rds_issue_ledger.save_ledger_atomic(lpath, ledger)
    return {"ok": True, "path": str(lpath), "added": added, "updated": updated, "skipped_duplicates": skipped}


def register_claim_subparsers(sub: Any) -> None:
    """Register `claim-add`, `claim-amend`, `voice-add`, and single-shot `ingest` subparsers on `rds issues`."""
    def _add(name: str, help_txt: str, specs: tuple[tuple[str, dict[str, Any]], ...]) -> None:
        p = sub.add_parser(name, help=help_txt)
        p.add_argument("target", nargs="?", type=Path, default=None)
        for flag, kw in specs:
            p.add_argument(flag, **kw)
        p.add_argument("--json", action="store_true")

    _add("claim-add", "Freeze a core claim with explicit qualifiers & G0-G4 grounding floor.", (
        ("--prop", {"required": True}), ("--scope", {"default": ""}), ("--quantity", {"default": ""}),
        ("--baseline", {"default": ""}), ("--condition", {"default": ""}), ("--evidence", {"default": ""}),
        ("--grounding", {"default": "G2", "choices": list(GROUNDING_ORDER)}), ("--require", {"action": "append", "default": []}),
    ))
    _add("claim-amend", "Explicitly amend a frozen claim with an auditable reason diff.", (
        ("--id", {"required": True, "dest": "claim_id"}), ("--reason", {"required": True}), ("--prop", {"default": None}),
        ("--scope", {"default": None}), ("--quantity", {"default": None}), ("--baseline", {"default": None}),
        ("--condition", {"default": None}), ("--evidence", {"default": None}),
        ("--grounding", {"default": None, "choices": list(GROUNDING_ORDER)}),
        ("--status", {"default": None, "choices": sorted(CLAIM_STATUSES)}),
    ))
    _add("voice-add", "Store an author-approved Before -> After voice/framing anchor.", (
        ("--before", {"required": True}), ("--after", {"required": True}), ("--note", {"default": ""}), ("--scope", {"default": "global"}),
    ))
    _add("ingest", "Single-shot atomic batch ingest for AI agents (stdin or --file JSON).", (
        ("--file", {"type": Path, "default": None, "dest": "batch_file"}),
    ))


def dispatch_claim_subcmd(args: Any, emit_fn: Any) -> int:
    """Execute `claim-add`, `claim-amend`, `voice-add`, or `ingest` CLI subcommand."""
    if args.cmd == "claim-add":
        res = add_claim(
            args.target, proposition=args.prop, scope=args.scope, quantity=args.quantity,
            comparison_baseline=args.baseline, condition=args.condition, evidence_ref=args.evidence,
            grounding=args.grounding, required_patterns=args.require,
        )
        c = res["claim"]
        emit_fn(res, as_json=args.json, plain=f"CLAIM [{c['id']}] ({c['grounding']}): {c['proposition']} -> {res['path']}")
    elif args.cmd == "claim-amend":
        res = amend_claim(
            args.target, args.claim_id, reason=args.reason, proposition=args.prop, scope=args.scope,
            quantity=args.quantity, comparison_baseline=args.baseline, condition=args.condition,
            evidence_ref=args.evidence, grounding=args.grounding, status=args.status,
        )
        c = res["claim"]
        emit_fn(res, as_json=args.json, plain=f"CLAIM [{c['id']}] amended ({c['status']}/{c['grounding']})")
    elif args.cmd == "ingest":
        raw_txt = args.batch_file.read_text(encoding="utf-8-sig") if args.batch_file else sys.stdin.read()
        try:
            obj = json.loads(raw_txt)
        except ValueError as exc:
            raise ValueError(f"Invalid ingest JSON: {exc}") from exc
        res = ingest_batch(args.target, obj)
        a = res["added"]
        msg = (
            f"INGEST [OK] locks=+{len(a['locks'])} issues=+{len(a['issues'])} claims=+{len(a['claims'])} "
            f"voice=+{len(a['voice_anchors'])} skipped={res['skipped_duplicates']} -> {res['path']}"
        )
        emit_fn(res, as_json=args.json, plain=msg)
    else:
        res = add_voice_anchor(args.target, before=args.before, after=args.after, note=args.note, scope=args.scope)
        v = res["voice_anchor"]
        emit_fn(res, as_json=args.json, plain=f"VOICE [{v['id']}] ({v['scope']}) saved -> {res['path']}")
    return 0
