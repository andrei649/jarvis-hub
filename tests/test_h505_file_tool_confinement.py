"""H505 — the file tools stay out of credential stores, system files and Nerva's own state
under a broad root, and ``JARVIS_FILE_WRITE_ROOTS`` confines every write.

Written from the owner's side. An owner who names a broad root — a home folder that also
holds Nerva's data root — must still not have the model read or change a credential
store, a system file or the hub's own state — whether or not anyone listed the store —
through any of the six tools. An owner who names a narrower place for
writes must get it in every kind of turn (the main chat, a turn bound to a worktree — a ``/worktree``
session or a delegated child's tree — and a board card's workspace), and the confinement
must fail closed. Temporary folders only: no network, no model, no git, and nothing that
depends on the platform.
"""
import logging
import os
import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

from agents.core import file_tools, worktrees  # noqa: E402
from agents.core.file_tools import (  # noqa: E402
    FileScope,
    FileScopeError,
    FileTools,
    SnapshotStore,
    register_file_tools,
)
from agents.core.kanban.context import KanbanContext, kanban_scope  # noqa: E402
from agents.core.kanban.workspace_context import (  # noqa: E402
    file_tools_for_workspace,
    workspace_scope,
)
from agents.core.tool_rpc import ToolRPCServer  # noqa: E402
from agents.core.workspace import config as workspace_config  # noqa: E402
from tests.platform_marks import make_reparse_link  # noqa: E402

#: Planted in every file below. Synthetic: it is not, and does not look like, a credential.
CANARY = "H505-CANARY-synthetic"
#: The shared secret of an A2A peer the real store records. Synthetic as well.
PEER_SECRET = "H505-synthetic-a2a-peer-secret"

#: Credential stores and system files, as paths below the broad root: the Hermes write
#: denylist (credential files, credential directories, the /etc files) plus a project's
#: ``.env``, which its read denylist names.
CREDENTIAL_PATHS = (
    ".ssh/id_ed25519", ".ssh/id_rsa", ".ssh/authorized_keys", ".ssh/config",
    ".aws/credentials", ".gnupg/pubring.kbx", ".kube/config", ".docker/config.json",
    ".azure/msal_token_cache.json", ".config/gh/hosts.yml",
    ".config/gcloud/application_default_credentials.json",
    ".netrc", ".pgpass", ".npmrc", ".pypirc", ".git-credentials", "project/.env",
    "etc/passwd", "etc/shadow", "etc/sudoers", "etc/sudoers.d/wheel",
    "_netrc", "etc/passwd-", "etc/gshadow", "etc/opasswd",
)
#: Nerva's own state, as paths below the data root. First where the hub really keeps
#: its credentials (the secret store and its key, the token and sign-in databases, the
#: audit log, OAuth tokens, the vault) and the stores that decide what the agent may do
#: and who may command it — from another machine too: the A2A peers with their shared
#: secrets, the remote room members, the OpenAI-compatible API's keys; then the state
#: the Hermes contract names.
HUB_STATE_PATHS = (
    "security/secrets.enc", "security/secrets.enc.key", "security/tokens.db",
    "security/audit.db", "security/audit.db-wal", "security/chatgpt-plan.sqlite3",
    "security/nous-auth.sqlite3", "security/browser_sessions.db",
    "security/skill_approvals.json", "security/intent_log.json",
    "tokens/google.json", "vault/index.bin", "config/hub.yaml",
    "permissions.db", "permissions.db-wal", "action_approvals.json", "kill_switch.json",
    "sender_pairing.json",
    "a2a.json", "room_peers.json", "openai_api.db", "openai_api.db-wal",
    "settings.db", "memory.db", "autonomy.db", "audit.db", "sessions.db", "state.db",
    "state.db-wal", "state.db-shm", "settings.db-journal",
    "webhooks.json", "pairing.json", "auth_profiles.json",
    "sessions/s1.json", "sessions/s2.json", "oauth/google.json", "mcp_tokens/server.json",
    "mcp-tokens/server.json", "pairing/codes.json", "keys/audit.key",
    "checkpoints/index.sqlite", "file_snapshots/blob.bin", "secrets/vault.json",
    "file_tools/snapshots/history.sqlite3", "file_tools/snapshots/record.json",
    "audit/chain.jsonl", "vector_memory/vectors.db",
)
#: Ordinary files in the same root, and the data root's own workspace (a folder named
#: like a state folder included). Every one stays readable, listed and searchable.
OPEN_PATHS = ("notes.txt", "project/readme.md", "etc/hostname")
OPEN_DATA_PATHS = ("workspace/ok.txt", "workspace/sessions/plan.md")

#: Stores no list in the file tools names, as paths below the data root: what an extension
#: may do, scripts and hooks the hub runs, skills, a rooms file, transcripts, logs, the
#: research store beside its own cipher key, and one that does not exist in any version.
UNLISTED_STATE_PATHS = (
    "extensions/consent.json", "payments.json", "hooks/hooks.json", "logs/jarvis.log",
    "run_history.json", "notes.json", "skills/mail/SKILL.md", "plugins/x/plugin.yaml",
    "provider-plugins/x/plugin.py", "scripts/nightly.py",
    "cognition/core_memory.json", "autonomy/jobs.db", "missions.db", "agent_roster.json",
    "channel_routes.sqlite", "trajectories/t1.jsonl", "backups/full.zip",
    "business/workspace.db", "research_reports/research-cipher.json",
    "media/devices.json", "media/image_approvals/1-a.png", "worktrees/sessions.json",
    "kanban/kanban.db", "kanban/kanban/logs/t1.log", "kanban/kanban/boards/b/kanban.db",
    # Which card folders the hub made and may delete, beside those folders on each board.
    "kanban/kanban/workspaces/.ownership/task-a.json",
    "kanban/kanban/boards/b/workspaces/.ownership/task-b.json",
    "future-store.json", "future/store.db",
)
#: The folders of the data root that hold content: each stays usable under the same root.
CONTENT_PATHS = (
    "workspace/spill/result.txt", "outputs/chart.txt", "reports/2026-12-24.md",
    "plans/2026-12-24_plan.md", "media/generated/caption.txt", "drive_ai/notes.md",
    "souls/jarvis/SOUL.local.md",
    "kanban/kanban/workspaces/task-a/notes.txt", "kanban/kanban/attachments/task-a/brief.txt",
    "kanban/kanban/boards/b/workspaces/task-b/notes.txt",
    "kanban/kanban/boards/b/attachments/task-b/brief.txt",
)

#: The three mutating tools, with the arguments each needs beside ``path``.
MUTATIONS = (
    ("file_write", {"content": "changed\n"}),
    ("file_patch", {"old_text": CANARY, "new_text": "changed"}),
    ("file_delete", {}),
)


class _Queue:
    """Stands in for the approval queue: an approval card is one recorded call."""

    def __init__(self):
        self.calls = []

    def enqueue(self, agent, kind, title, **kwargs):
        self.calls.append({"agent": agent, "kind": kind, "title": title, **kwargs})
        return len(self.calls)


def _server(tools):
    queue = _Queue()
    server = ToolRPCServer(enqueue=queue.enqueue,
                           execution_context_check=lambda context, task: True)
    register_file_tools(server, tools, enabled=True)
    return server, queue


def _below(root: Path, relative: str) -> Path:
    return root.joinpath(*relative.split("/"))


async def _mutate(tools: FileTools, tool: str, path: Path, args: dict) -> dict:
    """One approved mutation straight on the handlers (what an approved card runs)."""
    call = {"path": str(path), **args}
    if tool == "file_write":
        return await tools.write_file(call, approved=True)
    if tool == "file_patch":
        return await tools.patch_file(call, approved=True)
    return await tools.delete_file(call, approved=True)


# ── a broad root: credential stores, system files and Nerva's own state ──────

@pytest.fixture
def broad(tmp_path, monkeypatch):
    """One folder that holds credential stores, system-file names, Nerva's data root and
    ordinary files — what ``JARVIS_FILE_ROOTS=~`` gives the file tools."""
    root = tmp_path / "home"
    data = root / "nerva"
    monkeypatch.setenv("JARVIS_HOME", str(data))
    denied = [_below(root, rel) for rel in CREDENTIAL_PATHS]
    denied += [_below(data, rel) for rel in HUB_STATE_PATHS]
    opened = [_below(root, rel) for rel in OPEN_PATHS]
    opened += [_below(data, rel) for rel in OPEN_DATA_PATHS]
    for path in (*denied, *opened):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"{CANARY} {path.name}\n".encode())
    tools = FileTools(FileScope([root]), snapshots=SnapshotStore(tmp_path / "snapshots"))
    return SimpleNamespace(root=root, data=data, denied=denied, open=opened, tools=tools)


async def test_file_read_under_a_broad_root_opens_no_credential_store_or_hub_state(broad):
    for path in broad.denied:
        for extra in ({}, {"raw": True}, {"line_offset": 1}):
            out = await broad.tools.read_file({"path": str(path), **extra})
            assert out == {"ok": False, "reason": "secret_path"}, path
        assert broad.tools.reaches(str(path)) is False, path
    for path in broad.open:
        out = await broad.tools.read_file({"path": str(path)})
        assert out["ok"] is True and CANARY in out["content"], path


async def test_file_search_under_a_broad_root_never_returns_a_refused_file(broad):
    """The search walks the tree itself, so it must leave out what ``file_read`` refuses:
    a snippet of a session transcript or a token store is the file's content."""
    everything = {path.resolve() for path in broad.open}
    for query in ({"pattern": CANARY}, {"pattern": CANARY, "include_ignored": True},
                  {"pattern": "H505-CANARY-[a-z]+", "regex": True}):
        out = await broad.tools.search_files(
            {**query, "path": str(broad.root), "max_matches": 500})
        assert out["ok"] is True and out["truncated"] is False, query
        assert {Path(row["path"]) for row in out["matches"]} == everything, query
        assert out["hidden"] > 0, query
    found = await broad.tools.search_files(
        {"glob": "*", "path": str(broad.root), "max_matches": 500})
    assert found["ok"] is True
    assert {Path(row["path"]) for row in found["files"]} == everything
    # Started inside the data root, the search reaches its workspace and nothing else. A
    # refused folder is not entered: it counts once, however many files it holds.
    inside = await broad.tools.search_files({"pattern": CANARY, "path": str(broad.data)})
    assert {Path(row["path"]) for row in inside["matches"]} == {
        _below(broad.data, rel).resolve() for rel in OPEN_DATA_PATHS}
    assert inside["hidden"] == len({rel.split("/")[0] for rel in HUB_STATE_PATHS})


async def test_file_list_under_a_broad_root_leaves_out_what_cannot_be_read(broad):
    listed = await broad.tools.list_dir({"path": str(broad.data)})
    assert listed["ok"] is True and listed["truncated"] is False
    assert [entry["name"] for entry in listed["entries"]] == ["workspace"]
    assert listed["hidden"] == len({rel.split("/")[0] for rel in HUB_STATE_PATHS})
    listed = await broad.tools.list_dir({"path": str(broad.root / "etc")})
    assert [entry["name"] for entry in listed["entries"]] == ["hostname"]
    assert listed["hidden"] == 7
    # A refused directory is not listed at all.
    for path in (broad.data / "sessions", broad.data / "oauth", broad.data / "pairing",
                 broad.data / "checkpoints", broad.root / ".ssh", broad.root / ".aws",
                 broad.root / ".config" / "gh", broad.root / "etc" / "sudoers.d"):
        refused = await broad.tools.list_dir({"path": str(path)})
        assert refused == {"ok": False, "reason": "secret_path"}, path
    # A folder inside the workspace may carry a state folder's name: it is the owner's.
    listed = await broad.tools.list_dir({"path": str(broad.data / "workspace")})
    assert [entry["name"] for entry in listed["entries"]] == ["ok.txt", "sessions"]
    assert listed["hidden"] == 0


async def test_no_mutation_under_a_broad_root_touches_a_credential_store_or_hub_state(broad):
    before = {path: path.read_bytes() for path in broad.denied}
    for path in broad.denied:
        for tool, args in MUTATIONS:
            out = await _mutate(broad.tools, tool, path, args)
            assert out == {"ok": False, "reason": "secret_path"}, (tool, path)
    # A new file inside a store is refused as well: the directory is the store.
    for parent in (broad.root / ".ssh", broad.root / ".config" / "gh",
                   broad.root / "etc" / "sudoers.d", broad.data / "sessions",
                   broad.data / "oauth", broad.data / "pairing"):
        out = await _mutate(broad.tools, "file_write", parent / "added.txt", {"content": "x"})
        assert out == {"ok": False, "reason": "secret_path"}, parent
        assert not (parent / "added.txt").exists()
    assert {path: path.read_bytes() for path in broad.denied} == before


async def test_a_refused_path_under_a_broad_root_makes_no_approval_card(broad):
    server, queue = _server(broad.tools)
    for path in broad.denied:
        for tool, args in (*MUTATIONS, ("file_read", {})):
            out = await server.handle({"tool": tool, "args": {"path": str(path), **args}})
            assert out == {"ok": False, "reason": "secret_path", "tool": tool}, (tool, path)
    assert queue.calls == []
    # The same server still asks for an ordinary file: the refusals above are the policy.
    out = await server.handle({"tool": "file_write",
                               "args": {"path": str(broad.open[0]), "content": "x"}})
    assert out["reason"] == "approval_required" and len(queue.calls) == 1


def test_the_stores_the_hub_itself_protects_are_refused_where_it_keeps_them(broad, tmp_path,
                                                                           monkeypatch):
    """The hub's stores listed above are not this file's guess. Each place is taken from
    the module that owns the store, so a store that moves — or a folder the hub starts
    to protect — fails here until the file tools refuse it too."""
    from agents.core import a2a, room_peers, vault
    from agents.core import secrets as secret_store
    from agents.core.channels import media_delivery, pairing
    from agents.core.openai_api.store import OpenAIApiStore
    from agents.core.security import capability

    def refused(path: Path) -> bool:
        try:
            broad.tools.scope.resolve(str(path))
        except FileScopeError as exc:
            return exc.reason == "secret_path"
        return False

    # Every folder the hub never delivers a file from: its own list of credential folders.
    here = Path(os.path.realpath(broad.data))
    protected = [folder.relative_to(here) for folder in media_delivery.protected_roots()]
    assert protected
    for folder in protected:
        assert refused(broad.data / folder) and refused(broad.data / folder / "any.bin"), folder
    # The secret store and the vault are kept in such folders.
    for folder in (secret_store.DEFAULT_STORE.parent, vault.DEFAULT_DIR):
        assert Path(folder.name) in protected, folder
    # The stores that decide who may command the agent and what it may do.
    for store in (pairing.DEFAULT_PATH, capability.DEFAULT_KILL_PATH):
        assert refused(broad.data / Path(store).name), store
    # Who may command it from another machine: the A2A peers and the shared secrets they
    # sign with, the remote room members, and the OpenAI-compatible API's keys
    # — a store that names its file only when it is built, here in a data root of its own.
    with monkeypatch.context() as elsewhere:
        elsewhere.setenv("JARVIS_HOME", str(tmp_path / "elsewhere"))
        api_keys = OpenAIApiStore().path
    for store in (a2a.DEFAULT_PATH, room_peers.DEFAULT_STATE_PATH, api_keys):
        assert refused(broad.data / Path(store).name), store
    assert not refused(broad.data / "workspace" / "security" / "notes.txt")


async def test_the_a2a_peers_shared_secrets_stay_out_of_every_file_tool(tmp_path, monkeypatch):
    """The real A2A store holds each peer's shared HMAC secret, encrypted since H495, beside the
    allowlist of agents that may command the hub. ``file_read`` needs no approval, so
    under a root that covers the data root no tool may open, find, show or change it."""
    from agents.core import a2a

    home = tmp_path / "home"
    data = home / "nerva"
    data.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_HOME", str(data))
    store = data / Path(a2a.DEFAULT_PATH).name
    a2a.A2ARegistry(path=store).add_peer("peer-1", secret=PEER_SECRET)
    kept = store.read_bytes()
    assert b'"secret": "[sealed:' in kept and PEER_SECRET.encode() not in kept
    tools = FileTools(FileScope([home]), snapshots=SnapshotStore(tmp_path / "snapshots"))
    for extra in ({}, {"raw": True}):
        out = await tools.read_file({"path": str(store), **extra})
        assert out == {"ok": False, "reason": "secret_path"}, extra
    found = await tools.search_files({"pattern": "sealed:", "path": str(home)})
    assert found["ok"] is True and found["matches"] == [] and found["hidden"] >= 1
    listed = await tools.list_dir({"path": str(data)})
    assert listed["ok"] is True and listed["hidden"] >= 1
    assert store.name not in {entry["name"] for entry in listed["entries"]}
    for tool, args in MUTATIONS:
        out = await _mutate(tools, tool, store, args)
        assert out == {"ok": False, "reason": "secret_path"}, tool
    assert store.read_bytes() == kept


# ── the data root is closed by default: a store nobody listed is refused ─────

def _plant(folder: Path, relatives) -> list[Path]:
    paths = [_below(folder, relative) for relative in relatives]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"{CANARY} {path.name}\n".encode())
    return paths


async def _assert_refused_everywhere(server, queue, root: Path, refused: list[Path]) -> None:
    """No registered tool opens, changes, lists or finds one of *refused*, and none asks."""
    before = {path: path.read_bytes() for path in refused}
    cards = len(queue.calls)
    for path in refused:
        for tool, args in (*MUTATIONS, ("file_read", {})):
            out = await server.handle({"tool": tool, "args": {"path": str(path), **args}})
            assert out == {"ok": False, "reason": "secret_path", "tool": tool}, (tool, path)
        out = await server.handle({"tool": "file_list", "args": {"path": str(path.parent)}})
        if out["ok"]:
            assert path.name not in {row["name"] for row in out["result"]["entries"]}, path
            assert out["result"]["hidden"] > 0, path
        else:
            assert out["reason"] == "secret_path", path
    assert len(queue.calls) == cards
    for query in ({"pattern": CANARY}, {"glob": "*"}):
        out = await server.handle({"tool": "file_search",
                                   "args": {**query, "path": str(root), "max_matches": 500}})
        assert out["ok"] is True and out["result"]["truncated"] is False
        rows = out["result"].get("matches") or out["result"].get("files") or []
        assert not {Path(row["path"]) for row in rows} & {path.resolve() for path in refused}
        assert out["result"]["hidden"] > 0
    assert {path: path.read_bytes() for path in refused} == before


async def test_a_store_nobody_listed_is_refused_under_a_broad_root(tmp_path, monkeypatch):
    """The rule names the data root's content folders, not its stores: whatever else the
    hub keeps there now or later is refused by all six tools, and no card is made. The
    content folders stay readable, listed, searchable and — with the owner's yes — writable."""
    home, data = tmp_path / "home", tmp_path / "home" / "nerva"
    monkeypatch.setenv("JARVIS_HOME", str(data))
    refused, opened = _plant(data, UNLISTED_STATE_PATHS), _plant(data, CONTENT_PATHS)
    server, queue = _server(FileTools(FileScope([home]),
                                      snapshots=SnapshotStore(tmp_path / "snapshots")))
    await _assert_refused_everywhere(server, queue, home, refused)
    found = await server.handle({"tool": "file_search",
                                 "args": {"pattern": CANARY, "path": str(home)}})
    assert {Path(row["path"]) for row in found["result"]["matches"]} == {
        path.resolve() for path in opened}
    for number, path in enumerate(opened, start=1):
        out = await server.handle({"tool": "file_read", "args": {"path": str(path)}})
        assert out["ok"] is True and CANARY in out["result"]["content"], path
        listed = await server.handle({"tool": "file_list", "args": {"path": str(path.parent)}})
        assert [row["name"] for row in listed["result"]["entries"]] == [path.name], path
        out = await server.handle({"tool": "file_write",
                                   "args": {"path": str(path), "content": "x"}})
        assert out["reason"] == "approval_required" and len(queue.calls) == number, path
    # A new store, and a file where a folder on the way to content would go, are not created.
    for relative in ("brand-new.json", "brand-new/store.json", "media/new.json",
                     "kanban/kanban/new.json", "kanban/kanban/boards/new"):
        out = await server.handle({"tool": "file_write", "args": {
            "path": str(_below(data, relative)), "content": "x"}})
        assert out == {"ok": False, "reason": "secret_path", "tool": "file_write"}, relative


async def test_a_card_approved_for_a_store_never_lands(tmp_path, monkeypatch):
    """A card queued while an older version still allowed the path is refused when it runs."""
    data = tmp_path / "nerva"
    monkeypatch.setenv("JARVIS_HOME", str(data))
    store, = _plant(data, ["extensions/consent.json"])
    kept = store.read_bytes()
    server, _ = _server(FileTools(FileScope([tmp_path]),
                                  snapshots=SnapshotStore(tmp_path / "snapshots")))
    payload = {"tool": "file_write", "target": "file_write",
               "args": {"path": str(store), "content": "{}\n"}}
    out = await server.execute(SimpleNamespace(id=3, agent="jarvis", payload=payload),
                               execution_context=object())
    assert out["status"] == "failed" and out["reason"] == "secret_path"
    assert store.read_bytes() == kept


@pytest.mark.parametrize("active", [None, "work"])
async def test_every_profile_of_the_installation_is_closed_the_same_way(tmp_path, monkeypatch,
                                                                        active):
    """The other profiles' data roots, the unprofiled one and what the hub keeps beside them
    (copies made before a forget, bot claims, the record of a removed profile) are refused
    whichever profile runs; each data root's own workspace stays open."""
    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home / "nerva"))
    monkeypatch.setenv("JARVIS_PROFILE", active or "")
    refused = _plant(home, (
        "nerva/future-store.json", "nerva/a2a.json", "nerva/sessions/s1.json",
        "nerva-profiles/work/future-store.json", "nerva-profiles/work/security/secrets.enc",
        "nerva-profiles/home-2/a2a.json", "nerva-profiles/home-2/logs/jarvis.log",
        "nerva-profiles/.retired.old.json", "nerva-profiles/.trash.old.0a1b/a2a.json",
        "nerva-profiles/work-forget-archives/before.zip",
        "nerva-forget-archives/before.zip", ".nerva-channel-claims/telegram-1.lock",
        ".nerva-artifacts.lock"))
    opened = _plant(home, ("nerva/workspace/a.txt", "nerva-profiles/work/workspace/a.txt",
                           "nerva-profiles/home-2/outputs/a.txt", "nerva-notes/a.txt"))
    server, queue = _server(FileTools(FileScope([home]),
                                      snapshots=SnapshotStore(tmp_path / "snapshots")))
    await _assert_refused_everywhere(server, queue, home, refused)
    for path in opened:
        out = await server.handle({"tool": "file_read", "args": {"path": str(path)}})
        assert out["ok"] is True, path
    # A new name among the profiles is not a place to write a file either.
    out = await server.handle({"tool": "file_write", "args": {
        "path": str(home / "nerva-profiles" / "fresh"), "content": "x"}})
    assert out["reason"] == "secret_path" and queue.calls == []


async def test_a_packaged_installs_skills_are_changed_by_their_own_tools_only(tmp_path, monkeypatch):
    """A packaged install keeps its skills beside the data root, not in it."""
    home = tmp_path / "Nerva"
    for name in ("JARVIS_HOME", "JARVIS_MEMORY_DIR", "JARVIS_PROFILE"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    refused = _plant(home, ("memory/future-store.json", "skills/mail/SKILL.md"))
    note, = _plant(home, ["notes.txt"])
    server, queue = _server(FileTools(FileScope([tmp_path]),
                                      snapshots=SnapshotStore(tmp_path / "snapshots")))
    await _assert_refused_everywhere(server, queue, tmp_path, refused)
    out = await server.handle({"tool": "file_read", "args": {"path": str(note)}})
    assert out["ok"] is True


async def test_a_data_root_that_cannot_be_located_refuses_everything(tmp_path, monkeypatch):
    """A profile removed while its hub runs has no data root any more. The tools must then
    refuse, not lose the rule."""
    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home / "nerva"))
    monkeypatch.setenv("JARVIS_PROFILE", "work")
    store, note = _plant(home, ["nerva-profiles/work/a2a.json", "notes.txt"])
    server, queue = _server(FileTools(FileScope([home]),
                                      snapshots=SnapshotStore(tmp_path / "snapshots")))
    out = await server.handle({"tool": "file_read", "args": {"path": str(note)}})
    assert out["ok"] is True
    _plant(home, ["nerva-profiles/.retired.work.json"])
    for path in (store, note):
        out = await server.handle({"tool": "file_read", "args": {"path": str(path)}})
        assert out == {"ok": False, "reason": "secret_path", "tool": "file_read"}, path
    assert queue.calls == []


async def test_a_data_root_behind_a_link_is_closed_with_its_neighbours(tmp_path, monkeypatch):
    """The setting names a link: the state lies where it points, the profiles beside the link."""
    home, disk = tmp_path / "home", tmp_path / "disk"
    refused = [*_plant(disk, ("real/future-store.json",)),
               *_plant(home, ("nerva-profiles/work/a2a.json", "nerva-forget-archives/b.zip"))]
    opened, = _plant(disk, ["real/workspace/a.txt"])
    make_reparse_link(home / "nerva", disk / "real", target_is_directory=True)
    monkeypatch.setenv("JARVIS_HOME", str(home / "nerva"))
    server, queue = _server(FileTools(FileScope([tmp_path]),
                                      snapshots=SnapshotStore(tmp_path / "snapshots")))
    await _assert_refused_everywhere(server, queue, tmp_path, refused)
    for path in (opened, home / "nerva" / "workspace" / "a.txt"):
        out = await server.handle({"tool": "file_read", "args": {"path": str(path)}})
        assert out["ok"] is True, path
    out = await server.handle({"tool": "file_read", "args": {
        "path": str(home / "nerva" / "future-store.json")}})
    assert out["reason"] == "secret_path"


async def test_another_spelling_of_the_data_root_opens_nothing(tmp_path, monkeypatch):
    """On a case-insensitive disk ``NERVA/a2a.json`` is ``nerva/a2a.json``. The disk's answer
    is faked, so this holds on every platform; without it the folder is another one."""
    data = tmp_path / "nerva"
    monkeypatch.setenv("JARVIS_HOME", str(data))
    data.mkdir()
    tools = FileTools(FileScope([tmp_path]), snapshots=SnapshotStore(tmp_path / "snapshots"))
    monkeypatch.setattr(file_tools.os.path, "samefile",
                        lambda a, b: str(a).casefold() == str(b).casefold())
    for relative in ("NERVA/a2a.json", "Nerva/future-store.json"):
        out = await tools.read_file({"path": str(_below(tmp_path, relative))})
        assert out == {"ok": False, "reason": "secret_path"}, relative
    out = await tools.read_file({"path": str(tmp_path / "NERVA" / "workspace" / "a.txt")})
    assert out["reason"] != "secret_path"


async def test_a_root_on_a_state_folder_is_refused_and_named_once(tmp_path, monkeypatch, caplog):
    """The owner names a store's folder itself, for reading and for writing: it stays
    closed, and the log names the setting, the folder and what may be named instead."""
    data, projects = tmp_path / "nerva", tmp_path / "projects"
    monkeypatch.setenv("JARVIS_HOME", str(data))
    store, plan, note = (*_plant(data, ["extensions/consent.json", "plans/p.md"]),
                         *_plant(projects, ["a.txt"]))
    monkeypatch.setenv("JARVIS_FILE_ROOTS",
                       f"{projects},{data / 'extensions'},{data / 'plans'}")
    monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", str(data / "extensions"))
    monkeypatch.setattr(file_tools, "_warned_state_roots", set())
    with caplog.at_level(logging.WARNING, logger="jarvis.file_tools"):
        FileTools.from_env()
        server, queue = _server(FileTools.from_env())
    said = [row.getMessage() for row in caplog.records if row.name == "jarvis.file_tools"]
    assert [line.split(" lists ")[0] for line in said] == ["JARVIS_FILE_ROOTS",
                                                          "JARVIS_FILE_WRITE_ROOTS"]
    for line in said:
        assert str((data / "extensions").resolve()) in line and "outside the data root" in line
    for tool, args in (*MUTATIONS, ("file_read", {}), ("file_list", {})):
        target = store.parent if tool == "file_list" else store
        out = await server.handle({"tool": tool, "args": {"path": str(target), **args}})
        assert out == {"ok": False, "reason": "secret_path", "tool": tool}, tool
    for path in (note, plan):
        out = await server.handle({"tool": "file_read", "args": {"path": str(path)}})
        assert out["ok"] is True, path
        out = await server.handle({"tool": "file_write",
                                   "args": {"path": str(path), "content": "x"}})
        assert out["reason"] == "outside_scope", path
    assert queue.calls == []


async def test_a_sign_in_folder_under_config_is_refused_from_any_root(tmp_path, monkeypatch):
    """``.config/gh`` takes two names to recognise, so a root on ``.config`` — or on the
    folder itself — must not lose the first one."""
    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home / "nerva"))
    refused = _plant(home, (".config/gh/hosts.yml", ".config/gcloud/configurations/config_default",
                            ".config/jarvis/backup.cipher.salt"))
    editor, = _plant(home, [".config/editor/settings.ini"])
    for root in (home, home / ".config"):
        server, queue = _server(FileTools(FileScope([root]),
                                          snapshots=SnapshotStore(tmp_path / "snapshots")))
        await _assert_refused_everywhere(server, queue, root, refused)
        out = await server.handle({"tool": "file_read", "args": {"path": str(editor)}})
        assert out["ok"] is True
        listed = await server.handle({"tool": "file_list",
                                      "args": {"path": str(home / ".config")}})
        assert [row["name"] for row in listed["result"]["entries"]] == ["editor"]
    tools = FileTools(FileScope([refused[0].parent]), snapshots=SnapshotStore(tmp_path / "s"))
    out = await tools.read_file({"path": str(refused[0])})
    assert out == {"ok": False, "reason": "secret_path"}


@pytest.mark.parametrize("folder", [".ssh", ".aws", ".kube", ".Docker", ".git", "Library/Keychains"])
async def test_a_root_on_a_credential_folder_opens_nothing_in_it(tmp_path, monkeypatch, folder):
    """Below such a root no name says ``.ssh`` any more; the folder is still what it is."""
    from agents.core import context_refs

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "nerva"))
    root = _below(tmp_path, folder)
    config, = _plant(root, ["config"])
    server, queue = _server(FileTools(FileScope([root]),
                                      snapshots=SnapshotStore(tmp_path / "snapshots")))
    for tool, args in (*MUTATIONS, ("file_read", {})):
        out = await server.handle({"tool": tool, "args": {"path": str(config), **args}})
        assert out == {"ok": False, "reason": "secret_path", "tool": tool}, tool
    for tool, args in (("file_list", {}), ("file_search", {"pattern": CANARY})):
        out = await server.handle({"tool": tool, "args": {"path": str(root), **args}})
        assert out["ok"] is False and out["reason"] == "secret_path", tool
    assert queue.calls == [] and context_refs.complete("", scope=FileScope([root])) == []


def test_the_file_completion_offers_no_refused_place(tmp_path, monkeypatch):
    """The composer completes ``@file:`` from the same roots; it names what can be attached."""
    from agents.core import context_refs

    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home / "nerva"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(home))
    _plant(home, ("nerva/future-store.json", "nerva/logs/jarvis.log", "nerva/plans/p.md",
                  "notes.txt"))
    assert [row["ref"] for row in context_refs.complete("nerva/")] == ["@file:nerva/plans/"]
    assert [row["ref"] for row in context_refs.complete("")] == ["@file:nerva/", "@file:notes.txt"]


async def test_a_board_card_keeps_its_folder_inside_the_data_root(tmp_path, monkeypatch):
    """The dispatcher keeps a card's folder in the data root, where the default is closed:
    its worker still reads and writes there, and nowhere else in the data root."""
    data = tmp_path / "nerva"
    monkeypatch.setenv("JARVIS_HOME", str(data))
    monkeypatch.delenv("JARVIS_FILE_ROOTS", raising=False)
    home = (data / "kanban").resolve()
    base = FileTools.from_env()
    for board, relative in (("default", "kanban/workspaces/task-a"),
                            ("ops", "kanban/boards/ops/workspaces/task-a")):
        cwd = _below(home, relative)
        note, = _plant(cwd, ["notes.txt"])
        context = KanbanContext(home, "jarvis", board=board, task_id="task-a", run_id=1,
                                can_mutate=True)
        with kanban_scope(context), workspace_scope(cwd, still_current=lambda: True):
            worker = file_tools_for_workspace(base)
            read = await worker.read_file({"path": "notes.txt"})
            assert read["ok"] is True and CANARY in read["content"], board
            out = await _mutate(worker, "file_write", note, {"content": "done\n"})
            assert out["ok"] is True and note.read_bytes() == b"done\n", board
            out = await worker.read_file({"path": str(home / "kanban.db")})
            assert out["ok"] is False, board


def test_the_service_tree_is_refused_by_the_walk_exactly_as_by_the_scope():
    """``/etc/systemd`` is matched on the path's spelling, so this holds on any platform."""
    denied = file_tools._state_denier()
    for spelled in ("/etc/systemd", "/etc/systemd/system/nerva.service"):
        assert file_tools._is_denied_system_or_hub_state(Path(spelled)) is True
        assert denied(Path(spelled)) is True
    assert denied(Path("/etc/hostname")) is False


# ── the write roots: a separate, narrower scope for every write ──────────────

@pytest.fixture
def confined(tmp_path):
    """Two readable roots, ``projects`` and ``sandbox``; writes confined to ``sandbox``."""
    projects, sandbox = tmp_path / "projects", tmp_path / "sandbox"
    repo, tree = projects / "repo", sandbox / "tree"
    repo.mkdir(parents=True)
    tree.mkdir(parents=True)
    (repo / "a.txt").write_bytes(f"{CANARY} project file\n".encode())
    (tree / "a.txt").write_bytes(f"{CANARY} sandbox file\n".encode())
    tools = FileTools(FileScope([projects, sandbox]), write_scope=FileScope([sandbox]),
                      snapshots=SnapshotStore(tmp_path / "snapshots"))
    server, queue = _server(tools)
    return SimpleNamespace(projects=projects, sandbox=sandbox, repo=repo, tree=tree,
                           tools=tools, server=server, queue=queue)


async def test_write_roots_confine_every_mutation_and_no_read(confined):
    kept = (confined.repo / "a.txt").read_bytes()
    for tool, args in MUTATIONS:
        out = await _mutate(confined.tools, tool, confined.repo / "a.txt", args)
        assert out == {"ok": False, "reason": "outside_scope"}, tool
        out = await confined.server.handle(
            {"tool": tool, "args": {"path": str(confined.repo / "a.txt"), **args}})
        assert out == {"ok": False, "reason": "outside_scope", "tool": tool}, tool
    assert confined.queue.calls == [] and (confined.repo / "a.txt").read_bytes() == kept
    read = await confined.tools.read_file({"path": str(confined.repo / "a.txt")})
    assert read["ok"] is True and read["content"].startswith(CANARY)
    found = await confined.tools.search_files({"pattern": CANARY, "path": str(confined.projects)})
    assert [Path(row["path"]) for row in found["matches"]] == [(confined.repo / "a.txt").resolve()]
    # Inside a write root the write is asked for and, once approved, lands.
    out = await _mutate(confined.tools, "file_write", confined.tree / "a.txt", {"content": "ok\n"})
    assert out["ok"] is True and (confined.tree / "a.txt").read_bytes() == b"ok\n"


async def test_write_roots_hold_in_a_turn_bound_to_a_tree(confined):
    """A ``/worktree`` session and a delegated child's tree narrow where the tools
    resolve. Neither lifts the owner's write roots, and a write they refuse is refused
    before an approval card exists."""
    kept = (confined.repo / "a.txt").read_bytes()
    with worktrees.tree_scope(confined.repo):
        bound = file_tools_for_workspace(confined.tools)
        assert bound.scope.roots == (confined.repo.resolve(),)
        for tool, args in MUTATIONS:
            out = await confined.server.handle({"tool": tool, "args": {"path": "a.txt", **args}})
            assert out == {"ok": False, "reason": "outside_scope", "tool": tool}, tool
            out = await _mutate(bound, tool, confined.repo / "a.txt", args)
            assert out == {"ok": False, "reason": "outside_scope"}, tool
        read = await confined.server.handle({"tool": "file_read", "args": {"path": "a.txt"}})
        assert read["ok"] is True and read["result"]["content"].startswith(CANARY)
    assert confined.queue.calls == []
    assert (confined.repo / "a.txt").read_bytes() == kept


async def test_a_tree_inside_the_write_roots_is_asked_for_and_written(confined):
    with worktrees.tree_scope(confined.tree):
        out = await confined.server.handle(
            {"tool": "file_write", "args": {"path": "a.txt", "content": "approved\n"}})
    assert out["reason"] == "approval_required" and len(confined.queue.calls) == 1
    payload = confined.queue.calls[0]["payload"]
    assert payload["args"]["tree"] == str(confined.tree.resolve())
    done = await confined.server.execute(
        SimpleNamespace(id=1, agent="jarvis", payload=payload), execution_context=object())
    assert done["status"] == "ok"
    assert (confined.tree / "a.txt").read_bytes() == b"approved\n"


async def test_an_approved_card_for_a_tree_outside_the_write_roots_never_lands(confined):
    """A card queued before the owner narrowed the write roots carries its tree. It is
    refused when it runs — outside any turn, and bound to that tree (how a board card's
    worker runs its approved writes)."""
    kept = (confined.repo / "a.txt").read_bytes()
    payload = {"tool": "file_write", "target": "file_write",
               "args": {"path": str(confined.repo / "a.txt"), "content": "late\n",
                        "tree": str(confined.repo.resolve())}}
    task = SimpleNamespace(id=7, agent="jarvis", payload=payload)
    out = await confined.server.execute(task, execution_context=object())
    assert out["status"] == "failed" and out["reason"] == "outside_scope"
    with worktrees.tree_scope(confined.repo):
        out = await confined.server.execute(task, execution_context=object())
    assert out["status"] == "failed" and out["reason"] == "outside_scope"
    assert (confined.repo / "a.txt").read_bytes() == kept


async def test_write_roots_hold_in_a_board_cards_workspace(tmp_path):
    """A board card's worker gets file tools scoped to the card's own folder. The write
    roots apply there too; the owner lists the board's folder to let cards write in it."""
    owner, sandbox = tmp_path / "owner", tmp_path / "sandbox"
    home = tmp_path / "board-home"
    cwd = home / "kanban" / "workspaces" / "task-a"
    for folder in (owner, sandbox, cwd):
        folder.mkdir(parents=True)
    (cwd / "notes.txt").write_bytes(b"card notes\n")
    context = KanbanContext(home, "jarvis", task_id="task-a", run_id=1, can_mutate=True)
    snapshots = SnapshotStore(tmp_path / "snapshots")
    base = FileTools(FileScope([owner]), write_scope=FileScope([sandbox]), snapshots=snapshots)
    server, queue = _server(base)
    with kanban_scope(context), workspace_scope(cwd, still_current=lambda: True):
        worker = file_tools_for_workspace(base)
        for tool, args in (("file_write", {"content": "changed\n"}), ("file_delete", {})):
            out = await _mutate(worker, tool, cwd / "notes.txt", args)
            assert out == {"ok": False, "reason": "outside_scope"}, tool
            out = await server.handle({"tool": tool, "args": {"path": "notes.txt", **args}})
            assert out == {"ok": False, "reason": "outside_scope", "tool": tool}, tool
        read = await worker.read_file({"path": "notes.txt"})
        assert read["ok"] is True and read["content"] == "card notes\n"
    assert queue.calls == [] and (cwd / "notes.txt").read_bytes() == b"card notes\n"

    listed = FileTools(FileScope([owner]), write_scope=FileScope([sandbox, cwd.parent]),
                       snapshots=snapshots)
    with kanban_scope(context), workspace_scope(cwd, still_current=lambda: True):
        out = await _mutate(file_tools_for_workspace(listed), "file_write",
                            cwd / "notes.txt", {"content": "changed\n"})
    assert out["ok"] is True and (cwd / "notes.txt").read_bytes() == b"changed\n"


async def test_the_deny_list_still_applies_inside_a_write_root(confined):
    for relative in (".env", ".ssh/config", "id_rsa", "notes/api_key.txt"):
        out = await _mutate(confined.tools, "file_write", _below(confined.sandbox, relative),
                            {"content": "x"})
        assert out == {"ok": False, "reason": "secret_path"}, relative
        assert not _below(confined.sandbox, relative).exists()


async def test_a_write_root_never_widens_the_readable_roots(tmp_path):
    projects, elsewhere = tmp_path / "projects", tmp_path / "elsewhere"
    projects.mkdir()
    elsewhere.mkdir()
    (projects / "a.txt").write_bytes(b"project file\n")
    tools = FileTools(FileScope([projects]), write_scope=FileScope([elsewhere]),
                      snapshots=SnapshotStore(tmp_path / "snapshots"))
    for target in (elsewhere / "new.txt", projects / "a.txt"):
        out = await _mutate(tools, "file_write", target, {"content": "x"})
        assert out == {"ok": False, "reason": "outside_scope"}, target
    assert not (elsewhere / "new.txt").exists()
    assert (projects / "a.txt").read_bytes() == b"project file\n"


# ── JARVIS_FILE_WRITE_ROOTS: read from the environment, failing closed ───────

@pytest.fixture
def pilot(tmp_path, monkeypatch):
    """A data root that holds Nerva Workspace company data, which no hub root may reach."""
    data = tmp_path / "data"
    company = data / workspace_config.DATA_DIRNAME / "exports"
    projects, sandbox = tmp_path / "projects", tmp_path / "sandbox"
    for folder in (company, projects, sandbox):
        folder.mkdir(parents=True)
    (projects / "a.txt").write_bytes(f"{CANARY} project file\n".encode())
    monkeypatch.setenv("JARVIS_HOME", str(data))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", f"{projects},{sandbox}")
    monkeypatch.delenv("JARVIS_FILE_WRITE_ROOTS", raising=False)
    return SimpleNamespace(company=company, projects=projects, sandbox=sandbox)


async def test_write_roots_that_are_all_refused_leave_nothing_writable(pilot, monkeypatch,
                                                                      caplog):
    """Every root the setting names is one the hub refuses (company data). Dropping a
    write root may only ever narrow what is writable: with none left, nothing is — and
    the log says so once, not once per turn. The line that drops the root says the same:
    it must not tell the operator a default root takes over."""
    monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", str(pilot.company))
    monkeypatch.setattr(file_tools, "_warned_no_write_root", False)
    monkeypatch.setattr(workspace_config, "_warned_hub_roots", set())
    kept = (pilot.projects / "a.txt").read_bytes()
    with caplog.at_level(logging.WARNING, logger="jarvis.file_tools"), \
            caplog.at_level(logging.WARNING, logger="nerva.workspace.config"):
        built = (FileTools.from_env(), FileTools())
    said = [record.getMessage() for record in caplog.records if record.name == "jarvis.file_tools"]
    assert len(said) == 1 and "JARVIS_FILE_WRITE_ROOTS" in said[0] and "refused" in said[0]
    dropped = [record.getMessage() for record in caplog.records
               if record.name == "nerva.workspace.config"]
    assert len(dropped) == 1 and dropped[0].startswith("JARVIS_FILE_WRITE_ROOTS lists ")
    effect = dropped[0].split("so this root is ignored:", 1)[1]
    assert "nothing is writable" in effect and "default" not in effect
    for tools in built:
        assert tools.write_scope is not None and tools.write_scope.roots == ()
        server, queue = _server(tools)
        for tool, args in MUTATIONS:
            out = await _mutate(tools, tool, pilot.projects / "a.txt", args)
            assert out == {"ok": False, "reason": "outside_scope"}, tool
            out = await server.handle(
                {"tool": tool, "args": {"path": str(pilot.projects / "a.txt"), **args}})
            assert out == {"ok": False, "reason": "outside_scope", "tool": tool}, tool
        out = await _mutate(tools, "file_write", pilot.sandbox / "new.txt", {"content": "x"})
        assert out == {"ok": False, "reason": "outside_scope"}
        assert queue.calls == []
        read = await tools.read_file({"path": str(pilot.projects / "a.txt")})
        assert read["ok"] is True and read["content"].startswith(CANARY)
    assert (pilot.projects / "a.txt").read_bytes() == kept
    assert not (pilot.sandbox / "new.txt").exists()


def test_a_refused_write_root_is_dropped_and_the_others_still_confine(pilot, monkeypatch):
    monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", f"{pilot.company}, {pilot.sandbox}")
    for tools in (FileTools.from_env(), FileTools()):
        assert tools.write_scope.roots == (pilot.sandbox.resolve(),)


@pytest.mark.parametrize("value", [None, "", " , "])
def test_unset_or_blank_write_roots_confine_nothing(pilot, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", value)
    assert FileTools.from_env().write_scope is None
    assert FileTools().write_scope is None
