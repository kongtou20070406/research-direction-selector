"""Scientific taste, query-aware empirical anchors, project brief, and `<500`-token `rds memory wake`.

Absorbs `scripts/rds_taste.py` + `scripts/experience_brief.py` + SessionStart wake (`I1`, `I2`, `I5`).
Strictly non-blocking (`--local-only --no-refresh`), hard-capped `<500` tokens (`<=1,800` chars UTF-8)
to preserve ~99% KV-cache prefix alignment across turns.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import functools
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Sequence
import unicodedata

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.kernel import profile as _profile  # noqa: E402
from rds.kernel import workspace as _ws  # noqa: E402
from rds.memory import tracekb as _tkb  # noqa: E402

_now_ts = time.time
MAX_CHARS = 1800
DELTA_MAX_CHARS = 900
WAKE_DEFAULT_MAX_TOKENS = 499
WAKE_CHAR_PER_TOKEN = 3.5
SEEN_ANCHORS_CAP = 128
_KB_STATEMENT_LIMIT = 340
_CACHE_VERSION = 2

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TASTE_PATH = _REPO_ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
_CONFIRM_RE = _ws.CONFIRM_RE
_COMPACT_RE = _ws.COMPACT_RE

_ANTI_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)
_QUOTE_RE = re.compile(r"^-\s+\*\*([^*]+)\*\*([^:：]*)[:：]\s*(.+)$")
_ASCII_RE = re.compile(r"[a-z0-9]+")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")
_SCALE_RE = re.compile(r"^(?:\d+(?:\.\d+)?[mbkt]|\d+[ld]|\d+x\d+)$")
_STRIP_RE = re.compile(
    r"(?:^\s*/[\w-]+(?:\s+[^\n]*)?$|[A-Za-z]:[\\/][^\s\"'`]+|(?:[\w.-]+[\\/])+[\w.-]+|"
    r"\b[\w.-]+\.(?:py|md|json|jsonl|tex|bib|sh|ps1|yml|yaml|toml|txt|csv|npz|pt|pth|ckpt)\b|--[a-zA-Z0-9][\w-]*)",
    re.I,
)
_WRITING_RE = re.compile(
    r"(?:论文|摘要|引言|审稿|rebuttal|abstract).{0,24}(?:写作|重写|改写|润色|去\s*ai\s*味|rewrite|polish)|"
    r"(?:重写|改写|润色|rewrite|polish).{0,24}(?:论文|摘要|引言|abstract)",
    re.I | re.S,
)
_HDR_RE = re.compile(r"^\s*[\[【][^\]】\n]{0,100}[\]】]\s*")
_DEF_RE = re.compile(r"(?:——|—|--)?\s*默认直觉\s*[:：]")
_LAT_RE = re.compile(r"最新认知\s*[:：]")
_FT_RE = re.compile(r"(?:[。；;]\s*|\n)前提\s*[:：]")
_CL_SPLIT_RE = re.compile(r"(?<![A-Za-z0-9_\u0370-\u03ff'’])(?=[（(][1-9]\d?[）)])")
_CL1_RE = re.compile(r"(?<![A-Za-z0-9_\u0370-\u03ff'’])[（(]1[）)]")
_CL2_RE = re.compile(r"(?<![A-Za-z0-9_\u0370-\u03ff'’])[（(]2[）)]")
_SENT_RE = re.compile(r"(?<=[。！？；;\n])")
_FILLER_RE = re.compile(r"[\s的了把和与在对中里上下吗呢啊吧呀哦就也都还再又被让给向从到着过]+")
_CROSS_STEMS = frozenset({"跨项目", "cross-project"})
_SEARCH_SHORT = frozenset({"ai", "kv", "gn", "rl", "lm", "lr"})

_STOP_ASCII = frozenset((
    "ai pr ci id in ok okay no yes go do to of on or by is at as be it my we us py md sh an if up so the and for with that this from have are was were can not but all "
    "one two use run fix add get set new old now see try let how why what when where which who done help please just check update merge commit push pull test tests code "
    "file files script scripts hook hooks cli json jsonl yaml toml git pip npm pytest rds brief status compact preserve context slash command windows linux macos path env "
    "port docker http https url dir disk log logs colab hub daemon process ssh wsl branch main tag tags error warn info true false null none str int dict list bool scratch "
    "tmp temp cache config build debug readme rename folder bug diff patch copy sync lint router skill skills workflow workspace lock upgrade"
).split())
_STRONG_ASCII = frozenset((
    "jepa tta ttt lora rope muon scion kv sft rlvr triton lean4 cudagraph alibi rmsnorm mamba ssm ode pde gn mpc cem lqr vla vit moe bpe fp32 bf16 fp16 tf32 ddp gqa swa "
    "swa64 ffn mhsa kl nce fpo loca tacit polarreg deltanet smelt strm lyapunov clt tbptt oof ood erm flashattention flexattention cuda z3 sympy roofline rebuttal"
).split())
_WEAK_ASCII = frozenset((
    "scaling loss losses grad gradient gradients norm probe probes rollout residual residuals latent ablation ablations baseline baselines train training eval evaluation "
    "inference pretrain finetune finetuning pretraining distillation quantization pruning sparse sparsity attention transformer recurrent recurrence embedding embeddings "
    "logit logits softmax dropout activation activations manifold geometry drift convergence generalization overfit overfitting underfit collapse variance covariance "
    "spectral eigen eigenvalue singular tensor kernel kernels benchmark benchmarks dataset datasets synthetic counterfactual causal causality invariance invariant theorem "
    "lemma proof bound bounds stability reward rewards perplexity accuracy rmse mse mae nll optimizer warmup epoch epochs lr backprop autograd jacobian hessian mlp cnn "
    "rnn gnn vae gan diffusion autoregressive cosine regularization regularizer hyperparameter hyperparameters unsupervised supervised reinforcement representation "
    "representations whitening orthogonal orthogonality damping attractor extrapolation interpolation calibration uncertainty entropy hallucination alignment memorization "
    "forgetting grokking curriculum"
).split())
_STRONG_CJK = frozenset((
    "世界模型tta 世界模型 快权重 快偏置 潜推理 去对消 因果移植 梯度截断 测试时适应 测试期适应 测试期计算 论文写作 论文摘要 消融实验 状态追踪 零残差 流形几何 "
    "形式化验证 形式化边界 前向学习 无反传学习 键空间白化 有效感受野 观察者效应 不动点 信用分配 外推 反事实 防坍缩 在策略蒸馏 自博弈 扩散语言模型 缩放律 "
    "谱优化器 抽象推理 非侵入物理探针 乐观规划 跨局持续演化 参数化内化 冻结kv 零反传 吸引子 停机律 停机机制 线性探针 写作铁律 去ai味"
).split())
_WEAK_CJK = frozenset((
    "梯度 残差 门控 探针 收敛 泛化 掉点 训练 推理 摘要 流形 阻尼 正交 白化 微调 蒸馏 过拟合 坍缩 塌缩 漂移 缩放 算力 延迟 显存 审稿 引言 基线 对照 证伪 停机 循环 "
    "稀疏 量化 噪声 偏置 表征 规划 探索 奖励 边界 稳定性 压缩 遗忘 归因 接触 记忆 权重 对齐 采样 优化器 注意力 层数 深度 架构 损失 精度 预测 解码 插值 验证器 超网络 "
    "物理 几何 动力学 方程 写作"
).split())
_STOP_CJK = frozenset((
    "参数 优化 问题 方法 继续 测试 代码 看看 一下 帮我 顺便 觉得 知识 常识 反常识 反默认 认知 默认直觉 最新认知 钩子 需要 还有 修改 改下 改一下 修复 重构 提交 合并 配置 "
    "单测 路由 缓存 文件 脚本 函数 模块 工具 项目 仓库 工作 进展 状态 如何 怎么 什么 为什么 可以 没有 一个 这个 那个 我们 现在 应该 是不是 感觉 这里 那里 以及 或者 但是 "
    "如果 因为 所以 已经 还是 不要 不能 直接 完全 进行 使用 通过 关于 分析 检查 排查 处理 实现 增加 删除 调整 设置 更新 同步 展示 显示 输出 返回 支持 确保 保持 避免 防止 "
    "提供 目前 之前 之后 当前 再看 看下 看一下 帮看 请问 今天 明天 准备 运行 执行 开始 完成 好的 可以吗 行不行 没问题 就这样 下一步 知识库 经验 摘录 锚点 检索 注入 触发 "
    "去重 预算 上限 阈值 重写 改写 润色 论文 目录 临时 重命名 环境变量 守护进程 重启 端口 磁盘 报错 日志"
).split())
_CJK_LEX = {**{t: 2 for t in _WEAK_CJK}, **{t: 4 for t in _STRONG_CJK}}
_MIXED_CJK = tuple((t, w) for t, w in _CJK_LEX.items() if not _CJK_RE.fullmatch(t))
_PURE_CJK_RE = re.compile("|".join(map(re.escape, sorted((t for t in _CJK_LEX if _CJK_RE.fullmatch(t)), key=len, reverse=True))))
_STOP_CJK_RE = re.compile("|".join(map(re.escape, sorted(_STOP_CJK, key=len, reverse=True))))
_SYN = {"测试期适应": "测试时适应", "塌缩": "坍缩", "无反传学习": "前向学习", "论文摘要": "论文写作"}
_ALIASES = {
    "论文写作": ("论文写作", "写作铁律", "去 ai 味", "去ai味", "摘要"),
    "测试时适应": ("测试时适应", "测试期适应", "tta"),
    "前向学习": ("前向学习", "前向无反传学习", "无反传学习"),
    "快权重": ("快权重", "快偏置", "快增量", "快适应"),
}
_KB_CACHE: dict[tuple[str, int, int], list[dict[str, Any]]] = {}

_FOCUS_RE = re.compile(r"^\s*-\s*(?:当前主攻|Current Focus)[:：]\s*(.+)$", re.M)
_RDS_META_HOOK_RE = re.compile(r"(?:知识库|反常识|反默认(?:认知)?|经验锚点|anti[-_ ]?default).{0,16}(?:钩子|hook|检索|注入|触发|去重|召回)", re.I)
_RDS_TARGET_RE = re.compile(r"\brds[-_]v?\d+\b|\brds_[\w]+\.py\b|\bskill_router(?:\.py)?\b|\bcheck_routes(?:\.py)?\b|\btriggers\.json\b|\brds\s+hook\b", re.I)
_ENGINEERING_RE = re.compile(r"\.(?:py|json|toml|md|sh|yml|yaml)\b|--[a-z][\w-]*|(?<![a-z0-9])(?:pytest|cli|pr|ci|git|pip|npm|ruff|mypy|pyproject|workflow|colab_hub|path|windows)(?![a-z0-9])|守护进程|环境变量", re.I)
_MAINTENANCE_RE = re.compile(r"修改|改下|改一下|修一下|修复|重构|提交|提\s*pr|合并|安装|升级|报错|配置|重启|检查一下|单测|路由|缓存|清理|排查|同步|(?<![a-z0-9])(?:fix|refactor|merge|install|upgrade|lint|commit|push|debug)(?![a-z0-9])", re.I)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").casefold()


def _asc(norm: str) -> frozenset[str]:
    return frozenset(_ASCII_RE.findall(norm))


def _valid_date(date_s: str, today: _dt.date) -> str:
    try:
        raw = (date_s or "").strip()[:10]
        return raw if len(raw) == 10 and _dt.date.fromisoformat(raw) <= today else ""
    except ValueError:
        return ""


def _load_profile_dict() -> dict[str, Any]:
    try:
        prof = _profile.load_profile()
        return prof if isinstance(prof, dict) else {}
    except Exception:
        return {}


def resolve_taste_path(project_root: Path | None = None, profile: dict[str, Any] | None = None, *, repo_root: Path | None = None) -> Path:
    if (root := project_root or repo_root):
        for cand in (Path(root) / "TASTE.md", Path(root) / ".rds" / "TASTE.md"):
            if cand.is_file():
                return cand
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    if isinstance(custom := prof.get("taste_file"), str) and custom.strip():
        p = Path(custom.strip())
        if not p.is_absolute() and isinstance(prof.get("private_refs_dir"), str):
            p = Path(prof["private_refs_dir"]).parent / p
        if p.is_file():
            return p
    return DEFAULT_TASTE_PATH


def parse_aphorisms(text: str) -> list[dict[str, str]]:
    items, section = [], "Epistemology"
    for line in (raw.strip() for raw in text.splitlines()):
        if line.startswith("## "):
            section = line[3:].strip()
        elif (m := _QUOTE_RE.match(line)):
            items.append({"section": section, "author": m.group(1).strip(), "meta": m.group(2).strip(), "quote": m.group(3).strip()})
    return items


def load_taste_text(project_root: Path | None = None, profile: dict[str, Any] | None = None, *, path: Path | None = None) -> str:
    try:
        return (Path(path) if path is not None else resolve_taste_path(project_root=project_root, profile=profile)).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def extract_clinical_core(text: str, *, max_chars: int = 0) -> str:
    lines, in_core = [], False
    for raw in text.splitlines():
        if (s := raw.strip()).startswith("## "):
            if in_core:
                break
            in_core = "clinical core" in s.lower()
        elif in_core:
            lines.append(raw.rstrip())
    out = "\n".join(lines).strip()
    return (out[: max_chars - 1].rstrip() + "…") if max_chars > 0 and len(out) > max_chars else out


def discover_kb_files(project_root: Path | None = None, profile: dict[str, Any] | None = None, *, vault: Path | str | None = None) -> list[Path]:
    prof, found, seen = (profile if isinstance(profile, dict) else _load_profile_dict()), [], set()

    def _add(p: Path) -> None:
        if p.is_file() and (rp := p.resolve()) not in seen:
            seen.add(rp)
            found.append(rp)

    if project_root:
        pr = Path(project_root)
        for rel in ("knowledge.jsonl", "ledger/knowledge.jsonl", ".rds/knowledge.jsonl", "kb.jsonl"):
            _add(pr / rel)
        from rds.kernel import doctor as _doctor

        eff_prof = dict(prof)
        if vault is not None:
            eff_prof["vault"] = str(vault)
        for entry in _doctor.discover_shared_root_projects(pr, profile=eff_prof):
            if (kb_p := entry.get("kb_path")) is not None:
                _add(Path(kb_p))
    v_raw = str(vault).strip() if vault is not None else str(prof.get("vault") or "").strip()
    if v_raw:
        for d in (Path(v_raw) / "知识库" / "_数据", Path(v_raw) / "knowledge" / "_data"):
            if d.is_dir():
                if project_root and Path(project_root).name:
                    _add(d / f"{Path(project_root).name}.jsonl")
                for cross in ("跨项目.jsonl", "cross-project.jsonl"):
                    _add(d / cross)
    return found


def _load_kb_cached(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        st = path.stat()
        key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
        if key in _KB_CACHE:
            return _KB_CACHE[key]
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []
    today, is_local, entries = _dt.date.today(), path.stem.strip().casefold() not in _CROSS_STEMS, []
    for raw in lines:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj, dict) or str(obj.get("status", "active")).lower() != "active" or str(obj.get("superseded_by") or "").strip():
            continue
        stmt = str(obj.get("statement") or "").strip()
        if not stmt or "待结卡" in stmt:
            continue
        m_hdr, m_lat, m_def = _HDR_RE.match(stmt), _LAT_RE.search(stmt), _DEF_RE.search(stmt)
        he = m_hdr.end() if m_hdr else 0
        title = stmt[he : (m_def.start() if (m_def and he <= m_def.start() < m_lat.start()) else m_lat.start())].strip(" —-–:：") if m_lat else ""
        body = stmt[m_lat.end() :].strip() if m_lat else stmt[he:].strip()
        if m_lat and (m_ft := _FT_RE.search(body)) and m_ft.start() >= 20:
            body = body[: m_ft.start() + 1].strip()
        clauses = tuple(p.strip() for p in _CL_SPLIT_RE.split(body) if p.strip()) if (_CL1_RE.search(body) and _CL2_RE.search(body)) else (body,)
        if len(clauses) >= 2 and not title and not clauses[0].startswith(("(", "（")):
            title, clauses = clauses[0].rstrip("：:—-– "), clauses[1:]
        tags = obj.get("tags") if isinstance(obj.get("tags"), list) else ([obj["tags"]] if isinstance(obj.get("tags"), str) else [])
        ht, stxt, cts = _fold(" ".join([title, *(str(t) for t in tags)])), _fold(str(obj.get("scope") or "").strip()), tuple(_fold(c) for c in clauses)
        ha, sa, cas, ds = _asc(ht), _asc(stxt), tuple(_asc(ct) for ct in cts), str(obj.get("date") or obj.get("updated_at") or "").strip()[:10]
        entries.append({
            "rid": str(obj.get("id") or "").strip(), "source": str(obj.get("source") or path.stem).strip(), "date": ds, "vdate": _valid_date(ds, today),
            "kind": str(obj.get("kind") or "").strip(), "scope": str(obj.get("scope") or "").strip(), "stmt": stmt, "is_local": is_local,
            "digest": hashlib.sha256(stmt.encode("utf-8")).hexdigest()[:16], "is_anti": bool(_ANTI_RE.search(stmt)), "title": title, "clauses": clauses,
            "ht": ht, "ha": ha, "st": stxt, "sa": sa, "cts": cts, "cas": cas, "all_t": "\n".join([ht, stxt, *cts]), "all_a": ha.union(sa, *cas),
        })
    if len(_KB_CACHE) >= 64:
        _KB_CACHE.clear()
    _KB_CACHE[key] = entries
    return entries


def _extract_terms(query: str, *, mode: str = "hook", seeded_only: bool = False) -> list[tuple[str, int, bool]]:
    if not (raw_q := (query or "").strip()):
        return []
    cleaned = _STRIP_RE.sub(" ", raw_q) if mode == "hook" else raw_q
    norm, found = _fold(cleaned), {}

    def _add(term: str, w: int, is_asc: bool) -> str:
        t = _SYN.get(term, term)
        if t and t not in _STOP_CJK and not (is_asc and t in _STOP_ASCII and not (mode != "hook" and t in _SEARCH_SHORT)) and (t not in found or w > found[t][1]):
            found[t] = (t, w, is_asc)
        return " "

    if _WRITING_RE.search(cleaned):
        _add("论文写作", 4, False)
    for tok in _ASCII_RE.findall(norm):
        if len(tok) < 2 or tok.isdigit():
            continue
        w = ((2 if (mode != "hook" and tok in _SEARCH_SHORT) else 0) if tok in _STOP_ASCII else (4 if (tok in _STRONG_ASCII or _SCALE_RE.match(tok)) else (2 if (tok in _WEAK_ASCII or (not seeded_only and len(tok) >= 3)) else 0)))
        if w:
            _add(tok, w, True)
    for t, w in _MIXED_CJK:
        if t in norm:
            _add(t, w, False)
    for run in _CJK_RE.findall(norm):
        rem = _PURE_CJK_RE.sub(lambda m: _add(m.group(0), _CJK_LEX[m.group(0)], False), run)
        if not seeded_only:
            for pc in _FILLER_RE.split(_STOP_CJK_RE.sub(" ", rem)):
                if len(pc) >= 2 and pc not in _STOP_CJK and (len(pc) <= 8 or mode != "hook"):
                    _add(pc[:8], 2, False)
    kept: list[tuple[str, int, bool]] = []
    for item in sorted(found.values(), key=lambda x: (-x[1], -len(x[0]), x[0])):
        if not any(item[0] != k[0] and item[0] in k[0] and (item[2] == k[2] or not item[2]) for k in kept):
            kept.append(item)
        if len(kept) >= 16:
            break
    return kept


def has_research_intent(prompt: str) -> bool:
    terms = _extract_terms(prompt, mode="hook", seeded_only=True)
    return any(w >= 4 for _, w, _ in terms) or sum(1 for _, w, _ in terms if w == 2) >= 2


def _in_zone(term: str, is_asc: bool, text: str, asc: frozenset[str]) -> bool:
    return (term in asc) if is_asc else ((term in text) or any((a in asc) if a.isascii() else (a in text) for a in _ALIASES.get(term, ())))


def _excerpt(ent: dict[str, Any], terms: Sequence[tuple[str, int, bool]], max_chars: int, hook_mode: bool) -> str:
    stmt, clauses = ent["stmt"], ent["clauses"]
    if max_chars <= 0 or len(stmt) <= max_chars:
        return stmt
    if max_chars == 1:
        return "" if hook_mode else "…"
    ptr = f"（全文见 {ent['source']}:{ent['rid']}）" if (ent["source"] and ent["rid"] and len(ent["source"]) + len(ent["rid"]) + 22 <= max_chars) else ""
    t_raw = ent["title"].strip()
    pfx = (t_raw[: max(2, min(32, max_chars // 6) - 1)].rstrip("，,、:：—- ") + "…——") if (t_raw and len(t_raw) > min(32, max_chars // 6) and min(32, max_chars // 6) >= 4 and len(ptr) + 60 <= max_chars) else (f"{t_raw}——" if (t_raw and len(t_raw) + len(ptr) + 26 <= max_chars) else "")
    budget = max_chars - len(pfx) - len(ptr)
    if budget < 12:
        pfx, ptr, budget = "", "", max_chars
    scored = [(sum(w for w, _, _ in sorted(((w, t, a) for t, w, a in terms if _in_zone(t, a, cn, ca)), key=lambda x: (-x[0], x[1]))[:3]), idx) for idx, (cn, ca) in enumerate(zip(ent["cts"], ent["cas"]))]
    best_sc, best_i = max(scored, key=lambda x: (x[0], -x[1]))
    txt = clauses[best_i if best_sc > 0 else 0].strip()
    if len(txt) <= budget:
        return f"{pfx}{txt}{ptr}"
    segs = [s for s in _SENT_RE.split(txt) if s.strip()]
    if len(segs) <= 1 and len(txt) > budget:
        segs = [s for s in re.split(r"(?<=[，,])", txt) if s.strip()]
    if len(segs) > 1:
        lo = hi = max(range(len(segs)), key=lambda i: (sum(w for t, w, a in terms if _in_zone(t, a, _fold(segs[i]), _asc(_fold(segs[i])))), -i))
        while hi + 1 < len(segs) and len("".join(segs[lo : hi + 2]).strip()) + 2 <= budget:
            hi += 1
        while lo > 0 and len("".join(segs[lo - 1 : hi + 1]).strip()) + 2 <= budget:
            lo -= 1
        pc = "".join(segs[lo : hi + 1]).strip()
        if 6 <= len(pc) <= budget:
            return f"{pfx}{'…' if lo > 0 else ''}{pc}{'…' if hi + 1 < len(segs) else ''}{ptr}"
    return "" if hook_mode else (stmt[: max_chars - 1].rstrip() + "…")


def select_empirical_anchors_detailed(
    query: str = "", *, project_root: Path | None = None, profile: dict[str, Any] | None = None,
    kb_files: list[Path] | None = None, limit: int = 3, max_chars: int = 0, mode: str = "auto", max_items: int | None = None,
) -> list[dict[str, Any]]:
    eff_limit = max_items if max_items is not None else limit
    raw_q = (query or "").strip()
    eff_mode = ("browse" if not raw_q else "search") if (mode or "auto").strip().lower() == "auto" else mode.strip().lower()
    if eff_mode not in ("hook", "search", "browse"):
        raise ValueError(f"Invalid anchor selection mode: {mode!r}")
    if eff_limit <= 0 or (eff_mode != "browse" and not raw_q):
        return []
    kb_list = kb_files if kb_files is not None else discover_kb_files(project_root=project_root, profile=profile)
    entries = [e for p in kb_list for e in _load_kb_cached(p)]
    if not entries:
        return []
    today, terms, ranked = _dt.date.today(), (), []
    if eff_mode == "browse":
        for e in entries:
            if (base := (6 if e["is_anti"] else 0) + (2 if e["kind"] in ("dead_end", "primitive") else 0)) > 0:
                age = (today - _dt.date.fromisoformat(e["vdate"])).days if e["vdate"] else 999
                sc = float(base + (3 if age <= 3 else (1 if age <= 7 else 0)))
                ranked.append(((-sc, -int(e["vdate"].replace("-", "") or "0"), e["source"].casefold(), e["rid"]), e, sc))
    elif (terms := _extract_terms(raw_q, mode=eff_mode)):
        for e in entries:
            if not (active := [(t, w, a) for t, w, a in terms if _in_zone(t, a, e["all_t"], e["all_a"])]):
                continue
            sh = [1.5 if _in_zone(t, a, e["ht"], e["ha"]) else (1.15 if _in_zone(t, a, e["st"], e["sa"]) else 0.0) for t, _, a in active]
            best = (-1.0, 0, 0)
            for ct, ca in zip(e["cts"], e["cas"]):
                cs = sorted(((w * m, w) for (t, w, a), sm in zip(active, sh) if (m := (1.0 if (sm < 1.0 and _in_zone(t, a, ct, ca)) else sm)) > 0.0), reverse=True)
                if cs and (cand := (sum(v for v, _ in cs[:3]), sum(1 for _, w in cs if w >= 4), len(cs))) > best:
                    best = cand
            r_sc, shits, dhits = best
            if (eff_mode == "hook" and not (r_sc >= 4.0 and (shits >= 1 or dhits >= 2))) or (eff_mode == "search" and not (r_sc >= 2.0 and dhits >= 1)):
                continue
            tier = 3 if r_sc >= 8.0 else (2 if r_sc >= 6.0 else 1)
            ranked.append(((-tier, -int(e["is_local"]), -round(r_sc, 4), -shits, -dhits, -int(e["vdate"].replace("-", "") or "0"), e["source"].casefold(), e["rid"]), e, float(r_sc)))
    ranked.sort(key=lambda x: x[0])
    has_local, out, seen, cross_n = any(e["is_local"] for _, e, _ in ranked), [], set(), 0
    for _, e, sc in ranked:
        tie = (e["source"].casefold(), e["rid"])
        if (e["rid"] and tie in seen) or (eff_mode == "hook" and has_local and not e["is_local"] and cross_n >= 1):
            continue
        if e["rid"]:
            seen.add(tie)
        if not (ex := _excerpt(e, terms, max_chars, eff_mode == "hook")):
            continue
        cross_n += int(not e["is_local"])
        out.append({"id": e["rid"], "source": e["source"], "date": e["date"], "kind": e["kind"], "scope": e["scope"], "statement": ex, "_full_digest": e["digest"], "_is_local": e["is_local"], "_score": sc})
        if len(out) >= eff_limit:
            break
    return out


def select_empirical_anchors(query: str = "", **kw: Any) -> list[dict[str, str]]:
    return [{k: d[k] for k in ("id", "source", "date", "kind", "scope", "statement")} for d in select_empirical_anchors_detailed(query, **kw)]


def build_taste_block(*, query: str = "", project_root: Path | None = None, profile: dict[str, Any] | None = None, compact: bool = False, anchor_limit: int = 3, max_chars: int = 0) -> str:
    raw, parts = load_taste_text(project_root=project_root, profile=profile), []
    if compact:
        if (core := extract_clinical_core(raw)):
            parts.extend(["Epistemic Priors (3-anchor clinical core):", core])
        elif (quotes := parse_aphorisms(raw)):
            parts.extend(["Epistemic Priors:", *(f"- {q['author']}: {q['quote'].split(' / ')[0].strip()}" for q in quotes)])
    elif raw:
        parts.append(raw)
    if (anchors := select_empirical_anchors(query=query, project_root=project_root, profile=profile, limit=anchor_limit, mode="auto")):
        parts.append("\nEmpirical Counter-Intuition Anchors:")
        parts.extend(
            f"- {((a['source'] + ':') if a.get('source') else '') + a['id'] + ' ' if a['id'] else ''}"
            f"[{a['kind']}{' · ' + a['date'] if a.get('date') else ''}] {a['statement']}"
            for a in anchors
        )
    out = "\n".join(parts).strip()
    return (out[: max_chars - 1].rstrip() + "…") if max_chars > 0 and len(out) > max_chars else out


def _estimate_tokens(text: str) -> int:
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    other = max(0, len(text) - cjk)
    return int(cjk * 0.9 + other / 3.8) + (1 if text else 0)


def _read_state_snapshot(root: Path) -> dict[str, Any]:
    return _fs.read_json_safe(root / ".rds" / "state.json") or {}


def _extract_focus(root: Path) -> str:
    for fn in ("BELIEFS.md", "STATUS.md", "NOTEBOOK.md", "GOAL.md"):
        p = root / fn
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8-sig", errors="replace").strip()
        except OSError:
            continue
        if (m := _FOCUS_RE.search(txt)):
            return m.group(1).strip()
        for raw in txt.splitlines():
            s = raw.strip().lstrip("#>-* ").strip()
            if len(s) >= 8 and not s.startswith(("<!--", "---")):
                return s[:160]
    return ""


def build_wake_context(
    project_root: Path | None = None,
    *,
    state: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    env: dict[str, str] | None = None,
    tracekb_root: Path | None = None,
    handoff_verify_fn: Callable[[Path], dict[str, Any]] | None = None,
    obelisk_hints: Sequence[str] = (),
    max_tokens: int = WAKE_DEFAULT_MAX_TOKENS,
    local_only: bool = True,
    no_refresh: bool = True,
) -> dict[str, Any]:
    """Build `<500`-token SessionStart wake pack (active track + <=4 slots + tombstones + TraceKB hints)."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    st = state if isinstance(state, dict) else _read_state_snapshot(root)
    dom = str(st.get("domain_slug") or st.get("project_id") or root.name)
    mode = str(st.get("mode") or st.get("profile") or "research")
    rev = int(st.get("state_rev") if st.get("state_rev") is not None else (st.get("revision") or 0))
    trk = st.get("active_main_track") if isinstance(st.get("active_main_track"), dict) else {}
    trk_title = str(trk.get("title") or trk.get("objective") or _extract_focus(root) or "(unset)")[:110]
    goal_ref = str(trk.get("goal_ref") or trk.get("acceptance_ref") or "GOAL.md")

    lines = [f"[RDS Wake · domain={dom} · mode={mode} · rev={rev}] Main: {trk_title} (goal: {goal_ref})"]
    slots = st.get("slots") if isinstance(st.get("slots"), dict) else (st.get("promoted_slots") if isinstance(st.get("promoted_slots"), dict) else {})
    for key, sym in (("champion", "★"), ("baseline", "☆")):
        ent = slots.get(key)
        if isinstance(ent, dict) and (nm := str(ent.get("human_name") or ent.get("public_name") or "")):
            mid = str(ent.get("machine_id") or ent.get("variant_id") or "")
            lines.append(f"{sym} {nm}" + (f" (= {mid})" if mid else ""))
    for ch in (slots.get("challengers") or [])[:2]:
        if isinstance(ch, dict) and (nm := str(ch.get("human_name") or ch.get("public_name") or "")):
            mid = str(ch.get("machine_id") or ch.get("variant_id") or "")
            lines.append(f"△ {nm}" + (f" (= {mid})" if mid else ""))

    probes = st.get("anonymous_probes") or []
    if probes:
        last = probes[-1] if isinstance(probes[-1], dict) else {}
        diff_s = str(last.get("human_delta_phrase") or last.get("config_diff") or "")[:60]
        met_s = str(last.get("metric_delta") or "")[:50]
        lines.append(f"Round {trk.get('round_id', '?')} probes: {len(probes)} (latest: ★ + {diff_s}{' -> ' + met_s if met_s else ''})")

    quests = [q for q in (st.get("side_quests") or []) if isinstance(q, dict) and str(q.get("status") or "parked") == "parked"]
    if quests:
        lines.append(f"Parked ({len(quests)}): " + "; ".join(str(q.get("title") or q.get("objective") or "")[:40] for q in quests[:3]))

    for tb in (st.get("tombstones") or [])[:2]:
        if isinstance(tb, dict):
            cls_s = str(tb.get("mechanism_class") or "dead-end")[:45]
            sum_s = str(tb.get("human_summary") or "")[:90]
            lines.append(f"✗ {cls_s}: {sum_s}")

    eff_tk_root = tracekb_root if tracekb_root is not None else _tkb.discover_tracekb(prof, env)
    hints_used: list[dict[str, Any]] = []
    if eff_tk_root is not None:
        tk_hints = _tkb.retrieve_hints(f"{dom} {trk_title}", root=eff_tk_root, limit=2, deadline_ms=50)
        for h in tk_hints:
            lines.append(f"Hint [{h.source_id} · {h.epistemic_status}]: {h.action[:110]}")
            hints_used.append({"source_id": h.source_id, "kind": h.kind, "epistemic_status": h.epistemic_status})
    for oh in list(obelisk_hints)[:2]:
        lines.append(f"Mem: {str(oh)[:110]}")

    ho_path = root / ".rds" / "handoff" / "latest.json"
    if ho_path.is_file():
        if handoff_verify_fn is not None:
            try:
                hv = handoff_verify_fn(ho_path)
                lines.append(f"Handoff: {hv.get('status', 'UNKNOWN')} ({hv.get('summary', '')[:70]})")
            except Exception:
                lines.append("Handoff: PRESENT (verify skipped)")
        else:
            ho = _fs.read_json_safe(ho_path) or {}
            lines.append(f"Handoff {ho.get('handoff_id', 'latest')}: PRESENT (run rds handoff verify)")

    max_chars = max(200, min(1800, int(max_tokens * WAKE_CHAR_PER_TOKEN)))
    text = "\n".join(lines).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    est_tok = _estimate_tokens(text)
    while est_tok > max_tokens and len(text) > 120:
        text = text[: max(80, int(len(text) * 0.88))].rstrip() + "…"
        est_tok = _estimate_tokens(text)
    return {
        "schema": "rds.wake.v1",
        "domain_slug": dom,
        "mode": mode,
        "state_rev": rev,
        "local_only": bool(local_only),
        "no_refresh": bool(no_refresh),
        "estimated_tokens": est_tok,
        "char_count": len(text),
        "tracekb_hints": hints_used,
        "text": text,
    }


def build_memory_wake(project_root: Path | None = None, **kwargs: Any) -> dict[str, Any]:
    """Canonical contract alias for `<500`-token `SessionStart` context wake."""
    return build_wake_context(project_root, **kwargs)


def format_wake_hook_payload(wake: dict[str, Any], *, client: str = "agy") -> dict[str, Any]:
    txt = str(wake.get("text") or "")
    if client == "claude":
        return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": txt}}
    return {"injectSteps": [{"systemMessage": {"systemMessage": txt}}]}


@functools.lru_cache(maxsize=64)
def _is_rds_tool_repo_cached(root_str: str) -> bool:
    r = Path(root_str)
    return (r / "CHARTER.md").is_file() and ((r / "scripts" / "check_routes.py").is_file() or (r / "rds" / "kernel" / "routes_check.py").is_file())


def _read_text_clean(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        return ""


def _first_lines(path: Path, max_lines: int = 8, max_chars: int = 420) -> str:
    txt = _read_text_clean(path)
    if not txt:
        return ""
    out = "\n".join([ln.rstrip() for ln in txt.splitlines() if ln.strip()][:max_lines])
    return (out[: max_chars - 1].rstrip() + "…") if len(out) > max_chars else out


def _prompt_sig(prompt: str) -> str:
    norm = (prompt or "").strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16] if norm else ""


def _should_suppress_anchors(prompt: str, root: Path, *, same_prompt: bool = False, last_prompt_sig: str = "") -> bool:
    p_norm = (prompt or "").strip()
    if same_prompt or not p_norm:
        return True
    if last_prompt_sig and _prompt_sig(p_norm) == last_prompt_sig:
        return True
    if _COMPACT_RE.match(p_norm) or _CONFIRM_RE.fullmatch(p_norm):
        return True
    if _RDS_META_HOOK_RE.search(p_norm):
        return True
    is_maint = bool(_MAINTENANCE_RE.search(p_norm))
    if _RDS_TARGET_RE.search(p_norm) and is_maint:
        return True
    if has_research_intent(p_norm):
        return False
    is_eng = bool(_ENGINEERING_RE.search(p_norm))
    if (is_eng and is_maint) or _is_rds_tool_repo_cached(str(root)):
        return True
    return False


def _anchor_identity(anchor: dict[str, Any]) -> str:
    src = str(anchor.get("source") or "").strip().casefold()
    rid = str(anchor.get("id") or "").strip()
    digest = str(anchor.get("_full_digest") or "").strip()
    if not digest:
        digest = hashlib.sha256(str(anchor.get("statement") or "").strip().encode("utf-8")).hexdigest()[:16]
    return hashlib.sha256(json.dumps([src, rid, digest], ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _render_anchor_line(anchor: dict[str, Any]) -> str:
    src_pfx = f"{anchor['source']}:" if anchor.get("source") else ""
    meta = f"{anchor['kind']} · {anchor['date']}" if anchor.get("date") else str(anchor.get("kind") or "")
    return f"- {src_pfx}{anchor['id']} [{meta}] {anchor['statement']}"


def _brief_cache_path(root: Path, session_id: str) -> Path:
    d = Path(tempfile.gettempdir()) / "rds_brief_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{hashlib.sha256(f'{root}:{session_id}'.encode('utf-8')).hexdigest()[:16]}.json"


def _load_brief_cache(cfile: Path) -> tuple[dict[str, Any], bool]:
    raw = _fs.read_json_safe(cfile)
    if not isinstance(raw, dict) or not raw:
        return {}, False
    seen_clean: list[str] = []
    if raw.get("cache_version") == _CACHE_VERSION and isinstance(raw.get("seen_anchors"), list):
        seen_set: set[str] = set()
        for item in raw["seen_anchors"]:
            if isinstance(item, str) and item and item not in seen_set:
                seen_clean.append(item)
                seen_set.add(item)
        if len(seen_clean) > SEEN_ANCHORS_CAP:
            seen_clean = seen_clean[-SEEN_ANCHORS_CAP:]
    return {
        "cache_version": _CACHE_VERSION,
        "seen_anchors": seen_clean,
        "last_prompt_sig": str(raw.get("last_prompt_sig") or ""),
        "fresh_sig": str(raw.get("fresh_sig") or ""),
        "nb_sig": str(raw.get("nb_sig") or ""),
        "nb_primary_sig": str(raw.get("nb_primary_sig") or ""),
        "nb_sec_sig": str(raw.get("nb_sec_sig") or ""),
        "tl_sig": str(raw.get("tl_sig") or ""),
        "drift_sig": str(raw.get("drift_sig") or ""),
        "turn_count": int(raw.get("turn_count") or 0),
        "last_reflect_ts": float(raw.get("last_reflect_ts") or 0.0),
        "last_graph_seq": int(raw.get("last_graph_seq") or 0),
    }, True


def _merge_seen(prev_seen: list[str], emitted_ids: list[str]) -> list[str]:
    out = list(prev_seen)
    present = set(out)
    for aid in emitted_ids:
        if aid not in present:
            out.append(aid)
            present.add(aid)
    return out[-SEEN_ANCHORS_CAP:] if len(out) > SEEN_ANCHORS_CAP else out


def _clip_delta_line(prefix: str, text: str, max_len: int) -> str:
    clean = " ".join((text or "").splitlines()).strip()
    if not clean:
        return ""
    if len(prefix) + len(clean) <= max_len:
        return prefix + clean
    avail = max_len - len(prefix) - 1
    return "" if avail < 6 else (prefix + clean[:avail].rstrip() + "…")


def _resolve_drift_hook() -> Callable[..., Any] | None:
    from rds.kernel import state as _state

    fn = _state.DEFAULT_REGISTRAR.get_hook("scan_upstream_drift")
    if callable(fn):
        return fn
    try:
        from rds.kernel.cli import ensure_hooks_registered

        ensure_hooks_registered()
        fn = _state.DEFAULT_REGISTRAR.get_hook("scan_upstream_drift")
    except Exception:
        fn = None
    return fn if callable(fn) else None


def _find_local_graph_dir(root: Path) -> Path | None:
    for s in ("context_graph", "graph"):
        try:
            if (root / ".rds" / s / "nodes.jsonl").is_file():
                return root / ".rds" / s
        except OSError:
            continue
    return None


def _local_reflection_nudge(turn_count: int, elapsed_min: float, *, drift_signals: list[str] | None = None) -> str:
    if turn_count < 12 or elapsed_min < 30.0:
        return ""
    extra = f" Active drift: {len(drift_signals)}." if drift_signals else ""
    return (
        f"[防局部凹部反思 · {turn_count}轮/{int(elapsed_min)}min]{extra} "
        "反思即加速器（禁停机空转）：直接锁定最简统一规律，连卡两轮禁叠局部补丁，"
        "立刻切向最高杠杆反例探针 / 角色解耦 / `rds zero-to-one` / `rds memory graph analogy` 并持续推进。"
    )


def build_brief(
    cwd: Path,
    *,
    prompt: str = "",
    profile_path: Path | None = None,
    session_id: str = "",
    delta_only: bool = False,
    same_prompt: bool = False,
) -> str:
    """Build project-scoped brief with full delta tracking, drift/timeline alerts, and cumulative anchor dedup."""
    prof = _profile.load_profile(profile_path) if profile_path else _load_profile_dict()
    root = _ws.find_project_root(cwd)
    title = str(prof.get("title") or "[Project Context Brief]")
    delta_hdr = str(prof.get("delta_header") or "[State Delta]")
    max_chars = max(400, int(prof.get("max_chars") or MAX_CHARS))
    kb_lbl = str(prof.get("knowledge_label") or "相关经验锚点：")
    cfile = _brief_cache_path(root, session_id) if session_id else None
    prev, has_prev = _load_brief_cache(cfile) if cfile is not None else ({}, False)
    is_delta = bool(session_id and delta_only and has_prev)
    p_sig, last_p_sig = _prompt_sig(prompt), str(prev.get("last_prompt_sig") or "")
    pre_sections: list[str] = []
    brief_cfg = _fs.read_json_safe(root / ".agents" / "brief.json") if (root / ".agents" / "brief.json").is_file() else None
    disable_kb = isinstance(brief_cfg, dict) and brief_cfg.get("knowledge") == []
    if isinstance(brief_cfg, dict) and isinstance(st_cfg := brief_cfg.get("status"), dict) and (st_rel := str(st_cfg.get("file") or "").strip()):
        st_txt = _read_text_clean(root / st_rel)
        if st_txt:
            s_mark, e_mark = str(st_cfg.get("start") or ""), str(st_cfg.get("end") or "")
            if s_mark and s_mark in st_txt:
                st_txt = st_txt.split(s_mark, 1)[1].split("\n", 1)[-1]
            if e_mark and e_mark in st_txt:
                st_txt = st_txt.split(e_mark, 1)[0]
            first_st = next((ln.strip().lstrip("-* ").strip() for ln in st_txt.splitlines() if ln.strip()), "")
            if first_st:
                pre_sections.append(f"Main: {first_st[:180]}")

    from rds.kernel import status as _status
    from rds.memory import frontier as _fr

    fresh = _status.scan_freshness(root, profile=prof, max_newer=4)
    if fresh.get("stale"):
        art_lines = [f"- `{a['path']}` ({a['mtime']}, {a['kind']})" + (f" — {a['headline']}" if a.get("headline") else "") for a in (fresh.get("newer_artifacts") or [])[:4]]
        hdr = f"[台账过期告警] {fresh['ref_ledger']} 落后 {fresh['ref_lag_hours']}h（先核更新一手产物，勿盲信旧摘要）" if fresh.get("ref_ledger") else "[台账过期告警] 存在更新的一手产物"
        pre_sections.append(hdr + ("\n" + "\n".join(art_lines) if art_lines else ""))

    local_gdir = _find_local_graph_dir(root)
    tl_lines, nb, nb_secondary = [], "", ""
    if local_gdir is None:
        tl_pack = _fr.build_timeline(root, profile=prof, hours=72, limit=4, include_artifacts=False)
        tl_events = [e for e in (tl_pack.get("events") or []) if e.get("source") in ("external_frontier", "timeline")][:4]
        fr_meta = tl_pack.get("frontier_freshness") or {}
        dig_obj = _fs.read_json_safe(root / ".rds" / "timeline_digest_last.json")
        dig_line = f"- [异步摘要 · {dig_obj.get('generated_at', '')}] {hl[:140]}" if (isinstance(dig_obj, dict) and (hl := str(((dig_obj.get("digest") or {}).get("headline") or "")).strip())) else ""
        if tl_events or fr_meta.get("stale") or dig_line:
            tl_lines = ([dig_line] if dig_line else []) + [f"- [{e['ts'][:10]} · {e['track']}] {e['summary'][:140]}" for e in tl_events]
            if fr_meta.get("stale"):
                tl_lines.append(f"- [STALE_FRONTIER] 外界前沿时间线已 {fr_meta['age_days']} 天未扫描，大改或立项前先跑 `rds frontier scan \"<topic>\" --days 90`")
            pre_sections.append("前沿时间线\n" + "\n".join(tl_lines))
        has_beliefs, has_notebook = (root / "BELIEFS.md").is_file(), (root / "NOTEBOOK.md").is_file()
        nb = _first_lines((root / "BELIEFS.md") if has_beliefs else (root / "NOTEBOOK.md"), max_lines=6, max_chars=360)
        nb_secondary = _first_lines(root / "NOTEBOOK.md", max_lines=4, max_chars=240) if (has_beliefs and has_notebook) else ""
        if nb:
            pre_sections.append(f"{str(prof.get('notebook_label') or 'BELIEFS / NOTEBOOK')}\n{nb}")

    fresh_sig = str(fresh.get("summary_line") or "")
    nb_primary_sig = hashlib.sha256(nb.encode("utf-8")).hexdigest()[:12] if nb else ""
    nb_sec_sig = hashlib.sha256(nb_secondary.encode("utf-8")).hexdigest()[:12] if nb_secondary else ""
    nb_combined = f"{nb}\n---\n{nb_secondary}" if nb_secondary else nb
    nb_sig = hashlib.sha256(nb_combined.encode("utf-8")).hexdigest()[:12] if nb_combined else ""
    first_tl = tl_lines[0] if tl_lines else ""
    tl_sig = hashlib.sha256(first_tl.encode("utf-8")).hexdigest()[:12] if first_tl else ""

    suppress = _should_suppress_anchors(prompt, root, same_prompt=same_prompt, last_prompt_sig=(last_p_sig if is_delta else ""))
    now_t = float(_now_ts())
    has_research = any((root / m).is_file() for m in ("GOAL.md", "NOTEBOOK.md", "BELIEFS.md", "program.json"))
    drift_fn = _resolve_drift_hook() if (has_research and not _is_rds_tool_repo_cached(str(root)) and not suppress) else None
    drift_info = drift_fn(root, now=now_t) if drift_fn is not None else {"signals": [], "drift_sig": ""}
    drift_signals: list[str] = list(drift_info.get("signals") or [])
    drift_sig = str(drift_info.get("drift_sig") or "")
    if drift_signals and not is_delta:
        pre_sections.append("上游方法/理论漂移信号\n" + "\n".join(f"- {s}" for s in drift_signals[:2]))

    raw_anchors = [] if (suppress or disable_kb) else select_empirical_anchors_detailed(
        query=prompt, project_root=root, profile=prof, limit=3, max_chars=_KB_STATEMENT_LIMIT, mode="hook"
    )
    prev_seen = list(prev.get("seen_anchors") or [])
    seen_set = set(prev_seen)
    unseen_pairs = [(aid, a) for a in raw_anchors if (aid := _anchor_identity(a)) not in seen_set]
    selected_pairs = unseen_pairs[:1] if is_delta else unseen_pairs[:3]

    if is_delta:
        delta_parts: list[str] = []

        def _delta_total(extra: str = "") -> int:
            items = [*delta_parts, extra] if extra else delta_parts
            return len(delta_hdr) + (1 + len("\n".join(items)) if items else 0)

        def _rem() -> int:
            return DELTA_MAX_CHARS - _delta_total() - 1

        next_fresh_sig = "" if not fresh_sig else (prev.get("fresh_sig") or "")
        if fresh_sig and fresh_sig != next_fresh_sig:
            line = _clip_delta_line("- [台账过期告警] ", fresh_sig, min(200, _rem()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_fresh_sig = fresh_sig
        next_nb_primary_sig = prev.get("nb_primary_sig") or ""
        next_nb_sec_sig = prev.get("nb_sec_sig") or ""
        if not next_nb_primary_sig and not next_nb_sec_sig and nb_sig and prev.get("nb_sig") == nb_sig:
            next_nb_primary_sig, next_nb_sec_sig = nb_primary_sig, nb_sec_sig
        prim_changed = bool(nb_primary_sig and nb_primary_sig != next_nb_primary_sig)
        sec_changed = bool(nb_sec_sig and nb_sec_sig != next_nb_sec_sig)
        nb_cap = 220 if (prim_changed and sec_changed) else 280
        if not nb_primary_sig:
            next_nb_primary_sig = ""
        elif prim_changed:
            line = _clip_delta_line("- [BELIEFS/NOTEBOOK 更新] ", nb, min(nb_cap, _rem()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_nb_primary_sig = nb_primary_sig
        if not nb_sec_sig:
            next_nb_sec_sig = ""
        elif sec_changed:
            line = _clip_delta_line("- [NOTEBOOK 更新] ", nb_secondary, min(nb_cap, _rem()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_nb_sec_sig = nb_sec_sig
        next_nb_sig = nb_sig if (next_nb_primary_sig == nb_primary_sig and next_nb_sec_sig == nb_sec_sig) else (prev.get("nb_sig") or "")
        next_tl_sig = "" if not tl_sig else (prev.get("tl_sig") or "")
        if tl_sig and tl_sig != next_tl_sig:
            line = _clip_delta_line("- [前沿时间线更新] ", first_tl, min(180, _rem()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_tl_sig = tl_sig
        emitted_ids: list[str] = []
        for aid, anc in selected_pairs:
            aline = _render_anchor_line(anc)
            if _delta_total(aline) <= DELTA_MAX_CHARS:
                delta_parts.append(aline)
                emitted_ids.append(aid)
                break
        next_drift_sig = "" if not drift_sig else (prev.get("drift_sig") or "")
        if drift_sig and drift_sig != next_drift_sig and drift_signals:
            dline = _clip_delta_line("- ", drift_signals[0], min(220, _rem()))
            if dline and _delta_total(dline) <= DELTA_MAX_CHARS:
                delta_parts.append(dline)
                next_drift_sig = drift_sig
        next_turns = int(prev.get("turn_count") or 0) + 1
        next_reflect_ts = float(prev.get("last_reflect_ts") or 0.0) or now_t
        if has_research and not _is_rds_tool_repo_cached(str(root)) and not suppress:
            elapsed_m = max(0.0, (now_t - next_reflect_ts) / 60.0)
            if nudge := _local_reflection_nudge(next_turns, elapsed_m, drift_signals=drift_signals):
                rline = _clip_delta_line("- ", nudge, min(240, _rem()))
                if rline and _delta_total(rline) <= DELTA_MAX_CHARS:
                    delta_parts.append(rline)
                    next_turns, next_reflect_ts = 0, now_t
        next_graph_seq = int(prev.get("last_graph_seq") or 0)
        if local_gdir is not None:
            from rds.memory import ctx_labels as _clb
            cur_gseq, g_lines = _clb.build_graph_delta_lines(local_gdir, next_graph_seq, limit=3)
            for gl in g_lines:
                clipped = _clip_delta_line("", gl, min(200, _rem()))
                if clipped and _delta_total(clipped) <= DELTA_MAX_CHARS:
                    delta_parts.append(clipped)
            next_graph_seq = max(next_graph_seq, cur_gseq)
        if cfile is not None:
            _fs.atomic_write_json(cfile, {
                "cache_version": _CACHE_VERSION, "seen_anchors": _merge_seen(prev_seen, emitted_ids),
                "last_prompt_sig": p_sig, "fresh_sig": next_fresh_sig, "nb_sig": next_nb_sig,
                "nb_primary_sig": next_nb_primary_sig, "nb_sec_sig": next_nb_sec_sig,
                "tl_sig": next_tl_sig, "drift_sig": next_drift_sig,
                "turn_count": next_turns, "last_reflect_ts": next_reflect_ts, "last_graph_seq": next_graph_seq,
            })
        return "" if not delta_parts else (delta_hdr + "\n" + "\n".join(delta_parts))

    reminder = str(prof.get("brief_reminder") or "")
    post_sections = [reminder] if reminder.strip() else []
    body_budget = max(120, max_chars - len(title) - 2)
    emitted_lines: list[str] = []
    emitted_ids = []
    for aid, anc in selected_pairs:
        cand_lines = [*emitted_lines, _render_anchor_line(anc)]
        kb_block = f"{kb_lbl}\n" + "\n".join(cand_lines)
        cand_body = "\n\n".join(s for s in [*pre_sections, kb_block, *post_sections] if s.strip())
        if len(cand_body) <= body_budget:
            emitted_lines = cand_lines
            emitted_ids.append(aid)
        else:
            break
    final_sections = list(pre_sections)
    if emitted_lines:
        final_sections.append(f"{kb_lbl}\n" + "\n".join(emitted_lines))
    final_sections.extend(post_sections)
    body = "\n\n".join(s for s in final_sections if s.strip())
    if len(body) > body_budget:
        body = body[: body_budget - 1].rstrip() + "…"
    init_gseq = 0
    if local_gdir is not None:
        from rds.memory import ctx_labels as _clb
        init_gseq, _ = _clb.build_graph_delta_lines(local_gdir, 10**12, limit=1)
    if cfile is not None:
        _fs.atomic_write_json(cfile, {
            "cache_version": _CACHE_VERSION, "seen_anchors": _merge_seen(prev_seen, emitted_ids),
            "last_prompt_sig": p_sig, "fresh_sig": fresh_sig, "nb_sig": nb_sig,
            "nb_primary_sig": nb_primary_sig, "nb_sec_sig": nb_sec_sig,
            "tl_sig": tl_sig, "drift_sig": drift_sig, "turn_count": 1, "last_reflect_ts": now_t,
            "last_graph_seq": init_gseq,
        })
    return "" if (local_gdir is not None and not body.strip()) else f"{title}\n\n{body}"


def build(cwd: Path, prompt: str = "", **kw: Any) -> str:
    return build_brief(Path(cwd), prompt=prompt, **kw)


def check_config(project_dir: Path) -> tuple[bool, list[str]]:
    root = Path(project_dir).resolve()
    if (bp := root / ".agents" / "brief.json").is_file():
        return (True, []) if isinstance(_fs.read_json_safe(bp), dict) else (False, [".agents/brief.json invalid JSON"])
    if any((root / m).exists() for m in (".rds/state.json", "GOAL.md", "BELIEFS.md", "NOTEBOOK.md", "program.json")):
        return True, []
    return False, [f"No .rds/state.json, GOAL.md, BELIEFS.md, or NOTEBOOK.md under {root}"]


def main_wake(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds memory wake", description="Emit <500-token SessionStart context pack.")
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--client", choices=("agy", "claude", "codex", "pi"), default="agy")
    ap.add_argument("--format", dest="fmt", choices=("hook", "text", "json"), default="text")
    ap.add_argument("--local-only", action="store_true", default=True)
    ap.add_argument("--no-refresh", action="store_true", default=True)
    ap.add_argument("--max-tokens", type=int, default=WAKE_DEFAULT_MAX_TOKENS)
    args = ap.parse_args(argv)
    wake = build_wake_context(args.root or Path.cwd(), max_tokens=min(499, max(64, args.max_tokens)), local_only=args.local_only, no_refresh=args.no_refresh)
    if args.fmt == "hook":
        print(json.dumps(format_wake_hook_payload(wake, client=args.client), ensure_ascii=False))
    elif args.fmt == "json":
        print(json.dumps(wake, ensure_ascii=False, indent=2))
    else:
        print(wake["text"])
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "wake":
        return main_wake(raw[1:])
    ap = argparse.ArgumentParser(prog="rds taste", description="Show primary-source scientific taste and empirical anchors.")
    ap.add_argument("--query", "-q", default="")
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--anchors", type=int, default=3)
    ap.add_argument("--check", nargs="?", const=Path("."), default=None, type=Path)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(raw)
    if args.check is not None:
        ok, issues = check_config(args.check)
        print("BRIEF_CHECK OK" if ok else "BRIEF_CHECK FAIL: " + "; ".join(issues))
        return 0 if ok else 1
    if args.json:
        print(json.dumps({"taste_path": str(resolve_taste_path(project_root=args.project)), "aphorisms": parse_aphorisms(load_taste_text(project_root=args.project)), "empirical_anchors": select_empirical_anchors(query=args.query, project_root=args.project, limit=args.anchors, mode="auto")}, ensure_ascii=False, indent=2))
    else:
        print(build_taste_block(query=args.query, project_root=args.project, compact=args.compact, anchor_limit=args.anchors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
