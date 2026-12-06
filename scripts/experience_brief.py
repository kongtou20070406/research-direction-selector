"""Build a project-scoped, deterministic brief for the current user turn."""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import runpy
import sys
import tempfile
import uuid
from functools import cache
from pathlib import Path

if __package__:
    from . import rds_profile
else:
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR not in sys.path:
        sys.path.insert(0, _SCRIPT_DIR)
    import rds_profile

MAX_CHARS = 1200
TITLE = "[Project Context Brief]"
REMINDER = (
    "Build on prior evidence and state tradeoffs candidly; "
    "report tensor ops, files, and metrics plainly without coined names or hype."
)
KNOWLEDGE_SCRIPT = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts/knowledge.py"
TYPES = {"dead_end": "禁区", "primitive": "原语", "asset": "跨项目资产", "practice": "最佳实践"}
MODES = {
    "probe": "灵感探针（probe）｜用极简原生 PyTorch 快速验证一个关键假说",
    "paper": "专题成文（paper）｜把一个清晰发现写成可复现的论文",
    "program": "长期科学探索（program）｜围绕一个开放难题持续做理论与实验",
}
FILLER = frozenset((
    "的 是 了 我 你 他 我们 你们 自己 这个 那个 一些 如何 怎么 可以 一下 问题 工作 提升 做吧 看看 希望 还有 需要 "
    "吸纳 贡献 整理 合并 补丁 修改 规则 路由 脚本 提示 提示词 论文 摘要 引言 正文 附录 审稿 润色 改稿 初稿 定稿 "
    "模型 实验 结果 方法 方案 对比 基线 数据 代码 训练 评测 测试 不能 不要 没有 已经 正在 准备 然后 继续 "
    "项目 卡片 阶段 主线 分支 提交 仓库 目录 文件 工作流"
).split())
_CROSS_PROJECT_INTENT_RE = re.compile(r"跨项目|他山之石|别的项目|其他项目|可迁移资产|cross[- ]project", re.I)
_RESEARCH_CODING_RE = re.compile(
    r"设计|开卡|立项|消融|基线|训练|开训|微调|评测|探针|算子|架构|模块|损失|正则|梯度|"
    r"发散|收敛|过拟合|欠训练|学习率|超参|实现|编写|重构|修复|排查|报错|异常|死锁|加速|显存|吞吐|"
    r"跑.{0,6}(?:实验|探针|基线|测试)|"
    r"\b(?:implement|refactor|fix|debug|train|training|eval|evaluate|ablation|baseline|"
    r"experiment|hypothesis|probe|kernel|triton|cuda|loss|gradient|optimizer|hyperparameter|"
    r"architecture|module|script|benchmark|latency|oom)\b|"
    r"[A-Za-z0-9_/-]+\.(?:py|sh|cu|lean)\b",
    re.I,
)
_PROSE_OR_META_ONLY_RE = re.compile(
    r"(?:补进|写|改|润色|打磨|顺一下|翻译|排版|压页).{0,10}(?:论文|正文|摘要|引言|附录|审稿|三线表|公式)|"
    r"提升工作流的自动化和舒适度|提\s*pr\b",
    re.I,
)
_PLAN_NOTE_RE = re.compile(r"[；;][^；;]*(?:拟吸纳|待验证|计划).*$")
SECTION_AGE_RE = re.compile(r"\|\s*(?:just now|\d+[mh] ago)\s*\|")
_KB_LINE_RE = re.compile(r"^- [A-Z]+-\d+\b")
_PATCHES_LABEL = "Project Patches (.agents/patches/)"
_RDS_ROOT = Path(__file__).resolve().parents[1]
_MISMATCH_PREFIX_ZH = "[工作区错位提示]"
_MISMATCH_PREFIX_EN = "[Workspace Mismatch]"
_IGNORED_PATH_PARTS = frozenset({
    ".gemini", ".claude", ".codex", ".config", ".cache", ".local", ".obsidian",
    "appdata", "antigravity", "brain", "private_refs", "知识库",
})
_DELIMITED_PATH_RE = re.compile(r"`([^`\r\n]{3,})`|\"([^\"\r\n]{3,})\"|'([^'\r\n]{3,})'")
_WIN_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:file:///)?([A-Za-z]:[\\/][^\s`\"'<>|*?，。；：！？、“”‘’（）【】《》()\[\]{},;]+)"
)
_POSIX_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/])(?:file://)?(/(?:[^\s`\"'<>|*?，。；：！？、“”‘’（）【】《》()\[\]{},;/]+/)+"
    r"[^\s`\"'<>|*?，。；：！？、“”‘’（）【】《》()\[\]{},;/]*)"
)
_STATE_SECTION_KEYS = ("checklist", "status", "sessions", "notebook", "patches")
_PROTECTED_KB_TOP_K = 3
_PROTECTED_KB_KINDS = frozenset({"dead_end", "primitive", "asset"})
_KB_STATEMENT_LIMIT = 130
_KB_SCOPE_LIMIT = 42
_NOTEBOOK_TRIM_FLOOR = 300


@cache
def _knowledge():
    spec = importlib.util.spec_from_file_location("brief_knowledge", KNOWLEDGE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@cache
def _automated() -> re.Pattern[str]:
    if __package__:
        from .skill_router import AUTOMATED

        return AUTOMATED
    return runpy.run_path(str(Path(__file__).with_name("skill_router.py")))["AUTOMATED"]


@cache
def _sessions_brief():
    if __package__:
        from .sessions import brief_lines

        return brief_lines
    return runpy.run_path(str(Path(__file__).with_name("sessions.py")))["brief_lines"]


def _session_rows(root: Path) -> list[str]:
    try:
        return _sessions_brief()(root)
    except Exception:
        return []


def _find_registered_config(directory: Path) -> Path | None:
    vault_raw = rds_profile.profile_str("vault", "").strip()
    if not vault_raw:
        return None
    reg_path = Path(vault_raw).expanduser() / "知识库" / "_数据" / "项目.json"
    if not reg_path.is_file():
        return None
    try:
        projects = json.loads(reg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(projects, dict):
        return None
    vault_root = reg_path.parents[2]
    best_depth = -1
    best_brief: Path | None = None
    for entry in projects.values():
        if not isinstance(entry, dict):
            continue
        root_raw = entry.get("root")
        if not isinstance(root_raw, str) or not root_raw.strip():
            continue
        root_p = Path(root_raw.strip())
        if not root_p.is_absolute():
            root_p = vault_root / root_p
        brief_p = root_p / ".agents" / "brief.json"
        if not brief_p.is_file():
            continue
        candidates = [root_p]
        sources = entry.get("sources")
        if isinstance(sources, list):
            for src in sources:
                if isinstance(src, str) and src.strip():
                    sp = Path(src.strip())
                    candidates.append(sp if sp.is_absolute() else (vault_root / sp))
        for cand in candidates:
            try:
                rcand = cand.resolve()
            except OSError:
                continue
            if directory == rcand or directory.is_relative_to(rcand):
                depth = len(rcand.parts)
                if depth > best_depth:
                    best_depth = depth
                    best_brief = brief_p.resolve()
    return best_brief


def find_config(cwd: str | Path | None) -> Path | None:
    if not cwd:
        return None
    directory = Path(cwd).resolve()
    for parent in (directory, *directory.parents):
        path = parent / ".agents" / "brief.json"
        if path.is_file():
            return path
    return _find_registered_config(directory)


def _extract_prompt_path_tokens(prompt: str) -> list[str]:
    text = prompt or ""
    if not text:
        return []
    raw_tokens: list[str] = []
    for m in _DELIMITED_PATH_RE.finditer(text):
        span = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if re.match(r"^(?:file:///)?[A-Za-z]:[\\/]", span) or re.match(r"^(?:file://)?/[^/\s]+/", span):
            raw_tokens.append(span)
    for m in _WIN_ABS_PATH_RE.finditer(text):
        raw_tokens.append(m.group(1))
    for m in _POSIX_ABS_PATH_RE.finditer(text):
        raw_tokens.append(m.group(1))
    return list(dict.fromkeys(raw_tokens))


def _resolve_existing_prompt_path(raw: str) -> Path | None:
    s = raw.strip()
    if s.lower().startswith("file:///") and len(s) > 9 and s[9] == ":":
        s = s[8:]
    elif s.lower().startswith("file://"):
        s = s[7:]
    while len(s) > 3 and s[-1] in ".,;:!?)]}":
        s = s[:-1]
    if os.name == "nt":
        if s.startswith("/"):
            wsl = re.match(r"^/mnt/([A-Za-z])/(.*)$", s)
            win_uri = re.match(r"^/([A-Za-z]:[\\/].*)$", s)
            if wsl:
                s = f"{wsl.group(1).upper()}:/{wsl.group(2)}"
            elif win_uri:
                s = win_uri.group(1)
            else:
                return None
        elif not re.match(r"^[A-Za-z]:[\\/]", s):
            return None
    else:
        if not s.startswith("/") or s.startswith("//") or len(Path(s).parts) < 3:
            return None
    for candidate_str in (s, re.sub(r"[\u4e00-\u9fff]+$", "", s)):
        if not candidate_str or (os.name == "nt" and len(candidate_str) <= 3):
            continue
        try:
            p = Path(candidate_str)
            if p.exists():
                return p.resolve()
        except OSError:
            continue
    return None


def _pytest_sandbox_root(path: Path) -> Path | None:
    parts = path.parts
    for idx, part in enumerate(parts):
        if part.startswith("pytest-") and idx + 1 < len(parts):
            return Path(*parts[: idx + 2])
    return None


def _is_ignored_foreign_path(cand: Path, cwd_root: Path) -> bool:
    if cand == cwd_root or cand.is_relative_to(cwd_root):
        return True
    rds_root = _RDS_ROOT.resolve()
    if cand == rds_root or cand.is_relative_to(rds_root):
        return True
    prof_path = rds_profile.resolve_profile_path()
    if prof_path is not None:
        try:
            prof_resolved = prof_path.resolve()
            prof_dir = prof_resolved.parent
            if cand == prof_resolved or (
                (cand == prof_dir or cand.is_relative_to(prof_dir)) and not cwd_root.is_relative_to(prof_dir)
            ):
                return True
        except OSError:
            pass
    vault_raw = rds_profile.profile_str("vault", "").strip()
    if vault_raw:
        try:
            vault_dir = Path(vault_raw).expanduser().resolve()
            if cand == vault_dir or cand.is_relative_to(vault_dir):
                return True
        except OSError:
            pass

    common: Path | None = None
    try:
        common = Path(os.path.commonpath([str(cand), str(cwd_root)]))
    except ValueError:
        common = None
    pytest_root = _pytest_sandbox_root(cand)

    if pytest_root is not None and cand != pytest_root and cand.is_relative_to(pytest_root):
        rel_parts = cand.relative_to(pytest_root).parts
    elif common is not None and len(common.parts) > 1:
        rel_parts = cand.relative_to(common).parts
    else:
        try:
            sys_tmp = Path(tempfile.gettempdir()).resolve()
            if (cand == sys_tmp or cand.is_relative_to(sys_tmp)) and not cwd_root.is_relative_to(sys_tmp):
                return True
        except OSError:
            pass
        for posix_tmp in ("/tmp", "/var/tmp", "/private/tmp"):
            tp = Path(posix_tmp)
            if (cand == tp or cand.is_relative_to(tp)) and not cwd_root.is_relative_to(tp):
                return True
        try:
            home = Path.home().resolve()
            if cand.is_relative_to(home) and not cwd_root.is_relative_to(home):
                hparts = cand.relative_to(home).parts
                if hparts and hparts[0].startswith("."):
                    return True
        except OSError:
            pass
        rel_parts = cand.parts[1:]

    if rel_parts and rel_parts[0].lower() in {"temp", "tmp"}:
        return True
    for idx, part in enumerate(rel_parts):
        low = part.lower()
        if low in _IGNORED_PATH_PARTS:
            return True
        if low == ".agents":
            # Home/shared ~/.agents (e.g. ~/.agents/skills) is ignored; <repo>/.agents/brief.json is allowed only inside a repo.
            if idx == 0 or (idx + 1 < len(rel_parts) and rel_parts[idx + 1].lower() == "skills"):
                return True
            agents_anc = next((p for p in (cand, *cand.parents) if p.name.lower() == ".agents"), None)
            if agents_anc is None or not (agents_anc / "brief.json").is_file():
                return True
        elif part.startswith(".") and low != ".git":
            return True
    return False


def _walk_up_project_root(cand: Path, cwd_root: Path) -> Path | None:
    start = cand if cand.is_dir() else cand.parent
    stop_dirs: set[Path] = {Path(start.anchor)}
    for special in (Path.home(), Path(tempfile.gettempdir())):
        try:
            stop_dirs.add(special.resolve())
        except OSError:
            pass
    try:
        common = Path(os.path.commonpath([str(start), str(cwd_root)]))
        stop_dirs.add(common)
        stop_dirs.update(common.parents)
    except ValueError:
        pass
    pytest_root = _pytest_sandbox_root(start)
    if pytest_root is not None:
        stop_dirs.add(pytest_root)
        stop_dirs.update(pytest_root.parents)

    chain: list[Path] = []
    cur = start
    while cur not in stop_dirs and cur.parent != cur:
        if not cur.name.startswith("."):
            chain.append(cur)
        cur = cur.parent

    for d in chain:
        if (d / ".agents" / "brief.json").is_file() or (d / ".git").exists():
            return d
    for d in chain:
        if (d / "pyproject.toml").is_file() or (d / "src").is_dir():
            return d
    reg_brief = _find_registered_config(start)
    if reg_brief is not None:
        return reg_brief.parent.parent.resolve()
    return None


def detect_foreign_project_root(prompt: str, cwd_project_root: Path) -> Path | None:
    """Return a single distinct existing foreign project root targeted by prompt, else None."""
    tokens = _extract_prompt_path_tokens(prompt)
    if not tokens:
        return None
    try:
        cwd_root = Path(cwd_project_root).resolve()
    except OSError:
        return None
    cwd_cfg = find_config(cwd_root)
    foreign_roots: set[Path] = set()
    for raw in tokens:
        resolved = _resolve_existing_prompt_path(raw)
        if resolved is None or _is_ignored_foreign_path(resolved, cwd_root):
            continue
        proj_root = _walk_up_project_root(resolved, cwd_root)
        if proj_root is None or proj_root == cwd_root or proj_root.is_relative_to(cwd_root):
            continue
        if cwd_cfg is not None and find_config(proj_root) == cwd_cfg:
            continue
        foreign_roots.add(proj_root)
    if len(foreign_roots) == 1:
        return next(iter(foreign_roots))
    return None


def _format_workspace_mismatch(cwd_project_root: Path, foreign_root: Path) -> str:
    if rds_profile.profile_str("locale", "en").strip().lower() == "zh":
        return (
            f"{_MISMATCH_PREFIX_ZH} 当前窗口目录为 {cwd_project_root.name}，但任务指向 {foreign_root}；"
            f"已停注 {cwd_project_root.name} 台账（建议后续在 {foreign_root} 打开独立窗口）。"
        )
    return (
        f"{_MISMATCH_PREFIX_EN} Current workspace is {cwd_project_root.name}, but prompt targets {foreign_root}; "
        f"suppressed {cwd_project_root.name} ledger (open {foreign_root} in its own window)."
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return ""


def _load_config(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(cfg, dict):
        raise ValueError("expected a JSON object")
    return cfg


def _status_block(text: str, start: str, end: str) -> str | None:
    _, found_start, remainder = text.partition(start)
    block, found_end, _ = remainder.partition(end)
    return block if found_start and found_end else None


def _status(cfg: dict, root: Path) -> str:
    if not all(cfg.get(key) for key in ("file", "start", "end")):
        return ""
    block = _status_block(_read(root / cfg["file"]), cfg["start"], cfg["end"])
    if block is None:
        return ""
    return "\n".join(line for line in block.splitlines()[1:] if line.startswith("- "))


def _is_self_source(source: str, project_name: str) -> bool:
    src = (source or "").strip().lower()
    proj = (project_name or "").strip().lower()
    if not src or not proj:
        return False
    return src == proj or src.startswith((f"{proj}/", f"{proj}_"))


def _is_research_coding_prompt(prompt: str) -> bool:
    text = (prompt or "").strip()
    if not text or _PROSE_OR_META_ONLY_RE.search(text):
        return False
    return bool(_RESEARCH_CODING_RE.search(text))


def _format_kb_entry(entry: dict) -> str:
    stmt = _clip_decision(str(entry.get("statement", "")), _KB_STATEMENT_LIMIT)
    scope = _clip_decision(str(entry.get("scope", "")), _KB_SCOPE_LIMIT)
    return f"- {entry['id']}［{TYPES[entry['kind']]}］{stmt}（{scope}）"


def _knowledge_rows(
    paths: list[str],
    root: Path,
    prompt: str,
    *,
    project_name: str = "",
    cross_only: bool = False,
    extra_self_names: tuple[str, ...] = (),
) -> list[str]:
    if not paths:
        return []
    knowledge = _knowledge()
    pnorm = (project_name or root.name).strip()
    resolved_root = root.resolve()
    resolved_regs: list[Path] = []
    own_entries: list[dict] = []
    cross_entries: list[dict] = []
    for idx_file, path in enumerate(paths):
        if not isinstance(path, str) or not path.strip():
            continue
        reg_path = Path(path) if Path(path).is_absolute() else (root / path)
        resolved_regs.append(reg_path)
        try:
            loaded = knowledge.load(reg_path)
            is_own_registry = reg_path.stem != "跨项目" and (
                reg_path.resolve().is_relative_to(resolved_root)
                or _is_self_source(reg_path.stem, pnorm)
                or any(_is_self_source(reg_path.stem, n) for n in extra_self_names)
            )
            is_shared = not is_own_registry
        except (OSError, UnicodeError, SystemExit):
            continue  # The registry CLI raises SystemExit on malformed JSONL.
        for idx_item, item in enumerate(loaded):
            src_str = str(item.get("source", ""))
            is_self = _is_self_source(src_str, pnorm) or any(_is_self_source(src_str, n) for n in extra_self_names)
            if is_shared and is_self:
                continue
            is_cross = is_shared or (item.get("kind") == "asset" and not is_self)
            if cross_only and (not is_cross or is_self):
                continue
            cleaned = dict(item)
            cleaned["_brief_key"] = f"{idx_file}:{idx_item}:{item.get('id', '')}"
            cleaned["_is_cross"] = is_cross
            if isinstance(cleaned.get("scope"), str):
                cleaned["_match_scope"] = _PLAN_NOTE_RE.sub("", cleaned["scope"])
            if is_cross:
                if item.get("status") == "active":
                    cross_entries.append(cleaned)
            else:
                own_entries.append(cleaned)

    # A whole Chinese run can reintroduce a discarded bigram when search tokenizes it.
    filtered = " ".join(token for token in sorted(knowledge._tokens(prompt))
                        if not (len(token) == 1 and token.isdigit())
                        and knowledge._tokens(token).isdisjoint(FILLER))
    own_pool = [{**e, "scope": e.get("_match_scope", e.get("scope", ""))} for e in own_entries]
    cross_pool = [{**e, "scope": e.get("_match_scope", e.get("scope", ""))} for e in cross_entries]
    by_key = {e["_brief_key"]: e for e in [*own_entries, *cross_entries]}

    own_hits = [(sc, by_key.get(e["_brief_key"], e)) for sc, e in knowledge.search(own_pool, filtered, limit=6)] if filtered else []
    raw_cross_hits = [(sc, by_key.get(e["_brief_key"], e)) for sc, e in knowledge.search(cross_pool, filtered, limit=6)] if filtered else []

    q_toks = knowledge._tokens(filtered) if filtered else set()
    ascii_domain_toks = {t for t in q_toks if re.fullmatch(r"[a-z][a-z0-9_.-]+", t) and len(t) >= 3}
    qualified_cross: list[tuple[int, dict]] = []
    for sc, ce in raw_cross_hits:
        tag_toks = knowledge._tokens(" ".join(ce.get("tags", [])))
        hay_toks = knowledge._tokens(f"{ce.get('statement', '')} {ce.get('_match_scope', ce.get('scope', ''))}") | tag_toks
        if sc >= 2 or bool(q_toks & tag_toks) or bool(ascii_domain_toks & hay_toks):
            qualified_cross.append((sc, ce))

    merged = [*own_hits, *qualified_cross]
    merged.sort(key=lambda h: (-h[0], h[1].get("kind") != "dead_end", bool(h[1].get("_is_cross")), h[1].get("id", "")))
    hits = merged[:6]
    if qualified_cross and len(hits) == 6 and not any(h[1].get("_is_cross") for h in hits):
        best_cross = qualified_cross[0]
        if best_cross[0] >= hits[-1][0]:
            hits[-1] = best_cross

    if _CROSS_PROJECT_INTENT_RE.search(prompt or ""):
        seen_keys = {e["_brief_key"] for _, e in hits}
        for ce in cross_entries[:4]:
            if ce["_brief_key"] not in seen_keys:
                hits.append((1, ce))
                seen_keys.add(ce["_brief_key"])
    hits = hits[:6]
    if hits:
        ranked = sorted(
            hits,
            key=lambda h: (
                h[1].get("kind") not in _PROTECTED_KB_KINDS,
                -h[0],
                h[1].get("kind") != "dead_end",
                h[1].get("id", ""),
            ),
        )
        top_k = ranked[:_PROTECTED_KB_TOP_K]
        tail = ranked[_PROTECTED_KB_TOP_K:]
        top_k.sort(key=lambda h: (h[1].get("kind") != "dead_end", -h[0], h[1].get("id", "")))
        return [_format_kb_entry(entry) for _, entry in [*top_k, *tail]]

    if not cross_only and resolved_regs and _is_research_coding_prompt(prompt):
        own_dead = [e for e in own_entries if e.get("status") == "active" and e.get("kind") == "dead_end"]
        picked = list(reversed(own_dead[-2:]))
        primary_reg = resolved_regs[0].as_posix()
        kn_cli = KNOWLEDGE_SCRIPT.as_posix()
        pointer = f'- 检索/入库：python "{kn_cli}" search "{primary_reg}" -q "<关键词>"（结卡用 add / ingest-markdown）'
        return [*(_format_kb_entry(e) for e in picked), pointer]
    return []


_DECISION_PATH_NOISE_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])/[A-Za-z]:/[^\s\"”'）)|]+|\b[A-Za-z]:[\\/][^\s\"”'）)|]+)"
)
_DECISION_SUPERSEDED_RE = re.compile(r"\[(?:已取代|已废止|superseded)\]", re.I)


def _dated_decisions(text: str):
    date_col, decision_col = 0, 1
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if "日期" in cells:
            date_col = cells.index("日期")
            # the meaning column says what was decided; the quote column alone is often just the user's prompt
            quote_col = rds_profile.profile_str("decision_quote_col", "研究者原话")
            decision_col = next((cells.index(label) for label in ("含义", "决定", quote_col, "研究者原话") if label in cells), 1)
            continue
        if len(cells) <= max(date_col, decision_col):
            continue
        date, decision = cells[date_col], cells[decision_col]
        if not re.match(r"\d{4}-\d{2}-\d{2}\b", date) or not decision:
            continue
        if _DECISION_SUPERSEDED_RE.search(line):
            continue
        try:
            dt.date.fromisoformat(date[:10])
        except ValueError:
            continue
        raw_search = " ".join(cell for i, cell in enumerate(cells) if i != date_col)
        clean_search = _DECISION_PATH_NOISE_RE.sub(" ", raw_search)
        yield date, decision.replace(r"\|", "|"), clean_search


def _clip_decision(text: str, limit: int = 160) -> str:
    clean = text.strip()
    if len(clean) <= limit:
        return clean
    window = clean[: limit - 1]
    best = -1
    for sep in ("；", "。", "！", "？", "; ", ". ", "，", ", ", " "):
        pos = window.rfind(sep, limit // 2)
        if pos > best:
            best = pos + (len(sep) if sep.strip() else 0)
    if best > 0:
        return f"{window[:best].rstrip('，,；; ')}…"
    return clean[:limit]


def _decision_rows(cfg: dict, root: Path, query: set[str]) -> list[str]:
    if not cfg.get("file"):
        return []
    tokenize = _knowledge()._tokens
    rows = [(date, decision, len(query & tokenize(text)))
            for date, decision, text in _dated_decisions(_read(root / cfg["file"]))]
    rows.reverse()  # The table is append-only. Later rows win ties on the same date.
    rows.sort(key=lambda row: row[0][:10], reverse=True)
    unique = {}
    for date, decision, score in rows:
        key = (date, decision)
        unique[key] = max(unique.get(key, 0), score)
    recent = list(unique)[:max(0, cfg.get("recent", 0))]
    related = sorted((key for key, score in unique.items() if score and key not in recent),
                     key=unique.__getitem__, reverse=True)[:max(0, cfg.get("match", 0))]
    return [f"- {date[:160]}｜{_clip_decision(decision)}" for date, decision in recent + related]


def _feedback_rows(directory: Path, query: set[str]) -> list[str]:
    tokenize = _knowledge()._tokens
    hits = []
    for path in sorted(directory.glob("*.md")):
        text = _read(path)
        front = re.match(r"---[^\S\n]*\n(.*?)^---[^\S\n]*(?:\n|$)", text, re.M | re.S)
        if not front:
            continue
        fields = dict(re.findall(r"^ *([\w-]+):[^\S\n]*([^\n]+)", front[1], re.M))
        fields = {key: value.strip().strip("\"'") for key, value in fields.items()}
        if fields.get("type") != "feedback":
            continue
        if fields.get("superseded", "").lower() in {"true", "yes", "1"} or fields.get("status", "").lower() in {"superseded", "archived", "obsolete"}:
            continue
        name, description = fields.get("name"), fields.get("description")
        if name and description:
            score = len(query & tokenize(f"{description}\n{text[front.end():]}"))
            if score:
                hits.append((score, f"- {name}｜{description}"))
    hits.sort(key=lambda hit: -hit[0])
    return [line for _, line in hits[:3]]


def _notebook_rows(cfg: dict, root: Path) -> list[str]:
    nb = cfg.get("notebook")
    if nb is False:
        return []
    max_nb_chars = 650
    if isinstance(nb, dict):
        rel = str(nb.get("file") or "NOTEBOOK.md").strip()
        if isinstance(nb.get("max_chars"), int) and nb["max_chars"] > 0:
            max_nb_chars = nb["max_chars"]
    elif isinstance(nb, str) and nb.strip():
        rel = nb.strip()
    else:
        rel = "NOTEBOOK.md"
    source = Path(rel) if Path(rel).is_absolute() else root / rel
    if not source.is_file():
        return []
    raw = re.sub(r"<!--.*?-->", "", _read(source), flags=re.S)
    out: list[str] = []
    used = 0
    for line in raw.splitlines():
        s = line.strip()
        if not s or (s.startswith("# ") and not s.startswith("## ")):
            continue
        if s.startswith("## "):
            s = f"[{s[3:].strip()}]"
        if used + len(s) + 1 > max_nb_chars:
            break
        out.append(s)
        used += len(s) + 1
    return out


def _patch_rows(root: Path) -> list[str]:
    patch_dir = root / ".agents" / "patches"
    if not patch_dir.is_dir():
        return []
    try:
        names = sorted(
            p.name for p in patch_dir.iterdir()
            if p.is_file() and not p.name.startswith(".") and p.name.lower() != "readme.md"
        )
    except OSError:
        return []
    if not names:
        return []
    shown = ", ".join(names[:8]) + (f" (+{len(names) - 8})" if len(names) > 8 else "")
    return [f"- {shown}"]


def _fit(
    checklist: str,
    status: str,
    knowledge: list[str],
    decisions: list[str],
    feedback: list[str],
    sessions: list[str] | tuple[str, ...] = (),
    notebook: list[str] | tuple[str, ...] = (),
    patches: list[str] | tuple[str, ...] = (),
    *,
    prefix_warning: str = "",
) -> str:
    max_chars = rds_profile.profile_int("max_chars", MAX_CHARS)
    title = rds_profile.profile_str("title", TITLE)
    reminder = rds_profile.profile_str(
        "brief_reminder",
        rds_profile.profile_str("reminder", REMINDER, allow_empty=True),
        allow_empty=True,
    )
    decisions_label = rds_profile.profile_str("decisions_label", "研究者的决定")
    notebook_label = rds_profile.profile_str(
        "notebook_label",
        "Project Notebook (NOTEBOOK.md — reuse before coding; update in place)",
    )
    conflict_lines = [ln for ln in sessions if "⚠ CONFLICT:" in ln]
    normal_sessions = [ln for ln in sessions if "⚠ CONFLICT:" not in ln]
    notebook_lines = list(notebook)
    patch_lines = list(patches)

    def render() -> str:
        sections = [prefix_warning, title, checklist]
        session_lines = [*conflict_lines, *normal_sessions]
        for label, lines in (
            ("STATUS 自动区", status.splitlines()),
            ("活跃并行会话（勿撞文件/GPU/Git）", session_lines),
            (notebook_label, notebook_lines),
            (_PATCHES_LABEL, patch_lines),
            ("知识库（已有原语优先复用，与本轮相关的禁区不要重复）", knowledge),
            (decisions_label, decisions),
            ("过往反馈", feedback),
        ):
            if lines:
                sections.append("\n".join([label, *lines]))
        return "\n\n".join(filter(None, [*sections, reminder]))

    def _clean_notebook_tail() -> None:
        while notebook_lines and notebook_lines[-1].startswith("[") and notebook_lines[-1].endswith("]"):
            notebook_lines.pop()

    def _notebook_chars() -> int:
        return sum(len(ln) + 1 for ln in notebook_lines)

    protected_kb = min(_PROTECTED_KB_TOP_K, len(knowledge))
    result = render()
    for lines in (feedback, decisions):
        while len(result) > max_chars and lines:
            lines.pop()
            result = render()
    while len(result) > max_chars and len(knowledge) > protected_kb:
        knowledge.pop()
        result = render()
    while len(result) > max_chars and patch_lines:
        patch_lines.pop()
        result = render()
    while len(result) > max_chars and notebook_lines and _notebook_chars() > _NOTEBOOK_TRIM_FLOOR:
        rem_after_pop = _notebook_chars() - (len(notebook_lines[-1]) + 1)
        if rem_after_pop >= _NOTEBOOK_TRIM_FLOOR:
            notebook_lines.pop()
            _clean_notebook_tail()
        else:
            keep_len = max(40, _NOTEBOOK_TRIM_FLOOR - rem_after_pop)
            clipped = _clip_decision(notebook_lines[-1], keep_len)
            if len(clipped) >= len(notebook_lines[-1]):
                break
            notebook_lines[-1] = clipped
        result = render()
    while len(result) > max_chars and normal_sessions:
        normal_sessions.pop()
        result = render()
    while len(result) > max_chars and notebook_lines:
        notebook_lines.pop()
        _clean_notebook_tail()
        result = render()
    while len(result) > max_chars and knowledge:
        knowledge.pop()
        result = render()
    if len(result) > max_chars:
        # A project can supply more fixed text than the entire budget; preserve active conflict alerts within max_chars.
        warn_len = (len(prefix_warning) + 2) if prefix_warning else 0
        conflict_section = "\n".join(["活跃并行会话（勿撞文件/GPU/Git）", *conflict_lines]) if conflict_lines else ""
        if len(conflict_section) > max_chars - warn_len - len(title) - len(reminder) - 6:
            cap = max(0, max_chars - warn_len - len(title) - len(reminder) - 6)
            conflict_section = conflict_section[:cap].rstrip()
        status_section = f"STATUS 自动区\n{status}" if status else ""
        room = max_chars - warn_len - len(title) - len(reminder) - len(conflict_section) - 2 * (1 + bool(checklist) + bool(status) + bool(conflict_section))
        room = max(0, room)
        checklist = checklist[:room - min(len(status_section), room // 2)].rstrip()
        status_section = status_section[:max(0, room - len(checklist))].rstrip()
        result = "\n\n".join(filter(None, [prefix_warning, title, checklist, status_section, conflict_section, reminder]))
    return result


def _focus(cfg: dict, root: Path) -> str:
    focus = cfg.get("focus")
    if isinstance(focus, str):
        return focus.strip()
    if isinstance(focus, dict):
        f_file = focus.get("file")
        if isinstance(f_file, str) and f_file.strip():
            f_path = Path(f_file) if Path(f_file).is_absolute() else root / f_file
            prefix = str(focus.get("prefix") or "- 当前主攻：")
            for ln in _read(f_path).splitlines():
                stripped = ln.strip()
                if stripped.startswith(prefix):
                    return stripped[len(prefix):].strip()
            return ""
        prog = focus.get("program")
        if isinstance(prog, str) and prog.strip():
            prog_path = Path(prog) if Path(prog).is_absolute() else root / prog
            try:
                data = json.loads(prog_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return ""
            prog_focus = data.get("focus")
            if isinstance(prog_focus, str):
                return prog_focus.strip()
            if isinstance(prog_focus, dict):
                note = prog_focus.get("note")
                if isinstance(note, str):
                    return note.strip()
    return ""


def _render_configured_brief(cfg: dict, root: Path, prompt: str, *, prefix_warning: str = "") -> str:
    query = _knowledge()._tokens(prompt)
    memory_dir = cfg.get("memory_dir")
    raw_checklist = cfg.get("checklist", "")
    if isinstance(raw_checklist, list):
        checklist = "\n".join(item.strip() for item in raw_checklist if isinstance(item, str) and item.strip())
    elif isinstance(raw_checklist, str):
        checklist = raw_checklist.strip()
    else:
        checklist = ""
    header_lines: list[str] = []
    mode = cfg.get("mode")
    if isinstance(mode, str) and mode in MODES:
        header_lines.append(f"项目模式：{MODES[mode]}")
    focus_text = _focus(cfg, root)
    if focus_text:
        header_lines.append(f"当前焦点：{focus_text}")
    if header_lines:
        header = "\n".join(header_lines)
        checklist = f"{header}\n{checklist}".strip()
    proj_name = str(cfg.get("project") or root.name).strip()
    return _fit(
        checklist,
        _status(cfg.get("status", {}), root),
        _knowledge_rows(cfg.get("knowledge", []), root, prompt, project_name=proj_name),
        _decision_rows(cfg.get("decisions", {}), root, query),
        _feedback_rows(root / memory_dir, query) if memory_dir else [],
        _session_rows(root),
        _notebook_rows(cfg, root),
        _patch_rows(root),
        prefix_warning=prefix_warning,
    )


def build(prompt: str, cwd: str | Path | None) -> str:
    if _automated().search(prompt):
        return ""
    path = find_config(cwd)
    if path is None:
        return ""
    try:
        cfg = _load_config(path)
    except (OSError, ValueError):
        return ""
    root = path.parent.parent
    cwd_resolved = Path(cwd).resolve() if cwd else root
    foreign_root = detect_foreign_project_root(prompt, root)
    if foreign_root is not None and not cwd_resolved.is_relative_to(foreign_root):
        warning = _format_workspace_mismatch(root, foreign_root)
        foreign_cfg_path = foreign_root / ".agents" / "brief.json"
        if not foreign_cfg_path.is_file():
            foreign_cfg_path = _find_registered_config(foreign_root)
        if foreign_cfg_path is not None:
            try:
                f_cfg = _load_config(foreign_cfg_path)
                return _render_configured_brief(f_cfg, foreign_cfg_path.parent.parent, prompt, prefix_warning=warning)
            except (OSError, ValueError):
                pass
        cwd_proj = str(cfg.get("project") or root.name).strip()
        cross_kb = _knowledge_rows(
            cfg.get("knowledge", []),
            root,
            prompt,
            project_name=foreign_root.name,
            cross_only=True,
            extra_self_names=(cwd_proj, root.name),
        )
        if not cross_kb:
            return warning
        max_chars = rds_profile.profile_int("max_chars", MAX_CHARS)
        kb_block = "\n".join(["知识库（已有原语优先复用，与本轮相关的禁区不要重复）", *cross_kb])
        combined = f"{warning}\n\n{kb_block}"
        while len(combined) > max_chars and cross_kb:
            cross_kb.pop()
            combined = f"{warning}\n\n" + "\n".join(["知识库（已有原语优先复用，与本轮相关的禁区不要重复）", *cross_kb]) if cross_kb else warning
        return combined
    return _render_configured_brief(cfg, root, prompt)


def parse_sections(brief_text: str) -> dict[str, object]:
    """Parse a rendered brief into state-driven sections and query-driven item lists."""
    title = rds_profile.profile_str("title", TITLE)
    reminder = rds_profile.profile_str(
        "brief_reminder",
        rds_profile.profile_str("reminder", REMINDER, allow_empty=True),
        allow_empty=True,
    )
    decisions_label = rds_profile.profile_str("decisions_label", "研究者的决定")
    notebook_label = rds_profile.profile_str(
        "notebook_label",
        "Project Notebook (NOTEBOOK.md — reuse before coding; update in place)",
    )
    sections: dict[str, list[str]] = {k: [] for k in _STATE_SECTION_KEYS}
    labels: dict[str, str] = {
        "checklist": "",
        "status": "STATUS 自动区",
        "sessions": "活跃并行会话（勿撞文件/GPU/Git）",
        "notebook": notebook_label,
        "patches": _PATCHES_LABEL,
        "decisions": decisions_label,
        "feedback": "过往反馈",
    }
    kb: list[str] = []
    decisions: list[str] = []
    feedback: list[str] = []
    conflicts: list[str] = []

    if not brief_text.strip():
        return {
            "sections": sections,
            "labels": labels,
            "kb": kb,
            "decisions": decisions,
            "feedback": feedback,
            "conflicts": conflicts,
        }

    blocks = [b for b in brief_text.split("\n\n") if b.strip()]
    for idx, block in enumerate(blocks):
        lines = block.splitlines()
        if not lines:
            continue
        first = lines[0]
        if idx in (0, 1) and len(lines) == 1 and (first == title or first == TITLE):
            continue
        if idx == len(blocks) - 1 and reminder and block.strip() == reminder.strip():
            continue
        if first == "STATUS 自动区":
            sections["status"] = lines[1:]
        elif first == "活跃并行会话（勿撞文件/GPU/Git）":
            normal = []
            for ln in lines[1:]:
                if "⚠ CONFLICT:" in ln:
                    conflicts.append(ln)
                else:
                    normal.append(SECTION_AGE_RE.sub("| <age> |", ln))
            sections["sessions"] = normal
        elif first == notebook_label or first.startswith(("Project Notebook", "AI 记事本")):
            labels["notebook"] = first
            sections["notebook"] = lines[1:]
        elif first == _PATCHES_LABEL:
            sections["patches"] = lines[1:]
        elif first.startswith("知识库（"):
            kb.extend(ln for ln in lines[1:] if _KB_LINE_RE.match(ln))
        elif first in (decisions_label, "研究者的决定", "相关历史决定"):
            labels["decisions"] = first
            decisions.extend(lines[1:])
        elif first == "过往反馈":
            feedback.extend(lines[1:])
        else:
            sections["checklist"].extend(lines)

    return {
        "sections": sections,
        "labels": labels,
        "kb": kb,
        "decisions": decisions,
        "feedback": feedback,
        "conflicts": conflicts,
    }


def _notebook_diff_lines(prev_lines: list[str], curr_lines: list[str]) -> list[str]:
    prev_set = set(prev_lines)
    out: list[str] = []
    current_head = ""
    emitted_head = ""
    for ln in curr_lines:
        if ln.startswith("[") and ln.endswith("]"):
            current_head = ln
            continue
        if ln not in prev_set:
            if current_head and current_head != emitted_head:
                out.append(current_head)
                emitted_head = current_head
            out.append(ln)
    return out


def diff_sections(
    prev: dict[str, list[str]],
    curr: dict[str, list[str]],
    *,
    labels: dict[str, str],
) -> list[str]:
    """Return compact per-section line diffs for state-driven sections only."""
    blocks: list[str] = []
    for key in _STATE_SECTION_KEYS:
        prev_lines = list(prev.get(key) or [])
        curr_lines = list(curr.get(key) or [])
        if prev_lines == curr_lines:
            continue
        prev_set = set(prev_lines)
        curr_set = set(curr_lines)
        if key == "notebook":
            added = _notebook_diff_lines(prev_lines, curr_lines)
        else:
            added = [ln for ln in curr_lines if ln not in prev_set]
        if added:
            changed = added
        else:
            removed = [ln for ln in prev_lines if ln not in curr_set and not (key == "notebook" and ln.startswith("[") and ln.endswith("]"))]
            changed = [f"- [已移除] {ln.lstrip('- ').strip()}" for ln in removed[:4]]
        if not changed:
            continue
        label = labels.get(key, "")
        blocks.append("\n".join([label, *changed]) if label else "\n".join(changed))
    return blocks


def render_delta(
    prev_state: dict[str, object],
    curr_parsed: dict[str, object],
    *,
    delta_header: str | None = None,
    is_short_ack: bool = False,
    max_chars: int | None = None,
) -> tuple[str, dict[str, object]]:
    """Compute a compaction-cycle structural delta and updated tracking state."""
    hdr = delta_header if delta_header is not None else rds_profile.profile_str("delta_header", "[Context Delta]")
    budget = max_chars if max_chars is not None else rds_profile.profile_int("max_chars", MAX_CHARS)

    prev_sections = prev_state.get("sections") if isinstance(prev_state.get("sections"), dict) else {}
    curr_sections = curr_parsed["sections"]  # type: ignore[index]
    labels = curr_parsed["labels"]  # type: ignore[index]
    kb_lines = list(curr_parsed["kb"])  # type: ignore[arg-type]
    decisions = list(curr_parsed["decisions"])  # type: ignore[arg-type]
    conflicts = list(curr_parsed["conflicts"])  # type: ignore[arg-type]

    seen_kb = list(prev_state.get("seen_kb") or [])
    seen_decisions = list(prev_state.get("seen_decisions") or [])
    seen_conflicts = list(prev_state.get("seen_conflicts") or [])

    def _dec_date(line: str) -> str:
        m = re.match(r"^- (\d{4}-\d{2}-\d{2})\b", line)
        return m.group(1) if m else ""

    max_seen_date = max((_dec_date(ln) for ln in seen_decisions), default="")
    section_blocks = diff_sections(prev_sections, curr_sections, labels=labels)  # type: ignore[arg-type]
    new_decisions = [
        ln for ln in decisions
        if ln not in seen_decisions and (not max_seen_date or _dec_date(ln) >= max_seen_date)
    ]
    new_conflicts = [ln for ln in conflicts if ln not in seen_conflicts]
    new_kb = [] if is_short_ack else [ln for ln in kb_lines if ln not in seen_kb]

    next_state: dict[str, object] = {
        "sections": {k: list(curr_sections.get(k) or []) for k in _STATE_SECTION_KEYS},
        "seen_kb": seen_kb + new_kb,
        "seen_decisions": seen_decisions + new_decisions,
        "seen_feedback": list(prev_state.get("seen_feedback") or []),
        "seen_conflicts": conflicts,
    }

    if not (section_blocks or new_decisions or new_conflicts or new_kb):
        return "", next_state

    if not (section_blocks or new_decisions):
        text = "\n".join([hdr, *new_conflicts, *new_kb])
    else:
        parts = [hdr, *section_blocks]
        if new_decisions:
            parts.append("\n".join([labels.get("decisions", "研究者的决定"), *new_decisions]))
        if new_conflicts:
            parts.append("\n".join(new_conflicts))
        if new_kb:
            parts.append("\n".join(new_kb))
        text = "\n\n".join(parts)

    if budget > 0 and len(text) > budget:
        text = text[: max(0, budget - 1)].rstrip() + "…"
    return text, next_state


def _default_delta_state_path() -> Path:
    pid = rds_profile.profile_id()
    suffix = "" if pid == "public" else f"_{pid}"
    return Path(tempfile.gettempdir()) / f"rds_experience_brief_state{suffix}.json"


def build_delta(
    prompt: str,
    cwd: str | Path | None,
    *,
    session: str = "default",
    cycle: str = "",
    state_file: Path | None = None,
    delta_header: str | None = None,
) -> str:
    """Emit full brief on first call or new compaction cycle, else only structural deltas."""
    full = build(prompt, cwd)
    if not full:
        return ""
    path = state_file or _default_delta_state_path()
    try:
        store = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
        if not isinstance(store, dict):
            store = {}
    except (OSError, ValueError):
        store = {}

    parsed = parse_sections(full)
    first_ln = full.splitlines()[0] if full else ""
    target_tag = first_ln if first_ln.startswith((_MISMATCH_PREFIX_ZH, _MISMATCH_PREFIX_EN)) else "local"
    rec = store.get(session)
    need_full = (
        not isinstance(rec, dict)
        or not isinstance(rec.get("sections"), dict)
        or (bool(cycle) and rec.get("cycle") != cycle)
        or rec.get("target_tag", "local") != target_tag
    )
    if need_full:
        out = full
        next_rec: dict[str, object] = {
            "cycle": cycle,
            "target_tag": target_tag,
            "sections": parsed["sections"],
            "seen_kb": list(parsed["kb"]),  # type: ignore[arg-type]
            "seen_decisions": list(parsed["decisions"]),  # type: ignore[arg-type]
            "seen_feedback": list(parsed["feedback"]),  # type: ignore[arg-type]
            "seen_conflicts": list(parsed["conflicts"]),  # type: ignore[arg-type]
        }
    else:
        out, next_state = render_delta(rec, parsed, delta_header=delta_header)
        if out and len(out) >= len(full):
            out = full
        next_rec = {"cycle": cycle or str(rec.get("cycle") or ""), "target_tag": target_tag, **next_state}

    now_ts = dt.datetime.now(dt.timezone.utc).timestamp()
    next_rec["updated_at"] = now_ts
    store[session] = next_rec
    # Keep brief delta state compact: drop entries older than 24h and cap at 24 sessions.
    fresh = [
        (float(v.get("updated_at") or now_ts), k, v)
        for k, v in store.items()
        if isinstance(v, dict) and (now_ts - float(v.get("updated_at") or now_ts)) < 86400.0
    ]
    fresh.sort(key=lambda item: item[0], reverse=True)
    store = {k: v for _, k, v in fresh[:24]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".brief.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return out


def check_config(cwd: str | Path | None) -> tuple[bool, list[str]]:
    """Validate the inputs configured for a project's brief."""
    path = find_config(cwd if cwd is not None else Path.cwd())
    if path is None:
        return False, [f".agents/brief.json not found from {cwd or Path.cwd()}"]
    try:
        cfg = _load_config(path)
    except (OSError, ValueError) as error:
        return False, [f"{path}: {error}"]

    root = path.parent.parent
    issues = []
    if "checklist" in cfg:
        cl = cfg["checklist"]
        if not (isinstance(cl, str) or (isinstance(cl, list) and all(isinstance(x, str) for x in cl))):
            issues.append("checklist: expected string or list of strings")
    if "mode" in cfg:
        mode = cfg["mode"]
        if not isinstance(mode, str) or mode not in MODES:
            issues.append(f"mode: expected one of {', '.join(MODES)}")
    if "focus" in cfg:
        focus = cfg["focus"]
        if isinstance(focus, str):
            if not focus.strip():
                issues.append("focus: empty string")
        elif isinstance(focus, dict) and isinstance(focus.get("file"), str) and focus["file"].strip():
            f_path = Path(focus["file"]) if Path(focus["file"]).is_absolute() else root / focus["file"]
            prefix = str(focus.get("prefix") or "- 当前主攻：")
            if not f_path.is_file():
                issues.append(f"focus.file not found: {focus['file']}")
            elif not any(ln.strip().startswith(prefix) for ln in _read(f_path).splitlines()):
                issues.append(f"focus.prefix {prefix!r} not found in {focus['file']}")
        elif isinstance(focus, dict) and isinstance(focus.get("program"), str) and focus["program"].strip():
            prog_path = Path(focus["program"]) if Path(focus["program"]).is_absolute() else root / focus["program"]
            if not prog_path.is_file():
                issues.append(f"focus.program not found: {focus['program']}")
            else:
                try:
                    json.loads(prog_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    issues.append(f"focus.program invalid JSON ({focus['program']}): {exc}")
        else:
            issues.append("focus: expected non-empty string, {'file': '<path>', 'prefix': '...'}, or {'program': '<path>'}")
    for section in ("status", "decisions"):
        settings = cfg.get(section, {})
        if not isinstance(settings, dict):
            issues.append(f"{section}: expected a JSON object")
            continue
        if "file" not in settings:
            continue
        filename = settings["file"]
        if not isinstance(filename, str) or not filename.strip():
            issues.append(f"{section}.file: expected a path")
            continue
        source = root / filename
        try:
            text = source.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as error:
            issues.append(f"{section}.file {source}: {error}")
            continue
        if section == "status":
            start, end = settings.get("start"), settings.get("end")
            if not all(isinstance(marker, str) and marker for marker in (start, end)):
                issues.append("status.start and status.end must be non-empty markers")
            elif _status_block(text, start, end) is None:
                issues.append(f"{source}: missing STATUS markers in start/end order")
        elif next(_dated_decisions(text), None) is None:
            issues.append(f"{source}: no valid dated decision table row")

    paths = cfg.get("knowledge", [])
    if not isinstance(paths, list) or any(not isinstance(p, str) or not p.strip() for p in paths):
        issues.append("knowledge: expected a list of paths")
    else:
        knowledge = _knowledge()
        for filename in paths:
            source = root / filename
            if not source.is_file():
                issues.append(f"knowledge file not found: {source}")
                continue
            try:
                issues.extend(f"{source}: {issue}" for issue in knowledge.check(knowledge.load(source)))
            except (OSError, UnicodeError, SystemExit) as error:
                issues.append(str(error))

    if "notebook" in cfg and cfg["notebook"] is not False:
        nb = cfg["notebook"]
        if isinstance(nb, str) and nb.strip():
            nb_path = Path(nb.strip()) if Path(nb.strip()).is_absolute() else root / nb.strip()
            if not nb_path.is_file():
                issues.append(f"notebook file not found: {nb}")
        elif isinstance(nb, dict) and isinstance(nb.get("file"), str) and nb["file"].strip():
            nb_path = Path(nb["file"].strip()) if Path(nb["file"].strip()).is_absolute() else root / nb["file"].strip()
            if not nb_path.is_file():
                issues.append(f"notebook file not found: {nb['file']}")
        else:
            issues.append("notebook: expected non-empty path string, {'file': '<path>'}, or false")

    if "memory_dir" in cfg:
        directory = cfg["memory_dir"]
        if not isinstance(directory, str) or not directory.strip() or not (root / directory).is_dir():
            issues.append(f"memory_dir is not a directory: {directory}")
    return not issues, issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="validate the project's brief inputs")
    parser.add_argument("--cwd", dest="cwd_opt", type=Path, help="project directory to inspect or emit a brief for")
    parser.add_argument("--prompt", default="", help="current user prompt for knowledge/decision matching")
    parser.add_argument("--delta", action="store_true", help="emit only changes since the last call in the same cycle")
    parser.add_argument("--session", default="default", help="session key for --delta state tracking")
    parser.add_argument("--cycle", default="", help="compaction cycle identifier; changing it emits a fresh full brief")
    parser.add_argument("--state-file", type=Path, help="override state file path for --delta")
    parser.add_argument("cwd", nargs="?", type=Path, default=None)
    args = parser.parse_args(argv)
    target_cwd = args.cwd_opt or args.cwd or Path.cwd()
    if args.check:
        ok, issues = check_config(target_cwd)
        if ok:
            print(f"BRIEF CHECK OK ({find_config(target_cwd)})")
        else:
            print("BRIEF CHECK FAIL")
            for issue in issues:
                print(f"  - {issue}")
        return 0 if ok else 1
    if args.delta:
        out = build_delta(
            args.prompt,
            target_cwd,
            session=args.session,
            cycle=args.cycle,
            state_file=args.state_file,
        )
    else:
        out = build(args.prompt, target_cwd)
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
