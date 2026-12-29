"""A GitHub repository for tests: the REST calls a pull request takes, over a real git
repository, so blob, tree and commit ids and merges are git's own and not the test's."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess

import httpx

_WHO = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


class FakeGitHub:
    def __init__(self, folder, repo="example-org/skills", key="", files=None):
        self.dir, self.repo, self.key = folder, repo, key
        self.calls: list[tuple[str, str]] = []
        self.pulls: list[dict] = []
        #: ``(method, path ending)`` -> what happens to the reply after the work is done.
        self.lose: list[tuple[str, str]] = []
        self.answer: dict[tuple[str, str], int] = {}
        self.git("init", "-q", "--bare", ".")
        self.put(files or {"README.md": b"skills\n"})

    # the repository itself
    def git(self, *args, stdin=b"", **env):
        done = subprocess.run(["git", *args], cwd=self.dir, input=stdin, capture_output=True,
                              env={**os.environ, **_WHO, **env}, check=False)
        if done.returncode:
            raise ValueError(done.stderr.decode())
        return done.stdout.decode().strip()

    def _index(self, base, change):
        index = {"GIT_INDEX_FILE": str(self.dir / "scratch-index"), "GIT_DIR": str(self.dir),
                 "GIT_WORK_TREE": str(self.dir)}
        self.git("read-tree", base, **index) if base else self.git("read-tree", "--empty", **index)
        for item in change:
            old = self.git("ls-files", "--", item["path"], **index).splitlines()
            gone = "".join(f"0 {'0' * 40}\t{path}\n" for path in old)
            self.git("update-index", "--index-info", stdin=gone.encode(), **index)
            if item["sha"] is None:
                assert old == [item["path"]], "GitHub deletes files, and only ones that are there"
            elif item["type"] == "tree":
                self.git("read-tree", f"--prefix={item['path']}/", item["sha"], **index)
            else:
                self.git("update-index", "--add", "--cacheinfo", f"{item['mode']},{item['sha']},{item['path']}", **index)
        return self.git("write-tree", **index)

    def put(self, files, message="by hand"):
        """A change somebody makes on main; a file with the content None goes."""
        tip = self.tip("main")
        change = [{"path": path, "type": "blob", "mode": "100644",
                   "sha": None if data is None else self.git("hash-object", "-w", "--stdin", stdin=data)}
                  for path, data in files.items()]
        tree = self._index(tip, change)
        self.git("update-ref", "refs/heads/main", self._commit(tree, [tip] if tip else [], message))

    def _commit(self, tree, parents, message):
        return self.git("commit-tree", tree, *[a for p in parents for a in ("-p", p)], stdin=message.encode())

    def tip(self, branch):
        return self.git("for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}")

    def branches(self):
        return self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()

    def files(self, folder, ref="main"):
        """``{path: bytes}`` of one folder."""
        found = {}
        for line in self.git("ls-tree", "-r", f"{ref}", "--", f"{folder}/").splitlines():
            meta, path = line.split("\t")
            found[path.removeprefix(f"{folder}/")] = subprocess.run(
                ["git", "cat-file", "blob", meta.split()[2]], cwd=self.dir, capture_output=True, check=True).stdout
        return found

    def merge(self, number):
        pull = self.pulls[number - 1]
        head, base = self.tip(pull["head"]["ref"]), self.tip("main")
        tree = self.git("merge-tree", "--write-tree", base, head).splitlines()[0]
        commit = self._commit(tree, [base, head], "merge")
        self.git("update-ref", "refs/heads/main", commit)
        pull.update(state="closed", merged=True, merged_at="2026-01-01T00:00:00Z", merge_commit_sha=commit)

    # the calls
    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["host"] == "api.github.com"
        path = request.url.raw_path.decode()
        self.calls.append((request.method, path))
        if request.headers.get("authorization") != f"Bearer {self.key}":
            return httpx.Response(401, json={"message": f"Bad credentials {self.key}"})
        matches = [status for (method, end), status in self.answer.items()
                   if method == request.method and path.endswith(end)]
        if matches:
            return httpx.Response(matches[0], json={"message": "refused by the fake"},
                                  headers={"location": "https://evil.example/x"})
        prefix = f"/repos/{self.repo}"
        if not path.startswith(prefix):
            return httpx.Response(404, json={})
        body = json.loads(request.content) if request.content else {}
        reply = self._route(request.method, path.removeprefix(prefix), body)
        for lost in [(m, end) for m, end in self.lose if m == request.method and path.endswith(end)]:
            self.lose.remove(lost)
            raise httpx.ReadTimeout("the answer is lost", request=request)
        return reply

    def _route(self, method, path, body):
        if method == "GET" and (m := re.fullmatch(r"/git/ref/heads/(.+)", path)):
            sha = self.tip(m[1])
            return httpx.Response(200, json={"object": {"sha": sha}}) if sha else httpx.Response(404, json={})
        if method == "GET" and (m := re.fullmatch(r"/git/commits/(\w{40})", path)):
            return httpx.Response(200, json={"tree": {"sha": self.git("rev-parse", f"{m[1]}^{{tree}}")}})
        if method == "GET" and (m := re.fullmatch(r"/git/trees/(\w{40})(\?recursive=1)?", path)):
            rows = self.git("ls-tree", *(["-r", "-t"] if m[2] else []), m[1]).splitlines()
            parsed = [(line.split("\t")[1], *line.split("\t")[0].split()) for line in rows]
            return httpx.Response(200, json={"truncated": False, "tree": [
                {"path": p, "mode": mode, "type": kind, "sha": sha} for p, mode, kind, sha in parsed]})
        if (method, path) == ("POST", "/git/blobs"):
            return httpx.Response(201, json={"sha": self.git("hash-object", "-w", "--stdin",
                                                             stdin=base64.b64decode(body["content"]))})
        if (method, path) == ("POST", "/git/trees"):
            return httpx.Response(201, json={"sha": self._index(body.get("base_tree"), body["tree"])})
        if (method, path) == ("POST", "/git/commits"):
            return httpx.Response(201, json={"sha": self._commit(body["tree"], body["parents"], body["message"])})
        if (method, path) == ("POST", "/git/refs"):
            if self.git("for-each-ref", body["ref"]):
                return httpx.Response(422, json={})
            self.git("update-ref", body["ref"], body["sha"])
            return httpx.Response(201, json={})
        if (method, path) == ("POST", "/pulls"):
            if any(p["head"]["ref"] == body["head"] and p["state"] == "open" for p in self.pulls):
                return httpx.Response(422, json={})
            self.pulls.append({"number": len(self.pulls) + 1, "state": "open", "merged_at": None, "title": body["title"],
                               "body": body["body"], "base": {"ref": body["base"]},
                               "head": {"ref": body["head"], "sha": self.tip(body["head"]),
                                        "repo": {"full_name": self.repo}}})
            return httpx.Response(201, json=self.pulls[-1])
        if method == "GET" and path.startswith("/pulls?"):
            return httpx.Response(200, json=self.pulls[::-1])       # the filter is ignored on purpose
        if m := re.fullmatch(r"/pulls/(\d+)", path):
            pull = self.pulls[int(m[1]) - 1]
            if method == "PATCH":
                pull.update(body)
            pull["head"]["sha"] = self.tip(pull["head"]["ref"])
            return httpx.Response(200, json=pull)
        return httpx.Response(404, json={})
