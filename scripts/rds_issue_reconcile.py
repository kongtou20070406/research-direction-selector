"""Deterministic checks, prompt formatting, and Stage 2 reconciliation for `rds_issue_ledger.py`."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_issue_ledger as _il  # noqa: E402


def check_ledger_deterministic(
    target: Path | None = None,
    *,
    main_text: str | None = None,
    include_appendix: bool = False,
    update_on_regression: bool = False,
    manuscript_sha: str = "",
) -> dict[str, Any]:
    """Run 0-token deterministic guard checks for all active locks & non-wontfix issues."""
    ledger, lpath, existed = _il.load_ledger(target)
    if not existed:
        return {
            "ok": True,
            "clean_for_regression": True,
            "ledger_exists": False,
            "path": str(lpath),
            "checked_locks": 0,
            "checked_issues": 0,
            "lock_breaches": [],
            "regressions": [],
            "open_guard_hits": [],
        }

    text = _il.extract_main_manuscript_text(target, include_appendix=include_appendix) if main_text is None else main_text
    norm_text = _il._norm_ws(text)
    lock_breaches: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    open_guard_hits: list[dict[str, Any]] = []
    checked_locks = 0
    checked_issues = 0
    mutated = False
    now = _il._utc_now()

    for lk in ledger["locks"]:
        if not lk.get("active", True):
            continue
        checked_locks += 1
        hits = _il._check_patterns_on_text(
            text,
            norm_text,
            exact=str(lk.get("exact") or ""),
            forbidden_patterns=lk.get("forbidden_patterns") or [],
            required_patterns=lk.get("required_patterns") or [],
        )
        if hits:
            lock_breaches.append({"id": lk["id"], "target": lk.get("target", "other"), "rule": lk.get("rule", ""), "hits": hits})

    for iss in ledger["issues"]:
        st = str(iss.get("status") or "open")
        if st == "wontfix":
            continue
        forb = iss.get("forbidden_patterns") or []
        req = iss.get("required_patterns") or []
        if not forb and not req:
            continue
        checked_issues += 1
        hits = _il._check_patterns_on_text(text, norm_text, forbidden_patterns=forb, required_patterns=req)
        if not hits:
            continue
        entry = {"id": iss["id"], "status": st, "summary": iss.get("summary", ""), "hits": hits}
        if st in _il._CLOSED_STATUSES:
            regressions.append(entry)
            if update_on_regression:
                iss["status"] = "regressed"
                iss["recurrence_count"] = int(iss.get("recurrence_count") or 0) + 1
                iss["updated_at"] = now
                if manuscript_sha:
                    iss["last_seen_sha"] = manuscript_sha
                iss.setdefault("history", []).append(
                    {"at": now, "from": st, "status": "regressed", "source": "deterministic", "note": hits[0]["pattern"][:120]}
                )
                mutated = True
        else:
            open_guard_hits.append(entry)

    if mutated:
        _il.save_ledger_atomic(lpath, ledger)

    import rds_paper_claims

    checked_claims, claim_breaches = rds_paper_claims.check_claims_deterministic(ledger, text, norm_text)
    clean_reg = len(lock_breaches) == 0 and len(regressions) == 0 and len(claim_breaches) == 0
    return {
        "ok": clean_reg and len(open_guard_hits) == 0,
        "clean_for_regression": clean_reg,
        "ledger_exists": True,
        "path": str(lpath),
        "checked_locks": checked_locks,
        "checked_issues": checked_issues,
        "checked_claims": checked_claims,
        "lock_breaches": lock_breaches,
        "regressions": regressions,
        "claim_breaches": claim_breaches,
        "open_guard_hits": open_guard_hits,
    }


def format_ledger_for_brief(ledger: dict[str, Any]) -> str:
    """Format cumulative locks, open/regressed issues, closed invariants, frozen claims, and voice anchors."""
    import rds_paper_claims

    active_locks = [lk for lk in (ledger.get("locks") or []) if isinstance(lk, dict) and lk.get("active", True)]
    issues = [it for it in (ledger.get("issues") or []) if isinstance(it, dict) and it.get("status") != "wontfix"]
    extra_md = rds_paper_claims.format_claims_and_voice_for_brief(ledger).rstrip()
    if not active_locks and not issues and not extra_md:
        return ""

    open_reg = sorted(
        [it for it in issues if it.get("status") in ("regressed", "open")],
        key=lambda x: (0 if x.get("status") == "regressed" else 1, -int(x.get("recurrence_count") or 0), str(x.get("id") or "")),
    )
    closed = [it for it in issues if it.get("status") in _il._CLOSED_STATUSES]

    lines = ["## Cumulative Anti-Regression Ledger (Target ALL Items in One Pass)"]
    if active_locks:
        lines.append("### Immutable Author Locks (NEVER VIOLATE)")
        for lk in active_locks[:20]:
            ex_s = f' | exact="{lk["exact"][:80]}"' if lk.get("exact") else ""
            lines.append(f"- **{lk['id']}** [{lk.get('target', 'other')}]: {lk.get('rule', '')}{ex_s}")
    if open_reg:
        lines.append(f"### Open & Regressed Issues ({len(open_reg)} — FIX ALL IN THIS PASS)")
        for it in open_reg[:30]:
            rc = int(it.get("recurrence_count") or 0)
            tag = f"REGRESSED x{rc}" if it.get("status") == "regressed" else "OPEN"
            rule_s = f" | Rule: {it['rule']}" if it.get("rule") else ""
            lines.append(f"- **{it['id']}** [{tag} | {it.get('scope', 'global')} | {it.get('kind', 'other')}]: {it.get('summary', '')}{rule_s}")
    if closed:
        lines.append(f"### Verified-Closed Invariants ({len(closed)} — DO NOT REGRESS)")
        for it in closed[:25]:
            rule_s = f" | Keep: {it['rule']}" if it.get("rule") else ""
            lines.append(f"- **{it['id']}** [CLOSED | {it.get('scope', 'global')}]: {it.get('summary', '')}{rule_s}")
    if extra_md:
        lines.append(extra_md)
    return "\n".join(lines) + "\n"


def select_ledger_for_reader_prompt(
    ledger: dict[str, Any], *, max_locks: int = 30, max_issues: int = 50, max_chars: int = 8_000
) -> tuple[str, list[str], list[str]]:
    """Build Stage 2 prompt block and exact included `(issue_ids, lock_ids)` without mid-line truncation."""
    import rds_paper_claims

    active_locks = [lk for lk in (ledger.get("locks") or []) if isinstance(lk, dict) and lk.get("active", True)]
    audit_issues = [it for it in (ledger.get("issues") or []) if isinstance(it, dict) and it.get("status") in _il._ACTIVE_AUDIT_STATUSES]
    claims_blk = rds_paper_claims.format_claims_for_prompt(ledger)
    if not active_locks and not audit_issues:
        return claims_blk, [], []

    header = [
        "--- CUMULATIVE ISSUE LEDGER & AUTHOR LOCKS (MANDATORY FULL-LEDGER AUDIT) ---",
        "You MUST return `ledger_verdicts` covering EVERY issue ID listed below (no omissions!) and `lock_verdicts` "
        "covering EVERY lock ID listed below. For `verified_closed`/`fixed_unverified` issues, use `holds` if still "
        "fixed or `regressed` if the defect returned. For `open`/`regressed` issues, use `fixed` or `still_open`.",
        'Required extra JSON keys: `"ledger_verdicts": [{"id": "ISS-001", "verdict": "still_open|fixed|regressed|holds", '
        '"evidence": "short quote/section"}], "lock_verdicts": [{"id": "LOCK-001", "verdict": "holds|violated", '
        '"evidence": "short quote/section"}]`',
    ]
    footer = "--- END CUMULATIVE ISSUE LEDGER ---"
    lines = list(header)
    cur_len = sum(len(x) + 1 for x in lines) + len(footer)
    included_lock_ids: list[str] = []
    included_issue_ids: list[str] = []

    if active_locks:
        sec_hdr = "ACTIVE AUTHOR LOCKS:"
        if cur_len + len(sec_hdr) + 1 <= max_chars:
            lines.append(sec_hdr)
            cur_len += len(sec_hdr) + 1
            for lk in active_locks[:max_locks]:
                ex_s = f' exact="{lk["exact"][:90]}"' if lk.get("exact") else ""
                ln = f"  - {lk['id']} [{lk.get('target', 'other')}]: {lk.get('rule', '')}{ex_s}"
                if cur_len + len(ln) + 1 > max_chars:
                    break
                lines.append(ln)
                cur_len += len(ln) + 1
                included_lock_ids.append(str(lk["id"]))
    if audit_issues:
        sec_hdr = "CUMULATIVE ISSUES TO AUDIT:"
        if cur_len + len(sec_hdr) + 1 <= max_chars:
            lines.append(sec_hdr)
            cur_len += len(sec_hdr) + 1
            for it in audit_issues[:max_issues]:
                rc = int(it.get("recurrence_count") or 0)
                rc_s = f" recur={rc}" if rc else ""
                rule_s = f" | rule={it['rule'][:120]}" if it.get("rule") else ""
                ln = (
                    f"  - {it['id']} [status={it.get('status')}{rc_s} scope={it.get('scope', 'global')} "
                    f"kind={it.get('kind', 'other')}]: {str(it.get('summary') or '')[:140]}{rule_s}"
                )
                if cur_len + len(ln) + 1 > max_chars:
                    break
                lines.append(ln)
                cur_len += len(ln) + 1
                included_issue_ids.append(str(it["id"]))

    lines.append(footer)
    base_txt = "\n".join(lines)
    full_txt = f"{base_txt}\n\n{claims_blk}" if claims_blk else base_txt
    return full_txt, included_issue_ids, included_lock_ids


def format_ledger_for_reader_prompt(ledger: dict[str, Any]) -> str:
    """Format compact mandatory-verdict block for Stage 2 Global Editor prompt (`rds review --mode reader`)."""
    return select_ledger_for_reader_prompt(ledger)[0]


def load_ledger_prompt_context(target: Path) -> tuple[dict[str, Any] | None, str]:
    """Load ledger for Stage 2 prompt injection (fails closed on corrupt JSON; returns `(None, '')` if absent)."""
    ledger, _, existed = _il.load_ledger(target)
    if not existed:
        return None, ""
    return ledger, format_ledger_for_reader_prompt(ledger)


def load_ledger_brief_payload(paper_dir: Path | None) -> dict[str, Any] | None:
    """Load ledger summary payload for `section_brief.py --paper` (fails closed on corrupt JSON)."""
    if paper_dir is None:
        return None
    ledger, lpath, existed = _il.load_ledger(paper_dir)
    if not existed:
        return None
    return {
        "path": str(lpath),
        "loaded": True,
        "locks": ledger.get("locks") or [],
        "issues": ledger.get("issues") or [],
        "markdown": format_ledger_for_brief(ledger),
    }


def _upsert_family_issue(
    ledger: dict[str, Any],
    *,
    family_key: str,
    kind: str,
    scope: str,
    summary: str,
    source: str,
    manuscript_sha: str,
    now: str,
) -> tuple[str, bool, bool]:
    """Upsert a reader-discovered defect family; returns `(issue_id, created, regressed_existing)`."""
    fkey = _il._slug_key(family_key)
    for existing in ledger["issues"]:
        if fkey and _il._slug_key(str(existing.get("family_key") or "")) == fkey:
            if existing.get("status") == "wontfix":
                return str(existing["id"]), False, False
            existing["updated_at"] = now
            if manuscript_sha:
                existing["last_seen_sha"] = manuscript_sha
            if existing.get("status") in _il._CLOSED_STATUSES:
                existing["status"] = "regressed"
                existing["recurrence_count"] = int(existing.get("recurrence_count") or 0) + 1
                existing.setdefault("history", []).append(
                    {"at": now, "status": "regressed", "source": source, "note": f"reappeared: {summary[:140]}"}
                )
                return str(existing["id"]), False, True
            return str(existing["id"]), False, False

    new_id = _il._next_id(ledger["issues"], "ISS")
    eff_kind = kind if kind in _il.ISSUE_KINDS else "other"
    ledger["issues"].append(
        {
            "id": new_id,
            "family_key": fkey,
            "source": source,
            "kind": eff_kind,
            "scope": scope or "global",
            "summary": summary[:220],
            "rule": "",
            "status": "open",
            "recurrence_count": 0,
            "forbidden_patterns": [],
            "required_patterns": [],
            "first_seen_sha": manuscript_sha,
            "last_seen_sha": manuscript_sha,
            "created_at": now,
            "updated_at": now,
            "history": [{"at": now, "status": "open", "source": source, "note": summary[:160]}],
        }
    )
    return new_id, True, False


def reconcile_reader_with_ledger(
    target: Path,
    *,
    manuscript_sha: str,
    main_text: str,
    global_raw: Any,
    defect_families: list[dict[str, Any]],
    unresolved_provenance: list[dict[str, Any]],
    sync_ledger: bool = True,
    audited_issue_ids: Sequence[str] | None = None,
    audited_lock_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Reconcile Stage 2 semantic verdicts + 0-token guards with `.rds/issue_ledger.json` (fail-closed)."""
    ledger, lpath, existed = _il.load_ledger(target)
    det = check_ledger_deterministic(target, main_text=main_text, update_on_regression=False, manuscript_sha=manuscript_sha)
    det_reg_ids = {r["id"].upper() for r in det["regressions"]}
    det_open_ids = {r["id"].upper() for r in det["open_guard_hits"]}
    det_lock_ids = {b["id"].upper() for b in det["lock_breaches"]}

    active_locks = [lk for lk in ledger["locks"] if isinstance(lk, dict) and lk.get("active", True)]
    audit_issues = [it for it in ledger["issues"] if isinstance(it, dict) and it.get("status") in _il._ACTIVE_AUDIT_STATUSES]

    if audited_issue_ids is None or audited_lock_ids is None:
        _, prompt_iss_ids, prompt_lk_ids = select_ledger_for_reader_prompt(ledger)
    else:
        prompt_iss_ids, prompt_lk_ids = list(audited_issue_ids), list(audited_lock_ids)
    expected_issue_ids = {i.strip().upper() for i in (prompt_iss_ids if audited_issue_ids is None else audited_issue_ids)}
    expected_lock_ids = {k.strip().upper() for k in (prompt_lk_ids if audited_lock_ids is None else audited_lock_ids)}

    raw_lv = global_raw.get("ledger_verdicts") if isinstance(global_raw, dict) else None
    raw_lk = global_raw.get("lock_verdicts") if isinstance(global_raw, dict) else None
    lv_map: dict[str, dict[str, str]] = {}
    if isinstance(raw_lv, list):
        for item in raw_lv:
            if isinstance(item, dict) and item.get("id"):
                verdict = str(item.get("verdict") or "").strip().lower()
                if verdict in _il.LEDGER_VERDICTS:
                    lv_map[str(item["id"]).strip().upper()] = {
                        "verdict": verdict,
                        "evidence": str(item.get("evidence") or "").strip()[:200],
                    }
    lk_map: dict[str, dict[str, str]] = {}
    if isinstance(raw_lk, list):
        for item in raw_lk:
            if isinstance(item, dict) and item.get("id"):
                verdict = str(item.get("verdict") or "").strip().lower()
                if verdict in _il.LOCK_VERDICTS:
                    lk_map[str(item["id"]).strip().upper()] = {
                        "verdict": verdict,
                        "evidence": str(item.get("evidence") or "").strip()[:200],
                    }

    missing_ledger_ids = [str(it["id"]) for it in audit_issues if str(it["id"]).upper() in expected_issue_ids and str(it["id"]).upper() not in lv_map]
    missing_lock_ids = [str(lk["id"]) for lk in active_locks if str(lk["id"]).upper() in expected_lock_ids and str(lk["id"]).upper() not in lk_map]
    omitted_ledger_ids = [str(it["id"]) for it in audit_issues if str(it["id"]).upper() not in expected_issue_ids]
    omitted_lock_ids = [str(lk["id"]) for lk in active_locks if str(lk["id"]).upper() not in expected_lock_ids]
    regressed_ids: list[str] = []
    violated_lock_ids: list[str] = []
    closed_ids: list[str] = []
    false_closure_overrides: list[str] = []
    now = _il._utc_now()
    mutated = False

    for lk in active_locks:
        lid = str(lk["id"]).upper()
        sem_bad = lk_map.get(lid, {}).get("verdict") == "violated"
        if sem_bad or lid in det_lock_ids:
            violated_lock_ids.append(str(lk["id"]))

    for it in audit_issues:
        iid = str(it["id"]).upper()
        prev_st = str(it.get("status") or "open")
        sem = lv_map.get(iid)
        sem_v = sem["verdict"] if sem else ""
        ev = sem["evidence"] if sem else ""

        if prev_st in _il._CLOSED_STATUSES:
            if sem_v in ("regressed", "still_open") or iid in det_reg_ids:
                regressed_ids.append(str(it["id"]))
                if sync_ledger:
                    it["status"] = "regressed"
                    it["recurrence_count"] = int(it.get("recurrence_count") or 0) + 1
                    it["updated_at"] = now
                    if manuscript_sha:
                        it["last_seen_sha"] = manuscript_sha
                    it.setdefault("history", []).append(
                        {"at": now, "from": prev_st, "status": "regressed", "source": "reader", "note": ev or "regression detected"}
                    )
                    mutated = True
            elif prev_st == "fixed_unverified" and sem_v in ("holds", "fixed") and iid not in det_reg_ids and iid not in det_open_ids:
                closed_ids.append(str(it["id"]))
                if sync_ledger:
                    it["status"] = "verified_closed"
                    it["updated_at"] = now
                    if manuscript_sha:
                        it["last_seen_sha"] = manuscript_sha
                    it.setdefault("history", []).append(
                        {"at": now, "from": prev_st, "status": "verified_closed", "source": "reader", "note": ev or "verified closed"}
                    )
                    mutated = True
        else:
            if sem_v == "fixed":
                if iid in det_open_ids:
                    false_closure_overrides.append(str(it["id"]))
                else:
                    closed_ids.append(str(it["id"]))
                    if sync_ledger:
                        it["status"] = "verified_closed"
                        it["updated_at"] = now
                        if manuscript_sha:
                            it["last_seen_sha"] = manuscript_sha
                        it.setdefault("history", []).append(
                            {"at": now, "from": prev_st, "status": "verified_closed", "source": "reader", "note": ev or "verified fixed"}
                        )
                        mutated = True

    upserted_ids: list[str] = []
    for fam in defect_families:
        if not isinstance(fam, dict) or not str(fam.get("family") or "").strip():
            continue
        fkey = _il._slug_key(str(fam["family"]))
        if not sync_ledger:
            for existing in ledger["issues"]:
                if fkey and _il._slug_key(str(existing.get("family_key") or "")) == fkey and existing.get("status") in _il._CLOSED_STATUSES:
                    if str(existing["id"]) not in regressed_ids:
                        regressed_ids.append(str(existing["id"]))
            continue
        secs = fam.get("sections") if isinstance(fam.get("sections"), list) else []
        scope = ", ".join(str(s) for s in secs[:3]) or "global"
        fid, created, reg_hit = _upsert_family_issue(
            ledger,
            family_key=str(fam["family"]),
            kind=str(fam.get("kind") or "other").strip().lower(),
            scope=scope,
            summary=str(fam.get("summary") or fam["family"]).strip(),
            source="reader",
            manuscript_sha=manuscript_sha,
            now=now,
        )
        if created:
            upserted_ids.append(fid)
            mutated = True
        if reg_hit and fid not in regressed_ids:
            regressed_ids.append(fid)
            mutated = True
    if sync_ledger:
        for up in unresolved_provenance:
            if not isinstance(up, dict) or not str(up.get("item") or "").strip():
                continue
            item_name = str(up["item"]).strip()
            fid, created, reg_hit = _upsert_family_issue(
                ledger,
                family_key=f"provenance_{item_name}",
                kind="setup",
                scope=str(up.get("location") or "global").strip(),
                summary=f"Unresolved provenance: {item_name} ({str(up.get('needed') or 'verify source').strip()})",
                source="reader",
                manuscript_sha=manuscript_sha,
                now=now,
            )
            if created:
                upserted_ids.append(fid)
                mutated = True
            if reg_hit and fid not in regressed_ids:
                regressed_ids.append(fid)
                mutated = True
        if mutated or (not existed and upserted_ids):
            _il.save_ledger_atomic(lpath, ledger)

    complete = len(missing_ledger_ids) == 0 and len(missing_lock_ids) == 0
    ok = complete and len(regressed_ids) == 0 and len(violated_lock_ids) == 0
    return {
        "ok": ok,
        "complete": complete,
        "ledger_existed_before": existed,
        "ledger_path": str(lpath),
        "audited_issues": len(audit_issues) - len(omitted_ledger_ids),
        "audited_locks": len(active_locks) - len(omitted_lock_ids),
        "total_active_issues": len(audit_issues),
        "total_active_locks": len(active_locks),
        "omitted_ledger_ids": omitted_ledger_ids,
        "omitted_lock_ids": omitted_lock_ids,
        "regressed_ids": regressed_ids,
        "violated_lock_ids": violated_lock_ids,
        "missing_ledger_ids": missing_ledger_ids,
        "missing_lock_ids": missing_lock_ids,
        "closed_ids": closed_ids,
        "false_closure_overrides": false_closure_overrides,
        "upserted_ids": upserted_ids,
        "deterministic_check": det,
    }
