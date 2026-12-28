"""`nerva channels`: connect the Telegram bot from a terminal, without a restart (H017, H101).

``setup telegram`` is guided: it takes the bot token (typed without echo, or piped), an optional
proxy and the owner's Telegram id, asks Telegram who the bot is, and only then stores anything;
last it starts the bot in the running hub and says how the connection stands. ``status``, ``test``
and ``activate`` are its steps on their own, and take the browser and voice channels too (H118);
``deactivate`` turns a channel off, now and for later starts (H151). ``trial`` sends a few labelled messages and two files to
the owner and says what Telegram confirmed (H018, H070); ``--all`` checks the formatting, the command
menu, a lost connection and a group's topics as well (H083, H092). Everything goes through the hub's own admin routes
(``agents/core/routers/channel_config.py``), the ones the HUD's Channels panel uses. A token or a
proxy address is never an argument of the command and is never printed.

``packages`` lists the messengers that activated extension packages add; ``enable`` asks for the keys one
needs and turns it on, ``disable`` turns it off and ``key`` changes one key (H091).
"""

from __future__ import annotations

import argparse
import getpass
import json
import re
import sys
from typing import Any

from .client import HubError, HubUnavailable, carries_secrets, hub_url

BASE = "/api/admin/channels"
TOKEN = "TELEGRAM_BOT_TOKEN"  # nosec B105 - the name of the variable, not a value
OWNERS = "TELEGRAM_ALLOWED_USER_IDS"
PROXY = "TELEGRAM_PROXY"
#: Opening a channel can take the old one's stop, the platform's answer and the first poll.
ACTIVATE_SECONDS = 120.0
#: The delivery check waits for Telegram's answer to about eight requests, one after the other.
TRIAL_SECONDS = 300.0
#: With the steps that wait for the owner and for the bot to come back after a cut.
TRIAL_ALL_SECONDS = 1200.0
TRIAL_DEFAULT = ("addressed-send", "media")
TRIAL_STEPS = (*TRIAL_DEFAULT, "rich", "menu", "reconnect", "pause", "topics")
#: Only by name: ``--all`` does not run it.
TRIAL_EXTRA = ("voice",)
_TRIAL_NOTICE = {
    "rich": "You press a button in the chat with the bot.",
    "reconnect": "The bot is cut off from Telegram for about 20 seconds, comes back by itself, and asks you to press a button.",
    "pause": "The bot is cut off, paused and resumed, which takes a few seconds.",
    "topics": "You send one command in the group's topic.",
    "voice": "You record a voice note in the chat with the bot."}
_ID = re.compile(r"[1-9][0-9]{0,19}")
_PACKAGED = re.compile(r"ext-[a-z][a-z0-9_]{0,26}-[a-z][a-z0-9_]{0,26}")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")

_STEPS = """Connect Nerva to a Telegram bot of your own.

  1. In Telegram, open @BotFather, send /newbot and answer its two questions.
  2. It replies with a token: digits, a colon, then letters and digits. Whoever has it controls
     the bot, so do not send it to anybody.
"""


def register(verbs: Any) -> None:
    channels = verbs.add_parser("channels", help="the Telegram bot, the browser and voice: guided setup, test, on, off (admin)")
    actions = channels.add_subparsers(dest="action", required=True, metavar="action")
    status = actions.add_parser("status", help="each channel: its settings, where they come from, its connection")
    status.add_argument("--json", action="store_true")
    setup = actions.add_parser(
        "setup", help="enter the bot token, test it with Telegram, store it and start the bot now",
        description="Asks for the token without showing it, checks it with Telegram, stores it encrypted in the "
                    "running hub and starts the bot, with no restart. Nothing is stored when the check fails. In a "
                    "script, pipe the token: printf '%%s\\n' \"$TOKEN\" | nerva channels setup telegram --token-stdin",
    )
    setup.add_argument("channel", choices=("telegram",))
    setup.add_argument("--token-stdin", action="store_true",
                       help="read the token from the first line of standard input and ask nothing")
    setup.add_argument("--proxy-stdin", action="store_true",
                       help="read a proxy address (http://host:port) from the next line of standard input")
    setup.add_argument("--no-proxy", action="store_true", help="remove the stored Telegram proxy")
    setup.add_argument("--owner-id", metavar="ID",
                       help="your numeric Telegram user id: the bot answers you, and nobody else, at once")
    setup.add_argument("--json", action="store_true")
    for name, text in (("test", "ask Telegram who the bot is, or check the browser or voice channel; changes nothing"),
                       ("activate", "turn a channel on, or reopen it, with the stored settings and without a restart"),
                       ("deactivate", "turn a channel off: it stops now and stays off after a restart; its settings stay")):
        step = actions.add_parser(name, help=text)
        step.add_argument("channel", choices=("telegram", "web", "voice"))
        step.add_argument("--json", action="store_true")

    packages = actions.add_parser("packages", help="the messengers that activated extensions add: keys, on or off, connection")
    packages.add_argument("--json", action="store_true")
    enable = actions.add_parser(
        "enable", help="turn on a messenger that an extension adds, and enter the keys it needs",
        description="Asks for each key that is not set, without showing it, stores it encrypted in the hub, and turns "
                    "the messenger on, now and for later starts. In a script, set the keys first with nerva channels key.")
    disable = actions.add_parser("disable", help="turn off a messenger that an extension adds; its keys stay")
    key = actions.add_parser("key", help="set or remove one key of a messenger that an extension adds")
    for step in (enable, disable, key):
        step.add_argument("channel", metavar="CHANNEL", help="for example ext-acme-chat; see nerva channels packages")
        step.add_argument("--json", action="store_true")
    key.add_argument("name", metavar="NAME", help="the name of the key, as nerva channels packages shows it")
    how = key.add_mutually_exclusive_group()
    how.add_argument("--stdin", action="store_true", help="read the key from the first line of standard input")
    how.add_argument("--remove", dest="take_out", action="store_true", help="remove the stored key")

    trial = actions.add_parser(
        "trial", help="send labelled test messages and two files to yourself, and say what Telegram confirmed",
        description="Checks delivery on the running bot. addressed-send sends one message to the chat that Nerva "
                    "writes to on its own (your home channel, when you set one). media sends four messages and two "
                    "files made for the check to your private chat, and names two files that must be refused. For "
                    "each step it says what Telegram confirmed. These two run when you name no step. rich checks "
                    "formatting, a long text, an answer that grows in place and a button. menu compares the command "
                    "menu Telegram holds with the one Nerva published. reconnect cuts the bot's line to Telegram and "
                    "watches it come back by itself. pause cuts it again, and pauses and resumes the bot. topics needs "
                    "--topic-chat: a message and an answer in a topic of that group. voice runs only when you "
                    "name it: you record a voice note, and it follows it to the spoken answer. Have the chat open: "
                    "rich, reconnect, topics and voice each wait two minutes for you. The report has no text, path or whole chat "
                    "number in it. Exit 0 every step passed, 1 one did not pass or could not run.")
    trial.add_argument("channel", choices=("telegram",))
    which = trial.add_mutually_exclusive_group()
    which.add_argument("--steps", metavar="LIST", help=f"a comma-separated part of: {', '.join((*TRIAL_STEPS, *TRIAL_EXTRA))}")
    which.add_argument("--all", action="store_true", help="every step but voice, about five minutes with you at the phone")
    trial.add_argument("--topic-chat", type=int, metavar="NUMBER",
                       help="the group for topics (a negative number); the bot opens a topic in it")
    trial.add_argument("--topic-id", type=int, metavar="NUMBER", help="use this topic of the group and open none")
    trial.add_argument("--out", metavar="FILE", help="write the whole report to this file")
    trial.add_argument("--json", action="store_true", help="print the whole report")


def _field(row: dict, name: str) -> dict:
    return next((item for item in row.get("fields") or [] if isinstance(item, dict) and item.get("name") == name), {})


def _telegram(ctx: Any) -> dict:
    reply = ctx.client().get(f"{BASE}/config")
    rows = reply.get("channels") if isinstance(reply, dict) else None
    row = next((r for r in rows or [] if isinstance(r, dict) and r.get("id") == "telegram"), None)
    if row is None:
        raise HubError(0, "the hub's answer names no Telegram channel; is it an older version?")
    return row


_SOURCES = {"env": "set in .env", "hub": "stored in the hub", "managed": "set by your administrator",
            "external": "from your external secret source"}


def _connection(row: dict) -> str:
    health = row.get("health") if isinstance(row.get("health"), dict) else {}
    if not row.get("running"):
        return "turned off" if row.get("switch") is False else "not connected"
    state = str(health.get("state") or "unknown")
    # H100: the browser opens its own line, and a microphone is closed on purpose; the channel runs all the same.
    if row.get("id") == "web" and state == "idle":
        return "running, no window open"
    if row.get("id") == "voice" and state == "stopped" and health.get("error"):
        return f"running, its microphone is closed ({health['error']})"
    return state + (f" ({health['error']})" if health.get("error") else "")


def _say_status(ctx: Any, row: dict) -> None:
    ctx.say(f"{row.get('label') or row.get('id')}: {_connection(row)}")
    for item in row.get("fields") or []:
        if not item.get("set"):
            shown = "not set"
        elif item.get("secret"):
            shown = "set"
        else:
            shown = str(item.get("value"))
        where = _SOURCES.get(str(item.get("source") or ""), "")
        ctx.say(f"  {item.get('label')}: {shown}" + (f" ({where})" if where else ""))
    if row.get("restart_required"):
        ctx.say("  A change waits: nerva channels activate " + str(row.get("id")))


def _line(ctx: Any) -> str:
    return ctx.inp.readline().rstrip("\r\n").strip()


def _hidden(ctx: Any, prompt: str) -> str:
    reader = ctx.secret_reader or (lambda text: getpass.getpass(text, stream=ctx.err))
    return str(reader(prompt)).strip()


def _interactive(ctx: Any) -> bool:
    return ctx.secret_reader is not None or (ctx.inp is sys.stdin and sys.stdin.isatty())


def _asked(ctx: Any, prompt: str) -> str:
    ctx.err.write(prompt)
    ctx.err.flush()
    return _line(ctx)


def _refused(ctx: Any, text: str) -> int:
    from .nerva import EXIT_USAGE

    ctx.err.write(text + "\n")
    return EXIT_USAGE


def _finish(ns: argparse.Namespace, ctx: Any, reply: dict, extra: dict | None = None) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    ok = reply.get("ok") is True
    if ns.json:
        ctx.dump({**reply, **(extra or {})})
    elif ok:
        ctx.say(str(reply.get("detail") or "done"))
    else:
        ctx.err.write(f"{reply.get('detail') or 'the hub did not say why it failed'}\n")
    return EXIT_OK if ok else EXIT_FAILED


def _activate(ctx: Any, channel: str, verb: str = "activate") -> dict:
    reply = ctx.client().post(f"{BASE}/{channel}/{verb}", timeout=ACTIVATE_SECONDS)
    return reply if isinstance(reply, dict) else {}


def _test(ctx: Any, channel: str, body: dict | None = None) -> dict:
    reply = ctx.client().post(f"{BASE}/{channel}/test", body)
    found = reply.get("test") if isinstance(reply, dict) else None
    return found if isinstance(found, dict) else {}


def _answers(ns: argparse.Namespace, ctx: Any, row: dict) -> dict | int:
    """The token, the proxy and the owner's id, each None for "as it is"; or an exit code."""
    token_row, proxy_row, owners = _field(row, TOKEN), _field(row, PROXY), _field(row, OWNERS)
    asks = not ns.token_stdin
    say = (lambda text: None) if ns.json else ctx.say
    if ns.proxy_stdin and (asks or ns.no_proxy):
        return _refused(ctx, "--proxy-stdin goes with --token-stdin, and not with --no-proxy")
    if asks and not _interactive(ctx):
        return _refused(ctx, "setup asks for the token in a terminal; in a script pipe it: --token-stdin")
    if ns.owner_id is not None and not _ID.fullmatch(ns.owner_id):
        return _refused(ctx, "--owner-id is your numeric Telegram user id, for example 123456789")
    if ns.owner_id and not owners.get("editable", True):
        return _refused(ctx, f"{OWNERS} is {_SOURCES.get(str(owners.get('source')), 'set elsewhere')}; change it there")
    if (ns.no_proxy or ns.proxy_stdin) and not proxy_row.get("editable", True):
        return _refused(ctx, f"{PROXY} is {_SOURCES.get(str(proxy_row.get('source')), 'set elsewhere')}; change it there")
    if ns.token_stdin and not token_row.get("editable", True):
        return _refused(ctx, f"{TOKEN} is {_SOURCES.get(str(token_row.get('source')), 'set elsewhere')}; change it there, "
                             "then run nerva channels activate telegram")
    token = proxy = None
    if ns.token_stdin:
        token = _line(ctx)
        if not token:
            return _refused(ctx, "no token on standard input")
    else:
        say(_STEPS)
        if not token_row.get("editable", True):
            say(f"The token is {_SOURCES.get(str(token_row.get('source')), 'set elsewhere')}: that one is used.")
        else:
            keep = " (Enter keeps the stored one)" if token_row.get("set") else ""
            token = _hidden(ctx, f"Bot token{keep}: ") or None
            if token is None and not token_row.get("set"):
                return _refused(ctx, "no token was entered; nothing was changed")
    if ns.proxy_stdin:
        proxy = _line(ctx)
        if not proxy:
            return _refused(ctx, "no proxy address on standard input")
    elif ns.no_proxy:
        proxy = ""
    elif asks and proxy_row.get("editable", True):
        keep = "Enter keeps the stored one, - removes it" if proxy_row.get("set") else "Enter for none"
        typed = _hidden(ctx, f"Proxy for Telegram, such as http://proxy.example:3128 ({keep}): ")
        proxy = "" if typed == "-" else typed or None
    owner = ns.owner_id
    if owner is None and asks and owners.get("editable", True) and not owners.get("set"):
        owner = _asked(ctx, "Your numeric Telegram user id; the bot then hears only you (Enter to pair by a link "
                            "instead): ") or None
        if owner is not None and not _ID.fullmatch(owner):
            return _refused(ctx, "a Telegram user id is a number, for example 123456789; nothing was changed")
    return {"token": token, "proxy": proxy, "owner": owner}


def _store(ctx: Any, answers: dict, row: dict) -> list[str]:
    """What the owner entered, through the panel's routes. The token goes last: a hub that
    restarts in between must not run the bot without the proxy or the owner it was given."""
    client, notes = ctx.client(), []
    if answers["proxy"]:
        client.request("PUT", f"{BASE}/telegram/secret", {"name": PROXY, "value": answers["proxy"]})
    elif answers["proxy"] == "" and _field(row, PROXY).get("set"):
        client.request("DELETE", f"{BASE}/telegram/secret/{PROXY}")
    if owner := answers["owner"]:
        client.request("PUT", f"{BASE}/telegram/config", {"values": {OWNERS: owner}})
        found = client.get("/api/admin/settings/autonomy")
        rows = found.get("autonomy") if isinstance(found, dict) else None
        chat = next((r.get("value") for r in rows or [] if isinstance(r, dict) and r.get("key") == "owner_chat_id"), None)
        if not str(chat or "").strip():
            client.request("PUT", "/api/admin/settings/autonomy", {"values": {"owner_chat_id": owner}})
        elif str(chat).strip() != owner:
            notes.append("Nerva's own messages still go to the chat set before (autonomy.owner_chat_id).")
    if answers["token"]:
        client.request("PUT", f"{BASE}/telegram/secret", {"name": TOKEN, "value": answers["token"]})
    return notes


def _setup(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_AUTH, EXIT_FAILED, EXIT_OK

    if not carries_secrets(hub_url(ctx.environ)):
        ctx.err.write("a bot token is sent only to a hub on this computer or over https\n")
        return EXIT_AUTH
    row = _telegram(ctx)
    answers = _answers(ns, ctx, row)
    if isinstance(answers, int):
        return answers
    say = (lambda text: None) if ns.json else ctx.say
    candidate = {key: answers[key] for key in ("token", "proxy") if answers[key] is not None}
    tested = _test(ctx, "telegram", candidate)
    if tested.get("ok") is not True:
        return _finish(ns, ctx, {"ok": False, "status": "test_failed", "test": tested, "stored": False, "detail":
                                 f"{tested.get('detail') or 'The test failed.'} Nothing was stored or changed."})
    say(str(tested.get("detail")))
    try:
        notes = _store(ctx, answers, row)
    except HubError:
        ctx.err.write("Not everything was stored, and the bot was not started; "
                      "nerva channels status shows what is set.\n")
        raise
    if any(answers.values()) or answers["proxy"] == "":
        say("Stored in the hub.")
    reply = _activate(ctx, "telegram")
    code = _finish(ns, ctx, reply, {"stored": True})
    if ns.json or code != EXIT_OK:
        return code
    for note in notes:
        ctx.say(note)
    name = str((tested.get("bot") or {}).get("username") or "")
    if answers["owner"] or _field(row, OWNERS).get("set"):
        ctx.say(f"Now write to {'@' + name if name else 'your bot'} in Telegram: it answers you. A bot cannot "
                'write first, so only after that try: nerva send --channel telegram "hello"')
        return EXIT_OK
    try:
        link = ctx.client().post("/api/channels/pairing/link", {"channel": "telegram", "bot_username": name})
    except HubError as exc:
        ctx.err.write(f"The bot runs, but no pairing link could be made: {exc.reason}. "
                      "Write to it, then run nerva pairing list and nerva pairing approve.\n")
        return EXIT_FAILED
    ctx.say("Open this link on your phone to pair yourself. It works once, for "
            f"{max(1, int(link.get('ttl_seconds') or 60) // 60)} minutes, and pairs whoever opens it first:")
    ctx.say("  " + (str(link.get("url") or "") or "send the bot: /start " + str(link.get("token") or "")))
    return EXIT_OK


def _trial(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    steps = [part.strip() for part in ns.steps.split(",")] if ns.steps is not None else None
    if steps is not None and not set(steps) <= {*TRIAL_STEPS, *TRIAL_EXTRA}:
        return _refused(ctx, f"--steps takes a comma-separated part of: {', '.join((*TRIAL_STEPS, *TRIAL_EXTRA))}")
    steps = list(TRIAL_STEPS) if ns.all else steps
    if ns.topic_chat is not None and ns.topic_chat >= 0:
        return _refused(ctx, "--topic-chat takes the number of a group, which is negative")
    if ns.topic_id is not None and (ns.topic_chat is None or ns.topic_id < 2):
        return _refused(ctx, "--topic-id takes the number of a topic, 2 or more, and goes with --topic-chat")
    if ns.topic_chat is not None and "topics" not in (steps or ()):
        return _refused(ctx, "--topic-chat goes with --all, or with --steps that name topics")
    if ns.out is not None:
        try:                    # now, not after ten minutes at the phone
            with open(ns.out, "a", encoding="utf-8"):
                pass
        except OSError as exc:
            return _refused(ctx, f"the report cannot be written to that file ({type(exc).__name__})")
    body: dict[str, Any] = {"steps": steps} if steps else {}
    body.update({name: value for name, value in (("topic_chat", ns.topic_chat), ("topic_id", ns.topic_id))
                 if value is not None})
    for step in steps or ():
        if step in _TRIAL_NOTICE and (step != "topics" or ns.topic_chat is not None):
            ctx.err.write(f"{step}: {_TRIAL_NOTICE[step]}\n")
    waits = bool(set(steps or ()) - set(TRIAL_DEFAULT))
    try:
        report = ctx.client().post(f"{BASE}/{ns.channel}/trial", body, timeout=TRIAL_ALL_SECONDS if waits else TRIAL_SECONDS)
    except HubUnavailable as exc:
        if not exc.reached:
            raise
        what = "did not answer in time" if exc.timed_out else "went away before it answered"
        ctx.err.write(f"not confirmed: the hub {what}. The check may still be running, and its messages may have "
                      "arrived. Look in the chat before you run it again\n")
        return EXIT_FAILED
    except HubError as exc:
        if exc.status != 409:
            raise
        ctx.err.write(f"not started: {exc.reason}\n")
        return EXIT_FAILED
    if not isinstance(report, dict) or not isinstance(report.get("steps"), list):
        raise HubError(0, "the hub's answer holds no report")
    if ns.out is not None:
        try:
            with open(ns.out, "w", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(report, indent=2) + "\n")
        except OSError as exc:
            ctx.err.write(f"the report was not written ({type(exc).__name__}); it follows here\n")
            ns.json = True
    if ns.json:
        ctx.dump(report)
    else:
        for step in report["steps"]:
            ctx.say(f"{step.get('step')}: {step.get('status')}")
            checks = step.get("checks") or []
            for line in ([f"  {'ok' if check.get('ok') else 'NOT OK'}  {check.get('says')}" for check in checks]
                         or [f"  {step.get('detail')}"]):
                ctx.say(line)
        ctx.say("The answers came from the server this computer verified as api.telegram.org."
                if report.get("mode") == "live" else
                "This was a simulation: the answers did not come from Telegram, so it proves nothing about your bot.")
        if ns.all:
            ctx.say("The check is complete: every step passed." if report.get("complete") is True else
                    "The check is not complete: every step has to pass in one run against Telegram.")
    return EXIT_OK if report.get("ok") is True else EXIT_FAILED


def _packaged(ctx: Any) -> list[dict]:
    reply = ctx.client().get(f"{BASE}/packages")
    rows = reply.get("channels") if isinstance(reply, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("keys"), list) for row in rows):
        raise HubError(0, "the hub's answer lists no channels of extensions; is it an older version?")
    return rows


def _packages(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_OK

    rows = _packaged(ctx)
    if ns.json:
        ctx.dump({"channels": rows})
        return EXIT_OK
    if not rows:
        ctx.say("No activated extension adds a messenger. See: nerva extensions activate")
    for row in rows:
        health = row.get("health") or {}
        state = "off" if row.get("on") is not True else str(health.get("state") or "not running")
        ctx.say(f"{row.get('id')}  {row.get('label')}: {state}" + (f" ({row['why']})" if row.get("why") else ""))
        ctx.say(f"  from the extension {row.get('extension')} {row.get('version')}; talks to {row.get('host')}")
        for item in row["keys"]:
            what = "set" if item.get("set") else "not set" if item.get("required") else "not set, optional"
            ctx.say(f"  {item.get('label')} [{item.get('name')}]: {what}")
        if row.get("on") is not True:
            ctx.say(f"  Turn it on: nerva channels enable {row.get('id')}")
    return EXIT_OK


def _store_key(ctx: Any, channel: str, name: str, value: str) -> None:
    ctx.client().request("PUT", f"{BASE}/packages/{channel}/secret", {"name": name, "value": value})


def _key(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_AUTH, EXIT_OK

    if not _KEY.fullmatch(ns.name):
        return _refused(ctx, "a key has a name such as bot_key; see nerva channels packages")
    if ns.take_out:
        ctx.client().request("DELETE", f"{BASE}/packages/{ns.channel}/secret/{ns.name}")
    else:
        if not carries_secrets(hub_url(ctx.environ)):
            ctx.err.write("a key is sent only to a hub on this computer or over https\n")
            return EXIT_AUTH
        if not ns.stdin and not _interactive(ctx):
            return _refused(ctx, "the key is asked for in a terminal; in a script pipe it: --stdin")
        value = _line(ctx) if ns.stdin else _hidden(ctx, f"{ns.name}: ")
        if not value:
            return _refused(ctx, "no key was entered; nothing was changed")
        _store_key(ctx, ns.channel, ns.name, value)
    done = "removed" if ns.take_out else "stored in the hub"
    if ns.json:
        ctx.dump({"ok": True, "channel": ns.channel, "name": ns.name, "status": done})
    else:
        ctx.say(f"{ns.name} was {done}.")
    return EXIT_OK


def _enable(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_AUTH, EXIT_FAILED

    row = next((row for row in _packaged(ctx) if row.get("id") == ns.channel), None)
    if row is None:
        ctx.err.write("no activated extension adds this messenger; see nerva channels packages\n")
        return EXIT_FAILED
    unset = [item for item in row["keys"] if not item.get("set")]
    if unset and _interactive(ctx) and not ns.json:
        if not carries_secrets(hub_url(ctx.environ)):
            ctx.err.write("a key is sent only to a hub on this computer or over https\n")
            return EXIT_AUTH
        ctx.say(f"{row.get('label')} talks to {row.get('host')}. The keys go there and nowhere else.")
        for item in unset:
            needed = item.get("required") is True
            value = _hidden(ctx, f"{item.get('label')}{'' if needed else ' (Enter for none)'}: ")
            if value:
                _store_key(ctx, ns.channel, str(item.get("name")), value)
            elif needed:
                return _refused(ctx, "this key is needed; the messenger was not turned on")
    return _finish(ns, ctx, ctx.client().post(f"{BASE}/packages/{ns.channel}/enable", timeout=ACTIVATE_SECONDS))


def cmd_channels(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_OK

    if ns.action == "status":
        reply = ctx.client().get(f"{BASE}/config")
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        for row in (reply.get("channels") if isinstance(reply, dict) else None) or []:
            _say_status(ctx, row)
        return EXIT_OK
    if ns.action == "packages":
        return _packages(ns, ctx)
    if ns.action in ("enable", "disable", "key"):
        if not _PACKAGED.fullmatch(ns.channel):
            return _refused(ctx, "this takes a messenger of an extension, such as ext-acme-chat; for the others see "
                                 "nerva channels activate")
        if ns.action == "disable":
            return _finish(ns, ctx, ctx.client().post(f"{BASE}/packages/{ns.channel}/disable", timeout=ACTIVATE_SECONDS))
        return _enable(ns, ctx) if ns.action == "enable" else _key(ns, ctx)
    if ns.action == "setup":
        return _setup(ns, ctx)
    if ns.action == "trial":
        return _trial(ns, ctx)
    if ns.action == "test":
        return _finish(ns, ctx, _test(ctx, ns.channel))
    return _finish(ns, ctx, _activate(ctx, ns.channel, ns.action))
