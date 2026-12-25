"""The coding posture's workspace snapshot: a read-only look at the project's git state.

Hermes puts a snapshot of the repository into the coding agent's system prompt at the
start of a session (``coding_context.build_coding_workspace_block``): root, branch and
upstream with ahead/behind, linked worktree, dirty counts, recent commits and the
project's verify loop. This is Nerva's version.

**A repository's config can make git run code** (a ``filter.<x>.clean``/``process`` on a
re-timestamped file, ``log.showSignature`` with ``gpg.program``, a lazy fetch of a partial
clone over ``core.sshCommand``, a ``config.worktree`` or an included file carrying any of
those). So git runs here only for a repository whose own config is plain, judged by an
**allowlist**: the repository's config (local and worktree scopes, read with
``git config --list --show-scope`` and no ``--includes``, so an include is a key like any
other) may hold only the keys in :data:`ALLOWED_KEYS` / :data:`ALLOWED_SUBSECTION_KEYS`
(core format and line-ending flags, remotes' url/fetch, branches' upstream, user name and
e-mail, a few pull/push defaults). Any other key — a filter, an include, an extension
(``worktreeConfig``, ``partialClone``), a ``gpg.*`` program, ``core.sshCommand``, an alias,
a diff or merge driver — withholds the git part of the snapshot, and the snapshot says
which key did. Reading the config list itself runs nothing.

**Defence in depth** for the reads that then run: no system or global config, no terminal
prompt, no optional locks (``status`` does not write the index), no lazy fetch
(``GIT_NO_LAZY_FETCH``), every transport refused (``protocol.allow=never``), hooks,
fsmonitor, signatures, ``gpg.*`` programs, ``core.sshCommand`` and the external diff
overridden on the command line, submodules ignored, ``--no-textconv --no-ext-diff``, one
deadline for the whole snapshot (:data:`TOTAL_BUDGET`) and output read in a stream and
cut at :data:`MAX_OUTPUT`. While the owner restricts where programs may connect, git is also held
to that where this machine can hold a program (``security.child_network``), so a config that
changes between the check and the read reaches no refused address either. These are fixed reads
of the owner's project, never a command the model or the project chose, so they are not
``terminal.exec``; nothing runs while the e-stop is engaged.

**Data, not instructions.** Branch names are shown only when they are plain
(``[A-Za-z0-9._/@+-]``); a commit subject or a recipe string only when the
prompt-injection scanner passes it, single-line, printable and capped; the block sits in
the untrusted-data fence.

**Pinned per session**, as in Hermes: probed once for a session and project, then replayed
on every later prompt build, so the stable prompt tier stays cached. The header tells the
model to re-check with git before relying on it.
"""
from __future__ import annotations

import logging
import os
import re
import selectors
import shutil
import subprocess  # nosec B404 - fixed read-only git argv, see module doc
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger("jarvis.verify.workspace")

GIT_TIMEOUT = 3.0
TOTAL_BUDGET = 6.0
MAX_OUTPUT = 64_000
#: What `git config --list` may print: each local branch adds two or three settings, and thousands are ordinary.
MAX_CONFIG = 8_000_000
#: The project's changes, once its settings were checked. Many files with new timestamps take git seconds.
DIFF_SECONDS = 5.0
_SLOW = "git took too long there"
MAX_SESSIONS = 256
RECENT_COMMITS = 3
HEADER = "Workspace (snapshot at session start; re-check with git before acting on it):"
_SAFE_REF = re.compile(r"[A-Za-z0-9._/@+-]{1,120}")
_cache: OrderedDict[tuple[str, str], str] = OrderedDict()
_lock = threading.Lock()

#: Plain keys (``section.variable``, lower-case) a repository's config may hold.
ALLOWED_KEYS = frozenset({
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates",
    "core.ignorecase", "core.precomposeunicode", "core.symlinks", "core.autocrlf", "core.eol",
    "core.safecrlf", "core.quotepath", "core.checkstat", "core.trustctime",
    "extensions.objectformat", "init.defaultbranch", "user.name", "user.email",
    "pull.rebase", "pull.ff", "push.default", "push.autosetupremote", "fetch.prune", "color.ui",
})
#: ``section.<subsection>.variable`` keys allowed for any subsection.
ALLOWED_SUBSECTION_KEYS = frozenset({
    ("remote", "url"), ("remote", "fetch"), ("remote", "pushurl"), ("remote", "tagopt"), ("remote", "prune"),
    ("branch", "remote"), ("branch", "merge"), ("branch", "rebase"), ("branch", "pushremote"),
    ("branch", "description"),
})
_SCOPES = frozenset({"local", "worktree"})
#: ``git diff`` that shows the project's changes and starts nothing: no diff or text conversion
#: program, and no second git in a submodule (its pointer is still compared).
DIFF = ("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--submodule=short", "--ignore-submodules=dirty")
#: What that one may find in the config. A key is refused when git could start a program or fetch
#: for it, when it leads to another file or folder, and when neither Nerva nor git's own list of
#: settings (:func:`_foreign`) says what it does.
#: Sections of other git commands, or of a connection or a pager, which that one does not use.
_DIFF_SECTIONS = """
    add advice alias am apply attr author blame branch browser bundle checkout clean clone color column commit
    commitgraph committer completion credential credentialcache credentialstore difftool fastimport feature fetch
    format fsck fsmonitor gc gitcvs gitweb gpg grep gui guitool help http i18n imap index init instaweb interactive
    lfs log lsrefs mailinfo mailmap maintenance man merge mergetool notes pack pager pretty pull push rebase receive
    remote remotes repack rerere revert safe sendemail sequence showbranch sparse splitindex ssh stash status submodule tag
    tar transfer uploadarchive uploadpack uploadpackfilter url user versionsort web worktree"""
#: Single settings: of the core, the way a diff reads, and the format of the repository. The
#: programs among them (editor, pager, ssh, hooks) are of no use to it or overridden in ``_BASE``.
_DIFF_KEYS = """
    core.abbrev core.alternaterefscommand core.alternaterefsprefixes core.askpass core.attributesfile
    core.bigfilethreshold core.checkroundtripencoding core.commentchar core.commentstring core.commitgraph
    core.compression core.createobject core.deltabasecachelimit core.editor core.excludesfile
    core.filesreflocktimeout core.fscache core.fsmonitorhookversion core.fsync core.fsyncmethod
    core.fsyncobjectfiles core.gitproxy core.hidedotfiles core.hookspath core.ignorestat core.longpaths
    core.loosecompression core.maxtreedepth core.multipackindex core.notesref core.packedgitlimit
    core.packedgitwindowsize core.packedrefstimeout core.pager core.prefersymlinkrefs
    core.preloadindex core.protecthfs core.protectntfs core.restrictinheritedhandles core.sharedrepository
    core.sparsecheckout core.sparsecheckoutcone core.splitindex core.sshcommand core.unsetenvvars
    core.untrackedcache core.usereplacerefs core.warnambiguousrefs core.whitespace
    diff.algorithm diff.autorefreshindex diff.colormoved diff.colormovedws diff.context diff.dirstat diff.guitool
    diff.ignoresubmodules diff.indentheuristic diff.interhunkcontext diff.mnemonicprefix diff.noprefix
    diff.dstprefix diff.srcprefix diff.orderfile diff.relative diff.renamelimit diff.renames diff.statgraphwidth
    diff.statnamewidth diff.submodule diff.suppressblankempty diff.tool diff.trustexitcode diff.wordregex
    diff.wserrorhighlight
    extensions.compatobjectformat extensions.noop extensions.preciousobjects extensions.refstorage
    extensions.relativeworktrees extensions.worktreeconfig protocol.version"""
#: The same with a name in the middle: how a kind of file is compared, never a program for it.
_DIFF_DRIVER_KEYS = frozenset({"algorithm", "binary", "cachetextconv", "funcname", "wordregex", "xfuncname"})
#: ``remote.*`` that makes git fetch what is missing in the middle of a diff, or names a program for it.
_FETCHES = frozenset({"partialclonefilter", "promisor", "receivepack", "uploadpack", "vcs"})
#: How git's own config spells yes and no, an empty value included.
_BOOLEANS = frozenset({"", "false", "true", "no", "yes", "off", "on", "0", "1"})


def _env() -> dict[str, str]:
    return {
        "PATH": os.defpath + os.pathsep + "/usr/local/bin",
        "LC_ALL": "C",
        "HOME": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_PROTOCOL_FROM_USER": "0",
        "GIT_PAGER": "cat",
    }


_BASE = (
    "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
    "-c", "diff.external=", "-c", "core.pager=cat", "-c", "log.showSignature=false",
    "-c", "gpg.program=false", "-c", "gpg.ssh.program=false", "-c", "gpg.x509.program=false",
    "-c", "gpg.openpgp.program=false", "-c", "core.sshCommand=false", "-c", "protocol.allow=never",
    "-c", "credential.helper=", "--no-pager",
)


class _Budget:
    def __init__(self, seconds: float = TOTAL_BUDGET, each: float = GIT_TIMEOUT) -> None:
        self.deadline, self.each = time.monotonic() + seconds, each

    def left(self) -> float:
        return min(self.each, self.deadline - time.monotonic())

    def spent(self) -> bool:
        return self.deadline <= time.monotonic()


def git(root: Path, *args: str, budget: _Budget | None = None, require_complete: bool = False,
        env: dict[str, str] | None = None, limit: int | None = None) -> str | None:
    """Run one fixed read-only git command in *root*; its stdout (cut at *limit*, else
    :data:`MAX_OUTPUT`, read as a stream), or None on any failure or past the deadline."""
    from agents.core.security import child_network

    limit = limit or MAX_OUTPUT
    budget = budget or _Budget(GIT_TIMEOUT)
    if budget.left() <= 0:
        return None
    env = env or _env()
    program = "git"
    if os.name != "nt" and shutil.which("git", path=env.get("PATH")) is None:
        program = shutil.which("git") or "git"  # Homebrew and Nix keep it elsewhere
    argv = [program, *_BASE, *args]
    try:
        proc = child_network.popen_own("git", argv, cwd=str(root), env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    output = bytearray()
    reader = None
    try:
        assert proc.stdout is not None  # nosec B101 - Popen with stdout=PIPE always sets it
        if os.name == "nt":
            # Windows cannot select() a pipe. Read at most the cap plus one byte.
            done = threading.Event()
            errors: list[OSError] = []

            def pump() -> None:
                try:
                    while len(output) <= limit:
                        chunk = os.read(proc.stdout.fileno(), min(65536, limit + 1 - len(output)))
                        if not chunk:
                            break
                        output.extend(chunk)
                except OSError as exc:
                    errors.append(exc)
                finally:
                    done.set()

            reader = threading.Thread(target=pump, daemon=True)
            reader.start()
            if not done.wait(max(0.0, budget.left())):
                raise subprocess.TimeoutExpired(argv, GIT_TIMEOUT)
            if errors:
                raise errors[0]
        else:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    left = budget.left()
                    if left <= 0:
                        raise subprocess.TimeoutExpired(argv, GIT_TIMEOUT)
                    if not selector.select(left):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > limit:
                        break
        if budget.left() <= 0:
            return None
        if len(output) > limit:
            return None if require_complete else output[:limit].decode("utf-8", errors="replace")
        code = proc.wait(timeout=max(0.05, budget.left()))
        if budget.left() <= 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if proc.poll() is None:
            with suppress(OSError):  # the child may exit between poll() and kill()
                proc.kill()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
        if reader is not None:
            reader.join(timeout=0.5)
    if code != 0:
        return None
    return output[:limit].decode("utf-8", errors="replace")


def _config(root: Path, budget: _Budget | None, env: dict[str, str] | None = None) -> list[tuple[str, str, str]] | None:
    """``(scope, key, value)`` of each setting git would use in *root*, without Nerva's overrides."""
    listed = git(root, "config", "--list", "--show-scope", "-z", budget=budget, require_complete=True, env=env,
                 limit=MAX_CONFIG)
    if listed is None:
        return None
    fields = listed.split("\0")
    # ``-z --show-scope``: ``<scope>\0<key>\n<value>\0`` per entry.
    entries = ((scope, *entry.partition("\n")[::2]) for scope, entry in zip(fields[0::2], fields[1::2], strict=False))
    return [entry for entry in entries if entry[0] != "command"]


def _split(key: str) -> tuple[str, str, str]:
    """``section.any name.variable`` in its parts; git ignores the case of the first and the last."""
    first, _, tail = key.partition(".")
    sub, _, var = tail.rpartition(".")
    return first.lower(), sub, var.lower()


def _sets(key: str) -> str:
    section, _sub, var = _split(key)
    return f"its git config sets {(key if _SAFE_REF.fullmatch(key) else f'{section}.….{var}')[:80]}"


def _plain(key: str) -> bool:
    section, sub, var = _split(key)
    return (section, var) in ALLOWED_SUBSECTION_KEYS if sub else f"{section}.{var}" in ALLOWED_KEYS


def config_refusal(root: Path, budget: _Budget | None = None) -> str | None:
    """Why the repository's config is not plain (the first key outside the allowlist,
    case preserved), or None when every key is allowed. An unreadable config refuses."""
    entries = _config(root, budget)
    if entries is None:
        return "its git config could not be read"
    for scope, key, _value in entries:
        if scope not in _SCOPES:
            return f"a {scope or 'unknown'}-scope setting ({key[:60]})"
        if not _plain(key):
            return _sets(key)
    return None


def project_diff(root: Path, *args: str, limit: int) -> tuple[str | None, str]:
    """``(the project's changes, "")``, or ``(None, why not)``. *args* follow :data:`DIFF`.

    Programs write in the project, so its config is checked first; what is allowed there is in
    :data:`_DIFF_KEYS` and next to it. A setting that no git command of this kind uses is no reason."""
    budget = _Budget()
    with tempfile.TemporaryDirectory(prefix="nerva-git-") as folder:
        env = _with_config(Path(folder) / "owner", _owner_settings(root, budget))
        entries = _config(root, budget, env)
        if entries is None:
            return None, _SLOW if budget.spent() else "its git config could not be read"
        for scope, key, value in entries:
            if scope == "global":
                continue  # what was just written for the owner
            why = _diff_refusal(root, key, value, budget, env) if scope in _SCOPES else "from outside the repository"
            if why:
                return None, _SLOW if budget.spent() else f"{_sets(key)}, {why}"
        reading = _Budget(DIFF_SECONDS, each=DIFF_SECONDS)
        text = git(root, *DIFF, *args, budget=reading, limit=limit, env=env)
        if text is not None:
            return text, ""
        if reading.spent():
            return None, _SLOW
        # Asking where the repository is starts nothing, whoever owns it.
        where, anyone = ("rev-parse", "--git-dir"), _with_config(Path(folder) / "anyone", [("safe.directory", "*")])
        if git(root, *where, env=env) is None and git(root, *where, env=anyone) is not None:
            return None, ("git does not read it, because the folder belongs to another user of this machine; "
                          "add it to safe.directory in your own git config if you trust it")
    return None, "not a git repository or diff failed"


def _diff_refusal(root: Path, key: str, value: str, budget: _Budget, env: dict[str, str]) -> str | None:
    """Why this setting of the repository keeps Nerva from running ``git diff`` there, or None."""
    section, sub, var = _split(key)
    runs = "which can make git run a program"
    if section in ("include", "includeif"):
        return "which brings in the settings of another file"
    if section == "filter" or (section, var) in {("diff", "command"), ("diff", "textconv")} or key.lower() == "diff.external":
        return runs
    if (section == "remote" and var in _FETCHES) or (section, var) in {("extensions", "partialclone"), ("protocol", "allow")}:
        return "which can make git connect to another place"
    if key.lower() == "core.fsmonitor":
        return None if value.strip().lower() in _BOOLEANS else runs
    if key.lower() == "core.worktree":
        return None if _is_its_own_folder(root, budget, env) else "which leads to another folder"
    if (_plain(key) or section in _DIFF_SECTIONS.split() or (not sub and f"{section}.{var}" in _DIFF_KEYS.split())
            or (sub and section == "diff" and var in _DIFF_DRIVER_KEYS) or _foreign(root, section, budget)):
        return None
    return "a setting Nerva does not know, and it runs git only with settings it knows to be harmless"


def _is_its_own_folder(root: Path, budget: _Budget, env: dict[str, str]) -> bool:
    """git finds the folder it was found in, as in the checkout of a submodule, and no other."""
    found = next((folder for folder in (root, *root.parents) if (folder / ".git").exists()), None)
    top = (git(root, "rev-parse", "--show-toplevel", budget=budget, env=env) or "").removesuffix("\n")
    return found is not None and bool(top) and Path(top).resolve() == found.resolve()


_sections: dict[tuple, frozenset[str]] = {}


def _this_git() -> tuple:
    """The git program as it is now: after an update its sections are asked for again."""
    program = shutil.which("git", path=_env().get("PATH")) or shutil.which("git") or "git"
    try:
        found = os.stat(program)
    except OSError:
        return (program,)
    return (program, found.st_mtime_ns, found.st_size, found.st_ino)


def _foreign(root: Path, section: str, budget: _Budget) -> bool:
    """A section that this git does not have, so it is another tool's own and git passes over it.
    git is asked for its list once: some tools write a setting of their own per branch."""
    program = _this_git()
    if program not in _sections:
        listed = git(Path(root.anchor or os.sep), "help", "--config", budget=budget, require_complete=True) or ""
        found = frozenset(line.partition(".")[0].lower() for line in listed.splitlines() if "." in line)
        if not {"core", "diff", "filter", "include"} <= found:
            return False
        _sections[program] = found
    return section not in _sections[program]


def _owner_settings(root: Path, budget: _Budget) -> list[tuple[str, str]]:
    """What the owner's own git config says about reading this folder: the line endings and long
    paths (Git for Windows sets them for the whole machine; without them a file reads as changed in
    every line, or as gone) and the folders of other users they trust. Reading it runs nothing."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    listed = git(root, "config", "--show-scope", "-z", "--get-regexp",
                 r"^(core\.(autocrlf|longpaths)|safe\.directory)$", budget=budget, env=env) or ""
    fields = listed.split("\0")
    # Not the repository's own: it cannot vouch for itself, and git reads the rest there anyway.
    entries = [entry.partition("\n") for scope, entry in zip(fields[0::2], fields[1::2], strict=False) if scope not in _SCOPES]
    # A key that stands alone in the file means true.
    return [(key, os.path.expanduser(value) if equals else "true") for key, equals, value in entries]


def _with_config(path: Path, settings: list[tuple[str, str]]) -> dict[str, str]:
    """git's environment with these as its global config, the one place where each version of git
    looks for ``safe.directory``."""
    lines = []
    for key, value in settings:
        section, _, name = key.partition(".")
        quoted = value.replace("\\", "\\\\").replace('"', '\\"')
        if value.isprintable():
            lines.append(f'[{section}]\n\t{name} = "{quoted}"\n')
    path.write_text("".join(lines), encoding="utf-8")
    return {**_env(), "GIT_CONFIG_GLOBAL": str(path)}


def _ref(value: str) -> str:
    return value if _SAFE_REF.fullmatch(value or "") else "(name withheld)"


def safe_text(text: object, cap: int = 72) -> str | None:
    """*text* as one printable line, capped, or None when it is empty, carries a fence
    marker or the prompt-injection scanner flags it."""
    from agents.core.security.quarantine import (
        _FENCE_MARKER_TOKENS,
        detect_injection_normalized,
        strip_invisible,
    )

    if not isinstance(text, str):
        return None
    raw = strip_invisible(text)
    if "\n" in raw.strip() or "\r" in raw.strip() or any(token in raw for token in _FENCE_MARKER_TOKENS):
        return None
    clean = "".join(ch for ch in raw if ch.isprintable()).strip()
    if not clean or len(clean) > cap or "`" in clean or detect_injection_normalized(clean):
        return None
    return clean


def _subject(text: str) -> str | None:
    return safe_text(text[:200].strip()[:72] if isinstance(text, str) else text, 72)


def parse_status(porcelain: str) -> tuple[dict[str, str], dict[str, int]]:
    """``git status --porcelain=v2 --branch`` → branch facts and counts (Hermes ``_parse_status``)."""
    branch: dict[str, str] = {}
    counts = {"staged": 0, "modified": 0, "untracked": 0, "conflicts": 0}
    for line in porcelain.splitlines():
        if line.startswith(("# branch.head", "# branch.upstream")):
            parts = line.split(maxsplit=2)
            if len(parts) == 3:
                branch[parts[1].removeprefix("branch.")] = parts[2]
        elif line.startswith("# branch.ab"):
            parts = line.split()
            if len(parts) == 4:
                branch["ahead"], branch["behind"] = parts[2].lstrip("+"), parts[3].lstrip("-")
        elif line.startswith(("1 ", "2 ")):
            fields = line.split(maxsplit=2)
            if len(fields) >= 2 and len(fields[1]) == 2:
                counts["staged"] += fields[1][0] != "."
                counts["modified"] += fields[1][1] != "."
        elif line.startswith(("u ", "? ")):
            counts["conflicts" if line[0] == "u" else "untracked"] += 1
    return branch, counts


def git_lines(root: Path) -> list[str]:
    """The git part of the snapshot ([] outside a repository or when git is unavailable)."""
    from agents.core import estop

    if estop.is_engaged():
        return ["- Git: not read while the emergency stop is engaged"]
    budget = _Budget()
    refused = config_refusal(root, budget)
    if refused is not None:
        return [f"- Git: not read ({refused}; Nerva runs git only on a repository whose config "
                "cannot make it run a program)"]
    lines: list[str] = []
    status = git(root, "status", "--porcelain=v2", "--branch", "--ignore-submodules=all",
                 "--untracked-files=normal", "--no-renames", budget=budget)
    if status is not None:
        branch, counts = parse_status(status)
        head = branch.get("head", "")
        if head == "(detached)":
            lines.append("- Branch: (detached HEAD)")
        elif head:
            upstream = f" -> {_ref(branch['upstream'])}" if branch.get("upstream") else ""
            ahead, behind = branch.get("ahead", "0"), branch.get("behind", "0")
            ab = f" (ahead {int(ahead)}, behind {int(behind)})" if (
                upstream and ahead.isdigit() and behind.isdigit() and (ahead, behind) != ("0", "0")) else ""
            lines.append(f"- Branch: {_ref(head)}{upstream}{ab}")
        dirty = [f"{n} {label}" for label, n in counts.items() if n]
        lines.append(f"- Status: {', '.join(dirty) if dirty else 'clean'}")
        stat = git(root, "diff", "HEAD", "--shortstat", "--no-textconv", "--no-ext-diff",
                   "--ignore-submodules=all", budget=budget)
        if stat and stat.strip():
            lines.append(f"- Uncommitted diff: {' '.join(stat.split())[:160]}")
    git_dir = git(root, "rev-parse", "--path-format=absolute", "--git-dir", budget=budget)
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir", budget=budget)
    if git_dir and common and Path(git_dir.strip()).resolve() != Path(common.strip()).resolve():
        lines.append("- Worktree: linked (git state is shared with the primary checkout; changes here do "
                     "not touch it)")
    recent = git(root, "log", f"-{RECENT_COMMITS}", "--no-color", "--no-show-signature", "--pretty=%h %s",
                 budget=budget)
    if recent:
        shown = []
        for row in recent.splitlines():
            short, _, subject = row.partition(" ")
            if not re.fullmatch(r"[0-9a-f]{4,40}", short):
                continue
            safe = _subject(subject)
            shown.append(f"    {short} {safe}" if safe else f"    {short} (subject withheld)")
        if shown:
            lines.extend(["- Recent commits:", *shown])
    return lines


def snapshot(root: Path, *, git_repo: bool, facts=None, recipe=None, evidence_status: str | None = None) -> str:
    """The snapshot block for *root* (not fenced; :func:`session_block` fences it)."""
    lines = [HEADER, f"- Root: {root}"]
    if git_repo:
        lines.extend(git_lines(root))
    if facts is not None:
        if facts.manifests:
            managers = f" ({'/'.join(facts.package_managers)})" if facts.package_managers else ""
            lines.append(f"- Project: {', '.join(facts.manifests[:6])}{managers}")
        if facts.verify_commands:
            lines.append(f"- Verify: {'; '.join(facts.verify_commands)}")
        if facts.context_files:
            lines.append(f"- Context files: {', '.join(facts.context_files)}")
    if recipe is not None:
        # A committed .hermes/environment.json is the project's text: sanitised like a subject.
        name = safe_text(getattr(recipe, "name", None), 60) or "(name withheld)"
        start_cmd = getattr(recipe, "start", None)
        start = ""
        if start_cmd:
            shown = safe_text(start_cmd, 120)
            start = (f"; start command {shown!r} (shown, never run by /verify)" if shown
                     else "; start command withheld")
        lines.append(f"- Run recipe: {name}{start}")
    if evidence_status:
        lines.append(f"- Verification at session start: {evidence_status}")
    return "\n".join(lines)


def session_block(session: str, root: Path, builder) -> str:
    """The pinned snapshot for (*session*, *root*): built once by *builder()*, replayed after."""
    key = (session_key(session), str(root))
    with _lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
            return cached
    block = builder()
    with _lock:
        _cache[key] = block
        while len(_cache) > MAX_SESSIONS:
            _cache.popitem(last=False)
    return block


def session_key(session: object) -> str:
    """The cache key for a session id: an empty one is the hub's ``default`` session."""
    return str(session or "") or "default"


def cached(session: str, root: Path) -> str | None:
    with _lock:
        return _cache.get((session_key(session), str(root)))


def forget(session: str | None = None) -> None:
    with _lock:
        if session is None:
            _cache.clear()
        else:
            for key in [k for k in _cache if k[0] == session_key(session)]:
                del _cache[key]


__all__ = ["ALLOWED_KEYS", "ALLOWED_SUBSECTION_KEYS", "DIFF", "HEADER", "cached", "config_refusal", "forget", "git", "git_lines",
           "parse_status", "project_diff", "safe_text", "session_block", "session_key", "snapshot"]
