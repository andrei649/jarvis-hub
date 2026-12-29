"""``nerva plugins``: what every plugin may do, in one list (H610).

* ``list`` shows the plugins Nerva ships, the extensions and the UI plugins in the same way: whether each
  is on, where its data goes, which addresses it may ask, and what waits for you.
* ``review ID`` shows what a shipped plugin asks for since an update of Nerva and asks before it puts that in
  force. ``--all`` does it for every one that waits, after one question.
* ``on ID`` and ``off ID`` switch a shipped plugin or a UI plugin. The choice is kept over a restart and an update.

An extension is agreed to, stopped and removed with ``nerva extensions``; the list names the command.
"""

from __future__ import annotations

import argparse
from typing import Any
from urllib.parse import quote

LIST = "/api/plugins/permissions"
KINDS = {"shipped": "shipped with Nerva", "extension": "extension", "ui": "UI plugin"}
_STATE = {"on": "on", "off": "off", "review": "waits for your review", "restart": "on after a restart",
          "safe_mode": "off in safe mode", "failed": "did not start"}
_WHY = {"shipped_off": "Nerva ships it switched off", "revoked": "revoked", "not_activated": "you agreed; not activated",
        "not_agreed": "you have not agreed", "descriptor_not_kept": "its descriptor is not kept", "safe_mode": "",
        "chosen_for_videos": "you chose it for videos"}
_NETWORK = {"none": "no network", "lan": "your own network", "restricted": "only these addresses", "full": "any address on the internet"}
_DATA = {"local_only": "data stays on this machine", "processed": "results leave this machine",
         "transmitted": "your data is sent to that service"}


def register(verbs) -> None:
    plugins = verbs.add_parser("plugins", help="what every plugin may do, and what an update added to it (owner)")
    actions = plugins.add_subparsers(dest="action", required=True, metavar="action")
    listed = actions.add_parser("list", help="shipped plugins, extensions and UI plugins, with their permissions")
    listed.add_argument("plugin", nargs="?", metavar="ID", help="only this one")
    listed.add_argument("--json", action="store_true")
    review = actions.add_parser("review", help="look at what an update added to a shipped plugin, and allow it")
    review.add_argument("plugin", nargs="?", metavar="ID")
    review.add_argument("--all", action="store_true", help="every plugin that waits")
    review.add_argument("--yes", action="store_true", help="allow what is shown without the question")
    for name, words in (("on", "switch a shipped plugin or a UI plugin on"), ("off", "switch it off; it stays off after an update")):
        actions.add_parser(name, help=words).add_argument("plugin", metavar="ID")


def _plain(text: Any, width: int = 300) -> str:
    from .nerva import _plain as plain

    return plain(text, width)


def _joined(items: Any) -> str:
    return ", ".join(_plain(item, 260) for item in items or ())


def _network(row: dict) -> str:
    hosts = [*row["hosts"], *(f"{host} (from your settings)" for host in row["configured_hosts"])]
    if row["network"] == "restricted" and not hosts and not row["waits"]:
        return "only addresses that you set up yourself"
    return _NETWORK.get(row["network"], _plain(row["network"], 20)) + (f": {_joined(hosts)}" if hosts else "")


def _say_row(ctx, row: dict) -> None:
    from agents.core.plugin_permissions import words

    why = _WHY.get(row["why"], row["why"])
    ctx.say(f"{_plain(row['id'], 64)} · {KINDS.get(row['kind'], _plain(row['kind'], 20))} · "
            f"{_STATE.get(row['state'], _plain(row['state'], 20))}{f' ({_plain(why)})' if why else ''}")
    used = "" if row["agents"] is None else f"; used by {_joined(row['agents']) or 'no agent'}"
    ctx.say(f"  {_network(row)}; {_DATA.get(row['data'], _plain(row['data'], 20))}{used}")
    for item in row["may"]:
        ctx.say(f"  may {'' if item['on'] else 'not (you did not allow it) '}{_plain(item['text'])}")
    if row["waits"]:
        ctx.say("  asks for more than you agreed to" + (", so nothing of it runs:" if row["all_waits"] else "; it goes on with the above:"))
        for item in row["waits"]:
            ctx.say(f"    + {_plain(words(item))}")


def _list(ns: argparse.Namespace, ctx, found: dict) -> int:
    rows = [row for row in found["plugins"] if ns.plugin in (None, row["id"])]
    if ns.plugin and not rows:
        return _unknown(ctx, ns.plugin)
    if ns.json:
        ctx.dump({**found, "plugins": rows} if ns.plugin else found)
        return 0
    for row in rows:
        _say_row(ctx, row)
        if ns.plugin:
            if row["state"] != "off":
                ctx.say(f"  Switch it off: {row['turn_off']}")
            ctx.say(f"  Remove it: {row['remove']}" if row["remove"] else
                    "  It is a part of Nerva and has no removal of its own; switched off, it is not loaded at the next start.")
    if ns.plugin:
        return 0
    ctx.say("The chat over Telegram, the model providers and MCP servers are no plugins and have switches of their own.")
    for item in found["unread"]:
        ctx.say(f"Not in this list: {KINDS.get(item['kind'], _plain(item['kind'], 20))}s. {_plain(item['detail'])}")
    if found["gone"]:
        ctx.say(f"Switched off in your settings, but this version of Nerva has no such plugin: {_joined(found['gone'])}")
    if found["review_store"] == "unreadable":
        ctx.say("The record of what you reviewed cannot be read, so every plugin waits: nerva plugins review --all")
    elif found["review_store"] == "unwritable":
        ctx.say("What the plugins may do now could not be recorded, so a later update cannot be compared with it; look at the hub's log.")
    if found["waiting"]:
        ctx.say(f"Waiting for you: {_joined(found['waiting'])}. Look at one with: nerva plugins review ID")
    return 0


def _unknown(ctx, name: str) -> int:
    ctx.err.write(f"{_plain(name, 80)} is no plugin here; see: nerva plugins list\n")
    return 1


def _review(ns: argparse.Namespace, ctx, found: dict) -> int:
    from .extension_packages import confirmed

    if bool(ns.plugin) == ns.all:
        ctx.err.write("Name one plugin, or give --all.\n")
        return 2
    rows = [row for row in found["plugins"] if row["kind"] == "shipped" and (ns.all or row["id"] == ns.plugin)]
    if not rows:
        if any(row["id"] == ns.plugin for row in found["plugins"]):
            ctx.err.write(f"{_plain(ns.plugin, 80)} does not come with Nerva; agree to an extension with: nerva extensions consent ID\n")
            return 1
        return _unknown(ctx, ns.plugin or "")
    rows = [row for row in rows if row["waits"]]
    if not rows:
        ctx.say("Nothing waits for your review.")
        return 0
    for row in rows:
        _say_row(ctx, row)
    if not (answer := confirmed(ns, ctx, "Allow all of the lines with a +?")):
        if answer is False:
            ctx.say("Nothing was changed.")
        return 1
    for row in rows:
        done = ctx.client().post(f"{LIST}/{quote(row['id'], safe='')}/review", {"digest": row["digest"]})
        ctx.say(f"{_plain(row['id'], 64)}: reviewed{'' if done.get('enabled') else '; it stays switched off'}")
    return 0


def _switch(ns: argparse.Namespace, ctx, found: dict) -> int:
    on = ns.action == "on"
    rows = {row["kind"]: row for row in found["plugins"] if row["id"] == ns.plugin}
    # An extension may have the name of a shipped plugin; it has commands of its own.
    row = rows.get("shipped") or rows.get("ui")
    if row is None:
        if "extension" not in rows:
            return _unknown(ctx, ns.plugin)
        ctx.err.write("An extension runs after you agree to it and activate it: "
                      + (f"nerva extensions activate {_plain(ns.plugin, 64)}" if on else rows["extension"]["turn_off"]) + "\n")
        return 1
    if row["state"] == "safe_mode":
        ctx.err.write("Plugins cannot be switched in safe mode; restart normally first.\n")
        return 1
    if row["why"] == "chosen_for_videos" and not on:
        ctx.err.write(f"You chose it for videos. To stop it, {row['turn_off']}.\n")
        return 1
    if (row["state"] != "off") == on:
        ctx.say(f"{_plain(row['id'], 64)}: {_STATE.get(row['state'], row['state'])}; nothing changed.")
        return 0
    if row["kind"] == "ui":
        ctx.client().request("PATCH", f"/api/ui-plugins/{quote(row['id'], safe='')}", {"enabled": on})
        ctx.say(f"{_plain(row['id'], 64)} is {'on' if on else 'off'}.")
        return 0
    done = ctx.client().request("PUT", f"/plugins/{quote(row['id'], safe='')}/toggle", {})
    if done.get("enabled") is not on:           # somebody else switched it since the list was read
        ctx.err.write("It was switched at the same time from somewhere else; look again: nerva plugins list\n")
        return 1
    kept = "" if done.get("persisted") else " until the hub restarts"
    ctx.say(f"{_plain(row['id'], 64)} is {'on' if on else 'off'}{kept}.")
    return 0


def run(ns: argparse.Namespace, ctx) -> int:
    act = {"list": _list, "review": _review, "on": _switch, "off": _switch}[ns.action]
    return act(ns, ctx, ctx.client().get(LIST))
