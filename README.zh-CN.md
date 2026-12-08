[English](README.md) · 简体中文

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/rds-hero-dark.svg">
  <img src=".github/assets/rds-hero-light.svg" alt="Research Direction Selector" width="100%">
</picture>

# Research Direction Selector (RDS)

[![license](https://img.shields.io/badge/license-Apache%202.0-blue.svg?style=flat-square)](LICENSE)
[![tests](https://github.com/kongtou20070406/research-direction-selector/actions/workflows/test.yml/badge.svg?branch=main&event=push)](https://github.com/kongtou20070406/research-direction-selector/actions/workflows/test.yml)
[![stars](https://img.shields.io/github/stars/kongtou20070406/research-direction-selector?style=flat-square)](https://github.com/kongtou20070406/research-direction-selector/stargazers)
[![v6-legacy](https://img.shields.io/badge/v6%20archive-legacy%2Fv6-lightgrey.svg?style=flat-square)](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6)

**面向“一人即科研舰队”的轻量化科研工作流与确定性验收系统。**

</div>

RDS 让一位研究者与**主模型**（负责选题判断、机理推演、论文正文与视觉审美）并肩调度工程与独立审稿协作者（支持 Claude Code、Codex、Antigravity 等任意命令行代理），并用零 LLM token 的确定性脚本把住代码、理论与排版底线。

> **适用范围与劝退提示：** RDS v8 面向开放性科学探索、机器学习机制/理论迭代以及 LaTeX + Python 科研流。它**不是**全自动盲目调参或刷榜工具——每次实验前都需要先和模型一起把可证伪假说和基线讲清楚。

## 快速上手（无需后台钩子即可使用）

RDS 的核心技能与校验脚本都可以独立运行；后台路由与简报钩子**完全可选且默认温和低打扰**。

### 方式 A：复制提示词交给你的编程 Agent 一键引导安装（推荐）

把下面这段话直接发给 Claude Code、Codex、Antigravity、Cursor 或 Gemini CLI——Agent 会先做零改动本机体检，用两三句话向你确认需要装哪些配套包，再自动完成非交互配置与验收：

```text
请帮我把 Research Direction Selector（https://github.com/kongtou20070406/research-direction-selector）安装并配置到本地工具目录：
1. 若本地尚未克隆则先 git clone，然后运行 `python scripts/bootstrap.py setup --report-json`（零改动自动嗅探本机 CPU/RAM/GPU 性能、Python 环境、Agent 技能目录、可用模型后端及缺失的可选依赖包）。
2. 简要告诉我本机已具备的环境与自动计算出的日常使用保护红线（CPU 线程上限 + 低优先级 + GPU 显存上限并至少留足 4–6 GB 防 Windows WDDM 共享显存导致桌面卡顿），并在同一条回复里向我确认四件事：
   - 是否按自动嗅探出的 CPU 与 GPU 日常保护红线写入本地配置（或调整为自定义上限）？
   - 是否顺手安装可选 Python 依赖组：`paper`（PyMuPDF/Matplotlib/Pillow，用于论文 PDF 排版与图表审美门禁）、`formal`（Z3/SymPy/Hypothesis，用于形式化与定理核验），或 `all` 全装？
   - 是否顺手安装配套开源工具：Proofline（零 GPU PyTorch Roofline + Z3/Lean 4 算子时延下界核验）、Obelisk（跨会话 SQLite 原始证据检索，需 Node >=22.13），以及/或 Cadence（`paper-ai-detector` / HoloCadence-1D 纯 CPU 词盲段落韵律非阻断建议工具）？
   - 是否关联本地笔记/Obsidian 目录（`--vault`）并初始化第一个课题目录（`probe` 灵感探针 / `paper` 专题成文 / `program` 长期探索），以及保持免钩子模式（`standard`）还是打印可选钩子配置（`full`）？
3. 等我确认后，用非交互命令 `python scripts/bootstrap.py setup --yes` 带上我选定的 `--extras` / `--install-companions` / `--preset` / `--vault` 参数执行安装（如需建项目一并运行 `--init-project`），最后运行 `python scripts/doctor.py --env --no-tasks` 完成自检。
```

### 方式 B：在终端手动运行

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

# 1. 交互式首次引导（自动识别 codex/claude/OpenAI 后端、按需安装依赖组与配套包并链接技能）
python scripts/bootstrap.py setup

# 2. 或非交互一行装齐 Python 依赖组 + 配套工具包 + 零路径 `rds` 驾驶舱命令
python scripts/bootstrap.py setup --yes --extras paper,formal --install-companions proofline,obelisk
pip install -e ".[all]"   # 注册核心 5 动词（`rds status` / `rds verify` / `rds review` / `rds program` / `rds ask`/`flow`）及全部细分工具

# 3. 初始化第一个项目（probe / paper / program；--vault 笔记库为可选）
python scripts/bootstrap.py --init-project path/to/your-project --mode probe
```

### 方式 C：让旧项目自主平滑接入新版本（复制提示词给你的 Agent）

如果你已有旧版 RDS 项目（例如沿用 `proved`/`partial` 旧状态、`GOAL.md` 里混有流程门禁、或还在手填 `cards/` 实验卡），把下面这段话直接发给任意编程 Agent——它会先零改动盘点差异，向你一次确认，再带备份完成无损升级（绝不自动改 `GOAL.md`，也不删历史实验卡）：

```text
请帮我把旧科研项目 <项目目录> 安全升级并接入新版 RDS 工作流（v8.3）：
1. 先运行零改动诊断 `rds migrate <项目目录> --report-json`，检查 `program.json` 旧状态、`.agents/brief.json`、旧版 `cards/` 实验卡，以及 `GOAL.md` 中是否混入了流程门禁条款。
2. 用三句话向我汇总现状，并在同一条回复里确认三件事：
   - 是否把 `program.json` 旧状态无损规范为严格四态（`confirmed / falsified / unproven / out_of_domain`，其中 `partial` 映射为 `unproven` 绝不误判为证伪），并在 `.agents/brief.json` 开启 Proofline `3×` 理论下界效率闭环（`>=15 分钟` 运行生效）？
   - 新实验是否停止手填 Markdown 实验卡，改用自动 SHA-256 封存的 `run_spec.sealed.json`（`rds program seal-run`），同时把已有 `cards/` 保持原样作为只读历史归档？
   - 若 `GOAL.md` 混入了流程/验收门禁，列出具体行号征求我同意后再调整（绝不擅自改动 `GOAL.md`）。
3. 等我确认后，运行 `rds migrate <项目目录> --apply`（自动备份原文件至 `.agents/migration_backup/`），再用 `rds doctor --project <项目目录> --retro --no-tasks` 与 `rds status <项目目录> --ai` 验证接入成功。
```

日常科研中，你**完全不需要手动敲任何指令**——只需用自然语言和主模型对话。所有 `rds` 工具都是**面向 AI 的后台工具带**：由 AI 自动感知论文门禁状态、静默调用零路径校验（`--ai` / `--json` 结构化结果），再把结论、原始证据与需要你拍板的选项用平实语言呈给你：

| 你在对话里说的需求 | 后台自动流转的工作 | 交付前的确定性验收 |
|---|---|---|
| “在卡上试试这个新机制” | `research-gate` 查历史禁区；`reference/` 写纯净 PyTorch，可选跑 Proofline 算下界，有空间再进 `engine/` | AST 纯净度 + 前向/反向数值等价 + 同配方多随机种子基线 |
| “让独立审稿人核一下这条证明” | 并发启动只读审稿代理，只收可核验原始证据（不收口头结论） | Lean 4 / SymPy / Python 反例或纯 CPU 探针复核 |
| “写第 X 节 / 切到顶会排版” | `paper-write` 三道人审闸门：Pitch 冷读对拍 → 证据/叙事硬分流 → 纯润色（待补数字用 `% gate-sorry` / `TBD` 登记） | `paper_gate --polish-diff` 润色防篡改、`review_panel --compare` 成对盲审、`manuscript_formal`、`--layout-check --render-pages` |
| “画一张机制主图” | 主模型直接设计并编写 Matplotlib/TikZ/HTML+SVG 绘图代码，从 `RESULTS.json` 绑定数字 | `save_clean_pdf()` / `render_html_svg.py` DOM 溢出探针 + `audit_figure_taste.py`（含 PDF Type 3 与双盲体检）+ 主模型终审 PNG |
| “修一下双栏公式溢出和三线表，顺便按 ICML 压页” | 主模型先用 `layout_audit.py --snapshot-prose` 锁正文指纹，一次性成批修完 `.tex` 溢出并校验零改词 | `layout_audit.py` 行号定位 + PDF 撞框/孤立标题核查 + `--verify-prose` |
| “这边拉蜂群干活，那边新开对话改论文” | `scripts/quota_router.py` 观测各会员消耗速率与配速状态（`CONSERVE`/`SURPLUS`，默认建议模式守住质量底线、遇 `429` 自动同档降级、按需显式外派 `auto:<tier>`；原生 `/swarm` 严控 `<= 1–2` 大脑）；`scripts/sessions.py` 登记并行会话与 worktree | 确定性路径/GPU 冲突拦截 + 先验收集成再清理工作区 |

## 三档探索模式（`probe` / `paper` / `program`）

- **`probe`（灵感探针）：** 零配置、用纯 CPU 或原生 PyTorch 快速验证一个核心直觉，不铺重装备。
- **`paper`（专题成文）：** 仅需 `.agents/brief.json` 与 `paper_gate.json` 即可跑通单篇论文，日常产出 arXiv PDF 并用 `% gate-sorry` / `TBD` 追踪待补数字，定稿 `--no-sorry` 时统一清零。
- **`program`（长期科学探索）：** 围绕开放性核心难题推进，借助 `program.json` 命题树、双镜头焦点切换（全局模式 + `focus.note` 局部焦点）与跨项目知识库沉淀长期发现——论文只是探索途中的自然里程碑。

## 核心设计原则

1. **主模型主见与独立判断（反迎合）：** 主模型先基于物理/数学机理形成独立判断，再看协作者输出或回应引导性追问；协作者只交可核验原始证据（测试、反例、Z3/Lean 证书），不替主模型拍板；遇到与已证实禁区或简洁性冲突的方案，主模型坦诚反驳并给出反例或替代路径。
2. **代码纯净度与数值等价（`reference/` 与 `engine/` 分离）：** 核心模型用极简原生 PyTorch 留在 `reference/`（一分钟可逐行对应论文公式）；设备相关的 `Triton`/`CUDA`/`torch.compile` 提速算子隔离进 `engine/`，并强制通过前向与反向数值等价门禁。
3. **理论绑定与原典科学品味：** 正文定理与表格由 `manuscript_formal.py` 机械核验 `RESULTS.json` 绑定、95% CI 方向与 `code_ref`；全舰队共享名人原典品味宪法（`rds taste`）与不截断的实证反默认锚点。
4. **极低认知负担与人机同源工作台：** 人类可见项目面压成 3 个文件（`GOAL.md`、`BELIEFS.md`、`RESULTS.json`），`rds hub` 编译唯一真源 `.rds/hub_state.json`，同步无损投影为 Obsidian 原生 Markdown（`00-科研总览.md`、`00-知识与反默认索引.md`、各课题带围栏保护手写区的 `00-总览（先看这页）.md`）、四标签网页（`00-科研指挥台.html`）以及 AI `rds status --ai [--all]`，确保你看到的与 AI 看到的逐字段一致。

后续开发纲领（分层边界：核心 `scripts/`、领域 `skills/`、可选个人运维与协作 `extras/ops/` 与 `extras/collab/`，CI 体积预算与命令速查）见 [CHARTER.md](CHARTER.md)。

## 推荐搭配的开源生态工具

RDS v8 专注于研究方向、工作流与确定性门禁，推荐与以下两个专精工具配合使用：

- **[Proofline](https://github.com/kongtou20070406/proofline)** — *零 GPU PyTorch 性能预算器：在显式理想化 Roofline / 调度模型下输出 Z3 + Lean 4 机器核验时延下界证书。* 恰好卡在 `reference/` 与 `engine/` 之间：写任何 Triton/CUDA 核之前，先在 CPU 上算出算子的 `compute`/`memory`/`serial` 理论极限，确认真有优化空间再动手，省下大量盲目优化的时间。
- **[Obelisk](https://github.com/tommy0103/obelisk)** — *跨会话、跨代理的本地 SQLite 原始证据检索引擎。* 与 RDS 的单轮轻量简报和 `program.py freeze` 阶段封包互补，在上下文压缩或新开会话后迅速找回历史实验与讨论原文。
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — *纯 CPU（约 0.12 秒/篇）、100% 词盲的一维句法韵律小波段落定位工具。* 仅作为非阻断建议型 `rds cadence` 挂载在 `rds polish-check` 事实锁之后，用来精准定位均质 AI 韵律段落与拼接突变点做局部微调，绝不设成 Exit-1 硬门禁以防 Goodhart 改烂论文。

## 安装与部署

完整环境前提、多后端自适应路由（`codex` / `claude` / OpenAI 兼容接口 / `magpie`）、可选钩子接入与协作者上车详见 [DEPLOY.md](DEPLOY.md)：

```bash
python scripts/bootstrap.py setup --report-json   # 零改动输出 JSON 环境与配套包状态快照
python scripts/bootstrap.py setup --yes           # 非交互默认初始化（可用 --preset minimal 仅链接技能）
python scripts/doctor.py --env --no-tasks         # 随时校验技能链接、路由、模型后端与配套工具状态
```

## 从 v6 升级说明

如果你需要查阅早期的 RDS v6 代码（`v6.3.0`，包含 `native/`、`rds_models/` 与 `schemas/`），它完整保留在 [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) 分支。RDS v7 用上述更轻、经过实战检验的技能与确定性门禁架构取代了早期厚重的外壳层。

## 参与贡献

欢迎提 Issue、PR 与工作流改进建议，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开源协议

本项目基于 [Apache License 2.0](LICENSE) 协议开源。注意：`skills/paper-write/references/ars/` 下保留的上游署名与变更记录仍受其上游 [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) 非商业协议约束。
