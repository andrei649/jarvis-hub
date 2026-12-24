"""Which local model answers as Howard, and what the owner is told when it is not his own.

The owner names the model in ``llm.howard_model``. Ollama's own list says whether it is
installed; when it is not, another installed model on this machine answers and the turn
carries a note. Howard is strictly local: a model Ollama runs in its cloud is never his,
and with nothing installed he is refused.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass

import httpx

from agents.core.outbound import client_options

#: The longest name the strict-local wire selector takes (``physical_local.ollama_local_selector``).
MAX_NAME = 113
SETTING = "llm.howard_model"

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*")
_EMBEDDING = re.compile(r"embed|(^|[/_-])(bge|minilm|e5)([-_:.]|$)", re.IGNORECASE)


def tagged(name: str) -> str:
    """*name* as Ollama lists it: with a tag, in one letter case."""
    name = str(name or "").strip().casefold()
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def cloud_name(name: str) -> bool:
    """Whether the tag of *name* says that Ollama's cloud runs it (``:cloud``, ``-cloud``)."""
    return re.search(r"[:-]cloud$", tagged(name)) is not None


def setting_problem(value: str) -> str | None:
    """Why *value* cannot be Howard's model, or None. Empty means the shipped name."""
    name = value.strip()
    if not name:
        return None
    if len(name) > MAX_NAME or "://" in name or _NAME.fullmatch(name) is None:
        return f"expected an Ollama model name of at most {MAX_NAME} characters, as `ollama list` shows it"
    if cloud_name(name):
        return "Howard works only on this machine; choose a model that is not an Ollama cloud model"
    return None


@dataclass(frozen=True)
class Installed:
    """What one read of ``/api/tags`` says: the models on this machine, newest first."""

    names: tuple[str, ...] = ()
    cloud: frozenset[str] = frozenset()
    chat: tuple[str, ...] = ()         # the local ones that can answer a message

    @classmethod
    def from_rows(cls, rows) -> Installed:
        names, cloud, chat = [], set(), []
        for row in rows:
            name = row.get("name") if isinstance(row, dict) else None
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            if row.get("remote_host") or row.get("remote_model") or cloud_name(name):
                cloud.add(tagged(name))
                continue
            names.append(name)
            if not embedding_only(row):
                chat.append(name)
        return cls(tuple(names), frozenset(cloud), tuple(chat))

    def holds(self, name: str) -> bool:
        return any(tagged(name) == tagged(item) for item in self.names)

    def pick(self, preferred: str, allowed) -> str | None:
        """An installed model that can chat: *preferred* when it is one, else the newest."""
        usable = [name for name in self.chat if allowed(name)]
        return next((name for name in usable if tagged(name) == tagged(preferred)), usable[0] if usable else None)


def embedding_only(row: dict) -> bool:
    """Whether an ``/api/tags`` row is a model that turns text into vectors and cannot chat."""
    capabilities = row.get("capabilities")
    if isinstance(capabilities, list) and capabilities:
        return "completion" not in capabilities
    details = row.get("details") if isinstance(row.get("details"), dict) else {}
    return "bert" in str(details.get("family") or "").lower() or bool(_EMBEDDING.search(str(row.get("name") or "")))


async def read_installed(url: str) -> Installed | None:
    """The models Ollama at *url* lists, or None when it could not be asked."""
    from .local_keys import authorize
    from .router import _TRUSTS_NOBODY

    try:
        plain = url.lower().startswith("http://")
        async with httpx.AsyncClient(timeout=3.0, event_hooks={"request": [authorize]}, **client_options(
                verify=_TRUSTS_NOBODY if plain else None, base_url=url)) as client:
            response = await client.get(f"{url.rstrip('/')}/api/tags")
            rows = response.json().get("models") if response.status_code == 200 else None
    except Exception:  # noqa: BLE001 — unknown is an answer here: the caller keeps what it knew
        return None
    return Installed.from_rows(rows) if isinstance(rows, list) else None


async def refresh_for(router, agents) -> None:
    """Read Ollama's list again before a turn Howard takes part in (*agents*), so a model
    installed or removed a moment ago counts for this message."""
    refresh = getattr(router, "refresh_howard_models", None)
    if "howard" in agents and inspect.iscoroutinefunction(refresh):
        await refresh()


def note(wanted: str, why: str, answers: str | None) -> str:
    """The line under a reply: *why* his own model did not write it, and what did."""
    lead = {
        "missing": f"Howard's model {wanted} is not installed in Ollama",
        "cloud": f"Howard's model {wanted} runs in Ollama's cloud, which Howard never uses",
        "offline": f"Ollama was not running when it was last checked, so Howard's model {wanted} could not be used",
    }[why]
    if answers is None:
        return (f"{lead}, and no other local model that can chat is installed. Nothing was sent to a cloud. "
                f"Install a model in Ollama, then choose it for Howard in Settings ({SETTING}).")
    fix = "Start Ollama to use it." if why == "offline" else f"Choose an installed one for Howard in Settings ({SETTING})."
    return f"{lead}. The local model {answers} was used instead. {fix}"
