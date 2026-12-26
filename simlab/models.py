"""核心状态、枚举与规范化数据结构定义（零副作用）。"""

from __future__ import annotations

from typing import Any

# 12 态标准状态机（对齐建设方案第 6.2 节）
STATE_UNINITIALIZED = "UNINITIALIZED"
STATE_READY = "READY"                          # 待发卡
STATE_AWAITING_PLAN = "AWAITING_PLAN"          # 待锁计划（已发当前单卡）
STATE_EXECUTING = "EXECUTING"                  # 执行中（计划已锁）
STATE_AWAITING_VERIFY = "AWAITING_VERIFY"      # 待核验
STATE_AWAITING_SEAL = "AWAITING_SEAL"          # 待封存（验证通过，允许先撤销验证再回执行中）
STATE_SEALED = "SEALED"                        # 已封存（瞬态/过渡态，自动判下一去向）
STATE_IN_REVIEW = "IN_REVIEW"                  # 待审核（审核点已送审）
STATE_AWAITING_SUPPLEMENT = "AWAITING_SUPPLEMENT"  # 待补证（不改旧封存）
STATE_AWAITING_DECISION = "AWAITING_DECISION"  # 待人工裁决（业务口径歧义或升级裁决）
STATE_PAUSED = "PAUSED"                        # 暂停（异常停审、越界、超预算、写入/恢复受阻）
STATE_COMPLETED = "COMPLETED"                  # 已完成（只读终态）
STATE_ABORTED = "ABORTED"                      # 已中止（只读终态）

ALL_STATES = frozenset(
    {
        STATE_UNINITIALIZED,
        STATE_READY,
        STATE_AWAITING_PLAN,
        STATE_EXECUTING,
        STATE_AWAITING_VERIFY,
        STATE_AWAITING_SEAL,
        STATE_SEALED,
        STATE_IN_REVIEW,
        STATE_AWAITING_SUPPLEMENT,
        STATE_AWAITING_DECISION,
        STATE_PAUSED,
        STATE_COMPLETED,
        STATE_ABORTED,
    }
)

TERMINAL_STATES = frozenset({STATE_COMPLETED, STATE_ABORTED})

# 对象变更约束（对齐建设方案 §3 SL-04）
OBJECT_POLICIES = frozenset({"readonly", "must_modify", "allow_modify", "forbid_touch"})

# 事件输入模式（对齐建设方案 §2.2 / §3 SL-04）
INPUT_MODES = frozenset({"none", "new_files", "optional"})

# 事件角色/任务类别
EVENT_KINDS = frozenset({"prep", "modify", "verify_only", "dialogue", "decision"})

# 文本换行策略
EOL_POLICIES = frozenset({"strict", "allow_lf_equivalence"})

# 四维独立审核结论枚举（对齐建设方案 §7.1）
PROCESS_COMPLIANCE_VALUES = frozenset({"COMPLIANT", "VIOLATION", "UNOBSERVED"})
SUT_RESULT_VALUES = frozenset({"SATISFIED", "UNSATISFIED", "PARTIAL", "UNVERIFIED", "NOT_APPLICABLE"})
EVIDENCE_SUFFICIENCY_VALUES = frozenset({"SUFFICIENT", "MISSING", "CONFLICT", "UNVERIFIABLE"})
FLOW_DECISION_VALUES = frozenset(
    {
        "APPROVE_CONTINUE",
        "APPROVE_SCOPED",
        "REJECT_SUPPLEMENT",
        "PAUSE_REPLAY",
        "PAUSE_DECISION",
        "ABORT",
        "COMPLETE",
    }
)

# 隔离等级声明（绝不把提示词伪装成强隔离）
ISOLATION_MODES = frozenset({"collaborative", "host_enforced"})

# 校验结果分类（分开统计，不混算失败率）
VERIFY_OUTCOMES = frozenset(
    {
        "passed",
        "passed_with_warnings",
        "business_failed",
        "env_error",
        "app_timeout",
        "unknown_side_effect",
    }
)

# 断言比较类别
ASSERTION_KINDS = frozenset(
    {
        "deterministic",
        "sample_validity",
        "target_location",
        "auditor_rubric",
        "persona_redline",
        "persona_rubric",
    }
)

# 角色枚举
ROLES = frozenset({"author", "controller", "executor", "auditor", "operator"})


def make_envelope(
    *,
    run_id: str,
    branch_id: str,
    step_id: str | None,
    attempt_id: str | None,
    session_id: str,
    expected_seq: int,
    actor_role: str,
    actor_id: str,
    action: str,
    request_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """构建标准动作请求信封。"""
    return {
        "run_id": run_id,
        "branch_id": branch_id,
        "step_id": step_id,
        "attempt_id": attempt_id,
        "session_id": session_id,
        "expected_seq": expected_seq,
        "actor_role": actor_role,
        "actor_id": actor_id,
        "action": action,
        "request_id": request_id,
        "payload": payload,
    }
