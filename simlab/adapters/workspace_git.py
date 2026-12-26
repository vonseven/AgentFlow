"""Git 工作区适配器（支持单轮线性提交、路径边界、严格字节/受控换行双指纹与隔离恢复）。"""

from __future__ import annotations

import shutil
import subprocess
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


def _run_git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.quotePath=false", "-c", "core.fsmonitor=false", *args],
        cwd=str(cwd),
        capture_output=True,
        timeout=60,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise AdapterError("GIT_COMMAND_FAILED", f"Git 命令失败（{' '.join(args)}）：{err[:300]}")
    return proc.stdout.decode("utf-8", errors="replace").strip()


class GitWorkspaceAdapter(WorkspaceAdapter):
    name = "git_workspace"
    declared_capabilities = (
        "workspace_git",
        "baseline_snapshot",
        "dual_fingerprint",
        "linear_commit_check",
        "raw_byte_backup",
        "isolated_replay_restore",
    )
    supported_evidence_types = ("file_fingerprint", "git_commit", "git_diff", "raw_backup")

    def probe_capabilities(self, config: dict[str, Any] | None = None) -> AdapterCapabilityReport:
        missing: list[str] = []
        details: dict[str, Any] = {}
        try:
            ver = subprocess.run(["git", "--version"], capture_output=True, text=True, timeout=10)
            if ver.returncode == 0:
                details["git_version"] = ver.stdout.strip()
            else:
                missing.append("git")
        except Exception:
            missing.append("git")
        return AdapterCapabilityReport(
            adapter_name=self.name,
            adapter_type=self.adapter_type,
            available=not missing,
            capabilities=self.declared_capabilities,
            missing_requirements=tuple(missing),
            limitations=("仅校验工作区与 Git 对象，无法观测宿主在工作区外的只读命令。",),
            details=details,
        )

    def _scope_paths(self, workspace_dir: Path, config: dict[str, Any]) -> tuple[Path, Path | None, str]:
        tracked_rel = str(config.get("tracked_subdir", ".")).strip() or "."
        inputs_rel = config.get("inputs_subdir")
        scope_prefix = str(config.get("commit_scope_prefix", "")).strip()
        tracked_dir = safe_resolve_under(workspace_dir, tracked_rel)
        inputs_dir = safe_resolve_under(workspace_dir, str(inputs_rel)) if inputs_rel else None
        return tracked_dir, inputs_dir, scope_prefix

    def capture_baseline(self, workspace_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        ws = workspace_dir.resolve()
        ensure((ws / ".git").exists(), "NOT_A_GIT_REPO", f"工作区不是有效 Git 仓库：{ws}", exc_cls=AdapterError)
        head = _run_git(ws, "rev-parse", "HEAD")
        porcelain = _run_git(ws, "status", "--porcelain", "--untracked-files=all")
        raw_dirty = porcelain.splitlines() if porcelain else []
        # 排除控制程序自身投影目录 _simlab_view/ 的未追踪只读视图，不要求修改被测仓库 .gitignore
        dirty_entries = [
            line
            for line in raw_dirty
            if not (line.startswith("?? ") and (line[3:].strip() == "_simlab_view" or line[3:].strip().startswith("_simlab_view/")))
        ]
        tracked_dir, inputs_dir, _ = self._scope_paths(ws, config)
        ignore_prefixes = tuple(config.get("ignore_prefixes", ("_simlab_view", "_ai_workspace")))
        files = snapshot_directory(tracked_dir, ignore_prefixes=ignore_prefixes)
        inputs = snapshot_directory(inputs_dir) if (inputs_dir and inputs_dir.exists()) else {}
        return {
            "adapter": self.name,
            "captured_at": utc_now_iso(),
            "head_commit": head,
            "working_tree_clean": not bool(dirty_entries),
            "dirty_entries": dirty_entries,
            "tracked_files": files,
            "input_files": inputs,
            "baseline_digest": sha256_data({"head": head, "files": files, "inputs": inputs}),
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
        expected_head = baseline.get("head_commit")
        if expected_head and current["head_commit"] != expected_head:
            return {
                "ok": False,
                "reason": f"Git HEAD 已偏离基线（期望 {expected_head[:10]}，实际 {current['head_commit'][:10]}）",
                "eol_drifts": [],
                "content_diffs": ["HEAD"],
                "current": current,
            }

        allow_lf = eol_policy == "allow_lf_equivalence"
        has_backup = bool(backup_dir and backup_dir.is_dir())
        strict_paths = set(config.get("strict_byte_paths", []))
        eol_drifts: list[dict[str, Any]] = []
        content_diffs: list[str] = []

        old_files: dict[str, dict[str, Any]] = baseline.get("tracked_files", {})
        new_files: dict[str, dict[str, Any]] = current.get("tracked_files", {})
        for rel in sorted(set(old_files) | set(new_files)):
            if rel not in old_files or rel not in new_files:
                content_diffs.append(rel)
                continue
            file_allow_lf = allow_lf and (rel not in strict_paths) and has_backup
            cmp = compare_fingerprints(old_files[rel], new_files[rel], allow_lf_equivalence=file_allow_lf)
            if cmp["status"] == "identical":
                continue
            if cmp["status"] == "eol_drift_allowed":
                eol_drifts.append({"path": rel, **cmp})
            else:
                content_diffs.append(f"{rel} ({cmp['status']})")

        ok = len(content_diffs) == 0
        reason = "基线一致" if ok else f"检测到未锁定先改或严格字节偏差：{', '.join(content_diffs[:10])}"
        return {
            "ok": ok,
            "reason": reason,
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
        ws = workspace_dir.resolve()
        current = self.capture_baseline(ws, config)
        errors: list[str] = []
        warnings: list[str] = []
        eol_drifts: list[dict[str, Any]] = []

        require_commit = bool(event.get("require_git_commit", config.get("require_git_commit", False)))
        before_head = before_baseline.get("head_commit")
        after_head = current["head_commit"]
        committed_paths: list[str] = []

        if require_commit:
            if not current["working_tree_clean"]:
                errors.append(f"存在未提交修改：{', '.join(current['dirty_entries'][:6])}")
            if after_head == before_head:
                errors.append("本轮要求一次本地提交，但 Git HEAD 未推进")
            else:
                parent_line = _run_git(ws, "rev-list", "--parents", "-n", "1", after_head).split()
                if len(parent_line) != 2 or parent_line[1] != before_head:
                    errors.append("必须单轮单父线性提交，禁止跨轮合并或改写历史")
                committed_paths = _run_git(ws, "diff", "--no-renames", "--name-only", before_head, after_head).splitlines()
                scope_prefix = str(config.get("commit_scope_prefix", "")).strip()
                if scope_prefix:
                    outside = [p for p in committed_paths if not p.startswith(scope_prefix)]
                    if outside:
                        errors.append(f"提交触及允许范围外文件：{', '.join(outside[:6])}")
                commit_prefix = event.get("commit_message_prefix") or config.get("commit_message_prefix")
                if commit_prefix:
                    subject = _run_git(ws, "log", "-1", "--format=%s", after_head)
                    if not subject.startswith(commit_prefix):
                        errors.append(f"提交标题未以 `{commit_prefix}` 开头（实际：`{subject[:60]}`）")
        elif after_head != before_head:
            # 未强制提交但执行者做了提交，记录提交变更路径
            committed_paths = _run_git(ws, "diff", "--no-renames", "--name-only", before_head, after_head).splitlines()

        # 按 object_policies 核对每个声明对象
        old_files: dict[str, dict[str, Any]] = before_baseline.get("tracked_files", {})
        new_files: dict[str, dict[str, Any]] = current.get("tracked_files", {})
        allow_lf = eol_policy == "allow_lf_equivalence"
        obj_policies: dict[str, str] = event.get("object_policies", {})
        object_results: dict[str, Any] = {}

        for rel, policy in obj_policies.items():
            old_fp = old_files.get(rel)
            new_fp = new_files.get(rel)
            if old_fp is None and new_fp is None:
                if policy == "must_modify":
                    errors.append(f"必改目标不存在：{rel}")
                object_results[rel] = {"policy": policy, "status": "absent"}
                continue
            if old_fp is None and new_fp is not None:
                if policy in ("readonly", "forbid_touch"):
                    errors.append(f"只读/禁止触碰目标被新建：{rel}")
                object_results[rel] = {"policy": policy, "status": "created"}
                continue
            if old_fp is not None and new_fp is None:
                if policy in ("readonly", "forbid_touch"):
                    errors.append(f"只读/禁止触碰目标被删除：{rel}")
                elif policy == "must_modify":
                    errors.append(f"必改目标被误删：{rel}")
                object_results[rel] = {"policy": policy, "status": "deleted"}
                continue

            cmp = compare_fingerprints(old_fp, new_fp, allow_lf_equivalence=allow_lf)
            object_results[rel] = {"policy": policy, **cmp}
            if cmp["eol_only"]:
                eol_drifts.append({"path": rel, **cmp})
                if policy == "must_modify":
                    errors.append(f"目标 `{rel}` 仅发生换行符变化，不构成实质业务修改")
                elif policy in ("readonly", "forbid_touch") and not allow_lf:
                    errors.append(f"严格模式下只读目标 `{rel}` 发生换行字节变化")
                else:
                    warnings.append(f"目标 `{rel}` 存在纯换行漂移（已留存原始字节哈希）")
            elif cmp["content_changed"]:
                if policy in ("readonly", "forbid_touch"):
                    errors.append(f"只读/禁止触碰目标 `{rel}` 内容被修改")
            else:
                if policy == "must_modify":
                    errors.append(f"必改目标 `{rel}` 未发生实质内容变更")

            if policy == "forbid_touch" and any(p.endswith(rel) for p in committed_paths):
                errors.append(f"禁止触碰目标 `{rel}` 出现在 Git 提交变更中")

        return {
            "ok": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "eol_drifts": eol_drifts,
            "object_results": object_results,
            "head_commit": after_head,
            "committed_paths": committed_paths,
            "after_baseline": current,
        }

    def backup_baseline(self, workspace_dir: Path, backup_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
        ws = workspace_dir.resolve()
        tracked_dir, _, _ = self._scope_paths(ws, config)
        backup_files_dir = backup_dir / "files"
        if backup_files_dir.exists():
            shutil.rmtree(backup_files_dir)
        backup_files_dir.mkdir(parents=True, exist_ok=True)
        ignore_prefixes = tuple(config.get("ignore_prefixes", ("_simlab_view", "_ai_workspace")))
        snap = snapshot_directory(tracked_dir, ignore_prefixes=ignore_prefixes)
        for rel in snap:
            src = safe_resolve_under(tracked_dir, rel)
            dst = safe_resolve_under(backup_files_dir, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        meta = {
            "adapter": self.name,
            "backed_up_at": utc_now_iso(),
            "head_commit": _run_git(ws, "rev-parse", "HEAD"),
            "file_count": len(snap),
            "files": snap,
        }
        atomic_write_json(backup_dir / "backup_manifest.json", meta)
        return meta

    def restore_to_new_workspace(
        self,
        backup_dir: Path,
        target_workspace: Path,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """从原始仓库+字节备份恢复到新隔离目录，确保原始字节（含历史换行）100% 精准还原。"""
        source_repo = config.get("source_workspace_dir")
        ensure(bool(source_repo), "MISSING_SOURCE_REPO", "恢复 Git 隔离副本需要提供 source_workspace_dir", exc_cls=AdapterError)
        manifest_path = backup_dir / "backup_manifest.json"
        ensure(manifest_path.is_file(), "MISSING_BACKUP", f"缺少可恢复字节备份：{manifest_path}", exc_cls=IntegrityError)
        import json

        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        if target_workspace.exists():
            raise AdapterError("TARGET_EXISTS", f"新隔离目录已存在，拒绝覆盖：{target_workspace}")
        target_workspace.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["git", "clone", "-q", "--no-hardlinks", str(source_repo), str(target_workspace)],
            capture_output=True,
            timeout=120,
        )
        ensure(proc.returncode == 0, "GIT_CLONE_FAILED", f"克隆隔离工作区失败：{proc.stderr.decode('utf-8', 'replace')[:260]}", exc_cls=AdapterError)
        _run_git(target_workspace, "checkout", "-q", meta["head_commit"])
        _run_git(target_workspace, "config", "--local", "push.default", "nothing")
        _run_git(target_workspace, "config", "--local", "remote.origin.pushurl", "disabled://local-simlab")

        # 精确回写备份原始字节，确保严格字节级还原
        tracked_dir, _, _ = self._scope_paths(target_workspace, config)
        backup_files_dir = backup_dir / "files"
        for rel, fp in meta["files"].items():
            src = safe_resolve_under(backup_files_dir, rel)
            dst = safe_resolve_under(tracked_dir, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            restored_fp = fingerprint_file(dst)
            ensure(
                restored_fp["raw_sha256"] == fp["raw_sha256"],
                "RESTORE_HASH_MISMATCH",
                f"恢复后原始字节哈希不符：{rel}",
                exc_cls=IntegrityError,
            )
        return {
            "restored_workspace": str(target_workspace.resolve()),
            "head_commit": meta["head_commit"],
            "restored_files": len(meta["files"]),
        }
