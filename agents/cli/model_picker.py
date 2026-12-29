"""Review one exact model choice on the connected owner hub."""

import argparse
import json
import re
import time
from urllib.parse import quote, urlsplit

from agents.model_details import clean_details

from .client import HubError
from .custom_endpoints import BASE as CUSTOM

SIGNED = "/api/admin/llm/provider-selection"
BUILTIN = "/api/admin/llm/builtin-models"
POLICIES = ("local", "no-training", "trains-on-inputs", "unknown")
RUNTIME = "/api/status/runtime"
MEASURE = "/api/models/local/measure"
TRY = "/api/admin/integrations/model.{}/try"
CATALOG = "/api/llm/catalog"
REFRESH_SECONDS = 60.0       # the public list is several megabytes
CHECK = "/api/admin/integrations/model.{}/test"
LIST = "/api/admin/integrations/model.{}/models"
LIST_SECONDS = 45.0          # the hub waits up to 15 for the list, after the check of the key
TRY_SECONDS = 120.0          # the hub waits up to 90 for the provider's answer
POLL_SECONDS = 2.0


def _label(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 512
        or not value.isprintable()
    ):
        raise ValueError("invalid catalog label")
    return value


def _revision(value):
    if type(value) is not int or value < 0:
        raise ValueError("invalid revision")
    return value


def _catalog(client):
    choices, unavailable = [], []
    for kind, path, key in (
        ("local", "/api/models/local", "models"),
        ("custom", CUSTOM, "endpoints"),
        ("signed", SIGNED + "?choices=true", "choices"),
    ):
        try:
            catalog = client.get(path)
        except HubError as exc:
            if exc.status not in (404, 409, 503):
                raise
            unavailable.append(kind)
            continue
        # Older hubs ignore the query and return only the active selection.
        if (
            kind == "signed"
            and isinstance(catalog, dict)
            and key not in catalog
            and catalog.get("status") in ("unselected", "selected", "stale")
        ):
            unavailable.append(kind)
            continue
        if not isinstance(catalog, dict) or not isinstance(catalog.get(key), list):
            raise ValueError("invalid catalog")
        if catalog.get("unavailable"):
            unavailable.append(kind)
            continue
        for row in catalog[key]:
            if not isinstance(row, dict):
                raise ValueError("invalid model")
            if kind == "local" and (
                row.get("provider") not in ("lm-studio", "ollama") or row.get("available") is False
            ):
                continue
            if (
                kind == "custom"
                and row.get("auth_type") != "none"
                and row.get("credential_configured") is not True
            ):
                continue
            item = {
                "kind": kind,
                "provider": _label(row["key" if kind == "custom" else "provider"]),
                "model": _label(row["model" if kind != "local" else "id"]),
                "active": row.get("active") is True,
            }
            if kind == "local":
                details = clean_details(row.get("details"))
                if details:
                    item["details"] = details
                fitness = _fitness(row.get("fitness"))
                if fitness:
                    item["fitness"] = fitness
            if kind != "local":
                item.update(host=_label(row["host"]), data_policy=_label(row["data_policy"]))
                if item["data_policy"] not in POLICIES:
                    raise ValueError("unknown policy")
            if kind == "custom":
                if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", item["provider"]):
                    raise ValueError("invalid endpoint key")
                if row["destination_class"] not in ("loopback", "lan", "public"):
                    raise ValueError("invalid destination")
                item.update(
                    destination=_label(row["destination_class"]),
                    revision=_revision(row["revision"]),
                    choice_epoch=_revision(catalog["choice_epoch"]),
                )
            if kind == "signed":
                if not re.fullmatch(r"[0-9a-f]{64}", row["package_hash"]):
                    raise ValueError("invalid package hash")
                item.update(
                    package_hash=row["package_hash"], revision=_revision(catalog["revision"])
                )
            choices.append(item)
    builtin, setup, compatible = _builtin(client, unavailable)
    return choices + builtin, unavailable, setup, compatible


def _builtin(client, unavailable):
    """Built-in cloud models with a key on the hub, and the providers that need one."""
    try:
        catalog = client.get(BUILTIN)
    except HubError as exc:
        if exc.status not in (404, 409, 503):
            raise
        unavailable.append("builtin")
        return [], [], None
    if not isinstance(catalog, dict) or not isinstance(catalog.get("providers"), list):
        raise ValueError("invalid catalog")
    if not isinstance(catalog["revision"], str) or not re.fullmatch(r"[0-9a-f]{64}", catalog["revision"]):
        raise ValueError("invalid revision")
    choices, setup = [], []
    for row in catalog["providers"]:
        provider = _label(row["provider"])
        if row["configured"] is not True:
            setup.append((provider, _group(row.get("group"))))
            continue
        if row["managed"] is not False:
            unavailable.append(provider + " (set by an administrator)")
            continue
        active = row.get("active_model")
        models = [(_label(entry["model"]), entry["data_policy"], entry.get("about")) for entry in row["models"]]
        if row["any_model"] is True:
            models.append((None, row["data_policy"], None))  # the owner types the model ID
        for model, policy, about in models:
            if policy not in POLICIES:
                raise ValueError("unknown policy")
            item = {
                "kind": "builtin", "provider": provider, "model": model,
                "active": model is not None and model == active,
                "host": _label(row["host"]), "data_policy": policy, "revision": catalog["revision"],
            }
            if isinstance(about, dict):
                item["about"] = about
            choices.append(item)
    compatible = catalog.get("compatible")
    if compatible is not None:
        compatible = _label(compatible["provider"]) + "/" + _label(compatible["model"])
    return choices, setup, compatible


def _group(value):
    return _label(value["label"]) if isinstance(value, dict) else ""


def _without_key(setup):
    """The providers without a key; the routes of one vendor stand together under its name."""
    said, named = [], set()
    for provider, group in setup:
        if not group:
            said.append(provider)
        elif group not in named:
            named.add(group)
            said.append(f"{group}: " + " ".join(name for name, its in setup if its == group))
    return ", ".join(said)


def _named(about):
    """The model's own name, and whether its maker has retired it or not yet released it."""
    return [_plain(about.get("name") or ""), "retired by its maker" if about.get("retired") else "",
            "preview" if about.get("preview") else ""]


def _dearer(about):
    """What a long request costs where the vendor asks more for one, or ""."""
    rows = about.get("long_prices")
    return "".join(f"; above {row['above_tokens']:,} tokens ${row['input_usd']:g} in, ${row['output_usd']:g} out"
                   for row in (rows if isinstance(rows, list) else []))


def _offer_line(about, listed=""):
    """What the hub's model list says of one model: list prices, not what a call will cost.
    *listed* is the day of the list, for a row that was read earlier."""
    said = _named(about)
    if type(about.get("context_tokens")) is int and about["context_tokens"]:
        said.append(f"reads {about['context_tokens']:,} tokens")
    if about.get("efforts"):
        said.append("effort " + "/".join(_plain(level) for level in about["efforts"]))
    prices = about.get("input_usd"), about.get("output_usd")
    if all(type(price) in (int, float) for price in prices):
        said.append(f"list price ${prices[0]:g} in, ${prices[1]:g} out per million tokens" + _dearer(about))
    if listed and about.get("read") and about["read"] != listed:
        said.append(f"read {_plain(about['read'])}")
    return ", ".join(part for part in said if part)


def _dated(catalog):
    where = "refreshed from models.dev" if catalog["origin"] == "refreshed" else "came with Nerva, from models.dev"
    line = f"Model list of {_plain(catalog['as_of'])[:10] or 'no date'} ({where})."
    if catalog.get("stale"):
        line += " It may be out of date: limits and prices are the ones of that day."
    if catalog.get("automatic"):
        line += " The hub reads it again once a day."
    return line + (f" {_plain(catalog['problem'])}." if catalog.get("problem") else "")


def _find(client, text, ctx):
    """One model across providers, from the list on the hub. No provider is asked."""
    from .nerva import EXIT_FAILED, EXIT_OK

    catalog = client.get(CATALOG + "?find=" + quote(text, safe=""))
    found = catalog["find"]
    for model in found["models"]:
        ctx.say(_plain(f"{model['name']}  ({model['model']}, released {model['released']})"))
        for offer in model["offers"]:
            state = "key set" if offer["keyed"] else "no key"
            ctx.say(_plain(f"   {offer['provider']}  {offer['model']}  {state}"))
            ctx.say("      " + _offer_line(offer, _plain(catalog["as_of"])[:10]))
    if found["more"]:
        ctx.say(f"{found['more']} more. Add a word, or start with a provider, as in openrouter:{_plain(text)[:40]}.")
    if not found["models"]:
        ctx.err.write(f"The hub's list has no model with that name: {_plain(text)}. A provider may still have it.\n")
    ctx.say(_dated(catalog))
    return EXIT_OK if found["models"] else EXIT_FAILED


def _refresh(client, ctx):
    from .nerva import EXIT_FAILED, EXIT_OK

    try:
        done = client.post(CATALOG + "/refresh", {}, timeout=REFRESH_SECONDS)
    except HubError as exc:
        if exc.status != 502:
            raise
        ctx.err.write(_plain(exc.reason) + "\n")
        return EXIT_FAILED
    ctx.say(f"{_dated(done)} {done['models']} models at {done['providers']} providers.")
    if done["kept"]:
        ctx.say("Kept as they were, because the new list lost most of their models or names another address: "
                + ", ".join(map(_plain, done["kept"])))
    return EXIT_OK


def _means(client, provider, model):
    """What two names stand for on this hub; None from a hub that has no model list."""
    try:
        return client.get(f"{CATALOG}?provider={quote(provider, safe='')}&name={quote(model, safe='')}").get("means")
    except HubError as exc:
        if exc.status != 404:
            raise
        return None


def _about_line(about):
    """One cloud model's list price and what it can do; what nobody recorded is said to be unknown."""
    prices = about.get("input_usd"), about.get("output_usd")
    if all(type(price) in (int, float) for price in prices):
        checked = about.get("price_checked")
        said = [f"list price ${prices[0]:g} in, ${prices[1]:g} out per million tokens" + _dearer(about)
                + (f" (checked {_plain(checked)})" if checked else "")]
    else:
        said = ["price unknown"]
    context, efforts = about.get("context_tokens"), about.get("efforts")
    said.append(f"context {context:,} tokens" if type(context) is int and context > 0 else "context unknown")
    for key, label in (("vision", "images"), ("tools", "tools")):
        said.append(f"{label} " + {True: "yes", False: "no"}.get(about.get(key), "unknown"))
    said.append("effort " + ("unknown" if not isinstance(efforts, list) else
                             "/".join(_plain(level) for level in efforts) or "not adjustable"))
    return ", ".join(part for part in (*_named(about), *said) if part)


def _typed(client, provider, model, ctx):
    """What the provider's own list says of a model the owner typed (H377), or None."""
    ctx.say(f"Looking for it in {provider}'s own model list. This is a free read and sends no chat.")
    try:
        listed = client.post(LIST.format(quote(provider, safe="")), {}, timeout=LIST_SECONDS)
    except HubError as exc:
        if exc.status not in (404, 409, 422):
            raise
        ctx.say(_plain(f"{model} was not looked up: {exc.reason}"))
        return None
    names = [row["model"] for row in listed["models"]]
    if model in names:
        return listed["models"][names.index(model)]["about"]
    def spelled(name):
        return re.sub(r"[^a-z0-9]+", "-", name.lower())
    near = [name for name in names if spelled(model) in spelled(name)][:10]
    ctx.say(_plain(f"{provider} does not list {model}." + (f" It has: {', '.join(near)}" if near else "")))
    return None


def _check(client, item, ctx):
    """After a choice: ask the provider whether the key works and whether it has the model."""
    try:
        test = client.post(CHECK.format(quote(item["provider"], safe="")), {"model": item["model"]},
                           timeout=LIST_SECONDS)["test"]
        said = "Checked with the provider, nothing was generated. " + test["message"]
    except (HubError, KeyError, TypeError) as exc:       # the choice stands whatever the check says
        said = f"Not checked: {exc.reason if isinstance(exc, HubError) else 'this hub cannot check it'}"
    ctx.say(_plain(said))


def _plain(text):
    return "".join(char if char.isprintable() else " " for char in str(text))[:600]


def _fitness(value):
    """What the hub says it measured of a local model; None from a hub that measures nothing."""
    if not isinstance(value, dict) or value.get("verdict") not in ("ok", "unsafe", "unknown"):
        return None
    said = value.get("explanation")
    return {"verdict": value["verdict"], "reason": _plain(value.get("reason") or ""),
            "remedy": _plain(value.get("remedy") or ""),
            "explanation": [_plain(line) for line in said[:8]] if isinstance(said, list) else []}


def _fitness_lines(fitness):
    head = {"ok": "Measured", "unsafe": "Not safe to choose", "unknown": "Not measured"}[fitness["verdict"]]
    yield f"{head}: {fitness['reason']}." + (f" {fitness['remedy']}." if fitness["remedy"] else "")
    yield from fitness["explanation"]


def _measure(client, wanted, ctx):
    """Start one measurement, follow it, and print what it found. Ctrl+C stops it on the hub."""
    from .nerva import EXIT_FAILED, EXIT_OK

    def rows():
        listed = client.get("/api/models/local").get("models") or []
        return [row for row in listed if isinstance(row, dict) and row.get("provider") in ("lm-studio", "ollama")
                and row.get("available") is not False]

    server, separator, name = wanted.partition(":")
    exact = separator and server in ("lm-studio", "ollama")
    found = [row for row in rows() if (row["provider"], row["id"]) == (server, name) or not exact and row["id"] == wanted]
    if len(found) != 1:
        ctx.err.write(f"{_plain(wanted)} is on both servers. Write ollama:NAME or lm-studio:NAME.\n" if found
                      else f"No local model is named {_plain(wanted)}. nerva model lists them.\n")
        return EXIT_FAILED
    server, name = found[0]["provider"], found[0]["id"]
    ctx.say(f"Measuring {_plain(name)} on the hub's computer. It can take minutes. Ctrl+C stops it.")
    run = client.request("POST", MEASURE, {"provider": server, "model": name})["run"]
    started, shown = run["started_at"], None
    try:
        while run["status"] == "running":
            step = (run["step"], run.get("tokens"))
            if step != shown:
                shown = step
                ctx.say("Timing a short answer." if step[0] == "speed" else f"Filling {int(step[1] or 0):,} tokens of context.")
            time.sleep(POLL_SECONDS)
            run = client.get(MEASURE)["run"]
            if run is None or run["started_at"] != started:
                ctx.err.write("Another measurement took its place, or the hub started again. Run nerva model to see "
                              "what is saved.\n")
                return EXIT_FAILED
    except KeyboardInterrupt:
        client.request("DELETE", MEASURE)
        ctx.err.write("Stopped. Nothing was saved.\n")
        return EXIT_FAILED
    if run["status"] != "done":
        ctx.err.write(f"Not measured: {_plain(run.get('detail') or run['status'])}.\n")
        return EXIT_FAILED
    row = next((row for row in rows() if (row["provider"], row["id"]) == (server, name)), {})
    fitness = _fitness(row.get("fitness"))
    if fitness is None:
        raise ValueError("the measurement is missing from the list")
    for line in _fitness_lines(fitness):
        ctx.say(line)
    return EXIT_OK


def _details_line(details):
    parts = []
    context = details.get("context_tokens")
    maximum = details.get("max_context_tokens")
    if context is not None:
        parts.append(f"loaded context {context} tokens")
    if maximum is not None:
        parts.append(f"max context {maximum} tokens")
    for key, label in (("size_bytes", "size"), ("vram_bytes", "VRAM")):
        if key in details:
            size = details[key]
            amount = f"{size} bytes"
            if size >= 2**20:
                divisor, unit = (2**30, "GiB") if size >= 2**30 else (2**20, "MiB")
                amount = f"{size / divisor:.2f} {unit} ({amount})"
            parts.append(f"{label} {amount}")
    for key in ("parameters", "quantization"):
        if key in details:
            parts.append(f"{key} {details[key]}")
    for key, label in (("vision", "vision"), ("tool_use", "tool training")):
        if key in details:
            parts.append(f"{label} {'yes' if details[key] else 'no'}")
    return ", ".join(parts)


def _select(client, item):
    provider, model = item["provider"], item["model"]
    if item["kind"] == "local":
        result = client.request(
            "POST", "/api/models/local/switch", {"provider": provider, "model": model}
        )
        return (
            result.get("ok") is True
            and result.get("active") == model
            and result.get("provider") == provider
        )
    body = {
        "expected_revision": item["revision"],
        "acknowledge_unknown_price": True,
        "acknowledge_data_policy": item["data_policy"] in ("unknown", "trains-on-inputs"),
    }
    if item["kind"] == "custom":
        body.update(
            expected_choice_epoch=item["choice_epoch"],
            grant_destination=item["destination"] != "loopback",
        )
        result = client.request("PUT", CUSTOM + "/" + quote(provider, safe="") + "/activate", body)
        return (
            result.get("active") == "custom:" + provider
            and result.get("revision") == item["revision"]
            and result.get("choice_epoch") == item["choice_epoch"] + 1
        )
    body.update(provider=provider, model=model, package_hash=item["package_hash"])
    result = client.request("PUT", SIGNED, body)
    return (
        result.get("status") == "selected"
        and result.get("revision") == item["revision"] + 1
        and all(result.get(k) == item[k] for k in ("provider", "model", "package_hash"))
    )


class _Declined(Exception):
    """The owner did not accept what the hub asked them to confirm."""


def _select_builtin(client, item, ctx):
    """One reviewed write; what the hub's selection checks report is shown and accepted first."""
    body = {"revision": item["revision"], "provider": item["provider"], "model": item["model"]}
    try:
        result = client.request("PUT", BUILTIN, body)
    except HubError as exc:
        if exc.status != 409 or not exc.needs:
            raise
        ctx.say("".join(char if char.isprintable() else " " for char in exc.reason)[:2000])
        ctx.say("Type accept to choose this model anyway. Anything else cancels.")
        if ctx.inp.readline().strip() != "accept":
            raise _Declined from None
        body.update(dict.fromkeys(exc.needs, True))
        result = client.request("PUT", BUILTIN, body)
    return any(row.get("provider") == item["provider"] and row.get("active_model") == item["model"]
               for row in result["providers"])


def _try(client, provider, model, send, ctx):
    """What choosing *provider* and *model* would do (H360). The hub's choice stays as it is."""
    from .nerva import EXIT_FAILED, EXIT_OK

    means = _means(client, provider, model)
    provider = means["provider"] or provider if means else provider
    try:
        trial = client.post(TRY.format(quote(provider, safe="")), {"model": model, "send": send},
                            timeout=TRY_SECONDS if send else None)["trial"]
    except HubError as exc:
        if exc.status not in (404, 409, 422):
            raise
        why = f"The hub has no such provider: {provider}" if exc.status == 404 else exc.reason
        ctx.err.write(f"Nothing was sent. {_plain(why)}\n")
        return EXIT_FAILED
    key, now, proof = trial["key"], trial["now"], trial["proof"]
    ctx.say(_plain(f"If you choose it: {trial['name']}  {trial['model']}  {trial['host']}  {key['name']} {key['hint'] or ''}"))
    ctx.say(_plain(trial["when"]))
    if now:
        ctx.say(_plain(f"Now {now['name']} ({now['model']}) answers there."))
    if isinstance(trial.get("about"), dict):
        ctx.say(_about_line(trial["about"]))
    for guard in trial["guards"]:
        ctx.say(_plain("Choosing it asks you first: " + guard["message"]))
    if proof is None:
        ctx.say("Nothing was sent and nothing was chosen. Add --send to send one short test message.")
        return EXIT_OK
    ctx.say(_plain(("Proven. " if proof["ok"] else "Not proven. ") + proof["message"]))
    ctx.say("Nothing was chosen.")
    return EXIT_OK if proof["ok"] else EXIT_FAILED


def run(ns, ctx):
    from agents.core.paths import profile_error, profile_name

    from .nerva import EXIT_FAILED, EXIT_OK

    client = ctx.client()
    writing = False
    try:
        runtime = client.get(RUNTIME)
        profile = profile_name(ctx.environ) or "default"
        if profile_error(ctx.environ) or runtime.get("profile") != profile:
            ctx.err.write(
                "The running hub profile does not match. Check the hub address and profile.\n"
            )
            return EXIT_FAILED
        scope = runtime.get("scope")
        if scope not in (("default", "custom") if profile == "default" else ("named",)):
            raise ValueError("invalid profile scope")
        address = urlsplit(client.base_url)
        if address.scheme not in ("http", "https") or not address.hostname:
            raise ValueError("invalid hub")
        host = _label(address.scheme + "://" + address.netloc.rpartition("@")[2])
        if ns.measure:
            return _measure(client, ns.measure, ctx)
        if ns.try_model:
            return _try(client, *ns.try_model, ns.send, ctx)
        if ns.find:
            return _find(client, ns.find, ctx)
        if ns.refresh_catalog:
            return _refresh(client, ctx)
        if ns.send:
            raise argparse.ArgumentTypeError("--send goes with --try PROVIDER MODEL")
        choices, unavailable, setup, compatible = _catalog(client)
        if ns.json:
            ctx.dump(
                {
                    "hub": host,
                    "profile": profile,
                    "scope": scope,
                    "choices": choices,
                    "unavailable": unavailable,
                    "needs_setup": [provider for provider, _group_name in setup],
                }
            )
            return EXIT_OK
        ctx.say(f"Hub {host}   Profile {profile} ({scope})   * selected within its route")
        if unavailable:
            ctx.say("Unavailable catalogs — " + ", ".join(unavailable))
        if setup:
            ctx.say("Built-in providers without a key — " + _without_key(setup))
        ctx.say(
            "Local choices switch the local model. Custom and signed choices set the compatible route."
        )
        if any(item["kind"] == "builtin" for item in choices):
            ctx.say(
                "Built-in Gemini and Claude choices set that provider's own model. "
                "Other built-in choices set the compatible route."
            )
        if compatible:
            ctx.say(f"The compatible route now uses {compatible}. It is tried before Gemini.")
        ctx.say(
            "Availability, credentials and actual routing are checked separately. No chat is sent."
        )
        for n, item in enumerate(choices, 1):
            ctx.say(
                f"{n}. {'*' if item['active'] else ' '} {item['kind']}  {item['provider']}  "
                f"{item['model'] or '(type a model ID)'}  {item.get('host', '')}"
            )
            if item.get("about"):
                ctx.say("   " + _about_line(item["about"]))
            if item.get("details"):
                ctx.say("   " + _details_line(item["details"]))
            if item.get("fitness"):
                for line in _fitness_lines(item["fitness"]):
                    ctx.say("   " + line)
        if not ns.pick or not choices:
            return EXIT_OK
        if ctx.inp is None:
            raise argparse.ArgumentTypeError("model selection requires input")
        ctx.say("Choose a number or press Enter to cancel.")
        answer = ctx.inp.readline().strip()
        if not answer:
            return EXIT_OK
        if answer not in {str(n) for n in range(1, len(choices) + 1)}:
            raise argparse.ArgumentTypeError("choose a listed number")
        item = choices[int(answer) - 1]
        if item["model"] is None:
            ctx.say(f"Model on {item['provider']}: its ID or its name, as in nerva model --find. Press Enter to cancel.")
            typed = ctx.inp.readline().strip()
            if not typed:
                return EXIT_OK
            means = _means(client, item["provider"], _label(typed))
            if means and means["candidates"]:
                ctx.err.write(f"{_plain(typed)} fits several models here: "
                              + ", ".join(map(_plain, means["candidates"])) + ". Choose again and name one of them.\n")
                return EXIT_FAILED
            item = {**item, "model": _label(means["model"] if means else typed)}
            about = _typed(client, item["provider"], item["model"], ctx) or (means["about"] if means else None)
            if about:
                item["about"] = about
                ctx.say(_about_line(about))
        ctx.say(json.dumps(item, ensure_ascii=False))
        word = "select"
        if item["kind"] != "local":
            word = "accept"
            if item["kind"] == "builtin" and item["provider"] in ("gemini", "anthropic"):
                ctx.say("This sets the model for this provider. Requests to it leave this machine.")
            else:
                ctx.say(
                    "This replaces the compatible model choice. Future requests may leave this machine."
                )
            ctx.say(
                "Accept the displayed price and data policy. Other routing and history rules still apply."
                if (item.get("about") or {}).get("input_usd") is not None else
                "Accept unknown pricing and the displayed data policy. Other routing and history rules still apply."
            )
            if item["kind"] == "custom" and item["destination"] != "loopback":
                ctx.say("This also grants activation for the displayed network destination.")
        ctx.say(f"Type {word} to confirm. Anything else cancels.")
        if ctx.inp.readline().strip() != word:
            ctx.say("Cancelled.")
            return EXIT_OK
        if client.get(RUNTIME) != runtime:
            ctx.err.write("Hub changed. Review the choices again.\n")
            return EXIT_FAILED
        writing = True
        if _select_builtin(client, item, ctx) if item["kind"] == "builtin" else _select(client, item):
            ctx.say("Hub confirmed the selection.")
            if item["kind"] == "local":
                ctx.say(f"{_plain(item['provider'])} is the only main model server from now on, also when another one runs. "
                        "To let Nerva choose again: nerva config set llm.backend_type auto")
            writing = False
            if item["kind"] == "builtin":
                _check(client, item, ctx)
            return EXIT_OK
    except _Declined:
        ctx.say("Cancelled.")
        return EXIT_OK
    except HubError as exc:
        if exc.status in (401, 403) and not writing:
            raise
        if exc.status == 409 and (ns.measure or writing and item["kind"] == "local"):
            ctx.err.write(_plain(exc.reason) + "\n")       # H634: why, and what to do instead
            return EXIT_FAILED
        ctx.err.write(f"Hub request failed (HTTP {exc.status}).\n")
    except (AttributeError, KeyError, TypeError, ValueError):
        ctx.err.write("Could not verify the hub response. Check the running version.\n")
    if writing:
        ctx.err.write("Selection unconfirmed. Check the current choice before trying again.\n")
    return EXIT_FAILED
