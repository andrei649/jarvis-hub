"""prompt_builder.py — AUD-13 PromptBuilder collaborator extracted from Orchestrator.

Centralizes per-agent prompt context assembly (skills catalog, category index,
session skill carry, and ``/<bundle>`` turn loads) behind narrow, testable methods
without holding stateful back-references into ``Orchestrator``.
"""
from __future__ import annotations

import logging
from typing import Any

from .action_origin import current_action_origin
from .llm.model_config import agent_model
from .skills import bundles as skill_bundles
from .skills import project_skills

logger = logging.getLogger("jarvis.prompt_builder")


def _principal() -> Any:
    try:
        from .orchestrator import current_principal

        return current_principal()
    except Exception:
        return None


def _index_label(skill: Any, name: str) -> str:
    from .skills.loader import _catalog_text

    return _catalog_text(getattr(skill, "name", name), 64)


class PromptBuilder:
    """Assembles per-agent prompt context and final prompt strings (AUD-13)."""

    @staticmethod
    def agent_default_model(orch: Any, agent_id: str, agent: Any) -> str:
        """The model of *agent* before the router binds one: the one rule for the plain chat
        (``Agent.default_model``) and the streamed one (``Orchestrator._agent_default_model``)."""
        llm_router = getattr(agent, "llm_router", None) or getattr(orch, "llm_router", None)
        if agent_id == "howard" and hasattr(llm_router, "get_howard_model"):
            return llm_router.get_howard_model()
        return agent_model(getattr(agent, "config", None))

    @classmethod
    def skills_prompt_context(cls, orch: Any, agent: Any, context: dict | None) -> dict:
        """Return copied intent context enriched with visible skills and carried skills."""
        merged = dict(context or {})
        get_setting = getattr(orch, "get_setting", None)
        skills_enabled = get_setting("llm.skills_in_prompt", True) if callable(get_setting) else True
        if "skills" in merged or not skills_enabled:
            return merged
        loader = project_skills.turn_view(getattr(orch, "skills", None))    # H343
        catalog = getattr(loader, "prompt_catalog", None)
        if not callable(catalog):
            return merged
        from .skills import visibility as skill_visibility

        agent_id = getattr(agent, "id", None)
        runtime = getattr(orch, "agent_tool_runtime", None)
        probe = getattr(runtime, "offered_names", None)
        try:
            offer = frozenset(probe(agent_id)) if callable(probe) else None
        except Exception:
            offer = None
        token = skill_visibility.bind_offer(offer)
        index = ""
        try:
            rows = catalog(agent_id)
            build_index = getattr(loader, "prompt_index", None)
            if callable(build_index):
                try:
                    index = build_index(agent_id)
                except Exception:
                    logger.warning(
                        "skills index for the prompt failed; the flat rows stand",
                        exc_info=True,
                    )
                    index = ""
        except Exception:
            logger.warning("skills catalog for the prompt failed closed", exc_info=True)
            return merged
        finally:
            skill_visibility.reset_offer(token)
        if rows:
            merged["skills"] = rows
        if isinstance(index, str) and index:
            merged["skills_index"] = index
        listed = {row.get("skill") for row in rows or () if isinstance(row, dict)}
        known = getattr(loader, "skills", None)
        for name, skill in (known.items() if isinstance(known, dict) else ()):
            # H379: a skill written on this hub or imported can describe itself in any
            # agent's words, so its row is not one of the hub's fixed notes.
            if getattr(skill, "external", True) and (name in listed or _index_label(skill, name) in str(index or "")):
                from .llm.auxiliary_routes import note_other_source

                note_other_source()
                break
        try:
            from .context_compressor import window_for
            from .skills.template_vars import SETTING as TEMPLATE_VARS_SETTING
            from .skills.tools import LEDGER, carry_budget, guest_on_shared_session

            on_shared = getattr(orch, "on_shared_session", None)
            shared = bool(on_shared()) if callable(on_shared) else False
            if guest_on_shared_session(shared, current_action_origin(), _principal()):
                carried = ""
            else:
                try:
                    model_fn = getattr(orch, "_agent_default_model", None)
                    model_name = (
                        model_fn(str(agent_id or ""), agent)
                        if callable(model_fn)
                        else cls.agent_default_model(orch, str(agent_id or ""), agent)
                    )
                    window = window_for(model_name)
                except Exception:
                    window = None
                tpl_vars = get_setting(TEMPLATE_VARS_SETTING, {}) if callable(get_setting) else {}
                carried = LEDGER.carry_block(
                    str(getattr(orch, "session_id", "") or ""),
                    str(agent_id or ""),
                    loader,
                    template_vars=tpl_vars,
                    max_bytes=carry_budget(window),
                )
        except Exception:
            logger.warning("loaded-skills carry failed; none carried", exc_info=True)
            carried = ""
        if carried:
            merged["skills_loaded"] = carried
        return merged

    @classmethod
    def _load_options(cls, orch: Any, agent_id: str, agent: Any) -> dict:
        """What the read of a loaded skill is given: the session, the variables and the room."""
        from .context_compressor import window_for
        from .skills.template_vars import SETTING as TEMPLATE_VARS_SETTING

        try:
            model_fn = getattr(orch, "_agent_default_model", None)
            model_name = (
                model_fn(agent_id, agent)
                if callable(model_fn)
                else cls.agent_default_model(orch, agent_id, agent)
            )
            window = window_for(model_name)
        except Exception:
            window = None
        get_setting = getattr(orch, "get_setting", None)
        return {
            "session": str(getattr(orch, "session_id", "") or ""),
            "template_vars": get_setting(TEMPLATE_VARS_SETTING, {}) if callable(get_setting) else {},
            "max_bytes": skill_bundles.load_budget(window),
            "environment_registry": getattr(orch, "code_environment", None),
            "principal_tag": _principal(),
            "current_loader": lambda: project_skills.turn_view(getattr(orch, "skills", None)),
        }

    @classmethod
    def place_skills_block(cls, orch: Any, agent_id: str) -> str:
        """The skills the owner set for the channel, chat or topic of this turn (H114), or ``""``.
        One that is not read is named to the owner once in a conversation; the turn goes on."""
        from . import session_runtime
        from .turn_notices import record_turn_notice

        frame = session_runtime.current()
        if frame is None or not frame.skills:
            return ""
        loader = project_skills.turn_view(getattr(orch, "skills", None))
        try:
            options = cls._load_options(orch, agent_id, (getattr(orch, "agents", None) or {}).get(agent_id))
            if frame.looking or getattr(_principal(), "admin", None) is not True:
                options["environment_registry"] = None      # a guest's turn is given no variable
            block, read, left_out = skill_bundles.place_block(frame.skills, frame.channel, loader, agent_id, **options)
        except Exception:
            logger.warning("the skills set for a channel could not be read", exc_info=True)
            block, read, left_out = "", (), [(name, "it could not be read") for name in frame.skills]
        fresh = [name for name in read if not any(name in names for names in frame.skills_read.values())]
        frame.skills_read[agent_id] = read
        for name in () if frame.looking else fresh:      # a skill in use is not put away as unused (H354)
            loader.note_usage(name, "view")
        told = orch.__dict__.setdefault("_place_skills_told", {})
        news = [(name, why) for name, why in left_out
                if why != skill_bundles.OTHER_AGENTS and (frame.session, agent_id, name, why) not in told]
        if news and record_turn_notice(f"place_skills:{agent_id}", "Not loaded, though set for this place: "
                                       + "; ".join(f"{name} ({why})" for name, why in news) + "."):
            told.update(dict.fromkeys((frame.session, agent_id, name, why) for name, why in news))
            while len(told) > 4096:
                told.pop(next(iter(told)))
        if read and frame.verbosity == "detailed":
            record_turn_notice("place_skills_read", f"Skills set for this place: {', '.join(read)}.")
        return block

    @classmethod
    def bundle_prompt_block(cls, orch: Any, agent: Any) -> str:
        """Render the owner's ``/<bundle>`` turn load for *agent*, or ``""``."""
        load = skill_bundles.current_load()
        if load is None:
            return ""
        agent_id = str(getattr(agent, "id", "") or "")
        try:
            block = skill_bundles.turn_block(
                project_skills.turn_view(getattr(orch, "skills", None)),
                agent_id,
                **cls._load_options(orch, agent_id, agent),
            )
        except Exception:
            logger.warning("skill bundle load failed; none loaded", exc_info=True)
            block = ""
        if (load.single or skill_bundles.preload_skills()) and not block:
            raise skill_bundles.SkillUnavailable()
        return block

    @classmethod
    def prompt_context(cls, orch: Any, agent: Any, context: dict | None) -> dict:
        """The per-agent prompt context of a turn in either chat mode: ``skills_prompt_context``,
        with this turn's ``/<bundle>`` load (H026) ahead of the session's carried skills."""
        merged = cls.skills_prompt_context(orch, agent, context)
        loaded = cls.bundle_prompt_block(orch, agent)
        if not loaded:
            return merged
        merged = dict(merged)
        carried = merged.get("skills_loaded")
        merged["skills_loaded"] = "\n\n".join(
            block for block in (loaded, carried if isinstance(carried, str) else "") if block
        )
        return merged

    @classmethod
    def build_agent_prompt(cls, orch: Any, agent: Any, text: str, context: dict | None) -> str:
        build_prompt = getattr(agent, "build_prompt", None)
        if callable(build_prompt):
            ctx_fn = getattr(orch, "_prompt_context", None)
            resolved_ctx = (
                ctx_fn(agent, context or {})
                if callable(ctx_fn)
                else cls.prompt_context(orch, agent, context)
            )
            return build_prompt(text, resolved_ctx)
        name = getattr(agent, "name", "agent")
        return f"User said: {text}\nRespond as {name}."


__all__ = ["PromptBuilder"]
