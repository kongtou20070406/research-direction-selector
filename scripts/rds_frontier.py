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

import argparse
import contextlib
import datetime as _dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_freshness  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402

VALID_IMPACTS = ("anchor", "threat", "dead_end", "reuse", "gap")
VALID_KINDS = ("pivot", "result", "paper", "dead_end", "milestone")
DEFAULT_STALE_DAYS = 14
_ARXIV_ID_RE = re.compile(r"(?:arxiv[:/\s]*)?(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,}")


def normalize_paper_id(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = _ARXIV_ID_RE.search(s)
    if m:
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
    import uuid
    import rds_compute_leases as _cl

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
                    raise ValueError(f"corrupt JSONL in {target}:{lineno} (expected object, got {type(obj).__name__}); refusing to overwrite")
                existing.append(obj)
        norm_new = normalize_paper_id(norm_id)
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
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in updated), encoding="utf-8", newline="\n")
        os.replace(tmp, target)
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
    import uuid
    import rds_compute_leases as _cl

    target.parent.mkdir(parents=True, exist_ok=True)
    with _cl._compute_lock(target):
        existing: list[dict[str, Any]] = []
        if target.is_file():
            for idx, ln in enumerate(target.read_text(encoding="utf-8-sig").splitlines(), 1):
                s = ln.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError as exc:
                    raise ValueError(f"corrupt JSONL in {target} line {idx}: {exc}") from exc
                if not isinstance(obj, dict):
                    raise ValueError(f"corrupt JSONL in {target} line {idx}: expected JSON object")
                existing.append(obj)
        if any(
            str(r.get("ts") or "") == now_s
            and str(r.get("track") or "") == entry["track"]
            and str(r.get("summary") or "") == entry["summary"]
            for r in existing
        ):
            return entry
        existing.append(entry)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in existing), encoding="utf-8", newline="\n")
        os.replace(tmp, target)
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


def scan_external_frontier(
    query: str,
    *,
    days: int = 90,
    max_papers: int = 10,
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    fetcher: Any = None,
) -> dict[str, Any]:
    """Scan external literature (paper_search or stdlib arXiv) and deduplicate against known frontier.jsonl."""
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

            try:
                papers = fetch_arxiv_recent(query, days=days, max_results=max_papers)
                backend = "arxiv_stdlib"
                error = ""
            except (OSError, urllib.error.URLError, ET.ParseError) as exc:
                error = error or str(exc)

    unseen: list[dict[str, Any]] = []
    seen_now: set[str] = set()
    for p in papers:
        k = normalize_paper_id(str(p.get("id") or p.get("url") or p.get("title") or ""))
        if not k or k in seen_now:
            continue
        seen_now.add(k)
        if k not in known_keys:
            unseen.append(p)

    # Stamp last_scan_at metadata when scan succeeded without hard error
    if not error:
        meta_p = default_write_target("frontier", project_root=project_root, profile=profile).with_name("frontier_meta.json")
        try:
            meta_p.parent.mkdir(parents=True, exist_ok=True)
            meta_p.write_text(json.dumps({"last_scan_at": today.isoformat(), "last_query": query, "backend": backend}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    return {
        "query": query,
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
            events.append({"ts": ts_s, "source": "timeline", "track": str(r.get("track") or "project"), "kind": str(r.get("kind") or "milestone"), "summary": str(r.get("summary") or ""), "ref": str(r.get("ref") or "")})

    f_fresh = frontier_freshness(root, profile=profile)
    ext_entries = load_frontier(root, profile=profile)
    for f in ext_entries:
        fdate = str(f.get("date") or "")[:10]
        rec = str(f.get("recorded_at") or fdate)[:10]
        if max(fdate, rec) >= cutoff_ext:
            tag = str(f.get("impact") or "anchor")
            summary = f"[{tag}] {f.get('id')} {f.get('title')} — {f.get('finding')}"
            events.append({"ts": f"{fdate or rec} 00:00", "source": "external_frontier", "track": str(f.get("track") or "global"), "kind": "paper", "summary": summary[:220], "ref": str(f.get("url") or f.get("id") or "")})

    if include_artifacts and root is not None and root.is_dir():
        fr = rds_freshness.scan_freshness(root, profile=profile, lag_hours=0.0, max_newer=6)
        for a in fr.get("newer_artifacts") or []:
            iso = str(a.get("mtime_iso") or "")
            if iso and iso >= cutoff_int:
                hl = str(a.get("headline") or "").strip()
                desc = f"{a['path']}" + (f" — {hl}" if hl else "")
                events.append({"ts": iso, "source": "artifact", "track": root.name, "kind": str(a.get("kind") or "artifact"), "summary": desc[:200], "ref": str(a["path"])})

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


def main_frontier(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds frontier", description="External Frontier Timeline & anti-reinvention radar.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ls = sub.add_parser("list", help="Show reverse-chronological external frontier timeline.")
    p_ls.add_argument("--root", type=Path, default=None)
    p_ls.add_argument("--track", default="")
    p_ls.add_argument("--limit", type=int, default=12)
    p_ls.add_argument("--json", action="store_true")

    p_add = sub.add_parser("add", help="Record an external paper/preprint finding into frontier.jsonl.")
    p_add.add_argument("--id", required=True, dest="paper_id")
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--finding", required=True)
    p_add.add_argument("--date", default="")
    p_add.add_argument("--track", default="global")
    p_add.add_argument("--mechanism", default="")
    p_add.add_argument("--impact", choices=VALID_IMPACTS, default="anchor")
    p_add.add_argument("--url", default="")
    p_add.add_argument("--scope", choices=("auto", "vault", "project"), default="auto")
    p_add.add_argument("--root", type=Path, default=None)

    p_scan = sub.add_parser("scan", help="Query recent arXiv/OpenAlex/S2 papers and report unseen frontier items.")
    p_scan.add_argument("--query", required=True)
    p_scan.add_argument("--days", type=int, default=90)
    p_scan.add_argument("--max-papers", type=int, default=10)
    p_scan.add_argument("--root", type=Path, default=None)
    p_scan.add_argument("--json", action="store_true")

    p_chk = sub.add_parser("check", help="Pre-design anti-reinvention check across external frontier, internal KB & repo scripts.")
    p_chk.add_argument("--query", required=True)
    p_chk.add_argument("--root", type=Path, default=None)
    p_chk.add_argument("--json", action="store_true")

    p_dig = sub.add_parser("digest", help="Scan & digest unseen papers into frontier.jsonl via portable configured frontier-worker.")
    p_dig.add_argument("--query", default="")
    p_dig.add_argument("--days", type=int, default=90)
    p_dig.add_argument("--max-papers", type=int, default=8)
    p_dig.add_argument("--track", default="")
    p_dig.add_argument("--model", default="")
    p_dig.add_argument("--scope", choices=("auto", "vault", "project"), default="auto")
    p_dig.add_argument("--async", dest="run_async", action="store_true")
    p_dig.add_argument("--status", action="store_true")
    p_dig.add_argument("--dry-run", action="store_true")
    p_dig.add_argument("--root", type=Path, default=None)
    p_dig.add_argument("--json", action="store_true")

    p_pulse = sub.add_parser("pulse", help="Run scheduled morning/evening frontier + 72h timeline digest + Hub rebuild.")
    p_pulse.add_argument("--vault", type=Path, default=None)
    p_pulse.add_argument("--root", type=Path, default=None)
    p_pulse.add_argument("--topic", action="append", default=[], help="Optional 'track:query' topic (repeatable; defaults to profile.frontier_topics)")
    p_pulse.add_argument("--days", type=int, default=30)
    p_pulse.add_argument("--max-papers", type=int, default=6)
    p_pulse.add_argument("--hours", type=int, default=72)
    p_pulse.add_argument("--model", default="")
    p_pulse.add_argument("--no-hub", action="store_true")
    p_pulse.add_argument("--dry-run", action="store_true")
    p_pulse.add_argument("--json", action="store_true")

    p_align = sub.add_parser("align", help="External Frontier Brain: cross-subfield query expansion + live scan + anti-silo academic alignment.")
    p_align.add_argument("query", nargs="?", default="", help="Research proposal, bottleneck, or originality claim to align against SOTA")
    p_align.add_argument("--days", type=int, default=365)
    p_align.add_argument("--max-papers", type=int, default=10)
    p_align.add_argument("--model", default="")
    p_align.add_argument("--async", dest="run_async", action="store_true", help="Launch detached background alignment")
    p_align.add_argument("--latest", action="store_true", help="Print the latest saved alignment brief for this project")
    p_align.add_argument("--status", action="store_true", help="Check background alignment worker status")
    p_align.add_argument("--no-save", action="store_true", help="Do not auto-save newly discovered verified papers into frontier.jsonl")
    p_align.add_argument("--dry-run", action="store_true")
    p_align.add_argument("--root", type=Path, default=None)
    p_align.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "list":
        rows = load_frontier(args.root, track=args.track)[: args.limit]
        fr = frontier_freshness(args.root)
        if args.json:
            print(json.dumps({"freshness": fr, "entries": rows}, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER TIMELINE ({len(rows)}/{fr['total']}, latest={fr['latest_date'] or 'none'}, stale={fr['stale']})")
        for r in rows:
            print(f"  - [{r.get('date')}] ({r.get('track')}/{r.get('impact')}) {r.get('id')} {r.get('title')} — {r.get('finding')}")
        return 0
    if args.cmd == "add":
        tgt = default_write_target("frontier", project_root=args.root, scope=args.scope)
        ent = add_frontier_entry(tgt, paper_id=args.paper_id, title=args.title, finding=args.finding, date=args.date, track=args.track, mechanism=args.mechanism, impact=args.impact, url=args.url)
        print(f"FRONTIER SAVED -> {tgt} ({ent['id']})")
        return 0
    if args.cmd == "scan":
        res = scan_external_frontier(args.query, days=args.days, max_papers=args.max_papers, project_root=args.root)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER SCAN [{res['backend']}] query={res['query']!r} days={res['days']} fetched={res['fetched_total']} new={res['new_count']}")
        for p in res["new_papers"]:
            print(f"  + [{p.get('date') or '?'}] {p.get('id')} {p.get('title')} ({p.get('url')})")
        if res["error"]:
            print(f"  WARN: {res['error']}", file=sys.stderr)
        return 0
    if args.cmd == "digest":
        import rds_frontier_worker as fw
        if args.status:
            st = fw.read_digest_status(args.root, "frontier")
            print(json.dumps(st, ensure_ascii=False, indent=2) if args.json else f"FRONTIER DIGEST status={st.get('status')} model={st.get('model','?')} saved={st.get('saved_count', (st.get('last') or {}).get('saved_count', 0))}")
            return 0
        if not args.query.strip():
            print("error: --query is required unless --status is set", file=sys.stderr)
            return 2
        if args.run_async:
            fwd = ["--query", args.query, "--days", str(args.days), "--max-papers", str(args.max_papers), "--scope", args.scope]
            if args.track:
                fwd += ["--track", args.track]
            if args.model:
                fwd += ["--model", args.model]
            if args.dry_run:
                fwd.append("--dry-run")
            if args.root is not None:
                fwd += ["--root", str(args.root)]
            info = fw.spawn_async_digest("frontier", fwd, project_root=args.root, model=args.model)
            print(json.dumps(info, ensure_ascii=False, indent=2) if args.json else f"FRONTIER DIGEST LAUNCHED (pid={info['pid']}, log={info['log_path']})")
            return 0
        res = fw.digest_frontier(args.query, days=args.days, max_papers=args.max_papers, track=args.track, scope=args.scope, model=args.model, project_root=args.root, dry_run=args.dry_run)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER DIGEST [{res['worker_model']}/{res['worker_transport']}] fetched={res['fetched_total']} unseen={res['unseen_count']} saved={res['saved_count']}")
        for e in res["entries"]:
            print(f"  + [{e['impact']}] {e['id']} {e['title']} — {e['finding']}")
        return 0
    if args.cmd == "pulse":
        import rds_frontier_worker as fw
        res = fw.run_frontier_pulse(
            vault=args.vault,
            project_root=args.root,
            topics=args.topic,
            days=args.days,
            max_papers=args.max_papers,
            hours=args.hours,
            model=args.model,
            rebuild_hub=not args.no_hub,
            dry_run=args.dry_run,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER PULSE [{res['worker_model']}] topics={res['topics_run']} saved={res['papers_saved']} hub={'ok' if res['hub_html'] else 'skip'}")
        if res["timeline_headline"]:
            print(f"  HEADLINE: {res['timeline_headline']}")
        return 0
    if args.cmd == "align":
        import rds_frontier_align as fa
        root = (args.root or Path.cwd()).resolve()
        if args.status:
            st = fa._read_json(fa._align_status_path(root)) or {"status": "idle"}
            print(json.dumps(st, ensure_ascii=False, indent=2) if args.json else f"FRONTIER ALIGN status={st.get('status','idle')} model={st.get('model','?')} pid={st.get('pid','-')}")
            return 0
        if args.latest:
            rec = fa._read_json(fa._align_latest_path(root))
            if not rec:
                print("FRONTIER ALIGN: no saved alignment yet for this project.")
                return 0
            print(json.dumps(rec, ensure_ascii=False, indent=2) if args.json else fa.format_compact_brief(rec, max_chars=3600))
            return 0
        if not (args.query or "").strip():
            print("rds frontier align: provide a query or pass --latest / --status", file=sys.stderr)
            return 2
        if args.run_async:
            info = fa.spawn_async_align(args.query, project_root=root, days=args.days, max_papers=args.max_papers, model=args.model, auto_save=not args.no_save)
            print(json.dumps(info, ensure_ascii=False, indent=2) if args.json else f"FRONTIER ALIGN LAUNCHED (pid={info['pid']}, log={info['log_path']})")
            return 0
        rec = fa.align_frontier(args.query, project_root=root, days=args.days, max_papers=args.max_papers, model=args.model, auto_save=not args.no_save, dry_run=args.dry_run)
        if args.json:
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0
        print(fa.format_compact_brief(rec, max_chars=3600))
        if rec.get("saved_ids"):
            print(f"  AUTO-SAVED -> frontier.jsonl: {', '.join(rec['saved_ids'])}")
        return 0
    res = check_anti_reinvention(args.query, project_root=args.root)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print(f"ANTI-REINVENTION CHECK query={res['query']!r} ext={len(res['external_matches'])} kb={len(res['internal_kb_matches'])} scripts={len(res['existing_scripts'])}")
    for a in res["advisories"]:
        print(f"  WARN: {a}")
    for m in res["external_matches"]:
        print(f"  [EXT {m.get('date')} {m.get('impact')}] {m.get('id')} {m.get('title')} — {m.get('finding')}")
    for k in res["internal_kb_matches"]:
        print(f"  [KB  {k.get('id')} {k.get('kind')}] {k.get('statement')[:140]}")
    for s in res["existing_scripts"]:
        print(f"  [REUSE] {s}")
    return 0


def main_timeline(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds timeline", description="Rolling 72h dual-track frontier + internal timeline.")
    sub = ap.add_subparsers(dest="cmd")

    p_show = sub.add_parser("show", help="Show rolling chronological timeline (default).")
    p_show.add_argument("--root", type=Path, default=None)
    p_show.add_argument("--hours", type=int, default=72)
    p_show.add_argument("--limit", type=int, default=12)
    p_show.add_argument("--json", action="store_true")

    p_add = sub.add_parser("add", help="Append a 1-line internal pivot/milestone/verdict.")
    p_add.add_argument("summary")
    p_add.add_argument("--track", default="global")
    p_add.add_argument("--kind", choices=VALID_KINDS, default="milestone")
    p_add.add_argument("--ref", default="")
    p_add.add_argument("--ts", default="")
    p_add.add_argument("--scope", choices=("auto", "vault", "project"), default="auto")
    p_add.add_argument("--root", type=Path, default=None)

    p_tdig = sub.add_parser("digest", help="Synthesize 72h dual-track timeline & anti-reinvention alerts via portable frontier-worker.")
    p_tdig.add_argument("--hours", type=int, default=72)
    p_tdig.add_argument("--limit", type=int, default=18)
    p_tdig.add_argument("--model", default="")
    p_tdig.add_argument("--async", dest="run_async", action="store_true")
    p_tdig.add_argument("--status", action="store_true")
    p_tdig.add_argument("--dry-run", action="store_true")
    p_tdig.add_argument("--root", type=Path, default=None)
    p_tdig.add_argument("--json", action="store_true")

    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or raw[0].startswith("-"):
        raw = ["show", *raw]
    args = ap.parse_args(raw)
    if args.cmd == "digest":
        import rds_frontier_worker as fw
        if args.status:
            st = fw.read_digest_status(args.root, "timeline")
            print(json.dumps(st, ensure_ascii=False, indent=2) if args.json else f"TIMELINE DIGEST status={st.get('status')} model={st.get('model','?')}")
            return 0
        if args.run_async:
            fwd = ["--hours", str(args.hours), "--limit", str(args.limit)]
            if args.model:
                fwd += ["--model", args.model]
            if args.dry_run:
                fwd.append("--dry-run")
            if args.root is not None:
                fwd += ["--root", str(args.root)]
            info = fw.spawn_async_digest("timeline", fwd, project_root=args.root, model=args.model)
            print(json.dumps(info, ensure_ascii=False, indent=2) if args.json else f"TIMELINE DIGEST LAUNCHED (pid={info['pid']}, log={info['log_path']})")
            return 0
        res = fw.digest_timeline(hours=args.hours, limit=args.limit, model=args.model, project_root=args.root, dry_run=args.dry_run)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"TIMELINE DIGEST [{res['worker_model']}/{res['worker_transport']}] events={res['event_count']}: {res['digest'].get('headline','')}")
        for c in res["digest"].get("collisions") or []:
            print(f"  ! {c}")
        return 0
    if args.cmd == "add":
        tgt = default_write_target("timeline", project_root=args.root, scope=args.scope)
        ent = add_timeline_entry(tgt, summary=args.summary, track=args.track, kind=args.kind, ref=args.ref, ts=args.ts)
        print(f"TIMELINE SAVED -> {tgt} ({ent['ts']} {ent['track']})")
        return 0
    res = build_timeline(args.root or Path.cwd(), hours=args.hours, limit=args.limit)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print(f"RDS TIMELINE (last {args.hours}h · {len(res['events'])} events)")
    for ev in res["events"]:
        print(f"  - [{ev['ts']}] ({ev['source']}/{ev['track']}) {ev['summary']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_frontier())
