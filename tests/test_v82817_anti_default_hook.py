"""Offline 4-group falsification suite for RDS v8.28.17 Anti-Default Knowledge Hook Overhaul."""

from __future__ import annotations

import datetime as dt
import json
import os
import statistics
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.memory import taste as experience_brief  # noqa: E402  # noqa: E402
from rds.memory import frontier as rds_frontier  # noqa: E402  # noqa: E402
from rds.memory import taste as rds_taste  # noqa: E402  # noqa: E402
import skill_router  # noqa: E402

TODAY = dt.date.today().isoformat()


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def _touch_age(path: Path, hours_ago: float) -> None:
    ts = time.time() - hours_ago * 3600.0
    os.utime(path, (ts, ts))


def _row(rid: str, statement: str, *, kind: str = "practice", source: str = "proj-a", date: str = TODAY,
         scope: str = "general", tags: list[str] | None = None, **extra) -> dict:
    d = {"id": rid, "kind": kind, "source": source, "date": date, "scope": scope, "status": "active", "statement": statement}
    if tags is not None:
        d["tags"] = tags
    d.update(extra)
    return d


def _make_mega_tta_statement(tail_note: str = "必须补齐三组独立随机种子复现。") -> str:
    return (
        "[反默认认知·深度学习底层] 世界模型与测试时适应(TTA)——"
        "默认直觉：只要加一个快权重层并在测试期梯度下降就能让世界模型无缝泛化，同时大幅降低分布外误差。"
        "最新认知："
        "(1) 仅靠离线预训练表征在分布外规划下迅速漂移，单靠离线数据扩增不能证明泛化改善，且容易掩盖隐状态累计误差；"
        "(2) 世界模型 TTA 的快权重更新必须在键空间白化约束下进行，否则即使学习率低至 1.2e-4 仍会在十步内触发特征坍缩并破坏几何保真；"
        "(3) 快权重与慢权重的信用分配需要冻结部分主干，否则在 95% CI [-0.12, 0.03] 内未显著提升，且反向传播会侵蚀共享表征；"
        "(4) 稀疏奖励下的乐观规划不能替代非侵入物理探针，必须分离探索收益与动力学建模误差；"
        "(5) 长程外推误差随滚动步数指数放大，4/5 环境在 30 步后偏离真实动力学，且局部残差修正无法自动恢复全局守恒律；"
        f"(6) 仅在关闭梯度截断时成立的局部收敛结论不可直接外推到 125M 以上规模，{tail_note}"
        + " 补充对照记录表明该现象在多种控制与物理模拟基准上保持一致，复现实验需固定随机种子并独立核验每拍状态误差。" * 8
    )


def _make_mega_formal_statement() -> str:
    return (
        "[反默认认知·深度学习底层] 形式化验证与定理证明——"
        "默认直觉：只要通过数值单测即可保证架构满足不动点性质。"
        "最新认知：(1) 浮点数值采样只能排除明显违例，无法替代符号边界与归纳证明；"
        "(2) 形式化边界检查必须覆盖输入范数发散与退化秩情形；"
        "(3) 证明脚本与参考实现必须共用同一组核心张量算式，避免双份逻辑漂移。"
        + " 附加形式化审计细节强调需要在独立环境中逐条核验所有前条件与不变量约束，确保推导链条完整。" * 10
    )


def _build_synthetic_workspace(tmp_path: Path) -> tuple[Path, Path, Path, dict]:
    """Create isolated synthetic research project + vault KB with zero private names or live IDs."""
    proj = tmp_path / "proj-a"
    proj.mkdir(parents=True)
    (proj / "GOAL.md").write_text("# Goal\nValidate scaling and residual stability.\n", encoding="utf-8")
    (proj / "BELIEFS.md").write_text("- 当前主攻：最小可证伪探针与残差稳定性\n已证实：零残差对消不可删。\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("主干采用零残差不动点，梯度截断在 125M 规模需谨慎核验。\n", encoding="utf-8")
    (proj / "STATUS.md").write_text("# Status\n- 当前主攻：125M scaling 诊断\n", encoding="utf-8")

    local_rows = [
        _row("L-01", "[反默认认知] 125M scaling 掉点与梯度残差耦合——默认直觉：增大模型宽度后直接沿用小规模学习率与常规残差缩放即可稳定收敛。"
             "最新认知：125M scaling 掉点主要由残差分支梯度放大引起，收紧梯度截断阈值并校正残差增益后验证损失下降 0.08。",
             kind="dead_end", date="2025-11-10", scope="125M scaling", tags=["125M", "scaling", "梯度截断", "残差"]),
        _row("L-02", "[反默认认知] 去对消残差偏置——默认直觉：门控即可稳定。最新认知：去掉对消项后 4/5 环境显著崩塌，必须在残差通道保留零残差对消。",
             kind="dead_end", date="2025-11-15", scope="residual-control", tags=["去对消", "残差", "门控"]),
        _row("L-03", "[反默认认知] 潜推理探针诊断——默认直觉：线性探针高分即可证明潜空间在执行多步推理。"
             "最新认知：必须通过跨题因果移植验证，仅靠表层探针准确率无法区分记忆与真实推理。",
             kind="primitive", date="2025-11-20", scope="latent-reasoning", tags=["潜推理", "探针", "因果移植"]),
        _row("L-04", "已废弃旧结论：125M scaling 无需调整残差增益。", kind="dead_end", scope="125M scaling",
             tags=["125M", "scaling"], superseded_by="L-01"),
        _row("K-001", "125M scaling 早期基线：学习率预热不足会引发初期震荡。", kind="primitive", date="2025-10-01",
             scope="125M scaling", tags=["125M", "scaling"]),
        _row("K-001", "125M scaling 早期基线：重复条目应被去重。", kind="primitive", source="PROJ-A", date="2025-10-01",
             scope="125M scaling", tags=["125M", "scaling"]),
    ]
    _write_jsonl(proj / "knowledge.jsonl", local_rows)

    vault = tmp_path / "vault"
    cross_rows = [
        _row("G-01", "[反默认认知] 论文写作去套话与证据校准——默认直觉：堆砌宏大叙事与润色模板能让摘要显得更学术。"
             "最新认知：论文写作必须先定可证伪核心主张再收紧摘要，逐句删除空洞套话并贴着实测边界表述。",
             source="跨项目", scope="academic-writing", tags=["反默认认知", "论文写作", "可更新"]),
        _row("G-02", _make_mega_formal_statement(), source="跨项目", scope="formal-verification",
             tags=["反默认认知", "深度学习底层", "形式化验证"]),
        _row("G-03", _make_mega_tta_statement(), source="跨项目", scope="world-model-tta",
             tags=["反默认认知", "深度学习底层", "世界模型", "TTA", "快权重"]),
        _row("G-04", "[反默认认知] 多主题杂记汇编——默认直觉：把零散笔记拼在一起方便检索。"
             "最新认知：(1) 语音前端频谱归一化中偶发梯度波动，与声码器滤波器相关；"
             "(2) 图像超分网络在高频纹理重建时需观察残差通道伪影；"
             "(3) 分布式数据加载器的吞吐 scaling 受限于磁盘顺序读带宽。",
             source="跨项目", scope="misc-notes", tags=["反默认认知", "可更新"]),
        _row("G-05", "[反默认认知·超导门控专章] 数据管线清洗——默认直觉：量子退火与超导门控可以直接提升日志解析吞吐。"
             "最新认知：分块流式读取加哈希去重即可将内存占用压到常量级别。",
             source="quantum_src_only", scope="etl-pipeline", tags=["反默认认知"]),
        _row("G-06", "Substring trap entry mentioning train, main, claim, detail, print, prior, valid, container, "
             "circuit, Path-1, colab-hub, 1125M, and 125MB without standalone research tokens.",
             source="跨项目", scope="substring-trap", tags=["反默认认知", "colab-hub", "Path-1"]),
    ]
    _write_jsonl(vault / "知识库" / "_数据" / "跨项目.jsonl", cross_rows)

    prof = {"vault": str(vault)}
    prof_file = tmp_path / "profile.json"
    prof_file.write_text(json.dumps(prof, ensure_ascii=False), encoding="utf-8")
    return proj, vault, prof_file, prof


# =====================================================================
# GROUP A — HARD NEGATIVES & FALSE-POSITIVE GATING
# =====================================================================


def test_group_a_empty_confirmations_compact_and_mode_auto_semantics(tmp_path: Path):
    proj, _, prof_file, prof = _build_synthetic_workspace(tmp_path)

    for p in ("", "   ", "A", "B", "继续", "好的", "OK", "选A", "/compact", "/compact preserve context"):
        assert rds_taste.select_empirical_anchors(query=p, project_root=proj, profile=prof, mode="hook") == [], p
        brief = experience_brief.build_brief(proj, prompt=p, profile_path=prof_file)
        assert "G-02" not in brief and "G-03" not in brief and "L-01" not in brief, p

    # mode="auto" browses ONLY on empty/whitespace; non-empty noise NEVER falls back to browse
    assert len(rds_taste.select_empirical_anchors(query="", project_root=proj, profile=prof, limit=3, mode="auto")) >= 1
    assert len(rds_taste.select_empirical_anchors(query="   ", project_root=proj, profile=prof, limit=3, mode="auto")) >= 1
    for noise in ("A", "继续", "好的", "优化优化优化参数参数"):
        assert rds_taste.select_empirical_anchors(query=noise, project_root=proj, profile=prof, mode="auto") == []


def test_group_a_meta_hook_rds_os_ops_and_tool_repo_suppression(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proj, _, prof_file, prof = _build_synthetic_workspace(tmp_path)

    kb_calls = 0
    orig_detailed = rds_taste.select_empirical_anchors_detailed

    def _counting(*args, **kwargs):
        nonlocal kb_calls
        kb_calls += 1
        return orig_detailed(*args, **kwargs)

    monkeypatch.setattr(rds_taste, "select_empirical_anchors_detailed", _counting)

    suppressed_prompts = [
        "还有反常识知识的钩子我觉得也需要优化优化 看看",
        "顺便帮我改下 rds_status.py 的 --brief 参数",
        "修一下 pytest 失败并提 PR",
        "配置 colab_hub 守护进程并重启",
        "检查一下 Windows 环境变量 PATH",
        "继续",
        "/compact 压缩上下文",
    ]
    for prompt in suppressed_prompts:
        kb_calls = 0
        out = experience_brief.build_brief(proj, prompt=prompt, profile_path=prof_file)
        assert kb_calls == 0, f"expected zero KB IO for suppressed prompt: {prompt!r}"
        assert "G-03" not in out and "G-06" not in out and "L-01" not in out
        # Direct hook-mode selector must ALSO reject OS/infra maintenance prompts even with colab-hub/Path-1 tags
        assert rds_taste.select_empirical_anchors(query=prompt, project_root=proj, profile=prof, mode="hook") == [], prompt

    # has_research_intent must return False on unknown OS/infra tokens and True on seeded research concepts
    assert rds_taste.has_research_intent("配置 colab_hub 守护进程并重启") is False
    assert rds_taste.has_research_intent("检查一下 Windows 环境变量 PATH") is False
    assert rds_taste.has_research_intent("修改 model.py 中梯度截断导致的残差偏差") is True

    # Mixed engineering + research prompt and confirmation-prefix research prompt MUST pass through
    kb_calls = 0
    assert "L-01" in experience_brief.build_brief(proj, prompt="修改 model.py 中梯度截断导致的残差偏差", profile_path=prof_file)
    assert kb_calls == 1

    kb_calls = 0
    assert "G-03" in experience_brief.build_brief(proj, prompt="继续分析世界模型 TTA 快权重", profile_path=prof_file)
    assert kb_calls == 1

    # Tool repo (CHARTER.md + scripts/check_routes.py): maintenance/OS ops suppressed, explicit research allowed
    tool_repo = tmp_path / "tool-repo"
    (tool_repo / "scripts").mkdir(parents=True)
    (tool_repo / "CHARTER.md").write_text("# Charter\n", encoding="utf-8")
    (tool_repo / "scripts" / "check_routes.py").write_text("# check\n", encoding="utf-8")
    (tool_repo / "BELIEFS.md").write_text("- 当前主攻：工具维护\n", encoding="utf-8")

    for p in ("清理一下脚本里的旧路由配置", "配置 colab_hub 守护进程并重启", "检查一下 Windows 环境变量 PATH"):
        kb_calls = 0
        out_t = experience_brief.build_brief(tool_repo, prompt=p, profile_path=prof_file)
        assert kb_calls == 0 and "G-03" not in out_t and "G-06" not in out_t

    kb_calls = 0
    assert "G-03" in experience_brief.build_brief(tool_repo, prompt="研究世界模型 TTA 快权重机制", profile_path=prof_file)
    assert kb_calls == 1


def test_group_a_ascii_boundaries_zone_zero_and_concept_subsumption(tmp_path: Path):
    proj, vault, _, prof = _build_synthetic_workspace(tmp_path)
    cross_kb = vault / "知识库" / "_数据" / "跨项目.jsonl"

    for tok in ("AI", "PR", "CI", "in", "id"):
        assert rds_taste.select_empirical_anchors(query=tok, kb_files=[cross_kb], mode="hook") == [], tok

    assert all(a["id"] != "G-06" for a in rds_taste.select_empirical_anchors(query="125M", kb_files=[cross_kb], mode="hook"))
    assert any(a["id"] == "G-03" for a in rds_taste.select_empirical_anchors(query="研究TTA机制", kb_files=[cross_kb], mode="hook"))
    assert rds_taste.select_empirical_anchors(query="配置终端配色方案与字体", project_root=proj, profile=prof, mode="hook") == []

    for trap_q in ("量子退火", "超导门控", "quantum_src_only"):
        assert rds_taste.select_empirical_anchors(query=trap_q, kb_files=[cross_kb], mode="hook") == [], trap_q
        assert rds_taste.select_empirical_anchors(query=trap_q, kb_files=[cross_kb], mode="search") == [], trap_q

    assert rds_taste.select_empirical_anchors(query="优化优化优化参数参数", project_root=proj, profile=prof, mode="hook") == []

    # Single weak hit alone fails hook admission
    weak_kb = tmp_path / "weak_only.jsonl"
    _write_jsonl(weak_kb, [_row("W-1", "仅在单处提到残差数值变化。", kind="dead_end", source="proj-w", scope="misc", tags=["反默认认知"])])
    assert rds_taste.select_empirical_anchors(query="残差", kb_files=[weak_kb], mode="hook") == []

    # Subsumption ("梯度截断" subsumes "梯度") & no overlapping bigram explosion on "世界模型"
    sub_kb = tmp_path / "sub.jsonl"
    _write_jsonl(sub_kb, [
        _row("S-1", "这里只包含梯度截断一次命中。", source="proj-s", scope="misc"),
        _row("S-2", "这里只提到了界模两个无关字符。", source="proj-s", scope="misc"),
    ])
    assert rds_taste.select_empirical_anchors(query="世界模型", kb_files=[sub_kb], mode="hook") == []
    det = rds_taste.select_empirical_anchors_detailed(query="梯度截断 梯度", kb_files=[sub_kb], mode="hook")
    assert len(det) == 1 and det[0]["id"] == "S-1" and det[0]["_score"] <= 4.01


# =====================================================================
# GROUP B — POSITIVES, RANKING & LOCAL-VS-CROSS-PROJECT PRIORITY
# =====================================================================


def test_group_b_core_positives_writing_intent_and_dedup(tmp_path: Path):
    proj, _, _, prof = _build_synthetic_workspace(tmp_path)
    sub_kb = tmp_path / "beta-line.jsonl"
    _write_jsonl(sub_kb, [
        _row("K-001", "125M scaling 最新复现结论：固定随机种子下验证损失稳定收敛。",
             kind="primitive", source="beta-line", scope="125M scaling", tags=["125M", "scaling"]),
    ])

    assert any("跨题因果移植" in a["statement"] for a in rds_taste.select_empirical_anchors(
        query="潜推理 探针", project_root=proj, profile=prof, mode="hook"))
    assert any("4/5 环境显著崩塌" in a["statement"] for a in rds_taste.select_empirical_anchors(
        query="去对消 残差 门控", project_root=proj, profile=prof, mode="hook"))

    h_scale = rds_taste.select_empirical_anchors(
        query="125M scaling", kb_files=[proj / "knowledge.jsonl", sub_kb], limit=5, mode="search"
    )
    pairs = [(a["source"], a["id"]) for a in h_scale]
    assert not any(a["id"] == "L-04" for a in h_scale)
    assert ("beta-line", "K-001") in pairs and ("proj-a", "K-001") in pairs
    assert sum(1 for s, rid in pairs if s.casefold() == "proj-a" and rid == "K-001") == 1
    assert pairs.index(("beta-line", "K-001")) < pairs.index(("proj-a", "K-001"))

    h_write = rds_taste.select_empirical_anchors(query="论文摘要重写 去AI味", project_root=proj, profile=prof, mode="hook")
    assert h_write and h_write[0]["id"] == "G-01"
    assert rds_taste.select_empirical_anchors(query="AI", project_root=proj, profile=prof, mode="hook") == []

    h_tta = rds_taste.select_empirical_anchors(query="世界模型 TTA 快权重", project_root=proj, profile=prof, max_chars=340, mode="hook")
    assert h_tta and h_tta[0]["id"] == "G-03" and ("(2)" in h_tta[0]["statement"] or "(3)" in h_tta[0]["statement"])


def test_group_b_local_priority_scattered_clauses_and_cross_cap(tmp_path: Path):
    proj, vault, _, prof = _build_synthetic_workspace(tmp_path)
    cross_kb = vault / "知识库" / "_数据" / "跨项目.jsonl"
    existing = [json.loads(line) for line in cross_kb.read_text(encoding="utf-8").splitlines() if line.strip()]
    extra_cross = [
        _row("G-07", "125M scaling 掉点在跨项目复盘中通常关联梯度放大与残差尺度失配。",
             source="proj-a", scope="125M scaling", tags=["125M", "scaling", "梯度", "残差"]),  # spoofed source!
        _row("G-08", "第二条跨项目 125M scaling 掉点与梯度残差笔记。",
             source="跨项目", scope="125M scaling", tags=["125M", "scaling", "梯度", "残差"]),
    ]
    _write_jsonl(cross_kb, existing + extra_cross)

    det = rds_taste.select_empirical_anchors_detailed(
        query="125M scaling 掉点 看看梯度与残差", project_root=proj, profile=prof, limit=3, max_chars=340, mode="hook"
    )
    ids = [a["id"] for a in det]
    assert det and ids[0] == "L-01" and det[0]["_is_local"] is True
    assert "G-02" not in ids and "G-04" not in ids
    assert sum(1 for a in det if not a["_is_local"]) <= 1
    for a in det:
        if a["id"] in ("G-07", "G-08"):
            assert a["_is_local"] is False


def test_group_b_many_cross_entries_never_truncate_local_qualifiers(tmp_path: Path):
    """Regression: >16 higher-tier cross-project entries must NOT crowd out local qualifiers before cross cap."""
    local_kb = tmp_path / "proj-local.jsonl"
    cross_kb = tmp_path / "跨项目.jsonl"
    # 20 cross-project entries with tier-3 score (tags + scope + body matching all 3 concepts)
    cross_rows = [
        _row(f"C-{i:02d}", f"跨项目第 {i} 条：125M scaling 梯度截断与残差稳定性高分结论。",
             source="跨项目", scope="125M scaling 梯度截断", tags=["125M", "scaling", "梯度截断", "残差"])
        for i in range(20)
    ]
    # 2 lower-tier local entries (only match 125M + scaling in body, no tags -> tier 2 < cross tier 3)
    local_rows = [
        _row("LOC-1", "本项目第一条记录：125M scaling 实验需要监控学习率预热。", source="proj-local", scope="misc"),
        _row("LOC-2", "本项目第二条记录：125M scaling 实验需要独立随机种子复现。", source="proj-local", scope="misc"),
    ]
    _write_jsonl(cross_kb, cross_rows)
    _write_jsonl(local_kb, local_rows)

    det = rds_taste.select_empirical_anchors_detailed(
        query="125M scaling 梯度截断 残差", kb_files=[cross_kb, local_kb], limit=3, mode="hook"
    )
    assert len(det) == 3
    assert sum(1 for a in det if not a["_is_local"]) == 1
    local_ids = {a["id"] for a in det if a["_is_local"]}
    assert local_ids == {"LOC-1", "LOC-2"}


def test_group_b_cross_project_unblocked_and_date_validation(tmp_path: Path):
    proj, _, _, prof = _build_synthetic_workspace(tmp_path)
    local_kb = proj / "knowledge.jsonl"
    existing_local = [json.loads(l) for l in local_kb.read_text(encoding="utf-8").splitlines() if l.strip()]
    existing_local.append(_row("L-WEAK", "某次常规基线记录顺带提到世界模型配置目录结构。", scope="notes"))
    _write_jsonl(local_kb, existing_local)

    hits = rds_taste.select_empirical_anchors(query="世界模型 TTA 快权重", project_root=proj, profile=prof, mode="hook")
    assert hits and hits[0]["id"] == "G-03"

    date_kb = tmp_path / "dates.jsonl"
    _write_jsonl(date_kb, [
        _row("D-FUTURE", "125M scaling 梯度截断对照记录。", kind="primitive", source="proj-d", date="2099-12-31", scope="scaling"),
        _row("D-INVALID", "125M scaling 梯度截断对照记录。", kind="primitive", source="proj-d", date="not-a-date", scope="scaling"),
        _row("D-VALID", "125M scaling 梯度截断对照记录。", kind="primitive", source="proj-d", date="2025-12-01", scope="scaling"),
    ])
    ranked = rds_taste.select_empirical_anchors(query="125M scaling 梯度截断", kb_files=[date_kb], limit=3, mode="hook")
    assert ranked and ranked[0]["id"] == "D-VALID"


# =====================================================================
# GROUP C — CLAUSE EXCERPT INTEGRITY & SAFETY
# =====================================================================


def test_group_c_verbatim_and_mega_clause_targeting(tmp_path: Path):
    proj, vault, _, _ = _build_synthetic_workspace(tmp_path)
    cross_kb = vault / "知识库" / "_数据" / "跨项目.jsonl"
    full_g03 = _make_mega_tta_statement()
    assert len(full_g03) >= 700

    for mc in (0, -10, len(full_g03)):
        res = rds_taste.select_empirical_anchors(query="世界模型 TTA 快权重", kb_files=[cross_kb], max_chars=mc, mode="hook")
        assert res and res[0]["id"] == "G-03" and res[0]["statement"] == full_g03

    short_hits = rds_taste.select_empirical_anchors(
        query="去对消 残差 门控", kb_files=[proj / "knowledge.jsonl"], max_chars=340, mode="hook"
    )
    assert short_hits and "默认直觉：门控即可稳定" in short_hits[0]["statement"]

    for q, marker in (
        ("离线预训练 表征 分布外规划 漂移", "(1)"),
        ("快权重 慢权重 信用分配 冻结", "(3)"),
        ("关闭梯度截断 125M 随机种子", "(6)"),
    ):
        res = rds_taste.select_empirical_anchors(query=q, kb_files=[cross_kb], max_chars=340, mode="hook")
        assert res and res[0]["id"] == "G-03", q
        ex = res[0]["statement"]
        assert len(ex) <= 340 and "默认直觉" not in ex and marker in ex and "全文见" in ex

    # Three length brackets (~613, ~1,000, ~2,235 chars)
    base_613 = (
        "[反默认认知] 613字档测试——默认直觉：常规超参即可覆盖全部长程任务。"
        "最新认知：(1) 初期数据分布偏移导致验证曲线震荡；(2) 中间层归一化方案对收敛速度影响有限；"
        "(3) 键空间白化约束与阻尼残差耦合可把外推误差降低四成。"
        + " 补充对照实验细节确保整体字数处于六百字档位。" * 22
    )
    base_1000 = base_613 + " 扩展千字档位背景段落记录额外基线误差曲线与超参扫描范围。" * 14
    base_2235 = _make_mega_tta_statement() + " 深度长文附录补充多种控制基准与随机种子复现统计细节。" * 52
    assert 580 <= len(base_613) <= 720 and 950 <= len(base_1000) <= 1250 and len(base_2235) >= 2100
    for bid, stmt, q, marker in (
        ("B-613", base_613, "键空间白化 阻尼 残差 外推", "(3)"),
        ("B-1000", base_1000, "键空间白化 阻尼 残差 外推", "(3)"),
        ("B-2235", base_2235, "关闭梯度截断 125M 随机种子", "(6)"),
    ):
        single = tmp_path / f"{bid}.jsonl"
        _write_jsonl(single, [_row(bid, stmt, source="proj-b", scope="m")])
        got = rds_taste.select_empirical_anchors(query=q, kb_files=[single], max_chars=340, mode="hook")
        assert got and got[0]["id"] == bid
        ex_b = got[0]["statement"]
        assert len(ex_b) <= 340 and "默认直觉" not in ex_b and marker in ex_b and "全文见" in ex_b

    two_clause = rds_taste.select_empirical_anchors(query="键空间白化 乐观规划 物理探针", kb_files=[cross_kb], max_chars=340, mode="hook")
    assert two_clause and two_clause[0]["id"] == "G-03" and len(two_clause[0]["statement"]) <= 340
    if "(2)" in two_clause[0]["statement"] and "(4)" in two_clause[0]["statement"]:
        assert two_clause[0]["statement"].index("(2)") < two_clause[0]["statement"].index("(4)")
        assert " … " in two_clause[0]["statement"]


def test_group_c_mixed_punctuation_plain_entries_and_formula_parens(tmp_path: Path):
    kb = tmp_path / "struct.jsonl"
    _write_jsonl(kb, [
        _row("M-1", "[反默认认知] 混合标点测试——默认直觉: 随便写都可以。"
             "最新认知: （1）第一条仅描述数据切分与日志格式；"
             "(2) 第二条给出世界模型键空间白化的核心公式 f(x+1) 与 O(1) 复杂度；"
             "（3）第三条讨论其它无关配置项。" + " 冗余补充句。" * 45, source="proj-m", scope="mixed"),
        _row("M-2", "纯段落无最新认知标签：在梯度截断与残差缩放联合实验中，函数 f(x+1) 和单条说明 (1) 不应被误拆为多条款；"
             "关键结论是 4/5 基准在关闭残差对消后发生显著漂移。" + " 背景说明文本用于拉长整体长度以触发摘录裁剪。" * 15,
             kind="primitive", source="proj-m", scope="plain"),
        _row("M-3", "[反默认认知] 函数缩放公式测试——默认直觉：任意函数值均可线性插值。"
             "最新认知：比较 f(1) 与 f(2) 的 125M scaling 梯度截断缩放行为表明非线性残差项不可忽略。"
             + " 额外实验边界说明文本用于拉长整体长度以触发摘录裁剪。" * 18,
             kind="primitive", source="proj-m", scope="formula", tags=["125M", "scaling", "梯度截断"]),
    ])

    r1 = rds_taste.select_empirical_anchors(query="世界模型 键空间白化", kb_files=[kb], max_chars=260, mode="hook")
    assert r1 and r1[0]["id"] == "M-1" and len(r1[0]["statement"]) <= 260
    assert "f(x+1)" in r1[0]["statement"] and "O(1)" in r1[0]["statement"] and "默认直觉" not in r1[0]["statement"]

    r2 = rds_taste.select_empirical_anchors(query="梯度截断 残差 漂移", kb_files=[kb], max_chars=240, mode="hook")
    assert r2 and r2[0]["id"] == "M-2" and len(r2[0]["statement"]) <= 240 and "4/5" in r2[0]["statement"]

    # Regression: f(1) and f(2) must NOT be mis-split as numbered clauses (1)/(2)
    r3 = rds_taste.select_empirical_anchors(query="125M scaling 梯度截断", kb_files=[kb], max_chars=240, mode="hook")
    assert r3 and r3[0]["id"] == "M-3"
    assert "f(1)" in r3[0]["statement"] and "f(2)" in r3[0]["statement"]


def test_group_c_numeric_negation_protection_and_boundary_budgets(tmp_path: Path):
    kb = tmp_path / "safety.jsonl"
    tricky = (
        "[反默认认知] 数值与否定保护——默认直觉：只要调小学习率即可。"
        "最新认知：在 125M scaling 实验中学习率 1.2e-4 且 95% CI [-0.12, 0.03] 内未显著提升，"
        "不能证明泛化改善，4/5 场景的局部收敛仅在关闭梯度截断时成立，" + "额外背景补充说明" * 40 + "。"
    )
    _write_jsonl(kb, [_row("N-1", tricky, kind="dead_end", source="proj-n", scope="125M scaling", tags=["125M", "scaling", "梯度截断"])])

    res = rds_taste.select_empirical_anchors(query="125M scaling 梯度截断", kb_files=[kb], max_chars=340, mode="hook")
    assert res and res[0]["id"] == "N-1"
    ex = res[0]["statement"]
    assert len(ex) <= 340 and "默认直觉" not in ex
    if "1.2e" in ex:
        assert "1.2e-4" in ex
    if "95% CI" in ex:
        assert "95% CI [-0.12, 0.03]" in ex
    assert "未显著提升" in ex or "不能证明泛化改善" in ex or "仅在关闭梯度截断时成立" in ex

    for budget in (1, 2, 16, 64, 339, 340, 341):
        out_a = rds_taste.select_empirical_anchors(query="125M scaling 梯度截断", kb_files=[kb], max_chars=budget, mode="search")
        out_b = rds_taste.select_empirical_anchors(query="125M scaling 梯度截断", kb_files=[kb], max_chars=budget, mode="search")
        assert out_a == out_b and all(len(item["statement"]) <= budget for item in out_a)

    unbreakable = tmp_path / "unbreakable.jsonl"
    _write_jsonl(unbreakable, [
        _row("U-1", "不" + "能证明125M梯度截断泛化改善且95% CI [-0.12, 0.03]未显著提升" * 12,
             kind="dead_end", source="proj-u", scope="125M", tags=["125M", "梯度截断"])
    ])
    tiny_hook = rds_taste.select_empirical_anchors(query="125M 梯度截断", kb_files=[unbreakable], max_chars=20, mode="hook")
    assert tiny_hook == [] or all(len(a["statement"]) <= 20 for a in tiny_hook)


# =====================================================================
# GROUP D — MULTI-TURN SESSION STATE MACHINE & PERF BENCHMARK
# =====================================================================


def test_group_d_five_turn_replay_and_cumulative_dedup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proj, _, prof_file, _ = _build_synthetic_workspace(tmp_path)
    sid = f"v82817-5turn-{int(time.time() * 1000)}"

    kb_calls = 0
    orig = rds_taste.select_empirical_anchors_detailed

    def _spy(*args, **kwargs):
        nonlocal kb_calls
        kb_calls += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(rds_taste, "select_empirical_anchors_detailed", _spy)

    t1 = experience_brief.build_brief(proj, prompt="世界模型 TTA 快权重", profile_path=prof_file, session_id=sid)
    assert "G-03" in t1 and "相关经验锚点" in t1

    t2 = experience_brief.build_brief(proj, prompt="125M scaling 梯度残差", profile_path=prof_file, session_id=sid, delta_only=True)
    assert "L-01" in t2 and len(t2) <= experience_brief.DELTA_MAX_CHARS

    kb_calls = 0
    assert experience_brief.build_brief(proj, prompt="继续", profile_path=prof_file, session_id=sid, delta_only=True) == ""
    assert kb_calls == 0

    assert "G-03" not in experience_brief.build_brief(
        proj, prompt="再看 TTA 的世界模型", profile_path=prof_file, session_id=sid, delta_only=True
    )
    assert "L-01" not in experience_brief.build_brief(
        proj, prompt="125M scaling 掉点 残差", profile_path=prof_file, session_id=sid, delta_only=True
    )


def test_group_d_top3_before_seen_never_backfills_rank4(tmp_path: Path):
    proj = tmp_path / "proj-top3"
    proj.mkdir()
    (proj / "BELIEFS.md").write_text("- 当前主攻：验证 top-3 先取再过滤\n", encoding="utf-8")
    _write_jsonl(proj / "knowledge.jsonl", [
        _row(f"L-10{i}", f"125M scaling 梯度截断实验结论第 {i} 条。", kind="primitive", source="proj-top3",
             date=f"2025-12-0{5 - i}", scope="125M scaling", tags=["125M", "scaling", "梯度截断"])
        for i in range(1, 5)
    ])
    prof_file = tmp_path / "top3_prof.json"
    prof_file.write_text(json.dumps({}), encoding="utf-8")
    sid = f"v82817-top3-{int(time.time() * 1000)}"

    t1 = experience_brief.build_brief(proj, prompt="125M scaling 梯度截断", profile_path=prof_file, session_id=sid)
    assert "L-101" in t1 and "L-102" in t1 and "L-103" in t1 and "L-104" not in t1

    t2 = experience_brief.build_brief(proj, prompt="分析 125M scaling 与梯度截断", profile_path=prof_file, session_id=sid, delta_only=True)
    assert t2 == "" and "L-104" not in t2


def test_group_d_pre_excerpt_full_digest_identity(tmp_path: Path):
    proj, vault, prof_file, _ = _build_synthetic_workspace(tmp_path)
    cross_kb = vault / "知识库" / "_数据" / "跨项目.jsonl"
    sid = f"v82817-digest-{int(time.time() * 1000)}"

    assert "G-03" in experience_brief.build_brief(proj, prompt="世界模型 TTA 键空间白化", profile_path=prof_file, session_id=sid)
    assert "G-03" not in experience_brief.build_brief(
        proj, prompt="世界模型 快权重 慢权重 信用分配", profile_path=prof_file, session_id=sid, delta_only=True
    )

    # Edit ONLY clause (6) far beyond char 340 -> new _full_digest -> DOES re-emit even on clause (2) query
    rows = [json.loads(line) for line in cross_kb.read_text(encoding="utf-8").splitlines() if line.strip()]
    for r in rows:
        if r["id"] == "G-03":
            r["statement"] = _make_mega_tta_statement(tail_note="新增第四组对照种子验证边界。")
    _write_jsonl(cross_kb, rows)

    assert "G-03" in experience_brief.build_brief(
        proj, prompt="再查 世界模型 TTA 键空间白化", profile_path=prof_file, session_id=sid, delta_only=True
    )


def test_group_d_same_prompt_and_confirm_preserve_non_anchor_channels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proj, _, prof_file, _ = _build_synthetic_workspace(tmp_path)
    sid = f"v82817-nonanchor-{int(time.time() * 1000)}"
    for fn in ("BELIEFS.md", "STATUS.md", "NOTEBOOK.md"):
        _touch_age(proj / fn, 12.0)

    assert "G-03" in skill_router.build_hook_output("世界模型 TTA 快权重", cwd=proj, profile_path=prof_file, session_id=sid)

    kb_calls = 0
    orig = rds_taste.select_empirical_anchors_detailed

    def _spy(*args, **kwargs):
        nonlocal kb_calls
        kb_calls += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(rds_taste, "select_empirical_anchors_detailed", _spy)

    (proj / "NOTEBOOK.md").write_text("主干更新：新增残差正交约束后验证误差下降。\n", encoding="utf-8")
    _touch_age(proj / "NOTEBOOK.md", 11.0)
    out2 = skill_router.build_hook_output("世界模型 TTA 快权重", cwd=proj, profile_path=prof_file, session_id=sid)
    assert kb_calls == 0 and "残差正交约束" in out2

    cards = proj / "cards"
    cards.mkdir(exist_ok=True)
    new_card = cards / "012_new_probe.md"
    new_card.write_text("# New Probe\n", encoding="utf-8")
    _touch_age(new_card, 0.01)

    kb_calls = 0
    out3 = experience_brief.build_brief(proj, prompt="继续", profile_path=prof_file, session_id=sid, delta_only=True)
    assert kb_calls == 0 and "[台账过期告警]" in out3 and "012_new_probe.md" in out3


def test_group_d_turn1_overflow_non_seen_and_128_cap_eviction(tmp_path: Path):
    proj, vault, _, _ = _build_synthetic_workspace(tmp_path)
    (proj / "BELIEFS.md").write_text(
        "- 当前主攻：验证首轮预算溢出时不截断锚点且不记入已展示列表\n"
        + ("核心实验假设与对照边界记录详述内容用于占据首轮正文预算。" * 8) + "\n",
        encoding="utf-8",
    )
    tight_prof = tmp_path / "tight_profile.json"
    tight_prof.write_text(json.dumps({"vault": str(vault), "max_chars": 400}, ensure_ascii=False), encoding="utf-8")
    sid = f"v82817-tight-{int(time.time() * 1000)}"

    t1 = experience_brief.build_brief(proj, prompt="世界模型 TTA 快权重", profile_path=tight_prof, session_id=sid)
    assert len(t1) <= 400 and "G-03" not in t1
    cfile = experience_brief._brief_cache_path(proj.resolve(), sid)
    assert json.loads(cfile.read_text(encoding="utf-8"))["seen_anchors"] == []

    assert "G-03" in experience_brief.build_brief(
        proj, prompt="分析 TTA 世界模型与快权重", profile_path=tight_prof, session_id=sid, delta_only=True
    )

    # 128-item cap & 129th oldest eviction
    sid_cap = f"v82817-cap-{int(time.time() * 1000)}"
    cfile_cap = experience_brief._brief_cache_path(proj.resolve(), sid_cap)
    experience_brief.build_brief(proj, prompt="", profile_path=tight_prof, session_id=sid_cap)
    seeded = json.loads(cfile_cap.read_text(encoding="utf-8"))
    seeded["seen_anchors"] = [f"old_{i:03d}" for i in range(experience_brief.SEEN_ANCHORS_CAP)]
    cfile_cap.write_text(json.dumps(seeded, ensure_ascii=False), encoding="utf-8")

    assert "G-03" in experience_brief.build_brief(
        proj, prompt="世界模型 TTA 快权重", profile_path=tight_prof, session_id=sid_cap, delta_only=True
    )
    after_129 = json.loads(cfile_cap.read_text(encoding="utf-8"))["seen_anchors"]
    assert len(after_129) == experience_brief.SEEN_ANCHORS_CAP and "old_000" not in after_129 and "old_001" in after_129


def test_group_d_cache_fault_tolerance_v1_upgrade_tl_sig_and_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proj, _, prof_file, _ = _build_synthetic_workspace(tmp_path)
    sid = f"v82817-fault-{int(time.time() * 1000)}"
    cfile = experience_brief._brief_cache_path(proj.resolve(), sid)

    cfile.write_text("{corrupt json", encoding="utf-8")
    assert "L-02" in experience_brief.build_brief(proj, prompt="去对消 残差 门控", profile_path=prof_file, session_id=sid, delta_only=True)
    assert json.loads(cfile.read_text(encoding="utf-8"))["cache_version"] == 2

    cfile.write_text("[1, 2, 3]", encoding="utf-8")
    assert "L-02" in experience_brief.build_brief(proj, prompt="去对消 残差 门控", profile_path=prof_file, session_id=sid, delta_only=True)

    # Legacy v1 upgrade preserves unchanged state silently
    sid_v1 = f"v82817-v1-{int(time.time() * 1000)}"
    cfile_v1 = experience_brief._brief_cache_path(proj.resolve(), sid_v1)
    experience_brief.build_brief(proj, prompt="", profile_path=prof_file, session_id=sid_v1)
    cur = json.loads(cfile_v1.read_text(encoding="utf-8"))
    cfile_v1.write_text(json.dumps({
        "sig": "legacy1234", "anchors": ["proj-a:L-01:deadbeef"],
        "fresh_sig": cur["fresh_sig"], "nb_sig": cur["nb_sig"], "tl_sig": cur["tl_sig"],
    }, ensure_ascii=False), encoding="utf-8")
    assert experience_brief.build_brief(proj, prompt="继续", profile_path=prof_file, session_id=sid_v1, delta_only=True) == ""
    upgraded = json.loads(cfile_v1.read_text(encoding="utf-8"))
    assert upgraded["cache_version"] == 2 and upgraded["seen_anchors"] == []

    # Regression: tl_sig hashes first_tl 1:1 so changing line 2 does NOT repeat unchanged line 1
    sid_tl = f"v82817-tl1to1-{int(time.time() * 1000)}"
    tl_state = {"ev2": "event-v1"}
    monkeypatch.setattr(rds_frontier, "build_timeline", lambda *a, **k: {
        "events": [
            {"source": "external_frontier", "ts": f"{TODAY}T10:00:00", "track": "t1", "summary": "TOP-EVENT-STABLE"},
            {"source": "external_frontier", "ts": f"{TODAY}T09:00:00", "track": "t2", "summary": tl_state["ev2"]},
        ],
        "frontier_freshness": {"stale": False},
    })
    experience_brief.build_brief(proj, prompt="", profile_path=prof_file, session_id=sid_tl)
    tl_state["ev2"] = "event-v2-changed"
    assert experience_brief.build_brief(proj, prompt="继续", profile_path=prof_file, session_id=sid_tl, delta_only=True) == ""

    # Session & project isolation
    sid_other = f"v82817-other-{int(time.time() * 1000)}"
    proj2 = tmp_path / "proj-other"
    proj2.mkdir()
    assert experience_brief._brief_cache_path(proj.resolve(), sid) != experience_brief._brief_cache_path(proj.resolve(), sid_other)
    assert experience_brief._brief_cache_path(proj.resolve(), sid) != experience_brief._brief_cache_path(proj2.resolve(), sid)


def test_group_d_simultaneous_channels_dual_notebook_and_900_budget(tmp_path: Path):
    proj, _, prof_file, _ = _build_synthetic_workspace(tmp_path)
    for fn in ("BELIEFS.md", "STATUS.md", "NOTEBOOK.md"):
        _touch_age(proj / fn, 12.0)
    sid = f"v82817-simul-{int(time.time() * 1000)}"
    experience_brief.build_brief(proj, prompt="", profile_path=prof_file, session_id=sid)

    cards = proj / "cards"
    cards.mkdir(exist_ok=True)
    for idx in range(1, 5):
        ci = cards / f"02{idx}_simultaneous_long_experiment_artifact_record_name.md"
        ci.write_text(f"# Simultaneous Card {idx}\n", encoding="utf-8")
        _touch_age(ci, 0.01 * idx)

    (proj / "BELIEFS.md").write_text("- 当前主攻：BELIEFS同步更新标记ALPHA " + ("详细假设说明内容" * 30) + "\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("NOTEBOOK同步更新标记BETA " + ("关键实验排坑细节记录" * 30) + "\n", encoding="utf-8")
    _touch_age(proj / "BELIEFS.md", 10.0)
    _touch_age(proj / "NOTEBOOK.md", 10.0)

    rds_dir = proj / ".rds"
    rds_dir.mkdir(exist_ok=True)
    (rds_dir / "timeline_digest_last.json").write_text(json.dumps({
        "generated_at": f"{TODAY} 10:00",
        "digest": {"headline": "TIMELINE同步更新标记GAMMA " + ("最新前沿摘要进展" * 20)},
    }, ensure_ascii=False), encoding="utf-8")

    delta = experience_brief.build_brief(proj, prompt="世界模型 TTA 快权重", profile_path=prof_file, session_id=sid, delta_only=True)
    assert len(delta) <= experience_brief.DELTA_MAX_CHARS
    assert "[台账过期告警]" in delta and "BELIEFS同步更新标记ALPHA" in delta
    assert "NOTEBOOK同步更新标记BETA" in delta and "TIMELINE同步更新标记GAMMA" in delta
    assert "G-03" not in delta
    assert json.loads(experience_brief._brief_cache_path(proj.resolve(), sid).read_text(encoding="utf-8"))["seen_anchors"] == []

    delta_next = experience_brief.build_brief(
        proj, prompt="再看世界模型 TTA 快权重机制", profile_path=prof_file, session_id=sid, delta_only=True
    )
    assert "G-03" in delta_next and len(delta_next) <= experience_brief.DELTA_MAX_CHARS


def test_group_d_rds_frontier_uses_search_mode(tmp_path: Path):
    proj = tmp_path / "frontier_proj"
    proj.mkdir()
    kb = proj / "knowledge.jsonl"
    _write_jsonl(kb, [_row("F-1", "单次残差门控消融已验证失败。", kind="dead_end", source="proj-f", scope="residual")])
    assert rds_taste.select_empirical_anchors(query="残差", kb_files=[kb], mode="hook") == []
    res = rds_frontier.check_anti_reinvention("残差", project_root=proj, profile={})
    assert any(a["id"] == "F-1" for a in (res.get("internal_kb_matches") or []))


def test_group_d_500kb_kb_warm_performance(tmp_path: Path):
    kb = tmp_path / "perf_500kb.jsonl"
    rows = [
        _row(
            f"P-{i:04d}",
            f"[反默认认知] 合成主题 {i}——默认直觉：默认超参即可泛化。"
            f"最新认知：(1) 编号 {i} 的对照实验表明表征漂移与采样偏差耦合；"
            f"(2) 在第 {i} 组消融中需控制变量并校验置信区间 95% CI [-0.05, 0.04]；"
            f"(3) 附加长程记录用于模拟真实大规模知识库条目长度与结构化分句解析成本。"
            + " 常规实验备忘与边界条件补充说明。" * 8,
            kind=("practice" if i % 3 else "dead_end"), source="perf-kb", date="2025-12-01",
            scope=f"track-{i % 12}", tags=["反默认认知", f"topic-{i % 25}"],
        )
        for i in range(560)
    ]
    rows.append(_row("P-TARGET", _make_mega_tta_statement(), kind="primitive", source="perf-kb",
                     scope="world-model-tta", tags=["世界模型", "TTA", "快权重"]))
    _write_jsonl(kb, rows)
    assert kb.stat().st_size >= 500_000

    warm_hit = rds_taste.select_empirical_anchors(query="世界模型 TTA 快权重", kb_files=[kb], max_chars=340, mode="hook")
    assert warm_hit and warm_hit[0]["id"] == "P-TARGET"

    queries = ["世界模型 TTA 快权重", "125M scaling 梯度截断", "配置终端颜色主题", "去对消 残差 门控", "论文摘要重写 去AI味"]
    samples_ms: list[float] = []
    for i in range(25):
        t0 = time.perf_counter()
        rds_taste.select_empirical_anchors(query=queries[i % len(queries)], kb_files=[kb], max_chars=340, mode="hook")
        samples_ms.append((time.perf_counter() - t0) * 1000.0)

    p50 = statistics.median(samples_ms)
    p95 = sorted(samples_ms)[int(len(samples_ms) * 0.95)]
    assert p50 < 80.0 and p95 < 200.0, f"500KB KB warm query too slow: p50={p50:.2f}ms p95={p95:.2f}ms"
