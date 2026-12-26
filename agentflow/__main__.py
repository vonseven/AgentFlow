"""python -B -X utf8 -m agentflow --help"""

import argparse
import json
import sys

from simlab.errors import SimLabError
from .agents import agents
from .flow import Flow


def parser():
    cli = argparse.ArgumentParser(prog="agentflow", description="本地派工、收件与审核。每个项目使用单独现场目录。")
    cli.add_argument("--root", help="现场目录，须位于框架目录外")
    subs = cli.add_subparsers(dest="action", required=True)
    subs.add_parser("agents", help="发现入口，不创建会话")
    init = subs.add_parser("init", help="创建现场")
    init.add_argument("goal")
    init.add_argument("--require", dest="requirements", action="append", default=[], help="编号=强制要求，可重复")
    init.add_argument("--decision", dest="decisions", action="append", default=[], help="已确认决策，可重复")
    init.add_argument("--kit", action="store_true", help="生成 Windows 接管入口")
    init.add_argument("--source", dest="sources", action="append", default=[], help="仅在未拆任务就接管时使用的原件")
    subs.add_parser("kit", help="为已有项目生成 Windows 接管入口")
    subs.add_parser("recover", help="接管收件后交还 Codex，列出待审核项")
    take = subs.add_parser("takeover", help="交给一个已授权工具接手全部可执行任务")
    take.add_argument("agent")
    take.add_argument("--request")
    take.add_argument("--files", action="store_true", help="仅生成文件包")
    take.add_argument("--brief", action="store_true", help="文件模式只显示可复制的交接指令")
    take.add_argument("--extra", action="store_true", help="确认再次返工")
    take.add_argument("--interactive", action="store_true")
    take.add_argument("--timeout", type=int, default=900)
    take.add_argument("--test", dest="tests", action="append", default=[], help="此次 ACP 收件明确允许的已绑定测试")
    end = subs.add_parser("finish", help="按接管编号收件、检查并暂验")
    end.add_argument("batch")
    end.add_argument("--stopped", action="store_true")
    end.add_argument("--abort", action="store_true", help="放弃本批结果，保留原文件")
    end.add_argument("--test", dest="tests", action="append", default=[], help="显式指定已绑定测试脚本")
    subs.add_parser("status", help="查看计划或指定任务的检查结果").add_argument("name", nargs="?")
    add = subs.add_parser("add", help="创建任务，输出为 out/ 下的相对文件名")
    add.add_argument("name")
    add.add_argument("--covers", action="append", default=[], help="覆盖的需求编号，可重复")
    for flag in ("agent", "goal", "avoid"):
        add.add_argument("--" + flag, required=True)
    for flag, dest in (("out", "outputs"), ("check", "checks"), ("source", "sources"),
                       ("after", "after"), ("contains", "contains")):
        add.add_argument("--" + flag, dest=dest, action="append", default=[], required=flag in ("out", "check"))
    add.add_argument("--reply", action="store_true", help="将 ACP 最终文本写入唯一的交付文件")
    add.add_argument("--test", help="绑定现场外受信任的 Python 验收脚本，收件时显式运行")
    send = subs.add_parser("dispatch", help="派工并等待，重试同一请求不会重复派工")
    send.add_argument("name")
    send.add_argument("--request", required=True, help="本任务内唯一请求号，如 r1")
    send.add_argument("--timeout", type=int, default=300)
    send.add_argument("--interactive", action="store_true", help="仅在交互终端逐次询问授权")
    for verb, desc in (("collect", "收件并检查"), ("resume", "接续、换端或停止，不自动派工")):
        p = subs.add_parser(verb, help=desc)
        p.add_argument("name")
        p.add_argument("--attempt", required=verb == "collect", help="有派工记录时必须指定本次编号")
        p.add_argument("--stopped", action="store_true", help="明确已核实旧执行停止")
        if verb == "collect":
            p.add_argument("--test", help="运行建任务时绑定的验收脚本，参数为本轮工作目录")
    p.add_argument("--agent")
    p.add_argument("--note", required=True)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--fresh", action="store_true", help="按当前输入从头开始，保留旧版本")
    group.add_argument("--stop", action="store_true")
    review = subs.add_parser("review", help="主控签收、退回返工或要求补证")
    review.add_argument("name")
    review.add_argument("decision", choices=("accept", "rework", "supplement"))
    review.add_argument("--stamp", required=True, help="送审版本摘要")
    review.add_argument("--note", required=True, help="逐项验收依据或修复条件")
    review.add_argument("--extra", action="store_true", help="允许再次定向返工")
    return cli


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    cli = parser()
    args = vars(cli.parse_args())
    root, action = args.pop("root"), args.pop("action")
    brief = args.pop("brief", False)
    if not root and action != "agents":
        cli.error("请在子命令前指定 --root")
    try:
        result = agents() if action == "agents" else getattr(Flow(root), action)(**args)
        if brief and result.get("phase") == "HANDOFF" and "instruction" in result:
            print(f"HANDOFF  {result['id']}\n\n{result['instruction']}\n")
            print(f"确认执行端停止后，双击 Finish-{result['id']}.cmd 或运行子命令 {result['collect']}")
            return 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (SimLabError, ValueError, OSError) as exc:
        info = exc.to_dict() if isinstance(exc, SimLabError) else {"error_code": "IO", "message": str(exc)}
        print(json.dumps(info, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
