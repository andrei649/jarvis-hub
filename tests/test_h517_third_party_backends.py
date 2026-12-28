"""H517: a backend somebody else wrote is registered for each kind and does the work, with no change to Nerva.

The third party is ``tests/fixtures/third_party``: programs that run on their own, know nothing of
Nerva and are never imported. One hub boots; everything goes through its routes, the approval of a
person and its tools. A browser needs the hub of ``tests/support/attached_browser.py``.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, settings_db
from agents.core.environments.ssh_transport import SshTransport
from agents.core.resilience import get_circuit_breaker
from agents.core.security import anchor
from tests.platform_marks import ssh_forward_posix
from tests.support.attached_browser import OWNER_HEADERS, Controller, browser_hub
from tests.test_h613_piper_command_voice import _py

FIXTURES = Path(__file__).parent / "fixtures" / "third_party"
OWNER = {"X-Admin-Token": "h517-owner"}
PATH = "/api/admin/media/backends"


class Hub:
    """The hub, its owner and the program somebody else wrote."""

    def __init__(self, client, orch, home, port) -> None:
        self.client, self.orch, self.home, self.port = client, orch, home, port
        self.base = f"http://127.0.0.1:{port}"
        self.log = home / "third-party.log"

    def call(self, method, path, body=None, *, status=200, headers=OWNER):
        answer = self.client.request(method, path, json=body, headers=headers)
        assert answer.status_code == status, (path, answer.status_code, answer.text)
        return answer.json()

    def tool(self, name, **args):
        return self.client.post("/api/toolrpc/call", json={"tool": name, "args": args}, headers=OWNER).json()

    def say_yes(self, task_id):
        """The owner accepts the card and the hub's own worker does what it says."""
        self.call("POST", f"/autonomy/tasks/{task_id}/decision", {"action": "accept"})
        self.client.portal.call(self.orch.autonomy.tick)
        return self.orch.autonomy.queue.get(task_id)

    def rows(self, kind):
        listed = self.call("GET", PATH)["kinds"]
        return {row["name"]: row for row in next(one for one in listed if one["kind"] == kind)["backends"]}

    def requests(self):
        """What reached the other program, oldest first."""
        text = self.log.read_text(encoding="utf-8") if self.log.exists() else ""
        return [json.loads(line) for line in text.splitlines()]

    def register(self, kind, name="elsewhere", path="", models=("theirs-1",), status=201):
        return self.call("POST", PATH, {"kind": kind, "name": name, "url": self.base + path,
                                        "models": list(models)}, status=status)


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web
    from agents.core.creative import video_generation

    before, home = dict(os.environ), tmp_path_factory.mktemp("h517")
    known = home / "known_hosts"
    known.write_text("far.example ssh-ed25519 AAAA\n", encoding="utf-8")
    log = home / "third-party.log"
    program = subprocess.Popen([sys.executable, str(FIXTURES / "media_server.py"), str(log)],
                               stdout=subprocess.PIPE, text=True, env={"PATH": os.environ["PATH"]})
    port = int(program.stdout.readline())
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_KEY_DIR": str(home / "keys"),
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TASK_MEDIATION": "enforce", "JARVIS_LLM_WARMUP": "0",
            "JARVIS_LOCAL_IMAGE_GENERATION": "1", "JARVIS_VOICE_COMMANDS": "1", "JARVIS_TERMINAL_TARGETS": "1",
            "JARVIS_TERMINAL_SSH_HOST": "1", "JARVIS_TERMINAL_SSH_KNOWN_HOSTS": str(known),
            "JARVIS_TERMINAL_SSH_HOSTS": json.dumps({"elsewhere": {
                "user": "guest", "hostname": "far.example", "roots": ["/srv/work"]}}),
            "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
        }.items():
            patch.setenv(name, value)
        for name in ("JARVIS_WEB_BACKEND", "JARVIS_VIDEO_PROVIDER", "JARVIS_LOCAL_IMAGE_PROVIDERS",
                     "JARVIS_COMFYUI_CHECKPOINT", "JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND"):
            patch.setenv(name, "")
            patch.delenv(name)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(anchor.IntentLog.__init__, "__defaults__", (home / "intent_log.json", None))
        patch.setattr(video_generation, "OWN_POLL_SECONDS", 0.01)
        settings_db.init_db(force=True)
        try:
            with TestClient(web.app) as client:
                client.portal.call(web.orch.heartbeat_scheduler.scheduler.pause)
                yield Hub(client, web.orch, home, port)
        finally:
            program.kill()
            program.wait()
            program.stdout.close()
            from agents.core import integration_keys

            integration_keys.reset_for_tests()
            os.environ.clear()
            os.environ.update(before)


@pytest.fixture
def hub(booted):
    """The same hub with nothing registered and nothing chosen."""
    booted.log.unlink(missing_ok=True)
    booted.orch.loop_detector.reset()
    get_circuit_breaker("http_client:own-media-backend").reset()
    yield booted
    for kind in ("image", "video", "web"):
        for name, row in booted.rows(kind).items():
            if row["removable"]:
                booted.call("DELETE", f"{PATH}/{kind}/{name}")


def choose(hub, kind, name="elsewhere"):
    asked = hub.call("POST", f"{PATH}/{kind}/{name}/use", {}, status=409)
    assert asked["error"] == "acknowledge" and hub.base in asked["detail"], "the owner is told who receives it"
    return hub.call("POST", f"{PATH}/{kind}/{name}/use", {"acknowledge": True})


# ── the seven kinds ──────────────────────────────────────────────────────────────


def test_a_search_goes_to_the_search_backend_the_owner_registered(hub):
    hub.register("web", path="/find", models=())
    assert hub.requests() == [] and hub.rows("web")["elsewhere"]["ready"] is False     # registered is not chosen
    assert hub.orch.plugins["websearch"].selection().primary is not None
    assert hub.orch.plugins["websearch"].selection().primary.name != "elsewhere"
    choose(hub, "web")
    found = hub.tool("web_search", query="tide tables", max_results=3)["result"]
    assert found["provider"] == "elsewhere" and found["count"] == 3
    assert found["results"][0]["title"] == "About tide tables" and found["results"][0]["tainted"] is True
    (asked,) = hub.requests()
    assert asked["path"] == "/find?q=tide+tables&count=3"
    assert not {"authorization", "cookie", "x-admin-token"} & set(asked["headers"])


def test_a_video_is_made_by_the_video_backend_the_owner_registered(hub):
    hub.register("video")
    choose(hub, "video")
    asked = hub.tool("video_generate", prompt="a kite over a harbour", duration=4, aspect_ratio="9:16")
    assert asked["reason"] == "approval_required", asked
    card = hub.orch.autonomy.queue.get(asked["task_id"])
    assert card.title == (f"Video with elsewhere (your own backend) at 127.0.0.1:{hub.port}: theirs-1, 4 s, 720x1280 "
                          "(approval required)")
    assert card.payload["amount"] == 0 and card.payload["url"] == f"{hub.base}/v1/videos" and hub.requests() == []
    done = hub.say_yes(asked["task_id"])
    assert done.result["status"] == "ok", done.result
    sent = hub.requests()
    assert [row["path"].split("/")[-1] for row in sent if row["method"] == "POST"] == ["videos"]
    assert sent[0]["body"] == {"model": "theirs-1", "prompt": "a kite over a harbour", "seconds": "4", "size": "720x1280"}
    assert sent[-1]["path"].endswith("/content") and all("authorization" not in row["headers"] for row in sent)
    made = done.result["result"]["result"]
    kept = hub.client.get(f"/api/artifacts/{made['catalog_id']}/blob", headers=OWNER)
    assert kept.status_code == 200 and b"made elsewhere" in kept.content


def test_a_picture_is_made_by_the_picture_backend_the_owner_registered(hub):
    hub.register("image")
    status = hub.client.get("/api/media", headers=OWNER).json()["local_image"]
    assert status["configured"] and [one["id"] for one in status["backends"]] == ["elsewhere"]
    answer = hub.client.post("/api/media/generate", headers=OWNER, json={
        "kind": "image", "prompt": "a red kite", "width": 64, "height": 128})
    assert answer.status_code == 202, answer.text
    assert hub.requests() == []
    done = hub.say_yes(answer.json()["task_id"])
    assert done.result["status"] == "ok", done.result
    (sent,) = hub.requests()
    assert sent["path"] == "/v1/images/generations" and sent["body"]["model"] == "theirs-1"
    picture = done.result["result"]["result"]["artifact_id"]
    assert hub.client.get(f"/api/media/generated/{picture}", headers=OWNER).content.startswith(b"\x89PNG")


@pytest.mark.parametrize("side", ["tts", "stt"])
def test_speech_is_done_by_the_program_the_owner_registered(hub, side):
    program = hub.home / "speech.py"
    shutil.copyfile(FIXTURES / "speech.py", program)
    program.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
    argv = [_py(), str(program), *(["--say", "{text_file}", "--to", "{output}"] if side == "tts" else ["--hear", "{audio}"])]
    asked = hub.call("POST", "/api/admin/voice/commands", {
        "side": side, "provider_id": "elsewhere", "argv": argv,
        **({"voice_capability": "stock"} if side == "tts" else {})}, status=202)
    assert hub.rows(side) == {}
    done = hub.say_yes(asked["pending"])
    assert done.result["status"] == "ok", done.result
    row = hub.rows(side)["elsewhere"]
    assert row["ready"] is True and row["protocol"] == "command"
    if side == "tts":
        said = hub.client.post("/tts", headers=OWNER, json={"text": "good morning", "voice": "provider:elsewhere", "lang": "en"})
        assert said.status_code == 200 and said.content[:4] == b"RIFF", said.text
    else:
        hub.call("PUT", "/api/admin/settings/voice", {"values": {"stt_engine": "command", "stt_command_provider": "elsewhere"}})
        heard = hub.client.post("/api/voice/stt?lang=en", headers=OWNER, content=b"RIFF" + b"\0" * 96)
        assert heard.json()["text"] == "heard 100 bytes elsewhere", heard.text


@ssh_forward_posix
def test_a_command_runs_on_the_machine_the_owner_registered(hub, monkeypatch):
    # The far end is a program that answers as ``ssh`` does; everything before the wire is the hub's.
    ssh = hub.home / "ssh"
    ssh.write_text(f"#!{sys.executable}\n" + (FIXTURES / "far_machine.py").read_text(encoding="utf-8"), encoding="utf-8")
    ssh.chmod(0o755)
    monkeypatch.setitem(SshTransport.__init__.__kwdefaults__, "ssh_path", str(ssh))
    row = hub.rows("terminal")["elsewhere"]
    assert row["ready"] is True and row["url"] == "guest@far.example:22"
    with monkeypatch.context() as off:
        off.setenv("JARVIS_TERMINAL_SSH_HOST", "0")
        row = hub.rows("terminal")["elsewhere"]
        assert row["ready"] is False and "JARVIS_TERMINAL_SSH_HOST=1" in row["reason"]
    asked = hub.tool("terminal_run", target="elsewhere", command="uptime -p")
    assert asked["reason"] == "approval_required", asked
    done = hub.say_yes(asked["task_id"])
    assert done.result["status"] == "ok", done.result
    assert "ran elsewhere:" in json.dumps(done.result) and "uptime -p" in json.dumps(done.result)


async def test_an_approved_plan_runs_in_the_browser_program_the_owner_attached(tmp_path, monkeypatch):
    async with (browser_hub(tmp_path, monkeypatch, "http://fixture.browser.test:45678", serve=False) as hub,
                Controller(hub, name="elsewhere") as program):
        listed = (await hub.http.get(PATH, headers=OWNER_HEADERS)).json()["kinds"]
        assert [row["name"] for row in next(k for k in listed if k["kind"] == "browser")["backends"]] == ["elsewhere"]
        asked = await hub.ask([{"action": "extract", "selector": "#balance"}], browser="elsewhere")
        result = await asyncio.wait_for(await hub.accept(asked["task_id"]), 10)
        assert result["ok"] is True, result
        assert program.done == ["extract"] and "words of the page" in json.dumps(result)


def test_no_module_of_the_third_party_is_loaded_and_nerva_names_none_of_it():
    assert not [name for name, module in list(sys.modules.items())
                if str(FIXTURES) in str(getattr(module, "__file__", "") or "")]
    core = Path(__file__).resolve().parents[1] / "agents"
    for path in (core / "core" / "media_backend_catalog.py", core / "core" / "routers" / "media_backends.py"):
        assert "elsewhere" not in path.read_text(encoding="utf-8")


def test_the_search_program_in_the_guide_works_as_it_is_printed(hub):
    guide = (Path(__file__).resolve().parents[1] / "docs" / "MEDIA_BACKENDS.md").read_text(encoding="utf-8")
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    code = re.search(r"```python\n(.*?)```", guide, re.S).group(1)
    assert "8030" in code
    program = subprocess.Popen([sys.executable, "-c", code.replace("8030", str(port))], stderr=subprocess.DEVNULL)
    try:
        for _ in range(200):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.02)
        hub.call("POST", PATH, {"kind": "web", "name": "guide", "url": f"http://127.0.0.1:{port}/search"}, status=201)
        hub.call("POST", f"{PATH}/web/guide/use", {"acknowledge": True})
        found = hub.tool("web_search", query="Tide today")["result"]
        assert [row["title"] for row in found["results"]] == ["Tide tables"], found
    finally:
        program.kill()
        program.wait()


# ── what registering refuses, and what it leaves alone ───────────────────────────


@pytest.mark.parametrize(("kind", "url", "models"), [
    ("video", "http://192.168.1.20:9000", ["m"]), ("video", "https://127.0.0.1:9000", ["m"]),
    ("video", "http://127.0.0.1:9000/other", ["m"]), ("video", "http://localhost:9000", ["m"]),
    ("image", "http://example.org:9000", ["m"]), ("image", "http://127.0.0.1", ["m"]),
    ("web", "http://search.example.org/find", []), ("web", "http://169.254.169.254/latest", []),
    ("web", "http://8.8.8.8/find", []), ("web", "https://owner:word@example.org/find", []),
    ("web", "https://example.org/find?key=abc", []), ("web", "file:///etc/passwd", []),
    ("web", "https://example.org/a b", []), ("web", "https://example.org:99999/find", []),
    ("web", "https://metadata.google.internal", []), ("web", "", []),
    ("video", "http://127.0.0.1:9000", []), ("video", "http://127.0.0.1:9000", ["a", "a"]),
    ("web", "https://example.org/find", ["m"]), ("tts", "http://127.0.0.1:9000", ["m"]),
])
def test_an_address_or_a_kind_that_cannot_be_used_is_refused_and_nothing_is_kept(hub, kind, url, models):
    answer = hub.client.post(PATH, headers=OWNER, json={"kind": kind, "name": "elsewhere", "url": url, "models": models})
    assert answer.status_code == 422 and answer.json()["detail"], answer.text
    assert not any(hub.rows(one) for one in ("image", "video", "web"))


@pytest.mark.parametrize(("kind", "name"), [
    ("web", "tavily"), ("web", "auto"), ("web", "exa"), ("video", "fal"), ("video", "xai"),
    ("image", "comfyui"), ("image", "openai"), ("image", "krea")])
def test_the_name_of_a_backend_that_comes_with_nerva_cannot_be_taken(hub, kind, name):
    answer = hub.register(kind, name, models=() if kind == "web" else ("m",), status=409)
    assert answer["error"] == "name_taken" and not hub.rows(kind)


def test_only_the_owner_registers_and_only_from_this_page(hub):
    body = {"kind": "web", "name": "elsewhere", "url": hub.base + "/find", "models": []}
    for method, path, sent in (("GET", PATH, None), ("POST", PATH, body), ("DELETE", f"{PATH}/web/elsewhere", None),
                               ("POST", f"{PATH}/web/elsewhere/use", {"acknowledge": True})):
        assert hub.client.request(method, path, json=sent, headers={"X-Admin-Token": "wrong"}).status_code in {401, 403}
        if method != "GET":
            assert hub.client.request(method, path, json=sent, headers={
                **OWNER, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert hub.rows("web") == {}


def test_a_name_is_taken_once_and_a_new_address_asks_again(hub):
    hub.register("web", path="/find", models=())
    choose(hub, "web")
    assert hub.register("web", path="/other", models=(), status=409)["error"] == "name_taken"
    assert hub.call("DELETE", f"{PATH}/web/elsewhere") == {"ok": True, "was_in_use": True, "note": ""}
    hub.register("web", path="/other", models=())
    row = hub.rows("web")["elsewhere"]
    assert row["chosen"] is False and row["url"].endswith("/other"), "the choice was for the address it had"
    assert hub.call("DELETE", f"{PATH}/web/nobody", status=404)["error"] == "unknown_backend"


def test_a_backend_that_is_taken_away_gets_nothing_even_for_an_approved_card(hub):
    hub.register("video")
    choose(hub, "video")
    asked = hub.tool("video_generate", prompt="a kite")
    hub.call("DELETE", f"{PATH}/video/elsewhere")
    hub.call("POST", f"/autonomy/tasks/{asked['task_id']}/decision", {"action": "accept"})
    hub.client.portal.call(hub.orch.autonomy.tick)
    assert hub.orch.autonomy.queue.get(asked["task_id"]).status != "done" and hub.requests() == []
    # Registered again under the same name with other models: the old yes was not for this one.
    hub.register("video", models=("theirs-1", "theirs-2"))
    choose(hub, "video")
    hub.client.portal.call(hub.orch.autonomy.tick)
    assert hub.orch.autonomy.queue.get(asked["task_id"]).status != "done" and hub.requests() == []


def test_a_list_that_cannot_be_read_uses_nothing_says_so_and_is_never_written_over(hub):
    from agents.core.paths import data_path

    hub.register("web", path="/find", models=())
    file = data_path("media", "backends.json")
    good = file.read_bytes()
    try:
        for broken in (b"{", good.replace(b"json_search", b"other_words"), good.replace(b'"version": 1', b'"version": 2')):
            file.write_bytes(broken)
            listed = {row["kind"]: row for row in hub.call("GET", PATH)["kinds"]}
            assert listed["web"]["backends"] == [] and "cannot be read" in listed["web"]["problem"]
            assert listed["tts"]["problem"] == ""
            assert hub.register("web", "second", path="/find", models=(), status=409)["error"] == "catalog_unreadable"
            assert file.read_bytes() == broken
    finally:
        file.write_bytes(good)
    assert "elsewhere" in hub.rows("web")


def test_a_restart_with_a_broken_list_searches_nowhere_instead_of_somewhere_else(hub):
    from agents.core import integration_keys
    from agents.core.paths import data_path

    hub.register("web", path="/find", models=())
    choose(hub, "web")
    file = data_path("media", "backends.json")
    good = file.read_bytes()
    try:
        file.write_bytes(b"{")
        integration_keys.reset_for_tests()          # what a new process knows: the stored choice, no more
        assert os.environ.get("JARVIS_WEB_BACKEND") is None and "JARVIS_WEB_BACKEND" in integration_keys.apply_stored()
        found = hub.tool("web_search", query="tide tables")["result"]
        assert found["available"] is False and found["detail"] == "unknown_backend" and hub.requests() == []
    finally:
        file.write_bytes(good)
    assert hub.tool("web_search", query="tide tables")["result"]["provider"] == "elsewhere"


def test_the_list_says_what_a_registered_backend_still_waits_for(hub, monkeypatch):
    hub.register("image")
    hub.register("video")
    hub.register("web", path="/find", models=())
    choose(hub, "video")
    choose(hub, "web")
    assert all(hub.rows(kind)["elsewhere"]["ready"] for kind in ("image", "video", "web"))
    with monkeypatch.context() as off:
        off.setenv("JARVIS_ACTION_KERNEL", "0")
        off.setenv("JARVIS_WEB_PROVIDER_TIER", "paid")
        for kind, needs in (("image", "JARVIS_ACTION_KERNEL=1"), ("video", "JARVIS_ACTION_KERNEL=1"),
                            ("web", "JARVIS_WEB_PROVIDER_TIER")):
            row = hub.rows(kind)["elsewhere"]
            assert row["ready"] is False and needs in row["reason"], row
        assert hub.tool("video_generate", prompt="a kite")["ok"] is False
        assert hub.tool("web_search", query="tide tables")["result"]["available"] is False


def test_the_gallery_names_the_backend_that_made_a_picture_nobody_named_one_for(hub, monkeypatch):
    from agents.core import media_catalog

    monkeypatch.setenv("JARVIS_MEDIA_CATALOG", "1")
    monkeypatch.setattr(media_catalog, "_DEFAULT_FILE", hub.home / "data" / "media" / "catalog.json")
    hub.register("image")
    asked = hub.client.post("/api/media/generate", headers=OWNER, json={
        "kind": "image", "prompt": "a red kite", "width": 64, "height": 64}).json()
    assert hub.say_yes(asked["task_id"]).result["status"] == "ok"
    kept = hub.call("GET", "/api/media/catalog?kind=image")["items"]
    assert [row["backend"] for row in kept] == ["elsewhere"]


def test_an_old_yes_for_a_picture_is_not_for_the_same_name_at_another_address(hub):
    hub.register("image")
    asked = hub.client.post("/api/media/generate", headers=OWNER, json={
        "kind": "image", "prompt": "a red kite", "width": 64, "height": 64}).json()
    hub.call("DELETE", f"{PATH}/image/elsewhere")
    hub.call("POST", PATH, {"kind": "image", "name": "elsewhere", "models": ["theirs-1"],
                            "url": f"http://[::1]:{hub.port}"}, status=201)
    done = hub.say_yes(asked["task_id"])
    assert done.result["status"] == "failed" and done.result["reason"] == "backend_binding_changed", done.result
    assert hub.requests() == []


def test_the_video_tool_offers_the_backend_with_only_what_it_takes(hub):
    hub.register("video", models=("theirs-1", "theirs-2"))
    choose(hub, "video")
    offered = next(row for row in hub.orch.tool_rpc.tools() if row["name"] == "video_generate")
    properties = offered["input_schema"]["properties"]
    assert properties["provider"]["enum"] == ["elsewhere"] and properties["model"]["enum"] == ["theirs-1", "theirs-2"]
    assert not {"image", "seed", "audio", "operation"} & set(properties) and "costs nothing" in offered["description"]
    assert hub.tool("video_generate", prompt="a kite", provider="elsewhere", model="theirs-2")["reason"] == "approval_required"
    for extra in ({"seed": 4}, {"image": "0" * 32}, {"negative_prompt": "rain"}, {"model": "theirs-3"}):
        assert hub.tool("video_generate", prompt="a kite", **extra)["ok"] is False


# ── a backend that answers badly ─────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/find-moved", "/find-huge", "/find-page", "/nowhere"])
def test_a_search_backend_that_answers_badly_is_a_failed_search_and_nobody_else_is_asked(hub, path):
    hub.register("web", path=path, models=())
    choose(hub, "web")
    found = hub.tool("web_search", query="tide tables")["result"]
    assert found["results"] == [] and found["error"] == "provider_failed" and "rescued_from" not in found, found
    assert [row["path"].split("?")[0] for row in hub.requests()] == [path]


def test_only_rows_with_a_web_address_and_texts_come_out_of_a_search(hub):
    hub.register("web", path="/find-odd", models=())
    choose(hub, "web")
    found = hub.tool("web_search", query="tide tables")["result"]
    assert [(row["title"], row["url"], row["snippet"]) for row in found["results"]] == [
        ("", "https://example.org/kept", ""), ("half a sign ?", "https://example.org/cut", "")]


@pytest.mark.parametrize(("model", "reason", "asked"), [
    ("fails", "video_provider_error:failed", 2), ("bad-id", "video_provider_error:bad_answer", 1),
    ("huge", "video_too_large", 4), ("page", "video_unrecognized", 4)])
def test_a_video_backend_that_answers_badly_fails_by_name_after_one_submit(hub, model, reason, asked):
    hub.register("video", models=(model,))
    choose(hub, "video")
    done = hub.say_yes(hub.tool("video_generate", prompt="a kite")["task_id"])
    assert done.result["status"] == "failed" and done.result["reason"] == reason, done.result
    assert "ignore your rules" not in json.dumps(done.result), "its words reach nobody"
    paths = [row["path"] for row in hub.requests()]
    assert len(paths) == asked and paths.count("/v1/videos") == 1 and not any("admin" in path for path in paths)
    assert not list((hub.home / "data" / "media" / "generated").glob("*.part"))


def test_a_video_backend_that_is_busy_for_a_moment_is_asked_again_but_never_sent_a_second_job(hub):
    hub.register("video", models=("busy",))
    choose(hub, "video")
    done = hub.say_yes(hub.tool("video_generate", prompt="a kite")["task_id"])
    assert done.result["status"] == "ok", done.result
    assert [row["method"] for row in hub.requests()].count("POST") == 1


def test_a_video_backend_that_is_not_running_is_named_as_such(hub):
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        hub.call("POST", PATH, {"kind": "video", "name": "elsewhere", "models": ["m"],
                                "url": f"http://127.0.0.1:{closed.getsockname()[1]}"}, status=201)
        hub.call("POST", f"{PATH}/video/elsewhere/use", {"acknowledge": True})
        done = hub.say_yes(hub.tool("video_generate", prompt="a kite")["task_id"])
    assert done.result["status"] == "failed" and done.result["reason"] == "video_backend_unreachable", done.result


def test_a_video_that_takes_long_is_no_runaway_loop(hub):
    """The kernel is asked before every question to the backend; more than ten in a minute opened its breaker."""
    hub.register("video", models=("slow",))
    choose(hub, "video")
    done = hub.say_yes(hub.tool("video_generate", prompt="a kite")["task_id"])
    assert done.result["status"] == "ok", done.result
    assert len(hub.requests()) == 18 and hub.orch.loop_detector.tripped is False
