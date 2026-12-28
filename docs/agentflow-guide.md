# Coordination Lab 使用说明

在本项目的 Codex 对话里交代目标和允许使用的材料即可。Codex 拆分任务、选择工具、审核结果。Coordination Lab 通过本地文件传递必要上下文，串行派工并保存每轮结果。Python 3.12 以上可直接运行，无需安装第三方包、初始化 Git 或启动后台服务。

## 长任务先准备接管

先用 `init --kit` 保存总目标，用可重复的 `--require "R1=要求"` 登记必须满足的条目，`--decision` 记录已确认的决定。若允许中途由别的工具自行拆解，用 `init --source` 显式列出拆分前可交出的文件。建了任务后，以每个 `add --source` 为准，用 `--covers R1` 指明对应要求。将现场路径告诉值守者。旧现场用 `kit` 补齐 Windows 入口。

Codex 中断时按[接管与复核](agentflow-takeover.md)交给 CodeM 或 WorkBuddy。查看 `status` 的 `controller`、`batch` 和 `unmapped`。确认停止、完成收件后用 `recover` 交还主控，按 `review_order` 验收。接管期间 `PROVISIONAL` 的成果可供后续接管任务使用，正式交付仍须 `ACCEPTED`。已登记要求未分配、依赖失效或有任务未通过时，项目不会整体通过。

下文说明普通单项派工。简短的演示保留原来的无接管入口用法。

## 日常怎么说

> 用 Coordination Lab 处理 D:\资料\演示需求.md，以 D:\工作现场\演示01 为现场。先列出核心规则，把演示页施工交给 CodeM。保留原件，按规则逐条验收，遗漏就定向返工。只用现有授权，遇到规则冲突再问我。

- 换对话时说“继续 D:\工作现场\演示01，先看上次停在哪里”。给出现场路径即可，不需要重发前一段对话。
- 换工具时说“剩下的任务换给 WorkBuddy，保留已完成部分”。中控先核实旧任务停止，再复制本轮需要的文件。
- 如果只想看结果，可以说“列出未通过项、返工原因和最终文件位置”。

**少切窗的做法**　能用本机程序直接完成的核算与格式检查先交给程序。普通工程任务优先使用已验证的 CodeM 自动派工。只有需要 WorkBuddy 的能力时才走文件交接。WorkBuddy 桌面端目前需提交一次自动生成的短指令，完成后由 Codex 收件。程序不会常驻监听，也不会接管客户端额度或自动切换付费接口。

## 给 Codex 的操作顺序

1. 先核实可使用的执行端和资料范围。运行 `agents` 只发现入口，不发请求。恢复工作先运行 `status`。无需将完整对话、无关资料或原项目凭据交给执行端。
2. 在框架外新建空现场。按可独立验收的交付物拆任务，写清目标、文件、反例和验收条件。用 `--after` 引用已登记的上游任务，用 `--source` 点名允许复制的文件。共享规则可写入一份外部文件，传给相关任务。对重要规则用原文逐项核验。
3. 派工时使用唯一请求号。收到 `HANDOFF` 时将返回的 `instruction` 交给目标端。收到 `REVIEW` 时打开实际文件，核对变更、验收项与证据。执行端说“已完成”不能替代这一步。
4. 用当前 `stamp` 和具体依据分别签收、退回或要求补证。普通项可以合批阅读，逐任务记录结论。抽查要说明范围。关键交互缺少可复验证据时注明未验证。
5. 最终只交付 `ACCEPTED` 的 `delivery`，再核对跨任务一致性。汇报未决项和未验证范围。原始业务目录始终保留，合入原项目需要单独核对变更和授权。

## 可运行示例

下面命令由 Codex 在框架根目录调用。用一个新建的临时目录和虚构数据即可走完整个流程。示例选用通用文件交接，在本地模拟执行端写文件，全程不调用模型。

```powershell
$root = Join-Path $env:TEMP ("coordination-lab-" + [guid]::NewGuid().ToString("N"))
function Invoke-CoordinationLabDemo {
    $result = python -B -X utf8 -m agentflow --root $root @args
    if ($LASTEXITCODE -ne 0) { throw "请检查上一条命令的错误信息" }
    $result | ConvertFrom-Json
}
Invoke-CoordinationLabDemo agents | Format-List
Invoke-CoordinationLabDemo init "虚构库存核对" | Out-Null
Invoke-CoordinationLabDemo add counts --agent file --goal "青色4件、橙色7件，计算合计" --out list.txt --contains "list.txt=11" --check "两色及数量、总计正确" --avoid "漏掉任一颜色" | Out-Null
$job = Invoke-CoordinationLabDemo dispatch counts --request r1
$job.instruction
Set-Content -LiteralPath (Join-Path $job.work "out/list.txt") -Value "青色4，橙色7，合计11" -Encoding UTF8
$row = (Invoke-CoordinationLabDemo collect counts --attempt $job.attempt).tasks[0]
Get-Content -LiteralPath (Join-Path $row.work "out/list.txt") -Encoding UTF8
$row | Format-List
```

在确认 `status` 为 `REVIEW` 且实际内容正确后，使用刚才的版本签收。

```powershell
Invoke-CoordinationLabDemo review counts accept --stamp $row.stamp --note "已核对青色4、橙色7，4+7=11" | Out-Null
(Invoke-CoordinationLabDemo status).tasks | Format-List id, status, delivery
$root
```

真实使用时，建任务选 `--agent codem`，派工命令会等待并自动收件，结果在 `tasks[0]`。不需要上例手动写文件和收件两行。对 `--agent workbuddy`，只交给它 `$job.instruction`，等它在指定目录完成后执行 `collect`。上游通过后即可派发下游，无需复制上游对话。

```powershell
Invoke-CoordinationLabDemo add note --agent workbuddy --after counts --goal "把 deps/counts/list.txt 改成一句中文摘要" --out summary.txt --check "三项数值均与上游相符" --avoid "只写总数" | Out-Null
$job = Invoke-CoordinationLabDemo dispatch note --request r1
$job.instruction
```

## 检查与修复

`--out`、`--source`、`--after`、`--check`、`--contains` 均可重复指定。输出为 `out/` 下的相对文件名，可写 `page/index.html`。输入按原文件名复制到 `input/`，同名输入需先区分名称。上游仅复制签收文件到 `deps/<编号>/`。每个执行端只拿到自己的 `TASK.md` 和对应副本。

- 内置检查覆盖缺文件、空白、未改动、越界文件变化、链接、JSON 解析、UTF-8 必含文本、输入与签收版本。`--contains` 是子串匹配。数字、逻辑和界面效果须另行核验。
- 如有可信的独立 Python 验收脚本，建任务加 `--test D:\检查\verify.py`。脚本放在框架和现场之外，版本在建任务时固定。收件时显式执行 `collect counts --attempt <job编号> --test D:\检查\verify.py`。脚本通过 `sys.argv[1]` 获取工作目录，以脚本目录为当前目录，60 秒内退出，返回 0 代表通过。程序只记退出码或超时，不保留脚本输出。脚本须只读，避免直接运行执行端提供的代码。查看状态、派工自动收件和签收均不执行脚本。
- `--check` 是 Codex 要核对的业务要求。`review` 要求填写 `--note`，对照原文和文件记录核验依据。涉及界面、交互或复杂工程回归时，使用适合该项目的测试工具独立验证。
- `review counts rework --stamp <当前指纹> --note "补上橙色数量，保留其余两项"`。再次 `dispatch` 使用新请求号 `r2`。连续第二次退回需要 Codex 判断并显式加 `--extra`。
- `review counts supplement --stamp <当前指纹> --note "提供计算依据"`。再次派工时只允许在 `evidence/` 补充有效文件，原交付内容不得改变。需要改成果时走返工并复验。

## 中断和接续

| 看到的状态 | 下一步 |
|---|---|
| `READY`、`WAITING` | 检查上游和输入。尚未派工可直接 `resume counts --agent codem --note "改由工程端完成"` |
| `RUNNING`、`HANDOFF` | 查看 `status counts` 的目录和尝试编号。客户端仍工作时不重派，文件端完成后用 `collect counts --attempt <job编号>` |
| `BLOCKED` | 核实旧端是否结束。已有成果时用 `collect counts --attempt <job编号> --stopped` 直接检查，避免重复施工 |
| `FAILED`、`NEEDS_TEST` | 查看 `errors` 或运行绑定的测试。检查失败不能签收，需按问题返工或重新收件 |
| `REVIEW` | 根据实际结果选择 `accept`、`rework` 或 `supplement` |
| `STALE` | 先查 `reason`。仅送审文件变化时重新收件，原材料、上游或已签收副本变化时先处理上游，再 `resume counts --attempt <job编号> --fresh --note "输入已更新"`。验收脚本本身改变需恢复原版或新建任务 |
| `ACCEPTED`、`STOPPED` | 已签收的结果按版本保留。主动停止用 `resume ... --stop`。需要继续时指定旧编号和剩余工作，确认恢复后再派工 |

- **换端**　确认旧端停止后，执行 `resume counts --attempt <job编号> --stopped --agent workbuddy --note "已完成清单，补齐合计"`，再 `dispatch counts --request r2`。中控保留原工作副本，新目录只携带指定成果、上一轮证据与反馈。状态不明时先核实，`--stopped` 是主控确认，不能终止远端进程。
- **防重复**　同一任务重试同一请求号只返回原派工编号。新尝试使用新号。每个现场同一时刻只允许一项派工在执行或等待确认。错误命令返回非零退出码，正常返回也要读 JSON 的 `status`，成功收件不代表通过。
- **运行目录**　`control/state.json` 保存计划、版本、审核意见和历史，`workspace/` 保存各轮副本，`deliveries/` 保存签收版本。不要把整个现场交给执行端。切换客户端前确认资料可转交给该端。程序不上传文件到 Git，不自动合并、不清理现场。
- **边界**　协作模式 `collaborative` 通过文件指纹检查受管目录。客户端本身的网络、账号、进程与宿主目录权限由各自环境管理。没有主机级操作审计，目录外行为为 `UNOBSERVED`。不要将任务卡中的限制视为系统权限隔离。

## 其他客户端

任何能读写指定目录的工具都可先选 `--agent file`。支持 ACP v1 标准输入输出的本地客户端，可设置环境变量 `AGENTFLOW_ACP_<大写工具名>`，值为可执行程序绝对路径和参数组成的 JSON 数组。随后用小样本验证，再使用 `--agent <工具名>`。不要在参数中放密钥。`agents` 的 `verified: false` 只表示发现过程未创建会话。

默认不替用户批准 ACP 授权。需要交互时可在有终端的环境用 `dispatch ... --interactive`，只支持逐次确认 `allow_once`。默认等待 300 秒，可用 `--timeout` 调整。默认要求实际落盘。纯文本任务可显式使用 `--reply`，仅限一个输出文件，由中控将客户端消息正文写入，仍须人工或 Codex 验收。客户端没有可靠定向接口时保留文件交接。

[查看首版验收记录](agentflow-acceptance.md) · [查看施工范围](agentflow-build-brief.md)
