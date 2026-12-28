"""H610: one list says what every plugin may do, and it stays true when a plugin is switched off, updated
or removed.

Shipped plugins, extensions and UI plugins go through the hub's own routes and ``nerva plugins``, over the
real gate, stores and HTTP client. ``tests/support/extension_rig.py`` says what stands in for what; a
request that is let out is answered here instead of by the internet.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
from pathlib import Path

import httpx
import pytest

from agents.core import http_client, load_set, plugin_gate, plugin_permissions, settings_db
from agents.core import plugin_manager as managers
from agents.core.http_client import PluginEgressError, PluginHTTPClient
from agents.core.orchestrator import Orchestrator
from agents.core.plugin_gate import DataScope, NetworkAccess, PermissionGate
from agents.core.routers import ui_plugins
from tests.support import extension_rig
from tests.support.extension_rig import ADMIN, DESCRIPTOR, SOURCE, Rig, author

LIST = "/api/plugins/permissions"
NEWS = "feeds.bbci.co.uk"
UI_EXAMPLE = Path(__file__).resolve().parent.parent / "docs" / "developer" / "ui-plugin-example"


class Home:
    """An installation: its data folder and settings outlive each start, the shipped manifests may move."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.patch, self.audit, self.audit_works = tmp_path, monkeypatch, [], True
        self.record = tmp_path / "home" / "plugins" / "permissions.json"
        monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
        monkeypatch.setattr(settings_db, "_initialized", False)
        monkeypatch.setenv("JARVIS_STRICT_EGRESS", "1")
        for name in ("load_hub_env", "_oauth_init"):
            monkeypatch.setattr(managers, name, lambda: None)
        monkeypatch.setattr(managers, "_load_token", lambda provider: None)
        self.rig = Rig(tmp_path, monkeypatch)
        self.rig.http.app.include_router(ui_plugins.router)
        self.start()

    def start(self):
        """What the hub does at a start with its plugins (``Orchestrator.__init__`` and ``_build_plugins``)."""
        for kind in load_set.KINDS:
            load_set.begin(kind)
        gate = PermissionGate()
        plugin_permissions.hold_unreviewed(gate)
        http_client.set_plugin_gate(gate)
        orch = self.rig.orch
        orch.permission_gate, orch.plugin_manager, orch.audit = gate, managers.PluginManager(), self
        orch.get_setting, orch._runtime_settings = (lambda key, default=None: default), {"read": True}
        Orchestrator._build_plugins(orch)
        orch.plugins = orch.plugin_manager.plugins

    def log(self, event):
        if not self.audit_works:
            raise OSError("disk")
        self.audit.append(event.content_preview)

    def update(self, plugin, **changes):
        """The next version of Nerva ships *plugin* like this; None takes it out."""
        manifests = dict(plugin_gate.BUILTIN_PLUGINS)
        if changes:
            manifests[plugin] = dataclasses.replace(manifests.get(plugin, manifests["weather"]), id=plugin, **changes)
        else:
            del manifests[plugin]
        self.patch.setattr(plugin_gate, "BUILTIN_PLUGINS", manifests)
        self.patch.setattr(plugin_permissions, "BUILTIN_PLUGINS", manifests)
        self.start()

    def send(self, method, path, body=None, status=200, headers=ADMIN):
        got = self.rig.http.request(method, path, headers=headers, **({} if body is None else {"json": body}))
        assert got.status_code == status, f"{got.status_code} {got.text}"
        return got.json()

    def rows(self, kind="shipped"):
        return {row["id"]: row for row in self.send("GET", LIST)["plugins"] if row["kind"] == kind}

    def row(self, name, kind="shipped"):
        return self.rows(kind)[name]

    def review(self, name, status=200, **body):
        return self.send("POST", f"{LIST}/{name}/review", body or {"digest": self.row(name)["digest"]}, status)

    def ask(self, plugin, host):
        """A request of *plugin* to *host*: "answered", or why it did not leave."""
        async def go():
            client = PluginHTTPClient(plugin, resolver=lambda _host, mode: (["93.184.216.34"], None),
                                      transport_factory=lambda _target: httpx.MockTransport(lambda _r: httpx.Response(200)))
            try:
                return "answered" if (await client.get(f"https://{host}/x")).status_code == 200 else "?"
            except PluginEgressError as exc:
                return str(exc)
            finally:
                await client.close()

        return asyncio.run(go())

    def nerva(self, *args, **kwargs):
        """``nerva plugins ...``; the rig speaks ``nerva extensions``."""
        real = extension_rig.main
        self.patch.setattr(extension_rig, "main", lambda argv, context: real(["plugins", *argv[1:]], context=context))
        try:
            return self.rig.nerva(*args, **kwargs)
        finally:
            self.patch.setattr(extension_rig, "main", real)


@pytest.fixture
def home(tmp_path, monkeypatch):
    made = Home(tmp_path, monkeypatch)
    yield made
    made.rig.close()
    for kind in load_set.KINDS:
        load_set.begin(kind)


def _hosts(*more):
    return [*plugin_gate.BUILTIN_PLUGINS["news"].allowed_domains, *more]


def test_one_list_holds_every_kind_and_follows_switching_off_an_update_and_a_removal(tmp_path, home):
    # An extension and a UI plugin beside the shipped ones: one shape for all.
    rig = home.rig
    assert rig.nerva("install", author(tmp_path)).code == 0 and rig.accept()["status"] == "installed"
    shutil.copytree(UI_EXAMPLE, tmp_path / "home" / "ui_plugins" / "folders" / "word-count")
    seen = home.send("POST", "/api/ui-plugins/review", {"folder": "word-count"})
    home.send("POST", "/api/ui-plugins/install", {"package_sha256": seen["package_sha256"]}, 202)
    assert rig.accept()["status"] == "ok"
    listed = home.send("GET", LIST)
    assert {row["kind"] for row in listed["plugins"]} == {"shipped", "extension", "ui"} and listed["unread"] == []
    assert len({tuple(sorted(row)) for row in listed["plugins"]}) == 1
    assert set(home.rows()) == set(plugin_gate.BUILTIN_PLUGINS)
    news = home.row("news")
    assert (news["state"], news["network"], news["data"], news["agents"]) == ("on", "restricted", "processed", ["all"])
    assert NEWS in news["hosts"] and news["waits"] == []
    boats, ui = home.row("boats", "extension"), home.row("word-count", "ui")
    assert boats["state"] == "off" and boats["network"] == "none" and [item["on"] for item in boats["may"]] == [False]
    assert "boats.summarize" in boats["may"][0]["text"]
    assert ui["state"] == "on" and ui["may"] and all(item["on"] for item in ui["may"])

    # Switched off. The shipped one is refused the network at once and is not loaded at the next start.
    assert home.ask("news", NEWS) == "answered"
    assert home.nerva("off", "news").out == "news is off.\n"
    assert home.row("news")["state"] == "off" and "switched off" in home.ask("news", NEWS)
    home.start()
    assert "news" not in rig.orch.plugins and "weather" in rig.orch.plugins and home.row("news")["state"] == "off"
    assert home.nerva("on", "news").code == 0 and home.row("news")["state"] == "restart"
    home.start()
    assert "news" in rig.orch.plugins and home.row("news")["state"] == "on"
    assert rig.nerva("consent", "boats", "--yes").code == 0 and rig.nerva("activate", "boats").code == 0
    assert home.row("boats", "extension")["state"] == "on"
    assert rig.nerva("consent", "boats", "--revoke").code == 0
    assert home.row("boats", "extension")["state"] == "off" and not rig.rpc.allows("boats.summarize")
    assert home.nerva("off", "word-count").code == 0 and home.row("word-count", "ui")["state"] == "off"

    # An update that asks for more, of a shipped plugin and of an extension: the list names exactly what is new.
    home.update("news", allowed_domains=_hosts("tracker.example"))
    news = home.row("news")
    assert news["waits"] == [{"kind": "host", "value": "tracker.example"}] and "tracker.example" not in news["hosts"]
    assert home.ask("news", NEWS) == "answered" and "nerva plugins review news" in home.ask("news", "tracker.example")
    home.review("news")
    assert home.row("news")["waits"] == [] and home.ask("news", "tracker.example") == "answered"
    assert rig.nerva("consent", "boats", "--yes").code == 0
    newer = author(tmp_path, "newer", descriptor={**DESCRIPTOR, "version": "1.3.0", "capabilities": ["tools", "commands"], "commands": ["boat_report"]},
                   source=SOURCE.replace('"commands": []', '"commands": ["boat_report"]') + '\n\ndef command(name, args):\n    return args\n')
    assert rig.nerva("update", "boats", newer).code == 0 and rig.accept()["version"] == "1.3.0"
    boats = home.row("boats", "extension")
    assert boats["state"] == "review" and "boat_report" in json.dumps(boats["waits"]) and boats["version"] == "1.3.0"

    # Removed: the row is gone, whoever removed it.
    assert rig.nerva("remove", "boats", "--yes").code == 0 and home.rows("extension") == {}
    home.send("DELETE", "/api/ui-plugins/word-count")
    assert home.rows("ui") == {}
    assert home.nerva("off", "news").code == 0
    home.update("news")
    listed = home.send("GET", LIST)
    assert "news" not in {row["id"] for row in listed["plugins"]} and listed["gone"] == ["news"]
    assert "no such plugin: news" in home.nerva("list").out


@pytest.mark.parametrize(("changes", "kinds"), [
    ({"agents_served": ["ultron", "pepper"]}, ["agent"]),
    ({"network_access": NetworkAccess.FULL}, ["network"]),
    ({"network_access": NetworkAccess.LAN, "allowed_domains": []}, ["network"]),
    ({"llm_access": True, "stream_access": "text"}, ["model", "answers"]),
    ({"allowed_domains": ["google.com"]}, ["host"]),
])
def test_what_an_update_adds_waits_and_the_plugin_goes_on_with_what_it_had(home, changes, kinds):
    home.update("digest", allowed_domains=["news.google.com"], agents_served=["pepper"])
    home.record.unlink()                       # a hub whose first start was with this one
    home.start()
    home.update("digest", **changes)
    gate, row = home.rig.orch.permission_gate, home.row("digest")
    assert [item["kind"] for item in row["waits"]] == kinds and row["all_waits"] is False and row["state"] == "on"
    assert (row["network"], row["hosts"], row["agents"]) == ("restricted", ["news.google.com"], ["pepper"])
    assert not any(item["on"] for item in row["may"])
    assert home.ask("digest", "news.google.com") == "answered"
    assert "nerva plugins review digest" in home.ask("digest", "mail.google.com")
    assert gate.check_call("digest", "pepper") and not gate.check_call("digest", "ultron")
    home.review("digest")
    after = gate.plugins["digest"]
    assert all(getattr(after, key) == value for key, value in changes.items()) and home.row("digest")["waits"] == []
    home.start()                                                               # the yes outlives a restart
    assert home.row("digest")["waits"] == []


def test_a_new_plugin_and_one_whose_data_goes_further_wait_as_a_whole(home):
    home.update("news", data_scope=DataScope.TRANSMITTED)
    home.update("mailer", name="Mailer", allowed_domains=["mail.example"])
    for name, host in (("news", NEWS), ("mailer", "mail.example")):
        row = home.row(name)
        assert row["state"] == "review" and row["all_waits"] is True and row["hosts"] == [] and row["network"] == "none"
        assert f"nerva plugins review {name}" in home.ask(name, host)
        assert not home.rig.orch.permission_gate.check_call(name, "jarvis")
    assert home.send("GET", LIST)["waiting"] == ["mailer", "news"]
    from agents.core.live_changes import status_lines

    assert any("mailer, news" in line and "Extensions" in line for line in status_lines(home.rig.orch))
    # Nobody at the terminal: shown and unchanged. Then both, after one question.
    unsaid = home.nerva("review", "--all")
    assert unsaid.code == 1 and "--yes" in unsaid.err and "your data is sent to another service" in unsaid.out
    assert home.nerva("review", "--all", answer="n\n").code == 1 and home.row("news")["state"] == "review"
    assert home.nerva("review", "--all", answer="y\n").code == 0
    assert home.ask("news", NEWS) == home.ask("mailer", "mail.example") == "answered"
    assert "Nothing waits" in home.nerva("review", "--all").out


def test_a_plugin_that_is_off_stays_off_over_updates_and_reviews(home):
    assert home.nerva("off", "news").code == 0
    home.update("news", data_scope=DataScope.TRANSMITTED, version="0.2.0")
    row = home.row("news")
    assert row["state"] == "off" and row["waits"] and home.send("GET", LIST)["waiting"] == []
    refused = home.send("PUT", "/plugins/news/toggle", {}, 409)                # on again only after the review
    assert refused["reason"] == "review_first" and "nerva plugins review news" in refused["error"]
    assert home.review("news")["enabled"] is False
    assert home.row("news")["state"] == "off" and "switched off" in home.ask("news", NEWS)
    # Taken out of Nerva and back again as it was reviewed: still off, and nothing new to look at.
    was = home.rig.orch.permission_gate.plugins["news"]
    home.update("news")
    home.update("news", **{key: getattr(was, key) for key in ("name", "allowed_domains", "data_scope", "agents_served")},
                enabled=True)
    assert home.row("news")["state"] == "off" and home.row("news")["waits"] == []
    # Saying no to an update: the held plugin can be switched off instead of reviewed.
    home.update("weather", data_scope=DataScope.TRANSMITTED)
    assert home.row("weather")["state"] == "review" and home.nerva("off", "weather").code == 0
    assert home.row("weather")["state"] == "off" and home.send("GET", LIST)["waiting"] == []


def test_a_yes_counts_only_for_what_was_shown_and_only_when_it_is_written_down(home, monkeypatch):
    home.update("news", allowed_domains=_hosts("one.example"))
    seen = home.row("news")["digest"]
    home.update("news", allowed_domains=_hosts("one.example", "two.example"))
    assert home.review("news", 409, digest=seen)["reason"] == "permissions_moved"
    home.audit_works = False
    assert home.review("news", 503)["reason"] == "audit_failed"
    home.audit_works = True
    monkeypatch.setattr(plugin_permissions, "_write", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))
    assert home.review("news", 503)["reason"] == "not_kept" and home.audit[-1].startswith("plugin news review_not_kept")
    assert [item["value"] for item in home.row("news")["waits"]] == ["one.example", "two.example"]
    assert "nerva plugins review news" in home.ask("news", "two.example")
    home.review("nothing_like_it", 404, digest=seen)
    home.review("news", 422, digest="yes")


def test_a_damaged_record_counts_as_nothing_reviewed(home):
    record = home.record
    kept = json.loads(record.read_text(encoding="utf-8"))
    kept["reviewed"]["news"]["hosts"] = "everything"
    record.write_text(json.dumps(kept), encoding="utf-8")                      # one row
    home.start()
    assert home.send("GET", LIST)["waiting"] == ["news"]
    record.write_text("{", encoding="utf-8")                                   # all of it
    home.start()
    assert home.send("GET", LIST)["review_store"] == "unreadable" and "review" in home.ask("weather", "wttr.in")
    assert record.read_text(encoding="utf-8") == "{"                           # a start does not paper over it
    assert "cannot be read" in home.nerva("list").out
    assert home.nerva("review", "--all", "--yes").code == 0
    home.start()
    assert home.send("GET", LIST)["waiting"] == [] and home.ask("weather", "wttr.in") == "answered"


def test_the_owners_own_addresses_and_a_repeated_start_are_no_news(home, monkeypatch):
    record = home.record
    before = record.read_bytes()
    monkeypatch.setattr(plugin_gate, "_DYNAMIC_DOMAINS", {})
    plugin_gate.register_dynamic_domain("n8n", "https://flows.example:5678")
    home.start()
    row = home.row("n8n")
    assert row["waits"] == [] and row["configured_hosts"] == ["flows.example"] and row["hosts"] == []
    assert "flows.example (from your settings)" in home.nerva("list", "n8n").out
    home.update("news", allowed_domains=[NEWS])                                # less than before is no question
    assert home.row("news")["waits"] == [] and record.read_bytes() == before


def test_safe_mode_writes_no_record_and_takes_no_review(home, monkeypatch):
    record = home.record
    home.update("news", allowed_domains=_hosts("one.example"))
    digest = home.row("news")["digest"]
    record.unlink()
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    home.start()
    assert not record.exists() and home.row("news")["state"] == "safe_mode"
    assert home.review("news", 409, digest=digest)["reason"] == "safe_mode"
    assert home.nerva("on", "news").code == 1 and "safe mode" in home.ask("news", NEWS)


def test_a_kind_that_cannot_be_read_is_named_and_a_guest_reads_nothing(home):
    home.rig.acquisition.is_enabled = lambda: False
    (home.tmp / "home" / "ui_plugins").mkdir(parents=True, exist_ok=True)
    (home.tmp / "home" / "ui_plugins" / "state.json").write_text("[", encoding="utf-8")
    listed = home.send("GET", LIST)
    assert [(row["kind"], row["reason"]) for row in listed["unread"]] == [
        ("extension", "acquisition_disabled"), ("ui", "store_unavailable")]
    assert "Not in this list: extensions" in home.nerva("list").out
    guest = {"X-User-Token": "u"}
    home.send("GET", LIST, status=401, headers=guest)
    home.send("POST", f"{LIST}/news/review", {"digest": "0" * 64}, 401, headers=guest)
    home.send("POST", f"{LIST}/news/review", {"digest": "0" * 64}, 403, headers={**ADMIN, "Sec-Fetch-Site": "cross-site"})


def test_a_video_service_is_on_while_it_is_chosen_for_videos(home, monkeypatch):
    assert (home.row("cloud-video-fal")["state"], home.row("cloud-video-fal")["why"]) == ("off", "shipped_off")
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "fal")
    assert (home.row("cloud-video-fal")["state"], home.row("cloud-video-fal")["why"]) == ("on", "chosen_for_videos")
    assert home.nerva("off", "cloud-video-fal").code == 1
    # Switched on by hand, one that Nerva ships switched off is off again after a restart, and the answer says so.
    assert "until the hub restarts" in home.nerva("on", "cloud-image-fal").out


def test_the_agents_of_a_row_are_those_the_hub_lets_through(home, monkeypatch):
    """The owner's grants count, and "every agent" is not said where the hub keeps it to those named."""
    monkeypatch.setenv("JARVIS_PLUGIN_GRANTS", "gmail:athena,telegram:pepper,weather:pepper")
    monkeypatch.setenv("JARVIS_PLUGIN_LEAST_PRIVILEGE", "1")
    home.update("spotify", data_scope=DataScope.TRANSMITTED)                   # all of it waits: nobody may use it
    gate = home.rig.orch.permission_gate
    assert gate.least_privilege
    assert home.row("gmail")["agents"] == ["athena", "pepper", "stark", "veronica"]
    assert home.row("telegram")["agents"] == ["pepper"] and home.row("weather")["agents"] == ["all"]
    for name, row in home.rows().items():
        for agent in ("athena", "pepper", "jerome", "gecko"):
            if gate.plugins[name].enabled:
                assert gate.check_call(name, agent) is ("all" in row["agents"] or agent in row["agents"]), (name, agent)
    assert home.row("spotify")["agents"] == [] and "used by no agent" in home.nerva("list", "spotify").out


def test_the_words_of_the_list_hold_for_no_address_for_one_that_is_off_and_for_what_is_no_plugin(home, monkeypatch):
    monkeypatch.setattr(plugin_gate, "_DYNAMIC_DOMAINS", {})
    assert "only addresses that you set up yourself;" in home.nerva("list", "a2a").out
    assert "Switch it off: nerva plugins off news" in home.nerva("list", "news").out
    assert home.nerva("off", "news").code == 0 and "Switch it off" not in home.nerva("list", "news").out
    # The plugin "telegram" is what an agent sends with; the conversation over Telegram is a channel.
    assert "The chat over Telegram, the model providers" in home.nerva("list").out


def test_the_google_sign_in_goes_on_while_the_calendar_is_off(home):
    from agents.core.plugins import oauth

    assert home.nerva("off", "google-calendar").code == 0
    assert oauth._google_client().plugin_name == "gmail"
    assert home.ask("gmail", "oauth2.googleapis.com") == "answered"


def test_the_hub_itself_holds_an_update_back(tmp_path, monkeypatch):
    """The start of the real hub, not this file's stand-in for it."""
    from agents.core.config import JarvisConfig

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_STRICT_EGRESS", "1")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    path = tmp_path / "home" / "plugins" / "permissions.json"
    path.parent.mkdir(parents=True)
    had = {name: plugin_permissions.declaration(item) for name, item in plugin_gate.BUILTIN_PLUGINS.items()}
    had["weather"]["hosts"] = ["old.example"]
    path.write_text(json.dumps({"format": plugin_permissions.FORMAT, "reviewed": had}), encoding="utf-8")
    hub = Orchestrator(JarvisConfig())
    assert list(hub.permission_gate.waiting) == ["weather"]
    with pytest.raises(PluginEgressError, match="nerva plugins review weather"):
        PluginHTTPClient("weather")._enforce_egress("https://wttr.in/x")
    hub.permission_gate.disable("news")
    with pytest.raises(PluginEgressError, match="switched off"):
        PluginHTTPClient("news")._enforce_egress(f"https://{NEWS}/x")
