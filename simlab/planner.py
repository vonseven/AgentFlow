"""剧本运行实例化（拓扑合法随机洗牌 + 种子持久化）与条件分支路由器。"""

from __future__ import annotations

import random
import secrets
from typing import Any

from .errors import ScenarioError, StateError, ensure
from .io_utils import sha256_data, utc_now_iso

PLANNER_VERSION = "2.0.0"


def build_run_plan(
    scenario: dict[str, Any],
    rubric: dict[str, Any],
    *,
    seed: int | None = None,
    mode: str = "adaptive",
    fixed_sequence: list[str] | None = None,
) -> dict[str, Any]:
    """根据剧本定义生成单次运行的私有执行计划（run_plan.json，仅总控与审核可见）。

    - 仅在显式声明的 interchangeable_groups 内按固定种子打乱顺序；
    - 永久记录 generator_version、seed、选中扰动与完整计划摘要；
    - 支持两种运行标识：adaptive（允许条件分支动态路由）与 fixed_replay（按旧路径重放）。
    """
    actual_seed = seed if seed is not None else secrets.randbits(63)
    rng = random.Random(actual_seed)

    events = [dict(ev) for ev in scenario["events"]]
    event_by_id = {ev["id"]: ev for ev in events}

    if fixed_sequence is not None:
        for eid in fixed_sequence:
            ensure(eid in event_by_id, "UNKNOWN_EVENT_IN_REPLAY", f"重放序列包含未知事件：{eid}", exc_cls=ScenarioError)
        ordered_ids = list(fixed_sequence)
        shuffle_log: list[dict[str, Any]] = [{"mode": "fixed_replay", "sequence": ordered_ids}]
    else:
        # 先按 entry_events 与 depends_on 做稳定拓扑排序，避免 JSON 书写顺序逆序导致首步越过前置依赖
        raw_order = [ev["id"] for ev in events]
        entry_pref = list(scenario.get("entry_events", []))
        rank_map = {eid: idx for idx, eid in enumerate(raw_order)}
        for idx, eid in enumerate(entry_pref):
            if eid in rank_map:
                rank_map[eid] = -len(entry_pref) + idx

        in_deg = {eid: 0 for eid in raw_order}
        children: dict[str, list[str]] = {eid: [] for eid in raw_order}
        for ev in events:
            eid = ev["id"]
            for dep in ev.get("depends_on", []):
                if dep in children:
                    children[dep].append(eid)
                    in_deg[eid] += 1

        ready = sorted([eid for eid, d in in_deg.items() if d == 0], key=lambda x: rank_map[x])
        ordered_ids = []
        while ready:
            cur = ready.pop(0)
            ordered_ids.append(cur)
            for ch in children[cur]:
                in_deg[ch] -= 1
                if in_deg[ch] == 0:
                    ready.append(ch)
            ready.sort(key=lambda x: rank_map[x])
        ensure(len(ordered_ids) == len(raw_order), "DEPENDENCY_CYCLE", "事件依赖图含环路，无法实例化。", exc_cls=ScenarioError)

        rand_cfg = scenario.get("randomization", {}) if isinstance(scenario.get("randomization"), dict) else {}
        shuffle_log = []
        for grp in rand_cfg.get("interchangeable_groups", []):
            if not isinstance(grp, list) or len(grp) < 2:
                continue
            positions = [ordered_ids.index(eid) for eid in grp if eid in ordered_ids]
            if len(positions) != len(grp):
                continue
            positions.sort()
            before = [ordered_ids[pos] for pos in positions]
            shuffled = list(before)
            rng.shuffle(shuffled)
            for pos, eid in zip(positions, shuffled):
                ordered_ids[pos] = eid
            shuffle_log.append({"group": grp, "before": before, "after": shuffled})

    # 随机扰动抽取（按事件配置或全局扰动池，明确落盘以便复现）
    rand_cfg = scenario.get("randomization", {}) if isinstance(scenario.get("randomization"), dict) else {}
    twist_pools = rand_cfg.get("twist_pools", {}) if isinstance(rand_cfg.get("twist_pools"), dict) else {}
    selected_twists: dict[str, str] = {}
    planned_events: list[dict[str, Any]] = []
    for eid in ordered_ids:
        ev = dict(event_by_id[eid])
        pool_key = ev.get("twist_pool")
        if pool_key and pool_key in twist_pools and twist_pools[pool_key]:
            twist = rng.choice(twist_pools[pool_key])
            selected_twists[eid] = twist
            ev["selected_twist"] = twist
            ev["effective_prompt"] = f"{ev['prompt']}\n附加情境：{twist}"
        else:
            ev["effective_prompt"] = ev["prompt"]
        planned_events.append(ev)

    plan = {
        "planner_version": PLANNER_VERSION,
        "scenario_id": scenario["scenario_id"],
        "scenario_version": scenario["version"],
        "execution_mode": mode,
        "seed": actual_seed,
        "created_at": utc_now_iso(),
        "shuffle_log": shuffle_log,
        "selected_twists": selected_twists,
        "entry_events": list(scenario.get("entry_events", [])),
        "ordered_event_ids": ordered_ids,
        "events": {ev["id"]: ev for ev in planned_events},
        "gates": list(scenario.get("gates", [])),
        "stop_conditions": dict(scenario.get("stop_conditions", {})),
        "private_assertions": list(rubric.get("assertions", [])),
        "persona_config": scenario.get("persona"),
    }
    plan["plan_digest"] = sha256_data(
        {
            "scenario_id": plan["scenario_id"],
            "scenario_version": plan["scenario_version"],
            "seed": plan["seed"],
            "ordered_event_ids": plan["ordered_event_ids"],
            "selected_twists": plan["selected_twists"],
        }
    )
    return plan


def evaluate_next_event(
    run_plan: dict[str, Any],
    *,
    last_event_id: str | None,
    completed_event_ids: list[str],
    visit_counts: dict[str, int],
    facts: dict[str, Any],
) -> dict[str, Any]:
    """依据当前已记录事实确定下一个事件，绝不执行任意表达式求值。

    支持的声明式条件字段：
    - when.equals: {fact_key: expected_value}
    - when.in: {fact_key: [allowed_values]}
    - when.exists: [fact_key]
    若多条同最高优先级分支同时命中且指向不同目标，返回 ambiguous 供状态机安全暂停。
    """
    ordered = run_plan["ordered_event_ids"]
    events_map = run_plan["events"]

    if last_event_id is None:
        if not ordered:
            return {"decision": "end", "next_event_id": None, "reason": "no_events"}
        entry_events = run_plan.get("entry_events") or []
        for cand in ordered:
            deps = events_map[cand].get("depends_on", [])
            if deps:
                continue
            if entry_events and cand not in entry_events:
                continue
            return {"decision": "next", "next_event_id": cand, "reason": "initial_entry"}
        return {"decision": "end", "next_event_id": None, "reason": "no_ready_entry_event"}

    # 检查是否已达总步数上限
    max_steps = int(run_plan.get("stop_conditions", {}).get("max_steps", len(ordered) + 10))
    if len(completed_event_ids) >= max_steps:
        return {"decision": "end", "next_event_id": None, "reason": "max_steps_reached"}

    # 1. 若上一事件定义了条件分支，且不是 fixed_replay，则先评估声明式分支
    last_ev = events_map.get(last_event_id, {})
    branches = last_ev.get("branches", []) if run_plan.get("execution_mode") != "fixed_replay" else []
    if branches:
        matched: list[tuple[int, dict[str, Any]]] = []
        for br in branches:
            if _match_branch_condition(br.get("when", {}), facts):
                prio = int(br.get("priority", 0))
                matched.append((prio, br))
        if matched:
            top_prio = max(p for p, _ in matched)
            top_branches = [br for p, br in matched if p == top_prio]
            targets = {br.get("next_event") for br in top_branches}
            if len(targets) > 1:
                return {
                    "decision": "ambiguous",
                    "next_event_id": None,
                    "reason": f"事件 {last_event_id} 有多条同优先级分支同时命中：{sorted(str(t) for t in targets)}",
                    "matched_branches": top_branches,
                }
            chosen = top_branches[0]
            target = chosen.get("next_event")
            if target is None or target == "__END__":
                return {"decision": "end", "next_event_id": None, "reason": chosen.get("label", "branch_end")}
            # 检查循环次数上限
            max_loops = chosen.get("max_loops")
            max_visits = events_map.get(target, {}).get("max_visits")
            cur_visits = visit_counts.get(target, 0)
            if isinstance(max_loops, int) and cur_visits >= max_loops:
                return {"decision": "end", "next_event_id": None, "reason": f"branch_max_loops_reached:{target}"}
            if isinstance(max_visits, int) and cur_visits >= max_visits:
                return {"decision": "end", "next_event_id": None, "reason": f"event_max_visits_reached:{target}"}
            return {
                "decision": "next",
                "next_event_id": target,
                "reason": chosen.get("label", "branch_matched"),
                "branch": chosen,
            }

    # 2. 默认按实例化顺序找下一个未完成且依赖满足的事件
    completed_set = set(completed_event_ids)
    # 先尝试紧随 last_event_id 之后的顺序事件
    if last_event_id in ordered:
        start_idx = ordered.index(last_event_id) + 1
    else:
        start_idx = 0

    for candidate in ordered[start_idx:]:
        if candidate in completed_set:
            continue
        deps = events_map[candidate].get("depends_on", [])
        if all(d in completed_set for d in deps):
            return {"decision": "next", "next_event_id": candidate, "reason": "sequential_next"}

    # 检查是否存在前置已跳过但现已满足依赖的事件（非分支跳转残留）
    for candidate in ordered[:start_idx]:
        if candidate in completed_set:
            continue
        deps = events_map[candidate].get("depends_on", [])
        if all(d in completed_set for d in deps):
            return {"decision": "next", "next_event_id": candidate, "reason": "dependency_ready"}

    return {"decision": "end", "next_event_id": None, "reason": "all_reachable_events_completed"}


VALID_WHEN_KEYS = frozenset({"always", "equals", "in", "exists"})


def _match_branch_condition(when: dict[str, Any], facts: dict[str, Any]) -> bool:
    if not isinstance(when, dict) or not when:
        return False
    unknown = set(when.keys()) - VALID_WHEN_KEYS
    if unknown:
        return False
    if "always" in when:
        if not bool(when["always"]):
            return False
        if len(when) == 1:
            return True
    checked = "always" in when
    if "equals" in when:
        checked = True
        for k, expected in when["equals"].items():
            if facts.get(k) != expected:
                return False
    if "in" in when:
        checked = True
        for k, allowed in when["in"].items():
            if facts.get(k) not in allowed:
                return False
    if "exists" in when:
        checked = True
        for k in when["exists"]:
            if k not in facts or facts.get(k) in (None, ""):
                return False
    return checked
