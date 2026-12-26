"""第一层：基础工程测试（导入零副作用、-O 模式守卫、CLI、中文路径、异常处理、隔离与 gitignore）。"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestEngineeringLayer1(unittest.TestCase):
    def test_imports_have_zero_disk_side_effects(self) -> None:
        from simlab.io_utils import snapshot_directory

        before = snapshot_directory(REPO_ROOT / "simlab")
        for mod_name in (
            "simlab",
            "simlab.errors",
            "simlab.io_utils",
            "simlab.models",
            "simlab.linter",
            "simlab.planner",
            "simlab.fsm",
            "simlab.auditor",
            "simlab.preflight",
            "simlab.legacy_bridge",
            "simlab.scaffold",
            "simlab.reporting",
            "simlab.cli",
            "simlab.adapters.base",
            "simlab.adapters.registry",
            "simlab.adapters.workspace_git",
            "simlab.adapters.workspace_dir",
            "simlab.adapters.workspace_stateless",
            "simlab.adapters.workbench_v1",
            "simlab.adapters.web_readonly",
            "simlab.adapters.dialogue_persona",
        ):
            mod = importlib.import_module(mod_name)
            self.assertIsNotNone(mod)
        after = snapshot_directory(REPO_ROOT / "simlab")
        self.assertEqual(before, after)

    def test_python_optimize_flag_still_enforces_guards(self) -> None:
        """确认使用 python -O 关闭 assert 时，核心显式守卫依然有效。"""
        code = (
            "from simlab.errors import ensure, StateError\n"
            "try:\n"
            "    ensure(False, 'GUARD_HIT', 'explicit', exc_cls=StateError)\n"
            "except StateError as e:\n"
            "    print(e.code)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-O", "-X", "utf8", "-c", code],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "GUARD_HIT")

    def test_cli_help_version_adapters_and_lint(self) -> None:
        for cli_args in (
            ["--version"],
            ["--help"],
            ["adapters"],
            ["scenario", "lint", str(REPO_ROOT / "scenarios" / "workbench_short")],
            ["scenario", "preflight", str(REPO_ROOT / "scenarios" / "web_h5_readonly")],
        ):
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "simlab", *cli_args],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"CLI 失败 {cli_args}: {proc.stderr}")

    def test_chinese_path_init_and_verify(self) -> None:
        from simlab.fsm import RunController
        from simlab.preflight import verify_run_init

        with tempfile.TemporaryDirectory(prefix="simlab_中文路径_") as tmp:
            base = Path(tmp)
            ctrl_dir = base / "总控目录" / "实例甲"
            ws_dir = base / "执行工作区" / "页面测试"
            res = RunController.init_run(
                scenario_dir=REPO_ROOT / "scenarios" / "web_h5_readonly",
                control_dir=ctrl_dir,
                workspace_dir=ws_dir,
                run_id="run_中文兼容_01",
            )
            self.assertEqual(res["status"], "READY")
            chk = verify_run_init(ctrl_dir)
            self.assertTrue(chk["ok"], chk["issues"])

    def test_gitignore_excludes_runs_and_locks(self) -> None:
        # 解压的源码目录也能验证实际 Git 规则，不修改用户仓库或依赖全局忽略文件。
        with tempfile.TemporaryDirectory(prefix="simlab_ignore_") as tmp:
            repo = Path(tmp)
            (repo / ".gitignore").write_bytes((REPO_ROOT / ".gitignore").read_bytes())
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=15)
            for sample in (
                "runs/demo/state.json", "local_runs/x.json", "demo.run.lock", "_ai_workspace/tmp.txt",
                "demo/control/state.json", "workspace/t-job_1/TASK.md", "deliveries/t/job_1/list.txt",
                "demo/handoff/batch_1/START.md", "provisional/t/job_1/result.md", "demo/Finish-batch_1.cmd",
                "client.pem", ".env.local",
            ):
                proc = subprocess.run(
                    ["git", "-c", "core.excludesFile=", "check-ignore", "-v", sample],
                    cwd=repo, capture_output=True, text=True, encoding="utf-8", timeout=15,
                )
                self.assertEqual(proc.returncode, 0, f".gitignore 未忽略 {sample}")
                self.assertTrue(proc.stdout.startswith(".gitignore:"), proc.stdout)


if __name__ == "__main__":
    unittest.main()
