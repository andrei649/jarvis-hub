#!/usr/bin/env python3
"""How fast one local model answers on this computer's card, as a row for docs/HARDWARE_BENCHMARKS.md.

    python scripts/bench_local_model.py --model qwen2.5:7b                      one model, one row
    python scripts/bench_local_model.py --model NAME --url URL --compare        does a draft model help?
    python scripts/bench_local_model.py --model qwen2.5:7b --overlap            do two requests overlap?

It asks Ollama or LM Studio on this computer the same short question several times, prints the
finished table row and writes a small JSON file to send back. The model must already be there:
nothing is downloaded. The first answer only loads the model and is not counted.

* first token: Ollama streams, so it is this script's clock from sending the question to the first
  text. LM Studio reports the time itself.
* tokens per second: the server's own count and clock while it writes.
* GPU share: Ollama reports it. LM Studio does not: type the layers of its load settings with
  ``--gpu-layers 28/28``. If the card holds less than the model's file, the row says split anyway.

The row and the file name the card, the driver, the system and the model. The name of the user, the
computer and any folder is left out. It needs only Python itself, no installed package.

``--compare`` and ``--overlap`` print JSON (docs/GPU_RUNBOOK.md, H13.3 and H22.4) and write a file only
with ``--json-out``. ``--compare`` also speaks to llama.cpp and vLLM. It asks the load with the draft
model first, then the one without. When both have one address, it waits until you have loaded the
model again and pressed Enter, because a card seldom holds both. Its speed is tokens divided by the
time from sending the question to the end of the answer, by this script's clock for every server.

Exit code: 0 measured, 1 refused or failed (nothing is written), 2 a wrong option, 130 stopped.
"""

from __future__ import annotations

import argparse
import getpass
import http.client
import ipaddress
import json
import math
import platform
import re
import shutil
import socket
import statistics
import subprocess  # nosec B404 - one fixed nvidia-smi question, never a shell
import sys
import threading
import time
from dataclasses import dataclass, field
from os.path import commonprefix
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parent.parent
SCHEMA = "nerva.local_model_bench.v1"
COMPARE_SCHEMA = "nerva.local_model_compare.v1"
OVERLAP_SCHEMA = "nerva.local_model_overlap.v1"
DEFAULT_URLS = ("http://127.0.0.1:11434", "http://127.0.0.1:1234")     # Ollama, LM Studio
PROMPT = "Explain in 200 words how a bicycle stays upright."
ANSWER_TOKENS = 200
MIN_TOKENS = 16                     # fewer say nothing about speed
LIST_SECONDS, ANSWER_SECONDS = 10.0, 600.0
MAX_BYTES = 16 * 1024 * 1024
MAX_LINES = 20_000
#: Two words for the last column, slowest wins: at least this many tokens a second, and at most
#: this many milliseconds to the first token.
VERDICTS = ((15.0, 2_000.0, "comfortable to chat"), (5.0, 10_000.0, "usable, slow"))
TOO_SLOW = "too slow to chat"
CLEAR_RATIO = 1.05                  # a smaller change than 5% is not called faster or slower
#: Two answers count as written together when they share this part of the shorter one's writing time.
#: One thread reads each of them, so a few milliseconds in common prove nothing.
SHARED = 0.1
#: llama.cpp keeps the input table (a few percent of the file) off the card even when every layer
#: is on it, so a card that holds nearly the whole file proves no split.
WHOLE_FILE = 0.95
TYPED = "typed by the tester"
#: The folders of a path, up to the last name in it: C:\a b\, /a/b/, ~/a/, \\host\share\, file:///a/.
#: A web address such as https://host/v2 is no folder.
FOLDERS = re.compile(r"""(?:(?<![A-Za-z0-9])[A-Za-z]:|~|\.{1,2}|(?<=[\s'"(\[<=,])|(?<=:)(?!//)|(?<=file://)|^)[\\/]+(?:[^\\/:*?"<>|]+[\\/]+)*""")

_clock = time.perf_counter


class BenchRefused(RuntimeError):
    """Why there is no measurement, in words for the tester."""


# What may be written down

def _private_words() -> list[str]:
    words = set()
    for ask in (getpass.getuser, socket.gethostname, lambda: Path.home().name):
        try:
            words.add(ask())
        except (OSError, KeyError, ImportError, RuntimeError):  # this system has no such name
            continue
    words |= {word.split(".")[0] for word in words}
    return sorted((word for word in words if len(word) > 1), key=len, reverse=True)


def _clean(text: object, limit: int = 120) -> str:
    """*text* from a server or the tester as one plain line, without the names of this computer."""
    said = re.sub(r"[^\x20-\x7e]+", " ", str(text or "")[:2000]).strip()
    said = re.sub(r"\S*\\", "", FOLDERS.sub("", said))
    for word in _private_words():
        said = re.sub(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", "[removed]", said, flags=re.I)
    return said[:limit].strip()


def _cell(text: str) -> str:
    return text.replace("`", "'").replace("|", r"\|")


# The connection: this computer, one address, no proxy and no redirect

def _local_address(url: str) -> tuple[str, int]:
    """The host and port of *url*, or a refusal. ``localhost`` is dialled as 127.0.0.1, so no
    name is ever looked up."""
    refusal = BenchRefused("This script talks to only this computer. Use an address such as "
                           "http://127.0.0.1:11434 (Ollama) or http://127.0.0.1:1234 (LM Studio).")
    try:
        parts = urlsplit(url.strip())
        host, port = parts.hostname or "", parts.port
        if host.lower() == "localhost":
            host = "127.0.0.1"
        if (parts.scheme != "http" or parts.username is not None or parts.path.rstrip("/") not in ("", "/v1")
                or not ipaddress.ip_address(host).is_loopback):
            raise refusal
    except ValueError:
        raise refusal from None
    return host, port or 80


def _number(value: object) -> float | None:
    """A positive finite number, or None: a server may send anything."""
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def _whole(value: object) -> int | None:
    return value if type(value) is int and 0 < value < 2**53 else None


def _rows(body: object, key: str) -> list[dict] | None:
    rows = body.get(key) if isinstance(body, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else None


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


class _Server:
    """What both servers share. A new connection for each request, always to the checked address."""

    label = ""

    def __init__(self, address: tuple[str, int]) -> None:
        self.address = address
        self.keep_alive: dict = {"keep_alive": "5m"}        # Ollama only
        self.rows: list[dict] = []
        self.last: dict = {}                # the last whole reply, where a server describes itself in it

    def _request(self, method: str, path: str, body: dict | None, seconds: float):
        # http.client follows no redirect and reads no proxy setting.
        link = http.client.HTTPConnection(*self.address, timeout=seconds)
        data = None if body is None else json.dumps(body).encode()
        link.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
        return link, link.getresponse()

    def get(self, path: str) -> tuple[int, object]:
        """Status and body of a list, or ``(0, None)`` when nothing answers."""
        try:
            link, reply = self._request("GET", path, None, LIST_SECONDS)
            try:
                return reply.status, self._json(reply.read(MAX_BYTES))
            finally:
                link.close()
        except (OSError, http.client.HTTPException):
            return 0, None

    @staticmethod
    def _json(data: bytes) -> object:
        try:
            return json.loads(data)
        except (ValueError, RecursionError):
            return None

    def post(self, path: str, body: dict, read):
        """``read(reply)`` for a good answer; the server's own reason for a bad one."""
        try:
            link, reply = self._request("POST", path, body, ANSWER_SECONDS)
            try:
                if reply.status != 200:
                    raise BenchRefused(f"{self.label} answered HTTP {reply.status}"
                                       + self._reason(self._json(reply.read(MAX_BYTES))))
                return read(reply)
            finally:
                link.close()
        except TimeoutError:
            raise BenchRefused(f"{self.label} sent nothing for {ANSWER_SECONDS:.0f} seconds.") from None
        except (OSError, http.client.HTTPException):
            raise BenchRefused(f"{self.label} stopped before the answer was complete.") from None

    @staticmethod
    def _reason(body: object) -> str:
        error = _dict(body).get("error")
        said = _dict(error).get("message") or error
        return f": {_clean(said, 300)}" if isinstance(said, str) and said else "."

    @staticmethod
    def _refuse_key(status: int) -> None:
        # Which server it is cannot be said yet: llama-server refuses LM Studio's address like this too.
        if status in (401, 403):
            raise BenchRefused("The model server asks for an API key. Turn off its authentication for this measurement.")

    def names(self) -> list[str]:
        return [str(row[self.key]) for row in self.rows if row.get(self.key)]

    def find(self, model: str) -> dict | None:
        return next((row for row in self.rows if self.same(str(row.get(self.key) or ""), model)), None)


@dataclass(frozen=True)
class Sample:
    """One answer: milliseconds to the first token, tokens written, tokens per second."""

    first_token_ms: float
    tokens: int
    tokens_per_second: float
    text: tuple[str, str] = ("", "")            # thoughts, answer
    started: float = 0.0                        # this script's clock
    ended: float = 0.0
    drafted: tuple[int, int] | None = None      # tokens a draft model proposed and how many were kept

    @property
    def first(self) -> float:
        return self.started + self.first_token_ms / 1000

    @property
    def whole_rate(self) -> float:
        """Tokens per second from sending the question to the end of the answer."""
        if self.ended <= self.started:
            raise BenchRefused("The answer came back in no time, so its speed cannot be compared.")
        return self.tokens / (self.ended - self.started)


def _chat_text(body: dict) -> tuple[str, str]:
    """Thoughts and answer of a chat reply."""
    message = _dict(next(iter(_rows(body, "choices") or []), {}).get("message"))
    thought = message.get("reasoning_content") or message.get("reasoning")
    answer = message.get("content")
    return thought if isinstance(thought, str) else "", answer if isinstance(answer, str) else ""


def _drafted(proposed: object, accepted: object) -> tuple[int, int] | None:
    count = _whole(proposed)
    return (count, _whole(accepted) or 0) if count else None


def _sample(label: str, first_token_ms: float | None, tokens: int | None, rate: float | None, **more) -> Sample:
    if first_token_ms is None or tokens is None or rate is None:
        raise BenchRefused(f"{label} did not report how many tokens it wrote and how long it took. Update it and repeat.")
    if tokens < MIN_TOKENS:
        raise BenchRefused(f"The answer was too short to time ({tokens} tokens, at least {MIN_TOKENS} are needed). "
                           "Is this a chat model?")
    return Sample(first_token_ms, tokens, rate, **more)


@dataclass
class Seen:
    """What the server says about the loaded model once it has answered."""

    quantization: str = ""
    context_length: int | None = None
    other_models_loaded: int = 0
    gpu_percent: int | None = None
    file_bytes: int | None = None
    about: dict = field(default_factory=dict)


class Ollama(_Server):
    label, key = "Ollama", "name"

    def reachable(self) -> bool:
        body = self.get("/api/tags")[1]
        # llama-server answered this address too, with its own list next to it, but nothing else of Ollama.
        rows = None if _rows(body, "data") is not None else _rows(body, "models")
        self.rows = rows or []
        return rows is not None

    @staticmethod
    def _tagged(name: str) -> str:
        name = name.strip().lower()
        return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"

    def same(self, name: str, model: str) -> bool:
        return self._tagged(name) == self._tagged(model)

    @staticmethod
    def _refuse_remote(row: dict) -> None:
        name = str(row.get("name") or "")
        if row.get("remote_host") or row.get("remote_model") or re.search(r"[:-]cloud$", name.lower()):
            raise BenchRefused("Ollama runs this model in its cloud, not on this computer, so its speed says nothing "
                               "about this card. Choose a model that is stored here.")

    def check(self, row: dict) -> None:
        self._refuse_remote(row)

    def ask(self, row: dict) -> Sample:
        started = _clock()
        return self.post("/api/generate", {
            "model": row["name"], "prompt": PROMPT, "stream": True, **self.keep_alive,
            "options": {"temperature": 0, "seed": 1, "num_predict": ANSWER_TOKENS},
        }, lambda reply: self._read(reply, started))

    def _read(self, reply, started: float) -> Sample:
        first, thought, answer = None, [], []
        for _ in range(MAX_LINES):
            line = reply.readline(MAX_BYTES)
            if not line:
                break
            if not line.strip():
                continue
            part = self._json(line)
            if not isinstance(part, dict):
                raise BenchRefused("Ollama sent an answer this script cannot read.")
            if part.get("error"):
                raise BenchRefused("Ollama failed" + self._reason(part))
            self._refuse_remote(part)
            if first is None and (part.get("response") or part.get("thinking")):
                first = _clock()
            for said, texts in ((part.get("thinking"), thought), (part.get("response"), answer)):
                if isinstance(said, str):
                    texts.append(said)
            if part.get("done"):
                if first is None:
                    raise BenchRefused("The model sent no text, so there is no first token to time.")
                tokens, spent = _whole(part.get("eval_count")), _whole(part.get("eval_duration"))
                return _sample(self.label, (first - started) * 1000, tokens,
                               tokens / spent * 1e9 if tokens and spent else None,
                               text=("".join(thought), "".join(answer)), started=started, ended=_clock())
        raise BenchRefused("Ollama stopped before the answer was complete.")

    def seen(self, row: dict) -> Seen:
        loaded = _rows(self.get("/api/ps")[1], "models") or []
        mine = next((item for item in loaded if self.same(str(item.get("name") or item.get("model") or ""), row["name"])), {})
        size, on_card = _whole(mine.get("size")), mine.get("size_vram")
        percent = None
        if size and type(on_card) is int and 0 <= on_card <= size:
            percent = _percent(on_card / size)
        labels = _dict(row.get("details")) or _dict(mine.get("details"))
        version = _dict(self.get("/api/version")[1]).get("version")
        return Seen(_clean(labels.get("quantization_level")), _whole(mine.get("context_length")),
                    len(loaded) - bool(mine), percent, about={"version": _clean(version) or None})

    def missing(self, model: str) -> str:
        return f"Install it first with: ollama pull {_clean(model)}"


class LMStudio(_Server):
    label, key = "LM Studio", "id"

    def reachable(self) -> bool:
        status, body = self.get("/api/v0/models")
        self._refuse_key(status)
        rows = _rows(body, "data")
        self.rows = [row for row in rows or [] if row.get("type") in (None, "llm", "vlm")]
        return rows is not None

    def same(self, name: str, model: str) -> bool:
        return name.strip().lower() == model.strip().lower()

    def check(self, row: dict) -> None:
        _say("If LM Link is on in LM Studio, turn it off first: it can run the model on another computer.")

    def ask(self, row: dict) -> Sample:
        started = _clock()
        return self.post("/api/v0/chat/completions", {
            "model": row["id"], "messages": [{"role": "user", "content": PROMPT}], "stream": False,
            "temperature": 0, "seed": 1, "max_tokens": ANSWER_TOKENS,
        }, lambda reply: self._read(reply, row["id"], started))

    def _read(self, reply, model: str, started: float) -> Sample:
        body = self._json(reply.read(MAX_BYTES))
        if not isinstance(body, dict) or body.get("error"):
            raise BenchRefused("LM Studio failed" + self._reason(body))
        # An unknown name can be answered by whichever model is loaded.
        answered = str(body.get("model") or "")
        if not re.fullmatch(re.escape(model) + r"([:@].*)?", answered, re.I):
            raise BenchRefused(f"Another model answered ({_clean(answered) or 'no name given'}). Load the one you want to measure.")
        self.last = body
        ended = _clock()
        stats, usage = _dict(body.get("stats")), _dict(body.get("usage"))
        first = _number(stats.get("time_to_first_token"))
        return _sample(self.label, first and first * 1000, _whole(usage.get("completion_tokens")),
                       _number(stats.get("tokens_per_second")), text=_chat_text(body), started=started, ended=ended,
                       drafted=_drafted(stats.get("total_draft_tokens_count"), stats.get("accepted_draft_tokens_count")))

    def seen(self, row: dict) -> Seen:
        loaded = [item for item in _rows(self.get("/api/v0/models")[1], "data") or [] if item.get("state") == "loaded"]
        mine = next((item for item in loaded if item.get("id") == row["id"]), {})
        info, runtime = _dict(self.last.get("model_info")), _dict(self.last.get("runtime"))
        size = next((_whole(item.get("size_bytes")) for item in _rows(self.get("/api/v1/models")[1], "models") or []
                     if self._holds(item, row["id"])), None)
        return Seen(_clean(row.get("quantization") or info.get("quant")),
                    _whole(mine.get("loaded_context_length")) or _whole(info.get("context_length")),
                    len(loaded) - bool(mine), file_bytes=size,
                    about={"runtime": _clean(f"{runtime.get('name') or ''} {runtime.get('version') or ''}") or None})

    @staticmethod
    def _holds(item: dict, model: str) -> bool:
        return model in (item.get("key"), *(row.get("id") for row in _rows(item, "loaded_instances") or []))

    def missing(self, model: str) -> str:
        return "Download it in LM Studio first."


class ModelServer(_Server):
    """llama.cpp's llama-server or vLLM, only for ``--compare``."""

    label, key = "llama.cpp or vLLM", "id"
    owners = {"llamacpp": "llama.cpp", "vllm": "vLLM"}

    def reachable(self) -> bool:
        status, body = self.get("/v1/models")
        self._refuse_key(status)
        self.rows = _rows(body, "data") or []
        if not self.rows:
            return False
        owners = {str(row.get("owned_by") or "").lower() for row in self.rows}
        # A gateway answers here as well, and could send the question to another computer.
        if len(owners) != 1 or not owners <= set(self.owners):
            raise BenchRefused("The server at this address does not say that it is llama.cpp or vLLM, so it gets no question.")
        self.label = self.owners[owners.pop()]
        return True

    def same(self, name: str, model: str) -> bool:
        return name.strip().lower() == model.strip().lower()

    def check(self, row: dict) -> None:
        return

    def ask(self, row: dict) -> Sample:
        started = _clock()
        return self.post("/v1/chat/completions", {
            "model": row["id"], "messages": [{"role": "user", "content": PROMPT}], "stream": False,
            "temperature": 0, "seed": 1, "max_tokens": ANSWER_TOKENS,
        }, lambda reply: self._read(reply, started))

    def _read(self, reply, started: float) -> Sample:
        body = self._json(reply.read(MAX_BYTES))
        if not isinstance(body, dict) or body.get("error"):
            raise BenchRefused(f"{self.label} failed" + self._reason(body))
        seconds, timings = _clock() - started, _dict(body.get("timings"))
        tokens = _whole(_dict(body.get("usage")).get("completion_tokens"))
        # The answer comes in one piece: the first token is not timed, and vLLM reports no rate of its own.
        return _sample(self.label, seconds * 1000, tokens, tokens / seconds if tokens and seconds > 0 else None,
                       text=_chat_text(body), started=started, ended=started + seconds,
                       drafted=_drafted(timings.get("draft_n"), timings.get("draft_n_accepted")))

    def seen(self, row: dict) -> Seen:
        about = _dict(row.get("meta"))
        return Seen(_clean(about.get("ftype")), _whole(about.get("n_ctx")) or _whole(row.get("max_model_len")),
                    file_bytes=_whole(about.get("size")))

    def missing(self, model: str) -> str:
        return "Start the server with it first."


KINDS = (Ollama, LMStudio)
COMPARED = (*KINDS, ModelServer)


def _find(model: str, addresses: list[tuple[str, int]], kinds: tuple[type[_Server], ...] = KINDS) -> tuple[_Server, dict]:
    """The server on this computer that has *model*, and its row there."""
    running = [server for address in addresses
               if (server := next((s for s in (kind(address) for kind in kinds) if s.reachable()), None))]
    if not running:
        start = {(Ollama,): "Ollama", KINDS: "Ollama or LM Studio (with its local server on)"}.get(
            kinds, "LM Studio's local server, llama.cpp, vLLM or Ollama")
        raise BenchRefused(f"No model server answers on this computer. Start {start} "
                           "and repeat, or give its address with --url.")
    for server in running:
        row = server.find(model)
        if row is not None:
            server.check(row)
            return server, row
    here = "; ".join(f"{server.label}: {', '.join(map(_clean, server.names()[:20])) or 'none'}" for server in running)
    raise BenchRefused(f"{_clean(model)} is not on this computer, and this script downloads nothing. "
                       f"{running[0].missing(model)}\nModels here: {here}")


# The card

def _nvidia_smi() -> str:
    """Name, memory (MiB), memory in use (MiB) and driver of each NVIDIA card, one a line, or ""."""
    program = shutil.which("nvidia-smi")
    if program is None:
        return ""
    try:
        done = subprocess.run(  # nosec B603 - fixed arguments, no shell
            [program, "--query-gpu=name,memory.total,memory.used,driver_version", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _other_card() -> list[dict]:
    """The Apple or AMD card that Nerva's own probe finds."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    try:
        from agents.core import hardware

        found = hardware.detect_gpu()
    except Exception:  # noqa: BLE001 - no card is reported, and the tester is told how to name it
        return []
    if not found.get("measured"):
        return []
    unified = found.get("unified_memory_total_mb")
    return [{"name": _clean(found.get("name")), "vram_mb": unified or found.get("vram_total_mb"), "driver": None,
             **({"unified_memory": True} if unified else {})}]


def _cards(args: argparse.Namespace) -> tuple[list[dict], int | None]:
    """The cards, and the bytes in use on all of them when the driver says."""
    cards, used = [], []
    for line in _nvidia_smi().splitlines():
        parts = [part.strip() for part in line.rsplit(",", 3)]
        if len(parts) == 4 and parts[0]:
            total, busy = (int(part) if part.isdigit() else None for part in parts[1:3])
            cards.append({"name": _clean(parts[0]), "vram_mb": total, "driver": _clean(parts[3]) or None})
            used.append(busy)
    if cards:
        return cards, None if None in used else sum(used) * 1024 * 1024
    cards = _other_card()
    if not cards and args.card:
        cards = [{"name": _clean(args.card), "vram_mb": args.vram_gb * 1024, "driver": None, "source": TYPED}]
    return cards, None


def _percent(share: float) -> int:
    """Whole percent; a split never rounds to all or nothing."""
    return 0 if share <= 0 else 100 if share >= 1 else min(99, max(1, round(share * 100)))


def _gpu(server: _Server, seen: Seen, layers: tuple[int, int] | None, used: int | None) -> dict:
    """How much of the model ran on the GPU, and who says so."""
    percent, source, at_most = seen.gpu_percent, server.label, False
    if percent is None and layers:
        percent, source = _percent(layers[0] / layers[1]), TYPED
    if seen.gpu_percent is None and seen.file_bytes and used is not None and used < seen.file_bytes * WHOLE_FILE:
        held = _percent(used / seen.file_bytes)
        if percent is None or held < percent:
            percent, source, at_most = held, "memory in use on the card against the size of the model file", True
    label = {None: "not reported", 0: "all on the CPU", 100: "all on the GPU"}.get(percent, "split")
    return {"label": label, "percent": percent, "at_most": at_most, "source": source if percent is not None else None}


# The result

def _system() -> str:
    # Linux and macOS only by name: a kernel release can carry a name somebody gave it.
    return f"Windows {platform.release()}" if platform.system() == "Windows" else platform.system()


def _stats(samples: list[Sample]) -> tuple[dict, dict]:
    first = sorted(sample.first_token_ms for sample in samples)
    rate = [sample.tokens_per_second for sample in samples]
    return ({"p50": round(statistics.median(first), 1), "p95": round(first[math.ceil(0.95 * len(first)) - 1], 1)},
            {"p50": round(statistics.median(rate), 1), "min": round(min(rate), 1), "max": round(max(rate), 1)})


def _tier(record: dict) -> str:
    cards = record["cards"]
    if record["gpu"]["percent"] == 0:
        return f"**CPU-only** ({record['system']}, {platform.machine() or 'unknown processor'})"
    if not cards:
        return "**card not detected**"
    sizes = [card["vram_mb"] for card in cards]
    size = " + ".join(f"{round(mb / 1024)} GB" for mb in sizes) if all(sizes) else "VRAM not reported"
    if cards[0].get("unified_memory"):
        size += " unified memory"
    driver = f"driver {cards[0]['driver']}" if cards[0]["driver"] else "driver not reported"
    return f"**{size}** ({_cell(' + '.join(card['name'] for card in cards))}, {driver})"


def _row(record: dict) -> str:
    def spell(ms: float) -> str:
        return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.2f} s"

    first, rate, gpu = record["first_token_ms"], record["tokens_per_second"], record["gpu"]
    percent = gpu["percent"]
    context, others = record["context_length"], record["other_models_loaded"]
    if percent is None:
        share = "GPU share not reported"
    elif percent in (0, 100):
        share = "100% GPU" if percent else "100% CPU"
    elif gpu["at_most"]:
        share = f"**split: at most {percent}% GPU**"
    else:
        share = f"**split: {percent}% GPU / {100 - percent}% CPU**"
    verdict = next((said for least, most, said in VERDICTS if rate["p50"] >= least and first["p50"] <= most), TOO_SLOW)
    slot = f"{others} other model{'s' * (others > 1)} loaded" if others else "off"
    model = f"`{_cell(record['model'])}` {_cell(record['quantization'] or 'quantisation not reported')}"
    return (f"| {_tier(record)} | {model}, {f'`ctx={context}`' if context else 'context not reported'} "
            f"| **{spell(first['p50'])}** p50 ({spell(first['p95'])} p95) | **{rate['p50']:.1f} tok/s** p50 "
            f"| {slot} | {share}; {verdict} |")


def _addresses(args: argparse.Namespace) -> list[tuple[str, int]]:
    return [_local_address(url) for url in ((args.url,) if args.url is not None else DEFAULT_URLS)]


def measure(args: argparse.Namespace) -> dict:
    server, row = _find(args.model, _addresses(args))
    model = str(row[server.key])
    _say(f"{server.label}: loading {_clean(model)} with one answer that is not counted ...")
    server.ask(row)
    samples = []
    for number in range(1, args.runs + 1):
        samples.append(server.ask(row))
        _say(f"run {number} of {args.runs}: {samples[-1].tokens_per_second:.1f} tok/s")
    seen = server.seen(row)
    cards, used = _cards(args)
    first, rate = _stats(samples)
    record = {
        "schema": SCHEMA, "date": time.strftime("%Y-%m-%d", time.gmtime()), "system": _system(),
        "cards": cards, "server": {"name": server.label, **seen.about}, "model": _clean(model),
        "quantization": seen.quantization or None, "context_length": seen.context_length,
        "first_token_ms": first, "tokens_per_second": rate,
        "gpu": _gpu(server, seen, args.gpu_layers, used), "other_models_loaded": seen.other_models_loaded,
        "prompt": PROMPT, "answer_token_limit": ANSWER_TOKENS,
        "runs": [{"first_token_ms": round(s.first_token_ms, 1), "tokens": s.tokens,
                  "tokens_per_second": round(s.tokens_per_second, 1)} for s in samples],
    }
    record["table_row"] = _row(record)
    if rate["max"] - rate["min"] > 0.1 * rate["p50"]:
        _say("The runs differ by more than 10%. Close other programs that use the card and repeat.")
    if not cards and record["gpu"]["percent"] != 0:
        _say('The card was not detected. Repeat with its name and memory: --card "Radeon RX 7800 XT" --vram-gb 16')
    if record["gpu"]["percent"] is None or record["gpu"]["at_most"] and not args.gpu_layers:
        _say(f"{server.label} does not say how much of the model is on the GPU. Repeat with the layers its load "
             "settings show, for example: --gpu-layers 28/28")
    return record


# With and without a draft model

def _load(server: _Server, row: dict, args: argparse.Namespace, drafted: bool) -> tuple[dict, list[Sample], list[dict]]:
    """What one load answers: its part of the result, its counted answers and the cards."""
    kind = "with" if drafted else "without"
    _say(f"{server.label}: loading {_clean(row[server.key])} ({kind} the draft model) with one answer that is not counted ...")
    first = server.ask(row)
    if first.drafted and not drafted:
        raise BenchRefused("The second load still uses a draft model, so there is nothing to compare. "
                           "Load the model without it and repeat.")
    samples = []
    for number in range(1, args.runs + 1):
        samples.append(server.ask(row))
        if not any(samples[-1].text):
            raise BenchRefused("The model sent no text, so there is nothing to compare.")
        _say(f"run {number} of {args.runs}: {samples[-1].whole_rate:.1f} tok/s")
    if drafted and not any(sample.drafted for sample in samples):
        _say("The server did not report any draft tokens. Not every server does; make sure this load has the draft model.")
    seen, (cards, used) = server.seen(row), _cards(args)
    others = seen.other_models_loaded
    if others:
        _say(f"{others} other model{'s' * (others > 1)} loaded at the same time. If the card does not hold them all, "
             "unload them and repeat.")
    rates = [sample.whole_rate for sample in samples]
    reported = [sample.drafted for sample in samples if sample.drafted]
    return {
        "server": {"name": server.label, **seen.about}, "model": _clean(row[server.key]),
        "quantization": seen.quantization or None, "context_length": seen.context_length,
        "tokens_per_second": {"p50": round(statistics.median(rates), 2), "min": round(min(rates), 2),
                              "max": round(max(rates), 2)},
        "tokens": samples[0].tokens, "characters": sum(map(len, samples[0].text)),
        "same_text_every_time": len({sample.text for sample in samples}) == 1,
        "draft_tokens": {"proposed": sum(one for one, _ in reported), "accepted": sum(kept for _, kept in reported)}
        if reported else None,
        "gpu": _gpu(server, seen, args.gpu_layers, used), "other_models_loaded": others,
    }, samples, cards


def _second_load(args: argparse.Namespace, first: _Server, row: dict, address: tuple[str, int] | None) -> tuple[_Server, dict]:
    """The load without the draft model: at once when it is there next to the first one, else after Enter."""
    name = args.compare or args.model
    # One port is taken for one server, whichever loopback address it is reached at.
    ready = not (first.same(str(row[first.key]), name) and (address is None or address[1] == first.address[1]))
    asked = False
    while True:
        if ready:
            try:
                return _find(name, [address or first.address], COMPARED)
            except BenchRefused as refused:
                if asked:
                    _say(str(refused))
        _say(f"Now unload or stop the load with the draft model, load {_clean(name)} without it, and press Enter.")
        if sys.stdin is None or not sys.stdin.readline():
            raise BenchRefused("Nobody pressed Enter, so there is no second load to compare. Run this in a window where you "
                               "can press it, or give the address of a second server with --compare-url.")
        ready = asked = True


def _verdict(identical: bool, steady: bool, ratio: float, drafted: list[float], plain: list[float]) -> str:
    if not steady:
        return ("no answer: one load wrote different texts for the same question, so a difference between "
                "the two loads says nothing about the draft model")
    if not identical:
        return "do not use it: the text is not the same as without the draft model"
    if ratio >= CLEAR_RATIO and min(drafted) > max(plain):
        return "helps: the same text, and every answer was faster than without the draft model"
    if ratio <= 1 / CLEAR_RATIO and max(drafted) < min(plain):
        return "slower: the same text, and every answer was slower than without the draft model"
    return "no clear difference: the same text, and the speeds are too close or overlap"


def compare(args: argparse.Namespace) -> dict:
    addresses = _addresses(args)
    second = _local_address(args.compare_url) if args.compare_url is not None else None
    server, row = _find(args.model, addresses, COMPARED)
    with_draft, drafted, cards = _load(server, row, args, drafted=True)
    without_draft, plain, _ = _load(*_second_load(args, server, row, second), args, drafted=False)
    texts = {sample.text for sample in drafted + plain}
    a, b = ("\0".join(samples[0].text) for samples in (drafted, plain))
    same = commonprefix([a, b])
    rates = [[sample.whole_rate for sample in samples] for samples in (drafted, plain)]
    ratio = round(statistics.median(rates[0]) / statistics.median(rates[1]), 2)
    steady = with_draft["same_text_every_time"] and without_draft["same_text_every_time"]
    record = {
        "schema": COMPARE_SCHEMA, "date": time.strftime("%Y-%m-%d", time.gmtime()), "system": _system(), "cards": cards,
        "identical": len(texts) == 1, "speed_ratio": ratio, "verdict": _verdict(len(texts) == 1, steady, ratio, *rates),
        "same_characters": len(same) - same.count("\0"), "with_draft": with_draft, "without_draft": without_draft,
        "prompt": PROMPT, "temperature": 0, "answer_token_limit": ANSWER_TOKENS, "runs": args.runs,
    }
    _say(f"{ratio} times the speed without the draft model. {record['verdict']}.")
    return record


# Two requests at once

def _together(server: _Server, row: dict) -> list[Sample]:
    """Two answers asked for at the same moment."""
    results: list[Sample | Exception] = []

    def one() -> None:
        try:
            results.append(server.ask(row))
        except Exception as exc:  # noqa: BLE001 - raised again below, in the thread that can report it
            results.append(exc)

    threads = [threading.Thread(target=one, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        while thread.is_alive():
            thread.join(0.2)                # a join without a limit holds back Ctrl+C on Windows
    for result in results:
        if isinstance(result, Exception):
            raise result
    return results


def _overlapped(pair: list[Sample]) -> bool:
    common = min(one.ended for one in pair) - max(one.first for one in pair)
    return common > SHARED * min(one.ended - one.first for one in pair)


def overlap(args: argparse.Namespace) -> dict:
    server, row = _find(args.model, _addresses(args), (Ollama,))
    server.keep_alive = {}                  # the runbook's OLLAMA_KEEP_ALIVE must stay in force
    model = _clean(row[server.key])
    _say(f"Ollama: loading {model} with one answer that is not counted ...")
    server.ask(row)
    rounds = []
    for number in range(1, args.runs + 1):
        alone, pair = server.ask(row), _together(server, row)
        one = alone.ended - alone.started
        two = max(each.ended for each in pair) - min(each.started for each in pair)
        rounds.append({"one_request_seconds": one, "two_requests_seconds": two, "overlap": _overlapped(pair)})
        _say(f"round {number} of {args.runs}: one request {one:.1f} s, two together {two:.1f} s")
    seen, (cards, used) = server.seen(row), _cards(args)
    one, two = (statistics.median(each[key] for each in rounds) for key in ("one_request_seconds", "two_requests_seconds"))
    if one <= 0:
        raise BenchRefused("The answer came back in no time, so there is nothing to compare.")
    together = sum(each["overlap"] for each in rounds)
    if together < len(rounds):
        _say(f"Two requests were written at the same time in {together} of {len(rounds)} rounds. Set OLLAMA_NUM_PARALLEL to 2, "
             "quit Ollama, start it again and repeat. The first lines of Ollama's log show the value it started with.")
    return {
        "schema": OVERLAP_SCHEMA, "date": time.strftime("%Y-%m-%d", time.gmtime()), "system": _system(), "cards": cards,
        "server": {"name": server.label, **seen.about}, "model": model, "quantization": seen.quantization or None,
        "context_length": seen.context_length, "gpu": _gpu(server, seen, None, used),
        "other_models_loaded": seen.other_models_loaded, "overlap": together == len(rounds),
        "one_request_seconds": round(one, 2), "two_requests_seconds": round(two, 2), "time_ratio": round(two / one, 2),
        "rounds": [{key: round(value, 2) if type(value) is float else value for key, value in each.items()}
                   for each in rounds],
        "prompt": PROMPT, "answer_token_limit": ANSWER_TOKENS,
    }


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _write(record: dict, target: Path | None) -> str:
    """Write the file and return its name. Without *target* an earlier result is kept."""
    text = json.dumps(record, indent=1) + "\n"
    if target is not None:
        target.write_text(text, encoding="utf-8", newline="")
        return target.name
    stem = "nerva-bench-" + (re.sub(r"[^A-Za-z0-9.]+", "-", record["model"]).strip("-.") or "model")
    for number in range(1, 1000):
        name = f"{stem}.json" if number == 1 else f"{stem}-{number}.json"
        try:
            with open(name, "x", encoding="utf-8", newline="") as out:
                out.write(text)
            return name
        except FileExistsError:
            continue
    raise OSError("this folder already has 999 results of this model")


def _runs(text: str) -> int:
    value = int(text)
    if not 3 <= value <= 100:
        raise argparse.ArgumentTypeError("must be between 3 and 100")
    return value


def _gigabytes(text: str) -> int:
    value = int(text)
    if not 1 <= value <= 1024:
        raise argparse.ArgumentTypeError("must be between 1 and 1024")
    return value


def _layers(text: str) -> tuple[int, int]:
    found = re.fullmatch(r"(\d{1,4})/(\d{1,4})", text.strip())
    if not found or not 0 < int(found[2]) >= int(found[1]):
        raise argparse.ArgumentTypeError("write the layers on the GPU and all layers, for example 20/28")
    return int(found[1]), int(found[2])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure one local model on this computer and print its row for docs/HARDWARE_BENCHMARKS.md, "
                    "or answer one question about it as JSON: does a draft model help (--compare), do two requests "
                    "overlap (--overlap).",
        epilog="Talks only to a model server on this computer. Downloads nothing.")
    parser.add_argument("--model", required=True, help="the model as `ollama list` or LM Studio names it")
    parser.add_argument("--url", help="where the server is on this computer, if not on its usual port")
    parser.add_argument("--runs", type=_runs, help="counted answers (default 10; 3 for each load with --compare, "
                        "and 3 rounds with --overlap)")
    parser.add_argument("--json-out", type=Path, help="write the JSON here (default: a new file in this folder; none with "
                        "--compare and --overlap, which print it)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compare", nargs="?", const="", metavar="NAME",
                      help="compare --model, loaded with a draft model, with the same model loaded without one (NAME if that "
                      "load has another name)")
    mode.add_argument("--overlap", action="store_true", help="Ollama only: ask two questions at once and see if one waits")
    parser.add_argument("--compare-url", help="where the load without the draft model is, if both run at the same time")
    parser.add_argument("--gpu-layers", type=_layers, metavar="N/ALL",
                        help="LM Studio only: the layers on the GPU, as its load settings show them")
    parser.add_argument("--card", help="the card's name, used only when it is not detected (with --vram-gb)")
    parser.add_argument("--vram-gb", type=_gigabytes, help="the card's memory, used only when it is not detected")
    args = parser.parse_args(argv)
    if bool(args.card) != bool(args.vram_gb):
        parser.error("--card and --vram-gb go together")
    if args.compare_url is not None and args.compare is None:
        parser.error("--compare-url needs --compare")
    question = compare if args.compare is not None else overlap if args.overlap else None
    args.runs = args.runs or (3 if question else 10)
    try:
        if args.json_out is not None and (args.json_out.is_dir() or not args.json_out.parent.is_dir()):
            raise BenchRefused("--json-out must be a file in a folder that exists.")
        record = (question or measure)(args)
    except BenchRefused as refused:
        _say(str(refused))
        return 1
    except KeyboardInterrupt:
        _say("Stopped. Nothing was written.")
        return 130
    if question:
        print(json.dumps(record, indent=1))
        if args.json_out is None:
            return 0
    else:
        print(f"\n{record['table_row']}\n")
    try:
        name = _write(record, args.json_out)
    except OSError as exc:
        _say(f"The file could not be written ({exc.strerror or exc})." + ("" if question else " This is its content:"))
        if not question:
            print(json.dumps(record, indent=1))
        return 1
    if question:
        _say(f"Wrote {name}.")
        return 0
    print(f"Wrote {name}. Send back this file and the row above.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
