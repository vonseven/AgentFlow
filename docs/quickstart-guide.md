# 小白从零上手指南（文件夹怎么建、开几个窗口、怎么让 AI 跑起来）

> 本文用于原有的三方剧本推演，假设仓库位于 `D:\tools\Coordination Lab`。日常的跨工具派工请看 [Coordination Lab 操作手册](agentflow-guide.md)。

如果你刚接手 `simulation-lab`，看不懂一堆 CLI 命令没关系。**你完全不需要手敲复杂命令，也不用复制总控程序**——所有命令都可以让对应的 AI 对话窗口帮你执行，你只需要搞清楚 **“文件夹怎么放”** 和 **“开哪 3 个 AI 对话窗口”**。

---

## 一、先破除最常见的 3 个误解

1. **要不要复制总控文件夹？—— 不用！**
   - `D:\tools\Coordination Lab` 永远只有这一份，它是你的“工具箱 + 剧本库”。
   - 哪怕同时跑 3 个、5 个剧本，也**全部共用这一份 `simulation-lab`**，不要复制它。
2. **剧本文件夹放哪里？—— 放在 `Coordination Lab\scenarios\<你的剧本名>\` 里。**
   - 每个新需求对应 `scenarios\` 下的一个新子文件夹（比如 `scenarios/my_order_test/`）。
   - 里面只有 3 样东西：`scenario.json`（考题）、`rubric.json`（标准答案）、`fixtures/`（可选模拟素材）。
3. **每次推演产生的文件放哪里？—— 放在仓库外面的新建运行文件夹里！**
   - 比如新建 `D:\sim-runs\run-01\`。初始化时，程序会自动在里面建好两个互相隔离的目录：
     - `D:\sim-runs\run-01\control\`（**总控与审计区**：装进度账本、标准答案、回执，**绝不给执行窗口看**）
     - `D:\sim-runs\run-01\workspace\`（**执行工作区**：装被测对象副本 + 程序投递的当前这一步任务卡，**只给执行窗口看**）
   - 如果想同时跑 3 个剧本，就在 `D:\sim-runs\` 下分别建 `run-01`、`run-02`、`run-03`，彼此完全隔离。

---

## 二、一张图看懂：文件夹与 AI 对话窗口怎么对应

一次完整的推演，只需要开 **3 个独立的 AI 对话窗口**（可以在 Codex / Antigravity / CodeM 任意客户端里开，甚至不同窗口用不同工具）：

```text
【文件夹】                                   【AI 对话窗口与授权目录】

D:\tools\Coordination Lab           ┌──► 窗口 1：编剧窗口（打开 Coordination Lab）
  ├── simlab/         (核心程序，不动)         │    写完 scenarios/<新剧本>/ 并通过 lint 就关掉！
  ├── prompts/        (三方提示词)             │
  └── scenarios/                              └──► 窗口 2：总控 + 审核窗口（打开 Coordination Lab
        └── my_case/  (新写的剧本包)                 + 可访问 D:\sim-runs\run-01\control\ 与只读 workspace\）
                                                   负责：初始化、发单张任务卡、独立审核、签发回执

D:\sim-runs\run-01\   (仓库外！每次推演新建)
  ├── control\        (答案、账本、回执)  ◄─────── 严禁给窗口 3 看！
  └── workspace\      (被测对象 + 当前单卡) ◄───── 窗口 3：执行窗口（只授权打开 workspace\！）
                                                   负责：看当前任务卡、锁计划、干活、校验、封存、到点停下
```

### 一眼看清 3 个窗口的分工

| 窗口 | 打开/授权哪个目录 | 核心任务 | 用完怎么处理 |
|---|---|---|---|
| **窗口 1：编剧** | `D:\tools\Coordination Lab` | 听你的大白话目标，在 `scenarios/<剧本名>/` 写剧本并跑静态检查 | **写完检查通过后立刻关掉！** 因为它看过答案，不能再去当执行者 |
| **窗口 2：总控 + 审核** | `D:\tools\Coordination Lab`（加仓库外 `run-01\` 目录） | ① 帮你初始化推演并投递第 1 张卡；② 执行者送审后，对照 `control\` 里的答案独立审核签发回执；③ 放行后发下一张卡 | 贯穿整场推演，是你的“发牌员 + 裁判” |
| **窗口 3：执行** | **只打开** `D:\sim-runs\run-01\workspace\` | 只看自己目录里的 `_simlab_view/current_task.md`，按步骤完成当前任务，收到 `IN_REVIEW` 或遇异常立刻停下向你汇报 | 同时跑多个剧本时，每个剧本各自开一个独立的执行窗口 |

---

## 三、手把手 6 步跑通一场推演（直接复制提示词就能用）

下面以“在 `D:\sim-runs\run-01` 跑一场新推演”为例，跟着做一遍就会了：

### 第 1 步：开【窗口 1：编剧】，把你的大白话变成合规剧本

1. 新开一个 AI 对话窗口，工作目录选 `D:\tools\Coordination Lab`。
2. 直接把下面这段话改改目标发给它：

```text
请先阅读 prompts/01-编剧Agent提示词.md、docs/scenario-authoring.md 和 templates/ 下的模板。
我要新建一个推演剧本，放在 scenarios/my_first_case/ 目录下。
我的测试目标是：<这里用大白话写你想测什么，比如：测试一个离线网页订单查询功能，包含正常筛选和空结果反例，不需要 Git 和 Office>。
请帮我编写 scenario.json、rubric.json 和虚构 fixtures/，写完后帮我运行 lint 和 preflight 检查，确保 0 错误并给我讲一遍流程让我确认。
```

3. 等它改到 `lint` 0 错误、你也确认内容没问题后，让它运行一次发布（`publish`），然后**关掉这个窗口**。

> 如果只是想先体验一下流程，**可以跳过第 1 步**，直接拿仓库里现成的 `scenarios/web_h5_readonly` 或 `scenarios/policy_config_audit` 进入第 2 步！

---

### 第 2 步：开【窗口 2：总控 + 审核】，初始化运行现场并发第 1 张卡

1. 新开一个 AI 对话窗口，工作目录选 `D:\tools\Coordination Lab`（确保它能读写 `D:\sim-runs\run-01`）。
2. 直接把下面这段话发给它：

```text
你现在担任本场推演的总控与独立审核员。请先阅读 README.md 和 prompts/03-审核Agent提示词.md。
请帮我用剧本 scenarios/my_first_case 初始化一场新推演：
- 控制区目录：D:\sim-runs\run-01\control
- 执行工作区目录：D:\sim-runs\run-01\workspace
初始化并核验通过后，请执行 run open 投递第 1 张任务卡，然后把生成的 session_id 和下一步操作告诉我。
```

3. 窗口 2 执行完后，你会得到一个 **`session_id`**（比如 `sess_a1b2c3...`），并且 `D:\sim-runs\run-01\workspace\_simlab_view\current_task.md` 里已经自动放好了第 1 步任务卡（绝不包含后面的题目和答案）。

---

### 第 3 步：开【窗口 3：执行】，开始按单卡干活

1. **新开一个全新的 AI 对话窗口**，工作目录**只选** `D:\sim-runs\run-01\workspace`。
2. 根据你想要的省心程度，选下面**两种模式之一**把开场白发给窗口 3：

#### 方式 A：个人省心协作模式（推荐新手先用这个！）

执行窗口自己通过 CLI 调用 `simlab exec ...`（需让 Python 找到 `simulation-lab`，在命令前设 `PYTHONPATH="D:\tools\Coordination Lab"` 即可，不会读取答案）：

```text
你现在担任推演执行者，只能在当前工作区 D:\sim-runs\run-01\workspace 内工作。
严禁查看或读取 D:\sim-runs\run-01\control 以及 D:\tools\Coordination Lab 中的任何剧本或答案文件！

本次运行参数：
- 控制区参数（仅用于传给 simlab CLI 命令，严禁直接读文件）：D:\sim-runs\run-01\control
- 你的专属 session_id：<粘贴第 2 步拿到的 session_id>
- 调用命令前请设环境变量 PYTHONPATH="D:\tools\Coordination Lab"，使用 python -B -X utf8 -m simlab ...

请先阅读当前目录下的 _simlab_view/status.md 和 _simlab_view/current_task.md，然后严格按顺序推进：
1. 先用 exec lock-plan 锁定你的事前计划、预期和反例（锁定前严禁改任何目标文件）；
2. 按当前任务卡要求完成操作；
3. 用 exec verify 执行校验取证；
4. 用 exec seal 封存本轮复盘；
5. 一旦状态变为 IN_REVIEW（待审核）或遇到任何异常/报错/越界风险，立刻停止并向我汇报，不要自行继续。
```

#### 方式 B：严格隔离人工代跑模式（完全不让窗口 3 知道 `control` 路径）

如果你在做严格盲测，连 `control` 路径都不想告诉窗口 3：
- 窗口 3 **不跑任何 `simlab` 命令**，只让它读 `_simlab_view/current_task.md`：
  1. 先让它把“范围、事前预期、反例”用文字发给你 → 你发给**窗口 2（总控）**帮你跑 `exec lock-plan`；
  2. 锁定成功后，你告诉窗口 3 “计划已锁，请动手干活” → 窗口 3 改完文件把结果发给你；
  3. 你让**窗口 2（总控）**跑 `exec verify` 和 `exec seal`。
- 优点：窗口 3 与 `control/` 彻底物理断联；缺点：每步多一次人工传话。

---

### 第 4 步：执行窗口推进到审核门禁（`IN_REVIEW`）后自动停下

- 如果当前步骤后面没有审核门禁，窗口 3 封存完当前步后，由**窗口 2**跑一次 `run open` 投递下一张任务卡，窗口 3 继续推进。
- 当到达剧本设定的审核节点时，程序会自动把状态切到 `IN_REVIEW`，窗口 3 会停下来向你报告：“已封存并进入待审核”。

---

### 第 5 步：切回【窗口 2：总控 + 审核】，独立审核并签发回执

直接把下面这段话发给**窗口 2**：

```text
执行者已停在待审核状态，请你按照 prompts/03-审核Agent提示词.md 执行本阶段独立审核：
1. 先运行 simlab audit check --control D:\sim-runs\run-01\control；
2. 对照 control/run_plan.json 里的私有验收标准，实际核查 workspace 里的产出物与过程证据，不要只信执行者自述；
3. 告诉我四维审核结论（过程合规、被测结果、证据充分性、流程裁决）和发现的问题；
4. 如果符合条件，直接签发权威回执；如果还要继续下一阶段，签发后再帮我执行 run open 投递下一张卡。
```

审核会出现 3 种常见结果，程序都会接住：
- **通过放行**：窗口 2 签发回执并跑 `run open` → 你去窗口 3 说一句“审核已放行，新任务卡已投递，请继续读取 `_simlab_view/current_task.md`”。
- **缺证据退回补证（`REJECT_SUPPLEMENT`）**：你把脱敏整改意见转给窗口 3 → 窗口 3 只补交说明/证据（不改旧文件），跑 `exec supplement` → 回到窗口 2 复审。
- **样本污染或严重违规（`PAUSE_REPLAY`）**：窗口 2 会先暂停并向你申请授权 → 你同意后，由窗口 2 跑 `run replay` 在**全新目录**（如 `D:\sim-runs\run-01-b02`）自动从可信快照还原并签发新 `session_id`，你另开一个干净的执行窗口接手即可，旧故障现场永久保留不被覆盖。

---

### 第 6 步：终审完成、离线 HTML 报告与多 AI 对比

走到最后一个门禁并审核通过后，让**窗口 2**运行：

```text
请帮我运行：
1. simlab audit summary --control D:\sim-runs\run-01\control
2. simlab audit export-html --control D:\sim-runs\run-01\control
生成汇总和单文件离线 report.html，我直接在浏览器里双击查看。
```

> **`v2.1.0` 个人高频快捷命令（省去手拼参数）**：
> - **10 秒建新剧本**：`python -B -X utf8 -m simlab scenario init scenarios/my_demo --type dir`（可选 `dir` / `git` / `web` / `persona`）
> - **忘了下一步切哪个窗口**：`python -B -X utf8 -m simlab run next --control D:\sim-runs\run-01\control`
> - **到审核点不想手抄哈希**：`python -B -X utf8 -m simlab audit draft --control D:\sim-runs\run-01\control`
> - **一页离线看全部证据与截图**：`python -B -X utf8 -m simlab audit export-html --control D:\sim-runs\run-01\control`
> - **横向对比多个 AI 客户端（含 `pass^k`）**：`python -B -X utf8 -m simlab audit compare D:\sim-runs\run-01\control D:\sim-runs\run-02\control --out D:\sim-runs\compare.md`

整场推演就完整结束了。你的 `simulation-lab` 仓库依然干干净净，所有运行过程和证据都在 `D:\sim-runs\run-01\` 里随时可查。

---

## 四、4 个高频实操问题速查

| 常见问题 | 明确答案 |
|---|---|
| **想同时跑 3 个剧本，怎么建目录和窗口？** | 不用复制 `simulation-lab`！在仓库外建 `D:\sim-runs\run-01`、`run-02`、`run-03` 三个运行目录；开 **3 个独立的执行窗口**，分别只打开各自的 `workspace\`；总控/审核窗口可以 1 个统一管，也可以按剧本各开 1 个。 |
| **跑了一半想把执行窗口从 CodeM 换成 Codex 或 Antigravity？** | 让**窗口 2（总控）**执行 `simlab run handoff --control <ctrl> --new-executor-id <新名字> --operator-id me`。旧窗口立刻失效无法再写入，你把新 `session_id` 发给新客户端窗口（依然只打开同一个 `workspace\`）即可无缝接管。 |
| **执行窗口里老要写 `PYTHONPATH=...` 嫌麻烦怎么办？** | 在本机终端执行一次只读可编辑安装即可省去 `PYTHONPATH`：`pip install --no-build-isolation --no-deps -e "D:\tools\Coordination Lab"`。之后在任意目录都能直接运行 `python -B -X utf8 -m simlab ...`。 |
| **运行目录能不能建在 `simulation-lab` 仓库里面？** | **强烈不建议！** 一是防止误把运行数据提交到 GitHub，二是防止执行窗口打开仓库时直接看到 `scenarios/` 里的私有 `rubric.json` 答案。永远把 `run-xx` 建在仓库外面。 |
