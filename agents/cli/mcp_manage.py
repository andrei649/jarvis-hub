"""``nerva mcp`` — the owner's MCP servers from the terminal (H029), over the routes the
desktop panel uses (``/api/admin/mcp``).

A failure is printed under its class: ``auth`` (sign in or type the key again),
``configuration`` (the address, the command or a setting is wrong), ``outage`` (the settings
may be right; the server does not answer), ``incompatible`` or ``stopped``, with what to do.
The exit code is 0 only when the server connected, or the change was made.

A secret is never an argument, which the shell's history and the process list would keep: it
is read from the terminal without echo, or one line each from standard input.
"""
from __future__ import annotations

import argparse
import getpass
import json
from datetime import datetime
from urllib.parse import quote

BASE = "/api/admin/mcp"
#: A test or a connect may wait for the server's own connect timeout (at most 600 s).
WAIT = 660.0
ACTIONS = frozenset({"list", "add", "choose", "test", "edit", "connect", "disconnect", "refresh", "tools", "logs",
                     "revoke", "remove", "logout", "inbound", "identity"})
#: What the switch means for the owner, said when it is turned on.
ASKS = ("each call of a tool that can make changes now needs Allow once or Allow session on the MCP page, "
        "given before you accept its approval card (at read-only trust such calls are refused anyway)")
_ALIASES = {"ls": "list", "configure": "edit", "reconnect": "connect", "rm": "remove"}


def register_actions(actions) -> None:
    def verb(name, text, aliases=(), server=True):
        parser = actions.add_parser(name, help=text, aliases=list(aliases))
        parser.set_defaults(mcp_action=name)
        if server:
            parser.add_argument("server", help="the server's name on the hub")
        parser.add_argument("--json", action="store_true")
        return parser

    verb("list", "list your MCP servers and what keeps each one down", ("ls",), server=False)
    identity = verb("identity", "print the document that says who this hub is to a server's sign-in, for you to publish",
                    server=False)
    identity.add_argument("--url", default="", help="the https address where you will publish it (default: mcp.client_metadata_url)")
    identity.add_argument("--hub-url", default="", help="the address your browser opens the hub at, when a sign-in may return there")
    from .mcp_catalog import choice_flags

    add = verb("add", "look at a server (--url or --command), choose its tools, then save it")
    _settings(add)
    add.add_argument("--tools", default=None, metavar="A,B", help="the tools to take, by name, without asking")
    add.add_argument("--yes", action="store_true", help="take the suggested tools without asking")
    add.add_argument("--unchecked", action="store_true",
                     help="save it without starting it or seeing its tools (a server that is not running yet)")
    choose = verb("choose", "list every tool an installed server offers and choose again")
    choice_flags(choose)
    choose.add_argument("--yes", action="store_true", help="keep the present choice without asking")
    edit = verb("edit", "change a server; only the options you give change", ("configure",))
    _settings(edit)
    edit.add_argument("--remove-secret", action="append", default=[], metavar="NAME", help="delete a stored secret")
    edit.add_argument("--keep-secrets", action="store_true",
                      help="give the stored secrets to the new address or command (never a sign-in)")
    verb("test", "test the connection and list the tools; changes nothing")
    verb("connect", "connect, or connect again", ("reconnect",))
    verb("disconnect", "disconnect; the server stays configured")
    verb("refresh", "read the server's tool list again")
    verb("tools", "list the tools a connected server offers")
    verb("logs", "show recent failures and a local server's own error output, secrets masked")
    revoke = verb("revoke", "disconnect and end every grant: consents, approvals waiting to run, guests' use")
    revoke.add_argument("--credentials", action="store_true", help="also delete its stored secrets and sign out")
    verb("remove", "remove a server, its secrets and its sign-in", ("rm",))
    verb("logout", "sign out of an OAuth server and delete its tokens")
    from .mcp_inbound import register

    register(verb("inbound", "let other programs ask Nerva over MCP: on, off, a token for each", server=False))


def _settings(parser) -> None:
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--url", help="a remote server's address (Streamable HTTP)")
    where.add_argument("--command", help="a local server's command line")
    parser.add_argument("--trust", choices=("read-only", "full"))
    parser.add_argument("--ask-before-changes", action=argparse.BooleanOptionalAction, default=None,
                        help="ask before each tool that can make changes: such a call also needs Allow once "
                             "or Allow session on the MCP page (off unless you turn it on)")
    parser.add_argument("--auth", choices=("none", "oauth", "api_key"), help="how a remote server signs you in")
    parser.add_argument("--key-header", metavar="HEADER",
                        help="the header the key travels in (default Authorization: Bearer)")
    parser.add_argument("--secret", action="append", default=[], metavar="NAME",
                        help="ask for this secret's value (API_KEY for a remote server)")
    parser.add_argument("--allow", action="append", metavar="PATTERN", help="offer only tools that match")
    parser.add_argument("--deny", action="append", metavar="PATTERN", help="hide tools that match")
    parser.add_argument("--timeout", type=float, metavar="SECONDS")
    parser.add_argument("--connect-timeout", type=float, metavar="SECONDS")
    parser.add_argument("--test", action="store_true", help="test first; save only if it connects")


def _clean(text, limit: int = 300) -> str:
    from .mcp_catalog import _clean as clean

    return clean(text, limit)


def _path(name: str, tail: str = "") -> str:
    return f"{BASE}/{quote(name, safe='')}{tail}"


def _body(ns, ctx) -> dict:
    body: dict = {}
    if ns.url:
        body.update(transport="streamable-http", url=ns.url)
    if ns.command:
        body.update(transport="stdio", command=ns.command)
    for option, field in (("trust", "trust"), ("ask_before_changes", "require_tool_consent"),
                          ("auth", "auth"), ("key_header", "key_header"),
                          ("allow", "tools_allow"), ("deny", "tools_deny"), ("timeout", "timeout"),
                          ("connect_timeout", "connect_timeout")):
        value = getattr(ns, option)
        if value is not None:
            body[field] = value
    secrets: dict = dict.fromkeys(getattr(ns, "remove_secret", []))
    for name in dict.fromkeys(ns.secret):
        if "=" in name:
            raise argparse.ArgumentTypeError("--secret takes a name only; its value is asked for, never typed here")
        secrets[name] = _read_secret(ctx, name)
    if secrets:
        body["secrets"] = secrets
    if getattr(ns, "keep_secrets", False):
        body["keep_secrets"] = True
    return body


def _read_secret(ctx, name: str) -> str:
    prompt = f"{_clean(name, 64)}: "
    if ctx.secret_reader is not None:
        value = ctx.secret_reader(prompt)
    elif getattr(ctx.inp, "isatty", lambda: False)():
        value = getpass.getpass(prompt)
    else:
        value = ctx.inp.readline().rstrip("\r\n")
    if not value:
        raise argparse.ArgumentTypeError(f"no value was given for {_clean(name, 64)}")
    return value


def in_its_words(call):
    """*call*, with a refusal in the hub's sentence, not its code: it says what to do."""
    from .client import HubError

    try:
        return call()
    except HubError as exc:
        if not exc.message:
            raise
        raise HubError(exc.status, _clean(exc.message, 900)) from None


def show_failure(out, failure, output=()) -> None:
    """One failure: its class first, then what happened, what to do and the exact reason."""
    if not isinstance(failure, dict):
        out.write("  failed; the hub gave no reason\n")
        return
    out.write(f"  {_clean(failure.get('class'), 20)}: {_clean(failure.get('message'), 900)}\n")
    out.write(f"  to do: {_clean(failure.get('fix'))}\n")
    detail = failure.get("detail") or failure.get("reason")
    out.write(f"  reason: {_clean(detail, 200)}\n")
    for line in output or ():
        out.write(f"  | {_clean(line)}\n")


def _tool_lines(ctx, tools) -> None:
    for tool in tools or []:
        marks = ["read-only" if tool.get("read_only") else "may make changes"]
        if tool.get("offered") is False or tool.get("quarantined"):
            marks.append("not offered")
        ctx.say(f"  {_clean(tool.get('name'), 60):<30} {', '.join(marks)}")
        if tool.get("description"):
            ctx.say(f"      {_clean(tool.get('description'), 110)}")


def _probed(ctx, reply) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    if reply.get("ok"):
        ctx.say(f"connected in {reply.get('connect_ms')} ms, MCP {_clean(reply.get('protocol_version'), 20)}, "
                f"{reply.get('tools_count')} tools; nothing was saved or called")
        _tool_lines(ctx, reply.get("tools"))
        return EXIT_OK
    ctx.err.write(f"'{_clean(reply.get('server'), 64)}' did not connect\n")
    show_failure(ctx.err, reply.get("failure"), reply.get("output"))
    return EXIT_FAILED


def run(ns, ctx) -> int:
    from .nerva import EXIT_FAILED

    if ns.mcp_action == "inbound":
        from . import mcp_inbound

        return in_its_words(lambda: mcp_inbound.run(ns, ctx))
    action = _ALIASES.get(ns.mcp_action, ns.mcp_action)
    reply = in_its_words(lambda: _DO[action](ns, ctx))
    if isinstance(reply, int):
        return reply
    if not isinstance(reply, dict):
        ctx.err.write("unexpected reply from the hub\n")
        return EXIT_FAILED
    if getattr(ns, "json", False):
        ctx.dump(reply)
        return _code(reply)
    return _SHOW.get(action, _show_message)(ns, ctx, reply)


def _code(reply: dict) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    return EXIT_FAILED if reply.get("ok") is False or reply.get("connected") is False else EXIT_OK


def _ask(ctx, method: str, path: str, body=None):
    if method == "GET":
        return ctx.client().get(path)
    return ctx.client().request(method, path, body, timeout=WAIT)


def _add(ns, ctx):
    if not (ns.url or ns.command):
        raise argparse.ArgumentTypeError("give the server's --url, or its --command")
    body = {"name": ns.server, **_body(ns, ctx)}
    if "secrets" in body and ns.url and "auth" not in body:
        body["auth"] = "api_key"
    if ns.test and ns.unchecked:                 # without --unchecked, choosing the tools is the test
        tested = _ask(ctx, "POST", BASE + "/probe", body)
        if not (isinstance(tested, dict) and tested.get("ok")):
            return _not_saved(ns, ctx, tested)
    if ns.unchecked:
        return _ask(ctx, "POST", BASE, {**body, "unchecked": True})
    from .mcp_catalog import REVIEWS, choose_tools
    from .nerva import EXIT_OK

    code = choose_tools(ns, ctx, ctx.client(), REVIEWS, body)
    if code == EXIT_OK and ns.ask_before_changes and not ns.json:
        ctx.say(ASKS)
    return code


def _choose(ns, ctx):
    from .mcp_catalog import choose_tools

    return choose_tools(ns, ctx, ctx.client(), _path(ns.server, "/review"), {})


def _edit(ns, ctx):
    body = _body(ns, ctx)
    if not body:
        raise argparse.ArgumentTypeError("nothing to change: give at least one option")
    if ns.test:
        tested = _ask(ctx, "POST", _path(ns.server, "/probe"), body)
        if not (isinstance(tested, dict) and tested.get("ok")):
            return _not_saved(ns, ctx, tested)
    return _ask(ctx, "PATCH", _path(ns.server), body)


def _not_saved(ns, ctx, tested):
    from .nerva import EXIT_FAILED

    if ns.json:
        ctx.dump(tested)
        return EXIT_FAILED
    if isinstance(tested, dict):
        _probed(ctx, tested)
    ctx.err.write("nothing was saved\n")
    return EXIT_FAILED


def _one(ns, ctx):
    reply = ctx.client().get(BASE)
    rows = reply.get("servers") if isinstance(reply, dict) else None
    for row in rows or []:
        if row.get("name") == ns.server:
            return row
    from .client import HubError

    raise HubError(404, f"MCP server '{_clean(ns.server, 64)}' not found")


def _identity(ns, ctx) -> int:
    """The document of :func:`oauth_client.client_document`, ready to publish. The hub is not asked: it is made of
    addresses, and nothing in it is a secret."""
    from agents.core.mcp.oauth_client import client_document, document_problem, document_url

    from .nerva import EXIT_OK, EXIT_USAGE

    url = ns.url.strip() or document_url()
    if problem := document_problem(url):
        ctx.err.write(f"--url: {problem}\n")
        return EXIT_USAGE
    ctx.out.write(json.dumps(client_document(url, ns.hub_url.strip() or None), indent=2) + "\n")
    ctx.err.write(f"Publish this at {url}, then: nerva config set mcp.client_metadata_url {url}\n")
    return EXIT_OK


_DO = {
    "identity": _identity,
    "list": lambda ns, ctx: _ask(ctx, "GET", BASE),
    "add": _add,
    "choose": _choose,
    "edit": _edit,
    "test": lambda ns, ctx: _ask(ctx, "POST", _path(ns.server, "/probe"), {}),
    "connect": lambda ns, ctx: _ask(ctx, "POST", _path(ns.server, "/connect"), {}),
    "disconnect": lambda ns, ctx: _ask(ctx, "POST", _path(ns.server, "/disconnect"), {}),
    "refresh": lambda ns, ctx: _ask(ctx, "POST", _path(ns.server, "/refresh"), {}),
    "tools": _one,
    "logs": lambda ns, ctx: _ask(ctx, "GET", _path(ns.server, "/log")),
    "revoke": lambda ns, ctx: _ask(ctx, "POST", _path(ns.server, "/revoke"), {"credentials": ns.credentials}),
    "remove": lambda ns, ctx: _ask(ctx, "DELETE", _path(ns.server)),
    "logout": lambda ns, ctx: _ask(ctx, "DELETE", _path(ns.server, "/oauth")),
}


def _show_message(ns, ctx, reply) -> int:
    done = _code(reply)
    out = ctx.err if done else ctx.out
    said = {"disconnect": "disconnected", "logout": "signed out; its tokens are deleted"}.get(ns.mcp_action, "done")
    out.write(_clean(reply.get("message") or reply.get("error") or f"'{ns.server}': {said}", 900) + "\n")
    if done and reply.get("failure"):
        show_failure(out, reply["failure"])
    if not done and getattr(ns, "ask_before_changes", None):
        ctx.say(ASKS)
    return done


def _show_connect(ns, ctx, reply) -> int:
    if not _code(reply):
        ctx.say(f"'{_clean(ns.server, 64)}' connected, {reply.get('tools_count', 0)} tools")
        return 0
    ctx.err.write(f"'{_clean(ns.server, 64)}' did not connect\n")
    show_failure(ctx.err, reply.get("failure"))
    return _code(reply)


def _show_refresh(ns, ctx, reply) -> int:
    if _code(reply):
        ctx.err.write(f"the tools of '{_clean(ns.server, 64)}' were not read\n")
        show_failure(ctx.err, reply.get("failure"))
        return _code(reply)
    ctx.say(f"'{_clean(ns.server, 64)}': {reply.get('tools_count')} tools, {reply.get('unchanged')} unchanged")
    for what in ("added", "removed", "changed"):
        for name in reply.get(what) or []:
            ctx.say(f"  {what} {_clean(name, 80)}")
    return 0


def _show_list(ns, ctx, reply) -> int:
    rows = reply.get("servers") or []
    if not rows:
        ctx.say("no MCP servers; add one with `nerva mcp add` or `nerva mcp install`")
    for row in rows:
        health = row.get("health") or {}
        failure = row.get("failure") or {}
        # H556 — down on purpose, with its tools offered: the next use starts it.
        waits = (health.get("state") in ("lazy", "recycled")
                 and ((row.get("tool_list") or {}).get("expires_in_s") or 0) > 0)
        state = ("connected" if row.get("connected") or health.get("connected")
                 else "starts at its next use" if waits
                 else f"failed: {_clean(failure.get('class'), 20)}" if failure
                 else "imported, waits for you" if row.get("imported") else "not connected")
        ctx.say(f"{_clean(row.get('name'), 40):<20} {state:<24} {_clean(row.get('trust'), 10):<10} "
                f"{_clean(row.get('url') or row.get('command'), 90)}")
        if row.get("require_tool_consent") is True:
            ctx.say("    asks before each tool that can make changes")
        if failure:
            ctx.say(f"    {_clean(failure.get('message'))} {_clean(failure.get('fix'))}")
    return 0


def _show_tools(ns, ctx, reply) -> int:
    tools = reply.get("tools") or []
    if not tools:
        ctx.say(f"no tools listed; connect it first with `nerva mcp connect {_clean(ns.server, 64)}`")
    _tool_lines(ctx, tools)
    return 0


def _show_logs(ns, ctx, reply) -> int:
    ctx.say(f"'{_clean(ns.server, 64)}': {_clean(reply.get('state'), 30)}")
    if reply.get("failure"):
        show_failure(ctx.out, reply["failure"])
    for row in reply.get("events") or []:
        at = datetime.fromtimestamp(float(row.get("at") or 0)).strftime("%Y-%m-%d %H:%M:%S")
        why = row.get("failure") or {}
        times = f" x{row['count']}" if (row.get("count") or 1) > 1 else ""
        ctx.say(f"{at} {_clean(row.get('event'), 20)}{times}"
                + (f" {_clean(why.get('class'), 20)}: {_clean(why.get('message'), 160)} "
                   f"({_clean(why.get('detail') or why.get('reason'), 80)})" if why else ""))
    if reply.get("output"):
        ctx.say("its error output (secrets masked):")
        for line in reply["output"]:
            ctx.say(f"  | {_clean(line)}")
    return 0


_SHOW = {"list": _show_list, "connect": _show_connect, "refresh": _show_refresh, "tools": _show_tools,
         "logs": _show_logs, "test": lambda ns, ctx, reply: _probed(ctx, reply)}
