"""Build a project-scoped, deterministic brief for the current user turn."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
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
    "Delegate >20-line scripts/tests via dispatch_gpt.py; check paper parity before precision/sampling changes; "
    "report tensor ops, files, and metrics plainly without coined names or hype."
)
KNOWLEDGE_SCRIPT = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts/knowledge.py"
TYPES = {"dead_end": "禁区", "primitive": "原语", "asset": "跨项目资产", "practice": "最佳实践"}
_EN_TYPES = {"dead_end": "Dead End", "primitive": "Primitive", "asset": "Cross-Project Asset", "practice": "Best Practice"}
MODES = {
    "probe": "灵感探针（probe）｜用极简原生 PyTorch 快速验证一个关键假说",
    "paper": "专题成文（paper）｜把一个清晰发现写成可复现的论文",
    "program": "长期科学探索（program）｜围绕一个开放难题持续做理论与实验",
}
_EN_MODES = {
    "probe": "Probe (probe) | validate one hypothesis with minimal native PyTorch",
    "paper": "Paper (paper) | turn a clear finding into a reproducible manuscript",
    "program": "Research Program (program) | sustained theory and experiments on an open problem",
}
_DEFAULT_LABELS_ZH = {
    "status": "STATUS 自动区", "sessions": "活跃并行会话（勿撞文件/GPU/Git）",
    "knowledge": "知识库（已有原语优先复用，与本轮相关的禁区不要重复）",
    "decisions": "研究者的决定", "feedback": "过往反馈",
    "notebook": "Project Notebook (NOTEBOOK.md — reuse before coding; update in place)",
    "patches": "Project Patches (.agents/patches/)", "removed_tag": "[已移除]",
    "mode_prefix": "项目模式：", "focus_prefix": "当前焦点：", "focus_line_prefix": "- 当前主攻：",
}
_DEFAULT_LABELS_EN = {
    "status": "STATUS", "sessions": "Active Parallel Sessions",
    "knowledge": "Knowledge Base (reuse primitives; avoid dead ends)",
    "decisions": "Decisions", "feedback": "Prior Feedback",
    "notebook": _DEFAULT_LABELS_ZH["notebook"], "patches": _DEFAULT_LABELS_ZH["patches"],
    "removed_tag": "[removed]", "mode_prefix": "Project Mode: ",
    "focus_prefix": "Current Focus: ", "focus_line_prefix": "- Current Focus: ",
}
_DEFAULT_VAULT_ZH = {"kb_dir": "知识库", "data_dir": "_数据", "projects_file": "项目.json", "cross_project_stem": "跨项目"}
_DEFAULT_VAULT_EN = {"kb_dir": "knowledge", "data_dir": "_data", "projects_file": "projects.json", "cross_project_stem": "cross-project"}
FILLER = frozenset((
    "的 是 了 我 你 他 我们 你们 自己 这个 那个 一些 如何 怎么 可以 一下 问题 工作 提升 做吧 看看 希望 还有 需要 "
    "吸纳 贡献 整理 合并 补丁 修改 规则 路由 脚本 提示 提示词 论文 摘要 引言 正文 附录 审稿 润色 改稿 初稿 定稿 "
    "模型 实验 结果 方法 方案 对比 基线 数据 代码 训练 评测 测试 不能 不要 没有 已经 正在 准备 然后 继续 "
    "项目 卡片 阶段 主线 分支 提交 仓库 目录 文件 工作流 优化 对话 压缩 重点 在于 不用 直接 全部 处理 不错 好的 窗口 代理 工具 使用 利用 感知 "
    "默认 开启 关闭 支持 重新 打包 无缝 压缩包 启用"
).split())
_CROSS_PROJECT_INTENT_RE = re.compile(r"跨项目|他山之石|别的项目|其他项目|可迁移资产|cross[- ]project", re.I)
_RESEARCH_CODING_RE = re.compile(
    r"设计|开卡|立项|消融|基线|训练|开训|微调|评测|探针|算子|架构|模块|损失|正则|梯度|"
    r"发散|收敛|过拟合|欠训练|学习率|超参|实现|编写|重构|修复|排查|报错|异常|死锁|加速|显存|吞吐|"
    r"跑.{0,6}(?:实验|探针|基线|测试)|"
    r"\b(?:implement|refactor|fix|debug|train|training|eval|evaluate|ablation|baseline|"
    r"experiment|hypothesis|probe|kernel|triton|cuda|loss|gradient|optimizer|hyperparameter|"
    r"architecture|module|script|benchmark|latency|oom)\b|[A-Za-z0-9_/-]+\.(?:py|sh|cu|lean)\b",
    re.I,
)
_PROSE_OR_META_ONLY_RE = re.compile(
    r"(?:补进|写|改|润色|打磨|顺一下|翻译|排版|压页).{0,10}(?:论文|正文|摘要|引言|附录|审稿|三线表|公式)|提\s*pr\b", re.I
)
_PLAN_NOTE_RE = re.compile(r"[；;][^；;]*(?:拟吸纳|待验证|计划).*$")
SECTION_AGE_RE = re.compile(r"\|\s*(?:just now|\d+[mh] ago)\s*\|")
_KB_LINE_RE = re.compile(r"^- [A-Z]+-\d+\b")
_PATCHES_LABEL = _DEFAULT_LABELS_ZH["patches"]
_RDS_ROOT = Path(__file__).resolve().parents[1]
_MISMATCH_PREFIX_ZH, _MISMATCH_PREFIX_EN = "[工作区错位提示]", "[Workspace Mismatch]"
_IGNORED_PATH_PARTS = frozenset({
    ".gemini", ".claude", ".codex", ".config", ".cache", ".local", ".obsidian",
    "appdata", "antigravity", "brain", "private_refs", "知识库",
})
_DELIMITED_PATH_RE = re.compile(r"`([^`\r\n]{3,})`|\"([^\"\r\n]{3,})\"|'([^'\r\n]{3,})'")
_WIN_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9])(?:file:///)?([A-Za-z]:[\\/][^\s`\"'<>|*?，。；：！？、“”‘’（）【】《》()\[\]{},;]+)")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/])(?:file://)?(/(?:[^\s`\"'<>|*?，。；：！？、“”‘’（）【】《》()\[\]{},;/]+/)+"
    r"[^\s`\"'<>|*?，。；：！？、“”‘’（）【】《》()\[\]{},;/]*)"
)
_DECISION_PATH_NOISE_RE = re.compile(r"(?:(?<![A-Za-z0-9])/[A-Za-z]:/[^\s\"”'）)|]+|\b[A-Za-z]:[\\/][^\s\"”'）)|]+)")
_DECISION_SUPERSEDED_RE = re.compile(r"\[(?:已取代|已废止|superseded)\]", re.I)
_STATE_SECTION_KEYS = ("checklist", "status", "sessions", "notebook", "patches")
_PROTECTED_KB_TOP_K, _PROTECTED_KB_KINDS = 3, frozenset({"dead_end", "primitive", "asset"})
_KB_STATEMENT_LIMIT, _KB_SCOPE_LIMIT, _NOTEBOOK_TRIM_FLOOR = 92, 26, 200


def _is_explicit_en(prof: dict) -> bool:
    return isinstance(prof.get("locale"), str) and prof["locale"].strip().lower() == "en"


def _brief_labels() -> dict[str, object]:
    """Resolve brief section/mode/kind labels from profile with backward-compatible ZH defaults."""
    prof = rds_profile.load_profile()
    is_en = _is_explicit_en(prof)
    base: dict[str, object] = {**(_DEFAULT_LABELS_EN if is_en else _DEFAULT_LABELS_ZH), "modes": dict(_EN_MODES if is_en else MODES), "kb_types": dict(_EN_TYPES if is_en else TYPES), "is_en": is_en}
    nested = prof.get("brief_labels") if isinstance(prof.get("brief_labels"), dict) else {}
    label_keys = {"status", "sessions", "knowledge", "decisions", "feedback", "notebook", "patches"}
    for key in _DEFAULT_LABELS_ZH:
        val = nested.get(key) if isinstance(nested.get(key), str) and nested.get(key).strip() else prof.get(f"{key}_label" if key in label_keys else key)
        if isinstance(val, str) and val.strip():
            base[key] = val.strip()
    for mk in ("modes", "kb_types"):
        if isinstance(nested.get(mk), dict):
            base[mk] = {**base[mk], **{k: v.strip() for k, v in nested[mk].items() if isinstance(k, str) and isinstance(v, str) and v.strip()}}  # type: ignore[dict-item]
    return base


def _vault_layout() -> dict[str, str]:
    """Resolve Obsidian/Vault folder and registry filenames from profile with ZH defaults."""
    prof = rds_profile.load_profile()
    base = dict(_DEFAULT_VAULT_EN if _is_explicit_en(prof) else _DEFAULT_VAULT_ZH)
    nested = prof.get("vault_layout") if isinstance(prof.get("vault_layout"), dict) else {}
    for key, top_key in (("kb_dir", "vault_kb_dir"), ("data_dir", "vault_data_dir"), ("projects_file", "vault_projects_file"), ("cross_project_stem", "cross_project_stem")):
        val = nested.get(key) if isinstance(nested.get(key), str) and nested.get(key).strip() else prof.get(top_key)
        if isinstance(val, str) and val.strip():
            base[key] = val.strip()
    return base


def _resolve_rel(root: Path, raw: str) -> Path:
    p = Path(raw.strip())
    return p if p.is_absolute() else (root / p)


def _is_within(cand: Path, ancestor: Path) -> bool:
    try:
        res = ancestor.resolve()
        return cand == res or cand.is_relative_to(res)
    except OSError:
        return False


@cache
def _knowledge():
    spec = importlib.util.spec_from_file_location("brief_knowledge", KNOWLEDGE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sibling(mod_name: str, attr: str):
    if __package__:
        return getattr(__import__(f"{__package__}.{mod_name}", fromlist=[attr]), attr)
    return getattr(__import__(mod_name, fromlist=[attr]), attr)


@cache
def _automated() -> re.Pattern[str]:
    return _sibling("skill_router", "AUTOMATED")


@cache
def _sessions_brief():
    return _sibling("sessions", "brief_lines")


def _session_rows(root: Path) -> list[str]:
    try:
        return _sessions_brief()(root)
    except (ImportError, OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        return [f"- ⚠ Session check error ({type(exc).__name__}): {' '.join(str(exc).split())[:120]}"]


def _find_registered_config(directory: Path) -> Path | None:
    vault_raw = rds_profile.profile_str("vault", "").strip()
    if not vault_raw:
        return None
    vault_root, lay = Path(vault_raw).expanduser(), _vault_layout()
    reg_path = next((p for p in (vault_root / d["kb_dir"] / d["data_dir"] / d["projects_file"] for d in (lay, _DEFAULT_VAULT_ZH, _DEFAULT_VAULT_EN)) if p.is_file()), None)
    if reg_path is None:
        return None
    try:
        projects = json.loads(reg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(projects, dict):
        return None
    best_depth, best_brief = -1, None
    for entry in projects.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("root"), str) or not entry["root"].strip():
            continue
        root_p = _resolve_rel(vault_root, entry["root"])
        brief_p = root_p / ".agents" / "brief.json"
        if not brief_p.is_file():
            continue
        for cand in (root_p, *(_resolve_rel(vault_root, s) for s in (entry.get("sources") or []) if isinstance(s, str) and s.strip())):
            if _is_within(directory, cand):
                depth = len(cand.resolve().parts)
                if depth > best_depth:
                    best_depth, best_brief = depth, brief_p.resolve()
    return best_brief


def find_config(cwd: str | Path | None) -> Path | None:
    if not cwd:
        return None
    directory = Path(cwd).resolve()
    found = next((p / ".agents" / "brief.json" for p in (directory, *directory.parents) if (p / ".agents" / "brief.json").is_file()), None)
    return found or _find_registered_config(directory)


def _resolve_existing_prompt_path(raw: str) -> Path | None:
    s = raw.strip()
    if s.lower().startswith("file://"):
        s = s[8:] if (s.lower().startswith("file:///") and len(s) > 9 and s[9] == ":") else s[7:]
    s = s.rstrip(".,;:!?)]}") if len(s) > 3 else s
    if os.name == "nt":
        if s.startswith("/"):
            wsl, win_uri = re.match(r"^/mnt/([A-Za-z])/(.*)$", s), re.match(r"^/([A-Za-z]:[\\/].*)$", s)
            s = f"{wsl.group(1).upper()}:/{wsl.group(2)}" if wsl else (win_uri.group(1) if win_uri else "")
        if not re.match(r"^[A-Za-z]:[\\/]", s):
            return None
    elif not s.startswith("/") or s.startswith("//") or len(Path(s).parts) < 3:
        return None
    for cand_s in (s, re.sub(r"[\u4e00-\u9fff]+$", "", s)):
        if cand_s and not (os.name == "nt" and len(cand_s) <= 3):
            try:
                if (p := Path(cand_s)).exists():
                    return p.resolve()
            except OSError:
                continue
    return None


def _pytest_sandbox_root(path: Path) -> Path | None:
    return next((Path(*path.parts[: idx + 2]) for idx, p in enumerate(path.parts) if p.startswith("pytest-") and idx + 1 < len(path.parts)), None)


def _is_ignored_foreign_path(cand: Path, cwd_root: Path) -> bool:
    if _is_within(cand, cwd_root) or _is_within(cand, _RDS_ROOT):
        return True
    prof_path = rds_profile.resolve_profile_path()
    if prof_path is not None and (_is_within(cand, prof_path) or (_is_within(cand, prof_path.parent) and not _is_within(cwd_root, prof_path.parent))):
        return True
    vault_raw = rds_profile.profile_str("vault", "").strip()
    if vault_raw and _is_within(cand, Path(vault_raw).expanduser()):
        return True
    try:
        common: Path | None = Path(os.path.commonpath([str(cand), str(cwd_root)]))
    except ValueError:
        common = None
    pytest_root = _pytest_sandbox_root(cand)
    if pytest_root is not None and cand != pytest_root and cand.is_relative_to(pytest_root):
        rel_parts = cand.relative_to(pytest_root).parts
    elif common is not None and len(common.parts) > 1:
        rel_parts = cand.relative_to(common).parts
    else:
        if any(_is_within(cand, td) and not _is_within(cwd_root, td) for td in (Path(tempfile.gettempdir()), Path("/tmp"), Path("/var/tmp"), Path("/private/tmp"))):
            return True
        try:
            home = Path.home().resolve()
            if cand.is_relative_to(home) and not cwd_root.is_relative_to(home) and cand.relative_to(home).parts[0].startswith("."):
                return True
        except (OSError, IndexError):
            pass
        rel_parts = cand.parts[1:]
    if rel_parts and rel_parts[0].lower() in {"temp", "tmp"}:
        return True
    for idx, part in enumerate(rel_parts):
        low = part.lower()
        if low in _IGNORED_PATH_PARTS or (part.startswith(".") and low not in {".git", ".agents"}):
            return True
        if low == ".agents":
            if idx == 0 or (idx + 1 < len(rel_parts) and rel_parts[idx + 1].lower() == "skills"):
                return True
            anc = next((p for p in (cand, *cand.parents) if p.name.lower() == ".agents"), None)
            if anc is None or not (anc / "brief.json").is_file():
                return True
    return False


def _walk_up_project_root(cand: Path, cwd_root: Path) -> Path | None:
    start = cand if cand.is_dir() else cand.parent
    stop_dirs: set[Path] = {Path(start.anchor)}
    for sp in (Path.home(), Path(tempfile.gettempdir())):
        try:
            stop_dirs.add(sp.resolve())
        except OSError:
            pass
    for extra in (lambda: Path(os.path.commonpath([str(start), str(cwd_root)])), lambda: _pytest_sandbox_root(start)):
        try:
            if (r := extra()) is not None:
                stop_dirs.update((r, *r.parents))
        except ValueError:
            pass
    chain, cur = [], start
    while cur not in stop_dirs and cur.parent != cur:
        if not cur.name.startswith("."):
            chain.append(cur)
        cur = cur.parent
    found = next((d for d in chain if (d / ".agents" / "brief.json").is_file() or (d / ".git").exists()), None)
    found = found or next((d for d in chain if (d / "pyproject.toml").is_file() or (d / "src").is_dir()), None)
    if found is not None:
        return found
    reg_brief = _find_registered_config(start)
    return reg_brief.parent.parent.resolve() if reg_brief is not None else None


def detect_foreign_project_root(prompt: str, cwd_project_root: Path) -> Path | None:
    """Return a single distinct existing foreign project root targeted by prompt, else None."""
    text = prompt or ""
    if not text:
        return None
    raw_tokens = [
        span for m in _DELIMITED_PATH_RE.finditer(text)
        if (span := (m.group(1) or m.group(2) or m.group(3) or "").strip())
        and (re.match(r"^(?:file:///)?[A-Za-z]:[\\/]", span) or re.match(r"^(?:file://)?/[^/\s]+/", span))
    ]
    raw_tokens.extend(m.group(1) for m in _WIN_ABS_PATH_RE.finditer(text))
    raw_tokens.extend(m.group(1) for m in _POSIX_ABS_PATH_RE.finditer(text))
    if not raw_tokens:
        return None
    try:
        cwd_root = Path(cwd_project_root).resolve()
    except OSError:
        return None
    cwd_cfg = find_config(cwd_root)
    foreign_roots: set[Path] = set()
    for raw in dict.fromkeys(raw_tokens):
        resolved = _resolve_existing_prompt_path(raw)
        if resolved is None or _is_ignored_foreign_path(resolved, cwd_root):
            continue
        proj_root = _walk_up_project_root(resolved, cwd_root)
        if proj_root is None or proj_root == cwd_root or proj_root.is_relative_to(cwd_root):
            continue
        if cwd_cfg is not None and find_config(proj_root) == cwd_cfg:
            continue
        foreign_roots.add(proj_root)
    return next(iter(foreign_roots)) if len(foreign_roots) == 1 else None


def _format_workspace_mismatch(cwd_project_root: Path, foreign_root: Path) -> str:
    if rds_profile.profile_str("locale", "en").strip().lower() == "zh":
        return f"{_MISMATCH_PREFIX_ZH} 当前窗口目录为 {cwd_project_root.name}，但任务指向 {foreign_root}；已停注 {cwd_project_root.name} 台账（建议后续在 {foreign_root} 打开独立窗口）。"
    return f"{_MISMATCH_PREFIX_EN} Current workspace is {cwd_project_root.name}, but prompt targets {foreign_root}; suppressed {cwd_project_root.name} ledger (open {foreign_root} in its own window)."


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
    block = _status_block(_read(root / cfg["file"]), cfg["start"], cfg["end"]) if all(cfg.get(k) for k in ("file", "start", "end")) else None
    return "\n".join(ln for ln in block.splitlines()[1:] if ln.startswith("- ")) if block is not None else ""


def _is_self_source(source: str, project_name: str) -> bool:
    src, proj = (source or "").strip().lower(), (project_name or "").strip().lower()
    return bool(src and proj and (src == proj or src.startswith((f"{proj}/", f"{proj}_"))))


def _is_research_coding_prompt(prompt: str) -> bool:
    return bool((t := (prompt or "").strip()) and not _PROSE_OR_META_ONLY_RE.search(t) and _RESEARCH_CODING_RE.search(t))


def _format_kb_entry(entry: dict, labels: dict[str, object] | None = None) -> str:
    lbls = labels if labels is not None else _brief_labels()
    kind_lbl = lbls["kb_types"].get(entry["kind"], str(entry["kind"]))  # type: ignore[union-attr]
    stmt, scope = _clip_decision(str(entry.get("statement", "")), _KB_STATEMENT_LIMIT), _clip_decision(str(entry.get("_orig_scope", entry.get("scope", ""))), _KB_SCOPE_LIMIT)
    return f"- {entry['id']} [{kind_lbl}] {stmt} ({scope})" if lbls.get("is_en") else f"- {entry['id']}［{kind_lbl}］{stmt}（{scope}）"


def _knowledge_rows(
    paths: list[str], root: Path, prompt: str, *,
    project_name: str = "", cross_only: bool = False, extra_self_names: tuple[str, ...] = (),
) -> list[str]:
    if not paths:
        return []
    knowledge, labels = _knowledge(), _brief_labels()
    cross_stems = {_vault_layout()["cross_project_stem"].lower(), "跨项目", "cross-project", "cross_project"}
    pnorm, resolved_root = (project_name or root.name).strip(), root.resolve()
    resolved_regs, own_entries, cross_entries = [], [], []
    for idx_file, path in enumerate(paths):
        if not isinstance(path, str) or not path.strip():
            continue
        reg_path = _resolve_rel(root, path)
        resolved_regs.append(reg_path)
        try:
            loaded = knowledge.load(reg_path)
            is_own = reg_path.stem.lower() not in cross_stems and (
                reg_path.resolve().is_relative_to(resolved_root)
                or any(_is_self_source(reg_path.stem, n) for n in (pnorm, *extra_self_names))
            )
        except (OSError, UnicodeError, SystemExit):
            continue
        for idx_item, item in enumerate(loaded):
            is_self = any(_is_self_source(str(item.get("source", "")), n) for n in (pnorm, *extra_self_names))
            if not is_own and is_self:
                continue
            is_cross = (not is_own) or (item.get("kind") == "asset" and not is_self)
            if cross_only and (not is_cross or is_self):
                continue
            cleaned = {**item, "_brief_key": f"{idx_file}:{idx_item}:{item.get('id', '')}", "_is_cross": is_cross}
            if isinstance(cleaned.get("scope"), str):
                cleaned["_orig_scope"], cleaned["scope"] = cleaned["scope"], _PLAN_NOTE_RE.sub("", cleaned["scope"])
            if not is_cross:
                own_entries.append(cleaned)
            elif item.get("status") == "active":
                cross_entries.append(cleaned)

    filtered = " ".join(t for t in sorted(knowledge._tokens(prompt)) if not (len(t) == 1 and t.isdigit()) and knowledge._tokens(t).isdisjoint(FILLER))
    syn_groups = knowledge.load_synonym_groups([*resolved_regs, root / ".agents"]) if hasattr(knowledge, "load_synonym_groups") else None
    kw = {"synonym_groups": syn_groups} if syn_groups is not None else {}
    own_hits = knowledge.search(own_entries, filtered, limit=6, **kw) if filtered else []
    raw_cross_hits = knowledge.search(cross_entries, filtered, limit=6, **kw) if filtered else []
    q_toks = knowledge._tokens(filtered) if filtered else set()
    ascii_toks = {t for t in q_toks if re.fullmatch(r"[a-z][a-z0-9_.-]+", t) and len(t) >= 3}
    qualified_cross = [
        (sc, ce) for sc, ce in raw_cross_hits
        if sc >= 3
        or bool(q_toks & knowledge._tokens(" ".join(ce.get("tags", []))))
        or bool(ascii_toks & (knowledge._tokens(f"{ce.get('statement', '')} {ce.get('scope', '')}") | knowledge._tokens(" ".join(ce.get("tags", [])))))
    ]
    hits = sorted([*own_hits, *qualified_cross], key=lambda h: (-h[0], h[1].get("kind") != "dead_end", bool(h[1].get("_is_cross")), h[1].get("id", "")))[:6]
    if qualified_cross and len(hits) == 6 and not any(h[1].get("_is_cross") for h in hits) and qualified_cross[0][0] >= hits[-1][0]:
        hits[-1] = qualified_cross[0]
    if _CROSS_PROJECT_INTENT_RE.search(prompt or ""):
        seen_keys = {e["_brief_key"] for _, e in hits}
        hits.extend((1, ce) for ce in cross_entries[:4] if ce["_brief_key"] not in seen_keys and not seen_keys.add(ce["_brief_key"]))
    hits = hits[:4]
    if hits:
        ranked = sorted(hits, key=lambda h: (h[1].get("kind") not in _PROTECTED_KB_KINDS, -h[0], h[1].get("kind") != "dead_end", h[1].get("id", "")))
        top_k = sorted(ranked[:_PROTECTED_KB_TOP_K], key=lambda h: (h[1].get("kind") != "dead_end", -h[0], h[1].get("id", "")))
        return [_format_kb_entry(entry, labels) for _, entry in [*top_k, *ranked[_PROTECTED_KB_TOP_K:]]]
    if not cross_only and resolved_regs and _is_research_coding_prompt(prompt):
        picked = list(reversed([e for e in own_entries if e.get("status") == "active" and e.get("kind") == "dead_end"][-2:]))
        reg_s, kn_s = resolved_regs[0].as_posix(), KNOWLEDGE_SCRIPT.as_posix()
        ptr = f'- Query/Ingest: python "{kn_s}" search "{reg_s}" -q "<query>" (ingest-markdown on close)' if labels.get("is_en") else f'- 检索/入库：python "{kn_s}" search "{reg_s}" -q "<关键词>"（结卡用 ingest-markdown）'
        return [*(_format_kb_entry(e, labels) for e in picked), ptr]
    return []


def _dated_decisions(text: str):
    date_col, decision_col = 0, 1
    quote_col = rds_profile.profile_str("decision_quote_col", "研究者原话").lower()
    meaning_cols = ("含义", "决定", quote_col, "研究者原话", "meaning", "decision", "summary", "quote")
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        low_cells = [c.lower() for c in cells]
        if "日期" in cells or "date" in low_cells:
            date_col = cells.index("日期") if "日期" in cells else low_cells.index("date")
            decision_col = next((low_cells.index(lbl) for lbl in meaning_cols if lbl in low_cells), 1)
            continue
        if len(cells) <= max(date_col, decision_col):
            continue
        date, decision = cells[date_col], cells[decision_col]
        if not re.match(r"\d{4}-\d{2}-\d{2}\b", date) or not decision or _DECISION_SUPERSEDED_RE.search(line):
            continue
        try:
            dt.date.fromisoformat(date[:10])
        except ValueError:
            continue
        yield date, decision.replace(r"\|", "|"), _DECISION_PATH_NOISE_RE.sub(" ", " ".join(c for i, c in enumerate(cells) if i != date_col))


def _clip_decision(text: str, limit: int = 160) -> str:
    clean = text.strip()
    if len(clean) <= limit:
        return clean
    window, best = clean[: limit - 1], -1
    for sep in ("；", "。", "！", "？", "; ", ". ", "，", ", ", " "):
        pos = window.rfind(sep, limit // 2)
        if pos > best:
            best = pos + (len(sep) if sep.strip() else 0)
    return f"{window[:best].rstrip('，,；; ')}…" if best > 0 else clean[:limit]


def _decision_rows(cfg: dict, root: Path, query: set[str]) -> list[str]:
    if not cfg.get("file"):
        return []
    tokenize = _knowledge()._tokens
    rows = [(d, dec, len(query & tokenize(t))) for d, dec, t in _dated_decisions(_read(root / cfg["file"]))]
    rows.reverse()
    rows.sort(key=lambda r: r[0][:10], reverse=True)
    unique: dict[tuple[str, str], int] = {}
    for d, dec, sc in rows:
        unique[(d, dec)] = max(unique.get((d, dec), 0), sc)
    recent = list(unique)[: max(0, cfg.get("recent", 0))]
    related = sorted((k for k, sc in unique.items() if sc and k not in recent), key=unique.__getitem__, reverse=True)[: max(0, cfg.get("match", 0))]
    return [f"- {d[:160]}｜{_clip_decision(dec)}" for d, dec in recent + related]


def _feedback_rows(directory: Path, query: set[str]) -> list[str]:
    tokenize = _knowledge()._tokens
    hits = []
    for path in sorted(directory.glob("*.md")):
        text = _read(path)
        front = re.match(r"---[^\S\n]*\n(.*?)^---[^\S\n]*(?:\n|$)", text, re.M | re.S)
        if not front:
            continue
        f = {k: v.strip().strip("\"'") for k, v in re.findall(r"^ *([\w-]+):[^\S\n]*([^\n]+)", front[1], re.M)}
        if f.get("type") != "feedback" or f.get("superseded", "").lower() in {"true", "yes", "1"} or f.get("status", "").lower() in {"superseded", "archived", "obsolete"}:
            continue
        if f.get("name") and f.get("description"):
            sc = len(query & tokenize(f"{f['description']}\n{text[front.end():]}"))
            if sc:
                hits.append((sc, f"- {f['name']}｜{f['description']}"))
    hits.sort(key=lambda h: -h[0])
    return [line for _, line in hits[:3]]


def _notebook_path(nb: object, root: Path) -> tuple[Path | None, int]:
    if nb is False:
        return None, 380
    max_nb = int(nb["max_chars"]) if isinstance(nb, dict) and isinstance(nb.get("max_chars"), int) and nb["max_chars"] > 0 else 380
    rel = str(nb.get("file") or "NOTEBOOK.md").strip() if isinstance(nb, dict) else (nb.strip() if isinstance(nb, str) and nb.strip() else "NOTEBOOK.md")
    return _resolve_rel(root, rel), max_nb


def _notebook_rows(cfg: dict, root: Path) -> list[str]:
    source, max_nb = _notebook_path(cfg.get("notebook"), root)
    if source is None or not source.is_file():
        return []
    out: list[str] = []
    used = 0
    for line in re.sub(r"<!--.*?-->", "", _read(source), flags=re.S).splitlines():
        s = line.strip()
        if not s or (s.startswith("# ") and not s.startswith("## ")):
            continue
        s = f"[{s[3:].strip()}]" if s.startswith("## ") else s
        if used + len(s) + 1 > max_nb:
            break
        out.append(s)
        used += len(s) + 1
    while out and out[-1].startswith("[") and out[-1].endswith("]"):
        out.pop()
    return out


def _patch_rows(root: Path) -> list[str]:
    patch_dir = root / ".agents" / "patches"
    if not patch_dir.is_dir():
        return []
    try:
        names = sorted(p.name for p in patch_dir.iterdir() if p.is_file() and not p.name.startswith(".") and p.name.lower() != "readme.md")
    except OSError:
        return []
    return [f"- {', '.join(names[:8])}{f' (+{len(names) - 8})' if len(names) > 8 else ''}"] if names else []


def _fit(
    checklist: str, status: str, knowledge: list[str], decisions: list[str], feedback: list[str],
    sessions: list[str] | tuple[str, ...] = (), notebook: list[str] | tuple[str, ...] = (),
    patches: list[str] | tuple[str, ...] = (), *, prefix_warning: str = "",
) -> str:
    max_chars = rds_profile.profile_int("max_chars", MAX_CHARS)
    title = rds_profile.profile_str("title", TITLE)
    reminder = rds_profile.profile_str("brief_reminder", rds_profile.profile_str("reminder", REMINDER, allow_empty=True), allow_empty=True)
    labels = _brief_labels()
    status_lbl, sessions_lbl = str(labels["status"]), str(labels["sessions"])
    conflict_lines = [ln for ln in sessions if "⚠ CONFLICT:" in ln]
    normal_sessions = [ln for ln in sessions if "⚠ CONFLICT:" not in ln]
    notebook_lines, patch_lines = list(notebook), list(patches)

    def render() -> str:
        secs = [prefix_warning, title, checklist]
        for lbl, lns in (
            (status_lbl, status.splitlines()), (sessions_lbl, [*conflict_lines, *normal_sessions]),
            (str(labels["notebook"]), notebook_lines), (str(labels["patches"]), patch_lines),
            (str(labels["knowledge"]), knowledge), (str(labels["decisions"]), decisions), (str(labels["feedback"]), feedback),
        ):
            if lns:
                secs.append("\n".join([lbl, *lns]))
        return "\n\n".join(filter(None, [*secs, reminder]))

    def _clean_nb() -> None:
        while notebook_lines and notebook_lines[-1].startswith("[") and notebook_lines[-1].endswith("]"):
            notebook_lines.pop()

    protected_kb = min(_PROTECTED_KB_TOP_K, len(knowledge))
    result = render()
    for target, floor in ((feedback, 0), (decisions, 0), (knowledge, protected_kb), (patch_lines, 0)):
        while len(result) > max_chars and len(target) > floor:
            target.pop()
            result = render()
    while len(result) > max_chars and notebook_lines and sum(len(x) + 1 for x in notebook_lines) > _NOTEBOOK_TRIM_FLOOR:
        rem = sum(len(x) + 1 for x in notebook_lines[:-1])
        if rem >= _NOTEBOOK_TRIM_FLOOR:
            notebook_lines.pop()
            _clean_nb()
        else:
            clipped = _clip_decision(notebook_lines[-1], max(40, _NOTEBOOK_TRIM_FLOOR - rem))
            if len(clipped) >= len(notebook_lines[-1]):
                break
            notebook_lines[-1] = clipped
        result = render()
    for target, is_nb in ((normal_sessions, False), (notebook_lines, True), (knowledge, False)):
        while len(result) > max_chars and target:
            target.pop()
            if is_nb:
                _clean_nb()
            result = render()
    if len(result) > max_chars:
        warn_len = (len(prefix_warning) + 2) if prefix_warning else 0
        c_sec = "\n".join([sessions_lbl, *conflict_lines]) if conflict_lines else ""
        cap = max(0, max_chars - warn_len - len(title) - len(reminder) - 6)
        c_sec = c_sec[:cap].rstrip() if len(c_sec) > cap else c_sec
        s_sec = f"{status_lbl}\n{status}" if status else ""
        room = max(0, max_chars - warn_len - len(title) - len(reminder) - len(c_sec) - 2 * (1 + bool(checklist) + bool(status) + bool(c_sec)))
        checklist = checklist[: room - min(len(s_sec), room // 2)].rstrip()
        s_sec = s_sec[: max(0, room - len(checklist))].rstrip()
        result = "\n\n".join(filter(None, [prefix_warning, title, checklist, s_sec, c_sec, reminder]))
    return result


def _focus(cfg: dict, root: Path, labels: dict[str, object]) -> str:
    focus = cfg.get("focus")
    if isinstance(focus, str):
        return focus.strip()
    if isinstance(focus, dict):
        if isinstance(focus.get("file"), str) and focus["file"].strip():
            prefix = str(focus.get("prefix") or labels["focus_line_prefix"])
            return next((s[len(prefix):].strip() for ln in _read(_resolve_rel(root, focus["file"])).splitlines() if (s := ln.strip()).startswith(prefix)), "")
        if isinstance(focus.get("program"), str) and focus["program"].strip():
            try:
                pf = json.loads(_resolve_rel(root, focus["program"]).read_text(encoding="utf-8")).get("focus")
            except (OSError, ValueError):
                return ""
            return pf.strip() if isinstance(pf, str) else (pf["note"].strip() if isinstance(pf, dict) and isinstance(pf.get("note"), str) else "")
    return ""


def _render_configured_brief(cfg: dict, root: Path, prompt: str, *, prefix_warning: str = "") -> str:
    query, labels = _knowledge()._tokens(prompt), _brief_labels()
    modes_map: dict[str, str] = labels["modes"]  # type: ignore[assignment]
    raw_cl = cfg.get("checklist", "")
    checklist = "\n".join(x.strip() for x in raw_cl if isinstance(x, str) and x.strip()) if isinstance(raw_cl, list) else (raw_cl.strip() if isinstance(raw_cl, str) else "")
    head = [f"{labels['mode_prefix']}{modes_map[cfg['mode']]}" for _ in (0,) if isinstance(cfg.get("mode"), str) and cfg["mode"] in modes_map]
    if f_txt := _focus(cfg, root, labels):
        head.append(f"{labels['focus_prefix']}{f_txt}")
    if head:
        checklist = "\n".join([*head, checklist]).strip()
    proj_name = str(cfg.get("project") or root.name).strip()
    memory_dir = cfg.get("memory_dir")
    status_txt = _status(cfg.get("status", {}), root)
    try:
        import rds_status as _rds_st
        if extra_lines := _rds_st.brief_status_lines(root, cfg, prompt=prompt):
            status_txt = "\n".join(x for x in (status_txt, *extra_lines) if x)
    except Exception:
        pass
    return _fit(
        checklist, status_txt,
        _knowledge_rows(cfg.get("knowledge", []), root, prompt, project_name=proj_name),
        _decision_rows(cfg.get("decisions", {}), root, query),
        _feedback_rows(root / memory_dir, query) if memory_dir else [],
        _session_rows(root), _notebook_rows(cfg, root), _patch_rows(root), prefix_warning=prefix_warning,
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
        f_cfg_path = foreign_root / ".agents" / "brief.json"
        f_cfg_path = f_cfg_path if f_cfg_path.is_file() else _find_registered_config(foreign_root)
        if f_cfg_path is not None:
            try:
                return _render_configured_brief(_load_config(f_cfg_path), f_cfg_path.parent.parent, prompt, prefix_warning=warning)
            except (OSError, ValueError):
                pass
        cwd_proj = str(cfg.get("project") or root.name).strip()
        cross_kb = _knowledge_rows(cfg.get("knowledge", []), root, prompt, project_name=foreign_root.name, cross_only=True, extra_self_names=(cwd_proj, root.name))
        if not cross_kb:
            return warning
        max_chars, kb_hdr = rds_profile.profile_int("max_chars", MAX_CHARS), str(_brief_labels()["knowledge"])
        combined = f"{warning}\n\n" + "\n".join([kb_hdr, *cross_kb])
        while len(combined) > max_chars and cross_kb:
            cross_kb.pop()
            combined = f"{warning}\n\n" + "\n".join([kb_hdr, *cross_kb]) if cross_kb else warning
        return combined
    return _render_configured_brief(cfg, root, prompt)


def brief_target_tag(brief_text: str) -> str:
    first_ln = brief_text.splitlines()[0] if brief_text else ""
    return first_ln if first_ln.startswith((_MISMATCH_PREFIX_ZH, _MISMATCH_PREFIX_EN)) else "local"


def parse_sections(brief_text: str) -> dict[str, object]:
    """Parse a rendered brief into state-driven sections and query-driven item lists."""
    title = rds_profile.profile_str("title", TITLE)
    reminder = rds_profile.profile_str("brief_reminder", rds_profile.profile_str("reminder", REMINDER, allow_empty=True), allow_empty=True)
    bl = _brief_labels()
    labels: dict[str, str] = {"checklist": "", **{k: str(bl[k]) for k in ("status", "sessions", "notebook", "patches", "decisions", "feedback")}}
    sections: dict[str, list[str]] = {k: [] for k in _STATE_SECTION_KEYS}
    kb, decisions, feedback, conflicts = [], [], [], []
    if not brief_text.strip():
        return {"sections": sections, "labels": labels, "kb": kb, "decisions": decisions, "feedback": feedback, "conflicts": conflicts}
    hsets = {k: {labels[k], _DEFAULT_LABELS_ZH[k], _DEFAULT_LABELS_EN[k]} for k in ("status", "sessions", "patches", "decisions", "feedback")}
    hsets["decisions"].add("相关历史决定")
    kb_h = str(bl["knowledge"])
    blocks = [b for b in brief_text.split("\n\n") if b.strip()]
    for idx, block in enumerate(blocks):
        lines = block.splitlines()
        if not lines:
            continue
        first = lines[0]
        if (idx in (0, 1) and len(lines) == 1 and first in (title, TITLE)) or (idx == len(blocks) - 1 and reminder and block.strip() == reminder.strip()):
            continue
        if first in hsets["status"]:
            labels["status"], sections["status"] = first, lines[1:]
        elif first in hsets["sessions"]:
            labels["sessions"], sections["sessions"] = first, []
            for ln in lines[1:]:
                (conflicts if "⚠ CONFLICT:" in ln else sections["sessions"]).append(ln if "⚠ CONFLICT:" in ln else SECTION_AGE_RE.sub("| <age> |", ln))
        elif first == labels["notebook"] or first.startswith(("Project Notebook", "AI 记事本")):
            labels["notebook"], sections["notebook"] = first, lines[1:]
        elif first in hsets["patches"]:
            labels["patches"], sections["patches"] = first, lines[1:]
        elif first == kb_h or first.startswith(("知识库（", "Knowledge Base")):
            kb.extend(ln for ln in lines[1:] if _KB_LINE_RE.match(ln))
        elif first in hsets["decisions"] or first.endswith("的决定"):
            labels["decisions"] = first
            decisions.extend(lines[1:])
        elif first in hsets["feedback"]:
            labels["feedback"] = first
            feedback.extend(lines[1:])
        else:
            sections["checklist"].extend(lines)
    return {"sections": sections, "labels": labels, "kb": kb, "decisions": decisions, "feedback": feedback, "conflicts": conflicts}


def extract_brief_fingerprint(parsed: dict[str, object]) -> tuple[str, list[str], list[str]]:
    """Single-source static digest, KB lines, and conflict lines from a parsed brief."""
    sections: dict[str, list[str]] = parsed["sections"]  # type: ignore[assignment]
    parts = ["\n".join(sections[k]) for k in _STATE_SECTION_KEYS if sections.get(k)]
    return hashlib.sha256("\n\n".join(parts).encode("utf-8")).hexdigest()[:16], list(parsed["kb"]), list(parsed["conflicts"])  # type: ignore[arg-type]


def _notebook_diff_lines(prev_lines: list[str], curr_lines: list[str]) -> list[str]:
    prev_set, out, cur_head, emitted = set(prev_lines), [], "", ""
    for ln in curr_lines:
        if ln.startswith("[") and ln.endswith("]"):
            cur_head = ln
        elif ln not in prev_set:
            if cur_head and cur_head != emitted:
                out.append(cur_head)
                emitted = cur_head
            out.append(ln)
    return out


def diff_sections(prev: dict[str, list[str]], curr: dict[str, list[str]], *, labels: dict[str, str]) -> list[str]:
    """Return compact per-section line diffs for state-driven sections only."""
    removed_tag, blocks = str(_brief_labels()["removed_tag"]), []
    for key in _STATE_SECTION_KEYS:
        p_lns, c_lns = list(prev.get(key) or []), list(curr.get(key) or [])
        if p_lns == c_lns:
            continue
        p_set, c_set = set(p_lns), set(c_lns)
        added = _notebook_diff_lines(p_lns, c_lns) if key == "notebook" else [ln for ln in c_lns if ln not in p_set]
        changed = added or [f"- {removed_tag} {ln.lstrip('- ').strip()}" for ln in p_lns if ln not in c_set and not (key == "notebook" and ln.startswith("[") and ln.endswith("]"))][:4]
        if changed:
            blocks.append("\n".join([labels[key], *changed]) if labels.get(key) else "\n".join(changed))
    return blocks


def render_delta(
    prev_state: dict[str, object], curr_parsed: dict[str, object], *,
    delta_header: str | None = None, is_short_ack: bool = False, max_chars: int | None = None,
) -> tuple[str, dict[str, object]]:
    """Compute a compaction-cycle structural delta and updated tracking state."""
    hdr = delta_header if delta_header is not None else rds_profile.profile_str("delta_header", "[Context Delta]")
    budget = max_chars if max_chars is not None else rds_profile.profile_int("max_chars", MAX_CHARS)
    prev_secs = prev_state.get("sections") if isinstance(prev_state.get("sections"), dict) else {}
    curr_secs, labels = curr_parsed["sections"], curr_parsed["labels"]  # type: ignore[index]
    kb_lns, decs, confs = list(curr_parsed["kb"]), list(curr_parsed["decisions"]), list(curr_parsed["conflicts"])  # type: ignore[arg-type]
    seen_kb, seen_dec, seen_conf = list(prev_state.get("seen_kb") or []), list(prev_state.get("seen_decisions") or []), list(prev_state.get("seen_conflicts") or [])
    _dd = lambda ln: (m.group(1) if (m := re.match(r"^- (\d{4}-\d{2}-\d{2})\b", ln)) else "")
    max_date = max((_dd(ln) for ln in seen_dec), default="")
    sec_blocks = diff_sections(prev_secs, curr_secs, labels=labels)  # type: ignore[arg-type]
    new_dec = [ln for ln in decs if ln not in seen_dec and (not max_date or _dd(ln) >= max_date)]
    new_conf = [ln for ln in confs if ln not in seen_conf]
    new_kb = [] if is_short_ack else [ln for ln in kb_lns if ln not in seen_kb]
    next_state: dict[str, object] = {
        "sections": {k: list(curr_secs.get(k) or []) for k in _STATE_SECTION_KEYS},
        "seen_kb": seen_kb + new_kb, "seen_decisions": seen_dec + new_dec,
        "seen_feedback": list(prev_state.get("seen_feedback") or []), "seen_conflicts": confs,
    }
    if not (sec_blocks or new_dec or new_conf or new_kb):
        return "", next_state
    if not (sec_blocks or new_dec):
        text = "\n".join([hdr, *new_conf, *new_kb])
    else:
        parts = [hdr, *sec_blocks]
        if new_dec:
            parts.append("\n".join([labels.get("decisions", str(_brief_labels()["decisions"])), *new_dec]))
        parts.extend("\n".join(grp) for grp in (new_conf, new_kb) if grp)
        text = "\n\n".join(parts)
    return (text[: max(0, budget - 1)].rstrip() + "…") if (budget > 0 and len(text) > budget) else text, next_state


def apply_brief_delta(
    prev_state: dict[str, object], full_brief: str, *, parsed: dict[str, object] | None = None,
    force_full: bool = False, delta_header: str | None = None, is_short_ack: bool = False,
) -> tuple[str, dict[str, object], bool]:
    """Single-source full-vs-delta decision shared by build_delta() and skill_router."""
    curr = parsed if parsed is not None else parse_sections(full_brief)
    target_tag = brief_target_tag(full_brief)
    prev_tag = str(prev_state.get("target_tag") or prev_state.get("brief_target_tag") or "local")
    prev_secs = prev_state.get("sections") if isinstance(prev_state.get("sections"), dict) else prev_state.get("brief_sections")
    if force_full or not (isinstance(prev_secs, dict) and prev_secs) or target_tag != prev_tag:
        return full_brief, {
            "target_tag": target_tag,
            "sections": {k: list(curr["sections"].get(k) or []) for k in _STATE_SECTION_KEYS},  # type: ignore[union-attr]
            "seen_kb": list(curr["kb"]), "seen_decisions": list(curr["decisions"]),  # type: ignore[arg-type]
            "seen_feedback": list(curr["feedback"]), "seen_conflicts": list(curr["conflicts"]),  # type: ignore[arg-type]
        }, True
    norm_prev = {"sections": prev_secs, **{k: list(prev_state.get(k) or []) for k in ("seen_kb", "seen_decisions", "seen_feedback", "seen_conflicts")}}
    out, next_state = render_delta(norm_prev, curr, delta_header=delta_header, is_short_ack=is_short_ack)
    next_state["target_tag"] = target_tag
    return (full_brief if out and len(out) >= len(full_brief) else out), next_state, False


def build_delta(
    prompt: str, cwd: str | Path | None, *, session: str = "default",
    cycle: str = "", state_file: Path | None = None, delta_header: str | None = None,
) -> str:
    """Emit full brief on first call or new compaction cycle, else only structural deltas."""
    full = build(prompt, cwd)
    if not full:
        return ""
    pid = rds_profile.profile_id()
    path = state_file or (Path(tempfile.gettempdir()) / f"rds_experience_brief_state{'' if pid == 'public' else f'_{pid}'}.json")
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
        store = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        store = {}
    rec = store.get(session)
    force_full = not isinstance(rec, dict) or (bool(cycle) and rec.get("cycle") != cycle)
    out, next_state, emitted_full = apply_brief_delta(rec if isinstance(rec, dict) else {}, full, force_full=force_full, delta_header=delta_header)
    now_ts = dt.datetime.now(dt.timezone.utc).timestamp()
    store[session] = {"cycle": cycle if emitted_full else (cycle or str((rec or {}).get("cycle") or "")), **next_state, "updated_at": now_ts}
    fresh = sorted(((float(v.get("updated_at") or now_ts), k, v) for k, v in store.items() if isinstance(v, dict) and (now_ts - float(v.get("updated_at") or now_ts)) < 86400.0), key=lambda x: x[0], reverse=True)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".brief.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(json.dumps({k: v for _, k, v in fresh[:24]}, ensure_ascii=False), encoding="utf-8")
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
    root, labels, issues = path.parent.parent, _brief_labels(), []
    cl = cfg.get("checklist", "")
    if "checklist" in cfg and not (isinstance(cl, str) or (isinstance(cl, list) and all(isinstance(x, str) for x in cl))):
        issues.append("checklist: expected string or list of strings")
    if "mode" in cfg and (not isinstance(cfg["mode"], str) or cfg["mode"] not in MODES):
        issues.append(f"mode: expected one of {', '.join(MODES)}")
    if "focus" in cfg:
        focus = cfg["focus"]
        if isinstance(focus, str):
            if not focus.strip():
                issues.append("focus: empty string")
        elif isinstance(focus, dict) and isinstance(focus.get("file"), str) and focus["file"].strip():
            f_path, prefix = _resolve_rel(root, focus["file"]), str(focus.get("prefix") or labels["focus_line_prefix"])
            if not f_path.is_file():
                issues.append(f"focus.file not found: {focus['file']}")
            elif not any(ln.strip().startswith(prefix) for ln in _read(f_path).splitlines()):
                issues.append(f"focus.prefix {prefix!r} not found in {focus['file']}")
        elif isinstance(focus, dict) and isinstance(focus.get("program"), str) and focus["program"].strip():
            p_path = _resolve_rel(root, focus["program"])
            if not p_path.is_file():
                issues.append(f"focus.program not found: {focus['program']}")
            else:
                try:
                    json.loads(p_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    issues.append(f"focus.program invalid JSON ({focus['program']}): {exc}")
        else:
            issues.append("focus: expected non-empty string, {'file': '<path>', 'prefix': '...'}, or {'program': '<path>'}")
    for section in ("status", "decisions"):
        s = cfg.get(section, {})
        if not isinstance(s, dict):
            issues.append(f"{section}: expected a JSON object")
        elif "file" in s:
            if not isinstance(s["file"], str) or not s["file"].strip():
                issues.append(f"{section}.file: expected a path")
            elif not (src := root / s["file"]).is_file():
                issues.append(f"{section}.file {src}: file not found")
            else:
                try:
                    txt = src.read_text(encoding="utf-8-sig")
                except (OSError, UnicodeError) as error:
                    issues.append(f"{section}.file {src}: {error}")
                    continue
                if section == "status":
                    st, en = s.get("start"), s.get("end")
                    if not all(isinstance(m, str) and m for m in (st, en)):
                        issues.append("status.start and status.end must be non-empty markers")
                    elif _status_block(txt, st, en) is None:
                        issues.append(f"{src}: missing STATUS markers in start/end order")
                elif next(_dated_decisions(txt), None) is None:
                    issues.append(f"{src}: no valid dated decision table row")
    paths = cfg.get("knowledge", [])
    if not isinstance(paths, list) or any(not isinstance(p, str) or not p.strip() for p in paths):
        issues.append("knowledge: expected a list of paths")
    else:
        kn = _knowledge()
        for fn in paths:
            src = _resolve_rel(root, fn)
            if not src.is_file():
                issues.append(f"knowledge file not found: {src}")
                continue
            try:
                issues.extend(f"{src}: {iss}" for iss in kn.check(kn.load(src)))
            except (OSError, UnicodeError, SystemExit) as error:
                issues.append(str(error))
    if "notebook" in cfg and cfg["notebook"] is not False:
        nb = cfg["notebook"]
        if (isinstance(nb, str) and nb.strip()) or (isinstance(nb, dict) and isinstance(nb.get("file"), str) and nb["file"].strip()):
            nb_path, _ = _notebook_path(nb, root)
            if nb_path is None or not nb_path.is_file():
                issues.append(f"notebook file not found: {nb if isinstance(nb, str) else nb['file']}")
        else:
            issues.append("notebook: expected non-empty path string, {'file': '<path>'}, or false")
    if "memory_dir" in cfg and (not isinstance(cfg["memory_dir"], str) or not cfg["memory_dir"].strip() or not (root / cfg["memory_dir"]).is_dir()):
        issues.append(f"memory_dir is not a directory: {cfg['memory_dir']}")
    return not issues, issues


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    for flags, kw in ((("--check",), {"action": "store_true"}), (("--cwd",), {"dest": "cwd_opt", "type": Path}), (("--prompt",), {"default": ""}), (("--delta",), {"action": "store_true"}), (("--session",), {"default": "default"}), (("--cycle",), {"default": ""}), (("--state-file",), {"type": Path}), (("cwd",), {"nargs": "?", "type": Path, "default": None})):
        ap.add_argument(*flags, **kw)
    args = ap.parse_args(argv)
    target_cwd = args.cwd_opt or args.cwd or Path.cwd()
    if args.check:
        ok, issues = check_config(target_cwd)
        print(f"BRIEF CHECK OK ({find_config(target_cwd)})" if ok else "BRIEF CHECK FAIL\n" + "\n".join(f"  - {i}" for i in issues))
        return 0 if ok else 1
    if out := (build_delta(args.prompt, target_cwd, session=args.session, cycle=args.cycle, state_file=args.state_file) if args.delta else build(args.prompt, target_cwd)):
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
