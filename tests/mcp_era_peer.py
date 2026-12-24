"""Starts ``fixtures/mcp_era_server.py`` as a separate process and reads what it recorded."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent / "fixtures" / "mcp_era_server.py"


class EraPeer:
    """One fixture server: over stdio Nerva starts it itself, over HTTP it runs here."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.port = 0
        self.scheme = "http"
        self._process: asyncio.subprocess.Process | None = None
        for name in ("log.jsonl", "effects.jsonl"):
            (folder / name).touch()

    def command(self, *args: str) -> str:
        """The stdio command line."""
        return shlex.join([sys.executable, str(SERVER), "--folder", str(self.folder), *args])

    async def start(self, *args: str) -> str:
        """(Re)start the HTTP server, on the port it had before; the URL."""
        await self.stop()
        self.scheme = "https" if "--cert" in args else "http"
        self._process = await asyncio.create_subprocess_exec(
            sys.executable, str(SERVER), "--folder", str(self.folder), "--http",
            "--port", str(self.port), *args, stdout=asyncio.subprocess.PIPE)
        self.port = int(await asyncio.wait_for(self._process.stdout.readline(), 20))
        return self.url

    @property
    def url(self) -> str:
        return f"{self.scheme}://127.0.0.1:{self.port}/mcp"

    async def stop(self) -> None:
        if self._process is not None and self._process.returncode is None:
            self._process.kill()
            await self._process.wait()
        self._process = None

    def rows(self, name: str = "log.jsonl") -> list[dict]:
        return [json.loads(line) for line in (self.folder / name).read_text(encoding="utf-8").splitlines()]

    def revoke(self) -> None:
        (self.folder / "revoked").touch()

    def deny(self, rule: str | None) -> None:
        """Refuse requests from now on (``403``, ``403 tools/list``, ``403 * -32000``); None: stop."""
        file = self.folder / "deny"
        file.write_text(rule, encoding="utf-8") if rule else file.unlink(missing_ok=True)

    def methods(self) -> list[str]:
        return [row["method"] for row in self.rows()]

    def effects(self) -> list[dict]:
        return self.rows("effects.jsonl")
