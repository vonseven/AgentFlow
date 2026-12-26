# 人工接管、异常恢复与跨会话操作手册

## 1. 常见异常分流原则

| 现场情形 | 正确处置路径 | 严禁动作 |
|---|---|---|
| 路径误操作、疑似越界、未知副作用、超自动修复预算 | 立即 `run pause` 冻结推进 → 独立核查现场 → 确认无污染后 `run resume`，或转隔离重放 | 严禁带病继续提交、禁止重试探测外部路径 |
| 仅缺少已有证据的引用或核查说明，产物本身未污染 | 审核签发 `REJECT_SUPPLEMENT` → 执行者仅追加 `exec supplement` → 生成 `rev+1` 复审 | 严禁改动已封存记录或既有交付物 |
| 样本污染、基线偏离、擅自新增规则或长会话失守 | 审核签发 `PAUSE_REPLAY` → 操作者 `run replay` 归档旧分支并在**新隔离目录**另开分支 `B02` 重放 | 严禁在原目录回退抹除故障历史，旧回执不自动继承 |
| 业务口径歧义需真人拍板 | 真人明确答复后由操作者执行 `decide record`，仅局部覆盖显式指定的断言 | 严禁由执行者自批或用单次拍板抹掉同轮其他断言 |
| 封存后投影前或签发后复制前进程崩溃 | 运行 `run sync` 或重送相同 `request_id` 幂等重建只读投影 | 严禁手工删改 `state.json` 或重复签发 |
| 长会话退化或切换 Codex / Antigravity / CodeM | 执行 `run handoff` 立即作废旧会话写入权并生成 `handoff_brief.json`，新窗口仅用新 `session_id` 接管 | 严禁新旧两个窗口并发操作同一运行 |

## 2. 跨会话 / 换 Agent 接管检查清单

1. 操作者在总控执行 `simlab run handoff --control <ctrl> --new-executor-id <新标识>` 获取新 `session_id`。
2. 核实新客户端的工作区路径授权范围、可用工具与是否具备命令审计日志。
3. 将工作区路径、新 `session_id` 与 `_simlab_view/handoff_brief.json`、`status.md`、`current_task.md` 交给新会话，不暴露 `control/` 私有目录。
4. 旧会话若再次发出任何写入请求，总控将直接返回 `STALE_SESSION` 拦截。

## 3. 隔离重放证据保留说明

执行 `simlab run replay` 后：
- 旧工作区原封不动只读留存，清单归档于 `control/archives/<RPL_ID>_manifest.json`；
- 被替代尝试迁入 `state.replaced_attempts`，在终审 `audit summary` 中永久单列，不会被重放成功“洗白”；
- 新分支从 `control/backups/<from_attempt>_post_seal`（或 `INIT`）按原始字节还原至全新目录，并默认签发全新 `session_id`。
