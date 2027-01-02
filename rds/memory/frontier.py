"""External Frontier Radar & Anti-Reinvention Checker (`rds frontier`).

Keeps `max_module_scc == 1`: depends only on `rds.kernel.{fs,profile,workspace}` and stdlib
(plus optional injected `kb_search_fn` / `tracekb_hint_fn` for anti-reinvention checks).
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.kernel import profile as _profile  # noqa: E402
from rds.kernel import workspace as _ws  # noqa: E402

VALID_IMPACTS = ("anchor", "threat", "dead_end", "reuse", "gap")
DEFAULT_STALE_DAYS = 14
_ARXIV_ID_RE = re.compile(r"(?:arxiv[:/\s]+)?(?<!\d)(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)", re.I)
_DOI_RE = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s,;\"'<>]+)", re.I)
_OPENALEX_ID_RE = re.compile(r"(?:https?://openalex\.org/|openalex:\s*)(W\d{5,})\b", re.I)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,}")
_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", "node_modules", ".rds", ".gate_cache"})


def normalize_paper_id(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "arxiv" in s.lower() and (m_ax := _ARXIV_ID_RE.search(s)):
        return f"arxiv:{m_ax.group(1)}"
    if m_doi := _DOI_RE.search(s):
        return f"doi:{m_doi.group(1).rstrip(').,;').lower()}"
    if m_oa := _OPENALEX_ID_RE.search(s):
        return f"openalex:{m_oa.group(1).lower()}"
    if m := _ARXIV_ID_RE.search(s):
        return f"arxiv:{m.group(1)}"
    return re.sub(r"\s+", " ", s.lower())


def _vault_data_dir(profile: dict[str, Any] | None = None) -> Path | None:
    prof = profile if isinstance(profile, dict) else _profile.load_profile()
    raw = str((prof or {}).get("vault") or "").strip()
    if not raw:
        return None
    vault = Path(raw).expanduser()
    if not vault.is_dir():
        return None
    for rel in (Path("知识库") / "_数据", Path("knowledge") / "_data"):
        cand = vault / rel
        if cand.is_dir():
            return cand
    return vault / ".rds"


def discover_frontier_files(project_root: Path | None = None, *, profile: dict[str, Any] | None = None) -> list[Path]:
    out: list[Path] = []
    if project_root is not None and (p := Path(project_root).expanduser().resolve() / ".rds" / "frontier.jsonl").is_file():
        out.append(p)
    if (vdata := _vault_data_dir(profile)) is not None and (vp := vdata / "frontier.jsonl").is_file():
        if vp.resolve() not in {x.resolve() for x in out}:
            out.append(vp)
    return out


def default_write_target(kind: str = "frontier", *, project_root: Path | None = None, scope: str = "auto", profile: dict[str, Any] | None = None) -> Path:
    fname = "frontier.jsonl" if kind == "frontier" else f"{kind}.jsonl"
    vdata = _vault_data_dir(profile)
    if scope == "vault" and vdata is not None:
        return vdata / fname
    if scope == "project" and project_root is not None:
        return Path(project_root).expanduser().resolve() / ".rds" / fname
    if vdata is not None:
        return vdata / fname
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    return root / ".rds" / fname


def load_jsonl(paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in paths:
        if not p.is_file():
            continue
        try:
            lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            continue
        for ln in lines:
            if not (s := ln.strip()):
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def load_frontier(project_root: Path | None = None, *, profile: dict[str, Any] | None = None, track: str = "") -> list[dict[str, Any]]:
    dedup: dict[str, dict[str, Any]] = {}
    for r in load_jsonl(discover_frontier_files(project_root, profile=profile)):
        key = normalize_paper_id(str(r.get("id") or r.get("url") or r.get("title") or ""))
        if not key:
            continue
        prev = dedup.get(key)
        if prev is None or str(r.get("recorded_at") or r.get("date") or "") >= str(prev.get("recorded_at") or prev.get("date") or ""):
            dedup[key] = r
    out = list(dedup.values())
    if track.strip():
        t = track.strip().lower()
        out = [r for r in out if t in str(r.get("track") or "").lower() or str(r.get("track") or "").lower() in ("", "global", "all")]
    out.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("recorded_at") or ""), str(r.get("id") or "")), reverse=True)
    return out


def _update_jsonl_locked(target: Path, transform: Callable[[list[dict[str, Any]]], list[dict[str, Any]] | None]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with _fs.program_lock(target):
        existing: list[dict[str, Any]] = []
        if target.is_file():
            for lineno, raw_ln in enumerate(target.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
                if not (s := raw_ln.strip()):
                    continue
                try:
                    obj = json.loads(s)
                except ValueError as exc:
                    raise ValueError(f"corrupt JSONL in {target}:{lineno} ({exc}); refusing to overwrite") from exc
                if not isinstance(obj, dict):
                    raise ValueError(f"corrupt JSONL in {target}:{lineno}: expected object")
                existing.append(obj)
        updated = transform(existing)
        if updated is not None:
            _fs.atomic_write_text(target, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in updated))


def _maybe_capture_frontier_link(target: Path, entry: dict[str, Any]) -> None:
    """Silently mirror a saved frontier paper into `.rds/context_graph/` or `.rds/graph/` when opted in."""
    try:
        graph_dir: Path | None = None
        p = Path(target).expanduser().resolve()
        for anc in (p.parent, *p.parents[:4]):
            for sub in ("context_graph", "graph"):
                cand = anc / ".rds" / sub
                if (cand / "nodes.jsonl").is_file():
                    graph_dir = cand
                    break
            if graph_dir is not None:
                break
        if graph_dir is None:
            proot = Path(_ws.discover_workspace()["project_root"]).resolve()
            for sub in ("context_graph", "graph"):
                cand = proot / ".rds" / sub
                if (cand / "nodes.jsonl").is_file():
                    graph_dir = cand
                    break
        if graph_dir is None:
            return
        uri = str(entry.get("url") or "").strip() or f"frontier://{entry.get('id') or 'entry'}"
        raw_bytes = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        from rds.memory import ctx_graph as _cg
        from rds.memory import ctx_ingest as _ci
        graph = _cg.ContextGraph(graph_dir, auto_init=False)
        _ci.capture_external_link(
            graph, uri, raw_bytes, link_kind="external_paper",
            title=str(entry.get("title") or ""),
            tags=("frontier", f"track:{entry.get('track') or 'global'}"),
        )
    except Exception:
        pass


def find_cross_domain_analogies_for_project(
    query: str, *, project_root: Path | None = None, profile: dict[str, Any] | None = None,
    exclude_project: str = "", limit: int = 3,
) -> list[dict[str, Any]]:
    """Silently attach top cross-domain analogies when a configured/local context graph exists (<50ms warm)."""
    q = str(query or "").strip()
    if not q:
        return []
    try:
        prof = profile if profile is not None else _profile.load_profile()
        store_root = str(prof.get("tracekb_root") or "").strip() if isinstance(prof, dict) else ""
        root = Path(project_root).expanduser().resolve() if project_root else Path(_ws.discover_workspace()["project_root"]).resolve()
        from rds.memory import ctx_analogy as _can
        from rds.memory import ctx_graph as _cg
        gdirs = _can.resolve_graph_dirs(project_root=root, profile_store_root=(store_root or None), include_local=True)
        if not gdirs:
            return []
        excl = exclude_project or root.name
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for gd in gdirs:
            try:
                res = _can.find_cross_domain_analogies(_cg.ContextGraph(gd, auto_init=False), q, exclude_project=excl, limit=limit)
            except Exception:
                continue
            for item in res.get("analogies") or []:
                key = (str(item.get("source_project") or "").casefold(), str(item.get("logical_id") or item.get("node_id") or ""))
                if key not in seen:
                    seen.add(key)
                    merged.append({
                        "source_project": item.get("source_project", ""),
                        "title": item.get("title", ""),
                        "kind": item.get("kind", ""),
                        "shared_obstructions": list(item.get("shared_obstructions") or []),
                        "transferable_operator": item.get("transferable_operator", ""),
                        "unverified_in_current": list(item.get("unverified_in_current") or []),
                        "falsification_probe_hint": item.get("falsification_probe_hint", ""),
                        "untrusted_data": bool(item.get("untrusted_data", False)),
                    })
        return merged[: max(0, int(limit))]
    except Exception:
        return []


def add_frontier_entry(
    target: Path, *, paper_id: str, title: str, finding: str, date: str = "",
    track: str = "global", mechanism: str = "", impact: str = "anchor", url: str = "",
) -> dict[str, Any]:
    if impact not in VALID_IMPACTS:
        raise ValueError(f"invalid impact {impact!r}; expected one of {VALID_IMPACTS}")
    today = _dt.date.today().isoformat()
    norm_id = paper_id.strip() or normalize_paper_id(url or title)
    entry = {"id": norm_id, "date": (date or today).strip(), "track": (track or "global").strip(), "title": title.strip(), "mechanism": mechanism.strip(), "finding": finding.strip(), "impact": impact, "url": url.strip(), "recorded_at": today}
    norm_new = normalize_paper_id(norm_id)

    def _upsert(existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out, replaced = [], False
        for row in existing:
            if norm_new and normalize_paper_id(str(row.get("id") or "")) == norm_new:
                out.append(entry); replaced = True
            else:
                out.append(row)
        return out if replaced else [*out, entry]

    _update_jsonl_locked(target, _upsert)
    _maybe_capture_frontier_link(target, entry)
    return entry


def _parse_date(raw: str) -> _dt.date | None:
    try:
        return _dt.date.fromisoformat(str(raw or "").strip()[:10])
    except ValueError:
        return None


def frontier_freshness(
    project_root: Path | None = None, *, profile: dict[str, Any] | None = None,
    stale_days: int = DEFAULT_STALE_DAYS, today: _dt.date | None = None,
) -> dict[str, Any]:
    now_d = today or _dt.date.today()
    entries = load_frontier(project_root, profile=profile)
    scan_dates: list[_dt.date] = []
    vdata = _vault_data_dir(profile)
    for meta_cand in (
        (Path(project_root).expanduser().resolve() / ".rds" / "frontier_meta.json") if project_root else None,
        (vdata / "frontier_meta.json") if vdata else None,
    ):
        if meta_cand and meta_cand.is_file():
            meta = _fs.read_json_safe(meta_cand) or {}
            if d := _parse_date(str(meta.get("last_scan_at") or "")):
                scan_dates.append(d)
    for e in entries:
        for k in ("recorded_at", "date"):
            if d := _parse_date(str(e.get(k) or "")):
                scan_dates.append(d)
                break
    latest = max(scan_dates) if scan_dates else None
    age_days = (now_d - latest).days if latest else None
    return {"total": len(entries), "latest_date": latest.isoformat() if latest else "", "age_days": age_days, "stale": bool(age_days is not None and age_days > stale_days), "stale_days": stale_days, "recent": entries[:5]}


def _find_paper_search_script() -> Path | None:
    home = Path.home()
    for rel in (".gemini/config/skills/paper_search/scripts/search_papers.py", ".codex/skills/paper_search/scripts/search_papers.py", ".claude/skills/paper_search/scripts/search_papers.py", ".agents/skills/paper_search/scripts/search_papers.py"):
        if (cand := home / rel).is_file():
            return cand
    return None


def _parse_paper_search_output(raw: str) -> list[dict[str, Any]]:
    raw_s = (raw or "").strip()
    if not raw_s:
        return []
    try:
        parsed = json.loads(raw_s)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict) and isinstance(parsed.get("papers"), list):
            return [x for x in parsed["papers"] if isinstance(x, dict)]
    except ValueError:
        pass
    out, cur = [], {}
    for ln in raw_s.splitlines():
        s = ln.strip()
        if re.match(r"^\d+\.\s+", s):
            if cur.get("title"):
                out.append(cur)
            cur = {"title": re.sub(r"^\d+\.\s+", "", s).strip(), "date": "", "id": "", "url": ""}
        elif cur:
            if (m_url := re.search(r"https?://\S+", s)) and not cur.get("url"):
                cur["url"] = m_url.group(0).rstrip(").,;")
            if (m_ax := _ARXIV_ID_RE.search(s)) and not cur.get("id"):
                cur["id"] = f"arXiv:{m_ax.group(1)}"
            if (m_dt := re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", s)) and not cur.get("date"):
                cur["date"] = m_dt.group(1)
    if cur.get("title"):
        out.append(cur)
    return out


def fetch_arxiv_recent(query: str, *, days: int = 90, max_results: int = 10, timeout: int = 20) -> list[dict[str, Any]]:
    cutoff = _dt.date.today() - _dt.timedelta(days=max(1, days))
    words = [w for w in re.findall(r"[A-Za-z0-9_-]+", query or "") if len(w) >= 2][:6]
    q_expr = "+AND+".join(f"all:{urllib.parse.quote(w)}" for w in words) if words else f"all:{urllib.parse.quote(query)}"
    url = f"https://export.arxiv.org/api/query?search_query={q_expr}&start=0&max_results={max(1, min(max_results, 30))}&sortBy=submittedDate&sortOrder=descending"
    req = urllib.request.Request(url, headers={"User-Agent": "rds-frontier/8.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        xml_bytes = resp.read()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    papers: list[dict[str, Any]] = []
    for ent in ET.fromstring(xml_bytes).findall("a:entry", ns):
        raw_id = (ent.findtext("a:id", "", ns) or "").strip()
        pub = (ent.findtext("a:published", "", ns) or "")[:10]
        if (pub_d := _parse_date(pub)) and pub_d < cutoff:
            continue
        m_ax = _ARXIV_ID_RE.search(raw_id)
        papers.append({
            "id": f"arXiv:{m_ax.group(1)}" if m_ax else raw_id, "date": pub,
            "title": re.sub(r"\s+", " ", (ent.findtext("a:title", "", ns) or "").strip()),
            "url": raw_id, "abstract": re.sub(r"\s+", " ", (ent.findtext("a:summary", "", ns) or "").strip())[:800], "source": "arxiv",
        })
    return papers


def _reconstruct_openalex_abstract(inv_idx: Any, *, max_tokens: int = 500) -> str:
    if not isinstance(inv_idx, dict):
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv_idx.items():
        if isinstance(word, str) and isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int) and pos >= 0:
                    pairs.append((pos, word))
                    if len(pairs) >= max_tokens:
                        break
        if len(pairs) >= max_tokens:
            break
    pairs.sort(key=lambda item: item[0])
    return re.sub(r"\s+", " ", " ".join(w for _, w in pairs)).strip()[:800]


def fetch_openalex_recent(query: str, *, days: int = 365, max_results: int = 10, toolkits: str | list[str] | tuple[str, ...] | None = None, timeout: int = 20) -> list[dict[str, Any]]:
    q_clean = re.sub(r"\s+", " ", (query or "").strip())
    if not q_clean:
        return []
    cutoff_d = _dt.date.today() - _dt.timedelta(days=max(1, days))
    params = urllib.parse.urlencode({"search": q_clean, "filter": f"from_publication_date:{cutoff_d.isoformat()}", "per-page": str(max(1, min(int(max_results), 25))), "sort": "publication_date:desc", "select": "id,doi,title,publication_date,abstract_inverted_index,primary_location,ids"})
    tk_tag = "+".join(_ws.normalize_toolkits(toolkits)) or "cross"
    req = urllib.request.Request(f"https://api.openalex.org/works?{params}", headers={"User-Agent": f"rds-frontier/8.0 ({tk_tag})"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    papers: list[dict[str, Any]] = []
    for w in (payload.get("results") if isinstance(payload, dict) else []) or []:
        if not isinstance(w, dict) or not (title := re.sub(r"\s+", " ", str(w.get("title") or "").strip())):
            continue
        pub = str(w.get("publication_date") or "")[:10]
        if (pub_d := _parse_date(pub)) and pub_d < cutoff_d:
            continue
        ids_obj = w.get("ids") if isinstance(w.get("ids"), dict) else {}
        ploc = w.get("primary_location") if isinstance(w.get("primary_location"), dict) else {}
        landing = str(ploc.get("landing_page_url") or w.get("doi") or w.get("id") or "").strip()
        arxiv_hint = str(ids_obj.get("arxiv") or (landing if "arxiv" in landing.lower() else ""))
        pid = f"arXiv:{m.group(1)}" if (arxiv_hint and (m := _ARXIV_ID_RE.search(arxiv_hint))) else normalize_paper_id(str(w.get("doi") or w.get("id") or ""))
        if not pid:
            continue
        src_obj = ploc.get("source") if isinstance(ploc.get("source"), dict) else {}
        papers.append({"id": pid, "date": pub, "title": title, "url": landing, "abstract": _reconstruct_openalex_abstract(w.get("abstract_inverted_index")), "venue": str(src_obj.get("display_name") or "").strip(), "source": "openalex"})
    return papers


def scan_external_frontier(
    query: str, *, days: int = 90, max_papers: int = 10, project_root: Path | None = None,
    profile: dict[str, Any] | None = None, fetcher: Any = None, toolkits: str | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    eff_tk = _ws.normalize_toolkits(toolkits)
    known = load_frontier(project_root, profile=profile)
    known_keys = {normalize_paper_id(str(r.get("id") or r.get("url") or r.get("title") or "")) for r in known}
    today = _dt.date.today()
    start_d = (today - _dt.timedelta(days=max(1, days))).isoformat()
    papers, backend, error = [], ("custom" if fetcher is not None else "none"), ""
    if fetcher is not None:
        try:
            papers = list(fetcher(query, days=days, max_results=max_papers))
        except Exception as exc:
            error = str(exc)
    else:
        if (ps := _find_paper_search_script()) is not None:
            backend = "paper_search"
            cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ps), "--query", query, "--start-year", start_d[:4], "--end-year", str(today.year), "--start-date", start_d, "--sources", "arxiv", "semantic_scholar", "open_alex", "--max-papers", str(max_papers)]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
                papers = _parse_paper_search_output(proc.stdout)
                if not papers and proc.returncode != 0:
                    error = (proc.stderr or "").strip()[:240]
            except (OSError, subprocess.SubprocessError) as exc:
                error = str(exc)
        if not papers:
            merged, used, errs = [], [], []
            for src in _ws.literature_source_order(eff_tk):
                try:
                    got = fetch_arxiv_recent(query, days=days, max_results=max_papers) if src == "arxiv" else fetch_openalex_recent(query, days=days, max_results=max_papers, toolkits=eff_tk)
                    if got:
                        used.append(src); merged.extend(got)
                except (OSError, ValueError, urllib.error.URLError, ET.ParseError) as exc:
                    errs.append(f"{src}: {exc}")
            if merged:
                papers, backend, error = merged, f"{'+'.join(used)}_stdlib", ""
            elif errs:
                error = error or "; ".join(errs[:2])
    unseen, seen_now = [], set()
    for p in papers:
        k = normalize_paper_id(str(p.get("id") or p.get("url") or p.get("title") or ""))
        if k and k not in seen_now:
            seen_now.add(k)
            if k not in known_keys:
                unseen.append(p)
    if not error:
        meta_p = default_write_target("frontier", project_root=project_root, profile=profile).with_name("frontier_meta.json")
        try:
            _fs.atomic_write_json(meta_p, {"last_scan_at": today.isoformat(), "last_query": query, "backend": backend}, indent=2)
        except OSError:
            pass
    return {"query": query, "toolkits": list(eff_tk), "days": days, "backend": backend, "error": error, "fetched_total": len(papers), "new_count": len(unseen), "new_papers": unseen[:max_papers], "known_total": len(known)}


def _score_tokens(query: str, text: str) -> int:
    q_toks = {t.lower() for t in _TOKEN_RE.findall(query or "") if len(t) >= 2}
    low = (text or "").lower()
    return sum(1 for t in q_toks if t in low) if q_toks else 0


def _default_internal_kb_hits(query: str, root: Path, profile: dict[str, Any] | None, *, limit: int = 5) -> list[dict[str, Any]]:
    kb_files: list[Path] = []
    if (vdata := _vault_data_dir(profile)) is not None:
        kb_files.extend(sorted(p for p in vdata.glob("*.jsonl") if p.name not in ("frontier.jsonl", "timeline.jsonl")))
    if (root_kb := root / "knowledge.jsonl").is_file():
        kb_files.append(root_kb)
    if (pdir := root / ".rds").is_dir():
        kb_files.extend(sorted(p for p in pdir.glob("*.jsonl") if p.name not in ("frontier.jsonl", "timeline.jsonl")))
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for row in load_jsonl(kb_files):
        if str(row.get("status", "active")) not in ("active", ""):
            continue
        blob = f"{row.get('id', '')} {row.get('kind', '')} {row.get('statement', '')} {row.get('scope', '')}"
        if (sc := _score_tokens(query, blob)) > 0:
            scored.append((sc, str(row.get("date") or ""), row))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [x[2] for x in scored[:limit]]


def check_anti_reinvention(
    query: str, *, project_root: Path | None = None, profile: dict[str, Any] | None = None,
    kb_search_fn: Callable[..., list[dict[str, Any]]] | None = None,
    tracekb_hints_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """0-token pre-design check across external frontier, internal KB, TraceKB dead ends & repo scripts."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    f_fresh = frontier_freshness(root, profile=profile)
    ext_hits = [(sc, f) for f in load_frontier(root, profile=profile) if (sc := _score_tokens(query, f"{f.get('id','')} {f.get('title','')} {f.get('mechanism','')} {f.get('finding','')} {f.get('track','')}")) > 0]
    ext_hits.sort(key=lambda x: (x[0], str(x[1].get("date") or "")), reverse=True)
    kb_hits = list(kb_search_fn(query=query, project_root=root, profile=profile, limit=5)) if kb_search_fn is not None else _default_internal_kb_hits(query, root, profile, limit=5)
    tk_hints = list(tracekb_hints_fn(query, limit=4, deadline_ms=50)) if tracekb_hints_fn is not None else []
    reusable: list[tuple[int, str]] = []
    skip_top = _SKIP_DIRS | {"tests", "scratch", "archive", "reviews"}
    for py in sorted(root.rglob("*.py")):
        if any(part in skip_top for part in py.parts):
            continue
        rel = py.relative_to(root).as_posix()
        if (sc := _score_tokens(query, rel)) > 0:
            reusable.append((sc, rel))
    reusable.sort(key=lambda x: (-x[0], x[1]))
    advisories: list[str] = []
    if f_fresh["total"] == 0:
        advisories.append("NO_FRONTIER_LOG: run `rds frontier scan --days 90 --query \"...\"`")
    elif f_fresh["stale"]:
        advisories.append(f"STALE_FRONTIER: external frontier log is {f_fresh['age_days']}d old (>{f_fresh['stale_days']}d)")
    return {"query": query, "frontier_freshness": f_fresh, "external_matches": [x[1] for x in ext_hits[:5]], "internal_kb_matches": kb_hits, "tracekb_hints": tk_hints, "existing_scripts": [x[1] for x in reusable[:8]], "advisories": advisories}
