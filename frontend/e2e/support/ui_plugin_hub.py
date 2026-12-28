"""Start the real hub for the isolation trial of UI plugins (``playwright.ui-plugins.config.ts``).

The hub is ``serve.py`` on a new empty profile (``footage_hub.environment``), with two repositories
on a GitHub that answers from real git on this machine: ``example-org/word-count`` is the plugin of
the guide, ``example-org/hostile`` tries every way out of its frame that its author could think of.

Two sockets listen as "the internet", one for TCP and one for UDP: whatever reaches them left the
frame. ``GET /__trial`` answers with every request the hub got since the last ``POST /__trial``, and
with what the two sockets heard. That address belongs to this script, not to the hub.

Usage (from the repository root): ``python frontend/e2e/support/ui_plugin_hub.py <port>``.
"""

from __future__ import annotations

import json
import os
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO), str(REPO / "agents"), str(Path(__file__).resolve().parent)]

from footage_hub import environment, prepare  # noqa: E402

EXAMPLE = REPO / "docs" / "developer" / "ui-plugin-example"
HOSTILE = Path(__file__).with_name("ui-plugin-hostile")
requests: list[str] = []
outside: list[str] = []


def listen(kind: int) -> int:
    held = socket.socket(socket.AF_INET, kind)
    held.bind(("127.0.0.1", 0))

    def run() -> None:
        if kind == socket.SOCK_STREAM:
            held.listen()
        while True:
            if kind == socket.SOCK_STREAM:
                talk, _ = held.accept()
                talk.settimeout(0.5)
                try:
                    outside.append(f"tcp {talk.recv(200)!r}")
                except OSError:
                    outside.append("tcp connection")
                talk.close()
            else:
                outside.append(f"udp {held.recvfrom(2000)[0]!r}")

    threading.Thread(target=run, daemon=True).start()
    return held.getsockname()[1]


class GitHub:
    """The two addresses a review reads, over real repositories."""

    def __init__(self, folder: Path, sources: dict[str, dict[str, bytes]]) -> None:
        self.folder = folder
        for name, files in sources.items():
            place = folder / name
            place.mkdir(parents=True)
            for path, data in files.items():
                (place / path).write_bytes(data)
            self.git(name, "init", "-q", "-b", "main")
            self.git(name, "-c", "core.autocrlf=false", "add", ".")
            self.git(name, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "first")

    def git(self, name: str, *args: str) -> bytes:
        return subprocess.run(["git", *args], cwd=self.folder / name, check=True, capture_output=True).stdout

    def __call__(self, request):
        import httpx

        host, parts = request.headers["host"], request.url.path.strip("/").split("/")
        try:
            if host == "api.github.com":
                name, ref = parts[2], "/".join(parts[4:])
                return httpx.Response(200, json={"sha": self.git(name, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()})
            name, commit, path = parts[1], parts[2], "/".join(parts[3:])
            return httpx.Response(200, content=self.git(name, "show", f"{commit}:{path}"))
        except (subprocess.CalledProcessError, OSError, IndexError):
            return httpx.Response(404)


class Trial:
    """Writes down each request before the hub sees it."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            method, path = scope.get("method", "WS"), scope["path"]
            if path == "/__trial":
                body = json.dumps({"requests": requests, "outside": outside}).encode()
                if method == "POST":
                    requests.clear()
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": body})
                return
            origin = dict(scope["headers"]).get(b"sec-fetch-site", b"").decode()
            query = scope.get("query_string", b"").decode("latin-1")
            requests.append(f"{method} {path}{'?' + query if query else ''} {origin}".strip())
        await self.app(scope, receive, send)


def main() -> None:
    port = int(sys.argv[1])
    with tempfile.TemporaryDirectory(prefix="nerva-h211-", ignore_cleanup_errors=True) as made:
        run = Path(made) / "profile"
        run.mkdir()
        prepare(run)
        env = environment(run, port, dict(os.environ))
        os.environ.clear()
        os.environ.update(env)
        os.chdir(REPO)
        import httpx

        ports = {"@TCP@": listen(socket.SOCK_STREAM), "@UDP@": listen(socket.SOCK_DGRAM), "@HUB@": port}
        hostile = {entry.name: entry.read_bytes() for entry in HOSTILE.iterdir()}
        for mark, number in ports.items():
            hostile = {name: data.replace(mark.encode(), str(number).encode()) for name, data in hostile.items()}
        github = GitHub(Path(made) / "github", {
            "word-count": {entry.name: entry.read_bytes() for entry in EXAMPLE.iterdir()}, "hostile": hostile})

        from agents.core.skills.importer import SkillImporter

        made_by_the_hub = SkillImporter.__init__

        def with_the_stand_in(self, *args, **kwargs) -> None:
            made_by_the_hub(self, *args, **kwargs)
            self._remote_resolver = lambda _host, *, mode: (["93.184.216.34"], None)
            self._remote_transport_factory = lambda _target: httpx.MockTransport(github)

        SkillImporter.__init__ = with_the_stand_in
        from agents import web

        web.app.add_middleware(Trial)
        sys.argv = [str(REPO / "serve.py")]
        runpy.run_path(sys.argv[0], run_name="__main__")


if __name__ == "__main__":
    main()
