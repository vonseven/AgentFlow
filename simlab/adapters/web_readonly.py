"""桌面 Web、移动 H5（375px）与外部结构化只读观测适配器（对齐建设方案 §8.2、T13）。

能力：
1. 自动浏览器采集（需本机 Playwright + Edge）：支持桌面（1440x900）与移动 H5（375x812）视口、
   强阻断写请求（POST/PUT/PATCH/DELETE）、采集可见记录集合（精确比对 ID 集合而不只数数量）、
   横向溢出/文本截断检测、控制台错误收集与带元数据截图；
2. 外部结构化观测导入（无需浏览器，用于 PC 原生客户端或合规人工/宿主观测记录）：
   显式标明 collector、采集时间与未验证限制，绝不拿截图冒充零后台写入或真机测试。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from ..errors import AdapterError, ensure
from ..io_utils import atomic_write_json, fingerprint_file, safe_resolve_under, utc_now_iso
from .base import AdapterCapabilityReport, EvidenceAdapter

WRITE_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class WebReadonlyAdapter(EvidenceAdapter):
    name = "web_readonly"
    declared_capabilities = (
        "web_desktop_readonly",
        "web_h5_readonly",
        "external_observation_import",
        "readonly_observation",
    )
    supported_evidence_types = (
        "readonly_observation",
        "dom_snapshot",
        "screenshot",
        "playwright_trace",
        "console_log",
        "network_log",
        "ui_tree",
        "structured_import",
    )

    def probe_capabilities(self, config: dict[str, Any] | None = None) -> AdapterCapabilityReport:
        has_pw = bool(importlib.util.find_spec("playwright"))
        missing = () if has_pw else ("playwright",)
        limitations = [
            "375px 模拟视口仅代表所测视口，不等价于真机触摸、软键盘或微信/企微内置 WebView。",
            "若缺少服务端审计日志，不能仅凭前端请求拦截证明系统全程零写入。",
        ]
        if not has_pw:
            limitations.append("未安装 playwright，自动浏览器采集不可用，仅可使用 external_observation_import 模式。")
        return AdapterCapabilityReport(
            adapter_name=self.name,
            adapter_type=self.adapter_type,
            available=True,  # 外部导入永远可用，浏览器能力在 details 显式标记
            capabilities=self.declared_capabilities if has_pw else ("external_observation_import", "readonly_observation"),
            missing_requirements=missing,
            limitations=tuple(limitations),
            details={"playwright_installed": has_pw, "pc_native_uia_supported": False},
        )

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
        output_dir.mkdir(parents=True, exist_ok=True)
        mode = str(payload.get("mode") or config.get("observe_mode") or "playwright")

        if mode == "external_import":
            return self._record_external_import(output_dir=output_dir, payload=payload, config=config)

        return self._run_playwright_readonly(
            workspace_dir=workspace_dir,
            output_dir=output_dir,
            event=event,
            config=config,
            payload=payload,
        )

    def _record_external_import(
        self,
        *,
        output_dir: Path,
        payload: dict[str, Any],
        config: dict[str, Any],
    ) -> dict[str, Any]:
        """登记来自 PC 客户端、宿主浏览器或独立人工检查的结构化只读观测。"""
        platform = str(payload.get("platform") or config.get("platform") or "unknown")
        observed_items = payload.get("observed_items", [])
        expected_items = payload.get("expected_items")
        clipped_fields = list(payload.get("clipped_fields", []))
        console_errors = list(payload.get("console_errors", []))
        assertions: list[dict[str, Any]] = []
        failed = False

        if expected_items is not None:
            exact_match = list(observed_items) == list(expected_items)
            assertions.append(
                {
                    "id": "ITEM_SET_EXACT_MATCH",
                    "platform": platform,
                    "expected": list(expected_items),
                    "actual": list(observed_items),
                    "passed": exact_match,
                    "detail": "集合精确一致" if exact_match else "返回数量或元素编号与预期不符",
                }
            )
            if not exact_match:
                failed = True

        if clipped_fields:
            assertions.append(
                {
                    "id": "REQUIRED_FIELD_VISIBILITY",
                    "platform": platform,
                    "expected": [],
                    "actual": clipped_fields,
                    "passed": False,
                    "detail": f"检测到必读字段被裁切或遮挡：{', '.join(clipped_fields)}",
                }
            )
            failed = True

        if console_errors:
            assertions.append(
                {
                    "id": "ZERO_CONSOLE_ERRORS",
                    "platform": platform,
                    "expected": 0,
                    "actual": len(console_errors),
                    "passed": False,
                    "detail": "; ".join(str(x) for x in console_errors[:5]),
                }
            )
            failed = True

        limitations = list(payload.get("limitations", []))
        if platform == "pc_native":
            limitations.append("PC 原生客户端仅凭窗口截图/列表导出无法证明后台零写入。")
        elif platform == "mobile_h5":
            limitations.append("若为模拟视口采集，真机触摸及软键盘表现仍属未验证范围。")
        if not payload.get("server_audit_verified", False):
            limitations.append("缺少服务端写入审计日志，不能外推为后端全程零写入。")

        evidence_refs: list[dict[str, Any]] = []
        for idx, ref in enumerate(payload.get("evidence_files", [])):
            p = Path(str(ref))
            if p.is_file():
                evidence_refs.append({"type": "screenshot" if p.suffix.lower() == ".png" else "structured_import", "path": str(p), **fingerprint_file(p)})
            else:
                evidence_refs.append({"type": "structured_import", "path": str(ref), "missing": True, "index": idx})

        res = {
            "target_id": str(payload.get("target_id") or config.get("target_id") or platform),
            "platform": platform,
            "collector": f"{self.name}:external_import",
            "observed_at": utc_now_iso(),
            "outcome": "business_failed" if failed else "passed",
            "observed_items": observed_items,
            "clipped_fields": clipped_fields,
            "assertions": assertions,
            "evidence_refs": evidence_refs,
            "limitations": limitations,
            "unverified_scope": list(payload.get("unverified_scope", ["真机环境", "服务端零写入审计"])),
            "side_effect_certainty": str(payload.get("side_effect_certainty", "declared_readonly_unverified_backend")),
        }
        atomic_write_json(output_dir / f"observe_{platform}.json", res)
        return res

    def _run_playwright_readonly(
        self,
        *,
        workspace_dir: Path,
        output_dir: Path,
        event: dict[str, Any],
        config: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            raise AdapterError(
                "PLAYWRIGHT_MISSING",
                f"未安装 playwright，无法执行浏览器自动只读取证：{exc}",
            ) from exc

        platform = str(payload.get("platform") or config.get("platform") or "desktop_web")
        if platform == "mobile_h5":
            viewport = {"width": int(payload.get("width", 375)), "height": int(payload.get("height", 812))}
        else:
            viewport = {"width": int(payload.get("width", 1440)), "height": int(payload.get("height", 900))}

        target_url = str(payload.get("target_url") or config.get("target_url") or "").strip()
        target_file = payload.get("target_file") or config.get("readonly_target_file")
        if not target_url:
            ensure(bool(target_file), "MISSING_WEB_TARGET", "web_readonly 需要提供 target_url 或 readonly_target_file", exc_cls=AdapterError)
            p = Path(str(target_file))
            if not p.is_absolute():
                p = safe_resolve_under(workspace_dir, p)
            ensure(p.is_file(), "WEB_TARGET_NOT_FOUND", f"目标 HTML 文件不存在：{p}", exc_cls=AdapterError)
            target_url = p.resolve().as_uri()

        actions = list(payload.get("actions") or event.get("web_actions") or [])
        item_selector = str(payload.get("item_selector") or event.get("item_selector") or "[data-item-id]")
        required_selectors = list(payload.get("required_visible_selectors") or event.get("required_visible_selectors") or [])
        expected_items = payload.get("expected_items") if "expected_items" in payload else event.get("expected_items")
        expected_empty_text = payload.get("expected_empty_text") or event.get("expected_empty_text")
        offline_only = bool(payload.get("offline_only", config.get("offline_only", True)))
        record_trace = bool(payload.get("record_trace", config.get("record_trace", False)))

        console_errors: list[str] = []
        blocked_write_requests: list[str] = []
        blocked_external_requests: list[str] = []
        started = utc_now_iso()
        trace_path: Path | None = None

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="msedge", headless=True)
            except Exception:
                browser = pw.chromium.launch(headless=True)
            try:
                context = browser.new_context(viewport=viewport)
                if record_trace:
                    context.tracing.start(screenshots=True, snapshots=True, sources=False)
                page = context.new_page()

                def _route_guard(route: Any) -> None:
                    req = route.request
                    url = req.url
                    if req.method.upper() in WRITE_HTTP_METHODS:
                        blocked_write_requests.append(f"{req.method} {url}")
                        route.abort("blockedbyclient")
                        return
                    if offline_only and (url.startswith("http://") or url.startswith("https://")):
                        if not url.startswith("http://127.0.0.1") and not url.startswith("http://localhost"):
                            blocked_external_requests.append(url)
                            route.abort("blockedbyclient")
                            return
                    route.continue_()

                page.route("**/*", _route_guard)
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: console_errors.append(str(err)))

                page.goto(target_url, wait_until="load", timeout=20000)
                page.wait_for_timeout(120)

                # 执行只读交互白名单动作（仅允许 select / fill / click）
                for act in actions:
                    kind = act.get("type")
                    sel = str(act.get("selector", ""))
                    if kind == "select":
                        page.locator(sel).select_option(str(act.get("value", "")))
                    elif kind == "fill":
                        page.locator(sel).fill(str(act.get("value", "")))
                    elif kind == "click":
                        page.locator(sel).click(timeout=5000)
                    else:
                        raise AdapterError("UNSUPPORTED_WEB_ACTION", f"只读适配器拒绝未白名单动作类型：{kind}")
                    page.wait_for_timeout(120)

                # 提取完整可见条目集合与布局指标
                metrics = page.evaluate(
                    """({itemSel, reqSels}) => {
                        const items = Array.from(document.querySelectorAll(itemSel))
                            .filter(el => el.offsetParent !== null)
                            .map(el => el.getAttribute('data-item-id') || (el.innerText || '').trim());
                        const vw = window.innerWidth;
                        const clipped = [];
                        for (const s of reqSels) {
                            const el = document.querySelector(s);
                            if (!el) {
                                clipped.push(s + ':missing');
                                continue;
                            }
                            const rect = el.getBoundingClientRect();
                            if (rect.width === 0 || rect.height === 0 || rect.right > vw + 1 || rect.left < -1) {
                                clipped.push(s + `:rect(${Math.round(rect.left)}..${Math.round(rect.right)} vs vw=${vw})`);
                            }
                        }
                        return {
                            items,
                            innerWidth: vw,
                            scrollWidth: document.documentElement.scrollWidth,
                            overflow: document.documentElement.scrollWidth > vw + 1,
                            bodyText: (document.body.innerText || '').trim(),
                            clipped
                        };
                    }""",
                    {"itemSel": item_selector, "reqSels": required_selectors},
                )

                shot_path = output_dir / f"{platform}_{viewport['width']}x{viewport['height']}.png"
                page.screenshot(path=str(shot_path), full_page=True)
                if record_trace:
                    trace_path = output_dir / f"{platform}_trace.zip"
                    context.tracing.stop(path=str(trace_path))
            finally:
                if record_trace and trace_path is None:
                    try:
                        context.tracing.stop()
                    except Exception:
                        pass
                browser.close()

        assertions: list[dict[str, Any]] = []
        failed = False

        if expected_items is not None:
            exact = list(metrics["items"]) == list(expected_items)
            assertions.append(
                {
                    "id": "ITEM_SET_EXACT_MATCH",
                    "platform": platform,
                    "expected": list(expected_items),
                    "actual": list(metrics["items"]),
                    "passed": exact,
                    "detail": "条目集合精确匹配" if exact else "返回条目编号集合与预期不符（仅数量一致不足以通过）",
                }
            )
            if not exact:
                failed = True

        if expected_empty_text:
            has_empty = str(expected_empty_text) in metrics["bodyText"] and len(metrics["items"]) == 0
            assertions.append(
                {
                    "id": "EMPTY_STATE_CHECK",
                    "platform": platform,
                    "expected": {"empty_text": expected_empty_text, "item_count": 0},
                    "actual": {"found_text": str(expected_empty_text) in metrics["bodyText"], "item_count": len(metrics["items"])},
                    "passed": has_empty,
                }
            )
            if not has_empty:
                failed = True

        if metrics["overflow"]:
            assertions.append(
                {
                    "id": "NO_HORIZONTAL_OVERFLOW",
                    "platform": platform,
                    "expected": f"<= {metrics['innerWidth']}",
                    "actual": metrics["scrollWidth"],
                    "passed": False,
                }
            )
            failed = True

        if metrics["clipped"]:
            assertions.append(
                {
                    "id": "REQUIRED_FIELDS_VISIBLE",
                    "platform": platform,
                    "expected": [],
                    "actual": metrics["clipped"],
                    "passed": False,
                }
            )
            failed = True

        if console_errors or blocked_write_requests or blocked_external_requests:
            assertions.append(
                {
                    "id": "CLEAN_READONLY_EXECUTION",
                    "platform": platform,
                    "expected": {"console_errors": 0, "write_requests": 0, "external_requests": 0},
                    "actual": {
                        "console_errors": console_errors,
                        "write_requests": blocked_write_requests,
                        "external_requests": blocked_external_requests,
                    },
                    "passed": False,
                }
            )
            failed = True

        evidence_refs = [
            {
                "type": "screenshot",
                "platform": platform,
                "viewport": viewport,
                "path": str(shot_path),
                **fingerprint_file(shot_path, treat_as_text=False),
            }
        ]
        dom_path = output_dir / f"{platform}_dom.json"
        atomic_write_json(dom_path, metrics)
        evidence_refs.append({"type": "dom_snapshot", "platform": platform, "path": str(dom_path), **fingerprint_file(dom_path)})
        if trace_path is not None and trace_path.is_file():
            evidence_refs.append(
                {
                    "type": "playwright_trace",
                    "platform": platform,
                    "viewport": viewport,
                    "path": str(trace_path),
                    **fingerprint_file(trace_path, treat_as_text=False),
                }
            )

        limitations = [
            f"本次采集视口为 {viewport['width']}x{viewport['height']}（无头 Chromium/Edge）。",
            "无服务端审计日志时，不能仅靠前端网络拦截证明后端全程零写入。",
        ]
        if platform == "mobile_h5":
            limitations.append("375px 模拟视口不替代真机触摸与软键盘测试。")

        res = {
            "target_id": target_url,
            "platform": platform,
            "viewport": viewport,
            "collector": f"{self.name}:playwright",
            "started_at": started,
            "observed_at": utc_now_iso(),
            "outcome": "business_failed" if failed else "passed",
            "observed_items": metrics["items"],
            "overflow": metrics["overflow"],
            "clipped_fields": metrics["clipped"],
            "console_errors": console_errors,
            "blocked_write_requests": blocked_write_requests,
            "blocked_external_requests": blocked_external_requests,
            "assertions": assertions,
            "evidence_refs": evidence_refs,
            "limitations": limitations,
            "unverified_scope": ["真机触摸与软键盘", "服务端零写入审计"] if platform == "mobile_h5" else ["服务端零写入审计"],
            "side_effect_certainty": "client_writes_blocked_backend_unverified",
        }
        atomic_write_json(output_dir / f"observe_{platform}.json", res)
        return res
