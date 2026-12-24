"""0-token Human-Readable Archive Auditor (`rds_archive_readability.py`, stdlib-only, EN + ZH).

Checks daily Markdown archives (memos, reports, STATUS/NOTEBOOK/DECISIONS, handoffs, Obsidian notes) for:
ARCH-NO-VERDICT-TOP, ARCH-LOG-DIARY-WALL, ARCH-CODENAME-SLUDGE, ARCH-DENSE-BRICK, and ARCH-CLI-NOISE.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SKIP_DIRS = frozenset({
    ".git", ".gate_cache", ".rds", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".hypothesis", "papers", "dist", "build", "90-自动生成", "auto_generated", "auto-generated",
})
_AI_STATE_FILES = frozenset({"status.md", "notebook.md"})
_THEORY_FM_RE = re.compile(r"^\s*(?:type|kind|audience)\s*:\s*(?:theory|dual|dual[-_ ]?theory|theorem|proof)\b", re.I | re.M)
_THEORY_SPLIT_HEADING_RE = re.compile(
    r"\b(?:exact\s+skeleton|shared\s+exact|explicit\s+assumptions?|assumptions?\s+table|theorem|proposition|lemma|"
    r"proof\s+(?:chain|sketch|outline)|verification\s+anchors?|continuation\s+anchors?|dead\s+ends?|falsified\s+paths?)\b"
    r"|精确前提|精确骨架|核心算式|定理陈述|证明链|检验脚本|接续锚点|已排除死胡同|负记忆",
    re.I,
)
_RAW_FENCE_LANGS = frozenset({"", "txt", "text", "log", "stdout", "stderr", "output", "console", "json", "jsonl"})
_TOP_ART_LANGS = _RAW_FENCE_LANGS | frozenset({"bash", "sh", "shell", "ps1", "powershell", "yaml", "yml", "toml", "ini"})
_SETUP_HEADING_RE = re.compile(
    r"\b(?:setup|install(?:ation)?|usage|cli|commands?|quickstart|reference|onboarding|upgrading|deploy(?:ment)?|runbook)\b|安装|环境配置|命令参考|用法|快速开始|部署|升级", re.I
)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.*)$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_YAML_KV_RE = re.compile(r"^\s*(?:[A-Za-z0-9_.-]+\s*:|[-]\s+\S|#)")
_URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$\$?[^$\n]+(?<!\\)\$\$?")
_EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

_TIMESTAMP_LOG_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:"
    r"\[?\d{4}[-/]\d{2}[-/]\d{2}[T\s]\d{2}:\d{2}(?::\d{2})?(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\]?"
    r"(?:\s*[-|:·]|\s+\[?(?:INFO|WARN(?:ING)?|ERROR|DEBUG|STEP|EPOCH|TRAIN|EVAL|OK|FAIL)\b|\s+\S)"
    r"|\[?\d{1,2}:\d{2}:\d{2}\]?\s+\S"
    r"|\[?\d{1,2}:\d{2}\]?(?:\s*[-|:·]\s*\S|\s+(?:\[?(?:INFO|WARN|ERROR|DEBUG|OK|FAIL|DONE|RUN|START|STEP)\b|启动|开始|完成|检查|跑完|报错|重试|等待|拉取|提交|监控|日志|写入|保存))"
    r"|\[?(?:INFO|DEBUG|WARN(?:ING)?|ERROR|CRITICAL)\]?[:\s]+\S"
    r"|(?:step|iter|epoch|batch|global_step)\s*[=:/#]\s*\d+\b"
    r"|(?:Step|Epoch|Iter|Batch)\s+\d+(?:/\d+)?\s*[:|,\s].*(?:loss|acc|lr|grad|gnorm|tok/s|ms|bpb|ppl|val))", re.I,
)
_TRACEBACK_RE = re.compile(
    r"^\s*(?:Traceback \(most recent call last\):|File \"[^\"]+\", line \d+|"
    r"(?:RuntimeError|ValueError|TypeError|AssertionError|KeyError|OSError|CUDA out of memory):|FAILED\s+\S+::\S+)"
)
_JSON_LINE_RE = re.compile(r'^\s*(?:[\{\}\[\]],?|"[^"\n]{1,64}"\s*:\s*.*)$')
_RAW_KV_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:run_id|job_id|exp_id|commit(?:_sha)?|sha256|seed|gpu|host|cwd|cmd|"
    r"command|stdout|stderr|log_file|ckpt|checkpoint|output_dir|out_dir|metrics_path|exit_code)\s*[:=]\s*\S+", re.I,
)
_BARE_PATH_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:(?:path|file|log|stdout|stderr|ckpt|checkpoint|artifact|output|metrics|路径|文件|日志|产物)\s*[:：]\s*)?`?"
    r"(?:[A-Za-z]:[\\/][^\s`]+|/(?:home|Users|root|mnt/[a-z]|tmp|var)/[^\s`]+|"
    r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\.(?:log|json|jsonl|pt|pth|ckpt|csv|tsv|txt|out|err|yaml|yml|py|md))`?\s*$", re.I,
)
_BLOCK_PROG_RE = re.compile(r"(?:^\s*\d+%\||\bit/s\b|\bloss\s*[=:]\s*\d|\bval_loss\s*[=:]|\bPASSED\b|\bFAILED\b)")

_PCHAR = r"[^\s`\"'<>|()\[\]{},;\u4e00-\u9fff，。；：、（）]+"
_WIN_PATH_RE = re.compile(rf"(?<![A-Za-z0-9_])([A-Za-z]:(?:\\{_PCHAR}){{2,}}|[A-Za-z]:(?:/{_PCHAR}){{2,}})")
_UNIX_PATH_RE = re.compile(rf"(?<![A-Za-z0-9_:/])(/(?:home|Users|root|mnt/[a-z]|private/var|var/folders)/{_PCHAR})")
_SNAKE_TOK_RE = re.compile(r"(?<![A-Za-z0-9_./\\-])([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?![A-Za-z0-9_/-])")
_CODENAME_PFX_RE = re.compile(
    r"^(?:exp\d*|run\d*|job\d*|abl(?:ation)?\d*|arm\d*|sweep\d*|trial\d*|ckpt\d*|cfg\d*|variant\d*|cand\d*|"
    r"v\d+(?:\.\d+)?|s\d+|seed\d+|stage\d+|phase\d+|track[a-z0-9]+|wave\d+|model\d*|baseline\d*|train\d*|eval\d*|probe\d*|bench\d*|dbg\d*|tmp\d*)_", re.I,
)
_SLUG_MARKER_RE = re.compile(
    r"(?:^|_)(?:v\d+|s\d+|seed\d+|20\d{6}|step\d+|ep\d+|lr\d+e?\d*|bs\d+|wd\d+|"
    r"no_[a-z]+|fp32|bf16|fp16|ortho|ablat\w*|[a-f]\d[a-f0-9]{2,6}|\d+[a-f][a-f0-9]{2,6})(?:_|$)", re.I,
)
_GLOSS_TEXT_RE = re.compile(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}|[\u4e00-\u9fff]{3,}")
_GLOSS_AFTER_RE = re.compile(r"^\s*`?\s*(?:[\(（]([^\)）]{3,40})[\)）]|[:=：—–-]\s*([^\n]{4,48}))")
_REPO_EXT_RE = re.compile(r"\.(?:py|md|json|jsonl|tex|pdf|png|svg|ya?ml|toml|sh|ps1|csv|tsv|bib)\b", re.I)

_BENIGN_NUM_RE = re.compile(
    r"\b(?:19|20)\d{2}(?:[-/]\d{1,2}[-/]\d{1,2})?\b|\(\d+\)|^\s*\d+[.)]\s+|\b[1234]D\b|\b(?:FP|BF|INT)\d+\b|"
    r"\b(?:Table|Tab\.|Figure|Fig\.|Section|Sec\.|Appendix|Eq\.|Rule|Stage|Step|Phase|Track|Wave|Option)\s*[~.\-#]?\s*\d+(?:\.\d+)*\b|"
    r"第\s*\d+\s*(?:步|节|章|轮|条|项|行|组)", re.I,
)
_STAT_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])[-+±]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?:\s*(?:%|pp|x|×|ms|GB|MB|GiB|MiB|TF|σ|nat|nats|bpb|BPB))?(?![A-Za-z0-9_.])"
)
_LONG_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])(--[a-z][a-z0-9-]{1,})(?:=[^\s`\"']+)?(?![A-Za-z0-9_-])")
_INTERNAL_FLAGS = frozenset({
    "--seed", "--out", "--output", "--input", "--config", "--device", "--gpus", "--workers", "--timeout", "--retries",
    "--epochs", "--steps", "--lr", "--fp32", "--bf16", "--resume", "--checkpoint", "--ledger", "--wrap", "--allow",
    "--protect", "--verbose", "--quiet", "--debug", "--force", "--overwrite", "--json", "--csv", "--tsv", "--yaml", "--xml",
})
_RULE_META: dict[str, tuple[str, str]] = {
    "ARCH-NO-VERDICT-TOP": ("long archive opens with raw logs, JSON, or bare paths instead of a plain human verdict",
        "Add a 3-line plain-language Verdict at the top (change, result vs. baseline, next decision) before raw logs/JSON/paths."),
    "ARCH-LOG-DIARY-WALL": ("chronological micro-log dump (>=6 lines) or >=20-line raw log/traceback block in human note",
        "Move raw timestamps, training stdout, tracebacks, and JSON telemetry into `.rds/` (e.g., `.rds/run_log.json`) and keep a 2-sentence outcome summary."),
    "ARCH-CODENAME-SLUDGE": (">=4 unglossed internal script/run codenames or raw local host paths cluttering prose",
        "Replace unglossed script/run codenames and local host paths with plain human labels (or gloss once on first use) and repo-relative links."),
    "ARCH-DENSE-BRICK": ("unbroken prose (>=150 EN words / >=260 CJK chars) packs >=8 metrics inline",
        "Break dense metric paragraphs into a compact <=5-row comparison table (baseline + ↑/↓ direction) plus 2-3 scannable bullets."),
    "ARCH-CLI-NOISE": (">=4 raw internal CLI flags dumped outside setup/code blocks",
        "Strip internal CLI flags from human prose (CLI is for AI, not humans); keep reproducible commands in `.rds/` receipts or a Setup code block."),
}


def _mk_finding(code: str, line: int, count: int, samples: list[dict[str, Any]]) -> dict[str, Any]:
    prefer, rewrite = _RULE_META[code]
    return {"code": code, "severity": "warn", "count": count, "line": line, "prefer": prefer, "rewrite": rewrite, "samples": samples[:5]}


def _strip_frontmatter_and_comments(text: str) -> list[tuple[int, str]]:
    raw_lines = (text or "").splitlines()
    idx = 0
    if raw_lines and raw_lines[0].strip() == "---":
        for j in range(1, min(len(raw_lines), 45)):
            st = raw_lines[j].strip()
            if st in ("---", "..."):
                idx = j + 1
                break
            if st and not _YAML_KV_RE.match(raw_lines[j]):
                break
    cleaned = _HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), "\n".join(raw_lines[idx:]))
    return [(idx + i + 1, ln) for i, ln in enumerate(cleaned.splitlines())]


def _split_fenced_blocks(numbered: list[tuple[int, str]]) -> tuple[list[tuple[int, str]], list[dict[str, Any]]]:
    outside, blocks, cur, fchar, flen = [], [], None, "", 0
    for lineno, ln in numbered:
        if cur is None:
            if m := _FENCE_OPEN_RE.match(ln):
                fchar, flen = m.group(1)[0], len(m.group(1))
                cur = {"start_line": lineno, "lang": (m.group(2) or "").lower(), "lines": []}
            else:
                outside.append((lineno, ln))
        elif (st := ln.strip()) and len(st) >= flen and set(st) == {fchar}:
            blocks.append(cur)
            cur = None
        else:
            cur["lines"].append((lineno, ln))
    if cur is not None:
        blocks.append(cur)
    return outside, blocks


def _check_no_verdict_top(numbered: list[tuple[int, str]], total_en: int, total_cjk: int) -> dict[str, Any] | None:
    if total_en < 180 and total_cjk < 260:
        return None
    in_fence, fchar, flen, f_art = False, "", 0, False
    art_before, art_total, prose_total, first_art, first_kind, samples = 0, 0, 0, 0, "", []
    for lineno, st in [(ln, s.strip()) for ln, s in numbered if s.strip()][:12]:
        if in_fence:
            if len(st) >= flen and set(st) == {fchar}:
                in_fence = False
            elif f_art:
                art_total, art_before = art_total + 1, art_before + int(prose_total == 0)
            continue
        mf = _FENCE_OPEN_RE.match(st)
        is_art = False
        if mf:
            in_fence, fchar, flen = True, mf.group(1)[0], len(mf.group(1))
            f_art = is_art = (mf.group(2) or "").lower() in _TOP_ART_LANGS
        elif _HEADING_RE.match(st) or _HR_RE.match(st):
            continue
        else:
            is_art = bool(_TIMESTAMP_LOG_RE.match(st) or _TRACEBACK_RE.match(st) or _JSON_LINE_RE.match(st) or _RAW_KV_RE.match(st) or _BARE_PATH_RE.match(st))
        if is_art:
            first_kind, first_art = first_kind or "artifact", first_art or lineno
            art_total, art_before = art_total + 1, art_before + int(prose_total == 0)
            samples.append({"line": lineno, "snippet": st[:80]})
        elif not mf and not st.startswith(("|", "<")):
            clean = _URL_RE.sub(" ", _MD_LINK_RE.sub(r"\1", st)).lstrip("> -*•\t")
            en_w, cjk_c = len(_EN_WORD_RE.findall(clean)), len(_CJK_CHAR_RE.findall(clean))
            if (en_w >= 4 or cjk_c >= 6) if st.startswith(">") else (en_w >= 6 or cjk_c >= 10):
                first_kind, prose_total = first_kind or "prose", prose_total + 1
    if (prose_total == 0 and art_total >= 2) or (first_kind == "artifact" and art_before >= 2):
        return _mk_finding("ARCH-NO-VERDICT-TOP", first_art or 1, art_total, samples)
    return None


def _check_log_diary_wall(outside: list[tuple[int, str]], blocks: list[dict[str, Any]]) -> dict[str, Any] | None:
    diary = [
        {"line": ln, "snippet": s.strip()[:80]}
        for ln, s in outside if s.strip() and not _HEADING_RE.match(s) and (_TIMESTAMP_LOG_RE.match(s) or _TRACEBACK_RE.match(s))
    ]
    blk_hits = []
    for blk in blocks:
        if len(blk["lines"]) < 20:
            continue
        ne = [s.strip() for _, s in blk["lines"] if s.strip()]
        tb_n = sum(1 for s in ne if _TRACEBACK_RE.match(s))
        log_n = sum(1 for s in ne if _TIMESTAMP_LOG_RE.match(s) or _BLOCK_PROG_RE.search(s))
        json_n = sum(1 for s in ne if _JSON_LINE_RE.match(s))
        if tb_n >= 2 or log_n >= 6 or (blk["lang"] in _RAW_FENCE_LANGS and (log_n >= 4 or (ne and json_n / len(ne) >= 0.6))):
            blk_hits.append({"line": blk["start_line"], "snippet": f"fenced {blk['lang'] or 'raw'} block ({len(blk['lines'])} lines)"})
    if len(diary) >= 6 or blk_hits:
        samples = (diary[:3] + blk_hits[:2])[:5]
        return _mk_finding("ARCH-LOG-DIARY-WALL", min(s["line"] for s in samples), len(diary) + len(blk_hits), samples)
    return None


def _check_codename_sludge(outside: list[tuple[int, str]]) -> dict[str, Any] | None:
    host_paths, codenames, glossed = {}, {}, set()
    for lineno, ln in outside:
        clean = _URL_RE.sub(" ", ln)
        for pat in (_WIN_PATH_RE, _UNIX_PATH_RE):
            for m in pat.finditer(clean):
                host_paths.setdefault(m.group(1).rstrip(".,;:`"), lineno)
        no_math = _INLINE_MATH_RE.sub(" ", _MD_LINK_RE.sub(r"\1", _UNIX_PATH_RE.sub(" ", _WIN_PATH_RE.sub(" ", clean))))
        for m in _SNAKE_TOK_RE.finditer(no_math):
            tok = m.group(1)
            if tok.isupper() or len(tok) < 5 or _REPO_EXT_RE.match(no_math[m.end() : m.end() + 8]):
                continue
            low = tok.lower()
            us_cnt, has_pfx, has_mark = low.count("_"), bool(_CODENAME_PFX_RE.match(low)), bool(_SLUG_MARKER_RE.search(low))
            if not ((has_pfx and (us_cnt >= 2 or has_mark)) or (us_cnt >= 2 and has_mark)):
                continue
            before, after = no_math[max(0, m.start() - 36) : m.start()], no_math[m.end() : min(len(no_math), m.end() + 42)]
            mg = _GLOSS_AFTER_RE.match(after)
            if (mg and _GLOSS_TEXT_RE.search(mg.group(1) or mg.group(2) or "")) or (re.search(r"[\(（]\s*`?$", before) and _GLOSS_TEXT_RE.search(before[:-1])):
                glossed.add(low)
            else:
                codenames.setdefault(low, lineno)
    unglossed = {k: v for k, v in codenames.items() if k not in glossed}
    total = len(unglossed) + len(host_paths)
    if total >= 4:
        items = sorted([(ln, f"path:{p[:60]}") for p, ln in host_paths.items()] + [(ln, f"codename:{c}") for c, ln in unglossed.items()])
        return _mk_finding("ARCH-CODENAME-SLUDGE", items[0][0], total, [{"line": ln, "snippet": sn} for ln, sn in items[:5]])
    return None


def _check_dense_brick(outside: list[tuple[int, str]]) -> dict[str, Any] | None:
    paras, cur_start, cur_buf = [], 0, []
    for lineno, ln in outside:
        st = ln.strip()
        is_break = (not st) or bool(_HEADING_RE.match(st)) or bool(_HR_RE.match(st)) or st.startswith("|")
        if is_break or _LIST_ITEM_RE.match(st):
            if cur_buf:
                paras.append((cur_start, " ".join(cur_buf)))
            cur_start, cur_buf = (0, []) if is_break else (lineno, [st])
        else:
            cur_start, cur_buf = cur_start or lineno, cur_buf + [st]
    if cur_buf:
        paras.append((cur_start, " ".join(cur_buf)))
    hits = []
    for start_ln, para in paras:
        clean = _URL_RE.sub(" ", _MD_LINK_RE.sub(r"\1", para))
        en_w, cjk_c = len(_EN_WORD_RE.findall(clean)), len(_CJK_CHAR_RE.findall(clean))
        if (en_w >= 150 or cjk_c >= 260) and len(nums := _STAT_NUM_RE.findall(_BENIGN_NUM_RE.sub(" ", clean))) >= 8:
            hits.append({"line": start_ln, "snippet": f"en={en_w}w cjk={cjk_c} metrics={len(nums)}"})
    return _mk_finding("ARCH-DENSE-BRICK", hits[0]["line"], len(hits), hits) if hits else None


def _check_cli_noise(outside: list[tuple[int, str]]) -> dict[str, Any] | None:
    skip_level, hits = 0, []
    for lineno, ln in outside:
        if mh := _HEADING_RE.match(ln):
            lvl = len(ln.lstrip()) - len(ln.lstrip().lstrip("#"))
            skip_level = lvl if _SETUP_HEADING_RE.search(mh.group(1)) else (0 if skip_level and lvl <= skip_level else skip_level)
            continue
        if skip_level:
            continue
        flags = list(_LONG_FLAG_RE.finditer(_URL_RE.sub(" ", ln)))
        multi = len(flags) >= 2
        hits.extend(
            {"line": lineno, "snippet": m.group(0)[:48]} for m in flags
            if multi or ("-" in m.group(1)[2:]) or ("=" in m.group(0)) or (m.group(1) in _INTERNAL_FLAGS)
        )
    return _mk_finding("ARCH-CLI-NOISE", hits[0]["line"], len(hits), hits) if len(hits) >= 4 else None


def _slice_dual_theory_top(
    raw_text: str, numbered: list[tuple[int, str]]
) -> tuple[str, list[tuple[int, str]]]:
    """Detect Dual-Read Theory Notes and return only the Top human-intuition block for prose auditing."""
    fm_block = ""
    raw_lines = (raw_text or "").splitlines()
    if raw_lines and raw_lines[0].strip() == "---":
        for j in range(1, min(len(raw_lines), 45)):
            if raw_lines[j].strip() in ("---", "..."):
                fm_block = "\n".join(raw_lines[1:j])
                break
    fm_theory = bool(_THEORY_FM_RE.search(fm_block))
    split_idx = -1
    for i, (_, ln) in enumerate(numbered):
        if (mh := _HEADING_RE.match(ln)) and _THEORY_SPLIT_HEADING_RE.search(mh.group(1)):
            split_idx = i
            break
    math_hits = len(_INLINE_MATH_RE.findall(raw_text or "")) + (raw_text or "").count("$$") // 2
    if fm_theory or (split_idx >= 0 and math_hits >= 2):
        top = numbered[:split_idx] if split_idx > 0 else (numbered[:12] if split_idx == 0 else numbered)
        return ("dual_theory", top)
    return ("human_note", numbered)


def audit_archive_markdown(text: str, *, name: str = "note.md") -> dict[str, Any]:
    """Audit one Markdown archive string for 5 computable 'Not-For-Humans' defects (0 LLM tokens)."""
    numbered = _strip_frontmatter_and_comments(text)
    audience, scoped = _slice_dual_theory_top(text, numbered)
    outside, blocks = _split_fenced_blocks(scoped)
    total_en = sum(len(_EN_WORD_RE.findall(ln)) for _, ln in scoped)
    total_cjk = sum(len(_CJK_CHAR_RE.findall(ln)) for _, ln in scoped)
    checks = (
        _check_no_verdict_top(scoped, total_en, total_cjk), _check_log_diary_wall(outside, blocks),
        _check_codename_sludge(outside), _check_dense_brick(outside), _check_cli_noise(outside),
    )
    findings = [c for c in checks if c is not None]
    return {
        "mode": "archive", "audience": audience, "name": name, "ok": not findings,
        "status": "PASS" if not findings else "FAIL", "words": total_en, "cjk_chars": total_cjk,
        "finding_count": len(findings), "findings": findings,
        "rewrite_prescriptions": [_RULE_META[f["code"]][1] for f in findings if f["code"] in _RULE_META],
    }


def audit_archive_path(path: Path) -> dict[str, Any]:
    """Audit a Markdown archive file or directory of `.md` files (0 LLM tokens)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"archive target not found: {p}")
    if p.is_file():
        return {**audit_archive_markdown(p.read_text(encoding="utf-8-sig", errors="replace"), name=p.name), "path": str(p)}
    all_md = sorted(f for f in p.rglob("*.md") if f.is_file() and not any(part in _SKIP_DIRS for part in f.relative_to(p).parts))
    md_files, skipped_ai = [], []
    for f in all_md:
        if f.name.lower() in _AI_STATE_FILES:
            skipped_ai.append(f.relative_to(p).as_posix())
        else:
            md_files.append(f)
    all_findings, file_rows = [], []
    for f in md_files:
        rel = f.relative_to(p).as_posix()
        sub = audit_archive_markdown(f.read_text(encoding="utf-8-sig", errors="replace"), name=rel)
        file_rows.append({"file": rel, "audience": sub["audience"], "ok": sub["ok"], "finding_count": sub["finding_count"], "codes": [i["code"] for i in sub["findings"]]})
        all_findings.extend({**item, "file": rel} for item in sub["findings"])
    seen_codes = list(dict.fromkeys(i["code"] for i in all_findings))
    return {
        "mode": "archive", "name": p.name, "path": str(p), "files_checked": len(md_files),
        "skipped_ai_state": skipped_ai, "ok": not all_findings,
        "status": "PASS" if not all_findings else "FAIL", "finding_count": len(all_findings), "findings": all_findings,
        "files": file_rows, "rewrite_prescriptions": [_RULE_META[c][1] for c in seen_codes if c in _RULE_META],
    }


def format_archive_report(res: dict[str, Any]) -> str:
    """Format an archive readability audit dict into a compact plain-text report."""
    lines = [f"PLAIN_CHECK [archive] status={res['status']} target={res['name']} findings={res['finding_count']}"]
    for f in res.get("findings") or []:
        loc = f"{f['file']}:L{f['line']}" if f.get("file") else f"L{f['line']}"
        lines.append(f"  - [{f['severity'].upper()}][{f['code']}] {loc} ({f['count']}) -> {f['prefer']}")
    if presc := (res.get("rewrite_prescriptions") or []):
        lines.append("Rewrite plan:")
        lines.extend(f"  {idx}. {step}" for idx, step in enumerate(presc, 1))
    return "\n".join(lines)
