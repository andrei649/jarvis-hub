"""Run every command of ``nerva`` against an installation with three profiles and see for
itself which of them write to a profile's folder (H203).

Each command, and each of its options on its own, is called with made-up arguments first. If
the call reaches for the hub it is a hub command: the client announces those edits. Every
other form needs a line in :data:`HERE`, a call that really does its work, so a new command
that writes on this computer cannot go unseen: without a line it fails, and with one the
folders are compared. No hub answers and no program is started."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import sqlite3
import urllib.error
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agents.cli import nerva
from agents.cli.client import HubClient
from agents.core.observability.egress_monitor import EGRESS_MONITOR

#: ``w`` writes to a profile and says which one before it does. ``r`` works here and changes no
#: profile. ``h`` asks the hub. Three marks are for work that cannot be done in a test. ``!`` would
#: write, so it names the profile before it is refused; ``-`` would not, and says after ``#`` why.
#: ``f`` fails here, with the reason after ``#``, and still writes: it names the profile first too.
#: Order counts: a line may need what an earlier one made. ``@backup`` is the newest backup, ``@sha``
#: the digest of the file ``transcript.json``, and ``@said:KEY`` that value in the last text printed.
#: ``@base`` and ``@studio`` are folders. After ``<`` stands what is typed, a line between two bars.
HERE = """
r profile list
r profile status
r profile create spare
w profile describe house "Lights and heating"
w profile describe studio "Films"
w profile rename spare other
r profile delete other --dry-run
w profile delete other --confirm other
- profile export house --share --to out  # builds in a process of its own: tests/test_h641_profile_bundle.py
w profile export studio --to out
- profile import out/house.nerva-profile.zip again --digest sha256:@sha  # the same
- profile start house --port 9 --safe-mode --check  # starts a hub of the profile it is given
r secrets bitwarden status
w secrets bitwarden setup --project-id p --region self-hosted --server-url https://vault.example --binary-path bin/bws --hub-keys
w secrets bitwarden token --token-stdin --no-verify
- secrets bitwarden sync --fresh  # the helper is a program; what it answers stays in memory
w secrets bitwarden disable
f secrets bitwarden install  # nothing can be downloaded here, and the attempt is in the record of outgoing requests
r secrets onepassword status
w secrets onepassword setup --account a --binary-path bin/bws
w secrets onepassword token --token-stdin --no-verify
- secrets onepassword sync --fresh  # the same
w secrets onepassword set SOME_NAME op://vault/item/field --expires 30d
w secrets onepassword revoke SOME_NAME
w secrets onepassword remove SOME_NAME
w secrets onepassword disable
r secrets vault status
w secrets vault setup --address http://127.0.0.1:9 --namespace team --lease-seconds 60
w secrets vault token --token-stdin
w secrets vault set SOME_NAME secret/some#field --expires 30d
f secrets vault sync  # no vault answers; the request is recorded in the egress ledger
f secrets list --check  # the same
r secrets list
w secrets vault revoke SOME_NAME
w secrets vault remove SOME_NAME
w secrets vault disable
r secrets command status
r secrets command adapters
w secrets command setup --adapter pass --program-path @base/work/bin/pass --lease-seconds 60
r secrets command check-extension adapter.json --program-path @base/work/bin/acme-keys
w secrets command approve-extension adapter.json --program-path @base/work/bin/acme-keys --digest @said:digest
w secrets command token --adapter acme-keys --token-stdin
w secrets command set SOME_NAME --adapter acme-keys --param entry=some --expires 30d
- secrets command sync  # the password manager is a program; what it answers stays in memory
w secrets command revoke SOME_NAME
w secrets command remove SOME_NAME
w secrets command remove-extension acme-keys
w secrets command disable
r secrets keychain status
r secrets keychain recovery-key --yes
- secrets keychain recovery-key  # shows the key on a terminal only
! secrets keychain on --store pass
! secrets keychain off
! secrets keychain off --plain-text
! secrets keychain recover --key-stdin --store pass  < not-a-key
! secrets keychain recover --key-stdin --plain-text  < not-a-key
r secrets move
! secrets move OPENROUTER_API_KEY
r secrets move --all
h agents config jarvis --surface web --model inherit
h browser attach --cdp http://127.0.0.1:9
h provider custom create --key k --name n --base-url http://127.0.0.1:9 --model m --auth-type none --data-policy local --header "A: b"
h model --try acme some-model
h provider custom configure k --revision 1 --header "A: b"
h accounts connect gmail --no-browser
h accounts connect gmail --port 48731
h accounts test-spotify --device x --play y --out z.json
h mcp install x --input A=b
h mcp add x --url https://mcp.example --trust read-only --auth oauth --key-header X-A --secret S --allow a --deny b --timeout 5 --connect-timeout 5 --test
h mcp add x --url https://mcp.example --tools a --yes
h mcp add x --url https://mcp.example --unchecked --no-ask-before-changes
h chat hi --save-files .
h chat hi -w login --from origin/main --fetch
h mcp edit x --url https://mcp.example --test
h mcp inbound on --agents jarvis
h mcp inbound on --all-agents
h mcp inbound token x --days 5
h mcp inbound token x --may events
h mcp inbound revoke x
r mcp identity --url https://id.example.test/c.json --hub-url https://hub.example.test
r moa list --offline
w moa activate --clear --offline
w moa set pair --proposers local,local-deep --aggregator local-deep --offline
w moa activate pair --offline
w moa delete pair --offline
h sync skill Weather --enable
h sync skill Weather --org --enable
h sync used on
h sync org-join Team --author Desk --folder @base  < an-example-key-of-the-team
h sync org-join Team --author Desk --url https://hub.example.com --token  < an-example-key-of-the-team|a-token
r pets show --state idle --protocol ascii
- pets render --pet nerva-orb --state idle --protocol ascii  # no pet is installed; it draws one
r pets doctor
r skin list
w skin use solar-dawn
w skin reset
w skin set mono-ink
r skin show nerva-obsidian
r skin render nerva-obsidian
r skin validate skin.yaml
r import sources --home old
r import plan --from hermes --home old --only tokens --skills-dir old --overwrite-tokens
w import apply --from hermes --home old --skills-dir old --only tokens --overwrite-tokens --update
r import cleanup --from hermes --home old --archive-dir kept --apply --confirm
r import preview-hermes --source-root @base/hermes --destination-root @base/nerva
r import transfer-hermes receipts --destination-root @studio --page 1 --with-projects
r import transfer-hermes review --source-root @base/hermes --destination-root @studio --session chat_one --json
w import transfer-hermes apply --source-root @base/hermes --destination-root @studio --session chat_one --confirm @said:review_sha256 --json
w import transfer-hermes undo --destination-root @studio --session @said:session_id --confirm @said:content_sha256
! import transfer-hermes apply --source-root @base/hermes --destination-root @studio --session chat_one --confirm @sha --project p
! import transfer-hermes repair-project --destination-root @studio --session chat_one --confirm @sha --detach
! doctor --fix-acl
! doctor --ack nothing-known
r doctor --local-pilot
r doctor --providers
- doctor --smoke  # runs the test suite's own smoke, on a folder of its own
r support bundle --offline --out out/support.zip
h trial record --task T1 --product nerva --result ok --minutes 1 --retries 0 --interventions 0 --lost-context 0 --wrong-destination 0
w trial record --task T1 --product other --result ok --minutes 1 --retries 0 --interventions 0 --lost-context 0 --wrong-destination 0 --build b --used-profile p --model m --input a --cost 0 --day 2026-12-01 --interrupted --incident lost-edit
w trial return-path --task T1 --tested yes --day 2026-12-01
w trial remove 1
r trial list --all
r trial report --from 2026-12-01 --counts out/counts.json
r prompt-size --agent jarvis --window 8000
r extensions doctor extension.json
r extensions doctor --installed
r extensions api
h extensions consent extension.json --yes
h extensions consent extension.json --revoke
h extensions consent extension.json --preview
h extensions consent extension.json --yes --decline tools
h extensions activate extension.json
- extensions install --installed none  # posts to the hub when the extension is there
h extensions show boats
h plugins list
h plugins list news --json
h plugins review news --yes
h plugins review --all
h plugins on news
h plugins off news
h extensions remove boats --yes
- extensions update boats --installed  # asks the hub when the extension is there
h extensions show
h extensions search boats --source sea
h extensions source list
h extensions source add https://git.example/a/b --ref main --path ext --name sea
h extensions source refresh sea
h extensions source remove sea
h extensions install --git https://git.example/a/b --ref main --path ext --preview --yes
h extensions install --catalog sea/boats --yes
h extensions update boats --ref main --preview --yes
- extensions pack show extension.json  # reads the hub when the pack is valid
- extensions pack activate extension.json --yes boats  # the same
- extensions pack export out/pack.zip old  # writes the file it is given
h extensions pack export out/pack.zip --installed boats
h extensions pack export out/pack.zip --installed boats --files
- extensions pack export out/pack.zip old --sign-key old  # writes the file it is given
r extensions pack keygen out/pack.key
- extensions pack install extension.json  # posts to the hub when the pack is valid
- extensions pack install extension.json --publisher aa  # the same
h extensions rollback boats --to 1.0.0 --yes
r config list --reveal
r config get llm.tool_loop_max_iterations --reveal
r config get llm.tool_loop_max_iterations --explain
w config set llm.tool_loop_max_iterations 7 --force --confirm-expensive --acknowledge-training
w config unset llm.tool_loop_max_iterations --confirm-expensive --acknowledge-training
r config check
r config task-models
w config task-models --edit  < 1|some-model
w config fallbacks add ollama http://127.0.0.1:11434 one
w config fallbacks add ollama http://127.0.0.1:11434 two
r config fallbacks move 2 1 --dry-run
w config fallbacks move 2 1
w config fallbacks remove 1
w config fallbacks edit  < add ollama http://127.0.0.1:11434 three|save
w config fallbacks add --accept-cloud --confirm-expensive --acknowledge-training anthropic some-model
w config fallbacks clear
r config fallbacks list
w config fallbacks --task review add ollama http://127.0.0.1:11434 one
w config fallbacks --task review remove 1
! config fallbacks retry
w config edit --confirm-expensive --acknowledge-training
r config path
r config env-path
r config migrate --dry-run
r config migrate
r config env --set --credentials
r config retired
! config retired --restore 1
w config retired 1 --purge --yes
r config managed
w config set NERVA_PORT 9000
w config unset NERVA_PORT
w config set DASHSCOPE_API_KEY typed-in-a-test-0123456789 --same-key
r config map
r config map --json
r config effective
r config effective --json
w memory provider sqlite --force
! memory provider qdrant --allow nas:1
w config set memory.provider_consent nas:1
w memory provider --revoke
h memory provider --gone nas:1 --yes
h approvals accept 1 --payload {}
h approvals reject 1 --payload {}
h approvals defer 1 --payload {}
h approvals edit 1 --payload {}
h approvals consent 1 --choice session --revision @sha --reason why
h approvals suggest
h approvals test "cargo test parser"
h approvals suggest --apply 1
h approvals rules
h approvals allow "cargo test *" --target local-host --agent jarvis --folder /srv/work
h approvals revoke abcd1234
w backup cancel
w backup create --quick
w backup create --plain --label x
w backup create --encrypt
r backup list
r backup verify @backup
r backup restore-clone @backup --profile tried
w backup restore @backup --confirm RESTORE
r kernel explain email.send --title t --payload {} --tier 1 --command ls
r kernel evidence
w kernel mark expected 1
r logs --name jarvis.log --lines 5
r skills lint skill --strict
- skills config  # asks the hub once it has a terminal
h skills bundles create pack --skill Weather --description d --instruction i --force
h skills tap add owner/repo --commit 0123456789012345678901234567890123456789 --path skills --trust community
h skills tap add https://docs.example.com --kind well-known --snapshot 0000000000000000000000000000000000000000000000000000000000000000
h skills search weather --registry clawhub
h skills snapshot import snapshot.json --dry-run
h skills snapshot import snapshot.json --yes
- skills diff x --no-color  # reads an installed skill
r skills list-modified
h skills install weather --from owner/repo
h skills inspect weather --from owner/repo
h skills reset weather --yes
h skills publish Weather --to owner/repo
h skills published --check 0123456789ab
h skills published --take-back 0123456789ab
h skills document make x --agent jarvis
h skills document list
h skills document withdraw backup-runbook
h skills learn topic --agent jarvis --session s --facts
h skills learn --edit x
- skills learn --blank  # asks the hub once the editor closes
h insights --days 7
h limits
h backends
h monitoring status
h traces list --day 2026-12-22 --by-cost
h traces export --day 2026-12-22 --out traces.jsonl
h skills publish-target add owner/repo --base main --path skills --key-name github_token
! update rollback --offline --yes
r update repair --check --files --json
- update apply --offline  # with --yes it updates this checkout: tests/test_h624_interrupted_update.py
h update channel
h update channel set origin/main
h update channel clear --json
h update trust --gpg-key x --fingerprint 0123456789012345678901234567890123456789
h update trust --ssh-key x --principal owner
h jobs create --blueprint b --param A=b
h jobs create --name n --when daily --action '{"type": "remind"}' --no-first-run --deliver hud --continuity --context-from 1 --options {} --media-id m
h jobs create --name n --when daily --action {} --options {} --toolsets none --reasoning-effort low --workdir w --no-continuity --confirm-expensive --acknowledge-training
h jobs edit 1 --action '{"type": "remind"}' --media-id m
h rooms invite r m --url http://hub.example --allow stand-in
h rooms delete r --confirm
h rooms follow l --wait-hours 2
h rooms promote r --confirm --holder-off
h rooms say l hello --id event-0001
h rooms read l --after 3 --wait 1
h rooms discuss r topic --agents jarvis,friday --turns 4 --minutes 5
h peers ask p/a hello --context c --wait 0
h outside add x --host a.example --show /srv -- python3
h outside login x -- python3
h outside run x hello --wait 0
h outside show x --events
h outside remove x --forget
h peers connect p --url http://192.168.1.2:8090 --known-as me --lan
h peers callback p http://192.168.1.2:8090/x --lan
h rooms invite r m --url http://hub.example --tools a --status-only --calls-per-hour 5
h jobs edit 1 --options {} --toolsets none --reasoning-effort low --workdir w --confirm-expensive --acknowledge-training
- jobs wake --file x  # starts the hub of the folder this file names, and it names none
- jobs wake --now  # starts the hub of this folder
h sessions branch s --from-turn 0
h sessions branch s --through-turn 1 --revision @sha --request-id 6f9619ff-8b86-4011-b42d-00c04fc964ff --project-id p
h sessions move s --revision @sha --project-id p
h sessions move s --revision @sha --detach
- sessions history --interactive  # asks the hub once it has a terminal
h sessions search x --cursor 1.@sha
h sessions prune --empty --only archived --visitors
h sessions archive --older-than 30 --visitors --apply @sha
h sessions undelete b-0123456789abcdef --erase
h send --channel telegram --attach x hello
h sessions import --from claude chat.jsonl
h sessions restore transcript.json --confirm @sha
- chat --interactive  # the same
- chat hi --clipboard-image  # reads the clipboard with a program, then asks the hub
h chat hi --image picture.png --remote-vision https://vision.example --confirm-expensive --acknowledge-training
r acp --version
- acp --permission-timeout 1 --token-file x  # serves an editor, and every edit goes to the hub
h channels setup telegram --token-stdin --proxy-stdin --owner-id 7
h setup --quick
h setup check --json
h channels setup telegram --token-stdin --no-proxy
h channels trial telegram --steps media
h channels packages --json
h channels enable ext-acme-chat
h channels disable ext-acme-chat
h channels key ext-acme-chat bot_key --stdin
h channels key ext-acme-chat bot_key --remove
h channels trial telegram --all --topic-chat -1001234567890 --topic-id 7 --out trial.json
h send hi --channel telegram --subject s --key k --quiet
h send --file x --to t
- desktop --source --app x --no-wait --timeout 1 --json  # starts the desktop app: tests/test_h043_desktop_launch.py
- desktop status  # looks at this computer
- desktop setup --yes --wait 1 --here  # asks this computer in a process of its own, and opens its settings
- desktop verify --here  # looks at this computer's screen; it writes nothing
- desktop grant display  # opens a settings window of this computer
- service install --dry-run --force --now --name nerva  # --name is for the default profile
r service install --dry-run --port 9
r service uninstall --dry-run
- service uninstall --dry-run --name nerva  # the same
r service show
r service list --json
- service status --json  # none is installed, and it answers 3: tests/test_h016_service_lifecycle.py
- service status --name nerva  # --name is for the default profile
- service start --name nerva  # the same
- service start  # none is installed
- service stop --name nerva  # the same as for start
- service restart --name nerva  # the same
f hub start --port 9 --safe-mode --timeout 1 --json  # it opens the log, and no hub is started here
! hub restart --port 9 --safe-mode --timeout 1 --force --json
- hub status --json  # no hub runs here, and it answers 3: tests/test_h042_hub_start_status_stop.py
! hub stop --timeout 1 --force --json
! uninstall --dry-run --confirm --purge-data --yes-purge /none --no-backup --gui --root .
r uninstall --dry-run --gui-only
r uninstall --gui-summary
r security audit --offline
h security audit --osv-url https://osv.example
r completion bash
"""

_OLD = "model:\n  default: one\nplatforms:\n  telegram:\n    enabled: true\n    token: synthetic\n"
_SKIN = "name: quiet\ndescription: Quiet\n"
_CHAT = ('{"type":"user","sessionId":"s","timestamp":"2026-10-01T00:00:00Z",'
         '"message":{"role":"user","content":"hi"}}\n')
_SNAPSHOT = {"format": "nerva-skills-snapshot", "version": 1, "taps": [],
             "skills": [{"kind": "optional", "slug": "minutes", "content_sha256": "a" * 64}]}
_ADAPTER = {"version": 1, "id": "acme-keys", "label": "Acme password manager", "program": "acme-keys",
            "argv": ["read", "{entry}"], "params": {"entry": []}, "token_env": "ACME_KEYS_SESSION"}
_EXTENSION = {"manifest_version": 1, "api_version": 1, "id": "boats", "version": "1.0.0",
              "capabilities": ["tools", "commands"], "tools": ["summarize"], "commands": ["boats"], "events": [],
              "requires": {"extensions": {}, "python": {}}}

#: Never called with made-up arguments: they install, start, remove or check the whole installation.
#: Each of their options needs its line.
_NOT_GUESSED = {"uninstall", "service", "hub", "doctor"}
#: Done, or done with something to report (a failed check, a finding).
_WORKED = (0, 1, 5)


#: What an argument is made up of, in turn, until the command accepts it and asks the hub.
_WORDS = ("x", "1", "{}", "a" * 64, "owner/repo")


def forms(parser: argparse.ArgumentParser) -> dict[tuple[str, ...], list[list[str]]]:
    """For the command itself (``()``) and for each of its options: calls to try."""
    def words(action: argparse.Action, word: str) -> list[str]:
        if action.nargs == 0:
            return []
        return [str(next(iter(action.choices))) if action.choices else word]

    found: dict[tuple[str, ...], list[list[str]]] = {}
    for word in _WORDS:
        for optional in (False, True):
            base, extra = [], []
            for action in parser._actions:
                if action.dest in ("help", "json"):
                    continue
                if action.option_strings and not action.required:
                    extra.append(action)
                elif action.option_strings:
                    base += [action.option_strings[-1], *words(action, word)]
                elif optional or action.nargs not in ("?", "*"):
                    base += words(action, word)
            for name, call in [((), base)] + [(tuple(a.option_strings), [*base, a.option_strings[-1], *words(a, word)])
                                              for a in extra]:
                if call not in found.setdefault(name, []):
                    found[name].append(call)
    return found


def commands(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], argparse.ArgumentParser]]:
    below = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    if not below:
        yield path, parser
        return
    seen = set()
    for name, inner in below[0].choices.items():
        if id(inner) not in seen:                       # an alias is the same command
            seen.add(id(inner))
            yield from commands(inner, (*path, name))


def _stamp(path: str) -> list[tuple[int, int]]:
    found = [os.stat(at) for at in (path, path + "-wal") if os.path.exists(at)]
    return [(at.st_mtime_ns, at.st_size) for at in found if at.st_size]


def folder(root: Path, known: dict) -> dict[str, str]:
    """What the files under *root* hold: a database by its rows, for reading one may make or
    tidy it. Backups are the folder itself, once more, so only their names count. *known* keeps
    what a file held for as long as its time and size stay."""
    held = {}
    for at, _folders, files in os.walk(root):
        for file in files:
            path = os.path.join(at, file)
            name = path[len(str(root)) + 1:]
            if file.endswith(("-wal", "-shm", ".lock")) or not os.path.isfile(path):
                continue
            if name.startswith("backups" + os.sep):
                held[name] = ""
                continue
            stamp = _stamp(path)
            if known.get(path, (None,))[0] != stamp:
                data = Path(path).read_bytes()
                if data.startswith(b"SQLite format 3\0"):
                    with closing(sqlite3.connect(path)) as conn:
                        data = "\n".join(row for row in conn.iterdump() if row.startswith("INSERT")).encode()
                    data = data and hashlib.sha256(data).digest()
                else:
                    data = b"file " + hashlib.sha256(data).digest()
                known[path] = (_stamp(path), data.hex())      # after reading: a reader tidies the -wal
            if known[path][1]:
                held[name] = known[path][1]
    return held


#: Files a command may be told to use as its helper. None of them is started.
_PROGRAMS = ("bin/bws", "bin/pass", "bin/acme-keys")


def work_folder(base: Path) -> Path:
    """The folder the commands run in, with the files that :data:`HERE` names."""
    work = base / "work"
    for name, text in {
        "x": "{}", **dict.fromkeys(_PROGRAMS, "#!/bin/sh\n"), "out/.keep": "", "old/.hermes/config.yaml": _OLD, "skin.yaml": _SKIN,
        "old/.hermes/.env": "TELEGRAM_BOT_TOKEN=synthetic\n",
        "skill/SKILL.md": "# Minutes\n> Writes minutes.\n", "snapshot.json": json.dumps(_SNAPSHOT), "transcript.json": "{}",
        "chat.jsonl": _CHAT, "extension.json": json.dumps(_EXTENSION),
        "adapter.json": json.dumps(_ADAPTER),
    }.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text, encoding="utf-8")
    for program in _PROGRAMS:
        (work / program).chmod(0o755)
    (work / "picture.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
    return work


def _not_replaced(*_args) -> None:
    """A command that turns into another program would take the test run with it."""
    raise OSError("no program is started here")


class _Said(io.StringIO):
    """stderr; keeps what the folders held when the profile was named."""

    def __init__(self, folders: Callable[[], dict]) -> None:
        super().__init__()
        self._folders, self.held, self.named = folders, None, ""

    def write(self, text: str) -> int:
        if self.held is None and text.startswith("applies to profile: "):
            self.held, self.named = self._folders(), text.removeprefix("applies to profile: ").strip()
        return super().write(text)


class Sweep:
    """*base* holds ``install`` and ``install-profiles``; the profile *studio* is selected."""

    def __init__(self, base: Path, environ: dict[str, str]) -> None:
        self.here = HERE
        self.base, self.environ, self.work, self.problems = base, environ, base / "work", []
        self.roots = {"default": base / "install", **{
            name: base / "install-profiles" / name for name in ("studio", "house", "spare", "other")}}
        self.parser = nerva.build_parser()
        self._known: dict = {}
        self.held = self.folders()

    def folders(self) -> dict[str, dict[str, str]]:
        return {name: folder(root, self._known) for name, root in self.roots.items()}

    def call(self, words: list[str], typed: str = "{}\n") -> SimpleNamespace:
        """What one command did: ``code``, ``asked`` the hub, the profiles it ``changed`` and
        the one it ``named``, ``out`` and ``err``."""
        asked: list[str] = []

        def no_hub(request, timeout=None):
            if request.full_url.partition("?")[0].rpartition("/")[2] != "healthz":      # is a hub there? asks it for nothing
                asked.append(request.full_url)
            raise urllib.error.URLError("no hub")

        (self.work / "x").write_text("{}", encoding="utf-8")
        out, err = io.StringIO(), _Said(self.folders)
        before = self.held
        context = nerva.Context(environ=dict(self.environ), out=out, err=err, inp=io.StringIO(typed),
                                secret_reader=lambda *_: "x",
                                client_factory=lambda _: HubClient("http://127.0.0.1:9", opener=no_hub))
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), contextlib.chdir(os.getcwd()),
              mock.patch.object(nerva, "build_parser", lambda: self.parser),        # half a second each time
              mock.patch.object(os, "execv", _not_replaced), mock.patch.object(os, "execve", _not_replaced)):
            try:
                code: object = nerva.main(words, context=context)
            except Exception as exc:                # a crash is not this test's question
                code = f"{type(exc).__name__}: {exc}"
        EGRESS_MONITOR.flush(10)                    # a command's own process does this when it ends
        self.held = after = self.folders()
        changed = [name for name in before if before[name] != after[name]]
        for name in changed:
            # ``profile`` takes the name of the profile it changes, and logs that in the default one.
            if words[0] == "profile" and (name in words or name == "default"):
                continue
            if err.named != name:
                self.problems.append(f"nerva {shlex.join(words)}: changed {name}, said {err.named or 'nothing'}")
            elif err.held != before:
                self.problems.append(f"nerva {shlex.join(words)}: changed {name} before it said so")
        return SimpleNamespace(code=code, asked=bool(asked), changed=changed, named=err.named, out=out.getvalue(),
                               err=err.getvalue())

    def _filled(self, word: str, said: str) -> str:
        """*word* of a line in :data:`HERE` with its ``@`` names filled in."""
        if word == "@backup":
            found = sorted((self.roots["studio"] / "backups").glob("*"), key=lambda path: path.stat().st_mtime_ns)
            return found[-1].name
        if word.startswith("@said:"):
            return re.search(rf'^\W*{word[6:]}"?: "?([^"\s]*)', said, re.MULTILINE)[1]
        for name, value in {"@base": self.base, "@studio": self.roots["studio"],
                            "@sha": hashlib.sha256(b"{}").hexdigest()}.items():
            word = word.replace(name, str(value))
        return word

    def run(self) -> list[str]:
        lines, said = [], ""
        for line in self.here.strip().splitlines():
            mark, (rest, _, why) = line[0], line[2:].partition("  # ")
            rest, _, typed = rest.partition("  < ")
            words = [self._filled(word, said) for word in shlex.split(rest)]
            lines.append(words)
            done = self.call(words, typed.replace("|", "\n") + "\n" if typed else "{}\n")
            said = done.out or said
            idle = not done.changed and not done.asked
            if not {"w": bool(done.changed) and done.code == 0, "r": idle and done.code in _WORKED, "h": done.asked,
                    "f": bool(done.changed) and done.code != 0 and done.named == "studio" and bool(why),
                    "!": idle and done.named == "studio", "-": idle and done.code != 0 and bool(why)}[mark]:
                self.problems.append(f"{mark} nerva {shlex.join(words)}: exit {done.code}, hub asked {done.asked}, "
                                     f"named {done.named!r}, changed {done.changed}: {done.err[-200:]}")
        for path, parser in commands(self.parser):
            mine = [words for words in lines if tuple(words[:len(path)]) == path]
            for names, calls in forms(parser).items():
                if any(not names or set(names) & set(words) for words in mine):
                    continue
                if path[0] in _NOT_GUESSED or not any(self.call([*path, *words]).asked for words in calls):
                    self.problems.append(f"nerva {' '.join([*path, *names[-1:]])}: works without the hub, so what does it "
                                         f"write? Give it a line in {Path(__file__).name}")
        return self.problems
