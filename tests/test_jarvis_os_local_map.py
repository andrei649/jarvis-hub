"""Synthetic, local-only checks for the private Obsidian map."""

import importlib.util
import os
import stat
from pathlib import Path

import pytest


@pytest.fixture
def local_map():
    path = Path(__file__).resolve().parents[1] / "apps/jarvis-os/local_map.py"
    spec = importlib.util.spec_from_file_location("jarvis_os_local_map_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    module.clear()


def note(root, path, body):
    destination = root / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(body, encoding="utf-8")
    return destination


def links(result):
    return {(result["notes"][start], result["notes"][end]) for start, end in result["edges"]}


def test_real_note_links_include_root_private_archives_and_yaml(local_map, tmp_path):
    vault = tmp_path / "vault"
    note(
        vault,
        "Index.md",
        """---
related: '[[Private/Secret|alias]]'
---
[[Archive/Old#Heading]] ![[Private/Secret]]
[Plan](<Folder/Plan%20A.md#part>) [Plan again](Folder/Plan%20A.md)
[[Missing]] [[Twin]] [[Index#Same note]]
[external](https://example.test/Other.md) \\[[Escaped]]
`[[Fake]]`
```md
[[Fake]]
[Fake](Fake.md)
```
    [[Fake]]
<code>[[Fake]]</code>
<!-- [[Fake]] -->
""",
    )
    for path in (
        "Private/Secret.md",
        "Archive/Old.md",
        "Folder/Plan A.md",
        "One/Twin.md",
        "Two/Twin.md",
        "Fake.md",
    ):
        note(vault, path, "# Note\n")
    note(vault, ".obsidian/Private.md", "hidden")
    note(vault, ".hidden.md", "hidden")
    result = local_map.snapshot(vault)
    assert result["unreadable"] == 0
    assert result["unresolved"] == 2  # missing and ambiguous basename
    assert set(result["notes"]) == {
        "Index.md",
        "Private/Secret.md",
        "Archive/Old.md",
        "Folder/Plan A.md",
        "One/Twin.md",
        "Two/Twin.md",
        "Fake.md",
    }
    assert links(result) == {
        ("Index.md", "Private/Secret.md"),
        ("Index.md", "Archive/Old.md"),
        ("Index.md", "Folder/Plan A.md"),
    }
    assert local_map.snapshot(vault, result["revision"]) == {
        "revision": result["revision"],
        "unchanged": True,
    }


def test_relative_links_and_incremental_add_edit_rename_delete(local_map, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    a = note(vault, "Folder/A.md", "[B](../B.md) [[Folder/B]]")
    b = note(vault, "B.md", "# B")
    api = type(local_map.vault_fs._platform_api())
    original = api.read
    reads = []

    def counted(self, handle, cap):
        reads.append(cap)
        return original(self, handle, cap)

    monkeypatch.setattr(api, "read", counted)
    first = local_map.snapshot(vault)
    assert links(first) == {("Folder/A.md", "B.md")}
    assert first["unresolved"] == 1
    assert len(reads) == 2
    local_map.snapshot(vault, first["revision"])
    assert len(reads) == 2
    b.write_text("# B changed", encoding="utf-8")
    edited = local_map.snapshot(vault, first["revision"])
    assert edited["revision"] != first["revision"] and len(reads) == 3
    added = note(vault, "Folder/B.md", "# folder B")
    assert links(local_map.snapshot(vault)) == {
        ("Folder/A.md", "B.md"),
        ("Folder/A.md", "Folder/B.md"),
    }
    added.rename(vault / "Folder/C.md")
    assert links(local_map.snapshot(vault)) == {("Folder/A.md", "B.md")}
    a.unlink()
    assert links(local_map.snapshot(vault)) == set()
    before_clear = len(reads)
    local_map.clear()
    local_map.snapshot(vault)
    assert len(reads) == before_clear + 2


def test_unreadable_note_names_are_visible_and_retried(local_map, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    note(vault, "Readable.md", "[[Blocked]]")
    note(vault, "Blocked.md", "[[Readable]]")
    api = type(local_map.vault_fs._platform_api())
    original = api.open_child

    def denied(self, parent, name):
        if name == "Blocked.md":
            raise PermissionError("denied")
        return original(self, parent, name)

    monkeypatch.setattr(api, "open_child", denied)
    result = local_map.snapshot(vault)
    assert result["notes"] == ["Blocked.md", "Readable.md"]
    assert result["unreadable"] == 1
    assert links(result) == {("Readable.md", "Blocked.md")}
    monkeypatch.setattr(api, "open_child", original)
    recovered = local_map.snapshot(vault, result["revision"])
    assert recovered["unreadable"] == 0
    assert ("Blocked.md", "Readable.md") in links(recovered)


def test_hardlinked_note_is_named_but_never_read(local_map, tmp_path):
    outside = note(tmp_path, "outside.md", "[[Inside]]")
    vault = tmp_path / "vault"
    note(vault, "Inside.md", "# inside")
    try:
        os.link(outside, vault / "Linked.md")
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    result = local_map.snapshot(vault)
    assert "Linked.md" in result["notes"] and result["unreadable"] == 1
    assert links(result) == set()


def test_new_hardlink_invalidates_cached_note(local_map, tmp_path):
    vault = tmp_path / "vault"
    source = note(vault, "Inside.md", "[[Inside]]")
    first = local_map.snapshot(vault)
    try:
        os.link(source, tmp_path / "linked.md")
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    second = local_map.snapshot(vault, first["revision"])
    assert second["unchanged"] is False
    assert second["unreadable"] == 1
    assert links(second) == set()


def test_missing_root_fails(local_map, tmp_path):
    with pytest.raises(OSError):
        local_map.snapshot(tmp_path / "absent")


def test_escaped_relative_link_and_ambiguous_case_do_not_create_edges(local_map, tmp_path):
    vault = tmp_path / "vault"
    note(vault, "Folder/Index.md", "[escape](../../Outside.md) [[same]]")
    note(vault, "A/Same.md", "")
    note(vault, "B/same.md", "")
    note(tmp_path, "Outside.md", "")
    result = local_map.snapshot(vault)
    assert links(result) == set()
    assert result["unresolved"] == 2


def test_explicit_paths_do_not_turn_into_stem_guesses(local_map, tmp_path):
    note(tmp_path, "Index.md", "[[./Missing]] [[/Exact]] [plan](Plan%20(A).md) %% [[Hidden]] %%")
    for path in ("Other/Missing.md", "Exact.md", "Other/Exact.md", "Plan (A).md", "Hidden.md"):
        note(tmp_path, path, "")
    assert links(local_map.snapshot(tmp_path)) == {
        ("Index.md", "Exact.md"),
        ("Index.md", "Plan (A).md"),
    }


def test_unique_folder_suffix_and_attachments(local_map, tmp_path):
    vault = tmp_path / "vault"
    note(
        vault, "Index.md", "[[2026/Project/Report]] [[Project/Report]] [[photo.png]] [[table.csv]]"
    )
    note(vault, "Archive/2026/Project/Report.md", "")
    note(vault, "Private/Project/Report.md", "")
    result = local_map.snapshot(vault)
    assert links(result) == {("Index.md", "Archive/2026/Project/Report.md")}
    assert result["unresolved"] == 1  # ambiguous suffix; attachments are not note links


def test_directory_listing_skips_unchanged_note_opens_and_non_notes(
    local_map, tmp_path, monkeypatch
):
    vault = tmp_path / "vault"
    note(vault, "A.md", "[[B]]")
    b = note(vault, "B.md", "")
    note(vault, "ignore.csv", "data")

    class ListingApi(local_map.vault_fs._PosixApi):
        opened = []

        def list_entries(self, handle, *, with_identity=False):
            assert with_identity
            rows = []
            for name in sorted(os.listdir(handle)):
                info = os.stat(name, dir_fd=handle, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    rows.append((name, None))
                else:
                    file_id = int.from_bytes(
                        info.st_ino.to_bytes(8, "little"), "little", signed=True
                    )
                    rows.append(
                        (
                            name,
                            local_map.vault_fs.Entry(
                                is_dir=stat.S_ISDIR(info.st_mode),
                                size=info.st_size,
                                links=info.st_nlink,
                                mtime_ns=info.st_mtime_ns,
                                file_id=file_id,
                                change_ns=info.st_ctime_ns,
                            ),
                        )
                    )
            return rows

        def open_child(self, parent, name):
            self.opened.append(name)
            return super().open_child(parent, name)

        def identity(self, handle):
            info = os.fstat(handle)
            return info.st_dev, info.st_ino.to_bytes(8, "little").hex()

    if os.name == "nt":
        api = local_map.vault_fs._WindowsApi()
        api.opened = []
        original_open_child = api.open_child

        def counted(parent, name):
            api.opened.append(name)
            return original_open_child(parent, name)

        api.open_child = counted
    else:
        api = ListingApi()
    monkeypatch.setattr(local_map.vault_fs, "_platform_api", lambda: api)
    first = local_map.snapshot(vault)
    assert api.opened == ["A.md", "B.md"]
    api.opened.clear()
    original_target = local_map._target
    monkeypatch.setattr(local_map, "_target", lambda *_args: pytest.fail("edges recalculated"))
    assert local_map.snapshot(vault, first["revision"])["unchanged"]
    assert api.opened == []
    monkeypatch.setattr(local_map, "_target", original_target)
    b.write_text("updated", encoding="utf-8")
    assert not local_map.snapshot(vault, first["revision"])["unchanged"]
    assert api.opened == ["B.md"]


def test_directory_listing_invalidates_hardlink_without_change_time_advance(
    local_map, tmp_path, monkeypatch
):
    """NTFS $I30 directory entries do not advance ChangeTime when an external hard link is added;
    live MFT link counts must still invalidate the cached note without opening FILE_READ_DATA."""
    vault = tmp_path / "vault"
    source = note(vault, "Inside.md", "[[Inside]]")

    class StaleDirChangeTimeApi(local_map.vault_fs._PosixApi):
        opened = []

        def list_entries(self, handle, *, with_identity=False):
            assert with_identity
            rows = []
            for name in sorted(os.listdir(handle)):
                info = os.stat(name, dir_fd=handle, follow_symlinks=False)
                file_id = int.from_bytes(
                    info.st_ino.to_bytes(8, "little"), "little", signed=True
                )
                rows.append(
                    (
                        name,
                        local_map.vault_fs.Entry(
                            is_dir=stat.S_ISDIR(info.st_mode),
                            size=info.st_size,
                            links=info.st_nlink,
                            mtime_ns=info.st_mtime_ns,
                            file_id=file_id,
                            # Frozen non-zero ChangeTime reproduces NTFS directory-entry behavior.
                            change_ns=1_700_000_000_000_000_000,
                        ),
                    )
                )
            return rows

        def open_child(self, parent, name):
            self.opened.append(name)
            return super().open_child(parent, name)

        def identity(self, handle):
            info = os.fstat(handle)
            return info.st_dev, info.st_ino.to_bytes(8, "little").hex()

    if os.name != "nt":
        api = StaleDirChangeTimeApi()
        monkeypatch.setattr(local_map.vault_fs, "_platform_api", lambda: api)
    first = local_map.snapshot(vault)
    assert first["unreadable"] == 0
    try:
        os.link(source, tmp_path / "linked.md")
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    if os.name != "nt":
        api.opened.clear()
    second = local_map.snapshot(vault, first["revision"])
    assert second["unchanged"] is False
    assert second["unreadable"] == 1
    assert links(second) == set()
    if os.name != "nt":
        assert api.opened == []


def test_oversized_note_is_reported_without_read(local_map, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    note(vault, "Big.md", "123")
    monkeypatch.setattr(local_map, "_MAX_NOTE_BYTES", 2)
    result = local_map.snapshot(vault)
    assert result["notes"] == ["Big.md"] and result["unreadable"] == 1

