"""An agent program that speaks ACP, for tests (H421). It has no model: its task is a list of steps, one per line.

``say TEXT``, ``think TEXT``, ``plan A; B``, ``tool KIND TITLE :: PATH``, ``ask KIND TITLE :: COMMAND``, ``write PATH TEXT``,
``read PATH``, ``get URL``, ``env NAME``, ``wait SECONDS``, ``child SECONDS``, ``flood N``, ``exit CODE``, ``raw JSON``,
``client METHOD``, ``stop REASON``. What a step finds out is said, so that the test reads it in the answer.
``ACP_AGENT_MODE`` in its own home folder changes how it greets: old, login, silent, dead.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

SESSION = "sess-1"
asked = 0


def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def update(**fields):
    send({"method": "session/update", "params": {"sessionId": SESSION, "update": fields}})


def said(text):
    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": text})


def ask_host(method, params):
    """A request to the host, answered before anything else is read."""
    global asked
    asked += 1
    send({"id": 1000 + asked, "method": method, "params": params})
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("id") == 1000 + asked and "method" not in message:
            return message
        if message.get("method") == "session/cancel":
            said("cancelled")
            return {"result": {"outcome": {"outcome": "cancelled"}}}
    sys.exit(0)


def step(line):
    verb, _, rest = line.partition(" ")
    title, _, extra = (part.strip() for part in rest.partition("::"))
    if verb == "say":
        said(rest + "\n")
    elif verb == "think":
        update(sessionUpdate="agent_thought_chunk", content={"type": "text", "text": rest})
    elif verb == "plan":
        update(sessionUpdate="plan", entries=[{"content": part.strip(), "priority": "medium", "status": "pending"} for part in rest.split(";")])
    elif verb == "tool":
        kind, _, title = title.partition(" ")
        update(sessionUpdate="tool_call", toolCallId="call-1", title=title, kind=kind, status="pending", locations=[{"path": extra}])
        update(sessionUpdate="tool_call_update", toolCallId="call-1", status="in_progress")
        update(sessionUpdate="tool_call_update", toolCallId="call-1", status="completed")
    elif verb == "ask":
        kind, _, title = title.partition(" ")
        answer = ask_host("session/request_permission", {
            "sessionId": SESSION, "toolCall": {"toolCallId": "call-2", "title": title, "kind": kind, "rawInput": {"command": extra}},
            "options": [{"optionId": "always", "name": "Always", "kind": "allow_always"}, {"optionId": "once", "name": "Yes", "kind": "allow_once"},
                        {"optionId": "no", "name": "No", "kind": "reject_once"}]})
        said(f"permission {json.dumps(answer['result']['outcome'], sort_keys=True)}\n")
    elif verb == "client":
        said(f"client {json.dumps(ask_host(rest, {'sessionId': SESSION, 'path': '/etc/hostname'}).get('error', {}).get('code'))}\n")
    elif verb == "write":
        path, _, text = rest.partition(" ")
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text + "\n", encoding="utf-8")
            said(f"wrote {path}\n")
        except OSError as exc:
            said(f"could not write {path}: {type(exc).__name__}\n")
    elif verb == "read":
        try:
            said(f"read {rest}: {Path(rest).read_text(encoding='utf-8')[:200]}\n" if Path(rest).is_file() else f"list {rest}: {sorted(os.listdir(rest))[:20]}\n")
        except OSError as exc:
            said(f"cannot read {rest}: {type(exc).__name__}\n")
    elif verb == "get":
        try:
            said(f"got {urllib.request.urlopen(rest, timeout=10).read(200).decode()}\n")
        except Exception as exc:
            body = exc.read(300).decode() if hasattr(exc, "read") else ""
            said(f"no {rest}: {type(exc).__name__} {getattr(exc, 'code', '')} {body}\n")
    elif verb == "env":
        said(f"{rest}={os.environ.get(rest)!r}\n")
    elif verb == "names":
        said(f"names {' '.join(sorted(os.environ))}\n")
    elif verb == "wait":
        time.sleep(float(rest))
    elif verb == "child":
        subprocess.Popen(["sleep", rest])
        said("child started\n")
    elif verb == "flood":
        for number in range(int(rest)):
            update(sessionUpdate="tool_call", toolCallId=f"many-{number}", title=f"look {number}", kind="read", status="completed")
    elif verb == "usage":
        update(sessionUpdate="usage_update", used=1200, size=200000, cost={"amount": 0.25, "currency": "USD"})
    elif verb == "exit":
        print("boom: the key sk-ant-api03-" + "A" * 40 + " was refused", file=sys.stderr, flush=True)
        os._exit(int(rest))
    elif verb == "raw":
        sys.stdout.write(rest + "\n")
        sys.stdout.flush()
    elif verb == "stop":
        return rest
    else:
        said(f"unknown step {line}\n")
    return None


def main():
    mode = Path.home() / "ACP_AGENT_MODE"
    mode = mode.read_text(encoding="utf-8").strip() if mode.is_file() else ""
    if mode == "dead":
        print("cannot find my settings", file=sys.stderr)
        return 3
    for line in sys.stdin:
        message = json.loads(line)
        ident, method, params = message.get("id"), message.get("method"), message.get("params") or {}
        if mode == "silent":
            continue
        if method == "initialize":
            Path.home().joinpath("hello.json").write_text(json.dumps(params), encoding="utf-8")
            send({"id": ident, "result": {"protocolVersion": 99 if mode == "old" else 1, "agentCapabilities": {"loadSession": False},
                                          "agentInfo": {"name": "probe", "title": "Probe agent", "version": "0.1"}}})
        elif method == "session/new":
            if mode == "login":
                send({"id": ident, "error": {"code": -32000, "message": "Authentication required"}})
                continue
            Path.home().joinpath("session.json").write_text(json.dumps(params), encoding="utf-8")
            send({"id": ident, "result": {"sessionId": SESSION}})
        elif method == "session/prompt":
            stop = None
            for one in params["prompt"][0]["text"].splitlines():
                stop = step(one.strip()) if one.strip() else stop
                if stop:
                    break
            send({"id": ident, "result": {"stopReason": stop or "end_turn"}})
        elif ident is not None:
            send({"id": ident, "error": {"code": -32601, "message": "unknown"}})
    Path.home().joinpath("ended").write_text("its input ended", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
