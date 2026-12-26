# AgentFlow

**在 Codex 里拆任务，让其他 Agent 施工，按实际交付物验收。**

AgentFlow 是一个面向个人的本地调度工具。它把每项任务需要的材料、交付位置和验收条件写成任务卡，把已签收的文件交给下一步。切换工具或重开对话时，Codex 可以从现场目录恢复进度，省去反复粘贴聊天记录的工作。

[快速上手](#快速上手) · [操作手册](docs/agentflow-guide.md) · [验收记录](docs/agentflow-acceptance.md) · [更新日志](CHANGELOG.md)

## 从需求到原型

在仓库目录打开 Codex，给出目标、材料范围和允许使用的工具，试试下面这条指令。

> 用 AgentFlow 处理 `D:\资料\演示需求.md`，现场放在 `D:\任务\原型01`。先整理规则，再让 CodeM 制作可交互原型。你逐项核对正常路径、空状态和错误提示。缺项就退回修复，保留原件，只用现有授权。

Codex 按交付物拆分任务，决定哪些工作交给执行端、哪些由自己判断。下面以一次原型施工为例。

```mermaid
flowchart LR
    A[Codex 拆解需求] --> B[AgentFlow 生成任务卡]
    B --> C[执行端制作原型]
    C --> D[核对文件与测试]
    D --> E{Codex 验收}
    E -->|通过| F[签收并交给下一步]
    E -->|缺项或缺证据| B
```

若页面能打开，却漏了空状态，Codex 可以只退回这一项。新一轮继承原型和修复要求，旧版本仍可对照。若上游需求文件发生变化，受影响的验收结果会标为 `STALE`，提示重新检查。

## 支持的执行端

| 执行端 | 接入方式 | 已验证范围 |
| --- | --- | --- |
| 飞书 CodeM | 本机 ACP v1，`--agent codem` | 自动派工、等待、收件、定向返工与复验 |
| WorkBuddy 桌面端 | 文件交接，`--agent workbuddy` | **半自动**。需在客户端提交生成的短指令，完成后由中控收件 |
| 其他能读写指定目录的工具 | 通用任务卡，`--agent file` | 文件交接无需专用接口 |
| 其他 ACP 客户端 | `AGENTFLOW_ACP_<工具名>` 环境变量 | 可配置本机启动命令，每个客户端需单独验证 |

执行端使用各自已有的登录与权限。额度由用户自行管理。AgentFlow 不查询余额、不按用量切换工具，也不会在关闭主会话后自动推进任务。

## 快速上手

需要 **Python 3.12 或更新版本**。调度核心仅使用标准库，可直接从源码运行。下载 ZIP 解压或使用 Git 克隆均可。

```powershell
git clone https://github.com/vonseven/AgentFlow.git
Set-Location AgentFlow
python -B -X utf8 -m agentflow agents
```

`agents` 仅检查本机入口，不发起模型会话。返回的 `verified: false` 表示这次探测没有执行真实任务。日常使用可以直接在 Codex 对话中描述需求，命令由 Codex 调用。

### 离线跑通一张任务卡

下面的 PowerShell 示例不调用模型。它在系统临时目录创建独立现场，模拟执行端写入一份清单，再由调度器检查。可在同一终端逐段运行。

```powershell
$root = Join-Path ([IO.Path]::GetTempPath()) ("agentflow-" + [guid]::NewGuid().ToString("N"))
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
| `deliveries/` | 按任务和尝试编号保留已签收的文件 |

每个现场同时只派一项任务。同一请求号重试不会重复派工。遇到断线，先让 Codex 查看 `status`，确认旧端停止后再收件或换端。重新打开对话时，可以说“继续 `D:\任务\原型01`，先告诉我哪些已签收，哪些需要处理”。

**运行边界**　将现场放在仓库外，只向执行端提供获准使用的材料。文件指纹可以发现受管文件的变化。客户端的账号、网络和目录权限仍由宿主管理，任务卡不能提供系统级隔离。仅运行已核准的验收脚本。

## 开发与验证

```powershell
# 调度模块的离线回归
python -B -X utf8 -m unittest tests.test_agentflow

# 连同原有推演底座一起验证
python -B -X utf8 tests/run_all.py
```

[首版验收记录](docs/agentflow-acceptance.md)包含真实联调、模拟异常和未验证范围。完整套件还涉及临时 Git 仓库、文件硬链接及浏览器等环境能力。

- [agentflow/](agentflow/) 包含命令行入口、派工逻辑、执行端接入和文件检查。
- [simlab/](simlab/) 保留通用推演与审计底座。原有剧本、适配器、模板和三方推演流程见[推演底座手册](docs/simulation-lab.md)。
- [tests/](tests/) 包含两套工具的回归测试。[协作规范](AGENTS.md)说明提交要求与运行资料的存放边界。
