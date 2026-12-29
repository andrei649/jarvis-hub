"""token_calibration.py — Nerva's token estimate against the count of the provider, request by request (H048).

Everything that plans with the size of a prompt (the context meter, ``nerva prompt-size``, the
compaction budget) uses an estimate made here. This keeps, for each model, how far off that estimate
was: the same request, estimated just before it left and counted by the server that answered it.

A pair is kept only when the two numbers are of the same thing. Left out are a request with images, one
that carries a provider's own opaque data back, one with a sentence added on the way, an answer of a
committee, and one whose count the provider did not give or gave in part. A count of less than half the
estimate is not used either: a server that cut the request short, or counted only what it had not
cached, looks like that. How many were set aside for it is kept and said.

Numbers, provider and model names only, the newest :data:`KEPT` pairs of a model
(``persistence/write_behind.py``). The figures are for reading: no budget is changed by them.
"""

from __future__ import annotations

import json
import statistics
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from .persistence.write_behind import Document, StoreUnreadable, WriteBehind

KEPT = 50
MAX_MODELS = 64
#: A count below this share of the estimate is not of the whole request.
PARTIAL = 0.5
MAX_SESSIONS = 256
#: How the estimate was made: with a real word list, or from the number of characters.
METHODS = {"vocabulary": "a general word list (cl100k)", "characters": "the number of characters"}


def _key(provider: str, model: str, method: str) -> str:
    return json.dumps([provider, model, method])


def provider_of(backend: Any) -> str:
    """The name of the provider behind *backend*, past the guardrail and routing wrappers."""
    for _ in range(8):
        inner = getattr(backend, "_backend", None)
        if inner is None or inner is backend:
            break
        backend = inner
    name = getattr(getattr(backend, "profile", None), "id", None)
    if type(name) is str and name:
        return name
    return {"LMStudioBackend": "lm-studio", "OllamaBackend": "ollama"}.get(type(backend).__name__, "")


def _counted(usage: Any) -> int | None:
    """The provider's own count of one whole prompt, or None when it gave none or a part of one.
    What was read from or written to its cache is of the prompt too, and counted apart by some."""
    said = getattr(usage, "prompt_counts_complete", None)
    if said is None:
        said = getattr(usage, "counts_complete", None)
    parts = [getattr(usage, name, None) for name in ("input_tokens", "cache_read", "cache_write")]
    if said is not True or any(type(part) is not int or part < 0 for part in parts) or len(getattr(usage, "each", ())) > 1:
        return None
    return sum(parts) or None


class TokenCalibration(WriteBehind):
    file = "token_calibration.json"
    again = "comparing starts again"

    def __init__(self) -> None:
        super().__init__()
        self._sessions: OrderedDict[str, dict] = OrderedDict()
        self._last = threading.Lock()

    def empty(self) -> Document:
        return {"models": {}}

    def merge(self, into: Document, more: Document) -> None:
        models = into["models"]
        for key, row in more["models"].items():
            kept = models.setdefault(key, {"pairs": [], "set_aside": 0})
            kept["pairs"] = sorted([*kept["pairs"], *row["pairs"]], key=lambda pair: pair[2])[-KEPT:]
            kept["set_aside"] += row["set_aside"]
        for key in sorted(models, key=lambda key: models[key]["pairs"][-1][2] if models[key]["pairs"] else 0.0)[:-MAX_MODELS]:
            del models[key]

    def checked(self, raw: Any) -> Document:
        models = {}
        for key, row in raw["models"].items():
            provider, model, method = json.loads(key)
            if not all(type(name) is str for name in (provider, model)) or method not in METHODS:
                raise ValueError(key)
            pairs = [[estimated, measured, float(at)] for estimated, measured, at in row["pairs"]]
            if (any(type(count) is not int or count < 1 for pair in pairs for count in pair[:2])
                    or type(row["set_aside"]) is not int or row["set_aside"] < 0):
                raise ValueError(key)
            models[key] = {"pairs": pairs, "set_aside": row["set_aside"]}
        return {"models": models}

    def note(self, *, session: str | None, agent: str, backend: Any, model: str, estimated: int, usage: Any) -> None:
        """One request that was answered: what it was estimated at, and the usage that came back."""
        measured = _counted(usage)
        if measured is None or type(estimated) is not int or estimated < 1:
            return
        from .llm.tokenizer import load_encoding

        provider, model = provider_of(backend)[:128], str(model or "")[:256]
        method = "vocabulary" if load_encoding() is not None else "characters"
        whole, now = measured >= PARTIAL * estimated, time.time()

        def one(waiting: Document) -> None:
            row = waiting["models"].setdefault(_key(provider, model, method), {"pairs": [], "set_aside": 0})
            if whole:
                row["pairs"] = [*row["pairs"], [estimated, measured, now]][-KEPT:]
            else:
                row["set_aside"] += 1

        self.add(one)
        if session and whole:
            with self._last:
                self._sessions.pop(str(session), None)
                self._sessions[str(session)] = {
                    "agent": str(agent), "provider": provider, "model": model, "estimated": estimated, "measured": measured,
                    "percent": _percent(measured / estimated), "at": datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds")}
                while len(self._sessions) > MAX_SESSIONS:
                    self._sessions.popitem(last=False)

    def last_of(self, session: str) -> dict | None:
        """The newest pair of a conversation since the hub started."""
        with self._last:
            row = self._sessions.get(str(session))
            return dict(row) if row is not None else None

    def forget(self, session: str | None = None) -> None:
        """Drop the newest pair of one conversation, or of all. What a model's requests came to stays."""
        with self._last:
            if session is None:
                self._sessions.clear()
            else:
                self._sessions.pop(str(session), None)

    def models(self) -> list[dict]:
        """How far off the estimate was for each model, the one asked last first. Raises
        :class:`StoreUnreadable`."""
        rows = []
        newest = sorted(self.document()["models"].items(), key=lambda item: item[1]["pairs"][-1][2] if item[1]["pairs"] else 0.0,
                        reverse=True)
        for key, row in newest:
            provider, model, method = json.loads(key)
            pairs = row["pairs"]
            ratios = [measured / estimated for estimated, measured, _at in pairs]
            rows.append({
                "provider": provider, "model": model, "method": method, "requests": len(pairs), "set_aside": row["set_aside"],
                "low": _percent(min(ratios)) if ratios else None, "high": _percent(max(ratios)) if ratios else None,
                "median": _percent(statistics.median(ratios)) if ratios else None,
                "last": {"estimated": pairs[-1][0], "measured": pairs[-1][1],
                         "at": datetime.fromtimestamp(pairs[-1][2], UTC).isoformat(timespec="seconds")} if pairs else None})
        return rows

    def of(self, model: str) -> dict | None:
        """:meth:`models` for one model: the row of the provider that was asked last."""
        return next((row for row in self.models() if row["model"] == model), None)


def _percent(ratio: float) -> float:
    """How much more than estimated the provider counted, in percent; negative for less."""
    return round(100.0 * (ratio - 1.0), 1)


def likely(tokens: int, row: Mapping[str, Any]) -> tuple[int, int]:
    """What an estimate of *tokens* came to with this model so far, at the least and at the most."""
    return round(tokens * (1 + row["low"] / 100)), round(tokens * (1 + row["high"] / 100))


def _signed(percent: float) -> str:
    return f"{percent:+g}%" if percent else "0%"


def range_words(tokens: int, row: Mapping[str, Any], what: str = "this estimate") -> list[str]:
    """How far *what*, *tokens* long, can be from the provider's count, in the words every surface shows."""
    name = " ".join(part for part in (row["provider"], row["model"]) if part)
    said = []
    if not row["requests"]:
        said.append(unknown_words(name))
    elif row["requests"] == 1:
        low, _high = likely(tokens, row)
        said.append(f"Only one request to {name} was compared so far: its provider's count was {_signed(row['median'])} against "
                    f"Nerva's estimate. Scaled by that, {what} is {low:,} tokens; how much it varies is not known yet.")
    else:
        low, high = likely(tokens, row)
        said.append(f"Over the last {row['requests']} requests to {name}, its provider's count was {_signed(row['low'])} to "
                    f"{_signed(row['high'])} against Nerva's estimate (median {_signed(row['median'])}). Scaled by that, {what} is "
                    f"{low:,} to {high:,} tokens.")
    if row["set_aside"]:
        said.append(f"Left out: {row['set_aside']} answered with less than half of the estimate, as a request that was cut "
                    "short or counted in part is.")
    return said


def unknown_words(name: str) -> str:
    return (f"No request to {name or 'this model'} was compared with its provider's own count yet, so how far off the estimate is "
            "is not known.")


def comparison(session: str, model: str, used: int) -> dict:
    """What the context meter says of its own certainty: the last request of this conversation,
    estimated and counted, how far off the estimate was for the model of the next one, and the
    sentences for both. Reads the file: call it in a worker thread."""
    last, row, lines, unread = CALIBRATION.last_of(session), None, [], None
    if last is not None:
        lines.append(f"Last request compared: Nerva estimated {last['estimated']:,} tokens and {last['provider'] or 'the model server'} "
                     f"counted {last['measured']:,} for the same request ({_signed(last['percent'])}).")
    try:
        row = CALIBRATION.of(model)
    except StoreUnreadable as exc:
        unread = str(exc)
        lines.append(f"How far off the estimate usually is cannot be said: {unread}.")
    else:
        lines += range_words(used, row, "the context above") if row is not None else [unknown_words(model)]
    return {"last": last, "model": row, "likely": list(likely(used, row)) if row and row["requests"] else None,
            "error": unread, "lines": lines}


#: The process-wide record, fed by the tool loop and the plain text path.
CALIBRATION = TokenCalibration()

__all__ = ["CALIBRATION", "StoreUnreadable", "TokenCalibration", "comparison", "likely", "provider_of", "range_words"]
