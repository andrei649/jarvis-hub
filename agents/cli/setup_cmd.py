"""``nerva setup``: the whole first run in a terminal, for a computer without a browser (H007).

It asks, in this order, for a model, a Telegram bot, the tools, how much of Nerva is on and when
Nerva must ask first; then it has the model do a first task and ends with a table of what works.
``nerva setup model`` (or channels, tools, features, approvals) does one of them again, ``--quick``
asks only for what is missing, and ``nerva setup check`` prints the table and asks nothing.

It writes nothing itself. Every answer goes to the running hub through the routes the first-run
window and the panels use, so a value from the environment or an administrator is refused with the
hub's own reason, a download goes through the Action Kernel and a key is stored encrypted there.
What is done is saved at once: after Ctrl-C the next run goes on from the state the hub has. Keys
are typed without echo; none is an argument, and none is printed.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from .channels import _hidden, _interactive
from .client import HubError, HubUnavailable, ProfileHubNotFound, carries_secrets

SECTIONS = {
    "model": "choose a model on this computer, download one, or add the key of a cloud provider",
    "channels": "connect a Telegram bot of your own",
    "tools": "switch tools on or off and give web search a key",
    "features": "choose how much of Nerva is on, and see every setting that this changes",
    "approvals": "choose when Nerva has to ask you first",
    "check": "print the table of what works and ask nothing (exit 0: Nerva can answer, 1: it cannot)",
}
INTEGRATIONS, FUNNEL = "/api/admin/integrations", "/api/onboarding/funnel"
#: How often a download is asked about, and how long the hub may still be starting.
POLL_SECONDS, START_SECONDS = 1.0, 60.0
#: A local model may have to be read from the disk before its first word.
TASK_SECONDS = 600.0
TEST_SECONDS = 60.0


class _Ended(Exception):
    """The terminal has no more answers."""


def register(verbs: Any) -> None:
    setup = verbs.add_parser(
        "setup", help="set up Nerva in this terminal: model, Telegram, tools, a first task, and a check of what works",
        description="Asks one thing after the other and needs no browser, so it works over SSH. Enter skips a question "
                    "and leaves things as they are; where one answer is a capital letter, Enter gives that one. What you finish "
                    "is saved at once in the running hub; when none runs on this computer it offers to start it. Sections: "
                    + "; ".join(f"{name}: {what}" for name, what in SECTIONS.items()) + ".")
    setup.add_argument("section", nargs="?", choices=tuple(SECTIONS), metavar="section",
                       help=f"do only this one: {', '.join(SECTIONS)} (default: all of them)")
    setup.add_argument("--quick", action="store_true", help="ask only for what is still missing")
    setup.add_argument("--json", action="store_true", help="with check: one JSON object, for a program")


# ── asking ────────────────────────────────────────────────────────────────────


def _text(value: object, limit: int = 300) -> str:
    """One line of what the hub or a provider said, without anything that moves the cursor."""
    return "".join(ch if ch.isprintable() else " " for ch in str(value if value is not None else ""))[:limit].strip()


def _ask(ctx: Any, prompt: str) -> str:
    ctx.err.write(prompt)
    ctx.err.flush()
    line = ctx.inp.readline()
    if line == "":
        raise _Ended
    return line.strip()


def _yes(ctx: Any, prompt: str, *, otherwise: bool = False) -> bool:
    while True:
        said = _ask(ctx, f"{prompt} [{'Y/n' if otherwise else 'y/N'}] ").lower()
        if said in ("", "y", "yes", "n", "no"):
            return otherwise if not said else said in ("y", "yes")
        ctx.say("Type y or n.")


def _secret(ctx: Any, prompt: str) -> str:
    try:
        return _hidden(ctx, prompt)
    except EOFError:
        raise _Ended from None


def _pick(ctx: Any, prompt: str, count: int, letters: str = "") -> str:
    """A number from 1 to *count*, one of *letters*, or "" for Enter."""
    while True:
        said = _ask(ctx, prompt).lower()
        if not said or (len(said) == 1 and said in letters) or (
                said.isascii() and said.isdigit() and len(said) < 5 and 1 <= int(said) <= count):
            return said
        ctx.say("That is not one of the choices.")


def _refused(ctx: Any, what: str, exc: HubError) -> None:
    ctx.err.write(f"{what}: {_text(exc.message or exc.reason, 900)}\n")


def _done(ctx: Any, step: str, **more: Any) -> None:
    """Tell the hub that a step of the first run is over, as the first-run window does."""
    try:
        ctx.client().post(FUNNEL, {"step": step, "event": "complete", **more})
    except HubError as exc:
        _refused(ctx, f"the step {step} is not marked as done", exc)


def _consented(ctx: Any, send: Callable[[dict], Any], body: dict) -> Any:
    """Send *body*; for each thing the hub wants confirmed first, show its words and ask. None: no."""
    while True:
        try:
            return send(body)
        except HubError as exc:
            wanted = [flag for flag in (*exc.needs, *(("same_key",) if exc.code == "shared_key" else ()))
                      if not body.get(flag)]
            if exc.status != 409 or not wanted:
                raise
            ctx.say(_text(exc.reason, 900))
            if not _yes(ctx, "Go on, knowing this?"):
                return None
            body = {**body, **dict.fromkeys(wanted, True)}


# ── the hub ───────────────────────────────────────────────────────────────────


def _hub_elsewhere(ctx: Any) -> bool:
    """A hub of this data folder may listen on another port than this shell names (the port can
    stand in a ``.env`` file the hub reads). True when the address in its own record is taken."""
    from agents.core import hub_process
    from agents.core.paths import data_root, profile_name

    if profile_name(ctx.environ):
        return False
    found = hub_process.look(data_root(ctx.environ)).url
    if not found or (ctx._client is not None and found.rstrip("/") == ctx._client.base_url.rstrip("/")):
        return False
    ctx.environ, ctx._client = {**ctx.environ, "NERVA_HUB_URL": found}, None
    return True


def _hub(ctx: Any) -> int:
    """A hub that is ready, started here when the person says so; or an exit code."""
    from . import hub_cmd
    from .nerva import EXIT_NO_HUB, EXIT_OK

    here = not (ctx.environ.get("NERVA_HUB_URL") or "").strip()
    offered, until = False, time.monotonic() + START_SECONDS
    while True:
        try:
            ctx.client().get("/readyz")
            return EXIT_OK
        except (HubUnavailable, ProfileHubNotFound) as exc:
            if here and _hub_elsewhere(ctx):
                here = False
                continue
            if not here or offered:
                raise
            ctx.say(f"Nerva does not run yet ({_text(exc.reason)}).")
            if not _yes(ctx, "Start it now, in the background?", otherwise=True):
                ctx.say("Nothing was changed. nerva hub start starts it; then run nerva setup again.")
                return EXIT_NO_HUB
            offered = True
            code = hub_cmd.start(argparse.Namespace(json=False, port=None, safe_mode=False,
                                                    timeout=hub_cmd.START_SECONDS), ctx)
            if code != EXIT_OK:
                return code
            ctx._client = None
        except HubError as exc:
            if exc.status != 503 or time.monotonic() > until:
                raise
            time.sleep(POLL_SECONDS)


def _screen(ctx: Any) -> dict:
    found = ctx.client().get("/api/onboarding/command-center")
    if not isinstance(found, dict) or "optional_integrations" not in found:
        raise HubError(0, "the hub is an older version than this command; restart it after the update")
    return found


def _completed(screen: dict) -> set[str]:
    return set((screen.get("wizard") or {}).get("completed") or ())


def _can_chat(screen: dict) -> bool:
    model = screen.get("model") or {}
    return (screen.get("install") or {}).get("ready") is True and (
        model.get("ready") is True or model.get("loads_on_use") is True)


# ── model ─────────────────────────────────────────────────────────────────────


def _local_models(ctx: Any, held: list | None) -> tuple[list[dict], str]:
    """The models on this computer that answer a message. *held* is what Ollama holds now: the hub
    keeps its list for a few seconds, so one that just arrived is waited for and one that is gone
    is left out. None: Ollama is on another computer, and only the hub's list tells."""
    from agents.core.first_run import can_answer

    holds = {str(name) for name in held or []}
    for _ in range(8):
        found = ctx.client().get("/api/models/local")
        rows = [row for row in found.get("models") or [] if isinstance(row, dict)]
        if holds <= {str(row.get("id")) for row in rows if row.get("available")}:
            break
        time.sleep(POLL_SECONDS)
    return [row for row in rows if can_answer(row)
            and (held is None or row.get("provider") != "ollama" or row["id"] in holds)], str(found.get("active") or "")


def _model(ctx: Any) -> None:
    client = ctx.client()
    ctx.say("\nModel. Nerva needs a language model: one on this computer, or one at a provider that you have a key for.")
    while True:
        plan = client.get("/api/onboarding/model-plan")
        ollama, advice = plan.get("ollama") or {}, plan.get("recommendation") or {}
        elsewhere = ollama.get("reason") == "ollama_url_not_loopback"
        rows, active = _local_models(ctx, None if elsewhere else ollama.get("models") or [])
        if advice.get("model"):
            ctx.say(f"  For this computer: {_text(advice['model'])}, about {_text(advice.get('approx_gb'))} GB. "
                    f"{_text(advice.get('basis'))}")
        for number, row in enumerate(rows, 1):
            ctx.say(f"  {number}. {_text(row['id'])}  ({_text(row['provider'])}){'  in use now' if row['id'] == active else ''}")
        if not rows:
            ctx.say("  No model was found on this computer.")
        letters = "akl"
        if ollama.get("present"):
            letters += "d"
            ctx.say("  d. download a model with Ollama")
        elif elsewhere:
            ctx.say(f"  Ollama at {_text(ollama.get('url'))} is on another computer: get its models there, then type l.")
        else:
            ctx.say(f"  Ollama does not answer at {_text(ollama.get('url'))}. To install it, follow "
                    "https://ollama.com/download in another terminal, then type l.")
        ctx.say("  k. use a cloud provider with your key\n  a. LM Studio or Ollama listens at another address\n  l. look again")
        said = _pick(ctx, "Which one? (Enter leaves it as it is) ", len(rows), letters)
        if not said:
            return
        if said == "l":
            continue
        if said == "a":
            _address(ctx)
        elif said == "d":
            _download(ctx, _text(advice.get("model")))
        elif said == "k":
            if _provider(ctx, "model"):
                return _done(ctx, "model")
        else:
            row = rows[int(said) - 1]
            try:
                client.post("/api/models/local/switch", {"model": row["id"], "provider": row["provider"]})
            except HubError as exc:
                if exc.status in (401, 403):
                    raise
                _refused(ctx, f"{_text(row['id'])} was not chosen", exc)
                continue
            ctx.say(f"{_text(row['id'])} answers from now on.")
            return _done(ctx, "model")


def _address(ctx: Any) -> None:
    said = _pick(ctx, "1. Ollama  2. LM Studio, or a server like it (Enter goes back) ", 2)
    if not said:
        return
    name, field = (("Ollama", "ollama_url"), ("LM Studio", "lm_studio_url"))[int(said) - 1]
    address = _ask(ctx, f"Address of {name}, such as http://192.168.1.20:11434 (Enter goes back): ")
    if not address:
        return
    try:
        ctx.client().request("PUT", f"{INTEGRATIONS}/local", {field: address}, timeout=TEST_SECONDS)
        ctx.say("Saved.")
    except HubError as exc:
        if exc.status in (401, 403):
            raise
        _refused(ctx, "The address was not saved", exc)


def _download(ctx: Any, advised: str) -> None:
    client = ctx.client()
    model = _ask(ctx, f"Which model? (Enter for {advised}, - goes back) " if advised else "Which model? ") or advised
    if model in ("", "-"):
        return
    try:
        said = client.post("/api/onboarding/model-pull", {"model": model}, timeout=TEST_SECONDS) or {}
    except HubError as exc:
        if exc.status == 401:
            raise
        return _refused(ctx, "The download was not started", exc)
    if said.get("status") == "disabled" or said.get("enabled") is False:
        ctx.say("Nerva starts no download as it is shipped. Get it yourself in another terminal, then type l:\n"
                f"    ollama pull {_text(model)}")
        return
    if said.get("task_id") is not None and not _approve(ctx, said["task_id"]):
        return
    if (said.get("output") or {}).get("already_installed"):
        ctx.say("It is here already.")
        return
    shown = ""
    while True:
        pull = client.get("/api/onboarding/model-plan").get("pull") or {}
        job, waiting = pull.get("job") or {}, pull.get("waiting")
        if not waiting and job.get("status") != "running":
            break
        total, line = job.get("bytes_total") or 0, "waiting for the download to start"
        if not waiting:
            line = f"{_text(job.get('stage'))}" + (f" {100 * (job.get('bytes_completed') or 0) // total}%" if total else "")
        if line != shown:
            shown = line
            ctx.say(f"  {line}")
        time.sleep(POLL_SECONDS)
    ctx.say(f"{_text(model)} is here." if job.get("status") == "done" and job.get("model") == model
            else f"The download did not finish: {_text(job.get('reason') or 'the hub did not say why')}.")


def _approve(ctx: Any, task_id: Any) -> bool:
    """The card a download waits behind, as the approval list shows it, and the person's answer."""
    client = ctx.client()
    pending = (client.get("/autonomy/approvals") or {}).get("pending") or []
    card = next((row for row in pending if isinstance(row, dict) and row.get("id") == task_id), None)
    if card is None:
        ctx.say(f"It waits for your approval as task {task_id}: nerva approvals list")
        return False
    asked = card.get("payload") if isinstance(card.get("payload"), dict) else {}
    asked = asked.get("preview") if isinstance(asked.get("preview"), dict) else asked
    ctx.say(f"Nerva asks before it downloads. Task {task_id}: {_text(card.get('title'), 400)}")
    for name, value in asked.items():
        ctx.say(f"  {_text(name, 80)}: {_text(value, 400)}")
    agreed = _yes(ctx, "Download it?")
    client.post(f"/autonomy/tasks/{task_id}/decision", {"action": "accept" if agreed else "reject"})
    if not agreed:
        ctx.say("Not downloaded.")
    return agreed


# ── a provider with a key ─────────────────────────────────────────────────────


def _provider(ctx: Any, kind: str) -> bool:
    """Take a key, test it with the provider and use it. True once something is chosen."""
    client = ctx.client()
    if not carries_secrets(client.base_url):
        ctx.err.write("a key is sent only to a hub on this computer or over https\n")
        return False
    rows = [row for row in client.get(INTEGRATIONS).get("integrations") or [] if row.get("kind") == kind]
    for number, row in enumerate(rows, 1):
        ctx.say(f"  {number}. {_text(row['display_name'])}{'  (has a key)' if row['key']['set'] else ''}")
    said = _pick(ctx, "Which one? (Enter goes back) ", len(rows))
    if not said:
        return False
    row = rows[int(said) - 1]
    path, facts, key = f"{INTEGRATIONS}/{quote(row['id'], safe='')}", row.get("facts") or {}, row["key"]
    ctx.say(f"{_text(row['display_name'])} at {_text(facts.get('host'))}. It gets {_text(facts.get('receives'))}")
    for line in (facts.get("data_policy_note"), facts.get("price_note")):
        if line:
            ctx.say(f"  {_text(line, 500)}")
    if row.get("key_page"):
        ctx.say(f"  A key comes from {_text(row['key_page'])}")
    if key["editable"]:
        value = _secret(ctx, "Key (Enter uses the one that is set): " if key["set"] else "Key (Enter goes back): ")
        if not value and not key["set"]:
            return False
    else:
        value = ""
        ctx.say(f"  Its key is set outside Nerva ({_text(key.get('name'))}); that one is used.")
    try:
        if value:
            kept = _consented(ctx, lambda body: client.request("PUT", f"{path}/key", body, timeout=TEST_SECONDS), {"value": value})
            if kept is None:
                ctx.say("The key was not stored.")
                return False
            ctx.say("Stored, encrypted, in the hub." + (
                " It counts after a restart of Nerva." if kept.get("applied") == "next use" else ""))
        tested = (client.post(f"{path}/test", {}, timeout=TEST_SECONDS) or {}).get("test") or {}
        ctx.say(_text(tested.get("message"), 500))
        if tested.get("ok") is not True:
            if value and _yes(ctx, "Take the key out again?", otherwise=True):
                client.request("DELETE", f"{path}/key")
                ctx.say("Taken out.")
            return False
        wanted: dict = {}
        if kind == "model":
            usual = _text(row.get("chosen_model") or row.get("default_model"))
            model = _ask(ctx, f"Which model? (Enter for {usual}) " if usual else "Which model? (its ID; Enter goes back) ") or usual
            if not model:
                return False
            wanted = {"model": model}
        used = _consented(ctx, lambda body: client.post(f"{path}/use", body, timeout=TEST_SECONDS), wanted)
    except HubError as exc:
        if exc.status in (401, 403):
            raise
        _refused(ctx, f"{_text(row['display_name'])} is not in use", exc)
        return False
    if used is None:
        ctx.say("It was not chosen.")
        return False
    ctx.say(f"Nerva uses {_text(row['display_name'])}" + (f" with {_text(used.get('model') or wanted['model'])}" if wanted else "") + " from now on.")
    return True


# ── channels, tools, features, approvals ──────────────────────────────────────


def _channels(ctx: Any) -> None:
    from . import channels

    row = channels._telegram(ctx)
    ctx.say("\nTelegram. With a bot of your own you talk to Nerva from your phone. It is optional.")
    ctx.say(f"  Now: {_text(channels._connection(row))}")
    if not _yes(ctx, "Connect a bot now?" if not row.get("running") else "Set it up again?"):
        return
    asked = argparse.Namespace(channel="telegram", token_stdin=False, proxy_stdin=False, no_proxy=False,
                               owner_id=None, json=False)
    while True:
        try:
            if channels._setup(asked, ctx) == 0:            # it says itself what became of it
                return
        except EOFError:
            raise _Ended from None
        except HubError as exc:
            if exc.status in (401, 403) or isinstance(exc, HubUnavailable):
                raise
            _refused(ctx, "The bot was not connected", exc)
        if not _yes(ctx, "Try again?"):
            return


def _tool_rows(ctx: Any) -> list[dict]:
    """The tools a person can judge: with an account, a key or neither. Telegram has its own section."""
    from agents.core.plugins.honesty import OFFERED

    rows = [row for row in ctx.client().get("/plugins").get("plugins") or [] if isinstance(row, dict)
            and row.get("id") in OFFERED - {"telegram"}]
    return sorted(rows, key=lambda row: str(row.get("name")))


def _tool_state(row: dict) -> tuple[str, str]:
    verdict = row.get("honesty") or {}
    if not row.get("enabled"):
        return "off", ""
    if verdict.get("status") == "live":
        return "ready", ""
    needs = "; ".join(str(item) for item in verdict.get("needs") or [])
    return "not connected", f"needs {needs}" if needs else str(verdict.get("reason") or "")


def _tools(ctx: Any) -> None:
    ctx.say("\nTools. Each one is optional; the ones that need an account do nothing until they have it.")
    while True:
        rows = _tool_rows(ctx)
        for number, row in enumerate(rows, 1):
            state, why = _tool_state(row)
            ctx.say(f"  {number}. {_text(row.get('name'))}: {state}{', ' + _text(why) if why else ''}")
        said = _pick(ctx, "A number switches one on or off, s gives web search a key (Enter goes on) ", len(rows), "s")
        if not said:
            return
        if said == "s":
            _provider(ctx, "search")
            continue
        row = rows[int(said) - 1]
        try:
            now = ctx.client().request("PUT", f"/plugins/{quote(str(row['id']), safe='')}/toggle") or {}
        except HubError as exc:
            if exc.status in (401, 403):
                raise
            _refused(ctx, f"{_text(row.get('name'))} was not switched", exc)
            continue
        ctx.say(f"{_text(row.get('name'))} is {'on' if now.get('enabled') else 'off'} now.")


#: The words of the first-run window (frontend/src/panels/first-run-steps.tsx).
_POSTURES = {
    "off": ("the cautious one", "what Nerva starts with; it switches no extra memory or learning on"),
    "companion_wave1": ("companion", "it remembers across conversations, learns from them and keeps a personality"),
    "design_partner": ("design partner", "the same as companion, for the people who test Nerva with us"),
}


def _features(ctx: Any) -> None:
    state = ctx.client().get("/api/onboarding/wizard").get("product_posture") or {}
    rows = state.get("available") or []
    ctx.say("\nHow much of Nerva is on.")
    for number, row in enumerate(rows, 1):
        name, what = _POSTURES.get(row.get("name"), (row.get("label"), row.get("description")))
        ctx.say(f"  {number}. {_text(name)}{' (now)' if row.get('name') == state.get('name') else ''}: {_text(what)}")
    said = _pick(ctx, "Which one? (Enter leaves it as it is) ", len(rows))
    if said:
        try:
            got = ctx.client().post("/api/onboarding/posture", {"posture": rows[int(said) - 1]["name"]})
        except HubError as exc:
            if exc.status in (401, 403):
                raise
            return _refused(ctx, "Nothing was changed", exc)
        moved = [row for row in got["settings"] if row["changed"]]
        ctx.say("Saved. " + ("These settings changed:" if moved else "No setting changed."))
        for row in moved:
            ctx.say(f"  {_text(row['name'])}: {'not set' if row['before'] is None else _text(row['before'])} -> {_text(row['after'])}")
        if got["posture"] != got["saved"]:
            ctx.say("It is not in effect: safe mode keeps the cautious one until a normal start.")
    _done(ctx, "product_posture")


_MODES = (("auto", "reads, and actions that can be undone, run; the others wait for you"),
          ("ask", "everything that changes something waits for you"),
          ("off", "nothing runs by itself, and work it would start on its own is paused"))


def _approvals(ctx: Any) -> None:
    now = ctx.client().get("/autonomy/mode").get("mode")
    ctx.say("\nWhen Nerva has to ask you first.")
    for number, (name, what) in enumerate(_MODES, 1):
        ctx.say(f"  {number}. {name}{' (now)' if name == now else ''}: {what}")
    said = _pick(ctx, "Which one? (Enter leaves it as it is) ", len(_MODES))
    if said:
        try:
            ctx.client().post("/autonomy/mode", {"mode": _MODES[int(said) - 1][0]})
        except HubError as exc:
            if exc.status in (401, 403):
                raise
            return _refused(ctx, "The choice is not in effect", exc)
        ctx.say("Saved.")
    _done(ctx, "autonomy")


# ── the first task and the table ──────────────────────────────────────────────


def _first_task(ctx: Any, screen: dict) -> bool | None:
    """Have the model do one small task. None: the person did not want it."""
    task = next(row for row in screen["first_actions"] if row.get("key") == "first_task")
    model = screen["model"]
    ctx.say(f"\nA first task for {_text(model.get('selected_model'))} ({_text(model.get('selected_provider'))}). "
            f"{_text(task['ask'], 500)}\n  {_text(task['note'], 2000)}")
    if not _yes(ctx, "Send it?", otherwise=True):
        return None
    ctx.say("Working. The first answer can take a while: the model may have to load.")
    try:
        said = ctx.client().post("/chat", {"message": f"{task['ask']}\n\n{task['note']}"}, timeout=TASK_SECONDS)
        for line in str(said.get("reply") or "").splitlines():
            ctx.say(f"  {_text(line, 2000)}")
        ctx.client().post(FUNNEL, {"step": "test_chat", "event": "complete", "session_id": said.get("session_id")})
    except HubError as exc:
        if exc.status in (401, 403):
            raise
        _refused(ctx, "The first task is not done", exc)
        return False
    return True


def _table(ctx: Any) -> dict:
    """What works now, each row read from the hub: ``{"ready", "missing", "rows"}``."""
    screen = _screen(ctx)
    install, model = screen["install"], screen["model"]
    chat = _can_chat(screen)
    rows = [("Nerva", "ready" if install.get("ready") else "starting", f"version {install.get('version')}")]
    named = f"{model.get('selected_model')} ({model.get('selected_provider')})" if model.get("selected_model") else ""
    hint = str((screen.get("wizard") or {}).get("hint") or "")
    if chat and model.get("ready") is not True:
        named += ", loads with the next message" if model.get("ready") is False else "; its server does not say whether it is loaded"
    rows.append(("Model", "ready" if chat else "not ready", named if chat else hint or named))
    done = "test_chat" in _completed(screen)
    rows.append(("First task", "done" if done else "not done", "" if done else "nerva setup --quick runs it"))
    try:
        mode = ctx.client().get("/autonomy/mode").get("mode")
        rows.append(("Asking first", str(mode), dict(_MODES).get(mode, "")))
    except HubError as exc:
        if exc.status in (401, 403):
            raise
        rows.append(("Asking first", "unknown", exc.reason))
    for row in screen["starter_outcomes"]:
        rows.append((str(row["title"]), "ready" if row["status"] == "live" else "not ready", str(row["setup"] or "")))
    words = {"connected": "connected", "set_up": "set up", "disconnected": "not connected"}
    for row in screen["optional_integrations"]:
        rows.append((str(row["name"]), words[row["state"]], str(row["reason"] or "")))
    seen = {row["name"] for row in screen["optional_integrations"]}
    for row in _tool_rows(ctx):
        if row.get("name") not in seen:
            rows.append((str(row.get("name")), *_tool_state(row)))
    missing = [name for name, state, _why in rows[:2] if state != "ready"]
    return {"ready": not missing, "missing": missing,
            "rows": [{"name": _text(name), "state": _text(state), "detail": _text(why, 400)} for name, state, why in rows]}


def _say_table(ctx: Any, table: dict) -> None:
    ctx.say("\nWhat works now")
    wide = max(len(row["name"]) for row in table["rows"])
    for row in table["rows"]:
        ctx.say(f"  {row['name']:<{wide}}  {row['state']:<13}  {row['detail']}".rstrip())
    if table["ready"]:
        ctx.say("Nerva can answer. Talk to it here with nerva chat -i; nerva setup changes any of this.")
    else:
        ctx.say(f"Nerva cannot answer yet. Missing: {', '.join(table['missing'])}. nerva setup model goes on from here.")


# ── the verb ──────────────────────────────────────────────────────────────────


def _missing(name: str, screen: dict, ctx: Any) -> bool:
    """Whether ``--quick`` still has to ask for section *name*."""
    done = _completed(screen)
    if name == "model":
        return not _can_chat(screen)
    if name == "channels":
        return next(row for row in screen["optional_integrations"] if row["id"] == "telegram")["state"] != "connected"
    if name == "tools":
        return not any(row.get("id") == "websearch" and _tool_state(row)[0] == "ready" for row in _tool_rows(ctx))
    return {"features": "product_posture", "approvals": "autonomy"}[name] not in done


_ASK: dict[str, Callable[[Any], None]] = {"model": _model, "channels": _channels, "tools": _tools,
                                          "features": _features, "approvals": _approvals}


def _wizard(ns: argparse.Namespace, ctx: Any) -> bool:
    """Ask the questions. False: the first task was tried and the model did not do it."""
    ctx.client().get(INTEGRATIONS)             # the owner's: another person is turned away before the first question
    ctx.say("Setting up Nerva. Enter skips a question, or gives the answer in capitals; what you finish is saved at once. Ctrl-C stops.")
    if not ns.section and "intro" not in _completed(_screen(ctx)):
        _done(ctx, "intro")
    for name in (ns.section,) if ns.section else _ASK:
        if ns.quick and not _missing(name, _screen(ctx), ctx):
            ctx.say(f"{name}: nothing is missing.")
        else:
            _ASK[name](ctx)
    screen = _screen(ctx)
    if ns.section in (None, "model") and _can_chat(screen) and "test_chat" not in _completed(screen):
        return _first_task(ctx, screen) is not False
    return True


def run(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE

    checks, worked = ns.section == "check", True
    if checks and ns.quick or ns.json and not checks:
        ctx.err.write("--quick goes with the questions, and --json with nerva setup check\n")
        return EXIT_USAGE
    if not checks:
        if not _interactive(ctx):
            ctx.err.write("nerva setup asks questions, so it needs a terminal (with ssh: ssh -t). In a script use "
                          "nerva config set, nerva channels setup telegram --token-stdin and nerva setup check --json.\n")
            return EXIT_USAGE
        try:
            if code := _hub(ctx):
                return code
            worked = _wizard(ns, ctx)
        except _Ended:
            ctx.err.write("\nThe terminal gave no more answers. What was finished is saved; nerva setup goes on from there.\n")
            return EXIT_FAILED
    table = _table(ctx)
    if not worked:                              # there is a model, and it does not do what it is asked
        table.update(ready=False, missing=[*table["missing"], "a first task that works"])
    if ns.json:
        ctx.dump(table)
    else:
        _say_table(ctx, table)
    return EXIT_OK if table["ready"] else EXIT_FAILED


__all__ = ["SECTIONS", "register", "run"]
