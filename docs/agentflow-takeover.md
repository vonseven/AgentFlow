# Coordination Lab 接管与复核

把现场目录保存在仓库外。平时由 Codex 拆解和签收，额度不足时由你选择一个已授权的工具接手。**接管端可以完成多步工作，正式交付等 Codex 回来复核。** 不需要数据库、常驻服务或额度监控。

## 给值守者的三步操作

1. **交给谁**　在本次现场目录双击 `Status.cmd`。确认没有仍在运行的任务后，只选一个入口。`CodeM.cmd` 会请求本机 CodeM 执行整个接管包，结束后自动收件。`WorkBuddy.cmd` 显示一条含目录的短指令，复制到 WorkBuddy 新任务即可。不要把整个现场或 `control/` 交给执行端。
2. **什么时候收**　WorkBuddy 完成且已停止写文件后，双击本批次对应的 `Finish-batch_….cmd`，确认后输入 `Y`。选 `N` 不收件。CodeM 在已写完但调度器意外退出时也可以这样收件。不要仅凭进程超时认定对方已停止。
3. **怎么交回**　Codex 恢复后说“继续 `D:\任务\试销01`，收回主控，核对原始要求与离线成果，只退回有问题的部分”。Codex 读取 `status`，确认没有活动批次，运行 `recover`，按 `review_order` 逐项验收。最终以全局 `result=ACCEPTED` 和对应的 `delivery` 为准。

接管入口在 `init --kit` 或声明 `--require` 时生成。旧现场可从框架根目录运行 `python -B -X utf8 -m agentflow --root "现场路径" kit` 补齐。移动了 Python 或框架目录后重建入口。Windows 脚本只用于本地值守，其他平台直接用下方命令。仅使用自己创建且可信的运行现场。

## Codex 如何准备项目

先把原始要求保存到现场，再拆任务。需求编号应来自原始目标和经确认的材料。将反例、业务决定和尚未确认的问题分开。只给接管端传递获准转交的文件。

以下 PowerShell 命令可从仓库根目录运行，使用随机的临时现场，示例不会自动调用模型。

```powershell
$root = Join-Path ([IO.Path]::GetTempPath()) ("flow-" + [guid]::NewGuid().ToString("N"))
$af = @("-B", "-X", "utf8", "-m", "agentflow", "--root", $root)
python @af init "清点活动物料，写内部通知草稿" --require "R1=清单含两类物料及合计" --require "R2=通知列出补货项和数量" --decision "每类不足10件时补至10件"
python @af add stock --agent codem --covers R1 --goal "甲有7件、乙有12件，写清单及合计" --out stock.txt --check "两类和合计都正确" --avoid "漏项"
python @af add memo --agent workbuddy --after stock --covers R2 --goal "根据清单写内部补货通知草稿" --out memo.md --check "核对阈值和补货量" --avoid "不得实际发送"
python @af status
$root
```

- `--require 编号=内容` 和 `--decision` 可重复。`--covers` 为任务指定要求，同一要求可由多项任务共同满足。`coverage` 列出要求和对应任务状态。`unmapped` 非空时需补建任务，项目不能整体通过。没有登记的原始要求仍可能漏掉，终审须回到原文。
- 若仅留下目标就中断，接管会自动建立 `project` 任务，要求提交 `plan.md` 与 `result.md`。`init --source` 可指定这种情况下允许转交的材料。已有任务时，按各自 `add --source` 的范围准备副本。务必在中断前持久化目标，程序不能恢复只在聊天里出现的内容。
- 接管覆盖全部可执行项，含原先分给其他工具的任务。`STOPPED` 和依赖未满足的任务不强行重启。接管方可在 `evidence/STEPS.md` 记录细分步骤。如果只拆了一部分任务，先查看 `unmapped`。这些未分配的要求需要补建任务，接管不会擅自推断它们能用哪些材料。发现新增要求时先记录，主控恢复后再登记补充任务。
- 正常派工仍使用 [单项派工命令](agentflow-guide.md)。声明了 `--covers` 的任务必须有文件和证据，不能使用 `--reply`。

## 手动跑一遍接管流程

继续上例。用文件交接模拟一个备用端写两份成果，无需安装客户端。

```powershell
$batch = python @af takeover workbuddy --files --request wb01 | ConvertFrom-Json
$batch.instruction
$p = $batch.work
Set-Content -LiteralPath (Join-Path $p "stock/out/stock.txt") -Value "甲7，乙12，合计19" -Encoding UTF8
Set-Content -LiteralPath (Join-Path $p "stock/evidence/checks.txt") -Value "R1|out/stock.txt|甲7，乙12，合计19" -Encoding UTF8
Set-Content -LiteralPath (Join-Path $p "memo/out/memo.md") -Value "请补甲3件，乙无需补货。" -Encoding UTF8
Set-Content -LiteralPath (Join-Path $p "memo/evidence/checks.txt") -Value "R2|out/memo.md|请补甲3件" -Encoding UTF8
$s = python @af finish $batch.id --stopped | ConvertFrom-Json
$s.result
$s.coverage
```

预期为 `PROVISIONAL`。真实使用时由执行端完成写文件和自检。CodeM 命令是 `python @af takeover codem --request cm01`。同一项目每次只选一个工具。同一请求号用于核对重复提交，不会重新启动。正常返工使用新请求号。

Codex 逐项验证原件、交付文件与反例，业务结论与证据一致后继续。

```powershell
$s = python @af recover | ConvertFrom-Json
$s.review_order
python @af review stock accept --stamp $s.tasks[0].stamp --note "甲7乙12，清单合计19，已对照原要求"
python @af review memo accept --stamp $s.tasks[1].stamp --note "甲需补3件，乙已超过10件，草稿正确"
(python @af status | ConvertFrom-Json).result
```

预期为 `ACCEPTED`。审核上游时如果只签收没有改动，下游可以沿用原指纹。上游被退回或输入变化时，关联下游变成 `STALE`，必须重做或重新核验。无关成果继续有效。

## 交接材料与防遗漏检查

`handoff/<批次编号>/` 每轮单独生成，根目录含 `START.md`、`GOAL.md`、`PLAN.md`、`PROGRESS.md`、`DECISIONS.md` 和 `CHECKLIST.md`。领取时冻结材料，收件时检查改动。每项任务的 `TASK.md` 指定输入、输出、反例和核对要求。

- 之前已经通过的上游成果放在 `任务/deps/上游编号/`。同批上游则直接读 `上游编号/out/`。在一次会话中按计划顺序执行，收件时再按依赖顺序逐项验收。若上游未通过，相关下游即使写了文件也不暂验，独立项可以继续。程序无法证明模型实际阅读过每个文件。
- 每张任务卡都要求提交自己的 `evidence/checks.txt`。每行写 `编号|out/文件名|连续原文`。同一编号可引用多份证据，原文可包含竖线。二进制交付可附 `evidence/` 下的文字依据。没有 `--covers` 的接管任务按卡片中的 `C1`、`C2` 等逐项填报。程序会拦截漏项、重复行、伪造引用、缺件和整文件占位词。**证据存在只说明引文能找到，不能证明业务结论正确。**
- 需要确定性检查时在 `add` 绑定 `--test`。只有明确在 `takeover codem --test`、`finish --test` 或 `collect --test` 传入同一份受信任脚本才执行。缺少这一步保持 `NEEDS_TEST`，测试失败不能签收。脚本需能处理同批上游的路径。
- 每批只有一个接管端。暂验副本位于 `provisional/`，正式版本位于 `deliveries/`。`executor` 记录实际施工方，`provisional` 记录自检端，`verdict` 记录主控裁决。`recover` 只交还控制权，不会自动通过任何成果。

## 异常处理

| 现场状态 | 值守操作 |
|---|---|
| 原单项仍在运行或等待交接 | 先核对实际客户端。已结束可 `collect <任务> --attempt <编号> --stopped`，有部分成果要接续可 `resume <任务> --attempt <编号> --stopped --note "剩余工作"`，再发起接管 |
| 批次仍在运行或状态不明 | 不重派。确认停止后 `finish <批次> --stopped` 回收，或 `finish <批次> --stopped --abort` 放弃本批收件。后者保留磁盘文件 |
| 部分检查失败 | 查看 `status <任务>` 的 `errors`。可再次接管剩余项，补证时禁止改原成果。连续返工需明确 `--extra`。也可 `recover` 后指定 `review ... rework` |
| 新材料或原成果已变化 | 核对 `reason`，先修上游，再 `resume ... --fresh`。旧路径只供对照，不得继续交付 |
| 业务冲突或权限不足 | 在相应任务 `evidence/BLOCKED.md` 记录原因，先做独立项。由用户裁决，禁止擅自扩大范围 |

该工具依赖协作约定和文件校验，不提供操作系统级隔离或身份认证。`--stopped` 表示你已核实停止，不能终止远程任务。失败时不会自动联网重试、切换付费渠道或发送成果。运行现场置于源码目录外，且勿将控制记录、凭据或实际业务数据上传到 Git。

[返回首页](../README.md) · [查看拟真验收](agentflow-v2-acceptance.md)
