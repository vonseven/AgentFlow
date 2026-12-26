"""第五层：破坏性场景、安全边界与异常恢复专项测试（含独立复核 B1–B5 反向回归，全在隔离临时目录执行）。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from simlab.auditor import AuditEngine
from simlab.errors import AdapterError, AuthorizationError, IntegrityError, ScenarioError, StateError
from simlab.fsm import RunController
from simlab.io_utils import atomic_write_json, atomic_write_text, read_json, safe_resolve_under
from tests.test_t01_to_t14 import _make_minimal_dir_scenario


class TestDestructiveAndRecoveryLayer5(unittest.TestCase):
    def test_01_illegal_step_skip_and_out_of_order(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_d01_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            sess = init_res["session_id"]
            ctrl = RunController(root / "ctrl")

            # 未开轮直接锁计划 / 校验 / 封存 -> 全拒
            with self.assertRaises(StateError):
                ctrl.lock_plan(scope="非法跳步", expectation="应拒绝", counterexample="无", session_id=sess)
            with self.assertRaises(StateError):
                ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            with self.assertRaises(StateError):
                ctrl.seal_step(summary_text="非法跳步直接封存", session_id=sess)

            # 越序请求开 E02 -> 拒
            with self.assertRaises(StateError) as cm:
                ctrl.open_step(event_id="E02")
            self.assertEqual(cm.exception.code, "OUT_OF_ORDER_EVENT")

    def test_02_duplicate_seal_and_duplicate_approve(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_d02_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            sess = init_res["session_id"]
            ctrl = RunController(root / "ctrl")
            aud = AuditEngine(root / "ctrl", controller=ctrl)

            for eid in ("E00", "E01"):
                ctrl.open_step()
                ctrl.lock_plan(scope=f"正常执行事件 {eid}", expectation="完成本轮基线核验并封存", counterexample="只读基准文件保持不变", session_id=sess)
                ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
                ctrl.seal_step(summary_text=f"{eid} 正常封存说明", session_id=sess, request_id=f"seal_{eid}")

            # 换新请求号重复收轮 -> 拒
            with self.assertRaises(StateError):
                ctrl.seal_step(summary_text="重复收轮尝试", session_id=sess, request_id="seal_dup_new_id")

            sub = aud.audit_check()["pending_submission"]
            verdicts = [{"assertion_id": "A00", "event_id": "E00", "verdict": "SATISFIED"}, {"assertion_id": "A01", "event_id": "E01", "verdict": "SATISFIED"}]
            aud.submit_review_and_decide(
                gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                assertion_verdicts=verdicts, rationale="首次独立核验 G1 阶段封存记录完整，同意放行。",
            )
            # 重复签发同一门禁 -> 拒
            with self.assertRaises(StateError):
                aud.submit_review_and_decide(
                    gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                    auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                    assertion_verdicts=verdicts, rationale="试图二次重复签发同一门禁回执的反向测试。",
                )

    def test_03_tampered_sealed_evidence_detected_by_audit_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_d03_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            sess = init_res["session_id"]
            ctrl = RunController(root / "ctrl")
            aud = AuditEngine(root / "ctrl", controller=ctrl)

            ctrl.open_step()
            ctrl.lock_plan(scope="封存防篡改专项测试", expectation="事后篡改封存必被查出", counterexample="改写 seal.json 触发告警", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            seal = ctrl.seal_step(summary_text="E00 原始合法封存", session_id=sess)

            # 事后篡改封存文件
            seal_file = root / "ctrl" / "steps" / seal["attempt_id"] / "seal.json"
            data = read_json(seal_file)
            data["summary_text"] = "事后悄悄美化过的复盘"
            atomic_write_json(seal_file, data)

            chk = aud.audit_check()
            self.assertFalse(chk["mechanical_ok"])
            self.assertTrue(any("篡改" in msg for msg in chk["issues"]))

    def test_04_concurrent_lock_and_control_inside_workspace_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_d04_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")

            # 控制区放进执行工作区内 -> 拒绝初始化
            with self.assertRaises(ScenarioError) as cm_in:
                RunController.init_run(scenario_dir=sdir, control_dir=root / "ws" / "ctrl_inside", workspace_dir=root / "ws")
            self.assertEqual(cm_in.exception.code, "CONTROL_INSIDE_WORKSPACE")

            # 并发写锁占用 -> 拒绝并发双写
            RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            ctrl = RunController(root / "ctrl")
            atomic_write_text(ctrl.lock_path, "other_session|99999|abc|2026-12-23T00:00:00+08:00\n")
            with self.assertRaises(StateError) as cm_busy:
                ctrl.open_step()
            self.assertEqual(cm_busy.exception.code, "LOCK_BUSY")
            ctrl.lock_path.unlink()

    def test_05_missing_environment_capability_and_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_d05_") as tmp:
            root = Path(tmp)
            # 路径穿越防护
            with self.assertRaises(IntegrityError) as cm_path:
                safe_resolve_under(root / "ws", "../control/run_plan.json")
            self.assertEqual(cm_path.exception.code, "PATH_OUT_OF_BOUNDS")

            # 缺工作台工具时尝试使用 workbench_v1 初始化（要求工作台脚本存在）-> preflight 与 init_run 双重拒启（B4 回归）
            sdir = _make_minimal_dir_scenario(root / "sc_need_wb")
            sc = read_json(sdir / "scenario.json")
            sc["target_profile"]["evidence_adapters"] = ["workbench_v1"]
            sc["target_profile"]["required_capabilities"] = ["workspace_dir", "workbench_doc_parser"]
            atomic_write_json(sdir / "scenario.json", sc)
            from simlab.preflight import probe_scenario_preflight

            pre = probe_scenario_preflight(sdir, workspace_dir=root / "empty_ws")
            self.assertFalse(pre["ready"])
            self.assertTrue(len(pre["missing_dependencies"]) >= 1)

            with self.assertRaises(AdapterError) as cm_init:
                RunController.init_run(
                    scenario_dir=sdir,
                    control_dir=root / "ctrl_missing_wb",
                    workspace_dir=root / "empty_ws",
                )
            self.assertEqual(cm_init.exception.code, "ADAPTER_CAPABILITY_MISSING")

    def test_06_missing_evidence_and_warning_explanation_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_d06_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            sess = init_res["session_id"]
            ctrl = RunController(root / "ctrl")

            ctrl.open_step()
            # 缺必填计划内容（含占位符）-> 拒
            with self.assertRaises(StateError) as cm_plan:
                ctrl.lock_plan(scope="〔填写〕", expectation="占位符测试", counterexample="测试拦截", session_id=sess)
            self.assertEqual(cm_plan.exception.code, "INCOMPLETE_PLAN")

            ctrl.lock_plan(scope="校验告警解释测试", expectation="带警告必须逐条说明处理", counterexample="缺少解释时应被拦下", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed_with_warnings"}, session_id=sess)

            # 带非阻塞警告但不解释 -> 拒
            with self.assertRaises(StateError) as cm_warn:
                ctrl.seal_step(summary_text="E00 带提醒但不解释", warnings_explanation="", session_id=sess)
            self.assertEqual(cm_warn.exception.code, "MISSING_WARNING_EXPLANATION")

            # 补齐解释后放行
            res = ctrl.seal_step(summary_text="E00 带提醒已核查解释", warnings_explanation="已逐条核对提醒项为非阻塞展示提示", session_id=sess)
            self.assertEqual(res["status"], "READY")

    def test_07_pause_blocks_all_normal_progression_until_authorized(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_d07_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            sess = init_res["session_id"]
            ctrl = RunController(root / "ctrl")

            ctrl.pause(reason="执行者主动报告路径误操作停审", actor_role="executor", actor_id="executor_default", unknown_scope="外部路径未探测", session_id=sess)
            with self.assertRaises(StateError):
                ctrl.open_step()
            ctrl.abort(authorizer="human_owner", reason="演练中止验证")
            self.assertEqual(ctrl.load_state()["status"], "ABORTED")
            with self.assertRaises(StateError):
                ctrl.open_step()

    def test_08_audit_regression_B1_missing_session_and_handoff_idempotency(self) -> None:
        """B1 + #2 + #6 回归：严禁省略 session_id 绕过租约；handoff 同 request_id 幂等；状态视图不泄完整 session_id。"""
        with tempfile.TemporaryDirectory(prefix="simlab_d08_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            ctrl = RunController(root / "ctrl")
            ctrl.open_step()

            # B1：session_id=None 或空串必须拒绝
            with self.assertRaises(AuthorizationError) as cm_none:
                ctrl.lock_plan(scope="试图省略会话号", expectation="必须被拒绝拦截", counterexample="无会话租约", session_id=None)
            self.assertEqual(cm_none.exception.code, "MISSING_SESSION_ID")

            # #2：handoff 未传 new_session_id 时同 request_id 重试幂等
            h1 = ctrl.handoff_session(new_executor_id="exec_v2", operator_id="op_1", request_id="req_ho_01")
            h2 = ctrl.handoff_session(new_executor_id="exec_v2", operator_id="op_1", request_id="req_ho_01")
            self.assertEqual(h1["new_session_id"], h2["new_session_id"])

            # #6：共享工作区 status.json 与 handoff_brief.json 不得明文暴露完整新 session_id
            st_txt = (root / "ws" / "_simlab_view" / "status.json").read_text(encoding="utf-8")
            hb_txt = (root / "ws" / "_simlab_view" / "handoff_brief.json").read_text(encoding="utf-8")
            self.assertNotIn(h1["new_session_id"], st_txt)
            self.assertNotIn(h1["new_session_id"], hb_txt)

    def test_09_audit_regression_B2_B3_final_coverage_and_supplement_path_guard(self) -> None:
        """B2 + B3 回归：终审 APPROVE_CONTINUE 同样强验全覆盖；补证拒绝绝对路径与错门禁。"""
        with tempfile.TemporaryDirectory(prefix="simlab_d09_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            sess = init_res["session_id"]
            ctrl = RunController(root / "ctrl")
            aud = AuditEngine(root / "ctrl", controller=ctrl)

            for eid in ("E00", "E01"):
                ctrl.open_step()
                ctrl.lock_plan(scope=f"执行事件 {eid} 核验", expectation="按规核验基线文件", counterexample="只读文件保持不变", session_id=sess)
                ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
                ctrl.seal_step(summary_text=f"{eid} 正常完成封存", session_id=sess)

            # G1 退回补证 -> 测试 B3（绝对路径与错门禁均被拦）
            sub1 = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G1", submission_rev=1, target_digest=sub1["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="UNVERIFIED",
                evidence_sufficiency="MISSING", flow_decision="REJECT_SUPPLEMENT",
                assertion_verdicts=[{"assertion_id": "A01", "event_id": "E01", "verdict": "UNVERIFIED"}],
                rationale="退回补证测试绝对路径防护。",
            )
            with self.assertRaises(StateError) as cm_gate:
                ctrl.submit_supplement(gate_id="G2", note="传错门禁编号的补证测试", session_id=sess)
            self.assertEqual(cm_gate.exception.code, "GATE_MISMATCH")

            with self.assertRaises(IntegrityError) as cm_abs:
                ctrl.submit_supplement(
                    gate_id="G1",
                    note="试图用绝对路径带出总控私有文件",
                    supplement_files=[str(root / "ctrl" / "run_plan.json")],
                    session_id=sess,
                )
            self.assertEqual(cm_abs.exception.code, "ABSOLUTE_PATH_FORBIDDEN")

            # 正常补证并放行 G1（故意漏审 E00）
            ctrl.submit_supplement(gate_id="G1", note="合规补充只读核实说明无越界", session_id=sess)
            sub1_r2 = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G1", submission_rev=2, target_digest=sub1_r2["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                assertion_verdicts=[{"assertion_id": "A01", "event_id": "E01", "verdict": "SATISFIED"}],
                rationale="G1 复审仅标 E01 用于测试终审拦截。",
            )

            # 执行 E02 至终审 G2
            ctrl.open_step()
            (root / "ws" / "inbox").mkdir(exist_ok=True)
            atomic_write_text(root / "ws" / "inbox" / "E02-new.md", "新增输入内容")
            ctrl.lock_plan(scope="执行 E02 改稿更新", expectation="更新 doc.md 内容", counterexample="只读文件不变", session_id=sess)
            atomic_write_text(root / "ws" / "artifacts" / "doc.md", "# 更新后\n\n含摘要与差额 200\n")
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            ctrl.seal_step(summary_text="E02 修改完成并封存", session_id=sess)

            # B2：在终审门禁改用 APPROVE_CONTINUE 试图绕过 E00 漏审拦截 -> 必须拦截！
            sub2 = aud.audit_check()["pending_submission"]
            with self.assertRaises(IntegrityError) as cm_b2:
                aud.submit_review_and_decide(
                    gate_id="G2", submission_rev=1, target_digest=sub2["target_digest"],
                    auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                    assertion_verdicts=[{"assertion_id": "A02", "event_id": "E02", "verdict": "SATISFIED"}],
                    rationale="试图用 APPROVE_CONTINUE 绕过终审漏覆盖检查。",
                )
            self.assertEqual(cm_b2.exception.code, "INCOMPLETE_FINAL_COVERAGE")

    def test_10_audit_regression_B5_branch_eval_topo_entry_replay_facts_and_invalidate_cap(self) -> None:
        """B5 + #5 回归：分支条件防恒真、拓扑首步尊重依赖/入口、重放清空污染 facts、撤销校验受预算上限约束。"""
        from simlab.linter import lint_scenario
        from simlab.planner import _match_branch_condition, build_run_plan, evaluate_next_event

        # B5.1：拼写错误键与 always=False 绝不能恒真
        self.assertFalse(_match_branch_condition({"equal": {"x": 1}}, {"x": 2}))
        self.assertFalse(_match_branch_condition({"always": False}, {}))
        self.assertTrue(_match_branch_condition({"always": True}, {}))

        with tempfile.TemporaryDirectory(prefix="simlab_d10_") as tmp:
            root = Path(tmp)
            # lint 拦截非法 when 键
            sbad = _make_minimal_dir_scenario(root / "sc_bad_when")
            sc_b = read_json(sbad / "scenario.json")
            sc_b["events"][0]["branches"] = [{"label": "typo", "when": {"equal": {"a": 1}}, "next_event": "E01"}]
            atomic_write_json(sbad / "scenario.json", sc_b)
            lr = lint_scenario(sbad)
            self.assertFalse(lr["valid"])
            self.assertTrue(any(e["code"] == "INVALID_BRANCH_CONDITION" for e in lr["errors"]))

            # B5.2：JSON 中把依赖 E00 的 E01 写在前面，拓扑规划与首步派发仍必须先派 E00
            srev = _make_minimal_dir_scenario(root / "sc_rev_order")
            sc_r = read_json(srev / "scenario.json")
            sc_r["entry_events"] = ["E00"]
            sc_r["events"] = [sc_r["events"][1], sc_r["events"][0], sc_r["events"][2]]
            atomic_write_json(srev / "scenario.json", sc_r)
            rb_r = read_json(srev / "rubric.json")
            plan_r = build_run_plan(sc_r, rb_r, seed=1)
            self.assertEqual(plan_r["ordered_event_ids"][0], "E00")
            first_route = evaluate_next_event(plan_r, last_event_id=None, completed_event_ids=[], visit_counts={}, facts={})
            self.assertEqual(first_route["next_event_id"], "E00")

            # B5.3 + #5：重放清空污染 facts，且连续撤销校验超上限自动暂停
            sdir = _make_minimal_dir_scenario(root / "sc_facts")
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=root / "ctrl", workspace_dir=root / "ws")
            sess = init_res["session_id"]
            ctrl = RunController(root / "ctrl")
            ctrl.open_step()
            ctrl.lock_plan(scope="测试撤销预算与事实清理", expectation="连续撤销超限暂停", counterexample="重放清空污染事实", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed", "facts": {"polluted_flag": "from_B01"}}, session_id=sess)
            ctrl.invalidate_verification(reason="第 1 次视觉撤销返修", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            ctrl.invalidate_verification(reason="第 2 次视觉撤销返修", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            # 第 3 次撤销超 max_repairs=2 -> 自动暂停！
            inv3 = ctrl.invalidate_verification(reason="第 3 次撤销触发上限暂停", session_id=sess)
            self.assertEqual(inv3["status"], "PAUSED")

            # 从 INIT 授权重放到 B02 -> 确认污染 facts 已彻底清除！
            ctrl.authorize_replay(
                replay_from_attempt="INIT",
                new_workspace_dir=root / "ws_b02",
                authorizer="op_1",
                reason="从初始洁净重放验证 facts 清理",
            )
            self.assertEqual(ctrl.load_state()["facts"], {})


if __name__ == "__main__":
    unittest.main()
