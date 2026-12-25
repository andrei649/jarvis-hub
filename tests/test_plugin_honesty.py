"""
tests/test_plugin_honesty.py — per-plugin runtime honesty verdict + configured() fix.

The HUD honesty badges read a single per-plugin verdict (live vs needs_config).
This covers the resolver, the `configured()`-detection regression fix (iot_control
used `configured()`, which the /plugins runtime check ignored → it falsely reported
configured), and the keyless-plugin path.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'agents'))

from agents.core.plugins.balance import BalanceReaderPlugin
from agents.core.plugins.honesty import honesty_for
from agents.core.plugins.iot_control import IoTControlPlugin
from agents.core.plugins.weather import WeatherPlugin
from agents.core.routers.plugins import _plugin_runtime_configuration


class TestHonestyFor:
    def test_keyless_live(self):
        v = honesty_for("weather", True, "loaded")
        assert v["status"] == "live"
        assert v["reason"] == "no setup required"
        assert v["needs"] == []

    def test_webread_is_keyless_and_resolves_to_the_search_plugin(self):
        """The page reader is an egress identity of the search plugin (HA-5a): the HUD
        must not render it as a plugin awaiting a config it does not have."""
        from types import SimpleNamespace

        from agents.core.plugins.honesty import live_plugin_for

        v = honesty_for("webread", True, "loaded")
        assert v["status"] == "live" and v["needs"] == []
        search = object()
        assert live_plugin_for(SimpleNamespace(plugins={"websearch": search}), "webread") is search

    def test_configured_live(self):
        v = honesty_for("balance", True, "available()")
        assert v["status"] == "live" and v["reason"] == "configured"

    def test_needs_config_lists_requirements(self):
        v = honesty_for("iot-control", False)
        assert v["status"] == "needs_config"
        assert "plugins.tuya_secret" in v["needs"]

    def test_unknown_plugin_says_something_actionable(self):
        """A needs_config verdict must never render an amber chip with an empty tooltip.

        This used to assert ``needs == []``, which is what produced the other half of the
        ADV-069 finding: the badge told the owner to configure something and could not
        say what. An unlisted plugin genuinely has no declared requirement, so the honest
        answer is to say *that* rather than to say nothing.
        """
        needs = honesty_for("mystery", False)["needs"]
        assert needs, "needs_config with nothing to configure"
        assert "none is declared" in needs[0]


class TestConfiguredDetection:
    def test_iot_configured_method_now_honored(self):
        # Regression: configured() (no underscore) was ignored, so an unconfigured
        # Tuya plugin reported configured/"loaded". It must now read as unconfigured.
        configured, source = _plugin_runtime_configuration(IoTControlPlugin())
        assert configured is False and source == "configured()"
        configured2, _ = _plugin_runtime_configuration(
            IoTControlPlugin(client_id="c", secret="s", device_id="d"))
        assert configured2 is True

    def test_balance_available_still_honored(self):
        configured, source = _plugin_runtime_configuration(BalanceReaderPlugin())
        assert configured is False and source == "available()"

    def test_keyless_plugin_reports_loaded(self):
        configured, source = _plugin_runtime_configuration(WeatherPlugin())
        assert configured is True and source == "loaded"

    def test_not_loaded(self):
        assert _plugin_runtime_configuration(None) == (False, "not-loaded")

    def test_end_to_end_iot_needs_config(self):
        configured, source = _plugin_runtime_configuration(IoTControlPlugin())
        v = honesty_for("iot-control", configured, source)
        assert v["status"] == "needs_config"
        assert "plugins.tuya_secret" in v["needs"]


class TestHealthBridge:
    """An address is not a connection: live only after the bridge answered with records."""

    ADDRESS = "http://192.168.1.50:8081"

    def _row(self, monkeypatch, address, handler=None, times=1):
        """The apple-health row the Health and Plugins pages read, and the requests made."""
        from types import SimpleNamespace

        import httpx
        from fastapi.testclient import TestClient

        from agents import web
        from agents.core.plugin_gate import PermissionGate
        from agents.core.plugins.apple_health import AppleHealthPlugin

        asked = []

        async def get(url, **kwargs):
            asked.append(url)
            answer = handler(url)
            if isinstance(answer, Exception):
                raise answer
            return httpx.Response(answer[0], json=answer[1], request=httpx.Request("GET", url))

        monkeypatch.delenv("APPLE_HEALTH_BRIDGE_URL", raising=False)
        plugin = AppleHealthPlugin(bridge_url=address, configured=bool(address))
        plugin.client = SimpleNamespace(get=get)
        orch = SimpleNamespace(plugins={"apple-health": plugin}, permission_gate=PermissionGate())
        monkeypatch.setattr(web, "orch", orch)
        client = TestClient(web.app)
        rows = [{"id": "apple-health"}]
        for _ in range(times):
            rows = client.get("/plugins").json()["plugins"]
        return next(r for r in rows if r["id"] == "apple-health"), asked, plugin

    def test_an_address_with_a_silent_bridge_is_not_live(self, monkeypatch):
        import httpx
        row, asked, _ = self._row(monkeypatch, self.ADDRESS, lambda url: httpx.ConnectError("no route"), times=3)
        assert row["configured"] is True and row["degraded"] is True
        assert row["honesty"]["status"] != "live"
        assert "did not answer" in row["degraded_reason"] and "did not answer" in row["honesty"]["reason"]
        assert len(asked) == 1          # a page that polls does not wait on it each time

    def test_a_server_that_is_not_the_bridge_is_not_live(self, monkeypatch):
        for answer in ((200, {"hello": "router"}), (404, {}), (500, [])):
            row, _, _ = self._row(monkeypatch, self.ADDRESS, lambda url, a=answer: a)
            assert row["honesty"]["status"] != "live", answer

    def test_a_bridge_that_answered_is_live_even_with_no_records_today(self, monkeypatch):
        for answer in ((200, []), (200, {"data": [{"steps": 10}]})):
            row, _, _ = self._row(monkeypatch, self.ADDRESS, lambda url, a=answer: a)
            assert row["honesty"]["status"] == "live" and row["degraded"] is False

    def test_no_address_is_not_configured_and_nothing_is_asked(self, monkeypatch):
        row, asked, _ = self._row(monkeypatch, "", lambda url: (200, []))
        assert row["configured"] is False and row["honesty"]["status"] == "needs_config"
        assert asked == []

    async def test_a_bridge_that_stops_answering_stops_being_live(self, monkeypatch):
        import httpx
        now = {"answer": (200, [])}
        _, _, plugin = self._row(monkeypatch, self.ADDRESS, lambda url: now["answer"])
        assert plugin.degradation_info() is None
        now["answer"] = httpx.ReadTimeout("slow")
        assert await plugin.get_sleep() == []
        assert plugin.degradation_info() is not None

    @pytest.mark.parametrize("path", ["/api/system-map", "/api/capabilities", "/api/metrics/capabilities"])
    @pytest.mark.parametrize("live", [True, False])
    def test_the_other_pages_ask_the_bridge_too_after_a_restart(self, monkeypatch, path, live):
        """These build their own plugin rows, and said needs_config for a working bridge
        until somebody opened the Plugins page."""
        import httpx
        from fastapi.testclient import TestClient

        from agents import web
        answer = (200, []) if live else httpx.ConnectError("no route")
        _, asked, _ = self._row(monkeypatch, self.ADDRESS, lambda url: answer, times=0)
        assert asked == []
        body = TestClient(web.app).get(path, headers={"X-Admin-Token": "t"}).json()
        assert asked
        if path == "/api/system-map":
            stats = body["nodes"]["plugins"]["stats"]
            assert (stats["live"], stats["needs_config"]) == ((1, 0) if live else (0, 1))
            return
        row = next(r for r in body["capabilities"] if r["id"] == "plugin:apple-health")
        verdict = row["detail"]["honesty"]
        assert (verdict["status"] == "live") is live
        if not live:        # the address is set, so it is not what is missing
            assert "did not answer" in verdict["reason"]
            assert verdict["needs"] == ["the bridge running at the address in APPLE_HEALTH_BRIDGE_URL"]

    def test_a_bridge_that_sends_a_byte_at_a_time_does_not_hold_the_page(self, monkeypatch):
        import asyncio
        import time
        from types import SimpleNamespace

        from agents.core.plugins.apple_health import AppleHealthPlugin

        async def drip(url, **kwargs):      # each read is quick, the answer never ends
            for _ in range(200):
                await asyncio.sleep(0.05)
        monkeypatch.setattr(AppleHealthPlugin, "CHECK_SECONDS", 0.2, raising=False)
        plugin = AppleHealthPlugin(bridge_url=self.ADDRESS, configured=True)
        plugin.client = SimpleNamespace(get=drip)
        start = time.monotonic()
        asyncio.run(asyncio.wait_for(plugin.check(), 3))
        assert time.monotonic() - start < 1.5
        assert "did not answer" in plugin.degradation_info()["reason"]

    def test_a_copied_example_file_sets_no_address(self):
        from pathlib import Path
        lines = (Path(__file__).resolve().parent.parent / ".env.example").read_text(encoding="utf-8").splitlines()
        assert not [ln for ln in lines if ln.startswith("APPLE_HEALTH_BRIDGE_URL=http")]
