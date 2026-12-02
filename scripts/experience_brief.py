"""Build a project-scoped, deterministic brief for the current user turn."""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import re
import runpy
import sys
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
_PLAN_NOTE_RE = re.compile(r"[；;][^；;]*(?:拟吸纳|待验证|计划).*$")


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


def find_config(cwd: str | Path | None) -> Path | None:
    if not cwd:
        return None
    directory = Path(cwd).resolve()
    for parent in (directory, *directory.parents):
        path = parent / ".agents" / "brief.json"
        if path.is_file():
            return path
    return None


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


def _knowledge_rows(paths: list[str], root: Path, prompt: str, *, project_name: str = "") -> list[str]:
    knowledge = _knowledge()
    pnorm = (project_name or root.name).strip()
    resolved_root = root.resolve()
    entries: list[dict] = []
    cross_entries: list[dict] = []
    for path in paths:
        reg_path = Path(path) if Path(path).is_absolute() else (root / path)
        try:
            loaded = knowledge.load(reg_path)
            is_shared = reg_path.stem == "跨项目" or not reg_path.resolve().is_relative_to(resolved_root)
        except (OSError, UnicodeError, SystemExit):
            continue  # The registry CLI raises SystemExit on malformed JSONL.
        for item in loaded:
            is_cross = is_shared or item.get("kind") == "asset"
            if is_cross and _is_self_source(str(item.get("source", "")), pnorm):
                continue
            cleaned = dict(item)
            if isinstance(cleaned.get("scope"), str):
                cleaned["_match_scope"] = _PLAN_NOTE_RE.sub("", cleaned["scope"])
            entries.append(cleaned)
            if is_cross and item.get("status") == "active":
                cross_entries.append(cleaned)

    # A whole Chinese run can reintroduce a discarded bigram when search tokenizes it.
    filtered = " ".join(token for token in sorted(knowledge._tokens(prompt))
                        if not (len(token) == 1 and token.isdigit())
                        and knowledge._tokens(token).isdisjoint(FILLER))
    search_pool = [
        {**e, "scope": e.get("_match_scope", e.get("scope", ""))} for e in entries
    ]
    by_id = {e["id"]: e for e in entries if "id" in e}
    hits = [(sc, by_id.get(e["id"], e)) for sc, e in knowledge.search(search_pool, filtered, limit=6)]
    if _CROSS_PROJECT_INTENT_RE.search(prompt or ""):
        seen_ids = {e["id"] for _, e in hits}
        for ce in cross_entries[:4]:
            if ce["id"] not in seen_ids:
                hits.append((1, ce))
                seen_ids.add(ce["id"])
    hits = hits[:6]
    hits.sort(key=lambda hit: hit[1]["kind"] != "dead_end")
    return [f"- {entry['id']}［{TYPES[entry['kind']]}］{entry['statement']}（{entry['scope']}）"
            for _, entry in hits]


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


def _fit(
    checklist: str,
    status: str,
    knowledge: list[str],
    decisions: list[str],
    feedback: list[str],
    sessions: list[str] | tuple[str, ...] = (),
    notebook: list[str] | tuple[str, ...] = (),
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

    def render() -> str:
        sections = [title, checklist]
        session_lines = [*conflict_lines, *normal_sessions]
        for label, lines in (
            ("STATUS 自动区", status.splitlines()),
            ("活跃并行会话（勿撞文件/GPU/Git）", session_lines),
            (notebook_label, notebook_lines),
            ("知识库（已有原语优先复用，与本轮相关的禁区不要重复）", knowledge),
            (decisions_label, decisions),
            ("过往反馈", feedback),
        ):
            if lines:
                sections.append("\n".join([label, *lines]))
        return "\n\n".join(filter(None, [*sections, reminder]))

    result = render()
    for lines in (feedback, decisions, knowledge, notebook_lines, normal_sessions):
        while len(result) > max_chars and lines:
            lines.pop()
            result = render()
    if len(result) > max_chars:
        # A project can supply more fixed text than the entire budget; preserve active conflict alerts within max_chars.
        conflict_section = "\n".join(["活跃并行会话（勿撞文件/GPU/Git）", *conflict_lines]) if conflict_lines else ""
        if len(conflict_section) > max_chars - len(title) - len(reminder) - 6:
            cap = max(0, max_chars - len(title) - len(reminder) - 6)
            conflict_section = conflict_section[:cap].rstrip()
        status_section = f"STATUS 自动区\n{status}" if status else ""
        room = max_chars - len(title) - len(reminder) - len(conflict_section) - 2 * (1 + bool(checklist) + bool(status) + bool(conflict_section))
        room = max(0, room)
        checklist = checklist[:room - min(len(status_section), room // 2)].rstrip()
        status_section = status_section[:max(0, room - len(checklist))].rstrip()
        result = "\n\n".join(filter(None, [title, checklist, status_section, conflict_section, reminder]))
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
    )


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
    parser.add_argument("--check", action="store_true", required=True, help="validate the project's brief inputs")
    parser.add_argument("cwd", nargs="?", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    ok, issues = check_config(args.cwd)
    if ok:
        print(f"BRIEF CHECK OK ({find_config(args.cwd)})")
    else:
        print("BRIEF CHECK FAIL")
        for issue in issues:
            print(f"  - {issue}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
