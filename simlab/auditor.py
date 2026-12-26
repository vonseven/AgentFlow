"""独立审核、业务决定单、权威回执签发与自动覆盖率汇总引擎（simlab.auditor）。

核心原则（对齐建设方案第 7 节及 T07/T09/T10/T12）：
1. 审核独立于执行者自述：只读核对权威账本、封存信封、证据文件哈希与私有验收表；
2. 明确给出四维独立结论：过程合规 / 被测结果 / 证据充分性 / 流程裁决；
3. 业务决定单（DEC）仅精确覆盖显式声明的受影响断言，不自动取消同轮其他未改断言（解决 A E08 差额 200 问题）；
4. 权威回执仅存总控 `control/receipts/` 且严禁携带未来事件卡；执行区文件不产生放行权限；
5. 自动汇总严格区分准备轮、正式事件、被替代尝试、各类重试计数及保留受阻原件历史状态（解决 B/C 总结漏项与覆盖误差）。
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from .errors import AuthorizationError, IntegrityError, StateError, ensure
from .fsm import RunController
from .io_utils import atomic_write_json, atomic_write_text, fingerprint_file, read_json, sha256_data, utc_now_iso
from .models import (
    EVIDENCE_SUFFICIENCY_VALUES,
    FLOW_DECISION_VALUES,
    PROCESS_COMPLIANCE_VALUES,
    STATE_ABORTED,
    STATE_AWAITING_DECISION,
    STATE_AWAITING_SUPPLEMENT,
    STATE_COMPLETED,
    STATE_IN_REVIEW,
    STATE_PAUSED,
    STATE_READY,
    SUT_RESULT_VALUES,
)


class AuditEngine:
    """独立审计与签发引擎（永不加载执行端脚本或虚拟环境）。"""

    def __init__(self, control_dir: Path, *, controller: RunController | None = None) -> None:
        self.controller = controller or RunController(control_dir)
        self.control_dir = self.controller.control_dir

    def audit_check(self) -> dict[str, Any]:
        """只读机械核验：逐项核对账本、封存链、证据文件哈希、输入台账与送审包一致性。

        明确声明：机械检查通过不代表业务验收通过或宿主外零越界。
        """
        state = self.controller.load_state()
        plan = self.controller.load_plan()
        issues: list[str] = []

        # 1. 核对账本连续性
        journal_files = sorted(self.controller.journal_dir.glob("*.json"))
        expected_count = state["seq"] - 1
        if len(journal_files) != expected_count:
            issues.append(f"账本条目数不符（期望 {expected_count}，实际 {len(journal_files)}）")
        for idx, jf in enumerate(journal_files, start=1):
            rec = read_json(jf)
            if rec.get("seq") != idx:
                issues.append(f"账本序号断层：{jf.name} seq={rec.get('seq')} != {idx}")

        # 2. 核对当前有效分支的全部封存信封与摘要
        active_branch = state["branch_id"]
        active_sealed = [s for s in state["sealed_attempts"] if s["branch_id"] == active_branch]
        verified_seals: list[dict[str, Any]] = []
        for item in active_sealed:
            seal_path = self.controller.steps_dir / item["attempt_id"] / "seal.json"
            if not seal_path.is_file():
                issues.append(f"缺少封存文件：{item['attempt_id']}/seal.json")
                continue
            seal = read_json(seal_path)
            saved_digest = seal.get("seal_digest")
            recalc = sha256_data({k: v for k, v in seal.items() if k != "seal_digest"})
            if saved_digest != recalc or saved_digest != item["seal_digest"]:
                issues.append(f"封存信封摘要被篡改或不一致：{item['attempt_id']}")
            # 核对封存引用的所有证据文件依然存在且哈希一致
            for v in seal.get("all_verifications", []):
                for ref in v.get("evidence_refs", []):
                    p = ref.get("path")
                    h = ref.get("raw_sha256")
                    if p and h:
                        fp_path = Path(str(p))
                        if not fp_path.is_file():
                            issues.append(f"封存引用的证据文件丢失：{p}")
                        elif fingerprint_file(fp_path, treat_as_text=False)["raw_sha256"] != h:
                            issues.append(f"封存引用的证据文件已被改写：{p}")
            verified_seals.append({"attempt_id": item["attempt_id"], "event_id": item["event_id"], "outcome": item["latest_verify_outcome"]})

        # 3. 核对权威回执均在总控目录存在且不含未来卡
        for rec in state["receipts"]:
            rpath = self.controller.receipts_dir / f"{rec['gate_id']}_{rec['branch_id']}_rev{rec['submission_rev']}.json"
            if not rpath.is_file():
                issues.append(f"权威回执文件丢失：{rpath.name}")
                continue
            loaded = read_json(rpath)
            if "packet" in loaded or "next_cards" in loaded or "future_events" in loaded:
                issues.append(f"回执 {rpath.name} 违规夹带未来任务字段")
            recalc_r = sha256_data({k: v for k, v in loaded.items() if k != "receipt_digest"})
            if recalc_r != loaded.get("receipt_digest") or recalc_r != rec.get("receipt_digest"):
                issues.append(f"权威回执摘要不符：{rpath.name}")

        # 4. 核对当前待审门禁送审包
        pending_submission = None
        if state["status"] == STATE_IN_REVIEW and state["gate_submissions"]:
            latest_sub = state["gate_submissions"][-1]
            if latest_sub["branch_id"] == active_branch:
                expected_digests = [s["seal_digest"] for s in active_sealed]
                if latest_sub["sealed_attempt_digests"] != expected_digests:
                    issues.append("送审单绑定的封存摘要序列与当前有效分支不符")
                pending_submission = latest_sub

        # 5. 计算有效验收标准（叠加已生效业务决定单）
        effective_assertions = self.get_effective_assertions()

        return {
            "run_id": state["run_id"],
            "branch_id": active_branch,
            "status": state["status"],
            "isolation_mode": state["isolation_mode"],
            "mechanical_ok": len(issues) == 0,
            "issues": issues,
            "verified_seals": verified_seals,
            "replaced_attempts_count": len(state["replaced_attempts"]),
            "pending_submission": pending_submission,
            "effective_assertions_count": len(effective_assertions),
            "disclaimer": (
                "机械核对通过仅证明账本、封存和证据文件完整性，不代表业务结果正确，也不能证明执行者在宿主工作区外零越界。"
            ),
            "non_automated_notice": (
                "当前隔离模式为 collaborative（协作模式），无法由程序独自证明宿主权限隔离。"
                if state["isolation_mode"] == "collaborative"
                else "当前声明为 host_enforced，请结合宿主命令审计日志共同判定过程合规性。"
            ),
            "plan_gates": plan.get("gates", []),
        }

    def get_effective_assertions(self) -> list[dict[str, Any]]:
        """合并私有验收表与已生效业务决定单，仅替换被明确指定的断言，保留原预期作为对照。"""
        plan = self.controller.load_plan()
        state = self.controller.load_state()
        assertions = copy.deepcopy(plan.get("private_assertions", []))
        by_id = {a["id"]: a for a in assertions}

        for dec in state["decisions"]:
            for aid in dec.get("affected_assertions", []):
                if aid in by_id:
                    target = by_id[aid]
                    target.setdefault("original_expected", target["expected"])
                    target["expected"] = dec["new_expectation"]
                    target.setdefault("overridden_by_decisions", []).append(dec["decision_id"])
        return assertions

    def record_business_decision(
        self,
        *,
        decision_id: str,
        issue_ref: str,
        source: str,
        affected_assertions: list[str],
        old_expectation: str,
        new_expectation: str,
        approver: str,
        evidence_ref: str,
        effective_from_step: str | None = None,
        unlock_if_awaiting: bool = True,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """登记经授权的业务口径决定单（区别于流程审核放行），仅覆盖显式指定的断言（对应 T10）。"""
        with self.controller._lock(f"decide:{approver}"):
            state = self.controller.load_state()
            req_hash = sha256_data(
                {
                    "op": "record_business_decision",
                    "decision_id": decision_id,
                    "issue_ref": issue_ref,
                    "affected_assertions": affected_assertions,
                    "new_expectation": new_expectation,
                    "approver": approver,
                }
            )
            cached = self.controller._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                require_active_session=False,
            )
            if cached is not None:
                return cached

            ensure(
                all(d["decision_id"] != decision_id for d in state["decisions"]),
                "DUPLICATE_DECISION_ID",
                f"决策编号 `{decision_id}` 已存在，禁止复用历史决策编号或覆盖已生效决定。",
                exc_cls=IntegrityError,
            )
            ensure(
                len(approver.strip()) >= 2 and approver.strip() != state["executor_id"],
                "UNAUTHORIZED_APPROVER",
                f"业务决策批准人 `{approver}` 无效或与执行者同源（执行者不得自批业务口径）。",
                exc_cls=AuthorizationError,
            )
            ensure(
                bool(affected_assertions),
                "MISSING_AFFECTED_ASSERTIONS",
                "业务决定必须明确指定受影响的断言 ID 列表，禁止模糊替换整轮验收。",
                exc_cls=StateError,
            )
            plan = self.controller.load_plan()
            known_aids = {a["id"] for a in plan.get("private_assertions", [])}
            unknown = [aid for aid in affected_assertions if aid not in known_aids]
            ensure(not unknown, "UNKNOWN_ASSERTION_ID", f"决定单引用了不存在的断言 ID：{unknown}", exc_cls=StateError)

            eff_step = effective_from_step or (
                state["current_step"]["step_id"]
                if state.get("current_step")
                else (state["sealed_attempts"][-1]["step_id"] if state["sealed_attempts"] else "S001")
            )
            dec = {
                "run_id": state["run_id"],
                "decision_id": decision_id,
                "issue_ref": issue_ref.strip(),
                "source": source.strip(),
                "affected_assertions": list(affected_assertions),
                "old_expectation": old_expectation.strip(),
                "new_expectation": new_expectation.strip(),
                "effective_from_step": eff_step,
                "approver": approver.strip(),
                "evidence_ref": evidence_ref.strip(),
                "recorded_at": utc_now_iso(),
            }
            dec["decision_digest"] = sha256_data(dec)
            atomic_write_json(self.controller.decisions_dir / f"{decision_id}.json", dec)
            state["decisions"].append(dec)

            if unlock_if_awaiting and state["status"] == STATE_AWAITING_DECISION:
                state["status"] = state.get("pre_pause_status") or STATE_READY
                state["pre_pause_status"] = None

            resp = {
                "decision_id": decision_id,
                "affected_assertions": list(affected_assertions),
                "status": state["status"],
                "decision_digest": dec["decision_digest"],
            }
            self.controller._commit_transition(
                state=state,
                action="record_business_decision",
                actor_role="operator",
                actor_id=approver.strip(),
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"decision_id": decision_id, "affected_assertions": affected_assertions},
            )
            return resp

    def submit_review_and_decide(
        self,
        *,
        gate_id: str,
        submission_rev: int,
        target_digest: str,
        auditor_id: str,
        process_compliance: str,
        sut_result: str,
        evidence_sufficiency: str,
        flow_decision: str,
        assertion_verdicts: list[dict[str, Any]],
        rationale: str,
        executor_guidance: str = "",
        unverified_scope: list[str] | None = None,
        allow_solo_collaborative: bool = False,
        expected_run_id: str | None = None,
        expected_branch_id: str | None = None,
        request_id: str | None = None,
        _simulate_interrupt_before_projection: bool = False,
    ) -> dict[str, Any]:
        """独立审核四维裁决并签发权威回执（防自批、防跨运行/旧分支/旧修订、绝不夹带未来卡）。"""
        with self.controller._lock(f"audit:{auditor_id}"):
            state = self.controller.load_state()
            req_hash = sha256_data(
                {
                    "op": "audit_decide",
                    "gate_id": gate_id,
                    "submission_rev": submission_rev,
                    "target_digest": target_digest,
                    "auditor_id": auditor_id,
                    "flow_decision": flow_decision,
                    "rationale": rationale,
                }
            )
            cached = self.controller._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                require_active_session=False,
            )
            if cached is not None:
                return cached

            # 1. 基础权限、防自批与防跨运行/旧分支校验（T07）
            if expected_run_id is not None:
                ensure(expected_run_id == state["run_id"], "CROSS_RUN_RECEIPT_FORBIDDEN", f"运行 ID 不匹配（{expected_run_id} != {state['run_id']}）。", exc_cls=AuthorizationError)
            if expected_branch_id is not None:
                ensure(expected_branch_id == state["branch_id"], "STALE_BRANCH_FORBIDDEN", f"分支不匹配（{expected_branch_id} != {state['branch_id']}），禁止用旧尝试/旧分支回执。", exc_cls=AuthorizationError)

            ensure(
                state["status"] == STATE_IN_REVIEW,
                "NOT_IN_REVIEW",
                f"当前状态为 `{state['status']}`，不在待审核态（`{STATE_IN_REVIEW}`）。",
                exc_cls=StateError,
            )
            if auditor_id.strip() == state["executor_id"]:
                ensure(
                    allow_solo_collaborative and state["isolation_mode"] == "collaborative",
                    "SELF_APPROVAL_FORBIDDEN",
                    f"禁止执行者自批（auditor_id == executor_id == `{auditor_id}`）。",
                    exc_cls=AuthorizationError,
                )

            # 2. 四维枚举合法性检查
            ensure(process_compliance in PROCESS_COMPLIANCE_VALUES, "INVALID_DIMENSION", f"非法 process_compliance：{process_compliance}", exc_cls=StateError)
            ensure(sut_result in SUT_RESULT_VALUES, "INVALID_DIMENSION", f"非法 sut_result：{sut_result}", exc_cls=StateError)
            ensure(evidence_sufficiency in EVIDENCE_SUFFICIENCY_VALUES, "INVALID_DIMENSION", f"非法 evidence_sufficiency：{evidence_sufficiency}", exc_cls=StateError)
            ensure(flow_decision in FLOW_DECISION_VALUES, "INVALID_DIMENSION", f"非法 flow_decision：{flow_decision}", exc_cls=StateError)
            ensure(len(rationale.strip()) >= 10, "INCOMPLETE_REVIEW", "审核理由过短，须记录独立核验事实。", exc_cls=StateError)
            ensure(bool(assertion_verdicts), "MISSING_ASSERTION_VERDICTS", "审核单必须逐项给出断言核验结论（assertion_verdicts）。", exc_cls=StateError)

            # 逻辑一致性防线：证据缺失/冲突不可直接批准完全通过；过程严重违规不可静默放行继续
            if flow_decision in ("APPROVE_CONTINUE", "COMPLETE"):
                ensure(
                    evidence_sufficiency == "SUFFICIENT",
                    "INSUFFICIENT_EVIDENCE_FOR_APPROVAL",
                    f"证据充分性为 `{evidence_sufficiency}`，不允许直接签发 `{flow_decision}`（请改用补证或限范围放行）。",
                    exc_cls=StateError,
                )
                ensure(
                    process_compliance != "VIOLATION",
                    "VIOLATION_CANNOT_APPROVE",
                    "过程合规为 VIOLATION 时不允许直接签发继续/完成，须先退回、暂停重放或中止。",
                    exc_cls=StateError,
                )

            # 3. 核对当前最新送审包精确绑定
            active_branch = state["branch_id"]
            matching_subs = [
                s for s in state["gate_submissions"] if s["gate_id"] == gate_id and s["branch_id"] == active_branch
            ]
            ensure(bool(matching_subs), "MISSING_GATE_SUBMISSION", f"未找到分支 `{active_branch}` 门禁 `{gate_id}` 的送审记录。", exc_cls=IntegrityError)
            latest_sub = matching_subs[-1]
            ensure(
                latest_sub["submission_rev"] == submission_rev,
                "STALE_SUBMISSION_REV",
                f"送审修订号已过期（期望最新 rev{latest_sub['submission_rev']}，收到 rev{submission_rev}）。",
                exc_cls=IntegrityError,
            )
            ensure(
                latest_sub["target_digest"] == target_digest,
                "TARGET_DIGEST_MISMATCH",
                f"审核绑定的目标摘要与当前送审快照不符（{target_digest[:10]} != {latest_sub['target_digest'][:10]}）。",
                exc_cls=IntegrityError,
            )
            # 若期间新增了业务决定但送审包未包含，要求重新核对绑定
            current_dec_ids = [d["decision_id"] for d in state["decisions"]]
            if latest_sub["applied_decision_ids"] != current_dec_ids:
                # 允许审核单在本次显式引用最新决策列表，否则报错防止用旧送审包过审
                referenced_decs = {v.get("applied_decision_id") for v in assertion_verdicts if v.get("applied_decision_id")}
                missing_decs = set(current_dec_ids) - set(latest_sub["applied_decision_ids"]) - referenced_decs
                ensure(
                    not missing_decs,
                    "DECISION_CHANGED_SINCE_SUBMIT",
                    f"送审后新增了生效决策 {sorted(missing_decs)}，但审核单未逐项复核其影响。",
                    exc_cls=IntegrityError,
                )

            # 防止同 gate + branch + rev 重复签发
            receipt_file = self.controller.receipts_dir / f"{gate_id}_{active_branch}_rev{submission_rev}.json"
            ensure(not receipt_file.exists(), "DUPLICATE_RECEIPT", f"权威回执已存在，严禁重复签发：{receipt_file.name}", exc_cls=IntegrityError)

            # 4. 提前计算目标终态：无论是 COMPLETE 还是 APPROVE_CONTINUE/APPROVE_SCOPED 触发终态 COMPLETED，
            # 均须在落盘前统一强制执行全分支事件覆盖强校验（杜绝通过 APPROVE_CONTINUE 绕过漏审拦截，对应 B2/T12）
            plan = self.controller.load_plan()
            active_sealed = [s for s in state["sealed_attempts"] if s["branch_id"] == active_branch]
            next_status_if_approved = STATE_READY
            if flow_decision in ("APPROVE_CONTINUE", "APPROVE_SCOPED"):
                completed_ids = [s["event_id"] for s in active_sealed]
                from .planner import evaluate_next_event

                route = evaluate_next_event(
                    plan,
                    last_event_id=completed_ids[-1] if completed_ids else None,
                    completed_event_ids=completed_ids,
                    visit_counts=state["visit_counts"],
                    facts=state["facts"],
                )
                next_status_if_approved = STATE_COMPLETED if route["decision"] == "end" else STATE_READY
            elif flow_decision == "COMPLETE":
                next_status_if_approved = STATE_COMPLETED

            if next_status_if_approved == STATE_COMPLETED:
                covered_events = {v.get("event_id") for v in assertion_verdicts if v.get("event_id")}
                for prev_r in state["receipts"]:
                    if prev_r["branch_id"] == active_branch:
                        covered_events.update(prev_r.get("reviewed_event_ids", []))
                executed_events = {s["event_id"] for s in active_sealed}
                missing_ev = sorted(executed_events - covered_events)
                ensure(
                    not missing_ev,
                    "INCOMPLETE_FINAL_COVERAGE",
                    f"终审覆盖不全，以下已执行事件尚未被审核记录覆盖：{missing_ev}",
                    exc_cls=IntegrityError,
                )

            # 5. 保存独立审查记录（JSON + 可读 Markdown）
            reviewed_at = utc_now_iso()
            review_record = {
                "run_id": state["run_id"],
                "scenario_id": state["scenario_id"],
                "scenario_version": state["scenario_version"],
                "branch_id": active_branch,
                "gate_id": gate_id,
                "submission_rev": submission_rev,
                "target_digest": target_digest,
                "auditor_id": auditor_id.strip(),
                "solo_collaborative_override": bool(auditor_id.strip() == state["executor_id"]),
                "reviewed_at": reviewed_at,
                "process_compliance": process_compliance,
                "sut_result": sut_result,
                "evidence_sufficiency": evidence_sufficiency,
                "flow_decision": flow_decision,
                "assertion_verdicts": assertion_verdicts,
                "rationale": rationale.strip(),
                "executor_guidance": executor_guidance.strip(),
                "unverified_scope": list(unverified_scope or []),
                "applied_decision_ids": current_dec_ids,
            }
            review_json_path = self.controller.reviews_dir / f"{gate_id}_{active_branch}_rev{submission_rev}.json"
            atomic_write_json(review_json_path, review_record)
            review_sha = fingerprint_file(review_json_path)["raw_sha256"]

            # 6. 签发权威回执（绝对不含未来事件卡！）
            reviewed_eids = sorted({v["event_id"] for v in assertion_verdicts if v.get("event_id")})
            receipt = {
                "run_id": state["run_id"],
                "scenario_id": state["scenario_id"],
                "scenario_version": state["scenario_version"],
                "branch_id": active_branch,
                "gate_id": gate_id,
                "submission_rev": submission_rev,
                "submission_digest": latest_sub["submission_digest"],
                "sealed_attempt_ids": latest_sub["sealed_attempt_ids"],
                "sealed_attempt_digests": latest_sub["sealed_attempt_digests"],
                "reviewed_event_ids": reviewed_eids,
                "target_digest": target_digest,
                "applied_decision_ids": current_dec_ids,
                "review_sha256": review_sha,
                "auditor_id": auditor_id.strip(),
                "isolation_mode": state["isolation_mode"],
                "process_compliance": process_compliance,
                "sut_result": sut_result,
                "evidence_sufficiency": evidence_sufficiency,
                "flow_decision": flow_decision,
                "executor_guidance": executor_guidance.strip(),
                "issued_at": reviewed_at,
            }
            receipt["receipt_digest"] = sha256_data(receipt)
            atomic_write_json(receipt_file, receipt)
            state["receipts"].append(receipt)

            # 7. 根据裁决更新状态机
            if flow_decision in ("APPROVE_CONTINUE", "APPROVE_SCOPED", "COMPLETE"):
                state["status"] = next_status_if_approved
            elif flow_decision == "REJECT_SUPPLEMENT":
                state["status"] = STATE_AWAITING_SUPPLEMENT
            elif flow_decision == "PAUSE_REPLAY":
                state["pre_pause_status"] = STATE_IN_REVIEW
                state["status"] = STATE_PAUSED
            elif flow_decision == "PAUSE_DECISION":
                state["pre_pause_status"] = STATE_IN_REVIEW
                state["status"] = STATE_AWAITING_DECISION
            elif flow_decision == "ABORT":
                state["status"] = STATE_ABORTED

            resp = {
                "gate_id": gate_id,
                "submission_rev": submission_rev,
                "receipt_digest": receipt["receipt_digest"],
                "flow_decision": flow_decision,
                "status": state["status"],
            }
            self.controller._commit_transition(
                state=state,
                action="audit_decide",
                actor_role="auditor",
                actor_id=auditor_id.strip(),
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"gate_id": gate_id, "submission_rev": submission_rev, "flow_decision": flow_decision},
                skip_projections=_simulate_interrupt_before_projection,
            )
            return resp

    def build_summary(self) -> dict[str, Any]:
        """由权威账本自动生成覆盖与遗留清单（精确区分准备轮、正式事件、替代尝试、原件受阻历史与未走分支，对应 T12）。"""
        state = self.controller.load_state()
        plan = self.controller.load_plan()
        active_branch = state["branch_id"]
        active_sealed = [s for s in state["sealed_attempts"] if s["branch_id"] == active_branch]

        prep_events = [s for s in active_sealed if s.get("event_kind") == "prep"]
        formal_events = [s for s in active_sealed if s.get("event_kind") != "prep"]
        executed_ids = {s["event_id"] for s in active_sealed}
        all_planned_ids = list(plan.get("ordered_event_ids", []))
        uncovered_events = [eid for eid in all_planned_ids if eid not in executed_ids]

        # 核对被审核覆盖的事件与缺审事件
        reviewed_ids: set[str] = set()
        unverified_items: list[str] = []
        for rec in state["receipts"]:
            if rec["branch_id"] == active_branch:
                reviewed_ids.update(rec.get("reviewed_event_ids", []))
            rpath = self.controller.reviews_dir / f"{rec['gate_id']}_{rec['branch_id']}_rev{rec['submission_rev']}.json"
            if rpath.is_file():
                rv = read_json(rpath)
                unverified_items.extend(rv.get("unverified_scope", []))
        unreviewed_executed = sorted(executed_ids - reviewed_ids)

        # 原件历史受阻记录永不因后续更正件关闭而被抹去
        input_history_summary: dict[str, Any] = {}
        historical_blocked_inputs: list[str] = []
        for k, entry in sorted(state["input_ledger"].items()):
            statuses = [h.get("parse_status") for h in entry.get("status_history", [])]
            if "blocked" in statuses:
                historical_blocked_inputs.append(k)
            input_history_summary[k] = {
                "first_seen_step": entry.get("first_seen_step"),
                "raw_sha256": entry.get("raw_sha256"),
                "ever_blocked": "blocked" in statuses,
                "status_history": entry.get("status_history", []),
            }

        summary = {
            "generated_at": utc_now_iso(),
            "run_id": state["run_id"],
            "scenario_id": state["scenario_id"],
            "scenario_version": state["scenario_version"],
            "active_branch_id": active_branch,
            "status": state["status"],
            "isolation_mode": state["isolation_mode"],
            "counts": {
                "planned_total": len(all_planned_ids),
                "prep_executed": len(prep_events),
                "formal_executed": len(formal_events),
                "active_sealed_total": len(active_sealed),
                "replaced_attempts_total": len(state["replaced_attempts"]),
                "receipts_issued": len(state["receipts"]),
                "decisions_recorded": len(state["decisions"]),
                "incidents_recorded": len(state["incidents"]),
                **state["counters"],
            },
            "executed_event_ids": [s["event_id"] for s in active_sealed],
            "uncovered_planned_events": uncovered_events,
            "unreviewed_executed_events": unreviewed_executed,
            "replaced_attempts": state["replaced_attempts"],
            "historical_blocked_inputs": historical_blocked_inputs,
            "input_ledger": input_history_summary,
            "decisions": state["decisions"],
            "receipts": [
                {
                    "gate_id": r["gate_id"],
                    "branch_id": r["branch_id"],
                    "submission_rev": r["submission_rev"],
                    "process_compliance": r["process_compliance"],
                    "sut_result": r["sut_result"],
                    "evidence_sufficiency": r["evidence_sufficiency"],
                    "flow_decision": r["flow_decision"],
                }
                for r in state["receipts"]
            ],
            "unverified_items": sorted(set(unverified_items)),
            "token_usage": None,  # 无可靠宿主统计时留空，绝不编造
        }
        atomic_write_json(self.control_dir / "summary.json", summary)

        md_lines = [
            f"# 推演自动汇总 · {state['run_id']}",
            "",
            f"- 剧本：`{state['scenario_id']}` v{state['scenario_version']} ｜ 有效分支：`{active_branch}` ｜ 状态：`{state['status']}`",
            f"- 隔离声明：`{state['isolation_mode']}`",
            f"- 准备轮：`{len(prep_events)}` ｜ 正式事件：`{len(formal_events)}` ｜ 合计有效封存：`{len(active_sealed)}` ｜ 被替代故障尝试：`{len(state['replaced_attempts'])}`",
            f"- 计数分项：业务修复 `{state['counters']['business_repairs']}` ｜ 环境错误 `{state['counters']['env_errors']}` ｜ 应用超时 `{state['counters']['app_timeouts']}` ｜ 未知副作用 `{state['counters']['unknown_side_effects']}` ｜ 纯换行漂移 `{state['counters']['eol_drifts']}`",
            f"- 历史受阻原件（永久保留记录）：{', '.join(historical_blocked_inputs) if historical_blocked_inputs else '无'}",
            f"- 未走到计划分支：{', '.join(uncovered_events) if uncovered_events else '无'}",
            f"- 尚未审覆盖的已执行事件：{', '.join(unreviewed_executed) if unreviewed_executed else '无'}",
            f"- Token 用量：未知（无可靠宿主统计，留空不编造）",
        ]
        atomic_write_text(self.control_dir / "summary.md", "\n".join(md_lines) + "\n")
        return summary
