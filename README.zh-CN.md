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

**面向“一人即科研舰队”的低摩擦科研外骨骼与零 token 确定性验收系统——为推进真实学术边界而生，拒绝量产 AutoResearch 学术垃圾。**

</div>

RDS 让一位研究者与**主模型**（负责假说设计、机理建模、论文正文与图表审美）并肩调度工程代理、外挂前沿大脑与自动零上下文冷眼 PI（支持 Claude Code、Codex、Antigravity、Cursor 等任意命令行 agent）。

> **劝退与边界说明：** RDS **不是**无人值守的 AutoResearch 调参刷榜水文机。选题、科研品味与推翻公设由人掌舵；RDS 负责自动把关前沿对齐、打断 AI 沉没成本盲区、防算力冲突与执行投稿级确定性门禁。

## RDS 主打什么

1. **科研外骨骼，而不是量产垃圾的自动机：** 人类掌握方向判断与突破直觉；AI 负责在锁定测试哈希保护下并行写工程、跑对照、拿原始证据。
2. **自动零上下文“冷眼 PI”（专门治 AI 沉没成本盲区）：** 干活久了的主对话 AI 极易被 100k 历史锁死在局部打补丁。RDS 自动以零 token（`<5 ms`）扫描项目状态与 **AI 自己刚发出的最新汇报**，捕获 4 类真实科研陷阱——*四项发现碎片拼盘*、*失败边界硬套重壳*、*平台期盲目叠骨干/加约束*、*上游代理见顶而下游卡死*——并在后台静默拉起零历史包袱的独立冷眼 PI（`rds review --mode challenge`），自动向**主模型与研究者双方**递上 1–2 句一针见血的反问，无需用户自己会提问。
3. **站在巨人肩膀上加速（`rds frontier align`）：** 提新机制、新损失或破局方案前，自动跨子域扩词、实时检索近一年论文并严查真实 ID（零幻觉），直接拆解前人论文的弱点、可借力积木与可绕过的暗坑。
4. **烧卡与投稿前的零 token 硬门禁：** 数值溯源（`RESULTS.json` / `number_provenance.json`）、纯矢量真实印刷字号图表门禁、锁词 LaTeX 排版审计、先论证后改码审计，以及本地/远程 SSH 防撞卡 GPU 租约全部确定性运行。

## 按需选用三档入口（低摩擦起步）

挑最轻的一档起步，用不到的模块完全隐身不打扰：

| 使用档位 | 适合谁 | 实际用到的命令（全局 `rds` CLI） |
|---|---|---|
| **1. 纯写论文与画图** | 只要审稿、数字核验、顶会纯矢量图与 LaTeX 压页 | `rds verify`、`rds review`、`rds fig <compose\|audit\|joint>`、`rds typeset`（免钩子、免 Vault） |
| **2. 单课题实验攻关（`probe` / `paper`）** | 假说验证、前沿防撞车、跳出调参停滞 | 叠加 `rds status`、`rds frontier align`、`rds ask`、自动冷眼 PI 与 `rds resources preflight` |
| **3. 多线舰队指挥台（`program`）** | 长期开放难题、多课题与本地/远程多卡调度 | 叠加 `program.json` 四态命题树、6 标签 HTML/Obsidian 指挥台（`rds hub`）与可选钩子 |

## 实际使用方式

日常科研直接用大白话和主模型对话即可。RDS 收敛为 **Obelisk 风格核心 6 动词**（`status`、`frontier`、`ask`、`verify`、`review`、`ops`，全部 40 个专精旧动词保持 100% 直调兼容）：

| 科研流中的真实场景 | 后台自动流转的动作 | 零 token 确定性门禁 |
|---|---|---|
| 盘进展或需要拍板 | `rds status --ai` 同步 `.rds/hub_state.json`、滞后雷达与 `research-lead` 大白话 A/B 卡 | 顶层台账过期雷达 + `rds plain`（孤立 A/B 与 27 条机器坏习惯检测） |
| AI 陷入拼盘、停滞或硬套重壳 | `rds_cold_read.py` 自动扫描项目状态与 AI 最新汇报，静默拉起零上下文冷眼 PI | 双通道提醒（主模型 `additionalContext` + 用户端 1–2 句 PI 反问卡片） |
| 提出新机制、新损失或破局点 | `rds frontier align` 扩词检索实时最新论文，拆出可借力积木与前人结构弱点 | 严格候选 ID 防幻觉白名单 + 本地知识库防重复发明检查 |
| 派发 GPU 训练或并行写代码 | `rds resources preflight` 以 FIFO 互斥队列防撞卡；`rds ask` 锁测试哈希隔离工程代理 | 无冲突 `(host, gpu)` 租约 + 系统盘 scratch 上限（`<= 5 GB`）+ 流式静默看门狗 |
| 起草、润色或顶会封板 | `rds review`（首屏 Pitch → 证据/贡献强化分流 → 盲评 A/B）+ 先论证后改码审计 | `rds verify`（`paper_gate`、`manuscript_formal`、`polish_diff` 事实锁、`verify_bib`、`layout_audit`） |
| 制作顶会出版级主图 | 两遍自动格子测量 HTML/SVG + Matplotlib 混合排版（`rds fig compose`）+ 图文联合审计（`rds fig joint`） | 纯矢量 DOM/PDF 门禁（`getScreenCTM()` 印刷字号底线、禁 Type-3/匿名泄密、清单正文同步） |

终端或 CI 中同样可全局直调（`rds setup` 后任意目录可用）：

```bash
rds status --ai                                          # 10 秒决策脉冲 + 自动附带 PI 防惯性反问
rds frontier align "recurrent latent reasoning"          # 站在巨人肩膀上对齐最新论文与前人弱点
rds review --mode challenge                              # 零上下文冷眼 PI 专门抓沉没成本盲区
rds verify paper/ --stage language --code src/ --with-paper  # 一键确定性总检（溯源、叙事、排版、代码）
rds fig compose fig1.html --charts chart_gen.py --out fig1.pdf # 两遍自动测格纯矢量混合出图
rds ops install-cli                                      # 在 ~/.local/bin 安装/刷新跨平台全局 `rds` 命令
```

## 快速上手

RDS 核心技能与全局命令行均可开箱即用，后台钩子**可选且默认克制不打扰**。

### 方式 A：复制提示词交给编程 Agent 引导安装（推荐）

直接发给 Claude Code、Codex、Antigravity、Cursor 或 Gemini CLI——Agent 会先做零改动体检，用一条短消息向你确认选项，再自动跑完配置与验收：

```text
请帮我把 Research Direction Selector（https://github.com/kongtou20070406/research-direction-selector）安装并配置到本地工具目录：
1. 若本地尚未克隆则先 git clone，然后运行 `python scripts/bootstrap.py setup --report-json`，在不修改任何文件的前提下自动嗅探本机 CPU/RAM/GPU、SSD/HDD 存储分层、Python 环境、Agent 技能目录、模型后端及缺失依赖。
2. 简要汇总现状（含自动计算的 CPU/GPU 日常防卡顿红线，以及热权重放固态盘、冷归档放机械盘、系统盘 scratch <= 5 GB 的存储分层建议），在同一条回复里向我确认：
   - 想用哪一档：纯写论文与画图（`minimal`）、单课题实验攻关（`standard`），还是多线全栈指挥台（`full`）？
   - 确认自动嗅探的 CPU/GPU/存储红线，以及要装哪些 Python 依赖组（`paper`、`formal` 或 `all`）？
   - 要安装哪些可选配套工具：Proofline、Obelisk（需 Node >=22.13）以及/或 Cadence（`paper-ai-detector`）？
   - 是否关联 Obsidian/笔记目录（`--vault`）、开启自动外挂前沿大脑（`--enable-frontier-brain`），并初始化第一个项目（`probe` / `paper` / `program`）。
3. 等我确认后，带所选参数运行 `python scripts/bootstrap.py setup --yes`（会一并在 `~/.local/bin` 安装全局 `rds` 命令），最后运行 `rds doctor --env --no-tasks` 完成验收。
```

### 方式 B：终端手动安装

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

python scripts/bootstrap.py setup        # 自动识别后端、链接技能，并在 `~/.local/bin` 安装全局 `rds` 命令
pip install -e ".[all]"                  # 可选：补齐论文与形式化检查依赖
rds init path/to/your-project --mode probe
rds doctor --env --no-tasks
```

完整环境前提、多后端自适应路由（`codex` / `claude` / `openai-http` / `magpie`）、非交互参数、旧项目平滑迁移（`rds migrate`）及可选钩子接入见 [DEPLOY.md](DEPLOY.md)。

## 核心设计原则

1. **主模型独立判断与冷眼反迎合：** 主模型先基于机理形成先验再审阅协作者产物，只收可复现原始证据（单测、反例、Z3/Lean 证书）；出现沉没成本陷阱时由零上下文冷眼 PI 自动提醒双方。
2. **代码纯净度与数值等价（`reference/` 与 `engine/` 分离）：** 核心模型用极简原生 PyTorch 留在 `reference/`（1:1 对齐论文公式）；`Triton`/`CUDA`/`torch.compile` 加速隔离进 `engine/` 并卡死前反向数值等价门禁。
3. **数值溯源、纯矢量审美与临床原典品味：** 文稿数字绑定 `RESULTS.json` / `number_provenance.json`，图表在视觉签收前先过纯矢量与真实印刷字号门禁，全舰队共享三锚点临床原典内核（Popper、Campbell & Stanley、Feynman，`rds taste`）。
4. **人机同源极简工作台：** 人类可见项目面压在 3 个文件（`GOAL.md`、`BELIEFS.md`、`RESULTS.json`）。`rds hub` 编译唯一真源 `.rds/hub_state.json`，纯覆盖投影为 Obsidian 原生 Markdown、6 标签 HTML 指挥台（`00-科研指挥台.html`）与 `rds status --ai`。

三层架构边界（`scripts/`、`skills/`、`extras/`）、CI 体积预算（单文件 `<= 1,000` 行、零历史例外）与全量命令速查见 [CHARTER.md](CHARTER.md)。

## 推荐搭配的开源工具

RDS 可与以下三个专精开源工具按需组合（均为可选）：

- **[Proofline](https://github.com/kongtou20070406/proofline)** — 零 GPU PyTorch Roofline 预算器，在 `reference/` 与 `engine/` 之间给出 Z3 + Lean 4 机器核验时延下界证书。
- **[Obelisk](https://github.com/tommy0103/obelisk)** — 跨会话、跨代理的本地 SQLite 原始证据检索引擎，在上下文压缩或换窗口后快速找回历史讨论与实验记录。
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — 纯 CPU（约 0.12 秒/篇）、词盲的一维小波段落韵律检测器，作为非阻断 `rds cadence` 建议工具挂载。

## 升级与 v6 归档

- **无感升级：** 安全小版本通过 `post-merge` 钩子与 `rds sync` 静默自动同步（无损保留自定义配置、不在聊天里反复打扰）；仅跨大版本或缺少新红线时提示一次 `rds setup --upgrade`（详见 [DEPLOY.md](DEPLOY.md)）。
- **v6 历史归档：** 早期 `v6.3.0` 代码库（含 `native/`、`rds_models/`、`schemas/`）完整保留在 [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) 分支。

## 参与贡献

欢迎提交 Issue、PR 与工作流改进建议，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开源协议

本项目基于 [Apache License 2.0](LICENSE) 开源。`skills/paper-write/references/ars/` 下保留的上游署名与变更记录仍受其上游 [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) 非商业协议约束；`skills/research-lead/` 下的大白话汇报规范与 27 条机器坏习惯检测改编自 [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit)（MIT 协议）。
