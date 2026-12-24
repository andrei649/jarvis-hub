"""
gmail_plugin.py — Gmail API plugin with OAuth refresh support.

Reads and composes emails via Gmail API.
Agents served: stark (corporate), pepper (calendar/meetings), veronica (comms).
Data scope: PROCESSED — data is processed locally, only metadata/results sent.
"""

import logging
import base64
from email.mime.text import MIMEText
from typing import Optional

from ..connector_failures import OTHER, ConnectorRefused, clear_failures, connector_io
from ..http_client import PluginHTTPClient
from ..secret_refs import Configured
from .oauth import (
    NotAuthenticated,
    ask_google,
    check_google_answer,
    clear_not_authenticated,
    google_grants,
    load_token,
    log_not_authenticated,
    may_ask_again,
    refresh_google_token,
    report_google_failure,
    require_google_permission,
)
from ..resilience import resilient_call

logger = logging.getLogger("jarvis.plugins.gmail")


class GmailPlugin:
    # H272: written as a reference to a stored secret, it is read there at each use.
    access_token = Configured(env="GMAIL_ACCESS_TOKEN")

    def __init__(self, access_token: str = ""):
        self.access_token = access_token
        self.api_base = "https://gmail.googleapis.com/gmail/v1/users/me"
        self.client = PluginHTTPClient.for_plugin("gmail")
        self._refresh_attempted = False

    @property
    def configured(self) -> bool:
        """Whether this instance has authentication material for a real API call."""
        return bool(self.access_token)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.access_token}"}

    async def _ensure_token(self):
        if self.access_token:
            return
        token_data = load_token("google")
        if token_data and token_data.get("access_token") and google_grants(token_data, "gmail"):
            self.access_token = token_data["access_token"]
            clear_not_authenticated("Gmail")
            logger.info("Gmail: token restored from persistent store")

    async def _request(self, method: str, path: str, **kwargs):
        await self._ensure_token()
        if not self.access_token:
            require_google_permission("gmail", "gmail", load_token("google"))
            raise NotAuthenticated(
                "Gmail not authenticated — connect your Google account in Settings"
            )
        with connector_io():
            resp = await self._do_request(method, path, **kwargs)
        clear_failures("gmail")
        return resp

    @resilient_call(
        max_retries=2,
        timeout=15.0,
        backoff_base=1.0,
        backoff_max=3.0,
        circuit_breaker_key="plugin:gmail",
        circuit_breaker_threshold=3,
        metrics_agent_id="gmail",
        metrics_backend="google-api",
        final=(ConnectorRefused,),
        may_repeat=may_ask_again,
    )
    async def _do_request(self, method: str, path: str, **kwargs):
        url = f"{self.api_base}{path}"
        headers = kwargs.pop("headers", {})
        headers.update(self._headers())
        for attempt in range(2):
            resp = await ask_google(self.client, method, url, "gmail", headers=headers, **kwargs)
            if resp.status_code == 401 and attempt == 0:
                new_token = await refresh_google_token(asked_by="gmail")
                if new_token:
                    self.access_token = new_token
                    headers.update(self._headers())
                    continue
            check_google_answer(resp, "gmail", method)
            return resp
        return resp

    async def list_messages(self, max_results: int = 10,
                            query: str = "") -> list[dict]:
        try:
            params = {"maxResults": max_results}
            if query:
                params["q"] = query
            resp = await self._request("GET", "/messages", params=params)
            data = resp.json()
            messages = data.get("messages", [])
            result = []
            for m in messages[:max_results]:
                detail = await self.get_message(m["id"])
                if detail:
                    result.append(detail)
            return result
        except NotAuthenticated as e:
            # EmailProbe polls this every autonomy tick; an unconnected account
            # is not a fault and must not be logged as one on every pass.
            log_not_authenticated(logger, "Gmail", e)
            return [{"error": f"Gmail error: {e}"}]
        except Exception as e:  # noqa: BLE001 - every fault becomes a class (D24)
            failure = report_google_failure(logger, e, "gmail")
            return [{"error": str(failure), "failure": failure.public()}]

    async def get_message(self, message_id: str) -> Optional[dict]:
        """The message's headers, None when Gmail no longer has it; other faults are raised."""
        try:
            resp = await self._request(
                "GET", f"/messages/{message_id}",
                params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
            )
            data = resp.json()
            headers = {h["name"]: h["value"] for h in data.get("payload", {}).get("headers", [])}
            return {
                "id": message_id,
                "from": headers.get("From", ""),
                "subject": headers.get("Subject", ""),
                "date": headers.get("Date", ""),
                "snippet": data.get("snippet", ""),
            }
        except NotAuthenticated:
            raise
        except Exception as e:  # noqa: BLE001 - every fault becomes a class (D24)
            failure = report_google_failure(logger, e, "gmail")
            if failure.failure_class == OTHER:
                return None              # this one message is gone; the others can still be read
            raise failure from None

    async def send_email(self, to: str, subject: str,
                         body: str, cc: str = "") -> bool:
        """True when Gmail took the message; raises :class:`ConnectorFailure` when it did not."""
        try:
            msg = MIMEText(body)
            msg["To"] = to
            msg["Subject"] = subject
            if cc:
                msg["Cc"] = cc
            raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
            await self._request("POST", "/messages/send", json={"raw": raw})
            logger.info("Gmail: message sent")
            return True
        except NotAuthenticated:
            raise
        except Exception as e:  # noqa: BLE001 - every fault becomes a class (D24)
            raise report_google_failure(logger, e, "gmail", writes=True) from None

    async def close(self):
        await self.client.close()
