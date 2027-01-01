"""Automated External Frontier Brain, portable digest worker, TraceKB dead-end check & `rds frontier` CLI.

Consolidates `rds_frontier_align.py` + `rds_frontier_worker.py` + `rds_frontier_cli.py` cleanly.
Keeps `max_module_scc == 1`: depends on `rds.kernel.{fs,profile,workspace}` and `rds.memory.{frontier,taste,tracekb}`.
LLM calls and Research Hub rebuilds accept injected callables (no upward deps on `rds.compute` or `extras.ops`).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.kernel import profile as _profile  # noqa: E402
from rds.kernel import workspace as _ws  # noqa: E402
from rds.memory import frontier as _fr  # noqa: E402
from rds.memory import taste as _taste  # noqa: E402
from rds.memory import tracekb as _tkb  # noqa: E402

main_timeline = _fr.main_timeline
_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)

DEFAULT_ALIGNMENT_CFG: dict[str, Any] = {
    "enabled": False, "auto_spawn": False, "days": 365, "max_papers": 10,
    "cooldown_sec": 300, "ttl_hours": 12.0, "auto_save_papers": False,
}
_TRIGGER_RE = re.compile(
    r"(?:新架构|新机制|新方法|新损失|改模型|立项|开题|换路线|破局|卡住|瓶颈|学界|前沿|最新进展|先例|撞车|查文献|原创|相关工作|强基线|顶会|升维|"
    r"(?:研究|探究|分析).{0,32}(?:影响|机制|机理|校准|泛化|收敛|稳定性)|"
    r"\b(?:new\s+(?:architecture|mechanism|loss|method|framework|theorem|bound)|propose\s+(?:a|an|our)|"
    r"how\s+(?:does|do)\s+.{1,48}\s+affects?|study\s+how\b|effects?\s+of\s+.{1,36}\s+on\b|"
    r"sota|prior\s+art|recent\s+papers?|related\s+work|novelty|bottleneck|pivot|stuck)\b)",
    re.I,
)
_SKIP_NOISE_RE = re.compile(r"^(?:\s*(?:git\s|gh\s|pytest\b|/compact\b)|\s*(?:ok|yes|no|好的|收到|行|可以|[ab12])[.,!。！\s]*$)", re.I)
_REL_LABEL = {"extendable": "可叠加延伸", "complementary": "互补协同", "overlapping": "局部重合·可深化超越"}


def _extract_json_payload(text: str) -> Any | None:
    s = (text or "").strip()
    if not s:
        return None
    cand = m.group(1).strip() if (m := _JSON_BLOCK_RE.search(s)) else s
    for raw in (cand, s):
        try:
            return json.loads(raw)
        except ValueError:
            pass
        for opener, closer in (("[", "]"), ("{", "}")):
            i, j = raw.find(opener), raw.rfind(closer)
            if i >= 0 and j > i:
                try:
                    return json.loads(raw[i : j + 1])
                except ValueError:
                    pass
    return None


def alignment_config(profile: dict[str, Any] | None = None) -> dict[str, Any]:
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    cfg = dict(DEFAULT_ALIGNMENT_CFG)
    if isinstance(raw := prof.get("frontier_alignment"), dict):
        for k in DEFAULT_ALIGNMENT_CFG:
            if k in raw and raw[k] is not None:
                cfg[k] = raw[k]
    cfg["enabled"], cfg["auto_spawn"], cfg["auto_save_papers"] = bool(cfg["enabled"]), bool(cfg["auto_spawn"]), bool(cfg["auto_save_papers"])
    cfg["days"] = max(7, int(cfg["days"])) if str(cfg["days"]).isdigit() else 365
    cfg["max_papers"] = max(3, min(25, int(cfg["max_papers"]))) if str(cfg["max_papers"]).isdigit() else 10
    cfg["cooldown_sec"] = max(10, int(cfg["cooldown_sec"])) if str(cfg["cooldown_sec"]).isdigit() else 300
    try:
        cfg["ttl_hours"] = max(0.5, float(cfg["ttl_hours"]))
    except (TypeError, ValueError):
        cfg["ttl_hours"] = 12.0
    return cfg


def should_trigger_alignment(prompt: str) -> bool:
    txt = (prompt or "").strip()
    min_len = 2 if re.search(r"[\u4e00-\u9fff]", txt) else 8
    return len(txt) >= min_len and not _SKIP_NOISE_RE.search(txt) and bool(_TRIGGER_RE.search(txt))


def _offload_stats_path() -> Path:
    custom = os.environ.get("RDS_QUOTA_CACHE_DIR", "").strip()
    return (Path(custom).expanduser() if custom else (Path.home() / ".cache" / "rds")) / "offload_stats.jsonl"


def record_offload_event(kind: str, model: str, *, transport: str = "", meta: dict[str, Any] | None = None) -> None:
    if not model or ("PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_QUOTA_CACHE_DIR")):
        return
    p = _offload_stats_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": _dt.datetime.now().isoformat(timespec="seconds"), "kind": kind, "model": model, "transport": transport, **(meta or {})}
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
    for line in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        try:
            ts = _dt.datetime.fromisoformat(str(obj.get("ts") or "").replace("Z", "+00:00"))
            if (ts.astimezone().replace(tzinfo=None) if ts.tzinfo else ts) < cutoff:
                continue
        except ValueError:
            pass
        m, k = str(obj.get("model") or "unknown"), str(obj.get("kind") or "other")
        by_model[m] = by_model.get(m, 0) + 1
        by_kind[k] = by_kind.get(k, 0) + 1
        total += 1
    return {"total": total, "days": days, "by_model": by_model, "by_kind": by_kind}


def resolve_worker_target(*, model: str = "", profile: dict[str, Any] | None = None, allow_network: bool = True) -> dict[str, str]:
    """Resolve portable `(transport, model, base_url, api_key, reason)` without hardcoding vendor names."""
    del allow_network
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    chosen, reason = (model or "").strip(), ("cli_flag" if (model or "").strip() else "")
    if not chosen:
        models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
        for role in ("frontier-worker", "research-worker", "pi-worker", "independent-reviewer"):
            val = str(models_map.get(role) or "").strip()
            if val and not _profile.is_unmapped_role(val):
                chosen, reason = val, f"profile.models.{role}"
                break
    api_key, cred_url, default_model = _profile.openai_http_credentials()
    base_url = cred_url or str(prof.get("magpie_gateway") or "").strip()
    if api_key and base_url:
        b = base_url.rstrip("/")
        return {"transport": "openai_http", "model": chosen or default_model or "gpt-4o-mini", "base_url": b if b.endswith("/v1") else f"{b}/v1", "api_key": api_key, "reason": reason or "openai_http_credentials"}
    return {"transport": "deterministic", "model": chosen or "none", "base_url": "", "api_key": "", "reason": "offline_deterministic_fallback"}


def _call_http_text(prompt: str, target: dict[str, str], *, timeout: int = 90) -> tuple[str, str]:
    if target.get("transport") != "openai_http":
        return "", ""
    req_obj = {
        "model": target["model"],
        "messages": [
            {"role": "system", "content": "Output ONLY valid JSON matching the requested schema."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
    }
    req = urllib.request.Request(
        target["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(req_obj, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {target['api_key']}"} if target.get("api_key") else {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", errors="replace"))
        msg = ((obj.get("choices") or [{}])[0].get("message") or {})
        content = msg.get("content") or ""
        return ("".join(str(p.get("text", "")) for p in content if isinstance(p, dict)) if isinstance(content, list) else str(content)), ""
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return "", f"{type(exc).__name__}: {exc}"


def _read_project_context(root: Path) -> str:
    parts = []
    for name in ("GOAL.md", "BELIEFS.md", "NOTEBOOK.md"):
        if (p := root / name).is_file():
            try:
                if (txt := p.read_text(encoding="utf-8-sig", errors="replace").strip()[:700]):
                    parts.append(f"[{name}]\n{txt}")
            except OSError:
                pass
    return "\n\n".join(parts)


def _status_path(root: Path, kind: str) -> Path:
    return root / ".rds" / f"{kind}_digest_status.json"


def _last_path(root: Path, kind: str) -> Path:
    return root / ".rds" / f"{kind}_digest_last.json"


def read_digest_status(project_root: Path | None, kind: str) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve() if project_root else Path.cwd().resolve()
    out: dict[str, Any] = {"kind": kind, "status": "idle", "last": None}
    if isinstance(job := _fs.read_json_safe(_status_path(root, kind)), dict):
        out.update(job)
    if isinstance(last := _fs.read_json_safe(_last_path(root, kind)), dict):
        out["last"] = last
    return out


def _align_latest_path(root: Path) -> Path:
    return root / ".rds" / "frontier_align_latest.json"


def _align_status_path(root: Path) -> Path:
    return root / ".rds" / "frontier_align_status.json"


def _trim_clean(text: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= limit:
        return s
    cut = s[: limit - 1].rsplit(" ", 1)[0] if " " in s[: limit - 1] else s[: limit - 1]
    return (cut if len(cut) >= limit // 2 else s[: limit - 1]).rstrip(" ,;:") + "…"


def _fallback_queries(query: str, ctx: str) -> list[str]:
    q = (query or "").strip()
    stop = {"the", "and", "for", "with", "that", "this", "from", "our", "use", "using", "via", "into", "goal", "md"}
    uniq = [t for t in dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", f"{q} {ctx[:400]}")) if t.lower() not in stop]
    out = [q] if q else []
    if len(uniq) >= 3 and (cand := " ".join(uniq[:6])).lower() != q.lower():
        out.append(cand)
    return out[:3] or ["machine learning reasoning"]


def _tracekb_dead_end_check(query: str, profile: dict[str, Any] | None = None) -> list[dict[str, str]]:
    tk_root = _tkb.discover_tracekb(profile)
    if tk_root is None:
        return []
    return [
        {"source_id": h.source_id, "kind": h.kind, "condition": h.condition, "action": h.action, "epistemic_status": h.epistemic_status}
        for h in _tkb.retrieve_hints(query, root=tk_root, limit=4, deadline_ms=50)
    ]


def _expand_queries(
    query: str,
    ctx: str,
    target: dict[str, str],
    *,
    caller: Callable[..., tuple[str, str]] | None = None,
    cwd: Path | None = None,
    allow_network: bool = True,
) -> tuple[list[str], str]:
    expanded = _fallback_queries(query, ctx)
    if (target.get("transport") == "deterministic" or not allow_network) and caller is None:
        return expanded, ""
    fn = caller or _call_http_text
    prompt_q = (
        f"Cross-disciplinary search: translate to 3 English search queries "
        f'JSON {{"queries": [...]}}: {query[:500]}'
    )
    raw_q, err_q = fn(prompt_q, target, cwd=cwd, timeout=60)
    parsed_q = _extract_json_payload(raw_q) if raw_q else None
    if isinstance(parsed_q, dict) and isinstance(parsed_q.get("queries"), list):
        expanded = [str(x).strip()[:120] for x in parsed_q["queries"] if str(x).strip()][:3] or expanded
    return expanded, err_q


def align_frontier(
    query: str, *, project_root: Path | None = None, days: int = 365, max_papers: int = 10,
    model: str = "", auto_save: bool = True, dry_run: bool = False, profile: dict[str, Any] | None = None,
    fetcher: Callable[..., dict[str, Any]] | None = None, caller: Callable[..., tuple[str, str]] | None = None,
    allow_network: bool = True, toolkits: str | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """3-step grounded External Frontier Alignment + TraceKB dead-end check + hallucination ID filter."""
    root = (project_root or Path.cwd()).resolve()
    eff_tk = _ws.normalize_toolkits(toolkits)
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    target = resolve_worker_target(model=model, profile=prof, allow_network=allow_network)
    now_iso = _dt.datetime.now().isoformat(timespec="seconds")
    if not dry_run:
        _fs.atomic_write_json(_align_status_path(root), {"kind": "align", "status": "running", "pid": os.getpid(), "started_at": now_iso, "query": query[:200], "model": target["model"]})
    ctx = _read_project_context(root)
    fn = caller or _call_http_text
    expanded_queries, _ = _expand_queries(query, ctx, target, caller=caller, cwd=root, allow_network=allow_network)

    max_cap = max(0, int(max_papers))
    by_id: dict[str, dict[str, Any]] = {}

    def _add(item: dict[str, Any], eq: str, default_src: str = "arxiv") -> None:
        if len(by_id) >= max_cap:
            return
        if (pid := _fr.normalize_paper_id(str(item.get("id") or ""))) and pid not in by_id:
            by_id[pid] = {"id": pid, "title": str(item.get("title") or "")[:180], "date": str(item.get("date") or "")[:10], "summary": str(item.get("abstract") or item.get("summary") or item.get("finding") or "")[:360], "url": str(item.get("url") or ""), "source": str(item.get("source") or default_src), "matched_query": eq}

    if fetcher is not None:
        for eq in expanded_queries:
            try:
                pack = fetcher(eq, days=days, max_papers=max(1, min(8, max_cap)), project_root=root)
            except Exception:
                continue
            for item in [*(pack.get("new_papers") or []), *(pack.get("unseen") or []), *(pack.get("already_known") or [])]:
                if isinstance(item, dict):
                    _add(item, eq)
    elif allow_network and max_cap > 0:
        with ThreadPoolExecutor(max_workers=min(3, len(expanded_queries))) as ex:
            def _fetch(eq: str) -> tuple[str, list[dict[str, Any]]]:
                items: list[dict[str, Any]] = []
                try:
                    items.extend(_fr.fetch_arxiv_recent(eq, days=days, max_results=min(8, max_cap), timeout=15))
                except Exception:
                    pass
                try:
                    items.extend(_fr.fetch_openalex_recent(eq, days=days, max_results=min(8, max_cap), timeout=15))
                except Exception:
                    pass
                return eq, items
            for eq, rows in ex.map(_fetch, expanded_queries):
                for item in rows:
                    _add(item, eq)
        if not by_id:
            for eq in expanded_queries:
                try:
                    pack = _fr.scan_external_frontier(eq, days=days, max_papers=min(8, max_cap), project_root=root, profile=prof)
                except Exception:
                    continue
                if isinstance(pack, dict):
                    for item in [*(pack.get("new_papers") or []), *(pack.get("unseen") or []), *(pack.get("already_known") or [])]:
                        if isinstance(item, dict):
                            _add(item, eq)

    tk_hints = _tracekb_dead_end_check(query, prof)
    anti_re = _fr.check_anti_reinvention(
        query, project_root=root, profile=prof,
        kb_search_fn=lambda **kw: _taste.select_empirical_anchors(mode="search", max_chars=260, **kw),
        tracekb_hints_fn=lambda q, limit=4, deadline_ms=50: tk_hints,
    )
    for ext in (anti_re.get("external_matches") or [])[:5]:
        _add({**ext, "source": "local_frontier"}, query, default_src="local_frontier")
    candidates = list(by_id.values())[:max_cap]

    worker_error = ""
    rejected_ids: list[str] = []
    alignment: dict[str, Any]
    if (target["transport"] != "deterministic" and allow_network) or caller is not None:
        prompt = (
            f"Align research query against verified retrieved papers (cite ONLY candidate IDs):\nQuery: {query[:600]}\n"
            f"Papers: {json.dumps(candidates, ensure_ascii=False)}\n"
            f"TraceKB Hints (UNVERIFIED_HINT): {json.dumps(tk_hints, ensure_ascii=False)}\n"
            'Return JSON: {"sota_horizon","field_relation","borrowable_primitives":[],"known_traps_to_skip":[],"prior_weaknesses_and_our_edge":[],"open_gap_to_win","must_cite_baselines":[],"unifying_lens","new_papers_to_save":[]}'
        )
        raw, err = fn(prompt, target, cwd=root, timeout=120)
        worker_error = err
        parsed = _extract_json_payload(raw) if raw else None
        if isinstance(parsed, dict) and (parsed.get("sota_horizon") or parsed.get("open_gap_to_win")):
            def _clean_ids(txt: str) -> str:
                def _sub(m: re.Match[str]) -> str:
                    nid = _fr.normalize_paper_id(m.group(0))
                    if nid and nid not in by_id:
                        rejected_ids.append(nid)
                        return "[unverified-ref]"
                    return m.group(0)
                return _fr._OPENALEX_ID_RE.sub(_sub, _fr._DOI_RE.sub(_sub, _fr._ARXIV_ID_RE.sub(_sub, txt or "")))

            rel = str(parsed.get("field_relation") or "extendable").lower().strip()
            rel = rel if rel in _REL_LABEL else "extendable"
            v_bases = []
            for b in (parsed.get("must_cite_baselines") or [])[:4]:
                if isinstance(b, dict) and (bpid := _fr.normalize_paper_id(str(b.get("id") or ""))) in by_id:
                    v_bases.append({"id": bpid, "title": _trim_clean(by_id[bpid]["title"], 110), "venue_year": str(b.get("venue_year") or by_id[bpid]["date"][:4] or "recent")[:30], "role": str(b.get("role") or "comparator")[:20], "why": _trim_clean(_clean_ids(str(b.get("why") or "")), 200)})
                elif isinstance(b, dict) and b.get("id"):
                    rejected_ids.append(_fr.normalize_paper_id(str(b["id"])))
            v_save = []
            for it in (parsed.get("new_papers_to_save") or []):
                if isinstance(it, dict) and (spid := _fr.normalize_paper_id(str(it.get("id") or ""))) in by_id:
                    v_save.append({**it, "id": spid, "title": by_id[spid]["title"]})
                elif isinstance(it, dict) and it.get("id"):
                    rejected_ids.append(_fr.normalize_paper_id(str(it["id"])))
            v_weak = []
            for w in (parsed.get("prior_weaknesses_and_our_edge") or [])[:3]:
                if isinstance(w, dict):
                    raw_pid = str(w.get("paper_id") or w.get("id") or "")
                    if raw_pid:
                        found_ids = [
                            _fr.normalize_paper_id(m.group(0))
                            for rx in (_fr._ARXIV_ID_RE, _fr._DOI_RE, _fr._OPENALEX_ID_RE)
                            for m in rx.finditer(raw_pid)
                        ]
                        bad = [fid for fid in found_ids if fid and fid not in by_id]
                        if bad or (not found_ids and _fr.normalize_paper_id(raw_pid) not in by_id):
                            rejected_ids.extend(bad or [_fr.normalize_paper_id(raw_pid)])
                            continue
                    cleaned_w = {
                        k: (_clean_ids(v) if isinstance(v, str) else v)
                        for k, v in w.items()
                    }
                    v_weak.append(cleaned_w)
                elif isinstance(w, str) and w.strip():
                    v_weak.append(_trim_clean(_clean_ids(w), 260))
            alignment = {
                "sota_horizon": _trim_clean(_clean_ids(str(parsed.get("sota_horizon") or "")), 520),
                "field_relation": rel,
                "borrowable_primitives": [_trim_clean(_clean_ids(str(x)), 280) for x in (parsed.get("borrowable_primitives") or [])[:3] if str(x).strip()],
                "known_traps_to_skip": [_trim_clean(_clean_ids(str(x)), 260) for x in (parsed.get("known_traps_to_skip") or [])[:2] if str(x).strip()],
                "prior_weaknesses_and_our_edge": v_weak,
                "open_gap_to_win": _trim_clean(_clean_ids(str(parsed.get("open_gap_to_win") or "")), 480),
                "must_cite_baselines": v_bases,
                "unifying_lens": _trim_clean(_clean_ids(str(parsed.get("unifying_lens") or "")), 340),
                "new_papers_to_save": v_save,
            }
        else:
            alignment = _det_align(query, candidates, anti_re)
    else:
        alignment = _det_align(query, candidates, anti_re)

    saved_ids: list[str] = []
    if auto_save and not dry_run:
        tgt_file = _fr.default_write_target("frontier", project_root=root, scope="auto", profile=prof)
        for item in (alignment.get("new_papers_to_save") or [])[:5]:
            pid = _fr.normalize_paper_id(str(item.get("id") or ""))
            src = by_id.get(pid)
            if src is None or src.get("source") == "local_frontier":
                continue
            imp = str(item.get("impact") or "anchor").lower().strip()
            _fr.add_frontier_entry(tgt_file, paper_id=pid, title=src["title"], finding=str(item.get("finding") or src.get("summary") or "")[:260], track=root.name, date=src.get("date") or _dt.date.today().isoformat(), impact=imp if imp in _fr.VALID_IMPACTS else "anchor", url=src.get("url") or "")
            saved_ids.append(pid)

    align_id = hashlib.sha256(f"{now_iso}:{query}:{len(candidates)}".encode("utf-8")).hexdigest()[:12]
    cross_analogies = _fr.find_cross_domain_analogies_for_project(query, project_root=root, profile=prof, exclude_project=root.name, limit=3)
    record = {
        "align_id": align_id, "toolkits": list(eff_tk), "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "query": query[:300], "query_sig": hashlib.sha256(query.strip().lower().encode("utf-8")).hexdigest()[:16],
        "expanded_queries": expanded_queries, "worker_model": target["model"], "worker_transport": target["transport"],
        "worker_reason": target["reason"], "worker_error": worker_error, "papers_considered": len(candidates),
        "tracekb_dead_end_hints": tk_hints, "cross_domain_analogies": cross_analogies, "saved_ids": saved_ids,
        "rejected_hallucinated_ids": list(dict.fromkeys(r for r in rejected_ids if r)), "alignment": alignment,
    }
    if not dry_run:
        _fs.atomic_write_json(_align_latest_path(root), record)
        _fs.atomic_write_json(_align_status_path(root), {"kind": "align", "status": "done", "pid": os.getpid(), "finished_at": record["generated_at"], "align_id": align_id, "query": query[:200], "model": target["model"], "papers": len(candidates), "saved": len(saved_ids)})
        record_offload_event("frontier_align", target["model"], transport=target["transport"], meta={"papers": len(candidates), "saved": len(saved_ids)})
    return record


def _det_align(query: str, candidates: list[dict[str, Any]], anti_re: dict[str, Any]) -> dict[str, Any]:
    top = candidates[:4]
    baselines = [{"id": c["id"], "title": c["title"][:90], "venue_year": c.get("date", "")[:4] or "recent", "role": "shoulder", "why": "Lexical match"} for c in top[:3]]
    return {
        "sota_horizon": "; ".join(f"{c['id']}: {c['title'][:75]}" for c in top[:2]) or "No live candidate papers fetched.",
        "field_relation": "extendable" if len(top) >= 2 else "complementary",
        "borrowable_primitives": [f"Inspect {b['id']}" for b in baselines[:2]],
        "known_traps_to_skip": [h["action"][:120] for h in (anti_re.get("tracekb_hints") or [])[:2]],
        "prior_weaknesses_and_our_edge": [],
        "open_gap_to_win": f"Offline fallback matched {len(candidates)} papers, {len(anti_re.get('internal_kb_matches') or [])} KB entries, {len(anti_re.get('tracekb_hints') or [])} TraceKB hints.",
        "must_cite_baselines": baselines, "unifying_lens": "", "new_papers_to_save": [],
    }


def digest_frontier(
    query: str, *, days: int = 90, max_papers: int = 8, track: str = "", scope: str = "auto",
    model: str = "", project_root: Path | None = None, profile: dict[str, Any] | None = None,
    dry_run: bool = False, fetcher: Any = None, llm_caller: Any = None,
) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve() if project_root else Path.cwd().resolve()
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    scan = _fr.scan_external_frontier(query, days=days, max_papers=max_papers, project_root=root, profile=prof, fetcher=fetcher)
    unseen = list(scan.get("new_papers") or [])[:max_papers]
    target = resolve_worker_target(model=model, profile=prof, allow_network=(llm_caller is None))
    eff_track = (track or root.name or "global").strip()
    digested, llm_error = [], ""
    if unseen:
        raw_txt = ""
        if llm_caller is not None:
            try:
                raw_txt = str(llm_caller(json.dumps(unseen, ensure_ascii=False), target))
            except Exception as exc:
                llm_error = str(exc)[:300]
        elif target["transport"] != "deterministic":
            raw_txt, llm_error = _call_http_text(f"Summarize relevant papers JSON array for {query}:\n{json.dumps(unseen, ensure_ascii=False)}", target)
        parsed = _extract_json_payload(raw_txt) if raw_txt else None
        if isinstance(parsed, dict) and isinstance(parsed.get("papers"), list):
            parsed = parsed["papers"]
        if isinstance(parsed, list):
            by_id = {_fr.normalize_paper_id(str(p.get("id") or "")): p for p in unseen}
            for item in parsed:
                if isinstance(item, dict) and (orig := by_id.get(_fr.normalize_paper_id(str(item.get("id") or "")))):
                    imp = str(item.get("impact") or "anchor").lower()
                    digested.append({"id": str(orig["id"]), "title": str(orig["title"]), "date": str(orig.get("date") or _dt.date.today().isoformat())[:10], "url": str(orig.get("url") or ""), "track": eff_track, "impact": imp if imp in _fr.VALID_IMPACTS else "anchor", "mechanism": str(item.get("mechanism") or "")[:120], "finding": str(item.get("finding") or "")[:240]})
        else:
            for p in unseen[:5]:
                digested.append({"id": str(p.get("id") or p.get("title", "")[:40]), "title": str(p.get("title") or ""), "date": str(p.get("date") or _dt.date.today().isoformat())[:10], "url": str(p.get("url") or ""), "track": eff_track, "impact": "anchor", "mechanism": query[:80], "finding": str(p.get("abstract") or f"Matched {query!r}")[:180]})
    saved = []
    target_file = _fr.default_write_target("frontier", project_root=root, scope=scope, profile=prof)
    if not dry_run:
        for d in digested:
            saved.append(_fr.add_frontier_entry(target_file, paper_id=d["id"], title=d["title"], finding=d["finding"], date=d["date"], track=d["track"], mechanism=d["mechanism"], impact=d["impact"], url=d["url"]))
    res = {"generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "query": query, "days": days, "scan_backend": scan.get("backend"), "fetched_total": scan.get("fetched_total", 0), "unseen_count": len(unseen), "worker_model": target["model"], "worker_transport": target["transport"], "llm_error": llm_error, "dry_run": dry_run, "saved_count": len(saved), "target_file": str(target_file), "entries": digested}
    if not dry_run:
        _fs.atomic_write_json(_last_path(root, "frontier"), res)
        _fs.atomic_write_json(_status_path(root, "frontier"), {"kind": "frontier", "status": "done", "finished_at": res["generated_at"], "model": target["model"], "saved_count": len(saved), "llm_error": llm_error})
    return res


def digest_timeline(*, hours: int = 72, limit: int = 18, model: str = "", project_root: Path | None = None, profile: dict[str, Any] | None = None, dry_run: bool = False, llm_caller: Any = None) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve() if project_root else Path.cwd().resolve()
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    events = _fr.build_timeline(root, profile=prof, hours=hours, limit=limit).get("events") or []
    target = resolve_worker_target(model=model, profile=prof, allow_network=(llm_caller is None))
    dig = {"headline": "", "counter_intuitive": [], "collisions": [], "next_checks": []}
    llm_error = ""
    if events:
        raw_txt = ""
        if llm_caller is not None:
            try:
                raw_txt = str(llm_caller(json.dumps(events, ensure_ascii=False), target))
            except Exception as exc:
                llm_error = str(exc)[:300]
        elif target["transport"] != "deterministic":
            raw_txt, llm_error = _call_http_text(f"Summarize timeline JSON:\n{json.dumps(events, ensure_ascii=False)}", target)
        parsed = _extract_json_payload(raw_txt) if raw_txt else None
        if isinstance(parsed, dict) and parsed.get("headline"):
            dig = {"headline": str(parsed["headline"])[:180], "counter_intuitive": [str(x)[:180] for x in (parsed.get("counter_intuitive") or [])[:3]], "collisions": [str(x)[:180] for x in (parsed.get("collisions") or [])[:3]], "next_checks": [str(x)[:180] for x in (parsed.get("next_checks") or [])[:3]]}
        else:
            dig["headline"] = f"[{events[0].get('track')}] {str(events[0].get('summary') or '')[:140]}"
    out = {"generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "hours": hours, "event_count": len(events), "worker_model": target["model"], "worker_transport": target["transport"], "llm_error": llm_error, "digest": dig}
    if not dry_run:
        _fs.atomic_write_json(_last_path(root, "timeline"), out)
        _fs.atomic_write_json(_status_path(root, "timeline"), {"kind": "timeline", "status": "done", "finished_at": out["generated_at"], "model": target["model"], "llm_error": llm_error})
    return out


def run_frontier_pulse(*, vault: Path | None = None, project_root: Path | None = None, topics: list[str] | None = None, days: int = 30, max_papers: int = 6, hours: int = 72, model: str = "", profile: dict[str, Any] | None = None, rebuild_hub: bool = True, hub_rebuilder: Callable[[Path], Any] | None = None, dry_run: bool = False, fetcher: Any = None, llm_caller: Any = None) -> dict[str, Any]:
    prof = dict(profile) if isinstance(profile, dict) else dict(_profile.load_profile())
    if vault is not None:
        prof["vault"] = str(Path(vault).expanduser().resolve())
    vpath = Path(str(prof.get("vault") or "")).expanduser() if prof.get("vault") else None
    root = Path(project_root).expanduser().resolve() if project_root else Path.cwd().resolve()
    pairs = [(t.split(":", 1)[0].strip() or "global", t.split(":", 1)[1].strip()) if ":" in t else ("global", t.strip()) for t in (topics or []) if str(t).strip()][:4]
    runs, saved_tot = [], 0
    for trk, qry in pairs:
        res = digest_frontier(qry, days=days, max_papers=max_papers, track=trk, scope="vault" if (vpath and vpath.is_dir()) else "auto", model=model, project_root=root, profile=prof, dry_run=dry_run, fetcher=fetcher, llm_caller=llm_caller)
        saved_tot += int(res.get("saved_count") or 0)
        runs.append({"track": trk, "query": qry, "unseen": res.get("unseen_count", 0), "saved": res.get("saved_count", 0), "error": res.get("llm_error", "")})
    tl_res = digest_timeline(hours=hours, model=model, project_root=root, profile=prof, dry_run=dry_run, llm_caller=llm_caller)
    hub_html = ""
    if rebuild_hub and not dry_run and vpath and vpath.is_dir():
        if hub_rebuilder is not None:
            hub_html = str(hub_rebuilder(vpath))
        else:
            import importlib

            try:
                _hub_mod = importlib.import_module("extras.ops.hub.collector")
                hub_html = str(_hub_mod.write_hub(vpath))
            except Exception:
                hub_html = ""
    pulse = {"generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "worker_model": tl_res.get("worker_model", "auto"), "topics_run": len(runs), "papers_saved": saved_tot, "frontier_runs": runs, "timeline_headline": (tl_res.get("digest") or {}).get("headline", ""), "hub_html": hub_html, "dry_run": dry_run}
    if not dry_run:
        _fs.atomic_write_json(((vpath / ".rds") if (vpath and vpath.is_dir()) else (root / ".rds")) / "frontier_pulse_last.json", pulse)
    return pulse


def spawn_async_job(kind: str, extra_args: list[str], *, project_root: Path | None = None) -> dict[str, Any]:
    root = (project_root or Path.cwd()).resolve()
    log_path = root / ".rds" / f"{kind}_digest_async.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-m", "rds.memory.frontier_align", "digest", *extra_args]
    kw: dict[str, Any] = {"cwd": str(root), "stdin": subprocess.DEVNULL, "env": dict(os.environ, PYTHONDONTWRITEBYTECODE="1")}
    kw["creationflags" if os.name == "nt" else "start_new_session"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)) if os.name == "nt" else True
    with log_path.open("w", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, **kw)
    info = {"kind": kind, "status": "running", "pid": proc.pid, "started_at": _dt.datetime.now().isoformat(timespec="seconds"), "log_path": str(log_path)}
    _fs.atomic_write_json(_status_path(root, kind), info)
    return info


def spawn_async_align(query: str, *, project_root: Path | None = None, days: int = 365, max_papers: int = 10, model: str = "", auto_save: bool = True) -> dict[str, Any]:
    root = (project_root or Path.cwd()).resolve()
    log_path = root / ".rds" / "frontier_align_async.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-m", "rds.memory.frontier_align", "align", "--days", str(days), "--max-papers", str(max_papers), "--root", str(root), *(["--model", model] if model else []), *(["--no-save"] if not auto_save else []), "--", query[:320]]
    kw: dict[str, Any] = {"cwd": str(root), "stdin": subprocess.DEVNULL, "env": dict(os.environ, PYTHONDONTWRITEBYTECODE="1")}
    kw["creationflags" if os.name == "nt" else "start_new_session"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)) if os.name == "nt" else True
    with log_path.open("w", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, **kw)
    info = {"kind": "align", "status": "running", "pid": proc.pid, "started_at": _dt.datetime.now().isoformat(timespec="seconds"), "query": query[:200], "log_path": str(log_path)}
    _fs.atomic_write_json(_align_status_path(root), info)
    return info


def format_compact_brief(record: dict[str, Any], *, max_chars: int = 860) -> str:
    al = record.get("alignment") or {}
    if not (al.get("sota_horizon") or al.get("open_gap_to_win")):
        return ""
    rel = str(al.get("field_relation") or "extendable")
    lines = [f"[外挂前沿大脑 · {record.get('worker_model', 'worker')} · {_REL_LABEL.get(rel, rel)} · {record.get('papers_considered', 0)} 篇]"]
    if borrows := (al.get("borrowable_primitives") or []):
        lines.append(f"- 可借力积木：{borrows[0]}")
    if traps := (al.get("known_traps_to_skip") or []):
        lines.append(f"- 可绕过暗坑：{traps[0]}")
    if edges := (al.get("prior_weaknesses_and_our_edge") or []):
        first_e = edges[0]
        if isinstance(first_e, dict):
            weak_s = str(first_e.get("weakness") or first_e.get("prior_weakness") or "")[:120]
            edge_s = str(first_e.get("our_edge") or first_e.get("edge") or "")[:140]
            lines.append(f"- 他人短板与超越：{weak_s} -> 可做得更好：{edge_s}")
        else:
            lines.append(f"- 他人短板与超越：{str(first_e)[:200]}")
    if gap := (al.get("open_gap_to_win") or al.get("sota_horizon") or ""):
        lines.append(f"- 更进一步切口：{gap}")
    txt = "\n".join(lines)
    return txt if len(txt) <= max_chars else (txt[: max_chars - 1].rstrip() + "…")


def hook_frontier_brain(prompt: str, *, cwd: Path, profile: dict[str, Any] | None = None, session_cache: dict[str, Any] | None = None, same_prompt: bool = False, allow_spawn: bool = True, spawner: Callable[..., dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]]:
    cfg = alignment_config(profile)
    if not cfg["enabled"]:
        return "", {}
    root = _ws.find_project_root(cwd)
    latest = _fs.read_json_safe(_align_latest_path(root)) or {}
    updates: dict[str, Any] = {}
    out_parts: list[str] = []
    if latest and latest.get("align_id") and latest["align_id"] != (session_cache or {}).get("seen_align_id") and not same_prompt:
        if brief := format_compact_brief(latest):
            out_parts.append(brief)
            updates["seen_align_id"] = latest["align_id"]
    if not same_prompt and should_trigger_alignment(prompt) and cfg["auto_spawn"] and allow_spawn and spawner is not None:
        now_ts = _dt.datetime.now().timestamp()
        last_ts = float((session_cache or {}).get("last_align_spawn_ts") or 0.0)
        if (now_ts - last_ts) >= cfg["cooldown_sec"]:
            spawner(prompt.strip()[:300], project_root=root, days=cfg["days"], max_papers=cfg["max_papers"], auto_save=cfg["auto_save_papers"])
            updates["last_align_spawn_ts"] = now_ts
            out_parts.append(f"[前沿对齐] 外挂前沿大脑已后台启动（query={prompt.strip()[:60]}）")
    return "\n\n".join(out_parts), updates


def main_frontier(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds frontier", description="External Frontier Timeline & anti-reinvention radar.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_ls = sub.add_parser("list"); p_ls.add_argument("--root", type=Path, default=None); p_ls.add_argument("--track", default=""); p_ls.add_argument("--limit", type=int, default=12); p_ls.add_argument("--json", action="store_true")
    p_add = sub.add_parser("add"); p_add.add_argument("--id", required=True, dest="paper_id"); p_add.add_argument("--title", required=True); p_add.add_argument("--finding", required=True); p_add.add_argument("--date", default=""); p_add.add_argument("--track", default="global"); p_add.add_argument("--mechanism", default=""); p_add.add_argument("--impact", choices=_fr.VALID_IMPACTS, default="anchor"); p_add.add_argument("--url", default=""); p_add.add_argument("--scope", choices=("auto", "vault", "project"), default="auto"); p_add.add_argument("--root", type=Path, default=None)
    p_scan = sub.add_parser("scan"); p_scan.add_argument("--query", required=True); p_scan.add_argument("--days", type=int, default=90); p_scan.add_argument("--max-papers", type=int, default=10); p_scan.add_argument("--toolkit", default=""); p_scan.add_argument("--root", type=Path, default=None); p_scan.add_argument("--json", action="store_true")
    p_chk = sub.add_parser("check"); p_chk.add_argument("--query", required=True); p_chk.add_argument("--root", type=Path, default=None); p_chk.add_argument("--json", action="store_true")
    p_dig = sub.add_parser("digest"); p_dig.add_argument("--query", default=""); p_dig.add_argument("--days", type=int, default=90); p_dig.add_argument("--max-papers", type=int, default=8); p_dig.add_argument("--track", default=""); p_dig.add_argument("--model", default=""); p_dig.add_argument("--scope", choices=("auto", "vault", "project"), default="auto"); p_dig.add_argument("--async", dest="run_async", action="store_true"); p_dig.add_argument("--status", action="store_true"); p_dig.add_argument("--dry-run", action="store_true"); p_dig.add_argument("--root", type=Path, default=None); p_dig.add_argument("--json", action="store_true")
    p_pul = sub.add_parser("pulse"); p_pul.add_argument("--vault", type=Path, default=None); p_pul.add_argument("--root", type=Path, default=None); p_pul.add_argument("--topic", action="append", default=[]); p_pul.add_argument("--days", type=int, default=30); p_pul.add_argument("--max-papers", type=int, default=6); p_pul.add_argument("--hours", type=int, default=72); p_pul.add_argument("--model", default=""); p_pul.add_argument("--no-hub", action="store_true"); p_pul.add_argument("--dry-run", action="store_true"); p_pul.add_argument("--json", action="store_true")
    p_al = sub.add_parser("align"); p_al.add_argument("query", nargs="?", default=""); p_al.add_argument("--days", type=int, default=365); p_al.add_argument("--max-papers", type=int, default=10); p_al.add_argument("--model", default=""); p_al.add_argument("--async", dest="run_async", action="store_true"); p_al.add_argument("--latest", action="store_true"); p_al.add_argument("--status", action="store_true"); p_al.add_argument("--no-save", action="store_true"); p_al.add_argument("--toolkit", default=""); p_al.add_argument("--dry-run", action="store_true"); p_al.add_argument("--root", type=Path, default=None); p_al.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        rows, fresh = _fr.load_frontier(args.root, track=args.track)[: args.limit], _fr.frontier_freshness(args.root)
        print(json.dumps({"freshness": fresh, "entries": rows}, ensure_ascii=False, indent=2) if args.json else f"FRONTIER TIMELINE ({len(rows)}/{fresh['total']}, stale={fresh['stale']})")
        return 0
    if args.cmd == "add":
        tgt = _fr.default_write_target("frontier", project_root=args.root, scope=args.scope)
        ent = _fr.add_frontier_entry(tgt, paper_id=args.paper_id, title=args.title, finding=args.finding, date=args.date, track=args.track, mechanism=args.mechanism, impact=args.impact, url=args.url)
        print(f"FRONTIER SAVED -> {tgt} ({ent['id']})")
        return 0
    if args.cmd == "scan":
        res = _fr.scan_external_frontier(args.query, days=args.days, max_papers=args.max_papers, project_root=args.root, toolkits=args.toolkit or None)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"FRONTIER SCAN [{res['backend']}] fetched={res['fetched_total']} new={res['new_count']}")
        return 0
    if args.cmd == "digest":
        if args.status:
            print(json.dumps(read_digest_status(args.root, "frontier"), ensure_ascii=False, indent=2))
            return 0
        if not args.query.strip():
            return 2
        if args.run_async:
            fwd = [
                f"--query={args.query}", "--days", str(args.days), "--max-papers", str(args.max_papers),
                *(["--track", args.track] if args.track else []),
                *(["--model", args.model] if args.model else []),
                *(["--scope", args.scope] if args.scope else []),
                *(["--root", str(args.root)] if args.root else []),
                *(["--dry-run"] if args.dry_run else []),
            ]
            print(json.dumps(spawn_async_job("frontier", fwd, project_root=args.root), ensure_ascii=False, indent=2))
            return 0
        res = digest_frontier(args.query, days=args.days, max_papers=args.max_papers, track=args.track, scope=args.scope, model=args.model, project_root=args.root, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"FRONTIER DIGEST saved={res['saved_count']}")
        return 0
    if args.cmd == "pulse":
        res = run_frontier_pulse(vault=args.vault, project_root=args.root, topics=args.topic, days=args.days, max_papers=args.max_papers, hours=args.hours, model=args.model, rebuild_hub=not args.no_hub, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"FRONTIER PULSE topics={res['topics_run']} saved={res['papers_saved']}")
        return 0
    if args.cmd == "align":
        root = (args.root or Path.cwd()).resolve()
        if args.status:
            print(json.dumps(_fs.read_json_safe(_align_status_path(root)) or {"status": "idle"}, ensure_ascii=False, indent=2))
            return 0
        if args.latest:
            rec = _fs.read_json_safe(_align_latest_path(root))
            print(json.dumps(rec, ensure_ascii=False, indent=2) if args.json else (format_compact_brief(rec, max_chars=3600) if rec else "No saved alignment."))
            return 0
        if not args.query.strip():
            return 2
        if args.run_async:
            print(json.dumps(spawn_async_align(args.query, project_root=root, days=args.days, max_papers=args.max_papers, model=args.model, auto_save=not args.no_save), ensure_ascii=False, indent=2))
            return 0
        rec = align_frontier(args.query, project_root=root, days=args.days, max_papers=args.max_papers, model=args.model, auto_save=not args.no_save, dry_run=args.dry_run, toolkits=args.toolkit or None)
        print(json.dumps(rec, ensure_ascii=False, indent=2) if args.json else format_compact_brief(rec, max_chars=3600))
        return 0
    res = _fr.check_anti_reinvention(
        args.query, project_root=args.root,
        kb_search_fn=lambda **kw: _taste.select_empirical_anchors(mode="search", max_chars=260, **kw),
        tracekb_hints_fn=lambda q, limit=4, deadline_ms=50: _tracekb_dead_end_check(q),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"ANTI-REINVENTION ext={len(res['external_matches'])} kb={len(res['internal_kb_matches'])} tracekb={len(res['tracekb_hints'])} scripts={len(res['existing_scripts'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_frontier())
