"""
apple_health.py — Apple Health plugin.

Reads sleep, HRV, and activity data via a LAN companion bridge.
Agents served: hercules (fitness, sleep, nutrition).
Data scope: LOCAL_ONLY — health data never leaves the local network.
"""

import asyncio
import contextlib
import logging
import time

import httpx

from ..http_client import PluginHTTPClient

logger = logging.getLogger("jarvis.plugins.apple_health")

DEFAULT_BRIDGE_URL = "http://192.168.1.100:8081"


class AppleHealthPlugin:
    def __init__(self, bridge_url: str = DEFAULT_BRIDGE_URL, configured: bool | None = None):
        self.bridge_url = bridge_url.rstrip("/")
        self.client = PluginHTTPClient.for_plugin("apple-health")
        self._configured = bool(configured) if configured is not None else self.bridge_url != DEFAULT_BRIDGE_URL

        #: Whether the bridge last answered with health records; None before the first.
        self.answered: bool | None = None
        self._checked_at = 0.0
        self._checking = asyncio.Lock()

    def available(self) -> bool:
        """True only when the owner explicitly configured the LAN health bridge. Whether the
        bridge answers is ``degradation_info``."""
        return self._configured

    def degradation_info(self) -> dict | None:
        """None when the bridge last answered; otherwise why there is no data."""
        if self.answered:
            return None
        if not self._configured:
            return {"reason": "no Apple Health bridge is set", "needs": ["APPLE_HEALTH_BRIDGE_URL"]}
        return {
            "reason": "not connected: the Apple Health bridge "
                      + ("did not answer" if self.answered is False else "has not answered yet"),
            "needs": ["the bridge running at the address in APPLE_HEALTH_BRIDGE_URL"],
        }

    #: The longest one check may take, both questions together.
    CHECK_SECONDS = 2.0

    async def check(self) -> None:
        """Ask the bridge, so the pages that show a plugin's state say what is true now. An
        answer is kept for 20 s, a silence for 60 s."""
        if not self._configured:
            return
        async with self._checking:
            if self.answered is not None and time.monotonic() - self._checked_at < (20 if self.answered else 60):
                return
            answered = False
            # httpx limits each read; a device that sends a byte a second would hold the page.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.CHECK_SECONDS):
                    for kind in ("activity", "sleep"):      # a bridge may serve only some of them
                        records, reached = await self._ask(kind, 1, timeout=self.CHECK_SECONDS)
                        answered = records is not None
                        if answered or not reached:
                            break
            self._note(answered)

    def _note(self, answered: bool) -> None:
        self.answered, self._checked_at = answered, time.monotonic()

    async def _ask(self, kind: str, days: int, *, timeout: float = 8.0) -> tuple[list[dict] | None, bool]:
        """``(records, whether the address was reached)``. Any web server can answer 200;
        only a list of records is the bridge, so anything else is None."""
        try:
            resp = await self.client.get(
                f"{self.bridge_url}/health/{kind}",
                params={"days": days},
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            records = data if isinstance(data, list) else data.get("data")
            return (records if isinstance(records, list) else None), True
        except (httpx.ConnectError, httpx.TimeoutException):
            # Optional LAN bridge — expected to be absent. DEBUG so it doesn't flood the log
            # every autonomy tick when the bridge isn't running.
            logger.debug(f"Apple Health bridge not reachable at {self.bridge_url}")
            return None, False
        except Exception as e:
            logger.debug(f"Apple Health {kind} error: {e}")
            return None, True

    async def _records(self, kind: str, days: int) -> list[dict]:
        records, reached = await self._ask(kind, days)
        if records is not None or not reached:
            self._note(records is not None)
        return records or []

    async def get_sleep(self, days: int = 1) -> list[dict]:
        return await self._records("sleep", days)

    async def get_hrv(self, days: int = 1) -> list[dict]:
        return await self._records("hrv", days)

    async def get_activity(self, days: int = 1) -> list[dict]:
        return await self._records("activity", days)

    async def get_steps(self, days: int = 1) -> list[dict]:
        return await self._records("steps", days)

    async def get_workouts(self, days: int = 1) -> list[dict]:
        return await self._records("workouts", days)

    async def get_summary(self, days: int = 1) -> dict:
        sleep = await self.get_sleep(days)
        hrv = await self.get_hrv(days)
        activity = await self.get_activity(days)
        steps = await self.get_steps(days)
        workouts = await self.get_workouts(days)

        return {
            "sleep": sleep,
            "hrv": hrv,
            "activity": activity,
            "steps": steps,
            "workouts": workouts,
            "days": days,
            "source": self.bridge_url,
        }

    async def close(self):
        await self.client.close()
