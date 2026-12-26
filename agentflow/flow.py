"""本机单项目串行派工。控制状态原子提交，不跨客户端调用持有文件锁。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from simlab.errors import SimLabError, ensure
from simlab.io_utils import atomic_write_json, atomic_write_text, new_id, read_json, sha256_data, sha256_file, utc_now_iso
from . import agents
from .files import check_outputs, copy_files, external, inspect_files, inventory, locate, prepare, relative


@contextmanager
def locked(path):
    """进程崩溃后由系统释放锁，避免删除其他进程持有的锁文件。"""
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SimLabError("BUSY", "另一个操作正在更新项目，请稍后重试") from exc
        yield


def key(value):
    ensure(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value), "BAD_ID", "编号只允许字母、数字、_、-")
    return relative(value)


def task_of(state, name):
    ensure(name in state["tasks"], "NO_TASK", f"任务不存在：{name}")
    return state["tasks"][name]


def current(t, attempt):
    ensure(t["attempts"] and t["attempts"][-1]["id"] == attempt, "STALE_ATTEMPT", "此次派工已经失效")
    return t["attempts"][-1]


def event(t, status, note=""):
    t["status"] = status
    t["history"].append({"at": utc_now_iso(), "status": status, "note": note,
                         "attempt": t["attempts"][-1]["id"] if t["attempts"] else None})


class Flow:
    def __init__(self, root):
        self.root = external(Path(root))
        self.state_file = locate(self.root, "control/state.json")

    def init(self, goal):
        ensure(goal.strip(), "GOAL", "项目目标不能为空")
        self.root.mkdir(parents=True, exist_ok=True)
        ensure(not any(self.root.iterdir()), "NOT_EMPTY", "请选择空的现场目录，不要直接使用业务目录")
        (self.root / "control").mkdir()
        atomic_write_json(self.state_file, {"format": 1, "id": new_id("run"), "goal": goal, "tasks": {}})
        return self.status()

    @contextmanager
    def edit(self):
        ensure(self.state_file.is_file(), "NOT_INIT", "请先初始化独立现场目录")
        with locked(locate(self.root, "control/write.lock")):
            state = read_json(self.state_file)
            yield state
            atomic_write_json(self.state_file, state)

    def add(self, name, agent, goal, outputs, checks, avoid, sources=(), after=(), contains=(), reply=False, test=None):
        key(name)
        key(agent)
        check_outputs(outputs)
        ensure(goal.strip() and avoid.strip() and checks and all(x.strip() for x in checks),
               "NO_CRITERIA", "须提供目标、验收条件和反例")
        ensure(not reply or len(outputs) == 1, "REPLY", "回复落盘模式只支持一个交付文件")
        required = []
        for item in contains:
            file, _, literal = item.partition("=")
            ensure(file in outputs and literal.strip(), "MATCH", "检查格式为 交付文件=必备文本")
            required.append([file, literal])
        source_map = {}
        for src in sources:
            p = external(Path(src))
            ensure(p.is_file() and not p.is_relative_to(self.root), "SOURCE", "只接受独立现场外的输入文件")
            source_map[relative(p.name)] = str(p)
        ensure(len({n.casefold() for n in source_map}) == len(sources), "AMBIGUOUS_INPUT", "输入文件不能同名")
        spec = dict(id=name, agent=agent, goal=goal, outputs=outputs, checks=checks, avoid=avoid,
                    sources=source_map, after=list(dict.fromkeys(after)), contains=required, reply=reply)
        if test:
            script = external(Path(test))
            ensure(script.is_file() and script.suffix == ".py" and not script.is_relative_to(self.root),
                   "BAD_TEST", "测试须为现场外的独立 Python 脚本")
            spec["test"] = {"path": str(script), "hash": sha256_file(script)}
        with self.edit() as s:
            for dep in after:
                task_of(s, dep)
            existing = s["tasks"].get(name)
            if existing:
                ensure(existing["initial"] == sha256_data(spec), "DUPLICATE", "该编号已用于另一份任务")
            else:
                ensure(name.casefold() not in {n.casefold() for n in s["tasks"]}, "DUPLICATE", "任务编号大小写冲突")
                t = dict(spec, initial=sha256_data(spec), attempts=[], history=[], next_kind="build")
                event(t, "READY")
                s["tasks"][name] = t
        return self.status(name)

    def inputs(self, state, t, seen=None):
        """从原始输入及实际已签收文件计算依赖版本，包括全部上游。"""
        seen = set() if seen is None else seen
        paths = {"input/" + k: Path(v) for k, v in t["sources"].items()}
        for p in paths.values():
            ensure(p.is_file() and p.resolve() == p, "SOURCE", f"输入缺失或路径被替换：{p.name}")
        versions = {}
        for dep in t["after"]:
            prev = task_of(state, dep)
            ensure(prev["status"] == "ACCEPTED", "DEPENDENCY", f"尚未签收 {dep}")
            a = prev["attempts"][-1]
            versions[dep] = a["stamp"]
            folder = locate(self.root, a["delivery"])
            if dep not in seen:
                self.verify(state, prev, a, seen)
                seen.add(dep)
            for file in prev["outputs"]:
                paths[f"deps/{dep}/{file}"] = locate(folder, file)
        bound = {"hashes": {k: sha256_file(p) for k, p in paths.items()}, "versions": versions}
        if t.get("test"):
            script = Path(t["test"]["path"])
            ensure(script.is_file() and script.resolve() == script and sha256_file(script) == t["test"]["hash"],
                   "TEST_CHANGED", "测试脚本已改变，需恢复原版或为新验收条件建任务")
            bound["test"] = t["test"]["hash"]
        return paths, bound

    def verify(self, state, t, a, seen=None):
        _, bound = self.inputs(state, t, seen)
        ensure(bound == a["inputs"], "INPUT_CHANGED", f"{t['id']} 输入版本变化，需要重新派工")
        if t["status"] == "ACCEPTED":
            actual = inventory(locate(self.root, a["delivery"]))
            expect = {k: a["report"]["files"]["out/" + k] for k in t["outputs"]}
            ensure(actual == expect, "DELIVERY_CHANGED", f"{t['id']} 已验收文件被更改")
        else:
            report = inspect_files(locate(self.root, a["work"]), t, a)
            ensure(report == a["report"], "STALE_RESULT", "送审后现场已改变，请重新收件")

    def status(self, name=None, *, detail=True):
        s = read_json(self.state_file)
        rows = []
        for t in ([task_of(s, name)] if name else s["tasks"].values()):
            row = {k: t[k] for k in ("id", "agent", "goal", "after", "status")}
            a = t["attempts"][-1] if t["attempts"] else None
            if a:
                row.update(attempt=a["id"], work=str(self.root / a["work"]), last=t["history"][-1])
                if a.get("delivery") and t["status"] == "ACCEPTED":
                    row["delivery"] = str(self.root / a["delivery"])
                if a.get("stamp") and t["status"] in {"REVIEW", "FAILED", "ACCEPTED"}:
                    row["stamp"] = a["stamp"]
                    row["errors"] = list(a["report"]["errors"])
                    row["changed"] = a["report"]["changed"]
            if t.get("test"):
                row["test"] = t["test"]["path"]
                row["test_result"] = a.get("test_result") if a and t["status"] != "READY" else None
                if row["test_result"] not in (None, 0) and "errors" in row:
                    row["errors"].append(f"验收脚本失败，返回 {row['test_result']}")
            if name and detail:
                row.update(checks=t["checks"], avoid=t["avoid"], outputs=t["outputs"],
                           history=t["history"], sources=t["sources"], contains=t["contains"])
                if a:
                    row.update(response=a.get("response", ""), transport=a["transport"], kind=a["kind"])
            try:
                if t["status"] in {"ACCEPTED", "REVIEW", "FAILED", "NEEDS_TEST"}:
                    self.verify(s, t, a)
                elif t["status"] == "READY":
                    self.inputs(s, t)
            except (SimLabError, OSError) as exc:
                row.update(reason=str(exc), status="WAITING" if t["status"] == "READY" else "STALE")
            rows.append(row)
        return {"project": s["goal"], "mode": "collaborative", "host_audit": "UNOBSERVED", "tasks": rows}

    def dispatch(self, name, request, timeout=300, interactive=False):
        key(request)
        with self.edit() as s:
            t = task_of(s, name)
            old = next((a for a in t["attempts"] if a["request"] == request), None)
            if old:
                return {"duplicate": True, "attempt": old["id"], "status": t["status"]}
            ensure(t["status"] == "READY", "NOT_READY", "请核对状态，禁止重复派工")
            ensure(not any(x["status"] in {"RUNNING", "HANDOFF", "BLOCKED"} for x in s["tasks"].values()),
                   "ACTIVE", "已有未结束或状态不明的派工，请先收件或核实停止")
            paths, bound = self.inputs(s, t)
            kind = t["next_kind"]
            argv = agents.command(t["agent"])
            ensure(0 < timeout <= 86400, "TIMEOUT", "超时应在 1 到 86400 秒之间")
            ensure(not t["reply"] or argv, "NO_REPLY", "文件交接不支持自动保存模型回复")
            token = new_id("job")
            a = dict(id=token, request=request, agent=t["agent"], kind=kind, inputs=bound,
                     work=f"workspace/{name}-{token}", transport="acp" if argv else "file")
            work = locate(self.root, a["work"])
            carry = {}
            previous_files = {}
            feedback = t["history"][-1]["note"]
            if t["attempts"] and kind != "build":
                prev = t["attempts"][-1]
                ensure(bound == prev["inputs"], "INPUT_CHANGED", "原始资料有变，请重新建立版本")
                folder = locate(self.root, prev["work"])
                previous_files = prev["frozen"]
                ensure(inventory(folder) == previous_files, "STALE_RESULT", "返工前现场已变化")
                for file in t["outputs"]:
                    rel = "out/" + file
                    if rel in previous_files:
                        carry[rel] = locate(folder, rel)
                for rel in previous_files:
                    if rel.startswith("evidence/"):
                        carry["previous/" + rel] = locate(folder, rel)
                notes = [prev.get("verdict", {}).get("note", ""), feedback]
                feedback = "\n".join(dict.fromkeys(filter(None, notes)))
                errors = prev.get("report", {}).get("errors", [])
                if errors:
                    feedback += "\n上轮检查未通过\n" + "\n".join(errors)
            card = prepare(work, t, a, paths, carry, feedback)
            a["base"] = inventory(work)
            ensure(all(a["base"][k] == h for k, h in bound["hashes"].items()), "INPUT_CHANGED", "复制期间输入变化")
            ensure(all(a["base"][k] == previous_files[k.removeprefix("previous/")] for k in carry),
                   "STALE_RESULT", "交接期间原成果有变化")
            t["attempts"].append(a)
            event(t, "RUNNING" if argv else "HANDOFF")
        if not argv:
            return {"status": "HANDOFF", "attempt": token, "work": str(work),
                    "instruction": f"只在目录「{work}」内工作，读取 TASK.md 并按任务卡交付，"
                                   "不要访问其他目录、联网或提交。完成后简述变更与未完成项。"}
        try:
            session, response = agents.run_acp(argv, work, card, timeout, interactive=interactive)
            return self.collect(name, token, session=session, response=response)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, SimLabError, EOFError, KeyboardInterrupt) as exc:
            with self.edit() as s:
                t = task_of(s, name)
                current(t, token)
                if t["status"] == "RUNNING":
                    event(t, "BLOCKED", str(exc)[:500] or "已中断")
            raise SimLabError("BLOCKED", f"任务 {token} 需要核对现场：{exc}") from exc

    def collect(self, name, attempt, *, stopped=False, session=None, response="", test=None):
        with self.edit() as s:
            t = task_of(s, name)
            a = current(t, attempt)
            valid = t["status"] in {"HANDOFF", "FAILED", "REVIEW", "NEEDS_TEST"}
            if session:
                valid = t["status"] == "RUNNING"
            elif stopped:
                valid |= t["status"] in {"BLOCKED", "RUNNING"}
            ensure(valid, "NOT_COLLECTABLE", "请确认执行已停止且任务尚未签收")
            work = locate(self.root, a["work"])
            if session:
                a.update(session=session, response=response[:1200])
                if t["reply"] and a["kind"] != "supplement" and response:
                    ensure(inventory(work) == a["base"], "REPLY_DIRTY", "回复模式中执行端已改动现场")
                    atomic_write_text(locate(work, "out/" + t["outputs"][0]), response)
            report = inspect_files(work, t, a)
            status = "FAILED" if report["errors"] else "REVIEW"
            payload = [s["id"], name, attempt, a["inputs"], report]
            if test:
                ensure(t.get("test") and external(Path(test)) == Path(t["test"]["path"]),
                       "BAD_TEST", "只运行主控本次明确指定且与建任务时一致的脚本")
            if t.get("test"):
                result = a.get("test_result") if report == a.get("report") else None
                if test and not report["errors"]:
                    _, bound = self.inputs(s, t)
                    ensure(bound == a["inputs"], "INPUT_CHANGED", "输入已改变，不能沿用测试")
                    # 仅执行调用者明确传入的脚本。状态查看、自动收件和签收都不会启动程序。
                    script = external(Path(test))
                    try:
                        proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(script), str(work)],
                                              cwd=script.parent, timeout=60, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        result = proc.returncode
                    except subprocess.TimeoutExpired:
                        result = "timeout"
                    ensure(inspect_files(work, t, a) == report, "STALE_RESULT", "测试期间现场发生变化")
                a["test_result"] = result
                payload.append(result)
                if not report["errors"] and result != 0:
                    status = "NEEDS_TEST" if result is None else "FAILED"
            stamp = sha256_data(payload)
            if stamp != a.get("stamp"):
                a.update(stamp=stamp, report=report)
                event(t, status)
        return self.status(name, detail=False)

    def review(self, name, stamp, decision, note, *, extra=False):
        ensure(decision in {"accept", "rework", "supplement"} and note.strip(),
               "DECISION", "须指定有效裁决并记录依据")
        with self.edit() as s:
            t = task_of(s, name)
            ensure(t["status"] in {"REVIEW", "FAILED"}, "NOT_REVIEWABLE", "当前不可审核")
            a = t["attempts"][-1]
            ensure(stamp == a["stamp"], "STALE_STAMP", "版本不匹配")
            self.verify(s, t, a)
            a["verdict"] = dict(decision=decision, reviewer="codex", note=note, at=utc_now_iso(), stamp=stamp)
            if decision == "accept":
                ensure(t["status"] == "REVIEW" and not a["report"]["errors"]
                       and (not t.get("test") or a.get("test_result") == 0),
                       "FAILED_CHECK", "机械检查失败，不可签收")
                a["delivery"] = f"deliveries/{name}/{a['id']}"
                dest = locate(self.root, a["delivery"])
                source = locate(self.root, a["work"])
                dest.mkdir(parents=True, exist_ok=True)
                # 中断后的重试只补齐缺失的文件，绝不覆盖已有版本。
                existing = inventory(dest)
                copy_files({k: locate(source, "out/" + k) for k in t["outputs"] if k not in existing}, dest)
                self.verify(s, t, a)
                event(t, "ACCEPTED", note)
                self.verify(s, t, a)
            else:
                ensure(decision != "supplement" or t["status"] == "REVIEW",
                       "FIX_FIRST", "产物错误须先返工")
                ensure(decision != "rework" or extra or a["kind"] != "rework",
                       "REPEATED_FAILURE", "再次返工需主控显式选择 --extra")
                a["frozen"] = a["report"]["files"]
                t["next_kind"] = decision
                event(t, "READY", note)
        return self.status(name, detail=False)

    def resume(self, name, attempt=None, note="", *, stopped=False, agent=None, fresh=False, stop=False):
        """不隐式启动新端。先明确旧执行已停，下一次派工再生成独立副本。"""
        ensure(note.strip(), "NOTE", "请记录原因及剩余工作")
        ensure(not (stop and (agent or fresh)), "CONFLICT", "停止与换端、重做需分别执行")
        with self.edit() as s:
            t = task_of(s, name)
            if not t["attempts"]:
                ensure(not attempt and (agent or stop) and not fresh, "NO_ATTEMPT", "未派工时可直接换端或停止")
                if agent:
                    t["agent"] = key(agent)
                    if not agents.command(agent):
                        t["reply"] = False
                event(t, "STOPPED" if stop else "READY", note)
                return {"tasks": [{"id": name, "agent": t["agent"], "status": t["status"]}]}
            a = current(t, attempt)
            if t["status"] in {"BLOCKED", "RUNNING", "HANDOFF"}:
                ensure(stopped, "CONFIRM_STOP", "请核实原端停止后使用 --stopped")
            if t["status"] == "ACCEPTED":
                ensure(fresh, "ACCEPTED", "重做已验收任务需明确 --fresh，旧成果将保留")
            if stop:
                event(t, "STOPPED", note)
            else:
                if fresh:
                    t["next_kind"] = "build"
                else:
                    files = inventory(locate(self.root, a["work"]))
                    if "frozen" in a:
                        ensure(a["frozen"] == files, "STALE_RESULT", "已冻结成果有变化，需明确 --fresh")
                    a["frozen"] = files
                    if t["status"] != "READY":
                        t["next_kind"] = "transfer"
                if agent:
                    t["agent"] = key(agent)
                    if not agents.command(agent):
                        t["reply"] = False
                event(t, "READY", note)
        return self.status(name, detail=False)
