"""`nerva outside`: coding agents that are not Nerva's (Codex, Claude Code, Gemini CLI, OpenCode, ...), given a task on a copy
of the project (H421).

The owner's routes of ``agents/core/routers/outside_agents.py``, the same as the Outside agents panel. ``run`` is the owner's own
word, so it needs no card. ``login`` starts the program's own sign-in in this terminal, in the home folder that the runs use; it is
an ordinary program then, neither shut in nor watched, and only works on the computer the hub is on.
"""
from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - the owner's own command, no shell
import time
from pathlib import Path
from urllib.parse import quote

BASE = "/api/outside-agents"
EVERY_S = 2.0
#: What a sign-in may need of this terminal: its look, a browser to open, and the way out.
_TERMINAL = ("TERM", "COLORTERM", "LANG", "LC_ALL", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
             "BROWSER", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")


def register_parser(verbs):
    parser = verbs.add_parser("outside", help="coding agents that are not Nerva's: add one, give it a task on a copy of the project (admin)")
    ops = parser.add_subparsers(dest="action")
    ops.add_parser("list", help="the agents you added and their last runs").add_argument("--json", action="store_true")
    add = ops.add_parser("add", help="add or change an agent: the command that starts it in ACP mode, after --")
    add.add_argument("name")
    add.add_argument("--host", action="append", required=True, dest="hosts", metavar="HOST", help="a host it may reach; no other is (again for each)")
    add.add_argument("--show", action="append", default=[], dest="folders", metavar="FOLDER", help="a folder outside the project that it may read")
    add.add_argument("program", nargs="+", metavar="COMMAND")
    login = ops.add_parser("login", help="sign the agent in, with its own login command after --")
    login.add_argument("name")
    login.add_argument("program", nargs="+", metavar="COMMAND")
    run = ops.add_parser("run", help="give it a task now")
    run.add_argument("name")
    run.add_argument("text", nargs="+")
    run.add_argument("--wait", type=float, default=0.0, metavar="SECONDS", help="wait this long for the end and print the answer")
    show = ops.add_parser("show", help="one run with its whole answer")
    show.add_argument("run_id")
    show.add_argument("--events", action="store_true", help="what it did: its plan, its tools and its questions")
    ops.add_parser("stop", help="end a run now").add_argument("run_id")
    remove = ops.add_parser("remove", help="take an agent off the list")
    remove.add_argument("name")
    remove.add_argument("--forget", action="store_true", help="delete its folder with its sign-in too")
    return parser


def _line(text: object) -> str:
    from .sync_cmd import _line as plain

    return plain(text)


def _made(run: dict) -> str:
    if not run.get("files_total"):
        return "no changes"
    return f"{run['files_total']} changed file{'s' if run['files_total'] != 1 else ''} on {_line(run.get('branch'))}"


def _list(ctx, found: dict) -> int:
    if found["problem"]:
        ctx.err.write(f"none can run here: {_line(found['problem'])}\n")
    if not found["agents"]:
        ctx.say("no outside agent yet; add one with `nerva outside add <name> --host <host> -- <command>`")
    for row in found["agents"]:
        ctx.say(f"{_line(row['name'])}  {_line(' '.join(row['command']))}")
        ctx.say(f"    reaches {_line(', '.join(row['hosts']))}")
    for run in found["runs"]:
        ctx.say(f"{_line(run['id'])}  {_line(run['agent'])}  {_line(run['status'])}  {_made(run)}  {_line(run['task'])[:80]}")
        if run["why"]:
            ctx.say(f"    {_line(run['why'])[:300]}")
    return 0


def _show(ctx, run: dict) -> int:
    from .sync_cmd import _visible

    if run["status"] in ("running", "stopping"):
        ctx.say(f"{_line(run['id'])}  {_line(run['agent'])}  {_line(run['status'])}")
        ctx.err.write(f"`nerva outside show {_line(run['id'])}` shows the answer when it is there\n")
        return 0
    if run["answer"]:
        ctx.say("\n".join(_visible(piece) for piece in str(run["answer"]).splitlines()))
    if run["files_total"]:
        ctx.err.write(f"{_made(run)}; read them with `git diff HEAD...{_line(run['branch'])}` before you merge\n")
    refused = (run.get("about") or {}).get("network_refused") or []
    if refused:
        ctx.err.write(f"it asked for hosts it may not reach: {_line(', '.join(refused))}\n")
    if run["status"] != "done":
        ctx.err.write(f"{_line(run['agent'])} did not finish: {_line(run['why'] or run['status'])}\n")
        return 1
    return 0


def _events(ctx, rows: list[dict]) -> int:
    """What it did, in order; a tool with the last thing known of it."""
    ends = {"tool_result": "done", "tool_failed": "failed"}
    last = {row["call_id"]: row for row in rows if row.get("type") == "tool" and row.get("call_id")}
    for row in rows:
        kind = row.get("type")
        if kind == "tool" and last.get(row.get("call_id")) is row:
            where = f"  ({_line(', '.join(row.get('places') or []))})" if row.get("places") else ""
            ctx.say(f"{_line(row.get('tool')):8s}  {_line(row.get('title')) or 'no title'}{where}  {ends.get(str(row.get('event')), 'not finished')}")
        elif kind == "plan":
            for step in row.get("steps") or []:
                ctx.say(f"plan      {_line(step.get('text'))}  {_line(step.get('status'))}")
        elif kind == "permission":
            what = "  ".join(filter(None, (_line(row.get("title")), _line(row.get("command")))))
            ctx.say(f"asked     {what or _line(row.get('tool'))}  {'allowed' if row.get('answer') == 'allow' else 'refused'}")
        elif kind == "usage":
            cost = f", {row['cost_usd']} USD by its own count" if row.get("cost_usd") is not None else ""
            ctx.say(f"used      {row.get('used')} of {row.get('window')} tokens of its context{cost}")
        elif kind == "steer":
            ctx.say(f"told      {_line(row.get('text'))}")
        elif kind == "truncated":
            ctx.say("more was not written down")
    return 0


def _login(ctx, client, ns) -> int:
    from agents.core.codeintel.lsp import confine

    row = next((row for row in client.get(BASE)["agents"] if row["name"] == ns.name), None)
    if row is None:
        ctx.err.write(f"there is no outside agent {ns.name}\n")
        return 1
    home, found = Path(row["home"]), shutil.which(ns.program[0])
    if not home.parent.parent.is_dir():
        ctx.err.write("sign it in on the computer that the hub runs on: its folder is there\n")
        return 1
    if found is None:
        ctx.err.write(f"there is no program {ns.program[0]} on this computer\n")
        return 1
    env = confine.child_env(home, source=ctx.environ, offline=False)
    env.update({name: ctx.environ[name] for name in _TERMINAL if name in ctx.environ})
    ctx.err.write(f"starting {ns.program[0]} with the home folder {env['HOME']}\n")
    ctx.out.flush()
    return subprocess.call([found, *ns.program[1:]], env=env, cwd=env["HOME"])  # nosec B603


def run(ns, ctx) -> int:
    action = getattr(ns, "action", None) or "list"
    client = ctx.client()
    if action == "list":
        found = client.get(BASE)
        if not getattr(ns, "json", False):
            return _list(ctx, found)
        ctx.dump(found)
        return 0
    if action == "show" and ns.events:
        rows, after = [], 0
        while page := client.get(f"/api/subagents/{quote(ns.run_id, safe='')}/transcript?after={after}&limit=1000")["events"]:
            rows += page
            after = page[-1]["seq"]
        return _events(ctx, rows)
    if action == "show":
        return _show(ctx, client.get(f"{BASE}/runs/{quote(ns.run_id, safe='')}"))
    if action == "stop":
        ctx.dump(client.request("POST", f"/api/subagents/{quote(ns.run_id, safe='')}/stop", {}))
        return 0
    if action == "login":
        return _login(ctx, client, ns)
    path = f"{BASE}/{quote(ns.name, safe='')}"
    if action == "add":
        command = [os.path.abspath(ns.program[0]) if os.path.exists(ns.program[0]) else ns.program[0], *ns.program[1:]]
        ctx.dump(client.request("PUT", path, {"command": command, "hosts": ns.hosts, "folders": [str(Path(item).expanduser().absolute()) for item in ns.folders]}))
        ctx.err.write(f"if it asks for a sign-in: nerva outside login {_line(ns.name)} -- <its login command>\n")
        return 0
    if action == "remove":
        ctx.dump(client.request("DELETE", path + ("?forget=true" if ns.forget else "")))
        return 0
    began = client.request("POST", f"{path}/run", {"task": " ".join(ns.text)})
    until = time.monotonic() + max(0.0, ns.wait)
    while (found := client.get(f"{BASE}/runs/{quote(began['id'], safe='')}"))["status"] in ("running", "stopping") and time.monotonic() < until:
        time.sleep(EVERY_S)
    return _show(ctx, found)


__all__ = ["register_parser", "run"]
