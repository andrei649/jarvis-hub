"""H284 — the owner's clock: the one time zone (Settings, ``general.timezone``) the hub tells the
time in, whatever computer it runs on.

A container runs on UTC and a rented server on another country's time. What the hub writes for a
person (a date in a reply, "since 14:20", the day a report covers) and what it decides by the hour
(the night, when it only does what can be undone) follow this clock, as reminders and jobs do. A
file's name, a log line and a stored instant do not: they stay in UTC or on the computer's clock.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger("nerva.owner_clock")


def zone() -> ZoneInfo:
    """The owner's time zone. A setting that cannot be read or names no zone is reported and gives
    the declared one: a report or a card must not fail for it (creating a job still does)."""
    from .autonomy.schedule_timezone import APP_TIMEZONE_DEFAULT, app_schedule_timezone

    try:
        return app_schedule_timezone()
    except ValueError as exc:
        logger.warning("the owner's clock: %s; %s is used", exc, APP_TIMEZONE_DEFAULT)
        return ZoneInfo(APP_TIMEZONE_DEFAULT)


def at(moment: float | datetime | None = None, tz: ZoneInfo | None = None) -> datetime:
    """*moment* (seconds since 1970 or a datetime that knows its zone; now without one) on the
    owner's clock. A loop over many moments passes *tz*, so that the setting is read once."""
    if isinstance(moment, datetime):
        if moment.tzinfo is None:
            raise ValueError("a moment without a time zone")
        return moment.astimezone(tz or zone())
    return datetime.fromtimestamp(time.time() if moment is None else float(moment), tz or zone())


def shown(moment: float | datetime | None = None, form: str = "%Y-%m-%d %H:%M") -> str:
    return at(moment).strftime(form)


def stamp(stored: object, form: str = "%Y-%m-%d %H:%M") -> str:
    """A timestamp as the hub stored it (ISO text, UTC when it names no zone), told on the owner's
    clock; text that is no timestamp comes back as it is."""
    try:
        moment = datetime.fromisoformat(str(stored))
    except ValueError:
        return str(stored)
    return shown(moment if moment.tzinfo else moment.replace(tzinfo=UTC), form)


__all__ = ["at", "shown", "stamp", "zone"]
