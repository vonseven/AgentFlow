"""完全离线的派工与审核回归，所有运行材料均在临时目录。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import agents
from agentflow.files import CODE
from agentflow.flow import Flow, locked
from simlab.errors import SimLabError

# 真实 stdio 子进程。按请求顺序模拟正常交付、断线、授权及伪完成。
CLIENT = r"""
import json, os, sys, time
from pathlib import Path
mode = sys.argv[1]
def send(**msg):
    print(json.dumps(dict(jsonrpc="2.0", **msg)), flush=True)
def read():
    return json.loads(sys.stdin.buffer.readline())
def chunk(kind, text):
    send(method="session/update", params=dict(sessionId="demo", update=dict(
        sessionUpdate=kind, content=dict(type="text", text=text))))
if read()["method"] != "initialize":
    sys.exit(2)
if mode == "timeout":
    time.sleep(8)
if mode == "wrong":
    send(id=91, result={})
    sys.exit()
send(id=1, result={"protocolVersion":1})
new = read()
if new["method"] != "session/new" or Path(new["params"]["cwd"]) != Path.cwd():
    sys.exit(3)
send(id=2, result={"sessionId":"demo"})
prompt = read()
if prompt["params"]["prompt"][0]["text"] != Path("TASK.md").read_text("utf-8"):
    sys.exit(4)
chunk("agent_thought_chunk", "不应保存")
chunk("agent_message_chunk", "模拟")
chunk("agent_message_chunk", "完成")
if mode == "deny":
    send(id=22, method="session/request_permission", params={"sessionId":"demo","toolCall":{},
        "options":[{"optionId":"1","kind":"allow_once"}]})
    if read()["result"]["outcome"]["outcome"] != "cancelled":
        sys.exit(5)
if mode in ("write","lost","dirty"):
    Path("out/list.txt").write_text("4+7=11",encoding="utf-8")
if mode == "lost":
    sys.exit()
send(id=3, result={"stopReason":"cancelled" if mode == "cancel" else "end_turn"})
"""


def first(result):
    return result["tasks"][0]


class FlowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="agentflow_")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.src = self.base / "原始 材料.txt"
        self.src.write_text("青4 橙7", encoding="utf-8")
        self.root = self.base / "临时 现场"
        self.flow = Flow(self.root)
        self.flow.init("交付示例")
        # 只替换 Python 映射。Windows 清空再恢复整个进程环境会丢失空值变量。
        env = patch.object(os, "environ", os.environ.copy())
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AGENTFLOW_ACP_WORKBUDDY", None)

    def client(self, mode):
        os.environ["AGENTFLOW_ACP_DEMO"] = json.dumps([sys.executable, "-B", "-I", "-u", "-c", CLIENT, mode])

    def add(self, name="t", agent="file", outputs=("list.txt",), **opts):
        return first(self.flow.add(name, agent, "清点", list(outputs), ["复核两种颜色及合计"], "漏掉任何一种", **opts))

    def row(self, name="t"):
        return first(Flow(self.root).status(name))

    def rejected(self, code, func, *args, **kwargs):
        with self.assertRaises(SimLabError) as found:
            func(*args, **kwargs)
        self.assertEqual(found.exception.code, code, str(found.exception))

    def start(self, name="t", request="r1"):
        result = self.flow.dispatch(name, request)
        self.assertEqual(result["status"], "HANDOFF")
        self.assertIn(result["work"], result["instruction"])
        return Path(result["work"]), result["attempt"]

    def submit(self, text="合计11", name="t"):
        row = self.row(name)
        (Path(row["work"]) / "out/list.txt").write_text(text, encoding="utf-8")
        return first(self.flow.collect(name, row["attempt"]))

    def accept(self, name="t"):
        return first(self.flow.review(name, self.row(name)["stamp"], "accept", "核对原件与交付内容"))

    def test_paths_source_and_plan_guards(self):
        self.rejected("IN_SOURCE", Flow, CODE / "runs")
        self.rejected("NOT_EMPTY", self.flow.init, "不覆盖")
        for p in ("../x", "/x", "CON", "a//b", "D:/x", "a.", r"a\b", "a:b"):
            with self.subTest(p):
                self.rejected("BAD_PATH", self.add, outputs=[p])
        for outputs in (["A", "a"], ["A", "a/b"], []):
            self.rejected("OUTPUTS", self.add, outputs=outputs)
        self.rejected("AMBIGUOUS_INPUT", self.add, sources=[self.src, self.src])
        self.rejected("SOURCE", self.add, sources=[self.flow.state_file])
        self.rejected("NO_TASK", self.add, after=["t"])
        self.add()
        self.add()
        self.rejected("DUPLICATE", self.add, "T")
        self.rejected("DUPLICATE", self.add, agent="workbuddy")
        self.rejected("NO_CRITERIA", self.flow.add, "x", "file", "整理", ["x"], [], "遗漏")

    def test_file_dispatch_lock_idempotence_and_restart(self):
        self.add(agent="workbuddy", sources=[self.src])
        self.add("other")
        with locked(self.root / "control/write.lock"):
            self.rejected("BUSY", self.flow.dispatch, "t", "r1")
        work, job = self.start()
        self.assertEqual(self.row()["transport"], "file")
        self.assertEqual((work / "input" / self.src.name).read_bytes(), self.src.read_bytes())
        self.assertNotIn(str(self.base), (work / "TASK.md").read_text("utf-8"))
        repeat = Flow(self.root).dispatch("t", "r1")
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(job, repeat["attempt"])
        self.rejected("NOT_READY", self.flow.dispatch, "t", "r2")
        self.rejected("ACTIVE", self.flow.dispatch, "other", "r2")
        self.assertEqual(len(list((self.root / "workspace").iterdir())), 1)
        rec = self.submit()
        self.assertEqual(rec["status"], "REVIEW")
        self.assertEqual(rec["stamp"], first(self.flow.collect("t", job))["stamp"])
        self.assertEqual(len(self.row()["history"]), 3)
        self.rejected("DECISION", self.flow.review, "t", rec["stamp"], "accept", " ")
        self.assertEqual(self.accept()["status"], "ACCEPTED")
        self.rejected("NOT_REVIEWABLE", self.accept)
        self.rejected("NOT_COLLECTABLE", self.flow.collect, "t", job)

    def test_missing_blank_malformed_out_of_scope_and_input_edit(self):
        self.add(sources=[self.src], outputs=["list.txt", "data.json", "sub/miss.txt"], contains=["list.txt=11"])
        work, job = self.start()
        (work / "out/list.txt").write_bytes(b" " * 1048577)
        (work / "out/data.json").write_bytes(b"{")
        (work / "input" / self.src.name).write_bytes(b"fake")
        (work / "TASK.md").unlink()
        (work / "extra").write_bytes(b"extra")
        row = first(self.flow.collect("t", job))
        self.assertEqual(row["status"], "FAILED")
        for err in ("缺少交付", "越界改动 TASK.md", "越界改动 input/", "越界改动 extra",
                    "空交付", "无效 JSON", "缺少 '11'"):
            self.assertIn(err, "\n".join(row["errors"]))
        self.assertEqual(self.src.read_text("utf-8"), "青4 橙7")
        self.rejected("FAILED_CHECK", self.accept)
        self.rejected("FIX_FIRST", self.flow.review, "t", row["stamp"], "supplement", "补证")

    def test_hardlink_cannot_be_delivered(self):
        self.add()
        work, job = self.start()
        (work / "out/list.txt").hardlink_to(self.src)
        self.rejected("BAD_FILE", self.flow.collect, "t", job)

    def test_pre_dispatch_switch_and_stopped_recovery(self):
        self.add(agent="not_available")
        self.rejected("NO_CLIENT", self.flow.dispatch, "t", "r1")
        self.flow.resume("t", note="改为手动交接", agent="file")
        self.assertEqual(self.row()["agent"], "file")
        self.flow.resume("t", note="暂缓", stop=True)
        self.rejected("NOT_READY", self.flow.dispatch, "t", "r1")
        self.flow.resume("t", note="继续", agent="workbuddy")
        work, job = self.start()
        self.assertIn("继续", (work / "TASK.md").read_text("utf-8"))
        self.rejected("STALE_ATTEMPT", self.flow.resume, "t", note="不可跳过任务编号", agent="file")
        self.flow.resume("t", job, "已核实停止", stopped=True, stop=True)
        self.assertEqual(self.row()["status"], "STOPPED")

    def test_bound_python_test_is_explicit_and_must_pass_on_current_files(self):
        script = self.base / "验收.py"
        script.write_text("import sys, pathlib\n"
                          "f = pathlib.Path(sys.argv[1]) / 'out/list.txt'\n"
                          "sys.exit(0 if f.read_bytes() == b'11' else 7)\n", encoding="utf-8")
        self.add(test=script, contains=["list.txt=11"])
        _, job = self.start()
        self.assertEqual(self.submit("111")["status"], "NEEDS_TEST")
        self.rejected("NOT_REVIEWABLE", self.flow.review, "t", "", "accept", "不可跳过")
        self.rejected("BAD_TEST", self.flow.collect, "t", job, test=self.src)
        failed = first(self.flow.collect("t", job, test=script))
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(failed["test_result"], 7)
        self.assertEqual(first(self.flow.collect("t", job))["status"], "FAILED")
        self.rejected("FAILED_CHECK", self.accept)
        self.assertEqual(self.submit("11")["status"], "NEEDS_TEST")
        self.assertEqual(first(self.flow.collect("t", job, test=script))["status"], "REVIEW")
        self.assertEqual(self.row()["test_result"], 0)
        self.assertEqual(self.submit("1111")["status"], "NEEDS_TEST")
        script.write_bytes(b"raise SystemExit(0)")
        self.assertEqual(self.row()["status"], "STALE")
        self.rejected("TEST_CHANGED", self.flow.collect, "t", job, test=script)

    def test_recover_completed_artifact_after_acp_disconnect(self):
        self.client("lost")
        self.add(agent="demo")
        self.rejected("BLOCKED", self.flow.dispatch, "t", "r1")
        row = first(self.flow.collect("t", self.row()["attempt"], stopped=True))
        self.assertEqual(row["status"], "REVIEW")
        self.assertEqual(self.accept()["status"], "ACCEPTED")
        self.assertEqual(len(list((self.root / "workspace").iterdir())), 1)

    def test_stale_reviews_and_frozen_rework(self):
        self.add()
        work, job = self.start()
        stamp = self.submit()["stamp"]
        (work / "out/list.txt").write_bytes(b"edited")
        self.assertEqual(self.row()["status"], "STALE")
        self.rejected("STALE_RESULT", self.flow.review, "t", stamp, "accept", "旧版")
        latest = first(self.flow.collect("t", job))["stamp"]
        self.assertNotEqual(stamp, latest)
        self.rejected("STALE_STAMP", self.flow.review, "t", stamp, "accept", "旧版")
        self.flow.review("t", latest, "rework", "追加颜色")
        (work / "out/list.txt").write_bytes(b"late")
        self.rejected("STALE_RESULT", self.flow.dispatch, "t", "r2")

    def test_dependency_invalidation_is_transitive_and_scoped(self):
        self.add(sources=[self.src])
        self.assertEqual(self.add("b", after=["t"])["status"], "WAITING")
        self.add("c", after=["b"])
        self.add("other")
        self.rejected("DEPENDENCY", self.flow.dispatch, "b", "r1")
        for name in ("t", "b", "c", "other"):
            work, _ = self.start(name)
            if name == "b":
                self.assertEqual((work / "deps/t/list.txt").read_text("utf-8"), "合计11")
            self.submit(name=name)
            self.accept(name)
        self.src.write_bytes(b"changed")
        self.assertEqual([self.row(n)["status"] for n in ("t", "b", "c", "other")], ["STALE"] * 3 + ["ACCEPTED"])
        old = self.row()
        self.rejected("ACCEPTED", self.flow.resume, "t", old["attempt"], "重做")
        self.flow.resume("t", old["attempt"], "材料更新", fresh=True)
        self.start(request="r2")
        self.submit()
        self.accept()
        self.assertNotEqual(self.row()["delivery"], old["delivery"])
        self.assertTrue(Path(old["delivery"]).exists())
        self.assertEqual(self.row("b")["status"], "STALE")
        (Path(self.row()["delivery"]) / "list.txt").write_bytes(b"corrupt")
        self.assertEqual(self.row()["status"], "STALE")

    def test_rework_feedback_evidence_and_limit(self):
        self.add(contains=["list.txt=11"])
        old, job = self.start()
        (old / "evidence/why.txt").write_bytes(b"missing")
        stamp = self.submit("青色4")["stamp"]
        self.flow.review("t", stamp, "rework", "补齐合计")
        self.flow.resume("t", job, "改派另一端", agent="workbuddy")
        work, second = self.start(request="r2")
        card = (work / "TASK.md").read_text("utf-8")
        for term in ("补齐合计", "改派另一端", "缺少 '11'", "previous/evidence/why.txt"):
            self.assertIn(term, card)
        self.assertEqual((work / "previous/evidence/why.txt").read_bytes(), b"missing")
        self.rejected("STALE_ATTEMPT", self.flow.collect, "t", job)
        row = first(self.flow.collect("t", second))
        self.assertIn("未观察到交付内容变更", row["errors"])
        self.rejected("REPEATED_FAILURE", self.flow.review, "t", row["stamp"], "rework", "再改")
        self.flow.review("t", row["stamp"], "rework", "再改", extra=True)
        self.start(request="r3")
        self.submit()
        self.accept()
        self.assertEqual((old / "out/list.txt").read_text("utf-8"), "青色4")

    def test_supplement_requires_new_evidence_and_same_output(self):
        self.add()
        self.start()
        self.flow.review("t", self.submit()["stamp"], "supplement", "补合计依据")
        work, job = self.start(request="r2")
        (work / "evidence/math").write_bytes(b"  ")
        self.assertIn("缺少补充证据", first(self.flow.collect("t", job))["errors"])
        (work / "evidence/math").write_bytes(b"4+7")
        self.assertEqual(self.submit("另一个数字")["status"], "FAILED")
        self.rejected("FAILED_CHECK", self.accept)
        self.assertEqual(self.submit()["status"], "REVIEW")
        dest = Path(self.accept()["delivery"])
        self.assertEqual([f.name for f in dest.iterdir()], ["list.txt"])

    def test_acp_write_and_idempotent_delivery(self):
        self.client("write")
        self.add(agent="demo")
        self.assertEqual(agents.agents()["demo"]["mode"], "acp")
        self.assertEqual(first(self.flow.dispatch("t", "r1"))["status"], "REVIEW")
        self.assertNotIn("不应保存", self.flow.state_file.read_text("utf-8"))
        self.assertEqual(self.row()["response"], "模拟完成")
        self.assertTrue(self.flow.dispatch("t", "r1")["duplicate"])
        dest = Path(self.accept()["delivery"])
        self.assertEqual((dest / "list.txt").read_bytes(), b"4+7=11")

    def test_self_report_is_not_a_delivery(self):
        self.client("claim")
        self.add(agent="demo")
        self.assertEqual(first(self.flow.dispatch("t", "r1"))["status"], "FAILED")
        self.rejected("FAILED_CHECK", self.accept)
        self.assertFalse((self.root / "deliveries").exists())

    def test_reply_requires_opt_in_and_clean_workspace(self):
        self.client("claim")
        self.add(agent="demo", reply=True)
        self.flow.dispatch("t", "r1")
        dest = Path(self.accept()["delivery"])
        self.assertEqual((dest / "list.txt").read_text("utf-8"), "模拟完成")
        self.client("dirty")
        self.add("next", agent="demo", reply=True)
        self.rejected("BLOCKED", self.flow.dispatch, "next", "r2")
        self.assertIn("回复模式", self.row("next")["last"]["note"])

    def test_interrupted_transfer_does_not_repeat_or_overwrite(self):
        self.client("lost")
        self.add(agent="demo")
        self.rejected("BLOCKED", self.flow.dispatch, "t", "r1")
        old = self.row()
        job = old["attempt"]
        self.assertTrue(self.flow.dispatch("t", "r1")["duplicate"])
        self.rejected("NOT_COLLECTABLE", self.flow.collect, "t", job)
        self.rejected("CONFIRM_STOP", self.flow.resume, "t", job, "切换", agent="workbuddy")
        self.flow.resume("t", job, "核实停机，补上颜色名称", stopped=True, agent="workbuddy")
        work, new_job = self.start(request="r2")
        self.assertNotEqual(job, new_job)
        self.assertEqual((work / "out/list.txt").read_bytes(), b"4+7=11")
        self.rejected("STALE_ATTEMPT", self.flow.collect, "t", job, stopped=True)
        self.submit("青4 橙7 合计11")
        self.accept()

    def test_permission_timeout_bad_response_and_stop(self):
        for mode, reason in (("deny", "授权"), ("timeout", "超时"), ("wrong", "不匹配"), ("cancel", "未完成")):
            with self.subTest(mode):
                self.client(mode)
                self.add(mode, agent="demo")
                self.rejected("BLOCKED", self.flow.dispatch, mode, "r1", timeout=1 if mode == "timeout" else 10)
                row = self.row(mode)
                self.assertEqual(row["status"], "BLOCKED")
                self.assertIn(reason, row["last"]["note"])
                self.flow.resume(mode, row["attempt"], "客户端已退出", stopped=True, stop=True)
                self.assertEqual(self.row(mode)["status"], "STOPPED")

    def test_invalid_config_and_args_do_not_start(self):
        os.environ["AGENTFLOW_ACP_DEMO"] = '["relative.exe"]'
        self.assertEqual(agents.agents()["demo"]["mode"], "unavailable")
        self.add(agent="demo")
        self.rejected("BAD_CLIENT", self.flow.dispatch, "t", "r1")
        self.client("write")
        self.rejected("TIMEOUT", self.flow.dispatch, "t", "r1", timeout=0)
        self.assertEqual(self.row()["status"], "READY")
        self.assertFalse((self.root / "workspace").exists())

    def test_cli_utf8_and_no_import_side_effects(self):
        cmd = [sys.executable, "-B", "-X", "utf8"]
        script = f"import sys; sys.path.insert(0,{str(CODE)!r}); import agentflow.__main__"
        subprocess.run(cmd + ["-c", script], cwd=self.root, check=True, timeout=15)
        self.assertEqual(list(self.root.iterdir()), [self.root / "control"])
        def cli(*args):
            return subprocess.run(cmd + ["-m", "agentflow", "--root", str(self.root), *args],
                                  cwd=CODE, capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(json.loads(cli("status").stdout)["project"], "交付示例")
        self.assertEqual(json.loads(cli("status", "unknown").stderr)["error_code"], "NO_TASK")
        self.assertEqual(cli("add", "job", "--agent", "file", "--out", "a/b", "--goal", "整理",
                             "--check", "齐全", "--avoid", "缺项").returncode, 0)
        self.assertEqual(json.loads(cli("dispatch", "job", "--request", "r1").stdout)["status"], "HANDOFF")
