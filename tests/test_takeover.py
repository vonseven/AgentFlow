"""接管完整性与异常恢复测试。仅在临时现场注入文件和传输异常。"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow.flow import Flow
from agentflow.files import evidence_errors, inventory
from simlab.errors import SimLabError


class TakeoverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flow_v2_")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "独立 现场"
        self.src = self.base / "source.txt"
        self.src.write_text("原件", encoding="utf-8")
        self.flow = Flow(self.root)
        self.flow.init("汇总", ["R1=明细", "R2=摘要"], ["按新版"])
        self.add("a", "R1", sources=[self.src])
        self.add("b", "R2", after=["a"])

    def add(self, name, rid, **kwargs):
        return self.flow.add(name, "file", "清点", ["x.txt"], ["符合原文"], "漏项", covers=[rid], **kwargs)

    def rejects(self, code, func, *args, **kwargs):
        with self.assertRaises(SimLabError) as raised:
            func(*args, **kwargs)
        self.assertEqual(raised.exception.code, code, str(raised.exception))

    def row(self, name):
        return Flow(self.root).status(name)["tasks"][0]

    def take(self, **kwargs):
        self.b = self.flow.takeover("workbuddy", files=True, **kwargs)
        self.path = Path(self.b["work"])
        return self.path

    @staticmethod
    def emit(root, task, rid, text="数字11"):
        p = root / task
        (p / "out/x.txt").write_text(text, encoding="utf-8")
        (p / "evidence/checks.txt").write_text(f"{rid}|out/x.txt|{text}", encoding="utf-8")

    def finish(self, **kwargs):
        return self.flow.finish(self.b["id"], stopped=True, **kwargs)

    def sign(self, name):
        return self.flow.review(name, self.row(name)["stamp"], "accept", "逐条核过")

    def provision(self):
        p = self.take()
        self.emit(p, "a", "R1")
        self.emit(p, "b", "R2")
        self.assertEqual(self.finish()["result"], "PROVISIONAL")

    def test_handoff_contents_isolation_and_ownership(self):
        p = self.take(request="once")
        for file in ("START", "GOAL", "PLAN", "PROGRESS", "DECISIONS", "CHECKLIST"):
            self.assertTrue((p / (file + ".md")).is_file())
        self.assertIn("a/out/x.txt", (p / "b/TASK.md").read_text("utf-8"))
        self.assertFalse((p / "control").exists())
        self.assertNotIn(str(self.base), (p / "START.md").read_text("utf-8"))
        self.assertEqual((p / "a/input/source.txt").read_bytes(), self.src.read_bytes())
        self.assertTrue(self.flow.takeover("workbuddy", request="once")["duplicate"])
        self.rejects("ACTIVE", self.flow.takeover, "file")
        self.rejects("ACTIVE", self.flow.recover)
        self.rejects("TAKEN_OVER", self.flow.dispatch, "a", "again")
        self.rejects("TAKEN_OVER", self.add, "new", "R1")
        self.rejects("CONFIRM_STOP", self.flow.finish, self.b["id"])
        self.rejects("STALE_BATCH", self.flow.finish, "old", stopped=True)
        self.finish(abort=True)
        self.rejects("STALE_BATCH", self.finish)
        self.assertTrue(self.flow.takeover("workbuddy", request="once")["duplicate"])
        self.flow.recover()
        self.assertEqual(self.row("a")["status"], "READY")

    def test_provisional_not_signed_and_recovery_order(self):
        self.provision()
        self.assertFalse((self.root / "deliveries").exists())
        self.rejects("TAKEN_OVER", self.sign, "a")
        before = self.row("b")["stamp"]
        info = self.flow.recover()
        self.assertEqual(info["review_order"], ["a", "b"])
        self.rejects("DEPENDENCY", self.sign, "b")
        self.sign("a")
        self.assertEqual(self.row("b")["stamp"], before)
        self.sign("b")
        self.assertEqual(self.flow.status()["result"], "ACCEPTED")
        row = self.row("a")
        self.assertEqual(row["verdict"]["reviewer"], "codex")
        self.assertEqual(row["provisional"]["reviewer"], "workbuddy")
        self.assertEqual(row["executor"], "workbuddy")
        self.assertNotIn("preview", row)

    def test_downstream_failure_does_not_revoke_good_work(self):
        p = self.take()
        self.emit(p, "a", "R1")
        self.emit(p, "b", "R2")
        (p / "b/out/x.txt").unlink()
        self.finish()
        self.assertEqual(self.row("a")["status"], "PROVISIONAL")
        self.assertEqual(self.row("b")["status"], "FAILED")
        p2 = self.take()
        self.assertFalse((p2 / "a").exists())
        self.assertEqual((p2 / "b/deps/a/x.txt").read_text("utf-8"), "数字11")
        self.emit(p2, "b", "R2")
        self.assertEqual(self.finish()["result"], "PROVISIONAL")

    def test_partial_failure_skips_dependents_and_runs_unrelated(self):
        self.add("independent", "R1")
        p = self.take()
        self.emit(p, "a", "R1")
        (p / "a/evidence/BLOCKED.md").write_bytes(b"missing")
        self.emit(p, "b", "R2")
        self.emit(p, "independent", "R1")
        s = self.finish()
        self.assertEqual(s["last_batch"]["results"]["b"], "UPSTREAM_FAILED")
        self.assertEqual(self.row("independent")["status"], "PROVISIONAL")
        self.assertEqual(s["result"], "INCOMPLETE")
        self.assertEqual(self.row("b")["status"], "WAITING")
        self.assertEqual(s["coverage"]["R1"]["status"], "INCOMPLETE")

    def test_missing_wrong_or_repeated_citations_rejected(self):
        p = self.take()
        for i, text in enumerate(["", "R1|out/x.txt|不存在", "R1|../x.txt|数字11", "FAKE|out/x.txt|数字11",
                                  "R1|x.txt|数字11\nR1|out/x.txt|数字11", "R1|evidence/checks.txt|R1"]):
            with self.subTest(case=i):
                self.emit(p, "a", "R1")
                (p / "a/evidence/checks.txt").write_text(text, encoding="utf-8")
                self.assertTrue(evidence_errors(p / "a", inventory(p / "a"), {"R1": "明细"}, ["x.txt"]))
        self.assertEqual(self.finish()["tasks"][0]["status"], "FAILED")
        self.flow.recover()
        self.rejects("FAILED_CHECK", self.sign, "a")

    def test_multiple_real_references_and_pipe_characters(self):
        p = self.take()
        self.emit(p, "a", "R1", "| A | 123 |")
        (p / "a/evidence/checks.txt").write_text("R1|x.txt|| A | 123 |\nR1|out/x.txt|123", encoding="utf-8")
        self.emit(p, "b", "R2")
        self.assertEqual(self.finish()["result"], "PROVISIONAL")

    def test_omission_supplement_cannot_change_original(self):
        p = self.take()
        self.emit(p, "a", "R1")
        (p / "a/evidence/checks.txt").unlink()
        self.finish()
        p2 = self.take()
        self.assertIn("只允许", (p2 / "a/TASK.md").read_text("utf-8"))
        self.emit(p2, "a", "R1", "改动")
        self.finish()
        self.assertEqual(self.row("a")["status"], "FAILED")

    def test_protected_files_cannot_be_tampered(self):
        p = self.take()
        for name in ["GOAL.md", "a/TASK.md", "a/input/source.txt", "PLAN.md"]:
            with self.subTest(name=name):
                original = (p / name).read_bytes()
                (p / name).write_bytes(b"changed")
                self.rejects("PACKET_CHANGED", self.finish)
                (p / name).write_bytes(original)
        (p / "outside.txt").write_bytes(b"unauthorized")
        self.rejects("PACKET_CHANGED", self.finish)
        self.finish(abort=True)
        self.assertFalse((self.root / "provisional").exists())

    def test_preview_tampering_blocks_review_and_downstream(self):
        self.provision()
        self.flow.recover()
        (Path(self.row("a")["preview"]) / "x.txt").write_bytes(b"altered")
        self.assertEqual([self.row(n)["status"] for n in ("a", "b")], ["STALE", "STALE"])
        self.rejects("DELIVERY_CHANGED", self.sign, "a")
        self.assertNotIn("preview", self.row("a"))

    def test_changed_inputs_during_or_after_execution(self):
        p = self.take()
        self.emit(p, "a", "R1")
        self.emit(p, "b", "R2")
        original = self.src.read_bytes()
        self.src.write_bytes(b"v2")
        self.rejects("INPUT_CHANGED", self.finish)
        self.src.write_bytes(original)
        self.finish()
        self.src.write_bytes(b"v3")
        self.assertEqual(self.flow.status()["result"], "INCOMPLETE")
        self.assertEqual(self.row("b")["status"], "STALE")

    def test_unmapped_and_undeclared_requirements(self):
        self.rejects("UNKNOWN_REQUIREMENT", self.add, "unknown", "R9")
        f = Flow(self.base / "other")
        f.init("一般要求", ["X=第一项", "Y=第二项"])
        f.add("t", "file", "交付", ["x.txt"], ["符合"], "遗漏", covers=["X"])
        self.assertEqual(f.status()["unmapped"], ["Y"])
        j = f.dispatch("t", "r1")
        self.emit(Path(j["work"]), ".", "X")
        row = f.collect("t", j["attempt"])["tasks"][0]
        f.review("t", row["stamp"], "accept", "查验")
        self.assertEqual(f.status()["result"], "INCOMPLETE")

    def test_old_normal_dispatch_must_stop_before_takeover(self):
        j = self.flow.dispatch("a", "r1")
        (Path(j["work"]) / "out/x.txt").write_bytes(b"partial")
        self.rejects("ACTIVE", self.take)
        self.flow.resume("a", j["attempt"], "未完成，核实退出", stopped=True)
        p = self.take()
        self.assertEqual((p / "a/out/x.txt").read_bytes(), b"partial")
        self.emit(p, "a", "R1", "new")
        self.emit(p, "b", "R2")
        self.finish()
        self.flow.recover()
        self.rejects("STALE_ATTEMPT", self.flow.collect, "a", j["attempt"], stopped=True)

    def test_takeover_before_task_planning(self):
        f = Flow(self.base / "early")
        f.init("列出二项", ["A=明细"])
        job = f.takeover("file")
        p = Path(job["work"]) / "project"
        self.assertIn("plan.md", (p / "TASK.md").read_text("utf-8"))
        (p / "out/result.md").write_bytes(b"answer")
        (p / "evidence/checks.txt").write_bytes(b"A|out/result.md|answer")
        self.assertEqual(f.finish(job["id"], stopped=True)["tasks"][0]["status"], "FAILED")

    def test_acp_error_can_salvage_without_resending(self):
        def broken(argv, folder, *args, **kwargs):
            self.emit(folder, "a", "R1")
            self.emit(folder, "b", "R2")
            raise OSError("connection lost")
        with patch("agentflow.agents.command", return_value=["demo"]), patch("agentflow.agents.run_acp", broken):
            self.rejects("BLOCKED", self.flow.takeover, "demo", request="one")
            self.assertTrue(self.flow.takeover("demo", request="one")["duplicate"])
        self.b = self.flow.status()["batch"]
        self.assertEqual(self.b["phase"], "BLOCKED")
        self.rejects("ACTIVE", self.flow.recover)
        self.assertEqual(self.finish()["result"], "PROVISIONAL")

    def test_new_version_invalidates_only_dependents(self):
        self.add("independent", "R2")
        p = self.take()
        for task in ("a", "b", "independent"):
            self.emit(p, task, "R1" if task == "a" else "R2")
        self.finish()
        self.flow.recover()
        old = self.row("a")
        self.flow.review("a", old["stamp"], "rework", "修正一处")
        self.assertEqual(self.row("b")["status"], "STALE")
        self.assertEqual(self.row("independent")["status"], "PROVISIONAL")
        self.rejects("DEPENDENCY", self.sign, "b")
        self.assertEqual(self.take().joinpath("a/out/x.txt").read_text("utf-8"), "数字11")

    def test_required_test_is_not_skipped_by_batch(self):
        test = self.base / "rule.py"
        test.write_text("raise SystemExit(9)", encoding="utf-8")
        self.add("rule", "R2", test=test)
        p = self.take()
        self.emit(p, "rule", "R2")
        self.rejects("BAD_TEST", self.finish, tests=[self.src])
        self.finish(tests=[test])
        self.assertEqual(self.row("rule")["test_result"], 9)
        self.assertEqual(self.row("rule")["status"], "FAILED")

    def test_old_state_readable_and_launchers_explicit(self):
        legacy = Flow(self.base / "legacy")
        legacy.init("旧版")
        legacy.state_file.write_text(json.dumps(dict(format=1, id="old", goal="old", tasks={})), encoding="utf-8")
        self.assertEqual(legacy.status()["controller"], "codex")
        legacy.kit()
        self.assertIn("takeover codem", (legacy.root / "CodeM.cmd").read_text("utf-8"))
        self.assertEqual(legacy.status()["result"], "INCOMPLETE")

    def test_empty_or_placeholder_submission_is_not_work(self):
        p = self.take()
        self.emit(p, "a", "R1", "待完成")
        self.emit(p, "b", "R2", "fake")
        self.finish()
        self.assertIn("占位交付 out/x.txt", self.row("a")["errors"])
        self.assertEqual(self.row("b")["status"], "WAITING")

    def test_recovery_after_session_creation_and_before_collection(self):
        def interrupted(argv, folder, *args, on_session, **kwargs):
            on_session("mock_private_session")
            self.emit(folder, "a", "R1")
            self.emit(folder, "b", "R2")
            raise KeyboardInterrupt()
        with patch("agentflow.agents.command", return_value=["demo"]), patch("agentflow.agents.run_acp", interrupted):
            self.rejects("BLOCKED", self.flow.takeover, "fake")
        self.assertIn("mock_private_session", self.flow.state_file.read_text("utf-8"))
        self.assertNotIn("mock_private_session", str(self.flow.status()))
        self.b = self.flow.status()["batch"]
        self.assertEqual(self.finish()["result"], "PROVISIONAL")

    def test_early_takeover_sources_and_unmapped_list(self):
        f = Flow(self.base / "early-source")
        f.init("整理", ["R1=覆盖原件"], sources=[self.src])
        job = f.takeover("file")
        p = Path(job["work"]) / "project"
        self.assertEqual((p / "input/source.txt").read_bytes(), self.src.read_bytes())
        (p / "out/result.md").write_bytes(b"answer")
        (p / "out/plan.md").write_bytes(b"one step")
        (p / "evidence/checks.txt").write_bytes(b"R1|out/result.md|answer")
        self.assertEqual(f.finish(job["id"], stopped=True)["result"], "PROVISIONAL")

    @unittest.skipUnless(os.name == "nt", "仅 Windows 双击入口")
    def test_windows_attended_launchers(self):
        env = dict(os.environ)
        env.pop("AGENTFLOW_ACP_WORKBUDDY", None)
        def invoke(name, answer):
            proc = subprocess.run([os.environ["COMSPEC"], "/d", "/c", name + ".cmd"], cwd=self.root,
                                  input=answer, timeout=30, capture_output=True, env=env)
            return proc.stdout.decode("utf-8", errors="replace")
        output = invoke("WorkBuddy", b"\r\n")
        self.assertIn("HANDOFF", output)
        b = self.flow.status()["batch"]
        self.assertIn(b["instruction"], output)
        p = Path(b["work"])
        self.emit(p, "a", "R1")
        self.emit(p, "b", "R2")
        invoke("Finish-" + b["id"], b"N\r\n")
        self.assertIn("batch", self.flow.status())
        output = invoke("Finish-" + b["id"], b"Y\r\n")
        self.assertIn("PROVISIONAL", output)
        self.assertIn("PROVISIONAL", invoke("Status", b"\r\n"))
