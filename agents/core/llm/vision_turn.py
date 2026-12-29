"""Read-only selection of the active agent's image-turn route."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from hashlib import sha256

from agents.core.validation import is_valid_session_id


@dataclass(frozen=True)
class SelectedImageTurn:
    session_id: str
    agent_id: str
    prompt_digest: str
    history_digest: str
    backend: object
    model: str
    route: str
    prompt: str = field(repr=False)


def history_fingerprint(orch, session_id: str) -> str:
    """Fingerprint the entire in-process transcript, its session instance and its revision.

    Not the list object: an idle conversation that left memory and was read back unchanged
    (H061) is the same conversation, and an open review of it stays good."""
    conversation = orch.memory.conversation
    turns = conversation.sessions.get(session_id)
    if turns is None:
        raise ValueError("image session unavailable")
    state = (conversation.instances.get(session_id), conversation.revisions.get(session_id, 0),
             [turn.to_dict() for turn in turns])
    encoded = json.dumps(state, ensure_ascii=False, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return sha256(encoded).hexdigest()


async def prepare_selected_image_turn(
    orch, *, question: str, agent_id: str, session_id: str
) -> SelectedImageTurn:
    """Select from the prompt an image turn would use, without sending or saving it."""
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError("invalid image question")
    if not is_valid_session_id(session_id):
        raise ValueError("invalid image session")
    if agent_id not in orch.agents:
        raise ValueError("unknown image agent")
    from agents.core.foreign_history import render_turn, status
    from agents.core.llm.hybrid_router import LocalBackendUnavailableError
    origin = status(orch.checkpoints, session_id)
    if origin.tainted:
        # Image selection has a separate binding/approval flow. Until it carries
        # foreign ancestry end to end, refuse rather than rely on a missing
        # orchestrator principal bind in the admin-guarded composer route.
        raise ValueError("foreign image history is unavailable")

    # H061: the fingerprint reads the transcript in memory; one let go while idle comes back.
    reload_evicted = getattr(orch.memory.conversation, "reload_evicted", None)
    if callable(reload_evicted):
        await reload_evicted(session_id)

    # Orchestrator's session is request-local. Restore both context variables even
    # when prompt construction or route selection raises.
    from agents.core import session_runtime
    from agents.core.orchestrator import Orchestrator, _active_session, _session_is_shared
    from agents.core.skills.tools import bind_carry_preview, reset_carry_turn

    session_token = _active_session.set(session_id)
    shared_token = _session_is_shared.set(session_id == orch._session_id_default)
    # H326: a selection, built once to issue the review and again to consume it, so the
    # loaded-skills carry renders without counting a turn: both builds see the same carry
    # and the prompt digests match, and the live session's ledger is left as it was.
    carry_token = bind_carry_preview()
    try:
        history_digest = history_fingerprint(orch, session_id)
        window = int(orch.get_setting("memory.context_window", 6))
        # Ordinary streaming saves the proposed user turn before fetching its
        # last N turns, then removes that turn from the rendered prompt.
        prior_turns = max(0, window - 1)
        # H076: the prompt and the route both follow this conversation's choices. The send
        # time would change the reviewed prompt from one build to the next, so it is left out.
        with session_runtime.peek(orch, channel="web", session=session_id) as choices:
            choices.stamps = False
            rows = await orch.memory.get_history(session_id, last_n=prior_turns) if prior_turns else []
            # As in any other turn, a request asked before and never answered is there once (D44).
            history = Orchestrator._without_current_message(
                orch, "\n".join(render_turn(row, tainted=origin.tainted) for row in rows), question)
            intent = await orch.router.classify_deterministic(question, orch.agents)
            runtime = orch._runtime_state_block() + orch._language_block() + orch._data_grounding_block({})
            turn_text = await orch._build_agent_turn_text(
                agent_id, question, history=history, runtime_block=runtime, freeze_core=False
            )
            prompt = orch._build_agent_prompt(orch.agents[agent_id], turn_text, intent.context)
            prompt = Orchestrator._resumed_prompt(orch.checkpoints.load(agent_id, session_id), question, prompt)
            try:
                backend, model, route = orch.llm_router.select_backend(agent_id, prompt)
            except LocalBackendUnavailableError as exc:
                raise ValueError("no model may answer this image turn") from exc
        if history_fingerprint(orch, session_id) != history_digest:
            raise ValueError("image history changed during selection")
        return SelectedImageTurn(
            session_id=session_id,
            agent_id=agent_id,
            prompt_digest=sha256(prompt.encode("utf-8")).hexdigest(),
            history_digest=history_digest,
            backend=backend,
            model=model,
            route=route,
            prompt=prompt,
        )
    finally:
        reset_carry_turn(carry_token)
        _session_is_shared.reset(shared_token)
        _active_session.reset(session_token)
