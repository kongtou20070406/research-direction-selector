"""Front-End Semantic IR Handoff Pack (`rds paper pack`) & 2-Round Review Error Budget (0 LLM tokens).

Eliminates ad-hoc `.zip` / manual knowledge-pack assembly across peer/agent handoffs by compiling
`.rds/paper_basis.json`, `RESULTS.json` locks, Lean cone tiering, and open scientific questions into a
single self-contained Semantic IR bundle, while tracking per-`PaperBasis` review-round error budgets so
unbounded self-review never sands sharp results into defensive legal disclaimers.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import rds_fs_util  # noqa: E402

_HOST_PATH_SANITIZE_RE = re.compile(
    r"(?<=[\"'])[A-Za-z]:[/\\][^\r\n\"'`<>|*?]+(?=[\"'])"
    r"|(?<![A-Za-z0-9])[A-Za-z]:[/\\][^\r\n\"'`<>|*?()\s]+"
    r"|\\\\[A-Za-z0-9_.-]+\\[^\r\n\"'`<>|*?\s)]+"
    r"|(?<![A-Za-z0-9:/])/(?:Users|home|mnt|root|opt|tmp|private/tmp|var/folders)/[^\r\n\"'`<>|*?\s)]+"
)
_INLINE_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{25,})\b"
    r"|\bBearer\s+[A-Za-z0-9._\-]{16,}"
)
_KV_SECRET_RE = re.compile(
    r"((?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|secret[_-]?key|password)\s*[\"']?\s*[:=]\s*[\"']?)[^\"'\r\n\s,;]{8,}([\"']?)",
    re.I,
)
_SAFE_BINARY_ASSET_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".ico"})
_BINARY_BLOAT_EXTS = frozenset({
    ".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".tar", ".gz", ".onnx", ".gguf", ".bin", ".h5", ".zip", ".7z",
})
_SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\..+)?|id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?|\.npmrc|\.pypirc|\.netrc|\.git-credentials|"
    r".*\.(?:pem|key|p12|pfx)|.*(?:secret|credential|api_key|apikey|auth_token|access_token)s?\.(?:json|yaml|yml|toml|ini|cfg|txt))$",
    re.I,
)
_AD_HOC_CLASS_MACRO_RE = re.compile(
    r"\\mathcal\{[A-Z]\}_\{(?:0|>0|<0|\\infty|[+-]?\d+)\}|\\mathcal\{U\}_\{[^}]+\}|\\mathcal\{U\}_[0-9A-Za-z]"
)
_PROTOCOL_DISCLAIMER_RE = re.compile(
    r"(?:\bseed\s+\d+\b|无验证集|\b(?:no|without)\s+(?:held[- ]out\s+)?validation(?:\s+set)?\b|"
    r"\bexploratory\s+only\b|\bfor\s+all\s+uniformly\s+Lipschitz,\s+input-independent\b)",
    re.I,
)


def evaluate_review_error_budget(
    paper_dir: Path,
    basis: dict[str, Any] | None = None,
    *,
    max_rounds_per_basis: int = 2,
) -> dict[str, Any]:
    """Enforce a 2-round prose self-review error budget per scientific `PaperBasis` / `evidence_sha16`."""
    pdir = Path(paper_dir).expanduser().resolve()
    eff_basis = basis if isinstance(basis, dict) else (rds_fs_util.read_json_safe(pdir / ".rds" / "paper_basis.json") or {})
    b_sha = str(eff_basis.get("basis_sha16") or "").strip()
    ev_sha = str(eff_basis.get("evidence_sha16") or "").strip()
    cpath = pdir / ".rds" / "critique_passes.json"
    cdata = rds_fs_util.read_json_safe(cpath) or {}
    passes = [p for p in (cdata.get("passes") or []) if isinstance(p, dict) and p.get("sha")]
    if b_sha:
        scoped = [p for p in passes if not p.get("basis_sha16") or p.get("basis_sha16") == b_sha]
    elif ev_sha:
        scoped = [p for p in passes if not p.get("evidence_sha16") or p.get("evidence_sha16") == ev_sha]
    else:
        scoped = passes
    distinct_shas = list(dict.fromkeys(str(p["sha"]) for p in scoped))
    rounds_used = len(scoped)
    cap = max(1, int(max_rounds_per_basis))
    exceeded = rounds_used > cap
    at_limit = rounds_used == cap
    msg = ""
    if exceeded:
        msg = (
            f"EDGE-EROSION-PASS-CAP / REVIEW-ERROR-BUDGET-EXCEEDED: {rounds_used} self-review passes run on unchanged "
            f"PaperBasis `{b_sha or ev_sha or 'unhashed'}` (budget={cap}); stop sanding sharpness into prose disclaimers — "
            "either freeze/submit or run `rds paper elevate` to add new theorem/experiment evidence."
        )
    elif at_limit:
        msg = (
            f"EDGE-EROSION-PASS-CAP / REVIEW-ERROR-BUDGET-AT-CAP: {rounds_used}/{cap} prose review rounds used on PaperBasis "
            f"`{b_sha or ev_sha or 'unhashed'}`; next critique round requires new `PaperBasis` evidence or human grant."
        )
    return {
        "basis_sha16": b_sha,
        "evidence_sha16": ev_sha,
        "rounds_used": rounds_used,
        "max_rounds": cap,
        "at_cap": at_limit,
        "exceeded": exceeded,
        "distinct_manuscript_shas": distinct_shas,
        "message": msg,
    }


def run_review_doc_preflight(pdir: Path, eff_target: Path | None) -> None:
    """Automatic 0-token sequential & AI-smell preflight executed silently whenever AI calls `rds review`."""
    try:
        import rds_human_doc as _rhd
        if eff_target is not None and eff_target.is_file() and eff_target.suffix.lower() in (".md", ".markdown", ".tex"):
            aud = _rhd.audit_human_document(eff_target)
        elif pdir.is_dir() and any(pdir.rglob("*.tex")):
            import rds_paper_cockpit as _rpc
            mv = _rpc.build_manuscript_view(pdir)
            exp = str(mv.get("expanded") or "")
            if not exp.strip():
                return
            aud = _rhd.audit_human_document(exp, name=f"{pdir.name}.tex", genre="paper_section")
        else:
            return
        rds_d = pdir / ".rds"
        if rds_d.is_dir() and not rds_d.is_symlink():
            (rds_d / "latest_doc_preflight.json").write_text(json.dumps(aud, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not aud["ok"]:
            rep = aud.get("upstream_repair") or {}
            codes = [*(f["code"] for f in aud["sequential_dag"]["faults"]), *(f["code"] for f in aud["ai_smell"]["findings"])]
            if codes:
                sys.stderr.write(
                    f"NOTE [0-token sequential/AI-smell preflight]: {', '.join(codes[:4])} "
                    f"(break@{rep.get('earliest_break_title', 'opening')}); fix upstream before burning review rounds.\n"
                )
    except Exception:
        return


def check_cli_review_budget(
    pdir: Path,
    eff_mode: str,
    norm: list[str],
    *,
    want_blank: bool,
    force_extra_round: bool,
    eff_target: Path | None = None,
) -> str:
    """Run 0-token sequential preflight and enforce the 2-round error budget on unchanged PaperBasis."""
    if (
        eff_mode in ("review", "freeze", "reader", "closeread")
        and not want_blank
        and not any(f in norm for f in ("--compare", "--dry-run", "--prepare-only"))
    ):
        run_review_doc_preflight(pdir, eff_target)
    if (
        eff_mode not in ("review", "reader", "closeread", "outline", "causal")
        or want_blank
        or force_extra_round
        or any(f in norm for f in ("--compare", "--dry-run", "--prepare-only"))
        or (eff_mode == "causal" and any(w in norm for w in ("wave1", "wave2", "--waves=wave1", "--waves=wave2")))
        or not (pdir / ".rds" / "paper_basis.json").is_file()
    ):
        return ""
    rb = evaluate_review_error_budget(pdir)
    if rb["rounds_used"] < rb["max_rounds"]:
        return ""
    return (
        f"REVIEW_ERROR_BUDGET_EXHAUSTED: {rb['rounds_used']}/{rb['max_rounds']} prose review rounds already used on "
        f"unchanged PaperBasis `{rb['basis_sha16']}`; freeze/submit, run `rds review --compare`, or run "
        "`rds paper elevate` to add new theorem/experiment evidence (override via `--force-extra-round`)."
    )


def dedupe_span_warnings(raw_warns: list[str]) -> list[str]:
    """Deduplicate overlapping codename/parenthetical warnings emitted on the same `.tex:line` span."""
    seen_spans: set[tuple[str, str]] = set()
    deduped: list[str] = []
    loc_re = re.compile(r"([A-Za-z0-9_./-]+\.tex:\d+)")
    for w in raw_warns:
        m = loc_re.search(str(w))
        if m:
            low = str(w).lower()
            cat = "codename" if ("codename" in low or "jargon" in low or "coinage" in low) else ("paren" if ("paren" in low or "caption-dense" in low) else "")
            if cat:
                key = (m.group(1), cat)
                if key in seen_spans:
                    continue
                seen_spans.add(key)
        if w not in deduped:
            deduped.append(w)
    return deduped


def check_basis_terminology_and_scope(basis: dict[str, Any], mv: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Enforce `standard_terminology_map`, `single_home_scope`, and `external_quarantine` without prose word-police."""
    errors: list[str] = []
    warnings: list[str] = []
    expanded = str(mv.get("expanded") or "")
    if not expanded:
        return errors, warnings

    tmap = basis.get("standard_terminology_map") if isinstance(basis.get("standard_terminology_map"), dict) else {}
    for bad_coinage, std_term in tmap.items():
        if bad_coinage and bad_coinage in expanded:
            errors.append(
                f"NON-STANDARD-COINAGE: coined term `{bad_coinage}` used in manuscript; replace with standard term `{std_term}`"
            )
    allowed_macros = set(basis.get("registered_macros") or [])
    for m in _AD_HOC_CLASS_MACRO_RE.finditer(expanded):
        if m.group(0) not in allowed_macros:
            errors.append(f"UNREGISTERED-CLASS-CODE: ad-hoc macro `{m.group(0)}` not in standard terminology registry")

    ext_q = [str(x).strip() for x in (basis.get("external_quarantine") or []) if str(x).strip()]
    for q_claim in ext_q:
        if re.search(rf"(?:proved\s+by|as\s+established\s+in|by\s+Theorem)[^.\n]{{0,60}}{re.escape(q_claim)}", expanded, re.I):
            errors.append(f"QUARANTINED-EXTERNAL-PREMISE: unverified external claim `{q_claim}` cited as proved premise")

    if basis.get("single_home_scope", True):
        abs_m = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", expanded, re.S | re.I)
        concl_m = re.search(r"\\section\*?\{(?:Conclusion|Concluding Remarks|Discussion)[^}]*\}(.*?)(?:\\section|\\appendix|\\end\{document\}|$)", expanded, re.S | re.I)
        for zone_name, seg in (("Abstract", abs_m.group(1) if abs_m else ""), ("Conclusion", concl_m.group(1) if concl_m else "")):
            if seg and _PROTOCOL_DISCLAIMER_RE.search(seg):
                errors.append(
                    f"SINGLE-HOME-SCOPE-BREACH: protocol/regularity caveat leaked into {zone_name}; state once in Standing Setup or Limitations"
                )
    return errors, warnings


def render_cocreation_card_impl(basis: dict[str, Any], *, open_qs: list[dict[str, Any]] | None = None) -> str:
    """Render a `<=22`-line, `<=950`-char plain-Chinese Co-Creation Decision Card (`<=2 min` reading budget)."""
    _c = lambda v, n=120: (s[: n - 1] + "…") if len(s := " ".join(str(v or "").split())) > n else s
    pl = basis.get("placement") or {}
    mains, apps, resv, excl = pl.get("main") or [], pl.get("appendix") or [], pl.get("reserve") or [], pl.get("excluded") or []
    lines = [
        f"### 论文共创决策卡（card@{basis.get('card_rev', 1)} · 2 分钟母语拍板）",
        f"- **核心主命题（Thesis）**：{_c(basis.get('thesis')) or '待从北极星与已证实命题选定 1 条单主线'}",
        f"- **开篇靶子（ABT Foil）**：{_c(basis.get('abt_foil')) or '待选定最接近前人工作的失效边界'}",
        f"- **贯穿玩具例（Running Example）**：{_c(basis.get('running_example')) or '待锁定 1 个跨 §1–§4 复用的极简例子'}",
        f"- **主干命题（{len(mains)} 条）**：{', '.join(mains[:5]) or '未选定'}",
        f"- **附录 / 下一篇留存 / 剔除**：附录 `{len(apps)}`（{', '.join(apps[:4]) or '无'}）· 留存 `{len(resv)}`（{', '.join(resv[:4]) or '无'}）· 证伪剔除 `{len(excl)}`",
    ]
    abs_g = basis.get("abstract_gauge") if isinstance(basis.get("abstract_gauge"), dict) else {}
    abs_line = _c(abs_g.get("gauge"), 110) if abs_g.get("present") else "目标 130–190 词 · 单段 4–6 句 · 最长句 <=42 词 · <=1920 字符（禁塞括号支线）"
    lines.append(f"- **摘要体量标尺**：{abs_line}")
    if open_qs:
        lines.append(f"- **优先回答你的提问**：`{open_qs[0]['id']}` {_c(open_qs[0]['question'], 90)}")
    lean_info = basis.get("lean_audit") or {}
    if lean_info.get("count"):
        tag = " `[STATIC-CLEAN / COMPILER-UNVERIFIED]`" if lean_info.get("quarantined") else ""
        lines.append(f"- **形式化证明等级**：`{lean_info.get('tier')}`（共 {lean_info['count']} 个 Lean 文件）{tag}")
    for n0 in (basis.get("null_ci_locks") or [])[:1]:
        lines.append(f"- **跨零 CI 锁（禁写显著提升）**：`{_c(n0['label'], 40)}` 95% CI `{n0['ci95']}`")
    for u0 in (basis.get("upgrade_tasks") or [])[:1]:
        lines.append(f"- **AI 默认升维决策（0-GPU 自主优先）**：先在候选区/solve 统一 `{_c(u0['title'], 70)}`（不过线再退回 `Setup`/`Remark`）")
    lines.append("- **拍板方式**：仅需用 1–2 句中文确认核心主线/靶子与主干裁剪（0-GPU 证明压缩与 `.rds/candidates/` 试写由 AI 自主推进）。")
    out = "\n".join(lines[:22])
    return (out[:948] + "…\n") if len(out) > 950 else (out + "\n")


def render_blueprint_md(basis: dict[str, Any]) -> str:
    pl = basis.get("placement") or {}
    claims = basis.get("claims") or []
    lines = [
        f"# Paper Blueprint — {basis.get('project_name', 'Manuscript')}",
        f"<!-- rds:paper_basis_sha={basis.get('basis_sha16', '')} evidence_sha={basis.get('evidence_sha16', '')} -->",
        "",
        "## 1. Central Thesis & ABT Foil",
        f"- **Thesis**: {basis.get('thesis') or 'TBD'}",
        f"- **Opening ABT Foil**: {basis.get('abt_foil') or 'TBD'}",
        f"- **Single Running Example**: {basis.get('running_example') or 'TBD'}",
        "",
        "## 2. Main Spine Claims (Crisp Headlines; Regularity Bounds -> Setup / Remark)",
    ]
    for c in claims:
        trick = f" — *Key trick*: {c['key_trick']}" if c.get("key_trick") else ""
        scope = f" *(Scope: {c['scope_note']})*" if c.get("scope_note") else ""
        lines.append(f"- **`{c['id']}`**: {c['headline']}{trick}{scope}")
    if not claims:
        lines.append("- *(Run `rds paper curate` and confirm 3–5 main claims)*")
    lines.extend([
        "",
        "## 3. Outcome Cut (`Main | Appendix | Next-Paper Reserve | Excluded`)",
        f"- **Main**: {', '.join(pl.get('main') or []) or 'none'}",
        f"- **Appendix**: {', '.join(pl.get('appendix') or []) or 'none'}",
        f"- **Next-Paper Reserve (excluded from this draft)**: {', '.join(pl.get('reserve') or []) or 'none'}",
        f"- **Falsified / Excluded**: {', '.join(pl.get('excluded') or []) or 'none'}",
    ])
    return "\n".join(lines) + "\n"


def render_next_md(basis: dict[str, Any], grant: dict[str, Any] | None, open_qs: list[dict[str, Any]]) -> str:
    g_scope = str((grant or {}).get("scope") or "none")
    g_match = bool(grant and grant.get("basis_sha16") == basis.get("basis_sha16"))
    eff_grant = g_scope if g_match else "none (awaiting human sign-off)"
    pl = basis.get("placement") or {}
    lines = [
        f"# RDS Paper Cockpit State (basis={basis.get('basis_sha16', '')})",
        f"- Grant: `{eff_grant}` | Open user questions: `{len(open_qs)}`",
        f"- Thesis: {str(basis.get('thesis') or '')[:120]}",
        f"- Main claims ({len(pl.get('main') or [])}): {', '.join((pl.get('main') or [])[:5]) or 'none'}",
        f"- Reserve (DO NOT leak into prose): {', '.join((pl.get('reserve') or [])[:6]) or 'none'}",
    ]
    if open_qs:
        lines.append(f"- BLOCKING STEP 0: Answer user question `{open_qs[0]['id']}` FIRST: {open_qs[0]['question'][:100]}")
    elif not g_match:
        lines.append(
            "- NEXT: Show <=22L Chinese Card for Thesis/Foil sign-off; autonomously compress Book proofs & "
            "stage `.rds/candidates/wave1/` (do not idle or overwrite canonical `.tex`)."
        )
    elif g_scope == "wave1":
        lines.append("- NEXT: Draft ONLY `Abstract + §1–§2` (in `.rds/candidates/wave1/` or <=2 files) & pass `rds verify --stage wave1`.")
    else:
        lines.append(
            "- NEXT: Execute 0-GPU proof/probe upgrades directly (`rds paper decide`, `elevate > narrow`; "
            "no strawman A/B; crisp theorems + Remark; `Concluding Remarks and Open Problems`)."
        )
    return "\n".join(lines[:16]) + "\n"


def render_semantic_ir_markdown(pack: dict[str, Any]) -> str:
    """Render a compact, self-contained `<=120`-line Semantic IR Handoff Pack for humans or external agents."""
    b = pack["basis"]
    pl = b.get("placement") or {}
    lean = b.get("lean_audit") or {}
    rb = pack["review_budget"]
    thesis_lead = b.get("thesis") or "Core research objective and verified outcomes summarized in sequential reading order below."
    lines = [
        f"# Research Summary & Semantic IR — {b.get('project_name', 'Project')}",
        f"<!-- rds:basis={b.get('basis_sha16', '')} evidence={b.get('evidence_sha16', '')} generated={pack['generated_at']} -->",
        f"> **Core Takeaway**: {thesis_lead} (Review budget used on current basis: `{rb['rounds_used']}/{rb['max_rounds']}`).",
        "",
        "## 1. Problem, Foil & Concrete Example",
        f"- **Central Thesis**: {b.get('thesis') or '(unset)'}",
        f"- **Opening ABT Foil**: {b.get('abt_foil') or '(unset)'}",
        f"- **Single Running Example**: {b.get('running_example') or '(unset)'}",
        f"- **Abstract Gauge**: {(b.get('abstract_gauge') or {}).get('gauge') or '130-190w target (<=200w warn, <=250w / <=1920c cap)'}",
        "",
        "## 2. Main Claims, Proof/Mechanism Tricks & Single-Home Scope",
    ]
    claims = [c for c in (b.get("claims") or []) if isinstance(c, dict)]
    if claims:
        for c in claims[:8]:
            trick = f" | Trick: {c['key_trick']}" if c.get("key_trick") else ""
            scope = f" | Scope home (`Setup/Remark`): {c['scope_note']}" if c.get("scope_note") else ""
            fq = f" | Forbidden quantifiers: {c['forbidden_quantifiers']}" if c.get("forbidden_quantifiers") else ""
            lines.append(f"- **`{c.get('id')}`**: {c.get('headline')}{trick}{scope}{fq}")
    else:
        lines.append("- *(No main claims curated yet — run `rds paper curate`)*")

    lines.extend([
        "",
        "## 3. Outcome Cut (`Main | Appendix | Next-Paper Reserve | Excluded`)",
        f"- **Main (`{len(pl.get('main') or [])}`)**: {', '.join(pl.get('main') or []) or 'none'}",
        f"- **Appendix (`{len(pl.get('appendix') or [])}`)**: {', '.join(pl.get('appendix') or []) or 'none'}",
        f"- **Next-Paper Reserve (`{len(pl.get('reserve') or [])}`, excluded from prose)**: {', '.join(pl.get('reserve') or []) or 'none'}",
        f"- **Falsified / Excluded (`{len(pl.get('excluded') or [])}`)**: {', '.join(pl.get('excluded') or []) or 'none'}",
        "",
        "## 4. Verified Quantitative & Formal Locks",
    ])
    if lean.get("count"):
        q_tag = " [STATIC-CLEAN / COMPILER-UNVERIFIED]" if lean.get("quarantined") else " [VERIFIED CONE]"
        lines.append(f"- **Lean 4 Assets**: `{lean.get('tier')}` across `{lean.get('count')}` file(s){q_tag}")
    else:
        lines.append("- **Lean 4 Assets**: none")
    mbs = [m for m in (b.get("metric_bindings") or []) if isinstance(m, dict)]
    for m in mbs[:10]:
        lines.append(f"- **Metric `{m.get('id')}`**: `{m.get('value')}` `{m.get('unit') or ''}` (sign={m.get('sign')})")
    for nc in (b.get("null_ci_locks") or [])[:6]:
        if isinstance(nc, dict):
            lines.append(f"- **Null 95% CI Lock (`DO NOT claim directional win`)**: `{nc.get('label')}` CI={nc.get('ci95')}")

    open_qs = pack.get("open_questions") or []
    upgs = [u for u in (b.get("upgrade_tasks") or []) if isinstance(u, dict)]
    if open_qs or upgs or rb.get("message"):
        lines.extend(["", "## 5. Open Questions, 0-GPU Elevation Queue & Review Budget"])
        for q in open_qs[:5]:
            lines.append(f"- **Open Question `{q.get('id')}`**: {q.get('question')}")
        for u in upgs[:5]:
            lines.append(f"- **0-GPU Elevation `{u.get('id')}`**: {u.get('title')}")
        if rb.get("message"):
            lines.append(f"- **Review Error Budget**: {rb['message']}")
    return "\n".join(lines[:120]) + "\n"


def build_semantic_ir_pack(
    target: Path | None = None,
    *,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Compile and optionally persist the self-contained Semantic IR Handoff Pack (`rds paper pack`)."""
    import rds_paper_cockpit as rpc

    root, pdir = rpc._resolve_roots(target)
    basis = rpc.compile_paper_basis(pdir)
    open_qs = rpc.open_user_questions(pdir)
    rb = evaluate_review_error_budget(pdir, basis)
    claims = [c for c in (basis.get("claims") or []) if isinstance(c, dict)]
    mbs = [m for m in (basis.get("metric_bindings") or []) if isinstance(m, dict)]
    nulls = [n for n in (basis.get("null_ci_locks") or []) if isinstance(n, dict)]
    upgs = [u for u in (basis.get("upgrade_tasks") or []) if isinstance(u, dict)]
    manifest_counts = {
        "claims_total": len(claims),
        "metric_bindings_total": len(mbs),
        "null_ci_locks_total": len(nulls),
        "open_questions_total": len(open_qs),
        "upgrade_tasks_total": len(upgs),
        "preview_truncated": len(claims) > 8 or len(mbs) > 10 or len(nulls) > 6 or len(open_qs) > 5 or len(upgs) > 5,
    }
    pack: dict[str, Any] = {
        "schema": "rds.semantic_ir_pack.v1",
        "ok": True,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "project_root": str(root),
        "paper_dir": str(pdir),
        "basis_sha16": basis.get("basis_sha16", ""),
        "evidence_sha16": basis.get("evidence_sha16", ""),
        "manifest_counts": manifest_counts,
        "basis": basis,
        "open_questions": open_qs,
        "review_budget": rb,
    }
    md = render_semantic_ir_markdown(pack)
    dest = Path(out_path).expanduser().resolve() if out_path is not None else (pdir / ".rds" / "semantic_ir_pack.md")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(md, encoding="utf-8")
    pack["pack_path"] = str(dest)
    pack["markdown"] = md
    return pack


def export_cleanroom_handoff_zip(
    target: Path | None,
    out_zip: Path,
    *,
    audience: str = "peer_review",
    allowlist: list[str] | None = None,
    max_file_bytes: int = 10 * 1024 * 1024,
) -> dict[str, Any]:
    """Export a sanitized, portable `.zip` Collaboration/Execution Bundle (`U9` / `E20`, zero host paths/secrets/weights/junctions)."""
    import rds_paper_cockpit as rpc
    import rds_session_pins as rsp

    root, pdir = rpc._resolve_roots(target)
    pins = rsp.load_pins(root)
    has_paper_artifacts = (
        (pdir != root and pdir.is_dir())
        or (root / ".rds" / "paper_basis.json").is_file()
        or any(root.glob("*.tex"))
    )
    if has_paper_artifacts:
        pack = build_semantic_ir_pack(pdir)
    else:
        goal_l = pins["active_goals"][0] if pins["active_goals"] else ""
        synth_basis = {
            "project_name": root.name,
            "thesis": goal_l,
            "abt_foil": "",
            "running_example": "",
            "placement": {"main": [], "appendix": [], "reserve": [], "excluded": []},
            "claims": [],
            "metric_bindings": [],
            "null_ci_locks": [],
            "lean_audit": rpc._audit_lean_assets(root, root),
            "upgrade_tasks": [],
            "basis_sha16": pins["pins_sha16"],
            "evidence_sha16": pins["pins_sha16"],
        }
        pack = {
            "project_root": str(root),
            "basis_sha16": pins["pins_sha16"],
            "evidence_sha16": pins["pins_sha16"],
            "manifest_counts": {"claims_total": 0, "metric_bindings_total": 0, "null_ci_locks_total": 0, "open_questions_total": len(pins["open_user_questions"]), "upgrade_tasks_total": 0, "preview_truncated": False},
            "basis": synth_basis,
            "open_questions": [q for q in pins["open_user_questions"] if q.get("status") == "open"],
            "review_budget": {"rounds_used": 0, "max_rounds": 2, "message": ""},
        }
        pack["generated_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pack["markdown"] = render_semantic_ir_markdown(pack)

    allow_set = {a.replace("\\", "/").strip("/") for a in (allowlist or []) if a.strip()}
    aud = (audience or "peer_review").strip().lower()
    out_p = Path(out_zip).expanduser().resolve()
    home_s = str(Path.home().resolve())
    exact_roots = sorted(
        {str(root), root.as_posix(), home_s, Path(home_s).as_posix()},
        key=len,
        reverse=True,
    )

    def _sanitize_text(txt: str) -> str:
        res = txt
        for er in exact_roots:
            if len(er) >= 4:
                res = res.replace(er, "<PROJECT_ROOT>")
        res = _HOST_PATH_SANITIZE_RE.sub("<HOST_PATH>", res)
        res = _INLINE_SECRET_RE.sub("<REDACTED_SECRET>", res)
        return _KV_SECRET_RE.sub(r"\1<REDACTED_SECRET>\2", res)

    readme_lines = [
        f"# Research Handoff Guide — {root.name}",
        "",
        f"> **Core Takeaway**: {pack['basis'].get('thesis') or 'Self-contained research handoff bundle (see GOAL.md for problem definition).'}",
        "",
        "## 1. Cold-Start Reading Order",
        f"- **Domain Profile**: `{pins['domain_profile']}` (intended audience: `{aud}`).",
        "- **Included Contents**: `semantic_ir_pack.md` (sequential research summary & claim locks), `manifest.json` (counts & digests), source code, and falsified dead ends (with `un_prune_trigger`).",
        "- **Sanitization**: Host paths, symlinks/junctions, `.git` metadata, secrets, and `>10 MB` weight artifacts have been stripped.",
    ]
    if pins["closed_tombstones"]:
        readme_lines.extend(["", "## 2. Falsified Dead-Ends & Un-Prune Triggers (防重踩死胡同)"])
        for tb in pins["closed_tombstones"][:10]:
            readme_lines.append(
                f"- **`{tb['id']}`** `{tb['hypothesis']}` — falsified by `{tb['falsified_by']}`; "
                f"un-prune iff `{tb.get('un_prune_trigger')}`"
            )

    included: list[str] = []
    excluded: list[dict[str, str]] = []
    skip_names = {".git", "__pycache__", ".pytest_cache", ".rds", "node_modules", ".venv", "venv", ".lake", "runs"}

    fd, tmp_zip_str = tempfile.mkstemp(prefix="rds_cleanroom_", suffix=".zip")
    os.close(fd)
    tmp_zip = Path(tmp_zip_str)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README_START_HERE.md", _sanitize_text("\n".join(readme_lines) + "\n"))
            zf.writestr("semantic_ir_pack.md", _sanitize_text(pack["markdown"]))
            included.extend(["README_START_HERE.md", "semantic_ir_pack.md"])

            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                cur_d = Path(dirpath)
                kept_dirs: list[str] = []
                for dn in sorted(dirnames):
                    dp = cur_d / dn
                    drel = dp.relative_to(root).as_posix()
                    try:
                        dst = os.lstat(dp)
                    except OSError:
                        continue
                    if dp.is_symlink() or rds_fs_util.stat_is_reparse_or_link(dst, str(dp)) or not dp.resolve().is_relative_to(root):
                        excluded.append({"file": drel, "reason": "symlink_or_reparse_escape"})
                        continue
                    if dn in skip_names:
                        continue
                    kept_dirs.append(dn)
                dirnames[:] = kept_dirs

                for fn in sorted(filenames):
                    p = cur_d / fn
                    rel = p.relative_to(root).as_posix()
                    try:
                        fst = os.lstat(p)
                    except OSError:
                        continue
                    if p.is_symlink() or rds_fs_util.stat_is_reparse_or_link(fst, str(p)) or not p.resolve().is_relative_to(root):
                        excluded.append({"file": rel, "reason": "symlink_or_reparse_escape"})
                        continue
                    if p.resolve() == out_p or p.resolve() == tmp_zip.resolve():
                        continue
                    if fn in skip_names or (set(p.relative_to(root).parts) & {".git", "__pycache__", ".pytest_cache"}):
                        excluded.append({"file": rel, "reason": "vcs_or_cache_metadata"})
                        continue
                    if _SECRET_FILE_RE.search(rel):
                        excluded.append({"file": rel, "reason": "secret_or_credential"})
                        continue
                    st_size = fst.st_size
                    if rel not in allow_set and (p.suffix.lower() in _BINARY_BLOAT_EXTS or st_size > max_file_bytes):
                        excluded.append({"file": rel, "reason": "weight_or_size_cap"})
                        continue
                    if st_size > max_file_bytes:
                        excluded.append({"file": rel, "reason": "exceeds_hard_10mb_cap"})
                        continue
                    raw_bytes = p.read_bytes()
                    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
                        try:
                            dec16 = raw_bytes.decode("utf-16")
                            zf.writestr(rel, _sanitize_text(dec16))
                            included.append(rel)
                            continue
                        except UnicodeDecodeError:
                            pass
                    if b"\x00" not in raw_bytes[:8192]:
                        try:
                            dec = raw_bytes.decode("utf-8-sig")
                            zf.writestr(rel, _sanitize_text(dec))
                            included.append(rel)
                            continue
                        except UnicodeDecodeError:
                            pass
                    if rel in allow_set or p.suffix.lower() in _SAFE_BINARY_ASSET_EXTS:
                        zf.writestr(rel, raw_bytes)
                        included.append(rel)
                    else:
                        excluded.append({"file": rel, "reason": "unsanitized_binary_excluded"})

            manifest = {
                "schema": "rds.cleanroom_handoff_manifest.v1",
                "audience": aud,
                "domain_profile": pins["domain_profile"],
                "basis_sha16": pack["basis_sha16"],
                "evidence_sha16": pack["evidence_sha16"],
                "manifest_counts": pack["manifest_counts"],
                "tombstones": pins["closed_tombstones"],
                "included_files": included,
                "excluded_files": excluded,
            }
            zf.writestr("manifest.json", _sanitize_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"))
            included.append("manifest.json")

        out_p.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_zip), str(out_p))
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)

    return {
        "ok": True,
        "zip_path": str(out_p),
        "audience": aud,
        "included_count": len(included),
        "excluded_count": len(excluded),
        "included_files": included,
        "excluded_files": excluded,
    }
