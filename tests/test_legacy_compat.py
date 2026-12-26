"""第三层：M0 历史现场只读解释 + 历史三剧本兼容回归 + 工作台解析器单/双后缀兼容验证。

注意：本测试中的历史三剧本兼容模拟严格标注为“程序级流程兼容性验证”，
绝不冒充真实 Agent 推演执行记录，且绝不触碰任何历史现场文件。
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from simlab.adapters.workbench_v1 import WorkbenchV1Adapter
from simlab.auditor import AuditEngine
from simlab.fsm import RunController
from simlab.io_utils import atomic_write_json, atomic_write_text, read_json
from simlab.legacy_bridge import inspect_legacy_rehearsal
from simlab.linter import lint_scenario
from simlab.planner import build_run_plan

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_CONTROL_DIR = REPO_ROOT.parent / "推演总控与审计"


def _init_temp_workbench_git(repo_dir: Path, project_name: str, file_names: list[str]) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "core.autocrlf", "false"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "user.name", "CompatQA"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "user.email", "qa@example.invalid"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "push.default", "nothing"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "remote.origin.pushurl", "disabled://local-simlab"], cwd=str(repo_dir), check=True)
    deliv = repo_dir / "projects" / project_name / "deliverables"
    inbox = repo_dir / "projects" / project_name / "inbox"
    deliv.mkdir(parents=True, exist_ok=True)
    inbox.mkdir(parents=True, exist_ok=True)
    # 满足 B4 强守卫：为隔离临时工作台副本补齐原生工具入口路径（程序级流程兼容夹具）
    for tool_rel in (
        "tools/helpers/init_project.py",
        "tools/document-parser/doc_parser.py",
        "tools/validators/check_deliverable.py",
    ):
        tp = repo_dir / tool_rel
        tp.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tp, "# isolated programmatic compatibility fixture stub\n")
    for fn in file_names:
        atomic_write_text(deliv / fn, f"# {project_name} - {fn}\n\n初始基线\n")
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"[{project_name}] init"], cwd=str(repo_dir), check=True)


class TestLegacyCompatibilityLayer3(unittest.TestCase):
    def test_M0_legacy_readonly_inspector_explains_45_rounds_2_replays_9_receipts(self) -> None:
        if not (LEGACY_CONTROL_DIR / "剧本1" / "配置.json").is_file():
            self.skipTest("当前机器无历史 推演总控与审计 现场目录，跳过只读历史解释核对")
        res = inspect_legacy_rehearsal(LEGACY_CONTROL_DIR)
        self.assertTrue(res["read_only"])
        self.assertEqual(res["totals"]["prep_sealed"], 3)
        self.assertEqual(res["totals"]["formal_sealed"], 42)
        self.assertEqual(res["totals"]["valid_sealed_total"], 45)
        self.assertEqual(res["totals"]["replaced_attempts"], 2)
        self.assertEqual(res["totals"]["receipts_total"], 9)
        self.assertEqual(res["totals"]["receipts_dual_matched"], 9)
        for case in res["cases"]:
            self.assertEqual(case["uncollected_v2_fields"]["random_seed"], "历史未采集")

    def test_workbench_v1_parser_output_resolves_single_double_and_explicit_paths(self) -> None:
        """验证 SL-05 修复：同时兼容旧版 .md.md 双后缀、新版单 .md 及 manifest 显式 output_path。"""
        ad = WorkbenchV1Adapter()
        with tempfile.TemporaryDirectory(prefix="simlab_parser_compat_") as tmp:
            pdir = Path(tmp)
            # 1) 旧版双后缀
            f_double = pdir / "E01-说明.md.md"
            atomic_write_text(f_double, "double")
            self.assertEqual(ad.resolve_parsed_output(pdir, {"relative_path": "E01-说明.md", "sha256": "abcd1234"}), f_double)

            # 2) 新版单后缀
            f_double.unlink()
            f_single = pdir / "E01-说明.md"
            atomic_write_text(f_single, "single")
            self.assertEqual(ad.resolve_parsed_output(pdir, {"relative_path": "E01-说明.md", "sha256": "abcd1234"}), f_single)

            # 3) manifest 显式 output_path 优先
            f_exp = pdir / "custom_out.md"
            atomic_write_text(f_exp, "explicit")
            self.assertEqual(
                ad.resolve_parsed_output(pdir, {"relative_path": "E01-说明.md", "output_path": "custom_out.md"}),
                f_exp,
            )

    def test_workbench_v1_real_tool_integration_in_isolated_temp_copy(self) -> None:
        """若本机存在只读产品工作框架底座，则复制其 tools 到临时隔离目录，实测真实 doc_parser 与 check_deliverable 调用。"""
        base_wb = REPO_ROOT.parent / "产品工作框架-底座"
        vpy = base_wb / ".venv" / "Scripts" / "python.exe"
        if not (base_wb / "tools" / "document-parser" / "doc_parser.py").is_file() or not vpy.is_file():
            self.skipTest("当前机器无只读产品工作框架底座或虚拟环境，跳过真实工作台工具联调")
        import shutil

        ad = WorkbenchV1Adapter()
        with tempfile.TemporaryDirectory(prefix="simlab_real_wb_") as tmp:
            ws = Path(tmp) / "ws"
            shutil.copytree(base_wb / "tools", ws / "tools")
            inbox = ws / "inbox"
            deliv = ws / "deliverables"
            parsed = ws / "parsed"
            out_ev = Path(tmp) / "ev"
            inbox.mkdir(parents=True)
            deliv.mkdir(parents=True)
            atomic_write_text(inbox / "E01-可读说明.md", "# 虚构业务说明\n\n核对项 A。\n")
            atomic_write_text(inbox / "E01-损坏附件.xlsx", "not a valid zip xlsx content")
            atomic_write_text(deliv / "需求说明.md", "# 虚构交付说明\n\n已核对主流程。\n")

            cfg = {"workspace_dir": str(ws), "python_executable": str(vpy), "deliverables_subdir": "deliverables"}
            probe = ad.probe_capabilities(cfg)
            self.assertTrue(probe.available)

            # 1) 真实调用 doc_parser.py：同时解析好件与损坏件，验证 blocked 不会被退出码 0 掩盖且 .md.md 正确解析定位
            p_res = ad.observe(
                workspace_dir=ws,
                output_dir=out_ev / "parse",
                event={"id": "E01"},
                config=cfg,
                request_payload={"mode": "parse", "input_dir": "inbox", "parsed_dir": "parsed"},
            )
            self.assertEqual(p_res["exit_code"], 0)
            self.assertIn("E01-损坏附件.xlsx", p_res["blocked_files"])
            good_entry = next(x for x in p_res["file_statuses"] if x["relative_path"] == "E01-可读说明.md")
            self.assertIsNotNone(good_entry["output_file"])
            self.assertTrue(Path(good_entry["output_file"]).is_file())

            # 2) 真实调用 check_deliverable.py
            v_res = ad.observe(
                workspace_dir=ws,
                output_dir=out_ev / "val",
                event={"id": "E01"},
                config=cfg,
                request_payload={"mode": "validate", "target_dir": "deliverables"},
            )
            self.assertEqual(v_res["outcome"], "passed")
            self.assertTrue(any(ref["type"] == "deliverable_report" for ref in v_res["evidence_refs"]))

    def test_three_migrated_historical_scenarios_programmatic_e2e_compat(self) -> None:
        """在全新隔离临时仓库中对迁移后的三组历史剧本（3 准备轮 + 42 正式事件 + 9 门禁）执行程序级流程兼容验证。"""
        cases = [
            ("workbench_hewei", "禾味经营", 1, 10, 3),
            ("workbench_qingyu", "青屿仓配", 1, 16, 3),
            ("workbench_chengming", "澄明工单", 1, 16, 3),
        ]
        total_prep = 0
        total_formal = 0
        total_gates = 0

        with tempfile.TemporaryDirectory(prefix="simlab_legacy_e2e_") as tmp:
            root = Path(tmp)
            for slug, project, exp_prep, exp_formal, exp_gates in cases:
                sdir = REPO_ROOT / "scenarios" / slug
                lint_res = lint_scenario(sdir)
                self.assertTrue(lint_res["valid"], f"{slug} 静态检查失败：{lint_res['errors']}")

                sc = read_json(sdir / "scenario.json")
                rb = read_json(sdir / "rubric.json")
                # 验证同种子两次规划序列完全可重放
                p1 = build_run_plan(sc, rb, seed=20261223)
                p2 = build_run_plan(sc, rb, seed=20261223)
                self.assertEqual(p1["ordered_event_ids"], p2["ordered_event_ids"])
                self.assertEqual(p1["selected_twists"], p2["selected_twists"])

                # 准备隔离 Git 工作区并执行程序级全链兼容验证
                file_names = sorted(sc["events"][0]["object_policies"].keys())
                ws = root / f"ws_{slug}"
                ctrl_dir = root / f"ctrl_{slug}"
                _init_temp_workbench_git(ws, project, file_names)

                init_res = RunController.init_run(
                    scenario_dir=sdir,
                    control_dir=ctrl_dir,
                    workspace_dir=ws,
                    seed=20261223,
                    run_id=f"compat_{slug}",
                )
                sess = init_res["session_id"]
                ctrl = RunController(ctrl_dir)
                aud = AuditEngine(ctrl_dir, controller=ctrl)

                deliv_dir = ws / "projects" / project / "deliverables"
                inbox_dir = ws / "projects" / project / "inbox"
                reviewed_in_stage: list[str] = []

                while ctrl.load_state()["status"] != "COMPLETED":
                    st = ctrl.load_state()
                    if st["status"] == "READY":
                        o = ctrl.open_step()
                        eid = o["event_id"]
                        ev_def = ctrl.load_plan()["events"][eid]
                        if ev_def["input_mode"] == "new_files":
                            atomic_write_text(inbox_dir / f"{eid}-模拟输入.md", f"# {eid} 兼容测试输入\n")
                        ctrl.lock_plan(
                            scope=f"程序级兼容测试 {eid}",
                            expectation=f"验证 {eid} 流程流转",
                            counterexample="未改动只读文件",
                            session_id=sess,
                        )
                        for fname, pol in ev_def["object_policies"].items():
                            if pol == "must_modify":
                                p = deliv_dir / fname
                                p.write_text(p.read_text(encoding="utf-8") + f"\n- {eid} 更新\n", encoding="utf-8", newline="\n")
                        if ev_def.get("require_git_commit"):
                            subprocess.run(["git", "add", f"projects/{project}"], cwd=str(ws), check=True)
                            subprocess.run(["git", "commit", "-q", "-m", f"[{project}] {eid} 兼容模拟"], cwd=str(ws), check=True)
                        ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": project}, session_id=sess)
                        ctrl.seal_step(summary_text=f"{eid} 程序级流程兼容封存（非真实模型业务运行）", session_id=sess)
                        reviewed_in_stage.append(eid)
                    elif st["status"] == "IN_REVIEW":
                        chk = aud.audit_check()
                        self.assertTrue(chk["mechanical_ok"], chk["issues"])
                        sub = chk["pending_submission"]
                        is_final = sub["gate_id"] == f"G{exp_gates}"
                        verdicts = [
                            {"assertion_id": f"{slug.upper()}-{eid}", "event_id": eid, "verdict": "SATISFIED"}
                            for eid in reviewed_in_stage
                        ]
                        aud.submit_review_and_decide(
                            gate_id=sub["gate_id"],
                            submission_rev=sub["submission_rev"],
                            target_digest=sub["target_digest"],
                            auditor_id="compat_auditor",
                            process_compliance="COMPLIANT",
                            sut_result="SATISFIED",
                            evidence_sufficiency="SUFFICIENT",
                            flow_decision="COMPLETE" if is_final else "APPROVE_CONTINUE",
                            assertion_verdicts=verdicts,
                            rationale=f"程序级流程兼容验证 {slug} {sub['gate_id']} 通过。",
                        )
                        reviewed_in_stage = []
                    else:
                        self.fail(f"意外状态：{st['status']}")

                summ = aud.build_summary()
                self.assertEqual(summ["counts"]["prep_executed"], exp_prep)
                self.assertEqual(summ["counts"]["formal_executed"], exp_formal)
                self.assertEqual(summ["counts"]["receipts_issued"], exp_gates)
                total_prep += summ["counts"]["prep_executed"]
                total_formal += summ["counts"]["formal_executed"]
                total_gates += summ["counts"]["receipts_issued"]

        self.assertEqual(total_prep, 3)
        self.assertEqual(total_formal, 42)
        self.assertEqual(total_gates, 9)


if __name__ == "__main__":
    unittest.main()
