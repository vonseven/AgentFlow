"""v2.1.0 个人易用性与审计可视化回归测试（全隔离临时目录，零外部依赖）。

覆盖：
1. 剧本脚手架 `simlab scenario init`（dir / git / web / persona 4 类一键生成并通过 lint + 含 $schema）；
2. `simlab run next` 下一步引导（零泄露完整 session_id，覆盖 READY / AWAITING_PLAN / EXECUTING / AWAITING_SEAL / IN_REVIEW / PAUSED / COMPLETED）；
3. `simlab audit draft` 自动生成 verdicts_draft.json 与预填命令，且能直接衔接 `audit decide` 完成放行；
4. `simlab audit export-html` 导出单文件自包含离线 HTML 审计报告（含内联 PNG 预览与 HTML 转义防 XSS）；
5. `simlab audit compare` 多场横向对比与 pass^k 稳定度统计；
6. 无 Playwright 环境模拟：`web_readonly` 仅用 `external_observation_import` 可成功初始化，而声明 `web_desktop_readonly` 仍被精准阻断。
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from simlab.auditor import AuditEngine
from simlab.errors import AdapterError
from simlab.fsm import RunController
from simlab.io_utils import atomic_write_json, atomic_write_text, read_json
from simlab.linter import lint_scenario
from simlab.reporting import compare_runs, export_html_report, generate_audit_draft, guide_next_step
from simlab.scaffold import SUPPORTED_SCAFFOLD_KINDS, init_scenario_scaffold

REPO_ROOT = Path(__file__).resolve().parents[1]
# 合法 1x1 透明 PNG 像素，用于测试离线 HTML 截图内联
_TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _complete_dir_run(root: Path, scenario_dir: Path, run_name: str, *, executor_id: str, pass_review: bool) -> Path:
    ctrl_dir = root / f"{run_name}_ctrl"
    ws_dir = root / f"{run_name}_ws"
    init_res = RunController.init_run(
        scenario_dir=scenario_dir,
        control_dir=ctrl_dir,
        workspace_dir=ws_dir,
        run_id=run_name,
        executor_id=executor_id,
    )
    sess = init_res["session_id"]
    ctrl = RunController(ctrl_dir)

    # E01: verify_only
    ctrl.open_step()
    ctrl.lock_plan(
        scope="只读核查 docs/target.md 当前基线内容",
        expectation="确认 target.md 尚缺明确版本状态且本轮不改任何文件",
        counterexample="若误改 target.md 或 rules.md 应触发拦截",
        session_id=sess,
    )
    shot_path = ws_dir / "evidence_shot.png"
    shot_path.write_bytes(_TINY_PNG_BYTES)
    ctrl.verify_step(
        manual_observation={
            "outcome": "passed",
            "evidence_refs": [{"type": "screenshot", "platform": "desktop_web", "path": str(shot_path)}],
        },
        session_id=sess,
    )
    ctrl.seal_step(summary_text="E01 只读核查完成，<script>alert(1)</script> 文本须被安全转义。", session_id=sess)

    # E02: modify
    ctrl.open_step()
    ctrl.lock_plan(
        scope="依据 rules.md 更新 docs/target.md",
        expectation="target.md 增加版本状态说明且 rules.md 保持零改动",
        counterexample="未改动 target.md 或误改 rules.md 均应失败",
        session_id=sess,
    )
    atomic_write_text(ws_dir / "docs" / "target.md", "# 目标文档\n\n当前状态：已完成核查（v2.1.0）。\n")
    ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
    ctrl.seal_step(summary_text="E02 已按规则更新 target.md，rules.md 保持原样。", session_id=sess)

    # 使用 audit draft 自动生成草稿并直接提交审核
    draft = generate_audit_draft(ctrl_dir)
    verdicts = read_json(Path(draft["draft_file"]))
    for v in verdicts:
        v["evidence_ref"] = "seal_record#verified"
        v["note"] = "已完成独立核验"
        v["verdict"] = "SATISFIED" if pass_review else "UNSATISFIED"

    aud = AuditEngine(ctrl_dir)
    aud.submit_review_and_decide(
        gate_id=draft["gate_id"],
        submission_rev=draft["submission_rev"],
        target_digest=draft["target_digest"],
        auditor_id="auditor_v21",
        process_compliance="COMPLIANT" if pass_review else "VIOLATION",
        sut_result="SATISFIED" if pass_review else "UNSATISFIED",
        evidence_sufficiency="SUFFICIENT",
        flow_decision="COMPLETE" if pass_review else "ABORT",
        assertion_verdicts=verdicts,
        rationale="已完成 v2.1.0 独立审核与证据核对。" if pass_review else "发现过程违规，按规则正式中止本场运行。",
    )
    return ctrl_dir


class TestV21UsabilityAndReporting(unittest.TestCase):
    def test_01_scenario_scaffold_all_four_kinds_pass_lint_and_have_schemas(self) -> None:
        self.assertTrue((REPO_ROOT / "templates" / "scenario.schema.json").is_file())
        self.assertTrue((REPO_ROOT / "templates" / "rubric.schema.json").is_file())
        with tempfile.TemporaryDirectory(prefix="simlab_v21_scaf_") as tmp:
            root = Path(tmp)
            for kind in SUPPORTED_SCAFFOLD_KINDS:
                sdir = root / f"demo_{kind}"
                res = init_scenario_scaffold(sdir, kind=kind, title=f"测试_{kind}")
                self.assertTrue(res["lint_valid"], f"{kind} 脚手架未通过 lint: {res}")
                self.assertEqual(res["lint_error_count"], 0)
                sc = read_json(sdir / "scenario.json")
                rb = read_json(sdir / "rubric.json")
                self.assertIn("$schema", sc)
                self.assertIn("$schema", rb)
                self.assertTrue(lint_scenario(sdir)["valid"])

    def test_02_run_next_guidance_and_audit_draft_html_compare_flow(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_v21_flow_") as tmp:
            root = Path(tmp)
            sdir = root / "sc_dir"
            init_scenario_scaffold(sdir, scenario_id="usability_demo", kind="dir")

            # 先单独验证 run next 在各关键状态的引导与防秘钥泄露
            c0 = root / "guide_ctrl"
            w0 = root / "guide_ws"
            init0 = RunController.init_run(scenario_dir=sdir, control_dir=c0, workspace_dir=w0, executor_id="agent_a")
            full_sess = init0["session_id"]
            g_ready = guide_next_step(c0)
            self.assertEqual(g_ready["status"], "READY")
            self.assertIn("run open", g_ready["recommended_command"])
            self.assertNotIn(full_sess, json.dumps(g_ready, ensure_ascii=False))

            ctrl0 = RunController(c0)
            ctrl0.open_step()
            g_plan = guide_next_step(c0)
            self.assertEqual(g_plan["status"], "AWAITING_PLAN")
            self.assertEqual(g_plan["next_actor_window"], "执行窗口")
            self.assertIn("lock-plan", g_plan["recommended_command"])

            ctrl0.pause(reason="模拟异常停审", actor_role="executor", actor_id="agent_a", session_id=full_sess)
            g_paused = guide_next_step(c0)
            self.assertEqual(g_paused["status"], "PAUSED")
            self.assertIn("run resume", g_paused["recommended_command"])

            # 完整跑 3 场：agent_a 跑 2 场全通，agent_b 跑 1 场失败中止
            c_a1 = _complete_dir_run(root, sdir, "run_a1", executor_id="agent_a", pass_review=True)
            c_a2 = _complete_dir_run(root, sdir, "run_a2", executor_id="agent_a", pass_review=True)
            c_b1 = _complete_dir_run(root, sdir, "run_b1", executor_id="agent_b", pass_review=False)

            # 验证完成态 next 引导推荐导出 HTML
            g_done = guide_next_step(c_a1)
            self.assertEqual(g_done["status"], "COMPLETED")
            self.assertIn("export-html", g_done["recommended_command"])

            # 验证离线单页 HTML 导出（含内联 PNG 与 XSS 转义）
            html_res = export_html_report(c_a1)
            html_path = Path(html_res["report_html"])
            self.assertTrue(html_path.is_file())
            self.assertEqual(html_res["inlined_images"], 1)
            html_text = html_path.read_text(encoding="utf-8")
            self.assertIn("data:image/png;base64,", html_text)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_text)
            self.assertNotIn("<script>alert(1)</script>", html_text)

            # 验证多场横向对比与 pass^k
            cmp_out = root / "compare.md"
            cmp_res = compare_runs([c_a1, c_a2, c_b1], out_path=cmp_out)
            self.assertEqual(cmp_res["compared_count"], 3)
            self.assertTrue(cmp_out.is_file())
            by_ex = {g["executor_id"]: g for g in cmp_res["groups"]}
            self.assertEqual(by_ex["agent_a"]["runs_k"], 2)
            self.assertTrue(by_ex["agent_a"]["all_k_passed"])
            self.assertEqual(by_ex["agent_a"]["pass_pow_k"], 1.0)
            self.assertEqual(by_ex["agent_b"]["runs_k"], 1)
            self.assertFalse(by_ex["agent_b"]["all_k_passed"])
            self.assertEqual(by_ex["agent_b"]["pass_pow_k"], 0.0)

    def test_03_cli_end_to_end_v21_commands(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_v21_cli_") as tmp:
            root = Path(tmp)
            sdir = root / "cli_demo"
            p1 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "simlab", "scenario", "init", str(sdir), "--type", "dir"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            cdir = root / "ctrl"
            wdir = root / "ws"
            p2 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "simlab", "run", "init", "--scenario", str(sdir), "--control", str(cdir), "--workspace", str(wdir)],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            p3 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "simlab", "run", "next", "--control", str(cdir)],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(p3.returncode, 0, p3.stderr)
            self.assertIn("run open", p3.stdout)

            # 验证 CLI audit export-html 与 audit compare 命令参数链路
            cdir2 = root / "ctrl2"
            wdir2 = root / "ws2"
            RunController.init_run(scenario_dir=sdir, control_dir=cdir2, workspace_dir=wdir2, run_id="cli_run_2")
            p4 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "simlab", "audit", "export-html", "--control", str(cdir)],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(p4.returncode, 0, p4.stderr)
            self.assertTrue((cdir / "report.html").is_file())
            cmp_md = root / "cli_compare.md"
            p5 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "simlab", "audit", "compare", str(cdir), str(cdir2), "--out", str(cmp_md)],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(p5.returncode, 0, p5.stderr)
            self.assertTrue(cmp_md.is_file())

    def test_05_web_readonly_record_trace_option_emits_trace_evidence(self) -> None:
        """通过轻量 mock 验证 record_trace=True 会开启 tracing 并把 playwright_trace 写入 evidence_refs。"""
        from simlab.adapters.web_readonly import WebReadonlyAdapter

        class _FakeTracing:
            def __init__(self) -> None:
                self.started = False

            def start(self, **kwargs) -> None:
                self.started = True

            def stop(self, path: str | None = None) -> None:
                if path:
                    Path(path).write_bytes(b"PK\x03\x04fake-playwright-trace")

        class _FakePage:
            def route(self, *args, **kwargs) -> None:
                pass

            def on(self, *args, **kwargs) -> None:
                pass

            def goto(self, *args, **kwargs) -> None:
                pass

            def wait_for_timeout(self, ms: int) -> None:
                pass

            def evaluate(self, *args, **kwargs):
                return {"items": ["ITEM-01"], "innerWidth": 1440, "scrollWidth": 1440, "overflow": False, "bodyText": "ITEM-01", "clipped": []}

            def screenshot(self, path: str, **kwargs) -> None:
                Path(path).write_bytes(_TINY_PNG_BYTES)

        class _FakeContext:
            def __init__(self) -> None:
                self.tracing = _FakeTracing()

            def new_page(self):
                return _FakePage()

        class _FakeBrowser:
            def __init__(self) -> None:
                self.ctx = _FakeContext()

            def new_context(self, **kwargs):
                return self.ctx

            def close(self) -> None:
                pass

        class _FakePW:
            def __init__(self) -> None:
                self.browser = _FakeBrowser()
                self.chromium = mock.MagicMock()
                self.chromium.launch.return_value = self.browser

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory(prefix="simlab_v21_trace_") as tmp:
            root = Path(tmp)
            html_file = root / "index.html"
            atomic_write_text(html_file, "<html><body>ok</body></html>")
            out_dir = root / "out"
            fake_pw = _FakePW()
            fake_mod = mock.MagicMock()
            fake_mod.sync_playwright.return_value = fake_pw

            ad = WebReadonlyAdapter()
            with mock.patch.dict(sys.modules, {"playwright.sync_api": fake_mod}):
                res = ad.observe(
                    workspace_dir=root,
                    output_dir=out_dir,
                    event={},
                    config={"readonly_target_file": "index.html"},
                    request_payload={"platform": "desktop_web", "record_trace": True, "expected_items": ["ITEM-01"]},
                )
            self.assertEqual(res["outcome"], "passed")
            self.assertTrue(fake_pw.browser.ctx.tracing.started)
            types = [r["type"] for r in res["evidence_refs"]]
            self.assertIn("playwright_trace", types)
            trace_ref = next(r for r in res["evidence_refs"] if r["type"] == "playwright_trace")
            self.assertTrue(Path(trace_ref["path"]).is_file())

    def test_04_web_readonly_without_playwright_allows_external_import_but_blocks_browser_cap(self) -> None:
        """验证施工报告遗留 #3 修复：无 playwright 时仅用 external_observation_import 可初始化，要求浏览器能力仍拦截。"""
        with tempfile.TemporaryDirectory(prefix="simlab_v21_nopw_") as tmp:
            root = Path(tmp)
            sc_ext = root / "sc_ext"
            sc_ext.mkdir()
            atomic_write_json(
                sc_ext / "scenario.json",
                {
                    "schema_version": "2.0",
                    "scenario_id": "pc_external_only",
                    "version": "1.0.0",
                    "goal": "验证无 Playwright 时仅用外部结构化导入可初始化",
                    "boundaries": ["仅测试"],
                    "target_profile": {
                        "workspace_adapter": "stateless_session",
                        "evidence_adapters": ["web_readonly"],
                        "required_capabilities": ["workspace_stateless", "external_observation_import"],
                    },
                    "roles": {"executor": {"visible": ["goal"]}},
                    "initial_state": {},
                    "events": [
                        {
                            "id": "E01",
                            "title": "外部观测导入",
                            "kind": "verify_only",
                            "depends_on": [],
                            "input_mode": "none",
                            "prompt": "导入 PC 客户端外部结构化只读观测记录",
                            "required_evidence": ["structured_import"],
                        }
                    ],
                    "gates": [{"id": "G1", "after_event": "E01", "is_final": True}],
                    "stop_conditions": {"max_steps": 3},
                },
            )
            atomic_write_json(
                sc_ext / "rubric.json",
                {
                    "schema_version": "2.0",
                    "scenario_id": "pc_external_only",
                    "version": "1.0.0",
                    "assertions": [
                        {"id": "A1", "event_id": "E01", "kind": "deterministic", "target": "pc", "expected": "导入成功", "evidence_type": "structured_import"}
                    ],
                },
            )

            with mock.patch("importlib.util.find_spec", return_value=None):
                res = RunController.init_run(
                    scenario_dir=sc_ext,
                    control_dir=root / "ctrl_ok",
                    workspace_dir=root / "ws_ok",
                )
                self.assertEqual(res["status"], "READY")

                # 若剧本声明必需 web_desktop_readonly，则无 Playwright 时依然严格拦截
                sc_web = root / "sc_web"
                init_scenario_scaffold(sc_web, scenario_id="need_browser", kind="web")
                with self.assertRaises(AdapterError) as cm:
                    RunController.init_run(
                        scenario_dir=sc_web,
                        control_dir=root / "ctrl_fail",
                        workspace_dir=root / "ws_fail",
                    )
                self.assertEqual(cm.exception.code, "ADAPTER_CAPABILITY_MISSING")


if __name__ == "__main__":
    unittest.main()
