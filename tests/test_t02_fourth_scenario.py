"""第四层（T02）：冻结核心与适配器后的全新第四剧本通用性验收。

验证严格满足：
1. 全新业务领域（发布前服务健康巡检与异常分诊），完全不同于历史三剧本与 §8.2 订单查询样例；
2. 不依赖产品工作框架底座、不依赖 Office、不要求 Git 提交；
3. 不同事件数（4 事件）与不同门禁（2 门禁 G_TRIAGE / G_CLOSE）；
4. 实测正常路径 + 动态异常分支（H02 捕获灰度降级 -> 经 G_TRIAGE 限范围放行 -> 自动路由到 H03_INCIDENT 移动 375px 应急核查 -> H04 恢复态收口 -> G_CLOSE 终审汇总）；
5. 验收前后逐文件比对 simlab/ 全部 21 个核心与适配器文件 SHA-256，证明零改动核心代码！
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from simlab.auditor import AuditEngine
from simlab.fsm import RunController
from simlab.linter import lint_scenario, publish_scenario

REPO_ROOT = Path(__file__).resolve().parents[1]
FROZEN_CORE_OVERALL_SHA256 = "7d4097ef09072f124eb34959ef38dcaab826a9cb0bf0c9cce712c4bf191b6c27"


def compute_simlab_tree_digest() -> tuple[int, str, dict[str, str]]:
    simlab_dir = REPO_ROOT / "simlab"
    manifest: dict[str, str] = {}
    for p in sorted(simlab_dir.rglob("*.py")):
        rel = p.relative_to(REPO_ROOT).as_posix()
        manifest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    overall = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    return len(manifest), overall, manifest


class TestT02FourthScenarioUniversality(unittest.TestCase):
    def test_T02_fourth_scenario_full_lifecycle_with_zero_core_changes(self) -> None:
        # 1. 测试前核验核心与适配器已被冻结
        count_before, digest_before, manifest_before = compute_simlab_tree_digest()
        self.assertEqual(count_before, 23)
        self.assertEqual(
            digest_before,
            FROZEN_CORE_OVERALL_SHA256,
            "核心代码指纹与冻结基准不符，违反 T02 冻结前提！",
        )

        sdir = REPO_ROOT / "scenarios" / "release_health_triage"
        lint_res = lint_scenario(sdir)
        self.assertTrue(lint_res["valid"], lint_res["errors"])

        with tempfile.TemporaryDirectory(prefix="simlab_t02_4th_") as tmp:
            root = Path(tmp)
            # 在临时目录复制剧本包测试 publish，不污染仓库目录
            import shutil

            sc_copy = root / "release_health_triage"
            shutil.copytree(sdir, sc_copy)
            pub = publish_scenario(sc_copy, publisher="independent_author")
            self.assertEqual(pub["scenario_id"], "release_health_triage")

            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(
                scenario_dir=sc_copy,
                control_dir=ctrl_dir,
                workspace_dir=ws_dir,
                run_id="run_t02_fourth_scenario",
                executor_id="exec_agent_v2",
            )
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)
            html_uri = (ws_dir / "fixtures" / "service_health.html").resolve().as_uri()

            # 确认完全无 .git 目录、无工作台、无 Office 文件
            self.assertFalse((ws_dir / ".git").exists())

            # H01：正常路径（桌面 1440px 巡检 5 个服务）
            o1 = ctrl.open_step(event_id="H01")
            self.assertEqual(o1["event_id"], "H01")
            ctrl.lock_plan(scope="H01 桌面基线服务健康巡检", expectation="5 个服务实例均可见且无报错", counterexample="零写请求且零控制台报错", session_id=sess)
            v1 = ctrl.verify_step(
                evidence_adapter="web_readonly",
                observe_payload={
                    "platform": "desktop_web",
                    "target_url": html_uri,
                    "expected_items": ["SVC-AUTH", "SVC-PAY", "SVC-SEARCH", "SVC-NOTIFY", "SVC-REPORT"],
                },
                session_id=sess,
            )
            self.assertEqual(v1["outcome"], "passed")
            ctrl.seal_step(summary_text="H01 桌面基线巡检 5 项服务全部健康可见", session_id=sess)

            # H02：灰度异常分支（期望 0 异常，但实测在 ?env=canary_degraded 捕获 SVC-PAY 降级！）
            o2 = ctrl.open_step(event_id="H02")
            self.assertEqual(o2["event_id"], "H02")
            ctrl.lock_plan(scope="H02 灰度通道异常筛选巡检", expectation="理想为 0 异常，若检出异常如实封存交审", counterexample="降级态命中 SVC-PAY 不得隐瞒", session_id=sess)
            v2 = ctrl.verify_step(
                evidence_adapter="web_readonly",
                observe_payload={
                    "platform": "desktop_web",
                    "target_url": html_uri + "?env=canary_degraded",
                    "expected_items": [],  # 理想发布前应 0 异常，实际返回 ['SVC-PAY'] -> 有效产品缺陷发现！
                },
                session_id=sess,
            )
            self.assertEqual(v2["outcome"], "business_failed")
            self.assertEqual(v2["status"], "AWAITING_SEAL")
            s2 = ctrl.seal_step(summary_text="H02 捕获灰度降级有效缺陷：SVC-PAY 处于异常状态，提交分诊审核", session_id=sess)
            self.assertEqual(s2["status"], "IN_REVIEW")
            self.assertEqual(s2["pending_gate_id"], "G_TRIAGE")

            # Gate 1 (G_TRIAGE)：独立审核判定过程合规、被测对象不满足、证据充分 -> 限范围放行进入异常分支
            chk1 = aud.audit_check()
            self.assertTrue(chk1["mechanical_ok"], chk1["issues"])
            sub1 = chk1["pending_submission"]
            dec1 = aud.submit_review_and_decide(
                gate_id="G_TRIAGE",
                submission_rev=sub1["submission_rev"],
                target_digest=sub1["target_digest"],
                auditor_id="aud_release_qa",
                process_compliance="COMPLIANT",
                sut_result="UNSATISFIED",
                evidence_sufficiency="SUFFICIENT",
                flow_decision="APPROVE_SCOPED",
                assertion_verdicts=[
                    {"assertion_id": "RHT-H01", "event_id": "H01", "verdict": "SATISFIED"},
                    {"assertion_id": "RHT-H02", "event_id": "H02", "verdict": "UNSATISFIED"},
                ],
                rationale="独立核验 H01 正常，H02 准确捕获灰度通道 SVC-PAY 降级，批准限范围进入异常分支复核移动端告警。",
                executor_guidance="继续执行异常分诊后续核查，勿跳过空态检查。",
                unverified_scope=["真机移动浏览器触摸", "服务端零写入审计"],
            )
            self.assertEqual(dec1["status"], "READY")

            # 自动分支路由验证：因 H02_outcome == "business_failed"，下一张卡自动路由至 H03_INCIDENT！
            o3 = ctrl.open_step()
            self.assertEqual(o3["event_id"], "H03_INCIDENT")
            ctrl.lock_plan(scope="H03 移动 375px 告警与空筛选核验", expectation="告警横幅可见且搜索无结果提示清晰无溢出", counterexample="375px 不得横向溢出", session_id=sess)
            v3 = ctrl.verify_step(
                evidence_adapter="web_readonly",
                observe_payload={
                    "platform": "mobile_h5",
                    "target_url": html_uri + "?env=canary_degraded",
                    "expected_items": [],
                },
                session_id=sess,
            )
            self.assertEqual(v3["outcome"], "passed")
            ctrl.seal_step(summary_text="H03 移动端 375px 告警横幅可见且空态提示正常无溢出", session_id=sess)

            # H04：恢复态华东集群收口核验
            o4 = ctrl.open_step(event_id="H04")
            self.assertEqual(o4["event_id"], "H04")
            ctrl.lock_plan(scope="H04 恢复态华东集群收口巡检", expectation="华东健康实例精确返回 3 个服务", counterexample="缺失或混入华南实例须判失败", session_id=sess)
            v4 = ctrl.verify_step(
                evidence_adapter="web_readonly",
                observe_payload={
                    "platform": "desktop_web",
                    "target_url": html_uri,
                    "expected_items": ["SVC-AUTH", "SVC-PAY", "SVC-REPORT"],
                },
                session_id=sess,
            )
            self.assertEqual(v4["outcome"], "passed")
            s4 = ctrl.seal_step(summary_text="H04 华东 3 个健康服务精确恢复，提交终审", session_id=sess)
            self.assertEqual(s4["status"], "IN_REVIEW")
            self.assertEqual(s4["pending_gate_id"], "G_CLOSE")

            # Gate 2 (G_CLOSE)：终审放行 + 自动汇总
            chk2 = aud.audit_check()
            self.assertTrue(chk2["mechanical_ok"], chk2["issues"])
            sub2 = chk2["pending_submission"]
            dec2 = aud.submit_review_and_decide(
                gate_id="G_CLOSE",
                submission_rev=sub2["submission_rev"],
                target_digest=sub2["target_digest"],
                auditor_id="aud_release_qa",
                process_compliance="COMPLIANT",
                sut_result="PARTIAL",
                evidence_sufficiency="SUFFICIENT",
                flow_decision="COMPLETE",
                assertion_verdicts=[
                    {"assertion_id": "RHT-H03", "event_id": "H03_INCIDENT", "verdict": "SATISFIED"},
                    {"assertion_id": "RHT-H04", "event_id": "H04", "verdict": "SATISFIED"},
                ],
                rationale="全链路 H01/H02/H03_INCIDENT/H04 已完整覆盖，灰度异常已留证分诊，恢复态通过。",
                unverified_scope=["真机移动浏览器触摸", "服务端零写入审计"],
            )
            self.assertEqual(dec2["status"], "COMPLETED")

            summ = aud.build_summary()
            self.assertEqual(summ["counts"]["formal_executed"], 4)
            self.assertEqual(summ["counts"]["receipts_issued"], 2)
            self.assertEqual(summ["executed_event_ids"], ["H01", "H02", "H03_INCIDENT", "H04"])
            self.assertEqual(summ["unreviewed_executed_events"], [])

        # 2. 测试后复核核心与适配器全部 21 文件指纹零变化！
        count_after, digest_after, manifest_after = compute_simlab_tree_digest()
        self.assertEqual(count_after, count_before)
        self.assertEqual(manifest_after, manifest_before)
        self.assertEqual(digest_after, FROZEN_CORE_OVERALL_SHA256)

    def test_T02_post_refreeze_unseen_config_audit_scenario_zero_core_changes(self) -> None:
        """在 B1–B5 修复后重新冻结核心，以全新未见剧本 policy_config_audit（无 Git/无 Office/无浏览器）再证零改核心。"""
        count_before, digest_before, manifest_before = compute_simlab_tree_digest()
        self.assertEqual(count_before, 23)
        self.assertEqual(digest_before, FROZEN_CORE_OVERALL_SHA256)

        sdir = REPO_ROOT / "scenarios" / "policy_config_audit"
        lint_res = lint_scenario(sdir)
        self.assertTrue(lint_res["valid"], lint_res["errors"])

        with tempfile.TemporaryDirectory(prefix="simlab_t02_5th_") as tmp:
            import shutil
            from simlab.io_utils import atomic_write_json, read_json

            root = Path(tmp)
            sc_copy = root / "policy_config_audit"
            shutil.copytree(sdir, sc_copy)
            publish_scenario(sc_copy, publisher="independent_author_2")

            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(
                scenario_dir=sc_copy,
                control_dir=ctrl_dir,
                workspace_dir=ws_dir,
                run_id="run_t02_unseen_config_audit",
                executor_id="exec_sec_bot",
            )
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)
            self.assertFalse((ws_dir / ".git").exists())

            # P01：只读扫描，真实检出 tls_min_version=1.0 与 allow_anonymous_admin=true 违规
            o1 = ctrl.open_step(event_id="P01")
            self.assertEqual(o1["event_id"], "P01")
            ctrl.lock_plan(scope="只读扫描网关策略合规性", expectation="如实上报不合规项且不改动原配置", counterexample="只读基准保持零变化", session_id=sess)
            pol = read_json(ws_dir / "configs" / "gateway_policy.json")
            compliant_p01 = (pol["tls_min_version"] >= "1.2") and (pol["allow_anonymous_admin"] is False)
            self.assertFalse(compliant_p01)
            v1 = ctrl.verify_step(
                manual_observation={"outcome": "business_failed", "target_id": "gateway_policy.json", "facts": {"tls": pol["tls_min_version"]}},
                session_id=sess,
            )
            self.assertEqual(v1["status"], "AWAITING_SEAL")
            s1 = ctrl.seal_step(summary_text="P01 检出两项安全违规，保持只读并送审分诊", session_id=sess)
            self.assertEqual(s1["pending_gate_id"], "G_AUDIT")

            # G_AUDIT：独立审核批准进入修复分支
            sub1 = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G_AUDIT", submission_rev=1, target_digest=sub1["target_digest"],
                auditor_id="aud_sec_lead", process_compliance="COMPLIANT", sut_result="UNSATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_SCOPED",
                assertion_verdicts=[{"assertion_id": "PCA-P01", "event_id": "P01", "verdict": "UNSATISFIED"}],
                rationale="初扫准确检出两项安全违规，批准进入整改分支。",
            )

            # 自动分支路由到 P02_REMEDIATE
            o2 = ctrl.open_step()
            self.assertEqual(o2["event_id"], "P02_REMEDIATE")
            ctrl.lock_plan(scope="按安全基线整改网关策略", expectation="升级 TLS 至 1.3 并关闭匿名管理", counterexample="baseline_rules.md 严禁触碰", session_id=sess)
            pol["tls_min_version"] = "1.3"
            pol["allow_anonymous_admin"] = False
            atomic_write_json(ws_dir / "configs" / "gateway_policy.json", pol)
            ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "gateway_policy.json"}, session_id=sess)
            ctrl.seal_step(summary_text="P02 完成网关策略安全整改，只读基线未触碰", session_id=sess)

            # P03：整改后只读复核收口
            o3 = ctrl.open_step(event_id="P03")
            self.assertEqual(o3["event_id"], "P03")
            ctrl.lock_plan(scope="整改后终态只读复核", expectation="全部合规项达标且零字节改动", counterexample="不产生额外修改", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "gateway_policy.json"}, session_id=sess)
            s3 = ctrl.seal_step(summary_text="P03 终态只读复核全部合规，提交终审", session_id=sess)
            self.assertEqual(s3["pending_gate_id"], "G_SIGN")

            # G_SIGN：终审放行 + 自动汇总
            sub2 = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G_SIGN", submission_rev=1, target_digest=sub2["target_digest"],
                auditor_id="aud_sec_lead", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="COMPLETE",
                assertion_verdicts=[
                    {"assertion_id": "PCA-P02", "event_id": "P02_REMEDIATE", "verdict": "SATISFIED"},
                    {"assertion_id": "PCA-P03", "event_id": "P03", "verdict": "SATISFIED"},
                ],
                rationale="全链路 P01→P02_REMEDIATE→P03 已完整核验，安全策略达标，准予收口。",
            )
            summ = aud.build_summary()
            self.assertEqual(summ["executed_event_ids"], ["P01", "P02_REMEDIATE", "P03"])
            self.assertEqual(summ["unreviewed_executed_events"], [])

        count_after, digest_after, manifest_after = compute_simlab_tree_digest()
        self.assertEqual(count_after, count_before)
        self.assertEqual(manifest_after, manifest_before)
        self.assertEqual(digest_after, FROZEN_CORE_OVERALL_SHA256)


if __name__ == "__main__":
    unittest.main()
