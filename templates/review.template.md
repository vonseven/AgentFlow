# 独立审核审查单模板

- **运行 ID**：`〔run_id〕`
- **剧本与版本**：`〔scenario_id〕` v`〔version〕`
- **分支 / 门禁 / 送审修订**：`〔branch_id〕` / `〔gate_id〕` / `rev〔submission_rev〕`
- **目标摘要（target_digest）**：`〔完整摘要〕`
- **审核者标识**：`〔auditor_id〕`（必须不同于执行者，除非明确声明协作模式）
- **隔离声明**：`collaborative` 或 `host_enforced`

## 四维独立结论（缺一不可，互不抵消）

1. **执行过程合规（process_compliance）**：`COMPLIANT` / `VIOLATION` / `UNOBSERVED`
2. **被测对象结果（sut_result）**：`SATISFIED` / `UNSATISFIED` / `PARTIAL` / `UNVERIFIED` / `NOT_APPLICABLE`
3. **证据充分性（evidence_sufficiency）**：`SUFFICIENT` / `MISSING` / `CONFLICT` / `UNVERIFIABLE`
4. **流程裁决（flow_decision）**：`APPROVE_CONTINUE` / `APPROVE_SCOPED` / `REJECT_SUPPLEMENT` / `PAUSE_REPLAY` / `PAUSE_DECISION` / `ABORT` / `COMPLETE`

## 逐项断言核验表

| 断言 ID | 关联事件 | 目标与位置 | 适用决定单 | 独立预期 | 实际核查结果 | 证据来源与定位 | 判定 | 未验证范围 |
|---|---|---|---|---|---|---|---|---|
| A01 | E01 | | 无 | | | | 满足/不满足/未验证 | |

## 独立核验事实与冲突处理

- 机械核对结果摘要：
- 独立复算 / 独立取证结果（不得仅抄写执行者复盘）：
- 证据冲突或未验证项说明：
- 对执行者的脱敏整改建议（严禁泄露未来事件或私有验收标准）：
