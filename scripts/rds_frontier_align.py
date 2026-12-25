"""Automated External Frontier Brain: cross-subfield query expansion, live literature grounding, and non-blocking Hook injection.

Portable & opt-in: disabled by default when `profile.json -> frontier_alignment.enabled` is unset/false.
When enabled, runs the user's configured `frontier-worker` behind a 3-step grounded pipeline:
  1. Cross-subfield query expansion (translating internal jargon into venue terminology).
  2. Live arXiv/OpenAlex/S2 retrieval + local frontier/KB anti-reinvention lookup.
  3. Grounded anti-silo synthesis (SOTA horizon, originality/collision audit, must-cite baselines
     with venue+year, unifying lens, and actionable transfers) with strict ID anti-hallucination filter.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_domains  # noqa: E402
import rds_frontier  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_hook_signals  # noqa: E402
import rds_profile  # noqa: E402
import rds_workspace  # noqa: E402


def _fw():
    import rds_frontier_worker as fw
    return fw

DEFAULT_ALIGNMENT_CFG: dict[str, Any] = {
    "enabled": False,
    "auto_spawn": False,
    "days": 365,
    "max_papers": 10,
    "cooldown_sec": 300,
    "ttl_hours": 12.0,
    "auto_save_papers": False,
}

_TRIGGER_RE = re.compile(
    r"(?:"
    r"新架构|新机制|新方法|新损失|改模型|改架构|设计.{0,6}(?:模块|算子|损失|框架|方法)|"
    r"立项|开题|换路线|换方向|破局|卡住|瓶颈|怎么提分|怎么做得更好|没过\d+|"
    r"研究.{0,22}(?:影响|机制|效应|边界|原理|泛化|校准|关系)|探讨.{0,14}(?:机制|影响|边界)|"
    r"学界|前沿|最新进展|闭门造车|先例|撞车|有没有人做过|查文献|找研究|找缺口|邻近领域|流形学习|表征学习|站在.{0,4}肩膀|借鉴|参考.{0,4}论文|"
    r"原创|原创贡献|相关工作|强基线|顶会|大发现|碎片|融合|升维|"
    r"新定理|猜想|反例|证明思路|下界|上界|系统瓶颈|调度算法|尾延迟|编译器优化|"
    r"\b(?:new\s+(?:architecture|mechanism|loss|method|framework|theorem|conjecture|bound|scheduler|allocator)|"
    r"propose\s+(?:a|an|our)|study\s+how|investigate\s+(?:how|whether)|how\s+does\b.{1,40}\baffect|state\s+of\s+the\s+art|\bsota\b|prior\s+art|"
    r"recent\s+papers?|related\s+work|literature|novelty|originality|"
    r"build\s+on|combine\s+with|push\s+further|bottleneck|pivot|stuck|unifying|"
    r"(?:lower|upper)\s+bound|counterexample|tail\s+latency|compiler\s+pass|"
    r"(?:strong|missing|compare|beat|must-cite)\s+baselines?|"
    r"(?:iclr|icml|neurips|acl|emnlp|cvpr|osdi|sosp|asplos|mlsys|vldb|stoc|focs)\s+"
    r"(?:202\d|papers?|baselines?|prior|work|submission|review))\b"
    r")",
    re.I,
)
_SKIP_NOISE_RE = re.compile(
    r"^(?:\s*(?:git\s|gh\s|pytest\b|/compact\b|rds\s+sync\b)|"
    r"\s*(?:ok|yes|no|好的|收到|行|可以|[ab12])[.,!。！\s]*$|"
    r"\s*(?:please\s+)?(?:format|indent|lint|rename|fix\s+typo|reformat)\b)",
    re.I,
)
_TOOLING_META_SKIP_RE = re.compile(
    r"(?:双语\s*HTML|中文\s*PDF|折叠.*英文|(?:工作流|门禁|钩子).*(?:优化|改进|摩擦|升级|清理)|"
    r"\b(?:readme|changelog|pull\s+request|git\s+pr|plain_check|section_brief|bilingual_html|skill\.md|"
    r"workflow\s+(?:polish|friction|upgrade|hook)|rds\s+(?:brief|bilingual|plain|sync|pr))\b)",
    re.I,
)
_SOFT_STYLE_META_SKIP_RE = re.compile(
    r"(?:去\s*AI\s*味|艺术美感|"
    r"(?:优化|改进|调整|修复|检查).{0,10}(?:写作(?:风格|润色|规范|习惯|摩擦|框架)|论文(?:润色|排版|画图|美学)|科研图(?:美学|构图|遮挡|规范))|"
    r"\b(?:fix|improve|audit|polish|tune)\s+(?:our\s+|my\s+|the\s+)?(?:paper\s+)?(?:writing\s+style|figure\s+aesthetics|prose\s+polish|latex\s+layout)\b)",
    re.I,
)
_SCI_RESEARCH_OBJECT_RE = re.compile(
    r"(?:\b(?:transformer|llm|calibration|world\s+model|loss\s+function|gradient|manifold|generalization|"
    r"ablation|benchmark|theorem|lemma|proof|conjecture|counterexample|complexity|bounds?|convergence|"
    r"optimizer|encoder|decoder|latent|ood|kernel|compiler|scheduler|allocator|latency|throughput|"
    r"concurrency|distributed|cache|memory|syscall|consensus)\b|"
    r"校准|损失函数|梯度|流形|泛化|消融|收敛|优化器|表征|世界模型|分布外|"
    r"定理|引理|证明|猜想|反例|复杂度|上下界|内核|编译器|调度器|分配器|延迟|吞吐|并发|分布式|缓存|一致性)",
    re.I,
)


def alignment_config(profile: dict[str, Any] | None = None) -> dict[str, Any]:
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    raw = prof.get("frontier_alignment")
    cfg = dict(DEFAULT_ALIGNMENT_CFG)
    if isinstance(raw, dict):
        for k in DEFAULT_ALIGNMENT_CFG:
            if k in raw and raw[k] is not None:
                cfg[k] = raw[k]
    cfg["enabled"] = bool(cfg["enabled"])
    cfg["auto_spawn"] = bool(cfg["auto_spawn"])
    cfg["auto_save_papers"] = bool(cfg["auto_save_papers"])
    try:
        cfg["days"] = max(7, int(cfg["days"]))
    except (TypeError, ValueError):
        cfg["days"] = 365
    try:
        cfg["max_papers"] = max(3, min(25, int(cfg["max_papers"])))
    except (TypeError, ValueError):
        cfg["max_papers"] = 10
    try:
        cfg["cooldown_sec"] = max(10, int(cfg["cooldown_sec"]))
    except (TypeError, ValueError):
        cfg["cooldown_sec"] = 300
    try:
        cfg["ttl_hours"] = max(0.5, float(cfg["ttl_hours"]))
    except (TypeError, ValueError):
        cfg["ttl_hours"] = 12.0
    return cfg


def should_trigger_alignment(prompt: str) -> bool:
    txt = (prompt or "").strip()
    min_len = 2 if re.search(r"[\u4e00-\u9fff]", txt) else 8
    if len(txt) < min_len or _SKIP_NOISE_RE.search(txt) or _TOOLING_META_SKIP_RE.search(txt):
        return False
    if _SOFT_STYLE_META_SKIP_RE.search(txt) and not _SCI_RESEARCH_OBJECT_RE.search(txt):
        return False
    return bool(_TRIGGER_RE.search(txt))


def _offload_stats_path() -> Path:
    custom = os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip()
    base = Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds")
    return base / "offload_stats.jsonl"


def record_offload_event(kind: str, model: str, *, transport: str = "", meta: dict[str, Any] | None = None) -> None:
    if not model or "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_QUOTA_CACHE_DIR"):
        return
    p = _offload_stats_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": _dt.datetime.now().isoformat(timespec="seconds"),
            "kind": kind,
            "model": model,
            "transport": transport,
            **(meta or {}),
        }
        with p.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def summarize_offload_stats(days: int = 7) -> dict[str, Any]:
    p = _offload_stats_path()
    if not p.is_file():
        return {"total": 0, "days": days, "by_model": {}, "by_kind": {}}
    cutoff = _dt.datetime.now() - _dt.timedelta(days=max(1, int(days)))
    by_model: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    total = 0
    try:
        for line in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            ts_raw = str(obj.get("ts") or "")
            try:
                ts = _dt.datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                if ts.tzinfo is not None:
                    ts = ts.astimezone().replace(tzinfo=None)
                if ts < cutoff:
                    continue
            except ValueError:
                pass
            m = str(obj.get("model") or "unknown").strip() or "unknown"
            k = str(obj.get("kind") or "other").strip() or "other"
            by_model[m] = by_model.get(m, 0) + 1
            by_kind[k] = by_kind.get(k, 0) + 1
            total += 1
    except OSError:
        pass
    return {"total": total, "days": days, "by_model": by_model, "by_kind": by_kind}


def _trim_clean(text: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= limit:
        return s
    cut = s[: limit - 1].rsplit(" ", 1)[0] if " " in s[: limit - 1] else s[: limit - 1]
    return (cut if len(cut) >= limit // 2 else s[: limit - 1]).rstrip(" ,;:") + "…"


def _align_latest_path(root: Path) -> Path:
    return root / ".rds" / "frontier_align_latest.json"


def _align_status_path(root: Path) -> Path:
    return root / ".rds" / "frontier_align_status.json"


def _read_json(path: Path) -> dict[str, Any]:
    return rds_fs_util.read_json_safe(path) or {}


def _pid_alive(pid: int) -> bool:
    return rds_fs_util.pid_alive(pid, default_invalid=False)


def _fallback_queries(query: str, ctx: str) -> list[str]:
    q = (query or "").strip()
    out = [q] if q else []
    ascii_terms = re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", f"{q} {ctx[:400]}")
    stop = {"the", "and", "for", "with", "that", "this", "from", "our", "use", "using", "via", "into", "goal", "md"}
    uniq = [t for t in dict.fromkeys(ascii_terms) if t.lower() not in stop]
    if len(uniq) >= 3:
        cand = " ".join(uniq[:6])
        if cand.lower() != q.lower():
            out.append(cand)
    return out[:3] or ["machine learning reasoning"]


def _expand_queries(
    query: str,
    ctx: str,
    target: dict[str, str],
    *,
    root: Path,
    domain: str = "ml",
    caller: Callable[..., tuple[str, str]] | None = None,
) -> tuple[list[str], str]:
    """Step 1: Translate internal jargon into 2-3 cross-subfield academic search queries."""
    if target.get("transport") == "deterministic" and caller is None:
        return _fallback_queries(query, ctx), ""
    dom_label = rds_domains.get_domain_pack(domain)["label"]
    prompt = (
        "Translate this research question/bottleneck into 3 concise English academic search queries "
        "(2-4 keywords each, optimized for arXiv/OpenAlex/Semantic Scholar boolean AND matching). "
        "Include adjacent subfields that may have studied the same structural problem under different names.\n"
        f"Research Domain: {dom_label} ({domain})\n"
        f"Question/Mechanism: {query[:600]}\n"
        + (f"Project Context:\n{ctx[:900]}\n" if ctx else "")
        + 'Output ONLY JSON: {"queries": ["query 1", "query 2", "query 3"]}'
    )
    fw = _fw()
    fn = caller or fw._call_llm_text
    raw, err = fn(prompt, target, cwd=root, timeout=60, max_tokens=None)
    parsed = fw._extract_json_payload(raw) if raw else None
    queries: list[str] = []
    if isinstance(parsed, dict) and isinstance(parsed.get("queries"), list):
        for item in parsed["queries"]:
            s = str(item or "").strip()
            if s and s not in queries:
                queries.append(s[:120])
    if not queries:
        queries = _fallback_queries(query, ctx)
    return queries[:3], err


def _deterministic_alignment(query: str, candidates: list[dict[str, Any]], anti_re: dict[str, Any]) -> dict[str, Any]:
    top = candidates[:4]
    if top:
        horizon = "; ".join(f"{c['id']} ({c.get('date', '')[:4]}): {c['title'][:75]}" for c in top[:2])
        rel = "extendable" if len(top) >= 2 else "complementary"
        baselines = [
            {
                "id": c["id"],
                "title": c["title"][:90],
                "venue_year": c.get("date", "")[:4] or "recent",
                "role": "shoulder",
                "why": "Top lexical match from live scan",
            }
            for c in top[:3]
        ]
        borrow = [f"Inspect reusable primitive/eval setup from {b['id']} ({b['venue_year']})." for b in baselines[:2]]
    else:
        horizon = "No live candidate papers fetched (offline/empty scan); inspect local frontier ledger."
        rel = "complementary"
        baselines = []
        borrow = []
    kb_n = len(anti_re.get("internal_kb_matches") or [])
    return {
        "sota_horizon": horizon,
        "field_relation": rel,
        "borrowable_primitives": borrow,
        "known_traps_to_skip": [],
        "prior_weaknesses_and_our_edge": [],
        "open_gap_to_win": f"Offline fallback matched {len(candidates)} candidates and {kb_n} local KB entries for '{query[:80]}'.",
        "must_cite_baselines": baselines,
        "unifying_lens": "",
        "new_papers_to_save": [],
    }


def align_frontier(
    query: str,
    *,
    project_root: Path | None = None,
    days: int = 365,
    max_papers: int = 10,
    model: str = "",
    auto_save: bool = True,
    dry_run: bool = False,
    profile: dict[str, Any] | None = None,
    fetcher: Callable[..., dict[str, Any]] | None = None,
    caller: Callable[..., tuple[str, str]] | None = None,
    allow_network: bool = True,
    domain: str | None = None,
) -> dict[str, Any]:
    """Run 3-step grounded External Frontier Alignment and persist `.rds/frontier_align_latest.json`."""
    root = (project_root or Path.cwd()).resolve()
    eff_domain = (
        rds_domains.normalize_domain(domain)
        if domain
        else rds_domains.resolve_project_domain(root)
    )
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    fw = _fw()
    target = fw.resolve_worker_target(model=model, profile=prof, allow_network=allow_network)
    now_iso = _dt.datetime.now().isoformat(timespec="seconds")
    st_path = _align_status_path(root)
    if not dry_run:
        fw._write_json(st_path, {"kind": "align", "status": "running", "pid": os.getpid(), "started_at": now_iso, "query": query[:200], "model": target["model"]})

    ctx = fw._read_project_context(root)
    expanded_queries, expand_err = _expand_queries(query, ctx, target, root=root, domain=eff_domain, caller=caller)
    max_cap = max(0, int(max_papers))
    per_q = max(1, min(8, max_cap)) if max_cap > 0 else 0
    by_id: dict[str, dict[str, Any]] = {}

    def _add_candidate(item: dict[str, Any], eq: str, default_src: str = "arxiv") -> None:
        if len(by_id) >= max_cap:
            return
        pid = rds_frontier.normalize_paper_id(str(item.get("id") or ""))
        if not pid or pid in by_id:
            return
        by_id[pid] = {
            "id": pid,
            "title": str(item.get("title") or "")[:180],
            "date": str(item.get("date") or "")[:10],
            "summary": str(item.get("abstract") or item.get("summary") or item.get("finding") or "")[:360],
            "url": str(item.get("url") or ""),
            "source": str(item.get("source") or default_src),
            "matched_query": eq,
        }

    def _pack_items(pack: dict[str, Any] | None) -> list[dict[str, Any]]:
        if not isinstance(pack, dict):
            return []
        return [
            x for x in (
                list(pack.get("new_papers") or [])
                + list(pack.get("unseen") or [])
                + list(pack.get("already_known") or [])
            )
            if isinstance(x, dict)
        ]

    if fetcher is not None:
        for eq in expanded_queries:
            try:
                pack = fetcher(eq, days=days, max_papers=per_q, project_root=root)
            except Exception:
                continue
            for item in _pack_items(pack):
                _add_candidate(item, eq)
                if len(by_id) >= max_cap:
                    break
            if len(by_id) >= max_cap:
                break
    elif allow_network:
        def _fast_arxiv(eq: str) -> tuple[str, list[dict[str, Any]]]:
            try:
                rows = rds_frontier.fetch_arxiv_recent(eq, days=days, max_results=per_q, timeout=15)
                if not rows:
                    short_words = re.findall(r"[A-Za-z0-9_-]{2,}", eq)[:2]
                    if len(short_words) >= 2 and " ".join(short_words).lower() != eq.lower():
                        rows = rds_frontier.fetch_arxiv_recent(" ".join(short_words), days=days, max_results=per_q, timeout=15)
                return eq, rows
            except Exception:
                return eq, []

        with ThreadPoolExecutor(max_workers=min(3, max(1, len(expanded_queries)))) as ex:
            for eq, rows in ex.map(_fast_arxiv, expanded_queries):
                for item in rows:
                    _add_candidate(item, eq)
                    if len(by_id) >= max_cap:
                        break
        if (len(by_id) < min(3, max_cap) or (eff_domain != "ml" and len(by_id) < max_cap)) and expanded_queries:
            try:
                pack = rds_frontier.scan_external_frontier(
                    expanded_queries[0], days=days, max_papers=per_q, project_root=root, domain=eff_domain,
                )
                for item in _pack_items(pack):
                    _add_candidate(item, expanded_queries[0], default_src=str(item.get("source") or "openalex"))
            except Exception:
                pass

    anti_re = rds_frontier.check_anti_reinvention(query, project_root=root)
    for ext in (anti_re.get("external_matches") or [])[:5]:
        if len(by_id) >= max_cap:
            break
        pid = rds_frontier.normalize_paper_id(str(ext.get("id") or ""))
        if pid and pid not in by_id:
            by_id[pid] = {
                "id": pid,
                "title": str(ext.get("title") or "")[:180],
                "date": str(ext.get("date") or "")[:10],
                "summary": str(ext.get("finding") or "")[:360],
                "url": str(ext.get("url") or ""),
                "source": "local_frontier",
                "matched_query": query,
            }
    candidates = list(by_id.values())[:max_cap]
    worker_error = expand_err
    alignment: dict[str, Any] | None = None
    if target.get("transport") != "deterministic" or caller is not None:
        cand_blob = json.dumps(candidates, ensure_ascii=False)
        kb_blob = json.dumps(
            [{"id": k.get("id"), "kind": k.get("kind"), "statement": str(k.get("statement") or "")[:180]} for k in (anti_re.get("internal_kb_matches") or [])[:5]],
            ensure_ascii=False,
        )
        synth_prompt = (
            "You are a constructive research horizon partner helping a scientist STAND ON THE SHOULDERS OF GIANTS—"
            "skipping solved sub-problems and known dead ends to build something stronger, NOT issuing defensive panic or telling them to shrink/abandon their ambition.\n"
            f"Researcher Query / Proposal: {query[:700]}\n"
            + (f"Project Context:\n{ctx[:1100]}\n" if ctx else "")
            + f"Expanded Cross-Subfield Queries: {json.dumps(expanded_queries, ensure_ascii=False)}\n"
            f"Verified Retrieved Papers (ONLY cite IDs from this list; if citing background prior not listed, mark '[prior-unverified]'):\n{cand_blob}\n"
            f"Local KB Matches:\n{kb_blob}\n\n"
            "Focus on: (1) concrete building blocks we can directly borrow/combine to move faster & higher, "
            "(2) failure modes/traps recent work already exposed so we skip them, "
            "(3) concrete structural weaknesses or unmet assumptions in the retrieved papers and how our work can measurably beat them, "
            "(4) the exact open boundary where current papers stop and how our direction can push further, "
            "(5) neutral differentiation & must-cite comparators (use impact='reuse'/'anchor'/'gap'/'dead_end' by default; reserve 'threat' ONLY for near-duplicates).\n"
            "Return ONLY valid JSON matching:\n"
            '{"sota_horizon": "<1-2 concise sentences citing real IDs + venue/year + what the frontier has unlocked>", '
            '"field_relation": "extendable|complementary|overlapping", '
            '"borrowable_primitives": ["<1-3 specific operators/proofs/benchmarks/tricks from retrieved papers we can directly stand on or combine>"], '
            '"known_traps_to_skip": ["<1-2 concrete failure modes or dead ends already exposed by recent work>"], '
            '"prior_weaknesses_and_our_edge": [{"paper_id": "<exact candidate ID>", '
            '"weakness": "<concrete structural limitation or failure regime>", '
            '"how_we_beat_it": "<exact mechanism or experiment by which we can do measurably better>"}], '
            '"open_gap_to_win": "<1-2 sentences: where retrieved work stops and how our mechanism can combine with or push past it>", '
            '"must_cite_baselines": [{"id": "<exact candidate ID>", "title": "<short>", '
            '"venue_year": "<e.g. ICLR 2025 or arXiv 2026>", "role": "shoulder|comparator|overlap", "why": "<1 sentence>"}], '
            '"unifying_lens": "<1 sentence tying scattered project findings to the field open structural question>", '
            '"new_papers_to_save": [{"id": "<exact candidate ID>", "finding": "<1-sentence concrete takeaway>", "impact": "reuse|anchor|gap|dead_end|threat"}]}'
        )
        fn = caller or fw._call_llm_text
        raw, err = fn(synth_prompt, target, cwd=root, timeout=120, max_tokens=None)
        if err:
            worker_error = err
        elif not (raw or "").strip():
            worker_error = "empty_worker_content"
        parsed = fw._extract_json_payload(raw) if raw else None
        if isinstance(parsed, dict) and (parsed.get("sota_horizon") or parsed.get("open_gap_to_win")):
            rel = str(parsed.get("field_relation") or "").lower().strip()
            if rel not in ("extendable", "complementary", "overlapping"):
                old_risk = str(parsed.get("collision_risk") or "").lower().strip()
                rel = {"high": "overlapping", "medium": "extendable", "low": "complementary"}.get(old_risk, "extendable")
            borrow_raw = parsed.get("borrowable_primitives") or parsed.get("actionable_transfers") or []
            traps_raw = parsed.get("known_traps_to_skip") or []
            weak_raw = parsed.get("prior_weaknesses_and_our_edge") or []
            gap_raw = parsed.get("open_gap_to_win") or parsed.get("originality_audit") or ""
            rejected_pre: list[str] = []

            def _sanitize_text_ids(txt: str) -> str:
                raw_t = txt or ""
                doi_spans = [m.span() for m in rds_frontier._DOI_RE.finditer(raw_t)]

                def _rep_ax(m: re.Match[str]) -> str:
                    if any(a <= m.start() < b for a, b in doi_spans) and "arxiv" not in m.group(0).lower():
                        return m.group(0)
                    nid = f"arxiv:{m.group(1)}"
                    if nid not in by_id:
                        rejected_pre.append(nid)
                        return "[unverified-ref]"
                    return m.group(0)

                def _rep_ext(m: re.Match[str]) -> str:
                    nid = rds_frontier.normalize_paper_id(m.group(0))
                    if nid and nid not in by_id:
                        rejected_pre.append(nid)
                        return "[unverified-ref]"
                    return m.group(0)

                out_s = rds_frontier._ARXIV_ID_RE.sub(_rep_ax, raw_t)
                out_s = rds_frontier._DOI_RE.sub(_rep_ext, out_s)
                return rds_frontier._OPENALEX_ID_RE.sub(_rep_ext, out_s)

            verified_weaks: list[dict[str, str]] = []
            for w in weak_raw[:5]:
                if not (isinstance(w, dict) and str(w.get("weakness") or "").strip() and str(w.get("how_we_beat_it") or "").strip()):
                    continue
                raw_wpid = str(w.get("paper_id") or w.get("id") or "").strip()
                all_ids = [f"arxiv:{m}" for m in rds_frontier._ARXIV_ID_RE.findall(raw_wpid)]
                if all_ids:
                    bad_ids = [x for x in all_ids if x not in by_id]
                    if bad_ids or len(set(all_ids)) != 1:
                        rejected_pre.extend(bad_ids or all_ids)
                        continue
                    wpid = all_ids[0]
                else:
                    wpid = rds_frontier.normalize_paper_id(raw_wpid)
                    if not wpid or wpid not in by_id:
                        if wpid:
                            rejected_pre.append(wpid)
                        continue
                disp_pid = raw_wpid if (all_ids and raw_wpid.lower().startswith("arxiv:")) else wpid
                verified_weaks.append({
                    "paper_id": disp_pid[:40],
                    "weakness": _trim_clean(_sanitize_text_ids(str(w.get("weakness") or "")), 200),
                    "how_we_beat_it": _trim_clean(_sanitize_text_ids(str(w.get("how_we_beat_it") or "")), 220),
                })
                if len(verified_weaks) >= 3:
                    break
            verified_bases: list[dict[str, str]] = []
            for b in (parsed.get("must_cite_baselines") or [])[:6]:
                if not (isinstance(b, dict) and b.get("id")):
                    continue
                bpid = rds_frontier.normalize_paper_id(str(b.get("id") or ""))
                src_b = by_id.get(bpid)
                if src_b is None:
                    if bpid:
                        rejected_pre.append(bpid)
                    continue
                verified_bases.append({
                    "id": bpid[:40],
                    "title": _trim_clean(_sanitize_text_ids(str(src_b.get("title") or b.get("title") or "")), 110),
                    "venue_year": _trim_clean(_sanitize_text_ids(str(b.get("venue_year") or (src_b.get("date") or "")[:4] or "recent")), 30),
                    "role": _trim_clean(_sanitize_text_ids(str(b.get("role") or "comparator")), 20),
                    "why": _trim_clean(_sanitize_text_ids(str(b.get("why") or "")), 200),
                })
                if len(verified_bases) >= 4:
                    break
            verified_to_save: list[dict[str, Any]] = []
            seen_save_ids: set[str] = set()
            for item in (parsed.get("new_papers_to_save") or []):
                if not isinstance(item, dict):
                    continue
                spid = rds_frontier.normalize_paper_id(str(item.get("id") or ""))
                if not spid or spid not in by_id:
                    if spid:
                        rejected_pre.append(spid)
                    continue
                if spid in seen_save_ids:
                    continue
                seen_save_ids.add(spid)
                clean_item = {
                    k: (_sanitize_text_ids(v) if isinstance(v, str) else v)
                    for k, v in item.items()
                }
                verified_to_save.append({**clean_item, "id": spid, "title": _sanitize_text_ids(str(by_id[spid]["title"]))})
            alignment = {
                "sota_horizon": _trim_clean(_sanitize_text_ids(str(parsed.get("sota_horizon") or "")), 520),
                "field_relation": rel,
                "borrowable_primitives": [_trim_clean(_sanitize_text_ids(str(x)), 280) for x in borrow_raw[:3] if str(x).strip()],
                "known_traps_to_skip": [_trim_clean(_sanitize_text_ids(str(x)), 260) for x in traps_raw[:2] if str(x).strip()],
                "prior_weaknesses_and_our_edge": verified_weaks,
                "open_gap_to_win": _trim_clean(_sanitize_text_ids(str(gap_raw)), 480),
                "must_cite_baselines": verified_bases,
                "unifying_lens": _trim_clean(_sanitize_text_ids(str(parsed.get("unifying_lens") or "")), 340),
                "new_papers_to_save": verified_to_save,
                "_rejected_pre": rejected_pre,
            }
    if alignment is None:
        alignment = _deterministic_alignment(query, candidates, anti_re)
    saved_ids: list[str] = []
    rejected_hallucinated: list[str] = list(dict.fromkeys(alignment.pop("_rejected_pre", [])))
    if auto_save and not dry_run:
        tgt_file = rds_frontier.default_write_target("frontier", project_root=root, scope="auto", profile=prof)
        for item in (alignment.get("new_papers_to_save") or [])[:5]:
            if not isinstance(item, dict):
                continue
            pid = rds_frontier.normalize_paper_id(str(item.get("id") or ""))
            if not pid:
                continue
            src = by_id.get(pid)
            if src is None:
                rejected_hallucinated.append(pid)
                continue
            if src.get("source") == "local_frontier":
                continue
            finding = str(item.get("finding") or src.get("summary") or "").strip()[:260]
            raw_imp = str(item.get("impact") or "anchor").lower().strip()
            imp_alias = {"high": "anchor", "collision": "threat", "medium": "reuse", "low": "reuse"}
            impact = raw_imp if raw_imp in rds_frontier.VALID_IMPACTS else imp_alias.get(raw_imp, "anchor")
            rds_frontier.add_frontier_entry(
                tgt_file,
                paper_id=pid,
                title=src["title"],
                finding=finding,
                track=root.name,
                date=src.get("date") or _dt.date.today().isoformat(),
                impact=impact,
                url=src.get("url") or "",
            )
            saved_ids.append(pid)

    align_id = hashlib.sha256(f"{now_iso}:{query}:{len(candidates)}".encode("utf-8")).hexdigest()[:12]
    record = {
        "align_id": align_id,
        "domain": eff_domain,
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "query": query[:300],
        "query_sig": hashlib.sha256(query.strip().lower().encode("utf-8")).hexdigest()[:16],
        "expanded_queries": expanded_queries,
        "worker_model": target["model"],
        "worker_transport": target["transport"],
        "worker_reason": target["reason"],
        "worker_error": worker_error,
        "papers_considered": len(candidates),
        "saved_ids": saved_ids,
        "rejected_hallucinated_ids": rejected_hallucinated,
        "alignment": alignment,
    }
    if not dry_run:
        fw._write_json(_align_latest_path(root), record)
        fw._write_json(st_path, {
            "kind": "align", "status": "done", "pid": os.getpid(),
            "finished_at": record["generated_at"], "align_id": align_id,
            "query": query[:200], "model": target["model"], "papers": len(candidates), "saved": len(saved_ids),
        })
        record_offload_event("frontier_align", target["model"], transport=target["transport"], meta={"papers": len(candidates), "saved": len(saved_ids)})
    return record


def spawn_async_align(
    query: str,
    *,
    project_root: Path | None = None,
    days: int = 365,
    max_papers: int = 10,
    model: str = "",
    auto_save: bool = True,
) -> dict[str, Any]:
    """Launch detached, windowless background `rds frontier align` (<15ms, never blocks hooks)."""
    root = (project_root or Path.cwd()).resolve()
    rds_dir = root / ".rds"
    rds_dir.mkdir(parents=True, exist_ok=True)
    log_path = rds_dir / "frontier_align_async.log"
    cmd = [
        sys.executable, "-E", "-s", "-X", "utf8", "-B",
        str(SCRIPTS_DIR / "rds_frontier.py"), "align",
        "--days", str(days), "--max-papers", str(max_papers), "--root", str(root),
    ]
    if model:
        cmd += ["--model", model]
    if not auto_save:
        cmd.append("--no-save")
    cmd += ["--", query[:320]]
    kw: dict[str, Any] = {"cwd": str(root), "stdin": subprocess.DEVNULL, "env": dict(os.environ, PYTHONDONTWRITEBYTECODE="1")}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    else:
        kw["start_new_session"] = True
    with log_path.open("w", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(cmd, stdout=log_fh, stderr=subprocess.STDOUT, **kw)
    info = {
        "kind": "align",
        "status": "running",
        "pid": proc.pid,
        "started_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "query": query[:200],
        "log_path": str(log_path),
    }
    _fw()._write_json(_align_status_path(root), info)
    return info


_REL_LABEL = {
    "extendable": "可叠加延伸",
    "complementary": "互补协同",
    "overlapping": "局部重合·可深化超越",
}


def format_compact_brief(record: dict[str, Any], *, max_chars: int = 860) -> str:
    al = record.get("alignment") or {}
    if not (al.get("sota_horizon") or al.get("open_gap_to_win")):
        return ""
    model = record.get("worker_model") or "frontier-worker"
    gen = str(record.get("generated_at") or "")[:16].replace("T", " ")
    rel = str(al.get("field_relation") or "").lower().strip()
    if rel not in _REL_LABEL:
        rel = {"high": "overlapping", "medium": "extendable", "low": "complementary"}.get(str(al.get("collision_risk") or "").lower(), "extendable")
    lines = [
        f"[外挂前沿大脑 · {model} · {gen} · 格局={_REL_LABEL[rel]} · 实检 {record.get('papers_considered', 0)} 篇]",
    ]
    borrows = al.get("borrowable_primitives") or al.get("actionable_transfers") or []
    if borrows:
        lines.append(f"- 可借力积木：{borrows[0]}")
    traps = al.get("known_traps_to_skip") or []
    if traps:
        lines.append(f"- 可绕过暗坑：{traps[0]}")
    weaks = al.get("prior_weaknesses_and_our_edge") or []
    if weaks:
        w_lim = 3 if max_chars >= 1500 else 1
        for w in weaks[:w_lim]:
            pid = f"{w['paper_id']} " if w.get("paper_id") else ""
            lines.append(f"- 他人短板与超越：{pid}短板={w['weakness']} → 可做得更好={w['how_we_beat_it']}")
    gap = al.get("open_gap_to_win") or al.get("originality_audit") or ""
    if gap:
        lines.append(f"- 更进一步切口：{gap}")
    elif al.get("sota_horizon"):
        lines.append(f"- 前沿现状：{al['sota_horizon']}")
    if al.get("unifying_lens"):
        lines.append(f"- 升维主线：{al['unifying_lens']}")
    bases = al.get("must_cite_baselines") or []
    if bases:
        b_str = "；".join(f"{b['id']}({b.get('venue_year') or 'recent'})" for b in bases[:3])
        lines.append(f"- 参照与肩膀：{b_str}")
    lines.append("（详情：`rds frontier align --latest`；立即重查：`rds frontier align \"<问题>\"`）")
    txt = "\n".join(lines)
    if len(txt) <= max_chars:
        return txt
    return txt[: max_chars - 1].rstrip(" ,;:\n") + "…"


def _age_seconds(ts_raw: str) -> float | None:
    if not ts_raw:
        return None
    try:
        dt = _dt.datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return max(0.0, (_dt.datetime.now() - dt).total_seconds())
    except ValueError:
        return None


def hook_frontier_brain(
    prompt: str,
    *,
    cwd: Path,
    profile: dict[str, Any] | None = None,
    session_cache: dict[str, Any] | None = None,
    same_prompt: bool = False,
    allow_spawn: bool = True,
    spawner: Callable[..., dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Fast (<15ms) PreInvocation sidecar: injects fresh unseen alignment briefs & auto-spawns background refresh."""
    cfg = alignment_config(profile)
    if not cfg["enabled"]:
        return "", {}

    root = rds_workspace.find_project_root(cwd)
    cache = session_cache if isinstance(session_cache, dict) else {}
    updates: dict[str, Any] = {}
    out_parts: list[str] = []

    latest = _read_json(_align_latest_path(root))
    latest_age = _age_seconds(str(latest.get("generated_at") or ""))
    if latest and latest_age is not None and latest_age <= cfg["ttl_hours"] * 3600.0:
        aid = str(latest.get("align_id") or "")
        q_toks = {t.lower() for t in rds_frontier._TOKEN_RE.findall(str(latest.get("query") or "")) if len(t) >= 3}
        p_toks = {t.lower() for t in rds_frontier._TOKEN_RE.findall(prompt or "") if len(t) >= 3}
        unrelated = bool(
            re.search(
                r"\b(git\s+(?:status|diff|log|commit|push|pull|add)|typo|spelling|"
                r"format(?:ting)?|indent|lint|whitespace|rename)\b|(错别字|排版|格式|缩进)",
                prompt or "",
                re.I,
            )
        ) and not should_trigger_alignment(prompt)
        continuation = bool(rds_hook_signals.FRONTIER_CONTINUATION_RE.search(prompt or ""))
        relevant = (not unrelated) and (should_trigger_alignment(prompt) or continuation or (bool(q_toks and p_toks) and bool(q_toks & p_toks)))
        if aid and aid != cache.get("seen_align_id") and relevant:
            brief = format_compact_brief(latest)
            if brief:
                out_parts.append(brief)
                updates["seen_align_id"] = aid

    if not same_prompt and should_trigger_alignment(prompt):
        status = _read_json(_align_status_path(root))
        st_age = _age_seconds(str(status.get("started_at") or status.get("finished_at") or ""))
        running_alive = status.get("status") == "running" and _pid_alive(int(status.get("pid") or 0)) and (st_age is None or st_age < 300.0)
        in_cooldown = st_age is not None and st_age < float(cfg["cooldown_sec"])
        q_sig = hashlib.sha256(prompt.strip().lower().encode("utf-8")).hexdigest()[:16]
        already_covered = bool(latest and latest.get("query_sig") == q_sig and latest_age is not None and latest_age <= cfg["ttl_hours"] * 3600.0)

        if not running_alive and not in_cooldown and not already_covered:
            in_pytest = ("PYTEST_CURRENT_TEST" in os.environ) and (spawner is None)
            if cfg["auto_spawn"] and allow_spawn and not in_pytest:
                try:
                    spawn_fn = spawner or spawn_async_align
                    spawn_fn(
                        prompt.strip()[:300],
                        project_root=root,
                        days=cfg["days"],
                        max_papers=cfg["max_papers"],
                        auto_save=cfg["auto_save_papers"],
                    )
                    target = _fw().resolve_worker_target(profile=profile, allow_network=False)
                    out_parts.append(
                        f"[外挂前沿大脑已后台启动 ({target['model']})] 正自动扩词并检索近 {cfg['days']} 天学界论文，"
                        "完成后下回合自动注入结论（不阻塞当前回合；随时可 `rds frontier align --latest` 查看）。"
                    )
                except OSError:
                    pass
            elif not cfg["auto_spawn"]:
                out_parts.append('[外挂前沿大脑提示] 涉及新机制/破局/原创性定位，建议先跑 `rds frontier align "<当前问题>"` 对齐近 12 月学界进展。')

    return "\n\n".join(p for p in out_parts if p.strip()), updates


def __getattr__(name: str) -> Any:
    if name == "fw":
        return _fw()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
