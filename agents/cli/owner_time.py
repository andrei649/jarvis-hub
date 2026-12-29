"""H284 — a moment as the commands print it: on the owner's clock (Settings, ``general.timezone``), which
is not the computer's when the hub runs in a container or on a rented server."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

FORM = "%Y-%m-%d %H:%M"
#: With the seconds, for a run that began and ended in one minute.
RUN = "%Y-%m-%d %H:%M:%S"


def shown(moment: Any, form: str = FORM) -> str:
    """*moment* (seconds since 1970, or a stored timestamp; one without a zone is UTC) on the owner's
    clock. Anything that is no moment comes back as it was written, for the caller to clean."""
    from agents.core import owner_clock, settings_db

    if moment is None:
        return ""
    try:
        at = (datetime.fromtimestamp(float(moment), UTC) if isinstance(moment, (int, float))
              else datetime.fromisoformat(str(moment)))
        at = at if at.tzinfo else at.replace(tzinfo=UTC)
        # On a computer that only asks a hub elsewhere there are no settings to read, and none are made.
        here = owner_clock.at(at) if settings_db.DB_PATH.exists() else at.astimezone()
        return here.strftime(form)
    except (OSError, OverflowError, TypeError, ValueError):
        return str(moment)
