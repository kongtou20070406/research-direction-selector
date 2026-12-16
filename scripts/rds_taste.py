"""Load canonical scientific taste (primary-source aphorisms) and query-aware empirical anchors."""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import heapq
import json
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TASTE_PATH = REPO_ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
_ANTI_DEFAULT_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I)
_QUOTE_RE = re.compile(r"^-\s+\*\*([^*]+)\*\*([^:：]*)[:：]\s*(.+)$")

# --- Bilingual Tokenization & Concept Lexicon (universal ML/science only; zero private project names) ---
_ASCII_TERM_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")
_SCALE_ASCII_RE = re.compile(r"^(?:\d+(?:\.\d+)?[mbkt]|\d+[ld]|\d+x\d+)$")
_STRIP_PATH_FLAG_RE = re.compile(
    r"(?:^\s*/[a-zA-Z0-9_-]+(?:\s+[^\n]*)?$|[A-Za-z]:[\\/][^\s\"'`]+|(?:[\w.-]+[\\/])+[\w.-]+|"
    r"\b[\w.-]+\.(?:py|md|json|jsonl|tex|bib|sh|ps1|yml|yaml|toml|txt|csv|npz|pt|pth|ckpt)\b|--[a-zA-Z0-9][\w-]*)",
    re.I,
)
_WRITING_INTENT_RE = re.compile(
    r"(?:论文|摘要|引言|审稿|rebuttal|abstract).{0,24}(?:写作|重写|改写|润色|去\s*ai\s*味|rewrite|polish)"
    r"|(?:重写|改写|润色|rewrite|polish).{0,24}(?:论文|摘要|引言|abstract)",
    re.I | re.S,
)
_CROSS_PROJECT_STEMS = frozenset({"跨项目", "cross-project"})
_META_TAGS = frozenset({
    "反默认认知", "深度学习底层", "可更新", "core", "practice", "dead_end", "dead-end",
    "primitive", "asset", "hypothesis", "hypothesis-pending", "smoke", "isolation", "c0", "s@2",
})
_STOP_ASCII = frozenset(
    "ai pr ci id in ok okay no yes go do to of on or by is at as be it my we us py md sh an if up so the and for "
    "with that this from have are was were can not but all one two use run fix add get set new old now see try let "
    "how why what when where which who done help please just check update merge commit push pull test tests code "
    "file files script scripts hook hooks cli json jsonl yaml toml git pip npm pytest rds brief status compact "
    "preserve context slash command windows linux macos path env port docker http https url dir disk log logs "
    "colab hub daemon process ssh wsl branch main tag tags error warn info true false null none str int dict list "
    "bool scratch tmp temp cache config build debug readme rename folder bug diff patch copy sync lint router "
    "skill skills workflow workspace lock upgrade".split()
)
_SEARCH_ALLOW_SHORT_ASCII = frozenset({"ai", "kv", "gn", "rl", "lm", "lr"})
_STRONG_ASCII = frozenset(
    "jepa tta ttt lora rope muon scion kv sft rlvr triton lean4 cudagraph alibi rmsnorm mamba ssm ode pde gn mpc "
    "cem lqr vla vit moe bpe fp32 bf16 fp16 tf32 ddp gqa swa swa64 ffn mhsa kl nce fpo loca tacit polarreg "
    "deltanet smelt strm lyapunov clt tbptt oof ood erm flashattention flexattention cuda z3 sympy roofline "
    "rebuttal".split()
)
_WEAK_ASCII = frozenset(
    "scaling loss losses grad gradient gradients norm probe probes rollout residual residuals latent ablation "
    "ablations baseline baselines train training eval evaluation inference pretrain finetune finetuning "
    "pretraining distillation quantization pruning sparse sparsity attention transformer recurrent recurrence "
    "embedding embeddings logit logits softmax dropout activation activations manifold geometry drift convergence "
    "generalization overfit overfitting underfit collapse variance covariance spectral eigen eigenvalue singular "
    "tensor kernel kernels benchmark benchmarks dataset datasets synthetic counterfactual causal causality "
    "invariance invariant theorem lemma proof bound bounds stability reward rewards perplexity accuracy rmse mse "
    "mae nll optimizer warmup epoch epochs lr backprop autograd jacobian hessian mlp cnn rnn gnn vae gan diffusion "
    "autoregressive cosine regularization regularizer hyperparameter hyperparameters unsupervised supervised "
    "reinforcement representation representations whitening orthogonal orthogonality damping attractor "
    "extrapolation interpolation calibration uncertainty entropy hallucination alignment memorization forgetting "
    "grokking curriculum".split()
)
_STRONG_CJK = frozenset(
    "世界模型tta 世界模型 快权重 快偏置 潜推理 去对消 因果移植 梯度截断 测试时适应 测试期适应 测试期计算 "
    "论文写作 论文摘要 消融实验 状态追踪 零残差 流形几何 形式化验证 形式化边界 前向学习 无反传学习 "
    "键空间白化 有效感受野 观察者效应 不动点 信用分配 外推 反事实 防坍缩 在策略蒸馏 自博弈 扩散语言模型 "
    "缩放律 谱优化器 抽象推理 非侵入物理探针 乐观规划 跨局持续演化 参数化内化 冻结kv 零反传 吸引子 "
    "停机律 停机机制 线性探针 写作铁律 去ai味".split()
)
_WEAK_CJK = frozenset(
    "梯度 残差 门控 探针 收敛 泛化 掉点 训练 推理 摘要 流形 阻尼 正交 白化 微调 蒸馏 过拟合 坍缩 塌缩 "
    "漂移 缩放 算力 延迟 显存 审稿 引言 基线 对照 证伪 停机 循环 稀疏 量化 噪声 偏置 表征 规划 探索 奖励 "
    "边界 稳定性 压缩 遗忘 归因 接触 记忆 权重 对齐 采样 优化器 注意力 层数 深度 架构 损失 精度 预测 解码 "
    "插值 验证器 超网络 物理 几何 动力学 方程 写作".split()
)
_STOP_CJK = frozenset(
    "参数 优化 问题 方法 继续 测试 代码 看看 一下 帮我 顺便 觉得 知识 常识 反常识 反默认 认知 默认直觉 "
    "最新认知 钩子 需要 还有 修改 改下 改一下 修复 重构 提交 合并 配置 单测 路由 缓存 文件 脚本 函数 模块 "
    "工具 项目 仓库 工作 进展 状态 如何 怎么 什么 为什么 可以 没有 一个 这个 那个 我们 现在 应该 是不是 感觉 "
    "这里 那里 以及 或者 但是 如果 因为 所以 已经 还是 不要 不能 直接 完全 进行 使用 通过 关于 分析 检查 排查 "
    "处理 实现 增加 删除 调整 设置 更新 同步 展示 显示 输出 返回 支持 确保 保持 避免 防止 提供 目前 之前 之后 "
    "当前 再看 看下 看一下 帮看 请问 今天 明天 准备 运行 执行 开始 完成 好的 可以吗 行不行 没问题 就这样 "
    "下一步 知识库 经验 摘录 锚点 检索 注入 触发 去重 预算 上限 阈值 重写 改写 润色 论文 "
    "目录 临时 重命名 环境变量 守护进程 重启 端口 磁盘 报错 日志".split()
)
_STOP_CJK_SORTED = tuple(sorted(_STOP_CJK, key=len, reverse=True))
_VER_TAG_RE = re.compile(r"^v\d+[a-z]?$")
_CJK_FILLER_RE = re.compile(r"[的了把和与在对中里上下吗呢啊吧呀哦就也都还再又被让给向从到着过]+")
_SYNONYM_MAP = {"测试期适应": "测试时适应", "塌缩": "坍缩", "无反传学习": "前向学习", "论文摘要": "论文写作"}
_CONCEPT_ALIASES: dict[str, tuple[str, ...]] = {
    "论文写作": ("论文写作", "写作铁律", "去 ai 味", "去ai味", "摘要"),
    "测试时适应": ("测试时适应", "测试期适应", "tta"),
    "前向学习": ("前向学习", "前向无反传学习", "无反传学习"),
    "快权重": ("快权重", "快偏置", "快增量", "快适应"),
}

# --- Structural Parsing & Safe Excerpting Patterns ---
_HEADER_RE = re.compile(r"^\s*[\[【][^\]】\n]{0,100}[\]】]\s*")
_DEFAULT_RE = re.compile(r"(?:——|—|--)?\s*默认直觉\s*[:：]")
_LATEST_RE = re.compile(r"最新认知\s*[:：]")
_FOOTER_RE = re.compile(r"(?:[。；;]\s*|\n)前提\s*[:：]")
_CLAUSE_NUM_RE = re.compile(r"[（(]\s*([1-9]\d?)\s*[）)]")
_CLAUSE_PREFIX_OK = frozenset(" \t\r\n;；。！？!?:：,，—-")
_NUMBER_ATOM_RE = re.compile(
    r"(?:95%\s*CI\s*\[[^\]\n]{1,30}\]|CI\s*\[[^\]\n]{1,30}\]|"
    r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?:\s*[/±~～–-]\s*[+-]?\d+(?:\.\d+)?)?(?:%|％|[kKmMgGbB])?)"
)
_NEG_COND_RE = re.compile(
    r"(?:并非|仅当|除非|只有|不能|不可|无法|未能|未显著|并不|不是|不再|绝不|切忌|禁止|严禁|"
    r"不|未|无|仅|(?<![a-z])(?:only\s+if|fails\s+to|cannot|never|without|unless|not|no)(?![a-z]))",
    re.I,
)
_ABBREV_TAIL_RE = re.compile(r"(?:e\.g|i\.e|et\s+al|fig|eq|sec|vs|dr|prof|mr|mrs|no|ref|al|approx|est)$", re.I)

_KB_FILE_CACHE: dict[tuple[str, int, int], tuple[list["_KBEntry"], set[str], set[str]]] = {}
_KB_CACHE_MAX = 64


@dataclass(frozen=True)
class _Concept:
    term: str
    weight: int
    is_ascii: bool


@dataclass(frozen=True)
class _ParsedStatement:
    title: str
    has_structured: bool
    clauses: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _KBEntry:
    rid: str
    source: str
    date: str
    valid_date: str
    kind: str
    scope: str
    statement: str
    full_digest: str
    is_local: bool
    is_anti_default: bool
    parsed: _ParsedStatement
    h_text: str
    h_ascii: frozenset[str]
    s_text: str
    s_ascii: frozenset[str]
    clause_texts: tuple[str, ...]
    clause_asciis: tuple[frozenset[str], ...]
    all_searchable_text: str
    all_searchable_ascii: frozenset[str]
    raw_row: dict[str, Any]


def _nfkc_fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").casefold()


def _ascii_tokens(norm_text: str) -> frozenset[str]:
    return frozenset(m.group(0) for m in _ASCII_TERM_RE.finditer(norm_text))


def _is_valid_date(date_s: str, today: _dt.date) -> str:
    raw = (date_s or "").strip()[:10]
    try:
        return raw if len(raw) == 10 and _dt.date.fromisoformat(raw) <= today else ""
    except ValueError:
        return ""


def _load_profile_dict() -> dict:
    try:
        sdir = str(Path(__file__).resolve().parent)
        if sdir not in sys.path:
            sys.path.insert(0, sdir)
        import rds_profile
        prof = rds_profile.load_profile()
        return prof if isinstance(prof, dict) else {}
    except Exception:
        return {}


def resolve_taste_path(project_root: Path | None = None, profile: dict | None = None) -> Path:
    """Resolve personal or project TASTE.md override, falling back to canonical primary-source aphorisms."""
    if project_root:
        for cand in (project_root / "TASTE.md", project_root / ".rds" / "TASTE.md"):
            if cand.is_file():
                return cand
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    custom = prof.get("taste_file")
    if isinstance(custom, str) and custom.strip():
        p = Path(custom.strip())
        if not p.is_absolute() and isinstance(prof.get("private_refs_dir"), str):
            p = Path(prof["private_refs_dir"]).parent / p
        if p.is_file():
            return p
    return DEFAULT_TASTE_PATH


def parse_aphorisms(text: str) -> list[dict[str, str]]:
    """Extract structured {section, author, meta, quote} items from scientific-taste.md."""
    items: list[dict[str, str]] = []
    section = "Epistemology"
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        m = _QUOTE_RE.match(line)
        if m:
            items.append({"section": section, "author": m.group(1).strip(), "meta": m.group(2).strip(), "quote": m.group(3).strip()})
    return items


def load_taste_text(project_root: Path | None = None, profile: dict | None = None) -> str:
    try:
        return resolve_taste_path(project_root=project_root, profile=profile).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def _str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    return [val.strip()] if isinstance(val, str) and val.strip() else []


def _split_numbered_clauses(body: str) -> tuple[tuple[str, str], ...]:
    """Split numbered clauses ONLY when >=2 consecutive increasing markers exist; preserve original markers."""
    s = body.strip()
    if not s:
        return (("", ""),)

    def _ok_prefix(pos: int, require_boundary: bool) -> bool:
        if pos == 0:
            return True
        prev = s[pos - 1]
        if require_boundary:
            return prev in _CLAUSE_PREFIX_OK
        return not ((prev.isascii() and (prev.isalnum() or prev == "_")) or ("\u0370" <= prev <= "\u03ff") or prev in "'’")

    def _find_chain(require_boundary: bool) -> list[tuple[int, int, int, str]]:
        cands = [
            (m.start(), m.end(), int(m.group(1)), m.group(0))
            for m in _CLAUSE_NUM_RE.finditer(s)
            if int(m.group(1)) <= 30 and _ok_prefix(m.start(), require_boundary)
        ]
        best: list[tuple[int, int, int, str]] = []
        for i, first in enumerate(cands):
            chain, expected = [first], first[2] + 1
            for nxt in cands[i + 1 :]:
                if nxt[2] == expected and nxt[0] > chain[-1][1]:
                    chain.append(nxt)
                    expected += 1
            if len(chain) >= 2 and (len(chain), int(chain[0][2] == 1), -chain[0][0]) > (
                len(best), int(bool(best) and best[0][2] == 1), -(best[0][0] if best else 10**9)
            ):
                best = chain
        return best

    chain = _find_chain(True) or _find_chain(False)
    if len(chain) < 2:
        return (("", s),)
    clauses = [
        (marker, seg)
        for i, (start, _end, _num, marker) in enumerate(chain)
        if (seg := s[start : (chain[i + 1][0] if i + 1 < len(chain) else len(s))].strip())
    ]
    prefix = s[: chain[0][0]].strip()
    if prefix and len(prefix) >= 8 and clauses:
        clauses.insert(0, ("", prefix))
    return tuple(clauses) or (("", s),)


def _parse_statement(statement: str) -> _ParsedStatement:
    """Parse structured anti-default or plain numbered statements on original text (no NFKC offset shift)."""
    raw = (statement or "").strip()
    if not raw:
        return _ParsedStatement(title="", has_structured=False, clauses=(("", ""),))
    m_hdr = _HEADER_RE.match(raw)
    rest = raw[m_hdr.end() :].strip() if m_hdr else raw
    m_lat, m_def = _LATEST_RE.search(raw), _DEFAULT_RE.search(raw)
    if m_lat:
        hdr_end = m_hdr.end() if m_hdr else 0
        title_end = m_def.start() if (m_def and hdr_end <= m_def.start() < m_lat.start()) else m_lat.start()
        title = raw[hdr_end:title_end].strip(" —-–:：")
        body = raw[m_lat.end() :].strip()
        m_ft = _FOOTER_RE.search(body)
        if m_ft and m_ft.start() >= 20:
            body = body[: m_ft.start() + 1].strip()
        return _ParsedStatement(title=title, has_structured=True, clauses=_split_numbered_clauses(body))
    clauses = _split_numbered_clauses(rest)
    title = ""
    if len(clauses) >= 2 and clauses[0][0] == "":
        title, clauses = clauses[0][1].rstrip("：:—-– "), clauses[1:]
    return _ParsedStatement(title=title, has_structured=False, clauses=clauses)


def _is_dynamic_tag_allowed(norm_tag: str) -> bool:
    if len(norm_tag) < 2 or len(norm_tag) > 24 or norm_tag.isdigit():
        return False
    if norm_tag in _META_TAGS or norm_tag in _STOP_CJK or norm_tag in _STOP_ASCII:
        return False
    return not norm_tag.startswith(("card/", "card-", "stage", "track-", "v1", "v2", "v3", "v4", "v5"))


def _load_kb_file_cached(path: Path) -> tuple[list[_KBEntry], set[str], set[str]]:
    if not path.is_file():
        return [], set(), set()
    try:
        st = path.stat()
        key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
        if key in _KB_FILE_CACHE:
            return _KB_FILE_CACHE[key]
        raw_lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return [], set(), set()

    today = _dt.date.today()
    is_local = path.stem.strip().casefold() not in _CROSS_PROJECT_STEMS
    entries, dyn_cjk, dyn_ascii = [], set(), set()
    for line in raw_lines:
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if not isinstance(obj, dict) or str(obj.get("status", "active")).lower() != "active" or str(obj.get("superseded_by") or "").strip():
            continue
        stmt = str(obj.get("statement") or "").strip()
        if not stmt or "待结卡" in stmt:
            continue
        rid, src_name = str(obj.get("id") or "").strip(), str(obj.get("source") or path.stem).strip()
        date_s = str(obj.get("date") or obj.get("updated_at") or "").strip()[:10]
        clean_tags: list[str] = []
        for tg in _str_list(obj.get("tags")):
            nt = _nfkc_fold(tg)
            if not _is_dynamic_tag_allowed(nt):
                continue
            clean_tags.append(nt)
            if _CJK_RUN_RE.search(nt):
                dyn_cjk.add(nt)
            else:
                toks = [tok for tok in _ASCII_TERM_RE.findall(nt) if len(tok) >= 2 and not tok.isdigit()]
                if len(toks) == 1 and len(toks[0]) >= 3 and toks[0] not in _STOP_ASCII and toks[0] not in _WEAK_ASCII and not _VER_TAG_RE.match(toks[0]):
                    dyn_ascii.add(toks[0])

        parsed = _parse_statement(stmt)
        h_text, s_text = _nfkc_fold(" ".join([parsed.title, *clean_tags])), _nfkc_fold(str(obj.get("scope") or "").strip())
        clause_texts = tuple(_nfkc_fold(ct) for _, ct in parsed.clauses)
        h_ascii, s_ascii = _ascii_tokens(h_text), _ascii_tokens(s_text)
        clause_asciis = tuple(_ascii_tokens(ct) for ct in clause_texts)
        all_ascii = h_ascii.union(s_ascii, *clause_asciis)
        entries.append(_KBEntry(
            rid=rid, source=src_name, date=date_s, valid_date=_is_valid_date(date_s, today),
            kind=str(obj.get("kind") or "").strip(), scope=str(obj.get("scope") or "").strip(),
            statement=stmt, full_digest=hashlib.sha256(stmt.encode("utf-8")).hexdigest()[:16],
            is_local=is_local, is_anti_default=bool(_ANTI_DEFAULT_RE.search(stmt)), parsed=parsed,
            h_text=h_text, h_ascii=h_ascii, s_text=s_text, s_ascii=s_ascii,
            clause_texts=clause_texts, clause_asciis=clause_asciis,
            all_searchable_text="\n".join([h_text, s_text, *clause_texts]),
            all_searchable_ascii=all_ascii, raw_row=obj,
        ))
    if len(_KB_FILE_CACHE) >= _KB_CACHE_MAX:
        _KB_FILE_CACHE.clear()
    _KB_FILE_CACHE[key] = (entries, dyn_cjk, dyn_ascii)
    return entries, dyn_cjk, dyn_ascii


def _read_jsonl(path: Path) -> list[dict]:
    """Read active non-superseded JSONL rows (legacy compatibility helper)."""
    return [{**ent.raw_row, "_kb_source": ent.raw_row.get("_kb_source", ent.source)} for ent in _load_kb_file_cached(path)[0]]


def discover_kb_files(project_root: Path | None = None, profile: dict | None = None) -> list[Path]:
    """Find project, shared-root sub-line, and cross-project knowledge JSONL registries."""
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        rp = p.resolve()
        if rp.is_file() and rp not in seen:
            seen.add(rp)
            found.append(rp)

    if project_root:
        for rel in ("knowledge.jsonl", "ledger/knowledge.jsonl", ".rds/knowledge.jsonl"):
            _add(project_root / rel)
        try:
            sdir = str(Path(__file__).resolve().parent)
            if sdir not in sys.path:
                sys.path.insert(0, sdir)
            import rds_freshness

            for ent in rds_freshness.discover_shared_root_projects(project_root, profile=prof):
                if isinstance(ent.get("kb_path"), Path):
                    _add(ent["kb_path"])
        except Exception:
            pass

    vault_raw = prof.get("vault")
    if isinstance(vault_raw, str) and vault_raw.strip():
        v = Path(vault_raw.strip())
        for data_dir in (v / "知识库" / "_数据", v / "knowledge" / "_data"):
            if not data_dir.is_dir():
                continue
            if project_root and project_root.name:
                _add(data_dir / f"{project_root.name}.jsonl")
            for cross in ("跨项目.jsonl", "cross-project.jsonl"):
                _add(data_dir / cross)
    return found


def _extract_concepts(
    query: str, *, mode: str = "hook", dyn_cjk: set[str] | frozenset[str] = frozenset(),
    dyn_ascii: set[str] | frozenset[str] = frozenset(), seeded_only: bool = False,
) -> list[_Concept]:
    """Extract up to 16 deduplicated bilingual concepts (NFKC-folded, longest-match CJK, non-alnum ASCII)."""
    raw_q = (query or "").strip()
    if not raw_q:
        return []
    cleaned = _STRIP_PATH_FLAG_RE.sub(" ", raw_q) if mode == "hook" else raw_q
    norm = _nfkc_fold(cleaned)
    if not norm.strip():
        return []
    found: dict[str, _Concept] = {}

    def _add(term: str, weight: int, is_ascii: bool) -> None:
        t = _SYNONYM_MAP.get(term, term)
        if not t or t in _STOP_CJK or (is_ascii and t in _STOP_ASCII and not (mode != "hook" and t in _SEARCH_ALLOW_SHORT_ASCII)):
            return
        if t not in found or weight > found[t].weight:
            found[t] = _Concept(term=t, weight=weight, is_ascii=is_ascii)

    if _WRITING_INTENT_RE.search(cleaned):
        _add("论文写作", 4, False)
    for m in _ASCII_TERM_RE.finditer(norm):
        tok = m.group(0)
        if len(tok) < 2 or tok.isdigit():
            continue
        if tok in _STOP_ASCII:
            if mode != "hook" and tok in _SEARCH_ALLOW_SHORT_ASCII:
                _add(tok, 2, True)
        elif tok in _STRONG_ASCII or _SCALE_ASCII_RE.match(tok) or (tok in dyn_ascii and tok not in _WEAK_ASCII):
            _add(tok, 4, True)
        elif tok in _WEAK_ASCII or (not seeded_only and len(tok) >= 3):
            _add(tok, 2, True)

    cjk_lex = {t: 2 for t in _WEAK_CJK}
    for t in dyn_cjk:
        if t not in _STOP_CJK and len(t) >= 2:
            cjk_lex[t] = max(cjk_lex.get(t, 0), 4 if len(t) >= 3 else 2)
    cjk_lex.update({t: 4 for t in _STRONG_CJK})
    for t, w in cjk_lex.items():
        if not t.isascii() and any("a" <= ch <= "z" or "0" <= ch <= "9" for ch in t) and t in norm:
            _add(t, w, False)

    pure_cjk = sorted((t for t in cjk_lex if _CJK_RUN_RE.fullmatch(t)), key=len, reverse=True)
    for run_m in _CJK_RUN_RE.finditer(norm):
        run = run_m.group(0)
        n, used = len(run), [False] * len(run)
        for terms, record in ((pure_cjk, True), (_STOP_CJK_SORTED, False)):
            for term in terms:
                tl = len(term)
                if tl > n:
                    continue
                pos = 0
                while (idx := run.find(term, pos)) >= 0:
                    if not any(used[idx : idx + tl]):
                        used[idx : idx + tl] = [True] * tl
                        if record:
                            _add(term, cjk_lex[term], False)
                    pos = idx + 1
        if seeded_only:
            continue
        i = 0
        while i < n:
            if used[i]:
                i += 1
                continue
            j = i
            while j < n and not used[j]:
                j += 1
            for piece in _CJK_FILLER_RE.split(run[i:j]):
                piece = piece.strip()
                if piece and piece not in _STOP_CJK:
                    if 2 <= len(piece) <= 8:
                        _add(piece, 2, False)
                    elif mode != "hook" and len(piece) > 8:
                        _add(piece[:8], 2, False)
            i = j

    kept: list[_Concept] = []
    for c in sorted(found.values(), key=lambda c: (-c.weight, -len(c.term), c.term)):
        if any(c.term != k.term and c.term in k.term and (c.is_ascii == k.is_ascii or not c.is_ascii) for k in kept):
            continue
        kept.append(c)
        if len(kept) >= 16:
            break
    return kept


def has_research_intent(prompt: str) -> bool:
    """O(1) zero-IO check whether prompt carries seeded ML/research intent after stripping paths/flags."""
    raw = (prompt or "").strip()
    if not raw:
        return False
    concepts = _extract_concepts(raw, mode="hook", seeded_only=True)
    return sum(1 for c in concepts if c.weight >= 4) >= 1 or sum(1 for c in concepts if c.weight == 2) >= 2


def _concept_in_zone(c: _Concept, text: str, ascii_set: frozenset[str]) -> bool:
    if c.is_ascii:
        return c.term in ascii_set
    if c.term in text:
        return True
    aliases = _CONCEPT_ALIASES.get(c.term)
    return bool(aliases and any((a in ascii_set) if a.isascii() else (a in text) for a in aliases))


def _score_entry_clauses(entry: _KBEntry, concepts: Sequence[_Concept]) -> tuple[float, int, int, int]:
    """Return (R, strong_hits, distinct_hits, best_clause_idx) using zone-weighted per-clause top-3."""
    if not concepts:
        return 0.0, 0, 0, 0
    active = [c for c in concepts if _concept_in_zone(c, entry.all_searchable_text, entry.all_searchable_ascii)]
    if not active:
        return 0.0, 0, 0, 0
    shared = [
        1.50 if _concept_in_zone(c, entry.h_text, entry.h_ascii)
        else (1.15 if _concept_in_zone(c, entry.s_text, entry.s_ascii) else 0.0)
        for c in active
    ]
    best = (-1.0, 0, 0, 0)
    best_ci = 0
    for ci, (ctext, cascii) in enumerate(zip(entry.clause_texts, entry.clause_asciis)):
        contribs = [
            (c.weight * m, c.weight)
            for c, sm in zip(active, shared)
            if (m := (1.0 if (sm < 1.0 and _concept_in_zone(c, ctext, cascii)) else sm)) > 0.0
        ]
        if not contribs:
            continue
        contribs.sort(key=lambda x: x[0], reverse=True)
        cand = (sum(v for v, _ in contribs[:3]), sum(1 for _, w in contribs if w >= 4), len(contribs), -ci)
        if cand > best:
            best, best_ci = cand, ci
    return (0.0, 0, 0, 0) if best[0] < 0.0 else (best[0], best[1], best[2], best_ci)


def _protected_spans(text: str) -> list[tuple[int, int]]:
    spans = [(m.start(), m.end()) for m in _NUMBER_ATOM_RE.finditer(text)]
    spans.extend((m.start(), min(len(text), m.end() + 6)) for m in _NEG_COND_RE.finditer(text))
    return spans


def _is_cut_safe(pos: int, spans: Sequence[tuple[int, int]]) -> bool:
    return not any(a < pos < b for a, b in spans)


def _split_segments(text: str, mode: str) -> list[tuple[int, int]]:
    """Split text into sentence/semicolon/comma segments while respecting decimals, ratios, and abbreviations."""
    n = len(text)
    if n == 0:
        return []
    cuts = [0]
    spans = _protected_spans(text)
    if mode == "sentence":
        for i, ch in enumerate(text):
            if ch in "。！？!?":
                end = i + 1
                while end < n and text[end] in "”’」』)）":
                    end += 1
                if _is_cut_safe(end, spans):
                    cuts.append(end)
            elif ch == ".":
                prev_ch, next_ch = (text[i - 1] if i > 0 else ""), (text[i + 1] if i + 1 < n else "")
                if (prev_ch.isdigit() and next_ch.isdigit()) or (next_ch and not next_ch.isspace() and next_ch not in "\"')）】"):
                    continue
                if not _ABBREV_TAIL_RE.search(text[max(0, i - 10) : i]) and _is_cut_safe(i + 1, spans):
                    cuts.append(i + 1)
    else:
        delims = ";；\n" if mode == "semicolon" else ",，、"
        cuts.extend(i + 1 for i, ch in enumerate(text) if ch in delims and _is_cut_safe(i + 1, spans))
    cuts.append(n)
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if b > a and text[a:b].strip()] or [(0, n)]


def _hit_positions_in_text(text: str, concepts: Sequence[_Concept]) -> list[tuple[int, int, int]]:
    if not concepts or not text:
        return []
    hits: list[tuple[int, int, int]] = []
    low = text.lower()
    for c in concepts:
        for t in _CONCEPT_ALIASES.get(c.term, (c.term,)):
            if t.isascii():
                m = re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text, re.I)
                if m:
                    hits.append((m.start(), m.end(), c.weight))
                    break
            elif (idx := low.find(t)) >= 0:
                hits.append((idx, idx + len(t), c.weight))
                break
    hits.sort(key=lambda x: (-x[2], x[0]))
    return hits


def _fit_single_clause(
    clause_text: str, concepts: Sequence[_Concept], budget: int, *, marker: str = "", hook_mode: bool = False
) -> str:
    """Fit one clause inside `budget` via sentence -> semicolon -> comma -> safe window degradation."""
    s = clause_text.strip()
    if budget <= 0:
        return ""
    if len(s) <= budget:
        return s

    lead_prefix, work = "", s
    if marker and s.startswith(marker) and len(marker) + 1 < budget - 8:
        lead_prefix, work = marker + " ", s[len(marker) :].lstrip()
    eff_budget = budget - len(lead_prefix)
    if eff_budget <= 2:
        return "" if hook_mode else (s[: max(0, budget - 1)] + "…" if budget >= 2 else "…")

    for seg_mode in ("sentence", "semicolon", "comma"):
        segs = _split_segments(work, seg_mode)
        if len(segs) <= 1 and len(work) > eff_budget:
            continue
        scored = [
            (sum(c.weight for c in concepts if _concept_in_zone(c, (sn := _nfkc_fold(work[a:b].strip())), _ascii_tokens(sn))), idx, a, b)
            for idx, (a, b) in enumerate(segs)
        ]
        _, best_i, a_cur, b_cur = max(scored, key=lambda x: (x[0], -x[1]))
        r_idx = l_idx = best_i
        while r_idx + 1 < len(segs):
            cand = work[a_cur : segs[r_idx + 1][1]].strip()
            if len(cand) + int(a_cur > 0) + int(segs[r_idx + 1][1] < len(work)) <= eff_budget:
                r_idx += 1
                b_cur = segs[r_idx][1]
            else:
                break
        while l_idx > 0:
            cand = work[segs[l_idx - 1][0] : b_cur].strip()
            if len(cand) + int(segs[l_idx - 1][0] > 0) + int(b_cur < len(work)) <= eff_budget:
                l_idx -= 1
                a_cur = segs[l_idx][0]
            else:
                break
        piece = work[a_cur:b_cur].strip()
        out = f"{lead_prefix}{'…' if a_cur > 0 else ''}{piece}{'…' if b_cur < len(work) else ''}"
        if len(out) <= budget and len(piece) >= 6:
            return out

    spans = _protected_spans(work)
    hits = _hit_positions_in_text(work, concepts)
    win_len = eff_budget - 2
    if win_len >= 12:
        start = max(0, (hits[0][0] if hits else 0) - win_len // 3)
        end = min(len(work), start + win_len)
        start = max(0, end - win_len)
        while start > 0 and (not _is_cut_safe(start, spans) or (work[start - 1].isalnum() and work[start].isalnum())):
            start -= 1
            if end - start > win_len:
                end -= 1
        while end < len(work) and (not _is_cut_safe(end, spans) or (work[end - 1].isalnum() and work[end].isalnum())):
            end -= 1
        if end > start + 6:
            tail_chk = work[max(start, end - 6) : end]
            m_neg = _NEG_COND_RE.search(tail_chk)
            if m_neg and m_neg.end() == len(tail_chk):
                end = max(start, end - (len(tail_chk) - m_neg.start()))
            seg = work[start:end].strip()
            if len(seg) >= 6:
                out = f"{lead_prefix}{'…' if start > 0 else ''}{seg}{'…' if end < len(work) else ''}"
                if len(out) <= budget:
                    return out
    return "" if hook_mode else ("…" if budget == 1 else s[: budget - 1].rstrip() + "…")


def _format_anchor_excerpt(
    statement: str,
    query_tokens: Sequence[_Concept] | Sequence[str] | str,
    max_chars: int,
    *,
    source: str = "",
    rid: str = "",
    hook_mode: bool = False,
    _parsed: _ParsedStatement | None = None,
) -> str:
    """Query-aware clause excerpting preserving clause numbers, numbers/negations, and strict <=max_chars cap."""
    raw = (statement or "").strip()
    if not raw or max_chars <= 0 or len(raw) <= max_chars:
        return raw

    if isinstance(query_tokens, str):
        concepts = _extract_concepts(query_tokens, mode="hook" if hook_mode else "search")
    elif query_tokens and isinstance(query_tokens[0], _Concept):
        concepts = list(query_tokens)  # type: ignore[arg-type]
    else:
        concepts = _extract_concepts(" ".join(str(x) for x in query_tokens), mode="hook" if hook_mode else "search")

    parsed = _parsed if _parsed is not None else _parse_statement(raw)
    clauses = parsed.clauses
    clause_norms = [_nfkc_fold(ct) for _, ct in clauses]
    clause_ascs = [_ascii_tokens(cn) for cn in clause_norms]
    # Prefer concepts NOT already covered verbatim by the shared title when ranking body clauses.
    title_norm = _nfkc_fold(parsed.title)
    title_asc = _ascii_tokens(title_norm)
    clause_scores: list[tuple[int, int, int, set[str]]] = []  # (raw_score, body_specific_score, idx, hit_terms)
    for idx, (cn, ca) in enumerate(zip(clause_norms, clause_ascs)):
        matched = sorted(((c.weight, c.term, c) for c in concepts if _concept_in_zone(c, cn, ca)), key=lambda x: (-x[0], x[1]))
        raw_sc = sum(w for w, _, _ in matched[:3])
        # A concept matches the title directly only if its primary term (not an alias) appears in the title.
        spec_sc = sum(
            w for w, _, c in matched[:3]
            if not ((c.term in title_asc) if c.is_ascii else (c.term in title_norm))
        )
        clause_scores.append((raw_sc, spec_sc, idx, {t for _, t, _ in matched}))

    best_sc, _best_sp, best_idx, best_terms = max(clause_scores, key=lambda x: (x[0], x[1], -x[2]))
    if best_sc == 0:
        best_idx, best_terms = 0, set()

    pointer = f"（全文见 {source}:{rid}）" if (source and rid) else ""
    if len(pointer) + 16 > max_chars:
        pointer = ""
    title_budget = min(36, max_chars // 6) if parsed.title else 0
    title, sep = "", ""
    if parsed.title and title_budget >= 4:
        t_raw = parsed.title.strip()
        title = t_raw if len(t_raw) <= title_budget else t_raw[: max(2, title_budget - 1)].rstrip("，,、:：—- ") + "…"
        sep = "——"
        if len(title) + len(sep) + len(pointer) + 24 > max_chars:
            title, sep = "", ""

    body_budget = max_chars - len(title) - len(sep) - len(pointer)
    if body_budget < 12 and title:
        title, sep, body_budget = "", "", max_chars - len(pointer)
    if body_budget < 12 and pointer:
        pointer, body_budget = "", max_chars

    chosen_indices = [best_idx]
    if len(clauses) > 1:
        second_cands = [
            (
                sum(c.weight for c in concepts if c.term in (hterms - best_terms)),
                sum(
                    c.weight for c in concepts
                    if c.term in (hterms - best_terms) and not ((c.term in title_asc) if c.is_ascii else (c.term in title_norm))
                ),
                sc,
                -idx,
            )
            for sc, _spec_sc, idx, hterms in clause_scores
            if idx != best_idx and sc > 0 and (hterms - best_terms)
        ]
        if second_cands:
            second_cands.sort(reverse=True)
            pair = sorted([best_idx, -second_cands[0][3]])
            joiner = " … " if pair[1] - pair[0] > 1 else " "
            pair_text = joiner.join(clauses[i][1].strip() for i in pair)
            if len(pair_text) <= body_budget:
                chosen_indices = pair
            elif body_budget >= 120:
                b1 = min(len(clauses[pair[0]][1].strip()), body_budget // 2 - 2)
                b2 = body_budget - b1 - len(joiner)
                p1 = _fit_single_clause(clauses[pair[0]][1], concepts, b1, marker=clauses[pair[0]][0], hook_mode=True)
                p2 = _fit_single_clause(clauses[pair[1]][1], concepts, b2, marker=clauses[pair[1]][0], hook_mode=True)
                if p1 and p2 and len(p1) + len(joiner) + len(p2) <= body_budget:
                    out = f"{title}{sep}{p1}{joiner}{p2}{pointer}"
                    if len(out) <= max_chars:
                        return out

    if len(chosen_indices) == 2:
        joiner = " … " if chosen_indices[1] - chosen_indices[0] > 1 else " "
        body_out = joiner.join(clauses[i][1].strip() for i in chosen_indices)
    else:
        mk, ctxt = clauses[best_idx]
        body_out = _fit_single_clause(ctxt, concepts, body_budget, marker=mk, hook_mode=hook_mode)
        if not body_out:
            return "" if hook_mode else ("…" if max_chars == 1 else raw[: max_chars - 1].rstrip() + "…")

    out = f"{title}{sep}{body_out}{pointer}"
    if len(out) > max_chars:
        out = f"{body_out}{pointer}" if title else out
        if len(out) > max_chars:
            out = "" if hook_mode else body_out[:max_chars]
    return out


def _recency_bonus(date_str: str, today: _dt.date) -> int:
    valid = _is_valid_date(date_str, today)
    if not valid:
        return 0
    age = (today - _dt.date.fromisoformat(valid)).days
    return 3 if age <= 3 else (1 if age <= 7 else 0)


def _anchor_record(ent: _KBEntry, stmt: str, score: float) -> dict[str, Any]:
    return {
        "id": ent.rid, "source": ent.source, "date": ent.date, "kind": ent.kind, "scope": ent.scope,
        "statement": stmt, "_full_digest": ent.full_digest, "_is_local": ent.is_local, "_score": float(score),
    }


def select_empirical_anchors_detailed(
    *, query: str = "", project_root: Path | None = None, profile: dict | None = None,
    kb_files: list[Path] | None = None, limit: int = 3, max_chars: int = 0, mode: str = "auto",
) -> list[dict[str, Any]]:
    """Internal detailed selector returning 6 public fields + `_full_digest`, `_is_local`, `_score`."""
    if limit <= 0:
        return []
    raw_query = (query or "").strip()
    eff_mode = (mode or "auto").strip().lower()
    if eff_mode == "auto":
        eff_mode = "browse" if not raw_query else "search"
    if eff_mode not in ("hook", "search", "browse"):
        raise ValueError(f"Invalid anchor selection mode: {mode!r}")
    if eff_mode in ("hook", "search") and not raw_query:
        return []

    files = kb_files if kb_files is not None else discover_kb_files(project_root=project_root, profile=profile)
    all_entries: list[_KBEntry] = []
    dyn_cjk, dyn_ascii = set(), set()
    for p in files:
        ents, dc, da = _load_kb_file_cached(p)
        all_entries.extend(ents)
        dyn_cjk.update(dc)
        dyn_ascii.update(da)
    if not all_entries:
        return []

    today = _dt.date.today()
    if eff_mode == "browse":
        browse_scored = [
            (sc + _recency_bonus(ent.date, today), ent.valid_date, ent.source.casefold(), ent.rid, ent)
            for ent in all_entries
            if (sc := (6 if ent.is_anti_default else 0) + (2 if ent.kind in ("dead_end", "primitive") else 0)) > 0
        ]
        browse_scored.sort(key=lambda x: (-x[0], -int(x[1].replace("-", "") or "0"), x[2], x[3]))
        out, seen_keys = [], set()
        for sc, _, src_cf, rid, ent in browse_scored:
            if rid and (src_cf, rid) in seen_keys:
                continue
            if rid:
                seen_keys.add((src_cf, rid))
            stmt_out = _format_anchor_excerpt(ent.statement, (), max_chars, source=ent.source, rid=ent.rid, hook_mode=False, _parsed=ent.parsed)
            out.append(_anchor_record(ent, stmt_out, sc))
            if len(out) >= limit:
                break
        return out

    concepts = _extract_concepts(raw_query, mode=eff_mode, dyn_cjk=dyn_cjk, dyn_ascii=dyn_ascii)
    if not concepts:
        return []
    qualified = []
    for ent in all_entries:
        r_score, strong_hits, distinct_hits, _ = _score_entry_clauses(ent, concepts)
        if eff_mode == "hook":
            if not (r_score >= 4.0 and (strong_hits >= 1 or distinct_hits >= 2)):
                continue
        elif not (r_score >= 2.0 and distinct_hits >= 1):
            continue
        tier = 3 if r_score >= 8.0 else (2 if r_score >= 6.0 else 1)
        rk = (tier, int(ent.is_local), round(r_score, 4), strong_hits, distinct_hits, ent.valid_date, int(ent.is_anti_default or ent.kind in ("dead_end", "primitive")))
        qualified.append((rk, (ent.source.casefold(), ent.rid), ent, r_score))
    if not qualified:
        return []

    def _sort_key(item):
        rk, tie, _, _ = item
        return (-rk[0], -rk[1], -rk[2], -rk[3], -rk[4], -(int(rk[5].replace("-", "")) if rk[5] else 0), -rk[6], tie[0], tie[1])

    heap = [(_sort_key(item), idx, item) for idx, item in enumerate(qualified)]
    heapq.heapify(heap)
    has_local = any(item[2].is_local for item in qualified)
    out_items, seen_dedup, cross_emitted = [], set(), 0
    while heap:
        _, _, (_rk, tie, ent, r_score) = heapq.heappop(heap)
        if ent.rid and tie in seen_dedup:
            continue
        if ent.rid:
            seen_dedup.add(tie)
        if eff_mode == "hook" and has_local and not ent.is_local and cross_emitted >= 1:
            continue
        excerpt = _format_anchor_excerpt(ent.statement, concepts, max_chars, source=ent.source, rid=ent.rid, hook_mode=(eff_mode == "hook"), _parsed=ent.parsed)
        if not excerpt:
            continue
        cross_emitted += int(not ent.is_local)
        out_items.append(_anchor_record(ent, excerpt, r_score))
        if len(out_items) >= limit:
            break
    return out_items


def select_empirical_anchors(
    *, query: str = "", project_root: Path | None = None, profile: dict | None = None,
    kb_files: list[Path] | None = None, limit: int = 3, max_chars: int = 0, mode: str = "auto",
) -> list[dict[str, str]]:
    """Return empirical counter-intuition / dead-end / primitive anchors (6 public keys; max_chars<=0 keeps full text)."""
    return [
        {k: d[k] for k in ("id", "source", "date", "kind", "scope", "statement")}
        for d in select_empirical_anchors_detailed(
            query=query, project_root=project_root, profile=profile, kb_files=kb_files, limit=limit, max_chars=max_chars, mode=mode
        )
    ]


def extract_clinical_core(text: str) -> str:
    """Extract the compact 3-anchor Clinical Core section (## 0. Clinical Core ...) if present."""
    lines: list[str] = []
    in_core = False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("## "):
            if in_core:
                break
            if "clinical core" in s.lower():
                in_core = True
                continue
        elif in_core:
            lines.append(raw.rstrip())
    return "\n".join(lines).strip()


def build_taste_block(
    *,
    query: str = "",
    project_root: Path | None = None,
    profile: dict | None = None,
    compact: bool = False,
    anchor_limit: int = 3,
) -> str:
    """Compile primary-source scientific taste + empirical anchors for any agent."""
    raw = load_taste_text(project_root=project_root, profile=profile)
    parts: list[str] = []
    if compact:
        core = extract_clinical_core(raw)
        if core:
            parts.extend(["Epistemic Priors (3-anchor clinical core):", core])
        else:
            quotes = parse_aphorisms(raw)
            if quotes:
                parts.append("Epistemic Priors (primary-source):")
                parts.extend(f"- {q['author']}: {q['quote'].split(' / ')[0].strip()}" for q in quotes)
    elif raw:
        parts.append(raw)
    anchors = select_empirical_anchors(query=query, project_root=project_root, profile=profile, limit=anchor_limit, mode="auto")
    if anchors:
        parts.append("\nEmpirical Counter-Intuition Anchors (un-truncated):")
        for a in anchors:
            src_pfx = f"{a['source']}:" if a.get("source") else ""
            meta = f"{a['kind']} · {a['date']}" if a.get("date") else a["kind"]
            prefix = f"{src_pfx}{a['id']} [{meta}]" if a["id"] else f"[{meta}]"
            parts.append(f"- {prefix} {a['statement']}")
    return "\n".join(parts).strip()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Show active primary-source scientific taste constitution and empirical anchors.")
    ap.add_argument("--query", "-q", default="", help="Optional topic query to rank empirical counter-intuition anchors.")
    ap.add_argument("--project", type=Path, default=None, help="Project root for local TASTE.md / knowledge.jsonl.")
    ap.add_argument("--compact", action="store_true", help="Compact output for tight prompt budgets.")
    ap.add_argument("--anchors", type=int, default=3, help="Max empirical anchors to attach.")
    ap.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = ap.parse_args(argv)

    path = resolve_taste_path(project_root=args.project)
    raw = load_taste_text(project_root=args.project)
    anchors = select_empirical_anchors(query=args.query, project_root=args.project, limit=args.anchors, mode="auto")
    if args.json:
        print(json.dumps({"taste_path": str(path), "aphorisms": parse_aphorisms(raw), "empirical_anchors": anchors}, ensure_ascii=False, indent=2))
        return 0
    print(build_taste_block(query=args.query, project_root=args.project, compact=args.compact, anchor_limit=args.anchors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
