"""H008 — the keys the owner gave a model role, each with the address it belongs to.

A role key (the vision role's, the approval judge's, the video role's and its fallbacks')
goes to that role's own address and nowhere else.
Each role's own resolver says which key and address are in effect, and its own rules whether
that address may be reached, so ``provider_report`` can never pair a key with another
address or reach one the role itself may not. This module sends nothing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from agents.core.env_config import env_flag, env_str

logger = logging.getLogger("jarvis.llm.role_keys")

VISION_KEYS = ("JARVIS_ROLE_VISION_KEY", "JARVIS_VLM_KEY")
JUDGE_KEY = "JARVIS_ROLE_APPROVAL_JUDGE_KEY"


@dataclass(frozen=True)
class RoleKey:
    role: str
    display_name: str
    key_name: str                     # "" when the role has no key of its own
    key: str = field(default="", repr=False)
    provider: str = ""                # the provider the role's requests are sent as
    request_url: str = field(default="", repr=False)
    why_not: str = ""                 # set when the key may not, or need not, be asked about


def _vision() -> list[RoleKey]:
    def row(name: str = "", **facts) -> RoleKey:
        return RoleKey("vision", "Vision role", name, **facts)

    names = [name for name in VISION_KEYS if env_str(name).strip()]
    if not names:
        return [row()]
    try:
        from .model_roles import _is_loopback_base
        from .vision_policy import describe
        from .vlm import resolve_vlm_config

        config = resolve_vlm_config()
        identity = describe(config)
        if env_flag("JARVIS_STRICT_LOCAL") and not _is_loopback_base(identity.request_url):
            return [row(name, why_not="JARVIS_STRICT_LOCAL keeps Nerva on this computer") for name in names]
    except Exception as exc:  # noqa: BLE001 — a role that is off or half set up is reported, not raised
        logger.info("the vision role has no address to ask (type=%s)", type(exc).__name__)
        return [row(name, why_not="the vision role is not set up, so its key goes nowhere") for name in names]
    in_use = config.api_key.strip()
    return [row(name, key=in_use, provider=identity.provider, request_url=identity.request_url)
            if env_str(name).strip() == in_use else
            row(name, why_not="the vision role, as it is set up now, does not use this key") for name in names]


def _judge() -> list[RoleKey]:
    def row(name: str = "", **facts) -> RoleKey:
        return RoleKey("approval_judge", "Approval judge role", name, **facts)

    key = env_str(JUDGE_KEY).strip()
    if not key:
        return [row()]
    try:
        from agents.core.autonomy.approval_judge import approval_judge_status

        status = approval_judge_status()
    except Exception as exc:  # noqa: BLE001 — as above
        logger.info("the approval judge has no address to ask (type=%s)", type(exc).__name__)
        return [row(JUDGE_KEY, why_not="the approval judge's settings could not be read")]
    if not status.configured:
        return [row(JUDGE_KEY, why_not=f"the approval judge is off ({status.reason}), so its key goes nowhere")]
    base = status.base_url.rstrip("/")
    if status.provider == "ollama" and not base.endswith("/v1"):
        base += "/v1"                          # its model list for a key is the compatible one
    return [row(JUDGE_KEY, key=key, provider=status.provider, request_url=f"{base}/chat/completions")]


def _video() -> list[RoleKey]:
    from . import video_policy

    def row(name: str = "", **facts) -> RoleKey:
        return RoleKey("video", "Video role", name, **facts)

    names = video_policy.role_keys_set()       # its settings are read by its own policy only
    if not names:
        return [row()]
    try:
        routes = {video_policy.role_key_name(route): route for route in video_policy.describe_video_route_set()}
        off = "the video role, as it is set up now, does not use this key"
    except Exception as exc:  # noqa: BLE001 — as above
        logger.info("the video role has no address to ask (type=%s)", type(exc).__name__)
        routes, off = {}, "the video role is not set up, so its key goes nowhere"
    rows = []
    for name in names:
        route = routes.get(name)
        if route is None or not route.authorization:
            rows.append(row(name, why_not=off))
        elif not video_policy.may_reach(route):
            rows.append(row(name, why_not="the video role may not reach an address outside this computer"))
        else:
            rows.append(row(name, key=route.authorization.removeprefix("Bearer "), provider=route.provider,
                            request_url=route.request_url))
    return rows


def role_keys() -> list[RoleKey]:
    """Every role key that is set, and one keyless row for a role that has none."""
    return [*_vision(), *_judge(), *_video()]


__all__ = ["RoleKey", "role_keys"]
