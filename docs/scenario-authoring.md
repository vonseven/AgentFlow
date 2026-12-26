# 剧本编制规范（Schema v2.0）

## 1. 目录结构约定

每个剧本包为独立目录，必须物理分离执行者可见面与审核私有面：

```text
scenarios/<scenario_id>/
├── scenario.json            # 公开定义：目标、边界、适配器配置、角色、事件、门禁、终止条件
├── rubric.json              # 私有验收：逐项断言、目标位置、比较方法、禁泄词（严禁投递给执行者）
├── fixtures/                # 可选：脱敏虚构初始样本（统一 UTF-8 LF，严禁含真实数据或答案）
└── published_manifest.json  # 运行 `simlab scenario publish` 后自动生成的不可变版本清单
```

## 2. 必填字段与核心语义

1. **身份与目标**：`schema_version`（`"2.0"`）、`scenario_id`（`[a-zA-Z0-9._-]`）、`version`、`goal`、`boundaries`。
2. **目标与适配器（`target_profile`）**：
   - `workspace_adapter`：`git_workspace` / `snapshot_dir` / `stateless_session`；
   - `evidence_adapters`：按需组合 `workbench_v1` / `web_readonly` / `dialogue_persona`（可为空列表，使用结构化外部/人工观测）；
   - `required_capabilities` 与 `optional_capabilities`：只能引用适配器注册表中的固定能力名；
   - `eol_policy`：`strict`（默认）或 `allow_lf_equivalence`。
3. **事件定义（`events[]`）**：
   - `id`：稳定业务事件 ID（重排后仍按原 ID 关联验收断言）；
   - `kind`：`prep`（准备轮，汇总单列）/ `modify` / `verify_only` / `dialogue` / `decision`；
   - `input_mode`：`none`（严禁新增输入，任务卡绝不印输入目录）/ `new_files`（须增原件）/ `optional`；
   - `object_policies`：按对象分别声明 `readonly` / `must_modify` / `allow_modify` / `forbid_touch`；
   - `allow_product_fail_as_valid_finding`：测试找 Bug 类任务设为 `true`，允许“过程合规、被测失败”作为有效发现封存交审；
   - `branches[]`（可选）：仅支持声明式条件 `when.equals` / `when.in` / `when.exists` / `when.always` + 整数 `priority`；若形成回边循环，**必须设置 `max_loops` 或目标事件 `max_visits`**。
4. **随机与可重放（`randomization`）**：
   - `interchangeable_groups`：仅允许把相互无 `depends_on` 依赖的同阶段事件放入同一可交换组；实例化时自动保存 `seed` 与 `shuffle_log`。
5. **审核与终止（`gates[]`、`stop_conditions`）**：
   - 任意数量的门禁（按 `after_event` 挂载），`stop_conditions.max_steps` 必填正整数。
6. **私有验收断言（`rubric.json`）**：
   - 每条断言必须包含 `id`、`event_id`（或 `"*"`）、`kind`（`deterministic` / `sample_validity` / `target_location` / `auditor_rubric` / `persona_redline` / `persona_rubric`）、`target`、`expected`、`evidence_type`（须被已选适配器支持）。

## 3. 发布前静态预检拦截项（`simlab scenario lint`）

预检会自动阻断：缺失必填字段、重复 ID、缺失依赖、依赖环、显式入口不可达节点、无出口循环、`verify_only`/`readonly` 与 `must_modify` 互斥、`input_mode=none` 与 `required_inputs` 互斥、公开文本/附件命中私有路径或 `spoiler_guard_terms`、未注册适配器或缺失必需能力、断言缺目标/预期/证据绑定、以及任何 `shell`/`command`/`eval`/`exec` 非法执行字段。

> 静态预检之后仍必须人工走读至少 1 条正常路径与 1 条异常路径，以核查自由文本中的业务逻辑矛盾与人格自然度。
