# Coordination Lab

**平时由 Codex 拆解、把关。额度用完时，把剩余任务一次交给飞书 CodeM 或 WorkBuddy，等 Codex 恢复后再逐项复核。**

Coordination Lab 是一个个人使用的本地调度工具。目标、材料、决策、任务关系和验收依据保存在同一个现场目录中。整理资料、核对数据、修改代码、制作原型或撰写报告都能沿用同一套流程。换工具或开新对话时，给出现场路径即可接续。

[快速上手](#快速上手) · [接管与恢复](docs/agentflow-takeover.md) · [单项派工](docs/agentflow-guide.md) · [真实联调记录](docs/agentflow-v2-acceptance.md) · [更新日志](CHANGELOG.md)

## 开始一个项目

在仓库目录打开 Codex，给出目标、材料范围和允许使用的工具，试试下面这条指令。

> 用 Coordination Lab 处理 `D:\资料\订单.csv`，现场放在 `D:\任务\月报01`。先登记要求并准备接管入口。让 CodeM 核对退款和重复订单，再按区域汇总，写一页内部简报。你复算总额、订单数和客单价，缺项就定向退回。允许用本机 CodeM 和 WorkBuddy，保留原件，不外发。

### Codex 中断时怎么继续

1. **查看进度**　在现场目录双击 `Status.cmd`。如果还有任务在运行或状态不明，先核实旧端已经停止并收件，避免重复施工。
2. **选一个工具**　双击 `CodeM.cmd` 发起整包执行，正常返回后自动收件。或者双击 `WorkBuddy.cmd`，把显示的短指令粘贴到 WorkBuddy 新任务。整包做完、确认停止写入后，双击对应的 `Finish-batch_….cmd` 并按 `Y`。
3. **交回审核**　Codex 恢复后说“继续 `D:\任务\月报01`，收回主控，按原要求逐项复核，只退回错误部分”。`PROVISIONAL` 表示已暂验，`ACCEPTED` 才表示正式签收。

建项时加 `--require "R1=核对每笔退款"` 即可登记要求并生成 Windows 入口，也可单用 `--kit` 生成入口。旧现场用 `kit` 补齐。仅留下总目标时，接管端也可以根据已登记的材料自主拆解，交回计划和结果。详见[接管手册及可运行示例](docs/agentflow-takeover.md)。

```mermaid
flowchart LR
    A[保存目标与要求] --> B[正常分项派工]
    B --> C{Codex 逐项复核}
    A -->|主控中断| D[人工选择接管端]
    B -->|主控中断| D
    D --> E[整包执行并提交证据]
    E --> F[检查文件和依赖后暂验]
    F -->|主控恢复| C
    C -->|通过| G[正式签收]
    C -->|返工或补证| B
```

**怎么查漏**　用 `--require` 列出原始要求，`--covers` 关联到任务。没有任务认领的要求会列在 `unmapped`，项目无法整体通过。收件时检查文件和逐项引文，依赖失败时拦住相关下游。上游版本变化后，受影响的结果标为 `STALE`。数值、语义和未登记的需求仍要对照原文复核。

## 支持的执行端

| 执行端 | 接入方式 | 已验证范围 |
| --- | --- | --- |
| 飞书 CodeM | 本机 ACP v1，`--agent codem` | 单项派工、整包接管、定向返工、异常退出后收回现有文件 |
| WorkBuddy 桌面端 | 文件交接，`--agent workbuddy` | **半自动**。单项派工、整包接管、双向交接均已实测。整包只需提交一次短指令，结束后人工确认收件 |
| 其他能读写指定目录的工具 | 通用任务卡，`--agent file` | 文件交接无需专用接口 |
| 其他 ACP 客户端 | `AGENTFLOW_ACP_<工具名>` 环境变量 | 可配置本机启动命令，每个客户端需单独验证 |

执行端使用各自已有的登录与权限。额度由用户自行管理。Coordination Lab 不查询余额、不按用量切换工具，也不会在关闭主会话后自动推进任务。

## 快速上手

需要 **Python 3.12 或更新版本**。调度核心仅使用标准库，可直接从源码运行。下载 ZIP 解压或使用 Git 克隆均可。

```powershell
git clone https://github.com/vonseven/Coordination-Lab.git "Coordination Lab"
Set-Location "Coordination Lab"
python -B -X utf8 -m agentflow agents
```

`agents` 仅检查本机入口，不发起模型会话。返回的 `verified: false` 表示这次探测没有执行真实任务。日常使用可以直接在 Codex 对话中描述需求，命令由 Codex 调用。

### 离线跑通一张任务卡

下面的 PowerShell 示例不调用模型。它在系统临时目录创建独立现场，模拟执行端写入一份清单，再由调度器检查。可在同一终端逐段运行。

```powershell
$root = Join-Path ([IO.Path]::GetTempPath()) ("coordination-lab-" + [guid]::NewGuid().ToString("N"))
$af = @("-B", "-X", "utf8", "-m", "agentflow", "--root", $root)

python @af init "虚构库存核对"
python @af add counts --agent file --goal "青色4件，橙色7件，计算合计" --out list.txt --contains "list.txt=11" --check "逐项核对两色数量和总数" --avoid "只写总数"
$job = python @af dispatch counts --request r1 | ConvertFrom-Json
Get-Content -LiteralPath (Join-Path $job.work "TASK.md") -Encoding UTF8
```

模拟交付并查看检查结果。

```powershell
$file = Join-Path $job.work "out/list.txt"
Set-Content -LiteralPath $file -Value "青色4，橙色7，合计11" -Encoding UTF8
$row = (python @af collect counts --attempt $job.attempt | ConvertFrom-Json).tasks[0]
$row | Format-List status, changed, errors
Get-Content -LiteralPath $file -Encoding UTF8
```

只有在 `status` 为 `REVIEW`，且实际文件中的三项数字都正确时才签收。`--contains` 只检查子串，单靠它无法区分 `11` 和 `111`。

```powershell
python @af review counts accept --stamp $row.stamp --note "已核对两色数量，4+7=11"
(python @af status | ConvertFrom-Json).tasks | Format-List id, status, delivery
$root
```

预期结果为 `ACCEPTED`。`delivery` 指向签收副本，保存 `$root` 输出的现场路径即可继续。要验证返工、补证、绑定测试脚本或换端，请看[操作手册](docs/agentflow-guide.md)。

## 交付和恢复

| 目录 | 用途 |
| --- | --- |
| `control/` | 中控保存计划、依赖、版本、检查和验收意见 |
| `workspace/` | 每轮独立副本，包含 `TASK.md`、必要材料、`out/` 和 `evidence/` |
| `handoff/` | 交给接管端的批次目录，从 `START.md` 开始 |
| `provisional/` | 自检与文件检查通过的暂验副本，等待主控复核 |
| `deliveries/` | 按任务和尝试编号保留已签收的文件 |

每个现场同时只允许一笔单项派工或一个接管批次。同一请求号重试不会重复派工。断线后先查 `status`。确认旧端停止后再收件或换端，`recover` 仅交还控制权。

**运行边界**　将现场放在仓库外，只向执行端提供获准使用的材料。文件指纹可以发现受管文件的变化。客户端的账号、网络和目录权限仍由宿主管理，任务卡不能提供系统级隔离。仅运行已核准的验收脚本。

## 开发与验证

```powershell
# 调度模块的离线回归
python -B -X utf8 -m unittest tests.test_agentflow tests.test_takeover

# 连同原有推演底座一起验证
python -B -X utf8 tests/run_all.py
```

[接管验收记录](docs/agentflow-v2-acceptance.md)覆盖 7 个真实客户端场景、13 项任务和 16 份虚构业务交付物，列出故障注入、修复及未验证范围。[首版验收记录](docs/agentflow-acceptance.md)保留早期联调结果。完整套件还涉及临时 Git 仓库、文件硬链接及浏览器等环境能力。

- [agentflow/](agentflow/) 包含命令行入口、派工逻辑、执行端接入和文件检查。
- [simlab/](simlab/) 保留通用推演与审计底座。原有剧本、适配器、模板和三方推演流程见[推演底座手册](docs/simulation-lab.md)。
- [tests/](tests/) 包含两套工具的回归测试。[协作规范](AGENTS.md)说明提交要求与运行资料的存放边界。
