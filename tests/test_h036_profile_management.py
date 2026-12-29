"""H036: create and manage two profiles entirely from the CLI, with their state apart."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from agents.core import backup, paths, profile_lifecycle
from agents.core.archive_safe import ArchiveLimits
from tests.platform_marks import posix_fifo
from tests.support.profile_cli import (
    REPO,
    SAVED,
    Install,
    canaries,
    fingerprint,
    hold_as_hub,
    install,  # noqa: F401 (a fixture)
    let_go,
    planted,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.timeout(280)


def _no_secrets(done, *names):
    for name in names:
        for canary in canaries(name):
            assert canary not in done.stdout + done.stderr


def test_two_profiles_are_managed_from_the_cli_with_their_state_apart(install):
    for name in ("demo", "house"):
        install.ok("profile", "create", name)
        install.make(name)                      # its setting and key, as the CLI and the store write them
    install.ok("profile", "describe", "demo", "Trial for a design partner")
    install.ok("profile", "describe", "house", "The live home")
    rows = {row["name"]: row for row in install.json("profile", "list")["profiles"]}
    assert rows["demo"]["description"] == "Trial for a design partner"
    assert rows["house"]["description"] == "The live home" and rows["default"]["description"] == ""
    assert "Trial for a design partner" in install.ok("profile", "list")
    house = fingerprint(install.root("house"))

    renamed = install.cli("profile", "rename", "demo", "lab")
    assert renamed.returncode == 0, renamed.stderr
    _no_secrets(renamed, "demo", "house")
    assert install.names() == ["default", "house", "lab"]
    assert install.saved("lab") == SAVED["demo"]
    old = install.cli("-p", "demo", "config", "get", "llm.tool_loop_max_iterations")
    assert old.returncode != 0 and "renamed to 'lab'" in old.stderr and "Traceback" not in old.stderr
    assert not install.root("demo").exists()

    out = install.tmp / "carry"
    out.mkdir()
    sent = install.cli("profile", "export", "lab", "--to", str(out), "--json")
    assert sent.returncode == 0, sent.stderr
    _no_secrets(sent, "demo", "house")
    archive = json.loads(sent.stdout)["archive"]
    assert [p.name for p in out.iterdir()] == [os.path.basename(archive)]
    packed = (out / os.path.basename(archive)).read_bytes()
    assert not [c for c in canaries("demo") if c.encode() in packed]     # encrypted at rest

    taken = install.cli("profile", "import", archive, "copy")
    assert taken.returncode == 0, taken.stderr
    _no_secrets(taken, "demo", "house")
    assert "--safe-mode" in taken.stdout                                 # its jobs resume at a normal start
    assert install.steps("copy") == "12" and install.saved("copy") == SAVED["demo"]
    assert install.json("profile", "describe", "copy")["description"] == "Trial for a design partner"

    install.cli_ok("-p", "copy", "config", "set", "llm.tool_loop_max_iterations", "18")
    assert install.saved("copy")[0] == 18 and install.saved("lab") == SAVED["demo"]    # a copy, not a shared store
    install.ok("profile", "delete", "copy", "--confirm", "copy")
    assert install.names() == ["default", "house", "lab"]
    assert install.steps("lab") == "12"
    assert fingerprint(install.root("house")) == house
    assert not (install.default / "settings.db").exists()


def test_a_profile_in_use_can_be_exported_but_not_renamed(install):
    install.make("demo")
    before = fingerprint(install.root("demo"))
    hub = hold_as_hub(install, "demo")
    try:
        rows = {row["name"]: row["running"] for row in install.json("profile", "list")["profiles"]}
        assert rows == {"default": False, "demo": True}
        refused = install.run("profile", "rename", "demo", "lab")
        assert refused.returncode == 1 and f"pid {hub.pid}" in refused.stderr
        assert not install.root("lab").exists()
        exported = install.json("profile", "export", "demo", "--to", str(install.tmp))
        assert exported["files"] >= 4
    finally:
        let_go(hub)
    assert fingerprint(install.root("demo"), leave_out=("hub.lock",)) == before
    assert install.saved("demo") == SAVED["demo"]


def test_rename_refuses_a_taken_reserved_selected_or_missing_name(install):
    install.make("demo")
    install.ok("profile", "create", "house")
    for args, why in ((("demo", "house"), "already"), (("demo", "default"), "non-default"),
                      (("demo", "demo"), "already"), (("ghost", "lab"), "no profile named ghost"),
                      (("default", "lab"), "non-default"), (("demo", "x-forget-archives"), "reserved")):
        refused = install.run("profile", "rename", *args)
        assert refused.returncode == 2 and why in refused.stderr, (args, refused.stderr)
    assert install.run("-p", "demo", "profile", "rename", "demo", "lab").returncode == 2
    assert install.names() == ["default", "demo", "house"] and install.saved("demo") == SAVED["demo"]


def test_a_failed_rename_leaves_the_profile_under_its_old_name(install, monkeypatch):
    install.make("demo")

    def refuse(*_):
        raise PermissionError("a handle is open")

    with monkeypatch.context() as patch:
        patch.setattr(profile_lifecycle.os, "rename", refuse)
        with pytest.raises(RuntimeError, match="keeps its name"):
            profile_lifecycle.rename({"JARVIS_HOME": str(install.default)}, "demo", "lab")
    assert install.saved("demo") == SAVED["demo"] and install.names() == ["default", "demo"]


def test_a_rename_killed_halfway_is_finished_by_the_same_command(install, monkeypatch):
    install.make("demo")

    def killed(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(profile_lifecycle.os, "rename", killed)
        with pytest.raises(KeyboardInterrupt):
            profile_lifecycle.rename({"JARVIS_HOME": str(install.default)}, "demo", "lab")
    for told in (install.ok("profile", "list"), install.cli("-p", "demo", "config", "path").stderr):
        assert "nerva profile rename demo lab" in told and "delete" not in told
    install.ok("profile", "rename", "demo", "lab")
    assert install.saved("lab") == SAVED["demo"] and install.names() == ["default", "lab"]


def test_a_rename_reports_stored_paths_that_still_name_the_old_folder(install):
    install.make("demo")
    (install.root("demo") / "projects.json").write_text(
        json.dumps({"root": str(install.root("demo") / "work")}), encoding="utf-8")
    report = install.json("profile", "rename", "demo", "lab")
    assert report["old_paths_in"] == ["projects.json"]
    assert str(install.root("demo") / "work") == json.loads(
        (install.root("lab") / "projects.json").read_text(encoding="utf-8"))["root"]   # reported, not rewritten


def test_a_name_can_be_used_again_after_a_rename(install):
    install.make("demo")
    install.ok("profile", "rename", "demo", "lab")
    install.ok("profile", "rename", "lab", "demo")
    assert install.saved("demo") == SAVED["demo"]
    with pytest.raises(RuntimeError, match="renamed to 'demo'"):
        paths.data_root({"JARVIS_HOME": str(install.default), "JARVIS_PROFILE": "lab"})
    install.ok("profile", "create", "lab")
    assert list(install.root("lab").iterdir()) == []


def test_a_profile_with_backups_in_it_can_be_exported_and_imported(install):
    """A hub writes a backup into its own data root every night."""
    install.make("demo")
    kept = [install.json("backup", "create", JARVIS_PROFILE="demo")["archive"] for _ in range(2)]
    exported = install.json("profile", "export", "demo", "--to", str(install.tmp))
    install.ok("profile", "import", exported["archive"], "copy")
    assert install.saved("copy") == SAVED["demo"]
    assert not (install.root("copy") / "backups").exists()
    assert all(Path(archive).is_file() for archive in kept)
    # An empty profile and a copy of a copy travel too.
    install.ok("profile", "create", "empty")
    for name in ("copy", "empty"):
        archive = install.json("profile", "export", name, "--to", str(install.tmp))["archive"]
        install.ok("profile", "import", archive, name + "-2")
    assert install.saved("copy-2") == SAVED["demo"]


@pytest.mark.parametrize("store", ["settings.db", "sessions/chat.db"])
def test_a_damaged_database_is_named_and_leaves_no_archive(install, store):
    install.make("demo")
    (install.root("demo") / store).write_bytes(b"not a database" * 100)
    for args, extra in ((("profile", "export", "demo", "--to", str(install.tmp)), {}),
                        (("backup", "create"), {"JARVIS_PROFILE": "demo"})):
        refused = install.run(*args, **extra)
        assert refused.returncode == 1 and store in refused.stderr, refused.stderr
    assert not list(install.tmp.rglob("*.tar.gz*"))


def test_an_archive_past_the_limits_is_refused_in_words(install, monkeypatch):
    install.make("demo")
    monkeypatch.setattr(backup, "backup_limits", lambda: ArchiveLimits(max_members=100, max_bytes=1000))
    refused = install.run("profile", "export", "demo", "--to", str(install.tmp))
    assert refused.returncode == 1 and "1000 bytes" in refused.stderr
    assert not list(install.tmp.glob("*.enc"))


def _forget_copies(install, name):
    folder = install.profiles / f"{name}-forget-archives"
    folder.mkdir(parents=True)
    (folder / "jarvis-backup-1.tar.gz.enc").write_bytes(name.encode())
    return folder


def test_a_name_with_forget_copies_of_an_earlier_profile_is_not_given_out(install):
    install.make("demo")
    mine, stray = _forget_copies(install, "demo"), _forget_copies(install, "lab")
    archive = install.json("profile", "export", "demo", "--to", str(install.tmp))["archive"]
    before = fingerprint(install.profiles)
    for args in (("rename", "demo", "lab"), ("create", "lab"), ("import", archive, "lab")):
        refused = install.run("profile", *args)
        assert refused.returncode == 2 and str(stray) in refused.stderr, refused.stderr
    assert fingerprint(install.profiles) == before                  # nothing moved, nothing half done
    assert str(stray) in install.ok("profile", "list")

    # The way out the refusal names.
    install.ok("profile", "delete", "lab", "--confirm", "lab")
    assert not stray.exists() and mine.is_dir()
    install.ok("profile", "rename", "demo", "lab")
    assert not mine.exists() and (stray / "jarvis-backup-1.tar.gz.enc").read_bytes() == b"demo"


def test_forget_copies_a_rename_could_not_move_stay_with_the_renamed_profile(install, monkeypatch):
    install.make("demo")
    copies, real_rename = _forget_copies(install, "demo"), os.rename

    def refuse_the_copies(source, target):
        if Path(source) == copies:
            raise PermissionError("a handle is open")
        real_rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(profile_lifecycle.os, "rename", refuse_the_copies)
        stopped = install.run("profile", "rename", "demo", "lab")
    assert stopped.returncode == 1 and "demo is now lab" in stopped.stderr
    # Nothing under the old name can take them or delete them.
    for args in (("create", "demo"), ("delete", "demo", "--confirm", "demo"), ("delete", "demo", "--dry-run")):
        refused = install.run("profile", *args)
        assert refused.returncode == 2 and "nerva profile rename demo lab" in refused.stderr, refused.stderr
    install.ok("profile", "rename", "demo", "lab")                  # the command the refusal names
    assert (install.profiles / "lab-forget-archives" / "jarvis-backup-1.tar.gz.enc").read_bytes() == b"demo"
    assert install.json("profile", "list")["unfinished"] == {} and install.saved("lab") == SAVED["demo"]


@posix_fifo
@pytest.mark.timeout(60)
def test_a_named_pipe_in_a_profile_does_not_hold_up_a_command(install):
    install.make("demo")
    os.mkfifo(install.root("demo") / "pipe")
    assert "renamed demo to lab" in install.ok("profile", "rename", "demo", "lab")
    install.ok("profile", "export", "lab", "--to", str(install.tmp))
    install.ok("profile", "delete", "lab", "--confirm", "lab")


def test_an_archive_that_cannot_be_trusted_or_opened_leaves_nothing_behind(install, monkeypatch):
    install.make("demo")
    good = install.json("profile", "export", "demo", "--to", str(install.tmp))["archive"]
    plain = install.json("-p", "demo", "backup", "create", "--plain")["archive"]
    cut = install.tmp / "jarvis-backup-cut.tar.gz.enc"
    cut.write_bytes(Path(good).read_bytes()[:-40])
    before = sorted(p.name for p in install.profiles.iterdir())
    for archive, why, extra in (
            (plain, "encrypted", {}), (str(cut), "backup key", {}),
            (str(install.tmp / "none.tar.gz.enc"), "no such archive", {}),
            (good, "backup key", {"JARVIS_KEY_DIR": str(install.tmp / "other-machine")})):
        with monkeypatch.context() as patch:
            for key, value in extra.items():
                patch.setenv(key, value)
            refused = install.run("profile", "import", archive, "copy")
        assert refused.returncode != 0 and why in refused.stderr, refused.stderr
        assert "Traceback" not in refused.stderr
        assert sorted(p.name for p in install.profiles.iterdir()) == before
    taken = install.run("profile", "import", good, "demo")
    assert taken.returncode == 2 and "already" in taken.stderr
    assert install.saved("demo") == SAVED["demo"]


def test_a_quick_backup_is_refused_as_a_profile_because_it_holds_only_the_databases(install):
    install.make("demo")
    archive = install.json("backup", "create", "--quick", "--encrypt", JARVIS_PROFILE="demo")["archive"]
    refused = install.run("profile", "import", archive, "copy")
    assert refused.returncode == 1 and "holds the databases only" in refused.stderr, refused.stderr
    assert "copy" not in install.names() and not install.root("copy").exists()
    full = install.json("backup", "create", "--encrypt", JARVIS_PROFILE="demo")["archive"]
    install.ok("profile", "import", full, "copy")
    assert install.saved("copy") == SAVED["demo"]


def test_an_import_keeps_this_installations_own_identity(install):
    """An archive of another machine's profile may carry the id of the installation it came from."""
    install.make("demo")
    (install.root("demo") / "install_id").write_text("b" * 32 + "\n", encoding="ascii")
    archive = install.json("profile", "export", "demo", "--to", str(install.tmp))["archive"]
    install.ok("profile", "import", archive, "copy")
    assert not (install.root("copy") / "install_id").exists()
    assert not (install.root("copy") / "hub.lock").exists()


def test_an_import_killed_halfway_is_cleared_by_deleting_the_name(install):
    install.ok("profile", "create", "house")
    dead = install.profiles / ".import.copy.abcdef"
    dead.mkdir()
    (dead / "secrets.enc.key").write_text("decrypted", encoding="utf-8")
    assert list(install.json("profile", "list")["unfinished"]) == ["copy"]
    install.ok("profile", "delete", "copy", "--confirm", "copy")
    assert not dead.exists() and install.names() == ["default", "house"]


def test_a_description_is_short_plain_text_even_when_a_file_says_otherwise(install):
    install.ok("profile", "create", "demo")
    for text in ("x" * 201, "two\nlines", "\x1b[31mred"):
        assert install.run("profile", "describe", "demo", text).returncode == 2
    assert install.json("profile", "describe", "demo")["description"] == ""
    stored = install.root("demo") / profile_lifecycle.DESCRIPTION_FILE
    for raw in (json.dumps({"description": "\x1b[31mred\u202e" + "y" * 5000}), "{", json.dumps({"description": 5}),
                json.dumps([1])):
        stored.write_text(raw, encoding="utf-8")
        listed = install.ok("profile", "list")
        assert "\x1b" not in listed and "\u202e" not in listed and "y" * 201 not in listed
    install.ok("profile", "describe", "demo", "")
    assert install.json("profile", "describe", "demo")["description"] == ""


def test_export_goes_to_an_existing_folder_outside_the_profile(install):
    install.make("demo")
    before = fingerprint(install.root("demo"))
    for folder in (install.tmp / "missing", install.root("demo") / "sessions", install.root("demo")):
        refused = install.run("profile", "export", "demo", "--to", str(folder))
        assert refused.returncode == 2, refused.stdout
    assert fingerprint(install.root("demo")) == before


def test_unpacking_an_archive_never_writes_into_an_existing_folder(install):
    install.make("demo")
    target = install.tmp / "there"
    target.mkdir()
    made = backup.create_backup(str(install.root("demo")), str(install.tmp / "out"), encrypt=False)
    with pytest.raises(FileExistsError):
        backup.unpack_new_root(made["archive"], str(target))
    assert list(target.iterdir()) == []


def test_only_the_terminal_command_can_move_or_delete_a_profile():
    """No route, tool or job reaches these. One that did would have to cross the Action Kernel."""
    callers = {"profile_lifecycle": set(), "unpack_new_root": set(), "paused_clone": set()}
    for top in ("agents", "scripts", "skills", "services"):
        for path in (REPO / top).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            for word, found in callers.items():
                if word in text:
                    found.add(path.relative_to(REPO).as_posix())
    # ``profile export --share`` and its import are the same terminal command, in a file of their own
    # and ``backup restore-clone`` makes its copy through one that only that command calls.
    assert callers["profile_lifecycle"] == {"agents/cli/profiles.py", "agents/cli/profile_bundles.py",
                                            "agents/core/paused_clone.py"}
    assert callers["paused_clone"] == {"agents/cli/nerva.py", "agents/core/profile_lifecycle.py"}
    assert callers["unpack_new_root"] == {"agents/core/backup.py", "agents/core/profile_lifecycle.py"}


def test_the_archive_opens_on_another_installation_that_has_the_key(install, tmp_path, monkeypatch):
    install.make("demo")
    archive = install.json("profile", "export", "demo", "--to", str(install.tmp))["archive"]
    (tmp_path / "elsewhere").mkdir()
    other = Install(tmp_path / "elsewhere").enter(monkeypatch)
    shutil.copytree(install.home / "keys", other.home / "keys")
    other.ok("profile", "import", archive, "trial")
    assert other.saved("trial") == SAVED["demo"]
