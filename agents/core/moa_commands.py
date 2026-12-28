"""``/moa``: one question answered by a Mixture-of-Agents preset (H375, H599).

``/moa council which one?`` asks the preset ``council`` for this message only; the preset's
advisors answer at once and its writer makes one reply of them. The next message goes where it
went before. ``/moa`` lists the presets, and ``/moa last`` shows what each advisor said to the
last question of this conversation. The owner's command: it chooses who is asked, and may cost
several models' prices. A conversation is set to a preset with ``/model moa:council``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from . import session_runtime as runtime
from .plan_commands import TurnRewrite
from .runtime_commands import choose_committee

MOA_USAGE = "[<preset>] <question> | last"
_MAKE_ONE = "Make one in Admin → MoA Committees, or with `nerva moa set <name> --proposers a,b --aggregator c`."


def _row(preset: Any, active: str | None) -> str:
    from .llm.committee_budget import limit_words

    where = "local-only" if preset.local_only else "local" if preset.is_pure_local else "asks cloud models"
    said = f" — {preset.description}" if preset.description else ""
    return (f"- {preset.name}{' (active for the whole hub)' if preset.name == active else ''}{said}: "
            f"{', '.join(preset.proposers)} advise, {preset.aggregator} writes; {where}, "
            f"{preset.timeout_s:g} s for each model, and "
            f"{limit_words(preset.max_seconds, preset.max_output_tokens, preset.max_cost_usd)}")


def _last(session: str) -> str:
    from .llm.moa import describe, last_run, member_label

    run = last_run(session)
    if run is None:
        return "No preset has answered in this conversation since the hub started. What advisors say is not saved."
    parts = [describe(run)]
    parts += [f"[M{one['mark']}] {member_label(one['spec'], one['model'])}:\n{one['text']}" for one in run["said"]]
    return "\n\n".join(parts)


async def moa_command(ctx: Any):
    from .commands import note_outside_words
    from .llm.moa import get_active_preset_name, list_presets

    words = (ctx.args or "").strip()
    presets, active = await asyncio.to_thread(lambda: (list_presets(), get_active_preset_name()))
    names = {preset.name: preset for preset in presets}
    first, rest = [*words.split(None, 1), "", ""][:2]
    if not words or words.lower() in ("list", "status"):
        if not presets:
            return f"There are no presets of several models yet. {_MAKE_ONE}"
        return "\n".join(["Presets of several models:", *(_row(preset, active) for preset in presets),
                          f"Ask one: /moa {presets[0].name} <question>. For every message here: "
                          f"/model moa:{presets[0].name}. What each model said last: /moa last."])
    if words.lower() == "last" and "last" not in names:
        note_outside_words()                        # another model's words, quoted
        return _last(str(getattr(ctx.orch, "session_id", None) or ""))
    name = first.removeprefix("moa:")
    question = rest
    if name in names and not question:
        return f"{_row(names[name], active)}\nAsk it: /moa {name} <question>"
    if name not in names:
        if not presets:
            return f"There are no presets of several models yet. {_MAKE_ONE} Nothing was sent."
        name, question = active or (presets[0].name if len(presets) == 1 else ""), words
        if not name:
            return (f"Which preset? Put its name first: {', '.join(names)}. As in /moa {presets[0].name} <question>. "
                    "Nothing was sent.")
    try:
        choice = await choose_committee(ctx.orch, name)
    except runtime.RuntimeChoiceError as exc:
        return str(exc).replace("Not set: ", "moa:" + name + " was not asked: ", 1).replace("Nothing changed.", "Nothing was sent.")
    if not runtime.ask_with(choice):
        return "/moa is typed as a message of its own. Nothing was sent."
    return TurnRewrite(prompt=question, reply=f"Asking moa:{name}.", task=question)
