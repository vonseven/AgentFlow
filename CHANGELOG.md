# CHANGELOG — 版本与更新记录

> 本文件记录 `simulation-lab` 的全部版本演进与重要提交，配合 Git Tag（`v1.0.0`、`v2.0.0` 等）使用，便于在本地与 GitHub 上直接识别当前版本与改造状态。

## 未发布（基于 v2.1.0） · 2026-12-28

- 项目由 AgentFlow 更名为 Coordination Lab，GitHub 仓库名为 `Coordination-Lab`。同步更新展示名称、克隆地址及示例路径。保留 `agentflow` 命令、模块名和环境变量。

## 未发布（基于 v2.1.0） · 2026-12-27

- 新增 [AgentFlow 整包接管与恢复复核](docs/agentflow-takeover.md)。支持 Windows 人工选择 CodeM 或 WorkBuddy、仅有目标时的自主拆解、同批依赖、暂验与收回主控。保留旧现场和单项派工，未引入额外运行依赖。
- 新增需求覆盖表、逐项引文、自检与签收分离、接管请求去重、会话编号提前保存、断点收件及上游变动后的关联失效。补充接管包、暂验副本和现场入口的 Git 忽略规则。
- 结合真实联调修复同一要求多条有效证据被误拒、已声明文件省略 `out/` 前缀被误拒的问题。恢复旧版交付路径供对照，过期版本明确标记。
- 新增 21 项接管回归。完成 7 个真实客户端场景，验收范围、发现的问题和复验结果见[接管验收记录](docs/agentflow-v2-acceptance.md)。更新 [README](README.md) 和协作入口。

## 未发布（基于 v2.1.0） · 2026-12-26

- 初始化 AgentFlow 独立仓库，重写 [README](README.md)，将推演底座说明整理为[独立手册](docs/simulation-lab.md)。补充运行目录、构建产物及常见私钥文件的 Git 忽略规则与检查。
- 新增独立的 `agentflow` 标准库命令和 [操作指南](docs/agentflow-guide.md)。Codex 按需调用，支持 CodeM ACP 派工、WorkBuddy 文件交接、版本核验、补证、定向返工、停止与换端。保留原 `simlab/` 核心。
- 新增 18 项离线回归，将 Git 忽略规则检查移至独立临时仓库，支持在已解绑目录中测试。真实联调结果与未验证范围见[验收记录](docs/agentflow-acceptance.md)。
- 调整首版施工范围，额度改由用户人工值守，移除用量记录、预算限制及按额度自动暂停的开发和验收要求。执行端报错沿用通用异常恢复流程。
- 新增 [AgentFlow 首版施工简案](docs/agentflow-build-brief.md)，汇总确认后的施工范围、接入顺序、成本边界及真实联调验收条件。
- 新增 [AgentFlow 跨工具调度方案三稿](docs/agentflow-codex-control.md)，明确 Codex 主控、按需选择执行端、跨工具交接和逐项验收。补充本机 CodeM 协议探测范围及 GitHub 项目调研。仅更新设计文档。
- 新增 [AgentFlow 额度调度与验收方案二稿](docs/agentflow-budget-plan.md)，比较现成工具，说明按风险分工、独立查漏、返工预算和试点验收方法。仅更新方案文档，未改变程序行为。

## 版本总览

以下历史版本、提交号及标签属于原 `simulation-lab` 项目，供核对底座沿革。AgentFlow 独立仓库从本次导入开始记录框架改动。

| 版本 | Git Tag | 关键提交 | 发布日期 | 当前状态与核心定位 |
|---|---|---|---|---|
| **v2.1.0** | `v2.1.0` | 最新 `HEAD` | 2026-12-25 | **当前正式版（个人易用性升级）**：零新增第三方依赖；新增剧本脚手架 + JSON Schema、大白话下一步引导（`run next`）、审核草稿自动填参（`audit draft`）、单文件离线 HTML 报告（`audit export-html`）、多场对比含 `pass^k`（`audit compare`）、Playwright 可选 `trace.zip` 录包及无 Playwright 外部导入初始化修复 |
| **v2.0.0** | `v2.0.0` | `10009bd` → `e320640` | 2026-12-23 ~ 2026-12-25 | 通用 Agent 剧本推演与独立审计底座首版（纯标准库核心 + 6 适配器 + 8 剧本包 + 34 项验收测试 + 小白上手指南） |
| **v1.0.0** | `v1.0.0` | `8ce134d` | 2026-12-23 | **首版历史基线（只读保留）**：早期产品工作台三剧本推演总控、独立审计与部署脚本（存放于 `推演总控与审计/`，未改动） |

---

## v2.1.0 (2026-12-25)

**核心状态**：零新增第三方依赖（纯 Python 标准库扩展至 23 个模块），重冻核心 SHA-256 为 `7d4097ef09072f124eb34959ef38dcaab826a9cb0bf0c9cce712c4bf191b6c27`，全量 39 项测试通过（38 通过 + 1 预期跳过已归档旧现场）。

### 新增（个人高频使用一键化）
- **剧本一键脚手架与官方 JSON Schema（`simlab/scaffold.py`、`templates/*.schema.json`）**：
  - 新增 `simlab scenario init <目录> --type dir|git|web|persona`，一键生成可直接通过 `lint` 且带 `$schema` 引用的最小剧本包；
  - 新增 `templates/scenario.schema.json` 与 `templates/rubric.schema.json`，让编辑器与编剧 Agent 编写剧本自带结构校验与字段提示。
- **下一步引导与审核草稿自动填参（`simlab/reporting.py`）**：
  - 新增 `simlab run next --control <dir>`，只读判断当前 12 态进度，直接给出“该切哪个窗口、下一步命令模板及可复制给 AI 的指令”（零泄露未来卡与完整会话秘钥）；
  - 新增 `simlab audit draft --control <dir>`，为当前待审门禁自动生成填好 `gate`、`rev`、`target_digest` 与断言骨架的 `verdicts_draft.json` 及预填 `audit decide` 命令。
- **单文件离线 HTML 审计报告（`simlab audit export-html`）**：
  - 纯标准库导出自包含离线 `report.html`（零后台服务、零外网依赖、自动 HTML 转义防 XSS），一页呈现四维回执表、轮次封存时间轴、被替代重放尝试、业务决定单、覆盖缺口及内联截图预览。
- **多场推演横向对比与 `pass^k` 稳定度（`simlab audit compare`）**：
  - 支持一次传入多个运行的控制区目录，自动输出单场明细与按「剧本 × 执行者」分组的通过率、`pass^k` 稳定率、停审/重放统计表（支持 `--out` 落盘 Markdown）。
- **Web/H5 可选 Playwright 录包（`simlab/adapters/web_readonly.py`）**：
  - 复用已有 Playwright（零新装包），支持按需传入 `record_trace: true` 产出 `*_trace.zip` 并纳入证据信封（`type: "playwright_trace"`），默认关闭不影响速度。

### 修复
- **精准化观测适配器能力拦截（`simlab/fsm.py`、`simlab/preflight.py`）**：修复 `v2.0.0` 遗留边界项 #3，当本机未安装 Playwright 且剧本仅声明 `external_observation_import` 时不再误拦初始化；声明浏览器能力或缺失工作台工具时依然严格拦截。

### 测试
- 新增 `tests/test_v21_usability.py`（5 项测试），全套测试增至 **39 项**，更新 `tests/test_t02_fourth_scenario.py` 冻结核心基准至 23 模块新指纹并复测第四/第五剧本双通。

---

## v2.0.0 (2026-12-23 ~ 2026-12-25)

**核心状态**：通用化施工改造与全套验收**已完成**，21 个核心与适配器模块（`simlab/`）冻结 SHA-256 为 `c13f8fcddd468e01ea7133a77dc2ac2ac2c781911e8392d493e6e675dcdda36c`。

### 2026-12-25 — 版本规范与标签体系补齐
- 在 `CHANGELOG.md` 顶部补充版本总览表与全部演进记录，关联各阶段提交与 Git Tag。
- 在 `README.md` 顶部补充版本演进速查表，明确当前已处于 `v2.0.0` 重构完成态。
- 在 `AGENTS.md` 新增跨 Agent 版本号、提交前缀（`[simulation-lab][vX.Y.Z]`）、`CHANGELOG.md` 同步更新与附注 Tag 规范。
- 补打 `v1.0.0`（`8ce134d`）与 `v2.0.0` 附注 Git Tag。

### 2026-12-24 — 上手文档补充（`00ac9b2`）
- 新增 [docs/quickstart-guide.md](docs/quickstart-guide.md)《小白从零上手指南》，提供 3 目录 3 窗口分工、开窗顺序与可直接复制给 AI 的提示词。
- 在 `README.md` 顶部补充“一眼看懂怎么用（3 目录 + 3 对话窗口）”速览。

### 2026-12-23 — 核心底座施工、剧本迁移与验收（`10009bd`、`abbca12`、`29e1e9c`、`f3fc5d9`）
- **通用五层底座 `simlab/`（`10009bd`，纯 Python 标准库核心，导入零副作用）**：
  - 声明式剧本静态预检与版本发布器（`simlab/linter.py`），发布前拦截缺依赖、不可达节点、无出口循环、互斥要求、公开区答案泄露、缺能力与任意命令字段。
  - 拓扑合法随机实例化与声明式条件分支路由器（`simlab/planner.py`），持久化随机种子与运行模式（`adaptive` / `fixed_replay`）。
  - 12 态权威单写入状态机（`simlab/fsm.py`），支持单步按需发卡、先锁计划再执行、验证失效回退重修（`invalidate`）、主动异常停审（`pause`）、退回补证（`supplement`）、授权隔离重放（`replay`）、跨会话接管作废旧会话（`handoff`）、请求幂等与投影重建（`sync`）、业务修复/环境故障/应用超时/未知副作用分账。
  - 独立四维审核与签发引擎（`simlab/auditor.py`），支持过程合规/被测结果/证据充分性/流程裁决四维判定、业务决定单局部断言覆盖（`decide record`）、不含未来卡的权威回执与自动覆盖率汇总（`audit summary`）。
  - 6 个可插拔适配器（`git_workspace` / `snapshot_dir` / `stateless_session` / `workbench_v1` / `web_readonly` / `dialogue_persona`），支持无 Git、无文件交付、桌面 Web/移动 H5 375px 自动只读取证与人格模拟红线检查。
  - M0 只读历史现场解释器（`simlab/legacy_bridge.py`），无副作用解析首版 45 轮有效封存、2 个被替代尝试及 9 组双端回执。
- **标准模板、三方角色提示词与可复用示例剧本（`abbca12`）**：
  - `templates/`（剧本、验收表、审查单模板）与 `prompts/`（编剧/执行/审核提示词）。
  - `scenarios/`：迁移历史三剧本（`workbench_hewei` / `workbench_qingyu` / `workbench_chengming`）与 `_sut_profiles/workbench_v1_8607fbb.json`，新增 `workbench_short`、`web_h5_readonly`、`persona_support`、冻结核心验收第四剧本 `release_health_triage`，以及经独立复核加固并重新冻结核心后的全新未见第五剧本 `policy_config_audit`（无 Git / 无 Office / 无浏览器，仅依赖非 Git 目录快照）。
- **独立复核安全与边界加固（B1–B5 及非阻塞项 #1/#2/#4/#5/#6/#7）**：
  - 强制执行端动作提供非空 `session_id` 租约，并隐藏共享区投影中的完整会话号；
  - 终审门禁不论 `COMPLETE`、`APPROVE_CONTINUE` 还是 `APPROVE_SCOPED` 均强验全分支事件覆盖；
  - 补证入口强验 `gate_id`、拒绝绝对路径并按序号隔离归档同名文件；
  - `init_run` 同步强验 `evidence_adapters` 可用性与必备能力，且 `workbench_v1` 缺失底座工具时不再误报可用；
  - 严格收紧分支条件求值（禁未知键恒真）、按 `entry_events` + 拓扑序派发首步、授权重放清理旧分支污染 `facts`、为 `invalidate_verification` 设置预算上限，并移除核心层对 `workbench_v1` 名称硬编码。
- **完整分层自动化测试套件与文档（`29e1e9c`、`f3fc5d9`）**：
  - `tests/` 共 34 项隔离测试，覆盖基础工程、T01–T14、历史三剧本兼容与真实工作台联调、双次冻结核心零改代码通用性验收（第四/第五剧本）及破坏性异常恢复。
  - 交付架构、编剧规范、异常恢复、旧版迁移文档，并完善 `README.md` 目录结构与 8 剧本清单。

### 保留与兼容
- 完整保留 `推演总控与审计/` 原始首版程序及 `8ce134d7da` Git 历史作为只读参照；更新 `.gitattributes` 对新版文件统一 LF，同时维持旧版文件 `-text` 字节指纹不变。

---

## v1.0.0 (2026-12-23)

- **Git Tag**：`v1.0.0`（提交 `8ce134d7da852c7461803a235e45af256d13c591`）
- 收录产品工作台三剧本推演总控、独立审计程序、启动前预检脚本、底座原始基准清单及初始部署说明。
