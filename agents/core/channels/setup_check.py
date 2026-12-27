"""setup_check.py — try a messaging bot's token against its platform, and say how a start went (H017).

The check makes one call, Telegram's ``getMe``, with the client the channel itself uses: HTTPS to
the Bot API host only, over the owner's proxy when there is one (``transport.py``, H101). It says
who the bot is or which kind of failure it met, in words the owner can act on. Neither the token
nor the proxy address is in an answer, an error or a log line of this module.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import httpx

from agents.core.env_config import env_str

from . import transport
from .reconnect import STATE_FATAL, STATE_HEALTHY, STATE_IDLE, STATE_RETRYING, classify_status

logger = logging.getLogger("jarvis.channels.setup_check")

#: channel id -> the variable that holds its bot token.
TOKEN_NAMES = {"telegram": "TELEGRAM_BOT_TOKEN"}
#: The whole call: the connection, the answer and reading it.
CHECK_SECONDS = 10.0
#: How long an activation waits for the first answered poll before it reports.
SETTLE_SECONDS = 8.0
#: What @BotFather gives has 35 characters after the colon. The floor is what the log redactor masks:
#: httpx logs the address of each request, so a shorter piece of a token is refused, not sent.
_TOKEN = re.compile(r"[0-9]{1,20}:[A-Za-z0-9_-]{32,200}")
_USERNAME = re.compile(r"[A-Za-z0-9_]{1,64}")

_WORDS = {
    "no_token": "No bot token is set. Create a bot with @BotFather in Telegram and copy its token.",  # nosec B105 - words
    "malformed_token": "That is not a bot token. It is digits, a colon, then 35 letters and digits.",  # nosec B105 - words
    "unauthorized": "Telegram refused the token. Copy it again from @BotFather; a revoked token stays refused.",
    "forbidden": "Telegram refused the token.",
    "not_found": "Telegram knows no bot with this token. Copy it again from @BotFather.",
    "rate_limited": "Telegram asks to wait before the next try.",
    "server_error": "Telegram answered with an error of its own. Try again later.",
    "http_error": "The answer did not come from Telegram, or is not one Nerva understands.",
    "network": "api.telegram.org could not be reached from this computer.",
    "timeout": "There was no answer in time.",
    "tls_error": "The certificate shown for the connection is not trusted. Behind a proxy that inspects "
                 "traffic, set NERVA_CA_BUNDLE to its root certificate.",
    "proxy_error": "The proxy could not be reached, or did not open the connection to api.telegram.org.",
    "error": "The test could not run.",
}
_VIA = {transport.PROXY: "through your Telegram proxy", transport.ENVIRONMENT: "through the HTTPS_PROXY of this hub",
        transport.DIRECT: "directly"}


def _failed(kind: str, via: str, detail: str = "") -> dict[str, Any]:
    if not detail:
        detail = _WORDS.get(kind, _WORDS["error"])
        if kind in ("network", "timeout", "proxy_error"):
            detail += f" It was tried {_VIA[via]}."
    return {"ok": False, "kind": kind, "via": via, "detail": detail, "bot": None}


async def _get_me(token: str, options: dict[str, Any]) -> httpx.Response:
    from .telegram import _bot_api_only

    async with httpx.AsyncClient(timeout=httpx.Timeout(CHECK_SECONDS), follow_redirects=False,
                                 event_hooks={"request": [_bot_api_only], "response": [transport.note_token]},
                                 **options) as client:
        return await client.get(f"https://{transport.HOSTS['telegram']}/bot{token}/getMe")


async def check(channel: str, *, token: str | None = None, proxy: str | None = None) -> dict[str, Any]:
    """Ask the platform who the bot is: ``{ok, kind, via, detail, bot}``. *token* and *proxy*
    are candidates, used here and nowhere kept; None is what the hub has now."""
    try:
        address = transport.check_proxy(proxy) if proxy and proxy.strip() else proxy
        if proxy is None and (why := transport.problem(channel)) is not None:
            raise transport.InvalidProxy(why)
    except transport.InvalidProxy as exc:
        return _failed("invalid_proxy", transport.PROXY, f"{str(exc)[0].upper()}{str(exc)[1:]}.")
    via = transport.route(channel, proxy=address)
    value = (env_str(TOKEN_NAMES[channel]) if token is None else token).strip()
    if not value:
        return _failed("no_token", via)
    if not _TOKEN.fullmatch(value):         # it becomes a part of the address: nothing else gets there
        return _failed("malformed_token", via)
    try:
        response = await asyncio.wait_for(
            _get_me(value, transport.client_options(channel, proxy=address)), CHECK_SECONDS)
        if not response.is_success:
            return _failed(classify_status(response.status_code).kind, via)
        body = response.json()
    except TimeoutError:
        return _failed("timeout", via)
    except httpx.HTTPError as exc:
        return _failed(transport.classify(exc, via=via).kind, via)
    except ValueError:
        return _failed("http_error", via)
    except Exception as exc:  # noqa: BLE001 — a test that breaks is a result; its text can hold the address
        logger.warning("the channel test could not run (type=%s)", type(exc).__name__)
        return _failed("error", via)
    me = body.get("result") if isinstance(body, dict) and body.get("ok") is True else None
    if not isinstance(me, dict) or type(me.get("id")) is not int or me["id"] <= 0:
        return _failed("http_error", via)
    name = me.get("username")
    name = name if isinstance(name, str) and _USERNAME.fullmatch(name) else ""
    return {"ok": True, "kind": "ok", "via": via,
            "detail": f"Telegram answered {_VIA[via]}: the bot is {'@' + name if name else me['id']}.",
            "bot": {"id": me["id"], "username": name,
                    "reads_all_group_messages": me.get("can_read_all_group_messages") is True}}


async def settled(channel: Any) -> None:
    """Wait, bounded, for the first word on the connection of a channel that was just started."""
    limit = asyncio.get_running_loop().time() + SETTLE_SECONDS
    while (getattr(getattr(channel, "health", None), "state", None) == STATE_IDLE
           and asyncio.get_running_loop().time() < limit):
        await asyncio.sleep(0.05)


async def after_start(orch: Any, channel: str, token: str) -> None:
    """What the hub does after it starts its channels, for one that was started later: the
    decision inbox's cards and buttons go to it, and the plugin of the same name follows its
    token and its way out."""
    if (inbox := getattr(orch, "_autonomy", None)) is not None:
        inbox.wire()
    plugin = (getattr(orch, "plugins", None) or {}).get(channel)
    if callable(getattr(plugin, "adopt_token", None)):
        plugin.adopt_token(token)
    if callable(getattr(plugin, "adopt_route", None)):
        await plugin.adopt_route()


def silence_plugin(orch: Any, channel: str) -> None:
    """H151 — the owner turned *channel* off: the plugin of the same name may not speak for the
    bot either."""
    plugin = (getattr(orch, "plugins", None) or {}).get(channel)
    if channel in TOKEN_NAMES and callable(getattr(plugin, "adopt_token", None)):
        plugin.adopt_token("")


def after_stop(orch: Any, channel: str) -> None:
    """The reverse of :func:`after_start`, for a bot that is gone: the decision inbox lets go of it
    and announces nothing there, as in a hub that started without it. Requests still wait in the HUD."""
    if channel not in TOKEN_NAMES:
        return
    if (worker := getattr(orch, "autonomy", None)) is not None:
        worker.notifier = None
    if (inbox := getattr(orch, "_autonomy", None)) is not None:
        inbox.wire()


_STATUS = {
    "no_credential": "No bot token is set, so the bot is disconnected.",
    "invalid_credential": "The stored value is not a bot token.",
    "safe_mode": "The hub runs in safe mode, which starts no channel. Restart it without safe mode.",
    "shutdown": "The hub is stopping.",
    "stop_unconfirmed": "The old connection did not close in time, so no second one was opened. Activate again in a "
                        "moment, or restart the hub.",
    "owner_changed": "The channel was replaced meanwhile. Activate again.",
}
_FATAL = {
    "polling_claim_busy": "Another hub on this computer already runs this bot. Stop that one first.",
    "polling_claim_unavailable": "The hub could not reserve this bot for itself. Check the hub's log.",
    "polling_cleanup_required": "The old connection is still closing. Activate again in a moment.",
    "connect_timeout": "Telegram did not answer in time.",
}


def verdict(status: str, health: dict | None) -> tuple[bool, str]:
    """Whether the channel is connected, and one sentence on how it stands."""
    state, error = (health or {}).get("state"), (health or {}).get("error") or (health or {}).get("fatal")
    if status == "no_credential":
        return True, _STATUS[status]
    if status == "resumed" and state == STATE_HEALTHY:
        return True, "The bot is connected and receives messages now. No restart is needed."
    if status == "resumed" and state == STATE_RETRYING:
        why = ("another program reads this bot's messages; stop it, or use another bot" if error == "conflict"
               else f"Telegram could not be reached ({error})")
        return False, f"The bot was started, but {why}. Nerva keeps trying."
    if status == "resumed" and state == STATE_IDLE:
        return False, "The bot was started and Telegram has not answered its first question yet."
    if state == STATE_FATAL or status not in _STATUS:
        return False, _FATAL.get(str(error), _WORDS.get(str(error), "The bot did not start. Check the hub's log."))
    return False, _STATUS[status]


__all__ = ["TOKEN_NAMES", "after_start", "after_stop", "check", "settled", "silence_plugin", "verdict"]
