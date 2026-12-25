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
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import latex_text  # noqa: E402

USER_AGENT = "research-direction-selector verify_bib/1.1"
TITLE_THRESHOLD = 0.90
_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})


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
    parts = [p for p in normalize(raw).split() if p not in _NAME_SUFFIXES]
    return parts[-1] if parts else ""


def _arxiv_from(text: str | None) -> str:
    m = re.search(r"arxiv(?:\.org)?[:./ ]+(?:(?:abs|pdf)/)?(\d{4}\.\d{4,5})", text or "", re.I)
    return m.group(1) if m else ""


def parse_bibtex(text: str) -> list[dict]:
    entries: list[dict] = []
    for match in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", text):
        kind, key = match.group(1).lower(), match.group(2)
        if kind in ("comment", "string", "preamble"):
            continue
        depth, i, in_quote, n_text = 1, match.end(), False, len(text)
        while i < n_text and depth:
            ch = text[i]
            if ch == "\\" and i + 1 < n_text:
                i += 2
                continue
            if ch == '"' and depth == 1:
                in_quote = not in_quote
            elif ch == "{":
                depth += 1
            elif ch == "}":
                if not in_quote or depth > 1:
                    depth -= 1
            i += 1
        body = text[match.end() : i - 1]
        fields: dict[str, str] = {}
        pos, n_body = 0, len(body)
        while pos < n_body:
            while pos < n_body and body[pos] in " \t\r\n,":
                pos += 1
            m_key = re.match(r"([A-Za-z0-9_-]+)\s*=\s*", body[pos:])
            if not m_key:
                nxt = body.find(",", pos)
                if nxt < 0:
                    break
                pos = nxt + 1
                continue
            fname = m_key.group(1).lower()
            pos += m_key.end()
            if pos >= n_body:
                break
            if body[pos] == "{":
                fdepth, j = 1, pos + 1
                while j < n_body and fdepth:
                    if body[j] == "\\" and j + 1 < n_body:
                        j += 2
                        continue
                    fdepth += (body[j] == "{") - (body[j] == "}")
                    j += 1
                value = body[pos + 1 : j - 1] if fdepth == 0 else body[pos + 1 : j]
                pos = j
            elif body[pos] == '"':
                fdepth, j = 0, pos + 1
                while j < n_body:
                    ch = body[j]
                    if ch == "\\" and j + 1 < n_body:
                        j += 2
                        continue
                    if ch == "{":
                        fdepth += 1
                    elif ch == "}" and fdepth > 0:
                        fdepth -= 1
                    elif ch == '"' and fdepth == 0:
                        break
                    j += 1
                value = body[pos + 1 : j]
                pos = j + 1 if j < n_body else j
            else:
                m_val = re.match(r"[^,\r\n]*", body[pos:])
                value = m_val.group(0) if m_val else ""
                pos += len(value)
            fields.setdefault(fname, " ".join(value.split()))
        arxiv_id = (
            fields.get("eprint", "") if "arxiv" in fields.get("archiveprefix", "").lower() else ""
        ) or _arxiv_from(f"{fields.get('journal', '')} {fields.get('url', '')} {fields.get('eprint', '')}")
        entries.append({
            "id": key,
            "entry_type": kind,
            "title": fields.get("title", ""),
            "authors": [a.strip() for a in re.split(r"\s+and\s+", fields.get("author", ""), flags=re.I) if a.strip()],
            "doi": fields.get("doi", ""),
            "arxiv": arxiv_id,
            "fields": fields,
        })
    return entries


_TEX_ACCENTS = {
    "\u0301": "\\'", "\u0300": "\\`", "\u0308": '\\"', "\u0302": "\\^",
    "\u0303": "\\~", "\u0327": "\\c ", "\u030c": "\\v ", "\u0306": "\\u ", "\u030a": "\\r ",
}
_TEX_SPECIAL_CHARS = {
    "ø": "{\\o}", "Ø": "{\\O}", "ß": "{\\ss}", "ł": "{\\l}", "Ł": "{\\L}",
    "æ": "{\\ae}", "Æ": "{\\AE}", "đ": "{\\dj}", "ı": "{\\i}",
}
_DBLP_CONF_RULES: tuple[tuple[str, str], ...] = (
    ("findings of the association for computational linguistics: emnlp", "{EMNLP} (Findings)"),
    ("findings of the association for computational linguistics: naacl", "{NAACL} (Findings)"),
    ("findings of the association for computational linguistics: acl", "{ACL} (Findings)"),
    ("datasets and benchmarks", "NeurIPS"),
    ("neural information processing systems", "NeurIPS"),
    ("international conference on machine learning", "{ICML}"),
    ("international conference on learning representations", "{ICLR}"),
    ("conference on language modeling", "{COLM}"),
    ("north american chapter", "{NAACL-HLT}"),
    ("annual meeting of the association for computational linguistics", "{ACL}"),
    ("empirical methods in natural language processing", "{EMNLP}"),
    ("aaai conference", "{AAAI}"),
    ("computer vision and pattern recognition", "{CVPR}"),
    ("international conference on computer vision", "{ICCV}"),
    ("european conference on computer vision", "{ECCV}"),
    ("robotics: science and systems", "{RSS}"),
    ("international conference on robotics and automation", "{ICRA}"),
    ("conference on robot learning", "{CoRL}"),
    ("artificial intelligence and statistics", "{AISTATS}"),
    ("uncertainty in artificial intelligence", "{UAI}"),
    ("knowledge discovery and data mining", "{KDD}"),
)
_DBLP_JOURNAL_RULES: tuple[tuple[str, str], ...] = (
    ("transactions on machine learning research", "Trans. Mach. Learn. Res."),
    ("transactions of the association for computational linguistics", "Trans. Assoc. Comput. Linguistics"),
    ("journal of machine learning research", "J. Mach. Learn. Res."),
    ("ieee transactions on pattern analysis and machine intelligence", "{IEEE} Trans. Pattern Anal. Mach. Intell."),
    ("ieee transactions on robotics", "{IEEE} Trans. Robotics"),
    ("ieee transactions on software engineering", "{IEEE} Trans. Software Eng."),
    ("psychological review", "Psychological Review"),
    ("annals of statistics", "The Annals of Statistics"),
)


def _tex_escape_author(name: str) -> str:
    raw = name.strip()
    if "," in raw and raw.lower() != "others":
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) == 2 and parts[0] and parts[1]:
            raw = f"{parts[1]} {parts[0]}"
        elif len(parts) >= 3 and parts[0] and parts[-1]:
            jr = " ".join(p for p in parts[1:-1] if p)
            raw = f"{parts[-1]} {parts[0]} {jr}".strip()
    out: list[str] = []
    for ch in raw:
        if ch in _TEX_SPECIAL_CHARS:
            out.append(_TEX_SPECIAL_CHARS[ch])
            continue
        dec = unicodedata.normalize("NFD", ch)
        if len(dec) == 2 and dec[1] in _TEX_ACCENTS:
            out.append("{" + _TEX_ACCENTS[dec[1]] + dec[0] + "}")
        else:
            out.append(ch)
    return "".join(out)


def _word_needs_case_braces(word: str) -> bool:
    parts = [p for p in re.split(r"[-/]", word) if p]
    return any(
        re.search(r"[A-Z].*[A-Z]", p)
        or re.search(r"^.+\B[A-Z]", p)
        or re.search(r"^[a-z]+[A-Z]", p)
        or (re.search(r"\d", p) and re.search(r"[A-Z]", p))
        for p in parts
    )


def _protect_title_casing(title: str) -> str:
    val = title.strip()
    while val.startswith("{") and val.endswith("}"):
        depth, balanced = 0, True
        for i, ch in enumerate(val):
            depth += (ch == "{") - (ch == "}")
            if depth == 0 and i < len(val) - 1:
                balanced = False
                break
        if balanced:
            val = val[1:-1].strip()
        else:
            break
    out: list[str] = []
    depth = 0
    for tok in re.split(r"(\s+)", val):
        if not tok or tok.isspace():
            out.append(tok)
            continue
        if depth > 0 or "{" in tok or "}" in tok or "\\" in tok:
            depth = max(0, depth + tok.count("{") - tok.count("}"))
            out.append(tok)
            continue
        m = re.match(r"^([^A-Za-z0-9]*)(.*?)([^A-Za-z0-9]*)$", tok)
        assert m is not None
        pre, core, post = m.groups()
        out.append(f"{pre}{{{core}}}{post}" if core and _word_needs_case_braces(core) else tok)
    return "".join(out)


def _normalize_dblp_venue(entry_type: str, fields: dict[str, str], arxiv_id: str) -> tuple[str, dict[str, str]]:
    bt = fields.get("booktitle", "").strip()
    jn = fields.get("journal", "").strip()
    venue_raw = bt or jn
    if not venue_raw or venue_raw.lower().startswith("arxiv preprint"):
        if arxiv_id:
            return "article", {"journal": "CoRR", "volume": f"abs/{arxiv_id}"}
        return (entry_type or "misc"), {}
    low = venue_raw.lower()
    for needle, short in _DBLP_CONF_RULES:
        if needle in low:
            return "inproceedings", {"booktitle": short}
    for needle, short in _DBLP_JOURNAL_RULES:
        if needle in low:
            extra = {"journal": short}
            for k in ("volume", "number", "pages"):
                if fields.get(k):
                    extra[k] = fields[k]
            if short == "Trans. Mach. Learn. Res." and "volume" not in extra and fields.get("year"):
                extra["volume"] = fields["year"]
            return "article", extra
    if bt:
        return "inproceedings", {"booktitle": bt}
    extra = {"journal": jn}
    for k in ("volume", "number", "pages"):
        if fields.get(k):
            extra[k] = fields[k]
    return ("article" if entry_type in ("", "article", "misc") else entry_type), extra


def format_dblp_bibtex(
    entries: list[dict],
    *,
    expand_arxiv_authors: bool = False,
    resolver: Resolver | None = None,
    max_authors: int = 50,
) -> str:
    """Format BibTeX entries into clean DBLP style (short venues, First Last authors, braced acronyms)."""
    pad = " " * 18
    blocks: list[str] = []
    for entry in entries:
        fields = dict(entry.get("fields") or {})
        title = fields.get("title") or entry.get("title") or ""
        year = fields.get("year", "").strip()
        arxiv_id = str(entry.get("arxiv") or "").strip()
        authors = list(entry.get("authors") or [])
        if expand_arxiv_authors and resolver is not None and arxiv_id and any(a.strip().lower() == "others" for a in authors):
            try:
                fetched = resolver.arxiv(arxiv_id)
                if fetched and fetched[0].get("authors"):
                    authors = list(fetched[0]["authors"])
                    if len(authors) > max_authors:
                        authors = authors[:max_authors] + ["others"]
            except (urllib.error.URLError, OSError, ValueError, ET.ParseError):
                pass
        clean_authors = (" and\n" + pad).join(_tex_escape_author(a) for a in authors)
        typ, vfields = _normalize_dblp_venue(str(entry.get("entry_type") or "misc"), fields, arxiv_id)
        lines: list[str] = []
        if clean_authors or not fields.get("editor"):
            lines.append(f"  author       = {{{clean_authors}}}")
        if fields.get("editor"):
            editors = [e.strip() for e in re.split(r"\s+and\s+", fields["editor"], flags=re.I) if e.strip()]
            clean_ed = (" and\n" + pad).join(_tex_escape_author(e) for e in editors)
            lines.append(f"  editor       = {{{clean_ed}}}")
        lines.append(f"  title        = {{{_protect_title_casing(title)}}}")
        for k in ("booktitle", "journal", "volume", "number", "pages"):
            if vfields.get(k):
                lines.append(f"  {k:<12} = {{{vfields[k]}}}")
        if typ in ("book", "inbook", "incollection", "phdthesis", "mastersthesis", "techreport", "proceedings", "manual"):
            for k in ("series", "edition", "chapter", "publisher", "school", "institution", "address"):
                if fields.get(k) and not vfields.get(k):
                    lines.append(f"  {k:<12} = {{{fields[k]}}}")
            for k in ("volume", "number", "pages"):
                if fields.get(k) and not vfields.get(k):
                    lines.append(f"  {k:<12} = {{{fields[k]}}}")
        if typ == "misc":
            for k in ("howpublished", "note", "url"):
                if fields.get(k):
                    lines.append(f"  {k:<12} = {{{fields[k]}}}")
        if fields.get("doi"):
            lines.append(f"  doi          = {{{fields['doi']}}}")
        if year:
            lines.append(f"  year         = {{{year}}}")
        blocks.append(f"@{typ}{{{entry['id']},\n" + ",\n".join(lines) + "\n}\n")
    return "\n".join(blocks)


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

    def semantic_scholar(self, title_str: str) -> list[dict]:
        q = urllib.parse.quote(normalize(title_str))
        url = f"https://api.semanticscholar.org/graph/v1/paper/search?query={q}&limit=5&fields=title,authors,year"
        data = json.loads(self._get(url))
        return [
            {
                "title": w.get("title") or "",
                "authors": [a.get("name", "") for a in (w.get("authors") or []) if isinstance(a, dict)],
            }
            for w in (data.get("data") or [])
            if isinstance(w, dict)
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
    fields = entry.get("fields") or {}
    manual = str(fields.get("bibcheck") or entry.get("bibcheck") or "").strip()
    if manual.lower().startswith("by hand"):
        return dict(result, status="resolved", via="by_hand", note=manual)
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
        if any(matches(entry, c) for c in found):
            return dict(result, status="resolved")
        # Fallback to Semantic Scholar when OpenAlex returns no matching title
        if hasattr(resolver, "semantic_scholar"):
            try:
                s2_found = resolver.semantic_scholar(entry["title"])
                if any(matches(entry, c) for c in s2_found):
                    return dict(result, status="resolved", via="semantic_scholar")
            except (urllib.error.URLError, OSError, ValueError):
                pass
        return dict(result, status="unresolved")
    except (urllib.error.URLError, OSError, ValueError, ET.ParseError) as exc:
        return dict(result, status="unchecked", code="CITE-UNCHECKED", error=type(exc).__name__)


def run(
    entries: list[dict],
    resolver: Resolver,
    *,
    manuscript: str | Path | None = None,
    only_keys: set[str] | None = None,
    cache_path: Path | None = None,
    offline: bool = False,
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
        fields = entry.get("fields") or {}
        manual = str(fields.get("bibcheck") or entry.get("bibcheck") or "").strip()
        if manual.lower().startswith("by hand"):
            results.append({"id": entry.get("id"), "title": entry.get("title", ""), "status": "resolved", "via": "by_hand", "note": manual})
            continue
        sig = _entry_sig(entry)
        cached = cache_data.get(sig)
        if isinstance(cached, dict) and cached.get("status") == "resolved":
            results.append(cached)
            continue
        if offline:
            results.append({"id": entry.get("id"), "title": entry.get("title", ""), "status": "unchecked", "code": "CITE-UNCHECKED", "error": "offline_cache_miss"})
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


def _collect_cited_keys(path: Path) -> set[str]:
    if path.is_file():
        return set(latex_text.cite_keys(path.read_text(encoding="utf-8-sig", errors="replace")))
    keys: set[str] = set()
    for tf in sorted(path.rglob("*.tex")):
        if not (latex_text.EXCLUDED_TEX_DIRS & set(tf.relative_to(path).parts[:-1])):
            keys.update(latex_text.cite_keys(tf.read_text(encoding="utf-8-sig", errors="replace")))
    return keys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="Path to references.bib or literature.jsonl")
    ap.add_argument("--manuscript", help="Optional manuscript file to bind SHA-256 digest")
    ap.add_argument("--cited-from", type=Path, default=None, help="Verify only keys cited in this .tex file or paper dir")
    ap.add_argument("--cache", type=Path, help="Optional JSON cache of previously resolved entries")
    ap.add_argument("--offline", action="store_true", help="Read cache & manual `bibcheck = {by hand}` only (exit 3 on uncached)")
    ap.add_argument("--output", type=Path, help="Optional path to write JSON verification report")
    ap.add_argument("--format-dblp", action="store_true", help="Format BibTeX entries into clean DBLP style")
    ap.add_argument("--out", type=Path, help="Output .bib path for --format-dblp (stdout if omitted)")
    ap.add_argument("--no-verify", action="store_true", help="Skip online verification (valid with --format-dblp)")
    ap.add_argument("--expand-arxiv-authors", action="store_true", help="Fetch full author lists from arXiv for 'and others' under --format-dblp")
    args = ap.parse_args(argv)
    try:
        entries = load(args.source)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    resolver = Resolver()
    if args.format_dblp and args.no_verify:
        formatted = format_dblp_bibtex(entries, expand_arxiv_authors=args.expand_arxiv_authors, resolver=resolver)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(formatted, encoding="utf-8")
            print(f"[ok] wrote {len(entries)} DBLP-formatted entries -> {args.out}")
        else:
            print(formatted, end="")
        return 0

    eff_cache = args.cache or (Path(args.source).with_name(".bibcheck.json") if args.offline else None)
    only_keys = _collect_cited_keys(args.cited_from) if args.cited_from and args.cited_from.exists() else None
    try:
        report = run(entries, resolver, manuscript=args.manuscript, only_keys=only_keys, cache_path=eff_cache, offline=args.offline)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    if args.format_dblp and report["passed"]:
        formatted = format_dblp_bibtex(entries, expand_arxiv_authors=args.expand_arxiv_authors, resolver=resolver)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(formatted, encoding="utf-8")
        else:
            print(formatted, end="")
    if report["passed"]:
        return 0
    counts = report["counts"]
    if counts["title_mismatch"] == 0 and counts["unresolved"] == 0 and counts["unchecked"] > 0:
        return 3
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
