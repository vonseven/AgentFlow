"""固定能力清单注册表（拒绝剧本注入任意命令或动态代码执行）。"""

from __future__ import annotations

from typing import Any

from ..errors import AdapterError
from .base import BaseAdapter, EvidenceAdapter, WorkspaceAdapter


class AdapterRegistry:
    """集中管理已注册的工作区适配器与观测适配器。"""

    def __init__(self) -> None:
        self._workspaces: dict[str, WorkspaceAdapter] = {}
        self._evidences: dict[str, EvidenceAdapter] = {}

    def register_workspace(self, adapter: WorkspaceAdapter) -> None:
        self._workspaces[adapter.name] = adapter

    def register_evidence(self, adapter: EvidenceAdapter) -> None:
        self._evidences[adapter.name] = adapter

    def get_workspace(self, name: str) -> WorkspaceAdapter:
        if name not in self._workspaces:
            raise AdapterError(
                "UNKNOWN_WORKSPACE_ADAPTER",
                f"未注册的工作区适配器：{name}（可用：{sorted(self._workspaces)}）",
            )
        return self._workspaces[name]

    def get_evidence(self, name: str) -> EvidenceAdapter:
        if name not in self._evidences:
            raise AdapterError(
                "UNKNOWN_EVIDENCE_ADAPTER",
                f"未注册的观测适配器：{name}（可用：{sorted(self._evidences)}）",
            )
        return self._evidences[name]

    def list_workspaces(self) -> list[str]:
        return sorted(self._workspaces)

    def list_evidences(self) -> list[str]:
        return sorted(self._evidences)

    def all_adapters(self) -> list[BaseAdapter]:
        return [self._workspaces[k] for k in sorted(self._workspaces)] + [
            self._evidences[k] for k in sorted(self._evidences)
        ]

    def supported_evidence_types_for(self, workspace_name: str, evidence_names: list[str]) -> set[str]:
        types: set[str] = set()
        if workspace_name in self._workspaces:
            types.update(self._workspaces[workspace_name].supported_evidence_types)
        for name in evidence_names:
            if name in self._evidences:
                types.update(self._evidences[name].supported_evidence_types)
        # 人工/外部结构化导入证据和文本复盘永远受核心证据信封原生支持
        types.update({"manual_observation", "structured_import", "plan_record", "review_note", "decision_record"})
        return types

    def declared_capabilities_for(self, workspace_name: str, evidence_names: list[str]) -> set[str]:
        caps: set[str] = set()
        if workspace_name in self._workspaces:
            caps.update(self._workspaces[workspace_name].declared_capabilities)
        for name in evidence_names:
            if name in self._evidences:
                caps.update(self._evidences[name].declared_capabilities)
        return caps

    def summary(self) -> dict[str, Any]:
        return {
            "workspace_adapters": {
                k: {
                    "capabilities": list(v.declared_capabilities),
                    "evidence_types": list(v.supported_evidence_types),
                }
                for k, v in sorted(self._workspaces.items())
            },
            "evidence_adapters": {
                k: {
                    "capabilities": list(v.declared_capabilities),
                    "evidence_types": list(v.supported_evidence_types),
                }
                for k, v in sorted(self._evidences.items())
            },
        }


def build_default_registry() -> AdapterRegistry:
    """构建内置默认适配器注册表（延迟导入各实现，导入零副作用）。"""
    from .dialogue_persona import DialoguePersonaAdapter
    from .web_readonly import WebReadonlyAdapter
    from .workbench_v1 import WorkbenchV1Adapter
    from .workspace_dir import DirectorySnapshotWorkspaceAdapter
    from .workspace_git import GitWorkspaceAdapter
    from .workspace_stateless import StatelessWorkspaceAdapter

    reg = AdapterRegistry()
    reg.register_workspace(GitWorkspaceAdapter())
    reg.register_workspace(DirectorySnapshotWorkspaceAdapter())
    reg.register_workspace(StatelessWorkspaceAdapter())

    reg.register_evidence(WorkbenchV1Adapter())
    reg.register_evidence(WebReadonlyAdapter())
    reg.register_evidence(DialoguePersonaAdapter())
    return reg
