"""本机执行端。仅启动用户选择的客户端，不从任务卡读取命令。"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from simlab.errors import AdapterError, SimLabError, ensure


def command(agent: str) -> list[str] | None:
    """None 表示文件交接。自定义接入只接受主控环境中的绝对路径参数数组。"""
    if agent == "file":
        return None
    var = "AGENTFLOW_ACP_" + agent.upper()
    if var in os.environ:
        argv = json.loads(os.environ[var])
        ensure(isinstance(argv, list) and argv and all(isinstance(x, str) and x for x in argv)
               and Path(argv[0]).is_absolute() and Path(argv[0]).is_file(),
               "BAD_CLIENT", f"{var} 应为以本机可执行文件绝对路径开头的 JSON 数组")
        return argv
    if agent == "workbuddy":
        # 桌面应用、CodeBuddy CLI 与已验证可定向派工的 ACP 服务不可互换。
        return None
    if agent == "codem":
        cli = shutil.which("codem")
        if cli:
            return [cli, "acp"]
        versions = Path.home() / "AppData/Local/Programs/codem/.codem-versions"
        scripts = list(versions.glob("*/resources/CodeMCLI/node_modules/@lark-codem/codem-cli/bin/codem.js"))
        node = shutil.which("node")
        if node and len(scripts) == 1:
            return [node, str(scripts[0]), "acp"]
    raise AdapterError("NO_CLIENT", f"未找到唯一可用的 {agent} 入口，请配置 {var} 或明确选择 file")


def agents() -> dict:
    names = {"codem", "workbuddy", "file"}
    names.update(k.removeprefix("AGENTFLOW_ACP_").lower() for k in os.environ if k.startswith("AGENTFLOW_ACP_"))
    result = {}
    for name in sorted(names):
        try:
            argv = command(name)
            result[name] = {"mode": "acp" if argv else "file", "command": argv[0] if argv else None,
                            "verified": False}
        except (ValueError, SimLabError, OSError) as exc:
            result[name] = {"mode": "unavailable", "error": str(exc)}
    return result


def run_acp(argv: list[str], directory: Path, prompt: str, timeout: int, *,
            interactive: bool = False, on_session=None) -> tuple[str, str]:
    """一次任务一个前台 ACP 会话。只读回最终文本，不落盘协议流、鉴权或推理内容。"""
    ensure(0 < timeout <= 86400, "TIMEOUT", "超时应在 1 到 86400 秒之间")
    deadline = time.monotonic() + timeout
    messages = queue.Queue(maxsize=256)
    closed = threading.Event()
    proc = subprocess.Popen(argv, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def enqueue(item):
        while not closed.is_set():
            try:
                messages.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def read():
        try:
            for line in proc.stdout:
                item = json.loads(line)
                if closed.is_set() or not isinstance(item, dict):
                    break
                enqueue(item)
        except (ValueError, OSError):
            pass
        finally:
            enqueue(None)

    def send(**packet):
        data = json.dumps({"jsonrpc": "2.0", **packet}, ensure_ascii=False)
        proc.stdin.write((data + "\n").encode())
        proc.stdin.flush()

    chunks = []
    session = None
    denied = False

    def call(seq: int, method: str, **params):
        nonlocal denied
        send(id=seq, method=method, params=params)
        while True:
            left = deadline - time.monotonic()
            try:
                msg = messages.get(timeout=max(0, left))
            except queue.Empty as exc:
                raise AdapterError("TIMEOUT", f"{method} 超时，先核对现场再恢复") from exc
            ensure(left > 0, "TIMEOUT", "执行超时")
            ensure(msg is not None, "ACP_EOF", f"{method} 通道中断或输出无效")
            if "method" not in msg:
                ensure(msg.get("id") == seq, "ACP_SEQUENCE", "不匹配的 ACP 响应")
                err = msg.get("error")
                if err:
                    raise AdapterError("ACP_ERROR", f"{method}: {str(err.get('message', '客户端错误'))[:320]}")
                ensure(isinstance(msg.get("result"), dict), "BAD_ACP", "缺少 ACP 响应")
                return msg["result"]
            body = msg.get("params") or {}
            if msg["method"] == "session/update" and session and body.get("sessionId") == session:
                update = body["update"]
                content = update.get("content", {})
                if update.get("sessionUpdate") == "agent_message_chunk" and content.get("type") == "text":
                    chunks.append(content["text"])
            elif "id" in msg:
                if msg["method"] == "session/request_permission" and session and body.get("sessionId") == session:
                    choice = {"outcome": "cancelled"}
                    once = next((x for x in body["options"] if x["kind"] == "allow_once"), None)
                    if once and interactive and sys.stdin.isatty():
                        print(json.dumps(body["toolCall"], ensure_ascii=False), file=sys.stderr)
                        print("仅批准这一次？输入 yes 确认", file=sys.stderr)
                        if input().strip() == "yes":
                            choice = {"outcome": "selected", "optionId": once["optionId"]}
                    denied |= choice["outcome"] == "cancelled"
                    send(id=msg["id"], result={"outcome": choice})
                else:
                    send(id=msg["id"], error={"code": -32601, "message": "Unsupported client method"})

    threading.Thread(target=read, daemon=True).start()
    try:
        caps = call(1, "initialize", protocolVersion=1, clientCapabilities={},
                    clientInfo={"name": "agentflow", "version": "1"})
        ensure(caps.get("protocolVersion") == 1, "ACP_VERSION", "需要 ACP v1")
        session = call(2, "session/new", cwd=str(directory), mcpServers=[]).get("sessionId")
        ensure(isinstance(session, str) and session, "NO_SESSION", "未取得有效会话")
        if on_session:
            on_session(session)
        result = call(3, "session/prompt", sessionId=session, prompt=[{"type": "text", "text": prompt}])
        ensure(not denied, "PERMISSION_REQUIRED", "授权请求未批准，请检查客户端或交互式运行")
        ensure(result.get("stopReason") == "end_turn", "INCOMPLETE", f"执行未完成 {result.get('stopReason')}")
        return session, "".join(chunks).strip()
    finally:
        closed.set()
        try:
            proc.stdin.close()
            proc.wait(timeout=max(0, min(3, deadline - time.monotonic())))
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait()
        proc.stdout.close()
