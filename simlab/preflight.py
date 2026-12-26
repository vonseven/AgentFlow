"""只读环境能力探测与运行初始化核验（simlab.preflight）。

严格区分“只读环境探测（零写入）”与“运行初始化核验”，
按剧本声明区分必需能力、可选能力与缺失限制。
"""

from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path
from typing import Any

from .adapters.registry import AdapterRegistry, build_default_registry
from .io_utils import read_json, utc_now_iso
from .linter import lint_scenario, load_scenario_bundle


def probe_environment(
    *,
    registry: AdapterRegistry | None = None,
    adapter_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """只读探测本机运行环境及全部已注册适配器能力（不写任何文件）。"""
    reg = registry or build_default_registry()
    adapters_report = {}
    for ad in reg.all_adapters():
        adapters_report[ad.name] = ad.probe_capabilities(adapter_config).to_dict()
    return {
        "probed_at": utc_now_iso(),
        "read_only": True,
        "platform": platform.platform(),
        "python_executable": sys.executable,
        "python_version": sys.version.split()[0],
        "git_available": bool(shutil.which("git")),
        "soffice_available": bool(shutil.which("soffice")),
        "adapters": adapters_report,
    }


def probe_scenario_preflight(
    scenario_dir: Path,
    *,
    workspace_dir: Path | None = None,
    registry: AdapterRegistry | None = None,
) -> dict[str, Any]:
    """针对具体剧本执行只读启动前核验：静态预检 + 所需适配器逐项能力检查。"""
    reg = registry or build_default_registry()
    lint_res = lint_scenario(scenario_dir, registry=reg)
    scenario, _ = load_scenario_bundle(scenario_dir)
    tp = scenario.get("target_profile", {})
    cfg = dict(tp.get("adapter_config", {}))
    if workspace_dir is not None:
        cfg["workspace_dir"] = str(workspace_dir.resolve())

    ws_name = str(tp.get("workspace_adapter", ""))
    ev_names = list(tp.get("evidence_adapters", []))
    required_caps = list(tp.get("required_capabilities", []))
    optional_caps = list(tp.get("optional_capabilities", []))

    probes: dict[str, Any] = {}
    live_caps: set[str] = set()
    missing_deps: list[str] = []
    limitations: list[str] = []

    if ws_name in reg.list_workspaces():
        p = reg.get_workspace(ws_name).probe_capabilities(cfg)
        probes[ws_name] = p.to_dict()
        live_caps.update(p.capabilities)
        missing_deps.extend(p.missing_requirements)
        limitations.extend(p.limitations)
    for en in ev_names:
        if en in reg.list_evidences():
            p = reg.get_evidence(en).probe_capabilities(cfg)
            probes[en] = p.to_dict()
            live_caps.update(p.capabilities)
            missing_deps.extend(p.missing_requirements)
            limitations.extend(p.limitations)

    missing_required_caps = sorted(set(required_caps) - live_caps)
    missing_optional_caps = sorted(set(optional_caps) - live_caps)
    unavailable_adapters = sorted(name for name, p in probes.items() if not p.get("available"))

    ready = bool(lint_res["valid"] and not missing_required_caps and not unavailable_adapters)
    return {
        "probed_at": utc_now_iso(),
        "read_only": True,
        "scenario_id": scenario.get("scenario_id"),
        "version": scenario.get("version"),
        "ready": ready,
        "lint_valid": lint_res["valid"],
        "lint_error_count": lint_res["error_count"],
        "lint_errors": lint_res["errors"],
        "missing_required_capabilities": missing_required_caps,
        "missing_optional_capabilities": missing_optional_caps,
        "missing_dependencies": sorted(set(missing_deps)),
        "limitations": limitations,
        "adapter_probes": probes,
    }


def verify_run_init(control_dir: Path) -> dict[str, Any]:
    """只读核验已初始化的运行目录结构与隔离边界（不含任何未来卡泄露）。"""
    ctrl = control_dir.resolve()
    state = read_json(ctrl / "state.json")
    ws = Path(state["workspace_dir"]).resolve()
    proj_dir = ws / "_simlab_view"
    issues: list[str] = []

    try:
        ctrl.relative_to(ws)
        issues.append("控制区位于执行工作区内部，存在直接泄题风险")
    except ValueError:
        pass

    for banned in ("run_plan.json", "rubric.json", "scenario_snapshot.json"):
        if (ws / banned).exists() or (proj_dir / banned).exists():
            issues.append(f"执行工作区出现禁止暴露的私有文件：{banned}")

    if not (ctrl / "backups" / "INIT" / "backup_manifest.json").is_file():
        issues.append("缺少初始原始字节备份清单（backups/INIT/backup_manifest.json）")
    if not (proj_dir / "status.json").is_file():
        issues.append("缺少执行区只读状态投影（_simlab_view/status.json）")

    return {
        "run_id": state["run_id"],
        "scenario_id": state["scenario_id"],
        "status": state["status"],
        "ok": len(issues) == 0,
        "issues": issues,
    }
