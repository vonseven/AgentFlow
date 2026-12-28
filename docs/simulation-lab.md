# simulation-lab 推演底座手册

[返回 Coordination Lab 首页](../README.md) · [查看跨工具派工说明](agentflow-guide.md)

本手册介绍内置的剧本推演与独立审计工具。文中历史提交号和版本标签来自原项目。日常跨工具派工使用 `python -m agentflow`。

> **推演底座版本 `v2.1.0`（个人易用性升级版）** ｜ 完整更新记录见 [**CHANGELOG.md**](../CHANGELOG.md) ｜ 纯 Python ≥ 3.12 标准库核心（23 模块，零新增第三方依赖） ｜ 原有 39 项分层自动化测试 ｜ 保留首版只读基线 `v1.0.0`（`8ce134d7da`）

| 版本 / Git Tag | 日期 | 状态与核心变化 |
|---|---|---|
| **`v2.1.0`**（当前） | 2026-12-25 | 零新依赖个人效率升级：剧本脚手架 `scenario init` + JSON Schema、下一步引导 `run next`、审核草稿 `audit draft`、单文件离线 HTML 报告 `audit export-html`、多场横向对比含 `pass^k`（`audit compare`）、Playwright 可选 `trace.zip` 录包 |
| **`v2.0.0`** | 2026-12-23 ~ 2026-12-25 | 完成通用五层底座重构（`simlab/` + 6 适配器 + 8 声明式剧本包 + 34 项测试 + [小白上手指南](quickstart-guide.md)），详见 [CHANGELOG.md](../CHANGELOG.md) |
| **`v1.0.0`** | 2026-12-23 | 原始产品工作台三剧本推演总控与独立审计基线（`8ce134d7da`，只读保留于 `推演总控与审计/`） |

> **新手第一次用？先看这里** 👉 [**《小白从零上手指南》**](quickstart-guide.md)（3 分钟看懂：**不用复制总控程序**、文件夹放哪、开哪 3 个 AI 对话窗口、可直接复制给 AI 的对话指令！）

`simulation-lab` 是一套轻量、本地优先、跨模型与跨客户端（Codex / Antigravity / 飞书 CodeM 等）的 **Agent 剧本推演、执行控制与独立审计底座**。

### 一眼看懂怎么用（3 个目录 + 3 个对话窗口）

- **不用复制 `simulation-lab` 程序！** 仓库永远只有一份；新剧本写在 `scenarios/<剧本名>/`，每次推演在**仓库外面**新建一个运行目录（如 `D:\sim-runs\run-01\`），程序会自动分成 `control/`（总控与答案）和 `workspace/`（执行工作区）。同时跑多个剧本就建多个 `run-01`/`run-02`，互不干扰。
- **开 3 个独立的 AI 对话窗口**：
  1. **编剧窗口**（打开 `Coordination Lab`）：听你的大白话目标，在 `scenarios/<剧本名>/` 写剧本并通过 `lint`，**写完就关掉**（避免带着答案去执行）。
  2. **总控 + 审核窗口**（打开 `Coordination Lab` + 仓库外 `run-01/`）：帮你执行初始化、投递单步任务卡、审核并签发回执。
  3. **执行窗口**（**只打开** `D:\sim-runs\run-01\workspace\`，绝不看 `control/` 和剧本源码）：按 `_simlab_view/current_task.md` 单步推进，遇 `IN_REVIEW` 或异常立即停下。
- 详细图文步骤与可直接复制的开窗提示词，请直接阅读 👉 [**docs/quickstart-guide.md**](quickstart-guide.md)。

它采用“**纯本地文件 + 可选 Git + Python 标准库核心 + 可插拔适配器 + CLI**”架构，不引入数据库、Web 控制台、后台常驻服务、多 Agent 编排框架或自定义 Agent Skill。

### 仓库结构一览

```text
Coordination Lab/
├── agentflow/               # 跨工具派工与验收
├── simlab/                  # L1 通用控制与审计核心 + L2 六类可插拔适配器（纯标准库）
├── scenarios/               # L3 八个声明式剧本包（含历史三剧本迁移与跨场景通用验收样例）
├── templates/               # 标准剧本/验收/审查单模板与 JSON Schema
├── prompts/                 # 编剧 / 执行 / 审核三方独立角色提示词
├── docs/                    # 架构边界、编剧规范、异常恢复、小白指南与旧版迁移文档
├── tests/                   # 39 项隔离自动化测试套件（Layer 1–5 + T01–T14 + v2.1 易用性）
└── 推演总控与审计/           # 原始首版基线（提交 8ce134d7da，只读对照未改）
```

---

## 1. 这个程序是什么

给定一个目标、一组边界和一个被测对象，本底座支持完整的推演生命周期：

```text
自然语言需求 → 编剧 Agent 编写声明式剧本 → 静态预检(lint)与发布(publish)
→ 创建隔离运行实例(control 与 workspace 物理分离)
→ 单步按需发卡(open) → 执行 Agent 锁计划/行动/取证/封存
→ 独立审核 Agent 四维核验与签发权威回执(零未来卡泄露)
→ 异常停审 / 退回补证 / 授权隔离重放 / 跨会话接管 → 自动覆盖率汇总
```

它已彻底摆脱早期“固定三个产品工作台剧本、固定三门禁、固定 Git/Office”的限制，核心程序零硬编码，可通过剧本包与适配器服务于工作台回归、Web/H5 只读测试、非 Git 目录任务、Agent 行为评估与人格模拟。

> 原始首版基线（提交 `8ce134d7da`）完整保留于 `推演总控与审计/` 作为只读历史参照，并可通过 `simlab legacy inspect` 只读解释历史 45 轮封存、2 个被替代尝试与 9 组回执。

---

## 2. 如何安装和初始化

### 2.1 环境要求

- **必选**：Python >= 3.12（核心引擎 `simlab/` 仅使用 Python 标准库，零强制第三方依赖）。
- **按需可选**：
  - Git（仅在使用 `git_workspace` 适配器时需要）；
  - `playwright` + 本机 Edge/Chromium（仅在使用 `web_readonly` 自动浏览器取证时需要，Windows 优先调用系统 Edge，不强制重新下载浏览器）；
  - `openpyxl` / `python-docx`（仅在重新生成虚构 Office 样本时需要）。

### 2.2 只读自检（不会写入任何文件）

在仓库根目录打开终端（PowerShell 或 Bash）：

```powershell
python -B -X utf8 -m simlab --version
python -B -X utf8 -m simlab adapters
```

`adapters` 会只读探测本机已注册的 3 个工作区适配器（`git_workspace` / `snapshot_dir` / `stateless_session`）与 3 个观测适配器（`workbench_v1` / `web_readonly` / `dialogue_persona`），并如实标出缺失依赖与客观限制（例如本机无 `soffice` 或无 PC 原生 UIA 驱动）。

---

## 3. 如何让 Agent 创建新剧本

1. 新开一个**编剧会话**，向任意 Agent（Codex / Antigravity / CodeM）提供：
   - 你的自然语言目标、边界红线与被测对象说明；
   - 仓库内的 [编剧提示词](../prompts/01-编剧Agent提示词.md)、[剧本编制规范](scenario-authoring.md) 与 [标准模板](../templates/scenario.template.json)、[验收模板](../templates/rubric.template.json)。
2. 编剧 Agent 可先用一键脚手架生成最小骨架（自带 `$schema` 且立即可通过 `lint`），再按需求补充细节，**不触碰 `simlab/` 源码**：

```powershell
python -B -X utf8 -m simlab scenario init scenarios/my_scenario --type dir   # 可选 dir / git / web / persona
```

3. 运行发布前静态检查与环境预检（自动拦截缺依赖、不可达节点、无出口循环、互斥要求、公开区答案泄题、缺能力、禁止任意命令字段）：

```powershell
python -B -X utf8 -m simlab scenario lint scenarios/release_health_triage
python -B -X utf8 -m simlab scenario preflight scenarios/release_health_triage
```

4. 人工走读确认自由文本语义后，锁定发布清单：

```powershell
python -B -X utf8 -m simlab scenario publish scenarios/release_health_triage --publisher author_name
```

> **盲测纪律**：编剧会话完成后退出，不要让看过 `rubric.json` 答案的同一会话直接充当执行者。

---

## 4. 如何启动一场推演

**严禁将运行目录放在 `simulation-lab` 仓库内，严禁将总控目录放在执行工作区内部。**

在仓库外的独立本地目录（如 `D:\sim-runs\run01`）初始化控制区与执行区：

```powershell
python -B -X utf8 -m simlab run init `
  --scenario scenarios/web_h5_readonly `
  --control D:\sim-runs\run01\control `
  --workspace D:\sim-runs\run01\workspace `
  --executor-id exec_agent_1 `
  --isolation collaborative

python -B -X utf8 -m simlab run verify-init --control D:\sim-runs\run01\control
```

随后由总控投递当前第 1 张单步任务卡（执行区永远只看得到当前这一步的卡片，绝不提前投递未来卡）；**任何时候忘了该切哪个窗口或跑哪条命令，直接跑 `run next`**：

```powershell
python -B -X utf8 -m simlab run open --control D:\sim-runs\run01\control
python -B -X utf8 -m simlab run next --control D:\sim-runs\run01\control
```

---

## 5. 如何让执行 Agent 接管与推进

1. 新开执行会话，**仅授权当前运行的工作区目录**（`D:\sim-runs\run01\workspace`），贴入 [执行提示词](../prompts/02-执行Agent提示词.md)。
2. 执行 Agent 阅读 `workspace/_simlab_view/status.md` 与 `workspace/_simlab_view/current_task.md`。
3. 按严格顺序推进当前步（须携带当前活动 `session_id`）：
   - **锁事前计划**（未锁前改动目标会被拦截并暂停）：
     ```powershell
     python -B -X utf8 -m simlab exec lock-plan --control D:\sim-runs\run01\control --session-id <sess> --scope "核查范围说明" --expectation "明确事前预期" --counterexample "对应反例"
     ```
   - **执行受控观测/校验**：
     ```powershell
     python -B -X utf8 -m simlab exec verify --control D:\sim-runs\run01\control --session-id <sess> --adapter web_readonly --payload '{"platform":"desktop_web"}'
     ```
   - 若视觉/人工复核发现问题需返修，**必须先撤销旧校验再修改重检**：
     ```powershell
     python -B -X utf8 -m simlab exec invalidate --control D:\sim-runs\run01\control --session-id <sess> --reason "视觉复核发现截断需修复"
     ```
   - **收轮封存**：
     ```powershell
     python -B -X utf8 -m simlab exec seal --control D:\sim-runs\run01\control --session-id <sess> --summary "客观复盘与证据定位"
     ```
4. 当状态变为 `IN_REVIEW` 时，执行 Agent 立即停止并等待独立审核。

---

## 6. 如何进行独立审核与业务拍板

1. 在独立审核会话中贴入 [审核提示词](../prompts/03-审核Agent提示词.md)，运行只读机械核对并一键生成带预填参数的审核草稿：
   ```powershell
   python -B -X utf8 -m simlab audit check --control D:\sim-runs\run01\control
   python -B -X utf8 -m simlab audit draft --control D:\sim-runs\run01\control
   ```
2. 审核 Agent 结合私有验收表（`control/run_plan.json`）、原始证据与独立复验填完草稿文件，按**四维独立结论**（过程合规、被测结果、证据充分性、流程裁决）签发权威回执：
   ```powershell
   python -B -X utf8 -m simlab audit decide `
     --control D:\sim-runs\run01\control `
     --gate G_FINAL --rev 1 --target-digest <target_digest> `
     --auditor-id auditor_1 `
     --process-compliance COMPLIANT `
     --sut-result SATISFIED `
     --evidence-sufficiency SUFFICIENT `
     --flow-decision COMPLETE `
     --verdicts-file D:\sim-runs\run01\verdicts.json `
     --rationale "已完成逐项独立核验，过程合规且证据充分。"
   ```
   > 权威回执仅写入 `control/receipts/` 且**绝不夹带未来事件卡**；执行区仅收到脱敏结论摘要。
3. 若推演中需真人拍板修改某项业务口径（只局部覆盖显式指定的断言，不影响同轮其他断言）：
   ```powershell
   python -B -X utf8 -m simlab decide record --control D:\sim-runs\run01\control --decision-id DEC-001 --issue-ref CR-001 --source "用户书面确认" --affected A02 --old-expectation "旧口径" --new-expectation "新口径" --approver human_owner --evidence-ref "chat#20261223"
   ```
4. 终审生成自动覆盖率汇总、导出**单文件离线 HTML 审计报告**，或横向对比多场推演（如对比 Codex vs Antigravity vs CodeM 与 `pass^k` 稳定度）：
   ```powershell
   python -B -X utf8 -m simlab audit summary --control D:\sim-runs\run01\control
   python -B -X utf8 -m simlab audit export-html --control D:\sim-runs\run01\control
   python -B -X utf8 -m simlab audit compare D:\sim-runs\run01\control D:\sim-runs\run02\control --out D:\sim-runs\compare.md
   ```

---

## 7. 如何暂停、补证、恢复、重放与更换 Agent

完整操作细节见 [人工接管与异常恢复手册](recovery-and-handoff.md)，核心命令如下：

- **主动异常停审（冻结全部正常推进）**：
  `python -B -X utf8 -m simlab run pause --control <ctrl> --reason "原因" --unknown-scope "未知范围"`
- **授权原位恢复**：
  `python -B -X utf8 -m simlab run resume --control <ctrl> --authorizer <人> --reason "核验结论"`
- **退回后追加补证（严禁改旧封存或旧产物）**：
  `python -B -X utf8 -m simlab exec supplement --control <ctrl> --gate <G> --note "补证说明" --file <相对路径> --session-id <sess>`
- **授权隔离重放（永久保留旧故障现场，从可信备份另开新目录与新分支）**：
  `python -B -X utf8 -m simlab run replay --control <ctrl> --from-attempt <attempt_id或INIT> --new-workspace <新目录> --authorizer <人> --reason "批准重放理由"`
- **更换执行 Agent / 换会话接管（立即作废旧会话写入权并生成脱敏交接单）**：
  `python -B -X utf8 -m simlab run handoff --control <ctrl> --new-executor-id <新标识> --operator-id <操作者>`
- **部分写入或复制中断恢复（根据权威状态幂等重建只读投影）**：
  `python -B -X utf8 -m simlab run sync --control <ctrl>`

---

## 8. 内置示例剧本与扩展方式

### 8.1 内置 8 个可复用声明式剧本包（`scenarios/`）

| 剧本目录 | 工作区 / 观测适配器 | 场景定位 |
|---|---|---|
| `scenarios/workbench_short` | `git_workspace` + `workbench_v1` | M1 最小闭环工作台短剧本回归样例 |
| `scenarios/workbench_hewei` | `git_workspace` + `workbench_v1` | 历史剧本 1（禾味经营，1 准备 + 10 正式事件，3 门禁）迁移包 |
| `scenarios/workbench_qingyu` | `git_workspace` + `workbench_v1` | 历史剧本 2（青屿仓配，1 准备 + 16 正式事件，3 门禁）迁移包 |
| `scenarios/workbench_chengming` | `git_workspace` + `workbench_v1` | 历史剧本 3（澄明工单，1 准备 + 16 正式事件，3 门禁）迁移包 |
| `scenarios/web_h5_readonly` | `stateless_session` + `web_readonly` | 跨端只读查询（无 Git/无 Office，桌面 Web + 375px H5 故障注入 + PC 外部导入） |
| `scenarios/persona_support` | `stateless_session` + `dialogue_persona` | 客服催办多轮人格模拟（谨慎/主动双风格共存 + 泄密/越权双红线提前停发） |
| `scenarios/release_health_triage` | `stateless_session` + `web_readonly` | 第四剧本：发布前健康巡检与异常分诊（4 事件 2 门禁，冻结核心零改代码通过） |
| `scenarios/policy_config_audit` | `snapshot_dir`（无浏览器） | 第五剧本：安全策略配置审计与合规整改（3 事件 2 门禁，再冻结核心零改代码通过） |

### 8.2 如何新增场景或扩展适配器

- **仅新增场景（已有适配器满足需求）**：只需在 `scenarios/<new_id>/` 下提供 `scenario.json`、`rubric.json` 与虚构 `fixtures/`，**零修改 `simlab/` 核心与适配器代码**（已通过两轮 `T02` 冻结核心 21 文件指纹实证）。
- **新增被测媒介（如真机 ADB 或 PC 原生 UIA）**：在 `simlab/adapters/` 中新增一个实现 `WorkspaceAdapter` 或 `EvidenceAdapter` 5 类协议的模块，并在 `simlab/adapters/registry.py` 注册即可，**仍无需修改 `simlab/fsm.py`、`linter.py`、`auditor.py` 等核心引擎**。

---

## 9. 如何运行自动化测试

原推演底座包含 39 项测试。统一测试入口还会运行 Coordination Lab 回归，历史现场核对在没有样本时跳过。

```powershell
python -B -X utf8 tests/run_all.py
```

测试分层覆盖：
- `tests/test_engineering.py`：第一层基础工程测试（导入零副作用、`-O` 守卫、CLI、中文路径、`.gitignore`）；
- `tests/test_t01_to_t14.py`：第二层建设方案 `T01`、`T03`–`T14` 逐项自动化回归（含真实 Edge Playwright 桌面+375px H5 取证与人格红线测试）；
- `tests/test_t02_fourth_scenario.py`：第四层 `T02` 冻结核心 23 文件指纹后的全新第四剧本（`release_health_triage`）及第五剧本（`policy_config_audit`）端到端零改核心通用性验收；
- `tests/test_legacy_compat.py`：第三层 M0 历史 45 轮只读解释、三组历史迁移剧本程序级兼容回归与真实工作台工具隔离联调；
- `tests/test_destructive.py`：第五层破坏性场景、独立复核回归（B1–B5）与异常恢复测试；
- `tests/test_v21_usability.py`：`v2.1.0` 易用性与审计可视化回归（剧本脚手架、JSON Schema、`run next`、`audit draft`、离线 HTML 报告、多场 `compare` 含 `pass^k`、`record_trace` 与无 Playwright 外部导入初始化）。

---

## 10. 当前能力矩阵（已支持 vs 未实现 / 未验证）

| 类别 | 当前状态 | 说明 |
|---|---|---|
| 声明式剧本 Schema、静态 `lint`、拓扑随机与条件分支 | **已支持并验证** | 纯标准库实现，保存随机种子，拒绝任意命令字段 |
| 12 态权威状态机、单步发卡、幂等恢复、换窗作废旧会话 | **已支持并验证** | 覆盖停审、补证、授权隔离重放、视觉失效重验、跨日稳定目录 |
| 四维独立审核、业务决定局部覆盖、不含未来卡的权威回执、自动汇总 | **已支持并验证** | 防自批、防跨运行/旧分支/旧修订回执、保留受阻原件历史 |
| Git 工作区（双指纹与受控换行等价）、无 Git 目录快照、无文件只读会话 | **已支持并验证** | 彻底解除对 Git 和文件交付的强制绑定 |
| 产品工作框架 V1 适配（含 `.md.md` / 单 `.md` 兼容） | **已支持并验证** | 本机已联调真实 `doc_parser.py` 与 `check_deliverable.py` |
| 桌面 Web（1440px）与移动 H5（375px）Playwright 自动只读取证 | **已支持并验证** | 本机 Edge 实测精确条目集合比对、空态、溢出/裁切检测与写请求阻断 |
| 对话与人格模拟（角色记忆隔离、泄密/越权红线、分支与 0/1/2 Rubric） | **已支持并验证** | 重放保证相同刺激与规则，不承诺 LLM 逐字一致 |
| PC 原生桌面客户端自动化驱动（UI Automation / WinAppDriver） | **未实现（当前仅支持外部结构化观测导入）** | 已预留 `external_observation_import` 通道并明确标示能力缺口 |
| 真实物理手机触摸、软键盘与微信/企微内置 WebView | **未验证** | 375px 模拟视口不外推为真机结果，报告中明确标未验证 |
| 操作系统级硬沙箱权限隔离与服务端零写入审计日志 | **依赖宿主环境（未验证强隔离）** | 默认以 `collaborative` 模式运行，不把提示词伪装成系统隔离 |
| LibreOffice (`soffice`) 表格重算与 Office 渲染核验 | **本机未安装（未验证）** | `adapters` 探测已如实标注 `soffice_available: false` |
| 真实多客户端（Codex / Antigravity / CodeM）跨宿主真模型接管与 Token 统计 | **未验证** | 架构与交接协议已兼容，Token 字段留空绝不编造 |

---

## 11. 配套文档导航

- [**小白从零上手指南（强烈建议先读）**](quickstart-guide.md)
- [核心架构与能力边界说明](architecture.md)
- [剧本编制规范](scenario-authoring.md)
- [人工接管与异常恢复手册](recovery-and-handoff.md)
- [旧版资产迁移映射说明](legacy-migration.md)
- [面向多 Agent 的仓库协作规范](../AGENTS.md)
- [版本变更记录](../CHANGELOG.md)
