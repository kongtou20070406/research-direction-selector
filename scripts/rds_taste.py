"""Load canonical scientific taste (primary-source aphorisms) and query-aware empirical anchors."""
from __future__ import annotations
import argparse, datetime as _dt, hashlib, json, re, sys, unicodedata
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent; REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path: sys.path.insert(0, str(SCRIPTS_DIR))
DEFAULT_TASTE_PATH = REPO_ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
_ANTI_RE, _QUOTE_RE = re.compile(r"反默认认知|默认直觉|counter[- ]?intuition|anti[- ]?default", re.I), re.compile(r"^-\s+\*\*([^*]+)\*\*([^:：]*)[:：]\s*(.+)$")
_ASCII_RE, _CJK_RE, _SCALE_RE = re.compile(r"[a-z0-9]+"), re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}"), re.compile(r"^(?:\d+(?:\.\d+)?[mbkt]|\d+[ld]|\d+x\d+)$")
_STRIP_RE = re.compile(
    r"(?:^\s*/[\w-]+(?:\s+[^\n]*)?$|[A-Za-z]:[\\/][^\s\"'`]+|(?:[\w.-]+[\\/])+[\w.-]+|"
    r"\b[\w.-]+\.(?:py|md|json|jsonl|tex|bib|sh|ps1|yml|yaml|toml|txt|csv|npz|pt|pth|ckpt)\b|--[a-zA-Z0-9][\w-]*)", re.I)
_WRITING_RE = re.compile(
    r"(?:论文|摘要|引言|审稿|rebuttal|abstract).{0,24}(?:写作|重写|改写|润色|去\s*ai\s*味|rewrite|polish)|"
    r"(?:重写|改写|润色|rewrite|polish).{0,24}(?:论文|摘要|引言|abstract)", re.I | re.S)
_HDR_RE, _DEF_RE = re.compile(r"^\s*[\[【][^\]】\n]{0,100}[\]】]\s*"), re.compile(r"(?:——|—|--)?\s*默认直觉\s*[:：]")
_LAT_RE, _FT_RE = re.compile(r"最新认知\s*[:：]"), re.compile(r"(?:[。；;]\s*|\n)前提\s*[:：]")
_CL_SPLIT_RE = re.compile(r"(?<![A-Za-z0-9_\u0370-\u03ff'’])(?=[（(][1-9]\d?[）)])")
_CL1_RE, _CL2_RE = re.compile(r"(?<![A-Za-z0-9_\u0370-\u03ff'’])[（(]1[）)]"), re.compile(r"(?<![A-Za-z0-9_\u0370-\u03ff'’])[（(]2[）)]")
_SENT_RE, _FILLER_RE = re.compile(r"(?<=[。！？；;\n])"), re.compile(r"[\s的了把和与在对中里上下吗呢啊吧呀哦就也都还再又被让给向从到着过]+")
_CROSS_STEMS, _SEARCH_SHORT = frozenset({"跨项目", "cross-project"}), frozenset({"ai", "kv", "gn", "rl", "lm", "lr"})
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
    "论文写作": ("论文写作", "写作铁律", "去 ai 味", "去ai味", "摘要"), "测试时适应": ("测试时适应", "测试期适应", "tta"),
    "前向学习": ("前向学习", "前向无反传学习", "无反传学习"), "快权重": ("快权重", "快偏置", "快增量", "快适应"),
}
_KB_CACHE: dict[tuple[str, int, int], list[dict[str, Any]]] = {}

def _fold(text: str) -> str: return unicodedata.normalize("NFKC", text or "").casefold()
def _asc(norm: str) -> frozenset[str]: return frozenset(_ASCII_RE.findall(norm))
def _valid_date(date_s: str, today: _dt.date) -> str:
    try: return raw if len(raw := (date_s or "").strip()[:10]) == 10 and _dt.date.fromisoformat(raw) <= today else ""
    except ValueError: return ""
def _load_profile_dict() -> dict:
    try: import rds_profile; return prof if isinstance(prof := rds_profile.load_profile(), dict) else {}
    except Exception: return {}
def resolve_taste_path(project_root: Path | None = None, profile: dict | None = None, *, repo_root: Path | None = None) -> Path:
    if (root := project_root or repo_root):
        for cand in (Path(root) / "TASTE.md", Path(root) / ".rds" / "TASTE.md"):
            if cand.is_file(): return cand
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    if isinstance(custom := prof.get("taste_file"), str) and custom.strip():
        p = Path(custom.strip())
        if not p.is_absolute() and isinstance(prof.get("private_refs_dir"), str): p = Path(prof["private_refs_dir"]).parent / p
        if p.is_file(): return p
    return DEFAULT_TASTE_PATH
def parse_aphorisms(text: str) -> list[dict[str, str]]:
    items, section = [], "Epistemology"
    for line in (raw.strip() for raw in text.splitlines()):
        if line.startswith("## "): section = line[3:].strip()
        elif (m := _QUOTE_RE.match(line)): items.append({"section": section, "author": m.group(1).strip(), "meta": m.group(2).strip(), "quote": m.group(3).strip()})
    return items
def load_taste_text(project_root: Path | None = None, profile: dict | None = None, *, path: Path | None = None) -> str:
    try: return (Path(path) if path is not None else resolve_taste_path(project_root=project_root, profile=profile)).read_text(encoding="utf-8-sig").strip()
    except OSError: return ""
def extract_clinical_core(text: str, *, max_chars: int = 0) -> str:
    lines, in_core = [], False
    for raw in text.splitlines():
        if (s := raw.strip()).startswith("## "):
            if in_core: break
            in_core = "clinical core" in s.lower()
        elif in_core: lines.append(raw.rstrip())
    out = "\n".join(lines).strip()
    return (out[: max_chars - 1].rstrip() + "…") if max_chars > 0 and len(out) > max_chars else out
def discover_kb_files(project_root: Path | None = None, profile: dict | None = None, *, vault: Path | str | None = None) -> list[Path]:
    prof, found, seen = (profile if isinstance(profile, dict) else _load_profile_dict()), [], set()
    def _add(p: Path) -> None:
        if (rp := p.resolve()).is_file() and rp not in seen: seen.add(rp); found.append(rp)
    if project_root:
        pr = Path(project_root)
        for rel in ("knowledge.jsonl", "ledger/knowledge.jsonl", ".rds/knowledge.jsonl", "kb.jsonl"): _add(pr / rel)
        try:
            import rds_freshness
            for ent in rds_freshness.discover_shared_root_projects(pr, profile=prof):
                if isinstance(ent.get("kb_path"), Path): _add(ent["kb_path"])
        except Exception: pass
    if (v_raw := str(vault).strip() if vault is not None else str(prof.get("vault") or "").strip()):
        for d in (Path(v_raw) / "知识库" / "_数据", Path(v_raw) / "knowledge" / "_data"):
            if d.is_dir():
                if project_root and Path(project_root).name: _add(d / f"{Path(project_root).name}.jsonl")
                for cross in ("跨项目.jsonl", "cross-project.jsonl"): _add(d / cross)
    return found
def _load_kb_cached(path: Path) -> list[dict[str, Any]]:
    if not path.is_file(): return []
    try:
        st = path.stat(); key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
        if key in _KB_CACHE: return _KB_CACHE[key]
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError: return []
    today, is_local, entries = _dt.date.today(), path.stem.strip().casefold() not in _CROSS_STEMS, []
    for raw in lines:
        try: obj = json.loads(raw)
        except ValueError: continue
        if not isinstance(obj, dict) or str(obj.get("status", "active")).lower() != "active" or str(obj.get("superseded_by") or "").strip(): continue
        stmt = str(obj.get("statement") or "").strip()
        if not stmt or "待结卡" in stmt: continue
        m_hdr, m_lat, m_def = _HDR_RE.match(stmt), _LAT_RE.search(stmt), _DEF_RE.search(stmt)
        he = m_hdr.end() if m_hdr else 0
        title = stmt[he : (m_def.start() if (m_def and he <= m_def.start() < m_lat.start()) else m_lat.start())].strip(" —-–:：") if m_lat else ""
        body = stmt[m_lat.end() :].strip() if m_lat else stmt[he:].strip()
        if m_lat and (m_ft := _FT_RE.search(body)) and m_ft.start() >= 20: body = body[: m_ft.start() + 1].strip()
        clauses = tuple(p.strip() for p in _CL_SPLIT_RE.split(body) if p.strip()) if (_CL1_RE.search(body) and _CL2_RE.search(body)) else (body,)
        if len(clauses) >= 2 and not title and not clauses[0].startswith(("(", "（")): title, clauses = clauses[0].rstrip("：:—-– "), clauses[1:]
        tags = obj.get("tags") if isinstance(obj.get("tags"), list) else ([obj["tags"]] if isinstance(obj.get("tags"), str) else [])
        ht, stxt, cts = _fold(" ".join([title, *(str(t) for t in tags)])), _fold(str(obj.get("scope") or "").strip()), tuple(_fold(c) for c in clauses)
        ha, sa, cas, ds = _asc(ht), _asc(stxt), tuple(_asc(ct) for ct in cts), str(obj.get("date") or obj.get("updated_at") or "").strip()[:10]
        entries.append({
            "rid": str(obj.get("id") or "").strip(), "source": str(obj.get("source") or path.stem).strip(), "date": ds, "vdate": _valid_date(ds, today),
            "kind": str(obj.get("kind") or "").strip(), "scope": str(obj.get("scope") or "").strip(), "stmt": stmt, "is_local": is_local,
            "digest": hashlib.sha256(stmt.encode("utf-8")).hexdigest()[:16], "is_anti": bool(_ANTI_RE.search(stmt)), "title": title, "clauses": clauses,
            "ht": ht, "ha": ha, "st": stxt, "sa": sa, "cts": cts, "cas": cas, "all_t": "\n".join([ht, stxt, *cts]), "all_a": ha.union(sa, *cas),
        })
    if len(_KB_CACHE) >= 64: _KB_CACHE.clear()
    _KB_CACHE[key] = entries; return entries
def _extract_terms(query: str, *, mode: str = "hook", seeded_only: bool = False) -> list[tuple[str, int, bool]]:
    if not (raw_q := (query or "").strip()): return []
    cleaned = _STRIP_RE.sub(" ", raw_q) if mode == "hook" else raw_q
    norm, found = _fold(cleaned), {}
    def _add(term: str, w: int, is_asc: bool) -> str:
        t = _SYN.get(term, term)
        if t and t not in _STOP_CJK and not (is_asc and t in _STOP_ASCII and not (mode != "hook" and t in _SEARCH_SHORT)) and (t not in found or w > found[t][1]):
            found[t] = (t, w, is_asc)
        return " "
    if _WRITING_RE.search(cleaned): _add("论文写作", 4, False)
    for tok in _ASCII_RE.findall(norm):
        if len(tok) < 2 or tok.isdigit(): continue
        w = ((2 if (mode != "hook" and tok in _SEARCH_SHORT) else 0) if tok in _STOP_ASCII
             else (4 if (tok in _STRONG_ASCII or _SCALE_RE.match(tok)) else (2 if (tok in _WEAK_ASCII or (not seeded_only and len(tok) >= 3)) else 0)))
        if w: _add(tok, w, True)
    for t, w in _MIXED_CJK:
        if t in norm: _add(t, w, False)
    for run in _CJK_RE.findall(norm):
        rem = _PURE_CJK_RE.sub(lambda m: _add(m.group(0), _CJK_LEX[m.group(0)], False), run)
        if not seeded_only:
            for pc in _FILLER_RE.split(_STOP_CJK_RE.sub(" ", rem)):
                if len(pc) >= 2 and pc not in _STOP_CJK and (len(pc) <= 8 or mode != "hook"): _add(pc[:8], 2, False)
    kept: list[tuple[str, int, bool]] = []
    for item in sorted(found.values(), key=lambda x: (-x[1], -len(x[0]), x[0])):
        if not any(item[0] != k[0] and item[0] in k[0] and (item[2] == k[2] or not item[2]) for k in kept): kept.append(item)
        if len(kept) >= 16: break
    return kept
def has_research_intent(prompt: str) -> bool:
    terms = _extract_terms(prompt, mode="hook", seeded_only=True)
    return any(w >= 4 for _, w, _ in terms) or sum(1 for _, w, _ in terms if w == 2) >= 2
def _in_zone(term: str, is_asc: bool, text: str, asc: frozenset[str]) -> bool:
    return (term in asc) if is_asc else ((term in text) or any((a in asc) if a.isascii() else (a in text) for a in _ALIASES.get(term, ())))
def _excerpt(ent: dict[str, Any], terms: Sequence[tuple[str, int, bool]], max_chars: int, hook_mode: bool) -> str:
    stmt, clauses = ent["stmt"], ent["clauses"]
    if max_chars <= 0 or len(stmt) <= max_chars: return stmt
    if max_chars == 1: return "" if hook_mode else "…"
    ptr = f"（全文见 {ent['source']}:{ent['rid']}）" if (ent["source"] and ent["rid"] and len(ent["source"]) + len(ent["rid"]) + 22 <= max_chars) else ""
    t_raw = ent["title"].strip()
    pfx = ((tc + "——") if (t_raw and (tb := min(32, max_chars // 6)) >= 4
           and len(tc := (t_raw if len(t_raw) <= tb else t_raw[: max(2, tb - 1)].rstrip("，,、:：—- ") + "…")) + 2 + len(ptr) + 24 <= max_chars) else "")
    budget = max_chars - len(pfx) - len(ptr)
    if budget < 12: pfx, ptr, budget = "", "", max_chars
    tn, ta = _fold(t_raw), _asc(_fold(t_raw))
    scored = [(sum(w for w, _, _ in hs[:3]), sum(w for w, t, a in hs[:3] if not _in_zone(t, a, tn, ta)), idx, {t for _, t, _ in hs})
              for idx, (cn, ca) in enumerate(zip(ent["cts"], ent["cas"]))
              for hs in (sorted(((w, t, a) for t, w, a in terms if _in_zone(t, a, cn, ca)), key=lambda x: (-x[0], x[1])),)]
    best_sc, _, best_i, best_ts = max(scored, key=lambda x: (x[0], x[1], -x[2]))
    if best_sc == 0: best_i, best_ts = 0, set()
    body_out = ""
    if len(clauses) > 1 and (c2 := [(sum(w for t, w, _ in terms if t in (hs - best_ts)), sc, -idx) for sc, _, idx, hs in scored if idx != best_i and sc > 0 and (hs - best_ts)]):
        pair = sorted([best_i, -max(c2)[2]])
        if len(cand := (" … " if pair[1] - pair[0] > 1 else " ").join(clauses[i].strip() for i in pair)) <= budget: body_out = cand
    if not body_out:
        txt = clauses[best_i].strip()
        if len(txt) <= budget: body_out = txt
        elif len(segs := [s for s in _SENT_RE.split(txt) if s.strip()]) > 1:
            lo = hi = max(range(len(segs)), key=lambda i: (sum(w for t, w, a in terms if _in_zone(t, a, _fold(segs[i]), _asc(_fold(segs[i])))), -i))
            while hi + 1 < len(segs) and len("".join(segs[lo : hi + 2]).strip()) + int(lo > 0) + int(hi + 2 < len(segs)) <= budget: hi += 1
            while lo > 0 and len("".join(segs[lo - 1 : hi + 1]).strip()) + int(lo - 1 > 0) + int(hi + 1 < len(segs)) <= budget: lo -= 1
            if len(pc := "".join(segs[lo : hi + 1]).strip()) >= 6 and len(cd := f"{'…' if lo > 0 else ''}{pc}{'…' if hi + 1 < len(segs) else ''}") <= budget: body_out = cd
        if not body_out and budget >= 8:
            pos, win = min((p for t, _, _ in terms if (p := txt.lower().find(t)) >= 0), default=0), budget - 2
            a = max(0, min(len(txt) - win, pos - win // 3)); b = min(len(txt), a + win)
            while b > a + 6 and b < len(txt) and txt[b - 1].isalnum() and txt[b].isalnum(): b -= 1
            if len(seg := txt[a:b].strip().rstrip("不未无仅")) >= 4: body_out = f"{'…' if a > 0 else ''}{seg}{'…' if b < len(txt) else ''}"
        if not body_out: return "" if hook_mode else (stmt[: max_chars - 1].rstrip() + "…")
    out = f"{pfx}{body_out}{ptr}"
    return out if len(out) <= max_chars else ("" if hook_mode else (out[: max_chars - 1].rstrip() + "…"))
def select_empirical_anchors_detailed(
    query: str = "", *, project_root: Path | None = None, profile: dict | None = None,
    kb_files: list[Path] | None = None, limit: int = 3, max_chars: int = 0, mode: str = "auto", max_items: int | None = None,
) -> list[dict[str, Any]]:
    eff_limit, raw_q, eff_mode = (max_items if max_items is not None else limit), (query or "").strip(), (mode or "auto").strip().lower()
    eff_mode = ("browse" if not raw_q else "search") if eff_mode == "auto" else eff_mode
    if eff_mode not in ("hook", "search", "browse"): raise ValueError(f"Invalid anchor selection mode: {mode!r}")
    if eff_limit <= 0 or (eff_mode != "browse" and not raw_q): return []
    kb_list = kb_files if kb_files is not None else discover_kb_files(project_root=project_root, profile=profile)
    if not (entries := [e for p in kb_list for e in _load_kb_cached(p)]): return []
    today, terms, ranked = _dt.date.today(), (), []
    if eff_mode == "browse":
        for e in entries:
            if (base := (6 if e["is_anti"] else 0) + (2 if e["kind"] in ("dead_end", "primitive") else 0)) > 0:
                age = (today - _dt.date.fromisoformat(e["vdate"])).days if e["vdate"] else 999
                sc = float(base + (3 if age <= 3 else (1 if age <= 7 else 0)))
                ranked.append(((-sc, -int(e["vdate"].replace("-", "") or "0"), e["source"].casefold(), e["rid"]), e, sc))
    elif (terms := _extract_terms(raw_q, mode=eff_mode)):
        for e in entries:
            if not (active := [(t, w, a) for t, w, a in terms if _in_zone(t, a, e["all_t"], e["all_a"])]): continue
            sh = [1.5 if _in_zone(t, a, e["ht"], e["ha"]) else (1.15 if _in_zone(t, a, e["st"], e["sa"]) else 0.0) for t, _, a in active]
            best = (-1.0, 0, 0)
            for ct, ca in zip(e["cts"], e["cas"]):
                cs = sorted(((w * m, w) for (t, w, a), sm in zip(active, sh) if (m := (1.0 if (sm < 1.0 and _in_zone(t, a, ct, ca)) else sm)) > 0.0), reverse=True)
                if cs and (cand := (sum(v for v, _ in cs[:3]), sum(1 for _, w in cs if w >= 4), len(cs))) > best: best = cand
            r_sc, shits, dhits = best
            if (eff_mode == "hook" and not (r_sc >= 4.0 and (shits >= 1 or dhits >= 2))) or (eff_mode == "search" and not (r_sc >= 2.0 and dhits >= 1)): continue
            tier = 3 if r_sc >= 8.0 else (2 if r_sc >= 6.0 else 1)
            key = (-tier, -int(e["is_local"]), -round(r_sc, 4), -shits, -dhits, -int(e["vdate"].replace("-", "") or "0"),
                   -int(e["is_anti"] or e["kind"] in ("dead_end", "primitive")), e["source"].casefold(), e["rid"])
            ranked.append((key, e, float(r_sc)))
    ranked.sort(key=lambda x: x[0])
    has_local, out, seen, cross_n = any(e["is_local"] for _, e, _ in ranked), [], set(), 0
    for _, e, sc in ranked:
        tie = (e["source"].casefold(), e["rid"])
        if (e["rid"] and tie in seen) or (eff_mode == "hook" and has_local and not e["is_local"] and cross_n >= 1): continue
        if e["rid"]: seen.add(tie)
        if not (ex := _excerpt(e, terms, max_chars, eff_mode == "hook")): continue
        cross_n += int(not e["is_local"])
        out.append({"id": e["rid"], "source": e["source"], "date": e["date"], "kind": e["kind"], "scope": e["scope"],
                    "statement": ex, "_full_digest": e["digest"], "_is_local": e["is_local"], "_score": sc})
        if len(out) >= eff_limit: break
    return out
def select_empirical_anchors(query: str = "", **kw: Any) -> list[dict[str, str]]:
    return [{k: d[k] for k in ("id", "source", "date", "kind", "scope", "statement")} for d in select_empirical_anchors_detailed(query, **kw)]
def build_taste_block(*, query: str = "", project_root: Path | None = None, profile: dict | None = None, compact: bool = False, anchor_limit: int = 3, max_chars: int = 0) -> str:
    raw, parts = load_taste_text(project_root=project_root, profile=profile), []
    if compact:
        if (core := extract_clinical_core(raw)): parts.extend(["Epistemic Priors (3-anchor clinical core):", core])
        elif (quotes := parse_aphorisms(raw)):
            parts.extend(["Epistemic Priors (primary-source):", *(f"- {q['author']}: {q['quote'].split(' / ')[0].strip()}" for q in quotes)])
    elif raw: parts.append(raw)
    if (anchors := select_empirical_anchors(query=query, project_root=project_root, profile=profile, limit=anchor_limit, mode="auto")):
        parts.append("\nEmpirical Counter-Intuition Anchors (un-truncated):")
        parts.extend(f"- {((a['source'] + ':') if a.get('source') else '') + a['id'] + ' ' if a['id'] else ''}"
                     f"[{a['kind'] + (' · ' + a['date'] if a.get('date') else '')}] {a['statement']}" for a in anchors)
    out = "\n".join(parts).strip()
    return (out[: max_chars - 1].rstrip() + "…") if max_chars > 0 and len(out) > max_chars else out
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Show active primary-source scientific taste constitution and empirical anchors.")
    ap.add_argument("--query", "-q", default=""); ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--compact", action="store_true"); ap.add_argument("--anchors", type=int, default=3); ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.json:
        pl = {"taste_path": str(resolve_taste_path(project_root=args.project)), "aphorisms": parse_aphorisms(load_taste_text(project_root=args.project)),
              "empirical_anchors": select_empirical_anchors(query=args.query, project_root=args.project, limit=args.anchors, mode="auto")}
        print(json.dumps(pl, ensure_ascii=False, indent=2))
    else: print(build_taste_block(query=args.query, project_root=args.project, compact=args.compact, anchor_limit=args.anchors))
    return 0
if __name__ == "__main__": raise SystemExit(main())
