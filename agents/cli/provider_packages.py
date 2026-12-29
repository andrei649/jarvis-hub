"""Owner CLI for provider packages: review, approve, key and choose a model provider that
arrives as a package. Every step is one of the hub's guarded routes; a key enters on stdin."""
from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
from urllib.parse import quote, urlencode

from .client import HubError, carries_secrets, hub_url

BASE = "/api/llm/provider-packages"
CREDENTIAL = "/api/admin/llm/provider-credentials"
SELECTION = "/api/admin/llm/provider-selection"
_REQUIRED_HOOKS = ["prepare_messages", "build_extra_body", "build_api_kwargs_extras"]
_API_MODE = {"openai-responses": "responses", "xai-responses": "responses",
             "gemini": "gemini_generate_content", "anthropic": "anthropic_messages"}
_KINDS = ("openai-compatible", "deepinfra-chat", "openai-responses", "xai-responses", "gemini", "anthropic")
_ASKS = ("unknown", "trains-on-inputs")


def register_parser(families) -> None:
    package = families.add_parser(
        "package", help="review, approve, key and choose a provider that arrives as a package")
    commands = package.add_subparsers(dest="operation", required=True)
    listed = commands.add_parser("list", help="what is ready, what waits for you and what is installed")
    listed.add_argument("--json", action="store_true")
    commands.add_parser("signing-key", help="create the key this hub signs packages with (once)")
    stage = commands.add_parser("stage", help="copy and sign a waiting package for review; its code does not run")
    stage.add_argument("name", help="its name in nerva provider package list")
    stage.add_argument("--source", choices=("user", "legacy", "bundled", "pip"), default="user",
                       help="the drop directory it lies in, or pip for an installed Python package")
    stage.add_argument("--profile", metavar="FILE",
                       help="your declaration as a JSON object, in place of the package's own profile.json")
    stage.add_argument("--name", dest="display_name", metavar="TEXT")
    stage.add_argument("--base-url", metavar="URL")
    stage.add_argument("--model", action="append", metavar="ID", help="repeatable")
    stage.add_argument("--auth-type", choices=("none", "bearer", "api-key"))
    stage.add_argument("--data-policy", choices=("no-training", "trains-on-inputs", "unknown"),
                       help="what you know the vendor does with prompts (unknown when left out)")
    stage.add_argument("--backend-kind", choices=_KINDS)
    stage.add_argument("--hook", action="append", metavar="NAME", help="repeatable")
    stage.add_argument("--replace", metavar="PROVIDER",
                       help="agree that it takes the place of this provider of Nerva's own")
    show = commands.add_parser("show", help="everything you are asked to approve")
    show.add_argument("artifact")
    show.add_argument("--json", action="store_true")
    for name, text in (("approve", "approve exactly this package, for good; nothing runs yet"),
                       ("deny", "refuse a package that waits for your decision")):
        decide = commands.add_parser(name, help=text)
        decide.add_argument("artifact")
        decide.add_argument("--hash", required=True, metavar="SHA256", help="the package hash that show prints")
    commands.add_parser("activate", help="install an approved package; the chosen model stays as it is"
                        ).add_argument("artifact")
    commands.add_parser("discard", help="forget a package that is not active").add_argument("artifact")
    commands.add_parser("revoke", help="withdraw an active provider and delete its key").add_argument("provider")
    for name, text in (("credential-status", "whether a key is saved for an active provider"),
                       ("credential-set", "save or replace its key, read from stdin"),
                       ("credential-delete", "delete its key")):
        commands.add_parser(name, help=text).add_argument("provider")
    commands.add_parser("selection", help="the package provider and model that answer now")
    select = commands.add_parser("select", help="let an active provider answer")
    select.add_argument("provider")
    select.add_argument("--model", metavar="ID", help="needed when the package declares more than one")
    select.add_argument("--acknowledge-unknown-price", action="store_true",
                        help="Nerva does not know what this provider charges")
    select.add_argument("--acknowledge-data-policy", action="store_true",
                        help="the vendor may train on your prompts, or does not say")
    commands.add_parser("clear", help="stop using the package provider; the usual route answers again")


def _wrong(text: str) -> argparse.ArgumentTypeError:
    return argparse.ArgumentTypeError(text)


def _line(value) -> str:
    return "".join(char if char.isprintable() else " " for char in str(value))[:2048]


def _package(overview: dict, artifact: str) -> dict:
    found = [row for row in overview["packages"]
             if len(artifact) >= 8 and row["artifact_id"].startswith(artifact)]
    if len(found) != 1:
        raise _wrong("no package has that ID; nerva provider package list shows them" if not found
                     else "more than one package starts with that ID; give more of it")
    return found[0]


def _active(overview: dict, provider: str) -> dict:
    found = [row for row in overview["packages"] if row["state"] == "active" and row.get("provider_id") == provider]
    if len(found) != 1:
        raise _wrong(f"no active package provides {_line(provider)}" if not found else
                     f"{len(found)} active packages provide {_line(provider)}; choose the model in nerva model")
    return found[0]


def _proposal(row: dict, status: str) -> str | None:
    return next((key for key, value in sorted(row["proposals"].items()) if value == status), None)


def _object(path: str) -> dict:
    try:
        raw = Path(path).read_bytes()
        found = json.loads(raw.decode("utf-8")) if len(raw) <= 64 * 1024 else None
    except (OSError, ValueError):
        found = None
    if type(found) is not dict:
        raise _wrong("--profile takes a file with one JSON object (up to 64 KiB)")
    return found


def _stage_body(ns, overview: dict) -> dict:
    row = next((row for row in overview["candidates"]
                if row["name"] == ns.name and row["source"] == ns.source), None)
    if row is None:
        place = ("pip" if ns.source == "pip" else overview["drop_directories"].get(ns.source, ns.source))
        raise _wrong(f"no package named {_line(ns.name)} waits in {place}")
    if row["problem"]:
        raise _wrong(f"{_line(ns.name)} cannot be used: {_line(row['problem'])}")
    if row["replacement_target"] != ns.replace:
        raise _wrong(f"this package takes the place of Nerva's own provider {_line(row['replacement_target'])}; "
                     f"add --replace {_line(row['replacement_target'])} if you want that"
                     if row["replacement_target"] else "this package replaces no provider; leave --replace out")
    declared = _object(ns.profile) if ns.profile else dict(row["suggested"] or {})
    hooks = ns.hook or declared.pop("hooks", None) or _REQUIRED_HOOKS
    declared.pop("hooks", None)
    given = {"display_name": ns.display_name, "default_base_url": ns.base_url, "fallback_models": ns.model,
             "auth_type": ns.auth_type, "data_policy": ns.data_policy, "backend_kind": ns.backend_kind}
    declared.update({key: value for key, value in given.items() if value is not None})
    if ns.backend_kind:
        declared.pop("api_mode", None)
    missing = [flag for flag, key in (("--base-url", "default_base_url"), ("--model", "fallback_models"),
                                      ("--auth-type", "auth_type")) if not declared.get(key)]
    if missing:
        raise _wrong("the package does not say it, so you have to: " + ", ".join(missing))
    kind = declared.setdefault("backend_kind", "openai-compatible")
    declared.setdefault("api_mode", _API_MODE.get(kind, "chat_completions"))
    declared.setdefault("display_name", row["provider_id"])
    declared.setdefault("capabilities", ["chat", "cloud"])
    declared.setdefault("data_policy", "unknown")
    declared.update(id=row["provider_id"], aliases=row["aliases"])
    return {"candidate": ns.name, "source": ns.source, "profile": declared, "hooks": list(hooks),
            "replacement_target": row["replacement_target"]}


def _show(row: dict, ctx) -> None:
    if "package_hash" not in row:
        ctx.say(f"{row['artifact_id']}: its signature cannot be checked, so it cannot run. "
                f"Discard it: nerva provider package discard {row['artifact_id']}")
        return
    declared, summary = row["declared"], row["profile_summary"]
    lines = [("package", row["artifact_id"]), ("state", row["state"]),
             ("provider", f"{row['provider_id']} ({declared['display_name']})"),
             ("sends to", declared["address"]), ("speaks", f"{row['backend_kind']}, {summary['api_mode']}"),
             ("models", ", ".join(declared["models"]) or "none"), ("key", row["auth_type"]),
             ("prompts", {"no-training": "not used for training, as you declared",
                          "trains-on-inputs": "the vendor may train on them"}.get(
                              summary["data_policy"]["policy"], f"{summary['data_policy']['policy']} policy")),
             ("can do", ", ".join(summary["capabilities"])), ("hooks", ", ".join(row["hooks"])),
             ("files", f"{row['member_count']} ({row['member_bytes']} bytes)"),
             ("runs in", f"{row['sandbox_image']}, without network"),
             ("replaces", row["replacement_target"]), ("aliases", ", ".join(declared["aliases"])),
             ("extra headers", ", ".join(declared["header_names"])), ("also set", ", ".join(declared["also_set"])),
             ("hash", row["package_hash"])]
    for name, value in lines:
        if value:
            ctx.say(f"{name + ':':<15}{_line(value)}")


def _list(overview: dict, ctx) -> None:
    for check in overview["checks"]:
        if not check["ok"]:
            ctx.say(f"needed: {_line(check['fix'])}")
            if check["id"] == "signing_key":
                ctx.say("        nerva provider package signing-key")
    if overview["drop_directories"]:
        ctx.say(f"Drop a package in {_line(overview['drop_directories'].get('user', ''))}")
    for row in overview["candidates"]:
        source = "" if row["source"] == "user" else f" --source {row['source']}"
        ctx.say(f"waiting  {_line(row['name'])}: " + (
            f"cannot be used: {_line(row['problem'])}" if row["problem"] else
            f"provider {row['provider_id']}. nerva provider package stage {row['name']}{source}"))
    for row in overview["packages"]:
        ctx.say(f"{row['state']}  {row['artifact_id']}  {_line(row.get('provider_id', ''))}  "
                f"{_line(row.get('endpoint_host', ''))}".rstrip())


def _credential(ns, ctx, client) -> int:
    from .nerva import EXIT_AUTH

    if ns.operation == "credential-set" and not carries_secrets(hub_url(ctx.environ)):
        ctx.err.write("a provider key is sent only to a local hub or over https\n")
        return EXIT_AUTH
    row = _active(client.request("GET", BASE), ns.provider)
    target = {"provider": ns.provider, "package_hash": row["package_hash"]}
    if ns.operation == "credential-status":
        result = client.request("GET", CREDENTIAL + "?" + urlencode(target))
    elif ns.operation == "credential-delete":
        result = client.request("DELETE", CREDENTIAL, target)
    else:
        if row["auth_type"] == "none":
            raise _wrong("this provider takes no key")
        if getattr(ctx.inp, "isatty", lambda: False)():
            key = (ctx.secret_reader or getpass.getpass)(f"Key for {ns.provider} at {row['endpoint_host']}: ")
        else:
            key = ctx.inp.readline()
        key = key.strip()
        if not key:
            raise _wrong("a key is required on stdin")
        result = client.request("PUT", CREDENTIAL, {**target, "value": key})
    ctx.say(f"{ns.provider}: " + ("a key is saved" if result["configured"] else "no key is saved"))
    return 0


def _select(ns, ctx, client) -> int:
    overview = client.request("GET", BASE)
    row = _active(overview, ns.provider)
    offered = client.request("GET", SELECTION + "?choices=true")
    choices = {item["model"]: item for item in offered["choices"]
               if item["provider"] == ns.provider and item["package_hash"] == row["package_hash"]}
    if ns.model is None and len(choices) != 1 or ns.model is not None and ns.model not in choices:
        raise _wrong("choose one with --model: " + ", ".join(map(_line, choices)) if choices
                     else "this package declares no model that can answer a chat")
    item = choices[ns.model if ns.model is not None else next(iter(choices))]
    needs = [flag for flag, asked, given in (
        ("--acknowledge-unknown-price", True, ns.acknowledge_unknown_price),
        ("--acknowledge-data-policy", item["data_policy"] in _ASKS, ns.acknowledge_data_policy))
        if asked and not given]
    if needs:
        raise _wrong(f"{item['host']} will receive your prompts. Its price is not known to Nerva"
                     + (f", and its policy on training is: {item['data_policy']}" if item["data_policy"] in _ASKS
                        else "") + ". To choose it anyway, add " + " ".join(needs))
    result = client.request("PUT", SELECTION, {
        "provider": ns.provider, "package_hash": row["package_hash"], "model": item["model"],
        "expected_revision": offered["revision"], "acknowledge_unknown_price": True,
        "acknowledge_data_policy": ns.acknowledge_data_policy})
    missing = [check["fix"] for check in overview["checks"] if not check["ok"]]
    ctx.say(f"{_line(result['provider'])} {_line(result['model'])} " + (
        "is chosen, but cannot answer yet: " + _line("; ".join(missing)) if missing else "answers from now on"))
    return 0


def _selection(ns, ctx, client) -> int:
    now = client.request("GET", SELECTION)
    if ns.operation == "clear" and now["status"] != "unselected":
        client.request("DELETE", SELECTION, {"expected_revision": now["revision"]})
        ctx.say("The package provider no longer answers; the usual route does.")
    elif now["status"] == "unselected":
        ctx.say("No package provider is chosen.")
    else:
        ctx.say(f"{_line(now['provider'])} {_line(now['model'])}" + (
            "" if now["status"] == "selected" else
            ": chosen, but it cannot answer now (its package, key or approval changed). Choose it again, or "
            "nerva provider package clear"))
    return 0


def _run(ns, ctx) -> int:
    client, op = ctx.client(), ns.operation
    if op == "signing-key":
        client.request("POST", BASE + "/signing-key", {})
        ctx.say("The hub made its signing key. It stays there, encrypted, and is not shown.")
        return 0
    if op.startswith("credential-"):
        return _credential(ns, ctx, client)
    if op == "select":
        return _select(ns, ctx, client)
    if op in ("selection", "clear"):
        return _selection(ns, ctx, client)
    if op == "revoke":
        result = client.request("POST", f"{BASE}/{quote(ns.provider, safe='')}/revoke", {})
        ctx.say(f"{_line(ns.provider)} is withdrawn" + (
            {"deleted": " and its key is deleted", "none": "; no key was saved for it"}.get(
                result["key"], "; its saved key could not be deleted. Discard the package to try again")))
        now = client.request("GET", SELECTION)
        if now["status"] != "unselected" and now["provider"] == ns.provider:
            ctx.say("It is still the chosen provider. For the usual route: nerva provider package clear")
        return 0
    overview = client.request("GET", BASE)
    if op == "list":
        ctx.dump(overview) if ns.json else _list(overview, ctx)
        return 0
    if op == "stage":
        row = client.request("POST", BASE + "/stage", _stage_body(ns, overview))
        _show(_package(client.request("GET", BASE), row["artifact_id"]), ctx)
        ctx.say(f"Nothing runs yet. To approve exactly this: nerva provider package approve "
                f"{row['artifact_id']} --hash {row['package_hash']}")
        return 0
    row = _package(overview, ns.artifact)
    artifact = row["artifact_id"]
    if op == "show":
        ctx.dump(row) if ns.json else _show(row, ctx)
    elif op == "discard":
        client.request("DELETE", f"{BASE}/{artifact}")
        ctx.say(f"{artifact} is forgotten")
    elif op == "activate":
        proposal = _proposal(row, "approved")
        if proposal is None:
            raise _wrong(f"{artifact} is {row['state']}, not approved")
        result = client.request("POST", f"{BASE}/proposals/{proposal}/promote", {})
        ctx.say(f"{_line(result['provider_id'])} is installed. The model that answers is unchanged. Next: "
                + (f"nerva provider package credential-set {result['provider_id']}, then " if
                   result["auth_type"] != "none" else "")
                + f"nerva provider package select {result['provider_id']}")
    else:
        if ns.hash != row.get("package_hash"):
            raise _wrong("that is not this package's hash; read it again with nerva provider package show " + artifact)
        proposal = _proposal(row, "pending")
        if op == "deny" and proposal is None or row["state"] in ("active", "revoked", "approved"):
            raise _wrong(f"{artifact} is {row['state']}; there is nothing to {op}")
        if proposal is None:
            proposal = client.request("POST", f"{BASE}/{artifact}/propose", {})["proposal_id"]
        client.request("POST", f"{BASE}/proposals/{proposal}/decision", {
            "artifact_id": artifact, "package_hash": ns.hash, "approved": op == "approve", "permanent": True})
        ctx.say(f"{artifact} is approved. Install it: nerva provider package activate {artifact}"
                if op == "approve" else f"{artifact} is denied")
    return 0


def run(ns, ctx) -> int:
    from .nerva import EXIT_FAILED

    try:
        return _run(ns, ctx)
    except HubError as exc:
        if exc.status != 409 and exc.status != 422 or not (exc.message or exc.reason):
            raise
        ctx.err.write(f"refused: {_line(exc.message or exc.reason)}\n")
        return EXIT_FAILED
