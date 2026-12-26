"""可插拔适配器层（导入零副作用）。"""

from .base import AdapterCapabilityReport, BaseAdapter, EvidenceAdapter, WorkspaceAdapter
from .registry import AdapterRegistry, build_default_registry

__all__ = [
    "AdapterCapabilityReport",
    "BaseAdapter",
    "WorkspaceAdapter",
    "EvidenceAdapter",
    "AdapterRegistry",
    "build_default_registry",
]
