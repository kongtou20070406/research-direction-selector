"""TraceKB distillation, Obelisk scanning/export, stitched-session anchor verification & gate helpers.

Key v8 fixes absorbed from standalone `tracekb*.py`:
1. Zero hardcoded local paths (no absolute drive-letter project or archive paths).
2. `classify_project_bucket` loads domain rules dynamically from `<RDS_TRACEKB_ROOT>/domains.json` (or explicit `domain_rules` / profile config) with zero hardcoded private project names in the public repository.
3. Stitched Codex `session_id` anchoring fix: never overwrites explicit `anchor['session_id']`, and
   resolves stitched UUIDs across sessions during `verify_anchors` while keeping verbatim quote checks strict.
4. `run_gate` checks real `rds.doc` `audit_human_document` return keys (`ok`, `sequential_dag.faults`,
   `ai_smell.findings`, `archive_readability.findings`) via injected `doc_auditor` (keeps DAG acyclic).
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402

OUTCOME_STATUSES = ("证成", "证伪", "阶段性未闭合")
EPISTEMIC_STATES = ("已验证", "附条件", "已证伪")
PIVOT_TYPES = ("升维", "新对象", "角色解耦", "尺度重整", "方向反转")
SELF_AUDIT_CATEGORIES = (
    "过度证明 / 极值反杀",
    "对抗性作弊 / 捷径探测",
    "微型玩具探针",
    "量词 / 参数依赖 / 非交换次序 / 保结构审计",
)
HEURISTIC_CATEGORIES = ("自检急停", "升维解耦", "反例证伪", "工程治理")
FORBIDDEN_EXTS = frozenset({".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".tar", ".zip", ".olean", ".pyc", ".pyo"})
FORBIDDEN_DIRS = frozenset({"__pycache__", ".pytest_cache", ".hypothesis"})

HOST_PATH_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s`\"')\]>]+|"
    r"(?<![A-Za-z0-9_])/(?:Users|home|mnt|root)/[^\s`\"')\]>]+|file:///[^\s`\"')\]>]+)",
    re.I,
)
PRIVATE_CODENAME_RE = re.compile(
    r"\b(?:v\d+_fix\d*|v\d+_[a-z0-9]+_[a-z0-9]+|"
    r"(?:exp|run|job|abl|ablation|arm|sweep|trial|ckpt|variant|cand|probe)\d*_"
    r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+|univ_v\d+|open_w3b|open_a5b|Z[0-9]_[A-Z]+|F0_v3_ctrl)\b"
)
PROJECT_NOUN_CORE_TERMS: tuple[str, ...] = ("Gate S1", "Gate 1A", "Gate 1B", "Gate 1C", "Wave 2")


def load_heuristic_deny_re(root: Path | None = None) -> re.Pattern[str]:
    """Load optional per-KB heuristic deny-list from `<root>/.rds/schema_version.json` (keeps public repo neutral)."""
    terms: list[str] = list(PROJECT_NOUN_CORE_TERMS)
    if root is not None:
        cfg = _fs.read_json_safe(Path(root) / ".rds" / "schema_version.json") or {}
        extra = cfg.get("heuristic_deny_terms") or cfg.get("project_nouns") or []
        if isinstance(extra, list):
            terms.extend(str(t).strip() for t in extra if isinstance(t, str) and str(t).strip())
    if not terms:
        return re.compile(r"$^")
    return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in sorted(set(terms), key=len, reverse=True)) + r")\b", re.I)


PROJECT_NOUN_IN_HEURISTIC_RE = load_heuristic_deny_re(None)
TRACE_ID_RE = re.compile(r"^\d{3}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,64}$")
STAGE_ID_RE = re.compile(r"^1\.\d+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
METRIC_DIR_RE = re.compile(
    r"(?:↑|↓|\b(?:PASS|FAIL|exact|zero[- ]?sorry|zero[- ]?error|AUROC|R2|PSNR|SSIM|NLL|PPL|loss|acc|accuracy)\b|"
    r"越高越好|越低越好|零\s*sorry|严格等价|严格匹配|精确|上界|下界|通过|过线|证伪)",
    re.I,
)
HINDSIGHT_FLUFF_RE = re.compile(
    r"(?:构建了?(?:完整|高效|一套)?反馈闭环|实现了?经验(?:的)?沉淀|未来可期|开启(?:了)?崭?新的篇章|"
    r"迈出了坚实(?:而重要)?的一步|触及(?:了)?智能本质|最漂亮的结构|彻底根除(?:了)?误差|"
    r"毫无疑问地证明|完美地解决了所有问题|delve[sd]?\s+into\s+the\s+tapestry|paving\s+the\s+way\s+for\s+future)",
    re.I,
)
_NOISE_PREFIX_RE = re.compile(
    r"(?:^\s*<!--\s*magpie:begin|^\s*<SYSTEM_MESSAGE>|^\s*The following is a <SYSTEM_MESSAGE>|^\s*#\s*AGENTS\.md instructions)",
    re.I,
)
_SIGNAL_TERMS = (
    "证伪", "反例", "死路", "死胡同", "升维", "推翻", "崩塌", "止损", "卡死", "撞墙",
    "根因", "瓶颈", "解耦", "反直觉", "漏洞", "误判", "回撤", "失败", "不成立", "矛盾",
    "falsif", "counterexample", "dead end", "pivot", "contradiction", "bottleneck", "sorry",
    "collapse", "bug", "shortcut", "cheater", "ablation",
)

DOMAIN_BUCKET_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("RDS", ("research-direction-selector", "rds-v7", "rds-v8", "rds_v8")),
)


def load_domain_rules(root: Path | None = None, profile: dict[str, Any] | None = None) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Load optional domain bucket rules from `<root>/domains.json` or profile `tracekb_domains`."""
    rules: list[tuple[str, tuple[str, ...]]] = []
    if root is not None:
        cfg = _fs.read_json_safe(Path(root) / "domains.json") or _fs.read_json_safe(Path(root) / ".rds" / "domains.json")
        if isinstance(cfg, dict):
            src = cfg.get("domains") if isinstance(cfg.get("domains"), dict) else cfg
            for bucket, needles in src.items():
                if isinstance(needles, list):
                    toks = tuple(str(n).strip().lower() for n in needles if isinstance(n, str) and str(n).strip())
                    if toks:
                        rules.append((str(bucket).strip(), toks))
    if isinstance(profile, dict) and isinstance(profile.get("tracekb_domains"), dict):
        for bucket, needles in profile["tracekb_domains"].items():
            if isinstance(needles, list):
                toks = tuple(str(n).strip().lower() for n in needles if isinstance(n, str) and str(n).strip())
                if toks:
                    rules.append((str(bucket).strip(), toks))
    rules.extend(DOMAIN_BUCKET_RULES)
    return tuple(rules)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalize_ws(text: str) -> str:
    s = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    return re.sub(r"\s+", " ", s).strip()


def quote_matches_source(quote: str, source_text: str) -> bool:
    """Verify `quote` is a genuine verbatim substring of `source_text` (normalized whitespace)."""
    nq, ns = normalize_ws(quote), normalize_ws(source_text)
    if len(nq) < 12 or not ns:
        return False
    if nq in ns:
        return True

    def _strip_fmt(x: str) -> str:
        x = re.sub(r"</?span(?:\s+[^>]*)?>", "", x, flags=re.I)
        return re.sub(r"\s+", " ", re.sub(r"[`*_~]", "", x)).strip()

    return _strip_fmt(nq) in _strip_fmt(ns)


_DOMAIN_TAG_RE = re.compile(r"\[domain=([A-Za-z0-9_.-]+)\]", re.I)


def _match_bucket_text(text: str, rules: tuple[tuple[str, tuple[str, ...]], ...]) -> str | None:
    low = (text or "").lower()
    if not low:
        return None
    for bucket, needles in rules:
        if any(nd in low for nd in needles):
            return bucket
    if re.search(r"\brds\b", low) or re.search(r"[\\/]rds(?:$|[\\/])", low):
        return "RDS"
    return None


def classify_project_bucket(
    project_path: str | None,
    title: str | None = "",
    *,
    msg_hint: str = "",
    root: Path | None = None,
    domain_rules: tuple[tuple[str, tuple[str, ...]], ...] | None = None,
) -> str:
    """Domain bucket classifier: `[domain=]` tag -> title -> message hint -> `project_path`."""
    rules = domain_rules if domain_rules is not None else load_domain_rules(root=root)
    t = title or ""
    if m_tag := _DOMAIN_TAG_RE.search(t):
        raw_tag = m_tag.group(1).strip().lower()
        for bucket, _ in rules:
            if raw_tag == bucket.lower():
                return bucket
        if hit := _match_bucket_text(raw_tag, rules):
            return hit
        return m_tag.group(1).strip()
    if hit := _match_bucket_text(t, rules):
        return hit
    if msg_hint and (hit := _match_bucket_text(msg_hint, rules)):
        return hit
    if hit := _match_bucket_text(project_path or "", rules):
        return hit
    return "Other"


def resolve_obelisk_cmd() -> list[str] | None:
    return _fs.resolve_node_cli(
        "obelisk",
        ("node_modules/@obelisk-apps/cli/dist/cli/src/obelisk.js",),
        fallback_name=False,
    )


def _extract_json(stdout: str) -> Any:
    text = (stdout or "").strip()
    if not text:
        return None
    dec = json.JSONDecoder()
    pos, last_val, n = 0, None, len(text)
    while pos < n:
        m = re.search(r"[\{\[]", text[pos:])
        if not m:
            break
        start = pos + m.start()
        try:
            val, end = dec.raw_decode(text, start)
            if isinstance(val, (dict, list)):
                last_val = val
            pos = end
        except ValueError:
            pos = start + 1
    return last_val


def run_obelisk_query(
    js_body: str,
    *,
    timeout: int = 90,
    no_refresh: bool = True,
    local: bool = False,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Run a read-only JS script via `obelisk --query [--no-refresh]` using a temp `.mjs` file."""
    cmd_base = resolve_obelisk_cmd()
    if not cmd_base:
        return {"ok": False, "error": "obelisk CLI not found on PATH", "data": None}
    fd, q_path = tempfile.mkstemp(prefix="tracekb-obq-", suffix=".mjs")
    t0 = time.time()
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(js_body)
        args = [*cmd_base, *(["--local"] if local else []), "--query", q_path, *(["--no-refresh"] if no_refresh else [])]
        proc = runner(
            args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=max(10, int(timeout)), check=False,
        )
        parsed = _extract_json(proc.stdout)
        if isinstance(parsed, dict) and parsed.get("error"):
            return {"ok": False, "error": str(parsed["error"])[:300], "data": None, "elapsed_s": round(time.time() - t0, 2)}
        if proc.returncode != 0 and parsed is None:
            return {"ok": False, "error": (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:300], "data": None, "elapsed_s": round(time.time() - t0, 2)}
        return {"ok": True, "error": None, "data": parsed, "elapsed_s": round(time.time() - t0, 2)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"obelisk query timed out after {timeout}s", "data": None}
    finally:
        try:
            os.unlink(q_path)
        except OSError:
            pass


def scan_candidates(
    *,
    min_msgs: int = 80,
    limit: int = 60,
    include_non_research: bool = False,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Scan Obelisk across all 12+ domains for high-signal research arcs."""
    js = f"""
const rows = sql(`
  SELECT s.id, s.project_path, s.title, s.source, s.started_at, s.ended_at,
         COUNT(m.uuid) AS vis_msgs,
         SUM(CASE WHEN m.role = 'user' THEN 1 ELSE 0 END) AS user_msgs,
         SUM(CASE WHEN m.text LIKE '%证伪%' OR m.text LIKE '%反例%' OR m.text LIKE '%死路%'
                    OR m.text LIKE '%升维%' OR m.text LIKE '%推翻%' OR m.text LIKE '%崩塌%'
                    OR m.text LIKE '%falsif%' OR m.text LIKE '%counterexample%' OR m.text LIKE '%pivot%'
                  THEN 1 ELSE 0 END) AS pivot_hits
  FROM sessions s
  JOIN messages m ON m.session_id = s.id AND m.visibility = 'visible'
  WHERE s.title IS NOT NULL AND s.title != ''
  GROUP BY s.id HAVING vis_msgs >= {int(min_msgs)}
  ORDER BY pivot_hits DESC, vis_msgs DESC LIMIT {int(limit) * 3}
`);
return {{ total_returned: rows.length, rows }};
"""
    res = run_obelisk_query(js, runner=runner)
    if not res["ok"]:
        return res
    filtered: list[dict[str, Any]] = []
    for r in (res["data"] or {}).get("rows") or []:
        bucket = classify_project_bucket(r.get("project_path"), r.get("title"))
        title_s = str(r.get("title") or "").strip()
        if not include_non_research and bucket == "Other":
            continue
        if title_s.startswith("# AGENTS.md instructions"):
            continue
        vis, usr, piv = int(r.get("vis_msgs") or 0), int(r.get("user_msgs") or 0), int(r.get("pivot_hits") or 0)
        score = round(piv * 2.5 + min(usr, 200) * 1.2 + min(vis, 15000) * 0.02, 2)
        filtered.append({
            "session_id": r["id"], "project_bucket": bucket, "project_path": r.get("project_path"),
            "title": title_s[:140], "source": r.get("source"), "started_at": r.get("started_at"),
            "ended_at": r.get("ended_at"), "vis_msgs": vis, "user_msgs": usr, "pivot_hits": piv, "signal_score": score,
        })
    filtered.sort(key=lambda x: x["signal_score"], reverse=True)
    return {"ok": True, "error": None, "candidates": filtered[:limit], "elapsed_s": res.get("elapsed_s", 0.0)}


def _is_noise_message(text: str) -> bool:
    s = (text or "").strip()
    return len(s) < 15 or bool(_NOISE_PREFIX_RE.search(s)) or "<SYSTEM_MESSAGE>" in s[:160] or "<!-- magpie:begin" in s[:200]


def _signal_score_text(text: str, keywords: list[str] | None = None) -> int:
    low = text.lower()
    score = sum(2 for term in _SIGNAL_TERMS if term in low)
    if keywords:
        score += sum(4 for kw in keywords if kw.lower() in low)
    if re.search(r"\d+\.\d+%?|\bpp\b|\bnat\b|AUROC|PSNR|SSIM|sorry|OOD|L\d+", text):
        score += 2
    return score


def export_session_evidence(
    session_id: str,
    *,
    keywords: list[str] | None = None,
    max_items: int = 80,
    max_chars_per_msg: int = 1800,
    out_path: Path | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Export a bounded chronological evidence bundle with exact UUIDs (preserving per-message `session_id`)."""
    js = f"""
const sid = {json.dumps(session_id)};
const meta = sql("SELECT id, title, project_path, source, started_at, ended_at FROM sessions WHERE id = ?", sid);
const msgs = sql(`
  SELECT uuid, session_id, role, timestamp, substr(text, 1, 4000) AS text
  FROM messages
  WHERE session_id = ? AND visibility = 'visible' AND role IN ('user', 'assistant') AND text IS NOT NULL AND length(text) >= 20
  ORDER BY timestamp ASC, rowid ASC
`, sid);
return {{ meta: meta[0] || null, total_msgs: msgs.length, msgs }};
"""
    res = run_obelisk_query(js, timeout=120, runner=runner)
    if not res["ok"]:
        return res
    payload = res["data"] or {}
    meta = payload.get("meta")
    if not meta:
        return {"ok": False, "error": f"session not found: {session_id}"}
    raw_msgs = payload.get("msgs") or []
    cleaned = []
    for idx, m in enumerate(raw_msgs):
        txt = str(m.get("text") or "").strip()
        if _is_noise_message(txt):
            continue
        sc = _signal_score_text(txt, keywords) + (5 if (idx < 6 or idx >= len(raw_msgs) - 8) else 0)
        if m.get("role") == "user" and 25 <= len(txt) <= 2500:
            sc += 4
        if sc >= 3 or len(raw_msgs) <= max_items:
            cleaned.append((idx, sc, m))
    if len(cleaned) > max_items:
        step = max(1, len(cleaned) // max(8, max_items // 4))
        chosen = {cleaned[i][0] for i in range(0, len(cleaned), step)}
        for idx, _sc, _m in sorted(cleaned, key=lambda x: x[1], reverse=True):
            if len(chosen) >= max_items:
                break
            chosen.add(idx)
        selected = sorted([item for item in cleaned if item[0] in chosen], key=lambda x: x[0])
    else:
        selected = sorted(cleaned, key=lambda x: x[0])
    excerpts = [
        {
            "seq": idx,
            "uuid": m["uuid"],
            "session_id": str(m.get("session_id") or meta["id"]),
            "role": m["role"],
            "timestamp": m.get("timestamp"),
            "signal": sc,
            "text": str(m["text"]).strip()[:max_chars_per_msg],
        }
        for idx, sc, m in selected
    ]
    bundle = {
        "session_id": meta["id"], "title": meta.get("title"),
        "project_bucket": classify_project_bucket(meta.get("project_path"), meta.get("title")),
        "project_path": meta.get("project_path"), "source": meta.get("source"),
        "started_at": meta.get("started_at"), "ended_at": meta.get("ended_at"),
        "total_visible_msgs": payload.get("total_msgs", len(raw_msgs)),
        "exported_count": len(excerpts), "keywords": keywords or [], "excerpts": excerpts,
    }
    if out_path is not None:
        _fs.atomic_write_json(out_path, bundle)
    return {"ok": True, "error": None, "bundle": bundle}


def verify_anchors(
    anchor_specs: list[dict[str, Any]],
    *,
    allow_stitched_uuid_lookup: bool = True,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Verify every anchor quote verbatim, resolving stitched Codex `session_id` mismatches cleanly."""
    failures: list[dict[str, Any]] = []
    stitched_resolutions: list[dict[str, Any]] = []
    verified_count = 0
    obelisk_items: list[dict[str, Any]] = []

    for spec in anchor_specs:
        quote = str(spec.get("quote") or "").strip()
        src_file = str(spec.get("source_file") or "").strip()
        sid = str(spec.get("session_id") or "").strip()
        uid = str(spec.get("message_uuid") or "").strip()
        if not quote:
            failures.append({**spec, "reason": "empty anchor quote"})
            continue
        if src_file:
            p = Path(src_file)
            if not p.is_file():
                failures.append({**spec, "reason": f"source_file not found: {src_file}"})
            elif quote_matches_source(quote, p.read_text(encoding="utf-8-sig", errors="replace")):
                verified_count += 1
            else:
                failures.append({**spec, "reason": f"quote not found verbatim in source_file: {src_file}"})
        elif uid:
            obelisk_items.append({**spec, "session_id": sid, "message_uuid": uid})
        else:
            failures.append({**spec, "reason": "anchor missing both message_uuid and source_file"})

    if obelisk_items:
        pairs = list({(x["session_id"], x["message_uuid"]) for x in obelisk_items})
        js = f"""
const pairs = {json.dumps(pairs, ensure_ascii=False)};
const allowFallback = {json.dumps(bool(allow_stitched_uuid_lookup))};
const found = {{}};
const stitched = {{}};
for (const [sid, uid] of pairs) {{
  const key = sid + "::" + uid;
  let rows = sid ? sql("SELECT session_id, text FROM messages WHERE session_id = ? AND uuid = ? LIMIT 1", sid, uid) : [];
  if ((!rows || !rows.length) && allowFallback) {{
    rows = sql("SELECT session_id, text FROM messages WHERE uuid = ? LIMIT 1", uid);
    if (rows && rows.length) stitched[key] = rows[0].session_id || "";
  }}
  found[key] = (rows && rows.length) ? (rows[0].text || "") : null;
}}
return {{ found, stitched }};
"""
        res = run_obelisk_query(js, timeout=120, runner=runner)
        if not res["ok"]:
            return {"ok": False, "verified": verified_count, "total": len(anchor_specs), "stitched_resolutions": stitched_resolutions, "failures": [*failures, {"reason": f"obelisk anchor check failed: {res['error']}"}]}
        data = res["data"] or {}
        found_map = data.get("found") if isinstance(data.get("found"), dict) else data
        stitched_map = data.get("stitched") if isinstance(data.get("stitched"), dict) else {}
        for spec in obelisk_items:
            key = f"{spec['session_id']}::{spec['message_uuid']}"
            raw_text = found_map.get(key)
            if raw_text is None:
                failures.append({**spec, "reason": f"Obelisk message not found ({key})"})
            elif quote_matches_source(spec["quote"], str(raw_text)):
                verified_count += 1
                if key in stitched_map:
                    stitched_resolutions.append({"trace_id": spec.get("trace_id"), "anchor_idx": spec.get("anchor_idx"), "cited_session_id": spec["session_id"], "actual_session_id": stitched_map[key], "message_uuid": spec["message_uuid"]})
            else:
                failures.append({**spec, "reason": f"quote not found verbatim in Obelisk message ({key})"})

    return {"ok": len(failures) == 0, "verified": verified_count, "total": len(anchor_specs), "stitched_resolutions": stitched_resolutions, "failures": failures}


def _check_human_text_leaks(text: str, rel_label: str, errors: list[str], *, check_private_slugs: bool = True) -> None:
    if m := HOST_PATH_RE.search(text):
        errors.append(f"HOST_PATH_LEAK ({rel_label}): matched {m.group(0)!r}")
    if check_private_slugs and (m := PRIVATE_CODENAME_RE.search(text)):
        errors.append(f"PRIVATE_CODENAME_LEAK ({rel_label}): matched {m.group(0)!r}")
    if m := HINDSIGHT_FLUFF_RE.search(text):
        errors.append(f"HINDSIGHT_AI_FLUFF ({rel_label}): matched {m.group(0)!r}")


def _check_repo_hygiene(root: Path, errors: list[str], warnings: list[str]) -> None:
    for rel, limit in (("AGENTS.md", 60), ("NOTEBOOK.md", 40)):
        p = root / rel
        if not p.is_file():
            errors.append(f"HYGIENE_MISSING: {rel}")
        elif (n := len(p.read_text(encoding="utf-8-sig").splitlines())) > limit:
            errors.append(f"BUDGET_OVERFLOW: {rel} has {n} lines (limit <= {limit})")
    for py in (root / "scripts").glob("*.py") if (root / "scripts").is_dir() else ():
        n = len(py.read_text(encoding="utf-8-sig").splitlines())
        if n > 1000:
            errors.append(f"PY_HARD_CAP: {py.relative_to(root)} has {n} lines")
        elif n > 600:
            warnings.append(f"PY_TARGET_SOFT: {py.relative_to(root)} has {n} lines")
    for item in root.rglob("*"):
        if ".git" in item.parts:
            continue
        if item.is_dir() and item.name in FORBIDDEN_DIRS:
            errors.append(f"FORBIDDEN_CACHE_DIR: {item.relative_to(root)}")
        elif item.is_file() and item.suffix.lower() in FORBIDDEN_EXTS:
            errors.append(f"FORBIDDEN_FILE_EXT: {item.relative_to(root)}")


def _audit_with_rds_doc(root: Path, md_files: list[Path], doc_auditor: Callable[..., dict[str, Any]], errors: list[str], warnings: list[str]) -> None:
    """Validate rendered TraceKB markdown via real `rds.doc` `audit_human_document` return keys."""
    for md in md_files:
        if not md.is_file():
            continue
        genre = "readme" if md.name.lower() == "readme.md" else "general"
        try:
            res = doc_auditor(md, genre=genre)
        except Exception as exc:
            warnings.append(f"RDS_DOC_AUDIT_ERR ({md.name}): {exc}")
            continue
        rel = md.relative_to(root)
        for fault in (res.get("sequential_dag") or {}).get("faults") or []:
            errors.append(f"RDS_DOC_AUDIT ({rel}): [{fault.get('code') or 'SEQ_FAULT'}] {fault.get('detail') or fault}")
        for finding in (res.get("ai_smell") or {}).get("findings") or []:
            sev = str(finding.get("severity") or "error").lower()
            msg = f"({rel}): [{finding.get('code') or 'AI_SMELL'}] {finding.get('detail') or finding.get('prefer') or finding}"
            (warnings if sev in ("warn", "advisory") else errors).append(("RDS_DOC_ADV " if sev in ("warn", "advisory") else "RDS_DOC_AUDIT ") + msg)
        for finding in (res.get("archive_readability") or {}).get("findings") or []:
            errors.append(f"RDS_DOC_AUDIT ({rel}): [{finding.get('code') or 'READABILITY'}] {finding.get('prefer') or finding.get('detail') or finding}")
        if res.get("ok") is False and not any(str(rel) in e for e in errors):
            errors.append(f"RDS_DOC_AUDIT ({rel}): audit_human_document returned ok=False")


def run_gate(
    root: Path,
    *,
    validate_fn: Callable[..., list[str]],
    render_fn: Callable[[dict[str, Any]], str],
    load_factsheets_fn: Callable[[Path], list[tuple[Path, dict[str, Any]]]],
    kb_check_fn: Callable[[list[dict[str, Any]]], list[str]] | None = None,
    doc_auditor: Callable[..., dict[str, Any]] | None = None,
    skip_obelisk: bool = False,
    skip_rds_doc: bool = False,
    write_report: bool = True,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Run deterministic Exit-1 TraceKB hygiene, leak, epistemic quarantine, anchor & `rds.doc` checks."""
    errors: list[str] = []
    warnings: list[str] = []
    _check_repo_hygiene(root, errors, warnings)
    if (readme_p := root / "README.md").is_file():
        _check_human_text_leaks(readme_p.read_text(encoding="utf-8-sig"), "README.md", errors, check_private_slugs=False)

    pairs = load_factsheets_fn(root)
    seen_ids: set[str] = set()
    anchor_specs: list[dict[str, Any]] = []
    md_files = [p for p in (root / "README.md", root / "INDEX.md", root / "heuristics" / "AGENT_HEURISTICS.md") if p.is_file()]
    for fs_path, fs in pairs:
        rel = str(fs_path.relative_to(root))
        errs = validate_fn(fs, label=rel)
        errors.extend(errs)
        tid = str(fs.get("trace_id") or "")
        if tid in seen_ids:
            errors.append(f"DUPLICATE_TRACE_ID: {tid}")
        seen_ids.add(tid)
        if errs:
            continue
        md_path = root / "traces" / f"{fs['trace_id']}_{fs['slug']}.md"
        if not md_path.is_file():
            errors.append(f"MISSING_RENDERED_TRACE: {md_path.relative_to(root)}")
        else:
            md_text = md_path.read_text(encoding="utf-8-sig")
            if md_text.replace("\r\n", "\n") != render_fn(fs).replace("\r\n", "\n"):
                errors.append(f"DRIFT_RENDERED_TRACE: {md_path.relative_to(root)}")
            _check_human_text_leaks(md_text, str(md_path.relative_to(root)), errors, check_private_slugs=True)
            md_files.append(md_path)
        deny_re = load_heuristic_deny_re(root)
        for i, h in enumerate(fs["heuristics"]):
            if m := deny_re.search(f"{h['condition_if']} {h['action_do']}"):
                errors.append(f"HEURISTIC_NOT_TRANSFERABLE ({rel} heuristics[{i}]): {m.group(0)!r}")
        for i, anc in enumerate(fs["pivot"]["anchors"]):
            anchor_specs.append({"trace_id": fs["trace_id"], "anchor_idx": i, "quote": anc["quote"], "session_id": anc.get("session_id"), "message_uuid": anc.get("message_uuid"), "source_file": anc.get("source_file")})

    anc_res: dict[str, Any] = {"ok": True, "verified": 0, "total": len(anchor_specs), "stitched_resolutions": [], "failures": []}
    if anchor_specs and not skip_obelisk:
        anc_res = verify_anchors(anchor_specs, runner=runner)
        for f in anc_res["failures"]:
            errors.append(f"ANCHOR_UNVERIFIED (Trace {f.get('trace_id')}#{f.get('anchor_idx')}): {f.get('reason')}")

    if kb_check_fn is not None:
        for name in ("dead_ends.jsonl", "primitives.jsonl", "heuristics.jsonl"):
            p = root / "index" / name
            if p.is_file():
                rows = [json.loads(ln) for ln in p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()]
                for e in kb_check_fn(rows):
                    errors.append(f"RDS_KB_COMPAT ({name}): {e}")
    if not skip_rds_doc and doc_auditor is not None:
        _audit_with_rds_doc(root, md_files, doc_auditor, errors, warnings)
    elif not skip_rds_doc and doc_auditor is None:
        errors.append("RDS_DOC_AUDITOR_NOT_INJECTED: pass rds.doc.gate.audit_human_document (or --skip-rds-doc explicitly)")

    report = {
        "ok": len(errors) == 0, "trace_count": len(pairs), "anchors_verified": anc_res.get("verified", 0),
        "anchors_total": len(anchor_specs), "stitched_resolutions": anc_res.get("stitched_resolutions") or [],
        "error_count": len(errors), "warning_count": len(warnings), "errors": errors, "warnings": warnings,
    }
    if write_report and (root / ".rds").is_dir():
        _fs.atomic_write_json(root / ".rds" / "audit_report.json", report)
    return report


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    dec = json.JSONDecoder()
    pos, best = 0, None
    while pos < len(text):
        idx = text.find("{", pos)
        if idx < 0:
            break
        try:
            obj, end = dec.raw_decode(text, idx)
            if isinstance(obj, dict) and "trace_id" in obj and "dead_ends" in obj:
                best = obj
            pos = end
        except ValueError:
            pos = idx + 1
    return best


def build_distill_prompt(
    root: Path,
    *,
    trace_id: str,
    slug: str,
    project: str,
    session_id: str,
    focus: str,
    evidence_path: Path,
    primary_truth_paths: list[str] | None = None,
    repair_feedback: str = "",
) -> str:
    spec_path = root / "skills" / "reasoning-trace-distiller" / "references" / "distiller-prompt.md"
    spec_text = spec_path.read_text(encoding="utf-8-sig") if spec_path.is_file() else ""
    primary_lines = "\n".join(f"- {p}" for p in (primary_truth_paths or [])) or "- (evidence bundle only)"
    repair_block = f"\n---\n# Fix these gate errors before re-emitting JSON:\n{repair_feedback}\n" if repair_feedback else ""
    return (
        f"{spec_text}\n\n---\n# Distillation Task\n"
        f"- trace_id: `{trace_id}` | slug: `{slug}` | project: `{project}` | session_id: `{session_id}`\n"
        f"- focus: {focus}\n- evidence bundle: `{evidence_path}`\n- primary truth files:\n{primary_lines}\n"
        "- Preserve each anchor's exact `session_id` from the evidence bundle (important for stitched Codex sessions).\n"
        "- Return one strict JSON object matching `TraceFactSheet` with verbatim 12..360 char quotes.\n"
        f"{repair_block}"
    )


def distill_one(
    root: Path,
    spec: dict[str, Any],
    *,
    validate_fn: Callable[..., list[str]],
    render_fn: Callable[[dict[str, Any]], str],
    worker_runner: Callable[..., tuple[int, str, str]] | None = None,
    model: str = "stepthesis/step-5",
    timeout_sec: int = 240,
    max_attempts: int = 2,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Distill one session into a validated `TraceFactSheet` preserving stitched anchor `session_id`s."""
    tid, slug, project, sid = str(spec["trace_id"]), str(spec["slug"]), str(spec["project"]), str(spec["session_id"])
    if worker_runner is None:
        return {"trace_id": tid, "ok": False, "error": "worker_runner not provided (inject rds.compute dispatch caller)"}
    ev_path = root / ".rds" / "evidence_cache" / f"{tid}_{slug}.json"
    if not ev_path.is_file():
        exp = export_session_evidence(sid, keywords=spec.get("keywords"), max_items=int(spec.get("max_items", 65)), out_path=ev_path, runner=runner)
        if not exp["ok"]:
            return {"trace_id": tid, "ok": False, "error": f"evidence export failed: {exp['error']}"}
    tmp_dir = root / ".rds" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    feedback = last_err = ""
    for attempt in range(1, max(1, max_attempts) + 1):
        prompt = build_distill_prompt(root, trace_id=tid, slug=slug, project=project, session_id=sid, focus=str(spec.get("focus") or slug), evidence_path=ev_path, primary_truth_paths=spec.get("primary_truth_paths") or [], repair_feedback=feedback)
        pf, of = tmp_dir / f"prompt_{tid}_a{attempt}.md", tmp_dir / f"reply_{tid}_a{attempt}.txt"
        _fs.atomic_write_text(pf, prompt)
        rc, reply, err_tail = worker_runner(root=root, prompt_file=pf, out_file=of, task_id=f"trace-{tid}-a{attempt}", model=model, timeout_sec=timeout_sec)
        obj = _extract_json_object(reply)
        if obj is None:
            last_err = f"attempt {attempt}: no valid JSON (rc={rc}) {err_tail}"
            feedback = f"No valid TraceFactSheet JSON parsed (rc={rc})."
            continue
        obj.update({"trace_id": tid, "slug": slug, "project": project})
        prob = obj.get("problem")
        if isinstance(prob, dict):
            for k in ("core_goal", "invariants", "baselines_and_metrics"):
                if isinstance(prob.get(k), list):
                    prob[k] = "；".join(str(x).strip().rstrip("。；;") for x in prob[k] if str(x).strip()) + "。"
        pv = obj.get("pivot")
        if isinstance(pv, dict):
            if "why_stopping_patching" in pv and not pv.get("why_stop_patching"):
                pv["why_stop_patching"] = pv.pop("why_stopping_patching")
            if isinstance(pv.get("core_equations"), str):
                pv["core_equations"] = [pv["core_equations"]]
            for anc in pv.get("anchors") or []:
                # Stitched Codex sessions: Obelisk lookup key stays on parent `session_id` (41113b3 fix).
                if isinstance(anc, dict) and not anc.get("source_file") and anc.get("message_uuid"):
                    anc["session_id"] = sid
        prov = obj.setdefault("provenance", {})
        if isinstance(prov, dict):
            prov.setdefault("session_ids", [sid])
            if sid not in prov["session_ids"]:
                prov["session_ids"].insert(0, sid)
            prov.setdefault("distilled_at", "2027-01-01")
            prov["distilled_by"] = f"tracekb-distill:{model}"
        errs = validate_fn(obj, label=f"{tid}_{slug}")
        if not errs:
            md = render_fn(obj)
            _check_human_text_leaks(md, f"{tid}_{slug}.md", errs, check_private_slugs=True)
            deny_re = load_heuristic_deny_re(root)
            for i, h in enumerate(obj["heuristics"]):
                if m := deny_re.search(f"{h['condition_if']} {h['action_do']}"):
                    errs.append(f"HEURISTIC_NOT_TRANSFERABLE heuristics[{i}]: {m.group(0)!r}")
        if not errs:
            anc_specs = [{"trace_id": tid, "anchor_idx": i, "quote": a["quote"], "session_id": a.get("session_id"), "message_uuid": a.get("message_uuid"), "source_file": a.get("source_file")} for i, a in enumerate(obj["pivot"]["anchors"])]
            for f in verify_anchors(anc_specs, runner=runner).get("failures") or []:
                errs.append(f"ANCHOR_UNVERIFIED #{f.get('anchor_idx')}: {f.get('reason')}")
        if not errs:
            out_fs = root / "factsheets" / f"{tid}_{slug}.json"
            _fs.atomic_write_json(out_fs, obj)
            return {"trace_id": tid, "ok": True, "attempts": attempt, "factsheet": str(out_fs)}
        last_err = f"attempt {attempt}: " + "; ".join(errs[:6])
        feedback = "\n".join(f"- {e}" for e in errs[:10])
    return {"trace_id": tid, "ok": False, "error": last_err}


def distill_batch(
    root: Path,
    manifest_path: Path,
    *,
    validate_fn: Callable[..., list[str]],
    render_fn: Callable[[dict[str, Any]], str],
    worker_runner: Callable[..., tuple[int, str, str]] | None = None,
    max_workers: int = 4,
    model: str = "stepthesis/step-5",
) -> list[dict[str, Any]]:
    specs = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if not isinstance(specs, list):
        raise ValueError("distill manifest must be a JSON list of trace specs")
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as pool:
        futs = [pool.submit(distill_one, root, sp, validate_fn=validate_fn, render_fn=render_fn, worker_runner=worker_runner, model=model) for sp in specs]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda x: str(x.get("trace_id") or ""))
    return results
