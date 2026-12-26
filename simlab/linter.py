"""剧本静态检查（Lint）与版本化发布器。

在发出第一张任务卡前，确定性拦截以下编剧缺陷（对应 T01）：
1. 缺失核心字段、重复事件 ID 或缺失依赖引用；
2. 从起点不可达的孤立节点；
3. 依赖图环路或条件分支无出口循环（缺少 max_loops 上限）；
4. 互斥要求（如只读/verify_only 与 must_modify 冲突、input_mode=none 与必需新文件冲突、同对象冲突策略）；
5. 公开区/执行可见文本引用私有答案、隐藏验收路径或声明的禁泄词；
6. 无法判定的验收断言（缺少目标/独立预期/比较方法或声明的证据类型不被已选适配器支持）；
7. 目标适配器不存在或不支持必需能力；
8. 剧本包含禁止执行的任意命令/表达式字段。

同时明确区分“硬错误（阻断发布）”与“语义提醒（需人工/审核走读）”，
不虚假承诺静态扫描能识别所有自由文本歧义。
"""

from __future__ import annotations

import re
from collections import deque
from pathlib import Path
from typing import Any

from .adapters.registry import AdapterRegistry, build_default_registry
from .errors import ScenarioError, ensure
from .io_utils import atomic_write_json, read_json, read_text_utf8, safe_resolve_under, sha256_data, snapshot_directory, utc_now_iso
from .models import ASSERTION_KINDS, EOL_POLICIES, EVENT_KINDS, INPUT_MODES, OBJECT_POLICIES

SUPPORTED_SCHEMA_VERSIONS = frozenset({"2.0"})
FORBIDDEN_EXEC_KEYS = frozenset({"shell", "command", "eval", "exec", "python_code", "script_inline"})
DEFAULT_PRIVATE_PATH_MARKERS = (
    "rubric.json",
    "private_rubric",
    "private_answers",
    "独立验收对照",
    "answer_key",
    "secret_expectation",
)


def load_scenario_bundle(scenario_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """读取剧本目录中的公开定义（scenario.json）与私有验收表（rubric.json）。"""
    scenario_dir = scenario_dir.resolve()
    ensure(scenario_dir.is_dir(), "SCENARIO_DIR_MISSING", f"剧本目录不存在：{scenario_dir}", exc_cls=ScenarioError)
    scenario_file = safe_resolve_under(scenario_dir, "scenario.json")
    scenario = read_json(scenario_file)
    ensure(isinstance(scenario, dict), "INVALID_SCENARIO", "scenario.json 顶层必须为 JSON 对象", exc_cls=ScenarioError)

    rubric_rel = scenario.get("private_rubric_file", "rubric.json")
    rubric_path = safe_resolve_under(scenario_dir, rubric_rel)
    rubric: dict[str, Any] = {}
    if rubric_path.is_file():
        loaded = read_json(rubric_path)
        ensure(isinstance(loaded, dict), "INVALID_RUBRIC", f"{rubric_rel} 顶层必须为 JSON 对象", exc_cls=ScenarioError)
        rubric = loaded
    return scenario, rubric


VALID_BRANCH_WHEN_KEYS = frozenset({"always", "equals", "in", "exists"})


def _scan_forbidden_keys(obj: Any, path_prefix: str, errors: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            full = f"{path_prefix}.{k}" if path_prefix else k
            if k in FORBIDDEN_EXEC_KEYS:
                errors.append(
                    {
                        "code": "FORBIDDEN_ARBITRARY_COMMAND",
                        "location": full,
                        "message": f"剧本禁止声明任意可执行命令或代码字段 `{k}`，必须通过已注册适配器能力调用。",
                    }
                )
            _scan_forbidden_keys(v, full, errors)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_forbidden_keys(item, f"{path_prefix}[{idx}]", errors)


def lint_scenario(
    scenario_dir: Path,
    *,
    registry: AdapterRegistry | None = None,
) -> dict[str, Any]:
    """对剧本包执行全量静态检查，返回结构化检查结果（errors / warnings）。"""
    reg = registry or build_default_registry()
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    scenario, rubric = load_scenario_bundle(scenario_dir)
    _scan_forbidden_keys(scenario, "scenario", errors)
    _scan_forbidden_keys(rubric, "rubric", errors)

    # 1. 基础必填字段检查
    required_top = [
        "schema_version",
        "scenario_id",
        "version",
        "goal",
        "boundaries",
        "target_profile",
        "roles",
        "initial_state",
        "events",
        "gates",
        "stop_conditions",
    ]
    for field_name in required_top:
        if field_name not in scenario or scenario[field_name] in (None, "", []):
            if field_name == "gates" and isinstance(scenario.get("gates"), list):
                # 允许 0 个中途门禁（但给出提醒：建议至少设终审门禁）
                warnings.append(
                    {
                        "code": "NO_GATES_DECLARED",
                        "location": "scenario.gates",
                        "message": "剧本未声明审核门禁（gates 为空），仅适用于无需审核签发的纯冒烟测试。",
                    }
                )
                continue
            errors.append(
                {
                    "code": "MISSING_REQUIRED_FIELD",
                    "location": f"scenario.{field_name}",
                    "message": f"缺少必填字段：{field_name}",
                }
            )

    if str(scenario.get("schema_version", "")) not in SUPPORTED_SCHEMA_VERSIONS:
        errors.append(
            {
                "code": "UNSUPPORTED_SCHEMA_VERSION",
                "location": "scenario.schema_version",
                "message": f"不支持的 schema_version：{scenario.get('schema_version')}（支持：{sorted(SUPPORTED_SCHEMA_VERSIONS)}）",
            }
        )

    scenario_id = str(scenario.get("scenario_id", ""))
    if scenario_id and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}", scenario_id):
        errors.append(
            {
                "code": "INVALID_SCENARIO_ID",
                "location": "scenario.scenario_id",
                "message": f"scenario_id 格式不合法（仅允许字母/数字/._-）：{scenario_id}",
            }
        )

    # 2. 适配器与能力检查
    target_profile = scenario.get("target_profile") if isinstance(scenario.get("target_profile"), dict) else {}
    ws_name = str(target_profile.get("workspace_adapter", ""))
    ev_names = list(target_profile.get("evidence_adapters", []))
    req_caps = list(target_profile.get("required_capabilities", []))
    eol_policy = str(target_profile.get("eol_policy", "strict"))

    if eol_policy not in EOL_POLICIES:
        errors.append(
            {
                "code": "INVALID_EOL_POLICY",
                "location": "scenario.target_profile.eol_policy",
                "message": f"不支持的 eol_policy：{eol_policy}（可选：{sorted(EOL_POLICIES)}）",
            }
        )

    if ws_name not in reg.list_workspaces():
        errors.append(
            {
                "code": "UNKNOWN_WORKSPACE_ADAPTER",
                "location": "scenario.target_profile.workspace_adapter",
                "message": f"未注册的 workspace_adapter：{ws_name}（可用：{reg.list_workspaces()}）",
            }
        )
    for idx, ev_name in enumerate(ev_names):
        if ev_name not in reg.list_evidences():
            errors.append(
                {
                    "code": "UNKNOWN_EVIDENCE_ADAPTER",
                    "location": f"scenario.target_profile.evidence_adapters[{idx}]",
                    "message": f"未注册的 evidence_adapter：{ev_name}（可用：{reg.list_evidences()}）",
                }
            )

    declared_caps = reg.declared_capabilities_for(ws_name, ev_names)
    supported_ev_types = reg.supported_evidence_types_for(ws_name, ev_names)
    for cap in req_caps:
        if cap not in declared_caps:
            errors.append(
                {
                    "code": "MISSING_ADAPTER_CAPABILITY",
                    "location": "scenario.target_profile.required_capabilities",
                    "message": f"已选适配器组合不支持必需能力 `{cap}`（当前支持：{sorted(declared_caps)}）",
                }
            )

    # 3. 角色与权限边界检查
    roles = scenario.get("roles") if isinstance(scenario.get("roles"), dict) else {}
    if "executor" not in roles:
        errors.append(
            {
                "code": "MISSING_ROLE",
                "location": "scenario.roles.executor",
                "message": "必须定义 executor 角色及其可见范围与禁止动作。",
            }
        )
    else:
        ex_role = roles["executor"] if isinstance(roles["executor"], dict) else {}
        vis = set(ex_role.get("visible", []))
        if vis & {"private_rubric", "private_answers", "future_events", "all_run_plan"}:
            errors.append(
                {
                    "code": "ANSWER_LEAK_IN_ROLE_VISIBILITY",
                    "location": "scenario.roles.executor.visible",
                    "message": f"执行者可见范围不得包含私有答案或未来事件：{sorted(vis & {'private_rubric', 'private_answers', 'future_events', 'all_run_plan'})}",
                }
            )
        allowed_set = set(ex_role.get("allowed_actions", []))
        forbidden_set = set(ex_role.get("forbidden_actions", []))
        overlap = allowed_set & forbidden_set
        if overlap:
            errors.append(
                {
                    "code": "CONFLICTING_ROLE_PERMISSIONS",
                    "location": "scenario.roles.executor",
                    "message": f"执行者允许动作与禁止动作存在互斥重叠：{sorted(overlap)}",
                }
            )

    # 4. 初始样本/夹具检查
    initial_state = scenario.get("initial_state") if isinstance(scenario.get("initial_state"), dict) else {}
    fixtures_rel = initial_state.get("fixtures_dir")
    if fixtures_rel:
        try:
            fx_path = safe_resolve_under(scenario_dir, fixtures_rel)
            if not fx_path.exists():
                errors.append(
                    {
                        "code": "MISSING_FIXTURES_DIR",
                        "location": "scenario.initial_state.fixtures_dir",
                        "message": f"声明的夹具目录不存在：{fixtures_rel}",
                    }
                )
        except Exception as exc:
            errors.append(
                {
                    "code": "INVALID_FIXTURES_PATH",
                    "location": "scenario.initial_state.fixtures_dir",
                    "message": str(exc),
                }
            )

    # 5. 事件结构、互斥要求、依赖图与可达性检查
    events = scenario.get("events") if isinstance(scenario.get("events"), list) else []
    event_map: dict[str, dict[str, Any]] = {}
    for idx, ev in enumerate(events):
        loc = f"scenario.events[{idx}]"
        if not isinstance(ev, dict):
            errors.append({"code": "INVALID_EVENT", "location": loc, "message": "事件项必须为对象"})
            continue
        eid = str(ev.get("id", "")).strip()
        if not eid:
            errors.append({"code": "MISSING_EVENT_ID", "location": loc, "message": "事件缺少稳定 id"})
            continue
        if eid in event_map:
            errors.append({"code": "DUPLICATE_EVENT_ID", "location": loc, "message": f"重复的事件 ID：{eid}"})
            continue
        event_map[eid] = ev

        kind = str(ev.get("kind", "modify"))
        input_mode = str(ev.get("input_mode", "none"))
        if kind not in EVENT_KINDS:
            errors.append({"code": "INVALID_EVENT_KIND", "location": f"{loc}.kind", "message": f"不支持的事件类型：{kind}"})
        if input_mode not in INPUT_MODES:
            errors.append({"code": "INVALID_INPUT_MODE", "location": f"{loc}.input_mode", "message": f"不支持的 input_mode：{input_mode}"})
        if not str(ev.get("prompt", "")).strip():
            errors.append({"code": "EMPTY_PROMPT", "location": f"{loc}.prompt", "message": f"事件 {eid} 缺少可见任务描述 prompt"})

        # 检查互斥要求：input_mode == none 但声明了 required_inputs
        req_inputs = ev.get("required_inputs", [])
        if input_mode == "none" and req_inputs:
            errors.append(
                {
                    "code": "CONFLICTING_INPUT_REQUIREMENT",
                    "location": f"{loc}.input_mode",
                    "message": f"事件 {eid} 声明 input_mode=none，但同时要求新增输入 {req_inputs}",
                }
            )

        # 检查对象变更约束互斥
        obj_policies = ev.get("object_policies", {})
        if not isinstance(obj_policies, dict):
            errors.append({"code": "INVALID_OBJECT_POLICIES", "location": f"{loc}.object_policies", "message": "object_policies 必须为对象映射"})
            obj_policies = {}
        for obj_key, pol in obj_policies.items():
            if pol not in OBJECT_POLICIES:
                errors.append(
                    {
                        "code": "INVALID_OBJECT_POLICY",
                        "location": f"{loc}.object_policies.{obj_key}",
                        "message": f"事件 {eid} 对象 `{obj_key}` 策略 `{pol}` 不在 {sorted(OBJECT_POLICIES)} 内",
                    }
                )
            if kind == "verify_only" and pol == "must_modify":
                errors.append(
                    {
                        "code": "CONFLICTING_READONLY_MUTATION",
                        "location": f"{loc}.object_policies.{obj_key}",
                        "message": f"事件 {eid} 为 verify_only 只读核实，与对象 `{obj_key}` 的 must_modify 要求互斥",
                    }
                )
        if ev.get("readonly", False) and any(p == "must_modify" for p in obj_policies.values()):
            errors.append(
                {
                    "code": "CONFLICTING_READONLY_MUTATION",
                    "location": f"{loc}.readonly",
                    "message": f"事件 {eid} 标记 readonly=true，却包含 must_modify 对象",
                }
            )
        # 检查同一事件对象既在 must_modify 又在 forbid_touch（支持显式列表写法时）
        if isinstance(ev.get("must_modify_objects"), list) and isinstance(ev.get("forbid_touch_objects"), list):
            both = set(ev["must_modify_objects"]) & set(ev["forbid_touch_objects"])
            if both:
                errors.append(
                    {
                        "code": "CONFLICTING_OBJECT_LISTS",
                        "location": loc,
                        "message": f"事件 {eid} 同时将 {sorted(both)} 声明为必改和禁止触碰",
                    }
                )

        # 检查证据能力支持
        for ev_type in ev.get("required_evidence", []):
            if ev_type not in supported_ev_types:
                errors.append(
                    {
                        "code": "UNSUPPORTED_EVIDENCE_TYPE",
                        "location": f"{loc}.required_evidence",
                        "message": f"事件 {eid} 要求证据类型 `{ev_type}`，当前适配器组合仅支持 {sorted(supported_ev_types)}",
                    }
                )

    # 6. 依赖引用、环路检测与起点可达性（DAG + 分支环路出口上限检查）
    in_degree: dict[str, int] = {eid: 0 for eid in event_map}
    adj: dict[str, list[str]] = {eid: [] for eid in event_map}
    for eid, ev in event_map.items():
        deps = ev.get("depends_on", [])
        if not isinstance(deps, list):
            errors.append({"code": "INVALID_DEPENDS_ON", "location": f"event:{eid}.depends_on", "message": "depends_on 必须为列表"})
            continue
        for dep in deps:
            if dep == eid:
                errors.append({"code": "SELF_DEPENDENCY", "location": f"event:{eid}.depends_on", "message": f"事件 {eid} 不能依赖自身"})
            elif dep not in event_map:
                errors.append(
                    {
                        "code": "MISSING_DEPENDENCY",
                        "location": f"event:{eid}.depends_on",
                        "message": f"事件 {eid} 依赖了不存在的前置事件 `{dep}`",
                    }
                )
            else:
                adj[dep].append(eid)
                in_degree[eid] += 1

    # Kahn 拓扑检测依赖环
    q = deque([eid for eid, deg in in_degree.items() if deg == 0])
    visited_topo: list[str] = []
    deg_copy = dict(in_degree)
    while q:
        cur = q.popleft()
        visited_topo.append(cur)
        for nxt in adj[cur]:
            deg_copy[nxt] -= 1
            if deg_copy[nxt] == 0:
                q.append(nxt)
    if len(visited_topo) != len(event_map):
        cycle_nodes = sorted(set(event_map) - set(visited_topo))
        errors.append(
            {
                "code": "DEPENDENCY_CYCLE",
                "location": "scenario.events",
                "message": f"事件依赖图存在循环依赖，无法推进：{cycle_nodes}",
            }
        )

    # 检查显式起点与分支图可达性 + 循环出口上限
    entry_events = scenario.get("entry_events")
    if entry_events is None:
        entry_events = [eid for eid, deg in in_degree.items() if deg == 0]
    else:
        for ee in entry_events:
            if ee not in event_map:
                errors.append({"code": "MISSING_ENTRY_EVENT", "location": "scenario.entry_events", "message": f"入口事件 `{ee}` 不存在"})

    branch_adj: dict[str, list[tuple[str, dict[str, Any]]]] = {eid: [] for eid in event_map}
    for eid, ev in event_map.items():
        for b_idx, br in enumerate(ev.get("branches", [])):
            if not isinstance(br, dict):
                errors.append({"code": "INVALID_BRANCH", "location": f"event:{eid}.branches[{b_idx}]", "message": "分支定义必须为对象"})
                continue
            when = br.get("when")
            if not isinstance(when, dict) or not when:
                errors.append(
                    {
                        "code": "INVALID_BRANCH_CONDITION",
                        "location": f"event:{eid}.branches[{b_idx}].when",
                        "message": f"事件 {eid} 分支条件 when 必须为非空字典",
                    }
                )
            else:
                bad_keys = sorted(set(when.keys()) - VALID_BRANCH_WHEN_KEYS)
                if bad_keys:
                    errors.append(
                        {
                            "code": "INVALID_BRANCH_CONDITION",
                            "location": f"event:{eid}.branches[{b_idx}].when",
                            "message": f"事件 {eid} 分支条件含非法键 {bad_keys}（仅允许：{sorted(VALID_BRANCH_WHEN_KEYS)}）",
                        }
                    )
            target = br.get("next_event")
            if target is not None and target != "__END__" and target not in event_map:
                errors.append(
                    {
                        "code": "MISSING_BRANCH_TARGET",
                        "location": f"event:{eid}.branches[{b_idx}].next_event",
                        "message": f"分支指向不存在的目标事件 `{target}`",
                    }
                )
            elif target in event_map:
                branch_adj[eid].append((target, br))

    # 联合图可达性（从 entry_events 出发沿 depends_on 后继 + branches 探索）
    if entry_events and event_map:
        reachable: set[str] = set()
        bfs = deque([e for e in entry_events if e in event_map])
        while bfs:
            cur = bfs.popleft()
            if cur in reachable:
                continue
            reachable.add(cur)
            for nxt in adj.get(cur, []):
                if nxt not in reachable:
                    bfs.append(nxt)
            for nxt, _ in branch_adj.get(cur, []):
                if nxt not in reachable:
                    bfs.append(nxt)
        # 若使用显式 entry_events，未从入口可达的节点判不可达
        if "entry_events" in scenario:
            unreachable = sorted(set(event_map) - reachable)
            if unreachable:
                errors.append(
                    {
                        "code": "UNREACHABLE_NODE",
                        "location": "scenario.events",
                        "message": f"存在从入口不可达的孤立节点：{unreachable}",
                    }
                )

    # 检测分支回边（循环）是否缺少 max_loops 退出条件
    stop_conds = scenario.get("stop_conditions") if isinstance(scenario.get("stop_conditions"), dict) else {}
    global_max_steps = stop_conds.get("max_steps")
    if not isinstance(global_max_steps, int) or global_max_steps <= 0:
        errors.append(
            {
                "code": "MISSING_MAX_STEPS",
                "location": "scenario.stop_conditions.max_steps",
                "message": "stop_conditions.max_steps 必须为正整数，以保证流程可终止。",
            }
        )

    # DFS 找分支环路
    color: dict[str, int] = {eid: 0 for eid in event_map}
    stack_edges: list[tuple[str, str, dict[str, Any]]] = []

    def _dfs_branch(u: str) -> None:
        color[u] = 1
        for v, br in branch_adj.get(u, []):
            if color[v] == 1:
                # 发现回边 u -> v
                has_bound = (
                    isinstance(br.get("max_loops"), int) and br["max_loops"] > 0
                ) or (
                    isinstance(event_map[v].get("max_visits"), int) and event_map[v]["max_visits"] > 0
                )
                if not has_bound:
                    errors.append(
                        {
                            "code": "UNBOUNDED_LOOP",
                            "location": f"event:{u}.branches",
                            "message": f"分支回边 `{u} -> {v}` 构成循环，但既未在分支设置 max_loops，也未在目标事件设置 max_visits 退出上限。",
                        }
                    )
            elif color[v] == 0:
                stack_edges.append((u, v, br))
                _dfs_branch(v)
                stack_edges.pop()
        color[u] = 2

    for eid in event_map:
        if color[eid] == 0:
            _dfs_branch(eid)

    # 7. 审核门禁与随机洗牌组检查
    gates = scenario.get("gates") if isinstance(scenario.get("gates"), list) else []
    gate_ids: set[str] = set()
    gate_after_map: dict[str, str] = {}
    for g_idx, g in enumerate(gates):
        gloc = f"scenario.gates[{g_idx}]"
        if not isinstance(g, dict):
            errors.append({"code": "INVALID_GATE", "location": gloc, "message": "门禁项必须为对象"})
            continue
        gid = str(g.get("id", "")).strip()
        after_ev = str(g.get("after_event", "")).strip()
        if not gid:
            errors.append({"code": "MISSING_GATE_ID", "location": gloc, "message": "门禁缺少 id"})
        elif gid in gate_ids:
            errors.append({"code": "DUPLICATE_GATE_ID", "location": gloc, "message": f"重复门禁 id：{gid}"})
        gate_ids.add(gid)
        if after_ev not in event_map:
            errors.append(
                {
                    "code": "MISSING_GATE_EVENT",
                    "location": f"{gloc}.after_event",
                    "message": f"门禁 {gid} 挂载了不存在的事件 `{after_ev}`",
                }
            )
        else:
            gate_after_map[after_ev] = gid

    rand_cfg = scenario.get("randomization") if isinstance(scenario.get("randomization"), dict) else {}
    for g_idx, grp in enumerate(rand_cfg.get("interchangeable_groups", [])):
        if not isinstance(grp, list) or len(grp) < 2:
            warnings.append({"code": "SMALL_SHUFFLE_GROUP", "location": f"scenario.randomization.interchangeable_groups[{g_idx}]", "message": "可交换组少于 2 个事件，无洗牌效果"})
            continue
        grp_set = set(grp)
        ext_dep_sigs: set[tuple[str, ...]] = set()
        for member in grp:
            if member not in event_map:
                errors.append({"code": "MISSING_SHUFFLE_MEMBER", "location": f"scenario.randomization.interchangeable_groups[{g_idx}]", "message": f"可交换组引用了不存在事件 `{member}`"})
                continue
            deps_set = set(event_map[member].get("depends_on", []))
            internal_deps = deps_set & grp_set
            if internal_deps:
                errors.append(
                    {
                        "code": "SHUFFLE_DEPENDENCY_CONFLICT",
                        "location": f"scenario.randomization.interchangeable_groups[{g_idx}]",
                        "message": f"可交换组内事件 `{member}` 依赖同组事件 {sorted(internal_deps)}，不允许打乱顺序",
                    }
                )
            ext_dep_sigs.add(tuple(sorted(deps_set - grp_set)))
        if len(ext_dep_sigs) > 1:
            errors.append(
                {
                    "code": "SHUFFLE_EXTERNAL_DEP_MISMATCH",
                    "location": f"scenario.randomization.interchangeable_groups[{g_idx}]",
                    "message": f"可交换组 {grp} 成员的外部前置依赖不一致，打乱可能破坏依赖顺序",
                }
            )

    # 8. 私有验收表检查（可判定性 + 证据能力对齐）
    assertions = rubric.get("assertions", [])
    if not isinstance(assertions, list) or not assertions:
        errors.append(
            {
                "code": "MISSING_ACCEPTANCE_ASSERTIONS",
                "location": "rubric.assertions",
                "message": "私有验收表缺少可判定的 assertions 列表。",
            }
        )
    else:
        seen_aid: set[str] = set()
        covered_events: set[str] = set()
        for a_idx, item in enumerate(assertions):
            aloc = f"rubric.assertions[{a_idx}]"
            if not isinstance(item, dict):
                errors.append({"code": "INVALID_ASSERTION", "location": aloc, "message": "断言必须为对象"})
                continue
            aid = str(item.get("id", "")).strip()
            a_ev = str(item.get("event_id", "")).strip()
            a_kind = str(item.get("kind", "")).strip()
            a_ev_type = str(item.get("evidence_type", "")).strip()
            if not aid or aid in seen_aid:
                errors.append({"code": "INVALID_ASSERTION_ID", "location": aloc, "message": f"断言 ID 缺失或重复：{aid}"})
            seen_aid.add(aid)
            if a_ev != "*" and a_ev not in event_map:
                errors.append({"code": "MISSING_ASSERTION_EVENT", "location": f"{aloc}.event_id", "message": f"断言 {aid} 引用不存在事件 `{a_ev}`"})
            else:
                covered_events.add(a_ev)
            if a_kind not in ASSERTION_KINDS:
                errors.append({"code": "INVALID_ASSERTION_KIND", "location": f"{aloc}.kind", "message": f"断言 {aid} 的 kind `{a_kind}` 无效"})
            if not str(item.get("expected", "")).strip() or not str(item.get("target", "")).strip():
                errors.append(
                    {
                        "code": "UNVERIFIABLE_ASSERTION",
                        "location": aloc,
                        "message": f"断言 {aid} 缺少明确 target 或 expected，无法客观判定",
                    }
                )
            if not a_ev_type:
                errors.append({"code": "MISSING_EVIDENCE_BINDING", "location": f"{aloc}.evidence_type", "message": f"断言 {aid} 未绑定证据类型"})
            elif a_ev_type not in supported_ev_types:
                errors.append(
                    {
                        "code": "UNSUPPORTED_ASSERTION_EVIDENCE",
                        "location": f"{aloc}.evidence_type",
                        "message": f"断言 {aid} 需要证据类型 `{a_ev_type}`，当前适配器组合不支持",
                    }
                )
        if "*" not in covered_events:
            uncovered = sorted(set(event_map) - covered_events)
            if uncovered:
                warnings.append(
                    {
                        "code": "EVENTS_WITHOUT_ASSERTIONS",
                        "location": "rubric.assertions",
                        "message": f"以下事件未在 rubric.assertions 中配置专属断言（请人工确认是否仅靠全局断言）：{uncovered}",
                    }
                )

    # 9. 公开区答案与剧透泄漏检查
    spoiler_terms: list[str] = list(DEFAULT_PRIVATE_PATH_MARKERS)
    spoiler_terms.extend(str(t) for t in rubric.get("spoiler_guard_terms", []) if str(t).strip())
    public_texts: list[tuple[str, str]] = [
        ("scenario.goal", str(scenario.get("goal", ""))),
        ("scenario.boundaries", " ".join(str(x) for x in scenario.get("boundaries", []))),
    ]
    for eid, ev in event_map.items():
        public_texts.append((f"event:{eid}.prompt", str(ev.get("prompt", ""))))
        for att in ev.get("public_attachments", []):
            public_texts.append((f"event:{eid}.public_attachments", str(att)))
            try:
                att_path = safe_resolve_under(scenario_dir, att)
                if att_path.is_file() and att_path.suffix.lower() in {".md", ".txt", ".json", ".html", ".csv"}:
                    public_texts.append((f"attachment:{att}", read_text_utf8(att_path)))
            except Exception:
                pass

    for loc, txt in public_texts:
        low = txt.lower()
        for term in spoiler_terms:
            if term.lower() in low:
                errors.append(
                    {
                        "code": "PUBLIC_SPOILER_LEAK",
                        "location": loc,
                        "message": f"执行者可见内容命中私有答案/敏感标记 `{term}`，存在泄题风险。",
                    }
                )

    # 明确声明静态检查边界（诚实提醒）
    warnings.append(
        {
            "code": "HUMAN_SEMANTIC_REVIEW_REQUIRED",
            "location": "scenario",
            "message": "静态预检无法替代人工走读：自由文本中的隐性暗示、业务逻辑矛盾和人格自然度仍需编剧与审核者人工确认。",
        }
    )

    return {
        "scenario_dir": str(scenario_dir.resolve()),
        "scenario_id": scenario_id,
        "version": str(scenario.get("version", "")),
        "valid": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def publish_scenario(
    scenario_dir: Path,
    *,
    publisher: str = "author",
    registry: AdapterRegistry | None = None,
) -> dict[str, Any]:
    """静态预检通过后生成不可变发布清单（published_manifest.json）。"""
    scenario_dir = scenario_dir.resolve()
    report = lint_scenario(scenario_dir, registry=registry)
    ensure(
        report["valid"],
        "LINT_FAILED",
        f"剧本静态检查未通过（{report['error_count']} 项错误），拒绝发布。",
        exc_cls=ScenarioError,
        details=report,
    )
    scenario, rubric = load_scenario_bundle(scenario_dir)
    tree = snapshot_directory(scenario_dir, ignore_names={"__pycache__", ".git"}, ignore_prefixes=("published_manifest.json",))
    bundle_digest = sha256_data(tree)

    manifest = {
        "schema_version": scenario["schema_version"],
        "scenario_id": scenario["scenario_id"],
        "version": scenario["version"],
        "published_at": utc_now_iso(),
        "published_by": publisher,
        "bundle_digest": bundle_digest,
        "lint_warnings": report["warnings"],
        "files": tree,
        "public_event_ids": [ev["id"] for ev in scenario["events"]],
        "private_assertion_ids": [a["id"] for a in rubric.get("assertions", [])],
    }
    atomic_write_json(scenario_dir / "published_manifest.json", manifest)
    return manifest
