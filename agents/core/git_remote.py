"""git_remote.py: what a reviewed change does outside this computer (H186): a push, a pull request.

**A push** sends one commit to the branch of the same name, with the hardened git of
:mod:`agents.core.worktrees` and one transport opened again, exactly as a fetch does
(:func:`agents.core.worktree_base.way_to`): ``https`` to a checked and pinned address, or a folder inside
the owner's file roots. git is given the address that was on the card, never the name of the
remote. A GitHub address written for ssh is used over https, because ssh would need the
owner's keys. For github.com the stored key ``github_pr_token`` signs in; it is handed to git in
its environment, never in an argument, and goes to no other host.

* A protected branch (``main``, ``release/*``, the remote's default branch …) is refused.
* Nothing is overwritten: the remote is asked first, its branch must be where this computer last saw it
  and be an ancestor of what is pushed, and git is told to refuse when it moved in between.
* A commit that holds a value of the hub's secret store is refused, also in a file that git shows no
  lines of. More than can be looked through is refused too.
* When the answer is lost, the remote is asked what it has; a push is never reported by guess.

Taking a push back is a request of its own. It moves the remote's branch to where it was, or
deletes one that the push made, only while it still is exactly at the pushed commit.

**A pull request** is opened for a branch that the remote has at this very commit, through the
GitHub calls of :mod:`agents.core.skills.remote_publish`: ``api.github.com`` alone, each request
with a kernel decision, no redirect. One that is open for the branch already is not doubled.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import subprocess  # nosec B404 - only its exception classes
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from agents.core import git_actions, worktree_base, worktrees
from agents.core.git_actions import GitActionRefused, git, head_of, line
from agents.core.skills import remote_publish
from agents.core.skills.publish_targets import PublishRefused

logger = logging.getLogger("jarvis.git_remote")

KEY_NAME = "github_pr_token"
PLUGIN = "git-review"
PUSH_SECONDS = 120.0
#: Commits named on a card, and how much of what is sent is looked through for a stored key.
MAX_COMMITS = 50
MAX_LOOKED = 64 * 1024 * 1024
MAX_COMMENTS = 100
MAX_COMMENT = 4000
_REMOTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_GITHUB = re.compile(r"(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)([A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?\Z")
_BY_HAND = "Run `git push` in a terminal instead"


# ── what is known here ───────────────────────────────────────────────────────

def remotes(repo: Path) -> list[str]:
    return [name for name in line(repo, "remote").splitlines() if _REMOTE.match(name)]


def _remote(repo: Path, branch: str, wanted: object) -> str:
    names = remotes(repo)
    if not names:
        raise GitActionRefused("no_remote", "this project has no remote to push to. `git remote add origin <address>` in a terminal names one")
    follows = line(repo, "for-each-ref", "--format=%(upstream:remotename)", f"refs/heads/{branch}")
    name = wanted or next((each for each in (follows, "origin") if each in names), names[0])
    if name not in names:
        raise GitActionRefused("no_such_remote", "this project has no remote of that name")
    return str(name)


def address(repo: Path, remote: str) -> tuple[str, str]:
    """``(address, owner/name on GitHub or "")`` that a push to *remote* uses."""
    for key in ("pushurl", "url"):
        found = line(repo, "config", "--get-all", f"remote.{remote}.{key}").splitlines()
        if found:
            match = _GITHUB.match(found[0])
            slug = match[1] if match and ".." not in match[1] else ""
            return (f"https://github.com/{slug}.git", slug) if slug else (found[0], "")
    raise GitActionRefused("no_address", f"the remote {remote} has no address")


def default_branch(repo: Path, remote: str) -> str:
    ref = line(repo, "symbolic-ref", "--quiet", f"refs/remotes/{remote}/HEAD")
    return ref.removeprefix(f"refs/remotes/{remote}/") if ref.startswith(f"refs/remotes/{remote}/") else ""


def known_at(repo: Path, remote: str, branch: str) -> str:
    """The commit of the remote's branch as this computer last heard, or ""."""
    return line(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/{branch}^{{commit}}")


def _is_ancestor(repo: Path, old: str, new: str) -> bool:
    return worktrees.run_git(repo, "merge-base", "--is-ancestor", old, new).returncode == 0


def undo_words(branch: str, remote: str, before: str) -> str:
    where = f"{branch} on {remote}"
    return (f"{where} goes back to {before[:12]}" if before else f"{where} is deleted, because this push makes it") + (
        ", while it still is at exactly the pushed commit. Who fetched the commits meanwhile keeps them.")


def push_plan(repo: Path, branch: str, head: str, wanted: object, *, first: bool = False) -> dict:
    """Where *branch* goes and what is sent. *first*: a commit is made on top of *head* and sent with it."""
    if not branch or (not head and not first):
        raise GitActionRefused("no_branch" if head else "no_commit", "only a branch with a commit can be pushed. Make a branch first")
    remote = _remote(repo, branch, wanted)
    if worktrees.is_protected(branch) or branch == default_branch(repo, remote):
        raise GitActionRefused("protected_branch", f"Nerva does not push to {branch}. Go on in a new branch, push that and open a pull request")
    to, slug = address(repo, remote)
    if not slug:
        scheme = "" if Path(to).is_absolute() else urlsplit(to).scheme
        if scheme not in ("", "file", "https") or (not scheme and not Path(to).is_absolute()):
            raise GitActionRefused("not_https", f"Nerva pushes over https only, and the address of {remote} is not https. {_BY_HAND}")
        if scheme == "https" and "@" in urlsplit(to).netloc:
            raise GitActionRefused("sign_in_in_address", f"the address of {remote} holds a sign-in, which Nerva does not send. {_BY_HAND}")
    before = known_at(repo, remote, branch)
    if before and head and not _is_ancestor(repo, before, head):
        raise GitActionRefused("diverged", f"{branch} on {remote} has commits that are not in yours, and Nerva overwrites none. "
                                           "Merge or rebase in a terminal first")
    if before == head and not first:
        raise GitActionRefused("nothing_to_push", f"{remote} has every commit of {branch} already, as this computer last heard")
    new = [head, "--not", *([before] if before else []), f"--remotes={remote}"] if head else []
    total = int(line(repo, "rev-list", "--count", *new) or 0) if new else 0
    listed = git(repo, "log", "--no-show-signature", f"-{MAX_COMMITS}", "--format=%h %s", *new).decode("utf-8", "replace") if total else ""
    return {"remote": remote, "address": to, "slug": slug, "before": before, "key_name": KEY_NAME if slug else "",
            "commits": [git_actions.shown(each)[:300] for each in listed.splitlines()], "commits_total": total,
            "undo": undo_words(branch, remote, before),
            "notes": [f"{_plural(total, 'earlier commit')} that {remote} does not have {'goes' if total == 1 else 'go'} along." if first and total else "",
                      f"The address in this project is for ssh; Nerva uses {to} instead." if slug and "https://" not in _raw(repo, remote) else ""]}


def _raw(repo: Path, remote: str) -> str:
    return line(repo, "config", "--get-all", f"remote.{remote}.pushurl") or line(repo, "config", "--get-all", f"remote.{remote}.url")


def _plural(number: int, one: str) -> str:
    return f"{number:,} {one}{'' if number == 1 else 's'}"


# ── the connection ───────────────────────────────────────────────────────────

def _key(orch: Any) -> str:
    try:
        return remote_publish._read_key(orch, KEY_NAME)
    except PublishRefused:
        raise GitActionRefused("key_missing", f"store a GitHub key under the name {KEY_NAME} first (Settings, Secrets). It needs to write "
                                              "contents and pull requests of this one repository") from None


class _Way:
    """One checked connection to the address on the card."""

    def __init__(self, orch: Any, repo: Path, remote: str, to: str):
        self.repo, self.remote = repo, remote
        try:
            self.settings, self.host, self.to = worktree_base.way_to(remote, to, does="pushes", by_hand=_BY_HAND)
        except worktrees.WorktreeRefused as exc:
            raise GitActionRefused("no_way_there", str(exc)) from None
        self.default = ""                        # the remote's default branch, once it was asked
        self.env: dict[str, str] = {}
        self.pack: tuple[str, ...] = ()
        if not self.host:
            # The folder is a repository too, and git would run its hooks in it.
            self.pack = ("--receive-pack=git -c core.hooksPath=/dev/null -c receive.autogc=false receive-pack",)
        elif self.host == "github.com":
            signed = base64.b64encode(f"x-access-token:{_key(orch)}".encode()).decode("ascii")
            self.env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
                        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {signed}"}

    def ask(self, *args: str, mutate: bool = False) -> tuple[bool | None, str]:
        """``(it worked, what git said)``; None when the answer was lost."""
        worktree_base._note_connection(self.host)
        try:
            done = worktrees.run_git_bytes(self.repo, *self.settings, *args, mutate=mutate, timeout=PUSH_SECONDS, network=self.host,
                                           extra_env=self.env)
        except subprocess.TimeoutExpired:
            return None, f"it took longer than {PUSH_SECONDS:.0f} seconds"
        except OSError as exc:                   # the owner's outbound restrictions, in their own words
            return False, str(exc)[:300]
        text = done.stderr or done.stdout.decode("utf-8", "replace")
        return done.returncode == 0, text

    def there(self, branch: str) -> str:
        """The commit the remote's branch is at now, "" for no such branch."""
        ok, said = self.ask("ls-remote", "--symref", self.to, "HEAD", f"refs/heads/{branch}")
        if not ok:
            raise GitActionRefused("no_answer", f"{self.remote} did not say where {branch} is: {self.why(said, branch)}")
        found = ""
        for each in said.splitlines():
            what, _, ref = each.partition("\t")
            if ref == "HEAD" and what.startswith("ref: refs/heads/"):
                self.default = what.removeprefix("ref: refs/heads/")
            elif ref == f"refs/heads/{branch}" and _SHA.fullmatch(what):
                found = what
        return found

    def why(self, said: str, branch: str) -> str:
        if self.host == "github.com" and re.search(r"not found|403|401|Permission|Authentication", said):
            return f"GitHub does not let the stored key {KEY_NAME} write to this repository, or does not know the repository"
        return worktree_base._why(said, branch)

    def move(self, branch: str, new: str, old: str) -> str:
        """Set the remote's branch from *old* to *new* ("" for none), and nothing when it is not at *old*. Its commit after."""
        ref = f"refs/heads/{branch}"
        ok, said = self.ask("push", "--porcelain", "--no-verify", "--no-signed", "--no-follow-tags", "--recurse-submodules=no", *self.pack,
                            f"--force-with-lease={ref}:{old}", self.to, f"{new}:{ref}", mutate=True)
        if ok:
            return new
        now = self.there(branch)                 # refused, or the answer was lost: only the remote knows
        if now != new:
            raise GitActionRefused("push_refused", f"{self.remote} did not take it: {self.why(said, branch)}. "
                                                   f"{branch} there {'is at ' + now[:12] if now else 'does not exist'}")
        return now


def _follow(repo: Path, remote: str, branch: str, commit: str) -> None:
    """What this computer knows of the remote's branch from now on."""
    ref = f"refs/remotes/{remote}/{branch}"
    git(repo, "update-ref", *(("-m", "update by push in Nerva", ref, commit) if commit else ("-d", ref)), mutate=True, missing=not commit)


def _refuse_keys(orch: Any, repo: Path, row: dict) -> None:
    broker = getattr(orch, "secret_broker", None)
    if broker is None:
        return
    done = worktrees.run_git_bytes(repo, "log", "-p", "-m", "--text", "--no-color", "--no-ext-diff", "--no-textconv", "--no-show-signature", "--format=%B%n%an %ae",
                                   row["head"], "--not", *([row["before"]] if row.get("before") else []), f"--remotes={row['remote']}",
                                   limit=MAX_LOOKED, timeout=60.0, errors=False)
    if done.stderr or done.returncode:
        raise GitActionRefused("not_looked_through", f"what is sent is too large to look through for a stored key. {_BY_HAND}")
    if broker.holds(done.stdout.decode("utf-8", "replace")):
        raise GitActionRefused("holds_key", "one of these commits holds a value from your secret store. Take the commit back, take the value "
                                            "out and commit again; a later commit that removes it would still send it")


def push(orch: Any, row: dict) -> dict:
    """The accepted push: one commit, to one branch, from where it was shown to be."""
    repo, branch, commit, before = Path(row["repo"]), row["branch"], row["head"], row.get("before", "")
    _refuse_keys(orch, repo, row)
    way = _Way(orch, repo, row["remote"], row["address"])
    now = way.there(branch)
    if now and way.default == branch:
        raise GitActionRefused("protected_branch", f"{branch} is the default branch of {row['remote']}, and Nerva does not push to it. Go on in a "
                                                   "new branch and open a pull request")
    if now not in (before, commit):
        raise GitActionRefused("remote_moved", f"{branch} on {row['remote']} is at {now[:12] or 'nothing'}, not where this computer last saw it. "
                                               "Run `git fetch --prune` in the project, look again and ask again")
    if now == commit:                        # somebody else put it there, so it is not this push that an undo may take away
        _follow(repo, row["remote"], branch, commit)
        raise GitActionRefused("nothing_to_push", f"{row['remote']} has {branch} at {commit[:12]} already, so nothing was sent")
    way.move(branch, commit, now)
    _follow(repo, row["remote"], branch, commit)
    done = git_actions._change(row["id"], state="done", commit=commit)
    git_actions._note(orch, done)
    return done


def undo_state(row: dict, rows: list[dict]) -> list:
    """What an undo of *row* rests on here; the remote is asked when it runs."""
    if row["action"] == "push":
        open_pull = next((each for each in rows if each["action"] == "pull_request" and each["state"] == "done" and each["repo"] == row["repo"]
                          and each["branch"] == row["branch"]), None)
        if open_pull is not None and not row.get("before"):
            raise GitActionRefused("pull_request_open", f"close pull request {open_pull.get('pull')} first; deleting its branch would end it too")
        after = rows[next(at for at, each in enumerate(rows) if each["id"] == row["id"]) + 1:]
        if any(each["action"] == "push" and each["state"] == "done" and each["repo"] == row["repo"] and each["branch"] == row["branch"]
               and each.get("remote") == row.get("remote") for each in after):
            raise GitActionRefused("not_the_newest", "a later push of this branch stands on this one; take that one back first")
        return [row["address"], row.get("before", ""), row["head"]]
    if not row.get("pull"):
        raise GitActionRefused("nothing_to_undo", "no pull request was opened")
    return [row["slug"], row["pull"]]


def take_push_back(orch: Any, row: dict) -> None:
    repo, branch, before = Path(row["repo"]), row["branch"], row.get("before", "")
    way = _Way(orch, repo, row["remote"], row["address"])
    now = way.there(branch)
    if now not in (before, row["head"]):
        raise GitActionRefused("moved_since", f"{branch} on {row['remote']} moved on since ({now[:12] or 'it is gone'}), so it was left alone")
    if now != before:
        if before and line(repo, "cat-file", "-t", before) != "commit":
            raise GitActionRefused("copy_gone", f"this project no longer has the commit {before[:12]}, so the branch was left alone")
        way.move(branch, before, now)
    _follow(repo, row["remote"], branch, before)


# ── the pull request ─────────────────────────────────────────────────────────

def pull_plan(repo: Path, branch: str, head: str, base: object, wanted: object) -> dict:
    if not branch or not head:
        raise GitActionRefused("no_branch", "a pull request is opened from a branch; make one and push it first")
    remote = _remote(repo, branch, wanted)
    slug = address(repo, remote)[1]
    if not slug:
        raise GitActionRefused("not_github", f"{remote} is not on GitHub, and Nerva opens pull requests there only")
    known = known_at(repo, remote, branch)
    if known != head:
        raise GitActionRefused("not_pushed", f"push {branch} first: {remote} {'does not have its newest commit' if known else 'does not have it'} yet")
    base = base or default_branch(repo, remote) or "main"
    try:
        worktrees.check_branch(base)  # type: ignore[arg-type]
    except ValueError:
        raise GitActionRefused("bad_branch", "that is not the name of a branch the pull request could go into") from None
    if base == branch:
        raise GitActionRefused("same_branch", "a pull request goes from one branch into another")
    return {"remote": remote, "slug": slug, "base": str(base), "key_name": KEY_NAME, "notes": []}


_MOVED = {"repository_moved": "the repository has another address now; change the remote in this project",
          "egress_denied": "the hub did not allow a request to GitHub; check the emergency stop and the blocked websites"}


@asynccontextmanager
async def _github(orch: Any, slug: str) -> AsyncIterator[remote_publish._GitHub]:
    """The GitHub calls of skill publishing for this repository, with this page's own name and refusals."""
    from agents.core.http_client import RequiredEgressHTTPClient

    key = await asyncio.to_thread(_key, orch)
    importer = getattr(orch, "skill_importer", None)
    client = RequiredEgressHTTPClient(plugin_name=PLUGIN, authorize_egress=remote_publish._gate(orch, "git review"),
                                      resolver=getattr(importer, "_remote_resolver", None),
                                      transport_factory=getattr(importer, "_remote_transport_factory", None))
    try:
        async with client:
            yield remote_publish._GitHub(client, slug, key)
    except PublishRefused as exc:
        raise GitActionRefused(exc.code, _MOVED.get(exc.code, exc.detail)) from exc


async def _open_one(github: remote_publish._GitHub, branch: str, base: str = "") -> dict | None:
    query = urlencode({"state": "open", "head": f"{github.repo.split('/')[0]}:{branch}", **({"base": base} if base else {})})
    got = await github.call("GET", f"/pulls?{query}")
    for pull in got if isinstance(got, list) else ():
        head = pull.get("head") if isinstance(pull, dict) and isinstance(pull.get("head"), dict) else {}
        there = head.get("repo") if isinstance(head.get("repo"), dict) else {}
        if head.get("ref") == branch and str(there.get("full_name")).casefold() == github.repo.casefold():
            return pull
    return None


async def open_pull(orch: Any, row: dict, found: dict) -> dict:
    slug, branch, base = row["slug"], row["branch"], found["base"]
    async with _github(orch, slug) as github:
        if await github.tip(branch) != row["head"]:
            raise GitActionRefused("remote_moved", f"{branch} on GitHub is not at {row['head'][:12]} any more; push again and ask again")
        there = await _open_one(github, branch, base)
        if there is not None:
            number = remote_publish._number(there)
            raise GitActionRefused("pull_request_exists", f"pull request {number} is open for {branch} already: https://github.com/{slug}/pull/{number}")
        try:
            pull = await github.call("POST", "/pulls", {"title": found["title"], "body": found["body"], "head": branch, "base": base,
                                                        "draft": row["args"]["draft"]})
        except remote_publish._LostAnswer:
            pull = await _open_one(github, branch, base)      # none was open a moment ago, so this one is ours
            if pull is None:
                raise
        number = remote_publish._number(pull)
    done = await asyncio.to_thread(git_actions._change, row["id"], state="done", pull=number, url=f"https://github.com/{slug}/pull/{number}")
    git_actions._note(orch, done)
    return done


async def close_pull(orch: Any, row: dict) -> None:
    async with _github(orch, row["slug"]) as github:
        pull = await github.call("GET", f"/pulls/{row['pull']}")
        if isinstance(pull, dict) and (pull.get("merged") is True or pull.get("merged_at")):
            raise GitActionRefused("already_merged", f"pull request {row['pull']} was merged, so closing it takes nothing back")
        if isinstance(pull, dict) and pull.get("state") == "open":
            await github.call("PATCH", f"/pulls/{row['pull']}", {"state": "closed"})


async def pull_comments(orch: Any, repo: Path, number: int | None = None, wanted: object = None) -> dict:
    """What people wrote on a pull request (nothing named: the open one of this branch): reviews, lines, conversation.
    Text of others, as it is and cut only where it says so."""
    branch, _head = await asyncio.to_thread(head_of, repo)
    slug = (await asyncio.to_thread(lambda: address(repo, _remote(repo, branch, wanted))))[1]
    if not slug:
        raise GitActionRefused("not_github", "the remote of this project is not on GitHub")
    async with _github(orch, slug) as github:
        if number is None:
            pull = await _open_one(github, branch) if branch else None
            if pull is None:
                raise GitActionRefused("no_pull_request", f"no pull request is open for {branch or 'this commit'}")
            number = remote_publish._number(pull)
        found, more = [], False
        for kind, path in (("review", f"/pulls/{number}/reviews"), ("line", f"/pulls/{number}/comments"), ("comment", f"/issues/{number}/comments")):
            got = await github.call("GET", f"{quote(path)}?per_page={MAX_COMMENTS}")
            rows = [each for each in got if isinstance(each, dict)] if isinstance(got, list) else []
            more = more or len(rows) >= MAX_COMMENTS
            found += [entry for each in rows if (entry := _comment(kind, each)) is not None]
    return {"pull": number, "url": f"https://github.com/{slug}/pull/{number}", "comments": sorted(found, key=lambda each: each["at"]), "more": more}


def _comment(kind: str, raw: dict) -> dict | None:
    text = raw.get("body") if isinstance(raw.get("body"), str) else ""
    state = str(raw.get("state") or "").lower().replace("_", " ") if kind == "review" else ""
    if not text and state in ("", "commented", "pending"):
        return None
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    at = raw.get("line") or raw.get("original_line")
    return {"kind": kind, "by": git_actions.shown(str(user.get("login") or "?"))[:100], "at": str(raw.get("submitted_at") or raw.get("created_at") or "")[:40],
            "text": text[:MAX_COMMENT], "cut": len(text) > MAX_COMMENT, "state": state[:40],
            "path": git_actions.shown(str(raw.get("path") or ""))[:400], "line": at if isinstance(at, int) else None}


__all__ = ["KEY_NAME", "address", "close_pull", "default_branch", "open_pull", "pull_comments", "pull_plan", "push", "push_plan", "remotes",
           "take_push_back", "undo_state", "undo_words"]
