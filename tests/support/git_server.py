"""A Git server on a made-up public host: the hub's own client dials it through its transport seam,
and what answers is the real ``git upload-pack`` over a repository in a temporary folder."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import httpx

HOST = "git.example.com"


class GitServer:
    def __init__(self, root: Path, *, host: str = HOST, filters: bool = True):
        self.root, self.host, self.filters = root, host, filters
        self.asked: list[tuple[str, str]] = []
        #: path -> a response of its own, for what a real server answers besides repositories.
        self.instead: dict[str, httpx.Response] = {}
        root.mkdir(parents=True, exist_ok=True)

    def git(self, *args, cwd=None, data=None, refuses=False, **env) -> bytes:
        done = subprocess.run(
            ["git", *args], cwd=cwd, input=data, capture_output=True, timeout=60,
            env={"PATH": os.environ["PATH"], "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "a",
                 "GIT_COMMITTER_EMAIL": "a@example.com", **env})
        assert refuses or done.returncode == 0, done.stderr.decode(errors="replace")
        return done.stdout

    def commit(self, name: str, files: dict[str, str | None], *, branch: str = "main", tag: str = "") -> str:
        """Write *files* (None deletes one) into the repository *name* and commit; the commit's id."""
        repo = self.root / f"{name}.git-work"
        if not repo.exists():
            repo.mkdir(parents=True)
            self.git("init", "-q", "-b", branch, cwd=repo)
            self.git("config", "uploadpack.allowFilter", str(self.filters).lower(), cwd=repo)
        else:
            self.git("checkout", "-q", "-B", branch, cwd=repo)
        for path, text in files.items():
            at = repo / path
            if text is None:
                at.unlink()
                continue
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_text(text, encoding="utf-8", newline="")
        return self.save(name, tag=tag)

    def save(self, name: str, *, tag: str = "") -> str:
        repo = self.root / f"{name}.git-work"
        self.git("add", "-A", cwd=repo)
        self.git("commit", "-q", "--allow-empty", "-m", "x", cwd=repo)
        if tag:
            self.git("tag", "-a", tag, "-m", tag, cwd=repo)
        return self.git("rev-parse", "HEAD", cwd=repo).decode().strip()

    def url(self, name: str) -> str:
        return f"https://{self.host}/{name}.git"

    # ── the transport ────────────────────────────────────────────────────────
    def seam(self):
        """What ``routers/extension_packages._git_transport`` answers for a hub that reaches this server."""
        return (lambda host, *, mode: (["93.184.216.34"], None) if host == self.host else ([], "DNS resolution failed")), (
            lambda _target: httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["host"] == self.host and request.url.scheme == "https"
        path = request.url.path
        self.asked.append((request.method, path))
        if path in self.instead:
            return self.instead[path]
        name, _, service = path.strip("/").partition(".git/")
        repo = self.root / f"{name}.git-work"
        if not repo.is_dir():
            return httpx.Response(404, text="<html>private words of the server</html>")
        if service == "info/refs":
            return httpx.Response(200, content=self.git("upload-pack", "--stateless-rpc", "--http-backend-info-refs",
                                                        str(repo), GIT_PROTOCOL="version=2"))
        return httpx.Response(200, content=self.git("upload-pack", "--stateless-rpc", str(repo),
                                                    data=request.content, refuses=True, GIT_PROTOCOL="version=2"))
