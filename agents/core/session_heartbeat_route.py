"""Recheck a recurring turn's Telegram owner and live conversation route."""

from .channels.session_lifecycle import lifecycle
from .channels.session_reset import resolve_policy, should_reset
from .session_loops import _route_base, _route_of, _tick_principal


class HeartbeatRefused(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def owner_route(principal):
    route = _route_of(principal)
    if (getattr(principal, "admin", False) is not True or route["scope"] != "dm"
            or route["channel"] not in {"web", "telegram"}
            or (route["channel"] == "telegram" and not (route["chat"] and route["sender"]))):
        raise HeartbeatRefused("Use an owner Chat or a direct owner Telegram conversation.", 403)
    return route


def live_owner(orch, sid, route):
    principal, reason = _tick_principal(orch, route)
    if principal is None or owner_route(principal) != route:
        raise HeartbeatRefused(reason or "The owner route changed.")
    if route["channel"] == "telegram":
        try:
            adapter = orch.channels.get("telegram")
            base = _route_base(route)
            service = lifecycle(orch)
            state = service.store.state(base) if base and not service.closed else None
            if not adapter or adapter._running is not True or not state or not state.active:
                raise HeartbeatRefused("The Telegram conversation is unavailable.")
            kind = "thread" if route.get("topic") else "dm"     # channels.session.session_type
            if (orch.get_setting("memory.cross_channel_sessions", False)
                    or state.channel != "telegram" or state.kind != kind
                    or service.selected(base, state) != sid):
                raise HeartbeatRefused("The Telegram conversation has moved.")
            current = service.now()
            age = (current - state.last_activity).total_seconds()
            days = orch.get_setting("sessions.store_max_age_days", 90)
            if ((type(days) is not int or days < 0 or days > 36_500)
                    or (days and age >= days * 86_400)
                    or should_reset(state.last_activity, current,
                                    resolve_policy(orch.get_setting, "telegram", kind))):
                raise HeartbeatRefused("The Telegram conversation has expired.")
        except HeartbeatRefused:
            raise
        except Exception as exc:
            raise HeartbeatRefused("The Telegram conversation could not be confirmed.") from exc
    return principal
