"""External Frontier Alignment, digest worker, offload stats & `rds frontier` CLI over `frontier` + `ctx_graph`."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as _dt
import hashlib
import json
import os
import re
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

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)
DEFAULT_ALIGNMENT_CFG: dict[str, Any] = {
    "enabled": False, "auto_spawn": False, "days": 365, "max_papers": 10,
    "cooldown_sec": 300, "ttl_hours": 12.0, "auto_save_papers": False,
}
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
        by_model[m], by_kind[k], total = by_model.get(m, 0) + 1, by_kind.get(k, 0) + 1, total + 1
    return {"total": total, "days": days, "by_model": by_model, "by_kind": by_kind}


def resolve_worker_target(*, model: str = "", profile: dict[str, Any] | None = None, allow_network: bool = True) -> dict[str, str]:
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
        return {
            "transport": "openai_http", "model": chosen or default_model or "gpt-4o-mini",
            "base_url": b if b.endswith("/v1") else f"{b}/v1", "api_key": api_key,
            "reason": reason or "openai_http_credentials",
        }
    return {"transport": "deterministic", "model": chosen or "none", "base_url": "", "api_key": "", "reason": "offline_deterministic_fallback"}


def _call_http_text(prompt: str, target: dict[str, str], *, timeout: int = 90, **_kw: Any) -> tuple[str, str]:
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
        content = ((obj.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return ("".join(str(p.get("text", "")) for p in content if isinstance(p, dict)) if isinstance(content, list) else str(content)), ""
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return "", f"{type(exc).__name__}: {exc}"


def _trim_clean(text: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= limit:
        return s
    cut = s[: limit - 1].rsplit(" ", 1)[0] if " " in s[: limit - 1] else s[: limit - 1]
    return (cut if len(cut) >= limit // 2 else s[: limit - 1]).rstrip(" ,;:") + "…"


def _fallback_queries(query: str) -> list[str]:
    q = (query or "").strip()
    stop = {"the", "and", "for", "with", "that", "this", "from", "our", "use", "using", "via", "into"}
    uniq = [t for t in dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", q)) if t.lower() not in stop]
    out = [q] if q else []
    if len(uniq) >= 3 and (cand := " ".join(uniq[:6])).lower() != q.lower():
        out.append(cand)
    return out[:3] or ["machine learning reasoning"]


def _det_align(candidates: list[dict[str, Any]], anti_re: dict[str, Any]) -> dict[str, Any]:
    top = candidates[:4]
    bases = [{"id": c["id"], "title": c["title"][:90], "venue_year": c.get("date", "")[:4] or "recent", "role": "shoulder", "why": "Lexical match"} for c in top[:3]]
    return {
        "sota_horizon": "; ".join(f"{c['id']}: {c['title'][:75]}" for c in top[:2]) or "No live candidate papers fetched.",
        "field_relation": "extendable" if len(top) >= 2 else "complementary",
        "borrowable_primitives": [f"Inspect {b['id']}" for b in bases[:2]],
        "known_traps_to_skip": [], "prior_weaknesses_and_our_edge": [],
        "open_gap_to_win": f"Offline fallback matched {len(candidates)} papers, {len(anti_re.get('external_matches') or [])} local frontier entries.",
        "must_cite_baselines": bases, "unifying_lens": "", "new_papers_to_save": [],
    }


def align_frontier(
    query: str, *, project_root: Path | None = None, days: int = 365, max_papers: int = 10,
    model: str = "", auto_save: bool = True, dry_run: bool = False, profile: dict[str, Any] | None = None,
    fetcher: Callable[..., dict[str, Any]] | None = None, caller: Callable[..., tuple[str, str]] | None = None,
    allow_network: bool = True, toolkits: str | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Grounded External Frontier Alignment + cross-domain `ctx_graph` analogies + hallucination ID filter."""
    root = (project_root or Path.cwd()).resolve()
    eff_tk = _ws.normalize_toolkits(toolkits)
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    target = resolve_worker_target(model=model, profile=prof, allow_network=allow_network)
    now_iso, fn = _dt.datetime.now().isoformat(timespec="seconds"), (caller or _call_http_text)
    expanded_queries = _fallback_queries(query)
    if ((target.get("transport") != "deterministic" and allow_network) or caller is not None):
        q_prompt = f'Cross-disciplinary search expansion: translate to 3 English search queries JSON {{"queries": [...]}}: {query[:500]}'
        raw_q, _ = fn(q_prompt, target, cwd=root, timeout=60)
        if isinstance(pq := (_extract_json_payload(raw_q) if raw_q else None), dict) and isinstance(pq.get("queries"), list):
            expanded_queries = [str(x).strip()[:120] for x in pq["queries"] if str(x).strip()][:3] or expanded_queries
    max_cap, by_id = max(0, int(max_papers)), {}

    def _add(item: dict[str, Any], eq: str, default_src: str = "arxiv") -> None:
        if len(by_id) < max_cap and (pid := _fr.normalize_paper_id(str(item.get("id") or ""))) and pid not in by_id:
            by_id[pid] = {
                "id": pid, "title": str(item.get("title") or "")[:180], "date": str(item.get("date") or "")[:10],
                "summary": str(item.get("abstract") or item.get("summary") or item.get("finding") or "")[:360],
                "url": str(item.get("url") or ""), "source": str(item.get("source") or default_src), "matched_query": eq,
            }

    if fetcher is not None:
        for eq in expanded_queries:
            try:
                pack = fetcher(eq, days=days, max_papers=max(1, min(8, max_cap)), project_root=root)
                for item in [*(pack.get("new_papers") or []), *(pack.get("unseen") or []), *(pack.get("already_known") or [])]:
                    if isinstance(item, dict):
                        _add(item, eq)
            except Exception:
                continue
    elif allow_network and max_cap > 0:
        with ThreadPoolExecutor(max_workers=min(3, len(expanded_queries))) as ex:
            def _fetch(eq: str) -> tuple[str, list[dict[str, Any]]]:
                rows: list[dict[str, Any]] = []
                try:
                    pack = _fr.scan_external_frontier(
                        eq, days=days, max_papers=max(1, min(8, max_cap)),
                        project_root=root, profile=prof, toolkits=eff_tk or None,
                    )
                    for item in [*(pack.get("new_papers") or []), *(pack.get("unseen") or []), *(pack.get("already_known") or [])]:
                        if isinstance(item, dict):
                            rows.append(item)
                except Exception:
                    pass
                return eq, rows
            for eq, rows in ex.map(_fetch, expanded_queries):
                for item in rows:
                    _add(item, eq)
    anti_re = _fr.check_anti_reinvention(query, project_root=root, profile=prof)
    for ext in (anti_re.get("external_matches") or [])[:5]:
        _add({**ext, "source": "local_frontier"}, query, default_src="local_frontier")
    candidates = list(by_id.values())[:max_cap]

    worker_error, rejected_ids = "", []
    if (target["transport"] != "deterministic" and allow_network) or caller is not None:
        prompt = (
            f"Align research query against verified retrieved papers (cite ONLY candidate IDs):\nQuery: {query[:600]}\n"
            f"Papers: {json.dumps(candidates, ensure_ascii=False)}\n"
            'Return JSON: {"sota_horizon","field_relation","borrowable_primitives":[],'
            '"known_traps_to_skip":[],"prior_weaknesses_and_our_edge":[],"open_gap_to_win",'
            '"must_cite_baselines":[],"unifying_lens","new_papers_to_save":[]}'
        )
        raw, worker_error = fn(prompt, target, cwd=root, timeout=120)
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
            v_bases, v_save, v_weak = [], [], []
            for b in (parsed.get("must_cite_baselines") or [])[:4]:
                if isinstance(b, dict) and (bpid := _fr.normalize_paper_id(str(b.get("id") or ""))) in by_id:
                    v_bases.append({
                        "id": bpid, "title": _trim_clean(by_id[bpid]["title"], 110),
                        "venue_year": str(b.get("venue_year") or by_id[bpid]["date"][:4] or "recent")[:30],
                        "role": str(b.get("role") or "comparator")[:20],
                        "why": _trim_clean(_clean_ids(str(b.get("why") or "")), 200),
                    })
                elif isinstance(b, dict) and b.get("id"):
                    rejected_ids.append(_fr.normalize_paper_id(str(b["id"])))
            for it in (parsed.get("new_papers_to_save") or []):
                if isinstance(it, dict) and (spid := _fr.normalize_paper_id(str(it.get("id") or ""))) in by_id:
                    v_save.append({**it, "id": spid, "title": by_id[spid]["title"]})
                elif isinstance(it, dict) and it.get("id"):
                    rejected_ids.append(_fr.normalize_paper_id(str(it["id"])))
            for w in (parsed.get("prior_weaknesses_and_our_edge") or [])[:3]:
                if isinstance(w, dict):
                    raw_pid = str(w.get("paper_id") or w.get("id") or "")
                    if raw_pid:
                        fids = [_fr.normalize_paper_id(m.group(0)) for rx in (_fr._ARXIV_ID_RE, _fr._DOI_RE, _fr._OPENALEX_ID_RE) for m in rx.finditer(raw_pid)]
                        bad = [fid for fid in fids if fid and fid not in by_id]
                        if bad or (not fids and _fr.normalize_paper_id(raw_pid) not in by_id):
                            rejected_ids.extend(bad or [_fr.normalize_paper_id(raw_pid)])
                            continue
                    v_weak.append({k: (_clean_ids(v) if isinstance(v, str) else v) for k, v in w.items()})
                elif isinstance(w, str) and w.strip():
                    v_weak.append(_trim_clean(_clean_ids(w), 260))
            alignment = {
                "sota_horizon": _trim_clean(_clean_ids(str(parsed.get("sota_horizon") or "")), 520),
                "field_relation": rel if rel in _REL_LABEL else "extendable",
                "borrowable_primitives": [_trim_clean(_clean_ids(str(x)), 280) for x in (parsed.get("borrowable_primitives") or [])[:3] if str(x).strip()],
                "known_traps_to_skip": [_trim_clean(_clean_ids(str(x)), 260) for x in (parsed.get("known_traps_to_skip") or [])[:2] if str(x).strip()],
                "prior_weaknesses_and_our_edge": v_weak, "open_gap_to_win": _trim_clean(_clean_ids(str(parsed.get("open_gap_to_win") or "")), 480),
                "must_cite_baselines": v_bases, "unifying_lens": _trim_clean(_clean_ids(str(parsed.get("unifying_lens") or "")), 340), "new_papers_to_save": v_save,
            }
        else:
            alignment = _det_align(candidates, anti_re)
    else:
        alignment = _det_align(candidates, anti_re)

    saved_ids: list[str] = []
    if auto_save and not dry_run:
        tgt_file = _fr.default_write_target("frontier", project_root=root, scope="auto", profile=prof)
        for item in (alignment.get("new_papers_to_save") or [])[:5]:
            pid = _fr.normalize_paper_id(str(item.get("id") or ""))
            if (src := by_id.get(pid)) and src.get("source") != "local_frontier":
                imp = str(item.get("impact") or "anchor").lower().strip()
                _fr.add_frontier_entry(
                    tgt_file, paper_id=pid, title=src["title"],
                    finding=str(item.get("finding") or src.get("summary") or "")[:260],
                    track=root.name, date=src.get("date") or _dt.date.today().isoformat(),
                    impact=imp if imp in _fr.VALID_IMPACTS else "anchor", url=src.get("url") or "",
                )
                saved_ids.append(pid)

    align_id = hashlib.sha256(f"{now_iso}:{query}:{len(candidates)}".encode("utf-8")).hexdigest()[:12]
    record = {
        "align_id": align_id, "toolkits": list(eff_tk), "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "query": query[:300], "expanded_queries": expanded_queries, "worker_model": target["model"],
        "worker_transport": target["transport"], "worker_reason": target["reason"], "worker_error": worker_error,
        "papers_considered": len(candidates), "tracekb_dead_end_hints": [],
        "cross_domain_analogies": _fr.find_cross_domain_analogies_for_project(query, project_root=root, profile=prof, exclude_project=root.name, limit=3),
        "saved_ids": saved_ids, "rejected_hallucinated_ids": list(dict.fromkeys(r for r in rejected_ids if r)), "alignment": alignment,
    }
    if not dry_run:
        _fs.atomic_write_json(root / ".rds" / "frontier_align_latest.json", record)
        record_offload_event("frontier_align", target["model"], transport=target["transport"], meta={"papers": len(candidates), "saved": len(saved_ids)})
    return record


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
    eff_track, digested, llm_error = (track or root.name or "global").strip(), [], ""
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
                    digested.append({
                        "id": str(orig["id"]), "title": str(orig["title"]),
                        "date": str(orig.get("date") or _dt.date.today().isoformat())[:10],
                        "url": str(orig.get("url") or ""), "track": eff_track,
                        "impact": imp if imp in _fr.VALID_IMPACTS else "anchor",
                        "mechanism": str(item.get("mechanism") or "")[:120],
                        "finding": str(item.get("finding") or "")[:240],
                    })
        else:
            for p in unseen[:5]:
                digested.append({
                    "id": str(p.get("id") or p.get("title", "")[:40]), "title": str(p.get("title") or ""),
                    "date": str(p.get("date") or _dt.date.today().isoformat())[:10],
                    "url": str(p.get("url") or ""), "track": eff_track, "impact": "anchor",
                    "mechanism": query[:80], "finding": str(p.get("abstract") or f"Matched {query!r}")[:180],
                })
    target_file = _fr.default_write_target("frontier", project_root=root, scope=scope, profile=prof)
    saved = [] if dry_run else [
        _fr.add_frontier_entry(
            target_file, paper_id=d["id"], title=d["title"], finding=d["finding"],
            date=d["date"], track=d["track"], mechanism=d["mechanism"], impact=d["impact"], url=d["url"],
        )
        for d in digested
    ]
    return {
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "query": query, "days": days,
        "scan_backend": scan.get("backend"), "fetched_total": scan.get("fetched_total", 0),
        "unseen_count": len(unseen), "worker_model": target["model"], "worker_transport": target["transport"],
        "llm_error": llm_error, "dry_run": dry_run, "saved_count": len(saved),
        "target_file": str(target_file), "entries": digested,
    }


def format_compact_brief(record: dict[str, Any], *, max_chars: int = 860) -> str:
    al = record.get("alignment") or {}
    if not (al.get("sota_horizon") or al.get("open_gap_to_win")):
        return ""
    rel = str(al.get("field_relation") or "extendable")
    lines = [f"[Frontier Align · {record.get('worker_model', 'worker')} · {_REL_LABEL.get(rel, rel)} · {record.get('papers_considered', 0)} papers]"]
    if borrows := (al.get("borrowable_primitives") or []):
        lines.append(f"- Borrowable: {borrows[0]}")
    if gap := (al.get("open_gap_to_win") or al.get("sota_horizon") or ""):
        lines.append(f"- Open gap: {gap}")
    txt = "\n".join(lines)
    return txt if len(txt) <= max_chars else (txt[: max_chars - 1].rstrip() + "…")


def main_frontier(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds frontier", description="External Frontier Timeline & anti-reinvention radar.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    spec = (
        ("list", (("--root", {"type": Path, "default": None}), ("--track", {"default": ""}),
                  ("--limit", {"type": int, "default": 12}), ("--json", {"action": "store_true"}))),
        ("add", (("--id", {"required": True, "dest": "paper_id"}), ("--title", {"required": True}),
                 ("--finding", {"required": True}), ("--date", {"default": ""}), ("--track", {"default": "global"}),
                 ("--mechanism", {"default": ""}), ("--impact", {"choices": _fr.VALID_IMPACTS, "default": "anchor"}),
                 ("--url", {"default": ""}), ("--scope", {"choices": ("auto", "vault", "project"), "default": "auto"}),
                 ("--root", {"type": Path, "default": None}))),
        ("scan", (("--query", {"required": True}), ("--days", {"type": int, "default": 90}),
                  ("--max-papers", {"type": int, "default": 10}), ("--toolkit", {"default": ""}),
                  ("--root", {"type": Path, "default": None}), ("--json", {"action": "store_true"}))),
        ("check", (("--query", {"required": True}), ("--root", {"type": Path, "default": None}),
                   ("--json", {"action": "store_true"}))),
        ("digest", (("--query", {"default": ""}), ("--days", {"type": int, "default": 90}),
                    ("--max-papers", {"type": int, "default": 8}), ("--track", {"default": ""}),
                    ("--model", {"default": ""}), ("--scope", {"choices": ("auto", "vault", "project"), "default": "auto"}),
                    ("--dry-run", {"action": "store_true"}), ("--root", {"type": Path, "default": None}),
                    ("--json", {"action": "store_true"}))),
        ("align", (("query", {"nargs": "?", "default": ""}), ("--days", {"type": int, "default": 365}),
                   ("--max-papers", {"type": int, "default": 10}), ("--model", {"default": ""}),
                   ("--latest", {"action": "store_true"}), ("--no-save", {"action": "store_true"}),
                   ("--toolkit", {"default": ""}), ("--dry-run", {"action": "store_true"}),
                   ("--root", {"type": Path, "default": None}), ("--json", {"action": "store_true"}))),
    )
    for name, flags in spec:
        sp = sub.add_parser(name)
        for fl, kw in flags:
            sp.add_argument(fl, **kw)
    args = ap.parse_args(argv)
    if args.cmd == "list":
        rows, fresh = _fr.load_frontier(args.root, track=args.track)[: args.limit], _fr.frontier_freshness(args.root)
        msg = f"FRONTIER TIMELINE ({len(rows)}/{fresh['total']}, stale={fresh['stale']})"
        print(json.dumps({"freshness": fresh, "entries": rows}, ensure_ascii=False, indent=2) if args.json else msg)
        return 0
    if args.cmd == "add":
        tgt = _fr.default_write_target("frontier", project_root=args.root, scope=args.scope)
        ent = _fr.add_frontier_entry(
            tgt, paper_id=args.paper_id, title=args.title, finding=args.finding, date=args.date,
            track=args.track, mechanism=args.mechanism, impact=args.impact, url=args.url,
        )
        print(f"FRONTIER SAVED -> {tgt} ({ent['id']})")
        return 0
    if args.cmd == "scan":
        res = _fr.scan_external_frontier(
            args.query, days=args.days, max_papers=args.max_papers,
            project_root=args.root, toolkits=args.toolkit or None,
        )
        msg = f"FRONTIER SCAN [{res['backend']}] fetched={res['fetched_total']} new={res['new_count']}"
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else msg)
        return 0
    if args.cmd == "digest":
        if not args.query.strip():
            return 2
        res = digest_frontier(
            args.query, days=args.days, max_papers=args.max_papers, track=args.track,
            scope=args.scope, model=args.model, project_root=args.root, dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"FRONTIER DIGEST saved={res['saved_count']}")
        return 0
    if args.cmd == "align":
        root = (args.root or Path.cwd()).resolve()
        if args.latest:
            rec = _fs.read_json_safe(root / ".rds" / "frontier_align_latest.json")
            out = format_compact_brief(rec, max_chars=3600) if rec else "No saved alignment."
            print(json.dumps(rec, ensure_ascii=False, indent=2) if args.json else out)
            return 0
        if not args.query.strip():
            return 2
        rec = align_frontier(
            args.query, project_root=root, days=args.days, max_papers=args.max_papers,
            model=args.model, auto_save=not args.no_save, dry_run=args.dry_run, toolkits=args.toolkit or None,
        )
        print(json.dumps(rec, ensure_ascii=False, indent=2) if args.json else format_compact_brief(rec, max_chars=3600))
        return 0
    res = _fr.check_anti_reinvention(args.query, project_root=args.root)
    msg = f"ANTI-REINVENTION ext={len(res['external_matches'])} scripts={len(res['existing_scripts'])}"
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main_frontier())
