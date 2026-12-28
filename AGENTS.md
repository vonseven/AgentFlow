# AGENTS.md — Coordination Lab 跨 Agent 仓库协作规范

本规范适用于所有访问或使用本仓库的 Agent（OpenAI Codex、Google Antigravity、飞书 CodeM 等）。所有面向用户的说明与新建文档默认使用简体中文，代码、命令与技术标识符保留原文。

## Coordination Lab 个人调度入口

用户明确要求用 Coordination Lab 派工或继续已有现场时，先看 [使用说明](docs/agentflow-guide.md)。由 Codex 负责拆分、选择已授权工具、核实成果并记录验收结论。运行 `python -B -X utf8 -m agentflow agents` 发现入口，恢复时用 `--root <现场目录> status` 核实进度。优先复用已有签收结果，不重发状态不明的任务。WorkBuddy 文件交接按半自动报告。额度由用户值守。以下三方推演规则适用于原 `simlab` 推演。

复杂任务先按[接管手册](docs/agentflow-takeover.md)在仓库外用 `init --kit` 保存目标、`--require` 原始要求、`--decision` 已确认决定和获准在拆分前转交的 `--source`，再用 `add --covers` 分配要求并按任务限定材料。向用户说明现场路径。恢复时先核实旧端停止和收件情况，有活动批次不抢占。接管结束后用 `recover` 收回主控，按 `review_order` 对照原件逐项复核。`PROVISIONAL` 不算签收。查清 `unmapped` 和 `pending`，仅以当前有效的 `ACCEPTED` 成果交付。

## 1. 仓库定位与红线

1. **只存可复用资产**：本仓库仅维护 `agentflow/` 调度工具、`simlab/` 通用底座、适配器、模板、提示词、脱敏示例剧本包、自动化测试、文档与只读历史参照（`推演总控与审计/`）。
2. **严禁入库运行现场与敏感数据**：实际推演 `control/`、`workspace/`、运行日志、截图、客户业务数据、凭据及 `.venv` 一律放在仓库外部目录，绝不提交到本仓库。
3. **禁止导入或执行旧版脚本做只读查询**：`推演总控与审计/` 下部分旧脚本在模块顶层含写入逻辑，仅供只读参照；历史现场核查请统一使用 `python -B -X utf8 -m simlab legacy inspect`。
4. **保持轻量化与零副作用**：
   - `simlab/` 核心模块必须仅依赖 Python 标准库，导入时严禁产生任何文件写入、进程修改或网络请求；
   - 严禁使用 `assert` 作为关键权限或完整性守卫（防止 `python -O` 绕过），必须使用 `simlab.errors.ensure` 抛出显式异常；
   - 严禁引入数据库、Web 管理平台、后台守护进程、多 Agent 编排框架或自定义 Agent Skill。

## 2. 角色隔离与跨客户端约定

1. **三方角色分会话运行**：编剧、执行、审核应分处独立会话；执行会话严禁打开 `simulation-lab` 仓库源码或 `control/` 私有目录（除非明确标为已知场景回归且不宣称盲测）。
2. **不把提示词当硬隔离**：所有脚本、测试与报告必须如实区分 `collaborative`（协作模式）与 `host_enforced`（宿主强隔离），缺少宿主命令审计日志或真实设备时必须明确标注 `未验证` / `UNOBSERVED`。
3. **新增场景不动核心**：在已有适配器能力范围内，新增推演场景只能在 `scenarios/<id>/` 下新增声明式剧本包并通过 `simlab scenario lint`，严禁在 `simlab/` 中为特定场景或测试样例写特判。

## 3. 版本号、更新记录与提交规范

- **语义化版本**：版本号遵循 `MAJOR.MINOR.PATCH`（如 `v2.0.0`、`v2.0.1`、`v2.1.0`）。发布代码版本时同步保持 `pyproject.toml`、`simlab/__init__.py` 与 `CHANGELOG.md` 一致（注：调整 `simlab/*.py` 会改变冻结核心指纹，须按 T02 规则重新冻结并复测）。
- **强制更新记录**：每次功能、修复、剧本或重要文档变更，**必须**同步更新 [CHANGELOG.md](CHANGELOG.md)（写明版本、日期、对应提交或改动要点），必要时同步更新 [README.md](README.md) 顶部的版本速查表。
- **提交与标签格式**：
  - 提交前必须运行 `python -B -X utf8 tests/run_all.py` 确认回归通过，并核对 `git status` 与 `git diff --cached --stat`。
  - 提交消息统一带项目与版本前缀：`[simulation-lab][vX.Y.Z] 简明中文变更说明`。
  - 每个发版里程碑必须创建附注标签：`git tag -a vX.Y.Z -m "[simulation-lab][vX.Y.Z] 版本说明"`。
  - 严禁未经用户明确授权自动执行 `git push` 或改写已有历史。
