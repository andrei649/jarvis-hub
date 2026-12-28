"""worktree_base.py: the commit a worktree begins at, and what is known about it (H474).

A tree is made from a commit, never from a name: :func:`resolve_base` turns what the owner
wrote (nothing, a branch here, ``origin/main``, a tag or a commit) into one, and says where it
comes from and, for a branch of a remote, when this computer last heard of it.

**Asking the remote** (:func:`fetch`) happens only when the owner writes ``--fetch``. It is one
``git fetch`` of one branch, with the hardened git of :mod:`agents.core.worktrees` and exactly
one transport opened again. The address is the one in the repository's config, which a program
in the project may have written, so it is checked first, and git is given the address that was
checked, not the name of the remote:

* ``https`` to a public host, without a user name in it. The checked addresses are pinned, a
  redirect is not followed, no program is asked for a sign-in, and the certificate must be good;
* or a folder of this computer inside the owner's file roots, whose own config is plain.

Everything else (``ssh``, ``http``, ``git``, a helper program, a host at home) is refused, with
the way that does work: the owner runs ``git fetch`` and leaves ``--fetch`` out. The program is
held to the owner's outbound restrictions like any other the hub starts (H645), as ``git``.
"""
from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - fixed git argv through the hardened helper
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import worktrees
from .worktrees import WorktreeRefused, git_out

#: How long one fetch may take, and how slow it may be for how long before curl gives up.
FETCH_SECONDS = 120.0
_STALLED = ("-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=20")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40,64}\Z")


@dataclass(frozen=True)
class Base:
    """The commit a tree begins at. ``kind``: ``fetched`` (asked just now), ``remote`` (a branch
    of a remote as last heard of), ``branch`` (one here) or ``commit`` (HEAD, a tag, a commit)."""

    ref: str
    sha: str
    kind: str
    known_at: float | None = None
    #: A branch here: the remote branch it follows, and how many commits that one has more.
    behind: int = 0
    upstream: str = ""

    def record(self) -> dict:
        return {"base": self.sha, "base_ref": self.ref, "base_kind": self.kind, "base_known_at": self.known_at}


def _commit(repo: Path, ref: str) -> str | None:
    found = git_out(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return found if found and _COMMIT.match(found) else None


def _remotes(repo: Path) -> list[str]:
    return [name for name in (git_out(repo, "remote") or "").splitlines() if _NAME.match(name)]


def _remote_branch(repo: Path, spec: str) -> tuple[str, str] | None:
    """``("origin", "main")`` when *spec* begins with the name of a remote of *repo*."""
    remote, _, branch = spec.partition("/")
    return (remote, branch) if branch and remote in _remotes(repo) else None


def default_branch(repo: Path) -> str | None:
    """The branch of a remote that work goes into: origin's default one, else the one that the
    branch checked out in the primary checkout follows."""
    there = git_out(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    if there and there.startswith("refs/remotes/origin/"):
        return there.removeprefix("refs/remotes/")
    here = git_out(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    return _follows(repo, here) if here else None


def _follows(repo: Path, branch: str) -> str | None:
    found = git_out(repo, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}")
    return found.removeprefix("refs/remotes/") if found and found.startswith("refs/remotes/") else None


def _heard_at(repo: Path, ref: str, sha: str) -> float | None:
    """When this computer last heard of the remote's branch *ref*: when it last moved here, or a
    later fetch that found it where it was. None when git kept neither."""
    times = []
    # A clone writes down when it was made on the remote's HEAD only; a branch gets its own log when it moves.
    for kept in (ref, "/".join((*ref.split("/")[:3], "HEAD"))):
        moved = git_out(repo, "log", "-g", "-1", "--date=unix", "--format=%gd", kept, "--")
        if moved and (stamp := re.search(r"@\{(\d+)\}\Z", moved)):
            times.append(float(stamp.group(1)))
            break
    common = git_out(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    try:
        last = Path(common or "") / "FETCH_HEAD"
        if common and last.is_file() and last.stat().st_size < 1_000_000:
            name = ref.split("/", 3)[3]
            if any(line.startswith(sha) and f"branch '{name}' of " in line
                   for line in last.read_text(encoding="utf-8", errors="replace").splitlines()):
                times.append(last.stat().st_mtime)
    except OSError:
        pass
    return max(times, default=None)


def resolve_base(repo: Path | str, spec: str | None = None, *, ask_remote: bool = False) -> Base:
    """The commit *spec* names in *repo* (nothing: HEAD, or with *ask_remote* the remote's
    default branch). With *ask_remote* that branch is fetched first; a fetch that fails raises
    and says what is known here."""
    repo = Path(repo)
    worktrees.require_plain(repo)
    if spec is not None and spec != "HEAD":
        worktrees.check_branch(spec)
    if ask_remote:
        spec = default_branch(repo) if spec in (None, "HEAD") else spec
        if spec is None:
            raise WorktreeRefused("which branch of the remote to get is not known here; name it with "
                                  "--from, for example --from origin/main")
        found = _remote_branch(repo, spec)
        if found is None:
            raise WorktreeRefused(f"--fetch needs a branch of a remote, and {spec} is none; write it as "
                                  f"{(_remotes(repo) or ['origin'])[0]}/{spec}, or leave --fetch out")
        fetch(repo, *found)
        sha = _commit(repo, f"refs/remotes/{spec}")
        if sha is None:
            raise RuntimeError(f"git fetched {spec} and the repository does not have it")
        return Base(spec, sha, "fetched", time.time())
    if spec is None or spec == "HEAD":
        here = git_out(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
        if here is None:
            return _found(Base("HEAD", _commit(repo, "HEAD") or "", "commit"), "HEAD")
        return _branch(repo, here)
    here = _commit(repo, f"refs/heads/{spec}")
    if _remote_branch(repo, spec) is not None and (sha := _commit(repo, f"refs/remotes/{spec}")):
        if here is not None:
            raise WorktreeRefused(f"{spec} is both a branch here and a branch of the remote; rename the one here, "
                                  "or name the commit")
        return Base(spec, sha, "remote", _heard_at(repo, f"refs/remotes/{spec}", sha))
    if here is not None:
        return _branch(repo, spec)
    return _found(Base(spec, _commit(repo, spec) or "", "commit"), spec)


def _found(base: Base, spec: str) -> Base:
    if not base.sha:
        raise WorktreeRefused("the repository has no commit to begin from" if spec == "HEAD" else
                              f"there is no branch, tag or commit {spec} here")
    return base


def left_trunk(tree: Path | str, ref: str = "HEAD") -> dict | None:
    """For a tree nobody recorded the beginning of: the commit at which *ref* left the branch it would
    be merged into, or None."""
    for trunk in worktrees.trunks(tree):
        sha = git_out(tree, "merge-base", ref, trunk)
        if sha:
            return {"base": sha, "base_ref": trunk.split("/", 2)[2], "base_kind": "left"}
    return None


def _branch(repo: Path, name: str) -> Base:
    base = _found(Base(name, _commit(repo, f"refs/heads/{name}") or "", "branch"), "HEAD")
    upstream = _follows(repo, name)
    if upstream is None:
        return base
    count = git_out(repo, "rev-list", "--count", f"{base.sha}..refs/remotes/{upstream}")
    return Base(name, base.sha, "branch", behind=int(count) if count and count.isdigit() else 0, upstream=upstream)


# ── asking the remote ────────────────────────────────────────────────────────

_BY_HAND = "Run `git fetch` in the project yourself, then leave --fetch out"


def fetch(repo: Path, remote: str, branch: str) -> None:
    """Bring ``refs/remotes/<remote>/<branch>`` up to date, or raise with the reason."""
    ref, name = f"refs/remotes/{remote}/{branch}", f"{remote}/{branch}"
    allowed, host, address = _transport(repo, remote)
    options = ("-c", "maintenance.auto=false", "-c", "gc.auto=0", *allowed)
    argv = ("fetch", "--quiet", "--no-tags", "--no-prune", "--no-recurse-submodules",
            address, f"+refs/heads/{branch}:{ref}")
    _note_connection(host)
    try:
        done = worktrees.run_git(repo, *options, *argv, mutate=True, timeout=FETCH_SECONDS, network=host)
        why = "" if done.returncode == 0 else _why(done.stdout, branch)
    except subprocess.TimeoutExpired:
        why = f"it took longer than {FETCH_SECONDS:.0f} seconds"
    except OSError as exc:                       # the owner's outbound restrictions, in their own words
        why = str(exc)[:300]
    if why:
        raise WorktreeRefused(f"{name} could not be fetched: {why}. {_known(repo, name)}")


def _note_connection(host: str) -> None:
    """The row of the network monitor, where neither the gate of a held program nor the door of a
    declared proxy will write one (H645, H281)."""
    from . import outbound
    from .http_client import _record_egress
    from .security import child_network

    if host and not child_network.must_hold("git") and not outbound.policy().declared:
        _record_egress(f"{child_network.LEDGER_PREFIX}git", host, "CONNECT", allowed=True, local=False,
                       url=f"https://{host}")


def _known(repo: Path, name: str) -> str:
    sha = _commit(repo, f"refs/remotes/{name}")
    if sha is None:
        return f"{_BY_HAND}."
    heard = _heard_at(repo, f"refs/remotes/{name}", sha)
    when = f", heard of {age(time.time() - heard)} ago" if heard else ""
    return f"This computer knows it at {sha[:12]}{when}: --from {name} without --fetch begins there"


def _why(output: str, branch: str) -> str:
    """git's own last word on it, shortened, or what it means where git's words do not help."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    text = " ".join(lines)
    if "could not read Username" in text or "Authentication failed" in text:
        return "the remote asks for a sign-in, and Nerva gives git none"
    if "couldn't find remote ref" in text:
        return f"the remote has no branch {branch}"
    if "dubious ownership" in text:
        return "the folder of the remote belongs to another user"
    said = next((line for line in reversed(lines) if line.startswith(("fatal:", "error:"))), "git failed")
    return re.sub(r"[^\x20-\x7e]", "?", said.partition(": ")[2] or said)[:200].rstrip(".")


def _transport(repo: Path, remote: str) -> tuple[tuple[str, ...], str, str]:
    """``(settings, host, address)`` for a fetch: see :func:`way_to`."""
    urls = (git_out(repo, "config", "--get-all", f"remote.{remote}.url") or "").splitlines()
    if not urls:
        raise WorktreeRefused(f"the remote {remote} has no address")
    return way_to(remote, urls[0])


def way_to(remote: str, url: str, *, does: str = "fetches", by_hand: str = _BY_HAND) -> tuple[tuple[str, ...], str, str]:
    """``(settings, host, address)``: what opens the one transport the address *url* of *remote* needs,
    the host it reaches ("" for a folder here) and the checked address. Raises for one that Nerva does
    not use; *does* and *by_hand* say what it was wanted for and what the owner can do instead."""
    if os.path.isabs(url) or url.startswith("file:"):
        return ("-c", "protocol.file.allow=always"), "", str(_folder(remote, url, by_hand))
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port or 443
    except ValueError:
        host, port, parts = "", 0, urlsplit("")
    if parts.scheme != "https" or not host:
        raise WorktreeRefused(f"Nerva {does} over https only, and the address of {remote} is not https. {by_hand}")
    if parts.username is not None or parts.password is not None:
        raise WorktreeRefused(f"the address of {remote} holds a sign-in, which Nerva does not send. {by_hand}")
    from .outbound import by_name
    from .security.ssrf import resolve_and_validate

    addresses, refused = resolve_and_validate(host)
    if refused is not None and not by_name(url, refused):
        why = ("cannot be looked up" if refused.startswith("DNS resolution failed")
               else "is not on the internet, and Nerva fetches from the internet only" if does == "fetches"
               else f"is not on the internet, and Nerva {does} to the internet only")
        raise WorktreeRefused(f"the host of {remote} {why}. {by_hand}")
    pin = ("-c", f"http.curloptResolve={host}:{port}:{','.join(addresses)}") if addresses and host not in addresses else ()
    return (("-c", "protocol.https.allow=always", "-c", "http.followRedirects=false", "-c", "http.sslVerify=true",
             *_STALLED, *pin), host, url)


def _folder(remote: str, url: str, by_hand: str) -> Path:
    from .file_tools import FileScope

    parts = urlsplit(url) if url.startswith("file:") else None
    place = Path(unquote(parts.path) if parts else url)
    try:
        real = place.resolve(strict=True)
        inside = (not parts or parts.netloc in ("", "localhost")) and FileScope.from_env().root_for(real) is not None
    except (OSError, ValueError, RuntimeError):
        inside = False
    if not inside:
        raise WorktreeRefused(f"{remote} is a folder that is not there, or outside your file roots. {by_hand}")
    worktrees.require_plain(real)
    return real


# ── in words ─────────────────────────────────────────────────────────────────

def age(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def said(record: dict | None, *, now: float | None = None) -> str:
    """``origin/main at 1a2b3c4d5e6f (…)`` from what was kept of a tree's base, or ""."""
    if not isinstance(record, dict) or not record.get("base"):
        return ""
    text = f"{record.get('base_ref') or 'an unnamed commit'} at {str(record['base'])[:12]}"
    known = record.get("base_known_at")
    heard = age((time.time() if now is None else now) - known) if isinstance(known, (int, float)) else ""
    if record.get("base_kind") == "fetched":
        return f"{text} (asked of the remote {heard + ' ago' if heard and heard != '0m' else 'just now'})"
    if record.get("base_kind") == "left":
        return f"{text} (where its branch left it)"
    if record.get("base_kind") == "remote":
        return f"{text} (as this computer {'heard of it ' + heard + ' ago' if heard else 'last heard of it'}; not fetched)"
    return text


__all__ = ["Base", "FETCH_SECONDS", "age", "default_branch", "fetch", "left_trunk", "resolve_base", "said", "way_to"]
