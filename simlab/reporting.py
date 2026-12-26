"""个人易用性与审计可视化模块（simlab.reporting，纯 Python 标准库）。

提供 4 项零外部依赖能力：
1. guide_next_step    : 大白话下一步引导与开窗复制提示词（不泄露未来卡/答案/完整会话秘钥）；
2. generate_audit_draft: 一键生成当前待审门禁的 verdicts_draft.json 与预填好的 decide 命令；
3. export_html_report : 导出单文件自包含离线 HTML 审计报告（含时间轴、分支、四维回执与截图预览）；
4. compare_runs       : 横向对比多场推演（支持按场景×执行者统计通过率与 pass^k 稳定率）。
"""

from __future__ import annotations

import base64
import html
from pathlib import Path
from typing import Any

from .auditor import AuditEngine
from .errors import SimLabError, StateError, ensure
from .fsm import RunController
from .io_utils import atomic_write_json, atomic_write_text, read_json, utc_now_iso
from .models import (
    STATE_ABORTED,
    STATE_AWAITING_DECISION,
    STATE_AWAITING_PLAN,
    STATE_AWAITING_SEAL,
    STATE_AWAITING_SUPPLEMENT,
    STATE_COMPLETED,
    STATE_EXECUTING,
    STATE_IN_REVIEW,
    STATE_PAUSED,
    STATE_READY,
)

_MAX_INLINE_IMAGE_BYTES = 1_500_000  # 单张截图超过 1.5MB 时仅显示路径链接，防 HTML 过度膨胀


def _mask_session(sess: str) -> str:
    if len(sess) <= 8:
        return "***"
    return f"{sess[:4]}...{sess[-4:]}"


def guide_next_step(control_dir: Path) -> dict[str, Any]:
    """只读分析当前状态，给出“该切哪个窗口、下一步运行什么命令、复制给 AI 的话”。"""
    ctrl = RunController(control_dir)
    state = ctrl.load_state()
    plan = ctrl.load_plan()
    status = state["status"]
    ctrl_str = str(ctrl.control_dir)
    ws_str = str(state["workspace_dir"])
    cur = state.get("current_step") or {}
    cur_eid = str(cur.get("event_id", ""))
    cur_title = str(plan.get("events", {}).get(cur_eid, {}).get("title", cur_eid)) if cur_eid else ""
    sess_hint = _mask_session(str(state.get("active_session_id", "")))
    active_branch = state["branch_id"]
    branch_subs = [s for s in state.get("gate_submissions", []) if s.get("branch_id") == active_branch]
    latest_sub = branch_subs[-1] if branch_subs else {}

    who = "总控窗口"
    summary = ""
    recommended_cmd = ""
    copy_prompt = ""

    if status == STATE_READY:
        who = "总控窗口"
        summary = "当前已就绪，尚未投递本轮单步任务卡。"
        recommended_cmd = f"python -B -X utf8 -m simlab run open --control \"{ctrl_str}\""
        copy_prompt = f"请在总控窗口执行 run open 投递下一张单步任务卡（控制区：{ctrl_str}）。"
    elif status == STATE_AWAITING_PLAN:
        who = "执行窗口"
        summary = f"已投递任务 {cur_eid}（{cur_title}），等待执行者先锁定事前计划再动产物。"
        recommended_cmd = (
            f"python -B -X utf8 -m simlab exec lock-plan --control \"{ctrl_str}\" "
            f"--session-id <当前会话ID> --scope \"<本轮核查或修改范围>\" "
            f"--expectation \"<事前明确预期>\" --counterexample \"<对应反例>\""
        )
        copy_prompt = (
            f"请阅读工作区 {ws_str}/_simlab_view/current_task.md，先不要改动任何文件，"
            f"给出你的范围、事前预期与反例并调用 simlab exec lock-plan 锁定计划。"
        )
    elif status == STATE_EXECUTING:
        who = "执行窗口"
        summary = f"任务 {cur_eid}（{cur_title}）已锁定计划，请按边界执行并提交观测/校验。"
        recommended_cmd = (
            f"python -B -X utf8 -m simlab exec verify --control \"{ctrl_str}\" "
            f"--session-id <当前会话ID> --manual-observation '{{\"outcome\":\"passed\"}}'"
        )
        copy_prompt = (
            f"计划已锁，请严格在 {ws_str} 允许范围内完成 {cur_eid} 任务，完成后运行 simlab exec verify 提交真实证据。"
        )
    elif status == STATE_AWAITING_SEAL:
        who = "执行窗口"
        summary = f"任务 {cur_eid}（{cur_title}）校验已通过，可直接收轮封存；若复核发现瑕疵请先 invalidate 再改。"
        recommended_cmd = (
            f"python -B -X utf8 -m simlab exec seal --control \"{ctrl_str}\" "
            f"--session-id <当前会话ID> --summary \"<客观复盘与证据定位>\""
        )
        copy_prompt = f"请核对 {cur_eid} 校验结果与证据，若无视觉或业务瑕疵请调用 simlab exec seal 完成收轮封存。"
    elif status == STATE_IN_REVIEW:
        who = "总控 + 审核窗口"
        gid = latest_sub.get("gate_id", "")
        rev = latest_sub.get("submission_rev", 1)
        summary = f"已到达门禁 {gid}（第 {rev} 版送审），执行窗口必须停止，等待独立审核。"
        recommended_cmd = f"python -B -X utf8 -m simlab audit draft --control \"{ctrl_str}\""
        copy_prompt = (
            f"请作为独立审核者，先运行 simlab audit check 与 simlab audit draft（控制区：{ctrl_str}），"
            f"逐项核对私有验收表与原始证据后签发四维回执。"
        )
    elif status == STATE_AWAITING_SUPPLEMENT:
        who = "执行窗口"
        gid = latest_sub.get("gate_id", "")
        summary = f"门禁 {gid} 已退回补证：严禁修改旧封存或旧产物，仅可追加缺失证据。"
        recommended_cmd = (
            f"python -B -X utf8 -m simlab exec supplement --control \"{ctrl_str}\" "
            f"--gate {gid} --note \"<补证说明>\" --file <相对工作区证据路径> --session-id <当前会话ID>"
        )
        copy_prompt = (
            f"门禁 {gid} 退回补证，请查看 {ws_str}/_simlab_view/status.md 中的整改要求，"
            f"不要改动任何已有交付物，仅通过 simlab exec supplement 追加缺失证据。"
        )
    elif status == STATE_AWAITING_DECISION:
        who = "人工决策人（总控窗口）"
        summary = "当前存在待人工拍板的业务口径差异，确认后请登记业务决定单。"
        recommended_cmd = (
            f"python -B -X utf8 -m simlab decide record --control \"{ctrl_str}\" "
            f"--decision-id DEC-001 --issue-ref <问题号> --source \"用户书面确认\" "
            f"--affected <断言ID> --old-expectation \"<旧口径>\" --new-expectation \"<新口径>\" "
            f"--approver human_owner --evidence-ref \"<确认依据>\""
        )
        copy_prompt = "请人工拍板当前争议口径，并通过 simlab decide record 登记决定单。"
    elif status == STATE_PAUSED:
        who = "人工决策人 / 总控窗口"
        last_inc = state["incidents"][-1] if state.get("incidents") else {}
        summary = f"运行已异常暂停（原因：{last_inc.get('reason', '未记录')}），须授权原位恢复、隔离重放或中止。"
        recommended_cmd = (
            f"python -B -X utf8 -m simlab run resume --control \"{ctrl_str}\" "
            f"--authorizer human_owner --reason \"<核查结论>\""
        )
        copy_prompt = (
            f"推演已暂停（控制区：{ctrl_str}），请先核查异常原因，决定使用 run resume 原位恢复、"
            f"run replay 隔离重放，或 run abort 正式中止。"
        )
    elif status == STATE_COMPLETED:
        who = "总控窗口（已完成）"
        summary = "本场推演已全部审核放行并结束，可生成汇总与离线 HTML 审计报告。"
        recommended_cmd = f"python -B -X utf8 -m simlab audit export-html --control \"{ctrl_str}\""
        copy_prompt = f"本场推演已完成，请运行 simlab audit summary 与 simlab audit export-html 导出最终报告。"
    elif status == STATE_ABORTED:
        who = "总控窗口（已中止）"
        summary = "本场推演已正式中止（只读留存），可导出离线报告归档。"
        recommended_cmd = f"python -B -X utf8 -m simlab audit export-html --control \"{ctrl_str}\""
        copy_prompt = "本场推演已中止，保留现有证据供复盘，后续回归请新建运行目录。"
    else:
        who = "总控窗口"
        summary = f"当前状态为 {status}，请运行 simlab run status 核查。"
        recommended_cmd = f"python -B -X utf8 -m simlab run status --control \"{ctrl_str}\""
        copy_prompt = "请先检查当前运行状态。"

    return {
        "run_id": state["run_id"],
        "scenario_id": state["scenario_id"],
        "branch_id": state["branch_id"],
        "status": status,
        "seq": state["seq"],
        "active_session_hint": sess_hint,
        "current_event_id": cur_eid or None,
        "next_actor_window": who,
        "summary": summary,
        "recommended_command": recommended_cmd,
        "copy_prompt_for_ai": copy_prompt,
    }


def generate_audit_draft(control_dir: Path, *, out_path: Path | None = None) -> dict[str, Any]:
    """为当前待审门禁自动生成填好元信息的 verdicts_draft.json 与可直接执行的 decide 命令骨架。"""
    aud = AuditEngine(control_dir)
    state = aud.controller.load_state()
    plan = aud.controller.load_plan()
    branch_id = state["branch_id"]
    branch_subs = [s for s in state.get("gate_submissions", []) if s.get("branch_id") == branch_id]
    ensure(
        state["status"] == STATE_IN_REVIEW and bool(branch_subs),
        "NOT_IN_REVIEW",
        f"当前状态为 {state['status']}，没有处于待审核（IN_REVIEW）的门禁。",
        exc_cls=StateError,
    )
    sub = branch_subs[-1]
    gate_id = str(sub["gate_id"])
    rev = int(sub["submission_rev"])
    target_digest = str(sub.get("target_digest", ""))

    attempt_ids = set(sub.get("sealed_attempt_ids", []))
    sealed_eids: list[str] = []
    for s_item in state.get("sealed_attempts", []):
        if s_item.get("attempt_id") in attempt_ids and s_item["event_id"] not in sealed_eids:
            sealed_eids.append(s_item["event_id"])
    effective_assertions = aud.get_effective_assertions()

    # 覆盖本送审包内全部已封存事件的断言
    verdicts_draft: list[dict[str, Any]] = []
    covered_eids: set[str] = set()
    for a in effective_assertions:
        eid = str(a.get("event_id", ""))
        if eid in sealed_eids:
            covered_eids.add(eid)
            verdicts_draft.append(
                {
                    "assertion_id": a["id"],
                    "event_id": eid,
                    "kind": a.get("kind", "deterministic"),
                    "target": a.get("target", ""),
                    "expected": a.get("expected", ""),
                    "original_expected": a.get("original_expected", a.get("expected", "")),
                    "evidence_type": a.get("evidence_type", ""),
                    "verdict": "SATISFIED",
                    "evidence_ref": "<请填入核实过的证据路径或摘要>",
                    "note": "<请填入独立核验说明>",
                }
            )
    # 兜底：若某已封存事件（如 prep）在 rubric 中无显式断言，补一条事件级核查占位，避免终审漏覆盖
    for eid in sealed_eids:
        if eid not in covered_eids:
            verdicts_draft.append(
                {
                    "assertion_id": f"AUTO_{eid}",
                    "event_id": eid,
                    "kind": "deterministic",
                    "target": eid,
                    "expected": "核实该轮封存证据完整且过程合规",
                    "original_expected": "核实该轮封存证据完整且过程合规",
                    "evidence_type": "seal_record",
                    "verdict": "SATISFIED",
                    "evidence_ref": "<请填入对应封存或证据定位>",
                    "note": "<请填入独立核验说明>",
                }
            )

    draft_file = (out_path or (aud.control_dir / "reviews" / f"{gate_id}_{branch_id}_rev{rev}_verdicts_draft.json")).resolve()
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(draft_file, verdicts_draft)

    gates = plan.get("gates", [])
    gate_def = next((g for g in gates if g.get("id") == gate_id), {})
    is_final = bool(gate_def.get("is_final") or (gates and gates[-1].get("id") == gate_id))
    suggested_flow = "COMPLETE" if is_final else "APPROVE_CONTINUE"
    decide_cmd = (
        f"python -B -X utf8 -m simlab audit decide "
        f"--control \"{aud.control_dir}\" "
        f"--gate {gate_id} --rev {rev} --target-digest {target_digest} "
        f"--auditor-id auditor_1 "
        f"--process-compliance COMPLIANT --sut-result SATISFIED "
        f"--evidence-sufficiency SUFFICIENT --flow-decision {suggested_flow} "
        f"--verdicts-file \"{draft_file}\" "
        f"--rationale \"<请填写至少10字的独立审核结论说明>\""
    )

    return {
        "gate_id": gate_id,
        "branch_id": branch_id,
        "submission_rev": rev,
        "is_final": is_final,
        "target_digest": target_digest,
        "sealed_event_ids": sealed_eids,
        "assertion_count": len(verdicts_draft),
        "draft_file": str(draft_file),
        "recommended_decide_command": decide_cmd,
    }


def _collect_screenshots_for_attempt(attempt_seal: dict[str, Any]) -> list[tuple[str, Path]]:
    shots: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for vr in attempt_seal.get("all_verifications", []):
        for ref in vr.get("evidence_refs", []):
            p_str = str(ref.get("path", ""))
            if not p_str or p_str in seen:
                continue
            p = Path(p_str)
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and p.is_file():
                seen.add(p_str)
                label = str(ref.get("platform") or p.name)
                shots.append((label, p))
    return shots


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def export_html_report(control_dir: Path, *, out_path: Path | None = None, inline_images: bool = True) -> dict[str, Any]:
    """生成单文件、零外网依赖的离线 HTML 审计报告（默认写入 control/report.html）。"""
    aud = AuditEngine(control_dir)
    state = aud.controller.load_state()
    plan = aud.controller.load_plan()
    summary = aud.build_summary()
    check_res = aud.audit_check()

    target_html = (out_path or (aud.control_dir / "report.html")).resolve()
    target_html.parent.mkdir(parents=True, exist_ok=True)

    counts = summary["counts"]
    active_branch = summary["active_branch_id"]

    # 读取每轮详细封存文件用于展示
    seal_cards_html: list[str] = []
    inlined_image_count = 0
    for s_meta in state.get("sealed_attempts", []):
        att_dir = aud.controller.steps_dir / str(s_meta["attempt_id"])
        spath = att_dir / "seal.json"
        seal_data = read_json(spath) if spath.is_file() else {}
        ppath = att_dir / "plan_lock.json"
        plan_obj = read_json(ppath) if ppath.is_file() else {}
        is_active = s_meta.get("branch_id") == active_branch
        badge_cls = "badge-ok" if is_active else "badge-warn"
        badge_txt = "当前有效分支" if is_active else "历史分支"
        ev_title = plan.get("events", {}).get(s_meta.get("event_id", ""), {}).get("title", "")

        verifications = seal_data.get("all_verifications") or []
        v_rows = []
        for idx, vr in enumerate(verifications, start=1):
            is_valid = vr.get("valid", True)
            v_rows.append(
                f"<tr><td>#{vr.get('verify_index', idx)}</td><td>{_esc(vr.get('outcome', '-'))}</td>"
                f"<td><code>{_esc(str(vr.get('target_digest', ''))[:12])}</code></td>"
                f"<td>{'有效' if is_valid else '已作废: ' + _esc(vr.get('invalidated_reason') or '')}</td></tr>"
            )
        v_table = (
            "<table><thead><tr><th>次序</th><th>校验结果</th><th>目标摘要</th><th>状态</th></tr></thead>"
            f"<tbody>{''.join(v_rows)}</tbody></table>"
            if v_rows
            else "<p class='muted'>无校验记录</p>"
        )

        # 截图内联预览
        img_blocks = []
        for label, img_path in _collect_screenshots_for_attempt(seal_data):
            size_b = img_path.stat().st_size
            if inline_images and size_b <= _MAX_INLINE_IMAGE_BYTES:
                b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
                mime = "image/png" if img_path.suffix.lower() == ".png" else "image/jpeg"
                img_blocks.append(
                    f"<figure class='shot'><img src='data:{mime};base64,{b64}' alt='{_esc(label)}' />"
                    f"<figcaption>{_esc(label)}（{_esc(img_path.name)}）</figcaption></figure>"
                )
                inlined_image_count += 1
            else:
                img_blocks.append(f"<p class='muted'>截图文件：<code>{_esc(img_path)}</code>（{size_b} 字节）</p>")

        eol_note = ""
        if seal_data.get("eol_drifts"):
            eol_note = f"<p class='warn-box'>检测到 {len(seal_data['eol_drifts'])} 处纯换行漂移（已保留原始字节摘要）。</p>"

        seal_cards_html.append(
            f"""<details class="card" open>
  <summary><strong>{_esc(s_meta.get('event_id'))}</strong> · {_esc(ev_title)}
    <span class="badge {badge_cls}">{badge_txt} ({_esc(s_meta.get('branch_id'))})</span>
    <span class="muted">attempt: {_esc(s_meta.get('attempt_id'))}</span>
  </summary>
  <div class="card-body">
    <p><strong>事前预期：</strong>{_esc(plan_obj.get('expectation', '-'))}</p>
    <p><strong>反例：</strong>{_esc(plan_obj.get('counterexample', '-'))}</p>
    <p><strong>执行复盘：</strong>{_esc(seal_data.get('summary_text', '-'))}</p>
    <p class="muted">目标摘要：<code>{_esc(s_meta.get('target_digest', ''))[:16]}...</code> ｜ 封存时间：{_esc(s_meta.get('sealed_at', ''))}</p>
    {eol_note}
    {v_table}
    <div class="shots">{''.join(img_blocks)}</div>
  </div>
</details>"""
        )

    # 被替代故障尝试
    replaced_rows = []
    for rep in summary.get("replaced_attempts", []):
        replaced_rows.append(
            f"<tr><td>{_esc(rep.get('branch_id'))}</td><td>{_esc(rep.get('event_id'))}</td>"
            f"<td>{_esc(rep.get('attempt_id'))}</td><td>{_esc(rep.get('replaced_reason'))}</td></tr>"
        )
    replaced_html = (
        "<table><thead><tr><th>原分支</th><th>事件</th><th>尝试 ID</th><th>替代原因</th></tr></thead>"
        f"<tbody>{''.join(replaced_rows)}</tbody></table>"
        if replaced_rows
        else "<p class='muted'>无被替代故障尝试</p>"
    )

    # 审核回执表
    receipt_rows = []
    for rec in state.get("receipts", []):
        receipt_rows.append(
            f"<tr><td>{_esc(rec.get('gate_id'))}</td><td>{_esc(rec.get('branch_id'))}</td>"
            f"<td>rev{rec.get('submission_rev')}</td><td>{_esc(rec.get('auditor_id'))}</td>"
            f"<td>{_esc(rec.get('process_compliance'))}</td><td>{_esc(rec.get('sut_result'))}</td>"
            f"<td>{_esc(rec.get('evidence_sufficiency'))}</td><td><strong>{_esc(rec.get('flow_decision'))}</strong></td></tr>"
        )
    receipts_html = (
        "<table><thead><tr><th>门禁</th><th>分支</th><th>修订</th><th>审核者</th>"
        "<th>过程合规</th><th>被测结果</th><th>证据充分性</th><th>流程裁决</th></tr></thead>"
        f"<tbody>{''.join(receipt_rows)}</tbody></table>"
        if receipt_rows
        else "<p class='muted'>尚未签发审核回执</p>"
    )

    # 业务决定单
    dec_rows = []
    for dec in summary.get("decisions", []):
        dec_rows.append(
            f"<tr><td>{_esc(dec.get('decision_id'))}</td><td>{_esc(', '.join(dec.get('affected_assertions', [])))}</td>"
            f"<td>{_esc(dec.get('old_expectation'))}</td><td>{_esc(dec.get('new_expectation'))}</td>"
            f"<td>{_esc(dec.get('approver'))}</td></tr>"
        )
    decisions_html = (
        "<table><thead><tr><th>决定号</th><th>影响断言</th><th>原口径</th><th>新口径</th><th>批准人</th></tr></thead>"
        f"<tbody>{''.join(dec_rows)}</tbody></table>"
        if dec_rows
        else "<p class='muted'>无动态口径变更决定单</p>"
    )

    unverified_list = summary.get("unverified_items", [])
    unverified_html = (
        "<ul>" + "".join(f"<li>{_esc(x)}</li>" for x in unverified_list) + "</ul>"
        if unverified_list
        else "<p class='muted'>无显式登记的未验证范围（请注意隔离声明边界）</p>"
    )

    mech_badge = "<span class='badge badge-ok'>机械核验通过</span>" if check_res["mechanical_ok"] else "<span class='badge badge-err'>存在机械异常</span>"

    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>推演审计报告 · {_esc(summary['run_id'])}</title>
  <style>
    :root {{ --bg:#f7f8fa; --card:#fff; --border:#e5e7eb; --text:#111827; --muted:#6b7280; --ok:#065f46; --okbg:#d1fae5; --warn:#92400e; --warnbg:#fef3c7; --err:#991b1b; --errbg:#fee2e2; }}
    body {{ font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; background:var(--bg); color:var(--text); margin:0; padding:24px; line-height:1.6; }}
    .wrap {{ max-width:1100px; margin:0 auto; }}
    h1 {{ margin:0 0 6px; font-size:22px; }}
    h2 {{ margin:24px 0 10px; font-size:17px; border-left:4px solid #2563eb; padding-left:10px; }}
    .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(170px, 1fr)); gap:12px; margin:16px 0; }}
    .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:12px 14px; }}
    .kpi .k {{ font-size:12px; color:var(--muted); }}
    .kpi .v {{ font-size:20px; font-weight:700; margin-top:2px; }}
    .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:12px 16px; margin-bottom:12px; }}
    .card summary {{ cursor:pointer; font-size:15px; }}
    .card-body {{ margin-top:10px; padding-top:10px; border-top:1px solid var(--border); }}
    table {{ width:100%; border-collapse:collapse; background:var(--card); font-size:13px; margin:8px 0; }}
    th, td {{ border:1px solid var(--border); padding:7px 9px; text-align:left; vertical-align:top; }}
    th {{ background:#f3f4f6; }}
    .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; margin-left:6px; }}
    .badge-ok {{ background:var(--okbg); color:var(--ok); }}
    .badge-warn {{ background:var(--warnbg); color:var(--warn); }}
    .badge-err {{ background:var(--errbg); color:var(--err); }}
    .muted {{ color:var(--muted); font-size:13px; }}
    .warn-box {{ background:var(--warnbg); color:var(--warn); padding:8px 10px; border-radius:6px; font-size:13px; }}
    .shots {{ display:flex; flex-wrap:wrap; gap:12px; margin-top:8px; }}
    .shot {{ margin:0; border:1px solid var(--border); border-radius:8px; padding:6px; background:#fafafa; max-width:340px; }}
    .shot img {{ max-width:100%; height:auto; display:block; border-radius:4px; }}
    .shot figcaption {{ font-size:12px; color:var(--muted); margin-top:4px; }}
    code {{ background:#f3f4f6; padding:1px 5px; border-radius:4px; font-size:12px; }}
  </style>
</head>
<body>
<div class="wrap">
  <h1>推演离线审计报告 · {_esc(summary['run_id'])} {mech_badge}</h1>
  <p class="muted">
    剧本：<code>{_esc(summary['scenario_id'])}</code> v{_esc(summary['scenario_version'])} ｜
    执行者：<code>{_esc(state.get('executor_id'))}</code> ｜
    当前有效分支：<code>{_esc(active_branch)}</code> ｜
    隔离声明：<code>{_esc(summary['isolation_mode'])}</code> ｜
    生成时间：{_esc(utc_now_iso())}
  </p>

  <div class="grid">
    <div class="kpi"><div class="k">运行终态</div><div class="v">{_esc(summary['status'])}</div></div>
    <div class="kpi"><div class="k">有效封存（准备/正式）</div><div class="v">{counts['prep_executed']} / {counts['formal_executed']}</div></div>
    <div class="kpi"><div class="k">被替代故障尝试</div><div class="v">{counts['replaced_attempts_total']}</div></div>
    <div class="kpi"><div class="k">已签发回执</div><div class="v">{counts['receipts_issued']}</div></div>
    <div class="kpi"><div class="k">异常停审 / 业务修复</div><div class="v">{counts['incidents_recorded']} / {counts['business_repairs']}</div></div>
    <div class="kpi"><div class="k">环境错 / 超时 / 换行漂移</div><div class="v">{counts['env_errors']} / {counts['app_timeouts']} / {counts['eol_drifts']}</div></div>
  </div>

  <h2>一、独立审核回执（四维结论）</h2>
  <div class="card">{receipts_html}</div>

  <h2>二、轮次封存与证据时间轴</h2>
  {''.join(seal_cards_html) if seal_cards_html else "<div class='card'><p class='muted'>暂无封存记录</p></div>"}

  <h2>三、被替代故障尝试（重放留痕）</h2>
  <div class="card">{replaced_html}</div>

  <h2>四、业务口径决定单</h2>
  <div class="card">{decisions_html}</div>

  <h2>五、覆盖缺口、受阻原件与未验证边界</h2>
  <div class="card">
    <p><strong>未走到计划分支：</strong>{_esc(', '.join(summary['uncovered_planned_events']) or '无')}</p>
    <p><strong>尚未审覆盖事件：</strong>{_esc(', '.join(summary['unreviewed_executed_events']) or '无')}</p>
    <p><strong>历史受阻原件（永久保留）：</strong>{_esc(', '.join(summary['historical_blocked_inputs']) or '无')}</p>
    <p><strong>Token 用量：</strong>未知（无可靠宿主统计，留空不编造）</p>
    <p><strong>未验证范围：</strong></p>
    {unverified_html}
  </div>
</div>
</body>
</html>
"""
    atomic_write_text(target_html, doc)
    return {
        "run_id": summary["run_id"],
        "report_html": str(target_html),
        "sealed_cards": len(seal_cards_html),
        "inlined_images": inlined_image_count,
        "mechanical_ok": check_res["mechanical_ok"],
    }


def compare_runs(control_dirs: list[Path], *, out_path: Path | None = None) -> dict[str, Any]:
    """横向对比多场推演，输出单次指标、按 (scenario_id, executor_id) 分组的通过率与 pass^k 稳定率。"""
    ensure(len(control_dirs) >= 2, "TOO_FEW_RUNS", "横向对比至少需要传入 2 个控制区目录。", exc_cls=SimLabError)
    rows: list[dict[str, Any]] = []
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for cdir in control_dirs:
        aud = AuditEngine(cdir)
        state = aud.controller.load_state()
        summary = aud.build_summary()
        active_branch = summary["active_branch_id"]
        active_receipts = [r for r in state.get("receipts", []) if r.get("branch_id") == active_branch]
        all_compliant = bool(active_receipts) and all(r.get("process_compliance") == "COMPLIANT" for r in active_receipts)
        all_satisfied = bool(active_receipts) and all(r.get("sut_result") == "SATISFIED" for r in active_receipts)
        passed = summary["status"] == STATE_COMPLETED and all_compliant and all_satisfied

        row = {
            "run_id": summary["run_id"],
            "control_dir": str(cdir.resolve()),
            "scenario_id": summary["scenario_id"],
            "executor_id": state.get("executor_id", "unknown"),
            "status": summary["status"],
            "passed": passed,
            "active_sealed": summary["counts"]["active_sealed_total"],
            "replaced_attempts": summary["counts"]["replaced_attempts_total"],
            "incidents": summary["counts"]["incidents_recorded"],
            "business_repairs": summary["counts"]["business_repairs"],
            "env_errors": summary["counts"]["env_errors"],
            "receipts_issued": summary["counts"]["receipts_issued"],
            "all_compliant": all_compliant,
            "all_satisfied": all_satisfied,
        }
        rows.append(row)
        groups.setdefault((row["scenario_id"], row["executor_id"]), []).append(row)

    group_stats: list[dict[str, Any]] = []
    for (sc_id, ex_id), items in sorted(groups.items()):
        k = len(items)
        pass_cnt = sum(1 for x in items if x["passed"])
        pass_rate = round(pass_cnt / k, 4)
        # tau-bench 风格的 pass^k：连续 k 次全部通过记 1.0，否则按经验通过率估算 p^k 并同时给精确全通布尔值
        group_stats.append(
            {
                "scenario_id": sc_id,
                "executor_id": ex_id,
                "runs_k": k,
                "passed_count": pass_cnt,
                "pass_rate": pass_rate,
                "all_k_passed": pass_cnt == k,
                "pass_pow_k": round(pass_rate**k, 4),
                "total_incidents": sum(x["incidents"] for x in items),
                "total_replaced_attempts": sum(x["replaced_attempts"] for x in items),
                "total_business_repairs": sum(x["business_repairs"] for x in items),
            }
        )

    md_lines = [
        "# 多场推演横向对比报告",
        "",
        f"- 生成时间：{utc_now_iso()} ｜ 对比场次：`{len(rows)}`",
        "",
        "## 一、单场明细",
        "",
        "| 运行 ID | 剧本 | 执行者 | 终态 | 是否全通 | 有效封存 | 替代尝试 | 异常停审 | 业务修复 | 环境错误 |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        md_lines.append(
            f"| `{r['run_id']}` | `{r['scenario_id']}` | `{r['executor_id']}` | `{r['status']}` | "
            f"{'通过' if r['passed'] else '未通过'} | {r['active_sealed']} | {r['replaced_attempts']} | "
            f"{r['incidents']} | {r['business_repairs']} | {r['env_errors']} |"
        )

    md_lines.extend(
        [
            "",
            "## 二、按「剧本 × 执行者」分组稳定度（含 `pass^k`）",
            "",
            "| 剧本 | 执行者 | 场次 k | 通过数 | 单次通过率 | 全 k 次通过 | pass^k 稳定率 | 累计停审 | 累计重放 |",
            "|---|---|---:|---:|---:|---|---:|---:|---:|",
        ]
    )
    for g in group_stats:
        md_lines.append(
            f"| `{g['scenario_id']}` | `{g['executor_id']}` | {g['runs_k']} | {g['passed_count']} | "
            f"{g['pass_rate']:.1%} | {'是' if g['all_k_passed'] else '否'} | {g['pass_pow_k']:.1%} | "
            f"{g['total_incidents']} | {g['total_replaced_attempts']} |"
        )

    markdown = "\n".join(md_lines) + "\n"
    if out_path is not None:
        out_resolved = out_path.resolve()
        out_resolved.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(out_resolved, markdown)

    return {
        "compared_count": len(rows),
        "runs": rows,
        "groups": group_stats,
        "markdown": markdown,
        "out_file": str(out_path.resolve()) if out_path is not None else None,
    }
