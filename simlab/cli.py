"""simulation-lab 统一轻量命令行入口（python -m simlab ...）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.registry import build_default_registry
from .auditor import AuditEngine
from .errors import SimLabError
from .fsm import RunController
from .io_utils import read_json
from .legacy_bridge import inspect_legacy_rehearsal
from .linter import lint_scenario, publish_scenario
from .preflight import probe_environment, probe_scenario_preflight, verify_run_init
from .reporting import compare_runs, export_html_report, generate_audit_draft, guide_next_step
from .scaffold import SUPPORTED_SCAFFOLD_KINDS, init_scenario_scaffold


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _emit(data: Any, *, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        return
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _load_optional_json(json_str: str | None, json_file: str | None) -> Any:
    if json_file:
        return read_json(Path(json_file))
    if json_str:
        return json.loads(json_str)
    return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="simlab",
        description="通用 Agent 剧本推演与独立审计底座 CLI（纯本地文件 + Git 可选 + 零后台服务）",
    )
    p.add_argument("--version", action="version", version=f"simulation-lab {__version__}")
    p.add_argument("--json", action="store_true", dest="as_json", help="以标准 JSON 输出结果")

    sub = p.add_subparsers(dest="group", required=True)

    # 1. adapters / env
    sp_ad = sub.add_parser("adapters", help="列出已注册适配器并执行只读环境能力探测")
    sp_ad.add_argument("--workspace-dir", help="可选：探测指定工作区目录")

    # 2. scenario
    sp_sc = sub.add_parser("scenario", help="剧本脚手架初始化、静态检查、环境预检与发布")
    sc_sub = sp_sc.add_subparsers(dest="action", required=True)
    s_init = sc_sub.add_parser("init", help="一键生成可通过 lint 的声明式剧本骨架")
    s_init.add_argument("scenario_dir", help="新建剧本目录路径")
    s_init.add_argument("--id", dest="scenario_id", help="可选：剧本 ID（默认取目录名）")
    s_init.add_argument("--type", dest="kind", choices=list(SUPPORTED_SCAFFOLD_KINDS), default="dir", help="模板类型：dir/git/web/persona")
    s_init.add_argument("--title", help="可选：剧本中文标题")
    s_init.add_argument("--overwrite", action="store_true", help="允许覆盖非空目标目录")
    for act, hlp in (
        ("lint", "对剧本目录执行发布前静态检查"),
        ("publish", "通过静态检查后生成不可变 published_manifest.json"),
        ("preflight", "针对剧本执行只读环境与适配器能力预检"),
    ):
        s = sc_sub.add_parser(act, help=hlp)
        s.add_argument("scenario_dir", help="剧本目录路径")
        if act == "publish":
            s.add_argument("--publisher", default="author", help="发布者标识")
        if act == "preflight":
            s.add_argument("--workspace-dir", help="可选：目标工作区目录")

    # 3. run
    sp_run = sub.add_parser("run", help="运行实例初始化、状态查询、单步发卡、暂停、重放与接管")
    run_sub = sp_run.add_subparsers(dest="action", required=True)

    r_init = run_sub.add_parser("init", help="创建独立运行实例（控制区与执行区物理分离）")
    r_init.add_argument("--scenario", required=True, help="剧本目录路径")
    r_init.add_argument("--control", required=True, help="总控私有目录（严禁位于工作区内）")
    r_init.add_argument("--workspace", required=True, help="执行工作区目录")
    r_init.add_argument("--run-id", help="可选：指定运行 ID")
    r_init.add_argument("--seed", type=int, help="可选：指定随机种子以便复现事件抽取")
    r_init.add_argument("--mode", choices=["adaptive", "fixed_replay"], default="adaptive")
    r_init.add_argument("--isolation", choices=["collaborative", "host_enforced"], default="collaborative")
    r_init.add_argument("--executor-id", default="executor_default")
    r_init.add_argument("--adapter-config", help="可选：JSON 格式适配器覆盖配置")
    r_init.add_argument("--adapter-config-file", help="可选：JSON 文件路径")

    r_ver = run_sub.add_parser("verify-init", help="只读核验已初始化的运行目录边界与备份")
    r_ver.add_argument("--control", required=True)

    r_st = run_sub.add_parser("status", help="只读查看执行者可见的当前状态（零剧透）")
    r_st.add_argument("--control", required=True)

    r_next = run_sub.add_parser("next", help="只读查看下一步引导：该切哪个窗口、跑什么命令及可复制提示词")
    r_next.add_argument("--control", required=True)

    r_sync = run_sub.add_parser("sync", help="根据权威状态重建执行区只读投影（中断恢复用）")
    r_sync.add_argument("--control", required=True)

    r_open = run_sub.add_parser("open", help="单步发卡：按计划投递当前 1 张任务卡")
    r_open.add_argument("--control", required=True)
    r_open.add_argument("--event", help="可选：校验期望事件 ID")
    r_open.add_argument("--request-id")
    r_open.add_argument("--expected-seq", type=int)

    r_pause = run_sub.add_parser("pause", help="主动异常停审并冻结推进")
    r_pause.add_argument("--control", required=True)
    r_pause.add_argument("--reason", required=True)
    r_pause.add_argument("--role", default="executor")
    r_pause.add_argument("--actor-id", default="executor")
    r_pause.add_argument("--unknown-scope", default="")
    r_pause.add_argument("--session-id")
    r_pause.add_argument("--request-id")

    r_res = run_sub.add_parser("resume", help="经授权从暂停态原位恢复")
    r_res.add_argument("--control", required=True)
    r_res.add_argument("--authorizer", required=True)
    r_res.add_argument("--reason", required=True)
    r_res.add_argument("--target-status")
    r_res.add_argument("--request-id")

    r_rep = run_sub.add_parser("replay", help="经授权归档旧现场并在新隔离目录另开分支重放")
    r_rep.add_argument("--control", required=True)
    r_rep.add_argument("--from-attempt", required=True, help="可信起点 attempt_id 或 INIT")
    r_rep.add_argument("--new-workspace", required=True, help="新隔离工作区目录")
    r_rep.add_argument("--authorizer", required=True)
    r_rep.add_argument("--reason", required=True)
    r_rep.add_argument("--keep-session", action="store_true")
    r_rep.add_argument("--request-id")

    r_ho = run_sub.add_parser("handoff", help="跨会话/跨客户端接管（立即作废旧会话写入权）")
    r_ho.add_argument("--control", required=True)
    r_ho.add_argument("--new-executor-id", required=True)
    r_ho.add_argument("--operator-id", default="operator")
    r_ho.add_argument("--new-session-id")
    r_ho.add_argument("--capabilities-note", default="")
    r_ho.add_argument("--request-id")

    r_ab = run_sub.add_parser("abort", help="正式中止运行")
    r_ab.add_argument("--control", required=True)
    r_ab.add_argument("--authorizer", required=True)
    r_ab.add_argument("--reason", required=True)
    r_ab.add_argument("--request-id")

    # 4. exec
    sp_ex = sub.add_parser("exec", help="执行者动作：锁计划、校验、撤销校验、封存与补证")
    ex_sub = sp_ex.add_subparsers(dest="action", required=True)

    e_lock = ex_sub.add_parser("lock-plan", help="锁定事前计划与预期")
    e_lock.add_argument("--control", required=True)
    e_lock.add_argument("--scope", required=True)
    e_lock.add_argument("--expectation", required=True)
    e_lock.add_argument("--counterexample", required=True)
    e_lock.add_argument("--non-targets", default="")
    e_lock.add_argument("--oral-request", default="")
    e_lock.add_argument("--session-id", required=True, help="当前活动会话租约 ID")
    e_lock.add_argument("--expected-seq", type=int)
    e_lock.add_argument("--request-id")
    e_lock.add_argument("--parse-inputs", action="store_true")

    e_ver = ex_sub.add_parser("verify", help="运行观测适配器或登记受控观测结果")
    e_ver.add_argument("--control", required=True)
    e_ver.add_argument("--adapter", help="指定观测适配器名")
    e_ver.add_argument("--payload", help="JSON 观测参数")
    e_ver.add_argument("--payload-file", help="JSON 观测参数文件")
    e_ver.add_argument("--manual-observation", help="JSON 结构化外部/人工观测")
    e_ver.add_argument("--manual-observation-file", help="JSON 文件路径")
    e_ver.add_argument("--session-id", required=True, help="当前活动会话租约 ID")
    e_ver.add_argument("--expected-seq", type=int)
    e_ver.add_argument("--request-id")

    e_inv = ex_sub.add_parser("invalidate", help="撤销已通过校验并返回执行中（如视觉复核后返修）")
    e_inv.add_argument("--control", required=True)
    e_inv.add_argument("--reason", required=True)
    e_inv.add_argument("--session-id", required=True, help="当前活动会话租约 ID")
    e_inv.add_argument("--request-id")

    e_seal = ex_sub.add_parser("seal", help="收轮封存当前步骤")
    e_seal.add_argument("--control", required=True)
    e_seal.add_argument("--summary", required=True)
    e_seal.add_argument("--warnings-explanation", default="")
    e_seal.add_argument("--visual-review", help="JSON 视觉复核结论（绑定 target_digest）")
    e_seal.add_argument("--visual-review-file")
    e_seal.add_argument("--session-id", required=True, help="当前活动会话租约 ID")
    e_seal.add_argument("--expected-seq", type=int)
    e_seal.add_argument("--request-id")

    e_sup = ex_sub.add_parser("supplement", help="退回后在不改动旧封存的前提下追加补证")
    e_sup.add_argument("--control", required=True)
    e_sup.add_argument("--gate", required=True)
    e_sup.add_argument("--note", required=True)
    e_sup.add_argument("--file", action="append", dest="files", default=[])
    e_sup.add_argument("--session-id", required=True, help="当前活动会话租约 ID")
    e_sup.add_argument("--request-id")

    # 5. audit
    sp_au = sub.add_parser("audit", help="独立审核：只读核查、四维裁决签发与自动汇总")
    au_sub = sp_au.add_subparsers(dest="action", required=True)

    a_chk = au_sub.add_parser("check", help="只读机械核对账本、封存链与送审包")
    a_chk.add_argument("--control", required=True)

    a_dec = au_sub.add_parser("decide", help="提交四维独立审核结论并签发权威回执")
    a_dec.add_argument("--control", required=True)
    a_dec.add_argument("--gate", required=True)
    a_dec.add_argument("--rev", type=int, required=True)
    a_dec.add_argument("--target-digest", required=True)
    a_dec.add_argument("--auditor-id", required=True)
    a_dec.add_argument("--process-compliance", required=True)
    a_dec.add_argument("--sut-result", required=True)
    a_dec.add_argument("--evidence-sufficiency", required=True)
    a_dec.add_argument("--flow-decision", required=True)
    a_dec.add_argument("--verdicts-file", required=True, help="JSON 文件：逐项断言结论列表")
    a_dec.add_argument("--rationale", required=True)
    a_dec.add_argument("--guidance", default="")
    a_dec.add_argument("--unverified-scope", action="append", default=[], help="未验证范围条目，可重复传入")
    a_dec.add_argument("--expected-run-id", help="可选：绑定校验运行 ID")
    a_dec.add_argument("--expected-branch-id", help="可选：绑定校验分支 ID")
    a_dec.add_argument("--solo-collaborative", action="store_true")
    a_dec.add_argument("--request-id")

    a_sum = au_sub.add_parser("summary", help="生成精确区分准备轮/正式轮/替代尝试/历史受阻原件的自动汇总")
    a_sum.add_argument("--control", required=True)

    a_draft = au_sub.add_parser("draft", help="为当前待审门禁自动生成 verdicts_draft.json 与预填好的 decide 命令")
    a_draft.add_argument("--control", required=True)
    a_draft.add_argument("--out", help="可选：草稿文件输出路径")

    a_html = au_sub.add_parser("export-html", help="导出单文件离线 HTML 审计报告（含时间轴、回执与截图预览）")
    a_html.add_argument("--control", required=True)
    a_html.add_argument("--out", help="可选：HTML 输出路径（默认 control/report.html）")
    a_html.add_argument("--no-inline-images", action="store_true", help="不内联图片，仅保留路径引用")

    a_cmp = au_sub.add_parser("compare", help="横向对比多场推演（输出通过率与 pass^k 稳定度对比表）")
    a_cmp.add_argument("controls", nargs="+", help="至少 2 个运行的控制区目录路径")
    a_cmp.add_argument("--out", help="可选：Markdown 对比报告输出路径")

    # 6. decide
    sp_dec = sub.add_parser("decide", help="登记授权业务口径决定单（局部覆盖指定断言）")
    dec_sub = sp_dec.add_subparsers(dest="action", required=True)
    d_rec = dec_sub.add_parser("record", help="写入业务决定单")
    d_rec.add_argument("--control", required=True)
    d_rec.add_argument("--decision-id", required=True)
    d_rec.add_argument("--issue-ref", required=True)
    d_rec.add_argument("--source", required=True)
    d_rec.add_argument("--affected", action="append", required=True, help="受影响的断言 ID，可重复传入")
    d_rec.add_argument("--old-expectation", required=True)
    d_rec.add_argument("--new-expectation", required=True)
    d_rec.add_argument("--approver", required=True)
    d_rec.add_argument("--evidence-ref", required=True)
    d_rec.add_argument("--request-id")

    # 7. legacy
    sp_leg = sub.add_parser("legacy", help="M0 历史首版现场只读解释工具（零写入）")
    leg_sub = sp_leg.add_subparsers(dest="action", required=True)
    l_ins = leg_sub.add_parser("inspect", help="只读解析历史 45 轮封存、替代尝试与 9 组双端回执")
    l_ins.add_argument("--control-dir", required=True, help="历史 推演总控与审计 目录路径")

    return p


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        res = _dispatch(args)
        _emit(res, as_json=args.as_json)
        return 0
    except SimLabError as exc:
        err_obj = exc.to_dict()
        print(json.dumps(err_obj, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except Exception as exc:
        print(json.dumps({"error_code": "UNEXPECTED_ERROR", "message": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2


def _dispatch(args: argparse.Namespace) -> Any:
    if args.group == "adapters":
        cfg = {"workspace_dir": args.workspace_dir} if args.workspace_dir else None
        return probe_environment(adapter_config=cfg)

    if args.group == "scenario":
        sdir = Path(args.scenario_dir)
        if args.action == "init":
            return init_scenario_scaffold(
                sdir,
                scenario_id=args.scenario_id,
                kind=args.kind,
                title=args.title,
                overwrite=args.overwrite,
            )
        if args.action == "lint":
            res = lint_scenario(sdir)
            if not res["valid"]:
                _emit(res, as_json=args.as_json)
                raise SimLabError("LINT_FAILED", f"剧本静态检查发现 {res['error_count']} 项错误")
            return res
        if args.action == "publish":
            return publish_scenario(sdir, publisher=args.publisher)
        if args.action == "preflight":
            wdir = Path(args.workspace_dir) if args.workspace_dir else None
            return probe_scenario_preflight(sdir, workspace_dir=wdir)

    if args.group == "run":
        if args.action == "init":
            acfg = _load_optional_json(args.adapter_config, args.adapter_config_file)
            return RunController.init_run(
                scenario_dir=Path(args.scenario),
                control_dir=Path(args.control),
                workspace_dir=Path(args.workspace),
                run_id=args.run_id,
                seed=args.seed,
                execution_mode=args.mode,
                isolation_mode=args.isolation,
                executor_id=args.executor_id,
                adapter_config=acfg,
            )
        if args.action == "verify-init":
            return verify_run_init(Path(args.control))
        ctrl = RunController(Path(args.control))
        if args.action == "status":
            return ctrl.get_executor_status()
        if args.action == "next":
            return guide_next_step(Path(args.control))
        if args.action == "sync":
            return ctrl.sync_projections()
        if args.action == "open":
            return ctrl.open_step(event_id=args.event, expected_seq=args.expected_seq, request_id=args.request_id)
        if args.action == "pause":
            return ctrl.pause(
                reason=args.reason,
                actor_role=args.role,
                actor_id=args.actor_id,
                unknown_scope=args.unknown_scope,
                session_id=args.session_id,
                request_id=args.request_id,
            )
        if args.action == "resume":
            return ctrl.resume(
                authorizer=args.authorizer,
                ruling_reason=args.reason,
                target_status=args.target_status,
                request_id=args.request_id,
            )
        if args.action == "replay":
            return ctrl.authorize_replay(
                replay_from_attempt=args.from_attempt,
                new_workspace_dir=Path(args.new_workspace),
                authorizer=args.authorizer,
                reason=args.reason,
                require_fresh_session=not args.keep_session,
                request_id=args.request_id,
            )
        if args.action == "handoff":
            return ctrl.handoff_session(
                new_executor_id=args.new_executor_id,
                operator_id=args.operator_id,
                new_session_id=args.new_session_id,
                capabilities_note=args.capabilities_note,
                request_id=args.request_id,
            )
        if args.action == "abort":
            return ctrl.abort(authorizer=args.authorizer, reason=args.reason, request_id=args.request_id)

    if args.group == "exec":
        ctrl = RunController(Path(args.control))
        if args.action == "lock-plan":
            return ctrl.lock_plan(
                scope=args.scope,
                expectation=args.expectation,
                counterexample=args.counterexample,
                non_targets=args.non_targets,
                oral_request=args.oral_request,
                session_id=args.session_id,
                expected_seq=args.expected_seq,
                request_id=args.request_id,
                parse_inputs=args.parse_inputs,
            )
        if args.action == "verify":
            payload = _load_optional_json(args.payload, args.payload_file)
            manual = _load_optional_json(args.manual_observation, args.manual_observation_file)
            return ctrl.verify_step(
                evidence_adapter=args.adapter,
                observe_payload=payload,
                manual_observation=manual,
                session_id=args.session_id,
                expected_seq=args.expected_seq,
                request_id=args.request_id,
            )
        if args.action == "invalidate":
            return ctrl.invalidate_verification(
                reason=args.reason,
                session_id=args.session_id,
                request_id=args.request_id,
            )
        if args.action == "seal":
            vr = _load_optional_json(args.visual_review, args.visual_review_file)
            return ctrl.seal_step(
                summary_text=args.summary,
                warnings_explanation=args.warnings_explanation,
                visual_review=vr,
                session_id=args.session_id,
                expected_seq=args.expected_seq,
                request_id=args.request_id,
            )
        if args.action == "supplement":
            return ctrl.submit_supplement(
                gate_id=args.gate,
                note=args.note,
                supplement_files=args.files,
                session_id=args.session_id,
                request_id=args.request_id,
            )

    if args.group == "audit":
        if args.action == "compare":
            return compare_runs(
                [Path(c) for c in args.controls],
                out_path=Path(args.out) if args.out else None,
            )
        aud = AuditEngine(Path(args.control))
        if args.action == "check":
            return aud.audit_check()
        if args.action == "draft":
            return generate_audit_draft(Path(args.control), out_path=Path(args.out) if args.out else None)
        if args.action == "export-html":
            return export_html_report(
                Path(args.control),
                out_path=Path(args.out) if args.out else None,
                inline_images=not args.no_inline_images,
            )
        if args.action == "decide":
            verdicts = read_json(Path(args.verdicts_file))
            return aud.submit_review_and_decide(
                gate_id=args.gate,
                submission_rev=args.rev,
                target_digest=args.target_digest,
                auditor_id=args.auditor_id,
                process_compliance=args.process_compliance,
                sut_result=args.sut_result,
                evidence_sufficiency=args.evidence_sufficiency,
                flow_decision=args.flow_decision,
                assertion_verdicts=verdicts,
                rationale=args.rationale,
                executor_guidance=args.guidance,
                unverified_scope=args.unverified_scope,
                expected_run_id=args.expected_run_id,
                expected_branch_id=args.expected_branch_id,
                allow_solo_collaborative=args.solo_collaborative,
                request_id=args.request_id,
            )
        if args.action == "summary":
            return aud.build_summary()

    if args.group == "decide":
        aud = AuditEngine(Path(args.control))
        if args.action == "record":
            return aud.record_business_decision(
                decision_id=args.decision_id,
                issue_ref=args.issue_ref,
                source=args.source,
                affected_assertions=args.affected,
                old_expectation=args.old_expectation,
                new_expectation=args.new_expectation,
                approver=args.approver,
                evidence_ref=args.evidence_ref,
                request_id=args.request_id,
            )

    if args.group == "legacy":
        if args.action == "inspect":
            return inspect_legacy_rehearsal(Path(args.control_dir))

    raise SimLabError("UNKNOWN_COMMAND", "未知命令组合")


if __name__ == "__main__":
    raise SystemExit(main())
