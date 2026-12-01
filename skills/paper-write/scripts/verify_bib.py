"""Verify BibTeX / JSONL bibliography entries against arXiv, Crossref, and OpenAlex.

Adapted with attribution from VeraPyuyi/research-workflow-skills (skills/research-survey/scripts/verify_refs.py,
Apache License 2.0, Copyright 2026 VeraPyuyi). Extended with optional local JSON cache and cited-keys filtering.

Each entry is resolved by arXiv ID, then DOI, then title search, checking title similarity (>= 0.90)
and first-author surname when available:
  resolved        identity confirmed
  title_mismatch  identifier resolves to a different title or author
  unresolved      no matching bibliographic record found
  unchecked       network / rate-limit failure (never counted as resolved)
"""

from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

USER_AGENT = "research-direction-selector verify_bib/1.0"
TITLE_THRESHOLD = 0.90


def normalize(text: str | None) -> str:
    norm = unicodedata.normalize("NFKD", text or "")
    norm = re.sub(r"\\[a-zA-Z]+|[{}$\\]", " ", norm)
    norm = re.sub(r"[^a-z0-9 ]", " ", norm.lower())
    return " ".join(norm.split())


def similar(a: str | None, b: str | None) -> bool:
    na, nb = normalize(a), normalize(b)
    return bool(na and nb) and SequenceMatcher(None, na, nb).ratio() >= TITLE_THRESHOLD


def surname(author: str | None) -> str:
    raw = (author or "").strip()
    if "," in raw:
        raw = raw.split(",", 1)[0]
    parts = normalize(raw).split()
    return parts[-1] if parts else ""


def _arxiv_from(text: str | None) -> str:
    m = re.search(r"(?:arxiv[:./ ]+(?:abs/)?)(\d{4}\.\d{4,5})", text or "", re.I)
    return m.group(1) if m else ""


def parse_bibtex(text: str) -> list[dict]:
    entries: list[dict] = []
    for match in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", text):
        kind, key = match.group(1).lower(), match.group(2)
        if kind in ("comment", "string", "preamble"):
            continue
        depth, i = 1, match.end()
        while i < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        body = text[match.end() : i - 1]
        fields: dict[str, str] = {}
        for field in re.finditer(r"(\w+)\s*=\s*", body):
            start = field.end()
            if start >= len(body):
                break
            if body[start] == "{":
                depth, j = 1, start + 1
                while j < len(body) and depth:
                    depth += {"{": 1, "}": -1}.get(body[j], 0)
                    j += 1
                value = body[start + 1 : j - 1]
            elif body[start] == '"':
                j = body.find('"', start + 1)
                value = body[start + 1 : (j if j >= 0 else len(body))]
            else:
                m_val = re.match(r"[^,\n]*", body[start:])
                value = m_val.group(0) if m_val else ""
            fields.setdefault(field.group(1).lower(), " ".join(value.split()))
        arxiv_id = (
            fields.get("eprint", "") if "arxiv" in fields.get("archiveprefix", "").lower() else ""
        ) or _arxiv_from(f"{fields.get('journal', '')} {fields.get('url', '')} {fields.get('eprint', '')}")
        entries.append({
            "id": key,
            "title": fields.get("title", ""),
            "authors": [a.strip() for a in fields.get("author", "").split(" and ") if a.strip()],
            "doi": fields.get("doi", ""),
            "arxiv": arxiv_id,
        })
    return entries


def load(path: str | Path) -> list[dict]:
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    if p.suffix.lower() == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        return [
            {
                "id": r.get("id"),
                "title": r.get("title", ""),
                "authors": r.get("authors", []),
                "doi": r.get("doi", ""),
                "arxiv": r.get("arxiv", ""),
            }
            for r in rows
        ]
    return parse_bibtex(text)


def http_get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


class Resolver:
    def __init__(self, fetch=http_get, pause: float = 0.35):
        self.fetch = fetch
        self.pause = pause

    def _get(self, url: str) -> bytes:
        if self.pause:
            time.sleep(self.pause)
        return self.fetch(url)

    def arxiv(self, ident: str) -> list[dict]:
        data = self._get("https://export.arxiv.org/api/query?id_list=" + urllib.parse.quote(ident))
        ns = {"a": "http://www.w3.org/2005/Atom"}
        out = []
        for entry in ET.fromstring(data).findall("a:entry", ns):
            title = entry.findtext("a:title", "", ns)
            if title and title.strip().lower() != "error":
                out.append({
                    "title": title,
                    "authors": [a.findtext("a:name", "", ns) for a in entry.findall("a:author", ns)],
                })
        return out

    def doi(self, ident: str) -> list[dict]:
        try:
            data = json.loads(self._get("https://api.crossref.org/works/" + urllib.parse.quote(ident, safe="")))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return []
            raise
        item = data.get("message", {})
        return [{
            "title": " ".join(item.get("title", [])),
            "authors": [f"{a.get('given', '')} {a.get('family', '')}" for a in item.get("author", [])],
        }]

    def title(self, title_str: str) -> list[dict]:
        url = "https://api.openalex.org/works?per-page=5&search=" + urllib.parse.quote(normalize(title_str))
        data = json.loads(self._get(url))
        return [
            {
                "title": w.get("title") or "",
                "authors": [a.get("author", {}).get("display_name", "") for a in w.get("authorships", [])],
            }
            for w in data.get("results", [])
        ]


def matches(entry: dict, candidate: dict) -> bool:
    if not similar(entry.get("title"), candidate.get("title")):
        return False
    authors, found = entry.get("authors") or [], candidate.get("authors") or []
    if authors and found:
        return surname(authors[0]) in {surname(a) for a in found[: max(3, len(authors))]}
    return True


def _entry_sig(entry: dict) -> str:
    raw = json.dumps(
        [entry.get("id"), normalize(entry.get("title")), entry.get("authors"), entry.get("doi"), entry.get("arxiv")],
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def verify(entry: dict, resolver: Resolver) -> dict:
    result = {"id": entry.get("id"), "title": entry.get("title", "")}
    try:
        for method, value in (("arxiv", entry.get("arxiv")), ("doi", entry.get("doi"))):
            if value:
                found = getattr(resolver, method)(str(value).strip())
                result["via"] = method
                if any(matches(entry, c) for c in found):
                    return dict(result, status="resolved")
                return dict(
                    result,
                    status="title_mismatch" if found else "unresolved",
                    found_title=(found[0]["title"] if found else None),
                )
        if not entry.get("title"):
            return dict(result, status="unresolved", via=None, note="no identifier or title")
        result["via"] = "title"
        found = resolver.title(entry["title"])
        return dict(result, status="resolved" if any(matches(entry, c) for c in found) else "unresolved")
    except (urllib.error.URLError, OSError, ValueError, ET.ParseError) as exc:
        return dict(result, status="unchecked", error=type(exc).__name__)


def run(
    entries: list[dict],
    resolver: Resolver,
    *,
    manuscript: str | Path | None = None,
    only_keys: set[str] | None = None,
    cache_path: Path | None = None,
) -> dict:
    selected = [e for e in entries if only_keys is None or e.get("id") in only_keys]
    cache_data: dict[str, dict] = {}
    if cache_path and cache_path.is_file():
        try:
            cache_data = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache_data = {}
    results = []
    dirty = False
    for entry in selected:
        sig = _entry_sig(entry)
        cached = cache_data.get(sig)
        if isinstance(cached, dict) and cached.get("status") == "resolved":
            results.append(cached)
            continue
        res = verify(entry, resolver)
        results.append(res)
        if res.get("status") == "resolved":
            cache_data[sig] = res
            dirty = True
    if cache_path and dirty:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts = {s: sum(r["status"] == s for r in results) for s in ("resolved", "title_mismatch", "unresolved", "unchecked")}
    report: dict = {"entries": results, "counts": counts, "passed": bool(results) and counts["resolved"] == len(results)}
    if manuscript:
        report["manuscript_sha256"] = hashlib.sha256(Path(manuscript).read_bytes()).hexdigest()
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="Path to references.bib or literature.jsonl")
    ap.add_argument("--manuscript", help="Optional manuscript file to bind SHA-256 digest")
    ap.add_argument("--cache", type=Path, help="Optional JSON cache of previously resolved entries")
    ap.add_argument("--output", type=Path, help="Optional path to write JSON report")
    args = ap.parse_args(argv)
    try:
        report = run(load(args.source), Resolver(), manuscript=args.manuscript, cache_path=args.cache)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
