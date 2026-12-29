"""H602: the hub says without the internet whether a wake word can start a conversation, sets the model for any word up
when the owner asks, and closes its microphone when somebody presses stop."""
from __future__ import annotations

import http.server
import shutil
import socket
import sys
import threading
from types import SimpleNamespace

import pytest

from agents.core.voice import listening, mic_environment, wake_ears, wake_setup, wake_word
from tests.support.wake_hub import OWNER, USER, app, host, small_model, until  # noqa: F401

WAKE = "/api/voice/wake"
MODEL = f"{WAKE}/models/any-word"


def ask(host, method: str, path: str, headers=OWNER, **more):  # noqa: F811
    return host.client.request(method, path, headers=headers, **more)


def failing(answer) -> set[str]:
    return {row["id"] for row in answer["checks"] if not row["ok"]}


@pytest.fixture
def recording(monkeypatch):
    """A computer that can record, as PortAudio says it."""
    monkeypatch.setattr(mic_environment, "check", lambda: mic_environment.Environment("ok", ""))


def test_readiness_names_what_is_missing_without_network_or_microphone(host, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mic_environment, "check", lambda: mic_environment.Environment("no_microphone", "Plug one in."))
    asked = []

    def not_here(size, **options):
        asked.append((size, options))
        raise FileNotFoundError(size)

    utils = SimpleNamespace(download_model=not_here)              # the package decides where its models are
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(utils=utils))
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", utils)
    host.settings(words=["nerva", "🜂"], surfaces=["hud"])
    host.start()

    def refuse(*_args, **_options):
        raise AssertionError("the check went to the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    answer = ask(host, "GET", WAKE, USER).json()
    assert answer["ready"] is False and answer["listening"] is False
    assert failing(answer) == {"allowed", "microphone", "words", "speech"}
    assert all(row["fix"] for row in answer["checks"] if not row["ok"])
    assert [(row["word"], row["heard"], row["reason"]) for row in answer["words"]] == [
        ("nerva", False, "needs_model"), ("🜂", False, "no_letters")]
    assert asked == [("medium", {"local_files_only": True})] and host.room.opened == 0
    assert [(model["id"], model["state"], model["licence"]) for model in answer["models"]] == [("any-word", "absent", "MIT")]

    monkeypatch.setattr(mic_environment, "check", lambda: mic_environment.Environment("ok", ""))
    utils.download_model = lambda *_args, **_options: "here"
    host.settings(words=["jarvis"], surfaces=["host", "hud"])            # and the hub begins to listen
    until(lambda: listening.STATE.held(listening.HUB))
    answer = ask(host, "GET", WAKE, USER).json()
    assert answer["ready"] is True and answer["listening"] is True and failing(answer) == set()
    assert answer["words"] == [{"word": "jarvis", "heard": True, "by": "bundled", "say": "Hey Jarvis", "reason": None, "message": None}]
    assert ask(host, "GET", WAKE, {"X-User-Token": "wrong"}).status_code == 401


@pytest.fixture
def mirror(host, monkeypatch):  # noqa: F811
    """The model's address, on this computer: ``files`` is what it serves."""
    listed, files = small_model()
    served, asked = dict(files), []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            data = served.get(self.path.rpartition("/")[2])
            self.send_response(200 if data is not None else 404)
            self.end_headers()
            self.wfile.write(data or b"")

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    listed["setup"][0]["source"] = f"http://127.0.0.1:{server.server_port}/model"
    monkeypatch.setattr(wake_setup, "manifest", lambda: listed)
    yield SimpleNamespace(files=files, served=served, asked=asked, folder=wake_setup.folder() / "whisper-base")
    server.shutdown()
    server.server_close()
    shutil.rmtree(wake_setup.folder(), ignore_errors=True)


def model(host):  # noqa: F811
    return ask(host, "GET", WAKE).json()["models"][0]


def test_setup_keeps_only_files_with_the_pinned_digest_and_starts_the_listener(host, mirror):  # noqa: F811
    host.settings(words=["nerva"])
    host.start()
    assert host.channel.health.error == "no_wake_word" and mirror.asked == []      # never without the button
    assert ask(host, "POST", MODEL, USER).status_code in (401, 403)

    mirror.served["model.bin"] = b"tinx" + mirror.files["model.bin"][4:]            # as long as the real one
    started = ask(host, "POST", MODEL)
    assert started.status_code == 202 and started.json()["model"]["bytes"] == sum(map(len, mirror.files.values()))
    failed = until(lambda: (found := model(host))["state"] == "failed" and found)
    assert "is not the file Nerva was tested with" in failed["message"]
    mirror.served["model.bin"] = mirror.files["model.bin"] + b"more"
    ask(host, "POST", MODEL)
    until(lambda: model(host)["state"] == "failed")
    assert not mirror.folder.exists() and list(wake_setup.folder().iterdir()) == []
    assert host.room.opened == 0

    mirror.served.update(mirror.files)
    assert ask(host, "POST", MODEL).status_code == 202
    until(lambda: model(host)["state"] == "ready")
    assert {path.name: path.read_bytes() for path in mirror.folder.iterdir()} == mirror.files
    assert all(path.startswith(f"/model/resolve/{wake_setup.manifest()['setup'][0]['revision']}/") for path in mirror.asked)
    until(lambda: host.channel.health.state == "healthy")                          # it listens without a restart
    assert ask(host, "GET", WAKE).json()["words"][0]["by"] == "any-word"

    (mirror.folder / "model.bin").write_bytes(b"changed later" * 1000)
    assert model(host)["state"] == "changed" and wake_ears.plan(["nerva"])[0].ear is None
    (mirror.folder / "mine.txt").write_text("a note of the owner", encoding="utf-8")
    assert ask(host, "DELETE", MODEL, USER).status_code in (401, 403)
    assert ask(host, "DELETE", MODEL).json() == {"ok": True, "removed": True}
    assert [path.name for path in mirror.folder.iterdir()] == ["mine.txt"]
    until(lambda: host.channel.health.error == "no_wake_word")                     # and closes what it opened
    until(lambda: not listening.STATE.held(listening.HUB))
    assert ask(host, "POST", f"{WAKE}/models/other").status_code == 404


def test_a_refused_address_is_not_asked_for_the_model(host, mirror, monkeypatch):  # noqa: F811
    from agents.core.security import child_network

    monkeypatch.setattr(child_network, "must_hold", lambda _label: True)
    monkeypatch.setattr(child_network, "destination_refusal", lambda _host: "website_blocked")
    refused = ask(host, "POST", MODEL)
    assert refused.status_code == 403 and "refused websites" in refused.json()["detail"] and mirror.asked == []


class Closing:
    """A sound library that is busy in a read when somebody presses stop."""

    paInt16 = 8

    def __init__(self) -> None:
        self.open_now = self.reading = self.opened = 0
        self.closed_in_a_read = False
        self.PyAudio = lambda: SimpleNamespace(open=self.open, terminate=self._end)

    def open(self, **_options):
        self.opened += 1
        self.open_now += 1
        return SimpleNamespace(read=self.read, stop_stream=lambda: None, close=self._close)

    def read(self, frames):
        self.reading += 1
        threading.Event().wait(0.03)
        self.reading -= 1
        return b"\0\0" * frames

    def _close(self):
        self.closed_in_a_read |= bool(self.reading)
        self.open_now -= 1

    def _end(self):
        self.closed_in_a_read |= bool(self.reading)


def test_stop_from_a_page_closes_the_hubs_microphone_until_it_is_started_again(host, monkeypatch, recording):  # noqa: F811
    device = Closing()
    monkeypatch.setattr(wake_word, "pyaudio", device)
    host.start()
    until(lambda: device.reading)
    held = ask(host, "GET", "/api/voice/mic", USER).json()["devices"]
    assert [row["holder"]["surface"] for row in held] == ["host:hub"]

    assert ask(host, "POST", "/api/voice/mic/stop", USER, json={"surface": "host:hub"}).json() == {"ok": True, "stopped": True}
    until(lambda: device.open_now == 0)
    assert device.closed_in_a_read is False                              # PortAudio does not survive that
    assert listening.snapshot()["mic_open"] is False
    assert ask(host, "GET", "/api/voice/mic", USER).json()["devices"] == []
    assert (host.channel.health.state, host.channel.health.error) == ("stopped", "mic_stopped")
    status = ask(host, "GET", WAKE, USER).json()
    assert status["stopped"] is True and status["listening"] is False
    assert host.channel.delivery_state() == (True, None)                 # Nerva still speaks here

    host.settings(words=["jarvis", "hub"])                               # a changed setting is no wish to listen
    host.call(host.orch.load_runtime_settings)
    host.channel.models_changed()
    host.call(lambda: None)
    assert device.opened == 1 and device.open_now == 0

    host.settings(words=["jarvis"], surfaces=["hud"])
    assert ask(host, "POST", f"{WAKE}/listen", USER).status_code == 403
    host.settings(words=["jarvis"], surfaces=["host", "hud"])
    assert device.opened == 1
    assert ask(host, "POST", f"{WAKE}/listen", USER).json() == {"ok": True}
    until(lambda: host.channel.health.state == "healthy")
    assert device.opened == 2 and ask(host, "GET", WAKE, USER).json()["stopped"] is False

    host.settings(words=["jarvis"], surfaces=["hud"])                    # the owner takes the permission back
    until(lambda: device.open_now == 0)
    assert host.channel.health.error == "not_consented" and ask(host, "GET", "/api/voice/mic", USER).json()["devices"] == []


def test_a_page_that_was_stopped_elsewhere_does_not_open_its_microphone_again_by_itself(host):  # noqa: F811
    page = {"surface": "hud", "client": "tab-7"}

    def arm(**more):
        return ask(host, "POST", "/api/voice/mic/arm", USER, json={**page, **more})

    assert arm().status_code == 200 and arm(renew=True).status_code == 200
    ask(host, "POST", "/api/voice/mic/stop", USER, json={"surface": "hud:tab-7"})
    refused = arm(renew=True)
    assert refused.status_code == 409 and refused.json()["error"] == "mic_stopped"
    assert arm().status_code == 200 and arm(renew=True).status_code == 200          # somebody pressed the button again
