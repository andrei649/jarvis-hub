"""``nerva auth pools`` — which pooled provider keys rest, why, for how long, and what to do.

H033. A provider can be given several API keys (``ANTHROPIC_API_KEYS``, ``GEMINI_API_KEYS``);
this reads the admin route ``GET /api/llm/auth-profiles`` and prints each pool and each key.
The hub names a key only by its first four characters. An answer that would show more, or
that carries a field this command cannot show safely, is refused and nothing is printed.
"""

from __future__ import annotations

PATH = "/api/llm/auth-profiles"
_STATES = frozenset({"ready", "resting"})
#: The pool's failure classes, as the owner reads them.
_CAUSES = {"": "", "billing": "out of credit", "auth": "key refused",
           "rate_limit": "rate-limited", "refused": "refused"}


def configure_parser(providers) -> None:
    pools = providers.add_parser(
        "pools", help="pooled provider API keys: which rest, why, for how long and what to do (admin)")
    pools.add_argument("--json", action="store_true")


def _text(value, limit: int = 300, *, empty: bool = True) -> str:
    if (not isinstance(value, str) or len(value) > limit or (not value and not empty)
            or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value)):
        raise ValueError("invalid pool status")
    return value


def _count(value) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid pool status")
    return value


def _hint(value) -> str:
    """At most a key's first four characters and an ellipsis — never more of it."""
    text = _text(value, 5)
    if text and not text.endswith("…"):
        raise ValueError("invalid pool status")
    return text


def _profile(row) -> dict:
    if not isinstance(row, dict):
        raise ValueError("invalid pool status")
    last = row.get("last_status")
    if last is not None and (type(last) is not int or not 100 <= last <= 599):
        raise ValueError("invalid pool status")
    if (type(row.get("healthy")) is not bool or row.get("state") not in _STATES
            or row.get("reason") not in _CAUSES):
        raise ValueError("invalid pool status")
    return {"id": _text(row.get("id"), 64, empty=False), "key_hint": _hint(row.get("key_hint")),
            "failures": _count(row.get("failures")), "healthy": row["healthy"],
            "state": row["state"], "reason": row["reason"], "last_status": last,
            "retry_in_s": _count(row.get("retry_in_s")), "remedy": _text(row.get("remedy"))}


def _pool(pool) -> dict:
    from agents.core.llm.auth_rotation import STRATEGIES

    if (not isinstance(pool, dict) or not isinstance(pool.get("profiles"), list)
            or pool.get("strategy") not in STRATEGIES):
        raise ValueError("invalid pool status")
    active = pool.get("active")
    return {"provider": _text(pool.get("provider"), 64), "size": _count(pool.get("size")),
            "healthy": _count(pool.get("healthy")),
            "active": None if active is None else _text(active, 64, empty=False),
            "strategy": pool["strategy"], "profiles": [_profile(row) for row in pool["profiles"]]}


def validated(payload) -> dict:
    """The route's answer, rebuilt from the fields this command checked; else ValueError."""
    if not isinstance(payload, dict) or not isinstance(payload.get("pools"), dict):
        raise ValueError("invalid pool status")
    return {"pools": {_text(name, 64, empty=False): _pool(pool)
                      for name, pool in payload["pools"].items()}}


def _duration(seconds: int) -> str:
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


def _line(row: dict, active: str | None) -> str:
    cause, status = _CAUSES[row["reason"]], row["last_status"]
    in_use = row["id"] == active
    if row["state"] == "resting":
        held = ", still in use (no other key is ready)" if in_use else ""
        text = f"resting {_duration(row['retry_in_s'])} left{held}: {cause}"
        text += f" (HTTP {status})." if status is not None else "."
        text += f" {row['remedy']}" if row["remedy"] else ""
    else:
        text = "ready"
        if cause:
            text += f" to retry (last: {cause}" + (f", HTTP {status})" if status is not None else ")")
        text += ", in use" if in_use else ""
    return f"  {row['id']}  {row['key_hint']}  {text}"


def render(pools: dict) -> list[str]:
    lines: list[str] = []
    for name, pool in pools.items():
        if not pool["profiles"]:
            continue
        size = pool["size"]
        lines.append(f"{name}: {size} key{'' if size == 1 else 's'}, {pool['healthy']} ready, "
                     f"rotation {pool['strategy']}")
        lines.extend(_line(row, pool["active"]) for row in pool["profiles"])
    return lines or ["No pooled provider keys are configured on the hub "
                     "(ANTHROPIC_API_KEYS, GEMINI_API_KEYS)."]


def run(ns, ctx) -> int:
    # Imported at invocation to keep the CLI command tree free of import cycles.
    from .nerva import EXIT_OK, EXIT_UNAVAILABLE

    try:
        public = validated(ctx.client().get(PATH))
    except (ValueError, TypeError, AttributeError):
        ctx.err.write("Pool status from the hub was invalid; nothing was shown.\n")
        return EXIT_UNAVAILABLE
    if ns.json:
        ctx.dump(public)
    else:
        for line in render(public["pools"]):
            ctx.say(line)
    return EXIT_OK
