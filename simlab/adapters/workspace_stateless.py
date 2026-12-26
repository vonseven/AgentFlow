"""无 Git、无文件交付的只读观察与对话会话工作区适配器。

适用于：桌面 Web / 移动 H5 只读测试、PC 客户端只读观察、纯对话人格模拟。
以目标对象版本标识和证据信封摘要替代 Git 提交与文件交付哈希。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..errors import AdapterError, ensure
from ..io_utils import atomic_write_json, fingerprint_file, safe_resolve_under, sha256_data, utc_now_iso
from .base import AdapterCapabilityReport, WorkspaceAdapter


class StatelessWorkspaceAdapter(WorkspaceAdapter):
    name = "stateless_session"
    declared_capabilities = (
        "workspace_stateless",
        "readonly_observation",
        "dialogue_session",
        "evidence_bundle_seal",
    )
    supported_evidence_types = (
        "readonly_observation",
        "dom_snapshot",
        "screenshot",
        "console_log",
        "network_log",
        "ui_tree",
        "dialogue_transcript",
        "evidence_bundle",
    )

    def probe_capabilities(self, config: dict[str, Any] | None = None) -> AdapterCapabilityReport:
        return AdapterCapabilityReport(
            adapter_name=self.name,
            adapter_type=self.adapter_type,
            available=True,
            capabilities=self.declared_capabilities,
            limitations=(
                "无文件交付与 Git 提交；基线以目标版本与可选本地样例指纹绑定。",
                "若缺少服务端或操作系统审计日志，不能仅凭界面观察证明后台零写入。",
            ),
        )

    def _target_fixture_fingerprint(self, workspace_dir: Path, config: dict[str, Any]) -> dict[str, Any] | None:
        fixture_rel = config.get("readonly_target_file")
        if not fixture_rel:
            return None
        p = Path(str(fixture_rel))
        if not p.is_absolute():
            p = safe_resolve_under(workspace_dir, p)
        if p.is_file():
            return {"path": str(p), **fingerprint_file(p)}
        return {"path": str(p), "missing": True}

    def capture_baseline(self, workspace_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        target_id = str(config.get("target_id", "default_target"))
        target_version = str(config.get("target_version", "unspecified"))
        target_url = str(config.get("target_url", ""))
        fixture_fp = self._target_fixture_fingerprint(workspace_dir, config)
        payload = {
            "target_id": target_id,
            "target_version": target_version,
            "target_url": target_url,
            "fixture_fingerprint": fixture_fp,
        }
        return {
            "adapter": self.name,
            "captured_at": utc_now_iso(),
            **payload,
            "tracked_files": {fixture_fp["path"]: fixture_fp} if (fixture_fp and not fixture_fp.get("missing")) else {},
            "input_files": {},
            "baseline_digest": sha256_data(payload),
        }

    def verify_unchanged(
        self,
        workspace_dir: Path,
        baseline: dict[str, Any],
        config: dict[str, Any],
        *,
        eol_policy: str = "strict",
        backup_dir: Path | None = None,
    ) -> dict[str, Any]:
        current = self.capture_baseline(workspace_dir, config)
        same = current["baseline_digest"] == baseline.get("baseline_digest")
        return {
            "ok": same,
            "reason": "目标基线一致" if same else "只读目标版本或本地只读样例发生意外变动",
            "eol_drifts": [],
            "content_diffs": [] if same else ["target_baseline"],
            "backup_available": True,
            "current": current,
        }

    def verify_changes(
        self,
        workspace_dir: Path,
        before_baseline: dict[str, Any],
        event: dict[str, Any],
        config: dict[str, Any],
        *,
        eol_policy: str = "strict",
    ) -> dict[str, Any]:
        current = self.capture_baseline(workspace_dir, config)
        errors: list[str] = []
        if current["baseline_digest"] != before_baseline.get("baseline_digest"):
            errors.append("只读/无文件会话场景下目标样例或版本发生未预期变更")
        return {
            "ok": len(errors) == 0,
            "errors": errors,
            "warnings": [],
            "eol_drifts": [],
            "object_results": {"target_baseline": {"policy": "readonly", "status": "identical" if not errors else "changed"}},
            "after_baseline": current,
        }

    def backup_baseline(self, workspace_dir: Path, backup_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        snap = self.capture_baseline(workspace_dir, config)
        atomic_write_json(backup_dir / "backup_manifest.json", snap)
        return snap

    def restore_to_new_workspace(
        self,
        backup_dir: Path,
        target_workspace: Path,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        manifest_path = backup_dir / "backup_manifest.json"
        ensure(manifest_path.is_file(), "MISSING_BACKUP", f"缺少无状态基线清单：{manifest_path}", exc_cls=AdapterError)
        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        target_workspace.mkdir(parents=True, exist_ok=True)
        return {
            "restored_workspace": str(target_workspace.resolve()),
            "target_version": meta.get("target_version"),
            "baseline_digest": meta.get("baseline_digest"),
        }

    def recovery_info(self, config: dict[str, Any]) -> dict[str, Any]:
        return {
            "recoverable": True,
            "mode": "stateless_reinit",
            "limitations": ["无状态会话重放依赖外部被测系统处于一致初始状态。"],
        }
