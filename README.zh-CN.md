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

**面向“一人即科研舰队”的轻量化科研工作流与零 token 确定性验收系统。**

</div>

RDS 让一位研究者与**主模型**（负责假说设计、机理建模、论文正文与图表审美）并肩调度工程与只读审稿代理（支持 Claude Code、Codex、Antigravity、Cursor 等任意命令行 agent），并用确定性 Python 门禁在烧算力或投稿前拦住代码漏洞、数值漂移和视觉硬伤。

> **劝退与边界说明：** RDS v8 面向开放性科学探索、机器学习架构/理论迭代以及 LaTeX + Python 科研流。它**不是**无人值守的自动调参器或刷榜循环——每次开跑前都需要先和模型共同定义可证伪假说与公平基线。

## 实际使用方式

日常科研中无需手敲命令，直接用自然语言和主模型对话即可。RDS 作为**面向 AI 的后台工具带**（`rds` CLI + 标准 agent skills，零强制钩子），由 AI 静默运行校验，只把结论、原始证据和需要你拍板的选项呈出来：

| 你在对话里提的需求 | 后台静默流转的动作 | 零 token 确定性门禁 |
|---|---|---|
| “用大白话盘一下各条线进展” | `research-lead` 静默跑 `rds status --ai`（含 `v8.7` 过期雷达），沿用 `ml-paper-audit` 的五槽位大白话汇报协议、显式 A/B 拍板选项与主会话隔离（禁自造名、禁缩写、禁公式、禁标题墙与日志倾倒） | 顶层台账滞后雷达 + 同仓支线知识库汇聚 + `rds plain`（孤立 A/B 选项、对话大白话与 27 条机器坏习惯检测） |
| “上卡验证这个新机制” | `research-gate` 先过 60 秒反重复发明预检（`rds frontier check` / `rds frontier scan` + `rds kb` + 已有脚本复用）；`reference/` 写纯净 PyTorch，可选用 Proofline 算理论下界，有空间再进 `engine/` 写算子 | 外界前沿与内部禁区预检 + AST 纯净度 + 前反向数值等价 + 同配方多随机种子基线 |
| “让独立审稿人核一下这条证明” | 并发拉起只读审稿代理，只收可复现原始证据（不收口头结论） | Lean 4 / SymPy / Python 反例或纯 CPU 探针复核 |
| “写第 3 节 / 准备顶会封板” | `paper-write` 三道人审闸门：首屏 Pitch → `[EVIDENCE]`/`[PROSE]` 分流 → 纯润色（盲审自动附带渲染页图与 `figures_sha256`；code-audit 核查论文公式与打分对称性） | `paper_gate.py --milestone`（`paper_narrative_checks.py` 缩写冲突/孤立图表/TOST 谬误、`manuscript_formal.py` `number_provenance.json` + `ci_of`、`polish_diff.py` 排版参数免误报事实锁、`verify_bib.py` arXiv/Crossref/OpenAlex/Semantic Scholar + `CITE-UNCHECKED`） |
| “画一张主图” | 主模型用 `1:1 pt` 纯矢量 HTML/SVG（`templates/html_{macro_micro_mechanism,training_swimlane,composite_payoff}.html`）、Ti*k*Z 或 Matplotlib 直接出图并绑定 `RESULTS.json` | `render_html_svg.py` DOM/SVG 探针（`getScreenCTM()` 真实印刷字号、`text_on_mark`、禁 `<pattern>`/`paint-order`）+ `audit_figure_taste.py --views`（`.html` 审计、`squint.png` 眯眼层次、XY 切分面板图、PDF Type-3/双盲） |
| “修双栏溢出并按 ICML 压页” | 先用 `layout_audit.py --snapshot-prose` 锁正文词序，成批修完 `.tex` 溢出后再验零改词 | `layout_audit.py` 行号定位 + PDF 撞框/孤立标题检查 + `--verify-prose` |
| “并行拉代理干活但别卡死本机” | `rds resources` 按本机硬件落实 CPU/GPU 与 SSD/HDD 存储分层红线；`scripts/quota_router.py` 监控配速并自动 `429` 降级；`scripts/sessions.py` 登记并行 worktree | 路径/GPU 冲突拦截 + 系统盘 scratch 上限（`<=5 GB`）+ 先验收集成再清理 |

如果你习惯在终端或 CI 里直接调用，核心命令同样开箱即用：

```bash
rds status --ai                                          # 读取唯一真源 .rds/hub_state.json 输出 10 秒决策脉冲
rds frontier check --query "recurrent latent reasoning"  # 60 秒反重复发明预检（外界最新论文 + 内部知识库 + 仓内可复用脚本）
rds timeline --hours 72                                  # 过去 72 小时双轨时间线（外界前沿论文 × 内部转向、实验结果与云端作业）
rds verify paper/ --stage language --code src/ --with-paper  # 一键确定性总检（溯源、叙事、排版、代码核查）
rds fig html fig1.html --out fig1.pdf --venue icml --span full --png
rds fig audit fig1.png --source fig1.html --views views/ # 物理/HTML/PDF 门禁 + 1.2mm 眯眼图与面板裁切
rds hub --vault ~/notes/research                         # 编译 .rds/hub_state.json -> Obsidian 原生 MD（含 GOAL C0-C3）与 HTML 指挥台
```

## 快速上手

RDS 核心技能与校验脚本均可独立运行，后台提示钩子**完全可选且默认温和不打扰**。

### 方式 A：复制提示词交给编程 Agent 引导安装（推荐）

直接发给 Claude Code、Codex、Antigravity、Cursor 或 Gemini CLI——Agent 会先做零改动体检，用一条短消息向你确认选项，再自动跑完非交互配置与自检：

```text
请帮我把 Research Direction Selector（https://github.com/kongtou20070406/research-direction-selector）安装并配置到本地工具目录：
1. 若本地尚未克隆则先 git clone，然后运行 `python scripts/bootstrap.py setup --report-json`，在不修改任何文件的前提下自动嗅探本机 CPU/RAM/GPU、SSD/HDD 存储分层、Python 环境、Agent 技能目录、模型后端及缺失依赖。
2. 简要汇总现状（含自动计算的 CPU/GPU 日常防卡顿红线，以及热权重放固态盘、冷归档放机械盘、系统盘 scratch <= 5 GB 的存储分层建议），在同一条回复里向我确认：
   - 是否把自动嗅探出的 CPU、GPU 与存储分层保护红线写入本地配置（或调整上限）？
   - 要安装哪些可选 Python 依赖组：`paper`（PyMuPDF/Matplotlib/Pillow）、`formal`（Z3/SymPy/Hypothesis）还是 `all`？
   - 要安装哪些可选配套工具：Proofline、Obelisk（需 Node >=22.13）以及/或 Cadence（`paper-ai-detector`）？
   - 是否关联 Obsidian/笔记目录（`--vault`）、初始化第一个项目（`probe` / `paper` / `program`），以及保持免钩子（`standard`）还是打印可选钩子片段（`full`）？
3. 等我确认后，带所选参数运行 `python scripts/bootstrap.py setup --yes`（如需建项目一并传 `--init-project`），最后运行 `python scripts/doctor.py --env --no-tasks` 完成验收。
```

### 方式 B：终端手动安装

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

python scripts/bootstrap.py setup        # 交互式首次引导（自动识别 codex/claude/OpenAI/magpie 后端并链接技能）
pip install -e ".[all]"                  # 注册 `rds` 命令行（`rds status` / `rds verify` / `rds review` / `rds fig` / `rds hub` 等）
python scripts/bootstrap.py --init-project path/to/your-project --mode probe
```

完整环境前提、多后端自适应路由（`codex` / `claude` / `openai-http` / `magpie`）、非交互参数、旧项目平滑迁移（`rds migrate`）及可选钩子接入均集中在 [DEPLOY.md](DEPLOY.md)。

## 三档探索模式（`probe` / `paper` / `program`）

| 模式 | 适用场景 | 轻量配置 |
|---|---|---|
| **`probe`（灵感探针）** | 用纯 CPU 或原生 PyTorch 快速检验一个核心直觉 | 零胶水配置，单目录即跑 |
| **`paper`（专题成文）** | 单篇论文从初稿打磨到顶会定稿 | `.agents/brief.json` + `paper_gate.json`；待补数字用 `% gate-sorry` 追踪，定稿 `--no-sorry` 清零 |
| **`program`（长期探索）** | 围绕开放性难题推进多篇论文与持续积累 | `program.json` 四态命题树 + `GOAL.md` 判据 + 跨课题 Obsidian / HTML 指挥台 |

## 核心设计原则

1. **主模型独立判断（反迎合）：** 主模型先基于物理与数学机理形成先验，再审阅协作者产物；协作者只交可复现原始证据（单测、反例、Z3/Lean 证书），不替主模型拍板；方案违背已证实禁区或简洁性时直接指出。
2. **代码纯净度与数值等价（`reference/` 与 `engine/` 分离）：** 核心模型用极简原生 PyTorch 留在 `reference/`（逐行对齐论文公式）；`Triton`/`CUDA`/`torch.compile` 等设备加速隔离进 `engine/`，并卡死前反向数值等价门禁。
3. **数值溯源、视觉硬门禁与原典品味：** 文稿数字绑定 `RESULTS.json` / `number_provenance.json`，图表在视觉签收前先过纯矢量与真实印刷字号门禁，全舰队共享名人原典品味宪法（`rds taste`）。
4. **极低认知负担与人机同源工作台：** 人类可见项目面压在 3 个文件（`GOAL.md`、`BELIEFS.md`、`RESULTS.json`）。`rds hub` 编译唯一真源 `.rds/hub_state.json`，纯覆盖投影为 Obsidian 原生 Markdown（`00-科研总览.md`、各课题 `00-总览（先看这页）.md`、`GOAL.md` 镜像）、四标签 HTML 指挥台（`00-科研指挥台.html`，含 `C0–C3` 实时进度卡）与 `rds status --ai`。

三层架构边界（`scripts/`、`skills/`、`extras/`）、CI 体积预算与全量命令速查见 [CHARTER.md](CHARTER.md)。

## 推荐搭配的开源工具

RDS v8 可与以下三个专精开源工具按需组合（均为可选）：

- **[Proofline](https://github.com/kongtou20070406/proofline)** — 零 GPU PyTorch Roofline 预算器，在显式理想化调度模型下给出 Z3 + Lean 4 机器核验时延下界证书；卡在 `reference/` 与 `engine/` 之间，确认真有优化空间再写内核。
- **[Obelisk](https://github.com/tommy0103/obelisk)** — 跨会话、跨代理的本地 SQLite 原始证据检索引擎，在上下文压缩或换窗口后快速找回历史讨论与实验记录。
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — 纯 CPU（约 0.12 秒/篇）、100% 词盲的一维小波段落韵律检测器，仅以非阻断 `rds cadence` 建议工具挂载在 `rds polish-check` 事实锁之后。

## 升级与 v6 归档

- **版本升级（如 `v8.8 -> v8.9`）：** 同主版本小升级由 `post-merge` 钩子与 `rds sync` 静默自动同步（无损保留自定义配置、不再在聊天里打扰确认）；仅跨大版本或缺少新保护红线时提示一次 `bootstrap.py setup --upgrade`（完整升级与旧项目 `rds migrate` 指南见 [DEPLOY.md](DEPLOY.md)）。
- **v6 历史归档：** 早期 `v6.3.0` 代码库（含 `native/`、`rds_models/`、`schemas/`）完整保留在 [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) 分支。

## 参与贡献

欢迎提交 Issue、PR 与工作流改进建议，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开源协议

本项目基于 [Apache License 2.0](LICENSE) 开源。`skills/paper-write/references/ars/` 下保留的上游署名与变更记录仍受其上游 [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) 非商业协议约束；`skills/research-lead/` 下的大白话汇报规范与 27 条机器坏习惯检测改编自 [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit)（MIT 协议）。
