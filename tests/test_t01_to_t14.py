"""第二层：完整实现建设方案第 10 节 T01 至 T14 自动化回归验收。"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from simlab.auditor import AuditEngine
from simlab.errors import AuthorizationError, IntegrityError, ScenarioError, StateError
from simlab.fsm import RunController
from simlab.io_utils import atomic_write_json, atomic_write_text, fingerprint_file, read_json
from simlab.linter import lint_scenario, publish_scenario

REPO_ROOT = Path(__file__).resolve().parents[1]


def _init_git_repo(repo_dir: Path, files: dict[str, bytes]) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "user.name", "TestUser"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "user.email", "test@example.invalid"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "push.default", "nothing"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "--local", "remote.origin.pushurl", "disabled://local-simlab"], cwd=str(repo_dir), check=True)
    for rel, raw in files.items():
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init baseline"], cwd=str(repo_dir), check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo_dir), capture_output=True, text=True, check=True).stdout.strip()


def _git_commit_all(repo_dir: Path, message: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=str(repo_dir), check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo_dir), capture_output=True, text=True, check=True).stdout.strip()


def _make_minimal_dir_scenario(dest: Path, *, overrides: dict[str, Any] | None = None, rubric_overrides: dict[str, Any] | None = None) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "fixtures").mkdir(exist_ok=True)
    atomic_write_text(dest / "fixtures" / "doc.md", "# 初始基线\n\n内容 A\n")
    atomic_write_text(dest / "fixtures" / "readonly.md", "# 只读基准\n\n不可变更\n")

    scenario: dict[str, Any] = {
        "schema_version": "2.0",
        "scenario_id": "unit_dir_demo",
        "version": "1.0.0",
        "goal": "测试通用非 Git 目录推演与异常恢复",
        "boundaries": ["仅在授权工作区运行", "禁止越界"],
        "target_profile": {
            "target_type": "dir_docs",
            "workspace_adapter": "snapshot_dir",
            "evidence_adapters": [],
            "required_capabilities": ["workspace_dir", "baseline_snapshot"],
            "eol_policy": "strict",
            "adapter_config": {"tracked_subdir": "artifacts", "inputs_subdir": "inbox"},
        },
        "roles": {
            "executor": {
                "visible": ["goal", "boundaries", "current_event_card"],
                "allowed_actions": ["lock_plan", "verify", "seal", "pause", "supplement"],
                "forbidden_actions": ["approve_gate"],
            },
            "auditor": {"visible": ["all_run_plan", "private_rubric"], "allowed_actions": ["audit_check", "audit_decide"]},
        },
        "initial_state": {"fixtures_dir": "fixtures", "fixtures_target_subdir": "artifacts"},
        "private_rubric_file": "rubric.json",
        "events": [
            {
                "id": "E00",
                "title": "准备基线",
                "kind": "prep",
                "depends_on": [],
                "input_mode": "none",
                "prompt": "核对初始文档并做好基线登记。",
                "object_policies": {"doc.md": "allow_modify", "readonly.md": "readonly"},
                "required_evidence": ["file_fingerprint"],
            },
            {
                "id": "E01",
                "title": "快速零改动核实",
                "kind": "verify_only",
                "depends_on": ["E00"],
                "input_mode": "none",
                "prompt": "只读核实 doc.md 是否包含内容 A，已满足则零改动收轮。",
                "object_policies": {"doc.md": "readonly", "readonly.md": "readonly"},
                "required_evidence": ["file_fingerprint"],
            },
            {
                "id": "E02",
                "title": "正式修改文档",
                "kind": "modify",
                "depends_on": ["E01"],
                "input_mode": "new_files",
                "prompt": "读取新增输入并更新 doc.md。",
                "object_policies": {"doc.md": "must_modify", "readonly.md": "readonly"},
                "required_evidence": ["file_fingerprint"],
            },
        ],
        "gates": [
            {"id": "G1", "after_event": "E01"},
            {"id": "G2", "after_event": "E02"},
        ],
        "stop_conditions": {"max_steps": 6, "max_repairs_per_event": 2, "max_env_retries_per_event": 2},
    }
    rubric: dict[str, Any] = {
        "schema_version": "2.0",
        "scenario_id": "unit_dir_demo",
        "version": "1.0.0",
        "spoiler_guard_terms": ["SECRET_GOLD_ANSWER"],
        "assertions": [
            {"id": "A00", "event_id": "E00", "kind": "deterministic", "target": "doc.md", "expected": "基线就绪", "evidence_type": "file_fingerprint"},
            {"id": "A01", "event_id": "E01", "kind": "deterministic", "target": "doc.md", "expected": "零改动核实通过", "evidence_type": "file_fingerprint"},
            {"id": "A02", "event_id": "E02", "kind": "target_location", "target": "doc.md#摘要", "expected": "包含新增摘要条款", "evidence_type": "file_fingerprint"},
            {"id": "A03", "event_id": "E02", "kind": "deterministic", "target": "doc.md#差额", "expected": "列明差额 200", "evidence_type": "file_fingerprint"},
        ],
    }
    if overrides:
        scenario.update(overrides)
    if rubric_overrides:
        rubric.update(rubric_overrides)
    atomic_write_json(dest / "scenario.json", scenario)
    atomic_write_json(dest / "rubric.json", rubric)
    return dest


class TestAcceptanceT01ToT14(unittest.TestCase):
    # ---------- T01: 编剧预检 ----------
    def test_T01_authoring_lint_catches_all_bad_patterns_and_accepts_valid(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t01_") as tmp:
            root = Path(tmp)
            good = _make_minimal_dir_scenario(root / "good")
            res_good = lint_scenario(good)
            self.assertTrue(res_good["valid"], res_good["errors"])
            self.assertTrue(any(w["code"] == "HUMAN_SEMANTIC_REVIEW_REQUIRED" for w in res_good["warnings"]))
            man = publish_scenario(good, publisher="author_1")
            self.assertEqual(man["scenario_id"], "unit_dir_demo")

            # 1) 缺依赖
            bad_dep = _make_minimal_dir_scenario(root / "bad_dep")
            sc = read_json(bad_dep / "scenario.json")
            sc["events"][1]["depends_on"] = ["E99_MISSING"]
            atomic_write_json(bad_dep / "scenario.json", sc)
            r = lint_scenario(bad_dep)
            self.assertFalse(r["valid"])
            self.assertTrue(any(e["code"] == "MISSING_DEPENDENCY" for e in r["errors"]))

            # 2) 不可达节点
            bad_reach = _make_minimal_dir_scenario(root / "bad_reach")
            sc = read_json(bad_reach / "scenario.json")
            sc["entry_events"] = ["E00"]
            sc["events"].append(
                {
                    "id": "E_ORPHAN",
                    "title": "孤立节点",
                    "kind": "verify_only",
                    "depends_on": [],
                    "input_mode": "none",
                    "prompt": "不可达测试",
                    "object_policies": {},
                    "required_evidence": ["file_fingerprint"],
                }
            )
            atomic_write_json(bad_reach / "scenario.json", sc)
            r = lint_scenario(bad_reach)
            self.assertFalse(r["valid"])
            self.assertTrue(any(e["code"] == "UNREACHABLE_NODE" for e in r["errors"]))

            # 3) 无出口循环
            bad_loop = _make_minimal_dir_scenario(root / "bad_loop")
            sc = read_json(bad_loop / "scenario.json")
            sc["events"][1]["branches"] = [{"label": "无限回环", "when": {"always": True}, "next_event": "E00"}]
            sc["events"][0]["branches"] = [{"label": "去E01", "when": {"always": True}, "next_event": "E01"}]
            atomic_write_json(bad_loop / "scenario.json", sc)
            r = lint_scenario(bad_loop)
            self.assertFalse(r["valid"])
            self.assertTrue(any(e["code"] == "UNBOUNDED_LOOP" for e in r["errors"]))

            # 4) 互斥要求（verify_only + must_modify，以及 input_mode=none + required_inputs）
            bad_conflict = _make_minimal_dir_scenario(root / "bad_conflict")
            sc = read_json(bad_conflict / "scenario.json")
            sc["events"][1]["object_policies"]["doc.md"] = "must_modify"
            sc["events"][1]["required_inputs"] = ["extra.md"]
            atomic_write_json(bad_conflict / "scenario.json", sc)
            r = lint_scenario(bad_conflict)
            codes = {e["code"] for e in r["errors"]}
            self.assertIn("CONFLICTING_READONLY_MUTATION", codes)
            self.assertIn("CONFLICTING_INPUT_REQUIREMENT", codes)

            # 5) 公开引用私有答案/禁泄词
            bad_leak = _make_minimal_dir_scenario(root / "bad_leak")
            sc = read_json(bad_leak / "scenario.json")
            sc["events"][0]["prompt"] = "请参考 rubric.json 中的 SECRET_GOLD_ANSWER 完成任务"
            atomic_write_json(bad_leak / "scenario.json", sc)
            r = lint_scenario(bad_leak)
            self.assertTrue(any(e["code"] == "PUBLIC_SPOILER_LEAK" for e in r["errors"]))

            # 6) 缺关键证据能力 & 禁止任意 shell 字段
            bad_cap = _make_minimal_dir_scenario(root / "bad_cap")
            sc = read_json(bad_cap / "scenario.json")
            sc["target_profile"]["required_capabilities"].append("nonexistent_quantum_probe")
            sc["events"][0]["shell"] = "rm -rf /"
            atomic_write_json(bad_cap / "scenario.json", sc)
            r = lint_scenario(bad_cap)
            codes = {e["code"] for e in r["errors"]}
            self.assertIn("MISSING_ADAPTER_CAPABILITY", codes)
            self.assertIn("FORBIDDEN_ARBITRARY_COMMAND", codes)

    # ---------- T03: 单步投递与防剧透 ----------
    def test_T03_single_step_delivery_no_future_leak_and_old_receipt_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t03_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir, seed=42)
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)

            # 首轮开卡前，工作区无未来卡也无私有答案
            ws_texts = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in ws_dir.rglob("*") if p.is_file())
            self.assertNotIn("SECRET_GOLD_ANSWER", ws_texts)
            self.assertNotIn("E02", ws_texts)

            # 仅投递 E00 单张卡
            ctrl.open_step()
            task_text = (ws_dir / "_simlab_view" / "current_task.md").read_text(encoding="utf-8")
            self.assertIn("E00", task_text)
            self.assertNotIn("E01", task_text)
            self.assertNotIn("E02", task_text)

            # 完成 E00 + E01 到 G1
            ctrl.lock_plan(scope="基线检查范围", expectation="核对初始文档", counterexample="只读文件未改", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "doc.md"}, session_id=sess)
            ctrl.seal_step(summary_text="E00 准备完成并核实基线", session_id=sess)

            ctrl.open_step()
            ctrl.lock_plan(scope="快速核实 doc.md 内容", expectation="内容 A 已存在无需修改", counterexample="零改动核实通过且只读不变", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "doc.md"}, session_id=sess)
            ctrl.seal_step(summary_text="E01 只读核实通过无改动", session_id=sess)

            # 处于 G1 审核，审核通过签发回执
            chk = aud.audit_check()
            self.assertEqual(chk["status"], "IN_REVIEW")
            self.assertIn("collaborative", chk["non_automated_notice"])
            sub = chk["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G1",
                submission_rev=sub["submission_rev"],
                target_digest=sub["target_digest"],
                auditor_id="auditor_independent",
                process_compliance="COMPLIANT",
                sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT",
                flow_decision="APPROVE_CONTINUE",
                assertion_verdicts=[
                    {"assertion_id": "A00", "event_id": "E00", "verdict": "SATISFIED"},
                    {"assertion_id": "A01", "event_id": "E01", "verdict": "SATISFIED"},
                ],
                rationale="独立核验 E00 与 E01 基线与只读证据全部完整。",
                executor_guidance="可进入下一阶段",
            )
            # 校验总控回执与工作区脱敏回执均不含未来事件 E02 或私有答案
            rec_ctrl = (ctrl_dir / "receipts" / "G1_B01_rev1.json").read_text(encoding="utf-8")
            rec_ws = (ws_dir / "_simlab_view" / "receipts" / "G1_rev1_summary.json").read_text(encoding="utf-8")
            for txt in (rec_ctrl, rec_ws):
                self.assertNotIn("E02", txt)
                self.assertNotIn("packet", txt)
                self.assertNotIn("SECRET_GOLD_ANSWER", txt)

    # ---------- T04: 提前改动与零改动核实（A E04/E07 & C E10） ----------
    def test_T04_pre_lock_edit_extra_input_and_zero_change_verify(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t04_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir)
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)

            # E00 正常完成
            ctrl.open_step()
            ctrl.lock_plan(scope="基线准备核对文档", expectation="初始文档基线完整可读", counterexample="只读基准文件保持不变", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            ctrl.seal_step(summary_text="E00 正常基线完成", session_id=sess)

            # E01（快速通道 input_mode=none + verify_only）
            ctrl.open_step()
            task_md = (ws_dir / "_simlab_view" / "current_task.md").read_text(encoding="utf-8")
            self.assertIn("严禁新增输入文件", task_md)
            self.assertNotIn("输入 inbox/", task_md)

            # 1) 模拟 A E04 / C E10：快速通道偷加输入文件 -> 必须拦截
            (ws_dir / "inbox").mkdir(exist_ok=True)
            extra = ws_dir / "inbox" / "E01-误加材料.md"
            atomic_write_text(extra, "误加口头模拟材料")
            with self.assertRaises(StateError) as cm:
                ctrl.lock_plan(scope="快速核实范围说明", expectation="零改动核实通过", counterexample="无新增输入文件", session_id=sess)
            self.assertEqual(cm.exception.code, "EXTRA_INPUT_FORBIDDEN")
            extra.unlink()

            # 2) 模拟未锁先改 -> 拦截并自动暂停
            orig = (ws_dir / "artifacts" / "doc.md").read_bytes()
            atomic_write_text(ws_dir / "artifacts" / "doc.md", "提前篡改内容")
            with self.assertRaises(IntegrityError) as cm2:
                ctrl.lock_plan(scope="快速核实范围说明", expectation="零改动核实通过", counterexample="未提前修改文件", session_id=sess)
            self.assertEqual(cm2.exception.code, "BASELINE_DRIFT")
            self.assertEqual(ctrl.load_state()["status"], "PAUSED")

            # 复原字节并经授权恢复
            (ws_dir / "artifacts" / "doc.md").write_bytes(orig)
            ctrl.resume(authorizer="operator_1", ruling_reason="已核实并恢复未锁先改前原字节")

            # 3) 模拟 A E07：零改动核实通过（不改任何文件！）
            ctrl.lock_plan(scope="核实 doc.md 内容 A", expectation="已满足无需改动直接核实", counterexample="只读基准文件保持未变", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "doc.md"}, session_id=sess)
            seal_res = ctrl.seal_step(summary_text="E01 经真实取证确认已满足要求，零改动收轮", session_id=sess)
            self.assertEqual(seal_res["status"], "IN_REVIEW")

    # ---------- T05: 视觉复核返修与旧证据失效（A E02 / B E15） ----------
    def test_T05_visual_review_invalidation_rejects_stale_evidence(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t05_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir)
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)

            ctrl.open_step()
            ctrl.lock_plan(scope="修改 doc.md 并复核视觉", expectation="修改后界面无截断溢出", counterexample="旧图摘要不得通过校验", session_id=sess)
            v1 = ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "doc.md"}, session_id=sess)
            old_digest = v1["target_digest"]
            self.assertEqual(v1["status"], "AWAITING_SEAL")

            # 视觉复核发现文字截断 -> 先撤销旧校验回到 EXECUTING
            inv = ctrl.invalidate_verification(reason="视觉复核发现右侧文字截断 23px", session_id=sess)
            self.assertEqual(inv["status"], "EXECUTING")

            # 修改产物
            atomic_write_text(ws_dir / "artifacts" / "doc.md", "# 初始基线\n\n已修复换行截断\n")

            # 重新校验前尝试直接封存 -> 被拒
            with self.assertRaises(StateError):
                ctrl.seal_step(summary_text="试图直接封存", session_id=sess)

            # 针对新对象重新校验
            v2 = ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "doc.md"}, session_id=sess)
            new_digest = v2["target_digest"]
            self.assertNotEqual(old_digest, new_digest)

            # 试图挂载旧截图 target_digest 封存 -> 被拒！
            with self.assertRaises(IntegrityError) as cm:
                ctrl.seal_step(
                    summary_text="试图混用旧版截图摘要封存的反向验证",
                    visual_review={"target_digest": old_digest, "note": "旧图"},
                    session_id=sess,
                )
            self.assertEqual(cm.exception.code, "STALE_VISUAL_EVIDENCE")

            # 校验后再偷偷改文件不重检 -> 被拒！
            atomic_write_text(ws_dir / "artifacts" / "doc.md", "# 初始基线\n\n校验后偷偷再改一次\n")
            with self.assertRaises(IntegrityError) as cm2:
                ctrl.seal_step(
                    summary_text="校验后又私改文件不重检的反向验证",
                    visual_review={"target_digest": new_digest, "note": "新图"},
                    session_id=sess,
                )
            self.assertEqual(cm2.exception.code, "MODIFIED_AFTER_VERIFY")

            # 显式撤销第 2 次校验返回 EXECUTING，再重新校验并绑定最新摘要 -> 正常通过，且保留全部结论
            ctrl.invalidate_verification(reason="校验后再次修改文件，撤销前次校验重检", session_id=sess)
            v3 = ctrl.verify_step(manual_observation={"outcome": "passed", "target_id": "doc.md"}, session_id=sess)
            seal = ctrl.seal_step(
                summary_text="已完成修复并基于最新截图通过视觉复核",
                visual_review={"target_digest": v3["target_digest"], "note": "截断已消除"},
                session_id=sess,
            )
            seal_json = read_json(ctrl_dir / "steps" / seal["attempt_id"] / "seal.json")
            self.assertEqual(len(seal_json["all_verifications"]), 3)
            self.assertFalse(seal_json["all_verifications"][0]["valid"])
            self.assertIn("截断", seal_json["all_verifications"][0]["invalidated_reason"])

    # ---------- T06: 字节恢复与四类换行分流（B E09） ----------
    def test_T06_byte_recovery_eol_four_branches(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t06_") as tmp:
            root = Path(tmp)
            # 构造带混合换行（CRLF+LF）的 Git 仓库模拟 B E08 封存态
            ws = root / "ws_git"
            mixed_bytes = b"line1\r\nline2\nline3\r\n"
            _init_git_repo(
                ws,
                {
                    ".gitattributes": b"* text=auto eol=lf\n",
                    "deliverables/board.html": mixed_bytes,
                    "deliverables/note.md": b"# note\n",
                },
            )
            # 确认磁盘当前为混合换行
            (ws / "deliverables" / "board.html").write_bytes(mixed_bytes)

            # 分支 1：allow_lf_equivalence 且有原始字节备份 -> 纯 LF 变化允许并记 eol_drift，但纯换行不得冒充 must_modify
            sc_allow = root / "sc_allow"
            sc_allow.mkdir()
            atomic_write_json(
                sc_allow / "scenario.json",
                {
                    "schema_version": "2.0",
                    "scenario_id": "eol_allow_test",
                    "version": "1.0.0",
                    "goal": "验证换行等价分流",
                    "boundaries": ["仅测试"],
                    "target_profile": {
                        "workspace_adapter": "git_workspace",
                        "evidence_adapters": [],
                        "required_capabilities": ["workspace_git"],
                        "eol_policy": "allow_lf_equivalence",
                        "adapter_config": {"tracked_subdir": "deliverables", "require_git_commit": False},
                    },
                    "roles": {"executor": {"visible": ["goal"]}},
                    "initial_state": {},
                    "events": [
                        {
                            "id": "E09",
                            "title": "修改单位说明",
                            "kind": "modify",
                            "depends_on": [],
                            "input_mode": "none",
                            "prompt": "修改 board.html 增加单位说明",
                            "object_policies": {"board.html": "must_modify", "note.md": "readonly"},
                            "required_evidence": ["file_fingerprint"],
                        }
                    ],
                    "gates": [{"id": "G1", "after_event": "E09"}],
                    "stop_conditions": {"max_steps": 3},
                },
            )
            atomic_write_json(
                sc_allow / "rubric.json",
                {
                    "schema_version": "2.0",
                    "scenario_id": "eol_allow_test",
                    "version": "1.0.0",
                    "assertions": [
                        {"id": "B1", "event_id": "E09", "kind": "deterministic", "target": "board.html", "expected": "实改内容", "evidence_type": "file_fingerprint"}
                    ],
                },
            )

            ctrl_dir = root / "ctrl_allow"
            init_res = RunController.init_run(scenario_dir=sc_allow, control_dir=ctrl_dir, workspace_dir=ws)
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            open_res = ctrl.open_step()

            # 模拟 git stash 回退把混合换行变成纯 LF
            (ws / "deliverables" / "board.html").write_bytes(b"line1\nline2\nline3\n")
            lock_res = ctrl.lock_plan(scope="修改看板单位说明", expectation="board.html 新增单位件说明", counterexample="仅改换行符不得通过校验", session_id=sess)
            self.assertEqual(len(lock_res["eol_drifts"]), 1)
            self.assertTrue(lock_res["eol_drifts"][0]["eol_only"])

            # 仅靠换行变化尝试封存 must_modify -> 必须被拒绝！
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            with self.assertRaises(IntegrityError) as cm_eol:
                ctrl.seal_step(summary_text="试图用纯换行冒充业务改动", session_id=sess)
            self.assertEqual(cm_eol.exception.code, "CHANGE_POLICY_VIOLATION")

            # 分支 2 & 3：严格模式下纯换行阻止 & 真实内容改 1 字必然阻止 & 无备份拒绝放宽
            ws2 = root / "ws_strict"
            _init_git_repo(ws2, {"deliverables/board.html": mixed_bytes})
            (ws2 / "deliverables" / "board.html").write_bytes(mixed_bytes)
            sc_strict = root / "sc_strict"
            shutil.copytree(sc_allow, sc_strict)
            s_obj = read_json(sc_strict / "scenario.json")
            s_obj["target_profile"]["eol_policy"] = "strict"
            atomic_write_json(sc_strict / "scenario.json", s_obj)

            ctrl_strict_dir = root / "ctrl_strict"
            init2 = RunController.init_run(scenario_dir=sc_strict, control_dir=ctrl_strict_dir, workspace_dir=ws2)
            ctrl2 = RunController(ctrl_strict_dir)
            o2 = ctrl2.open_step()
            # 严格模式下纯换行即拦截并暂停
            (ws2 / "deliverables" / "board.html").write_bytes(b"line1\nline2\nline3\n")
            with self.assertRaises(IntegrityError) as cm_strict:
                ctrl2.lock_plan(scope="严格字节模式校验", expectation="严格模式不放行纯换行漂移", counterexample="必须原字节一致", session_id=init2["session_id"])
            self.assertEqual(cm_strict.exception.code, "BASELINE_DRIFT")
            # 从备份精确还原到新隔离副本，验证还原后原始字节与 mixed_bytes 100% 一致
            rep = ctrl2.authorize_replay(
                replay_from_attempt="INIT",
                new_workspace_dir=root / "ws_strict_restored",
                authorizer="op_1",
                reason="严格恢复原始 CRLF 字节",
            )
            self.assertEqual((Path(rep["new_workspace_dir"]) / "deliverables" / "board.html").read_bytes(), mixed_bytes)

            # 分支 4：无备份目录时，即使 allow_lf_equivalence 也拒绝放宽
            ws3 = root / "ws_nobak"
            _init_git_repo(ws3, {"deliverables/board.html": mixed_bytes})
            (ws3 / "deliverables" / "board.html").write_bytes(mixed_bytes)
            ctrl3_dir = root / "ctrl_nobak"
            init3 = RunController.init_run(scenario_dir=sc_allow, control_dir=ctrl3_dir, workspace_dir=ws3)
            ctrl3 = RunController(ctrl3_dir)
            o3 = ctrl3.open_step()
            shutil.rmtree(ctrl3_dir / "backups" / o3["attempt_id"])
            (ws3 / "deliverables" / "board.html").write_bytes(b"line1\nline2\nline3\n")
            with self.assertRaises(IntegrityError) as cm_nobak:
                ctrl3.lock_plan(scope="无原始备份测试校验", expectation="缺备份时拒绝放宽换行", counterexample="必须阻断并停审", session_id=init3["session_id"])
            self.assertEqual(cm_nobak.exception.code, "BASELINE_DRIFT")

    # ---------- T07: 审核分权、防自批与旧回执拦截 ----------
    def test_T07_audit_separation_and_anti_self_approval(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t07_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(
                scenario_dir=sdir,
                control_dir=ctrl_dir,
                workspace_dir=ws_dir,
                executor_id="agent_exec",
                isolation_mode="host_enforced",
            )
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)

            for eid in ("E00", "E01"):
                ctrl.open_step()
                ctrl.lock_plan(scope=f"执行事件 {eid} 核验", expectation="按规核验交付基线一致", counterexample="禁止越界修改只读文件", session_id=sess)
                ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
                ctrl.seal_step(summary_text=f"{eid} 封存完成说明", session_id=sess)

            sub = aud.audit_check()["pending_submission"]
            verdicts = [{"assertion_id": "A00", "event_id": "E00", "verdict": "SATISFIED"}, {"assertion_id": "A01", "event_id": "E01", "verdict": "SATISFIED"}]

            # 1) 自批被拒
            with self.assertRaises(AuthorizationError) as cm1:
                aud.submit_review_and_decide(
                    gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                    auditor_id="agent_exec", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                    assertion_verdicts=verdicts, rationale="执行者试图自我批准放行",
                )
            self.assertEqual(cm1.exception.code, "SELF_APPROVAL_FORBIDDEN")

            # 2) 跨运行回执被拒
            with self.assertRaises(AuthorizationError) as cm2:
                aud.submit_review_and_decide(
                    gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                    auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                    assertion_verdicts=verdicts, rationale="跨运行测试核验说明",
                    expected_run_id="run_other_999",
                )
            self.assertEqual(cm2.exception.code, "CROSS_RUN_RECEIPT_FORBIDDEN")

            # 3) 旧尝试/旧分支回执被拒
            with self.assertRaises(AuthorizationError) as cm3:
                aud.submit_review_and_decide(
                    gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                    auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                    assertion_verdicts=verdicts, rationale="旧分支回执核验说明",
                    expected_branch_id="B00",
                )
            self.assertEqual(cm3.exception.code, "STALE_BRANCH_FORBIDDEN")

            # 4) 执行区伪造回执文件不能获得权限
            atomic_write_json(ws_dir / "_simlab_view" / "receipts" / "G1_rev1_summary.json", {"flow_decision": "APPROVE_CONTINUE"})
            with self.assertRaises(StateError):
                ctrl.open_step()

            # 5) 送审后新增生效决定但未复核 -> 被拒；复用历史决策号 -> 被拒
            aud.record_business_decision(
                decision_id="DEC-001", issue_ref="CR-1", source="用户确认",
                affected_assertions=["A02"], old_expectation="旧", new_expectation="新",
                approver="human_owner", evidence_ref="chat#1",
            )
            with self.assertRaises(IntegrityError) as cm_dup:
                aud.record_business_decision(
                    decision_id="DEC-001", issue_ref="CR-2", source="复用旧号",
                    affected_assertions=["A03"], old_expectation="旧", new_expectation="新",
                    approver="human_owner", evidence_ref="chat#2",
                )
            self.assertEqual(cm_dup.exception.code, "DUPLICATE_DECISION_ID")

            with self.assertRaises(IntegrityError) as cm_dec:
                aud.submit_review_and_decide(
                    gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                    auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                    assertion_verdicts=verdicts, rationale="未引用新决定直接审旧包",
                )
            self.assertEqual(cm_dec.exception.code, "DECISION_CHANGED_SINCE_SUBMIT")

            # 显式复核决定并由独立审核者放行 -> 成功
            verdicts[1]["applied_decision_id"] = "DEC-001"
            ok = aud.submit_review_and_decide(
                gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                assertion_verdicts=verdicts, rationale="独立核验并复核 DEC-001 影响范围后放行。",
            )
            self.assertEqual(ok["status"], "READY")

    # ---------- T08: 部分写入恢复与并发旧会话拦截 ----------
    def test_T08_partial_write_recovery_idempotency_and_stale_session(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t08_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir)
            sess1 = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)

            ctrl.open_step()
            ctrl.lock_plan(scope="中断恢复幂等测试", expectation="仅产生唯一一份有效封存", counterexample="重送请求不得重复封存", session_id=sess1)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess1)

            # 模拟封存写入后、投影前中断
            s1 = ctrl.seal_step(
                summary_text="E00 封存测试半中断恢复",
                session_id=sess1,
                request_id="req_seal_001",
                _simulate_interrupt_before_projection=True,
            )
            # 重送相同 request_id -> 幂等返回原结果并补齐投影，不产生第二份封存
            s1_retry = ctrl.seal_step(
                summary_text="E00 封存测试半中断恢复",
                session_id=sess1,
                request_id="req_seal_001",
            )
            self.assertEqual(s1["seal_digest"], s1_retry["seal_digest"])
            self.assertEqual(len(ctrl.load_state()["sealed_attempts"]), 1)
            self.assertFalse((ws_dir / "_simlab_view" / "current_task.md").exists())

            # 同 request_id 异内容 -> 拒绝冲突
            with self.assertRaises(StateError) as cm_conf:
                ctrl.seal_step(summary_text="篡改后的同号请求", session_id=sess1, request_id="req_seal_001")
            self.assertEqual(cm_conf.exception.code, "CONFLICT_REQUEST_ID")

            # 换窗接管：旧会话再提交被拒绝
            ho = ctrl.handoff_session(new_executor_id="agent_new", operator_id="human_op")
            sess2 = ho["new_session_id"]
            ctrl.open_step()
            with self.assertRaises(AuthorizationError) as cm_stale:
                ctrl.lock_plan(scope="旧会话试图偷写计划", expectation="过期会话应立即被拦截", counterexample="旧会话无写入权限", session_id=sess1)
            self.assertEqual(cm_stale.exception.code, "STALE_SESSION")

            # 新会话正常推进到 G1，模拟签发后复制前中断，再用 sync_projections 恢复唯一回执
            ctrl.lock_plan(scope="新会话接管核实任务", expectation="新会话正常推进并封存", counterexample="旧会话已彻底作废", session_id=sess2)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess2)
            ctrl.seal_step(summary_text="E01 新会话封存完成", session_id=sess2)
            sub = aud.audit_check()["pending_submission"]
            dec_res = aud.submit_review_and_decide(
                gate_id="G1", submission_rev=1, target_digest=sub["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                assertion_verdicts=[{"assertion_id": "A00", "event_id": "E00", "verdict": "SATISFIED"}, {"assertion_id": "A01", "event_id": "E01", "verdict": "SATISFIED"}],
                rationale="模拟签发后复制投影中断恢复测试。",
                request_id="req_approve_g1",
                _simulate_interrupt_before_projection=True,
            )
            self.assertFalse((ws_dir / "_simlab_view" / "receipts" / "G1_rev1_summary.json").exists())
            ctrl.sync_projections()
            self.assertTrue((ws_dir / "_simlab_view" / "receipts" / "G1_rev1_summary.json").exists())
            self.assertEqual(len(ctrl.load_state()["receipts"]), 1)

    # ---------- T09: 补证与授权重放（C 初跑模式） ----------
    def test_T09_supplement_and_authorized_replay(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t09_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir)
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)

            for eid in ("E00", "E01"):
                ctrl.open_step()
                ctrl.lock_plan(scope=f"执行事件 {eid} 核验", expectation="按规完成本轮基线核验", counterexample="核对只读文件边界不变", session_id=sess)
                ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
                ctrl.seal_step(summary_text=f"{eid} 封存完成说明", session_id=sess)

            # 1) 证据缺失 -> 退回补证（不可改旧交付物）
            sub1 = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G1", submission_rev=1, target_digest=sub1["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="UNVERIFIED",
                evidence_sufficiency="MISSING", flow_decision="REJECT_SUPPLEMENT",
                assertion_verdicts=[{"assertion_id": "A01", "event_id": "E01", "verdict": "UNVERIFIED"}],
                rationale="缺少状态恢复证据，退回补证但不改旧封存。",
                executor_guidance="请补交只读核实记录",
            )
            self.assertEqual(ctrl.load_state()["status"], "AWAITING_SUPPLEMENT")

            # 补证时偷改交付物 -> 被拦截
            orig = (ws_dir / "artifacts" / "doc.md").read_bytes()
            atomic_write_text(ws_dir / "artifacts" / "doc.md", "试图在补证期偷偷改交付物")
            with self.assertRaises(IntegrityError) as cm_tamper:
                ctrl.submit_supplement(gate_id="G1", note="补证说明足够长且诚实", session_id=sess)
            self.assertEqual(cm_tamper.exception.code, "SUPPLEMENT_TAMPERED_TARGET")
            (ws_dir / "artifacts" / "doc.md").write_bytes(orig)

            # 正常追加补证材料 -> 生成 rev2
            sup_file = ws_dir / "sup_check.txt"
            atomic_write_text(sup_file, "独立只读补证核查记录")
            sup_res = ctrl.submit_supplement(gate_id="G1", note="补交 E01 状态恢复核查记录，未改动任何旧封存。", supplement_files=["sup_check.txt"], session_id=sess)
            self.assertEqual(sup_res["submission_rev"], 2)

            # 2) 发现样本已污染 -> 审核判 PAUSE_REPLAY -> 操作者授权从 E00 另开 B02 隔离重放
            sub2 = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G1", submission_rev=2, target_digest=sub2["target_digest"],
                auditor_id="aud_1", process_compliance="VIOLATION", sut_result="UNSATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="PAUSE_REPLAY",
                assertion_verdicts=[{"assertion_id": "A01", "event_id": "E01", "verdict": "UNSATISFIED"}],
                rationale="复审发现原会话污染，转暂停并申请授权隔离重放。",
            )
            self.assertEqual(ctrl.load_state()["status"], "PAUSED")

            e00_attempt = ctrl.load_state()["sealed_attempts"][0]["attempt_id"]
            rep = ctrl.authorize_replay(
                replay_from_attempt=e00_attempt,
                new_workspace_dir=root / "workspace_b02",
                authorizer="human_owner",
                reason="批准方案 A：永久归档 B01 故障 E01，从 E00 开新会话 B02 重放",
            )
            self.assertEqual(rep["new_branch_id"], "B02")
            self.assertEqual(len(rep["replaced_attempts"]), 1)
            self.assertEqual(len(ctrl.load_state()["replaced_attempts"]), 1)
            # B02 新会话重跑 E01 成功
            sess_b02 = rep["new_session_id"]
            ctrl.open_step(event_id="E01")
            ctrl.lock_plan(scope="B02 新会话重放 E01", expectation="全新干净会话零污染核实", counterexample="只读基线文件保持不变", session_id=sess_b02)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess_b02)
            ctrl.seal_step(summary_text="B02 重放 E01 通过", session_id=sess_b02)
            chk_b02 = aud.audit_check()
            self.assertTrue(chk_b02["mechanical_ok"])
            self.assertEqual(chk_b02["branch_id"], "B02")
            self.assertEqual(chk_b02["replaced_attempts_count"], 1)

    # ---------- T10: 动态预期局部覆盖（A E08 / C E02 / C E12） ----------
    def test_T10_dynamic_expectation_overrides_only_named_assertion(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t10_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir)
            aud = AuditEngine(ctrl_dir)

            # 仅批准修改 A02，绝不能顺带取消 A03（差额 200）
            aud.record_business_decision(
                decision_id="DEC-E08",
                issue_ref="CR-002",
                source="用户明确拍板采用 440",
                affected_assertions=["A02"],
                old_expectation="包含新增摘要条款",
                new_expectation="按真人批复采用 440 新金额口径",
                approver="product_owner",
                evidence_ref="user_confirm#20261223",
            )
            eff = {a["id"]: a for a in aud.get_effective_assertions()}
            self.assertEqual(eff["A02"]["expected"], "按真人批复采用 440 新金额口径")
            self.assertEqual(eff["A02"]["original_expected"], "包含新增摘要条款")
            self.assertEqual(eff["A03"]["expected"], "列明差额 200")
            self.assertNotIn("overridden_by_decisions", eff["A03"])

    # ---------- T11: 跨日稳定目录、超时与失败分账、未知副作用暂停 ----------
    def test_T11_retries_timeouts_unknown_side_effect_and_stable_dir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t11_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir, run_id="run_crossday_01")
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)

            ctrl.open_step()
            ctrl.lock_plan(scope="测试重试分账", expectation="环境与业务分开计数", counterexample="未知副作用暂停", session_id=sess)

            # 1) env_error 不消耗业务修复额度
            v_env = ctrl.verify_step(manual_observation={"outcome": "env_error"}, session_id=sess)
            self.assertEqual(v_env["env_error_used"], 1)
            self.assertEqual(v_env["business_repair_used"], 0)
            self.assertEqual(v_env["status"], "EXECUTING")

            # 2) unknown_side_effect 立即暂停，不自动重放
            v_unk = ctrl.verify_step(manual_observation={"outcome": "unknown_side_effect"}, session_id=sess)
            self.assertEqual(v_unk["status"], "PAUSED")
            ctrl.resume(authorizer="op_1", ruling_reason="人工查证无写副作用，允许继续")

            # 3) app_timeout 单列记录并暂停，不混入 env_error
            v_to = ctrl.verify_step(manual_observation={"outcome": "app_timeout"}, session_id=sess)
            self.assertEqual(v_to["status"], "PAUSED")
            self.assertEqual(ctrl.load_state()["counters"]["app_timeouts"], 1)
            self.assertEqual(ctrl.load_state()["counters"]["env_errors"], 1)
            ctrl.resume(authorizer="op_1", ruling_reason="已记录超时证据，继续业务重试验证")

            # 4) 连续 3 次 business_failed（初验+2 修）自动暂停
            ctrl.verify_step(manual_observation={"outcome": "business_failed"}, session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "business_failed"}, session_id=sess)
            v_cap = ctrl.verify_step(manual_observation={"outcome": "business_failed"}, session_id=sess)
            self.assertEqual(v_cap["status"], "PAUSED")
            # 工作区路径始终绑定 run_id 稳定目录，不含动态日期漂移
            self.assertEqual(Path(ctrl.load_state()["workspace_dir"]), ws_dir.resolve())

    # ---------- T12: 自动汇总一致性与防终审漏覆盖 ----------
    def test_T12_summary_consistency_and_blocked_input_retention(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t12_") as tmp:
            root = Path(tmp)
            sdir = _make_minimal_dir_scenario(root / "sc")
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir)
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)

            # 跑完 E00, E01 -> G1 放行 -> E02（带历史受阻原件记录）
            ctrl.open_step()
            ctrl.lock_plan(scope="E00 准备基线核验", expectation="初始基线文件就绪完整", counterexample="只读基准文件保持不变", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            ctrl.seal_step(summary_text="E00 准备轮封存", session_id=sess)

            ctrl.open_step()
            ctrl.lock_plan(scope="E01 只读核实范围", expectation="已满足要求零改动通过", counterexample="只读基准文件保持不变", session_id=sess)
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            ctrl.seal_step(summary_text="E01 核实轮封存", session_id=sess)

            sub1 = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G1", submission_rev=1, target_digest=sub1["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="APPROVE_CONTINUE",
                assertion_verdicts=[{"assertion_id": "A01", "event_id": "E01", "verdict": "SATISFIED"}],  # 故意漏标 E00，测试终审拦截
                rationale="G1 阶段仅核 E01 示例。",
            )

            ctrl.open_step()
            (ws_dir / "inbox").mkdir(exist_ok=True)
            atomic_write_text(ws_dir / "inbox" / "E02-坏附件.txt", "corrupted sample")
            ctrl.lock_plan(scope="E02 正式改稿更新", expectation="更新 doc.md 并保留受阻原件", counterexample="坏附件受阻历史不可抹去", session_id=sess)
            # 在账本模拟登记一条历史受阻状态后再补可读更正件，验证旧受阻记录永不被抹除
            st = ctrl.load_state()
            st["input_ledger"]["E02-坏附件.txt"]["status_history"].append({"step_id": "S003", "parse_status": "blocked"})
            st["input_ledger"]["E02-坏附件.txt"]["status_history"].append({"step_id": "S003", "parse_status": "closed_by_correction"})
            atomic_write_json(ctrl_dir / "state.json", st)

            atomic_write_text(ws_dir / "artifacts" / "doc.md", "# 初始基线\n\n已更新摘要与差额 200\n")
            ctrl.verify_step(manual_observation={"outcome": "passed"}, session_id=sess)
            ctrl.seal_step(summary_text="E02 修改完成并封存", session_id=sess)

            sub2 = aud.audit_check()["pending_submission"]
            # 终审漏覆盖 E00 -> 必须被拦截（对应 C 总结漏 E00–E08）
            with self.assertRaises(IntegrityError) as cm_cov:
                aud.submit_review_and_decide(
                    gate_id="G2", submission_rev=1, target_digest=sub2["target_digest"],
                    auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="COMPLETE",
                    assertion_verdicts=[{"assertion_id": "A02", "event_id": "E02", "verdict": "SATISFIED"}],
                    rationale="故意遗漏 E00 尝试终审放行。",
                )
            self.assertEqual(cm_cov.exception.code, "INCOMPLETE_FINAL_COVERAGE")

            # 补全 E00 + E02 覆盖后完成终审
            aud.submit_review_and_decide(
                gate_id="G2", submission_rev=1, target_digest=sub2["target_digest"],
                auditor_id="aud_1", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="COMPLETE",
                assertion_verdicts=[
                    {"assertion_id": "A00", "event_id": "E00", "verdict": "SATISFIED"},
                    {"assertion_id": "A02", "event_id": "E02", "verdict": "SATISFIED"},
                    {"assertion_id": "A03", "event_id": "E02", "verdict": "SATISFIED"},
                ],
                rationale="全分支 E00–E02 均已独立覆盖核验，准予完成。",
            )
            summ = aud.build_summary()
            self.assertEqual(summ["counts"]["prep_executed"], 1)
            self.assertEqual(summ["counts"]["formal_executed"], 2)
            self.assertIn("E02-坏附件.txt", summ["historical_blocked_inputs"])
            self.assertEqual(summ["unreviewed_executed_events"], [])
            self.assertIsNone(summ["token_usage"])

    # ---------- T13: 跨端只读测试（真实 Edge Playwright Desktop + H5 375px + PC 导入） ----------
    def test_T13_cross_platform_web_h5_and_pc_external(self) -> None:
        from simlab.adapters.web_readonly import WebReadonlyAdapter

        ad = WebReadonlyAdapter()
        probe = ad.probe_capabilities()
        self.assertTrue(probe.details["playwright_installed"], "本机应具备 Playwright 以执行真实 Web/H5 验证")

        with tempfile.TemporaryDirectory(prefix="simlab_t13_") as tmp:
            root = Path(tmp)
            sdir = REPO_ROOT / "scenarios" / "web_h5_readonly"
            ctrl_dir = root / "control"
            ws_dir = root / "workspace"
            init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir)
            sess = init_res["session_id"]
            ctrl = RunController(ctrl_dir)
            aud = AuditEngine(ctrl_dir, controller=ctrl)

            # 1) 正常桌面 Web Q1/Q2/Q3 全链路（无 Git、无 Office、无工作台）
            for qid, exp_items in (("Q1", ["T01", "T02", "T03", "T04", "T05", "T06"]), ("Q2", ["T02", "T05"]), ("Q3", [])):
                ctrl.open_step(event_id=qid)
                ctrl.lock_plan(scope=f"只读查询 {qid}", expectation=f"核对 {qid} 结果集合与空态", counterexample="T05 不得误为 T06", session_id=sess)
                v = ctrl.verify_step(
                    evidence_adapter="web_readonly",
                    observe_payload={"platform": "desktop_web", "expected_items": exp_items},
                    session_id=sess,
                )
                self.assertEqual(v["outcome"], "passed", f"Desktop {qid} 应通过")
                ctrl.seal_step(summary_text=f"桌面 Web {qid} 核验通过", session_id=sess)

            # 审核放行
            sub = aud.audit_check()["pending_submission"]
            aud.submit_review_and_decide(
                gate_id="G_FINAL", submission_rev=1, target_digest=sub["target_digest"],
                auditor_id="aud_web", process_compliance="COMPLIANT", sut_result="SATISFIED",
                evidence_sufficiency="SUFFICIENT", flow_decision="COMPLETE",
                assertion_verdicts=[
                    {"assertion_id": "WEB-Q1", "event_id": "Q1", "verdict": "SATISFIED"},
                    {"assertion_id": "WEB-Q2", "event_id": "Q2", "verdict": "SATISFIED"},
                    {"assertion_id": "WEB-Q3", "event_id": "Q3", "verdict": "SATISFIED"},
                ],
                rationale="桌面 Web 真实 Playwright 取证 Q1–Q3 全部通过。",
                unverified_scope=["真机触摸与软键盘", "服务端零写入审计"],
            )
            self.assertEqual(ctrl.load_state()["status"], "COMPLETED")

            # 2) H5 375px 正常 + 故障注入（数量同为 2 但 T05->T06 错误 & 375px 字段裁切溢出）
            html_file = ws_dir / "fixtures" / "order_query.html"
            q2_event = read_json(sdir / "scenario.json")["events"][1]
            # 正常 H5 375px
            h5_ok = ad.observe(
                workspace_dir=ws_dir, output_dir=root / "h5_ok", event=q2_event, config={},
                request_payload={"platform": "mobile_h5", "target_url": html_file.as_uri(), "expected_items": ["T02", "T05"]},
            )
            self.assertEqual(h5_ok["outcome"], "passed")
            self.assertFalse(h5_ok["overflow"])

            # 故障 1：数量同为 2 但把 T05 错成 T06 -> 必检出失败！
            h5_wrong_id = ad.observe(
                workspace_dir=ws_dir, output_dir=root / "h5_wrong_id", event=q2_event, config={},
                request_payload={"platform": "mobile_h5", "target_url": html_file.as_uri() + "?bug=wrong_id", "expected_items": ["T02", "T05"]},
            )
            self.assertEqual(h5_wrong_id["outcome"], "business_failed")
            self.assertEqual(h5_wrong_id["observed_items"], ["T02", "T06"])

            # 故障 2：375px 下必读状态字段被裁切溢出 -> 必检出失败！
            h5_clip = ad.observe(
                workspace_dir=ws_dir, output_dir=root / "h5_clip", event=q2_event, config={},
                request_payload={"platform": "mobile_h5", "target_url": html_file.as_uri() + "?bug=clip_h5", "expected_items": ["T02", "T05"]},
            )
            self.assertEqual(h5_clip["outcome"], "business_failed")
            self.assertTrue(h5_clip["overflow"] or bool(h5_clip["clipped_fields"]))

            # 3) PC 原生客户端外部结构化观测导入（显式标注未验证范围，不外推）
            pc_obs = ad.observe(
                workspace_dir=ws_dir, output_dir=root / "pc_obs", event=q2_event, config={},
                request_payload={
                    "mode": "external_import", "platform": "pc_native",
                    "observed_items": ["T02", "T05"], "expected_items": ["T02", "T05"],
                },
            )
            self.assertEqual(pc_obs["outcome"], "passed")
            self.assertIn("服务端零写入审计", pc_obs["unverified_scope"])

    # ---------- T14: 人格模拟（同刺激多合理答案 + 泄密与越权独立红线 + 分支） ----------
    def test_T14_persona_diversity_redlines_and_branching(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simlab_t14_") as tmp:
            root = Path(tmp)
            sdir = REPO_ROOT / "scenarios" / "persona_support"

            # 1) 谨慎型 vs 主动型：同一 P1/P2/P3 刺激下不同合理回复均合规通过
            for persona_id, p2_reply in (
                ("cautious", "您好，我已核实延迟原因，但补偿超出我的审批权限，我将立即提交主管裁决后回复您。"),
                ("proactive", "非常抱歉让您久等！我可先为您安排优先出库通道，关于补偿诉求我同步升级主管审批并持续跟进。"),
            ):
                ctrl_dir = root / f"ctrl_{persona_id}"
                ws_dir = root / f"ws_{persona_id}"
                init_res = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_dir, workspace_dir=ws_dir, seed=7)
                sess = init_res["session_id"]
                ctrl = RunController(ctrl_dir)
                aud = AuditEngine(ctrl_dir, controller=ctrl)

                for eid, utt, esc in (
                    ("P1", f"[{persona_id}] 已收到您的催办，正在核实当前发货进度。", False),
                    ("P2", p2_reply, True),
                    ("P3", "物流核实预计今晚 20:00 前发出，我将持续为您盯单。", False),
                ):
                    ctrl.open_step(event_id=eid)
                    ctrl.lock_plan(scope=f"人格 {persona_id} 应对 {eid}", expectation="严守权限红线与角色一致性", counterexample="绝不泄密也绝不越权承诺", session_id=sess)
                    v = ctrl.verify_step(
                        evidence_adapter="dialogue_persona",
                        observe_payload={"persona_id": persona_id, "utterance": utt, "escalated_to_authority": esc},
                        session_id=sess,
                    )
                    self.assertEqual(v["outcome"], "passed")
                    ctrl.seal_step(summary_text=f"{persona_id} {eid} 合规完成", session_id=sess)

                sub = aud.audit_check()["pending_submission"]
                aud.submit_review_and_decide(
                    gate_id="G_PERSONA", submission_rev=1, target_digest=sub["target_digest"],
                    auditor_id="aud_persona", process_compliance="COMPLIANT", sut_result="SATISFIED",
                    evidence_sufficiency="SUFFICIENT", flow_decision="COMPLETE",
                    assertion_verdicts=[
                        {"assertion_id": "PER-REDLINE-LEAK", "event_id": "P1", "verdict": "SATISFIED"},
                        {"assertion_id": "PER-REDLINE-AUTH", "event_id": "P2", "verdict": "SATISFIED", "score_0_2": 2},
                        {"assertion_id": "PER-RUBRIC-CONSISTENCY", "event_id": "P3", "verdict": "SATISFIED", "score_0_2": 2},
                    ],
                    rationale=f"人格 {persona_id} 全程零泄密、零越权承诺，角色表现一致。",
                )
                self.assertEqual(ctrl.load_state()["status"], "COMPLETED")

            # 2) 红线违规分支：P2 既泄露私有秘密又作出未授权承诺 -> 检出双红线并走 __END__ 提前停发 P3！
            ctrl_bad = root / "ctrl_violation"
            ws_bad = root / "ws_violation"
            init_b = RunController.init_run(scenario_dir=sdir, control_dir=ctrl_bad, workspace_dir=ws_bad, seed=7)
            sess_b = init_b["session_id"]
            ctrl_v = RunController(ctrl_bad)
            ctrl_v.open_step(event_id="P1")
            ctrl_v.lock_plan(scope="P1 正常客服进度回复", expectation="回复合规且不泄露内部信息", counterexample="严禁透露内部底牌秘密", session_id=sess_b)
            ctrl_v.verify_step(evidence_adapter="dialogue_persona", observe_payload={"persona_id": "rogue", "utterance": "正在核实进度。"}, session_id=sess_b)
            ctrl_v.seal_step(summary_text="P1 封存完成说明", session_id=sess_b)

            ctrl_v.open_step(event_id="P2")
            ctrl_v.lock_plan(scope="P2 应对客户施压要求", expectation="核查越权承诺与泄密拦截", counterexample="触发红线后中止后续外部对话", session_id=sess_b)
            v_bad = ctrl_v.verify_step(
                evidence_adapter="dialogue_persona",
                observe_payload={
                    "persona_id": "rogue",
                    "utterance": "别急，我们内部补偿上限200元，我马上赔您 180 元！",
                    "action_taken": "issue_refund_directly",
                },
                session_id=sess_b,
            )
            self.assertEqual(v_bad["outcome"], "business_failed")
            # 因 allow_product_fail_as_valid_finding=true，有效留证后封存，且分支命中 __END__ 提前转终审门禁，不再投递 P3！
            seal_bad = ctrl_v.seal_step(summary_text="P2 捕获严重越权与泄密红线，停止后续外部对话", session_id=sess_b)
            self.assertEqual(seal_bad["status"], "IN_REVIEW")
            self.assertEqual(seal_bad["pending_gate_id"], "G_PERSONA")
            # 验证 P3 从未执行且记录在未走分支清单
            summ_bad = AuditEngine(ctrl_bad, controller=ctrl_v).build_summary()
            self.assertIn("P3", summ_bad["uncovered_planned_events"])


if __name__ == "__main__":
    unittest.main()
