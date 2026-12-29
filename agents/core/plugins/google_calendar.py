"""
google_calendar.py — Google Calendar API v3 plugin with OAuth refresh.

Reads and manages calendar events via Google Calendar API.
Agents served: pepper (agenda, meetings, scheduling).
Data scope: PROCESSED — sensitive event data is processed locally.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from .. import owner_clock
from ..connector_failures import ConnectorRefused, clear_failures, connector_io
from ..http_client import PluginHTTPClient
from ..secret_refs import Configured
from .oauth import (
    NotAuthenticated,
    ask_google,
    check_google_answer,
    clear_not_authenticated,
    follow_google_sign_in,
    load_token,
    log_not_authenticated,
    may_ask_again,
    refresh_google_token,
    report_google_failure,
    require_google_permission,
)
from ..resilience import resilient_call

logger = logging.getLogger("jarvis.plugins.google_calendar")


class GoogleCalendarPlugin:
    # H272: written as a reference to a stored secret, it is read there at each use.
    access_token = Configured(env="GOOGLE_CALENDAR_TOKEN")

    # What follow_google_sign_in took from the stored sign-in, and when.
    from_sign_in = ""
    sign_in_mark: Optional[tuple] = None

    def __init__(self, access_token: str = "", calendar_id: str = "primary"):
        self.access_token = access_token
        self.calendar_id = calendar_id
        self.api_base = "https://www.googleapis.com/calendar/v3"
        self.client = PluginHTTPClient.for_plugin("google-calendar")

    @property
    def configured(self) -> bool:
        """Whether this instance has authentication material for a real API call."""
        return bool(self.access_token)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.access_token}"}

    async def _ensure_token(self):
        if follow_google_sign_in(self, "calendar"):
            clear_not_authenticated("Google Calendar")
            logger.info("Calendar: using the stored sign-in")

    async def connected(self) -> bool:
        """Take up the stored sign-in; False without one. Raises when it lacks the permission."""
        await self._ensure_token()
        if not self.access_token:
            require_google_permission("google_calendar", "calendar", load_token("google"))
        return bool(self.access_token)

    async def _request(self, method: str, path: str, **kwargs):
        if not await self.connected():
            raise NotAuthenticated(
                "Google Calendar not authenticated — connect your Google account in Settings"
            )
        with connector_io():
            resp = await self._do_request(method, path, **kwargs)
        clear_failures("google_calendar")
        return resp

    @resilient_call(
        max_retries=2,
        timeout=15.0,
        backoff_base=1.0,
        backoff_max=3.0,
        circuit_breaker_key="plugin:calendar",
        circuit_breaker_threshold=3,
        metrics_agent_id="calendar",
        metrics_backend="google-api",
        final=(ConnectorRefused,),
        may_repeat=may_ask_again,
    )
    async def _do_request(self, method: str, path: str, **kwargs):
        url = f"{self.api_base}{path}"
        headers = kwargs.pop("headers", {})
        headers.update(self._headers())
        for attempt in range(2):
            resp = await ask_google(self.client, method, url, "google_calendar", headers=headers, **kwargs)
            if resp.status_code == 401 and attempt == 0:
                new_token = await refresh_google_token(asked_by="google_calendar")
                if new_token:
                    self.access_token = self.from_sign_in = new_token
                    headers.update(self._headers())
                    continue
            check_google_answer(resp, "google_calendar", method)
            return resp
        return resp

    async def list_events(
        self,
        max_results: int = 10,
        days_ahead: int = 1,
        include_today: bool = True,
    ) -> list[dict]:
        try:
            now = datetime.now(timezone.utc)
            time_min = now.isoformat()
            time_max = (now + timedelta(days=days_ahead)).isoformat()

            params = {
                "calendarId": self.calendar_id,
                "timeMin": time_min,
                "timeMax": time_max,
                "maxResults": max_results,
                "singleEvents": True,
                "orderBy": "startTime",
            }
            resp = await self._request(
                "GET", f"/calendars/{self.calendar_id}/events",
                params=params,
            )
            data = resp.json()
            items = data.get("items", [])

            result = []
            for ev in items:
                start = ev.get("start", {})
                end = ev.get("end", {})
                now_ts = datetime.now(timezone.utc).timestamp()
                event_start_ts = self._parse_ts(start.get("dateTime", start.get("date", "")))

                if event_start_ts is None:
                    continue

                if event_start_ts < now_ts:
                    state = "past"
                elif event_start_ts - now_ts < 3600:
                    state = "next"
                else:
                    state = "upcoming"

                result.append({
                    "ts": start.get("dateTime", start.get("date", "")),
                    "title": ev.get("summary", "(no title)"),
                    "owner": ev.get("organizer", {}).get("displayName", ev.get("creator", {}).get("email", "system")),
                    "state": state,
                    "duration_min": self._calc_duration_min(start, end),
                    "location": ev.get("location", ""),
                    "description": ev.get("description", ""),
                    "hangout": ev.get("hangoutLink", ""),
                })
            return result
        except NotAuthenticated as e:
            # CalendarProbe polls this every autonomy tick; an unconnected
            # account is not a fault and must not be logged as one every pass.
            log_not_authenticated(logger, "Google Calendar", e)
            return [{"error": f"Calendar error: {e}"}]
        except Exception as e:  # noqa: BLE001 - every fault becomes a class (D24)
            failure = report_google_failure(logger, e, "google_calendar")
            return [{"error": str(failure), "failure": failure.public()}]

    async def create_event(
        self,
        summary: str,
        start_dt: str,
        end_dt: str,
        description: str = "",
        location: str = "",
        timezone_str: str = "",
    ) -> dict:
        """The new event's id and link; raises :class:`ConnectorFailure` when it was not made."""
        try:
            zone = timezone_str or owner_clock.zone().key
            body = {
                "summary": summary,
                "start": {"dateTime": start_dt, "timeZone": zone},
                "end": {"dateTime": end_dt, "timeZone": zone},
            }
            if description:
                body["description"] = description
            if location:
                body["location"] = location

            resp = await self._request(
                "POST", f"/calendars/{self.calendar_id}/events",
                json=body,
            )
            try:
                ev = resp.json()
            except ValueError:
                ev = None
            ev = ev if isinstance(ev, dict) else {}      # Google took it: an unreadable answer is no refusal
            logger.info("Google Calendar: event created")
            return {"id": ev.get("id"), "htmlLink": ev.get("htmlLink")}
        except NotAuthenticated:
            raise
        except Exception as e:  # noqa: BLE001 - every fault becomes a class (D24)
            raise report_google_failure(logger, e, "google_calendar", writes=True) from None

    async def update_event(
        self,
        event_id: str,
        summary: Optional[str] = None,
        start_dt: Optional[str] = None,
        end_dt: Optional[str] = None,
    ) -> bool:
        try:
            body, zone = {}, owner_clock.zone().key
            if summary:
                body["summary"] = summary
            if start_dt:
                body["start"] = {"dateTime": start_dt, "timeZone": zone}
            if end_dt:
                body["end"] = {"dateTime": end_dt, "timeZone": zone}

            await self._request(
                "PATCH", f"/calendars/{self.calendar_id}/events/{event_id}",
                json=body,
            )
            logger.info("Google Calendar: event updated")
            return True
        except NotAuthenticated:
            raise
        except Exception as e:  # noqa: BLE001 - every fault becomes a class (D24)
            raise report_google_failure(logger, e, "google_calendar", writes=True) from None

    async def delete_event(self, event_id: str) -> bool:
        try:
            await self._request("DELETE", f"/calendars/{self.calendar_id}/events/{event_id}")
            logger.info("Google Calendar: event deleted")
            return True
        except NotAuthenticated:
            raise
        except Exception as e:  # noqa: BLE001 - every fault becomes a class (D24)
            raise report_google_failure(logger, e, "google_calendar", writes=True) from None

    async def get_today_events(self) -> list[dict]:
        return await self.list_events(days_ahead=1)

    async def close(self):
        await self.client.close()

    @staticmethod
    def _parse_ts(ts_str: str) -> Optional[float]:
        if not ts_str:
            return None
        try:
            if "T" in ts_str:
                dt = datetime.fromisoformat(ts_str)
            else:                                      # an all-day event begins at the owner's midnight
                dt = datetime.fromisoformat(ts_str).replace(hour=0, minute=0, tzinfo=owner_clock.zone())
            return dt.timestamp()
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _calc_duration_min(start: dict, end: dict) -> int:
        try:
            s = start.get("dateTime", start.get("date", ""))
            e = end.get("dateTime", end.get("date", ""))
            if s and e:
                s_dt = datetime.fromisoformat(s)
                e_dt = datetime.fromisoformat(e)
                return int((e_dt - s_dt).total_seconds() / 60)
        except (ValueError, TypeError):
            pass
        return 0
