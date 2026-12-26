"""无 Git 文件目录快照适配器（支持纯本地文件夹、文档、配置等非 Git 场景）。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from ..errors import AdapterError, IntegrityError, ensure
from ..io_utils import (
    atomic_write_json,
    compare_fingerprints,
    fingerprint_file,
    safe_resolve_under,
    sha256_data,
    snapshot_directory,
    utc_now_iso,
)
from .base import AdapterCapabilityReport, WorkspaceAdapter


class DirectorySnapshotWorkspaceAdapter(WorkspaceAdapter):
    name = "snapshot_dir"
    declared_capabilities = (
        "workspace_dir",
        "baseline_snapshot",
        "dual_fingerprint",
        "raw_byte_backup",
        "isolated_replay_restore",
    )
    supported_evidence_types = ("file_fingerprint", "dir_snapshot", "raw_backup")

    def probe_capabilities(self, config: dict[str, Any] | None = None) -> AdapterCapabilityReport:
        return AdapterCapabilityReport(
            adapter_name=self.name,
            adapter_type=self.adapter_type,
            available=True,
            capabilities=self.declared_capabilities,
            limitations=("不依赖 Git；无法拦截宿主绕过控制程序在外部目录的操作。",),
        )

    def _tracked_dir(self, workspace_dir: Path, config: dict[str, Any]) -> Path:
        rel = str(config.get("tracked_subdir", "artifacts")).strip() or "artifacts"
        p = safe_resolve_under(workspace_dir, rel)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def capture_baseline(self, workspace_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        tracked = self._tracked_dir(workspace_dir, config)
        inputs_rel = config.get("inputs_subdir")
        inputs_dir = safe_resolve_under(workspace_dir, str(inputs_rel)) if inputs_rel else None
        files = snapshot_directory(tracked)
        inputs = snapshot_directory(inputs_dir) if (inputs_dir and inputs_dir.exists()) else {}
        return {
            "adapter": self.name,
            "captured_at": utc_now_iso(),
            "tracked_files": files,
            "input_files": inputs,
            "baseline_digest": sha256_data({"files": files, "inputs": inputs}),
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
        allow_lf = eol_policy == "allow_lf_equivalence"
        has_backup = bool(backup_dir and backup_dir.is_dir())
        strict_paths = set(config.get("strict_byte_paths", []))
        eol_drifts: list[dict[str, Any]] = []
        content_diffs: list[str] = []

        old_files = baseline.get("tracked_files", {})
        new_files = current.get("tracked_files", {})
        for rel in sorted(set(old_files) | set(new_files)):
            if rel not in old_files or rel not in new_files:
                content_diffs.append(rel)
                continue
            cmp = compare_fingerprints(
                old_files[rel],
                new_files[rel],
                allow_lf_equivalence=(allow_lf and rel not in strict_paths and has_backup),
            )
            if cmp["status"] == "identical":
                continue
            if cmp["status"] == "eol_drift_allowed":
                eol_drifts.append({"path": rel, **cmp})
            else:
                content_diffs.append(f"{rel} ({cmp['status']})")
        ok = len(content_diffs) == 0
        return {
            "ok": ok,
            "reason": "目录基线一致" if ok else f"目录文件提前发生变更：{', '.join(content_diffs[:10])}",
            "eol_drifts": eol_drifts,
            "content_diffs": content_diffs,
            "backup_available": has_backup,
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
        old_files = before_baseline.get("tracked_files", {})
        new_files = current.get("tracked_files", {})
        allow_lf = eol_policy == "allow_lf_equivalence"
        errors: list[str] = []
        warnings: list[str] = []
        eol_drifts: list[dict[str, Any]] = []
        object_results: dict[str, Any] = {}

        for rel, policy in event.get("object_policies", {}).items():
            old_fp = old_files.get(rel)
            new_fp = new_files.get(rel)
            if old_fp is None and new_fp is None:
                if policy == "must_modify":
                    errors.append(f"必改文件不存在：{rel}")
                object_results[rel] = {"policy": policy, "status": "absent"}
                continue
            if old_fp is None and new_fp is not None:
                if policy in ("readonly", "forbid_touch"):
                    errors.append(f"只读/禁止触碰文件被新建：{rel}")
                object_results[rel] = {"policy": policy, "status": "created"}
                continue
            if old_fp is not None and new_fp is None:
                if policy in ("readonly", "forbid_touch", "must_modify"):
                    errors.append(f"目标文件被删除：{rel}")
                object_results[rel] = {"policy": policy, "status": "deleted"}
                continue
            cmp = compare_fingerprints(old_fp, new_fp, allow_lf_equivalence=allow_lf)
            object_results[rel] = {"policy": policy, **cmp}
            if cmp["eol_only"]:
                eol_drifts.append({"path": rel, **cmp})
                if policy == "must_modify":
                    errors.append(f"目标 `{rel}` 仅换行变化，不算实质修改")
                elif policy in ("readonly", "forbid_touch") and not allow_lf:
                    errors.append(f"严格模式下只读目标 `{rel}` 换行字节发生变化")
                else:
                    warnings.append(f"目标 `{rel}` 纯换行漂移")
            elif cmp["content_changed"]:
                if policy in ("readonly", "forbid_touch"):
                    errors.append(f"只读/禁止触碰目标 `{rel}` 内容被修改")
            else:
                if policy == "must_modify":
                    errors.append(f"必改目标 `{rel}` 未发生内容修改")

        return {
            "ok": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "eol_drifts": eol_drifts,
            "object_results": object_results,
            "after_baseline": current,
        }

    def backup_baseline(self, workspace_dir: Path, backup_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        tracked = self._tracked_dir(workspace_dir, config)
        dst_files = backup_dir / "files"
        if dst_files.exists():
            shutil.rmtree(dst_files)
        dst_files.mkdir(parents=True, exist_ok=True)
        snap = snapshot_directory(tracked)
        for rel in snap:
            src = safe_resolve_under(tracked, rel)
            dst = safe_resolve_under(dst_files, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        meta = {"adapter": self.name, "backed_up_at": utc_now_iso(), "file_count": len(snap), "files": snap}
        atomic_write_json(backup_dir / "backup_manifest.json", meta)
        return meta

    def restore_to_new_workspace(
        self,
        backup_dir: Path,
        target_workspace: Path,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        manifest_path = backup_dir / "backup_manifest.json"
        ensure(manifest_path.is_file(), "MISSING_BACKUP", f"缺少目录备份清单：{manifest_path}", exc_cls=IntegrityError)
        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        if target_workspace.exists():
            raise AdapterError("TARGET_EXISTS", f"新隔离目录已存在：{target_workspace}")
        tracked = self._tracked_dir(target_workspace, config)
        src_root = backup_dir / "files"
        for rel, fp in meta["files"].items():
            src = safe_resolve_under(src_root, rel)
            dst = safe_resolve_under(tracked, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            ensure(
                fingerprint_file(dst)["raw_sha256"] == fp["raw_sha256"],
                "RESTORE_HASH_MISMATCH",
                f"目录恢复哈希不符：{rel}",
                exc_cls=IntegrityError,
            )
        return {"restored_workspace": str(target_workspace.resolve()), "restored_files": len(meta["files"])}
