"""Which kinds a call can name when it chooses one at run time, and how a kind is judged.

``tests/support/task_kind_producers.py`` reads the kinds from the source. What it cannot work
out there is accounted for here by name, with the kinds or with the reason there are none to
list. Used by ``test_action_auth_matrix.py`` and ``test_mediate_desktop_and_speak_cards.py``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from importlib import import_module
from unittest import mock

from tests.support.task_kind_producers import Site


def _registered(module, name):
    return lambda: getattr(import_module(module), name)


def _tools(names):
    return {f"toolrpc.{name}" for name in names}


def _irreversible_kinds():
    from agents.core.autonomy import irreversible

    return irreversible.kinds()


def _remediations():
    from agents.core.autonomy import observer

    # A restart is offered only for a program that is installed, so this one is said to be.
    with mock.patch.object(observer.shutil, "which", return_value="x"):
        (signal,) = observer.ServiceProbe([observer.ServiceSpec("web", 1, restart_cmd="x")], checker=lambda *_a: False)()
    return {signal.remediation.kind}


def _media_kinds():
    from agents.core.media_gen import KINDS

    return {f"media.{kind}" for kind in KINDS}


def _brokered(module, name):
    def kinds():
        broker = getattr(import_module(module), name)
        return {target["kind"] for target in broker(enqueue=lambda *a, **k: 1).targets()}
    return kinds


def _file_tools():
    from agents.core.file_tools import FILE_TOOL_SPECS

    return _tools(name for name, spec in FILE_TOOL_SPECS.items() if spec["gated"])


def _a2a_tools():
    from agents.core.a2a_outbound import SENDING_TOOLS

    return _tools(SENDING_TOOLS)


_SKILL_KINDS = _registered("agents.core.acquisition.promotion", "SKILL_KERNEL_KINDS")
_CHECKPOINT_KINDS = _registered("agents.core.checkpoint_controller", "CHECKPOINT_KINDS")

#: Calls that choose their kind while they run (``Site.key``), and every kind they can choose.
CHOSEN_AT_RUN_TIME: dict[str, Callable[[], Iterable[str]]] = {
    # Of the tools of that loop, only the sending ones are gated.
    "agents/core/a2a_outbound.py::register_a2a_tools [toolrpc.{tool}]": _a2a_tools,
    "agents/core/autonomy/irreversible.py::enqueue [kind]": _irreversible_kinds,
    "agents/core/autonomy/observer.py::ProactiveObserver._submit [rem.kind]": _remediations,
    "agents/core/autonomy_coordinator.py::AutonomyCoordinator._wire_agent_tool_runtime"
    "._file_mutation_intake ['toolrpc.' + name]": _file_tools,
    # Any other kind is denied there.
    "agents/core/channels/telegram.py::TelegramChannel.file_verdict [kind]":
        _registered("agents.core.channels.telegram", "FILE_KINDS"),
    "agents/core/checkpoint_controller.py::CheckpointController.execute [task.kind]": _CHECKPOINT_KINDS,
    # The names come from the MCP servers the owner connects, so none is known here: the queue
    # asks the running tool server (test_mediate_remaining_producers.py).
    "agents/core/mcp/model_bridge.py::MCPModelBridge.sync [toolrpc.{name}]": set,
    "agents/core/media_gen.py::MediaGenManager._queue_cloud [f'media.{kind}']": _media_kinds,
    # The gate factory and the curator's gate refuse any other kind.
    "agents/core/skills/curator_authority.py::curator_authorize.authorize [kind]": _SKILL_KINDS,
    "agents/core/skills/umbrella.py::_cross [kind]": _SKILL_KINDS,
    "agents/core/social.py::SocialBroker.request [kind]": _brokered("agents.core.social", "SocialBroker"),
    "agents/core/writeback.py::WriteBackBroker.request [kind]":
        _brokered("agents.core.writeback", "WriteBackBroker"),
}

#: Calls that pass on a kind somebody else named, or no kind at all. A queue under ``enforce``
#: refuses an unclassified one at intake.
PASSED_ON: dict[str, str] = {
    "agents/core/autonomy/company_supervisor.py::CompanySupervisor._arrange []":
        "a step of the goal the owner approved",
    "agents/core/autonomy/jobs.py::JobRunner._task [str(action['kind'])]": "the kind written in the owner's job",
    "agents/core/autonomy_coordinator.py::AutonomyCoordinator._governed_enqueue []": "the brokers' intake",
    "agents/core/autonomy_coordinator.py::AutonomyCoordinator._submit_job_task []": "the jobs' intake",
    "agents/core/capability_actions.py::CapabilityActionAPI.perform [action_kind]":
        "the kind of a capability manifest; a test holds those to ACTION_REGISTRY",
    "agents/core/hub_update_apply.py::_update_effect_check [task.kind]":
        "an approved update or rollback card, asked again before its effect",
    "agents/core/learning/direct_memory.py::_long_run [rec['id']]": "a thread pool, not the queue",
    "agents/core/observability/acquisition_reality.py::_run_s2.kernel_gate [str(payload.get('kind', ''))]":
        "a check that asks a kernel of its own about the kind of the real skill gate",
    "agents/core/observability/reality_harness.py::_probe_custom_endpoint_owner_receipt_unavailable.kernel"
    " [action.kind]": "a check that repeats the action it was given",
    "agents/core/routers/autonomy.py::autonomy_submit [body.kind.strip()]": "the kind the administrator posted",
    "agents/core/routers/multimodal.py::media_generate [options]":
        "the image runtime's own submit, whose card is a site of its own",
    "agents/core/tool_rpc.py::ToolRPCServer._handle [f'toolrpc.{name}']":
        "each gated tool, found where it registers",
}


def kinds_of(sites: Iterable[Site]) -> dict[str, str]:
    """Every kind *sites* can name, with the first place that names it."""
    kinds: dict[str, str] = {}
    for site in sites:
        chosen = CHOSEN_AT_RUN_TIME.get(site.key)
        for kind in chosen() if chosen else site.kinds or ():
            kinds.setdefault(kind, f"{site.where}:{site.line}")
    return kinds


def unclassified(sites: Iterable[Site]) -> dict[str, str]:
    """The kinds of *sites* the queue has no classification for, with where each is named. It
    projects a tool's card (``toolrpc.file_write``) onto the registered effect behind it."""
    from agents.core.autonomy.queue import _canonical_mediation_classification as classification

    return {kind: where for kind, where in kinds_of(sites).items() if classification(kind) is None}


def unaccounted(sites: Iterable[Site]) -> list[str]:
    """The run-time choices nobody has said the kinds of."""
    return sorted({f"{site.key}, line {site.line}" for site in sites if site.kinds is None
                   and site.key not in CHOSEN_AT_RUN_TIME and site.key not in PASSED_ON})


def unclassified_handlers(sites: Iterable[Site], named: Iterable[str]) -> dict[str, str]:
    """The handler names of *sites* that begin no classified kind of *named* or the registry: a
    handler for ``social`` runs ``social.x.post``."""
    from agents.core.kernel.registry import ACTION_REGISTRY

    known = {*named, *ACTION_REGISTRY}
    return {kind: where for kind, where in unclassified(sites).items()
            if not any(other.startswith(kind) for other in known - {kind})}


def findings(tasks: Iterable[Site], actions: Iterable[Site], handlers: Iterable[Site]) -> list[str]:
    """What a maintainer has to settle: each kind that is neither classified nor justified, and
    each run-time choice nobody accounted for, with where it is."""
    from agents.core.kernel.registry import UNREGISTERED_KINDS

    named = [*tasks, *actions]
    open_named = unclassified(named)
    classified = set(kinds_of(named)) - set(open_named)
    refused = {**unclassified_handlers(handlers, classified), **open_named}
    return [f"{kind}: named in {where}" for kind, where in sorted(refused.items())
            if kind not in UNREGISTERED_KINDS] + [
        f"a kind chosen at run time: {site}" for site in unaccounted([*named, *handlers])]
