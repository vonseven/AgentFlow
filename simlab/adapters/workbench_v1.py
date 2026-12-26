"""产品工作框架 V1 适配器（仅封装原生工具调用与结果解析，绝不复制 Office/HTML 校验器）。

关键兼容能力（对齐建设方案 §3 SL-05、§9.1）：
1. 通过 `manifest.json` 的真实产物路径或兼容匹配（同时兼容旧版 `原名.md` 双后缀与未来去双后缀版本）定位解析稿，
   解除对 `.md.md` 的硬编码绑定；
2. 逐文件展开 `parse_status`（ok / degraded / blocked），确保单个损坏附件不会被工具退出码 0 掩盖；
3. 探测可选能力（如本机是否安装 soffice / LibreOffice），缺失时如实记入 limitations，不伪造重算成功。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..errors import AdapterError, ensure
from ..io_utils import atomic_write_json, fingerprint_file, safe_resolve_under, utc_now_iso
from .base import AdapterCapabilityReport, EvidenceAdapter


class WorkbenchV1Adapter(EvidenceAdapter):
    name = "workbench_v1"
    declared_capabilities = (
        "workbench_init_project",
        "workbench_doc_parser",
        "workbench_deliverable_validator",
    )
    supported_evidence_types = (
        "parse_manifest",
        "deliverable_report",
        "screenshot",
        "tool_log",
    )

    def _resolve_python(self, workspace_dir: Path, config: dict[str, Any]) -> str:
        explicit = config.get("python_executable")
        if explicit:
            return str(explicit)
        venv_win = workspace_dir / ".venv" / "Scripts" / "python.exe"
        if venv_win.is_file():
            return str(venv_win)
        venv_posix = workspace_dir / ".venv" / "bin" / "python"
        if venv_posix.is_file():
            return str(venv_posix)
        return sys.executable

    def probe_capabilities(self, config: dict[str, Any] | None = None) -> AdapterCapabilityReport:
        cfg = config or {}
        ws_str = cfg.get("workspace_dir")
        missing: list[str] = []
        limitations: list[str] = []
        details: dict[str, Any] = {}

        if ws_str:
            ws = Path(str(ws_str)).resolve()
            required_tools = [
                "tools/helpers/init_project.py",
                "tools/document-parser/doc_parser.py",
                "tools/validators/check_deliverable.py",
            ]
            for rel in required_tools:
                if not (ws / rel).is_file():
                    missing.append(rel)
            details["python"] = self._resolve_python(ws, cfg)
        else:
            details["probe_mode"] = "static_registry_only"

        soffice = shutil.which("soffice")
        details["soffice_available"] = bool(soffice)
        if not soffice:
            limitations.append("未检测到 LibreOffice (soffice)，Excel 公式重算缓存与 Office 渲染版式须标为未验证。")

        if not missing and ws_str:
            caps = self.declared_capabilities
        elif not ws_str:
            caps = self.declared_capabilities
        else:
            caps = ()

        return AdapterCapabilityReport(
            adapter_name=self.name,
            adapter_type=self.adapter_type,
            available=len(missing) == 0,
            capabilities=caps,
            missing_requirements=tuple(missing),
            limitations=tuple(limitations),
            details=details,
        )

    def resolve_parsed_output(self, parsed_dir: Path, entry: dict[str, Any]) -> Path | None:
        """兼容定位解析产物：优先读 manifest 显式 output_path，其次兼容单后缀与旧版 .md.md 双后缀。"""
        explicit = entry.get("output_path") or entry.get("parsed_file")
        if explicit:
            cand = safe_resolve_under(parsed_dir, str(explicit))
            if cand.is_file():
                return cand
        rel = str(entry.get("relative_path", ""))
        sha = str(entry.get("sha256", ""))
        stem = rel.replace("/", "__")
        candidates = []
        if stem.lower().endswith(".md"):
            candidates.append(stem)
            candidates.append(f"{stem}.md")
            if sha:
                candidates.append(f"{stem[:-3]}_{sha[:8]}.md")
                candidates.append(f"{stem}_{sha[:8]}.md")
        else:
            candidates.append(f"{stem}.md")
            if sha:
                candidates.append(f"{stem}_{sha[:8]}.md")
        for name in candidates:
            p = parsed_dir / name
            if p.is_file():
                return p
        return None

    def run_doc_parser(
        self,
        *,
        workspace_dir: Path,
        input_dir: Path,
        output_dir: Path,
        config: dict[str, Any],
        timeout_sec: int = 210,
    ) -> dict[str, Any]:
        py = self._resolve_python(workspace_dir, config)
        cmd = [py, "-B", "-X", "utf8", "tools/document-parser/doc_parser.py", "--input", str(input_dir), "--output", str(output_dir)]
        started = utc_now_iso()
        try:
            proc = subprocess.run(cmd, cwd=str(workspace_dir), capture_output=True, timeout=timeout_sec)
            code = proc.returncode
            stdout = proc.stdout.decode("utf-8", errors="replace")
            stderr = proc.stderr.decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return {
                "collector": self.name,
                "action": "doc_parser",
                "started_at": started,
                "observed_at": utc_now_iso(),
                "outcome": "env_error",
                "exit_code": 124,
                "error": "解析超时",
                "side_effect_certainty": "read_only_source",
            }
        manifest_path = input_dir / "manifest.json"
        file_statuses: list[dict[str, Any]] = []
        blocked_files: list[str] = []
        if manifest_path.is_file():
            man = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            for item in man.get("files", []):
                resolved_out = self.resolve_parsed_output(output_dir, item)
                status = str(item.get("parse_status", "unknown"))
                if status == "blocked":
                    blocked_files.append(str(item.get("relative_path")))
                file_statuses.append(
                    {
                        "relative_path": item.get("relative_path"),
                        "sha256": item.get("sha256"),
                        "parse_status": status,
                        "parser_used": item.get("parser_used"),
                        "output_file": str(resolved_out) if resolved_out else None,
                    }
                )
        return {
            "collector": self.name,
            "action": "doc_parser",
            "started_at": started,
            "observed_at": utc_now_iso(),
            "outcome": "passed" if code == 0 else "env_error",
            "exit_code": code,
            "stdout": stdout[:4000],
            "stderr": stderr[:2000],
            "file_statuses": file_statuses,
            "blocked_files": blocked_files,
            "limitations": ["批次退出码 0 不代表单件全部可读，必须逐件核对 file_statuses。"],
            "side_effect_certainty": "read_only_source",
        }

    def observe(
        self,
        *,
        workspace_dir: Path,
        output_dir: Path,
        event: dict[str, Any],
        config: dict[str, Any],
        request_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = request_payload or {}
        ws = workspace_dir.resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        mode = str(payload.get("mode", "validate"))

        if mode == "parse":
            in_rel = payload.get("input_dir")
            out_rel = payload.get("parsed_dir")
            ensure(bool(in_rel and out_rel), "MISSING_PARSE_ARGS", "解析模式需要 input_dir 与 parsed_dir", exc_cls=AdapterError)
            res = self.run_doc_parser(
                workspace_dir=ws,
                input_dir=safe_resolve_under(ws, str(in_rel)),
                output_dir=safe_resolve_under(ws, str(out_rel)),
                config=config,
            )
            atomic_write_json(output_dir / "workbench_parse.json", res)
            return res

        # 默认执行原生 check_deliverable.py
        target_rel = str(payload.get("target_dir") or config.get("deliverables_subdir") or ".")
        target_path = safe_resolve_under(ws, target_rel)
        report_path = output_dir / "deliverable_report.md"
        shots_dir = output_dir / "screenshots"
        py = self._resolve_python(ws, config)
        cmd = [
            py,
            "-B",
            "-X",
            "utf8",
            "tools/validators/check_deliverable.py",
            "--target",
            str(target_path),
            "--report",
            str(report_path),
            "--screenshots",
            str(shots_dir),
        ]
        started = utc_now_iso()
        timeout_sec = int(event.get("timeout_sec", config.get("timeout_sec", 210)))
        try:
            proc = subprocess.run(cmd, cwd=str(ws), capture_output=True, timeout=timeout_sec)
            code = proc.returncode
            stdout = proc.stdout.decode("utf-8", errors="replace")
            stderr = proc.stderr.decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            res = {
                "target_id": str(target_rel),
                "collector": self.name,
                "started_at": started,
                "observed_at": utc_now_iso(),
                "outcome": "env_error",
                "exit_code": 124,
                "evidence_refs": [],
                "limitations": ["原生校验执行超时，未产生完整报告。"],
                "side_effect_certainty": "read_only_verified",
            }
            atomic_write_json(output_dir / "workbench_validate.json", res)
            return res

        evidence_refs: list[dict[str, Any]] = []
        if report_path.is_file():
            evidence_refs.append({"type": "deliverable_report", "path": str(report_path), **fingerprint_file(report_path)})
        if shots_dir.is_dir():
            for png in sorted(shots_dir.glob("*.png")):
                evidence_refs.append({"type": "screenshot", "path": str(png), **fingerprint_file(png, treat_as_text=False)})

        if code == 0:
            outcome = "passed"
        elif code == 2:
            outcome = "passed_with_warnings"
        else:
            outcome = "business_failed"

        res = {
            "target_id": str(target_rel),
            "collector": self.name,
            "started_at": started,
            "observed_at": utc_now_iso(),
            "outcome": outcome,
            "exit_code": code,
            "stdout": stdout[:4000],
            "stderr": stderr[:2000],
            "evidence_refs": evidence_refs,
            "limitations": [
                "原生工具退出码仅覆盖其确定性检查范围，不替代业务口径复算、Excel 公式引擎重算或人工视觉判断。",
            ],
            "side_effect_certainty": "read_only_verified",
        }
        atomic_write_json(output_dir / "workbench_validate.json", res)
        return res
