"""Terminal commands that run without asking, one narrow class at a time (H482).

Every ``terminal_run`` asks. A *command rule* is the owner's standing answer to one class of
them: ``cargo test *`` for one agent, on one target, in one folder, until it is revoked. This
module decides three things and stores none of them (``PermissionLedger`` does):

* which patterns may be a rule at all (:func:`parse_pattern`),
* whether a command is covered by one (:meth:`CommandRules.allow`, and again as it runs),
* which rules the owner's own approvals suggest (:meth:`CommandRules.suggestions`).

**A rule comes only from the owner.** Asking for one, by hand or from a suggestion, files a
``permission.grant`` card that says the pattern, the target, the agent and the folder in full;
only a person's approval of that card writes the row (``PermissionLedger.apply_grant``).
Suggestions are read when someone looks at them. Nothing is filed by itself.

**What a pattern is.** One plain command: a program by its bare name and its words. The only
wildcard is a last word ``*``. It stands for further words that are not options and that name
nothing outside the folder. So an option, the usual way to make a program run something else
(``-c``, ``--eval``, ``-exec``), is covered only when it is written in the rule, and the ones
known to do that cannot be written at all. Shell syntax outside quotes (``;``, ``|``, ``$()``,
a redirection) is never covered, while a quoted ``'^a(b|c)$'`` is one ordinary word.

**What can never be a rule**, however often it was approved: a shell, a wrapper that runs
another command, a program that administers the computer, one that removes, sends or fetches
data, an editor or a database client; a command whose words delete, reset, publish or reconfigure; and
everything the terminal warnings (``terminal_consent_categories``), the hardline list or the
owner's own deny patterns name. Those lists are not complete and need not be: what they miss
still needs an owner who read the card.

**Who it works for.** A turn the owner's own message started on the web, the desktop or the
CLI, in a conversation the hub knows is clean, with the approval mode on ``auto`` and the
Action Kernel on. A sub-agent, a scheduled job, a loop, a Telegram chat, a board task and
anything that read text from outside ask as before. At most eight actions a minute run
without asking, file edits included. The command is still a durable task that crosses the
kernel and every terminal check, and the rule is read again at the moment it runs.
"""

from __future__ import annotations

import logging
import re
import shlex
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from agents.core.action_origin import DEFAULT_ACTION_ORIGIN, current_action_origin
from agents.core.approval_outcomes import current_approval_turn
from agents.core.learning.memory_proposals import TRUST_CLEAN, turn_read_unproven
from agents.core.permission_ledger import (
    COMMAND_RULE,
    KIND,
    PermissionLedger,
    PermissionRequestError,
    terms_key,
    valid_command_rule_terms,
)
from agents.core.security.log_redaction import scrub_record

from .chat_edits import OWNER_KEY

logger = logging.getLogger("jarvis.autonomy.command_rules")

#: How a task a rule let through is marked. Neither word is a person's decision.
DECIDER, DECISION = "command_rule", "command-rule"
#: Who closes a card when the import that filed it is undone. Not an answer to the rule (H642).
IMPORT_UNDONE = "import_undo"
TASK_KIND = "toolrpc.terminal_run"
#: The longest a terminal command may run (``terminal_contract.MAX_TIMEOUT_S``).
RUN_WAIT_SECONDS = 600.0
#: Approvals of one class before it is suggested, and how much history is read for it.
SUGGEST_AFTER, HISTORY = 3, 1000
#: Where a program's own file normally is. A yes or a no to ``/usr/bin/git push`` counts for
#: ``git push`` when a rule is suggested; a rule in force covers only the name as it is written.
STANDARD_FOLDERS = ("/bin/", "/usr/bin/", "/usr/local/bin/", "/opt/homebrew/bin/")
_MAX_TITLE = 380   # `nerva approvals list` shows 400 characters of a title

#: Why a pattern or a request is refused, in words for the owner.
REFUSALS = {
    "unavailable": "The permission ledger or the task queue is not running; restart the hub.",
    "pattern_shape": ("Write one plain command: a program by its name (not a path), then its words. No ; | & > $ "
                      "or other shell syntax outside quotes, and no accented letters."),
    "star_place": "The * may only be the last word, on its own.",
    "star_too_wide": "That * would choose what is run or fetched. Write the next word too, then *.",
    "program_never": ("That program can run other commands, change this computer, or remove, send or fetch data. "
                      "It always asks."),
    "option_never": "An option in it runs other code, or forces or deletes something. It always asks.",
    "word_never": "It deletes, resets, publishes or reconfigures something. It always asks.",
    "flagged": "The terminal warnings or your own deny patterns name this command. It always asks.",
    "holds_key": "It looks like it holds a key or a password. It always asks.",
    "target_unavailable": "That target is off, unknown, or not open to that agent.",
    "folder_invalid": "That folder does not exist or is outside the terminal's folders.",
    "too_long": "That is too long to show whole on a card. Use a shorter command or folder.",
    "already_active": "A rule for exactly this is already in force.",
    "already_waiting": "A request for exactly this is already waiting for your answer.",
    "refused": "The request was refused by the permission rules.",
}

#: Why a rule in force covers nothing right now.
PAUSED = {
    "mode": "the approval mode is not auto",
    "kernel": "the Action Kernel is off",
    "target": "the target changed since you approved it",
    "folder": "its folder is gone",
    "pattern": "the pattern is no longer allowed",
}


class CommandRuleRefused(ValueError):
    """A rule that cannot be asked for; ``reason`` is a key of :data:`REFUSALS`."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason if reason in REFUSALS else "refused"
        super().__init__(detail or REFUSALS[self.reason])


# ── what can never be a rule ─────────────────────────────────────────────────


def _words(*lists: str) -> frozenset[str]:
    return frozenset(" ".join(lists).split())


# (A program whose own name ends in "sh" counts as a shell too, see ``_never_program``.)
_SHELLS = ("sh bash dash zsh ksh mksh pdksh oksh loksh ash fish tcsh csh yash posh rbash pwsh xonsh osh ysh hush "
           "nu elvish rc busybox toybox cmd powershell wsl command.com")
_WRAPPERS = ("sudo doas su runuser pkexec run0 env nice ionice nohup setsid xargs parallel time timeout stdbuf watch "
             "command exec eval source builtin alias trap entr script expect screen tmux at batch crontab chroot "
             "unshare nsenter flock gosu byobu zellij dtach nodemon concurrently watchexec cargo-watch "
             "systemd-run start-stop-daemon ld.so strace ltrace gdb lldb valgrind perf rlwrap "
             "taskset chrt setpriv setarch prlimit numactl fakeroot fakechroot proot bwrap firejail unbuffer hyperfine "
             "dbus-run-session faketime torsocks proxychains ccache sccache distcc wine nix-shell npm-run-all "
             "start runas wscript cscript mshta rundll32 regsvr32 osascript open xdg-open")
_ROOT = ("systemctl service launchctl initctl mount umount fdisk parted sfdisk gdisk mkswap swapoff swapon losetup "
         "cryptsetup lvm vgremove lvremove pvremove zpool zfs btrfs mdadm iptables ip6tables nft ufw firewall-cmd "
         "netsh useradd userdel usermod groupadd groupdel passwd chpasswd visudo modprobe insmod rmmod sysctl "
         "setenforce shutdown reboot halt poweroff init telinit kexec grub-install efibootmgr hwclock apt apt-get "
         "aptitude dpkg yum dnf rpm pacman apk zypper snap flatpak brew port winget choco scoop msiexec reg regedit "
         "sc schtasks bcdedit diskpart format wmic dism takeown icacls cacls defaults diskutil csrutil spctl "
         "docker podman nerdctl lxc lxd incus virsh qemu")
#: Programs that act for the owner or start another agent. `nerva` could answer its own cards.
_AGENTS = "nerva hermes claude codex gemini aider opencode goose cursor-agent copilot ollama llm printenv"
_REMOVES = ("rm rmdir unlink shred wipe wipefs srm dd truncate del erase rd fallocate kill killall pkill skill xkill "
            "taskkill chmod chown chgrp chattr setfacl ln mv cp install tee sponge rename mkfifo mknod")
_MOVES_DATA = ("curl wget aria2c http https xh ftp sftp scp ssh rsync rclone nc ncat netcat socat telnet mail "
               "sendmail mutt aws gcloud az gsutil doctl heroku fly vercel netlify terraform tofu pulumi ansible "
               "ansible-playbook kubectl helm gh glab restic borg gpg openssl ssh-keygen ssh-add pass op bw vault")
_RUNS_TEXT = ("awk gawk mawk nawk sed ed ex vi vim nvim view emacs nano pico less more most man psql mysql mariadb "
              "sqlplus sqlite3 duckdb mongosh mongo redis-cli osql sqlcmd m4 bc dc gnuplot octave r rscript jshell irb "
              "ipython jupyter tclsh wish osacompile")
NEVER_PROGRAMS = _words(_SHELLS, _WRAPPERS, _ROOT, _REMOVES, _MOVES_DATA, _RUNS_TEXT, _AGENTS)

#: Interpreters: only these options, and never text to evaluate.
_INTERPRETERS = _words("python py pypy perl ruby node nodejs deno bun php lua luajit java "
                       "ts-node tsx guile julia elixir")
_INTERPRETER_OPTIONS = _words("-m -u -B -I -s -E -O -OO -v -V -q --version --test --check -jar")
_EVALUATING_MODULES = _words("timeit code pdb runpy idlelib")
#: Their first word is a bunch of options without a dash, and ``I`` and ``F`` run a program.
_TARS = _words("tar gtar bsdtar")
#: Programs whose first word chooses what is run, so a * may not stand for it.
_LAUNCHERS = _INTERPRETERS | _words(
    "git npx uvx uv pipx pip npm pnpm yarn corepack make gmake cmake ninja just task rake go "
    "poetry pdm hatch rye tox nox pre-commit mise asdf direnv nix dotnet mvn gradle gradlew bazel ant sbt "
    "composer bundle gem conda mamba bunx pnpx mix dart flutter swift scala kotlin groovy clojure "
    "runghc ghci sbcl flask uvicorn gunicorn streamlit") | _TARS
#: Names on the list above that are ordinary subcommands too (``npm install``, ``npm run watch``).
_ORDINARY_WORDS = _words("install watch open start view time command service script source code format "
                         "http https port pass snap link")
#: Words after which the next one is the thing that runs, or that fetch, publish or reconfigure.
_RUNNING_WORDS = _words("run r run-script exec x dlx tool foreach compose")
_REACHING_WORDS = _RUNNING_WORDS | _words(
    "install i add ci get update upgrade login logout token set hook hooks remote clone submodule plugin link apply "
    "import load")
#: Options whose next word is their value, not what is run: ``uv run --with x *``.
_VALUE_OPTIONS = _words("--with --with-requirements --with-editable --python --package --project --extra --group "
                        "--env-file --directory --prefix --workspace --filter --cwd -p -w")
#: Words that delete, reset, publish or reconfigure. Never in a rule, and never let through by a *.
_NEVER_WORDS = _words(
    "delete del rm rmi rmdir remove destroy prune purge uninstall unpublish drop reset clean clear wipe erase kill "
    "stop down revoke expire format truncate shutdown reboot checkout restore filter-branch filter-repo gc nuke "
    "alias unlink yank publish deploy release upload config foreach")
_NEVER_OPTIONS = ("--eval", "--exec", "--command", "--config-env", "--exec-path", "--upload-pack", "--receive-pack",
                  "--to-command", "--use-compress-program", "--compress-program", "--rsh", "--checkpoint-action",
                  "--pager", "--open-files-in-pager", "--ext-diff", "--init-command", "--require", "--import",
                  "--loader", "--force", "--delete", "--hard", "--purge", "--prune", "--mirror", "--remove",
                  "--overwrite", "--privileged", "--no-verify", "--unsafe-perm", "--extcmd", "--output")
_GIT_SHORT = _words("-f -x -O")     # force, run after each commit, open in a program
_NEVER_SHORT = _words("-c -C -e -D -exec -execdir -ok -okdir -delete -toolexec")

_PROGRAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}\Z")
_PLAIN = re.compile(r"[A-Za-z0-9_@%+=:,./-]\Z")
_SUBCOMMAND = re.compile(r"[a-z][a-z0-9:_-]*\Z")
_LONE_COLON = re.compile(r"(?<!:):(?!:)")


def plain_words(command: object) -> tuple[str, ...] | None:
    """The words of one simple command, or ``None`` when a shell would do more with it than
    split it. Quotes are read as a shell reads them: what stands in single quotes is text, and
    in double quotes too unless it holds ``$``, a backquote or a backslash."""
    if not isinstance(command, str) or not command.strip() or len(command) > 4000 or not command.isascii():
        return None
    quote = ""
    for char in command:
        if quote:
            if char == quote:
                quote = ""
            elif not char.isprintable() or (quote == '"' and char in '$`\\!'):
                return None
        elif char in "'\"":
            quote = char
        elif char != " " and _PLAIN.match(char) is None:
            return None
    if quote:
        return None
    try:
        words = tuple(shlex.split(command, posix=True))
    except ValueError:
        return None
    return words if words and all(words) else None


def alike_words(command: object) -> tuple[str, ...] | None:
    """:func:`plain_words`, the same for every spelling of one command: a program written with
    the path of its standard folder is read by its name."""
    words = plain_words(command)
    if words is None:
        return None
    folder, slash, name = words[0].rpartition("/")
    return (name, *words[1:]) if slash and name and folder + slash in STANDARD_FOLDERS else words


def _program(word: str) -> str:
    """The program's name as the lists spell it: lower case, no ``.exe``, no version."""
    name = re.sub(r"\.(exe|cmd|bat|com|ps1)\Z", "", word.lower())
    return re.sub(r"(?<=[a-z])[-.\d]+\Z", "", name) or name


def _never_program(word: str, *, first: bool = True) -> bool:
    """Whether *word* names a program that always asks: one listed, or any kind of shell. Past
    the first word an ending in "sh" says little: ``git push`` and ``npm run refresh`` have it."""
    if not first and "bin/" in word:
        word = word.rsplit("/", 1)[-1]
    name = _program(word)
    return (bool({name, word.lower(), name.split(".")[0]} & NEVER_PROGRAMS)
            or name.endswith("sh" if first else ".sh")
            or name.startswith(("mkfs", "fsck", "pg_", "mysql", "aws-", "ssh-")))


def _started(words: tuple[str, ...]) -> list[tuple[str, ...]]:
    """The commands inside a launcher's words that start a launcher too: ``python a.py`` in
    ``uv run python a.py``. git starts one only after its word ``run``."""
    program = _program(words[0])
    if program not in _LAUNCHERS or program == "git" and "run" not in words:
        return []
    names = [_program(word.rsplit("/", 1)[-1]) for word in words]
    after = words.index("run") if program == "git" else 0
    return [(name, *words[index + 1:]) for index, name in enumerate(names)
            if index > after and name in _LAUNCHERS]


def _option_never(program: str, words: tuple[str, ...]) -> bool:
    interpreter = program in _INTERPRETERS
    if program in _TARS and words[1:] and set(words[1]) & {"I", "F"} and not words[1].startswith("--"):
        return True
    for index, word in enumerate(words[1:], start=1):
        if not word.startswith("-") or word in {"-", "--"}:
            interpreter = False        # what follows are the script's own words
            continue
        name = word.split("=", 1)[0]
        if (interpreter and name not in _INTERPRETER_OPTIONS
                or program in _TARS and not name.startswith("--") and set(name) & {"I", "F"}
                or program == "git" and (index == 1 and word != "--no-pager" or name in _GIT_SHORT)
                or name in _NEVER_SHORT
                or name.startswith(_NEVER_OPTIONS)
                # git takes a long option by its first letters.
                or program == "git" and len(name) > 3 and any(o.startswith(name) for o in _NEVER_OPTIONS)):
            return True
    return False


def words_refusal(words: tuple[str, ...]) -> str | None:
    """Why *words*, a rule's own or a command's, can never run without asking, or ``None``."""
    if _PROGRAM.match(words[0]) is None:
        return "pattern_shape"
    for command in (words, *_started(words)):
        reason = _command_refusal(command)
        if reason is not None:
            return reason
    # What a launcher starts is held to the same list: `uv run bash x`, `npx nodemon`.
    program = _program(words[0])
    named = [word for word in words[1:] if not word.startswith("-")]
    if program in _LAUNCHERS and any(
            _never_program(word, first=False) for word in (named[:3] if program == "git" else named)
            if word.lower() not in _ORDINARY_WORDS):
        return "program_never"
    return None


def _command_refusal(words: tuple[str, ...]) -> str | None:
    """The same for one command, whatever it may start."""
    program = _program(words[0])
    if _never_program(words[0]):
        return "program_never"
    if _option_never(program, words):
        return "option_never"
    named = [word.lower() for word in words[1:] if not word.startswith("-")][:3]
    if any(set(re.split(r"[:=]", word)) & _NEVER_WORDS for word in named):
        return "word_never"
    if program == "git" and any(word[0] in ":+" for word in words[1:]):
        return "word_never"      # `git push origin :main` deletes a branch, `+main` overwrites it
    # `python -m agents.cli` is `nerva` by another name, and so is the path of its file.
    if program in _INTERPRETERS and named and (
            named[0] in _EVALUATING_MODULES or re.match(r"(\./)*agents", named[0])
            or re.search(r"(\A|[./])nerva(\.|\Z)", named[0])):
        return "program_never"
    return None


def star_word(word: str, folder: Path | None = None) -> bool:
    """Whether a ``*`` may stand for *word*: not an option, not an assignment, an address or a
    response file, no word that fetches, publishes or runs, and no path that leaves the folder
    or is hidden. With *folder* (a folder of this computer) links are followed too."""
    if not word or word.lower() in _REACHING_WORDS | _NEVER_WORDS:
        return False
    if word == "--":
        return True
    if (word[0] in "-+:@~!%/\\" or "=" in word or "\\" in word or "://" in word or _LONE_COLON.search(word)
            or re.match(r"[a-z+]+::", word)):
        return False
    if any(part.startswith(".") and part != "." for part in word.split("/")):
        return False
    if folder is not None:
        try:
            named = (folder / word).resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        return named == folder or folder in named.parents
    return True


@dataclass(frozen=True)
class Pattern:
    """One parsed rule pattern: its literal words, and whether a ``*`` follows them."""

    head: tuple[str, ...]
    star: bool

    def __str__(self) -> str:
        return shlex.join(self.head) + (" *" if self.star else "")

    def matches(self, words: tuple[str, ...], folder: Path | None = None) -> bool:
        size = len(self.head)
        if words[:size] != self.head:
            return False
        rest = words[size:]
        return all(star_word(word, folder) for word in rest) if self.star else not rest


def _star_allowed(head: tuple[str, ...]) -> bool:
    return all(_star_follows(command) for command in (head, *_started(head)))


def _star_follows(head: tuple[str, ...]) -> bool:
    named = [word for word in head[1:] if not word.startswith("-")]
    chosen = [word for before, word in zip(head, head[1:], strict=False)
              if not word.startswith("-") and before not in _VALUE_OPTIONS]
    if _program(head[0]) == "git" and named[:1] == ["add"]:
        return True              # it adds files of the folder, not a package
    if ({word.lower() for word in (*named[-1:], *chosen[-1:])} & _RUNNING_WORDS
            or {word.lower() for word in named} & (_REACHING_WORDS - _RUNNING_WORDS)):
        return False             # it would choose what runs, or what is fetched
    return bool(chosen) or _program(head[0]) not in _LAUNCHERS


def parse_pattern(text: object) -> Pattern:
    """The rule *text* writes, or :class:`CommandRuleRefused` with why it may not be one."""
    raw = text.strip() if isinstance(text, str) else ""
    star = raw.endswith(" *")
    words = plain_words(raw[:-2] if star else raw)
    if words is None:
        unquoted = re.sub(r"'[^']*'|\"[^\"]*\"", "", raw[:-2] if star else raw)
        raise CommandRuleRefused("star_place" if "*" in unquoted and plain_words(unquoted.replace("*", "x"))
                                 else "pattern_shape")
    reason = words_refusal(words)
    if reason is None and star and not _star_allowed(words):
        reason = "star_too_wide"
    if reason is None and _flagged(shlex.join(words)):
        reason = "flagged"
    if reason is None and _holds_key(shlex.join(words)):
        reason = "holds_key"
    if reason is not None:
        raise CommandRuleRefused(reason)
    return Pattern(words, star)


def _holds_key(text: str) -> bool:
    return scrub_record(text) != text


def _flagged(command: str, home: str | None = None) -> bool:
    """Whether a terminal warning, the hardline list or the owner's deny patterns name it."""
    from .smart_approvals import smart_policy
    from .terminal_consent_categories import terminal_consent_categories

    return (terminal_consent_categories(command, resolved_user_home=home) != ()
            or not smart_policy().command_allowed(command))


def suggested_head(words: tuple[str, ...]) -> tuple[str, ...]:
    """The part of a command that says what it does: the program, its options, its subcommand
    (and what that one runs, for ``npm run test``) and the options right after it."""
    size, named = 1, 0
    while size < len(words):
        word = words[size]
        if not (word.startswith("-") and word != "--"):
            if (_SUBCOMMAND.match(word) is None
                    or named and words[size - 1].lower() not in _RUNNING_WORDS):
                break
            named += 1
        size += 1
    return words[:size]


def rule_for(command: str) -> str:
    """The narrowest rule the owner could ask for to cover commands like this one, or
    :class:`CommandRuleRefused` with why there can be none. Reads nothing and files nothing."""
    words = alike_words(command)
    if words is None:
        raise CommandRuleRefused("pattern_shape")
    head = suggested_head(words)
    wide = Pattern(head, True)
    star = len(words) > len(head) and _star_allowed(head) and wide.matches(words)
    pattern = str(parse_pattern(str(wide if star else Pattern(words, False))))
    if _flagged(command):
        raise CommandRuleRefused("flagged")
    return pattern


def rules_covering(rules: Iterable[Mapping[str, Any]], command: str) -> list[Mapping[str, Any]]:
    """The *rules*, as :meth:`CommandRules.state` lists them, whose pattern covers *command*. Where
    each one works, and whether it is paused, is in the row."""
    words = plain_words(command)
    if words is None or words_refusal(words) is not None or _flagged(command):
        return []
    found = []
    for rule in rules:
        try:
            if parse_pattern(rule.get("pattern")).matches(words):
                found.append(rule)
        except CommandRuleRefused:
            continue             # a pattern that is no longer allowed covers nothing
    return found


# ── rules, requests and suggestions ──────────────────────────────────────────


class CommandRules:
    """Asks for, checks, suggests and reports command rules. The ledger holds them."""

    def __init__(self, orch: Any, registry: Callable[[], Any]) -> None:
        self._orch = orch
        self._registry = registry

    @property
    def _ledger(self) -> PermissionLedger | None:
        ledger = getattr(self._orch, "permission_ledger", None)
        return ledger if isinstance(ledger, PermissionLedger) else None

    def _ready(self) -> PermissionLedger:
        if self._ledger is None or getattr(self._orch, "autonomy_queue", None) is None:
            raise CommandRuleRefused("unavailable")
        return self._ledger

    # ── where a command runs ─────────────────────────────────────────────

    def _place(self, target: object, agent: object, cwd: object) -> tuple[str, str]:
        """``(folder, digest of the target)`` a command of *agent* would run in."""
        from agents.core.env_config import env_flag

        from .terminal_consent_runtime import target_digest

        found = self._registry().snapshot(target)
        if (found is None or not found.enabled or not isinstance(agent, str)
                or not env_flag("JARVIS_TERMINAL_TARGETS")
                or not {"*", agent} & found.allowed_agents or "terminal.exec" not in found.capabilities):
            raise CommandRuleRefused("target_unavailable")
        try:
            digest = target_digest(found, getattr(self._orch, "sandbox", None))
        except Exception:
            digest = None
        if digest is None:
            raise CommandRuleRefused("target_unavailable")
        if cwd is not None and not isinstance(cwd, str):
            raise CommandRuleRefused("folder_invalid")
        if found.backend != "local":
            return (cwd or "").strip(), digest
        from agents.core.environments.local_transport import LocalHostTransport, default_roots

        folder = LocalHostTransport(default_roots()).resolve_cwd(cwd or None)
        if folder is None or not folder.is_dir():
            raise CommandRuleRefused("folder_invalid")
        return str(folder), digest

    def _here(self, target: str, folder: str) -> Path | None:
        """The folder on this computer, where links can be followed; ``None`` for another one."""
        found = self._registry().snapshot(target)
        return Path(folder) if found is not None and found.backend == "local" else None

    def _covers(self, terms: Mapping[str, Any], task: Any) -> str | None:
        """The command of *task* when these terms cover it, else ``None``."""
        from agents.core.environments.execution import parse_argv

        payload = task.payload
        # Exactly the call: a taint mark or a board task's binding is one more key, and asks.
        if (task.kind != TASK_KIND or not isinstance(payload, Mapping)
                or set(payload) != {"tool", "target", "args"} or payload["tool"] != "terminal_run"
                or not isinstance(payload["args"], Mapping) or task.agent != terms["agent"]):
            return None
        args = payload["args"]
        if set(args) - {"target", "command", "cwd", "timeout"} or args.get("target") != terms["target"]:
            return None
        words = plain_words(args.get("command"))
        if words is None or words_refusal(words) is not None:
            return None
        if self._place(args["target"], task.agent, args.get("cwd")) != (terms["folder"], terms["target_digest"]):
            return None
        here = self._here(terms["target"], terms["folder"])
        if not parse_pattern(terms["pattern"]).matches(words, here):
            return None
        if _flagged(args["command"], str(Path.home()) if here is not None else None):
            return None
        argv, refused = parse_argv(args["command"])
        return args["command"] if refused is None and tuple(argv) == words else None

    def _off(self, agent: str, room: str | None = None) -> str | None:
        """Why no rule works for *agent* now (a key of :data:`PAUSED`), or ``None``."""
        from agents.core.kernel import kernel_enabled

        if not kernel_enabled():
            return "kernel"
        try:
            mode = self._orch.autonomy.policy.in_force(agent, room=room).mode
        except Exception:
            logger.warning("the approval mode could not be read; commands ask", exc_info=True)
            return "mode"
        return None if mode == "auto" else "mode"

    def _room(self, task: Any) -> str | None:
        return self._orch.autonomy_queue.task_room(task.id)

    # ── using one ────────────────────────────────────────────────────────

    def allow(self, task: Any) -> str | None:
        """The id of the rule *task*, just proposed in the turn running now, may run under,
        or ``None``. Records the use. Anything unexpected is a no."""
        from agents.core.session_runtime import turn_is_the_hubs_own
        from agents.core.subagents import current_delegation

        turn, ledger = current_approval_turn(), self._ledger
        if (task.kind != TASK_KIND or turn is None or ledger is None or turn.principal_key != OWNER_KEY
                or current_delegation() or turn_is_the_hubs_own() or turn_read_unproven()
                or {task.origin, current_action_origin()} != {DEFAULT_ACTION_ORIGIN}):
            return None
        rules = ledger.command_rules()
        if (not rules or self._off(task.agent, self._room(task))
                or self._orch.session_trust(turn.session_id) != TRUST_CLEAN):
            return None
        for grant in rules:
            try:
                command = self._covers(grant.terms_dict(), task)
            except CommandRuleRefused:
                continue            # this one is paused; another may cover it
            if command is not None:
                used = ledger.record_command(grant.id, task_id=task.id, task_birth=task.created_at,
                                             command=command)
                return grant.id if used else None
        return None

    def still_allowed(self, task: Any) -> bool:
        """Read again as the command is about to run: its rule is in force and covers it."""
        try:
            if task.decided_by != DECIDER or task.decision != DECISION or self._ledger is None:
                return False
            grant = self._ledger.command_rule_used(task.id, task.created_at)
            return (grant is not None and self._off(task.agent, self._room(task)) is None
                    and self._covers(grant.terms_dict(), task) is not None)
        except CommandRuleRefused:
            return False
        except Exception:
            logger.warning("a command rule could not be read again; the command asks", exc_info=True)
            return False

    # ── asking for one ───────────────────────────────────────────────────

    def terms(self, pattern: object, target: object, agent: object, folder: object,
              came_from: str = "") -> dict[str, str]:
        """The terms of the rule asked for, or :class:`CommandRuleRefused`."""
        parsed = parse_pattern(pattern)
        where, digest = self._place(target, agent, folder)
        here = self._here(str(target), where)
        if _flagged(shlex.join(parsed.head), str(Path.home()) if here is not None else None):
            raise CommandRuleRefused("flagged")
        terms = {"pattern": str(parsed), "target": str(target), "agent": str(agent), "folder": where,
                 "target_digest": digest}
        if not valid_command_rule_terms(terms) or len(self.title(terms, came_from)) > _MAX_TITLE:
            raise CommandRuleRefused("too_long")
        return terms

    @staticmethod
    def title(terms: Mapping[str, str], came_from: str = "") -> str:
        """What the card says: every term in full, what the star stands for, and the assistant
        whose settings asked for it when the owner did not write it (H642)."""
        star = terms["pattern"].endswith(" *")
        where = f"in {terms['folder']}" if terms["folder"] else "in its default folder"
        run = f"Imported from {came_from}: run" if came_from else "Run"
        return (f"{run} `{terms['pattern']}` without asking, for {terms['agent']} on {terms['target']}, only {where}, "
                "until you revoke it. "
                + ("The * is any further words that are not options." if star else "Exactly this command."))

    def waiting(self) -> list[Any]:
        """Its cards that are not applied yet, oldest first."""
        return [task for task in self._orch.autonomy_queue.active_kind_tasks(KIND) if self._is_card(task)]

    @staticmethod
    def _is_card(task: Any) -> bool:
        return (isinstance(task.payload, Mapping) and task.payload.get("surface") == COMMAND_RULE
                and valid_command_rule_terms(task.payload.get("terms")))

    def request(self, pattern: object, target: object, agent: object, folder: object = None, *,
                came_from: str = "") -> int:
        """File the card. Grants nothing."""
        return self.request_terms(self.terms(pattern, target, agent, folder, came_from), came_from=came_from)

    def request_terms(self, terms: Mapping[str, str], *, came_from: str = "") -> int:
        """The card for exactly these terms, as :meth:`terms` gave them."""
        ledger = self._ready()
        key = terms_key(terms)
        if any(grant.key == key for grant in ledger.command_rules()):
            raise CommandRuleRefused("already_active")
        if any(task.payload.get("key") == key for task in self.waiting()):
            raise CommandRuleRefused("already_waiting")
        try:
            return ledger.request(COMMAND_RULE, key, "always", "owner", self._orch.autonomy.govern_enqueue,
                                  terms=terms, title=self.title(terms, came_from),
                                  reason=f"imported from {came_from}" if came_from else "")
        except PermissionRequestError as exc:
            logger.warning("a command rule was refused: %s", exc.reason)
            raise CommandRuleRefused("refused", exc.kernel_detail) from None

    def standings(self) -> dict[str, tuple[str, Any]]:
        """By terms key, what the owner's last answer to each rule is: ``active`` with its grant,
        ``waiting`` or ``declined`` with its card (H642). A key that is not here has no answer."""
        out: dict[str, tuple[str, Any]] = {}
        # Newest first. A later card says more than an older no.
        for card in self._orch.autonomy_queue.list(kind=KIND, limit=HISTORY):
            if self._is_card(card):
                human = card.human_decision
                said_no = (isinstance(human, Mapping) and human.get("action") in {"reject", "deny"}
                           and human.get("by") != IMPORT_UNDONE)
                out.setdefault(card.payload["key"], ("declined" if said_no else "none", card))
        out.update({card.payload["key"]: ("waiting", card) for card in self.waiting()})
        out.update({grant.key: ("active", grant) for grant in self._ready().command_rules()})
        return {key: found for key, found in out.items() if found[0] != "none"}

    # ── what the audited history suggests ────────────────────────────────

    def _recorded_approvals(self) -> dict[int, list[Mapping[str, Any]]] | None:
        """The owner's decisions on terminal commands in the signed audit log, by task, or
        ``None`` when the log is missing or does not verify."""
        log = getattr(self._orch, "intent_log", None)
        try:
            checked = log.verify()
            if checked.get("ok") is not True:
                return None
            found: dict[int, list[Mapping[str, Any]]] = {}
            for entry in log.list(limit=checked["n"] or 1):
                about = entry.get("metadata") or {}
                if str(entry.get("action", "")).startswith("autonomy.decision.") and about.get("kind") == TASK_KIND:
                    found.setdefault(about.get("task_id"), []).append(entry)
            return found
        except Exception:
            logger.warning("the audit log could not be read; no command rule is suggested", exc_info=True)
            return None

    @staticmethod
    def _was_approved(task: Any, entries: Iterable[Mapping[str, Any]]) -> bool:
        """Whether a person approved *task*, by the queue's record and by the audit log's."""
        human = task.human_decision
        if (not isinstance(human, Mapping) or human.get("by") != task.decided_by
                or human.get("action") not in {"accept", "edit", "session", "always"}):
            return False
        name = human["action"] if human["action"] in {"accept", "edit"} else f"consent.{human['action']}"
        try:
            at = datetime.fromisoformat(human["at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            return False
        # A task number is used again after the queue was replaced; the log is older than that.
        return any(entry["action"] == f"autonomy.decision.{name}" and abs(float(entry["ts"]) - at) < 120
                   and entry["metadata"].get("agent") == task.agent for entry in entries)

    def suggestions(self) -> dict[str, Any]:
        """Rules the owner's own approvals speak for, most approved first. Files nothing.
        Blocking: it verifies the whole audit log."""
        ledger = self._ready()
        recorded = self._recorded_approvals()
        if recorded is None:
            return {"items": [], "audited": False}
        queue = self._orch.autonomy_queue
        refused, groups = [], {}
        for task in queue.list(kind=TASK_KIND, limit=HISTORY):
            args = task.payload.get("args") if isinstance(task.payload, Mapping) else None
            if not isinstance(args, Mapping):
                continue
            words = alike_words(args.get("command"))
            if words is None:
                continue
            if isinstance(task.human_decision, Mapping) and task.human_decision.get("action") in {"reject", "deny"}:
                refused.append(words)
                continue
            if (task.status != "done" or set(task.payload) != {"tool", "target", "args"}
                    or task.origin != DEFAULT_ACTION_ORIGIN or words_refusal(words) is not None
                    or not self._was_approved(task, recorded.get(task.id, ()))):
                continue
            place = (task.agent, str(args.get("target")), args.get("cwd") or None)
            groups.setdefault((place, suggested_head(words)), []).append((words, task))
        # Answered once is answered: a rule the owner declined or revoked is not offered again.
        settled = {grant.key for grant in ledger.command_rules()}
        settled |= {task.payload["key"] for task in queue.list(kind=KIND, limit=HISTORY)
                    if self._is_card(task) and task.status not in {"failed", "expired"}}
        items: dict[str, dict[str, Any]] = {}
        for ((agent, target, cwd), head), used in groups.items():
            for pattern, runs in self._candidates(head, used):
                item = self._suggestion(pattern, runs, agent, target, cwd, refused)
                if item is None or item["key"] in settled:
                    continue
                known = items.get(item["key"])
                # The same folder can be written two ways; its approvals are one count.
                if known is not None:
                    item["times"] += known["times"]
                items[item["key"]] = item
        ranked = sorted((i for i in items.values() if i["times"] >= SUGGEST_AFTER),
                        key=lambda i: (-i["times"], i["pattern"]))
        return {"items": ranked, "audited": True}

    @staticmethod
    def _candidates(head, used):
        """The narrowest patterns for one group: the command itself when it was always the
        same, else its head and a star, else each command that was repeated."""
        by_words: dict[tuple[str, ...], list] = {}
        for words, task in used:
            by_words.setdefault(words, []).append(task)
        if len(by_words) > 1 and _star_allowed(head):
            wide = Pattern(head, True)
            covered = [task for words, tasks in by_words.items() if wide.matches(words) for task in tasks]
            if len({words for words in by_words if wide.matches(words)}) > 1:
                return [(wide, covered)]
        return [(Pattern(words, False), tasks) for words, tasks in by_words.items()]

    def _suggestion(self, pattern, tasks, agent, target, cwd, refused) -> dict[str, Any] | None:
        if any(pattern.matches(words) for words in refused):
            return None              # the owner said no to one of these
        try:
            terms = self.terms(str(pattern), target, agent, cwd)
        except CommandRuleRefused:
            return None
        commands = dict.fromkeys(task.payload["args"]["command"] for task in tasks)
        return {"key": terms_key(terms), "times": len(tasks), "examples": scrub_record(list(commands)[:3]),
                "last_at": max(str(task.human_decision["at"]) for task in tasks),
                **{name: terms[name] for name in ("pattern", "target", "agent", "folder")}}

    # ── showing them ─────────────────────────────────────────────────────

    def _paused(self, terms: Mapping[str, str]) -> str | None:
        off = self._off(terms["agent"])
        if off is not None:
            return PAUSED[off]
        try:
            parse_pattern(terms["pattern"])
        except CommandRuleRefused:
            return PAUSED["pattern"]
        try:
            _folder, digest = self._place(terms["target"], terms["agent"], terms["folder"] or None)
        except CommandRuleRefused as exc:
            return PAUSED["folder" if exc.reason == "folder_invalid" else "target"]
        return None if digest == terms["target_digest"] else PAUSED["target"]

    def state(self) -> dict[str, Any]:
        """The rules in force, the cards that wait and what the history suggests. Blocking."""
        shown = ("pattern", "target", "agent", "folder")
        rules = []
        for grant in self._ready().command_rules():
            terms = grant.terms_dict()
            rules.append({"id": grant.id, "created_at": grant.created_at, "paused": self._paused(terms),
                          **{name: terms[name] for name in shown}})
        waiting = [{"task_id": task.id, "status": task.status, "title": task.title,
                    **{name: task.payload["terms"][name] for name in shown}} for task in self.waiting()]
        return {"rules": rules, "waiting": waiting, "suggestions": self.suggestions(),
                "targets": self._registry().usable_names("jarvis", "terminal.exec")}


__all__ = ["DECIDER", "DECISION", "NEVER_PROGRAMS", "PAUSED", "REFUSALS", "CommandRuleRefused",
           "CommandRules", "Pattern", "alike_words", "parse_pattern", "plain_words", "rule_for", "rules_covering",
           "star_word", "words_refusal"]
