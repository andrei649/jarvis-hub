"""H442: what an approved command did to files on another machine is kept, and put back after a yes.

``ssh`` is a stand-in program that runs the string it is given with ``/bin/sh``, so the real
transport, the real scripts and real files are used; only the wire is missing.
"""

import asyncio
import json
import os
import shlex
import stat
from types import SimpleNamespace

import pytest

from agents.core import remote_checkpoint
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.commands import Principal
from agents.core.environments.ssh_transport import SshTransport
from tests.platform_marks import ssh_forward_posix
from tests.test_h011_checkpoint_owner_pipeline import make_pipeline, request
from tests.test_h011_owner_checkpoint_commands import command

pytestmark = ssh_forward_posix

SSH = """#!/bin/sh
for said; do :; done
echo "$said" | head -c 60 | tr '\\n' ' ' >> "{ctl}/log"; echo >> "{ctl}/log"
if [ -e "{ctl}/down" ]; then echo "connect to host: No route to host" >&2; exit 255; fi
case "$said" in
"cd -- "*) /bin/sh -c "$said"; code=$?
  if [ -e "{ctl}/lost" ]; then rm "{ctl}/lost"; echo "client_loop: send disconnect" >&2; code=255; fi
  if [ -e "{ctl}/down-next" ]; then mv "{ctl}/down-next" "{ctl}/down"; fi
  exit $code ;;
esac
exec /bin/sh -c "$said"
"""


@pytest.fixture
async def away(tmp_path, monkeypatch):
    """The owner's hub with one declared machine, whose files are under ``away.root``."""
    root, ctl = tmp_path / "far" / "work", tmp_path / "ctl"
    (root / "docs").mkdir(parents=True)
    ctl.mkdir()
    (root / "docs").chmod(0o750)
    (root / "docs" / "plan ă.md").write_text("the plan\n", encoding="utf-8")
    (root / "docs" / "run.sh").write_text("#!/bin/sh\n")
    (root / "docs" / "run.sh").chmod(0o755)
    (root / "notes.txt").write_text("one\n")
    (root / "keep.txt").write_text("untouched\n")
    known = tmp_path / "known_hosts"
    known.write_text("far.test ssh-ed25519 AAAAfirst\n")
    program = tmp_path / "ssh"
    program.write_text(SSH.format(ctl=ctl))
    program.chmod(0o755)
    monkeypatch.setattr(SshTransport.__init__, "__kwdefaults__",
                        {**SshTransport.__init__.__kwdefaults__, "ssh_path": str(program)})

    def declare(**changes):
        row = {"user": "pi", "hostname": "far.test", "roots": [str(root.parent)], **changes}
        monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOSTS", json.dumps({"pi": row}))

    declare()
    for name in ("TERMINAL_TARGETS", "TERMINAL_SSH_HOST", "TERMINAL_CHECKPOINTS"):
        monkeypatch.setenv(f"JARVIS_{name}", "1")
    monkeypatch.setenv("JARVIS_TERMINAL_SSH_KNOWN_HOSTS", str(known))
    async with make_pipeline(tmp_path, monkeypatch) as (orch, _root, snapshots, _sid):
        orch.agents, orch.sandbox = {}, None
        coordinator = AutonomyCoordinator(orch)
        coordinator._wire_agent_tool_runtime(action_kernel=orch.autonomy.kernel_gate)
        orch.tool_rpc._tools["terminal_run"]["gated_review"] = None
        routed = orch.autonomy.executor

        async def execute(task):
            if task.kind == "toolrpc.terminal_run":
                return await coordinator._approved_desktop_tool_rpc_execute(task)
            return await routed(task)

        orch.autonomy.executor = execute

        async def approve(task_id):
            await orch.autonomy.apply_decision(task_id, "accept", "user")
            await asyncio.create_task(orch.autonomy.tick())     # the hub's own round, not the chat's context
            return orch.autonomy_queue.get(task_id).result

        async def run(*argv, cwd=root):
            answer = await orch.tool_rpc.handle({"tool": "terminal_run", "args": {
                "target": "pi", "command": shlex.join(argv), "cwd": str(cwd)}}, actor="jarvis")
            result = await approve(answer["task_id"])
            return result.get("result", result)

        async def ask(text):
            outcome, _notices = await command(orch, text)
            return json.loads(outcome.reply)

        async def restore(text):
            return await approve(await request(orch, f"/rollback {text} --execute"))

        yield SimpleNamespace(orch=orch, root=root, ctl=ctl, known=known, declare=declare, approve=approve, run=run,
                              ask=ask, restore=restore, snapshots=snapshots,
                              set=lambda name: (ctl / name).touch(), clear=lambda name: (ctl / name).unlink(),
                              calls=lambda: (ctl / "log").read_text().splitlines() if (ctl / "log").exists() else [])


def contents(root):
    return {str(path.relative_to(root)): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
            for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.mark.asyncio
async def test_a_failed_remote_command_is_undone_after_the_owner_approves(away):
    before = contents(away.root)
    away.set("lost")
    result = await away.run("rm", "-r", "docs", "notes.txt")
    assert result["reason"] == "ssh_error" and not (away.root / "docs").exists()
    kept = result["checkpoint"]
    assert kept["status"] == "finished" and kept["deleted"] == 3 and kept["end"] == "not_seen"

    listed = (await away.ask("/checkpoints list"))["items"]
    assert [(item["root"], item["root_state"], item["files"]) for item in listed] == [
        (f"ssh://pi{away.root}", "remote", 3)]
    assert "-the plan" in (await away.ask("/rollback diff 1"))["storage_diff"]["diff"]

    # Somebody writes one of the files again before the owner gets to it.
    (away.root / "notes.txt").write_text("written by hand\n")
    task_id = await request(away.orch, "/rollback 1 --execute")
    card = away.orch.autonomy_queue.get(task_id).payload["preview"]
    assert card["root"] == f"ssh://pi{away.root}" and card["skipped_paths"] == ["notes.txt"]
    assert not (away.root / "docs").exists()                # a request alone changes nothing

    files = (await away.approve(task_id))["filesystem"]
    assert files["restored"] == 2, files
    assert files["skipped_paths"] == [{"path": "notes.txt", "reason": "changed_since_checkpoint"}]
    now = contents(away.root)
    assert now.pop("notes.txt")[0] == b"written by hand\n"
    before.pop("notes.txt")
    assert now == before and stat.S_IMODE((away.root / "docs").stat().st_mode) == 0o750
    assert not [name for name in os.listdir(away.root) if name.startswith(".nerva")]

    # The restore can itself be taken back, and the kept file replaced when the owner says so.
    assert (await away.ask("/checkpoints list"))["items"][0]["covers"] == "a restore"
    assert (await away.restore(f"group:{files['undo_group_id']}"))["status"] == "ok"
    assert not (away.root / "docs").exists()
    forced = await away.restore(f"group:{kept['id']} --force")
    assert forced["filesystem"]["complete"], forced
    assert (away.root / "notes.txt").read_text() == "one\n" and (away.root / "docs" / "run.sh").exists()


@pytest.mark.asyncio
async def test_edits_moves_and_new_files_are_undone_and_what_others_did_stays(away):
    before = contents(away.root)
    assert (await away.run("sed", "-i", "s/one/two/", "notes.txt"))["checkpoint"]["modified"] == 1
    moved = (await away.run("mv", "docs", "papers"))["checkpoint"]
    assert (moved["created"], moved["deleted"]) == (2, 2)
    (away.root / "keep.txt").write_text("the owner's own change\n")
    assert (await away.restore("group:" + moved["id"]))["filesystem"]["folders_removed"] == ["papers"]
    refused = await away.ask("/rollback 1 --execute")       # the restore's own checkpoint is the newest now
    assert refused["status"] == "queued"
    assert (await away.restore("3"))["status"] == "ok"
    assert contents(away.root) == {**before, "keep.txt": (b"the owner's own change\n", before["keep.txt"][1])}
    assert (await away.ask("/rollback 4 --execute"))["reason"] == "nothing_to_restore"


@pytest.mark.asyncio
@pytest.mark.parametrize("taken_back", ["switch", "machine", "address", "folder", "key", "during_upload"])
async def test_a_target_taken_back_after_the_yes_gets_nothing_written(away, monkeypatch, taken_back):
    await away.run("rm", "notes.txt")
    task_id = await request(away.orch, "/rollback 1 --execute")
    if taken_back == "switch":
        monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOST", "0")
    elif taken_back == "machine":
        monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOSTS", "{}")
    elif taken_back == "address":
        away.declare(hostname="other.test")
    elif taken_back == "folder":
        away.declare(roots=["/srv"])
    elif taken_back == "key":
        away.known.write_text("far.test ssh-ed25519 AAAAsecond\n")
    else:
        real = SshTransport.exchange

        async def exchange(self, target, script, **kwargs):
            answer = await real(self, target, script, **kwargs)
            if kwargs.get("stdin"):
                monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOST", "0")
                monkeypatch.setattr(SshTransport, "exchange", real)
            return answer

        monkeypatch.setattr(SshTransport, "exchange", exchange)
    result = await away.approve(task_id)
    assert result.get("status") != "ok" and not result.get("ok"), result
    assert sorted(os.listdir(away.root)) == ["docs", "keep.txt"]
    monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOST", "1")
    away.declare()
    away.known.write_text("far.test ssh-ed25519 AAAAfirst\n")
    assert (await away.restore("1"))["status"] == "ok" and (away.root / "notes.txt").read_text() == "one\n"


@pytest.mark.asyncio
async def test_without_a_copy_the_command_does_not_run(away, monkeypatch):
    before = contents(away.root)
    away.set("down")
    result = await away.run("rm", "notes.txt")
    assert result["reason"] == "terminal_checkpoint_unavailable" and "No route to host" in result["detail"]
    away.clear("down")
    monkeypatch.setattr(remote_checkpoint, "MAX_SCOPE_FILES", 2)
    assert "more than" in (await away.run("rm", "notes.txt"))["detail"]
    monkeypatch.setattr(remote_checkpoint, "MAX_SCOPE_FILES", 2000)
    for argv in (["rm", "-r", str(away.root)], ["env", "A=1", "rm", "-r", "../work"], ["mv", str(away.root), "/tmp/x"]):
        assert "folder above" in (await away.run(*argv))["detail"]
    real = remote_checkpoint.RemoteCheckpointHistory.begin

    def begin(self, *args, **kwargs):
        monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOST", "0")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(remote_checkpoint.RemoteCheckpointHistory, "begin", begin)
    revoked = await away.run("rm", "notes.txt")
    assert (revoked["reason"], revoked["checkpoint"]["status"]) == ("terminal_dispatch_revoked", "no_process")
    assert contents(away.root) == before and not [line for line in away.calls() if line.startswith("cd -- ")]


@pytest.mark.asyncio
async def test_a_machine_that_is_gone_after_the_command_keeps_the_copies(away):
    before = contents(away.root)
    away.set("lost")
    away.set("down-next")
    result = await away.run("rm", "-r", "docs", "notes.txt")
    kept = result["checkpoint"]
    assert kept["status"] == "incomplete" and "--force" in kept["detail"]
    assert "could not be reached" in (await away.ask("/rollback 1 --execute"))["detail"]
    away.clear("down")
    (away.root / "later.txt").write_text("not from the command\n")
    refused = await away.ask("/rollback 1 --execute")
    assert refused["status"] == "refused" and "--force" in refused["detail"]
    assert (await away.restore("1 --force"))["filesystem"]["restored"] == 3
    now = contents(away.root)
    assert now.pop("later.txt") and now == before


@pytest.mark.asyncio
@pytest.mark.parametrize("arrived", [False, True])
async def test_a_line_that_breaks_while_files_are_put_back_ends_in_a_second_try(away, monkeypatch, arrived):
    before = contents(away.root)
    await away.run("rm", "-r", "docs", "notes.txt")
    real = SshTransport.exchange

    async def exchange(self, target, script, **kwargs):
        if script[2] != remote_checkpoint._APPLY:
            return await real(self, target, script, **kwargs)
        if arrived:
            await real(self, target, script, **kwargs)
        away.set("down")
        return {"reason": "ssh_error", "stderr": b"", "stdout": b""}

    monkeypatch.setattr(SshTransport, "exchange", exchange)
    broken = await away.restore("1")
    assert broken["filesystem"]["reason"] == "effect_state_incomplete" and not broken["ok"]
    monkeypatch.setattr(SshTransport, "exchange", real)
    away.clear("down")
    ident = [item for item in (await away.ask("/checkpoints list"))["items"] if item["covers"] == "commands"][0]["id"]
    if arrived:
        assert (await away.ask(f"/rollback {ident} --execute"))["reason"] == "nothing_to_restore"
        assert (await away.restore("1"))["status"] == "ok"  # and the half-known restore can be undone
        assert sorted(os.listdir(away.root)) == ["keep.txt"]
    else:
        assert (await away.restore(ident))["status"] == "ok"
        assert contents(away.root) == before


@pytest.mark.asyncio
async def test_two_commands_at_once_wait_for_force(away, monkeypatch):
    """A second command in the same place while the first runs: neither can say whose change is whose."""
    real, seen = SshTransport.run, []

    async def run(self, argv, **kwargs):
        history = remote_checkpoint.RemoteCheckpointHistory(away.snapshots, self)
        tree = await remote_checkpoint.capture(self, "pi", str(away.root / "docs"))
        seen.append(history.begin(self.host_for("pi"), f"ssh://pi{away.root}/docs", tree, source_kind="terminal_invocation",
                                  source_key="second", argv_sha256="0" * 64, until=2e10))
        return await real(self, argv, **kwargs)

    monkeypatch.setattr(SshTransport, "run", run)
    first = (await away.run("rm", "notes.txt"))["checkpoint"]["id"]
    refused = await away.ask(f"/rollback group:{first} --execute")
    assert refused["reason"] == "overlapping_commands" and "--force" in refused["detail"]
    assert (await away.ask(f"/rollback group:{seen[0]['id']} --execute"))["reason"] == "command_still_running"
    assert len((await away.ask("/checkpoints clear"))["candidates"]) == 1       # not the one still at work
    assert (await away.restore(f"group:{first} --force"))["status"] == "ok" and (away.root / "notes.txt").exists()


@pytest.mark.asyncio
async def test_a_folder_swapped_for_a_link_is_not_followed(away, monkeypatch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "run.sh").write_text("theirs")
    await away.run("sed", "-i", "s/sh/bash/", "docs/run.sh")
    real = SshTransport.exchange

    async def exchange(self, target, script, **kwargs):
        if script[2] == remote_checkpoint._APPLY:
            (away.root / "docs").rename(away.root / "old")
            (away.root / "docs").symlink_to(elsewhere)
        return await real(self, target, script, **kwargs)

    monkeypatch.setattr(SshTransport, "exchange", exchange)
    result = await away.restore("1")
    assert result["filesystem"]["skipped_paths"] == [{"path": "docs/run.sh", "reason": "path_changed"}]
    assert (elsewhere / "run.sh").read_text() == "theirs" and (away.root / "old" / "run.sh").read_text() == "#!/bin/bash\n"


@pytest.mark.asyncio
async def test_a_removed_folder_that_became_a_link_leaves_the_other_end_alone(away, monkeypatch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    elsewhere.chmod(0o700)
    await away.run("rm", "-r", "docs")
    real = SshTransport.exchange

    async def exchange(self, target, script, **kwargs):
        if script[2] == remote_checkpoint._APPLY:
            (away.root / "docs").symlink_to(elsewhere)
        return await real(self, target, script, **kwargs)

    monkeypatch.setattr(SshTransport, "exchange", exchange)
    assert (await away.restore("1"))["filesystem"]["restored"] == 0
    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o700 and not os.listdir(elsewhere)


@pytest.mark.asyncio
async def test_a_file_and_a_folder_that_took_each_others_name_come_back_at_once(away):
    before = contents(away.root)
    await away.run("sh", "-c", "rm -r docs notes.txt; echo x > docs; mkdir notes.txt; echo y > notes.txt/new")
    back = await away.restore("1")
    assert back["status"] == "ok" and "owner_not_restored" not in back["filesystem"], back
    assert contents(away.root) == before


@pytest.mark.asyncio
async def test_odd_names_are_kept_and_one_with_a_backslash_only_named(away):
    for name in ("-rf", " lead", "trail ", "q'\"$x", "*", "#h", "x" * 200):
        (away.root / "docs" / name).write_text(name)
    before = contents(away.root)
    (away.root / "docs" / "a\\back").write_text("no list can show it")
    (away.root / "docs" / "two\nlines").write_text("nor this")
    kept = (await away.run("rm", "-r", "docs"))["checkpoint"]
    assert (kept["deleted"], kept["excluded"], kept["not_kept"]) == (9, 2, ["docs"])
    await away.restore("1")
    assert contents(away.root) == before


@pytest.mark.asyncio
async def test_a_file_replaced_by_what_cannot_be_kept_is_named_with_a_way_back(away):
    before = contents(away.root)
    kept = (await away.run("sh", "-c", "rm notes.txt; ln -s keep.txt notes.txt"))["checkpoint"]
    assert kept["not_read"] == ["notes.txt"]
    for text in ("/rollback 1 --execute", "/rollback 1 --execute --force"):
        assert "Move it away" in (await away.ask(text))["detail"]
    (away.root / "notes.txt").unlink()                      # what the answer says to do
    assert (await away.restore("1 --force"))["filesystem"]["restored"] == 1 and contents(away.root) == before


@pytest.mark.asyncio
async def test_a_command_that_would_take_the_folder_itself_does_not_run(away):
    work, link = str(away.root), away.root.parent / "link"
    link.symlink_to(work)
    for argv in (["find", work, "-delete"], ["sh", "-c", f"rm -rf '{work}'"], ["sudo", "sh", "-c", "cd .. && rm -rf work"],
                 ["sh", "-c", "if true; then sudo rm -r ../work/; fi"]):
        assert "folder above" in (await away.run(*argv)).get("detail", ""), argv
    assert "folder above" in (await away.run("rm", "-r", work, cwd=link)).get("detail", "")
    for argv in (["find", work, "-name", "none", "-delete"], ["find", ".", "-name", "none", "-delete"],
                 ["sh", "-c", "cd docs && rm -r ../docs/run.sh"]):
        assert (await away.run(*argv))["checkpoint"]["status"] == "finished", argv
    # What no reading of the text can tell: the answer does not promise a restore.
    gone = (await away.run("sh", "-c", 'rm -r "$PWD"'))["checkpoint"]
    assert not away.root.exists() and gone["status"] == "incomplete" and "--force" not in gone["detail"]


@pytest.mark.asyncio
async def test_the_result_names_what_has_no_copy(away, tmp_path):
    other = tmp_path / "far" / "other.txt"
    other.write_text("outside")
    (away.root / "shot.png").write_bytes(b"\x89PNG")
    (away.root / ".env").write_text("A=1")
    kept = (await away.run("rm", "notes.txt", "shot.png", ".env", str(other)))["checkpoint"]
    assert kept["not_kept"] == ["shot.png", ".env", str(other)] and kept["deleted"] == 1
    stored = b"".join(path.read_bytes() for path in away.snapshots.directory.rglob("*") if path.is_file())
    assert b"A=1" not in stored


@pytest.mark.asyncio
async def test_the_list_never_asks_the_machine_and_clearing_waits_for_the_owner(away, monkeypatch):
    away.set("down-next")
    await away.run("rm", "notes.txt")
    asked = len(away.calls())
    monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOST", "0")     # switched off is not gone: no orphan
    assert [item["root_state"] for item in (await away.ask("/checkpoints list"))["items"]] == ["remote"]
    assert (await away.ask("/checkpoints prune --include-orphans"))["candidates"] == []
    assert (await away.ask(f"/checkpoints list --project ssh://pi{away.root}"))["items"]
    assert len(away.calls()) == asked
    monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOSTS", "{}")
    assert len((await away.ask("/checkpoints prune --include-orphans"))["candidates"]) == 1
    away.declare()
    assert (await away.approve(await request(away.orch, "/checkpoints clear --execute")))["status"] == "ok"
    assert (await away.ask("/checkpoints list"))["items"] == []
    with pytest.raises(PermissionError):
        from agents.core.checkpoint_selection import CheckpointSelection

        CheckpointSelection(away.snapshots, None).plan(Principal(channel="web", admin=False), "1")


@pytest.mark.asyncio
async def test_other_commands_and_the_switch_off_leave_the_wire_as_it_was(away, monkeypatch):
    assert "checkpoint" not in await away.run("cat", "notes.txt")
    monkeypatch.setenv("JARVIS_TERMINAL_CHECKPOINTS", "0")
    assert "checkpoint" not in await away.run("rm", "notes.txt")
    assert [line[:6] for line in away.calls()] == ["cd -- ", "cd -- "]


@pytest.mark.parametrize("text, replaces", [
    ("rm a", True), ("/bin/rm a", True), ("sudo -u pi rm a", True), ("env A=1 mv a b", True), ("sed --in-place s/a/b/ f", True),
    ("sed -Ei s/a/b/ f", True), ("sed -n p f", False), ("perl -pi -e s/a/b/ f", True), ("find . -name x -delete", True),
    ("git -C sub reset --hard", True), ("git log reset", False), ("git status", False), ("sh -c 'cd x && rm a'", True),
    ("bash -c 'echo hi > a'", True), ("sh -c 'ls -l'", False), ("sudo sh -c 'rm a'", True), ("tee a", True), ("ls -la", False),
    ("sh -c \"sudo sh -c 'rm a'\"", True), ("sudo " * 60 + "ls", False), ("sudo " * 60 + "rm a", True),
    ("systemctl status nginx", False), ("cat rm", False)])
def test_which_commands_are_kept(text, replaces):
    assert remote_checkpoint.replaces_files(shlex.split(text)) is replaces


@pytest.mark.parametrize("damage", ["short", "extra", "escape", "no_root", "huge_count"])
def test_an_answer_that_does_not_add_up_is_refused(damage):
    import io
    import tarfile

    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as archive:
        info = tarfile.TarInfo("../../etc/x" if damage == "escape" else "./a")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"a"))
    counts = {"short": 2, "extra": 0, "huge_count": 2001}
    lines = ["root 5 1 1 /w", f"kept {counts.get(damage, 1)}", "end 0"]
    if damage == "escape":
        tree = remote_checkpoint._read(packed.getvalue(), lines, set())
        assert tree.files == {} and tree.excluded == {"../../etc/x"}
        return
    with pytest.raises(remote_checkpoint.RemoteRefusal):
        remote_checkpoint._read(packed.getvalue(), lines[damage == "no_root":], set())
