"""H634 — whether a local model works on this computer: its context, its memory, its speed.

LM Studio and Ollama say how large a context window a model has. Neither says when a long
prompt did not fit: the start is dropped and the answer still comes. So the owner can have a
model measured. The measurement sends made-up text, no conversation, and records

* **context** — a prompt that fills the window, with one word near its start and one in its
  middle. The window counts as working only when the server counted the whole prompt and the
  model gave back both words;
* **speed** — how fast the model reads a long prompt and how fast it writes;
* **memory** — what the loaded model takes, and how much of it is on the graphics card.

:func:`assess` turns that record and what the server reports now into ``ok``, ``unsafe`` or
``unknown``. Every surface that chooses a local model refuses an unsafe one
(``selection_guards``, ``runtime_commands.choose_model``, ``routers/models_llm``). Nothing
clears the refusal except another window, another model or, for the minimum, the owner's own
``llm.min_context_tokens``. ``unknown`` is never called fine: it says "not measured".

A record holds for one build of one model on one server and one machine, with one window.
When any of them changes, the record is stale and is no evidence, for or against.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from .howard_model import tagged

logger = logging.getLogger("jarvis.llm.local_fitness")

SERVERS = ("lm-studio", "ollama")
SERVER_LABELS = {"lm-studio": "LM Studio", "ollama": "Ollama"}
FLOOR_SETTING = ("llm", "min_context_tokens")
#: A first message with Nerva's tools on is about 11,000 tokens (3,200 without them), counted
#: on a default install on 2026-12-24. The rest is room for a history and an answer.
DEFAULT_FLOOR = 16_384
#: The smallest window any job or background task runs with (``job_selection``).
TASK_FLOOR = 2_048
MAX_FLOOR = 1_048_576
#: How much of this computer's memory a model may take: the system needs the rest.
RAM_SHARE = 0.9
#: The first answer (the model may have to load), and then the filling of the window, each
#: end after this many seconds.
SPEED_LIMIT_SECONDS = 300.0
CONTEXT_LIMIT_SECONDS = 900.0
#: Facts read from the servers a moment ago serve the guard that follows.
_FACTS_SECONDS = 30.0
_MAX_RECORDS = 64


# ── what is known ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Facts:
    """What a server reports now about one model, and the window Nerva would use."""

    server: str
    origin: str
    model: str
    build: str = ""                 # Ollama's digest, or LM Studio's size and quantization
    size_bytes: int | None = None
    window: int | None = None
    window_source: str = "not_reported"     # setting | model_file | loaded | not_reported
    max_window: int | None = None
    #: The window Nerva asks Ollama for with each request; None leaves it to the server.
    asked_window: int | None = None
    #: Where to send, when that is more than ``origin`` says; never saved or shown.
    url: str = field(default="", repr=False, compare=False)


@dataclass(frozen=True)
class LocalFit:
    """The local half of a model choice, for ``selection_guards``. ``server`` "" means the
    saved ``llm.backend_type``, "auto" either server; ``floor`` and ``num_ctx`` are set when the
    same write changes those settings."""

    server: str = ""
    origin: str = ""
    floor: int = 0
    num_ctx: int | None = None
    task: bool = False              # a background task: it carries no conversation and no tools


def _number(value: Any) -> int | None:
    return value if type(value) is int and 0 < value <= 2**53 - 1 else None


def floor_tokens() -> int:
    """The owner's smallest acceptable window."""
    from agents.core import settings_db

    try:
        value = settings_db.get_value(*FLOOR_SETTING, DEFAULT_FLOOR)
    except Exception:  # noqa: BLE001 — an unreadable store keeps the shipped minimum
        value = DEFAULT_FLOOR
    return value if type(value) is int and TASK_FLOOR <= value <= MAX_FLOOR else DEFAULT_FLOOR


def _saved_num_ctx() -> int:
    from agents.core import settings_db

    try:
        return _number(int(settings_db.get_value("llm", "ollama_num_ctx", 0) or 0)) or 0
    except Exception:  # noqa: BLE001 — unknown: the server's own window is used
        return 0


def _router(router: Any = None) -> Any:
    """The hub's router, or a stand-in with the saved addresses (the terminal with no hub)."""
    if router is not None:
        return router
    from agents.core.app_state import get_orch

    router = getattr(get_orch(), "llm_router", None)
    if router is not None:
        return router
    from agents.core import settings_db
    from agents.core.env_config import env_str

    return SimpleNamespace(**{key: env_str("JARVIS_" + key.upper()) or settings_db.get_value("llm", key, "")
                              for key in ("lm_studio_url", "ollama_url")})


def on_this_computer(origin: str) -> bool:
    from .model_setup import is_loopback_url

    return is_loopback_url(origin)


_hardware: dict | None = None


def hardware() -> dict:
    """The graphics card and memory of this computer, probed once per process."""
    global _hardware
    if _hardware is None:
        from agents.core.hardware import detect_hardware

        _hardware = detect_hardware()
    return _hardware


def machine() -> dict:
    """This computer, as a record names it."""
    hw = hardware()
    gpu = hw.get("gpu") or {}
    ram = hw.get("ram_total_gb")
    return {"gpu": str(gpu.get("name") or "unknown"), "gpu_kind": str(gpu.get("kind") or "unknown"),
            "gpu_memory_mb": (gpu.get("vram_all_cards_mb") or gpu.get("vram_total_mb")) if gpu.get("measured") else None,
            "memory_gb": round(float(ram)) if ram else None}


#: Ollama's digest covers the model file, so what it says is asked once for each digest.
_model_files: dict[tuple[str, str, str], tuple[int | None, int | None]] = {}


async def _ollama_window(url: str, model: str, build: str) -> tuple[int | None, int | None]:
    """``(num_ctx written in the model file, the longest context the model was made for)``."""
    if build and (url, model, build) in _model_files:
        return _model_files[(url, model, build)]
    try:
        async with _client("ollama", url, 5.0) as client:
            response = await client.post("/api/show", json={"model": model})
        data = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    written = None
    for line in str(data.get("parameters") or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "num_ctx" and parts[1].isdigit():
            written = _number(int(parts[1]))
    info = data.get("model_info") if isinstance(data.get("model_info"), dict) else {}
    longest = next((_number(value) for key, value in info.items() if str(key).endswith(".context_length")), None)
    if build:
        if len(_model_files) > 256:
            _model_files.clear()
        _model_files[(url, model, build)] = written, longest
    return written, longest


async def read_facts(server: str, model: str, *, router: Any = None, num_ctx: int | None = None,
                     force_refresh: bool = False) -> Facts | None:
    """What *server* reports about *model*, or None when it does not list it (or does not answer)."""
    from .local_model_inventory import provider_urls, raw_provider_facts

    router = _router(router)
    raw = (await raw_provider_facts(router, force_refresh=force_refresh)).get(server) or {}
    listed = raw.get("catalog_ids") or set()
    if server == "ollama":
        model = next((name for name in sorted(listed) if tagged(name) == tagged(model)), model)
    if model not in listed or model in (raw.get("cloud_ids") or ()) or model in (raw.get("embedding_ids") or ()):
        return None
    url = provider_urls(router)[server]
    origin = _origin(url)
    details = (raw.get("details") or {}).get(model) or {}
    loaded, longest = _number(details.get("context_tokens")), _number(details.get("max_context_tokens"))
    if server == "lm-studio":
        build = f"{details.get('size_bytes') or ''}/{details.get('quantization') or ''}"
        return Facts(server, origin, model, "" if build == "/" else build, _number(details.get("size_bytes")),
                     loaded, "loaded" if loaded else "not_reported", longest, url=url)
    build = str((raw.get("digests") or {}).get(model) or "")
    written, longest = await _ollama_window(url, model, build)
    chosen = _saved_num_ctx() if num_ctx is None else num_ctx
    asked = chosen or written
    window, source = ((chosen, "setting") if chosen else (written, "model_file") if written
                      else (loaded, "loaded") if loaded else (None, "not_reported"))
    if window and longest and window > longest:
        window = longest                    # Ollama cuts a larger request down to the model's own limit
    return Facts(server, origin, model, build,
                 _number(details.get("size_bytes")), window, source, longest, asked, url)


def _origin(url: str) -> str:
    """Scheme, host and port of *url*: an address may carry a name and a key, a record may not."""
    from .model_roles import _origin as parts_of
    from .model_roles import public_local_origin

    if shown := public_local_origin(url):
        return shown
    parts = parts_of(url)
    return f"{parts[0]}://{parts[1]}" + (f":{parts[2]}" if parts[2] else "") if parts else ""


def _client(server: str, url: str, read_seconds: float) -> httpx.AsyncClient:
    """The same recorded client a chat with this server uses, never through a proxy."""
    from .egress import llm_async_client

    return llm_async_client(server, base_url=url, trust_env=False,
                            timeout=httpx.Timeout(read_seconds, connect=5.0))


# ── the saved records ────────────────────────────────────────────────────────────

_store_lock = threading.Lock()


def _path() -> Path:
    from agents.core.paths import data_path

    return data_path("local_model_fitness.json")


def records() -> dict[str, dict]:
    """Every saved measurement by server, address and model; {} when there is none to read."""
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = raw.get("records") if isinstance(raw, dict) else None
    return {key: row for key, row in (rows if isinstance(rows, dict) else {}).items() if _sound(row)}


def _sound(row: Any) -> bool:
    """Whether a saved row has the shape :func:`measure` writes: anything else is not evidence."""
    def parts(name: str, **kinds: tuple) -> bool:
        held = row.get(name)
        return isinstance(held, dict) and all(type(held.get(key)) in kind for key, kind in kinds.items())

    count, size, rate, none = (int,), (int, type(None)), (int, float, type(None)), type(None)
    return (isinstance(row, dict) and row.get("server") in SERVERS
            and all(isinstance(row.get(key), str) for key in ("origin", "model", "build"))
            and type(row.get("asked_window")) in size and type(row.get("measured_at")) in (int, float)
            and parts("context", measured=count, tried=count, reported=size, result=(str,))
            and parts("speed", writes=rate, reads=rate) and parts("machine", gpu_memory_mb=size, memory_gb=size)
            and parts("memory", used_bytes=(int, none), gpu_bytes=(int, none), file_bytes=(int, none)))


def _key(server: str, origin: str, model: str) -> str:
    return f"{server}|{origin}|{tagged(model) if server == 'ollama' else model}"


def _keep_record(record: dict) -> None:
    from agents.core.persistence.json_store import atomic_write_json

    with _store_lock:
        rows = records()
        rows.pop(key := _key(record["server"], record["origin"], record["model"]), None)
        rows[key] = record
        while len(rows) > _MAX_RECORDS:
            rows.pop(next(iter(rows)))              # the oldest measurement
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"records": rows})


def stale_reasons(record: dict, facts: Facts | None) -> list[str]:
    """What changed since *record* was made; [] while it still describes this model here."""
    changed = []
    if on_this_computer(record["origin"]) and record.get("machine") != machine():
        changed.append("machine")
    if facts is not None:
        if facts.build and record.get("build") and facts.build != record["build"]:
            changed.append("model")
        reported = record["context"].get("reported")
        if facts.asked_window != record.get("asked_window") or (facts.window and reported and facts.window != reported):
            changed.append("window")
    return changed


# ── the verdict ──────────────────────────────────────────────────────────────────

def _gib(size: float) -> str:
    return f"{size / 2**30:.1f} GiB"


def _window_remedy(server: str, wanted: int) -> str:
    if server == "ollama":
        return f"Set llm.ollama_num_ctx to {wanted} or more"
    return f"Reload it in LM Studio with a context length of {wanted:,} or more"


def _too_large(origin: str, size: int | None) -> tuple[str, str] | None:
    """Why a model of *size* bytes cannot fit this computer, or None (also when unknown)."""
    if not size or not on_this_computer(origin):
        return None
    here = machine()
    if not here["memory_gb"]:
        return None
    ram = hardware()["ram_total_gb"] * 1e9 * RAM_SHARE
    # Apple's graphics memory is the same memory, counted once.
    card = 0 if here["gpu_kind"] == "apple" else (here["gpu_memory_mb"] or 0) * 2**20
    if size <= ram + card:
        return None
    return (f"its file is {_gib(size)} and this computer can give a model about {_gib(ram + card)} "
            f"(graphics memory and {RAM_SHARE:.0%} of the {hardware()['ram_total_gb']:g} GB of memory)",
            "Choose a smaller model or a smaller quantization, or measure it if you know that it fits")


def assess(facts: Facts | None, record: dict | None, *, floor: int | None = None) -> dict:
    """``{"verdict", "code", "reason", "remedy", ...}`` for one model on one server."""
    floor = floor or floor_tokens()
    stale = stale_reasons(record, facts) if record else []
    current = record if record and not stale else None
    server = facts.server if facts else (record or {}).get("server", "")
    window = (facts.window if facts else None) or (current["context"].get("reported") if current else None)
    longest = facts.max_window if facts else None
    out = {"verdict": "unknown", "code": "not_measured", "reason": "It has not been measured on this computer",
           "remedy": "Measure it in Local Models, or run nerva model --measure",
           "minimum_tokens": floor, "window_tokens": window,
           "window_source": facts.window_source if facts and facts.window else ("measured" if window else "not_reported"),
           "stale": stale}

    def unsafe(code: str, reason: str, remedy: str) -> dict:
        return {**out, "verdict": "unsafe", "code": code, "reason": reason, "remedy": remedy}

    if longest and longest < floor:
        return unsafe("context_below_minimum", f"its longest context is {longest:,} tokens and Nerva needs at least "
                      f"{floor:,}", "Choose a model with a longer context")
    if window and window < floor:
        return unsafe("context_below_minimum", f"it runs with a context of {window:,} tokens and Nerva needs at least "
                      f"{floor:,}", _window_remedy(server, floor))
    # A model that was loaded and measured here fits, whatever the sum says. One that ran out of
    # time before it had filled the minimum proved nothing of the kind.
    proved = current is not None and (current["context"]["result"] != "unfinished"
                                      or (current["context"].get("measured") or 0) >= floor)
    if facts and not proved and (big := _too_large(facts.origin, facts.size_bytes)):
        return unsafe("model_too_large", *big)
    if current is None:
        if stale:
            out.update(code="measurement_stale", reason="It changed after it was measured (" + ", ".join(stale) + ")",
                       remedy="Measure it again")
        return out
    context = current["context"]
    works = context.get("measured") or 0
    if context["result"] == "unfinished" and works < floor:
        return {**out, "code": "measurement_unfinished", "remedy": "Free the computer and measure it again",
                "reason": "The measurement ran out of time before it had filled the smallest context Nerva needs"}
    if context["result"] == "unanswered" and works < floor:
        return {**out, "code": "measurement_unanswered", "remedy": "Measure it again, or turn its thinking off in the server",
                "reason": "The model was still thinking when its answer had to end, so nothing is known of its context"}
    if context["result"] == "worked" and works < floor:
        # The server names no window, and the owner asks for more now than was filled then.
        return {**out, "code": "measured_below_minimum", "remedy": "Measure it again",
                "reason": f"It was measured with {works:,} tokens of context, less than the {floor:,} asked for now"}
    if works < floor or context["result"] in ("cut", "refused"):
        said = window or context.get("reported")
        full = (f"the server reports a context of {said:,} tokens, but {{}} a prompt that fills it" if said
                else f"the server {{}} a prompt of {context.get('tried') or floor:,} tokens")
        reason = {
            "cut": f"{full.format('dropped part of')}: {works:,} tokens really work",
            "refused": f"{full.format('refused')}: {works:,} tokens really work",
        }.get(context["result"], f"it lost part of a prompt of {context.get('tried') or floor:,} tokens: "
                                 f"{works:,} tokens really work")
        if works < floor:
            return unsafe("context_not_usable", reason, "Free memory, or choose another model or window, and measure it again")
        remedy = (f"Set llm.ollama_num_ctx to {works}" if server == "ollama"
                  else f"Reload it in LM Studio with a context length of {works:,}")
        return unsafe("context_not_usable", reason, remedy + ", and measure it again")
    partly = {"unfinished": "the measurement ran out of time before it had filled the whole window",
              "unanswered": f"in a prompt of {context.get('tried') or 0:,} tokens it was still thinking when its answer had to end",
              "lost": f"in a prompt of {context.get('tried') or 0:,} tokens it lost one of two words"}.get(context["result"])
    return {**out, "verdict": "ok", "code": "measured_partly" if partly else "measured", "remedy": "",
            "reason": f"{works:,} tokens of context were filled and read back on this computer"
                      + (f"; {partly}" if partly else "")}


# ── the choice that is being made ────────────────────────────────────────────────

_facts: dict[tuple[str, str, int | None], tuple[float, Facts | None]] = {}


def _named(server: str, model: str) -> str:
    return tagged(model) if server == "ollama" else str(model)


def _servers(fit: LocalFit) -> tuple[str, ...]:
    """Where the choice would run: the named server, the chosen one, or either in the
    router's own order."""
    if fit.server:
        return SERVERS if fit.server == "auto" else (fit.server,)
    from agents.core import settings_db

    try:
        chosen = settings_db.get_value("llm", "backend_type", "auto")
    except Exception:  # noqa: BLE001 — unknown: both are looked at
        chosen = "auto"
    return (chosen,) if chosen in SERVERS else SERVERS


async def prepare(choices: Iterable[Any], *, router: Any = None) -> None:
    """Ask the servers about each local choice, so that the guard judges what is there now."""
    wanted = [(server, choice.model, choice.fit.num_ctx) for choice in choices
              if getattr(choice, "fit", None) is not None and choice.model for server in _servers(choice.fit)]
    if not wanted:
        return
    await asyncio.to_thread(machine)
    router = _router(router)
    for place, (server, model, num_ctx) in enumerate(dict.fromkeys(wanted)):
        try:
            facts = await read_facts(server, model, router=router, num_ctx=num_ctx, force_refresh=place == 0)
        except Exception:  # noqa: BLE001 — unknown: the saved record still speaks
            logger.debug("local model facts are unavailable", exc_info=True)
            facts = None
        _facts[(server, _named(server, model), num_ctx)] = (time.monotonic(), facts)
    while len(_facts) > 256:
        _facts.pop(next(iter(_facts)))


def prepare_sync(choices: Iterable[Any]) -> None:
    """:func:`prepare` for a thread or the terminal, where no loop runs."""
    choices = [choice for choice in choices if getattr(choice, "fit", None) is not None]
    if choices:
        worker = threading.Thread(target=lambda: asyncio.run(prepare(choices)), daemon=True)
        worker.start()
        worker.join(30.0)


def _record_for(server: str, model: str, origin: str) -> dict | None:
    rows = records()
    if origin:
        return rows.get(_key(server, origin, model))
    wanted = _named(server, model)
    return next((row for row in reversed(list(rows.values()))
                 if row["server"] == server and _named(server, row["model"]) == wanted), None)


def judge(model: str, fit: LocalFit) -> dict | None:
    """The verdict on a choice, or None when no local server is known to have the model."""
    floor = TASK_FLOOR if fit.task else (fit.floor or floor_tokens())
    from .local_model_inventory import provider_urls

    for server in _servers(fit):
        if server == "ollama" and fit.num_ctx and fit.num_ctx < floor:      # LM Studio does not read it
            return {**assess(Facts("ollama", "", model, window=fit.num_ctx, window_source="setting"), None, floor=floor),
                    "server": "ollama"}
        origin = _origin(fit.origin or provider_urls(_router())[server])
        seen = _facts.get((server, _named(server, model), fit.num_ctx))
        facts = seen[1] if seen and time.monotonic() - seen[0] < _FACTS_SECONDS else None
        if facts is not None and facts.origin != origin:
            facts = None
        record = _record_for(server, model, origin)
        if record is not None and fit.num_ctx is not None and facts is None:
            record = None                            # measured with a window this write replaces
        if facts is None and record is None:
            continue
        return {**assess(facts, record, floor=floor), "server": server}
    return None


def refusal_text(model: str, verdict: dict) -> str:
    return f"{model} is not safe to choose: {verdict['reason']}. {verdict['remedy']}."


async def refusal(server: str, model: str, *, router: Any = None) -> dict | None:
    """The unsafe verdict on *model* at *server* now, or None when it may be chosen."""
    choice = SimpleNamespace(model=model, fit=LocalFit(server=server))
    await prepare([choice], router=router)
    verdict = judge(model, choice.fit)
    return verdict if verdict and verdict["verdict"] == "unsafe" else None


# ── the measurement ──────────────────────────────────────────────────────────────

_WORDS = ("amber", "basalt", "cobalt", "dahlia", "ember", "fennel", "garnet", "hazel", "indigo", "juniper", "kelp",
          "linden", "marble", "nickel", "onyx", "poplar", "quartz", "russet", "saffron", "tundra", "umber", "walnut")
#: Eight plain lines, repeated: each round is the same number of tokens for a given model.
_FILLER = ("The harbour was quiet in the early morning.\n"
           "Two boats came in with a small catch.\n"
           "A baker opened the shutters of his shop.\n"
           "The clock on the square showed seven.\n"
           "Some children walked slowly to school.\n"
           "Rain was expected later in the day.\n"
           "The ferry left with only a few people.\n"
           "Nobody was in a hurry at that hour.\n")
_SPEED_TOKENS = 128
_CALIBRATION_ROUNDS = 12
_COUNT_SLACK = 0.05


def _answer_tokens(size: int) -> int:
    """Room for a model that thinks before it answers, in a window of *size* tokens."""
    return max(256, min(1024, size // 16))


class MeasurementRefused(RuntimeError):
    """This model cannot be measured now; ``code`` says why."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code = code


@dataclass(frozen=True)
class _Answer:
    text: str = ""
    read: int | None = None             # prompt tokens, as the server counted them
    wrote: int | None = None
    seconds: float = 0.0                # Nerva's own clock around the request
    read_seconds: float | None = None   # the server's own clocks, where it reports them
    write_seconds: float | None = None
    load_seconds: float | None = None
    refused: bool = False               # the server said the prompt is too long
    only_thought: bool = False          # nothing but thinking came back


def _seconds(value: Any) -> float | None:
    return value / 1e9 if type(value) is int and value > 0 else None


async def _ask(client: httpx.AsyncClient, facts: Facts, prompt: str, answer_tokens: int) -> _Answer:
    """One request, shaped as a chat with this server shapes it."""
    started = time.monotonic()
    if facts.server == "ollama":
        options: dict[str, Any] = {"num_predict": answer_tokens, "temperature": 0}
        if facts.asked_window:
            options["num_ctx"] = facts.asked_window
        response = await client.post("/api/generate", json={
            "model": facts.model, "prompt": prompt, "stream": False, "options": options})
    else:
        response = await client.post("/v1/chat/completions", json={
            "model": facts.model, "messages": [{"role": "user", "content": prompt}], "stream": False,
            "max_tokens": answer_tokens, "temperature": 0})
    seconds = time.monotonic() - started
    if response.status_code == 400 and "context" in response.text[:4000].lower():
        return _Answer(seconds=seconds, refused=True)
    if response.status_code >= 500 and "memory" in response.text[:4000].lower():
        raise MeasurementRefused("not_enough_memory", f"{SERVER_LABELS[facts.server]} could not load the model: there is "
                                 "not enough free memory for it with this context")
    if response.status_code != 200:
        raise MeasurementRefused("server_error", f"{SERVER_LABELS[facts.server]} answered HTTP {response.status_code}")
    from .base import strip_thinking

    try:
        data = response.json()
        if facts.server == "ollama":
            return _Answer(f"{data.get('response') or ''} {data.get('thinking') or ''}",
                           _number(data.get("prompt_eval_count")), _number(data.get("eval_count")), seconds,
                           _seconds(data.get("prompt_eval_duration")), _seconds(data.get("eval_duration")),
                           _seconds(data.get("load_duration")),
                           only_thought=not strip_thinking(data.get("response") or "").strip())
        said, usage = data["choices"][0].get("message") or {}, data.get("usage") or {}
        return _Answer(f"{said.get('content') or ''} {said.get('reasoning_content') or ''}",
                       _number(usage.get("prompt_tokens")), _number(usage.get("completion_tokens")), seconds,
                       only_thought=not strip_thinking(said.get("content") or "").strip())
    except (ValueError, LookupError, AttributeError, TypeError) as exc:
        raise MeasurementRefused("bad_answer", f"{SERVER_LABELS[facts.server]} sent an answer Nerva cannot read") from exc


def _nonce() -> str:
    # In front of every prompt: a server that keeps the last prompt must read this one from its start.
    return f"Note {secrets.token_hex(4)}.\n"


def _filled(rounds: int) -> tuple[str, tuple[str, str]]:
    """A prompt of *rounds* rounds of filler with one word near its start and one in its middle."""
    first, second = secrets.SystemRandom().sample(_WORDS, 2)
    half = rounds // 2
    return (f"{_nonce()}Remember two words while you read the notes below.\n{_FILLER}"
            f"The first word is {first}.\n{_FILLER * max(0, half - 1)}The second word is {second}.\n"
            f"{_FILLER * (rounds - half)}The notes end here. Answer with the first word and the second word, "
            "and nothing else."), (first, second)


async def _try_size(client, facts, size: int, per_round: float, fixed: float) -> tuple[str, _Answer]:
    """Fill *size* tokens, answer included: ``worked``, ``cut``, ``refused``, ``lost``, or
    ``unanswered`` when it was still thinking at the end of its answer."""
    room = size - _answer_tokens(size) - fixed - size * 0.01
    rounds = max(2, int(room / per_round))
    prompt, words = _filled(rounds)
    answer = await _ask(client, facts, prompt, _answer_tokens(size))
    if answer.refused:
        return "refused", answer
    sent = fixed + rounds * per_round
    if answer.read is not None and answer.read < sent * (1 - _COUNT_SLACK) - 32:
        return "cut", answer
    said = answer.text.lower()
    if all(word in said for word in words):
        return "worked", answer
    return ("unanswered" if answer.only_thought and (answer.wrote or 0) >= _answer_tokens(size) else "lost"), answer


async def _memory(client, facts: Facts) -> dict:
    """What the loaded model takes. Only Ollama reports it."""
    out: dict[str, Any] = {"file_bytes": facts.size_bytes, "used_bytes": None, "gpu_bytes": None}
    if facts.server == "ollama":
        try:
            rows = (await client.get("/api/ps")).json().get("models") or []
            row = next(r for r in rows if tagged(r.get("name") or r.get("model") or "") == tagged(facts.model))
            used, on_card = _number(row.get("size")), row.get("size_vram")
            out["used_bytes"] = used
            out["gpu_bytes"] = on_card if type(on_card) is int and 0 <= on_card <= (used or 0) else None
            out["window"] = _number(row.get("context_length"))
        except (httpx.HTTPError, ValueError, StopIteration, AttributeError, TypeError):
            logger.debug("the server did not report its loaded models", exc_info=True)
    return out


def _rate(tokens: int | None, seconds: float | None, least: int) -> float | None:
    return round(tokens / seconds, 1) if tokens and seconds and tokens >= least else None


def _speed(short: _Answer, long: _Answer) -> dict:
    """Tokens a second, from the server's own clocks when it has them."""
    own = bool(short.write_seconds and long.read_seconds)
    return {"writes": _rate(short.wrote, short.write_seconds if own else short.seconds, 8),
            "reads": _rate(long.read, long.read_seconds if own else long.seconds, 64),
            "clock": "server" if own else "nerva", "load_seconds": round(short.load_seconds or 0, 1) or None}


async def _measure(facts: Facts, floor: int, say, router: Any = None) -> dict:
    # A quick reply comes first: it loads the model, so the server can say what it takes.
    async with _client(facts.server, facts.url, CONTEXT_LIMIT_SECONDS) as client:
        say("speed")
        question = "Describe this morning in about one hundred words."
        async with asyncio.timeout(SPEED_LIMIT_SECONDS):
            short = await _ask(client, facts, _nonce() + _FILLER + question, _SPEED_TOKENS)
            memory = await _memory(client, facts)
            longer = await _ask(client, facts, _nonce() + _FILLER * (_CALIBRATION_ROUNDS + 1) + question, 1)
        per_round = ((longer.read or 0) - (short.read or 0)) / _CALIBRATION_ROUNDS
        if not short.read or not longer.read or not 20 <= per_round <= 1000:
            raise MeasurementRefused("not_counted", f"{SERVER_LABELS[facts.server]} did not say how many tokens it read, "
                                     "or the model has almost no context, so a dropped part could not be noticed")
        reported = facts.window or memory.pop("window", None)
        if not reported:                    # LM Studio names the window once the model is loaded: now
            loaded = await read_facts(facts.server, facts.model, router=router, force_refresh=True)
            reported = loaded.window if loaded else None
        if reported and facts.max_window:
            reported = min(reported, facts.max_window)
        # One round, the two words, the question and what the model's own template adds.
        fill = _Fill(client, facts, per_round, short.read - per_round + 60, say)
        try:
            async with asyncio.timeout(CONTEXT_LIMIT_SECONDS):
                await fill.run(reported, floor)
        except TimeoutError:
            fill.result = "unfinished"
        memory.update({key: value for key, value in (await _memory(client, facts)).items() if value is not None})
    memory.pop("window", None)
    return {"context": {"reported": reported, "measured": fill.measured, "tried": fill.tried, "result": fill.result},
            "speed": _speed(short, fill.best or longer), "memory": memory}


class _Fill:
    """The search for the largest prompt that arrives whole."""

    def __init__(self, client, facts: Facts, per_round: float, fixed: float, say) -> None:
        self.client, self.facts, self.per_round, self.fixed, self.say = client, facts, per_round, fixed, say
        self.measured = self.tried = self.cut_at = 0
        self.result = "worked"
        self.best: _Answer | None = None

    async def fits(self, size: int) -> bool:
        self.say("context", size)
        self.tried = size
        self.result, answer = await _try_size(self.client, self.facts, size, self.per_round, self.fixed)
        if self.result == "cut":
            self.cut_at = answer.read or 0
        elif self.result == "worked":
            self.measured = size
            self.best = answer if answer.read else self.best
        return self.result == "worked"

    async def run(self, reported: int | None, floor: int) -> None:
        first = min(reported or floor, floor)
        if await self.fits(first) and (not reported or reported <= first or await self.fits(reported)):
            return
        failed, size = (self.result, self.tried), self.tried
        # What does work: the size the server cut the prompt to, else half as much each time.
        for _ in range(5):
            size = self.cut_at if self.measured < self.cut_at < size else size // 2
            if size <= max(self.measured, TASK_FLOOR // 2) or await self.fits(size):
                break
        self.result, self.tried = failed


async def measure(server: str, model: str, *, router: Any = None, say=lambda *_: None) -> dict:
    """Measure one model and save the record. One at a time: see :class:`Measurer`."""
    await asyncio.to_thread(machine)
    router = _router(router)
    facts = await read_facts(server, model, router=router, force_refresh=True)
    if facts is None:
        raise MeasurementRefused("not_available", f"{SERVER_LABELS[server]} does not list a local model named {model}")
    try:
        found = await _measure(facts, floor_tokens(), say, router)
    except TimeoutError as exc:
        raise MeasurementRefused("out_of_time", f"The first answer took more than {SPEED_LIMIT_SECONDS / 60:.0f} "
                                 "minutes") from exc
    except httpx.HTTPError as exc:
        raise MeasurementRefused("server_unreachable", f"{SERVER_LABELS[server]} stopped answering") from exc
    after = await read_facts(server, model, router=router, force_refresh=True)
    if after is None or _identity(after) != _identity(facts):
        raise MeasurementRefused("changed", "The model or its settings changed during the measurement")
    record = {"server": server, "origin": facts.origin, "model": facts.model, "build": facts.build,
              "asked_window": facts.asked_window, "machine": machine(), "measured_at": time.time(), **found}
    _facts.clear()
    await asyncio.to_thread(_keep_record, record)
    return record


def _identity(facts: Facts) -> Facts:
    return replace(facts, window=None, window_source="")


class Measurer:
    """The one measurement a hub runs at a time, started and stopped by the owner."""

    def __init__(self) -> None:
        self.state: dict | None = None
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, server: str, model: str, router: Any) -> bool:
        """False when one is running already: two at once would measure each other."""
        if self.running:
            return False
        state = {"provider": server, "model": model, "status": "running", "step": "speed", "tokens": None,
                 "started_at": time.time(), "code": "", "detail": ""}
        self.state = state

        def say(step: str, tokens: int | None = None) -> None:
            state.update(step=step, tokens=tokens)

        async def run() -> None:
            try:
                await measure(server, model, router=router, say=say)
                state["status"] = "done"
            except asyncio.CancelledError:
                state.update(status="cancelled")
                raise
            except MeasurementRefused as exc:
                state.update(status="failed", code=exc.code, detail=str(exc))
            except Exception:  # noqa: BLE001 — said to the owner, with the cause in the log
                logger.warning("a local model measurement failed", exc_info=True)
                state.update(status="failed", code="internal", detail="The measurement failed; the hub's log says why")

        self._task = asyncio.create_task(run())
        return True

    async def cancel(self) -> bool:
        if not self.running:
            return False
        self._task.cancel()
        await asyncio.wait({self._task}, timeout=5.0)
        return True


MEASURER = Measurer()


# ── what the owner reads ─────────────────────────────────────────────────────────

def explain(record: dict) -> list[str]:
    """A record in plain sentences: context, memory, speed."""
    context, memory, speed, here = (record[key] for key in ("context", "memory", "speed", "machine"))
    local = on_this_computer(record["origin"])
    lines = [f"Context: {context['measured']:,} tokens filled and read back"
             + (f" of the {context['reported']:,} the server reports." if context.get("reported")
                else ". The server does not report its window.")]
    used, on_card, file = memory.get("used_bytes"), memory.get("gpu_bytes"), memory.get("file_bytes")
    if used:
        text = f"Memory: {_gib(used)} while loaded"
        if file and used > file:
            text += f", of which {_gib(used - file)} is for the context and working space"
        if on_card is not None:
            share = on_card / used
            text += (". All of it is on the graphics card." if share > 0.99
                     else ". None of it is on the graphics card: the processor does the work, which is slower."
                     if on_card == 0 else f". {share:.0%} is on the graphics card; the rest is in ordinary memory, "
                     "which is slower.")
        else:
            text += "."
        lines.append(text)
    elif file:
        text = f"Memory: the file is {_gib(file)}; {SERVER_LABELS[record['server']]} does not say what it takes once loaded."
        card = here.get("gpu_memory_mb")
        if local and card:
            text += (f" The graphics card has {_gib(card * 2**20)}, "
                     + ("less than the file, so part of it runs in ordinary memory, which is slower."
                        if file > card * 2**20 else "enough for the file; the context needs room beside it."))
        lines.append(text)
    else:
        lines.append(f"Memory: {SERVER_LABELS[record['server']]} reports nothing about it.")
    writes, reads = speed.get("writes"), speed.get("reads")
    clock = "timed by the server" if speed.get("clock") == "server" else "timed by Nerva, waiting included"
    if writes:
        lines.append(f"Speed: writes {writes:g} tokens a second ({clock}): an answer of 200 words takes about "
                     f"{max(1, round(270 / writes))} s.")
    else:
        lines.append("Speed: its answer was too short to time.")
    if reads:
        lines.append(f"It reads {reads:,.0f} tokens a second: a prompt of {DEFAULT_FLOOR:,} tokens takes about "
                     f"{max(1, round(DEFAULT_FLOOR / reads))} s before the first word.")
    if not local:
        lines.append("The server runs on another computer, so these figures describe that one.")
    return lines


def public(record: dict, verdict: dict) -> dict:
    return {**verdict, "measured_at": record["measured_at"], "context": record["context"], "speed": record["speed"],
            "memory": record["memory"], "machine": record["machine"], "explanation": explain(record)}


async def annotate(catalog: dict, *, router: Any = None) -> dict:
    """*catalog* with a ``fitness`` on every local model that can chat."""
    from .local_model_inventory import provider_urls

    rows = [row for row in catalog.get("models") or [] if isinstance(row, dict) and row.get("provider") in SERVERS
            and isinstance(row.get("id"), str) and not row.get("cloud") and not row.get("embedding")]
    if not rows:
        return catalog
    await asyncio.to_thread(machine)
    router, floor, chosen, saved = _router(router), floor_tokens(), _saved_num_ctx(), records()
    urls = {server: _origin(url) for server, url in provider_urls(router).items()}
    for row in rows:
        server, origin = row["provider"], urls[row["provider"]]
        record = saved.get(_key(server, origin, row["id"]))
        details = row.get("details") or {}
        window = (chosen if server == "ollama" else 0) or _number(details.get("context_tokens"))
        facts = Facts(server, origin, row["id"], size_bytes=_number(details.get("size_bytes")), window=window,
                      window_source="setting" if server == "ollama" and chosen else "loaded" if window else "not_reported",
                      max_window=_number(details.get("max_context_tokens")))
        if record is not None or row.get("configured"):
            facts = await read_facts(server, row["id"], router=router)     # None: only the record speaks
        verdict = assess(facts, record, floor=floor)
        row["fitness"] = public(record, verdict) if record is not None else verdict
    return catalog
