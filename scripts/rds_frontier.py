"""Dual-track External Frontier Radar & Rolling Internal Timeline (`rds frontier` / `rds timeline`).

Prevents models from reinventing recently published mechanisms or repeating internal dead ends:
1. External Frontier Timeline (`frontier.jsonl`): reverse-chronological log of recent papers/preprints
   with concrete mechanisms, proven/falsified findings, and collision/gap verdicts; paired with
   `rds frontier scan` (wrapping local `paper_search` with stdlib arXiv API fallback) and a 14-day
   `STALE_FRONTIER` freshness signal.
2. Rolling Internal Timeline (`timeline.jsonl` + zero-token auto-aggregation): merges explicit
   pivots/milestones, fresh disk artifacts (with extracted headlines), and recent Colab completions.
3. Anti-Reinvention Pre-Check (`rds frontier check`): 0-token pre-design scan across external
   frontier entries, internal KB/dead ends, and existing repo scripts before creating new variants.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_compute_leases as _cl  # noqa: E402
import rds_freshness  # noqa: E402
import rds_frontier_cli  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402
import rds_toolkits  # noqa: E402

main_frontier = rds_frontier_cli.main_frontier
main_timeline = rds_frontier_cli.main_timeline

VALID_IMPACTS = ("anchor", "threat", "dead_end", "reuse", "gap")
VALID_KINDS = ("pivot", "result", "paper", "dead_end", "milestone")
DEFAULT_STALE_DAYS = 14
_ARXIV_ID_RE = re.compile(r"(?:arxiv[:/\s]+)?(?<!\d)(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)", re.I)
_DOI_RE = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s,;\"'<>]+)", re.I)
_OPENALEX_ID_RE = re.compile(r"(?:https?://openalex\.org/|openalex:\s*)(W\d{5,})\b", re.I)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,}")


def normalize_paper_id(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "arxiv" in s.lower():
        if m_ax := _ARXIV_ID_RE.search(s):
            return f"arxiv:{m_ax.group(1)}"
    if m_doi := _DOI_RE.search(s):
        return f"doi:{m_doi.group(1).rstrip(').,;').lower()}"
    if m_oa := _OPENALEX_ID_RE.search(s):
        return f"openalex:{m_oa.group(1).lower()}"
    if m := _ARXIV_ID_RE.search(s):
        return f"arxiv:{m.group(1)}"
    return re.sub(r"\s+", " ", s.lower())


def _vault_data_dir(profile: dict[str, Any] | None = None) -> Path | None:
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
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
    if project_root is not None:
        p = Path(project_root).expanduser().resolve() / ".rds" / "frontier.jsonl"
        if p.is_file():
            out.append(p)
    vdata = _vault_data_dir(profile)
    if vdata is not None:
        vp = vdata / "frontier.jsonl"
        if vp.is_file() and vp.resolve() not in {x.resolve() for x in out}:
            out.append(vp)
    return out


def discover_timeline_files(project_root: Path | None = None, *, profile: dict[str, Any] | None = None) -> list[Path]:
    out: list[Path] = []
    if project_root is not None:
        p = Path(project_root).expanduser().resolve() / ".rds" / "timeline.jsonl"
        if p.is_file():
            out.append(p)
    vdata = _vault_data_dir(profile)
    if vdata is not None:
        vp = vdata / "timeline.jsonl"
        if vp.is_file() and vp.resolve() not in {x.resolve() for x in out}:
            out.append(vp)
    return out


def default_write_target(kind: str, *, project_root: Path | None = None, scope: str = "auto", profile: dict[str, Any] | None = None) -> Path:
    fname = "frontier.jsonl" if kind == "frontier" else "timeline.jsonl"
    if scope == "vault":
        vdata = _vault_data_dir(profile)
        if vdata is not None:
            return vdata / fname
    if scope == "project" and project_root is not None:
        return Path(project_root).expanduser().resolve() / ".rds" / fname
    vdata = _vault_data_dir(profile)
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
            s = ln.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def load_frontier(project_root: Path | None = None, *, profile: dict[str, Any] | None = None, track: str = "") -> list[dict[str, Any]]:
    rows = load_jsonl(discover_frontier_files(project_root, profile=profile))
    dedup: dict[str, dict[str, Any]] = {}
    for r in rows:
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


def _update_jsonl_locked(
    target: Path,
    transform: Callable[[list[dict[str, Any]]], list[dict[str, Any]] | None],
) -> None:
    """Read, validate, transform, and atomically rewrite a JSONL ledger under an exclusive lock."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with _cl._compute_lock(target):
        existing: list[dict[str, Any]] = []
        if target.is_file():
            for lineno, raw_ln in enumerate(target.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
                s = raw_ln.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError as exc:
                    raise ValueError(f"corrupt JSONL in {target}:{lineno} ({exc}); refusing to overwrite") from exc
                if not isinstance(obj, dict):
                    raise ValueError(
                        f"corrupt JSONL in {target}:{lineno} (expected object, got {type(obj).__name__}); refusing to overwrite"
                    )
                existing.append(obj)
        updated = transform(existing)
        if updated is None:
            return
        payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in updated)
        rds_fs_util.atomic_write_text(target, payload, encoding="utf-8", newline="\n")


def add_frontier_entry(
    target: Path,
    *,
    paper_id: str,
    title: str,
    finding: str,
    date: str = "",
    track: str = "global",
    mechanism: str = "",
    impact: str = "anchor",
    url: str = "",
) -> dict[str, Any]:
    if impact not in VALID_IMPACTS:
        raise ValueError(f"invalid impact {impact!r}; expected one of {VALID_IMPACTS}")
    today = _dt.date.today().isoformat()
    norm_id = paper_id.strip() or normalize_paper_id(url or title)
    entry = {
        "id": norm_id,
        "date": (date or today).strip(),
        "track": (track or "global").strip(),
        "title": title.strip(),
        "mechanism": mechanism.strip(),
        "finding": finding.strip(),
        "impact": impact,
        "url": url.strip(),
        "recorded_at": today,
    }
    norm_new = normalize_paper_id(norm_id)

    def _upsert(existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
        updated: list[dict[str, Any]] = []
        replaced = False
        for row in existing:
            if normalize_paper_id(str(row.get("id") or "")) == norm_new and norm_new:
                updated.append(entry)
                replaced = True
            else:
                updated.append(row)
        if not replaced:
            updated.append(entry)
        return updated

    _update_jsonl_locked(target, _upsert)
    return entry


def add_timeline_entry(
    target: Path,
    *,
    summary: str,
    track: str = "global",
    kind: str = "milestone",
    ref: str = "",
    ts: str = "",
) -> dict[str, Any]:
    if kind not in VALID_KINDS:
        raise ValueError(f"invalid kind {kind!r}; expected one of {VALID_KINDS}")
    now_s = (ts or _dt.datetime.now().strftime("%Y-%m-%d %H:%M")).strip()
    entry = {
        "ts": now_s,
        "track": (track or "global").strip(),
        "kind": kind,
        "summary": summary.strip(),
        "ref": ref.strip(),
    }

    def _append_unique(existing: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        if any(
            str(r.get("ts") or "") == now_s
            and str(r.get("track") or "") == entry["track"]
            and str(r.get("summary") or "") == entry["summary"]
            for r in existing
        ):
            return None
        return [*existing, entry]

    _update_jsonl_locked(target, _append_unique)
    return entry


def _parse_date(raw: str) -> _dt.date | None:
    s = str(raw or "").strip()[:10]
    try:
        return _dt.date.fromisoformat(s)
    except ValueError:
        return None


def frontier_freshness(
    project_root: Path | None = None,
    *,
    profile: dict[str, Any] | None = None,
    stale_days: int = DEFAULT_STALE_DAYS,
    today: _dt.date | None = None,
) -> dict[str, Any]:
    """Compute whether external frontier radar is stale (> stale_days since last scan or latest recorded entry)."""
    now_d = today or _dt.date.today()
    entries = load_frontier(project_root, profile=profile)
    scan_dates: list[_dt.date] = []
    for meta_cand in (
        (Path(project_root).expanduser().resolve() / ".rds" / "frontier_meta.json") if project_root else None,
        (_vault_data_dir(profile) / "frontier_meta.json") if _vault_data_dir(profile) else None,
    ):
        if meta_cand and meta_cand.is_file():
            try:
                m = json.loads(meta_cand.read_text(encoding="utf-8-sig"))
                d = _parse_date(str(m.get("last_scan_at") or ""))
                if d:
                    scan_dates.append(d)
            except (OSError, ValueError):
                pass
    for e in entries:
        for k in ("recorded_at", "date"):
            d = _parse_date(str(e.get(k) or ""))
            if d:
                scan_dates.append(d)
                break
    latest = max(scan_dates) if scan_dates else None
    age_days = (now_d - latest).days if latest else None
    stale = (age_days is not None and age_days > stale_days)
    return {
        "total": len(entries),
        "latest_date": latest.isoformat() if latest else "",
        "age_days": age_days,
        "stale": stale,
        "stale_days": stale_days,
        "recent": entries[:5],
    }


def _find_paper_search_script() -> Path | None:
    home = Path.home()
    for rel in (
        ".gemini/config/skills/paper_search/scripts/search_papers.py",
        ".codex/skills/paper_search/scripts/search_papers.py",
        ".claude/skills/paper_search/scripts/search_papers.py",
        ".agents/skills/paper_search/scripts/search_papers.py",
    ):
        cand = home / rel
        if cand.is_file():
            return cand
    return None


def _parse_paper_search_output(raw: str) -> list[dict[str, Any]]:
    """Parse structured JSON or text blocks emitted by local `paper_search/scripts/search_papers.py`."""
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
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    for ln in raw_s.splitlines():
        s = ln.strip()
        if re.match(r"^\d+\.\s+", s):
            if cur.get("title"):
                out.append(cur)
            cur = {"title": re.sub(r"^\d+\.\s+", "", s).strip(), "date": "", "id": "", "url": ""}
        elif cur:
            m_url = re.search(r"https?://\S+", s)
            if m_url and not cur.get("url"):
                cur["url"] = m_url.group(0).rstrip(").,;")
            m_ax = _ARXIV_ID_RE.search(s)
            if m_ax and not cur.get("id"):
                cur["id"] = f"arXiv:{m_ax.group(1)}"
            m_dt = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", s)
            if m_dt and not cur.get("date"):
                cur["date"] = m_dt.group(1)
    if cur.get("title"):
        out.append(cur)
    return out


def fetch_arxiv_recent(query: str, *, days: int = 90, max_results: int = 10, timeout: int = 20) -> list[dict[str, Any]]:
    """Zero-dependency stdlib arXiv Atom API fallback returning recent papers sorted by submittedDate."""
    import urllib.parse
    import urllib.request
    import xml.etree.ElementTree as ET

    cutoff = _dt.date.today() - _dt.timedelta(days=max(1, days))
    words = [w for w in re.findall(r"[A-Za-z0-9_-]+", query or "") if len(w) >= 2][:6]
    q_expr = "+AND+".join(f"all:{urllib.parse.quote(w)}" for w in words) if words else f"all:{urllib.parse.quote(query)}"
    url = f"https://export.arxiv.org/api/query?search_query={q_expr}&start=0&max_results={max(1, min(max_results, 30))}&sortBy=submittedDate&sortOrder=descending"
    req = urllib.request.Request(url, headers={"User-Agent": "rds-frontier/8.10"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        xml_bytes = resp.read()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml_bytes)
    papers: list[dict[str, Any]] = []
    for ent in root.findall("a:entry", ns):
        raw_id = (ent.findtext("a:id", "", ns) or "").strip()
        title = re.sub(r"\s+", " ", (ent.findtext("a:title", "", ns) or "").strip())
        pub = (ent.findtext("a:published", "", ns) or "")[:10]
        pub_d = _parse_date(pub)
        if pub_d and pub_d < cutoff:
            continue
        m_ax = _ARXIV_ID_RE.search(raw_id)
        pid = f"arXiv:{m_ax.group(1)}" if m_ax else raw_id
        abst = re.sub(r"\s+", " ", (ent.findtext("a:summary", "", ns) or "").strip())
        papers.append({"id": pid, "date": pub, "title": title, "url": raw_id, "abstract": abst[:800], "source": "arxiv"})
    return papers


def _reconstruct_openalex_abstract(inv_idx: Any, *, max_tokens: int = 500) -> str:
    """Reconstruct plain abstract text from OpenAlex's `abstract_inverted_index`."""
    if not isinstance(inv_idx, dict):
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv_idx.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                pairs.append((pos, word))
                if len(pairs) >= max_tokens:
                    break
        if len(pairs) >= max_tokens:
            break
    if not pairs:
        return ""
    pairs.sort(key=lambda item: item[0])
    return re.sub(r"\s+", " ", " ".join(w for _, w in pairs)).strip()[:800]


def fetch_openalex_recent(
    query: str,
    *,
    days: int = 365,
    max_results: int = 10,
    toolkits: str | list[str] | tuple[str, ...] | None = None,
    timeout: int = 20,
) -> list[dict[str, Any]]:
    """Zero-dependency stdlib OpenAlex REST API fallback for cross-disciplinary literature coverage."""
    import urllib.parse
    import urllib.request

    cutoff_d = _dt.date.today() - _dt.timedelta(days=max(1, days))
    q_clean = re.sub(r"\s+", " ", (query or "").strip())
    if not q_clean:
        return []
    per_page = max(1, min(int(max_results), 25))
    params = urllib.parse.urlencode({
        "search": q_clean,
        "filter": f"from_publication_date:{cutoff_d.isoformat()}",
        "per-page": str(per_page),
        "sort": "publication_date:desc",
        "select": "id,doi,title,publication_date,abstract_inverted_index,primary_location,ids",
    })
    url = f"https://api.openalex.org/works?{params}"
    tk_tag = "+".join(rds_toolkits.normalize_toolkits(toolkits)) or "cross"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"rds-frontier/9.8 ({tk_tag})"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    papers: list[dict[str, Any]] = []
    for w in rows:
        if not isinstance(w, dict):
            continue
        title = re.sub(r"\s+", " ", str(w.get("title") or "").strip())
        if not title:
            continue
        pub = str(w.get("publication_date") or "")[:10]
        pub_d = _parse_date(pub)
        if pub_d and pub_d < cutoff_d:
            continue
        ids_obj = w.get("ids") if isinstance(w.get("ids"), dict) else {}
        ploc = w.get("primary_location") if isinstance(w.get("primary_location"), dict) else {}
        src_obj = ploc.get("source") if isinstance(ploc.get("source"), dict) else {}
        venue = str(src_obj.get("display_name") or "").strip()
        landing = str(ploc.get("landing_page_url") or w.get("doi") or w.get("id") or "").strip()
        arxiv_hint = str(ids_obj.get("arxiv") or (landing if "arxiv" in landing.lower() else ""))
        if arxiv_hint and (m_ax := _ARXIV_ID_RE.search(arxiv_hint)):
            pid = f"arXiv:{m_ax.group(1)}"
        elif w.get("doi"):
            pid = normalize_paper_id(str(w["doi"]))
        else:
            pid = normalize_paper_id(str(w.get("id") or ""))
        if not pid:
            continue
        abst = _reconstruct_openalex_abstract(w.get("abstract_inverted_index"))
        papers.append({
            "id": pid,
            "date": pub,
            "title": title,
            "url": landing,
            "abstract": abst,
            "venue": venue,
            "source": "openalex",
        })
    return papers


def scan_external_frontier(
    query: str,
    *,
    days: int = 90,
    max_papers: int = 10,
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    fetcher: Any = None,
    toolkits: str | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Scan external literature (paper_search or stdlib arXiv+OpenAlex) and dedup against frontier.jsonl."""
    eff_toolkits = rds_toolkits.normalize_toolkits(toolkits)
    known = load_frontier(project_root, profile=profile)
    known_keys = {normalize_paper_id(str(r.get("id") or r.get("url") or r.get("title") or "")) for r in known}
    today = _dt.date.today()
    start_d = (today - _dt.timedelta(days=max(1, days))).isoformat()

    papers: list[dict[str, Any]] = []
    backend = "custom" if fetcher is not None else "none"
    error = ""
    if fetcher is not None:
        try:
            papers = list(fetcher(query, days=days, max_results=max_papers))
        except Exception as exc:
            error = str(exc)
    else:
        ps = _find_paper_search_script()
        if ps is not None:
            backend = "paper_search"
            cmd = [
                sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ps),
                "--query", query,
                "--start-year", str(int(start_d[:4])),
                "--end-year", str(today.year),
                "--start-date", start_d,
                "--sources", "arxiv", "semantic_scholar", "open_alex",
                "--max-papers", str(max_papers),
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
                papers = _parse_paper_search_output(proc.stdout)
                if not papers and proc.returncode != 0:
                    error = (proc.stderr or "").strip()[:240]
            except (OSError, subprocess.SubprocessError) as exc:
                error = str(exc)
        if not papers:
            import urllib.error
            import xml.etree.ElementTree as ET

            src_order = rds_toolkits.literature_source_order(eff_toolkits)
            used_srcs: list[str] = []
            errs: list[str] = []
            merged: list[dict[str, Any]] = []
            for src in src_order:
                try:
                    if src == "arxiv":
                        got = fetch_arxiv_recent(query, days=days, max_results=max_papers)
                    else:
                        got = fetch_openalex_recent(query, days=days, max_results=max_papers, toolkits=eff_toolkits)
                    if got:
                        used_srcs.append(src)
                        merged.extend(got)
                except (OSError, ValueError, urllib.error.URLError, ET.ParseError) as exc:
                    errs.append(f"{src}: {exc}")
            if merged:
                papers = merged
                backend = f"{'+'.join(used_srcs)}_stdlib"
                error = ""
            elif errs:
                error = error or "; ".join(errs[:2])

    unseen: list[dict[str, Any]] = []
    seen_now: set[str] = set()
    for p in papers:
        k = normalize_paper_id(str(p.get("id") or p.get("url") or p.get("title") or ""))
        if not k or k in seen_now:
            continue
        seen_now.add(k)
        if k not in known_keys:
            unseen.append(p)
    if not error:
        meta_p = default_write_target("frontier", project_root=project_root, profile=profile).with_name("frontier_meta.json")
        try:
            rds_fs_util.atomic_write_json(
                meta_p,
                {"last_scan_at": today.isoformat(), "last_query": query, "backend": backend},
                indent=2,
            )
        except OSError:
            pass

    return {
        "query": query,
        "toolkits": list(eff_toolkits),
        "days": days,
        "backend": backend,
        "error": error,
        "fetched_total": len(papers),
        "new_count": len(unseen),
        "new_papers": unseen[:max_papers],
        "known_total": len(known),
    }


def _recent_colab_events(hours: int = 48, *, hub_home: Path | None = None) -> list[dict[str, Any]]:
    base = rds_profile.resolve_colab_hub_dir(hub_home)
    db_path = base / "hub.db"
    if not db_path.is_file():
        return []
    import sqlite3

    cutoff = (_dt.datetime.now() - _dt.timedelta(hours=max(1, hours))).strftime("%Y-%m-%d %H:%M")
    out: list[dict[str, Any]] = []
    try:
        with contextlib.closing(sqlite3.connect(str(db_path), timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, name, project, status, COALESCE(NULLIF(allocated_gpu, ''), gpus) AS gpu, "
                "COALESCE(NULLIF(finished_at, ''), NULLIF(started_at, ''), created_at) AS ts, last_note "
                "FROM jobs ORDER BY ts DESC LIMIT 20"
            ).fetchall()
            for r in rows:
                ts_s = str(r["ts"] or "")[:16].replace("T", " ")
                if ts_s and ts_s < cutoff:
                    continue
                st = str(r["status"] or "").lower()
                out.append({
                    "ts": ts_s,
                    "source": "colab",
                    "track": str(r["project"] or "compute"),
                    "kind": st,
                    "summary": f"{r['name']} ({r['gpu'] or 'GPU'}) -> {st}" + (f": {str(r['last_note'])[:60]}" if r["last_note"] else ""),
                })
    except sqlite3.Error:
        return []
    return out


def _load_latest_timeline_digest(project_root: Path | None, profile: dict[str, Any] | None) -> dict[str, Any] | None:
    cands: list[Path] = []
    if project_root is not None:
        cands.append(Path(project_root).expanduser().resolve() / ".rds" / "timeline_digest_last.json")
    vdata = _vault_data_dir(profile)
    if vdata is not None:
        cands.append(vdata / "timeline_digest_last.json")
        cands.append(vdata.parent.parent / ".rds" / "timeline_digest_last.json")
    best: tuple[float, dict[str, Any]] | None = None
    for p in cands:
        if not p.is_file():
            continue
        try:
            mt = p.stat().st_mtime
            obj = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(obj, dict) and isinstance(obj.get("digest"), dict) and (best is None or mt > best[0]):
            best = (mt, obj)
    return best[1] if best else None


def build_timeline(
    project_root: Path | None = None,
    *,
    profile: dict[str, Any] | None = None,
    hours: int = 72,
    frontier_days: int = 90,
    limit: int = 12,
    hub_home: Path | None = None,
    include_artifacts: bool = True,
) -> dict[str, Any]:
    """Zero-token chronological rollup combining external frontier papers, explicit pivots, fresh artifacts, and Colab jobs."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else None
    events: list[dict[str, Any]] = []
    now_dt = _dt.datetime.now()
    cutoff_int = (now_dt - _dt.timedelta(hours=max(1, hours))).strftime("%Y-%m-%d %H:%M")
    cutoff_ext = (_dt.date.today() - _dt.timedelta(days=max(1, frontier_days))).isoformat()

    for r in load_jsonl(discover_timeline_files(root, profile=profile)):
        ts_s = str(r.get("ts") or "")[:16]
        if ts_s and ts_s >= cutoff_int:
            events.append({
                "ts": ts_s, "source": "timeline", "track": str(r.get("track") or "project"),
                "kind": str(r.get("kind") or "milestone"), "summary": str(r.get("summary") or ""),
                "ref": str(r.get("ref") or ""),
            })

    f_fresh = frontier_freshness(root, profile=profile)
    ext_entries = load_frontier(root, profile=profile)
    for f in ext_entries:
        fdate = str(f.get("date") or "")[:10]
        rec = str(f.get("recorded_at") or fdate)[:10]
        if max(fdate, rec) >= cutoff_ext:
            tag = str(f.get("impact") or "anchor")
            summary = f"[{tag}] {f.get('id')} {f.get('title')} — {f.get('finding')}"
            events.append({
                "ts": f"{fdate or rec} 00:00", "source": "external_frontier",
                "track": str(f.get("track") or "global"), "kind": "paper",
                "summary": summary[:220], "ref": str(f.get("url") or f.get("id") or ""),
            })

    if include_artifacts and root is not None and root.is_dir():
        fr = rds_freshness.scan_freshness(root, profile=profile, lag_hours=0.0, max_newer=6)
        for a in fr.get("newer_artifacts") or []:
            iso = str(a.get("mtime_iso") or "")
            if iso and iso >= cutoff_int:
                hl = str(a.get("headline") or "").strip()
                desc = f"{a['path']}" + (f" — {hl}" if hl else "")
                events.append({
                    "ts": iso, "source": "artifact", "track": root.name,
                    "kind": str(a.get("kind") or "artifact"), "summary": desc[:200], "ref": str(a["path"]),
                })

    events.extend(_recent_colab_events(hours=min(hours, 48), hub_home=hub_home))
    ext_ev = sorted([e for e in events if e.get("source") == "external_frontier"], key=lambda e: str(e.get("ts") or ""), reverse=True)
    int_ev = sorted([e for e in events if e.get("source") != "external_frontier"], key=lambda e: str(e.get("ts") or ""), reverse=True)
    ext_cap = min(len(ext_ev), max(2, limit // 3)) if limit >= 3 else min(len(ext_ev), limit)
    picked = int_ev[: max(0, limit - ext_cap)] + ext_ev[:ext_cap]
    if len(picked) < limit:
        picked.extend((int_ev[max(0, limit - ext_cap) :] + ext_ev[ext_cap:])[: limit - len(picked)])
    picked.sort(key=lambda e: str(e.get("ts") or ""), reverse=True)
    return {
        "generated_at": now_dt.strftime("%Y-%m-%d %H:%M"),
        "frontier_freshness": f_fresh,
        "external_entries": ext_entries[:12],
        "digest": _load_latest_timeline_digest(root, profile),
        "events": picked[:limit],
    }


def _score_tokens(query: str, text: str) -> int:
    q_toks = {t.lower() for t in _TOKEN_RE.findall(query or "") if len(t) >= 2}
    if not q_toks:
        return 0
    low = (text or "").lower()
    return sum(1 for t in q_toks if t in low)


def check_anti_reinvention(
    query: str,
    *,
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """60-second 0-token pre-design check: surface matching external frontier papers, internal KB/dead-ends, and existing repo scripts."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    f_fresh = frontier_freshness(root, profile=profile)
    ext_hits: list[tuple[int, dict[str, Any]]] = []
    for f in load_frontier(root, profile=profile):
        blob = f"{f.get('id','')} {f.get('title','')} {f.get('mechanism','')} {f.get('finding','')} {f.get('track','')}"
        sc = _score_tokens(query, blob)
        if sc > 0:
            ext_hits.append((sc, f))
    ext_hits.sort(key=lambda x: (x[0], str(x[1].get("date") or "")), reverse=True)

    kb_hits = rds_taste.select_empirical_anchors(
        query=query, project_root=root, profile=profile, limit=5, max_chars=260, mode="search"
    )

    reusable_scripts: list[tuple[int, str]] = []
    scan_dirs: list[Path] = []
    seen_dirs: set[Path] = set()
    for sub in ("experiments", "scripts", "src", "models", "lib"):
        sdir = root / sub
        if sdir.is_dir():
            seen_dirs.add(sdir.resolve())
            scan_dirs.append(sdir)
    try:
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith(".") or child.name in ("tests", "docs", "cards", "results", "scratch") or child.name in rds_freshness._SKIP_DIRS:
                continue
            if (child / "__init__.py").is_file() and child.resolve() not in seen_dirs:
                seen_dirs.add(child.resolve())
                scan_dirs.append(child)
    except OSError:
        pass
    for sdir in scan_dirs:
        for py in sdir.rglob("*.py"):
            if any(p in rds_freshness._SKIP_DIRS for p in py.parts):
                continue
            rel = py.relative_to(root).as_posix()
            sc = _score_tokens(query, rel)
            if sc > 0:
                reusable_scripts.append((sc, rel))
    reusable_scripts.sort(key=lambda x: (-x[0], x[1]))

    advisories: list[str] = []
    if f_fresh["total"] == 0:
        advisories.append("NO_FRONTIER_LOG: run `rds frontier scan --days 90 --query \"...\"` before designing a new mechanism")
    elif f_fresh["stale"]:
        advisories.append(f"STALE_FRONTIER: external frontier log is {f_fresh['age_days']}d old (>{f_fresh['stale_days']}d); refresh via `rds frontier scan`")

    return {
        "query": query,
        "frontier_freshness": f_fresh,
        "external_matches": [x[1] for x in ext_hits[:5]],
        "internal_kb_matches": kb_hits,
        "existing_scripts": [x[1] for x in reusable_scripts[:8]],
        "advisories": advisories,
    }


if __name__ == "__main__":
    raise SystemExit(main_frontier())
