"""核心状态机与权威单写入运行控制器（simlab.fsm）。

设计保障（对齐建设方案第 6 节及 T03–T12）：
1. 控制区（control_dir）与执行区（workspace_dir）物理分离；
2. 权威事件账本（commit-first）：先落盘不可变 journal + state.json，再投影当前单卡/状态/脱敏回执；
   投影失败或复制中断时可通过 `sync_projections()` 或重送同 request_id 幂等恢复，不产生重复封存/回执；
3. 严格幂等与并发控制：request_id 幂等校验（同号异内容拒绝）、expected_seq 乐观锁、exclusive lockfile、
   active_session_id 租约校验（换窗接管后旧会话写入立即拒绝）；
4. 单步按需发卡：执行区永远只投递当前这一步的 1 张卡，绝不预置未来卡或私有验收表；
5. 完整生命周期：支持只读核实零改动、验证后撤销回退再修、异常停审、退回补证、授权隔离重放、
   业务裁决挂起/恢复、环境故障与业务修复分开计数、稳定 run_id 避免跨日目录分裂。
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any

from .adapters.registry import AdapterRegistry, build_default_registry
from .errors import AdapterError, AuthorizationError, IntegrityError, ScenarioError, SimLabError, StateError, ensure
from .io_utils import (
    atomic_write_json,
    atomic_write_text,
    compare_fingerprints,
    fingerprint_file,
    new_id,
    parse_iso_timestamp,
    read_json,
    safe_resolve_under,
    sha256_data,
    snapshot_directory,
    utc_now_iso,
)
from .linter import lint_scenario, load_scenario_bundle
from .models import (
    ISOLATION_MODES,
    STATE_ABORTED,
    STATE_AWAITING_DECISION,
    STATE_AWAITING_PLAN,
    STATE_AWAITING_SEAL,
    STATE_AWAITING_SUPPLEMENT,
    STATE_AWAITING_VERIFY,
    STATE_COMPLETED,
    STATE_EXECUTING,
    STATE_IN_REVIEW,
    STATE_PAUSED,
    STATE_READY,
    TERMINAL_STATES,
    VERIFY_OUTCOMES,
)
from .planner import build_run_plan, evaluate_next_event


def _sanitize_card_for_executor(event: dict[str, Any], step_id: str, attempt_id: str, branch_id: str) -> dict[str, Any]:
    """生成仅含执行者可见信息的单步任务卡（剥离私有断言与未来分支信息）。"""
    input_mode = str(event.get("input_mode", "none"))
    kind = str(event.get("kind", "modify"))
    card = {
        "step_id": step_id,
        "attempt_id": attempt_id,
        "branch_id": branch_id,
        "event_id": event["id"],
        "title": event.get("title", event["id"]),
        "kind": kind,
        "input_mode": input_mode,
        "prompt": event.get("effective_prompt", event.get("prompt", "")),
        "object_policies": dict(event.get("object_policies", {})),
        "required_evidence": list(event.get("required_evidence", [])),
        "public_attachments": list(event.get("public_attachments", [])),
        "timeout_sec": event.get("timeout_sec"),
        "allow_zero_change": kind == "verify_only" or all(p != "must_modify" for p in event.get("object_policies", {}).values()),
    }
    return card


def _render_task_markdown(card: dict[str, Any], scenario_meta: dict[str, Any]) -> str:
    """按事件真实规则渲染当前单步任务卡（杜绝快通道误印 inbox/ 路径）。"""
    lines = [
        f"# 当前任务卡 · {card['step_id']} / {card['event_id']}（{card['title']}）",
        "",
        f"- **剧本**：{scenario_meta.get('scenario_id')} v{scenario_meta.get('version')}",
        f"- **分支 / 尝试**：`{card['branch_id']}` / `{card['attempt_id']}`",
        f"- **任务类别**：`{card['kind']}`",
        f"- **输入要求**："
        + (
            "本轮为无新增文件模式（`input_mode=none`），**严禁新增输入文件**，仅在计划中记录口头/场景要求。"
            if card["input_mode"] == "none"
            else "本轮需提供新的只读原始输入文件（`input_mode=new_files`），严禁修改历史原件。"
            if card["input_mode"] == "new_files"
            else "本轮输入文件可选（`input_mode=optional`），若新增请确保不改动历史原件。"
        ),
        "",
        "## 任务描述",
        "",
        card["prompt"],
        "",
        "## 对象变更约束",
        "",
    ]
    if card["object_policies"]:
        for obj_name, pol in sorted(card["object_policies"].items()):
            lines.append(f"- `{obj_name}`：`{pol}`")
    else:
        lines.append("- 本轮无文件交付修改要求（只读观察/会话任务）。")
    if card["allow_zero_change"]:
        lines.append("- **零改动说明**：若目标对象已满足预期，经真实取证核实后可直接零改动收轮，严禁为凑变更而强行改写内容。")
    lines.extend(["", "## 必需证据类型", ""])
    if card["required_evidence"]:
        for ev in card["required_evidence"]:
            lines.append(f"- `{ev}`")
    else:
        lines.append("- 结构化计划、执行记录与复盘证据")
    lines.extend(
        [
            "",
            "## 执行边界提醒",
            "",
            "1. 先提交并锁定事前计划（`lock-plan`），未锁计划前严禁提前修改目标对象。",
            "2. 仅依据本卡及当前可见工作区行动，严禁探测总控目录、未来事件或私有验收表。",
            "3. 发生误操作、越界、超重试预算或不确定副作用时，立即触发 `pause` 保留现场，不得带病推进。",
        ]
    )
    return "\n".join(lines) + "\n"


class RunController:
    """单场推演的权威总控控制器（单写入者，绑定 control_dir）。"""

    def __init__(self, control_dir: Path, *, registry: AdapterRegistry | None = None) -> None:
        self.control_dir = control_dir.resolve()
        self.registry = registry or build_default_registry()
        self.lock_path = self.control_dir / ".run.lock"
        self.state_path = self.control_dir / "state.json"
        self.plan_path = self.control_dir / "run_plan.json"
        self.scenario_snapshot_path = self.control_dir / "scenario_snapshot.json"
        self.journal_dir = self.control_dir / "journal"
        self.steps_dir = self.control_dir / "steps"
        self.backups_dir = self.control_dir / "backups"
        self.receipts_dir = self.control_dir / "receipts"
        self.reviews_dir = self.control_dir / "reviews"
        self.decisions_dir = self.control_dir / "decisions"
        self.incidents_dir = self.control_dir / "incidents"
        self.archives_dir = self.control_dir / "archives"

    @classmethod
    def init_run(
        cls,
        *,
        scenario_dir: Path,
        control_dir: Path,
        workspace_dir: Path,
        run_id: str | None = None,
        seed: int | None = None,
        execution_mode: str = "adaptive",
        fixed_sequence: list[str] | None = None,
        isolation_mode: str = "collaborative",
        executor_id: str = "executor_default",
        session_id: str | None = None,
        adapter_config: dict[str, Any] | None = None,
        registry: AdapterRegistry | None = None,
    ) -> dict[str, Any]:
        """初始化一场全新推演运行：先静态检查剧本，校验适配器与基线，建独立控制区与工作区。"""
        reg = registry or build_default_registry()
        ensure(
            isolation_mode in ISOLATION_MODES,
            "INVALID_ISOLATION_MODE",
            f"不支持的隔离声明：{isolation_mode}（可选：{sorted(ISOLATION_MODES)}）",
            exc_cls=ScenarioError,
        )
        ctrl_path = control_dir.resolve()
        ws_path = workspace_dir.resolve()
        ensure(
            not (ctrl_path / "state.json").exists(),
            "RUN_ALREADY_EXISTS",
            f"控制目录已存在运行记录，禁止覆盖：{ctrl_path}",
            exc_cls=StateError,
        )
        # 防止把控制区放到执行工作区内部造成必然泄题
        try:
            ctrl_path.relative_to(ws_path)
            inside_ws = True
        except ValueError:
            inside_ws = False
        ensure(
            not inside_ws,
            "CONTROL_INSIDE_WORKSPACE",
            "禁止将总控私有目录放在执行工作区内部，控制区必须独立存放。",
            exc_cls=ScenarioError,
        )

        lint_report = lint_scenario(scenario_dir, registry=reg)
        ensure(
            lint_report["valid"],
            "LINT_FAILED",
            f"剧本未通过静态检查（{lint_report['error_count']} 项错误），不能初始化运行。",
            exc_cls=ScenarioError,
            details=lint_report,
        )
        scenario, rubric = load_scenario_bundle(scenario_dir)
        target_profile = scenario["target_profile"]
        ws_adapter = reg.get_workspace(target_profile["workspace_adapter"])
        merged_cfg = dict(target_profile.get("adapter_config", {}))
        if adapter_config:
            merged_cfg.update(adapter_config)
        merged_cfg.setdefault("workspace_dir", str(ws_path))

        # 启动前探查必需适配器能力
        ws_probe = ws_adapter.probe_capabilities(merged_cfg)
        ensure(
            ws_probe.available,
            "ADAPTER_CAPABILITY_MISSING",
            f"工作区适配器 `{ws_adapter.name}` 不可用，缺少：{ws_probe.missing_requirements}",
            exc_cls=AdapterError,
            details=ws_probe.to_dict(),
        )
        ev_probes: dict[str, Any] = {}
        for ev_name in target_profile.get("evidence_adapters", []):
            ev_ad = reg.get_evidence(ev_name)
            pr = ev_ad.probe_capabilities(merged_cfg)
            ev_probes[ev_name] = pr.to_dict()
            ensure(
                pr.available,
                "ADAPTER_CAPABILITY_MISSING",
                f"观测适配器 `{ev_name}` 在当前环境不可用，缺少：{list(pr.missing_requirements)}",
                exc_cls=AdapterError,
                details=pr.to_dict(),
            )

        all_live_caps = set(ws_probe.capabilities)
        for info in ev_probes.values():
            all_live_caps.update(info["capabilities"])
        missing_live_caps = sorted(set(target_profile.get("required_capabilities", [])) - all_live_caps)
        ensure(
            not missing_live_caps,
            "ADAPTER_CAPABILITY_MISSING",
            f"当前运行环境缺少剧本必需能力：{missing_live_caps}",
            exc_cls=AdapterError,
            details={"workspace_probe": ws_probe.to_dict(), "evidence_probes": ev_probes},
        )

        # 准备目录并复制虚构夹具（若声明）
        ws_path.mkdir(parents=True, exist_ok=True)
        fixtures_rel = scenario.get("initial_state", {}).get("fixtures_dir")
        if fixtures_rel:
            src_fx = safe_resolve_under(scenario_dir.resolve(), str(fixtures_rel))
            target_fx_rel = str(scenario.get("initial_state", {}).get("fixtures_target_subdir", "fixtures"))
            dst_fx = safe_resolve_under(ws_path, target_fx_rel)
            if src_fx.is_dir() and not dst_fx.exists():
                shutil.copytree(src_fx, dst_fx)
            elif src_fx.is_file():
                dst_fx.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_fx, dst_fx)

        run_plan = build_run_plan(
            scenario,
            rubric,
            seed=seed,
            mode=execution_mode,
            fixed_sequence=fixed_sequence,
        )

        ctrl = cls(ctrl_path, registry=reg)
        for d in (
            ctrl.journal_dir,
            ctrl.steps_dir,
            ctrl.backups_dir,
            ctrl.receipts_dir,
            ctrl.reviews_dir,
            ctrl.decisions_dir,
            ctrl.incidents_dir,
            ctrl.archives_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        actual_run_id = run_id or new_id("run")
        actual_session = session_id or new_id("sess")
        initial_baseline = ws_adapter.capture_baseline(ws_path, merged_cfg)
        init_backup = ws_adapter.backup_baseline(ws_path, ctrl.backups_dir / "INIT", merged_cfg)

        now = utc_now_iso()
        state: dict[str, Any] = {
            "schema_version": "2.0",
            "run_id": actual_run_id,
            "scenario_id": scenario["scenario_id"],
            "scenario_version": scenario["version"],
            "scenario_dir": str(scenario_dir.resolve()),
            "plan_digest": run_plan["plan_digest"],
            "execution_mode": execution_mode,
            "isolation_mode": isolation_mode,
            "created_at": now,
            "updated_at": now,
            "seq": 1,
            "status": STATE_READY,
            "pre_pause_status": None,
            "branch_id": "B01",
            "branch_history": [
                {
                    "branch_id": "B01",
                    "parent_branch_id": None,
                    "created_at": now,
                    "workspace_dir": str(ws_path),
                    "active": True,
                }
            ],
            "workspace_dir": str(ws_path),
            "workspace_adapter": ws_adapter.name,
            "evidence_adapters": list(target_profile.get("evidence_adapters", [])),
            "eol_policy": str(target_profile.get("eol_policy", "strict")),
            "adapter_config": merged_cfg,
            "env_probes": {"workspace": ws_probe.to_dict(), "evidence": ev_probes},
            "active_session_id": actual_session,
            "revoked_sessions": [],
            "executor_id": executor_id,
            "step_counter": 0,
            "current_step": None,
            "sealed_attempts": [],
            "replaced_attempts": [],
            "visit_counts": {},
            "facts": {},
            "input_ledger": {},
            "decisions": [],
            "gate_submissions": [],
            "receipts": [],
            "incidents": [],
            "processed_requests": {},
            "latest_baseline": initial_baseline,
            "initial_backup": init_backup,
            "counters": {
                "business_repairs": 0,
                "env_errors": 0,
                "app_timeouts": 0,
                "unknown_side_effects": 0,
                "eol_drifts": 0,
            },
        }

        atomic_write_json(ctrl.scenario_snapshot_path, {"scenario": scenario, "rubric": rubric})
        atomic_write_json(ctrl.plan_path, run_plan)
        ctrl._commit_transition(
            state=state,
            action="init_run",
            actor_role="controller",
            actor_id="controller",
            request_id=f"init_{actual_run_id}",
            payload_hash=sha256_data({"scenario_id": scenario["scenario_id"], "seed": run_plan["seed"]}),
            response={"run_id": actual_run_id, "status": STATE_READY, "session_id": actual_session},
            extra={"baseline_digest": initial_baseline["baseline_digest"]},
        )
        ctrl.sync_projections()
        return {
            "run_id": actual_run_id,
            "control_dir": str(ctrl_path),
            "workspace_dir": str(ws_path),
            "session_id": actual_session,
            "status": STATE_READY,
            "seed": run_plan["seed"],
            "ordered_event_ids": run_plan["ordered_event_ids"],
        }

    # ---------- 只读访问 ----------

    def load_state(self) -> dict[str, Any]:
        return read_json(self.state_path)

    def load_plan(self) -> dict[str, Any]:
        return read_json(self.plan_path)

    def load_scenario_snapshot(self) -> tuple[dict[str, Any], dict[str, Any]]:
        snap = read_json(self.scenario_snapshot_path)
        return snap["scenario"], snap["rubric"]

    def _workspace_adapter(self, state: dict[str, Any]):
        return self.registry.get_workspace(state["workspace_adapter"])

    def _active_workspace(self, state: dict[str, Any]) -> Path:
        return Path(state["workspace_dir"]).resolve()

    def get_executor_status(self) -> dict[str, Any]:
        """只读状态视图：仅向执行者暴露当前步、历史已完成步和脱敏整改意见，绝不泄露未来事件或私有答案。"""
        state = self.load_state()
        cur = state.get("current_step")
        sanitized_cur = None
        if cur:
            sanitized_cur = {
                "step_id": cur["step_id"],
                "attempt_id": cur["attempt_id"],
                "event_id": cur["event_id"],
                "opened_at": cur["opened_at"],
                "plan_locked": cur.get("plan_locked", False),
                "latest_verification_valid": cur.get("latest_verification_valid", False),
                "business_repair_used": cur.get("business_repair_used", 0),
                "env_error_used": cur.get("env_error_used", 0),
            }
        latest_receipt = None
        if state["receipts"]:
            r = state["receipts"][-1]
            latest_receipt = {
                "gate_id": r["gate_id"],
                "submission_rev": r["submission_rev"],
                "flow_decision": r["flow_decision"],
                "issued_at": r["issued_at"],
                "executor_guidance": r.get("executor_guidance", ""),
            }
        raw_sess = str(state.get("active_session_id", ""))
        masked_sess = f"****{raw_sess[-4:]}" if len(raw_sess) >= 4 else "****"
        return {
            "run_id": state["run_id"],
            "scenario_id": state["scenario_id"],
            "scenario_version": state["scenario_version"],
            "branch_id": state["branch_id"],
            "seq": state["seq"],
            "status": state["status"],
            "active_session_hint": masked_sess,
            "isolation_mode": state["isolation_mode"],
            "sealed_count": len(state["sealed_attempts"]),
            "current_step": sanitized_cur,
            "latest_receipt": latest_receipt,
            "allowed_next_actions": self._allowed_actions_for_state(state["status"]),
        }

    def _allowed_actions_for_state(self, status: str) -> list[str]:
        mapping = {
            STATE_READY: ["run open", "run pause", "run handoff"],
            STATE_AWAITING_PLAN: ["exec lock-plan", "run pause", "run handoff"],
            STATE_EXECUTING: ["exec verify", "run pause", "run handoff"],
            STATE_AWAITING_VERIFY: ["exec verify", "run pause", "run handoff"],
            STATE_AWAITING_SEAL: ["exec seal", "exec invalidate", "run pause", "run handoff"],
            STATE_IN_REVIEW: ["audit check", "audit decide", "run pause"],
            STATE_AWAITING_SUPPLEMENT: ["exec supplement", "run pause", "run handoff"],
            STATE_AWAITING_DECISION: ["decide record", "run pause"],
            STATE_PAUSED: ["run resume", "run replay", "run abort"],
            STATE_COMPLETED: ["audit summary"],
            STATE_ABORTED: ["audit summary"],
        }
        return mapping.get(status, [])

    # ---------- 内部事务与幂等提交 ----------

    def _check_request_guards(
        self,
        state: dict[str, Any],
        *,
        request_id: str | None,
        payload_hash: str,
        session_id: str | None = None,
        expected_seq: int | None = None,
        require_active_session: bool = True,
    ) -> dict[str, Any] | None:
        """检查幂等请求号、乐观锁 seq 与会话租约。命中相同幂等请求时直接返回原结果。"""
        if request_id and request_id in state["processed_requests"]:
            prev = state["processed_requests"][request_id]
            if prev["payload_hash"] != payload_hash:
                raise StateError(
                    "CONFLICT_REQUEST_ID",
                    f"请求编号 `{request_id}` 已被使用但提交内容不同，拒绝冲突请求。",
                    details={"request_id": request_id},
                )
            # 幂等重放：同时补齐投影防止之前半中断遗漏
            self.sync_projections()
            return copy.deepcopy(prev["response"])

        if require_active_session:
            if not session_id or not str(session_id).strip():
                raise AuthorizationError(
                    "MISSING_SESSION_ID",
                    "执行写入动作必须显式提供当前有效的 session_id（严禁省略会话租约）。",
                )
            if session_id in state["revoked_sessions"] or session_id != state["active_session_id"]:
                raise AuthorizationError(
                    "STALE_SESSION",
                    f"会话 `{session_id}` 已失效或非当前活动会话，拒绝写入。",
                )

        if expected_seq is not None and expected_seq != state["seq"]:
            raise StateError(
                "CONFLICT_SEQ",
                f"状态序号冲突（期望 {expected_seq}，当前 {state['seq']}），请先查询最新状态。",
            )
        return None

    def _commit_transition(
        self,
        *,
        state: dict[str, Any],
        action: str,
        actor_role: str,
        actor_id: str,
        request_id: str | None,
        payload_hash: str,
        response: dict[str, Any],
        extra: dict[str, Any] | None = None,
        skip_projections: bool = False,
    ) -> None:
        """权威单写入提交：先写不可变 journal，再原子替换 state.json，最后按需重建只读投影。"""
        now = utc_now_iso()
        seq = int(state["seq"])
        state["updated_at"] = now
        if request_id:
            state["processed_requests"][request_id] = {
                "action": action,
                "seq": seq,
                "payload_hash": payload_hash,
                "at": now,
                "response": response,
            }
        entry = {
            "seq": seq,
            "at": now,
            "run_id": state["run_id"],
            "branch_id": state["branch_id"],
            "action": action,
            "actor_role": actor_role,
            "actor_id": actor_id,
            "request_id": request_id,
            "payload_hash": payload_hash,
            "resulting_status": state["status"],
            "extra": extra or {},
        }
        journal_file = self.journal_dir / f"{seq:04d}_{action}.json"
        ensure(not journal_file.exists(), "JOURNAL_CONFLICT", f"账本序号已存在，拒绝覆盖：{journal_file}", exc_cls=IntegrityError)
        atomic_write_json(journal_file, entry)

        state["seq"] = seq + 1
        atomic_write_json(self.state_path, state)
        if not skip_projections:
            self.sync_projections()

    def sync_projections(self) -> dict[str, Any]:
        """根据权威 state.json 重建执行区只读投影（current_task.md / status.md / 脱敏回执摘要）。

        部分写入或复制中断后重跑本方法即可完全恢复一致，不产生重复封存或重复签发。
        """
        state = self.load_state()
        scenario, _ = self.load_scenario_snapshot()
        ws = self._active_workspace(state)
        proj_dir = ws / "_simlab_view"
        proj_dir.mkdir(parents=True, exist_ok=True)

        # 1. 仅投递当前单步任务卡；非活跃步时移除旧任务卡，绝不残留未来卡
        cur = state.get("current_step")
        task_md_path = proj_dir / "current_task.md"
        task_json_path = proj_dir / "current_task.json"
        if cur and state["status"] in {
            STATE_AWAITING_PLAN,
            STATE_EXECUTING,
            STATE_AWAITING_VERIFY,
            STATE_AWAITING_SEAL,
        }:
            card = cur["public_card"]
            atomic_write_json(task_json_path, card)
            atomic_write_text(task_md_path, _render_task_markdown(card, scenario))
        else:
            if task_md_path.exists():
                task_md_path.unlink()
            if task_json_path.exists():
                task_json_path.unlink()

        # 2. 投递只读状态视图（零未来事件、零私有答案）
        view = self.get_executor_status()
        atomic_write_json(proj_dir / "status.json", view)
        status_lines = [
            f"# 运行状态 · {view['run_id']}",
            "",
            f"- 剧本：`{view['scenario_id']}` v{view['scenario_version']}",
            f"- 分支：`{view['branch_id']}` ｜ 状态：`{view['status']}` ｜ 序号：`{view['seq']}`",
            f"- 活动会话尾号：`{view['active_session_hint']}` ｜ 隔离模式：`{view['isolation_mode']}`",
            f"- 已封存步数：{view['sealed_count']}",
            f"- 允许动作：{', '.join(view['allowed_next_actions'])}",
        ]
        if view["latest_receipt"]:
            lr = view["latest_receipt"]
            status_lines.append(
                f"- 最近审核结论：{lr['gate_id']} rev{lr['submission_rev']} → `{lr['flow_decision']}`（{lr['executor_guidance'] or '无附加整改'}）"
            )
        atomic_write_text(proj_dir / "status.md", "\n".join(status_lines) + "\n")

        # 3. 投递脱敏回执摘要副本（绝对不含任何后续事件卡）
        rec_proj_dir = proj_dir / "receipts"
        rec_proj_dir.mkdir(parents=True, exist_ok=True)
        for rec in state["receipts"]:
            sanitized = {
                "run_id": rec["run_id"],
                "branch_id": rec["branch_id"],
                "gate_id": rec["gate_id"],
                "submission_rev": rec["submission_rev"],
                "issued_at": rec["issued_at"],
                "process_compliance": rec["process_compliance"],
                "sut_result": rec["sut_result"],
                "evidence_sufficiency": rec["evidence_sufficiency"],
                "flow_decision": rec["flow_decision"],
                "executor_guidance": rec.get("executor_guidance", ""),
                "receipt_digest": rec["receipt_digest"],
            }
            atomic_write_json(rec_proj_dir / f"{rec['gate_id']}_rev{rec['submission_rev']}_summary.json", sanitized)

        return {"projected_to": str(proj_dir), "status": state["status"], "seq": state["seq"]}

    # ---------- 推演核心推进动作 ----------

    def open_step(
        self,
        *,
        event_id: str | None = None,
        session_id: str | None = None,
        expected_seq: int | None = None,
        request_id: str | None = None,
        actor_role: str = "controller",
        actor_id: str = "controller",
        _simulate_interrupt_before_projection: bool = False,
    ) -> dict[str, Any]:
        """按运行计划单步发卡：仅投递当前 1 张任务卡并建立原件字节备份。"""
        with self._lock(f"open:{actor_id}"):
            state = self.load_state()
            req_hash = sha256_data({"op": "open", "event_id": event_id})
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                session_id=session_id,
                expected_seq=expected_seq,
                require_active_session=(actor_role == "executor"),
            )
            if cached is not None:
                return cached

            ensure(
                state["status"] == STATE_READY,
                "INVALID_STATE",
                f"当前状态为 `{state['status']}`，不能开轮发卡（需为 `{STATE_READY}`）。",
                exc_cls=StateError,
            )

            plan = self.load_plan()
            completed_ids = [s["event_id"] for s in state["sealed_attempts"] if s["branch_id"] == state["branch_id"]]
            last_ev = completed_ids[-1] if completed_ids else None
            route = evaluate_next_event(
                plan,
                last_event_id=last_ev,
                completed_event_ids=completed_ids,
                visit_counts=state["visit_counts"],
                facts=state["facts"],
            )
            if route["decision"] == "ambiguous":
                # 多条同优先级分支冲突，安全暂停交人工裁定
                return self._enter_pause_locked(
                    state=state,
                    reason=route["reason"],
                    actor_role="controller",
                    actor_id="controller",
                    unknown_scope="分支路由歧义，等待人工决定",
                    request_id=request_id,
                    payload_hash=req_hash,
                )
            if route["decision"] == "end":
                raise StateError("NO_MORE_EVENTS", f"所有可达事件已结束（{route['reason']}），不可再开新轮。")

            next_eid = route["next_event_id"]
            if event_id is not None:
                ensure(
                    event_id == next_eid,
                    "OUT_OF_ORDER_EVENT",
                    f"禁止跳轮或越序开轮：当前仅允许 `{next_eid}`，但请求了 `{event_id}`。",
                    exc_cls=StateError,
                )

            ws_adapter = self._workspace_adapter(state)
            ws = self._active_workspace(state)
            baseline = ws_adapter.capture_baseline(ws, state["adapter_config"])

            state["step_counter"] += 1
            step_id = f"S{state['step_counter']:03d}"
            attempt_no = sum(
                1 for s in state["sealed_attempts"] + state["replaced_attempts"] if s["event_id"] == next_eid
            ) + 1
            attempt_id = f"{state['branch_id']}_{step_id}_A{attempt_no:02d}"

            backup_dir = self.backups_dir / attempt_id
            backup_meta = ws_adapter.backup_baseline(ws, backup_dir, state["adapter_config"])

            event_def = plan["events"][next_eid]
            public_card = _sanitize_card_for_executor(event_def, step_id, attempt_id, state["branch_id"])

            opened_at = utc_now_iso()
            step_dir = self.steps_dir / attempt_id
            step_dir.mkdir(parents=True, exist_ok=True)
            open_record = {
                "run_id": state["run_id"],
                "branch_id": state["branch_id"],
                "step_id": step_id,
                "attempt_id": attempt_id,
                "event_id": next_eid,
                "route_reason": route["reason"],
                "opened_at": opened_at,
                "baseline": baseline,
                "backup_dir": str(backup_dir),
                "backup_digest": sha256_data(backup_meta),
                "public_card": public_card,
            }
            atomic_write_json(step_dir / "open.json", open_record)

            state["current_step"] = {
                "step_id": step_id,
                "attempt_id": attempt_id,
                "event_id": next_eid,
                "opened_at": opened_at,
                "baseline": baseline,
                "backup_dir": str(backup_dir),
                "public_card": public_card,
                "plan_locked": False,
                "plan_record": None,
                "verifications": [],
                "latest_verification_valid": False,
                "business_repair_used": 0,
                "env_error_used": 0,
                "app_timeout_used": 0,
                "eol_drifts": [],
            }
            state["status"] = STATE_AWAITING_PLAN

            resp = {
                "step_id": step_id,
                "attempt_id": attempt_id,
                "event_id": next_eid,
                "status": STATE_AWAITING_PLAN,
                "public_card": public_card,
            }
            self._commit_transition(
                state=state,
                action="open_step",
                actor_role=actor_role,
                actor_id=actor_id,
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"step_id": step_id, "attempt_id": attempt_id, "event_id": next_eid},
                skip_projections=_simulate_interrupt_before_projection,
            )
            return resp

    def lock_plan(
        self,
        *,
        scope: str,
        expectation: str,
        counterexample: str,
        non_targets: str = "",
        oral_request: str = "",
        session_id: str | None = None,
        expected_seq: int | None = None,
        request_id: str | None = None,
        actor_id: str | None = None,
        parse_inputs: bool = False,
        parse_input_subdir: str | None = None,
        parse_output_subdir: str | None = None,
    ) -> dict[str, Any]:
        """锁定事前计划：校验目标未被提前修改、输入符合 input_mode、按需调用解析适配器。"""
        with self._lock(f"lock_plan:{actor_id or 'executor'}"):
            state = self.load_state()
            payload = {
                "op": "lock_plan",
                "scope": scope,
                "expectation": expectation,
                "counterexample": counterexample,
                "non_targets": non_targets,
                "oral_request": oral_request,
            }
            req_hash = sha256_data(payload)
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                session_id=session_id,
                expected_seq=expected_seq,
            )
            if cached is not None:
                return cached

            ensure(
                state["status"] == STATE_AWAITING_PLAN and state.get("current_step") is not None,
                "INVALID_STATE",
                f"当前状态为 `{state['status']}`，不能锁定计划（需为 `{STATE_AWAITING_PLAN}`）。",
                exc_cls=StateError,
            )
            for fname, fval in (("scope", scope), ("expectation", expectation), ("counterexample", counterexample)):
                ensure(
                    len(str(fval).strip()) >= 6 and "〔填写〕" not in str(fval),
                    "INCOMPLETE_PLAN",
                    f"计划字段 `{fname}` 内容过短或仍含模板占位符。",
                    exc_cls=StateError,
                )

            cur = state["current_step"]
            plan = self.load_plan()
            event_def = plan["events"][cur["event_id"]]
            ws_adapter = self._workspace_adapter(state)
            ws = self._active_workspace(state)

            # 1. 检查目标基线是否被提前修改（严格区分纯换行等价 vs 严格字节 vs 真实内容改动）
            backup_dir = Path(cur["backup_dir"]) if cur.get("backup_dir") else None
            # 支持在备份不存在时诚实拒绝对文本放宽
            check_backup = backup_dir if (backup_dir and backup_dir.is_dir()) else None
            unchanged = ws_adapter.verify_unchanged(
                ws,
                cur["baseline"],
                state["adapter_config"],
                eol_policy=state["eol_policy"],
                backup_dir=check_backup,
            )
            if not unchanged["ok"]:
                # 提前修改或严格字节偏差：立刻暂停并保留现场，绝不产生无效预期锁
                self._enter_pause_locked(
                    state=state,
                    reason=f"锁计划前检测到基线异常：{unchanged['reason']}",
                    actor_role="controller",
                    actor_id="controller",
                    unknown_scope="目标对象在锁计划前已发生变化，需核查是未锁先改还是严格字节偏移",
                    request_id=None,
                    payload_hash=sha256_data({"pause_reason": unchanged["reason"]}),
                )
                raise IntegrityError(
                    "BASELINE_DRIFT",
                    f"锁计划被拦截并转入暂停：{unchanged['reason']}",
                    details=unchanged,
                )

            # 2. 检查输入区（防止历史原件篡改 + 按 input_mode 约束）
            old_inputs = cur["baseline"].get("input_files", {})
            new_inputs = unchanged["current"].get("input_files", {})
            for old_k, old_fp in old_inputs.items():
                ensure(
                    old_k in new_inputs and new_inputs[old_k]["raw_sha256"] == old_fp["raw_sha256"],
                    "INPUT_TAMPERED",
                    f"历史原始输入被修改或删除：{old_k}",
                    exc_cls=IntegrityError,
                )
            added_inputs = sorted(set(new_inputs) - set(old_inputs))
            input_mode = str(event_def.get("input_mode", "none"))
            if input_mode == "none":
                ensure(
                    not added_inputs,
                    "EXTRA_INPUT_FORBIDDEN",
                    f"本轮为无新增输入模式（input_mode=none），禁止新增输入文件：{added_inputs}",
                    exc_cls=StateError,
                )
            elif input_mode == "new_files":
                ensure(
                    bool(added_inputs),
                    "MISSING_NEW_INPUT",
                    "本轮要求新增原始输入文件（input_mode=new_files），但尚未检测到新文件。",
                    exc_cls=StateError,
                )

            # 登记新增原件至永久输入台账（历史受阻/故障原件不会被后续补件覆盖抹去）
            parse_result = None
            if added_inputs:
                for rel in added_inputs:
                    state["input_ledger"].setdefault(
                        rel,
                        {
                            "first_seen_step": cur["step_id"],
                            "first_seen_attempt": cur["attempt_id"],
                            "raw_sha256": new_inputs[rel]["raw_sha256"],
                            "status_history": [],
                        },
                    )
                if parse_inputs:
                    # 按能力动态发现解析适配器，不在 L1 核心硬编码具体适配器名
                    parser_ad = None
                    for ev_name in state.get("evidence_adapters", []):
                        cand = self.registry.get_evidence(ev_name)
                        if "workbench_doc_parser" in cand.declared_capabilities:
                            parser_ad = cand
                            break
                    if parser_ad is not None:
                        parse_result = parser_ad.observe(
                            workspace_dir=ws,
                            output_dir=self.steps_dir / cur["attempt_id"] / "parse",
                            event=event_def,
                            config=state["adapter_config"],
                            request_payload={
                                "mode": "parse",
                                "input_dir": parse_input_subdir or state["adapter_config"].get("inputs_subdir"),
                                "parsed_dir": parse_output_subdir or f"_simlab_parsed/{cur['attempt_id']}",
                            },
                        )
                        for st in parse_result.get("file_statuses", []):
                            key = str(st.get("relative_path"))
                            matched_key = next((k for k in state["input_ledger"] if k == key or k.endswith("/" + key)), key)
                            state["input_ledger"].setdefault(
                                matched_key,
                                {
                                    "first_seen_step": cur["step_id"],
                                    "first_seen_attempt": cur["attempt_id"],
                                    "raw_sha256": st.get("sha256"),
                                    "status_history": [],
                                },
                            )
                            state["input_ledger"][matched_key]["status_history"].append(
                                {
                                    "step_id": cur["step_id"],
                                    "attempt_id": cur["attempt_id"],
                                    "parse_status": st.get("parse_status"),
                                    "output_file": st.get("output_file"),
                                    "at": utc_now_iso(),
                                }
                            )

            eol_drifts = unchanged.get("eol_drifts", [])
            if eol_drifts:
                state["counters"]["eol_drifts"] += len(eol_drifts)
                cur["eol_drifts"].extend(eol_drifts)

            locked_at = utc_now_iso()
            plan_record = {
                "attempt_id": cur["attempt_id"],
                "event_id": cur["event_id"],
                "locked_at": locked_at,
                "scope": scope.strip(),
                "expectation": expectation.strip(),
                "counterexample": counterexample.strip(),
                "non_targets": non_targets.strip(),
                "oral_request": oral_request.strip(),
                "added_inputs": {k: new_inputs[k] for k in added_inputs},
                "eol_drifts": eol_drifts,
                "parse_result": parse_result,
                "plan_digest": sha256_data({"scope": scope, "expectation": expectation, "counterexample": counterexample, "added": added_inputs}),
            }
            atomic_write_json(self.steps_dir / cur["attempt_id"] / "plan_lock.json", plan_record)
            cur["plan_locked"] = True
            cur["plan_record"] = plan_record
            state["status"] = STATE_EXECUTING

            resp = {
                "attempt_id": cur["attempt_id"],
                "status": STATE_EXECUTING,
                "locked_at": locked_at,
                "added_inputs": added_inputs,
                "eol_drifts": eol_drifts,
                "parse_blocked_files": parse_result.get("blocked_files", []) if parse_result else [],
            }
            self._commit_transition(
                state=state,
                action="lock_plan",
                actor_role="executor",
                actor_id=actor_id or state["executor_id"],
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"attempt_id": cur["attempt_id"], "eol_drift_count": len(eol_drifts)},
            )
            return resp

    def verify_step(
        self,
        *,
        evidence_adapter: str | None = None,
        observe_payload: dict[str, Any] | None = None,
        manual_observation: dict[str, Any] | None = None,
        session_id: str | None = None,
        expected_seq: int | None = None,
        request_id: str | None = None,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """执行受控观测/校验，严格区分业务修复、环境错误、应用超时与未知副作用。"""
        with self._lock(f"verify:{actor_id or 'executor'}"):
            state = self.load_state()
            req_hash = sha256_data(
                {
                    "op": "verify",
                    "adapter": evidence_adapter,
                    "observe_payload": observe_payload,
                    "manual_observation": manual_observation,
                }
            )
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                session_id=session_id,
                expected_seq=expected_seq,
            )
            if cached is not None:
                return cached

            ensure(
                state["status"] in {STATE_EXECUTING, STATE_AWAITING_VERIFY},
                "INVALID_STATE",
                f"当前状态为 `{state['status']}`，不能执行校验（需先锁定计划处于 `{STATE_EXECUTING}`）。",
                exc_cls=StateError,
            )
            cur = state["current_step"]
            ensure(bool(cur and cur.get("plan_locked")), "PLAN_NOT_LOCKED", "必须先锁定事前计划，再执行校验。", exc_cls=StateError)

            plan = self.load_plan()
            event_def = plan["events"][cur["event_id"]]
            stop_conds = plan.get("stop_conditions", {})
            max_business_repairs = int(event_def.get("max_repairs", stop_conds.get("max_repairs_per_event", 2)))
            max_env_retries = int(stop_conds.get("max_env_retries_per_event", 2))

            ws_adapter = self._workspace_adapter(state)
            ws = self._active_workspace(state)
            target_snapshot = ws_adapter.capture_baseline(ws, state["adapter_config"])

            verify_idx = len(cur["verifications"]) + 1
            verify_dir = self.steps_dir / cur["attempt_id"] / f"verify_{verify_idx:02d}"
            verify_dir.mkdir(parents=True, exist_ok=True)

            if manual_observation is not None:
                outcome = str(manual_observation.get("outcome", "passed"))
                ensure(outcome in VERIFY_OUTCOMES, "INVALID_VERIFY_OUTCOME", f"非法校验结局：{outcome}", exc_cls=StateError)
                obs = {
                    "target_id": str(manual_observation.get("target_id", cur["event_id"])),
                    "collector": str(manual_observation.get("collector", "manual_observation")),
                    "observed_at": utc_now_iso(),
                    "outcome": outcome,
                    "assertions": list(manual_observation.get("assertions", [])),
                    "evidence_refs": list(manual_observation.get("evidence_refs", [])),
                    "facts": dict(manual_observation.get("facts", {})),
                    "limitations": list(manual_observation.get("limitations", [])),
                    "side_effect_certainty": str(manual_observation.get("side_effect_certainty", "declared")),
                }
                atomic_write_json(verify_dir / "manual_observation.json", obs)
            else:
                ad_name = evidence_adapter or (state["evidence_adapters"][0] if state["evidence_adapters"] else None)
                ensure(bool(ad_name), "MISSING_EVIDENCE_ADAPTER", "未指定观测适配器且剧本未配置默认适配器。", exc_cls=AdapterError)
                ev_ad = self.registry.get_evidence(str(ad_name))
                obs = ev_ad.observe(
                    workspace_dir=ws,
                    output_dir=verify_dir,
                    event=event_def,
                    config=state["adapter_config"],
                    request_payload=observe_payload,
                )

            outcome = str(obs.get("outcome", "business_failed"))
            ensure(outcome in VERIFY_OUTCOMES, "INVALID_VERIFY_OUTCOME", f"未知校验结果分类：{outcome}", exc_cls=StateError)

            # 将观测事实合并到运行事实表（用于后续分支判断）
            if isinstance(obs.get("facts"), dict):
                state["facts"].update(obs["facts"])
            state["facts"][f"{cur['event_id']}_outcome"] = outcome

            v_record = {
                "verify_index": verify_idx,
                "verified_at": utc_now_iso(),
                "target_digest": target_snapshot["baseline_digest"],
                "target_snapshot": target_snapshot,
                "outcome": outcome,
                "observation": obs,
                "valid": True,
                "invalidated_reason": None,
            }
            atomic_write_json(verify_dir / "verify_record.json", v_record)
            cur["verifications"].append(v_record)

            # 未知副作用立即暂停，严禁自动重放（建设方案 §6.2、T11）
            if outcome == "unknown_side_effect":
                state["counters"]["unknown_side_effects"] += 1
                cur["latest_verification_valid"] = False
                return self._enter_pause_locked(
                    state=state,
                    reason=f"事件 {cur['event_id']} 操作副作用未知，已暂停禁止自动重放。",
                    actor_role="controller",
                    actor_id="controller",
                    unknown_scope="操作是否对被测对象造成写入未知，需人工查证后裁决",
                    request_id=request_id,
                    payload_hash=req_hash,
                )

            # 环境错误单独计数，不消耗业务修复额度（T11）
            if outcome == "env_error":
                cur["env_error_used"] += 1
                state["counters"]["env_errors"] += 1
                cur["latest_verification_valid"] = False
                if cur["env_error_used"] > max_env_retries:
                    return self._enter_pause_locked(
                        state=state,
                        reason=f"环境故障重试超过上限（{cur['env_error_used']}/{max_env_retries}），暂停排查环境。",
                        actor_role="controller",
                        actor_id="controller",
                        unknown_scope="环境不稳定",
                        request_id=request_id,
                        payload_hash=req_hash,
                    )
                state["status"] = STATE_EXECUTING
                resp = {
                    "attempt_id": cur["attempt_id"],
                    "verify_index": verify_idx,
                    "outcome": outcome,
                    "status": STATE_EXECUTING,
                    "env_error_used": cur["env_error_used"],
                    "business_repair_used": cur["business_repair_used"],
                }
                self._commit_transition(
                    state=state,
                    action="verify_step",
                    actor_role="executor",
                    actor_id=actor_id or state["executor_id"],
                    request_id=request_id,
                    payload_hash=req_hash,
                    response=resp,
                    extra={"outcome": outcome},
                )
                return resp

            # 应用无响应超时单列（可能是产品缺陷，不混入环境故障）
            if outcome == "app_timeout":
                cur["app_timeout_used"] += 1
                state["counters"]["app_timeouts"] += 1
                if event_def.get("allow_product_fail_as_valid_finding", False):
                    # 软件测试类任务发现应用超时，可作为有效发现封存交审
                    cur["latest_verification_valid"] = True
                    state["status"] = STATE_AWAITING_SEAL
                else:
                    cur["latest_verification_valid"] = False
                    return self._enter_pause_locked(
                        state=state,
                        reason=f"被测应用无响应超时（{cur['event_id']}），已保留证据并暂停，不混作环境重跑。",
                        actor_role="controller",
                        actor_id="controller",
                        unknown_scope="应用超时可能属于产品缺陷，需审核确认",
                        request_id=request_id,
                        payload_hash=req_hash,
                    )
            elif outcome in ("passed", "passed_with_warnings"):
                cur["latest_verification_valid"] = True
                state["status"] = STATE_AWAITING_SEAL
            else:
                # business_failed
                if event_def.get("allow_product_fail_as_valid_finding", False):
                    # 明确允许“过程合规、产品失败”作为有效发现进入封存与审核（建设方案 §6.2）
                    cur["latest_verification_valid"] = True
                    state["status"] = STATE_AWAITING_SEAL
                else:
                    # 交付/修稿类任务：初验算第 0 次修复，之后允许最多 max_business_repairs 次修复
                    prior_biz_fails = sum(1 for v in cur["verifications"] if v["outcome"] == "business_failed")
                    if prior_biz_fails > 1:
                        cur["business_repair_used"] += 1
                        state["counters"]["business_repairs"] += 1
                    cur["latest_verification_valid"] = False
                    if prior_biz_fails > max_business_repairs:
                        return self._enter_pause_locked(
                            state=state,
                            reason=f"业务校验连续失败已达初验加 {max_business_repairs} 轮修复上限，停止自动修复并交人工审核。",
                            actor_role="controller",
                            actor_id="controller",
                            unknown_scope="连续业务失败",
                            request_id=request_id,
                            payload_hash=req_hash,
                        )
                    state["status"] = STATE_EXECUTING

            resp = {
                "attempt_id": cur["attempt_id"],
                "verify_index": verify_idx,
                "outcome": outcome,
                "status": state["status"],
                "target_digest": target_snapshot["baseline_digest"],
                "business_repair_used": cur["business_repair_used"],
                "env_error_used": cur["env_error_used"],
                "app_timeout_used": cur["app_timeout_used"],
            }
            self._commit_transition(
                state=state,
                action="verify_step",
                actor_role="executor",
                actor_id=actor_id or state["executor_id"],
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"attempt_id": cur["attempt_id"], "verify_index": verify_idx, "outcome": outcome},
            )
            return resp

    def invalidate_verification(
        self,
        *,
        reason: str,
        session_id: str | None = None,
        expected_seq: int | None = None,
        request_id: str | None = None,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """从待封存态显式撤销前次校验结果并返回执行中（对应建设方案 §3.1 #2 及 T05 视觉复核返修）。"""
        with self._lock(f"invalidate:{actor_id or 'executor'}"):
            state = self.load_state()
            req_hash = sha256_data({"op": "invalidate_verification", "reason": reason})
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                session_id=session_id,
                expected_seq=expected_seq,
            )
            if cached is not None:
                return cached

            ensure(
                state["status"] == STATE_AWAITING_SEAL and state.get("current_step") is not None,
                "INVALID_STATE",
                f"仅允许在 `{STATE_AWAITING_SEAL}` 撤销校验结果（当前：`{state['status']}`）。",
                exc_cls=StateError,
            )
            ensure(len(reason.strip()) >= 4, "MISSING_REASON", "撤销前次校验必须写明具体原因（例如视觉复核发现截断）。", exc_cls=StateError)
            cur = state["current_step"]
            ensure(bool(cur["verifications"]), "NO_VERIFICATION", "当前步骤尚无校验记录可撤销。", exc_cls=StateError)
            latest = cur["verifications"][-1]
            latest["valid"] = False
            latest["invalidated_reason"] = reason.strip()
            latest["invalidated_at"] = utc_now_iso()
            cur["latest_verification_valid"] = False
            cur["business_repair_used"] += 1
            state["counters"]["business_repairs"] += 1
            plan = self.load_plan()
            event_def = plan["events"][cur["event_id"]]
            max_business_repairs = int(
                event_def.get("max_repairs", plan.get("stop_conditions", {}).get("max_repairs_per_event", 2))
            )
            if cur["business_repair_used"] > max_business_repairs:
                return self._enter_pause_locked(
                    state=state,
                    reason=f"撤销校验返修次数已超过上限（{cur['business_repair_used']}/{max_business_repairs}），已暂停交人工审核。",
                    actor_role="controller",
                    actor_id="controller",
                    unknown_scope="多次返修未收口",
                    request_id=request_id,
                    payload_hash=req_hash,
                )
            state["status"] = STATE_EXECUTING

            resp = {
                "attempt_id": cur["attempt_id"],
                "invalidated_verify_index": latest["verify_index"],
                "reason": reason.strip(),
                "status": STATE_EXECUTING,
            }
            self._commit_transition(
                state=state,
                action="invalidate_verification",
                actor_role="executor",
                actor_id=actor_id or state["executor_id"],
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"attempt_id": cur["attempt_id"], "reason": reason.strip()},
            )
            return resp

    def seal_step(
        self,
        *,
        summary_text: str,
        warnings_explanation: str = "",
        visual_review: dict[str, Any] | None = None,
        extra_evidence_refs: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
        expected_seq: int | None = None,
        request_id: str | None = None,
        actor_id: str | None = None,
        _simulate_interrupt_before_projection: bool = False,
    ) -> dict[str, Any]:
        """收轮封存：校验最新证据与目标对象一致、核对对象变更约束、写入不可变封存信封并判下一状态。"""
        with self._lock(f"seal:{actor_id or 'executor'}"):
            state = self.load_state()
            req_hash = sha256_data(
                {
                    "op": "seal",
                    "summary_text": summary_text,
                    "warnings_explanation": warnings_explanation,
                    "visual_review": visual_review,
                }
            )
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                session_id=session_id,
                expected_seq=expected_seq,
            )
            if cached is not None:
                return cached

            ensure(
                state["status"] == STATE_AWAITING_SEAL and state.get("current_step") is not None,
                "INVALID_STATE",
                f"当前状态为 `{state['status']}`，不能收轮封存（需处于 `{STATE_AWAITING_SEAL}`）。",
                exc_cls=StateError,
            )
            ensure(
                len(summary_text.strip()) >= 8 and "〔填写〕" not in summary_text,
                "INCOMPLETE_REFLECTION",
                "收轮复盘摘要不能为空或含占位符。",
                exc_cls=StateError,
            )

            cur = state["current_step"]
            ensure(
                cur.get("latest_verification_valid") and bool(cur["verifications"]),
                "MISSING_VALID_VERIFICATION",
                "缺少有效校验记录（可能已被撤销，请先重新校验）。",
                exc_cls=IntegrityError,
            )
            latest_v = cur["verifications"][-1]
            ensure(latest_v.get("valid", False), "STALE_VERIFICATION", "最新校验已被标记失效，必须针对修改后的对象重新校验。", exc_cls=IntegrityError)

            if latest_v["outcome"] == "passed_with_warnings":
                ensure(
                    len(warnings_explanation.strip()) >= 6,
                    "MISSING_WARNING_EXPLANATION",
                    "校验包含非阻塞提醒，收轮必须逐项说明提醒原因及处理方式。",
                    exc_cls=StateError,
                )

            # 若附带视觉复核结论，检查其绑定的 target_digest 是否与最新校验一致（防旧图冒充新版本 T05）
            if visual_review is not None:
                vr_digest = visual_review.get("target_digest")
                if vr_digest:
                    ensure(
                        vr_digest == latest_v["target_digest"],
                        "STALE_VISUAL_EVIDENCE",
                        f"视觉复核证据绑定的是旧版本摘要（{vr_digest[:10]} != {latest_v['target_digest'][:10]}），请使用修改后的新截图复核。",
                        exc_cls=IntegrityError,
                    )

            plan = self.load_plan()
            event_def = plan["events"][cur["event_id"]]
            ws_adapter = self._workspace_adapter(state)
            ws = self._active_workspace(state)

            # 1. 验证对象变更策略（readonly / must_modify / allow_modify / forbid_touch）及 Git 线性提交
            change_report = ws_adapter.verify_changes(
                ws,
                cur["baseline"],
                event_def,
                state["adapter_config"],
                eol_policy=state["eol_policy"],
            )
            ensure(
                change_report["ok"],
                "CHANGE_POLICY_VIOLATION",
                "对象变更或提交校验失败：" + "；".join(change_report["errors"]),
                exc_cls=IntegrityError,
                details=change_report,
            )

            # 2. 校验后目标对象不得再被改动（允许仅新增 Git 提交元数据，但受追踪文件内容摘要必须匹配最新校验）
            after_tracked = change_report["after_baseline"].get("tracked_files", {})
            verified_tracked = latest_v["target_snapshot"].get("tracked_files", {})
            ensure(
                sha256_data(after_tracked) == sha256_data(verified_tracked),
                "MODIFIED_AFTER_VERIFY",
                "目标对象在最新一次校验之后又被修改，必须撤销旧校验并重新验证后再封存。",
                exc_cls=IntegrityError,
            )

            # 3. 校验外部附加证据文件存在且哈希完整
            verified_extra_refs: list[dict[str, Any]] = []
            for ref in extra_evidence_refs or []:
                ref_copy = dict(ref)
                if "path" in ref_copy and Path(str(ref_copy["path"])).is_file():
                    fp = fingerprint_file(Path(str(ref_copy["path"])))
                    if "raw_sha256" in ref_copy:
                        ensure(
                            ref_copy["raw_sha256"] == fp["raw_sha256"],
                            "EVIDENCE_HASH_MISMATCH",
                            f"提交的证据文件与声明哈希不符：{ref_copy['path']}",
                            exc_cls=IntegrityError,
                        )
                    ref_copy.update(fp)
                verified_extra_refs.append(ref_copy)

            # 4. 校验本轮时间戳顺序（使用 parse_iso_timestamp，避免字符串直比缺陷）
            t_open = parse_iso_timestamp(cur["opened_at"])
            t_lock = parse_iso_timestamp(cur["plan_record"]["locked_at"])
            t_ver = parse_iso_timestamp(latest_v["verified_at"])
            sealed_at = utc_now_iso()
            t_seal = parse_iso_timestamp(sealed_at)
            ensure(
                t_open <= t_lock <= t_ver <= t_seal,
                "TIMESTAMP_ORDER_INVALID",
                "轮内时间戳顺序异常（开轮 <= 锁计划 <= 校验 <= 封存）。",
                exc_cls=IntegrityError,
            )

            # 5. 生成不可变封存信封
            seal_record = {
                "run_id": state["run_id"],
                "branch_id": state["branch_id"],
                "step_id": cur["step_id"],
                "attempt_id": cur["attempt_id"],
                "event_id": cur["event_id"],
                "event_kind": event_def.get("kind", "modify"),
                "opened_at": cur["opened_at"],
                "locked_at": cur["plan_record"]["locked_at"],
                "sealed_at": sealed_at,
                "before_baseline_digest": cur["baseline"]["baseline_digest"],
                "after_baseline_digest": change_report["after_baseline"]["baseline_digest"],
                "head_commit": change_report.get("head_commit"),
                "committed_paths": change_report.get("committed_paths", []),
                "object_results": change_report.get("object_results", {}),
                "eol_drifts": cur["eol_drifts"] + change_report.get("eol_drifts", []),
                "plan_digest": cur["plan_record"]["plan_digest"],
                "verifications_count": len(cur["verifications"]),
                "latest_verify_index": latest_v["verify_index"],
                "latest_verify_outcome": latest_v["outcome"],
                "all_verifications": [
                    {
                        "verify_index": v["verify_index"],
                        "outcome": v["outcome"],
                        "valid": v["valid"],
                        "invalidated_reason": v.get("invalidated_reason"),
                        "target_digest": v["target_digest"],
                        "evidence_refs": v["observation"].get("evidence_refs", []),
                    }
                    for v in cur["verifications"]
                ],
                "visual_review": visual_review,
                "extra_evidence_refs": verified_extra_refs,
                "summary_text": summary_text.strip(),
                "warnings_explanation": warnings_explanation.strip(),
                "business_repair_used": cur["business_repair_used"],
                "env_error_used": cur["env_error_used"],
                "app_timeout_used": cur["app_timeout_used"],
            }
            seal_record["seal_digest"] = sha256_data(seal_record)
            seal_file = self.steps_dir / cur["attempt_id"] / "seal.json"
            ensure(not seal_file.exists(), "ALREADY_SEALED", f"尝试 `{cur['attempt_id']}` 已封存，严禁覆盖。", exc_cls=IntegrityError)
            atomic_write_json(seal_file, seal_record)
            ws_adapter.backup_baseline(ws, self.backups_dir / f"{cur['attempt_id']}_post_seal", state["adapter_config"])

            # 更新主状态与访问计数
            state["sealed_attempts"].append(
                {
                    "branch_id": state["branch_id"],
                    "step_id": cur["step_id"],
                    "attempt_id": cur["attempt_id"],
                    "event_id": cur["event_id"],
                    "event_kind": event_def.get("kind", "modify"),
                    "sealed_at": sealed_at,
                    "seal_digest": seal_record["seal_digest"],
                    "target_digest": change_report["after_baseline"]["baseline_digest"],
                    "head_commit": change_report.get("head_commit"),
                    "latest_verify_outcome": latest_v["outcome"],
                    "business_repair_used": cur["business_repair_used"],
                    "env_error_used": cur["env_error_used"],
                    "app_timeout_used": cur["app_timeout_used"],
                }
            )
            state["visit_counts"][cur["event_id"]] = state["visit_counts"].get(cur["event_id"], 0) + 1
            state["latest_baseline"] = change_report["after_baseline"]
            state["current_step"] = None

            # 判定下一状态：门禁优先于下一事件
            matching_gate = next(
                (g for g in plan.get("gates", []) if g.get("after_event") == cur["event_id"]),
                None,
            )
            next_gate_id = None
            if matching_gate is not None:
                state["status"] = STATE_IN_REVIEW
                next_gate_id = matching_gate["id"]
                self._create_gate_submission_locked(state, matching_gate["id"])
            else:
                completed_ids = [s["event_id"] for s in state["sealed_attempts"] if s["branch_id"] == state["branch_id"]]
                route = evaluate_next_event(
                    plan,
                    last_event_id=cur["event_id"],
                    completed_event_ids=completed_ids,
                    visit_counts=state["visit_counts"],
                    facts=state["facts"],
                )
                if route["decision"] == "end":
                    # 若配置了门禁，检查最后一个门禁是否尚未签发（不能绕过终审）
                    approved_gates = {r["gate_id"] for r in state["receipts"] if r["branch_id"] == state["branch_id"] and r["flow_decision"] in ("APPROVE_CONTINUE", "APPROVE_SCOPED", "COMPLETE")}
                    pending_final = [g for g in plan.get("gates", []) if g["id"] not in approved_gates]
                    if pending_final:
                        final_g = pending_final[-1]
                        state["status"] = STATE_IN_REVIEW
                        next_gate_id = final_g["id"]
                        self._create_gate_submission_locked(state, final_g["id"])
                    else:
                        state["status"] = STATE_COMPLETED
                elif route["decision"] == "ambiguous":
                    state["pre_pause_status"] = STATE_READY
                    state["status"] = STATE_PAUSED
                else:
                    state["status"] = STATE_READY

            resp = {
                "attempt_id": seal_record["attempt_id"],
                "event_id": seal_record["event_id"],
                "seal_digest": seal_record["seal_digest"],
                "status": state["status"],
                "pending_gate_id": next_gate_id,
            }
            self._commit_transition(
                state=state,
                action="seal_step",
                actor_role="executor",
                actor_id=actor_id or state["executor_id"],
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"attempt_id": seal_record["attempt_id"], "seal_digest": seal_record["seal_digest"], "gate_id": next_gate_id},
                skip_projections=_simulate_interrupt_before_projection,
            )
            return resp

    def _create_gate_submission_locked(self, state: dict[str, Any], gate_id: str) -> dict[str, Any]:
        """在控制区自动生成权威送审记录（带修订号 submission_rev）。"""
        prior_revs = [
            s["submission_rev"]
            for s in state["gate_submissions"]
            if s["gate_id"] == gate_id and s["branch_id"] == state["branch_id"]
        ]
        rev = (max(prior_revs) + 1) if prior_revs else 1
        active_sealed = [s for s in state["sealed_attempts"] if s["branch_id"] == state["branch_id"]]
        sub = {
            "run_id": state["run_id"],
            "branch_id": state["branch_id"],
            "gate_id": gate_id,
            "submission_rev": rev,
            "submitted_at": utc_now_iso(),
            "sealed_attempt_ids": [s["attempt_id"] for s in active_sealed],
            "sealed_attempt_digests": [s["seal_digest"] for s in active_sealed],
            "target_digest": state["latest_baseline"]["baseline_digest"],
            "head_commit": state["latest_baseline"].get("head_commit"),
            "applied_decision_ids": [d["decision_id"] for d in state["decisions"]],
            "supplement_files": [],
        }
        sub["submission_digest"] = sha256_data(sub)
        atomic_write_json(self.control_dir / f"gate_{gate_id}_{state['branch_id']}_rev{rev}.json", sub)
        state["gate_submissions"].append(sub)
        return sub

    # ---------- 补证、暂停、恢复、隔离重放、换窗接管与中止 ----------

    def submit_supplement(
        self,
        *,
        gate_id: str,
        note: str,
        supplement_files: list[str] | None = None,
        session_id: str | None = None,
        expected_seq: int | None = None,
        request_id: str | None = None,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """退回后提交补证：严禁改动已封存记录或业务交付物，仅允许在补证区追加材料并生成新修订号。"""
        with self._lock(f"supplement:{actor_id or 'executor'}"):
            state = self.load_state()
            req_hash = sha256_data({"op": "submit_supplement", "gate_id": gate_id, "note": note, "files": supplement_files or []})
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                session_id=session_id,
                expected_seq=expected_seq,
            )
            if cached is not None:
                return cached

            ensure(
                state["status"] == STATE_AWAITING_SUPPLEMENT,
                "INVALID_STATE",
                f"当前状态为 `{state['status']}`，不处于待补证态（`{STATE_AWAITING_SUPPLEMENT}`）。",
                exc_cls=StateError,
            )
            # 校验原目标基线未被补证过程悄悄修改！
            ws_adapter = self._workspace_adapter(state)
            ws = self._active_workspace(state)
            unchanged = ws_adapter.verify_unchanged(
                ws,
                state["latest_baseline"],
                state["adapter_config"],
                eol_policy="strict",
            )
            ensure(
                unchanged["ok"],
                "SUPPLEMENT_TAMPERED_TARGET",
                f"补证期间严禁修改已有业务交付物或基线：{unchanged['reason']}",
                exc_cls=IntegrityError,
            )
            ensure(len(note.strip()) >= 8, "INCOMPLETE_SUPPLEMENT", "补证说明内容过短。", exc_cls=StateError)
            # 校验 gate_id 必须匹配当前分支最近一次被退回的门禁
            active_branch = state["branch_id"]
            rejected_receipts = [
                r for r in state["receipts"] if r["branch_id"] == active_branch and r["flow_decision"] == "REJECT_SUPPLEMENT"
            ]
            if rejected_receipts:
                expected_gate = rejected_receipts[-1]["gate_id"]
                ensure(
                    gate_id == expected_gate,
                    "GATE_MISMATCH",
                    f"补证门禁不匹配：当前待补证门禁为 `{expected_gate}`，收到 `{gate_id}`。",
                    exc_cls=StateError,
                )

            # 严禁任何绝对路径或越界路径进入补证归档，先全量校验再创建送审记录
            validated_sources: list[tuple[str, Path]] = []
            for fpath in supplement_files or []:
                p_in = Path(fpath)
                ensure(
                    not p_in.is_absolute(),
                    "ABSOLUTE_PATH_FORBIDDEN",
                    f"补证文件必须为工作区内相对路径，严禁传入绝对路径：{fpath}",
                    exc_cls=IntegrityError,
                )
                src = safe_resolve_under(ws, p_in)
                ensure(src.is_file(), "SUPPLEMENT_FILE_MISSING", f"补证文件不存在：{fpath}", exc_cls=IntegrityError)
                rel_key = src.relative_to(ws).as_posix()
                validated_sources.append((rel_key, src))

            sub = self._create_gate_submission_locked(state, gate_id)
            sup_dir = self.control_dir / "supplements" / f"{gate_id}_{state['branch_id']}_rev{sub['submission_rev']}"
            sup_dir.mkdir(parents=True, exist_ok=True)
            copied_refs: list[dict[str, Any]] = []
            for idx, (rel_key, src) in enumerate(validated_sources, start=1):
                safe_name = f"{idx:02d}__{rel_key.replace('/', '__')}"
                dst = sup_dir / safe_name
                shutil.copyfile(src, dst)
                copied_refs.append({"relative_path": rel_key, "archived_name": safe_name, "archived_path": str(dst), **fingerprint_file(dst)})
            atomic_write_text(sup_dir / "supplement_note.md", note.strip() + "\n")
            sub["supplement_files"] = copied_refs
            sub["supplement_note_sha256"] = fingerprint_file(sup_dir / "supplement_note.md")["raw_sha256"]
            sub["submission_digest"] = sha256_data({k: v for k, v in sub.items() if k != "submission_digest"})
            atomic_write_json(self.control_dir / f"gate_{gate_id}_{state['branch_id']}_rev{sub['submission_rev']}.json", sub)

            state["status"] = STATE_IN_REVIEW
            resp = {
                "gate_id": gate_id,
                "submission_rev": sub["submission_rev"],
                "status": STATE_IN_REVIEW,
                "archived_supplements": len(copied_refs),
            }
            self._commit_transition(
                state=state,
                action="submit_supplement",
                actor_role="executor",
                actor_id=actor_id or state["executor_id"],
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"gate_id": gate_id, "submission_rev": sub["submission_rev"]},
            )
            return resp

    def pause(
        self,
        *,
        reason: str,
        actor_role: str = "executor",
        actor_id: str = "executor",
        unknown_scope: str = "",
        session_id: str | None = None,
        expected_seq: int | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """任一方主动报告异常并冻结推进，记录现场快照与未知范围。"""
        with self._lock(f"pause:{actor_id}"):
            state = self.load_state()
            req_hash = sha256_data({"op": "pause", "reason": reason, "unknown_scope": unknown_scope})
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                session_id=session_id,
                expected_seq=expected_seq,
                require_active_session=(actor_role == "executor"),
            )
            if cached is not None:
                return cached
            ensure(state["status"] not in TERMINAL_STATES, "ALREADY_TERMINAL", "运行已结束，无需暂停。", exc_cls=StateError)
            return self._enter_pause_locked(
                state=state,
                reason=reason,
                actor_role=actor_role,
                actor_id=actor_id,
                unknown_scope=unknown_scope,
                request_id=request_id,
                payload_hash=req_hash,
            )

    def _enter_pause_locked(
        self,
        *,
        state: dict[str, Any],
        reason: str,
        actor_role: str,
        actor_id: str,
        unknown_scope: str,
        request_id: str | None,
        payload_hash: str,
    ) -> dict[str, Any]:
        inc_id = new_id("INC")
        if state["status"] != STATE_PAUSED:
            state["pre_pause_status"] = state["status"]
        inc = {
            "incident_id": inc_id,
            "at": utc_now_iso(),
            "branch_id": state["branch_id"],
            "previous_status": state["pre_pause_status"],
            "reported_by_role": actor_role,
            "reported_by_id": actor_id,
            "reason": reason.strip(),
            "unknown_scope": unknown_scope.strip(),
            "last_trusted_attempt": state["sealed_attempts"][-1]["attempt_id"] if state["sealed_attempts"] else "INIT",
            "ruling": None,
        }
        atomic_write_json(self.incidents_dir / f"{inc_id}.json", inc)
        state["incidents"].append(inc)
        state["status"] = STATE_PAUSED

        resp = {"incident_id": inc_id, "status": STATE_PAUSED, "reason": reason.strip()}
        self._commit_transition(
            state=state,
            action="pause",
            actor_role=actor_role,
            actor_id=actor_id,
            request_id=request_id,
            payload_hash=payload_hash,
            response=resp,
            extra={"incident_id": inc_id},
        )
        return resp

    def resume(
        self,
        *,
        authorizer: str,
        ruling_reason: str,
        target_status: str | None = None,
        request_id: str | None = None,
        expected_seq: int | None = None,
    ) -> dict[str, Any]:
        """经授权原位恢复暂停状态（仅限审核者或操作者）。"""
        with self._lock(f"resume:{authorizer}"):
            state = self.load_state()
            req_hash = sha256_data({"op": "resume", "authorizer": authorizer, "ruling_reason": ruling_reason, "target_status": target_status})
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                expected_seq=expected_seq,
                require_active_session=False,
            )
            if cached is not None:
                return cached
            ensure(state["status"] == STATE_PAUSED, "INVALID_STATE", f"仅处于 `{STATE_PAUSED}` 才可恢复。", exc_cls=StateError)
            ensure(len(authorizer.strip()) >= 2 and len(ruling_reason.strip()) >= 6, "MISSING_RULING", "恢复必须写明授权人与核验理由。", exc_cls=AuthorizationError)

            restore_status = target_status or state.get("pre_pause_status") or STATE_READY
            if state["incidents"]:
                inc = state["incidents"][-1]
                inc["ruling"] = {"action": "resume", "authorizer": authorizer, "reason": ruling_reason.strip(), "at": utc_now_iso()}
                atomic_write_json(self.incidents_dir / f"{inc['incident_id']}.json", inc)
            state["status"] = restore_status
            state["pre_pause_status"] = None

            resp = {"status": restore_status, "authorizer": authorizer, "ruling_reason": ruling_reason.strip()}
            self._commit_transition(
                state=state,
                action="resume",
                actor_role="operator",
                actor_id=authorizer,
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"restored_status": restore_status},
            )
            return resp

    def authorize_replay(
        self,
        *,
        replay_from_attempt: str,
        new_workspace_dir: Path,
        authorizer: str,
        reason: str,
        require_fresh_session: bool = True,
        request_id: str | None = None,
        expected_seq: int | None = None,
    ) -> dict[str, Any]:
        """授权从可信节点另开隔离分支重放（建设方案 §6.2、T09）：

        - 保留旧故障现场与被替代尝试（绝不抹除历史违规）；
        - 在新隔离目录按原始字节备份恢复可信基线（不在原目录破坏现场）；
        - 原回执不自动继承，被替换节点下游尝试全部标记 invalidated。
        """
        with self._lock(f"replay:{authorizer}"):
            state = self.load_state()
            new_ws = new_workspace_dir.resolve()
            req_hash = sha256_data(
                {
                    "op": "authorize_replay",
                    "replay_from_attempt": replay_from_attempt,
                    "new_workspace_dir": str(new_ws),
                    "authorizer": authorizer,
                    "reason": reason,
                }
            )
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                expected_seq=expected_seq,
                require_active_session=False,
            )
            if cached is not None:
                return cached

            ensure(
                state["status"] in {STATE_PAUSED, STATE_AWAITING_SUPPLEMENT, STATE_IN_REVIEW},
                "INVALID_STATE",
                f"当前状态 `{state['status']}` 不允许授权重放。",
                exc_cls=StateError,
            )
            ensure(len(authorizer.strip()) >= 2 and len(reason.strip()) >= 6, "MISSING_AUTHORIZATION", "授权重放需写明授权人与理由。", exc_cls=AuthorizationError)

            active_branch = state["branch_id"]
            branch_sealed = [s for s in state["sealed_attempts"] if s["branch_id"] == active_branch]

            if replay_from_attempt == "INIT":
                keep_count = 0
                backup_dir = self.backups_dir / "INIT"
                restored_baseline = state["initial_backup"]
            else:
                idx = next((i for i, s in enumerate(branch_sealed) if s["attempt_id"] == replay_from_attempt), None)
                ensure(idx is not None, "UNKNOWN_REPLAY_POINT", f"未找到可信重放起点 `{replay_from_attempt}`。", exc_cls=StateError)
                keep_count = idx + 1
                post_seal_backup = self.backups_dir / f"{replay_from_attempt}_post_seal"
                if post_seal_backup.is_dir():
                    backup_dir = post_seal_backup
                elif keep_count < len(branch_sealed):
                    next_attempt = branch_sealed[keep_count]["attempt_id"]
                    backup_dir = self.backups_dir / next_attempt
                elif state.get("current_step"):
                    backup_dir = Path(state["current_step"]["backup_dir"])
                else:
                    backup_dir = self.backups_dir / replay_from_attempt
                restored_baseline = None

            ensure(backup_dir.is_dir(), "MISSING_REPLAY_BACKUP", f"缺少可信重放备份目录：{backup_dir}", exc_cls=IntegrityError)

            # 归档当前污染现场清单（不动原目录文件，只读保留）
            replay_id = new_id("RPL")
            replaced = branch_sealed[keep_count:]
            kept = branch_sealed[:keep_count]
            old_branch_num = int(active_branch[1:]) if active_branch.startswith("B") and active_branch[1:].isdigit() else len(state["branch_history"])
            new_branch_id = f"B{old_branch_num + 1:02d}"

            ws_adapter = self._workspace_adapter(state)
            restore_cfg = dict(state["adapter_config"])
            restore_cfg["source_workspace_dir"] = state["workspace_dir"]
            restore_info = ws_adapter.restore_to_new_workspace(backup_dir, new_ws, restore_cfg)

            archive_manifest = {
                "replay_id": replay_id,
                "authorized_at": utc_now_iso(),
                "authorizer": authorizer,
                "reason": reason.strip(),
                "old_branch_id": active_branch,
                "new_branch_id": new_branch_id,
                "old_workspace_dir": state["workspace_dir"],
                "new_workspace_dir": str(new_ws),
                "replay_from_attempt": replay_from_attempt,
                "kept_attempts": [s["attempt_id"] for s in kept],
                "replaced_attempts": [s["attempt_id"] for s in replaced],
                "in_flight_abandoned_step": state["current_step"]["attempt_id"] if state.get("current_step") else None,
                "restore_info": restore_info,
            }
            atomic_write_json(self.archives_dir / f"{replay_id}_manifest.json", archive_manifest)

            # 迁移被替换尝试至 replaced_attempts（永久保留可检索！）
            for item in replaced:
                item_copy = dict(item)
                item_copy["replaced_by_branch"] = new_branch_id
                item_copy["replay_id"] = replay_id
                state["replaced_attempts"].append(item_copy)

            # 为新分支复制保留的前置有效尝试指针（带原封存摘要），但旧门禁回执不自动继承新分支后续步骤
            new_active_sealed = [s for s in state["sealed_attempts"] if s["branch_id"] != active_branch]
            for item in kept:
                inherited = dict(item)
                inherited["branch_id"] = new_branch_id
                inherited["inherited_from_branch"] = active_branch
                new_active_sealed.append(inherited)
            state["sealed_attempts"] = new_active_sealed

            # 标记旧分支停用，登记新分支
            for bh in state["branch_history"]:
                if bh["branch_id"] == active_branch:
                    bh["active"] = False
            state["branch_history"].append(
                {
                    "branch_id": new_branch_id,
                    "parent_branch_id": active_branch,
                    "replay_id": replay_id,
                    "created_at": utc_now_iso(),
                    "workspace_dir": str(new_ws),
                    "active": True,
                }
            )
            state["branch_id"] = new_branch_id
            state["workspace_dir"] = str(new_ws)
            state["adapter_config"]["workspace_dir"] = str(new_ws)
            state["current_step"] = None
            state["latest_baseline"] = ws_adapter.capture_baseline(new_ws, state["adapter_config"])
            state["visit_counts"] = {}
            rebuilt_facts: dict[str, Any] = {}
            for s in kept:
                state["visit_counts"][s["event_id"]] = state["visit_counts"].get(s["event_id"], 0) + 1
                # 仅从保留的有效封存步骤重建 facts，彻底清除被替代污染分支遗留的事实
                seal_p = self.steps_dir / s["attempt_id"] / "seal.json"
                if seal_p.is_file():
                    seal_obj = read_json(seal_p)
                    latest_idx = seal_obj.get("latest_verify_index")
                    if latest_idx:
                        vr_p = self.steps_dir / s["attempt_id"] / f"verify_{int(latest_idx):02d}" / "verify_record.json"
                        if vr_p.is_file():
                            vr_obj = read_json(vr_p)
                            obs_facts = vr_obj.get("observation", {}).get("facts")
                            if isinstance(obs_facts, dict):
                                rebuilt_facts.update(obs_facts)
                    rebuilt_facts[f"{s['event_id']}_outcome"] = seal_obj.get("latest_verify_outcome")
            state["facts"] = rebuilt_facts

            # 强制更换新会话租约，作废被污染旧会话（防长会话串台）
            new_session = state["active_session_id"]
            if require_fresh_session:
                state["revoked_sessions"].append(state["active_session_id"])
                new_session = new_id("sess")
                state["active_session_id"] = new_session

            if state["incidents"]:
                inc = state["incidents"][-1]
                if inc.get("ruling") is None:
                    inc["ruling"] = {"action": "authorize_replay", "replay_id": replay_id, "authorizer": authorizer, "reason": reason.strip(), "at": utc_now_iso()}
                    atomic_write_json(self.incidents_dir / f"{inc['incident_id']}.json", inc)

            state["status"] = STATE_READY
            state["pre_pause_status"] = None

            resp = {
                "replay_id": replay_id,
                "new_branch_id": new_branch_id,
                "new_workspace_dir": str(new_ws),
                "new_session_id": new_session,
                "replaced_attempts": [s["attempt_id"] for s in replaced],
                "status": STATE_READY,
            }
            self._commit_transition(
                state=state,
                action="authorize_replay",
                actor_role="operator",
                actor_id=authorizer,
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra=archive_manifest,
            )
            return resp

    def handoff_session(
        self,
        *,
        new_executor_id: str,
        operator_id: str = "operator",
        new_session_id: str | None = None,
        capabilities_note: str = "",
        request_id: str | None = None,
        expected_seq: int | None = None,
    ) -> dict[str, Any]:
        """跨会话 / 跨客户端接管：立即作废旧会话写入资格，并生成脱敏交接单。"""
        with self._lock(f"handoff:{operator_id}"):
            state = self.load_state()
            # 幂等请求哈希仅绑定调用方稳定入参，避免未传 new_session_id 时随机生成导致重试冲突
            req_hash = sha256_data(
                {
                    "op": "handoff",
                    "new_executor_id": new_executor_id,
                    "requested_session_id": new_session_id,
                    "capabilities_note": capabilities_note,
                }
            )
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                expected_seq=expected_seq,
                require_active_session=False,
            )
            if cached is not None:
                return cached
            ensure(state["status"] not in TERMINAL_STATES, "ALREADY_TERMINAL", "运行已结束，无需交接。", exc_cls=StateError)

            next_sess = new_session_id or new_id("sess")
            old_sess = state["active_session_id"]
            if old_sess not in state["revoked_sessions"]:
                state["revoked_sessions"].append(old_sess)
            state["active_session_id"] = next_sess
            state["executor_id"] = new_executor_id

            ws = self._active_workspace(state)
            brief = {
                "handed_off_at": utc_now_iso(),
                "run_id": state["run_id"],
                "branch_id": state["branch_id"],
                "new_session_hint": f"****{next_sess[-4:]}" if len(next_sess) >= 4 else "****",
                "new_executor_id": new_executor_id,
                "status": state["status"],
                "active_decisions": [
                    {
                        "decision_id": d["decision_id"],
                        "issue_ref": d["issue_ref"],
                        "new_expectation": d["new_expectation"],
                        "effective_from_step": d["effective_from_step"],
                    }
                    for d in state["decisions"]
                ],
                "sealed_count": len([s for s in state["sealed_attempts"] if s["branch_id"] == state["branch_id"]]),
                "capabilities_note": capabilities_note,
                "allowed_next_actions": self._allowed_actions_for_state(state["status"]),
                "session_distribution_note": "完整新 session_id 仅由操作者通过独立通道移交新会话，不写入共享工作区。",
            }
            atomic_write_json(ws / "_simlab_view" / "handoff_brief.json", brief)

            resp = {
                "old_session_id": old_sess,
                "new_session_id": next_sess,
                "new_executor_id": new_executor_id,
                "status": state["status"],
                "handoff_brief": str(ws / "_simlab_view" / "handoff_brief.json"),
            }
            self._commit_transition(
                state=state,
                action="handoff_session",
                actor_role="operator",
                actor_id=operator_id,
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"old_session_id": old_sess, "new_session_id": next_sess},
            )
            return resp

    def abort(
        self,
        *,
        authorizer: str,
        reason: str,
        request_id: str | None = None,
        expected_seq: int | None = None,
    ) -> dict[str, Any]:
        """正式中止运行（进入只读终态 ABORTED，保留全部既有记录）。"""
        with self._lock(f"abort:{authorizer}"):
            state = self.load_state()
            req_hash = sha256_data({"op": "abort", "authorizer": authorizer, "reason": reason})
            cached = self._check_request_guards(
                state,
                request_id=request_id,
                payload_hash=req_hash,
                expected_seq=expected_seq,
                require_active_session=False,
            )
            if cached is not None:
                return cached
            ensure(state["status"] not in TERMINAL_STATES, "ALREADY_TERMINAL", "运行已处于终态。", exc_cls=StateError)
            ensure(len(authorizer.strip()) >= 2 and len(reason.strip()) >= 4, "MISSING_AUTHORIZATION", "中止需写明授权人与原因。", exc_cls=AuthorizationError)
            state["status"] = STATE_ABORTED
            resp = {"status": STATE_ABORTED, "authorizer": authorizer, "reason": reason.strip()}
            self._commit_transition(
                state=state,
                action="abort",
                actor_role="operator",
                actor_id=authorizer,
                request_id=request_id,
                payload_hash=req_hash,
                response=resp,
                extra={"reason": reason.strip()},
            )
            return resp

    def _lock(self, owner: str):
        from .io_utils import run_exclusive_lock

        return run_exclusive_lock(self.lock_path, owner)
