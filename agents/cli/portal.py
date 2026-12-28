"""``nerva portal``: use your Nous Portal account as a chat model, step by step (H385), send web search
and page reading through its tool gateway, and lend its model to programs on this computer (H041).

The owner's routes of ``agents/core/routers/nous_portal.py``, the same as the Nous Portal line of
Console > Start > Integrations. Without a verb it says where you are and what comes next. ``setup``
walks through all steps; it can be stopped anywhere and goes on from there next time. The sign-in
stays on the hub: nothing here prints or stores it.
"""
from __future__ import annotations

import argparse
import time

from . import owner_time

BASE = "/api/admin/nous-portal"
_NEXT = {
    "allow": "read what it means with `nerva portal terms`, then `nerva portal allow`",
    "sign_in": "`nerva portal login`",
    "model": "`nerva portal models`, then `nerva portal model NAME`",
    "try": "`nerva portal try` sends one short test message",
    "use": "",
}


def register_parser(verbs):
    parser = verbs.add_parser("portal", help="use your Nous Portal account: allow, sign in, choose a chat model, try, "
                                             "its web tools, a proxy for your programs, what used it, withdraw (admin)")
    ops = parser.add_subparsers(dest="action")
    for name, text in (("status", "where you are, and where the account is used"),
                       ("info", "the same, and who does each tool and whether programs can use the account"),
                       ("models", "the account's chat models with their size and list price (asks the portal)"),
                       ("try", "send one short test message and say what it cost")):
        ops.add_parser(name, help=text).add_argument("--json", action="store_true")
    ops.add_parser("terms", help="what the portal gets, what it costs and how to stop")
    allow = ops.add_parser("allow", help="show that text and agree to it; nothing is sent before you do")
    allow.add_argument("--revision", default="", metavar="ID", help="agree without a question to the text with this ID, "
                                                                    "which `nerva portal terms` prints")
    ops.add_parser("login", help="sign in with a code in your own browser")
    model = ops.add_parser("model", help="set the account up for one of its models")
    model.add_argument("name")
    model.add_argument("--confirm-expensive", action="store_true", help="agree to a high or unknown price")
    fallback = ops.add_parser("fallback", help="also ask it when the model that should answer fails")
    fallback.add_argument("state", choices=("on", "off"))
    usage = ops.add_parser("usage", help="what used the account, and for what: conversation, agent, purpose, tokens, cost")
    usage.add_argument("--days", type=int, default=30)
    usage.add_argument("--before", default="", metavar="ID", help="go on with the requests older than this one; each list "
                                                                  "that leaves some out ends with the command for them")
    usage.add_argument("--json", action="store_true")
    ops.add_parser("setup", help="all steps, one after the other")
    page = ops.add_parser("open", help="open the page of your subscription in your browser")
    page.add_argument("--print", action="store_true", dest="only_print", help="only print its address")
    tools = ops.add_parser("tools", help="the portal's hosted tools and who does each now; send one through it, or stop")
    tools.add_argument("state", nargs="?", choices=("on", "off"))
    tools.add_argument("tool", nargs="?", choices=("web_search", "web_extract"))
    proxy = ops.add_parser("proxy", help="let programs on this computer ask the account's model; on, off, or how it stands")
    proxy.add_argument("state", nargs="?", choices=("on", "off"))
    for part in (tools, proxy):
        part.add_argument("--revision", default="", metavar="ID", help="agree without a question to the text with this ID, "
                                                                       "which `on` shows")
        part.add_argument("--json", action="store_true")
    withdraw = ops.add_parser("withdraw", help="end it: delete the sign-in, ask the portal to end it, take it out everywhere")
    withdraw.add_argument("--yes", action="store_true")
    return parser


def _line(text: object) -> str:
    from .sync_cmd import _line as plain

    return plain(text)


def _usd(amount: object) -> str:
    return "price unknown" if amount is None else f"${float(amount):,.6f}"


def _price(row: dict) -> str:
    if row.get("input") is None:
        return "no price in the portal's list"
    if not (row["input"] or row["output"]):
        return "free"
    cached = f", ${row['cached']:g} for repeated input" if row.get("cached") is not None else ""
    return f"${row['input']:g} in, ${row['output']:g} out per million tokens{cached}"


def _size(row: dict) -> str:
    return f"reads {row['context']:,} tokens" if row.get("context") else "size unknown"


def _places(places: dict) -> list[str]:
    said = []
    for key, one, many in (("conversations", "conversation", "conversations"), ("next_messages", "next message", "next messages"),
                           ("channels", "channel or chat", "channels or chats"), ("agents", "agent", "agents")):
        if rows := places.get(key):
            names = f" ({', '.join(_line(name) for name in rows[:8])})" if key in ("channels", "agents") else ""
            said.append(f"{len(rows)} {one if len(rows) == 1 else many}{names}")
    if places.get("fallback"):
        said.append("the fallback list")
    if places.get("pictures"):
        said.append("pictures (JARVIS_ROLE_VISION_PROVIDER)")
    said += places.get("tools") or []
    if places.get("proxy"):
        said.append("programs on this computer")
    return said


def _show(ctx, found: dict) -> None:
    model = found.get("model")
    ctx.say("Nous Portal for chat")
    ctx.say(f"  allowed:   {'yes' if found['allowed'] else 'no; the text has changed since you agreed' if found['terms_changed'] else 'no'}")
    ctx.say("  sign-in:   " + {"ok": "signed in", "none": "not signed in", "ended": "ended; sign in again"}[found["sign_in"]])
    ctx.say(f"  model:     {_line(model['id'])} · {_size(model)} · {_price(model)}" if model else "  model:     none")
    if tried := found.get("tried"):
        ctx.say(f"  tested:    answered, {_usd(tried.get('cost_usd'))}")
    ctx.say(f"  used in:   {', '.join(_places(found['places'])) or 'nothing yet'}")
    renewal = found.get("renewal") or {}
    if renewal.get("failures"):
        ctx.say(f"  renewal:   the portal could not be reached {renewal['failures']} time(s); "
                + ("no more tries until its next use" if renewal["stopped"] else "Nerva tries again by itself"))
    if found["held"]:
        ctx.say(f"  not used now: {found['held']}")
    elif found["blocked"]:
        ctx.say(f"  not used now: {_line(found['blocked'])}")
    if not found["client_id"] and found["step"] in ("allow", "sign_in"):
        ctx.say("  first:     enter the app's client id on the Nous line of Console > Start > Integrations")
    if following := _NEXT[found["step"]]:
        ctx.say(f"  next:      {following}")
    else:
        ctx.say(f"  use it:    {_line(found['choose_with'])} in a conversation (--once for one message), or "
                "`nerva portal fallback on`")


def _show_tools(ctx, found: dict) -> None:
    ctx.say("Tools the portal can do")
    for row in found["tools"]:
        who = {"portal": "through Nous Portal", "direct": f"not through the portal; done by {_line(row['uses'])}",
               "not_offered": f"Nerva does not send it there; it uses {_line(row['uses'])}"}[row["state"]]
        calls = f"; {row['calls']:,} request(s) so far" if row.get("calls") else ""
        ctx.say(f"  {row['title'] + (' (' + row['id'] + ')' if row['offered'] else ''):<28} {who}{calls}")
        if row["state"] == "portal" and row["why"]:
            ctx.say(f"    refused now: {_line(row['why'])}")
        elif row.get("on") and row["state"] == "direct":
            ctx.say("    turned on, but another search service was chosen since")
    ctx.say(f"  your plan: {_line(found['page'])}")


def _show_proxy(ctx, client, found: dict) -> None:
    proxy = found["proxy"]
    ctx.say("Programs on this computer: " + ("off" if not proxy["on"] else "on"))
    if proxy["on"] and proxy["why"]:
        ctx.say(f"  refused now: {_line(proxy['why'])}")
    if proxy["on"]:
        ctx.say(f"  address:   {client.base_url}{proxy['path']}")
        if not proxy["api_on"]:
            ctx.say("  first:     nerva config set openai_api.enabled on")
        elif not proxy["owner_keys"]:
            ctx.say('  first:     python -m agents.core.openai_api keys issue "my editor" --owner')
        else:
            ctx.say("  key:       one of your own keys (python -m agents.core.openai_api keys list)")


def _switch(ns, ctx, client, path: str, part: dict, title: str) -> dict | None:
    """Turn one part on, after its own text and question, or off. None when nothing was changed."""
    from .skill_sources import _ask

    if ns.state == "off":
        found = client.post(path, {"on": False})
        ctx.say(f"{title}: off.")
        if found.get("note"):
            ctx.say(_line(found["note"]))
        return found
    if not part["terms"]:
        ctx.err.write(f"{_line(part['why'])}\nNothing was changed.\n")
        return None
    given = ns.revision
    if not given:
        ctx.say(f"{title}, before you turn it on:\n")
        for line in part["terms"]:
            ctx.say(f"  - {_line(line)}")
        ctx.say(f"\nID of this text: {part['revision']}")
        if not _ask(ctx, "Do you agree? [y/N] ", "not a terminal: read the text above, then agree with --revision"):
            ctx.say("Nothing was changed.")
            return None
    found = client.post(path, {"on": True, "revision": given or part["revision"]})
    ctx.say(f"{title}: on. The same command with off ends it.")
    return found


def _tools(ns, ctx, client) -> bool:
    found = client.get(BASE + "/tools")
    if not ns.state:
        if ns.json:
            ctx.dump(found)
        else:
            _show_tools(ctx, found)
        return True
    if not ns.tool:
        ctx.err.write(f"Name the tool: nerva portal tools {ns.state} web_search, or web_extract.\n")
        return False
    row = next(one for one in found["tools"] if one["id"] == ns.tool)
    after = _switch(ns, ctx, client, f"{BASE}/tools/{ns.tool}", row, f"{row['title']} through Nous Portal")
    if after is not None and ns.json:
        ctx.dump(after)
    return after is not None


def _proxy(ns, ctx, client) -> bool:
    found = client.get(BASE + "/tools")
    if ns.state:
        found = _switch(ns, ctx, client, BASE + "/proxy", found["proxy"], "Nous Portal for programs on this computer")
        if found is None:
            return False
    if ns.json:
        ctx.dump(found["proxy"])
    elif ns.state != "off":
        _show_proxy(ctx, client, found)
    return True


def _open(ns, ctx, client) -> bool:
    import webbrowser

    page = str(client.get(BASE + "/tools")["page"])
    ctx.say(_line(page))
    if ns.only_print:
        return True
    try:
        if webbrowser.open(page):
            return True
    except Exception as exc:  # noqa: BLE001 - the address is printed
        ctx.err.write(f"({type(exc).__name__}) ")
    ctx.err.write("No browser could be opened; open that address yourself.\n")
    return False


def _terms(ctx, found: dict) -> None:
    ctx.say("Before Nerva uses your Nous Portal account for chat:\n")
    for line in found["terms"]:
        ctx.say(f"  - {_line(line)}")
    ctx.say(f"\n  {_line(found['tools'])}\n")


def _allow(ns, ctx, client, found: dict) -> bool:
    from .skill_sources import _ask

    given = getattr(ns, "revision", "")
    if not given:
        _terms(ctx, found)
        if not _ask(ctx, "Do you agree? [y/N] ", "not a terminal: read `nerva portal terms`, then agree with --revision"):
            ctx.say("Nothing was changed, and nothing was sent.")
            return False
    client.post(BASE + "/allow", {"revision": given or found["revision"]})
    ctx.say("Allowed. You can withdraw at any time with `nerva portal withdraw`.")
    return True


def _login(ctx, client) -> bool:
    from .nous_auth import _number, _text

    start = client.post(BASE + "/login", {})
    code = _text(start.get("user_code"), 128)
    link = _text(start.get("verification_uri_complete") or start.get("verification_uri"))
    deadline = time.monotonic() + _number(start.get("expires_in"), 1, 1800)
    delay = _number(start.get("interval"), 1, 60)
    ctx.say(f"Open {link}\nEnter code: {code}\nWaiting for you to approve it there. Ctrl-C stops waiting.")
    ctx.out.flush()
    while time.monotonic() < deadline:
        time.sleep(delay)
        said = client.post(BASE + "/poll", {"login_id": start["login_id"]})
        if said.get("state") == "complete":
            ctx.say("Signed in.")
            return True
        if said.get("state") != "pending":
            break
        delay = _number(said.get("retry_after"), 1, 60)
    ctx.err.write("The code has expired; run `nerva portal login` again.\n")
    return False


def _models(ctx, client, *, as_json: bool = False) -> list[dict]:
    rows = client.get(BASE + "/models")["models"]
    if as_json:
        ctx.dump({"models": rows})
    else:
        for row in rows:
            ctx.say(f"{_line(row['id'])}  {_size(row)} · {_price(row)}")
    return rows


def _model(ctx, client, name: str, confirmed: bool) -> bool:
    from .client import HubError

    try:
        found = client.post(BASE + "/model", {"model": name, "confirm_expensive": confirmed}, timeout=60)
    except HubError as exc:
        if "confirm_expensive" not in exc.needs:
            raise
        ctx.err.write(f"{_line(exc.reason)}\nNothing was changed; --confirm-expensive agrees to the price.\n")
        return False
    ctx.say(f"The account is set up for {_line(found['model']['id'])}: {_size(found['model'])}, {_price(found['model'])}.")
    if found.get("note"):
        ctx.say(f"The fallback list still names the model from before: {_line(found['note'])}")
    return True


def _try(ctx, client, *, as_json: bool = False) -> None:
    said = client.post(BASE + "/try", {}, timeout=150)
    if as_json:
        ctx.dump(said)
        return
    counts = (f" {said['input_tokens']:,} tokens in, {said['output_tokens']:,} out, {_usd(said.get('cost_usd'))}."
              if "input_tokens" in said else " Its cost was not reported.")
    ctx.say(f"It answered: {_line(said['answer'])}.{counts}")


def _usage(ctx, client, ns) -> None:
    from urllib.parse import quote

    report = client.get(f"{BASE}/usage?days={ns.days}" + (f"&before={quote(ns.before, safe='')}" if ns.before else ""))
    if ns.json:
        ctx.dump(report)
        return
    if tools := {name: count for name, count in (report.get("tool_requests") or {}).items() if count}:
        ctx.say("Web tools, not in the list below; the portal knows their cost: "
                + ", ".join(f"{_line(name)} {count:,} request(s) since it was turned on" for name, count in tools.items()))
    if not report["total"]:
        ctx.say(f"No model request used the account in the last {report['days']} days.")
        return
    ctx.say(f"The last {report['days']} days: {report['total']:,} request(s), {_usd(report['cost_usd'])}")
    for row in report["sums"]:
        unknown = f", {row['cost_unknown']} without a known cost" if row["cost_unknown"] else ""
        ctx.say(f"  {_line(row['purpose'] or 'not recorded')}{' by ' + _line(row['agent']) if row['agent'] else ''}: "
                f"{row['requests']:,} request(s), {row['input_tokens']:,} tokens in ({row['cache_read_tokens']:,} from the "
                f"cache), {row['output_tokens']:,} out, {_usd(row['cost_usd'])}{unknown}")
    ctx.say("")
    for row in report["requests"]:
        when = owner_time.shown(row["at"])
        where = f' in "{_line(row["title"])}"' if row["title"] else f" in {_line(row['session'])}" if row["session"] else ""
        cost = {"refused": "refused", "open": f"not confirmed, up to {_usd(row['set_aside_usd'])}"}.get(
            row["state"], _usd(row["cost_usd"]))
        ctx.say(f"  {when}  {_line(row['purpose'] or 'not recorded')}{' · ' + _line(row['agent']) if row['agent'] else ''}"
                f"{where} · {_line(row['model'])} · {row['input_tokens']:,}/{row['output_tokens']:,} tokens · {cost}")
    if report.get("older"):
        days = f" --days {report['days']}" if report["days"] != 30 else ""
        ctx.say(f"  … and {report['older']:,} older: nerva portal usage{days} --before {_line(report['requests'][-1]['id'])}")
    elif not report["requests"]:
        ctx.say("  Nothing older.")


def _withdraw(ctx, client, yes: bool) -> bool:
    from .skill_sources import _ask

    if not yes:
        used = ", ".join(_places(client.get(BASE)["places"])) or "nothing"
        ctx.say(f"The account is used in: {used}. Its sign-in is deleted from the hub and it is taken out of all of them.")
        if not _ask(ctx, "Withdraw? [y/N] ", "not a terminal: re-run with --yes to withdraw"):
            ctx.say("Nothing was changed.")
            return False
    said = client.post(BASE + "/withdraw", {}, timeout=90)
    ctx.say(f"Withdrawn. At the portal: {_line(said['portal'])}")
    for row in said["conversations"]:
        ctx.say(f"  {_line(row['title'] or row['session'])}: answered by {_line(row['now'])} from now on")
    for name in (*said["channels"], *said["agents"]):
        ctx.say(f"  {_line(name)}: no model of its own any more")
    if said["fallback"]:
        ctx.say("  taken out of the fallback list")
    for name in said.get("tools") or []:
        ctx.say(f"  {_line(name)}: not through the portal any more")
    if said.get("proxy"):
        ctx.say("  programs on this computer cannot use it any more")
    for row in said["still_named"]:
        ctx.say(f"  still names it, and is refused: {_line(row)}")
    return True


def _setup(ns, ctx, client) -> bool:
    """Go on from the step the account is at."""
    from .skill_sources import _ask

    found = client.get(BASE)
    if found["step"] == "allow" and not _allow(ns, ctx, client, found):
        return False
    if client.get(BASE)["step"] == "sign_in" and not _login(ctx, client):
        return False
    if client.get(BASE)["step"] == "model":
        rows = {row["id"] for row in _models(ctx, client)}
        ctx.out.write("Which model? ")
        ctx.out.flush()
        name = ctx.inp.readline().strip()
        if name not in rows:
            ctx.err.write("That is not one of them; `nerva portal setup` goes on from here.\n")
            return False
        if not _model(ctx, client, name, False):
            return False
    if client.get(BASE)["step"] == "try" and _ask(
            ctx, "Send one short test message, billed to the account? [y/N] ", "not a terminal: `nerva portal try` sends it"):
        _try(ctx, client)
    _show(ctx, client.get(BASE))
    return True


def run(ns: argparse.Namespace, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    client, action = ctx.client(), ns.action or "status"
    if action in ("status", "info", "terms"):
        found = client.get(BASE)
        parts = client.get(BASE + "/tools") if action == "info" else None
        if getattr(ns, "json", False):
            ctx.dump(found if parts is None else {**found, "hosted": parts})
        elif action != "terms":
            _show(ctx, found)
            if parts is not None:
                _show_tools(ctx, parts)
                _show_proxy(ctx, client, parts)
        else:
            _terms(ctx, found)
            ctx.say(f"ID of this text: {found['revision']}")
        return EXIT_OK
    if action == "models":
        _models(ctx, client, as_json=ns.json)
    elif action == "try":
        _try(ctx, client, as_json=ns.json)
    elif action == "usage":
        _usage(ctx, client, ns)
    elif action == "fallback":
        client.post(BASE + "/fallback", {"on": ns.state == "on"})
        ctx.say("It is the last row of the fallback list now." if ns.state == "on" else "It is not in the fallback list.")
    else:
        done = {"allow": lambda: _allow(ns, ctx, client, client.get(BASE)), "login": lambda: _login(ctx, client),
                "model": lambda: _model(ctx, client, ns.name, ns.confirm_expensive),
                "tools": lambda: _tools(ns, ctx, client), "proxy": lambda: _proxy(ns, ctx, client),
                "open": lambda: _open(ns, ctx, client), "withdraw": lambda: _withdraw(ctx, client, ns.yes), "setup": lambda: _setup(ns, ctx, client)}[action]()
        return EXIT_OK if done else EXIT_FAILED
    return EXIT_OK
