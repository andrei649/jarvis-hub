"""Typed contract for orchestrator slots populated outside ``Orchestrator``.

These attributes are deliberately late-bound by lifecycle owners such as the web
lifespan, plugin manager, autonomy coordinator, ambient runtime, and scheduler.
Keeping the inventory here makes that cross-module contract reviewable while the
orchestrator supplies explicit ``None`` defaults before any writer runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

ExternalBindingName = Literal[
    "ambient_runtime",
    "acquisition",
    "tool_rpc",
    "cloud_images",
    "cloud_videos",
    "agent_tool_runtime",
    "writeback",
    "social",
    "channel_replies",
    "call_broker",
    "node_mesh",
    "room_peers",
    "room_follow",
    "a2a_tasks",
    "a2a_outbound",
    "outside_agents",
    "room_relay",
    "session_moves",
    "subagents",
    "task_executor",
    "last_memory_maintenance",
    "channel_inbox",
    "oracle_bridge",
    "permission_ledger",
    "work_runs",
    "company_runtime",
    "custom_endpoint_service",
    "session_kernels",
    "code_environment",
    "processes",
]

ExternalBindingCallsite = tuple[str, int, int]


EXTERNAL_BINDING_WRITERS: Mapping[str, tuple[ExternalBindingCallsite, ...]] = MappingProxyType(
    {
        "ambient_runtime": (("agents/core/ambient/runtime.py", 219, 16),),
        "acquisition": (("agents/core/autonomy_coordinator.py", 2131, 8),),
        "cloud_images": (("agents/core/autonomy_coordinator.py", 2767, 8),),
        "cloud_videos": (("agents/core/creative/video_generation.py", 1003, 4),),
        "tool_rpc": (("agents/core/autonomy_coordinator.py", 2494, 8),),
        "agent_tool_runtime": (("agents/core/autonomy_coordinator.py", 2495, 8),),
        "session_kernels": (("agents/core/autonomy_coordinator.py", 2275, 8),),
        "writeback": (("agents/core/autonomy_coordinator.py", 2974, 8),),
        "social": (("agents/core/autonomy_coordinator.py", 2996, 8),),
        "channel_replies": (("agents/core/autonomy_coordinator.py", 3017, 8),),
        "call_broker": (("agents/core/autonomy_coordinator.py", 3037, 8),),
        "node_mesh": (("agents/core/autonomy_coordinator.py", 3057, 8),),
        "room_peers": (("agents/core/autonomy_coordinator.py", 3091, 8),),
        "room_follow": (("agents/core/autonomy_coordinator.py", 3122, 8),),
        "a2a_tasks": (("agents/core/autonomy_coordinator.py", 3115, 8),),
        "a2a_outbound": (("agents/core/autonomy_coordinator.py", 2091, 8),),
        "outside_agents": (("agents/core/autonomy_coordinator.py", 2097, 8),),
        "room_relay": (("agents/core/autonomy_coordinator.py", 3127, 8),),
        "session_moves": (("agents/core/autonomy_coordinator.py", 3132, 8),),
        "subagents": (("agents/core/autonomy_coordinator.py", 3323, 8),),
        "task_executor": (("agents/core/autonomy_coordinator.py", 3369, 8),),
        "last_memory_maintenance": (("agents/core/scheduler_service.py", 662, 8),),
        "channel_inbox": (("agents/web.py", 933, 4),),
        "oracle_bridge": (("agents/core/plugin_manager.py", 428, 8),),
        "permission_ledger": (("agents/core/autonomy_coordinator.py", 3181, 12),),
        "work_runs": (("agents/core/autonomy_coordinator.py", 3216, 12),),
        "company_runtime": (("agents/core/scheduler_service.py", 387, 12),),
        "custom_endpoint_service": (("agents/core/llm/custom_endpoint_service.py", 626, 4),),
        "code_environment": (("agents/core/autonomy_coordinator.py", 2186, 8),),
        "processes": (("agents/core/autonomy_coordinator.py", 2219, 12),),
    }
)


@runtime_checkable
class ExternalOrchestratorBindings(Protocol):
    """Structural surface written by modules outside ``orchestrator.py``."""

    ambient_runtime: Any | None
    acquisition: Any | None
    tool_rpc: Any | None
    cloud_images: Any | None
    cloud_videos: Any | None
    agent_tool_runtime: Any | None
    writeback: Any | None
    social: Any | None
    channel_replies: Any | None
    call_broker: Any | None
    node_mesh: Any | None
    room_peers: Any | None
    room_follow: Any | None
    a2a_tasks: Any | None
    a2a_outbound: Any | None
    outside_agents: Any | None
    room_relay: Any | None
    session_moves: Any | None
    subagents: Any | None
    task_executor: Any | None
    last_memory_maintenance: Any | None
    channel_inbox: Any | None
    oracle_bridge: Any | None
    permission_ledger: Any | None
    work_runs: Any | None
    company_runtime: Any | None
    custom_endpoint_service: Any | None
    session_kernels: Any | None
    code_environment: Any | None
    processes: Any | None


def bind_external_orchestrator_attribute(
    orchestrator: ExternalOrchestratorBindings,
    name: ExternalBindingName,
    value: Any,
) -> None:
    """Write one inventoried external slot through the sole supported API."""
    if name not in EXTERNAL_BINDING_WRITERS:
        raise ValueError(f"undeclared external orchestrator binding: {name}")
    setattr(orchestrator, name, value)


__all__ = [
    "EXTERNAL_BINDING_WRITERS",
    "ExternalBindingCallsite",
    "ExternalBindingName",
    "ExternalOrchestratorBindings",
    "bind_external_orchestrator_attribute",
]
