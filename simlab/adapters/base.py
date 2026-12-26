"""适配器最小接口约定（严格对齐建设方案第 4.3 节五类问答）。

每个适配器只回答五类问题：
1. probe_capabilities(): 启动前能提供哪些能力（必需/可选/缺失）
2. capture_baseline(): 开始时对象是什么状态（含双指纹或对象摘要）
3. allowed_actions(): 当前允许哪些受控动作（固定白名单，绝不执行剧本任意命令）
4. observe(): 实际观察到什么（返回结构化证据、来源、时间、限制与副作用是否确定）
5. recovery_info() / restore_baseline(): 发生异常后能否恢复及恢复方式
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class AdapterCapabilityReport:
    adapter_name: str
    adapter_type: str
    available: bool
    capabilities: tuple[str, ...]
    missing_requirements: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "adapter_name": self.adapter_name,
            "adapter_type": self.adapter_type,
            "available": self.available,
            "capabilities": list(self.capabilities),
            "missing_requirements": list(self.missing_requirements),
            "limitations": list(self.limitations),
            "details": self.details,
        }


class BaseAdapter(ABC):
    """所有适配器的最小公共协议。"""

    name: str = "base"
    adapter_type: str = "generic"
    declared_capabilities: tuple[str, ...] = ()
    supported_evidence_types: tuple[str, ...] = ()

    @abstractmethod
    def probe_capabilities(self, config: dict[str, Any] | None = None) -> AdapterCapabilityReport:
        """只读环境探测：报告支持的能力、缺失依赖与客观限制，不得修改现场。"""

    def allowed_actions(self, event: dict[str, Any], config: dict[str, Any] | None = None) -> list[str]:
        """返回本适配器在当前事件下允许执行的受控动作列表。"""
        return list(self.declared_capabilities)


class WorkspaceAdapter(BaseAdapter):
    """工作区适配器：管理目标基线采集、变更核对、输入校验与安全恢复（支持 Git / 目录快照 / 无文件状态）。"""

    adapter_type: str = "workspace"

    @abstractmethod
    def capture_baseline(self, workspace_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        """采集当前对象基线状态与摘要（可包含双指纹、Git HEAD 或外部目标版本）。"""

    @abstractmethod
    def verify_unchanged(
        self,
        workspace_dir: Path,
        baseline: dict[str, Any],
        config: dict[str, Any],
        *,
        eol_policy: str = "strict",
        backup_dir: Path | None = None,
    ) -> dict[str, Any]:
        """锁计划前核验目标对象未被提前修改；严格区分无变化、受控纯换行漂移与真实内容变更。"""

    @abstractmethod
    def verify_changes(
        self,
        workspace_dir: Path,
        before_baseline: dict[str, Any],
        event: dict[str, Any],
        config: dict[str, Any],
        *,
        eol_policy: str = "strict",
    ) -> dict[str, Any]:
        """收轮时按对象变更策略（readonly / must_modify / allow_modify / forbid_touch）核对变更。"""

    @abstractmethod
    def backup_baseline(self, workspace_dir: Path, backup_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        """建立可恢复原件备份，用于严格字节复原或隔离重放。"""

    @abstractmethod
    def restore_to_new_workspace(
        self,
        backup_dir: Path,
        target_workspace: Path,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """从可信备份恢复至新隔离目录（默认不在原目录破坏现场）。"""

    def recovery_info(self, config: dict[str, Any]) -> dict[str, Any]:
        return {
            "recoverable": True,
            "mode": "backup_copy",
            "limitations": [],
        }


class EvidenceAdapter(BaseAdapter):
    """观测与校验适配器：调用已有工具或采集独立证据，返回统一观测信封，永不拥有放行权。"""

    adapter_type: str = "evidence"

    @abstractmethod
    def observe(
        self,
        *,
        workspace_dir: Path,
        output_dir: Path,
        event: dict[str, Any],
        config: dict[str, Any],
        request_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """执行受控观测或校验，返回：
        - target_id / observed_at / collector / outcome / evidence_refs / assertions / limitations / side_effect_certainty
        """
