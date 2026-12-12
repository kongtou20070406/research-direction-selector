"""Portable, auto-configurable Async Research & Frontier Worker (`rds frontier digest` / `rds timeline digest`).

Vendor- and device-agnostic: never hardcodes a specific provider or model name.
Model resolution priority:
  1. Explicit `--model <provider/model>`
  2. `profile.json -> models["frontier-worker"]` (fallbacks: `research-worker`, `pi-worker`, `independent-reviewer`)
  3. `quota_router.select_model("auto:research")` (fallbacks: `auto:review`, `auto:fast`)
  4. Any reachable OpenAI-compatible gateway (`magpie_gateway` / `OPENAI_BASE_URL` + `OPENAI_API_KEY`)
     or CLI backend (`codex` / `claude`), falling back cleanly to 0-LLM deterministic extraction offline.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import quota_router  # noqa: E402
import rds_frontier  # noqa: E402
import rds_profile  # noqa: E402

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)


def _extract_json_payload(text: str) -> Any | None:
    s = (text or "").strip()
    if not s:
        return None
    m = _JSON_BLOCK_RE.search(s)
    cand = m.group(1).strip() if m else s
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


def _probe_gateway_models(base_url: str, timeout: float = 2.0) -> list[str]:
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("RDS_FRONTIER_LIVE_IN_TEST"):
        return []
    url = base_url.rstrip("/") + "/v1/models"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return [str(x["id"]) for x in data["data"] if isinstance(x, dict) and x.get("id")]
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return []


def resolve_worker_target(
    *,
    model: str = "",
    profile: dict[str, Any] | None = None,
    allow_network: bool = True,
) -> dict[str, str]:
    """Resolve portable `(transport, model, base_url, api_key, reason)` for async digest tasks."""
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    chosen = (model or "").strip()
    reason = "cli_flag" if chosen else ""

    if not chosen:
        models_map = prof.get("models") if isinstance(prof.get("models"), dict) else {}
        for role in ("frontier-worker", "research-worker", "pi-worker", "independent-reviewer"):
            val = str(models_map.get(role) or "").strip()
            if val and not rds_profile.is_unmapped_role(val):
                chosen = val
                reason = f"profile.models.{role}"
                break

    if not chosen:
        for tier in ("research", "review", "fast"):
            sel = quota_router.select_model(f"auto:{tier}", profile=prof, allow_network=allow_network)
            cand = str(sel.get("selected") or "").strip()
            if cand and not rds_profile.is_unmapped_role(cand):
                chosen = cand
                reason = f"quota_router.auto:{tier}"
                break

    # 1. Local OpenAI-compatible gateway (e.g. Magpie or local vLLM/Ollama proxy)
    gw = (
        os.environ.get("RDS_MAGPIE_URL", "").strip()
        or str(prof.get("magpie_gateway") or "").strip()
        or quota_router.DEFAULT_GATEWAY
    ).rstrip("/")
    gw_models = _probe_gateway_models(gw) if allow_network else []
    if gw_models:
        if not chosen:
            chosen = gw_models[0]
            reason = "gateway_first_model"
        return {
            "transport": "openai_http",
            "model": chosen,
            "base_url": f"{gw}/v1",
            "api_key": os.environ.get("MAGPIE_API_KEY", "").strip() or "local-gateway",
            "reason": reason or "magpie_gateway",
        }

    # 2. Direct OpenAI-compatible endpoint (OPENAI_BASE_URL + OPENAI_API_KEY / ~/.env)
    api_key, base_url, default_model = rds_profile.openai_http_credentials()
    if api_key:
        return {
            "transport": "openai_http",
            "model": chosen or default_model,
            "base_url": base_url.rstrip("/"),
            "api_key": api_key,
            "reason": reason or "openai_http",
        }

    # 3. Portable CLI fallback (codex / claude)
    backend = rds_profile.detect_provider_backend()
    if backend in ("codex", "claude", "magpie") and chosen:
        return {
            "transport": "agent_cli",
            "model": chosen,
            "base_url": "",
            "api_key": "",
            "reason": reason or f"cli:{backend}",
        }

    return {
        "transport": "deterministic",
        "model": chosen or "none",
        "base_url": "",
        "api_key": "",
        "reason": "offline_deterministic_fallback",
    }


def _call_llm_text(
    prompt: str,
    target: dict[str, str],
    *,
    cwd: Path,
    timeout: int = 90,
    max_tokens: int | None = None,
) -> tuple[str, str]:
    """Execute one read-only synthesis prompt via resolved transport. Returns `(text, error)`."""
    transport = target.get("transport", "deterministic")
    model = target.get("model", "")
    if transport == "openai_http":
        url = target["base_url"].rstrip("/") + "/chat/completions"
        req_obj: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": "You are a concise, strict scientific literature & research timeline analyst. Keep reasoning brief and output ONLY valid JSON matching the requested schema."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
        }
        if max_tokens is not None and int(max_tokens) > 0:
            req_obj["max_tokens"] = int(max_tokens)
        payload = json.dumps(req_obj, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if target.get("api_key"):
            headers["Authorization"] = f"Bearer {target['api_key']}"
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            obj = json.loads(raw)
            choices = obj.get("choices") or []
            msg = (choices[0].get("message") or {}) if choices else {}
            content = msg.get("content") or ""
            if isinstance(content, list):
                content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
            return str(content), ""
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300] if hasattr(exc, "read") else str(exc)
            return "", f"HTTP {exc.code}: {detail}"
        except (OSError, ValueError, urllib.error.URLError) as exc:
            return "", f"{type(exc).__name__}: {exc}"
    if transport == "agent_cli":
        try:
            with tempfile.TemporaryDirectory(prefix="rds_fw_") as td:
                out_p = Path(td) / "worker_reply.txt"
                cmd = rds_profile.build_codex_exec_cmd(cwd=cwd, model=model, sandbox="read-only", out_file=out_p, ephemeral=True)
                proc = rds_profile.run_agent_exec(
                    cmd, prompt=prompt, cwd=cwd, model=model, sandbox="read-only", out_file=out_p, timeout=timeout,
                )
                txt = out_p.read_text(encoding="utf-8-sig", errors="replace") if out_p.is_file() else (proc.stdout or "")
                if proc.returncode == 0 and txt.strip():
                    return txt, ""
                return "", (proc.stderr or f"exit {proc.returncode}")[:300]
        except Exception as exc:
            return "", str(exc)[:300]
    return "", ""


def _read_project_context(root: Path) -> str:
    parts: list[str] = []
    for name in ("GOAL.md", "BELIEFS.md", "NOTEBOOK.md"):
        p = root / name
        if p.is_file():
            try:
                txt = p.read_text(encoding="utf-8-sig", errors="replace").strip()[:700]
            except OSError:
                continue
            if txt:
                parts.append(f"[{name}]\n{txt}")
    return "\n\n".join(parts)


def _status_path(root: Path, kind: str) -> Path:
    return root / ".rds" / f"{kind}_digest_status.json"


def _last_path(root: Path, kind: str) -> Path:
    return root / ".rds" / f"{kind}_digest_last.json"


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def read_digest_status(project_root: Path | None, kind: str) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    st_p, last_p = _status_path(root, kind), _last_path(root, kind)
    out: dict[str, Any] = {"kind": kind, "status": "idle", "last": None}
    for key, p in (("job", st_p), ("last", last_p)):
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if key == "job":
                    out.update(data)
                else:
                    out["last"] = data
            except (OSError, ValueError):
                pass
    return out


def digest_frontier(
    query: str,
    *,
    days: int = 90,
    max_papers: int = 8,
    track: str = "",
    scope: str = "auto",
    model: str = "",
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    dry_run: bool = False,
    fetcher: Any = None,
    llm_caller: Any = None,
) -> dict[str, Any]:
    """Scan unseen external papers, digest mechanisms/collisions via portable worker, and save to frontier.jsonl."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    scan = rds_frontier.scan_external_frontier(
        query, days=days, max_papers=max_papers, project_root=root, profile=prof, fetcher=fetcher
    )
    unseen = list(scan.get("new_papers") or [])[:max_papers]
    target = resolve_worker_target(model=model, profile=prof, allow_network=(llm_caller is None))
    eff_track = (track or root.name or "global").strip()

    digested: list[dict[str, Any]] = []
    llm_error = ""
    if unseen:
        ctx = _read_project_context(root)
        papers_blob = json.dumps(
            [
                {
                    "id": p.get("id", ""),
                    "date": p.get("date", ""),
                    "title": p.get("title", ""),
                    "url": p.get("url", ""),
                    "abstract": str(p.get("abstract") or "")[:600],
                }
                for p in unseen
            ],
            ensure_ascii=False,
            indent=2,
        )
        prompt = (
            "Analyze the following recent papers against the researcher's active project context.\n"
            "Return ONLY a JSON array of objects, one per relevant paper (skip irrelevant papers).\n"
            "Each object MUST have exact keys: "
            "\"id\" (string), \"title\" (string), \"date\" (YYYY-MM-DD), \"url\" (string), "
            "\"impact\" (one of: anchor, threat, dead_end, reuse, gap), "
            "\"mechanism\" (<=80 chars concrete tensor/algorithm mechanism), "
            "\"finding\" (<=180 chars counter-intuitive/falsifiable takeaway + collision or reuse verdict).\n\n"
            f"Project context:\n{ctx or '(no local GOAL.md)'}\n\n"
            f"Query: {query}\n"
            f"Candidate papers:\n{papers_blob}\n"
        )
        raw_txt = ""
        if llm_caller is not None:
            try:
                raw_txt = str(llm_caller(prompt, target))
            except Exception as exc:
                llm_error = str(exc)[:300]
        elif target["transport"] != "deterministic":
            raw_txt, llm_error = _call_llm_text(prompt, target, cwd=root)

        parsed = _extract_json_payload(raw_txt) if raw_txt else None
        if isinstance(parsed, dict) and isinstance(parsed.get("papers"), list):
            parsed = parsed["papers"]
        if isinstance(parsed, list):
            by_id = {rds_frontier.normalize_paper_id(str(p.get("id") or "")): p for p in unseen}
            def _clean_ids(txt: str) -> str:
                return rds_frontier._ARXIV_ID_RE.sub(
                    lambda m: m.group(0) if f"arxiv:{m.group(1)}" in by_id else "[unverified-ref]",
                    txt or "",
                )
            seen_dig: set[str] = set()
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("id") or "").strip()
                norm_pid = rds_frontier.normalize_paper_id(pid)
                orig = by_id.get(norm_pid)
                if orig is None or norm_pid in seen_dig:
                    continue
                seen_dig.add(norm_pid)
                title = str(orig.get("title") or "").strip()
                finding = _clean_ids(str(item.get("finding") or "").strip())
                if not title or not finding:
                    continue
                impact = str(item.get("impact") or "anchor").strip().lower()
                if impact not in rds_frontier.VALID_IMPACTS:
                    impact = "anchor"
                digested.append({
                    "id": str(orig.get("id") or norm_pid),
                    "title": title,
                    "date": str(orig.get("date") or _dt.date.today().isoformat())[:10],
                    "url": str(orig.get("url") or ""),
                    "track": eff_track,
                    "impact": impact,
                    "mechanism": _clean_ids(str(item.get("mechanism") or ""))[:120],
                    "finding": finding[:240],
                })
        else:
            # Offline / deterministic fallback: preserve concrete title/abstract snippet without crashing
            for p in unseen[:5]:
                abst = str(p.get("abstract") or "").strip()
                snippet = (abst[:160] + "…") if len(abst) > 160 else (abst or f"Matched scan query {query!r}")
                digested.append({
                    "id": str(p.get("id") or p.get("url") or p.get("title", "")[:40]),
                    "title": str(p.get("title") or ""),
                    "date": str(p.get("date") or _dt.date.today().isoformat())[:10],
                    "url": str(p.get("url") or ""),
                    "track": eff_track,
                    "impact": "anchor",
                    "mechanism": query[:80],
                    "finding": snippet,
                })

    saved: list[dict[str, Any]] = []
    target_file = rds_frontier.default_write_target("frontier", project_root=root, scope=scope, profile=prof)
    if not dry_run and digested:
        for d in digested:
            saved.append(
                rds_frontier.add_frontier_entry(
                    target_file,
                    paper_id=d["id"],
                    title=d["title"],
                    finding=d["finding"],
                    date=d["date"],
                    track=d["track"],
                    mechanism=d["mechanism"],
                    impact=d["impact"],
                    url=d["url"],
                )
            )

    result = {
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "query": query,
        "days": days,
        "scan_backend": scan.get("backend"),
        "fetched_total": scan.get("fetched_total", 0),
        "unseen_count": len(unseen),
        "worker_model": target["model"],
        "worker_transport": target["transport"],
        "worker_reason": target["reason"],
        "llm_error": llm_error,
        "dry_run": dry_run,
        "saved_count": len(saved),
        "target_file": str(target_file),
        "entries": digested,
    }
    if not dry_run:
        _write_json(_last_path(root, "frontier"), result)
        _write_json(_status_path(root, "frontier"), {"kind": "frontier", "status": "done", "finished_at": result["generated_at"], "model": target["model"], "saved_count": len(saved), "llm_error": llm_error})
    return result


def digest_timeline(
    *,
    hours: int = 72,
    limit: int = 18,
    model: str = "",
    project_root: Path | None = None,
    profile: dict[str, Any] | None = None,
    dry_run: bool = False,
    llm_caller: Any = None,
) -> dict[str, Any]:
    """Synthesize rolling 72h internal+external timeline into a concise anti-reinvention brief."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    tl = rds_frontier.build_timeline(root, profile=prof, hours=hours, limit=limit)
    events = tl.get("events") or []
    target = resolve_worker_target(model=model, profile=prof, allow_network=(llm_caller is None))

    digest_obj: dict[str, Any] = {
        "headline": "",
        "counter_intuitive": [],
        "collisions": [],
        "next_checks": [],
    }
    llm_error = ""
    if events:
        ext_papers = [e for e in events if e.get("source") == "external_frontier"]
        int_events = [e for e in events if e.get("source") != "external_frontier"]
        prompt = (
            "Synthesize this rolling dual-track research timeline with STRICT separation between "
            "external_papers (other authors' arXiv papers) and internal_events (our own milestones/jobs/artifacts).\n"
            "Strict anti-hallucination rules:\n"
            "  1. NEVER report external_papers as our project's own pivot, shift, or experimental finding; "
            "label external findings explicitly as external papers.\n"
            "  2. Colab job rows (`source: \"colab\"`) only contain queue status / exit codes (`runner exited 0`, `salvaged`, `queued`), "
            "NOT evaluation metrics. NEVER claim runs are \"unvalidated\" or invent metric failures solely from exit codes.\n"
            "  3. Do NOT conflate distinct job/track families (e.g. Track-A language runs vs Track-B control runs) "
            "even if they share a repository label.\n"
            "Return ONLY a JSON object with exact keys:\n"
            "  \"headline\": 1-sentence <=120-char summary grounded ONLY in internal_events if present, otherwise explicitly prefixed with `[External]`;\n"
            "  \"counter_intuitive\": array of <=3 concise bullets highlighting verified prior-overturning findings (mark `[External]` if from external_papers);\n"
            "  \"collisions\": array of <=3 concise alerts on genuine mechanism-level overlap between external_papers and internal_events (empty if none);\n"
            "  \"next_checks\": array of <=3 concrete falsifiable next checks grounded in actual open gaps.\n\n"
            f"internal_events:\n{json.dumps(int_events, ensure_ascii=False, indent=2)}\n\n"
            f"external_papers:\n{json.dumps(ext_papers, ensure_ascii=False, indent=2)}\n"
        )
        raw_txt = ""
        if llm_caller is not None:
            try:
                raw_txt = str(llm_caller(prompt, target))
            except Exception as exc:
                llm_error = str(exc)[:300]
        elif target["transport"] != "deterministic":
            raw_txt, llm_error = _call_llm_text(prompt, target, cwd=root)
        parsed = _extract_json_payload(raw_txt) if raw_txt else None
        if isinstance(parsed, dict) and parsed.get("headline"):
            digest_obj = {
                "headline": str(parsed.get("headline") or "")[:180],
                "counter_intuitive": [str(x)[:180] for x in (parsed.get("counter_intuitive") or [])[:3]],
                "collisions": [str(x)[:180] for x in (parsed.get("collisions") or [])[:3]],
                "next_checks": [str(x)[:180] for x in (parsed.get("next_checks") or [])[:3]],
            }
        else:
            top = events[0]
            digest_obj["headline"] = f"[{top.get('track')}] {str(top.get('summary') or '')[:140]}"
            digest_obj["collisions"] = [
                str(e.get("summary") or "")[:150] for e in events if e.get("source") == "external_frontier"
            ][:3]

    out = {
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "hours": hours,
        "event_count": len(events),
        "worker_model": target["model"],
        "worker_transport": target["transport"],
        "worker_reason": target["reason"],
        "llm_error": llm_error,
        "digest": digest_obj,
    }
    if not dry_run:
        _write_json(_last_path(root, "timeline"), out)
        _write_json(_status_path(root, "timeline"), {"kind": "timeline", "status": "done", "finished_at": out["generated_at"], "model": target["model"], "llm_error": llm_error})
        vdata = rds_frontier._vault_data_dir(prof)
        if vdata is not None:
            _write_json(vdata / "timeline_digest_last.json", out)
    return out


def spawn_async_digest(kind: str, cli_args: list[str], *, project_root: Path | None = None, model: str = "") -> dict[str, Any]:
    """Spawn a detached background `rds frontier|timeline digest` worker and return immediately."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    rds_dir = root / ".rds"
    rds_dir.mkdir(parents=True, exist_ok=True)
    log_path = rds_dir / f"{kind}_digest.log"
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS_DIR / "rds_cli.py"), kind, "digest", *cli_args]
    kw: dict[str, Any] = {"cwd": str(root), "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    else:
        kw["start_new_session"] = True
    with log_path.open("w", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(cmd, stdout=log_fh, stderr=subprocess.STDOUT, **kw)
    info = {
        "kind": kind,
        "status": "running",
        "pid": proc.pid,
        "started_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "model": model or "auto",
        "log_path": str(log_path),
    }
    _write_json(_status_path(root, kind), info)
    return info


def _resolve_pulse_topics(
    *,
    topics: list[str] | None = None,
    vault: Path | None = None,
    profile: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """Resolve `(track, query)` list from explicit CLI topics, `profile.frontier_topics`, or Vault `项目.json`."""
    out: list[tuple[str, str]] = []
    for raw in (topics or []):
        s = str(raw or "").strip()
        if not s:
            continue
        if ":" in s:
            trk, qry = s.split(":", 1)
            out.append((trk.strip() or "global", qry.strip()))
        else:
            out.append(("global", s))
    if out:
        return out[:4]
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    for item in (prof.get("frontier_topics") or []):
        if isinstance(item, dict) and str(item.get("query") or "").strip():
            out.append((str(item.get("track") or "global").strip(), str(item["query"]).strip()))
        elif isinstance(item, str) and item.strip():
            out.append(("global", item.strip()))
    if out:
        return out[:4]
    vdir = vault or (Path(str(prof.get("vault") or "")).expanduser() if prof.get("vault") else None)
    if vdir and vdir.is_dir():
        pj = vdir / "知识库" / "_数据" / "项目.json"
        if pj.is_file():
            try:
                projs = json.loads(pj.read_text(encoding="utf-8-sig"))
                if isinstance(projs, dict):
                    for name, cfg in projs.items():
                        if isinstance(cfg, dict) and cfg.get("status") == "active" and cfg.get("role", "research") == "research":
                            desc = str(cfg.get("description") or "").strip()
                            if desc:
                                out.append((str(name), desc[:90]))
            except (OSError, ValueError):
                pass
    return out[:3]


def run_frontier_pulse(
    *,
    vault: Path | None = None,
    project_root: Path | None = None,
    topics: list[str] | None = None,
    days: int = 30,
    max_papers: int = 6,
    hours: int = 72,
    model: str = "",
    profile: dict[str, Any] | None = None,
    rebuild_hub: bool = True,
    dry_run: bool = False,
    fetcher: Any = None,
    llm_caller: Any = None,
) -> dict[str, Any]:
    """Scheduled morning/evening pulse: scan & digest topics -> 72h timeline digest -> rebuild Research Hub."""
    prof = dict(profile) if isinstance(profile, dict) else dict(rds_profile.load_profile())
    if vault is not None:
        prof["vault"] = str(Path(vault).expanduser().resolve())
    vpath = Path(str(prof.get("vault") or "")).expanduser() if prof.get("vault") else None
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    topic_pairs = _resolve_pulse_topics(topics=topics, vault=vpath, profile=prof)

    frontier_runs: list[dict[str, Any]] = []
    total_saved = 0
    for trk, qry in topic_pairs:
        res = digest_frontier(
            qry,
            days=days,
            max_papers=max_papers,
            track=trk,
            scope="vault" if (vpath and vpath.is_dir()) else "auto",
            model=model,
            project_root=root,
            profile=prof,
            dry_run=dry_run,
            fetcher=fetcher,
            llm_caller=llm_caller,
        )
        total_saved += int(res.get("saved_count") or 0)
        frontier_runs.append({"track": trk, "query": qry, "unseen": res.get("unseen_count", 0), "saved": res.get("saved_count", 0), "error": res.get("llm_error", "")})

    tl_res = digest_timeline(
        hours=hours,
        model=model,
        project_root=root,
        profile=prof,
        dry_run=dry_run,
        llm_caller=llm_caller,
    )

    hub_html = ""
    if rebuild_hub and not dry_run and vpath and vpath.is_dir():
        ops_dir = SCRIPTS_DIR.parent / "extras" / "ops"
        if str(ops_dir) not in sys.path:
            sys.path.insert(0, str(ops_dir))
        import research_hub  # noqa: E402
        hub_html = str(research_hub.write_hub(vpath))

    pulse = {
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "worker_model": tl_res.get("worker_model", "auto"),
        "topics_run": len(frontier_runs),
        "papers_saved": total_saved,
        "frontier_runs": frontier_runs,
        "timeline_headline": (tl_res.get("digest") or {}).get("headline", ""),
        "hub_html": hub_html,
        "dry_run": dry_run,
    }
    if not dry_run:
        target_base = (vpath / ".rds") if (vpath and vpath.is_dir()) else (root / ".rds")
        _write_json(target_base / "frontier_pulse_last.json", pulse)
    return pulse

