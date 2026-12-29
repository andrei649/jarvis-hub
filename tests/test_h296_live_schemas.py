"""H296 — delegation, images, videos, files, the browser and memory are offered as this hub has them.

One hub is wired as the product wires it (the coordinator's own tool composition, the approval
queue in ``enforce``, the media runtimes) and its tool list is read under each configuration an owner
can have. For every variant two things are checked against the tool's own door: what is advertised is
accepted there, and what was left out is refused there. No provider is called and nothing is approved.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import time
from types import SimpleNamespace

import pytest

from agents.core import browser_recording, browser_runtime, file_tools, memory_tool, settings_db
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.cloud_image_runtime import CloudImageRuntime
from agents.core.creative import video_providers
from agents.core.creative.video_generation import CloudVideoRuntime
from agents.core.kernel.binding import make_action_kernel
from agents.core.llm.tool_protocol import ToolTurn
from agents.core.media_backends import codex_image
from agents.core.plugin_gate import BUILTIN_PLUGINS
from tests.test_task_mediation_evidence import _head_anchor, _signer

ARTIFACT = "a" * 32
CLOUD = {"openai": "key", "fal": "fal_key", "openrouter": "openrouter_key", "krea": "krea_key",
         "xai": "xai_key", "deepinfra": "deepinfra_key"}


def _codex_sign_in() -> dict:
    """An unsigned stand-in for the owner's Codex sign-in, good for an hour."""
    claims = {"exp": int(time.time()) + 3600, "https://api.openai.com/auth": {"chatgpt_account_id": "synthetic"}}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return {"access_token": f"e30.{body}.none", "base_url": codex_image.BASE_URL}


class Hub:
    def __init__(self, orch, keys, queue):
        self.orch, self.keys, self.queue = orch, keys, queue

    def offer(self, name: str) -> dict:
        """The tool as a model reads it in the next request."""
        return next(row for row in self.orch.tool_rpc.tools() if row["name"] == name)

    def takes(self, name: str) -> set[str]:
        return set(self.offer(name)["input_schema"]["properties"])

    async def call(self, name: str, args: dict) -> str:
        answer = await self.orch.tool_rpc.handle({"tool": name, "args": args}, actor="jarvis")
        return "ok" if answer.get("ok") else answer["reason"]


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    files = tmp_path / "files"
    files.mkdir()
    for name, value in {
        "JARVIS_HOME": str(tmp_path / "data"), "JARVIS_ACTION_KERNEL": "1", "JARVIS_SYSTEM_PROFILE": "balanced",
        "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(files), "JARVIS_FILE_MAX_BYTES": "5000",
        "JARVIS_BROWSER_ALLOWED_DOMAINS": "example.com,docs.example.org", "JARVIS_VIDEO_ANALYSIS": "1",
        # Set empty, so whatever the machine has is not read and is put back afterwards.
        **dict.fromkeys(("JARVIS_LOCAL_IMAGE_GENERATION", "JARVIS_COMFYUI_CHECKPOINT", "JARVIS_COMFYUI_CHECKPOINTS",
                         "JARVIS_COMFYUI_URL", "JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND",
                         "JARVIS_LOCAL_IMAGE_PROVIDERS", "JARVIS_LOCAL_IMAGE_BACKENDS", "JARVIS_VIDEO_PROVIDER", "FAL_KEY", "XAI_API_KEY", "DEEPINFRA_API_KEY",
                         "JARVIS_ROLE_VIDEO_PROVIDER", "JARVIS_ROLE_VIDEO_MODEL", "JARVIS_ROLE_VIDEO_BASE_URL",
                         "JARVIS_ROLE_VIDEO_ALLOW_REMOTE", "JARVIS_ROLE_VIDEO_KEY", "JARVIS_ROLE_VIDEO_FALLBACKS", "JARVIS_STRICT_LOCAL"), ""),
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("JARVIS_COMFYUI_URL", "JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND", "JARVIS_LOCAL_IMAGE_PROVIDERS",
                 "JARVIS_LOCAL_IMAGE_BACKENDS"):
        monkeypatch.delenv(name)
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    monkeypatch.setattr(browser_runtime, "local_browser_ready", lambda **_kw: True)
    monkeypatch.setattr(browser_recording, "unavailable_reason", lambda: "")

    path = tmp_path / "queue.db"
    queue = TaskQueue(str(path), mediation_mode="enforce", mediation_signer=_signer(),
                      mediation_head_anchor=_head_anchor(path), mediation_scope="global").initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy())
    settings = {"llm.delegate_task": True, "llm.tool_loop_enabled": True}
    orch = SimpleNamespace(
        agents={"jarvis": SimpleNamespace(id="jarvis")}, autonomy=worker, autonomy_queue=queue, kill_switch=None,
        capabilities=None, intent_log=None, secret_broker=None, budget_ledger=None, loop_detector=None,
        get_setting=lambda key, default=None: settings.get(key, default), settings=settings,
        subagents=None, cognition=None)
    worker.bind_mediation(make_action_kernel(orch), _signer())
    AutonomyCoordinator(orch)._wire_agent_tool_runtime(action_kernel=worker.kernel_gate)
    keys: dict[str, str] = {}
    gate = SimpleNamespace(plugins={name: dataclasses.replace(row, enabled=True) if name.startswith("cloud-image")
                                    else row for name, row in BUILTIN_PLUGINS.items()})
    wired = {"kernel": worker.kernel_gate, "redact": lambda text: text, "root": tmp_path / "media", "gate": gate}
    orch.cloud_images = CloudImageRuntime(
        worker, **wired, codex_source=lambda: _codex_sign_in() if keys.get("openai-codex") else None,
        **{arg: (lambda name=name: keys.get(name, "")) for name, arg in CLOUD.items()})
    orch.cloud_videos = CloudVideoRuntime(worker, **wired)
    yield Hub(orch, keys, queue)
    queue.close()


def _local(monkeypatch, *models):
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_GENERATION", "1")
    monkeypatch.setenv("JARVIS_COMFYUI_CHECKPOINT", models[0])
    monkeypatch.setenv("JARVIS_COMFYUI_CHECKPOINTS", ",".join(models))


# ── images ───────────────────────────────────────────────────────────────────────

LOCAL = {"prompt", "backend", "model", "width", "height", "seed", "steps", "reference", "strength", "region",
         "references", "upscale"}
IMAGE_CLOUD = {
    "openai": {"size", "quality", "references"},
    "openai-codex": {"size", "references"},
    "fal": {"size", "seed", "steps", "references"},
    "openrouter": {"size", "references", "aspect_ratio_exact", "resolution", "quality", "background",
                   "output_compression", "seed", "n"},
    "krea": {"size", "aspect_ratio", "creativity", "seed", "image_style_references", "resume_task_id",
             "enhance_task_id"},
    "xai": {"size", "references", "resolution", "quality", "n"},
}
#: One value of each option, wrong for no provider that has the option.
IMAGE_SAMPLES = {
    "width": 512, "height": 512, "seed": 1, "steps": 5, "reference": ARTIFACT, "strength": 10, "upscale": 2,
    "region": {"x": 0, "y": 0, "width": 8, "height": 8, "sha256": "0" * 64}, "references": [ARTIFACT],
    "size": "1024x1024", "quality": "low", "aspect_ratio_exact": "1:1", "resolution": "1K", "background": "auto",
    "output_compression": 50, "n": 1, "aspect_ratio": "square", "creativity": "low", "resume_task_id": 1,
    "enhance_task_id": 1, "refresh_catalog": True, "image_style_references": ["https://example.com/a.png"],
}


async def test_with_no_image_backend_the_tool_says_so_and_asks_for_nothing_but_words(hub):
    offer = hub.offer("image_generate")
    assert hub.takes("image_generate") == {"prompt"} and "every call is refused" in offer["description"]
    assert await hub.call("image_generate", {"prompt": "a boat"}) == "local_image_disabled"
    assert await hub.call("image_generate", {"prompt": "a boat", "cloud": True, "backend": "openai"}) != "approval_required"


async def test_a_local_backend_offers_its_checkpoints_and_no_cloud_option(hub, monkeypatch):
    _local(monkeypatch, "base.safetensors", "ink.safetensors")
    schema = hub.offer("image_generate")["input_schema"]
    assert set(schema["properties"]) == LOCAL and schema["required"] == ["prompt"]
    assert schema["properties"]["backend"]["enum"] == ["comfyui"]
    assert schema["properties"]["model"]["enum"] == ["base.safetensors", "ink.safetensors"]
    assert (schema["properties"]["references"]["maxItems"], schema["properties"]["prompt"]["minLength"]) == (4, 1)
    assert await hub.call("image_generate", {"prompt": "a boat", "backend": "comfyui", "model": "ink.safetensors",
                                             "width": 512, "height": 512, "seed": 1, "steps": 5}) == "approval_required"
    for key in set(IMAGE_SAMPLES) - LOCAL:
        assert await hub.call("image_generate", {"prompt": "a boat", key: IMAGE_SAMPLES[key]}) != "approval_required", key
    # Another checkpoint is offered from the next request on, without a restart.
    _local(monkeypatch, "base.safetensors", "oil.safetensors")
    assert hub.offer("image_generate")["input_schema"]["properties"]["model"]["enum"] == [
        "base.safetensors", "oil.safetensors"]


async def test_a_plain_local_provider_offers_the_size_only_and_a_default_only_when_there_is_one(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_GENERATION", "1")
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_PROVIDERS", json.dumps(
        {"studio": {"protocol": "openai_images", "url": "http://127.0.0.1:9", "models": ["sketch"]}}))
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND", "comfyui")
    schema = hub.offer("image_generate")["input_schema"]
    assert set(schema["properties"]) == {"prompt", "backend", "model", "width", "height"}
    assert schema["required"] == ["prompt", "backend"] and schema["properties"]["model"]["enum"] == ["sketch"]
    assert await hub.call("image_generate", {"prompt": "a boat"}) != "approval_required"
    assert await hub.call("image_generate", {"prompt": "a boat", "backend": "studio"}) == "approval_required"
    for key in ("seed", "steps", "references", "upscale"):
        assert await hub.call("image_generate", {"prompt": "a boat", "backend": "studio",
                                                 key: IMAGE_SAMPLES[key]}) != "approval_required", key

    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND", "studio")
    _local(monkeypatch, "base.safetensors")
    schema = hub.offer("image_generate")["input_schema"]
    assert schema["required"] == ["prompt"] and schema["properties"]["backend"]["enum"] == ["studio", "comfyui"]
    assert await hub.call("image_generate", {"prompt": "a boat"}) == "approval_required"


@pytest.mark.parametrize("name", sorted(IMAGE_CLOUD))
async def test_each_cloud_provider_offers_its_own_models_and_options(hub, name):
    hub.keys[name] = "synthetic"
    offer = hub.offer("image_generate")
    schema = offer["input_schema"]
    assert set(schema["properties"]) == {"prompt", "cloud", "backend", "model"} | IMAGE_CLOUD[name]
    assert schema["required"] == ["prompt", "cloud", "backend"] and schema["properties"]["backend"]["enum"] == [name]
    assert "on this computer" not in offer["description"] and name in offer["description"]
    base = {"prompt": "a boat", "cloud": True, "backend": name}
    # Every model it names is one the provider's own check takes.
    for model in schema["properties"]["model"]["enum"]:
        assert await hub.call("image_generate", {**base, "model": model}) == "approval_required", model
    # Every value it offers is taken with some model it offers.
    for key, value in [(key, value) for key, prop in schema["properties"].items()
                       if key not in ("backend", "model") for value in prop.get("enum", ())]:
        for model in schema["properties"]["model"]["enum"]:
            if await hub.call("image_generate", {**base, "model": model, key: value}) == "approval_required":
                break
        else:
            pytest.fail(f"{key}={value} is offered and always refused")
    for key in set(IMAGE_SAMPLES) - set(schema["properties"]):
        assert await hub.call("image_generate", {**base, key: IMAGE_SAMPLES[key]}) != "approval_required", key


async def test_a_provider_whose_catalog_was_never_read_offers_reading_it_and_no_model(hub, monkeypatch):
    hub.keys["deepinfra"] = "synthetic"
    assert hub.takes("image_generate") == {"prompt", "cloud", "backend", "refresh_catalog"}
    assert hub.offer("image_generate")["input_schema"]["properties"]["prompt"]["minLength"] == 0
    assert await hub.call("image_generate", {"prompt": "", "cloud": True, "backend": "deepinfra",
                                             "refresh_catalog": True}) == "approval_required"
    monkeypatch.setattr(hub.orch.cloud_images, "catalog", lambda: {"acme/draw": {"pricing": {}}})
    monkeypatch.setattr("agents.core.media_backends.deepinfra_image.model_capabilities",
                        lambda catalog: {name: {"max_reference_images": 0} for name in catalog})
    schema = hub.offer("image_generate")["input_schema"]
    assert set(schema["properties"]) == {"prompt", "cloud", "backend", "model", "size", "aspect_ratio", "n",
                                         "refresh_catalog"}
    assert schema["properties"]["model"]["enum"] == ["acme/draw"]


def test_a_local_and_a_cloud_backend_are_offered_together(hub, monkeypatch):
    _local(monkeypatch, "base.safetensors")
    hub.keys["xai"] = "synthetic"
    offer = hub.offer("image_generate")
    schema = offer["input_schema"]
    assert schema["properties"]["backend"]["enum"] == ["comfyui", "xai"] and schema["required"] == ["prompt"]
    assert set(schema["properties"]) == LOCAL | {"cloud"} | IMAGE_CLOUD["xai"]
    assert schema["properties"]["resolution"]["enum"] == ["1k", "2k"]
    assert "comfyui" in offer["description"] and "xai" in offer["description"]
    # A model belongs to one backend, so with several the list says whose each is.
    said = schema["properties"]["model"]["description"]
    assert "enum" not in schema["properties"]["model"]
    assert "comfyui: base.safetensors; xai: grok-imagine-image" in said and "first is its default" in said
    # Local generation needs the Action Kernel: without it only what still works is offered.
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    assert hub.takes("image_generate") == {"prompt"}


# ── videos ───────────────────────────────────────────────────────────────────────

VIDEO = {"prompt", "provider", "model", "duration", "aspect_ratio", "resolution", "image"}
VIDEO_CASES = {
    "fal": ("FAL_KEY", {"negative_prompt", "seed", "audio"}, ["prompt"]),
    "xai": ("XAI_API_KEY", {"reference_images", "operation", "source_task_id"}, ["prompt"]),
    "deepinfra": ("DEEPINFRA_API_KEY", {"negative_prompt", "seed"}, ["prompt", "model", "duration"]),
}
VIDEO_SAMPLES = {"image": ARTIFACT, "reference_images": [ARTIFACT], "negative_prompt": "blur", "seed": 1, "audio": True,
                 "operation": "edit", "source_task_id": 1}


@pytest.mark.parametrize("env, why", [
    ({}, "has not chosen a video provider"),
    ({"JARVIS_VIDEO_PROVIDER": "xai"}, "has no key"),
    ({"JARVIS_VIDEO_PROVIDER": "xai", "XAI_API_KEY": "synthetic", "JARVIS_ACTION_KERNEL": "0"}, "Action Kernel"),
])
async def test_while_no_video_can_be_made_the_tool_says_why(hub, monkeypatch, env, why):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    offer = hub.offer("video_generate")
    assert why in offer["description"] and "Every call is refused" in offer["description"]
    assert hub.takes("video_generate") == {"prompt"}
    assert await hub.call("video_generate", {"prompt": "a boat"}) != "approval_required"


@pytest.mark.parametrize("name", sorted(VIDEO_CASES))
async def test_the_chosen_video_provider_offers_what_it_takes_and_nothing_of_another(hub, monkeypatch, name):
    key, own, required = VIDEO_CASES[name]
    monkeypatch.setenv(key, "synthetic")
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", name)
    offer = hub.offer("video_generate")
    schema = offer["input_schema"]
    props = schema["properties"]
    assert set(props) == VIDEO | own and sorted(schema["required"]) == sorted(required)
    assert props["provider"]["enum"] == [name]
    base = {"prompt": "a boat", "model": props["model"]["enum"][0], "duration": props["duration"]["maximum"]}
    assert await hub.call("video_generate", base) == "approval_required"
    # Every advertised value is taken with some advertised model, as it is and not swapped for a default.
    for field in ("resolution", "aspect_ratio"):
        for value in props[field]["enum"]:
            kept = []
            for model in props["model"]["enum"]:
                try:
                    body = video_providers.normalize_request({**base, "provider": name, "model": model, field: value})
                except video_providers.VideoRequestError:
                    continue
                kept.append(body[field])
            assert value in kept, (field, value)
    before = len(hub.queue.list())
    for option in set(VIDEO_SAMPLES) - set(props):
        assert await hub.call("video_generate", {**base, option: VIDEO_SAMPLES[option]}) != "approval_required", option
    assert len(hub.queue.list()) == before


async def test_a_video_model_that_is_missing_local_or_remote_changes_what_an_analysis_asks(hub, monkeypatch):
    # The route is some thirty settings to read, so an answer stands a few seconds; here, none.
    monkeypatch.setattr("agents.core.video_analysis.OFFER_SECONDS", 0.0)
    assert "every call is refused" in hub.offer("video_analyze")["description"]
    assert hub.takes("video_analyze") == {"video_url", "question"}
    for name, value in {"PROVIDER": "openai-compatible", "MODEL": "eyes", "BASE_URL": "http://127.0.0.1:9/v1"}.items():
        monkeypatch.setenv(f"JARVIS_ROLE_VIDEO_{name}", value)
    assert "on this computer" in hub.offer("video_analyze")["description"]
    assert "allow_remote" not in hub.takes("video_analyze")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_BASE_URL", "https://video.example.com/v1")
    assert "has not allowed videos to be sent" in hub.offer("video_analyze")["description"]
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_ALLOW_REMOTE", "1")
    assert "allow_remote" in hub.offer("video_analyze")["input_schema"]["required"]
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    assert "every call is refused" in hub.offer("video_analyze")["description"]


# ── files ────────────────────────────────────────────────────────────────────────

async def test_the_owners_size_limit_is_the_bound_a_read_and_a_write_are_told(hub, monkeypatch, tmp_path):
    read = hub.offer("file_read")["input_schema"]["properties"]["max_bytes"]
    write = hub.offer("file_write")["input_schema"]["properties"]["content"]
    assert (read["maximum"], write["maxLength"]) == (5000, 5000)
    (tmp_path / "files" / "big.txt").write_text("x" * 9000, encoding="utf-8")
    answer = await hub.orch.tool_rpc.handle({"tool": "file_read", "args": {"path": "big.txt", "max_bytes": 5000}})
    assert len(answer["result"]["content"]) == 5000 and answer["result"]["next_offset"] == 5000
    assert await hub.call("file_write", {"path": "new.txt", "content": "x" * 5000}) == "approval_required"
    assert await hub.call("file_write", {"path": "new.txt", "content": "x" * 5001}) != "approval_required"


def test_a_document_this_hub_cannot_parse_is_named_before_the_model_tries_it(hub, monkeypatch):
    whole = file_tools.FILE_TOOL_SPECS["file_read"]["description"]
    monkeypatch.setattr(file_tools, "_parser_available", lambda suffix: True)
    assert hub.offer("file_read")["description"] == whole
    monkeypatch.setattr(file_tools, "_parser_available", lambda suffix: suffix != ".pdf")
    said = hub.offer("file_read")["description"]
    assert said.startswith("This hub has no parser for .pdf:") and said.endswith(whole)
    monkeypatch.setattr(file_tools, "_parser_available", lambda suffix: False)
    assert "no parser for .pdf or .docx" in hub.offer("file_read")["description"]


@pytest.mark.parametrize("model, told", [
    ("gpt-5.5", True), ("openai/gpt-4o-mini", True), ("codex-mini-latest", True), ("o4-mini", True), ("gpt-oss:20b", True),
    ("claude-opus-5-6", False), ("gemini-3-pro", False), ("qwen3.6:27b", False), ("llama-3-8b-GPTQ", False),
    ("local-model", False),
])
async def test_the_patch_text_of_openai_models_is_offered_to_them_only_and_taken_from_all(hub, model, told, tmp_path):
    """Through the tool loop: what the model of this very turn was sent."""
    offered = {}

    class Backend:
        supports_tools = True

        async def generate_tool_turn(self, **kwargs):
            offered.update({tool.name: tool for tool in kwargs["tools"]})
            return ToolTurn(content="done", finish_reason="stop")

    runtime = AgentToolRuntime(hub.orch.tool_rpc, enabled=lambda: True)
    assert await runtime.run(agent_id="jarvis", backend=Backend(), model=model, prompt="edit it",
                             system="You are Nerva.", max_tokens=64, temperature=0.0) == "done"
    patch = offered["file_patch"]
    assert ("patch" in patch.input_schema["properties"], "V4A" in patch.description) == (told, told)
    assert {"old_text", "new_text", "patches"} <= set(patch.input_schema["properties"])
    (tmp_path / "files" / "a.txt").write_text("one\n", encoding="utf-8")
    text = "*** Begin Patch\n*** Update File: a.txt\n@@\n-one\n+two\n*** End Patch"
    assert await hub.call("file_patch", {"path": "a.txt", "patch": text}) == "approval_required"
    # Outside a turn (the admin list) the whole tool is shown.
    assert "patch" in hub.takes("file_patch")


# ── the browser ──────────────────────────────────────────────────────────────────

async def test_the_browser_names_the_sites_it_may_open_and_films_only_when_it_can(hub, monkeypatch):
    offer = hub.offer("browser_run")
    assert "example.com, docs.example.org" in offer["description"]
    assert hub.takes("browser_run") == {"mode", "session_id", "steps", "record"}
    assert offer["input_schema"]["properties"]["mode"]["enum"] == ["start", "act", "close"]
    steps = [{"action": "navigate", "url": "https://example.com/"}]
    assert await hub.call("browser_run", {"steps": steps}) == "approval_required"
    assert await hub.call("browser_run", {"steps": steps, "mode": "record"}) != "approval_required"

    monkeypatch.setenv("JARVIS_BROWSER_ALLOWED_DOMAINS", ",".join(f"s{n}.example.net" for n in range(30)))
    said = hub.offer("browser_run")["description"]
    assert "s19.example.net and 10 more" in said and "example.com" not in said

    monkeypatch.setattr(browser_recording, "unavailable_reason", lambda: "browser_recordings_full")
    assert "record" not in hub.takes("browser_run")
    listed = [{"action": "navigate", "url": "https://s0.example.net/"}]     # a site that is not listed is refused first
    assert await hub.call("browser_run", {"steps": listed, "record": True}) == "browser_recordings_full"

    monkeypatch.setattr(browser_runtime, "local_browser_ready", lambda **_kw: False)
    assert hub.takes("browser_run") == set() and "cannot run" in hub.offer("browser_run")["description"]
    assert await hub.call("browser_run", {"steps": steps}) == "browser_unavailable"


# ── delegation ───────────────────────────────────────────────────────────────────

class _Manager:
    def __init__(self, cap, turn_cap):
        self.cap, self.turn = cap, turn_cap

    def stats(self):
        return {"cap": self.cap, "active": 1, "max_depth": 1, "timeout_seconds": 90,
                "turn_cap": {"cap": self.turn, "spawned_this_turn": 0}}


@pytest.mark.parametrize("cap, turn_cap, most, said", [
    (3, 16, 3, "per-turn cap 16"), (8, 2, 2, "per-turn cap 2"), (64, 0, 16, "per-turn cap none"),
])
def test_one_delegation_offers_no_more_tasks_than_the_owners_limits_admit(hub, cap, turn_cap, most, said):
    hub.orch.subagents = _Manager(cap, turn_cap)
    offer = hub.offer("delegate_task")
    tasks = offer["input_schema"]["properties"]["tasks"]
    assert tasks["maxItems"] == most and f"At most {most} in one call" in tasks["description"]
    assert f"concurrency cap {cap}" in offer["description"] and said in offer["description"]
    assert "child timeout 90s" in offer["description"]


async def test_delegation_that_is_off_or_has_no_sub_agents_offers_no_call(hub):
    assert hub.takes("delegate_task") == set() and "runs no sub-agents" in hub.offer("delegate_task")["description"]
    hub.orch.subagents = _Manager(3, 16)
    assert "tasks" in hub.takes("delegate_task")
    hub.orch.settings["llm.delegate_task"] = False
    assert hub.takes("delegate_task") == set() and "switched off" in hub.offer("delegate_task")["description"]
    answer = await hub.orch.tool_rpc.handle({"tool": "delegate_task", "args": {"tasks": [{"goal": "read the notes"}]}})
    assert answer["result"]["reason"] == "delegate_task_disabled"


# ── memory ───────────────────────────────────────────────────────────────────────

async def test_memory_offers_both_targets_or_none_and_says_when_the_owner_reviews_changes(hub):
    def targets():
        schema = hub.offer("memory")["input_schema"]["properties"]
        return schema["operations"]["items"]["properties"]["target"]["enum"] if schema else []

    assert targets() == [] and hub.offer("memory")["description"] == memory_tool.OFF_DESCRIPTION
    hub.orch.cognition = SimpleNamespace(sub_enabled=lambda _key: True, module=lambda _name: SimpleNamespace())
    assert targets() == ["memory", "user"] and hub.offer("memory")["description"] == memory_tool.DESCRIPTION
    settings_db.put_category("memory", {"write_approval": True})
    assert targets() == ["memory", "user"]
    assert hub.offer("memory")["description"].startswith("The owner reviews every change")
    # The owner's own switch wins over everything else.
    hub.orch.settings["memory.core_enabled"] = False
    assert targets() == []
    answer = await hub.orch.tool_rpc.handle({"tool": "memory", "args": {"operations": [
        {"action": "add", "target": "user", "text": "likes tea"}]}})
    assert answer["result"]["reason"] == "memory_disabled"


# ── the rule behind them ─────────────────────────────────────────────────────────

def test_every_live_schema_is_one_a_provider_accepts_and_only_ever_narrows(hub, monkeypatch):
    """Under a hub with everything set up and under a bare one."""
    static = {row["name"]: row["input_schema"] for row in hub.orch.tool_rpc.tools(live=False)}
    names = ("image_generate", "video_generate", "video_analyze", "file_read", "file_write", "file_patch", "browser_run",
             "delegate_task", "memory")

    def check():
        rows = {row["name"]: row for row in hub.orch.tool_rpc.tools()}
        for name in names:
            row, schema = rows[name], rows[name]["input_schema"]
            json.dumps(schema)
            assert set(schema["properties"]) <= set(static[name]["properties"]), name
            assert set(schema.get("required") or ()) <= set(schema["properties"]), name
            assert set(static[name].get("required") or ()) <= set(schema.get("required") or ()), name
            assert all(prop.get("enum", ["x"]) for prop in schema["properties"].values()), name   # never an empty list
            assert 0 < len(row["description"]) <= 2048, name

    check()
    _local(monkeypatch, "base.safetensors")
    hub.keys.update(dict.fromkeys(CLOUD, "synthetic"))
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "xai")
    monkeypatch.setenv("XAI_API_KEY", "synthetic")
    hub.orch.subagents = _Manager(3, 16)
    check()
    assert len(hub.offer("image_generate")["input_schema"]["properties"]["backend"]["enum"]) == 1 + len(CLOUD)


@pytest.mark.parametrize("patch", [{"omit": ["b"]}, {"omit": ["missing"]}, {"omit": "a"},
                                   {"omit": ["a"], "properties": {"a": {"maxLength": 3}}},
                                   {"omit": ["a"], "required": ["b", "a"]}])
def test_a_required_or_unknown_argument_cannot_be_left_out(patch):
    from agents.core.tool_rpc import advertised_schema

    schema = {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}}, "required": ["b"]}
    assert advertised_schema("omit_probe", "text", schema, lambda: patch) == ("text", schema)
    assert set(advertised_schema("omit_probe", "text", schema, lambda: {"omit": ["a"]})[1]["properties"]) == {"b"}
