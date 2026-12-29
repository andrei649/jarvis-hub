"""``nerva auth``: the provider key pools, from the terminal (H033, H372).

Every verb asks the running hub, so what is printed is the pool in use and a change takes
effect without a restart. A key is read from a hidden prompt or from standard input, never
from the command line (which other users of the machine can read), and is sent only to a hub
on this machine or over https. Nothing here prints a key: a row shows its first four
characters, the id to manage it by, and why it rests.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from urllib.parse import quote

BASE = "/api/llm/auth-profiles"
STRATEGIES = {
    "fill_first": "one key until the provider refuses it, then the next",
    "round_robin": "each new conversation takes the next key in turn",
    "least_used": "each new conversation takes the key with the fewest requests",
    "random": "each new conversation takes any usable key",
}
_REASONS = {"billing": "out of credit", "rejected": "rejected by the provider", "forbidden": "refused access",
            "rate_limit": "rate-limited", "failed": "a request failed"}
_SOURCES = {"added": "added in Nerva", "environment": "from .env or the environment",
            "integrations": "saved in Integrations", "administrator": "set by the administrator",
            "external": "from your external secret source"}

#: What to add when the running hub did not take a change into its model router.
_APPLIED = {
    "restart": "the change is stored, but the hub's model router could not reload: restart the hub to use it",
    "when used": "stored; no model of this provider answers now. Whatever uses the provider next takes it",
}


def configure_parser(providers) -> None:
    """Add the pool verbs beside ``auth nous``."""
    def verb(name, text, *, provider=True):
        command = providers.add_parser(name, help=text)
        if provider:
            command.add_argument("provider", help="the provider id, e.g. openrouter")
        command.add_argument("--json", action="store_true")
        return command

    listing = verb("list", "every provider's keys, which rest and why", provider=False)
    listing.add_argument("provider", nargs="?", default="")
    listing.add_argument("--all", action="store_true", help="also the providers with no key")
    verb("status", "one provider's keys, which rest and why")
    add = verb("add", "add a key to a provider's pool (hidden prompt, or standard input)")
    add.add_argument("--label", default="", help="a name for the key, e.g. the account it is for")
    add.add_argument("--acknowledge-training", action="store_true",
                     help="accept the provider's data policy, when the hub asks for it")
    remove = verb("remove", "remove one key; it stays removed wherever it is still set")
    remove.add_argument("key_id", help="the id `nerva auth list` shows")
    reset = verb("reset", "use a resting key again now (all of the provider's without an id)")
    reset.add_argument("key_id", nargs="?", default="")
    strategy = verb("strategy", "how the pool picks a key")
    strategy.add_argument("strategy", choices=tuple(STRATEGIES),
                          help="; ".join(f"{name}: {text}" for name, text in STRATEGIES.items()))
    verb("logout", "remove every key of a provider")


def _wait(seconds) -> str:
    seconds = int(seconds or 0)
    if seconds < 60:
        return f"{seconds} s"
    minutes = -(-seconds // 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def _pool_lines(provider: str, pool: dict) -> list[str]:
    name = str(pool.get("display_name") or provider)
    if pool.get("error"):
        return [f"{name} ({provider}): {pool['error']}"]
    rows = pool.get("profiles") or []
    if not rows:
        gone = f"; {pool['removed']} removed" if pool.get("removed") else ""
        return [f"{name} ({provider}): no key{gone}"]
    if pool.get("exhausted"):
        state = "every key rests"
    else:
        state = f"{pool.get('healthy')} of {pool.get('size')} ready"
    lines = [f"{name} ({provider}): {state} · {pool.get('strategy')}"]
    for row in rows:
        what = "ready"
        if row.get("state") == "resting":
            code = f" (HTTP {row['last_status']})" if row.get("last_status") else ""
            what = f"rests {_wait(row.get('retry_in_s'))} more: {_REASONS.get(row.get('reason'), 'refused')}{code}"
        label = f" · {row['label']}" if row.get("label") else ""
        where = _SOURCES.get(row.get("source"), "")
        lines.append(f"  {row.get('key_id')}  {row.get('key_hint')}  {what}  [{where}{label}]")
        if row.get("remedy"):
            lines.append(f"      {row['remedy']}")
    return lines


def _read_key(ns, ctx) -> str:
    if ctx.inp is sys.stdin and sys.stdin.isatty():
        return (ctx.secret_reader or getpass.getpass)(f"{ns.provider} API key: ").strip()
    return ctx.inp.readline().strip()


def _show(ns, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    pools = (ctx.client().get(BASE) or {}).get("pools")
    if not isinstance(pools, dict):
        ctx.err.write("the hub's answer has no key pools; is it up to date?\n")
        return EXIT_FAILED
    if ns.provider:
        if ns.provider not in pools:
            ctx.err.write(f"no provider {ns.provider!r} takes an API key; `nerva auth list --all` names them\n")
            return EXIT_FAILED
        pools = {ns.provider: pools[ns.provider]}
    elif not ns.all:
        pools = {k: p for k, p in pools.items() if p.get("size") or p.get("removed") or p.get("error")}
    if ns.json:
        ctx.dump({"pools": pools})
        return EXIT_OK
    lines = [line for provider, pool in pools.items() for line in _pool_lines(provider, pool)]
    ctx.say("\n".join(lines) or "No provider has a key. `nerva auth add <provider>` adds one.")
    return EXIT_OK


def _sign_out(ns, ctx) -> int:
    """``auth logout`` for the providers that use an account sign-in: the hub forgets it."""
    from .nerva import EXIT_OK

    if ns.provider == "nous":
        from .nous_auth import run as nous

        return nous(argparse.Namespace(auth_action="logout", account="default", json=ns.json), ctx)
    result = ctx.client().request("POST", "/api/admin/chatgpt-plan/disconnect", {}) or {}
    if ns.json:
        ctx.dump(result)
    else:
        ctx.say("chatgpt-plan: signed out; the hub forgot this account")
    return EXIT_OK


def run(ns: argparse.Namespace, ctx) -> int:
    from .client import HubError
    from .nerva import EXIT_AUTH, EXIT_FAILED, EXIT_OK, EXIT_USAGE

    op = ns.auth_provider
    if op == "logout" and ns.provider in ("nous", "chatgpt-plan"):
        return _sign_out(ns, ctx)                # signed in with an account, not a key
    if op == "status":
        ns.all = True
    if op in ("list", "status"):
        return _show(ns, ctx)
    path = f"{BASE}/{quote(ns.provider, safe='')}"
    if op == "add":
        from .client import carries_secrets, hub_url

        if not carries_secrets(hub_url(ctx.environ)):
            ctx.err.write("a provider key is sent only to a hub on this machine or over https\n")
            return EXIT_AUTH
        value = _read_key(ns, ctx)
        if not value:
            ctx.err.write("no key was given (type it at the prompt, or pipe it to standard input)\n")
            return EXIT_USAGE
        method, path = "POST", path + "/keys"
        body = {"value": value, "label": ns.label, "acknowledge_training": ns.acknowledge_training}
    elif op == "remove":
        method, path, body = "DELETE", f"{path}/keys/{quote(ns.key_id, safe='')}", None
    elif op == "logout":
        method, body = "DELETE", None
    elif op == "reset":
        method, path, body = "POST", path + "/reset", {"key_id": ns.key_id or None}
    else:
        method, path, body = "PUT", path + "/strategy", {"strategy": ns.strategy}
    try:
        result = ctx.client().request(method, path, body) or {}
    except HubError as exc:
        if op != "add" or exc.status != 409 or ns.acknowledge_training:
            raise
        ctx.err.write(f"{exc.reason}\nnothing was changed; if that is the provider's data policy, "
                      "--acknowledge-training accepts it (written to the audit log)\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(result)
        return EXIT_OK
    removed = result.get("removed") or []
    said = {"add": "key added" if result.get("added") else "the pool already has this key",
            "remove": "key removed", "strategy": f"strategy: {ns.strategy if op == 'strategy' else ''}",
            "logout": f"{len(removed)} key(s) removed",
            "reset": f"{result.get('cleared', 0)} resting key(s) cleared"}[op]
    ctx.say(f"{ns.provider}: {said}")
    left = sorted({_SOURCES.get(row.get("still_in"), row.get("still_in")) for row in removed if row.get("still_in")})
    if left:
        ctx.say(f"  still set there ({', '.join(left)}); {ns.provider} no longer uses it, and other features that "
                "read the same name still can. Delete it there too to be done with it.")
    later = _APPLIED.get(result.get("applied"))
    if later:
        ctx.say(f"  {later}")
    ctx.say("\n".join(_pool_lines(ns.provider, result.get("pool") or {})))
    return EXIT_OK
