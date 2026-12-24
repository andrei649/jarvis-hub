"""reply_pace.py: how quickly each model answers in the owner's chats (H414).

Hears the streams of answers (``agents/core/stream_observers.py``), counts only: how long the first words took and how
fast the rest came. It keeps the newest :data:`KEPT` answers of each model in ``<data>/reply_pace.json``: numbers and
the model's name, no text, no conversation. The Models page shows them where a model is chosen.
"""
from __future__ import annotations

import asyncio
import statistics
from pathlib import Path
from typing import Any

from agents.core.paths import data_path
from agents.core.persistence import JsonStore

KEPT = 50
MAX_MODELS = 60
#: An answer shorter than this says nothing about speed, only about the wait.
MIN_CHARS = 80


class ReplyPacePlugin(JsonStore):
    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path if path is not None else data_path("reply_pace.json"))

    def _serialize(self) -> Any:
        return self.models

    def _deserialize(self, raw: Any) -> None:
        self.models: dict[str, list[list[float]]] = {}
        for model, rows in (raw if isinstance(raw, dict) else {}).items():
            rows = [row for row in rows if isinstance(row, list) and len(row) == 4
                    and all(isinstance(value, (int, float)) for value in row)] if isinstance(rows, list) else []
            if rows:
                self.models[str(model)] = rows[-KEPT:]

    async def on_stream(self, event: Any) -> None:
        if event.kind != "end" or event.status != "done" or not event.model:
            return
        rows = self.models.pop(event.model, [])          # the model used last stands last
        rows.append([round(event.at), event.waited_ms, event.ms, event.chars])
        self.models[event.model] = rows[-KEPT:]
        while len(self.models) > MAX_MODELS:
            self.models.pop(next(iter(self.models)))
        await asyncio.to_thread(self._keep)

    def _keep(self) -> None:
        with self._lock:
            self._save()

    def summary(self) -> list[dict]:
        """For each model, the one used last first: the wait for the first words (the middle answer and the one
        that nine of ten were quicker than) and the characters a second after them."""
        found = []
        for model, rows in reversed(list(self.models.items())):
            waits = sorted(row[1] for row in rows)
            speeds = [row[3] * 1000 / row[2] for row in rows if row[3] >= MIN_CHARS and row[2] > 0]
            found.append({"model": model, "answers": len(rows), "last_at": rows[-1][0], "first_words_ms": int(statistics.median(waits)),
                          "slow_ms": int(waits[min(len(waits) - 1, int(len(waits) * 0.9))]),
                          "chars_per_second": round(statistics.median(speeds)) if speeds else None})
        return found

    def is_configured(self) -> bool:
        return True
