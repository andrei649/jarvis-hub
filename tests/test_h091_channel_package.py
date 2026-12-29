"""H091: an owner adds a messenger from a package, and no file of Nerva is changed for it.

The package is ``tests/fixtures/extensions/loopchat``. It goes in as any author's extension does: ``nerva
extensions install``, the card, the consent, the activation. The hub is the real app with its lifespan, the
commands are the real ``nerva``, and the messenger answers on loopback over TLS under the certificate of
the one host the package names (``tests/support/loop_chat.py``). What is not real is the container: the
package's code runs in a Python process of its own (``LocalRunner``). ``tests/test_h570_live_docker_consent.py``
shows what the container keeps in.
"""
from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core.extensions.consent import declared_digest, granted_surface
from agents.core.extensions.manifest import ManifestError, parse_manifest
from tests.support.loop_chat import HOST, KEY, OTHER_KEY, LoopChat
from tests.support.telegram_setup import nerva
from tests.test_h066_chat_edit_permission import Model
from tests.test_h566_h571_extension_install import PINNED_IMAGE, LocalRunner

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "tests" / "fixtures" / "extensions" / "loopchat"
DESCRIPTOR = json.loads((FOLDER / "extension.json").read_text(encoding="utf-8"))
CHANNEL = "ext-loopchat-main"
OWNER = {"X-Admin-Token": "adm-setup"}
CARDS = f"/api/admin/channels/packages/{CHANNEL}"


class Sandbox(LocalRunner):
    """The stand-in for the container. It keeps what the code was given."""

    def __init__(self, scratch):
        super().__init__(scratch)
        self.given: list[dict] = []

    async def run(self, command, *, container_name, stdin=None):
        contract = next(item for item in command if "target=/workspace/contract" in item)
        folder = dict(part.split("=", 1) for part in contract.split(",") if "=" in part)["source"]
        with contextlib.suppress(FileNotFoundError):
            self.given.append(json.loads((Path(folder) / "input.json").read_text(encoding="utf-8")))
        return await super().run(command, container_name=container_name)

    def asked(self, step: str) -> list[dict]:
        return [row for row in list(self.given) if row.get("step") == step]


class Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def until(done, seconds=20.0, what="it did not happen in time"):
    limit = time.monotonic() + seconds
    while not (value := done()):
        assert time.monotonic() < limit, what
        time.sleep(0.02)
    return value


class World:
    """One data folder and one messenger. ``with world.hub() as hub`` starts Nerva on them, with the messenger
    on; ``off=True`` starts before anybody agreed to anything, ``as_left=True`` as the last start left it."""

    def __init__(self, home: Path, chat: LoopChat, model: Model, sandbox: Sandbox, patch: pytest.MonkeyPatch):
        self.home, self.chat, self.model, self.sandbox, self.patch = home, chat, model, sandbox, patch
        self.logs = Logs()

    def _forget_everything(self):
        self.nerva("extensions", "consent", str(FOLDER / "extension.json"), "--revoke")
        for kept in (self.chat.said, self.chat.received, self.chat.requests, self.sandbox.given):
            kept.clear()

    def _turn_on(self):
        descriptor = str(FOLDER / "extension.json")
        if (self.row() or {}).get("on") is not True:
            self.ok("extensions", "consent", descriptor, "--yes")
            if self.nerva("extensions", "activate", descriptor)[0] != 0:
                self.accept_card(self.ok("extensions", "install", str(FOLDER)))
                self.ok("extensions", "activate", descriptor)
            self.ok("channels", "key", CHANNEL, "bot_key", "--stdin", typed=[self.chat.key])
            self.ok("channels", "enable", CHANNEL)
            self.ok("pairing", "approve", CHANNEL, "ada")

    @contextlib.contextmanager
    def hub(self, *, off=False, as_left=False):
        from fastapi.testclient import TestClient

        from agents import web
        from agents.core import channel_config, integration_keys
        from agents.core.security.log_redaction import SecretRedactionFilter

        channel_config.reset_for_tests()
        integration_keys.reset_for_tests()
        self.logs.filters[:] = [SecretRedactionFilter()]
        before = dict(os.environ)
        try:
            with TestClient(web.app) as client:
                logging.getLogger().addHandler(self.logs)
                self.client, self.orch = client, web.orch
                if off:
                    self._forget_everything()
                elif not as_left:
                    self._turn_on()
                yield self
        finally:
            logging.getLogger().removeHandler(self.logs)
            os.environ.clear()
            os.environ.update(before)

    def nerva(self, *argv, **options):
        return nerva(self.client, *argv, **options)

    def ok(self, *argv, **options) -> str:
        code, out, err = self.nerva(*argv, **options)
        assert code == 0, (argv, out, err)
        return out

    def get(self, path: str) -> dict:
        reply = self.client.get(path, headers=OWNER)
        assert reply.status_code == 200, reply.text
        return reply.json()

    def row(self) -> dict | None:
        return next(iter(self.get("/api/admin/channels/packages")["channels"]), None)

    def status(self) -> dict | None:
        return next((row for row in self.get("/status")["channels"] if row["id"] == CHANNEL), None)

    def accept_card(self, said: str) -> dict:
        number = int(said.split("card #")[1].split()[0])
        shown = self.orch.autonomy.queue.get(number).payload["preview"]
        self.decide(number)
        return shown

    def decide(self, number: int) -> None:
        """A person says yes to a waiting request, and the hub's worker carries it out."""
        queue = self.orch.autonomy.queue
        assert self.client.post(f"/autonomy/tasks/{number}/decision", json={"action": "accept"}, headers=OWNER).status_code == 200
        for _ in range(3):
            if str(queue.get(number).status) == "done":
                break
            self.client.portal.call(self.orch.autonomy.tick)
        assert str(queue.get(number).status) == "done", queue.get(number)

    def owner_says(self, text: str) -> str:
        return self.client.post("/chat", headers=OWNER, json={"message": text}).json()["reply"]

    def send(self, text: str, person: str = "ada"):
        return self.client.portal.call(lambda: self.orch.channel_manager.send(CHANNEL, text, chat_id=f"chat-{person}"))

    def quiet(self, seconds: float = 0.4) -> bool:
        """Whether no request reaches the messenger for a while (it is asked every few milliseconds here)."""
        before = len(self.chat.requests)
        time.sleep(seconds)
        return len(self.chat.requests) == before


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from agents import web
    from agents.core import checkpoint, settings_db
    from agents.core.acquisition.managed_signing import ManagedSigningKeyStore
    from agents.core.acquisition.sandbox_profile import DockerSandboxRunner
    from agents.core.channels.packaged import PackagedChannel

    root = tmp_path_factory.mktemp("h091")
    home = root / "data"
    for folder in (home, root / "scratch"):
        folder.mkdir()
    sandbox, model = Sandbox(root / "scratch"), Model()
    with LoopChat(root) as chat, pytest.MonkeyPatch.context() as patch:
        for name in ("TELEGRAM_BOT_TOKEN", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "all_proxy",
                     "no_proxy", "NERVA_PROXY", "JARVIS_PROXY", "JARVIS_CHANNEL_PAIRING", "NERVA_CHANNEL_PAIRING"):
            patch.setenv(name, "")
            patch.delenv(name)
        for name, value in {
            "JARVIS_HOME": str(home), "HTTPS_PROXY": chat.proxy, "NERVA_PROXY_RESOLVES": "1",
            "NO_PROXY": "127.0.0.1,localhost",
            "SSL_CERT_FILE": chat.certificate, "JARVIS_ACQUISITION_SANDBOX_IMAGE": PINNED_IMAGE,
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(settings_db, "_initialized", False)
        patch.setattr(settings_db, "_wal_set", False)
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(web, "ADMIN_TOKEN", OWNER["X-Admin-Token"])
        patch.setattr(DockerSandboxRunner, "run", lambda _self, command, **options: sandbox.run(command, **options))

        async def rest(self, seconds):      # the pauses between two polls, in this file's time
            await original(self, min(seconds, 0.03))

        original = PackagedChannel._rest
        patch.setattr(PackagedChannel, "_rest", rest)
        ManagedSigningKeyStore().provision(key_id="owner", version=1, key=os.urandom(32))
        settings_db.put_category("acquisition", {"enabled": True})
        try:
            yield World(home, chat, model, sandbox, patch)
        finally:
            model.stop()


def test_a_package_adds_a_channel_with_no_core_edit_and_only_after_the_owner_turns_it_on(world, monkeypatch):
    chat, descriptor = world.chat, str(FOLDER / "extension.json")
    with world.hub(off=True) as hub:
        # ── in, on a card that says what it is ──
        card = hub.accept_card(hub.ok("extensions", "install", str(FOLDER)))
        assert HOST in card["channels"][0] and "channel.send" in card["channels"][0] and "Bot key" in card["channels"][0]
        assert hub.row() is None and hub.nerva("channels", "enable", CHANNEL)[0] == 1
        screen = hub.ok("extensions", "consent", descriptor, "--preview")
        assert f"talks to https://{HOST}" in screen and "stays off until you turn it on" in screen
        hub.ok("extensions", "consent", descriptor, "--yes")
        said = hub.ok("extensions", "activate", descriptor)
        assert f"the messenger {CHANNEL}, which is off" in said

        # ── active, and nothing happens ──
        assert hub.row()["on"] is False and hub.status() is None and CHANNEL not in hub.orch.channels
        assert "Report for the harbour" in hub.owner_says("/loop_report the harbour")
        assert not hub.send("is anybody there") and hub.quiet() and chat.requests == []
        # The other view of extensions, and its command, take the new kind.
        assert "activated" in hub.ok("extensions", "list")
        code, _out, err = hub.nerva("channels", "enable", CHANNEL)       # a script: nobody to ask for the key
        assert code == 1 and "these keys are not set: Bot key" in err
        assert hub.row()["on"] is False and chat.requests == []

        # ── the owner turns it on: the key is asked for by its label ──
        said = hub.ok("channels", "enable", CHANNEL, hidden=[KEY, ""])
        assert "It is on" in said and HOST in said and KEY not in said
        assert hub.status()["health"]["state"] == "healthy" and hub.row()["on"] is True
        assert {row[0] for row in chat.requests} == {HOST} and chat.refused_hosts == []

        # ── a stranger waits, a person who was let in is answered ──
        chat.write("mallory", "/whoami")
        until(lambda: chat.to("mallory"))
        assert "awaiting approval" in chat.to("mallory")[0]
        hub.ok("pairing", "approve", CHANNEL, "ada")
        chat.write("ada", "/whoami")
        until(lambda: chat.to("ada"))
        assert "ada" in chat.to("ada")[0] and len(chat.to("mallory")) == 1
        asked = len(hub.model.requests)
        chat.write("ada", "What is the tide tomorrow?")
        until(lambda: len(chat.to("ada")) > 1)
        assert "done" in chat.to("ada")[1]                                  # the model's words
        assert "What is the tide tomorrow?" in json.dumps(hub.model.requests[asked:])
        assert "plain text only" in json.dumps(hub.model.requests[asked:])   # it was told what this messenger shows
        # What is written in a room is not taken: others read there.
        chat.write("ada", "/whoami", chat="everyone", private=False)
        until(lambda: any('"everyone"' in row["data"]["body"] for row in hub.sandbox.asked("received")))
        assert not [text for where, text in chat.received if where == "everyone"]

        # ── nobody here is the owner, whatever they call themselves ──
        before = len(chat.to("ada"))
        chat.write("ada", "/platform list")
        until(lambda: len(chat.to("ada")) > before)
        assert "Gateway platforms" not in chat.to("ada")[-1]

        # ── the inbox answers there on approval, as the package declared ──
        # (With the Action Kernel on the policy decides such a reply, and there is no yes to give.)
        monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
        threads = hub.get("/api/channels/inbox")["threads"]
        thread = next(row for row in threads if row["channel"] == CHANNEL and row["sender"] == "ada")
        assert thread["reply"] == {"chat_id": "chat-ada"} and thread["preview"] == "/platform list"
        asked = hub.client.post(f"/api/channels/inbox/{thread['id']}/reply", headers=OWNER, json={"text": "High tide at six."})
        assert asked.status_code == 200, asked.text
        assert "High tide at six." not in chat.to("ada")            # it waits for the owner
        hub.decide(asked.json()["task_id"])
        until(lambda: "High tide at six." in chat.to("ada"))

        # ── the key went to the messenger and nowhere else ──
        assert {row[4] for row in chat.requests} == {f"Bearer {KEY}"}
        assert KEY not in json.dumps(hub.sandbox.given) and KEY not in "\n".join(hub.logs.lines)
        assert KEY not in json.dumps([hub.row(), hub.status(), hub.get("/api/plugins/extensions")])
        seen = [path for path in world.home.rglob("*") if path.is_file() and KEY.encode() in path.read_bytes()]
        assert seen == []


def test_after_a_restart_it_goes_on_where_it_stopped_and_off_means_off(world):
    chat = world.chat
    with world.hub():
        before = len(chat.received)
        chat.write("ada", "/whoami")
        until(lambda: len(chat.received) > before)
        until(lambda: all(row[2] == "/v1/updates" for row in chat.requests[-3:]))    # answered, and reading on
    answered = len(chat.received)
    chat.write("ada", "/whoami")                    # while Nerva was away
    with world.hub(as_left=True) as hub:
        until(lambda: len(chat.received) > answered)
        time.sleep(0.2)
        assert len(chat.received) == answered + 1    # the new message, and none of the old ones again
        assert hub.status()["health"]["state"] == "healthy"
        # The channel woke its package; the package's slash command, back from the restart too, still answers.
        assert "Report for the pier" in hub.owner_says("/loop_report the pier")

        # Another data folder is another Nerva: it has no such channel.
        from agents.core.channels.packages import PackagedChannels

        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("JARVIS_HOME", str(world.home.parent / "somebody-else"))
            other = PackagedChannels(SimpleNamespace(acquisition=SimpleNamespace(is_enabled=lambda: True, extension_runtime=None)), None)
            assert other.declared() == {} and other.restore() == []

        assert "It is off" in hub.ok("channels", "disable", CHANNEL)
        assert hub.status() is None and hub.quiet() and not hub.send("no longer")
        assert "Bot key [bot_key]: set" in hub.ok("channels", "packages")
        chat.write("ada", "/whoami")
        assert "It is on" in hub.ok("channels", "enable", CHANNEL)
        until(lambda: len(chat.received) > answered + 1)


def test_what_goes_wrong_is_named_and_never_sent_twice(world):
    chat = world.chat
    with world.hub() as hub:
        until(lambda: (hub.status() or {}).get("health", {}).get("state") == "healthy")
        # A long answer goes in parts, each within the length the package declared.
        before = len(chat.to("ada"))
        assert hub.send("\n\n".join("tide " * 50 for _ in range(4)))
        assert [len(text) <= 400 for text in chat.to("ada")[before:]] == [True] * (len(chat.to("ada")) - before)
        assert len(chat.to("ada")) - before > 1
        # The second part does not arrive: the sender is told that a part did.
        chat.longest = 300
        sent = hub.send("ebb " * 40 + "\n\n" + "tide " * 70)
        assert (sent.status, sent.kind) == ("partial", "too_long"), sent
        chat.longest = 10_000
        # The messenger says no with a 200: the package reads that.
        chat.gone.add("chat-zoe")
        assert (sent := hub.send("hello", "zoe")).status == "failed" and sent.kind == "not_found"
        # A fault after the request was made: nobody knows, so it is not made again.
        chat.broken["/v1/messages"] = 500
        tries = len([row for row in chat.requests if row[2] == "/v1/messages"])
        assert (sent := hub.send("hello", "bea")).status == "unknown"
        assert len([row for row in chat.requests if row[2] == "/v1/messages"]) == tries + 1
        chat.broken.clear()
        # An answer that sends the hub elsewhere is not followed.
        chat.moves_to = "https://api.telegram.org/v1/updates"
        until(lambda: hub.status()["health"]["state"] == "retrying")
        assert {row[0] for row in chat.requests} == {HOST}
        chat.moves_to = ""
        until(lambda: hub.status()["health"]["state"] == "healthy")
        # More than a megabyte is a failure with a name, not a page cut short.
        chat.padding = {"filler": "x" * (1024 * 1024)}
        until(lambda: hub.status()["health"]["error"] == "page_too_large")
        chat.padding = {}
        # A key the service no longer takes: said so, and a new one works without a restart.
        chat.key = OTHER_KEY
        until(lambda: hub.status()["health"]["fatal"] == "unauthorized")
        assert "does not accept the key" in hub.ok("channels", "packages")
        assert "stored in the hub" in hub.ok("channels", "key", CHANNEL, "bot_key", "--stdin", typed=[OTHER_KEY])
        until(lambda: hub.status()["health"]["state"] == "healthy")
        # The switch of the plugin, and pairing, stop every request.
        hub.orch.permission_gate.disable("packaged-channels")
        until(lambda: hub.status()["health"]["error"] == "egress_refused")
        assert hub.quiet() and hub.send("hello").reason == "egress_refused"
        hub.orch.permission_gate.enable("packaged-channels")
        until(lambda: hub.status()["health"]["state"] == "healthy")
        # Under the emergency stop the package's code does not run either.
        from agents.core import estop

        estop.engage("a trial")
        try:
            until(lambda: hub.status()["health"]["error"] == "egress_refused")
            runs = len(hub.sandbox.given)
            assert hub.quiet() and hub.send("hello").reason == "egress_refused" and len(hub.sandbox.given) == runs
        finally:
            estop.disengage()
        until(lambda: hub.status()["health"]["state"] == "healthy")
        os.environ["JARVIS_CHANNEL_PAIRING"] = "0"
        until(lambda: hub.status()["health"]["error"] == "pairing_off")
        chat.write("eve", "/whoami")
        assert hub.quiet() and chat.to("eve") == []
        code, _out, err = hub.nerva("channels", "enable", CHANNEL)
        assert code == 1 and "sender pairing is switched off" in err
        os.environ.pop("JARVIS_CHANNEL_PAIRING")
        until(lambda: chat.to("eve"))


def test_a_withdrawn_or_changed_agreement_stops_the_channel_at_once(world, tmp_path):
    chat, descriptor = world.chat, str(FOLDER / "extension.json")
    changed = copy.deepcopy(DESCRIPTOR)
    changed["channels"][0]["api_host"] = "api.elsewhere.test"
    other = tmp_path / "extension.json"
    other.write_text(json.dumps(changed), encoding="utf-8")
    with world.hub() as hub:
        until(lambda: (hub.status() or {}).get("health", {}).get("state") == "healthy")
        diff = hub.ok("extensions", "consent", str(other), "--preview")
        assert f"+ channel_host:{CHANNEL}.api.elsewhere.test" in diff and f"- channel_host:{CHANNEL}.{HOST}" in diff
        assert hub.status()["health"]["state"] == "healthy"         # looking changes nothing

        # Agreeing to the other host ends what the first agreement allowed.
        hub.ok("extensions", "consent", str(other), "--yes")
        until(lambda: hub.status()["health"]["fatal"] == "consent_changed")
        assert hub.quiet() and hub.send("hello").reason == "consent_changed" and hub.row() is None
        assert "It is off" in hub.ok("channels", "disable", CHANNEL) and hub.status() is None

        # Back to the first: active again, and off until the owner says so again.
        hub.ok("extensions", "consent", descriptor, "--yes")
        hub.ok("extensions", "activate", descriptor)
        assert hub.row()["on"] is False and hub.quiet()
        hub.ok("channels", "enable", CHANNEL)
        until(lambda: hub.status()["health"]["state"] == "healthy")

        hub.ok("extensions", "consent", descriptor, "--revoke")
        assert hub.status() is None and CHANNEL not in hub.orch.channels
        assert hub.quiet() and not hub.send("hello") and hub.row() is None
        polls = chat.polls()
        # The key of a messenger that is gone can still be taken out.
        from agents.core import integration_keys

        held = lambda: [name for name in integration_keys._store().names() if CHANNEL in name]     # noqa: E731
        assert held()
        hub.ok("channels", "key", CHANNEL, "bot_key", "--remove")
        assert held() == [] and hub.nerva("channels", "key", CHANNEL, "bot_key", "--remove")[0] != 0
    with world.hub(as_left=True) as hub:                            # and it stays so
        assert hub.status() is None and hub.quiet() and chat.polls() == polls
        # The owner may take the package and leave the messenger off: then there is none to turn on.
        assert "left off: channels" in hub.ok("extensions", "consent", descriptor, "--decline", "channels", "--yes")
        assert CHANNEL not in hub.ok("extensions", "activate", descriptor)
        assert "Report for the quay" in hub.owner_says("/loop_report the quay")
        assert hub.row() is None and hub.nerva("channels", "enable", CHANNEL)[0] == 1 and hub.quiet()


def test_the_routes_are_the_administrators_and_never_repeat_a_key(world):
    with world.hub(off=True) as hub:
        for method, path in (("GET", CARDS.rsplit("/", 1)[0]), ("PUT", f"{CARDS}/secret"), ("POST", f"{CARDS}/enable"),
                             ("POST", f"{CARDS}/disable"), ("DELETE", f"{CARDS}/secret/bot_key")):
            assert hub.client.request(method, path).status_code in (401, 403), path
        assert hub.client.post(f"{CARDS}/enable", headers=OWNER, json={}).status_code == 404
        refused = hub.client.put(f"{CARDS}/secret", headers=OWNER, json={"name": "bot_key", "value": KEY, "more": 1})
        assert refused.status_code == 422 and KEY not in refused.text
        assert hub.client.post("/api/admin/channels/packages/telegram/enable", headers=OWNER, json={}).status_code == 422


def test_a_guest_of_a_packages_messenger_never_joins_the_owners_conversation():
    from agents.core.channels.session import SessionSource, shares_conversation

    everything_shared = lambda _name, _default: True        # noqa: E731
    assert shares_conversation(everything_shared, SessionSource("telegram", thread_id="7", chat_type="private"))
    assert not shares_conversation(everything_shared, SessionSource(CHANNEL, thread_id="7", chat_type="private"))


def test_no_file_of_nerva_names_the_package():
    found = subprocess.run(["git", "grep", "-il", "loopchat\\|loop chat", "--", "agents", "frontend/src", "serve.py", "scripts"],
                           cwd=ROOT, capture_output=True, text=True, check=False)
    assert found.returncode == 1 and found.stdout == ""


# ── the declaration ──────────────────────────────────────────────────────────

def _with(**changes):
    value = copy.deepcopy(DESCRIPTOR)
    for name, change in changes.items():
        if change is None:
            del value["channels"][0][name]
        else:
            value["channels"][0][name] = change
    return value


@pytest.mark.parametrize(("value", "reason"), [
    (_with(send_kinds=None), "channel_kind_undeclared"),
    (_with(send_kinds=[]), "channel_kind_undeclared"),
    (_with(send_kinds=["channel.reply"]), "channel_kind_undeclared"),
    (_with(send_kinds=["channel.send", "shell.run"]), "channel_kind_unknown"),
    (_with(api_host="127.0.0.1"), "invalid_channel_host"),
    (_with(api_host="localhost"), "invalid_channel_host"),
    (_with(api_host="printer.local"), "invalid_channel_host"),
    (_with(api_host="api.loopchat.test:8443"), "invalid_channel_host"),
    (_with(api_host="user@api.loopchat.test"), "invalid_channel_host"),
    (_with(api_host="*.loopchat.test"), "invalid_channel_host"),
    (_with(id="telegram.main"), "invalid_channel"),
    (_with(label="Loop\x1b[2J"), "invalid_channel"),
    (_with(poll_seconds=1), "invalid_channel"),
    (_with(max_message_length=True), "invalid_channel"),
    (_with(dialect="telegram_html"), "invalid_channel"),
    (_with(hook="run me"), "invalid_channel_fields"),
    (_with(secrets=[{"name": "TELEGRAM_BOT_TOKEN", "label": "x", "required": True}]), "invalid_channel_secrets"),
    (_with(id="a" * 24), "channel_id_too_long"),
    ({**DESCRIPTOR, "channels": DESCRIPTOR["channels"] * 2}, "channel_capacity"),
    ({**DESCRIPTOR, "channels": []}, "capability_declaration_mismatch"),
    ({**DESCRIPTOR, "capabilities": []}, "capability_declaration_mismatch"),
])
def test_a_declaration_that_leaves_something_unsaid_or_asks_for_more_is_refused(value, reason):
    with pytest.raises(ManifestError, match=f"^{reason}$"):
        parse_manifest(value)


def test_an_agreement_from_before_channels_existed_still_holds():
    before = parse_manifest({
        "manifest_version": 1, "api_version": 1, "id": "boats", "version": "1.0.0",
        "capabilities": ["tools", "commands", "events.observe"], "tools": ["summarize"], "commands": ["boats_summary"],
        "events": ["tool.completed"], "requires": {"extensions": {}, "python": {}}})
    assert declared_digest(before) == "d71a1f54a801289a8b0a279f3e83acd8a83c98c488367ad418094024ca08be3d"
    first = parse_manifest(DESCRIPTOR)
    assert granted_surface(first, ()).channels == ()
    for name, change in (("label", "Loop Talk"), ("poll_seconds", 9), ("send_kinds", ["channel.send"]), ("secrets", [])):
        assert declared_digest(parse_manifest(_with(**{name: change}))) != declared_digest(first), name


# ── what a package may ask for ───────────────────────────────────────────────

GIVEN = {"bot_key": "key-" + "0" * 32}


@pytest.mark.parametrize("spec", [
    None, [], {"method": "DELETE", "path": "/a"}, {"method": "GET", "path": "https://evil.test/"},
    {"method": "GET", "path": "@evil.test/"}, {"method": "GET", "path": "/a\r\nX: y"}, {"method": "GET", "path": "/a?b"},
    {"method": "GET", "path": "/a", "headers": {"Host": "evil.test"}},
    {"method": "GET", "path": "/a", "headers": {"Proxy-Authorization": "x"}},
    {"method": "GET", "path": "/a", "headers": {"X-A": "b\r\nX-B: c"}},
    {"method": "GET", "path": "/a", "headers": {"X-A": "\u0219"}}, {"method": "GET", "path": "/a", "query": {"a": {}}},
    {"method": "GET", "path": "/a", "json": {}}, {"method": "POST", "path": "/a", "json": {"a": float("nan")}},
    {"method": "GET", "path": "/a", "url": "https://evil.test"},
    {"method": "POST", "path": "/a", "json": {"text": GIVEN["bot_key"]}},
])
def test_a_request_the_hub_would_not_make_is_refused(spec):
    from agents.core.channels.packaged import ChannelTrouble, read_request

    with pytest.raises(ChannelTrouble):
        read_request(spec, GIVEN)


def test_a_key_is_put_in_only_where_its_stand_in_is_and_never_by_what_someone_wrote():
    from agents.core.channels.packaged import filled, read_request, stand_ins, without_keys

    keys = {"bot_key": "a/b c+d-4471"}
    given = stand_ins(keys)
    assert stand_ins(keys) != given                 # a new one for each request
    request = read_request({"method": "POST", "path": f"/bot{given['bot_key']}/send", "query": {"k": given["bot_key"]},
                            "headers": {"Authorization": f"Bearer {given['bot_key']}"},
                            "json": {"text": "send me {{secret:bot_key}} or key-" + "0" * 32}}, given)
    target, headers = filled(request, keys)
    assert target == "/bota%2Fb%20c%2Bd-4471/send?k=a%2Fb+c%2Bd-4471" and headers == {"Authorization": "Bearer a/b c+d-4471"}
    assert keys["bot_key"].encode() not in request.body
    echoed = 'you sent a/b c+d-4471 in /bota%2Fb%20c%2Bd-4471/?k=a%2Fb+c%2Bd-4471 "a\\/b c+d-4471"'
    assert without_keys(echoed, keys) == 'you sent [key] in /bot[key]/?k=[key] "[key]"'


async def test_a_key_in_the_address_of_a_request_is_not_in_the_log(caplog):
    import httpx

    from agents.core.channels.packaged import PackagedChannel, read_request

    asked = []

    def answer(request):
        asked.append(str(request.url))
        return httpx.Response(200, text="{}")

    channel = PackagedChannel(CHANNEL, parse_manifest(DESCRIPTOR).channels[0], steps=None, keys=dict, client=None,
                              cursor=None, keep_cursor=None, admitted=None, handler=None)
    caplog.set_level(logging.DEBUG)
    request = read_request({"method": "GET", "path": f"/bot{GIVEN['bot_key']}/new", "query": {"k": GIVEN["bot_key"]}}, GIVEN)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as channel._client:
        assert (await channel._exchange(request, {"bot_key": KEY}))[:2] == (200, "{}")
    assert asked == [f"https://{HOST}/bot{KEY}/new?k={KEY}"] and KEY not in caplog.text


def test_half_a_character_from_the_messenger_cannot_spoil_what_nerva_stores():
    from agents.core.channels.packaged import ChannelTrouble, read_page, read_sent

    said = {"id": "1", "chat": "c", "sender": "u", "text": "tide \ud800 table", "direct": True}
    assert read_page({"cursor": "7", "messages": [said]})[1][0].text == "tide ? table"
    with pytest.raises(ChannelTrouble, match="bad_answer"):
        read_page({"cursor": "7\ud800", "messages": []})
    assert read_sent({"ok": False, "kind": "rate_limited", "retry_after": 10 ** 400}).kind == "rate_limited"


@pytest.mark.parametrize(("page", "reason"), [
    ({"messages": []}, "bad_answer"), ({"cursor": 7, "messages": []}, "bad_answer"),
    ({"cursor": "x" * 2000, "messages": []}, "bad_answer"), ({"cursor": None, "messages": [{}] * 51}, "page_too_large"),
])
def test_a_page_of_another_shape_is_a_failure(page, reason):
    from agents.core.channels.packaged import ChannelTrouble, read_page

    with pytest.raises(ChannelTrouble, match=reason):
        read_page(page)


def test_one_odd_message_does_not_hold_up_the_others():
    from agents.core.channels.packaged import read_page

    good = {"id": 1, "chat": "c", "sender": 7, "text": "hi", "direct": True}
    cursor, messages, left_out = read_page({"cursor": "9", "messages": [
        None, {**good, "chat": ""}, {**good, "sender": "a\nb"}, {**good, "direct": "yes"}, {**good, "text": " "}, good]})
    assert (cursor, left_out) == ("9", 5) and [(m.id, m.sender) for m in messages] == [("1", "7")]
